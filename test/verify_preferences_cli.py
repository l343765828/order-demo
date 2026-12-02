"""在真实 Qwen、MySQL 和独立 MCP 进程验证旧详略下线。"""

import argparse
import json
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import pymysql
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver

from launch_with_config import CaptureEvent, application_command

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import load_config
from config.demo import CONSUMER_ID
from order_mysql_fixture import isolated_order_preferences
from utils.mysql import connection_config


def run(module, config, *args, code=0):
    launcher = ROOT / "test" / "launch_with_config.py"
    result = subprocess.run([sys.executable, "-X", "utf8", str(launcher), module, str(config), *args],
                            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=180)
    events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    assert result.returncode == code, (module, result.returncode, events)
    return result.stdout, events, result.stderr


def exercise(db, config, evidence):
    plain = "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。"
    retired = "订单状态答复详略功能已下线。查单会按默认顺序展示完整订单事实。"
    orders = "查一下 DEMO-1001"
    old_habit = "我平时喜欢简短的回答"
    old_question = "以后查单也用简短格式吗？"
    fixture_history = [("user", old_habit), ("assistant", old_question)]
    legacy_sessions = [str(uuid4()), str(uuid4())]
    histories = {sid: fixture_history.copy() for sid in legacy_sessions}
    saver = PyMySQLSaver(db)

    with db.cursor() as cur:
        cur.execute("INSERT INTO consumer_preferences VALUES (%s, 'response_detail', 'brief', UTC_TIMESTAMP(6))",
                    (CONSUMER_ID,))
        for sid in legacy_sessions:
            cur.execute("INSERT INTO conversation_sessions VALUES (%s, %s, UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))",
                        (sid, CONSUMER_ID))
            cur.executemany("INSERT INTO conversation_messages VALUES (%s, %s, %s, %s, UTC_TIMESTAMP(6))",
                            [(sid, index, role, content) for index, (role, content) in enumerate(fixture_history, 1)])
            cur.execute("INSERT INTO conversation_preference_follow_ups VALUES (%s, 2, 'confirmation', 'brief', NULL)",
                        (sid,))
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {
            "history": [{"role": "user", "content": old_habit}],
            "trace_id": "legacy-turn", "refund_source": None, "reply": old_question,
            "business_text": old_habit, "status_order_id": None, "response_detail": "brief",
            "intent_failed": False, "status_number_required": False,
        }
        checkpoint["channel_versions"] = {name: saver.get_next_version(None, None)
                                          for name in checkpoint["channel_values"]}
        saver.put({"configurable": {"thread_id": legacy_sessions[0], "checkpoint_ns": ""}}, checkpoint,
                  {"source": "loop", "step": 1, "parents": {}}, checkpoint["channel_versions"])
        tables = ("consumer_preferences", "conversation_preference_follow_ups", "orders", "refunds", "refund_dispatches")

        def snapshot():
            result = {}
            for table in tables:
                cur.execute(f"SELECT * FROM {table} ORDER BY 1, 2")
                result[table] = cur.fetchall()
            return result

        before = snapshot()
        evidence["legacy_fixture"] = {
            "stored_detail": before["consumer_preferences"][0][2],
            "sessions": legacy_sessions, "history": fixture_history, "follow_up_stage": "confirmation",
            "checkpoint_channels": list(checkpoint["channel_values"]),
        }

        def turn(message, expected, *, session=None):
            args = ("--session", session) if session else ()
            output, events, _ = run("cli", config, "--capture-intent-model", *args, "--message", message)
            session_line, reply = output.rstrip("\n").split("\n", 1)
            sid = session_line.removeprefix("会话：")
            loaded = next(event for event in events if event["event"] == "session_loaded")
            evidence["turns"].append({
                "session_id": sid, "host_pid": loaded["pid"], "restored_checkpoint": loaded["checkpoint"],
                "message": message, "reply": reply,
                "model_responses": [{key: e[key] for key in ("raw", "valid")}
                                    for e in events if e["event"] == CaptureEvent.INTENT.value],
                "decisions": [e["decision"] for e in events if e["event"] == "intent"],
                "failures": [{key: e[key] for key in ("event", "node", "error_type") if key in e}
                             for e in events if e["event"] in {"node_failed", "plan_rejected", "observation_rejected"}],
            })
            print(f"{message} => {reply.replace(chr(10), ' / ')}", flush=True)
            assert not any(e["event"] in {"preference_result", "preference_recognition"} for e in events)
            assert reply.startswith(expected), (message, reply, expected)
            assert snapshot() == before
            histories.setdefault(sid, []).extend((("user", message), ("assistant", reply)))
            return sid, reply

        for message in (orders, f"{orders}，这次请详细回答。", f"{orders}，这回说一句话就好。",
                        f"{orders}，顺便请记住以后简短回答。"):
            _, reply = turn(message, plain)
            assert reply == plain
        _, reply = turn(orders, plain, session=legacy_sessions[0])
        assert reply == plain
        assert evidence["turns"][-1]["restored_checkpoint"]

        session, _ = turn("是", retired, session=legacy_sessions[1])
        for message in ("查看我的长期偏好", "请记住以后详细回答", "请把我的长期偏好改为详细回答",
                        "请删除我的答复详略偏好"):
            turn(message, retired, session=session)
        turn("能退吗？", "请提供要咨询资格的演示订单编号。", session=session)
        _, qualification = turn("是 DEMO-1001，谢谢。", plain, session=session)
        assert "本轮仅解释资格" in qualification
        turn(orders, plain, session=session)
        pending, _ = turn("查一下订单", "请提供一个要查询的演示订单编号。")
        turn("是", "请提供一个要查询的演示订单编号。", session=pending)
        _, reply = turn("我的订单号是 DEMO-1001，这次请详细回答。", plain, session=pending)
        assert reply == plain
        for sid, history in histories.items():
            config_key = {"configurable": {"thread_id": sid}}
            before_history = saver.get_tuple(config_key)
            output, loaded, _ = run("cli", config, "--session", sid, "--history")
            assert [e["event"] for e in loaded] == ["session_loaded"]
            assert loaded[0]["checkpoint"] and loaded[0]["messages"] == len(history)
            assert saver.get_tuple(config_key).checkpoint["id"] == before_history.checkpoint["id"]
            assert output == f"会话：{sid}\n" + "".join(f"{role}：{content}\n" for role, content in history)

        help_text, _, _ = run("cli", config, "--help")
        assert "查单按默认顺序展示完整订单事实" in help_text
        evidence["cli_help"] = help_text
        evidence["verified_history_messages"] = sum(map(len, histories.values()))
        evidence["legacy_rows_and_business_records_unchanged"] = snapshot() == before


