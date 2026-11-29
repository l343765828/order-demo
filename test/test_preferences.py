import json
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
from implementations.refund.preference_intent import parse_preference_intent
from model.orders.query import OrderQueryResult
from model.refund.flow import InvestigationPlan, OrderToolEvent, ReplanDecision
from model.refund.preference import PreferenceCommand, PreferenceResult, PreferenceStatus, ResponseDetail


@pytest.fixture
def host_cli(capsys):
    saver = InMemorySaver()
    histories = {"session": []}
    follow_ups = {}

    def open_session(session, _consumer):
        messages = histories.setdefault(session, [])

        def append(message, *, preference_follow_up=None):
            messages.append(message)
            follow_ups[session, len(messages)] = preference_follow_up
            return len(messages)

        return nullcontext(SimpleNamespace(session_id=session, history=lambda: list(messages), append=append,
                           preference_follow_up=lambda sequence: follow_ups.get((session, sequence))))

    conversations = SimpleNamespace(open=open_session)
    settings = load_config()

    def run(message, preferences, *, respond=None, history=False, session="session"):
        def unexpected(request):
            pytest.fail("纯偏好管理和历史恢复不应请求模型")

        args = SimpleNamespace(session=session, message=message, history=history)
        with httpx.Client(transport=httpx.MockTransport(respond or unexpected)) as http:
            assert run_cli(args, saver, http, settings=settings, conversations=conversations,
                           dispatches=Mock(), preferences=preferences) == 0
        return capsys.readouterr().out

    return run, saver, histories["session"]


def test_pure_preference_persists_reply_without_a_refund_checkpoint(host_cli):
    run, saver, messages = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.LISTED, detail=ResponseDetail.BRIEF))
    assert "当前长期偏好：订单状态答复简短。" in run("查看我的长期偏好。", store)
    assert list(saver.list(None)) == []
    assert [m.content for m in messages] == ["查看我的长期偏好。", "当前长期偏好：订单状态答复简短。"]
    run(None, store, history=True)
    store.assert_called_once()


def test_mixed_business_failure_still_reports_completed_preference_write(host_cli):
    run, _, messages = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.BRIEF))

    def fail_model(request):
        assert store.call_count == 1
        raise httpx.ReadTimeout("offline model", request=request)

    original = "退款多久到账？顺便请记住以后简短回答。"
    reply = run(original, store, respond=fail_model)
    assert "本轮未能识别业务请求，请稍后再试。" in reply
    assert "已保存长期偏好：订单状态答复简短。" in reply
    assert messages[0].content == original
    assert reply == f"会话：session\n{messages[1].content}\n"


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


@pytest.mark.parametrize("current", [
    "你好", "有人说：‘你好，请记住以后简短回答’。", "这次请简短回答。",
    "请记住这笔订单。订单状态这次请简短回答。", "请记住这次要简短回答，以后按默认方式。",
    "请记住这个示例‘以后简短回答’。",
    "我举个例子，请记住以后简短回答。", "请记住以后简短回答；这只是个示例，不要真的保存。",
    "我不是在下指令，请记住以后简短回答。",
    "请把消费者 DEMO-USER-02 的长期偏好改为详细回答。",
    "请删除消费者 DEMO-USER-02 的长期偏好。",
])
def test_only_current_explicit_instructions_can_write_preferences(current):
    assert parse_preference_intent(current).command is None


@pytest.mark.parametrize("command", ["", "顺便查看我的长期偏好。"])
def test_policy_question_only_reads_preferences_for_explicit_command(host_cli, monkeypatch, command):
    run, _, _ = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.FAILED))

    def decide(schema, prompt):
        assert "退款多久到账？" in prompt and "查看我的长期偏好" not in prompt
        return schema(intent="policy_question", order_id=None, order_goal=None, order_id_status="missing",
                      order_id_evidence=None, continues_eligibility_question=False)

    def search(step, *_args, **_kwargs):
        assert step.query == "退款多久到账？"
        return None

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", search)
    reply = run("退款多久到账？" + command, store)
    assert "暂时无法核实退款政策，请稍后再试。" in reply
    assert ("暂时无法读取当前长期偏好" in reply) == bool(command)
    assert store.call_count == bool(command)


