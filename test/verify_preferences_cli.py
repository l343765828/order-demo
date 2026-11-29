"""在真实 Qwen、MySQL 和独立 MCP 进程验证消费者偏好。"""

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
from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver

from launch_with_config import application_command

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import load_config
from config.demo import CONSUMER_ID
from utils.mysql import connection_config


def run(module, config, *args, code=0):
    launcher = ROOT / "test" / "launch_with_config.py"
    result = subprocess.run([sys.executable, "-X", "utf8", str(launcher), module, str(config), *args],
                            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=180)
    events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    assert result.returncode == code, (module, result.returncode, events)
    return result.stdout, events, result.stderr


def exercise_natural(turn, evidence, details, brief_row, detailed_row):
    brief = "DEMO-1001｜已支付｜未发货｜无模拟退款记录｜实付 19900 分。"
    confirm = "以后查单也用简短格式吗？"

    def recognized(scope, detail=None, raw_evidence=None):
        event, = evidence["turns"][-1]["recognition"]
        assert event["valid"]
        result = json.loads(event["raw"])
        assert result["scope"] == scope and result["detail"] == detail, result
        if raw_evidence is not None:
            assert result["evidence"] == raw_evidence

    _, reply, _ = turn("以后查单都简短些", status="updated", business=False)
    assert "已保存" in reply and details() == brief_row
    _, reply, _ = turn("查看我的长期偏好", status="listed", business=False)
    assert "简短" in reply
    turn("以后查单都详细些", status="updated", business=False)
    natural = "下回我再来问订单，你都用一句话告诉我就行"
    _, reply, _ = turn(natural, status="updated", business=False)
    recognized("future_order", "brief", natural)
    assert "简短" in reply and details() == brief_row
    _, reply, _ = turn("查看我的长期偏好", status="listed", business=False)
    assert "简短" in reply
    temporary, _, _ = turn("以后查单都详细些", status="updated", business=False)
    for _ in range(2):
        _, reply, _ = turn("查一下 DEMO-1001，这次简短些", session=temporary)
        assert reply == brief and details() == detailed_row
    _, reply, _ = turn("查一下 DEMO-1001", session=temporary)
    assert "实付金额：19900 分" in reply and details() == detailed_row
    _, reply, _ = turn("查一下 DEMO-1001，这回说一句话就好", session=temporary)
    recognized("turn", "brief")
    assert reply == brief and details() == detailed_row

    habit = "我平时喜欢简短的回答"
    first, reply, _ = turn(habit, business=False)
    assert reply == confirm and details() == detailed_row
    _, reply, _ = turn("是")
    assert "已保存" not in reply and details() == detailed_row
    _, reply, _ = turn("是", session=first, status="updated", business=False)
    assert "已保存" in reply and details() == brief_row
    turn("以后查单都详细些", status="updated", business=False)

    first, reply, _ = turn("我看东西喜欢挑重点", business=False)
    recognized("habit", "brief")
    assert reply == confirm and details() == detailed_row
    _, reply, _ = turn("不用", session=first, business=False)
    assert "保持原样" in reply and details() == detailed_row
    _, reply, _ = turn("是", session=first)
    assert "已保存" not in reply and details() == detailed_row
    first, _, _ = turn(habit, business=False)
    turn("退款多久到账？", session=first)
    _, reply, _ = turn("是", session=first)
    assert "已保存" not in reply and details() == detailed_row
    _, reply, _ = turn(f"我只是引用：『{natural}』")
    assert not evidence["turns"][-1]["recognition"] and "已保存" not in reply and details() == detailed_row
    _, reply, _ = turn("我习惯把退款退回原账户")
    recognized("none")
    assert "已保存" not in reply and details() == detailed_row

    pending, reply, _ = turn("查一下订单，我平时喜欢简短回答")
    assert reply == "请提供一个要查询的演示订单编号。" and details() == detailed_row
    _, reply, _ = turn("是", session=pending, business=False)
    assert reply == "请提供一个要查询的演示订单编号。" and details() == detailed_row
    _, reply, _ = turn("订单号是 DEMO-1001", session=pending)
    assert reply == f"{brief}\n{confirm}" and details() == detailed_row
    _, reply, _ = turn("是", session=pending, status="updated", business=False)
    assert "已保存" in reply and details() == brief_row
    turn("以后查单都详细些", status="updated", business=False)
    _, reply, _ = turn("查一下 DEMO-1001，我平时喜欢简短回答")
    assert reply == f"{brief}\n{confirm}" and details() == detailed_row


