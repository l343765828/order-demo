import json
import os
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DEFAULT_PATH, load_config


@pytest.fixture
def settings():
    return {
        "mysql": {"host": "db", "port": 3306, "user": "demo", "password": "fixture-password"},
        "mcp": {"url": "http://localhost:8765/mcp", "port": 8765, "read_token": "x" * 32},
        "qwen": {"base_url": "http://qwen.test:8000/v1", "model": "qwen-test",
                 "max_completion_tokens": 123, "timeout": 42},
        "policy": {"milvus_uri": "http://db:19530", "milvus_token": "fixture-token"},
        "embedding": {"url": "http://embed.test:9000/custom/encode", "model": "encode-test", "timeout": 7},
        "reranker": {"url": "https://rank.test:8443/custom/rank", "model": "rank-test", "timeout": 13},
        "order_preference_collection_prefix": "isolated_order_preferences",
        "executors": {"memory": {"max_workers": 1, "queue_capacity": 1}},
    }


@pytest.fixture
def config_file(tmp_path):
    def write(data):
        path = tmp_path / "settings.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path
    return write


def test_loads_complete_model_config(settings, config_file, monkeypatch):
    monkeypatch.setenv("POLICY_MILVUS_URI", "http://wrong:1")
    config = load_config(config_file(settings))
    assert config.policy.milvus_uri == "http://db:19530"
    assert config.mysql.database == config.policy.catalog_database == "order_demo"
    assert config.policy.milvus_collection == "order_demo_refund_policy"
    assert (config.qwen.base_url, config.qwen.model, config.qwen.max_completion_tokens, config.qwen.timeout) == (
        "http://qwen.test:8000/v1", "qwen-test", 123, 42,
    )
    assert (config.embedding.url, config.embedding.model, config.embedding.timeout) == (
        "http://embed.test:9000/custom/encode", "encode-test", 7,
    )
    assert (config.reranker.url, config.reranker.model, config.reranker.timeout) == (
        "https://rank.test:8443/custom/rank", "rank-test", 13,
    )


def test_shipped_config_includes_all_three_models():
    config = load_config(DEFAULT_PATH)
    assert config.policy is not None
    assert config.embedding is not None
    assert config.reranker is not None
    assert config.order_preference_collection_prefix == "order_demo_order_response_v1"
    assert config.executors["memory"].max_workers == 1
    shipped = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    assert shipped["mysql"]["database"] == config.mysql.database
    assert shipped["policy"]["catalog_database"] == config.policy.catalog_database
    assert shipped["policy"]["milvus_collection"] == config.policy.milvus_collection


def test_load_config_preserves_model_name_from_json(settings, config_file):
    settings["qwen"]["model"] = " qwen-test "
    config = load_config(config_file(settings))
    assert config.qwen.model == " qwen-test "


@pytest.mark.parametrize("inherited_telemetry", [None, "true"])
def test_dialogue_cli_disables_telemetry_before_mem0_loads(settings, config_file, tmp_path, inherited_telemetry):
    env = os.environ.copy()
    env["MEM0_DIR"] = str(tmp_path / "mem0")
    if inherited_telemetry is None:
        env.pop("MEM0_TELEMETRY", None)
    else:
        env["MEM0_TELEMETRY"] = inherited_telemetry

    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", """
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
import runpy
import sys

with patch("config.DEFAULT_PATH", Path(sys.argv.pop())), patch(
    "utils.checkpoint.open_mysql_checkpointer", return_value=nullcontext()
):
    with patch("utils.database.create_mysql_engine", return_value=Mock()):
        with patch("utils.milvus.MilvusClient", side_effect=ConnectionError("fixture Milvus unavailable")):
            with patch.object(sys, "argv", ["cli.py"]):
                try:
                    runpy.run_path("cli.py", run_name="__main__")
                except SystemExit as exc:
                    assert exc.code == 1