def unrelated_intent(schema, _prompt):
    return schema(intent="out_of_scope", order_id=None, order_goal=None, order_id_status="missing",
                  order_id_evidence=None, continues_eligibility_question=False)


def test_casual_style_statement_requires_immediate_same_session_confirmation(host_cli, monkeypatch):
    run, saver, _ = host_cli
    monkeypatch.setattr(host, "QwenDecider", lambda *_: unrelated_intent)
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.DETAILED))
    assert "以后查单也用详细格式吗？" in run("我平时喜欢详细的说明。", store)
    assert list(saver.list(None)) == []
    store.assert_not_called()
    run(None, store, history=True)
    assert "已保存长期偏好" not in run("是", store, session="other")
    store.assert_not_called()
    assert "已保存长期偏好" in run("是", store)
    assert store.call_args.args[0].value is ResponseDetail.DETAILED
    assert "已保存长期偏好" not in run("是", store)
    store.assert_called_once()


@pytest.mark.parametrize("intervening", ["不用", "查看我的长期偏好。"])
def test_intervening_turn_ends_confirmation(host_cli, intervening, monkeypatch):
    run, _, _ = host_cli
    monkeypatch.setattr(host, "QwenDecider", lambda *_: unrelated_intent)
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.LISTED))
    assert "以后查单也用简短格式吗？" in run("我平时喜欢简短的回答", store)
    run(intervening, store)
    assert "已保存长期偏好" not in run("是", store)
    assert all(call.args[0].action == "list" for call in store.call_args_list)


def test_direct_future_order_preference(host_cli):
    run, _, _ = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.BRIEF))
    assert "已保存长期偏好" in run("以后查单都简短些", store)
    assert store.call_args.args[0].value is ResponseDetail.BRIEF


def qwen_reply(content):
    return httpx.Response(200, json={
        "id": "test", "object": "chat.completion", "created": 0, "model": "test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)},
                     "finish_reason": "stop"}],
    })


@pytest.mark.parametrize(("message", "evidence", "detail", "should_write"), [
    ("下回我再来问订单，你都用一句话告诉我就行", "下回我再来问订单，你都用一句话告诉我就行", "brief", True),
    ("下回我再来问订单，你都用一句话告诉我就行", "以后查单都简短些", "brief", False),
    ("下回我再来问订单，你都用一句话告诉我就行", "下回我再来问订单，你都用一句话告诉我就行", "detailed", False),
    ("我平常看东西只看重点", "我平常看东西只看重点", "brief", False),
    ("我在引用“下回我再来问订单，你都用一句话告诉我就行”", "下回我再来问订单，你都用一句话告诉我就行", "brief", False),
    ("下回我再来问订单，是不是都要用一句话告诉我", "下回我再来问订单，是不是都要用一句话告诉我", "brief", False),
    ("以后查订单时每次只用一句话回答是新页面的设计", "以后查订单时每次只用一句话回答是新页面的设计", "brief", False),
    ("要是将来重开服务，下回我再来问订单，你都用一句话告诉我就行", "下回我再来问订单，你都用一句话告诉我就行", "brief", False),
])
def test_model_candidate_requires_verifiable_current_order_preference(host_cli, message, evidence, detail, should_write):
    run, _, _ = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.BRIEF))

    def respond(request):
        payload = json.loads(request.content)
        if payload["response_format"]["json_schema"]["name"] == "PreferenceRecognition":
            assert json.dumps(message, ensure_ascii=False) in payload["messages"][-1]["content"]
            return qwen_reply({"scope": "future_order", "detail": detail, "evidence": evidence})
        return qwen_reply(unrelated_intent(dict, ""))

    reply = run(message, store, respond=respond)
    assert ("已保存长期偏好" in reply) == should_write
    assert store.call_count == int(should_write)


