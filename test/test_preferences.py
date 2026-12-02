import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import TypeAdapter, ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import load_config
from implementations.refund.host import run_cli
from implementations.refund import host
from model.orders.query import OrderQueryResult
from model.refund.flow import InvestigationPlan, OrderToolEvent
from model.refund.preference import PreferenceCommand
from utils.qwen_client import create_qwen_client


@pytest.fixture
def host_cli(capsys):
    saver = InMemorySaver()
    histories = {"session": []}

    def open_session(session, _consumer):
        messages = histories.setdefault(session, [])

        def append(message):
            messages.append(message)
            return len(messages)

        return nullcontext(SimpleNamespace(session_id=session, history=lambda: list(messages), append=append))

    conversations = SimpleNamespace(open=open_session)
    settings = load_config()

    def run(message):
        def unexpected(_request):
            pytest.fail("本地意图测试不应请求真实模型")

        args = SimpleNamespace(session="session", message=message, history=False)
        with httpx.Client(transport=httpx.MockTransport(unexpected)) as http:
            assert run_cli(args, saver, create_qwen_client(settings.qwen, http_client=http),
                           settings=settings, conversations=conversations,
                           dispatches=Mock()) == 0
        return capsys.readouterr().out

    return run, histories["session"]


def test_retired_detail_does_not_change_order_reply(host_cli, monkeypatch):
    run, _ = host_cli

    def decide(schema, _prompt):
        if schema is InvestigationPlan:
            return schema.model_validate({"steps": [{"step_id": "order", "kind": "inspect_order",
                "order_id": "DEMO-1001", "depends_on": [], "completion": "获取本人订单状态"}]})
        return schema(intent="order_question", order_id="DEMO-1001", order_goal="status", order_id_status="extracted",
                      order_id_evidence="DEMO-1001", continues_eligibility_question=False)

    def investigate(step, trace, _emit, **_kwargs):
        return OrderToolEvent(event_id="result", trace_id=trace, model_tool_call_id="tool", order_id=step.order_id,
                              result=OrderQueryResult.model_validate({
            "status": "found", "order": {"order_id": "DEMO-1001", "payment_status": "paid",
                "shipping_status": "unshipped", "refund_status": "not_refunded", "paid_amount_fen": 19900},
        }))

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", investigate)
    expected = "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。"
    assert run("查一下 DEMO-1001，这次请详细回答。") == f"会话：session\n{expected}\n"
    assert run("查一下 DEMO-1001") == f"会话：session\n{expected}\n"


def test_retired_detail_cannot_be_managed_or_confirmed(host_cli, monkeypatch):
    run, _ = host_cli

    def decide(schema, _prompt):
        return schema(intent="memory_request", order_id=None, order_goal=None, order_id_status="missing",
                      order_id_evidence=None, continues_eligibility_question=False)

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    messages = ["查看我的长期偏好", "请记住以后简短回答", "请把我的长期偏好改为详细回答",
                "请删除我的答复详略偏好", "我平时喜欢简短的回答", "是"]
    for message in messages:
        assert "订单状态答复详略功能已下线" in run(message)


@pytest.mark.parametrize("query", ["查一下订单", "查一下订单，我平时喜欢简短回答"])
def test_retired_detail_preserves_status_number_follow_up(host_cli, monkeypatch, query):
    run, _ = host_cli

    def decide(schema, _prompt):
        if schema is InvestigationPlan:
            return schema.model_validate({"steps": [{"step_id": "order", "kind": "inspect_order",
                "order_id": "DEMO-1001", "depends_on": [], "completion": "获取本人订单状态"}]})
        return schema(intent="order_question", order_id=None, order_goal="status", order_id_status="missing",
                      order_id_evidence=None, continues_eligibility_question=False)

    def investigate(step, trace, _emit, **_kwargs):
        return OrderToolEvent(event_id="result", trace_id=trace, model_tool_call_id="tool", order_id=step.order_id,
                              result=OrderQueryResult(status="unavailable"))

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", investigate)
    assert "请提供一个要查询的演示订单编号。" in run(query)
    assert "请提供一个要查询的演示订单编号。" in run("是")
    assert "未找到可操作的订单。" in run("我的订单号是 DEMO-1001，这次请详细回答。")


@pytest.mark.parametrize("command", [
    {"action": "list", "consumer_id": "DEMO-USER-02"},
    {"action": "list", "value": "brief"},
    {"action": "delete", "key": "response_detail", "value": "brief"},
    {"action": "set", "key": "refund_amount", "value": "brief"},
    {"action": "set", "key": "response_detail", "value": "custom"},
])
def test_preference_contract_rejects_identity_and_uncontrolled_fields(command):
    with pytest.raises(ValidationError):
        TypeAdapter(PreferenceCommand).validate_python(command)
