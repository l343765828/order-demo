import json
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
        "qwen": {"base_url": "http://qwen.test:8000/v1", "model": " qwen-test ",
                 "max_completion_tokens": 123, "timeout": 42},
        "policy": {"milvus_uri": "http://db:19530", "milvus_token": "fixture-token"},
        "embedding": {"url": "http://embed.test:9000/custom/encode", "model": " encode-test ", "timeout": 7},
        "reranker": {"url": "https://rank.test:8443/custom/rank", "model": " rank-test ", "timeout": 13},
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
    config = load_config(DEFAULT_PATH, require_order_preferences=True)
    assert config.policy is not None
    assert config.embedding is not None
    assert config.reranker is not None
    assert config.order_preference_collection_prefix == "order_demo_order_response_v1"
    assert config.executors["memory"].max_workers == 1
    shipped = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
    assert shipped["mysql"]["database"] == config.mysql.database
    assert shipped["policy"]["catalog_database"] == config.policy.catalog_database
    assert shipped["policy"]["milvus_collection"] == config.policy.milvus_collection


@pytest.mark.parametrize("section,field,value", [
    ("mcp", "url", "invalid-url"),
    ("mcp", "port", 65536),
    ("mysql", "host", "  "),
    ("mysql", "database", "  "),
    ("mysql", "database", "a" * 65),
    ("policy", "catalog_database", "db "),
    ("policy", "milvus_collection", "my collection"),
])
def test_cli_reports_invalid_connection_field_before_opening_mysql(
    settings, config_file, monkeypatch, capsys, section, field, value,
):
    import cli

    settings[section][field] = value
    path = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", "--message", "查一下 DEMO-1001"])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(path, **kwargs))
    mysql = Mock(side_effect=AssertionError("不应尝试连接 MySQL"))
    monkeypatch.setattr(cli, "open_mysql_checkpointer", mysql)

    assert cli.main() == 1
    assert f"{section}.{field}" in capsys.readouterr().err
    mysql.assert_not_called()


def test_loads_config_for_commands_without_dialogue(settings, config_file):
    for section in ("policy", "embedding", "reranker", "order_preference_collection_prefix"):
        settings.pop(section)
    config = load_config(config_file(settings))
    assert config.mysql.host == "db"
    assert config.mcp.read_token == "x" * 32
    assert config.policy is config.embedding is config.reranker is None


@pytest.mark.parametrize("prefix", [None, "", " ", False, True, 123, "1demo", "demo-preference", "偏好", "a" * 97])
def test_invalid_preference_collection_prefix_reports_the_field(settings, config_file, prefix):
    settings["order_preference_collection_prefix"] = prefix
    with pytest.raises(ValueError, match="order_preference_collection_prefix"):
        load_config(config_file(settings))


@pytest.mark.parametrize("uri", ["http://", "db", "http://db:65536", "http://some db:19530",
                                 "http://db:\t19530"])
def test_dialogue_config_rejects_invalid_milvus_address(settings, config_file, uri):
    settings["policy"]["milvus_uri"] = uri
    with pytest.raises(ValueError, match=r"policy\.milvus_uri"):
        load_config(config_file(settings), require_order_preferences=True)


@pytest.mark.parametrize("args", [[], ["--message", "查一下 DEMO-1001"]])
@pytest.mark.parametrize("field", ["policy", "policy.milvus_uri", "policy.milvus_token", "embedding",
                                  "embedding.model", "order_preference_collection_prefix", "executors.memory"])
def test_dialogue_cli_reports_missing_config_before_mysql(settings, config_file, monkeypatch, capsys, args, field):
    import cli

    section, _, key = field.partition(".")
    if key:
        del settings[section][key]
    else:
        del settings[section]
    path = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", *args])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(path, **kwargs))
    mysql = Mock(side_effect=AssertionError("不应尝试连接 MySQL"))
    monkeypatch.setattr(cli, "open_mysql_checkpointer", mysql)

    assert cli.main() != 0
    result = capsys.readouterr()
    assert field in result.err
    assert not result.out
    mysql.assert_not_called()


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


def test_rejects_removed_qwen_api_key(settings, config_file):
    settings["qwen"]["api_key"] = "legacy-test-value"
    with pytest.raises(ValueError, match="无法加载配置"):
        load_config(config_file(settings))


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


@pytest.mark.parametrize("args", [[], ["--message", "查一下 DEMO-1001"]])
@pytest.mark.parametrize(("path", "value"), [
    ("executors", None), ("executors.memory", False),
    ("executors.memory.max_workers", None), ("executors.memory.max_workers", True),
    ("executors.memory.max_workers", 0), ("executors.memory.max_workers", "1"),
    ("executors.memory.queue_capacity", None), ("executors.memory.queue_capacity", -1),
    ("executors.memory.queue_capacity", 1.0), ("executors.memory.unexpected", "private-value"),
    ("embedding.timeout", "7"),
])
def test_invalid_dialogue_config_reports_field_before_mysql(settings, config_file, monkeypatch, capsys, args, path, value):
    import cli

    *parents, field = path.split(".")
    section = settings
    for parent in parents:
        section = section[parent]
    if value is None and parents:
        del section[field]
    else:
        section[field] = value
    file = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", *args])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(file, **kwargs))
    mysql = Mock(side_effect=AssertionError("不应尝试连接 MySQL"))
    monkeypatch.setattr(cli, "open_mysql_checkpointer", mysql)

    assert cli.main() != 0
    assert path in (diagnostic := capsys.readouterr().err)
    assert "private-value" not in diagnostic
    mysql.assert_not_called()