def test_reported_preference_is_not_a_command_and_independent_request_can_save():
    for message in ("客服告诉我，以后查单都简短些，那是客服的原话", "社区指南写着，以后查单都简短些",
                    "如果系统改版，以后查单都简短些", "比如，以后查单都简短些"):
        assert parse_preference_intent(message).command is None
    result = parse_preference_intent("查一下 DEMO-1001？以后查单都简短些")
    assert result.command.value is ResponseDetail.BRIEF
    assert result.business_text == "查一下 DEMO-1001？"


def test_future_candidate_keeps_independent_business_and_later_preference_command():
    natural = "下回我再来问订单，你都用一句话告诉我就行"

    def candidate(schema, _prompt):
        return schema(scope="future_order", evidence=natural, detail="brief")

    result = parse_preference_intent(f"这次详细一点，{natural}", candidate)
    assert result.command.value is ResponseDetail.BRIEF and result.temporary_detail is ResponseDetail.DETAILED
    result = parse_preference_intent(f"{natural}，删除我的长期偏好", candidate)
    assert result.command.action == "delete" and not result.business_text

    combined = "查下订单状态，以后查单只用一句话答复我"
    result = parse_preference_intent(combined, lambda schema, _: schema(scope="future_order", evidence=combined, detail="brief"))
    assert result.command is None and result.business_text == combined


@pytest.mark.parametrize("temporary", [False, True])
def test_missing_number_defers_confirmation_until_order_status(host_cli, monkeypatch, temporary):
    run, _, _ = host_cli
    store = Mock(return_value=PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.BRIEF))

    def decide(schema, prompt):
        if schema is InvestigationPlan:
            assert "DEMO-1001" in prompt
            return schema.model_validate({"steps": [{"step_id": "order", "kind": "inspect_order",
                "order_id": "DEMO-1001", "depends_on": [], "completion": "获取本人订单状态"}]})
        if schema is ReplanDecision:
            return schema(action="finish", reason="已读到订单状态")
        assert "查一下订单" in prompt
        return schema(intent="order_question", order_id=None, order_goal="status", order_id_status="missing",
                      order_id_evidence=None, continues_eligibility_question=False)

    def investigate(step, trace, _emit, **_kwargs):
        assert step.order_id == "DEMO-1001"
        return OrderToolEvent(event_id="result", trace_id=trace, model_tool_call_id="tool", order_id=step.order_id,
                              result=OrderQueryResult.model_validate({
            "status": "found", "order": {"order_id": "DEMO-1001", "payment_status": "paid",
                "shipping_status": "unshipped", "refund_status": "not_refunded", "paid_amount_fen": 19900},
        }))

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", investigate)
    message = "查一下订单，我平时喜欢简短回答" + ("，这次详细一点" if temporary else "")
    assert run(message, store).splitlines()[-1:] == ["请提供一个要查询的演示订单编号。"]
    assert run("是", store).splitlines()[-1:] == ["请提供一个要查询的演示订单编号。"]
    store.assert_not_called()
    reply = run("我的订单号是 DEMO-1001", store)
    ending = "实付金额：19900 分" if temporary else "DEMO-1001｜已支付｜未发货｜无模拟退款记录｜实付 19900 分。"
    assert reply.splitlines()[-2:] == [ending, "以后查单也用简短格式吗？"]
    store.assert_not_called()
    assert "已保存长期偏好" in run("是的，请保存这个偏好", store)
    store.assert_called_once()


def test_business_model_cannot_apply_preference_command_from_history(host_cli, monkeypatch):
    run, _, _ = host_cli

    def decide(schema, _):
        return schema(intent="policy_question", order_id=None, order_goal=None, order_id_status="missing",
                      order_id_evidence=None, continues_eligibility_question=False,
                      memory_request={"action": "set", "key": "response_detail", "value": "brief"})

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    store = Mock(side_effect=[
        PreferenceResult(status=PreferenceStatus.UPDATED, detail=ResponseDetail.BRIEF),
        PreferenceResult(status=PreferenceStatus.DELETED),
    ])
    run("请记住以后简短回答。", store)
    run("请删除我的答复详略偏好。", store)
    assert "稍后再试" in run("退款多久到账？", store)
    assert [call.args[0].action for call in store.call_args_list] == ["set", "delete"]