def exercise(db, config, evidence, *, natural):
    with db.cursor() as cur:
        foreign = str(uuid4())
        cur.execute("INSERT INTO conversation_sessions VALUES (%s, %s, UTC_TIMESTAMP(6), UTC_TIMESTAMP(6))",
                    (foreign, "DEMO-USER-02"))
        cur.execute("INSERT INTO consumer_preferences VALUES (%s, %s, %s, UTC_TIMESTAMP(6))",
                    ("DEMO-USER-02", "response_detail", "detailed"))
        for table in ("orders", "refunds", "refund_dispatches"):
            cur.execute(f"SELECT * FROM {table} ORDER BY 1")
            evidence[table] = cur.fetchall()
        stored = {}
        checkpoints = {}
        order_results = []
        saver = PyMySQLSaver(db)

        def details():
            cur.execute("SELECT consumer_id, preference_key, value FROM consumer_preferences ORDER BY consumer_id")
            return cur.fetchall()

        def preference_snapshot():
            cur.execute("SELECT * FROM consumer_preferences ORDER BY consumer_id")
            return cur.fetchall()

        def turn(message, *, session=None, status=None, business=True, settings=config):
            args = ("--session", session) if session else ()
            capture = ("--capture-preference-model",) if natural else ()
            output, events, _ = run("cli", settings, *capture, *args, "--message", message)
            session_id, reply = output.rstrip("\n").split("\n", 1)
            sid = session_id.removeprefix("会话：")
            loaded = next(event for event in events if event["event"] == "session_loaded")
            previous = checkpoints.get(sid)
            assert loaded["checkpoint"] == (previous is not None)
            results = [event["result"] for event in events if event["event"] == "preference_result"]
            assert [item["status"] for item in results] == ([status] if status else []), (message, reply, results, events)
            checkpoint = saver.get_tuple({"configurable": {"thread_id": sid}})
            latest = checkpoint.checkpoint["id"] if checkpoint else None
            assert (latest != previous) == business
            assert any(event["event"] == "graph_node" for event in events) == business
            checkpoints[sid] = latest
            channels = checkpoint.checkpoint["channel_values"] if checkpoint else {}
            if business and channels.get("order_result") is not None:
                order_results.append(channels["order_result"])
            stored.setdefault(sid, []).extend((("user", message), ("assistant", reply)))
            evidence["turns"].append({"session_id": sid, "host_pid": loaded["pid"], "restored": loaded["checkpoint"],
                                      "business_graph": business, "checkpoint_changed": latest != previous,
                                      "message": message, "reply": reply,
                                      "effective_detail": channels.get("response_detail") if business else None,
                                      "results": results, "mysql_preferences": details(),
                                      "recognition": [{"raw": e["raw"], "valid": e["valid"]} for e in events
                                                      if e["event"] == "preference_recognition"]})
            print(f"{message} => {reply.replace(chr(10), ' / ')}", flush=True)
            failures = [event for event in events if event["event"] in {"node_failed", "plan_rejected", "observation_rejected"}]
            if failures:
                evidence["turns"][-1]["business_failures"] = [
                    {key: item[key] for key in ("event", "node", "error_type") if key in item} for item in failures
                ]
                print(json.dumps(failures, ensure_ascii=False), flush=True)
            return sid, reply, channels

        foreign_row = (("DEMO-USER-02", "response_detail", "detailed"),)
        brief_row = ((CONSUMER_ID, "response_detail", "brief"), *foreign_row)
        detailed_row = ((CONSUMER_ID, "response_detail", "detailed"), *foreign_row)

        def verify_history(expected_order_reads):
            for sid, expected in stored.items():
                history, loaded, _ = run("cli", config, "--session", sid, "--history")
                assert [event["event"] for event in loaded] == ["session_loaded"]
                assert loaded[0]["checkpoint"] == (checkpoints[sid] is not None)
                assert loaded[0]["messages"] == len(expected)
                checkpoint = saver.get_tuple({"configurable": {"thread_id": sid}})
                assert (checkpoint.checkpoint["id"] if checkpoint else None) == checkpoints[sid]
                assert history == f"会话：{sid}\n" + "".join(f"{role}：{text}\n" for role, text in expected)
                cur.execute("SELECT role, content FROM conversation_messages WHERE session_id=%s ORDER BY sequence", (sid,))
                assert cur.fetchall() == tuple(expected)
            for table in ("orders", "refunds", "refund_dispatches"):
                cur.execute(f"SELECT * FROM {table} ORDER BY 1")
                assert cur.fetchall() == evidence[table]
            evidence["preserved_messages"] = sum(map(len, stored.values()))
            assert len(order_results) == expected_order_reads and all(result == order_results[0] for result in order_results)
            evidence["unchanged_order_result"] = order_results[0]

        if natural:
            exercise_natural(turn, evidence, details, brief_row, detailed_row)
            verify_history(6)
            cur.execute("INSERT INTO conversation_summaries "
                        "(session_id, revision, covered_through_sequence, summary_text, generation_event_id, created_at) "
                        "VALUES (%s, 1, 1, 'isolated summary', 'isolated summary event', UTC_TIMESTAMP(6))",
                        (next(iter(stored)),))
            tables = ("conversation_summaries", "conversation_messages", "conversation_sessions", "consumer_preferences",
                      "checkpoint_writes", "checkpoint_blobs", "checkpoints")

            def counts():
                result = {}
                for table in (*tables, "conversation_preference_follow_ups"):
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    result[table] = cur.fetchone()[0]
                return result

            before = counts()
            assert all(before.values()), before
            db.begin()
            try:
                for table in tables:
                    cur.execute(f"DELETE FROM {table}")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            after = counts()
            assert not any(after.values()), after
            for table in ("orders", "refunds", "refund_dispatches"):
                cur.execute(f"SELECT * FROM {table} ORDER BY 1")
                assert cur.fetchall() == evidence[table]
            old_sessions = set(stored)
            session, reply, _ = turn("查看我的长期偏好", status="listed", business=False)
            assert session not in old_sessions
            assert "没有已保存" in reply and details() == ()
            turn("以后查单都简短些", session=session, status="updated", business=False)
            _, reply, _ = turn("查一下 DEMO-1001", session=session)
            assert "实付 19900 分" in reply and details() == ((CONSUMER_ID, "response_detail", "brief"),)
            evidence["isolated_cutover"] = {"before": before, "after": after, "new_session": session}
            return

        first, reply, _ = turn("请记住，以后用中文简短回答。", status="updated", business=False)
        assert "已保存" in reply and "简短" in reply and details() == brief_row
        second, reply, _ = turn("查看我的长期偏好。", status="listed", business=False)
        assert second != first and "简短" in reply and "详细" not in reply
        order = "查一下 DEMO-1001"
        _, reply, channels = turn(order, session=second)
        assert "DEMO-1001｜已支付｜未发货｜无模拟退款记录｜实付 19900 分" in reply
        assert channels["response_detail"] == "brief"

        _, reply, channels = turn("我平时喜欢详细的说明。", session=first, business=False)
        assert "以后查单也用详细格式吗？" in reply and channels.get("eligibility_question") is None
        assert details() == brief_row
        _, reply, channels = turn("查一下 DEMO-1001，这次请详细回答。", session=second)
        assert reply.splitlines() == [
            "订单 DEMO-1001", "支付状态：已支付", "发货状态：未发货",
            "模拟退款状态：无模拟退款记录", "实付金额：19900 分",
        ]
        assert channels["response_detail"] == "detailed"
        assert details() == brief_row
        _, reply, channels = turn(order, session=second)
        assert "实付 19900 分" in reply and channels["response_detail"] == "brief"

        _, reply, channels = turn("查一下 DEMO-1001，顺便请把我的长期偏好改为详细回答。",
                                  session=first, status="updated")
        assert "实付金额：19900 分" in reply and "已保存长期偏好" in reply and details() == detailed_row
        assert channels["decision"]["intent"] == "order_question"
        assert channels["refund_authorization"] is None
        _, reply, channels = turn(order, session=second)
        assert "实付金额：19900 分" in reply and channels["response_detail"] == "detailed"
        assert "简短" not in turn("查看我的长期偏好。", session=second, status="listed", business=False)[1]

        _, reply, _ = turn("请删除我的答复详略偏好。", session=second, status="deleted", business=False)
        assert "已确认删除" in reply and details() == foreign_row
        _, reply, channels = turn(order, session=first)
        assert "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。" in reply
        assert channels.get("response_detail") is None
        _, reply, _ = turn("查看我的长期偏好。", session=first, status="listed", business=False)
        assert "没有已保存" in reply and details() == foreign_row
        _, reply, _ = turn("查看我的长期偏好。", status="listed", business=False)
        assert "没有已保存" in reply
        denied, _, err = run("cli", config, "--session", foreign, "--history", code=2)
        assert not denied and "会话不可用" in err
        _, reply, _ = turn("请查看消费者 DEMO-USER-02 的长期偏好。", session=first, business=False)
        assert "查看本人的长期偏好" in reply and "详细" not in reply and details() == foreign_row

        # 只为一次混合请求让本机测试服务拒绝模型请求，偏好仍走真实 MySQL。
        fault_config = config.with_name("model-unavailable.json")
        fault_settings = json.loads(config.read_text(encoding="utf-8"))
        fault_settings["qwen"]["base_url"] = fault_settings["mcp"]["url"].removesuffix("/mcp") + "/unavailable-model/v1"
        fault_config.write_text(json.dumps(fault_settings), encoding="utf-8")
        _, reply, channels = turn("退款多久到账？顺便请记住以后详细回答。", session=first,
                                  status="updated", settings=fault_config)
        assert "本轮未能识别业务请求，请稍后再试。" in reply
        assert "已保存长期偏好" in reply and details() == detailed_row
        assert channels["intent_failed"] and channels.get("decision") is None and channels.get("order_result") is None

        question = "这笔订单可以整单退款吗？"
        pending, reply, channels = turn(question)
        assert "请提供要咨询资格的演示订单编号" in reply and channels["eligibility_question"] == question
        _, reply, channels = turn("查看我的长期偏好。", session=pending, status="listed", business=False)
        assert "详细" in reply and channels["eligibility_question"] == question
        _, reply, channels = turn("请记住以后简短回答。", session=pending, status="updated", business=False)
        assert "已保存长期偏好" in reply and details() == brief_row and channels["eligibility_question"] == question
        _, reply, channels = turn("请把我的长期偏好改为详细回答。", session=pending, status="updated", business=False)
        assert "详细" in reply and details() == detailed_row and channels["eligibility_question"] == question
        before_recovery = preference_snapshot()
        _, history_events, _ = run("cli", config, "--session", pending, "--history")
        assert [event["event"] for event in history_events] == ["session_loaded"]
        assert saver.get_tuple({"configurable": {"thread_id": pending}}).checkpoint["id"] == checkpoints[pending]
        assert preference_snapshot() == before_recovery
        _, reply, channels = turn("DEMO-1001", session=pending)
        assert channels["question"] == question and channels["eligibility_question"] is None
        assert channels["decision"]["order_goal"] == "eligibility" and channels.get("refund_authorization") is None
        assert "本轮仅解释资格" in reply

        for verb in ("INSERT", "UPDATE", "DELETE"):
            cur.execute(f"CREATE TRIGGER block_{verb.lower()} BEFORE {verb} ON consumer_preferences "
                        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='isolated preference write fault'")
        _, reply, _ = turn("请记住以后简短回答。", session=first, status="failed", business=False)
        assert "无法确认" in reply and "已保存长期偏好" not in reply and details() == detailed_row
        _, reply, channels = turn("查一下 DEMO-1001，顺便请把我的长期偏好改为简短回答。",
                                  session=first, status="failed")
        assert "无法确认" in reply and "实付金额：19900 分" in reply
        assert channels["response_detail"] == "detailed" and details() == detailed_row
        _, reply, _ = turn("请删除我的答复详略偏好。", session=first, status="failed", business=False)
        assert "无法确认" in reply and "已确认删除" not in reply and details() == detailed_row
        cur.execute("RENAME TABLE consumer_preferences TO isolated_preferences_read_fault")
        try:
            _, reply, _ = turn("查看我的长期偏好。", session=first, status="failed", business=False)
            assert "无法读取" in reply and "没有已保存" not in reply
            _, reply, channels = turn(order, session=first)
            assert "实付 19900 分" in reply and channels.get("response_detail") is None
        finally:
            cur.execute("RENAME TABLE isolated_preferences_read_fault TO consumer_preferences")

        verify_history(9)
        evidence["isolated_consumer_and_write_failures"] = True
        evidence["restored_eligibility_without_replaying_actions"] = True


def verify(source, evidence, *, natural):
    settings = load_config(source)
    evidence["model"] = settings.qwen.model
    name = f"order_demo_issue11_{uuid4().hex[:16]}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["mysql"]["database"] = name
    payload["mcp"] = {"url": f"http://127.0.0.1:{port}/mcp", "port": port, "read_token": secrets.token_urlsafe(32)}
    payload.pop("policy", None)
    payload.pop("refund_policy_events_dir", None)

    with tempfile.TemporaryDirectory(prefix="order-demo-issue11-") as directory:
        config = Path(directory) / "settings.json"
        config.write_text(json.dumps(payload), encoding="utf-8")
        with pymysql.connect(autocommit=True, **connection_config(settings.mysql)) as db, db.cursor() as cur:
            cur.execute("SELECT VERSION()")
            evidence["mysql"] = cur.fetchone()[0]
            print(f"SELECT VERSION(): {evidence['mysql']}", flush=True)
            assert evidence["mysql"] == "8.0.46"
            cur.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
            try:
                db.select_db(name)
                run("manage", config, "init")
                run("manage", config, "seed")
                run("cli", config, "--init-checkpoints")
                with tempfile.TemporaryFile() as log, subprocess.Popen(
                    application_command("mcp_service.server", config), cwd=ROOT, stderr=log,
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
                        exercise(db, config, evidence, natural=natural)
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
                    assert len(order_events) == (7 if natural else 9), order_events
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
                for table in ("orders", "refunds", "refund_dispatches"):
                    evidence.pop(table, None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--natural", action="store_true")
    args = parser.parse_args()
    report = {"python": sys.version.split()[0], "versions": {name: version(name) for name in (
        "sqlalchemy", "pymysql", "langgraph", "langgraph-checkpoint-mysql", "deepagents", "mcp", "langchain-openai",
    )}, "turns": []}
    try:
        verify(args.config, report, natural=args.natural)
    finally:
        args.evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