def verify(source, evidence):
    settings = load_config(source)
    evidence["model"] = settings.qwen.model
    name = f"order_demo_retire_detail_{uuid4().hex[:16]}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["mysql"]["database"] = name
    payload["mcp"] = {"url": f"http://127.0.0.1:{port}/mcp", "port": port, "read_token": secrets.token_urlsafe(32)}
    payload.pop("refund_policy_events_dir", None)

    with tempfile.TemporaryDirectory(prefix="order-demo-retire-detail-") as directory:
        config = Path(directory) / "settings.json"
        server_config = Path(directory) / "mcp.json"
        server_config.write_text(json.dumps({key: value for key, value in payload.items() if key != "policy"}),
                                 encoding="utf-8")
        with (isolated_order_preferences(payload, name),
              pymysql.connect(autocommit=True, **connection_config(settings.mysql)) as db, db.cursor() as cur):
            config.write_text(json.dumps(payload), encoding="utf-8")
            cur.execute("SELECT VERSION()")
            evidence["mysql"] = cur.fetchone()[0]
            print(f"SELECT VERSION(): {evidence['mysql']}", flush=True)
            cur.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
            try:
                db.select_db(name)
                run("manage", config, "init")
                run("manage", config, "seed")
                run("cli", config, "--init-checkpoints")
                with tempfile.TemporaryFile() as log, subprocess.Popen(
                    application_command("mcp_service.server", server_config), cwd=ROOT, stderr=log,
                ) as server:
                    try:
                        deadline = time.monotonic() + 15
                        while time.monotonic() < deadline:
                            assert server.poll() is None
                            try:
                                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                                    break
                            except OSError:
                                time.sleep(0.1)
                        else:
                            raise TimeoutError("isolated MCP server did not start")
                        exercise(db, config, evidence)
                    finally:
                        if server.poll() is None:
                            if sys.platform == "win32":
                                subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"],
                                               check=True, capture_output=True, timeout=15)
                            else:
                                server.terminate()
                            server.wait(timeout=15)
                    log.seek(0)
                    events = [json.loads(line) for line in log.read().decode("utf-8").splitlines() if line.startswith("{")]
                    order_events = [item for item in events if item["event"] == "mcp_get_order"]
                    assert len(order_events) == 8, order_events
                    mcp_pid, = {item["pid"] for item in order_events}
                    assert mcp_pid not in {turn["host_pid"] for turn in evidence["turns"]}
                    evidence["mcp_pid"] = mcp_pid
                    assert not any(item["event"] == "mcp_submit_mock_refund" for item in events)
                    evidence["mcp_order_reads"] = len(order_events)
                    evidence["mcp_refund_writes"] = 0
            finally:
                cur.execute(f"DROP DATABASE `{name}`")
                cur.execute("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s", (name,))
                assert cur.fetchone()[0] == 0
                evidence["isolated_db_removed"] = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    report = {"python": sys.version.split()[0], "versions": {name: version(name) for name in (
        "sqlalchemy", "pymysql", "langgraph", "langgraph-checkpoint-mysql", "deepagents", "mcp", "langchain-openai",
    )}, "turns": []}
    try:
        verify(args.config, report)
    finally:
        args.evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
