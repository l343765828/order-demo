"""以隔离的实际订单会话测量记忆池容量和正常退出时间。"""

import argparse
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Thread
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pymilvus import MilvusClient

from config import load_config
from config.limits import ExecutorPool, OrderPreferenceLimits, PolicyLimits
from launch_with_config import application_command
from model.refund.order_preference import OrderPreferenceEvent
from order_mysql_fixture import isolated_order_database, order_mcp_process
from utils.managed_executors import ExecutorEvent


BURSTS = (
    ("查一下 DEMO-1001", "以后查到订单未发货时，把发货状态放在订单号后第一项。",
     "以后遇到尚未发货的订单，先在订单编号后告诉我发货状态。",
     "下次和以后查到订单还没发货时，都紧接订单号展示发货状态。", "查看我的查单顺序偏好。"),
    ("查询 DEMO-1001 的状态。", "以后查到订单未发货时，把发货状态放在订单号后第一项。",
     "帮我查一下 DEMO-1004。", "之后每次查到未发货的订单，都先在订单号后显示发货状态。"),
)


def measure(path, messages):
    events, seen, replies = Queue(), [], []
    with subprocess.Popen(application_command("cli", path), cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", text=True) as process:
        def read_events():
            for line in process.stderr:
                if not line.startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    events.put({"event": "invalid_event"})
                    continue
                seen.append(event)
                events.put(event)
            events.put(None)

        reader = Thread(target=read_events)
        output = Thread(target=lambda: replies.extend(process.stdout))
        reader.start()
        output.start()
        turn_seconds = []
        try:
            for message in messages:
                sent = perf_counter()
                process.stdin.write(f"{message}\n")
                process.stdin.flush()
                while True:
                    event = events.get(timeout=180)
                    assert event is not None, ("CLI 未完成当前轮", process.poll(),
                                               [row["event"] for row in seen[-8:]])
                    assert event["event"] != "invalid_event", "JSON 事件无法解析"
                    if event["event"] == "turn_completed":
                        turn_seconds.append(round(perf_counter() - sent, 3))
                        break
            closing = perf_counter()
            process.stdin.close()
            assert process.wait(timeout=180) == 0, "CLI 正常关闭失败"
            exit_seconds = round(perf_counter() - closing, 3)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            reader.join(10)
            output.join(10)

    selected = {event.value for event in ExecutorEvent}
    submitted = [event for event in seen if event["event"] == ExecutorEvent.SUBMISSION.value]
    finished = [event for event in seen if event["event"] == ExecutorEvent.FINISHED.value]
    assert submitted, "实际对话未安排偏好任务"
    assert {event["task_id"] for event in submitted if event["result"] == "accepted"} == {
        event["task_id"] for event in finished
    }, "正常关闭未排空已受理任务"
    return {
        "messages": messages, "turn_seconds": turn_seconds, "exit_seconds": exit_seconds,
        "accepted": len(finished), "rejected": len(submitted) - len(finished),
        "activated": sum(event["event"] == OrderPreferenceEvent.ACTIVATED.value for event in seen),
        "events": [event for event in seen if event["event"] in selected],
    }


def verify(development, services, capacities, evidence):
    runtime = load_config(services, require_order_preferences=True)
    assert runtime.policy is not None
    evidence.update(model=runtime.qwen.model, embedding=runtime.embedding.model, workers=1, runs=[])
    with isolated_order_database(development) as (path, cursor), order_mcp_process(path):
        cursor.execute("SELECT VERSION()")
        evidence["mysql"] = cursor.fetchone()[0]
        init = subprocess.run(application_command("cli", path, "--init-checkpoints"), cwd=ROOT,
                              capture_output=True, timeout=30)
        assert init.returncode == 0, "无法初始化隔离 checkpoint"
        payload = json.loads(services.read_text(encoding="utf-8-sig"))
        payload.update(json.loads(path.read_text(encoding="utf-8")))
        payload.pop("refund_policy_events_dir", None)
        payload["qwen"] = runtime.qwen.model_dump()
        control = MilvusClient(uri=runtime.policy.milvus_uri, token=runtime.policy.milvus_token,
                               timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS)
        try:
            evidence["milvus"] = control.get_server_version(timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS)
            for capacity in capacities:
                for index, messages in enumerate(BURSTS, start=1):
                    prefix = f"order_executor_{uuid4().hex}"
                    payload["order_preference_collection_prefix"] = prefix
                    payload["executors"] = {ExecutorPool.MEMORY.value: {"max_workers": 1, "queue_capacity": capacity}}
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    try:
                        print(f"测量等待容量 {capacity}，对话 {index}", flush=True)
                        row = measure(path, messages)
                        evidence["runs"].append({"queue_capacity": capacity, "dialogue": index, **row})
                        print({key: row[key] for key in ("accepted", "rejected", "activated", "exit_seconds")},
                              flush=True)
                    finally:
                        timeout = PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS
                        for suffix in (OrderPreferenceLimits.CANDIDATE_COLLECTION_SUFFIX,
                                       OrderPreferenceLimits.ACTIVE_COLLECTION_SUFFIX):
                            for name in (f"{prefix}{suffix}", f"{prefix}{suffix}_entities"):
                                if control.has_collection(name, timeout=timeout):
                                    control.drop_collection(name, timeout=timeout)
                                assert not control.has_collection(name, timeout=timeout)
        finally:
            control.close()
    evidence["isolated_resources_removed"] = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--services-config", type=Path, default=ROOT / "config/local.json")
    parser.add_argument("--capacities", type=int, nargs="+", default=[0, 1])
    parser.add_argument("--evidence", type=Path, required=True)
    options = parser.parse_args()
    report = {}
    try:
        verify(options.config, options.services_config, options.capacities, report)
    except Exception as error:
        report["error_type"] = type(error).__name__
        raise
    finally:
        options.evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
