"""用合成偏好验证内嵌 Mem0 SDK 与隔离 Milvus 集合的读写。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
import logging
import os
from importlib.metadata import version
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def verify(memory, reader):
    key = "response_detail"
    scope = {"user_id": "probe_consumer_a", "preference_key": key}
    other_scope = {"user_id": "probe_consumer_b", "preference_key": key}

    def records(filters):
        return reader.get_all(filters=filters)["results"]

    def add(user_id, key, detail):
        return memory.add(detail, user_id=user_id, metadata={"preference_key": key}, infer=False)["results"][0]["id"]

    assert records(scope) == [], "initial state"
    first = add(scope["user_id"], key, "brief")
    add(other_scope["user_id"], key, "brief")
    add(scope["user_id"], "probe_other_key", "brief")
    assert [(item["id"], item["memory"]) for item in records(scope)] == [(first, "brief")], "exact lookup"
    memory.update(first, text="detailed")
    updated = records(scope)
    print(f"Immediate update read: {[item['memory'] for item in updated]}")
    assert [(item["id"], item["memory"]) for item in updated] == [(first, "detailed")], "update visibility"
    memory.delete(first)
    remaining = records(scope)
    print(f"Immediate delete read: {[item['memory'] for item in remaining]}")
    assert remaining == [], "delete visibility"
    assert [item["memory"] for item in records(other_scope)] == ["brief"], "consumer isolation"
    assert len(records({**scope, "preference_key": "probe_other_key"})) == 1, "key isolation"
    print("CRUD and exact consumer/key lookup: passed")

    with ThreadPoolExecutor(max_workers=2) as executor:
        writes = [executor.submit(add, scope["user_id"], key, detail) for detail in ("brief", "detailed")]
        ids = {write.result() for write in writes}
    duplicates = records(scope)
    assert len(ids) == len(duplicates) == 2, "expected SDK add to allow duplicates"
    print("Concurrent raw add produced two records for one key")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/local.json")
    parser.add_argument("--embedding-base-url", help="本地转发等验收所用的 API 基址，省略 /embeddings")
    parser.add_argument("--strong-consistency", action="store_true", help="以强一致模式创建本次隔离集合")
    args = parser.parse_args()

    os.environ["MEM0_TELEMETRY"] = "false"
    logging.disable(logging.CRITICAL)
    from config import load_config
    from pymilvus import MilvusClient

    settings = load_config(args.config)
    if settings.policy is None or settings.embedding is None:
        parser.error("验收配置须包含 policy 和 embedding")
    namespace = f"order_demo_mem0_probe_{uuid4().hex}"
    allowed_collections = (namespace, f"{namespace}_entities")
    with TemporaryDirectory(prefix="order-demo-mem0-history-") as temp:
        os.environ["MEM0_DIR"] = temp
        from mem0 import Memory

        probe_base = args.embedding_base_url or settings.embedding.url.rsplit("/embeddings", 1)[0]
        control = MilvusClient(uri=settings.policy.milvus_uri, token=settings.policy.milvus_token, timeout=10)
        try:
            print(f"Milvus {control.get_server_version(timeout=10)}, mem0ai {version('mem0ai')}, pymilvus {version('pymilvus')}")
            if any(control.has_collection(name, timeout=10) for name in allowed_collections):
                raise RuntimeError("isolated collection is already in use")
            try:
                config = {
                    "vector_store": {"provider": "milvus", "config": {
                        "url": settings.policy.milvus_uri, "token": settings.policy.milvus_token,
                        "collection_name": namespace, "embedding_model_dims": 1024,
                    }},
                    "embedder": {"provider": "openai", "config": {
                        "model": settings.embedding.model, "openai_base_url": probe_base,
                        "api_key": "unused-local-probe",
                    }},
                    "llm": {"provider": "openai", "config": {
                        "model": "unused-local-probe", "openai_base_url": "http://127.0.0.1:1/v1",
                        "api_key": "unused-local-probe",
                    }},
                    "history_db_path": str(Path(temp) / "history.db"),
                }
                create_collection = MilvusClient.create_collection

                def create_with_strong(client, collection_name, *args, **kwargs):
                    if collection_name in allowed_collections:
                        kwargs["consistency_level"] = "Strong"
                    return create_collection(client, collection_name, *args, **kwargs)

                collection_setup = (patch.object(MilvusClient, "create_collection", create_with_strong)
                                    if args.strong_consistency else nullcontext())
                with ExitStack() as resources:
                    with collection_setup:
                        memory = resources.enter_context(Memory.from_config(config))
                        resources.callback(memory.vector_store.client.close)
                        resources.callback(memory.llm.client.close)
                        resources.callback(memory.embedding_model.client.close)
                        reader = resources.enter_context(Memory.from_config({
                            **config, "history_db_path": str(Path(temp) / "reader-history.db"),
                        }))
                        resources.callback(reader.vector_store.client.close)
                        resources.callback(reader.llm.client.close)
                        resources.callback(reader.embedding_model.client.close)
                    effective = control.describe_collection(namespace, timeout=10)["consistency_level"]
                    print(f"Collection consistency: {effective}")
                    embedding = memory.embedding_model.embed("brief", "add")
                    assert len(embedding) == 1024, "embedding dimensions"
                    print("Embedding: configured service, 1024 dimensions")
                    verify(memory, reader)
            finally:
                for name in allowed_collections:
                    if control.has_collection(name, timeout=10):
                        control.drop_collection(name, timeout=10)
                assert not any(control.has_collection(name, timeout=10) for name in allowed_collections)
                print("Isolated collections cleaned")
        finally:
            control.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        reason = error.args[0] if isinstance(error, AssertionError) and error.args else ""
        print(type(error).__name__, getattr(error, "status_code", ""), reason, file=sys.stderr)
        raise SystemExit(1) from None
