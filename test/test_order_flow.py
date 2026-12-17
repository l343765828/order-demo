import asyncio
import sys
from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field, ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from implementations.refund.investigation import investigate_order
from model.refund.flow import ExchangeMessage, InvestigationStep, OrderState, OrderToolEvent, OrderTurn, PolicyStep
from model.refund.intent import IntentDecision
from refund_graph_fixture import build_test_graph
from workflows.refund import load_refund_state, run_refund_turn
from model.orders.query import GetOrderRequest, OrderQueryResult
from model.policy.search import PolicySearchResult
from model.refund.status import ConversationIntent, OrderGoal, ReplanAction


def test_decision_enums_preserve_string_contract():
    from model.refund.flow import ConversationDecision, ReplanDecision
    decision = ConversationDecision.model_validate({
        "intent": "order_question", "order_id": "DEMO-1001", "order_goal": "eligibility",
    })
    assert decision.intent is ConversationIntent.ORDER_QUESTION
    assert decision.order_goal is OrderGoal.ELIGIBILITY
    assert decision.model_dump(mode="json") == {
        "intent": "order_question", "order_id": "DEMO-1001", "order_goal": "eligibility",
    }
    assert ReplanDecision.model_validate({"action": "finish", "reason": "完成"}).action is ReplanAction.FINISH
from model.orders.status import OrderQueryStatus


def unexpected_policy_search(*_args):
    pytest.fail("此测试不应触发政策检索")


@pytest.mark.parametrize("plan", [
    [{"step_id": "order", "kind": "inspect_order", "order_id": "DEMO-1001",
      "depends_on": ["absent"], "completion": "获得订单状态"}],
    [{"step_id": "order", "kind": "inspect_order", "order_id": "DEMO-1001",
      "depends_on": ["order"], "completion": "获得订单状态"}],
    [{"step_id": "order", "kind": "inspect_order", "order_id": "DEMO-1002",
      "depends_on": [], "completion": "获得订单状态"}],
])
def test_graph_rejects_invalid_plan_before_dispatch(plan):
    def decide(schema, _prompt):
        if schema is IntentDecision:
            return schema(intent="order_question", order_id="DEMO-1001", order_goal="status", order_id_status="extracted",
                          order_id_evidence="DEMO-1001", continues_eligibility_question=False)
        return schema.model_validate({"steps": plan})

    def execute(_step, _trace_id):
        pytest.fail("invalid plans must not dispatch a tool")

    graph = build_test_graph(decide, execute, lambda *_args, **_fields: None, search=unexpected_policy_search)
    state = graph.invoke({"history": [{"role": "user", "content": "查一下 DEMO-1001"}],
                          "trace_id": "test", "refund_source": None}, {"configurable": {"thread_id": "test"}})
    assert state["reply"] == "本轮未能完成订单查询，请稍后再试。"


@pytest.mark.parametrize("result_data, action, reply", [
    ({"status": "found", "order": {
        "order_id": "DEMO-1001", "payment_status": "paid", "shipping_status": "unshipped",
        "refund_status": "not_refunded", "paid_amount_fen": 19900,
    }}, "finish", "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。"),
    ({"status": "unavailable"}, "finish", "未找到可操作的订单。"),
    ({"status": "failed", "error": "查询服务不可用"}, "fail", "订单服务暂时不可用，请稍后再试。"),
])
def test_plain_order_query_finishes_without_another_model_call(result_data, action, reply):
    def decide(schema, _prompt):
        if schema is IntentDecision:
            return schema(intent="order_question", order_id="DEMO-1001", order_goal="status", order_id_status="extracted",
                          order_id_evidence="DEMO-1001", continues_eligibility_question=False)
        if schema.__name__ == "InvestigationPlan":
            return schema(steps=[InvestigationStep(
                step_id="order", kind="inspect_order", order_id="DEMO-1001",
                depends_on=[], completion="获得订单查询结果",
            )])
        pytest.fail("普通查单收尾不应再次调用模型")

    def investigate(step, trace_id):
        return OrderToolEvent(event_id="order-event", trace_id=trace_id, model_tool_call_id="model-call",
                              order_id=step.order_id, result=OrderQueryResult.model_validate(result_data))

    events = []
    graph = build_test_graph(decide, investigate, lambda name, **fields: events.append((name, fields)),
                        search=unexpected_policy_search)
    state = graph.invoke({"history": [{"role": "user", "content": "查一下 DEMO-1001"}],
                          "trace_id": "test", "refund_source": None}, {"configurable": {"thread_id": "test"}})
    assert state["reply"] == reply
    assert state["replan_decision"]["action"] == action
    assert [fields["decision"] for name, fields in events if name == "replan"] == [state["replan_decision"]]


