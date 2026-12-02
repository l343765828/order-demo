from unittest.mock import Mock
from types import SimpleNamespace

import pytest

from config import EmbeddingConfig, PolicyConfig, QwenConfig
from config.limits import PolicyLimits
from utils import mem0_milvus
from utils.mem0_client import open_mem0_client


@pytest.mark.parametrize("creation_fails", [False, True])
def test_initialization_already_bounds_schema_and_internal_index_rpc(monkeypatch, creation_fails):
    client = Mock()
    handler = client._get_connection.return_value
    clock = handler.alloc_timestamp
    clock.side_effect = TimeoutError if creation_fails else None
    calls = {name: getattr(client, name) for name in ("search", "upsert", "has_collection", "describe_collection",
                                                       "create_collection")}
    connect = Mock(return_value=client)
    monkeypatch.setattr(mem0_milvus, "MilvusClient", connect)

    def create(store, *, collection_name, vector_size, metric_type):
        store.client.has_collection(collection_name)
        store.client.describe_collection(collection_name)
        store.client.create_collection(collection_name)
        handler.alloc_timestamp(context=None)

    monkeypatch.setattr(mem0_milvus.TimedMem0Milvus, "create_col", create)
    options = dict(url="http://milvus.test", token="fixture", collection_name="isolated", embedding_model_dims=64,
                   metric_type="COSINE", db_name="")
    if creation_fails:
        with pytest.raises(TimeoutError):
            mem0_milvus.TimedMem0Milvus(**options)
        client.close.assert_called_once_with()
    else:
        store = mem0_milvus.TimedMem0Milvus(**options)
        store.client.search("isolated")
        store.client.upsert("isolated")
        calls["search"].assert_called_once_with("isolated", timeout=PolicyLimits.MILVUS_SEARCH_TIMEOUT_SECONDS)
        calls["upsert"].assert_called_once_with("isolated", timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)

    assert connect.call_args.kwargs["dedicated"] is True
    assert connect.call_args.kwargs["timeout"] == PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS
    calls["has_collection"].assert_called_once_with("isolated", timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS)
    calls["describe_collection"].assert_called_once_with("isolated", timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS)
    calls["create_collection"].assert_called_once_with("isolated", timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)
    clock.assert_called_once_with(context=None, timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)


def test_partial_mem0_initialization_closes_existing_clients(monkeypatch, tmp_path):
    from mem0 import Memory

    components = {name: SimpleNamespace(client=Mock()) for name in ("embedding_model", "vector_store", "llm")}

    def fail_after_opening_clients(memory, config):
        for name, component in components.items():
            setattr(memory, name, component)
        raise OSError("fixture SQLite cannot be opened")

    monkeypatch.setattr(Memory, "__init__", fail_after_opening_clients)
    with pytest.raises(OSError, match="SQLite"):
        with open_mem0_client(
            vector=PolicyConfig(milvus_uri="http://milvus.test", milvus_token="fixture"),
            embedding=EmbeddingConfig(url="http://embedding.test/v1/embeddings", model="embed", timeout=3),
            qwen=QwenConfig(base_url="http://model.test/v1", model="test", max_completion_tokens=10, timeout=3),
            dimensions=64, collection="isolated", history_path=tmp_path / "history.sqlite",
        ):
            pytest.fail("failed Mem0 startup did not stop CLI")
    for component in components.values():
        component.client.close.assert_called_once_with()