@pytest.mark.parametrize("args", [["--init-checkpoints"], ["--history", "--session", "existing"]])
def test_maintenance_modes_without_memory_config_do_not_open_the_pool(settings, config_file, monkeypatch, args):
    import cli

    del settings["executors"]
    del settings["order_preference_collection_prefix"]
    file = config_file(settings)
    monkeypatch.setattr(sys, "argv", ["cli.py", *args])
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: load_config(file, **kwargs))
    saver = Mock()
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: nullcontext(saver))
    monkeypatch.setattr(cli, "create_mysql_engine", lambda _: Mock())
    pool = Mock(side_effect=AssertionError("维护命令不应启动池"))
    mem0 = Mock(side_effect=AssertionError("维护命令不应打开 Mem0"))
    run = Mock(return_value=0)
    monkeypatch.setattr(cli, "ExecutorManager", pool)
    monkeypatch.setattr(cli, "open_order_preference_store", mem0)
    monkeypatch.setattr(cli, "run_cli", run)

    assert cli.main() == 0
    pool.assert_not_called()
    mem0.assert_not_called()
    if "--init-checkpoints" in args:
        saver.setup.assert_called_once()
        run.assert_not_called()
    else:
        assert run.call_args.kwargs["preferences"] is None
        assert run.call_args.kwargs["preference_scheduler"] is None


@pytest.mark.parametrize("section", ["embedding", "reranker"])
def test_policy_requires_both_model_sections(settings, config_file, section):
    del settings[section]
    with pytest.raises(ValueError, match="无法加载配置"):
        load_config(config_file(settings))


@pytest.mark.parametrize(("section", "field"), [
    ("qwen", "base_url"), ("qwen", "model"), ("qwen", "max_completion_tokens"), ("qwen", "timeout"),
    ("embedding", "url"), ("embedding", "model"), ("embedding", "timeout"),
    ("reranker", "url"), ("reranker", "model"), ("reranker", "timeout"),
])
def test_every_model_field_is_required(settings, config_file, section, field):
    del settings[section][field]
    with pytest.raises(ValueError, match="无法加载配置"):
        load_config(config_file(settings))


@pytest.mark.parametrize(("section", "field", "invalid"), [
    ("qwen", "base_url", "ftp://qwen.test/v1"),
    ("embedding", "url", "http://"),
    ("reranker", "url", "http:rank.test"),
    ("reranker", "url", "https://rank.test:65536/rank"),
    ("embedding", "url", r"http://embed.test\encode"),
    ("reranker", "url", "https://rank.test/custom/\x00rank"),
    ("qwen", "model", "  "),
    ("embedding", "model", 123),
    ("reranker", "model", ""),
    ("qwen", "max_completion_tokens", 0),
    ("qwen", "max_completion_tokens", "123"),
    ("qwen", "timeout", True),
    ("embedding", "timeout", 0),
    ("reranker", "timeout", 1.5),
])
def test_provided_models_are_validated_even_without_policy(settings, config_file, section, field, invalid):
    del settings["policy"]
    settings[section][field] = invalid
    with pytest.raises(ValueError, match="无法加载配置"):
        load_config(config_file(settings))


@pytest.mark.parametrize("section", ["embedding", "reranker"])
def test_optional_model_section_cannot_be_null(settings, config_file, section):
    del settings["policy"]
    settings[section] = None
    with pytest.raises(ValueError, match="无法加载配置"):
        load_config(config_file(settings))


@pytest.mark.parametrize(("section", "field"), [
    ("qwen", "extra"), ("embedding", "extra"), ("reranker", "extra"), ("policy", "model_base"),
])
def test_unknown_and_removed_fields_are_rejected_without_exposing_values(settings, config_file, section, field):
    settings[section][field] = "fixture-private-value"
    with pytest.raises(ValueError, match="无法加载配置") as error:
        load_config(config_file(settings))
    assert "fixture-private-value" not in str(error.value)
    assert "fixture-password" not in str(error.value)
    assert error.value.__suppress_context__


def test_invalid_policy_connection_is_rejected_without_exposing_credentials(settings, config_file):
    settings["policy"]["milvus_uri"] = " "
    with pytest.raises(ValueError, match="无法加载配置") as error:
        load_config(config_file(settings))
    assert "fixture-token" not in str(error.value)


def test_qwen_url_cannot_supply_implicit_http_credentials(settings, config_file):
    settings["qwen"]["base_url"] = "http://fixture:fixture-private-value@qwen.test/v1"
    with pytest.raises(ValueError, match="无法加载配置") as error:
        load_config(config_file(settings))
    assert "fixture-private-value" not in str(error.value)