def test_typed_graph_continues_checkpoint_without_losing_partial_updates():
    def decide(*_):
        pytest.fail("补充订单号时不应再次分类")

    def investigate(step, trace_id):
        assert step.order_id == "DEMO-1001"
        return OrderToolEvent(event_id="order-event", trace_id=trace_id, model_tool_call_id="model-call",
                              order_id=step.order_id, result=OrderQueryResult(status=OrderQueryStatus.UNAVAILABLE))

    graph = build_test_graph(decide, investigate, lambda *_a, **_kw: None, InMemorySaver(),
                        search=unexpected_policy_search)
    session = "old-conversation"
    config = {"configurable": {"thread_id": session}}
    previous = [{"role": "user", "content": "能退吗"}, {"role": "assistant", "content": "请提供订单号"}]
    order_result = {"status": "found", "order": {
        "order_id": "DEMO-1003", "payment_status": "paid", "shipping_status": "unshipped",
        "refund_status": "refunded", "paid_amount_fen": 8800,
    }}
    graph.update_state(config, {"history": previous, "trace_id": "old-turn", "refund_source": None,
                                "eligibility_question": "能退吗",
                                "decision": {"intent": "order_question", "order_id": None, "order_goal": "eligibility"},
                                "reply": "请提供订单号", "order_result": order_result,
                                "event": {"event_id": "old-event", "trace_id": "old-turn",
                                          "model_tool_call_id": "old-call", "order_id": "DEMO-1003",
                                          "result": order_result},
                                "observation": {"step_id": "old-order", "status": "completed",
                                                "tool_event_id": "old-event", "order_result": order_result},
                                "refund_result": {"status": "already_refunded", "refund": {
                                    "order_id": "DEMO-1003", "refund_id": "MOCK-RF-1003",
                                    "amount_fen": 8800,
                                }}}, as_node="refund_reply")
    snapshot, _ = load_refund_state(graph, session)
    assert snapshot is not None
    assert snapshot.history[0].content == "能退吗"
    assert snapshot.decision is not None and snapshot.decision.order_goal == "eligibility"
    saved = snapshot.model_dump(mode="json")
    order = order_result["order"]
    assert saved["event"]["result"]["order"] == order
    assert saved["observation"]["order_result"]["order"] == order
    assert saved["order_result"]["order"] == order
    assert saved["refund_result"]["refund"] == {
        "order_id": "DEMO-1003", "refund_id": "MOCK-RF-1003", "amount_fen": 8800,
    }

    turn = OrderTurn(history=[*snapshot.history, ExchangeMessage(role="user", content="DEMO-1001")],
                     trace_id="new-turn", refund_source=None)
    result = run_refund_turn(graph, session, turn)
    raw = graph.get_state(config).values
    assert result.question == "能退吗"
    assert result.eligibility_question is None and raw["eligibility_question"] is None
    assert result.decision is not None and result.decision.order_goal == "eligibility"
    assert result.order_result is not None and result.order_result.status is OrderQueryStatus.UNAVAILABLE
    assert result.reply == "未找到可操作的订单。"
    assert type(raw["order_result"]["status"]) is str
    assert raw["order_result"]["status"] == "unavailable"


def test_status_reply_keeps_acquired_facts_when_shipping_is_missing():
    def decide(schema, _prompt):
        if schema is IntentDecision:
            return schema(intent="order_question", order_id="DEMO-1001", order_goal="status",
                          order_id_status="extracted", order_id_evidence="DEMO-1001",
                          continues_eligibility_question=False)
        return schema.model_validate({"steps": [{"step_id": "order", "kind": "inspect_order",
            "order_id": "DEMO-1001", "depends_on": [], "completion": "取得订单事实"}]})

    def investigate(step, trace_id):
        result = OrderQueryResult.from_mcp({"status": "found", "order": {
            "order_id": "DEMO-1001", "payment_status": "paid", "refund_status": "not_refunded",
            "paid_amount_fen": 19900,
        }}, allow_missing_shipping=True)
        return OrderToolEvent(event_id="order-event", trace_id=trace_id, model_tool_call_id="model-call",
                              order_id=step.order_id, result=result)

    graph = build_test_graph(decide, investigate, lambda *_a, **_kw: None, search=unexpected_policy_search)
    result = graph.invoke({"history": [{"role": "user", "content": "查一下 DEMO-1001"}],
                           "trace_id": "test", "refund_source": None}, {"configurable": {"thread_id": "test"}})
    assert result["reply"] == "订单 DEMO-1001：已支付，无模拟退款记录，实付 19900 分。"


