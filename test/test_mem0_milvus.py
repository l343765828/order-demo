import json
from unittest.mock import Mock
from types import SimpleNamespace

import httpx2
import pytest

from config import EmbeddingConfig, PolicyConfig, QwenConfig
from config.limits import PolicyLimits
from implementations.refund.mem0_order_preferences import Mem0OrderPreferences
from interfaces.refund.order_preference import OrderPreferenceStorageError
from model.refund.flow import ExchangeMessage
from model.refund.status import ConversationRole
from utils import mem0_milvus, milvus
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
    monkeypatch.setattr(milvus, "MilvusClient", connect)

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
            extraction_prompt="测试提取规则",
        ):
            pytest.fail("failed Mem0 startup did not stop CLI")
    for component in components.values():
        component.client.close.assert_called_once_with()


def test_mem0_model_requests_use_only_configured_endpoints(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-router-key")
    monkeypatch.setenv("OPENROUTER_API_BASE", "https://router.invalid/api/v1")
    monkeypatch.setenv("OPENAI_ORG_ID", "fixture-organization")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "fixture-project")
    monkeypatch.setattr(milvus, "MilvusClient", Mock(return_value=Mock()))
    monkeypatch.setattr(mem0_milvus.TimedMem0Milvus, "create_col", Mock())
    requests = []

    def respond(_client, request):
        requests.append(request)
        if request.url.path.endswith("/chat/completions"):
            payload = {"id": "fixture", "object": "chat.completion", "created": 0, "model": "chat",
                       "choices": [{"index": 0, "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": "OK"}}]}
        else:
            payload = {"object": "list", "model": "embed", "usage": {"prompt_tokens": 1, "total_tokens": 1},
                       "data": [{"index": 0, "object": "embedding", "embedding": [1.0]}]}
        return httpx2.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx2.Client, "_send_single_request", respond)
    url = "http://embedding.test/custom/encode?version=2"
    with open_mem0_client(
        vector=PolicyConfig(milvus_uri="http://milvus.test", milvus_token="fixture"),
        embedding=EmbeddingConfig(url=url, model="embed", timeout=3),
        qwen=QwenConfig(base_url="http://model.test/v1", model="chat", max_completion_tokens=10, timeout=4),
        dimensions=1, collection="isolated", history_path=tmp_path / "history.sqlite",
        extraction_prompt="测试提取规则",
    ) as memory:
        assert memory.llm.generate_response([{"role": "user", "content": "Ping"}]) == "OK"
        assert memory.embedding_model.embed("Ping") == [1.0]
    assert [str(request.url) for request in requests] == ["http://model.test/v1/chat/completions", url]
    assert [request.extensions["timeout"]["read"] for request in requests] == [4, 3]
    for request in requests:
        assert not {"authorization", "openai-organization", "openai-project"} & set(request.headers)


@pytest.mark.parametrize("content,valid_empty", [
    ('{"memory":[]}', True),
    ('```json\n{"memory":[]}\n```', True),
    ('{"unexpected":[]}', False),
    ('{"memory":[{}]}', False),
    ('cannot decode', False),
])
def test_mem0_extraction_distinguishes_empty_from_invalid_model_output(monkeypatch, tmp_path, content, valid_empty):
    monkeypatch.setattr(milvus, "MilvusClient", Mock(return_value=Mock()))
    monkeypatch.setattr(mem0_milvus.TimedMem0Milvus, "create_col", Mock())
    monkeypatch.setattr(mem0_milvus.TimedMem0Milvus, "search", Mock(return_value=[]))
    requests = []

    def respond(_client, request):
        requests.append(request)
        return httpx2.Response(200, json={
            "id": "fixture", "object": "chat.completion", "created": 0, "model": "chat",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
        }, request=request)

    monkeypatch.setattr(httpx2.Client, "_send_single_request", respond)
    with open_mem0_client(
        vector=PolicyConfig(milvus_uri="http://milvus.test", milvus_token="fixture"),
        embedding=EmbeddingConfig(url="http://embedding.test/encode", model="embed", timeout=3),
        qwen=QwenConfig(base_url="http://model.test/v1", model="chat", max_completion_tokens=10, timeout=4),
        dimensions=1, collection="isolated", history_path=tmp_path / "history.sqlite",
        extraction_prompt="测试提取规则",
    ) as memory:
        monkeypatch.setattr(memory.embedding_model, "embed", Mock(return_value=[1.0]))
        store = Mem0OrderPreferences(memory, Mock())
        exchange = [ExchangeMessage(role=ConversationRole.USER, content="测试消息")]
        if valid_empty:
            assert store.extract("consumer", exchange) == []
        else:
            with pytest.raises(OrderPreferenceStorageError, match="候选提取不可用"):
                store.extract("consumer", exchange)

    assert len(requests) == 1
    assert json.loads(requests[0].content)["messages"][0] == {"role": "system", "content": "测试提取规则"}
