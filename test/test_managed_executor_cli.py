import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from queue import Queue
from threading import Event, Lock, Thread
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cli
from config import ExecutorConfig, load_config
from config.demo import CONSUMER_ID, DemoSeed
from config.limits import ConnectionLimits, ExecutorPool
from implementations.refund.decision import QwenDecider
from implementations.refund.mem0_order_preferences import Mem0OrderPreferences
from implementations.refund.order_preferences import OrderPreferences
from model.refund.order_preference import OrderPreferenceEvent
from utils import managed_executors
from utils.events import log_event


AUTH = "以后查到订单未发货时，把发货状态放在订单号后第一项。"
VIEW = "查看我的查单顺序偏好。"
ACK = "我了解你的订单状态答复顺序要求。"
OLD = "原来已生效的查单顺序。"
OTHER = "另一位消费者已生效的查单顺序。"
EMPTY = "尚未设置订单状态答复顺序偏好。"


class ActiveVectors:
    def __init__(self, path):
        self.path = path
        self.fail_publish = False

    def rows(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def save(self, rows):
        self.path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    def add(self, text, *, user_id, infer, metadata):
        rows = self.rows()
        identifier = f"active-{len(rows) + 1}"
        row = {"id": identifier, "memory": text, "user_id": user_id, "metadata": metadata}
        rows[identifier] = row
        self.save(rows)
        return {"results": [row]}

    def update(self, identifier, *, text, metadata):
        rows = self.rows()
        if text is not None:
            if self.fail_publish:
                self.fail_publish = False
                raise TimeoutError("fixture publish failure")
            rows[identifier]["memory"] = text
        rows[identifier]["metadata"].update(metadata)
        self.save(rows)

    def get(self, identifier):
        return self.rows().get(identifier)

    def get_all(self, *, filters):
        return {"results": [row for row in self.rows().values() if row["user_id"] == filters["user_id"]]}


class Conversations:
    def __init__(self):
        self.sessions = {}
        self.revision = 0
        self.lock = Lock()

    def create(self, consumer):
        return f"session-{len(self.sessions) + 1}"

    def open(self, session, consumer):
        messages = self.sessions.setdefault(session, [])

        def append(message, **kwargs):
            messages.append(message)
            self.revision += 1
            return len(messages)

        return nullcontext(SimpleNamespace(session_id=session, history=lambda: list(messages), append=append,
                                           order_preference_revision=lambda _: f"{self.revision:04d}",
                                           order_preference_follow_up=lambda _: None))

    @contextmanager
    def order_preference_lock(self, consumer):
        with self.lock:
            yield True


def model_decision(self, schema, prompt):
    match schema.__name__:
        case "OrderPreferenceIntent" | "OrderPreferenceConversationIntent":
            message = json.loads(prompt.rsplit("\n", 1)[-1])[-1]["content"]
            return schema(explicit_quote=message if message.startswith(AUTH) else None, context_quote=None,
                          temporary_first=None, unsupported_or_private=False)
        case "OrderPreferenceManagementIntent":
            return schema.model_validate({"action": "view", "quote": VIEW})
        case "OrderPreferenceApplicability":
            return schema.model_validate({"when_unshipped": "always", "when_shipped": "never",
                                          "unshipped_condition_quote": "未发货", "other_fact_quote": None})
        case "OrderPreferenceReview":
            return schema.model_validate({"same_scenario": True, "same_exceptions": True, "same_position": True,
                                          "candidate_first_after_order_id": "shipping_status"})
        case _:
            raise AssertionError(schema)


@contextmanager
def cli_boundaries(active, extract, *, consumer=CONSUMER_ID):
    closed = []
    conversations = Conversations()
    store = Mem0OrderPreferences(SimpleNamespace(add=extract), active)

    @contextmanager
    def resource(value, name):
        try:
            yield value
        finally:
            closed.append(name)

    engine = SimpleNamespace(dispose=lambda: closed.append("engine"))
    lock_engine = SimpleNamespace(dispose=lambda: closed.append("lock_engine"))

    def mysql_engine(_, *, read_timeout_seconds=ConnectionLimits.MYSQL_READ_SECONDS):
        if read_timeout_seconds == ConnectionLimits.MYSQL_READ_SECONDS:
            return engine
        assert read_timeout_seconds > ConnectionLimits.MYSQL_ORDER_PREFERENCE_LOCK_WAIT_SECONDS
        return lock_engine

    @contextmanager
    def http_client():
        with httpx.Client(trust_env=False) as client:
            yield client
        assert client.is_closed
        closed.append("http")

    def config(**options):
        settings = load_config(**options)
        return replace(settings, executors={ExecutorPool.MEMORY.value: ExecutorConfig(max_workers=1, queue_capacity=1)})

    with ExitStack() as patches:
        for name, boundary in {
            "CONSUMER_ID": consumer,
            "open_mysql_checkpointer": lambda *_args, **_kwargs: resource(InMemorySaver(), "checkpoint"),
            "create_mysql_engine": mysql_engine,
            "MySQLConversationService": lambda _: conversations,
            "open_order_preference_store": lambda _: resource(store, "mem0"),
            "load_config": config,
        }.items():
            patches.enter_context(patch.object(cli, name, boundary))
        patches.enter_context(patch.object(cli.qwen_client, "open_qwen_http_client", http_client))
        patches.enter_context(patch.object(QwenDecider, "__call__", model_decision))
        yield store, closed


def candidate(messages):
    return {"results": [{"id": "candidate", "memory": messages[-1]["content"]}]}


def events(captured):
    return [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]


@pytest.mark.parametrize("original", [OLD, None])
def test_full_queue_keeps_current_value_and_newest_authorization_blocks_older_work(tmp_path, monkeypatch, capsys, original):
    active = ActiveVectors(tmp_path / "active.json")
    entered, release = Event(), Event()
    asked = []
    a, filler, b = (f"{AUTH}（{marker}）" for marker in "甲乙丙")

    def extract(messages, **kwargs):
        text = messages[-1]["content"]
        asked.append(text)
        if text == a:
            entered.set()
            assert release.wait(15)
        return candidate(messages)

    with cli_boundaries(active, extract) as (store, _):
        if original:
            assert store.publish(CONSUMER_ID, original, revision="0000")

        def next_message(_):
            message = next(inputs)
            if message == filler:
                assert entered.wait(15)
            if message is None:
                release.set()
                raise EOFError
            return message

        inputs = iter((a, filler, b, VIEW, None))
        monkeypatch.setattr("builtins.input", next_message)
        monkeypatch.setattr(sys, "argv", ["cli.py"])
        try:
            assert cli.main() == 0
        finally:
            release.set()
        captured = capsys.readouterr()
        assert captured.out.count(ACK) == 3
        assert (original or EMPTY) in captured.out
        recorded = events(captured)
        completed = [row for row in recorded if row["event"] == "turn_completed"]
        rejected = [row for row in recorded if row["event"] == OrderPreferenceEvent.TASK_REJECTED.value]
        assert [(row["session_id"], row["trace_id"], row["reason"]) for row in rejected] == [
            (completed[2]["session_id"], completed[2]["trace_id"], "full"),
        ]
        assert not any(row["event"] == OrderPreferenceEvent.ACTIVATED.value for row in recorded)
        assert asked == [a, filler]
        assert not any(text in captured.err for text in (a, filler, b, "订单未发货"))

        monkeypatch.setattr(sys, "argv", ["cli.py", "--message", VIEW])
        assert cli.main() == 0
        assert capsys.readouterr().out.splitlines()[-1] == (original or EMPTY)
        assert asked == [a, filler]


@pytest.mark.parametrize("message_mode", [False, True])
def test_normal_cli_exit_prints_reply_then_drains_before_releasing_dependencies(tmp_path, monkeypatch, capsys, message_mode):
    active = ActiveVectors(tmp_path / "active.json")
    entered, release, exiting = Event(), Event(), Event()

    def extract(messages, **kwargs):
        entered.set()
        assert release.wait(15)
        assert closed == []
        return candidate(messages)

    with cli_boundaries(active, extract) as (store, closed), ThreadPoolExecutor(max_workers=1) as caller:
        if not message_mode:
            inputs = iter((AUTH, None))

            def next_message(_):
                text = next(inputs)
                if text is None:
                    exiting.set()
                    raise EOFError
                return text

            monkeypatch.setattr("builtins.input", next_message)
        monkeypatch.setattr(sys, "argv", ["cli.py", "--message", AUTH] if message_mode else ["cli.py"])
        running = caller.submit(cli.main)
        try:
            assert entered.wait(15)
            if not message_mode:
                assert exiting.wait(15)
            assert ACK in capsys.readouterr().out
            assert not running.done()
            assert not closed
        finally:
            release.set()
        assert running.result(15) == 0
        assert [record.text for record in store.list_current(CONSUMER_ID)] == [AUTH]
        assert closed == ["lock_engine", "http", "mem0", "engine", "checkpoint"]


def test_run_with_publication_failure_preserves_current_then_next_turn_can_publish(tmp_path, monkeypatch, capsys):
    active = ActiveVectors(tmp_path / "active.json")
    finished = Event()

    def observe(event, **fields):
        log_event(event, **fields)
        if event == "executor_task_finished":
            finished.set()

    messages = iter((AUTH, VIEW, AUTH, None))

    def next_message(_):
        message = next(messages)
        if message is None:
            raise EOFError
        if message == VIEW:
            assert finished.wait(15)
        return message

    monkeypatch.setattr(managed_executors, "log_event", observe)
    monkeypatch.setattr("builtins.input", next_message)
    monkeypatch.setattr(sys, "argv", ["cli.py"])
    with cli_boundaries(active, lambda messages, **_: candidate(messages)) as (store, _):
        assert store.publish(CONSUMER_ID, OLD, revision="0000")
        active.fail_publish = True
        assert cli.main() == 0
        captured = capsys.readouterr()
        assert captured.out.splitlines()[-3:] == [ACK, OLD, ACK]
        outcomes = [row for row in events(captured) if row["event"] in (
            OrderPreferenceEvent.FAILED.value, OrderPreferenceEvent.ACTIVATED.value,
        )]
        assert [row["event"] for row in outcomes] == [
            OrderPreferenceEvent.FAILED.value, OrderPreferenceEvent.ACTIVATED.value,
        ]
        assert outcomes[0]["stage"] == "publication"
        assert [record.text for record in store.list_current(CONSUMER_ID)] == [AUTH]


def test_killed_cli_does_not_replay_running_or_queued_work_after_restart(tmp_path):
    path = tmp_path / "active.json"
    store = Mem0OrderPreferences(None, ActiveVectors(path))
    assert store.publish(CONSUMER_ID, OLD, revision="0000")
    assert store.publish(DemoSeed.OTHER_CONSUMER_ID, OTHER, revision="0000")

    worker = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--fixture-child", str(path)]
    queue = Queue()
    with subprocess.Popen([*worker, CONSUMER_ID], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, encoding="utf-8", text=True) as process:
        def observe():
            for line in process.stderr:
                if line.startswith("{"):
                    queue.put(json.loads(line))
            queue.put(None)

        reader = Thread(target=observe)
        reader.start()
        buffered = []

        def wait_for(event):
            for row in buffered:
                if row["event"] == event:
                    buffered.remove(row)
                    return row
            while True:
                row = queue.get(timeout=30)
                assert row is not None, "CLI exited before " + event
                if row["event"] == event:
                    return row
                buffered.append(row)

        try:
            process.stdin.write(AUTH + "\n")
            process.stdin.flush()
            first = wait_for("executor_submission")
            assert first["result"] == "accepted"
            assert wait_for("executor_task_started")["task_id"] == first["task_id"]
            wait_for("fixture_extraction_blocked")
            process.stdin.write(AUTH + "（乙）\n")
            process.stdin.flush()
            second = wait_for("executor_submission")
            assert second["result"] == "accepted" and second["task_id"] != first["task_id"]
            assert second["session_id"] != first["session_id"]
        finally:
            if process.poll() is None:
                process.kill()
            assert process.wait(timeout=15) != 0
            reader.join(15)

    remaining = buffered + [queue.get_nowait() for _ in range(queue.qsize())]
    assert not any(row and row["event"] in ("executor_task_started", OrderPreferenceEvent.ACTIVATED.value)
                   for row in remaining)
    for consumer, expected in ((CONSUMER_ID, OLD), (DemoSeed.OTHER_CONSUMER_ID, OTHER)):
        restarted = subprocess.run([*worker, consumer, "--message", VIEW], cwd=ROOT, capture_output=True,
                                   encoding="utf-8", timeout=30)
        assert restarted.returncode == 0, restarted.stderr
        assert restarted.stdout.splitlines()[-1] == expected
        assert "executor_submission" not in restarted.stderr
        assert "fixture_extraction_blocked" not in restarted.stderr


if __name__ == "__main__" and sys.argv[1:2] == ["--fixture-child"]:
    _, _, location, owner, *args = sys.argv

    def blocked(messages, **kwargs):
        log_event("fixture_extraction_blocked")
        Event().wait()

    sys.argv = ["cli.py", *args]
    run_host = cli.run_cli
    with cli_boundaries(ActiveVectors(Path(location)), blocked, consumer=owner) as (store, _):
        if args:
            raise SystemExit(cli.main())

        # 演示 CLI 平时绑定一个消费者。此处让两个独立会话共享同一 CLI 管理的池。
        def run_both(_args, saver, model, **services):
            for consumer in (owner, DemoSeed.OTHER_CONSUMER_ID):
                service = OrderPreferences(store, QwenDecider(model, log_event), consumer,
                                           serialize=services["conversations"].order_preference_lock)
                turn = SimpleNamespace(session=None, message=input(), history=False)
                assert run_host(turn, saver, model, **{
                    **services, "consumer_id": consumer, "preferences": service,
                }) == 0
            return 0

        with patch.object(cli, "run_cli", run_both):
            raise SystemExit(cli.main())