def test_refund_checkpoint_rejects_removed_currency():
    with pytest.raises(ValidationError) as caught:
        OrderState.model_validate({"history": [], "trace_id": "trace", "refund_source": None, "order_result": {
            "status": "found", "order": {
                "order_id": "DEMO-1003", "payment_status": "paid", "shipping_status": "unshipped",
                "refund_status": "refunded", "paid_amount_fen": 8800, "currency": "CNY",
            },
        }})
    assert any(error["type"] == "extra_forbidden" and error["loc"][-1] == "currency"
               for error in caught.value.errors())


def test_refund_checkpoint_requires_explicit_turn_source():
    with pytest.raises(ValidationError, match="refund_source"):
        OrderState.model_validate({"history": [], "trace_id": "checkpoint"})


class ScriptedModel(FakeMessagesListChatModel):
    catalogs: list[list[str]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.catalogs.append([t.name for t in tools])
        return self


def task(name="order-agent"):
    return {"name": "task", "args": {"subagent_type": name, "description": "untrusted"}, "id": "delegate"}


def call(call_id, **args):
    return {"name": "get_order", "args": args, "id": call_id}


@pytest.mark.parametrize("worker_calls, sends, rejected", [
    ([call("one", order_id="DEMO-1001"), call("two", order_id="DEMO-1001")], 1, "tool_budget"),
    ([call("one", order_id="DEMO-1001", consumer_id="DEMO-USER-02")], 0, "bad_arguments"),
    ([call("one", order_id="DEMO-1002")], 0, "wrong_tool_or_order"),
    ([], 0, "agent_observation_rejected"),
])
def test_order_agent_requires_real_observation_and_bounds_calls(worker_calls, sends, rejected):
    model = ScriptedModel(responses=[
        AIMessage(content="", tool_calls=[task()]),
        AIMessage(content="Claim: DEMO-1001 was found", tool_calls=worker_calls),
        AIMessage(content="Claim: DEMO-1001 was found"),
        AIMessage(content="Claim: DEMO-1001 was found"),
    ])
    results, events = [], []

    async def fetch(request, event_id):
        assert request == GetOrderRequest(order_id="DEMO-1001")
        results.append(event_id)
        return OrderQueryResult(status=OrderQueryStatus.UNAVAILABLE)

    step = InvestigationStep(step_id="x", kind="inspect_order", order_id="DEMO-1001",
                             depends_on=[], completion="read order")
    observation = asyncio.run(investigate_order(
        model, step, "trace", fetch,
        lambda name, **data: events.append(data.get("reason", name)),
    ))
    assert len(results) == sends
    assert rejected in events
    assert {tuple(tools) for tools in model.catalogs} == {("task",), ("get_order",)}
    if sends:
        assert observation is not None and observation.result.status is OrderQueryStatus.UNAVAILABLE
    else:
        assert observation is None


@pytest.mark.parametrize("args", [{}, {"query": "模型改写的检索词"}])
def test_policy_agent_uses_only_the_host_bound_query(args):
    step = PolicyStep(step_id="policy", kind="retrieve_policy", query="本人订单退款资格。\n请核实正式条款。",
                      depends_on=[], completion="取得政策回执")
    model = ScriptedModel(responses=[
        AIMessage(content="", tool_calls=[task("policy-agent")]),
        AIMessage(content="", tool_calls=[{"name": "search_policy", "args": args, "id": "search"}]),
        AIMessage(content="DONE"),
        AIMessage(content="DONE"),
    ])
    queries = []

    async def fetch(request, event_id):
        queries.append(request.query)
        return PolicySearchResult(status="ok", event_id=event_id, catalog_revision=1, candidates=[])

    observation = asyncio.run(investigate_order(model, step, "trace", fetch, lambda *a, **kw: None))
    if args:
        assert observation is None and queries == []
    else:
        assert observation.query == step.query and queries == [step.query]
        assert observation.result.catalog_revision == 1


def test_supervisor_cannot_delegate_to_default_or_execute():
    model = ScriptedModel(responses=[
        AIMessage(content="", tool_calls=[
            task("general-purpose"),
            {"name": "execute", "args": {"command": "echo denied"}, "id": "shell"},
        ]),
        AIMessage(content="done"),
    ])

    async def fetch(_request, _event_id):
        pytest.fail("denied delegation must never dispatch")

    step = InvestigationStep(step_id="x", kind="inspect_order", order_id="DEMO-1001",
                             depends_on=[], completion="read order")
    assert asyncio.run(investigate_order(model, step, "trace", fetch, lambda *a, **kw: None)) is None
    assert model.catalogs and all(tools == ["task"] for tools in model.catalogs)