telemetry = sys.modules["mem0.memory.telemetry"]
assert telemetry.client_telemetry.posthog is None, "CLI imported Mem0 with PostHog enabled"
assert telemetry.MEM0_TELEMETRY is False
assert sys.modules["mem0.memory.main"].MEM0_TELEMETRY is False
""", str(config_file(settings))],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("args", [[], ["--message", "查一下 DEMO-1001"]])
def test_dialogue_cli_reports_mem0_startup_failure_before_receiving_messages(
    settings, config_file, monkeypatch, capsys, args,
):
    import cli
    from implementations.refund import mem0_order_preferences

    path = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", *args])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(path, **kwargs))
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: nullcontext())
    engine = Mock()
    monkeypatch.setattr(cli, "create_mysql_engine", lambda _: engine)
    open_mem0 = Mock(side_effect=ConnectionError("fixture error"))
    monkeypatch.setattr(mem0_order_preferences, "open_mem0_client", open_mem0)
    run = Mock(return_value=0)
    monkeypatch.setattr(cli, "run_cli", run)

    assert cli.main() != 0
    result = capsys.readouterr()
    assert "Mem0 初始化失败" in result.err
    assert not result.out
    run.assert_not_called()
    open_mem0.assert_called_once()
    engine.dispose.assert_called_once()


@pytest.mark.parametrize("args", [[], ["--message", "查一下 DEMO-1001"]])
def test_dialogue_cli_releases_dependencies_if_memory_pool_cannot_start(
    settings, config_file, monkeypatch, capsys, args,
):
    import cli
    from utils import managed_executors

    path = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", *args])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(path, **kwargs))
    closed = []

    @contextmanager
    def resource(name):
        try:
            yield Mock()
        finally:
            closed.append(name)

    engine = Mock()
    engine.dispose.side_effect = lambda: closed.append("engine")
    lock_engine = Mock()
    lock_engine.dispose.side_effect = lambda: closed.append("lock_engine")
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: resource("checkpoint"))
    monkeypatch.setattr(cli, "open_order_preference_store", lambda _: resource("mem0"))
    monkeypatch.setattr(cli, "create_mysql_engine", lambda _, **kwargs: lock_engine if kwargs else engine)
    monkeypatch.setattr(managed_executors, "ThreadPoolExecutor", Mock(side_effect=RuntimeError("fixture")))
    run = Mock(return_value=0)
    monkeypatch.setattr(cli, "run_cli", run)

    assert cli.main() != 0
    result = capsys.readouterr()
    assert "无法启动线程池 memory" in result.err
    assert not result.out
    run.assert_not_called()
    assert closed == ["lock_engine", "mem0", "engine", "checkpoint"]


def test_checkpoint_setup_uses_only_checkpoint_storage(settings, config_file, monkeypatch, capsys):
    import cli

    file = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", "--init-checkpoints"])
    monkeypatch.setattr(cli, "load_config", lambda: load_config(file))
    saver = Mock()
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: nullcontext(saver))
    monkeypatch.setattr(cli, "create_mysql_engine", Mock(side_effect=AssertionError("无需会话连接池")))

    assert cli.main() == 0
    saver.setup.assert_called_once_with()
    assert capsys.readouterr().out == "checkpoint 初始化完成。\n"


def test_history_restores_saved_checkpoint_without_dialogue_dependencies(
    settings, config_file, monkeypatch, capsys,
):
    import cli
    from langgraph.checkpoint.memory import InMemorySaver
    from model.refund.flow import ExchangeMessage, OrderFlowNode
    from utils.checkpoint import thread_config
    from refund_graph_fixture import build_test_graph

    def unexpected(*_args, **_kwargs):
        pytest.fail("历史命令不得执行业务节点或启动对话依赖")

    session_id = "existing"
    message = ExchangeMessage(role="user", content="查一下 DEMO-1001")
    saver = InMemorySaver()
    graph = build_test_graph(unexpected, unexpected, unexpected, saver, search=unexpected)
    graph.update_state(thread_config(session_id), {
        "trace_id": "saved-turn", "history": [message.model_dump(mode="json")], "refund_source": None,
    }, as_node=OrderFlowNode.INTENT.value)
    conversation = Mock(session_id=session_id)
    conversation.history.return_value = [message]
    conversations = Mock()
    conversations.open.return_value = nullcontext(conversation)

    file = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", "--history", "--session", session_id])
    monkeypatch.setattr(cli, "load_config", lambda: load_config(file))
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: nullcontext(saver))
    engine = Mock()
    monkeypatch.setattr(cli, "create_mysql_engine", lambda _: engine)
    monkeypatch.setattr(cli, "MySQLConversationService", lambda _: conversations)
    monkeypatch.setattr(cli.qwen_client, "open_qwen_http_client", unexpected)
    monkeypatch.setattr(cli, "ExecutorManager", unexpected)
    monkeypatch.setattr(cli, "open_order_preference_store", unexpected)
    monkeypatch.setattr(cli, "MySQLRefundDispatchService", unexpected)

    assert cli.main() == 0
    conversations.open.assert_called_once_with(session_id, cli.CONSUMER_ID)
    engine.dispose.assert_called_once_with()
    output = capsys.readouterr()
    assert output.out == "会话：existing\nuser：查一下 DEMO-1001\n"
    [loaded] = [json.loads(line) for line in output.err.splitlines()]
    assert loaded["event"] == "session_loaded"
    assert loaded["trace_id"] == "saved-turn"
    assert loaded["checkpoint"] is True
    assert loaded["messages"] == 1
    assert loaded["pending_nodes"] == ["plan"]
