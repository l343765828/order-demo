import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

import manage


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("command, config_path", [("seed", None), ("reset", Path("development.json"))])
def test_data_commands_dispose_engine_after_success_or_failure(monkeypatch, capsys, fail, command, config_path):
    mysql = object()
    engine = Mock()
    load_config = Mock(return_value=SimpleNamespace(mysql=mysql))
    create_engine = Mock(return_value=engine)
    service = Mock()
    seed_service = Mock(return_value=service)
    operation = getattr(service, command)
    if fail:
        operation.side_effect = SQLAlchemyError("private database error")
    config_args = ["--config", str(config_path)] if config_path else []
    monkeypatch.setattr(sys, "argv", ["manage.py", *config_args, command])
    monkeypatch.setattr(manage, "load_config", load_config)
    monkeypatch.setattr(manage, "create_mysql_engine", create_engine)
    monkeypatch.setattr(manage, "MySQLSeedService", seed_service)

    if fail:
        with pytest.raises(SystemExit) as error:
            manage.main()
        assert error.value.code == 1
        output = capsys.readouterr()
        assert not output.out
        assert "private database error" not in output.err
    else:
        manage.main()
        assert capsys.readouterr().out == f"{command} completed\n"

    load_config.assert_called_once_with(config_path)
    create_engine.assert_called_once_with(mysql)
    seed_service.assert_called_once_with(engine)
    operation.assert_called_once_with()
    engine.dispose.assert_called_once_with()


def test_init_uses_the_independent_administration_connection(monkeypatch, capsys):
    mysql = object()
    initialize = Mock()
    create_engine = Mock()
    monkeypatch.setattr(sys, "argv", ["manage.py", "init"])
    monkeypatch.setattr(manage, "load_config", lambda _path: SimpleNamespace(mysql=mysql))
    monkeypatch.setattr(manage, "initialize_demo_database", initialize)
    monkeypatch.setattr(manage, "create_mysql_engine", create_engine)

    manage.main()
    assert capsys.readouterr().out == "init completed\n"
    initialize.assert_called_once_with(mysql)
    create_engine.assert_not_called()


def test_init_renders_orders_table_and_foreign_keys_from_shared_name(monkeypatch):
    from config import MySQLConfig
    from config.limits import RefundTables
    from implementations.refund import demo_data

    mysql = MySQLConfig('db', 3306, 'demo', 'sample', 'isolated')
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(RefundTables, 'ORDERS', 'isolated_orders')
    monkeypatch.setattr(demo_data, 'mysql_connection', lambda *_, **__: nullcontext(connection))
    monkeypatch.setattr(manage, 'load_config', lambda _: SimpleNamespace(mysql=mysql))
    monkeypatch.setattr(sys, 'argv', ['manage.py', 'init'])

    manage.main()
    connection.select_db.assert_called_once_with('isolated')
    statements = [call.args[0].strip() for call in cursor.execute.call_args_list]
    assert any(statement.startswith('CREATE TABLE IF NOT EXISTS isolated_orders (') for statement in statements)
    assert sum('REFERENCES isolated_orders(order_id)' in statement for statement in statements) == 2


def test_reset_requires_explicit_database_config(monkeypatch, capsys):
    load_config = Mock(side_effect=AssertionError('reset without --config must not load the default database'))
    monkeypatch.setattr(manage, 'load_config', load_config)
    monkeypatch.setattr(sys, 'argv', ['manage.py', 'reset'])

    with pytest.raises(SystemExit) as error:
        manage.main()

    assert error.value.code == 2
    assert '--config' in capsys.readouterr().err


def test_seed_reports_invalid_config_before_opening_mysql(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'mysql': {'host': '\t', 'port': 3306, 'user': 'test',
                                         'password': 'fixture-private-password'}}), encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['manage.py', '--config', str(path), 'seed'])
    create_engine = Mock()
    monkeypatch.setattr(manage, 'create_mysql_engine', create_engine)

    with pytest.raises(SystemExit) as error:
        manage.main()

    assert error.value.code == 1
    assert 'mysql.host' in (diagnostic := capsys.readouterr().err)
    assert 'fixture-private-password' not in diagnostic
    create_engine.assert_not_called()
