import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from config import load_config
from config.limits import OrderPreferenceLimits
from implementations.refund import host
from implementations.refund.mem0_order_preferences import Mem0OrderPreferences
from implementations.refund.order_preference_tasks import BackgroundOrderPreferenceScheduler
from implementations.refund.order_preferences import OrderPreferences
from interfaces.refund.order_preference import OrderPreferencePublicationUnconfirmed, OrderPreferenceStorageError
from model.orders.presentation import OrderFact
from model.orders.query import OrderDetails, OrderQueryResult
from model.refund.flow import ExchangeMessage, OrderToolEvent
from model.refund.order_preference import ActiveOrderPreference, OrderPreferenceEvent
from model.refund.status import ConversationRole, OrderGoal
from utils.managed_executors import ExecutorManager
from utils.qwen_client import create_qwen_client


EXPLICIT = "以后查到订单未发货时，把发货状态放在订单号后第一项。"
CANDIDATE = "查询尚未发货的订单时，希望紧接订单号展示发货状态。"
DEFAULT_REPLY = "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。"
SHIPPING_FIRST = "订单 DEMO-1001：未发货，已支付，无模拟退款记录，实付 19900 分。"
HABIT = "我平时查到订单未发货时，想在订单号后第一项看到发货状态。"
CONFIRMATION = "以后查询未发货的订单时，要在订单号后第一项展示发货状态吗？"


def test_cli_preserves_pymilvus_recall_error_and_uses_default_order(monkeypatch, capsys, request):
    import sys
    from logging import getLogger

    import cli
    from mem0.embeddings.openai import OpenAIEmbedding
    from pymilvus.client.connection_manager import ConnectionManager
    from pymilvus.client.grpc_handler import GrpcHandler
    from pymilvus.grpc_gen import common_pb2, milvus_pb2

    message = "查一下 DEMO-1001"
    monkeypatch.setattr(sys, "argv", ["cli.py", "--message", message])
    monkeypatch.setattr(cli, "open_mysql_checkpointer", lambda *_args, **_kwargs: nullcontext(InMemorySaver()))
    monkeypatch.setattr(cli, "create_mysql_engine", Mock())

    history = []

    def append(exchange):
        history.append(exchange)
        return len(history)

    conversation = SimpleNamespace(session_id="fixture-session", append=append, history=lambda: list(history),
                                   order_preference_follow_up=lambda _: None)
    conversations = SimpleNamespace(create=lambda _: conversation.session_id, open=lambda *_: nullcontext(conversation),
                                    order_preference_lock=Mock())
    monkeypatch.setattr(cli, "MySQLConversationService", lambda _: conversations)

    no_preference = {"explicit_quote": None, "context_quote": None, "temporary_first": None,
                     "unsupported_or_private": False}
    decisions = {
        "OrderPreferenceIntent": no_preference,
        "OrderPreferenceConversationIntent": no_preference,
        "OrderPreferenceManagementIntent": {"action": None, "quote": None},
        "IntentDecision": {"intent": "order_question", "order_id": "DEMO-1001", "order_goal": "status",
                           "order_id_status": "extracted", "order_id_evidence": message,
                           "continues_eligibility_question": False},
        "InvestigationPlan": {"steps": [{"step_id": "order", "kind": "inspect_order", "order_id": "DEMO-1001",
                                         "depends_on": [], "completion": "读取本人订单"}]},
    }

    def decide(schema, _prompt):
        return schema.model_validate(decisions[schema.__name__])

    def query_order(step, trace, _emit, **_kwargs):
        order = OrderDetails(order_id=step.order_id, payment_status="paid", shipping_status="unshipped",
                             refund_status="not_refunded", paid_amount_fen=19900)
        return OrderToolEvent(event_id="order", trace_id=trace, model_tool_call_id="call", order_id=step.order_id,
                              result=OrderQueryResult(status="found", order=order))

    monkeypatch.setattr(cli, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", query_order)
    monkeypatch.setattr(OpenAIEmbedding, "embed", Mock(return_value=[1.0]))

    reason = "fixture Milvus preference search rejected"
    transport = Mock()
    transport.DescribeCollection.return_value = milvus_pb2.DescribeCollectionResponse()
    transport.Search.return_value = milvus_pb2.SearchResults(status=common_pb2.Status(code=1100, reason=reason))
    handler = GrpcHandler(address="127.0.0.1:1")
    request.addfinalizer(handler.close)
    monkeypatch.setattr(handler, "_stub", transport)
    monkeypatch.setattr(ConnectionManager, "get_or_create", Mock(return_value=handler))

    # PyMilvus 在导入时绑定 stderr。沿用其输出格式，将已绑定的流指向本次测试的 stderr。
    monkeypatch.setattr(getLogger("pymilvus").handlers[0], "stream", sys.stderr)
    assert cli.main() == 0
    transport.Search.assert_called_once()
    output = capsys.readouterr()
    assert output.out.splitlines()[-1] == DEFAULT_REPLY
    events = [json.loads(line) for line in output.err.splitlines() if line.startswith("{")]
    assert any(event["event"] == OrderPreferenceEvent.FAILED.value and event["stage"] == "OrderPreferenceProposal"
               for event in events)
    assert "[ERROR][_log_rpc_error]: RPC error: [search]" in output.err
    assert f"<MilvusException: (code=1100, message={reason})>" in output.err
    assert "Traceback (most recent call last):" in output.err


def test_shipped_order_keeps_default_without_model_proposal():
    store = Mock()
    store.recall.return_value = [ActiveOrderPreference(identifier="active-1", text=CANDIDATE)]
    decide = Mock()
    emit = Mock()
    prefs = OrderPreferences(store, decide, "DEMO-USER-01", serialize=lambda _: nullcontext(True))
    order = OrderDetails(order_id="DEMO-1001", payment_status="paid", shipping_status="shipped",
                         refund_status="not_refunded", paid_amount_fen=19900)
    question = "查询 DEMO-1001"
    history = [ExchangeMessage(role=ConversationRole.USER, content=question)]

    assert prefs.priority(history, order, OrderGoal.STATUS, None, emit) is None
    store.recall.assert_called_once_with("DEMO-USER-01", question)
    emit.assert_called_once_with(OrderPreferenceEvent.RECALLED.value, identifiers=["active-1"])
    decide.assert_not_called()


@pytest.mark.parametrize(("source", "authorization_quote", "candidate_first", "expected_reply"), [
    (EXPLICIT, "订单未发货", OrderFact.SHIPPING, SHIPPING_FIRST),
    (EXPLICIT, "订单迟迟未发货", OrderFact.SHIPPING, DEFAULT_REPLY),
    (EXPLICIT, "订单未发货", OrderFact.PAID_AMOUNT, DEFAULT_REPLY),
    (HABIT, "未发货的订单", OrderFact.SHIPPING, SHIPPING_FIRST),
])
def test_cli_only_publishes_supported_reviewed_candidate_after_reply(
    monkeypatch, capsys, source, authorization_quote, candidate_first, expected_reply,
):
    saver = InMemorySaver()
    histories = {}
    follow_ups = {}
    published = []

    def open_session(session, _consumer):
        messages = histories.setdefault(session, [])

        def append(message, *, order_preference_follow_up=None):
            messages.append(message)
            if order_preference_follow_up is not None:
                follow_ups[session, len(messages)] = order_preference_follow_up
            return len(messages)

        return nullcontext(SimpleNamespace(
            session_id=session, history=lambda: list(messages), append=append,
            order_preference_follow_up=lambda sequence: follow_ups.get((session, sequence)),
            order_preference_revision=lambda sequence: f"{len(histories):03d}:{sequence:03d}",
        ))

    def extract(consumer, messages):
        assert consumer == "DEMO-USER-01"
        expected = ([('assistant', CONFIRMATION), ('user', '好，以后就这样。')]
                    if source == HABIT else [('user', EXPLICIT)])
        assert [(message.role, message.content) for message in messages] == expected
        assert histories["source"][-1].role == "assistant"
        assert "会话：source" in capsys.readouterr().out
        return [CANDIDATE]

    def publish(consumer, candidate, *, revision):
        published.append((consumer, candidate))
        return "active-1"

    def delete(consumer, *, revision):
        published[:] = [(owner, text) for owner, text in published if owner != consumer]
        return True

    preferences = SimpleNamespace(
        extract=extract, publish=publish, delete=delete, reserve=lambda consumer, revision: True,
        list_current=lambda consumer: [ActiveOrderPreference(identifier="active-1", text=text)
                                       for owner, text in published if owner == consumer],
        recall=lambda consumer, _question: [ActiveOrderPreference(identifier="active-1", text=text)
                                             for owner, text in published if owner == consumer],
    )

    def decide(schema, prompt):
        match schema.__name__:
            case "OrderPreferenceIntent":
                message = json.loads(prompt.rsplit("\n", 1)[-1])[-1]["content"]
                quoted_explicit = message if message == EXPLICIT or "跨境" in message else None
                value = {"explicit_quote": quoted_explicit, "context_quote": None,
                         "temporary_first": None, "unsupported_or_private": False}
            case "OrderPreferenceConversationIntent":
                message = json.loads(prompt.rsplit("\n", 1)[-1])[-1]["content"]
                value = {"explicit_quote": None, "context_quote": None,
                         "temporary_first": None, "unsupported_or_private": False,
                         "habit_quote": HABIT if HABIT in message else None,
                         "habit_unshipped_quote": "订单未发货" if HABIT in message else None,
                         "habit_position_quote": "在订单号后第一项看到发货状态" if HABIT in message else None,
                         "habit": "confirm" if HABIT in message else None,
                         "status_number_reply": message == "是 DEMO-1001，谢谢。",
                         "affirmation_quote": message if message == "好，以后就这样。" or "依旧" in message
                         else "是" if message.startswith("是") else None}
            case "OrderPreferenceAnswersConfirmation":
                message = json.loads(prompt.rsplit("\n", 1)[-1])[-1]["content"]
                value = {"confirms_unchanged": message == "好，以后就这样。"}
            case "OrderPreferenceManagementIntent":
                message = json.loads(prompt.rsplit("\n", 1)[-1])
                action = {"查看我的查单顺序偏好。": "view", "删除我的查单顺序偏好。": "delete"}.get(message)
                value = {"action": action, "quote": message if action else None}
            case "OrderPreferenceStatusNumberReply":
                value = {"status_number_reply": json.loads(prompt.rsplit("\n", 1)[-1]) == "是 DEMO-1001，谢谢。"}
            case "OrderPreferenceReview":
                value = {"same_scenario": True, "same_exceptions": True, "same_position": True,
                         "candidate_first_after_order_id": candidate_first.value}
            case "OrderPreferenceApplicability":
                text = json.loads(prompt.rsplit("\n", 1)[-1])
                quote = authorization_quote if text != CANDIDATE else "尚未发货的订单"
                value = {"unshipped_condition_quote": quote, "when_unshipped": "always",
                         "when_shipped": "never", "other_fact_quote": None}
            case "OrderPreferenceProposal":
                value = {"identifier": "active-1", "fields": ["order_id", "shipping_status", "payment_status",
                                                              "refund_status", "paid_amount_fen"]}
            case "IntentDecision":
                current = json.loads(prompt.rsplit("\n", 1)[-1])[-1]["content"]
                assert current != EXPLICIT, "独立的顺序要求不应进入查单或政策业务图"
                is_order = "DEMO-1001" in current
                asks_status = is_order or current.startswith("帮我查订单状态")
                value = {"intent": "order_question" if asks_status else "out_of_scope",
                         "order_id": "DEMO-1001" if is_order else None, "order_goal": "status" if asks_status else None,
                         "order_id_status": "extracted" if is_order else "missing",
                         "order_id_evidence": current if is_order else None, "continues_eligibility_question": False}
            case "InvestigationPlan":
                value = {"steps": [{"step_id": "order", "kind": "inspect_order", "order_id": "DEMO-1001",
                                    "depends_on": [], "completion": "读取本人订单"}]}
        return schema.model_validate(value)

    def investigate(step, trace, _emit, **_kwargs):
        return OrderToolEvent(event_id="order", trace_id=trace, model_tool_call_id="call", order_id=step.order_id,
                              result=OrderQueryResult.model_validate({"status": "found", "order": {
                                  "order_id": "DEMO-1001", "payment_status": "paid", "shipping_status": "unshipped",
                                  "refund_status": "not_refunded", "paid_amount_fen": 19900,
                              }}))

    monkeypatch.setattr(host, "QwenDecider", lambda *_: decide)
    monkeypatch.setattr(host, "execute_order", investigate)

    def turn(session, message):
        config = load_config()
        manager = ExecutorManager()
        pool = manager.start("memory", config.executors["memory"])
        service = OrderPreferences(preferences, decide, "DEMO-USER-01", serialize=lambda _: nullcontext(True))
        with httpx.Client() as http:
            try:
                result = host.run_cli(SimpleNamespace(session=session, message=message, history=False), saver,
                                      create_qwen_client(config.qwen, http_client=http), settings=config,
                                      conversations=SimpleNamespace(open=open_session), dispatches=Mock(),
                                      consumer_id="DEMO-USER-01", preferences=service,
                                      preference_scheduler=BackgroundOrderPreferenceScheduler(service.activate, pool.submit))
            finally:
                manager.close()
        assert result == 0
        return histories[session][-1].content

    if source == HABIT:
        assert turn("source", HABIT) == CONFIRMATION
        assert published == []
        turn("other", "是")
        assert turn("declined", HABIT) == CONFIRMATION
        turn("declined", "不用以后沿用。")
        turn("declined", "是")
        assert turn("interrupted", HABIT) == CONFIRMATION
        assert turn("interrupted", "查一下 DEMO-1001") == DEFAULT_REPLY
        turn("interrupted", "是")
        assert turn("qualified", HABIT) == CONFIRMATION
        turn("qualified", "是，但只限跨境订单。")
        assert turn("qualified_entire", HABIT) == CONFIRMATION
        turn("qualified_entire", "是的。跨境单依旧照原来的答法。")
        assert "编号" in turn("number", "帮我查订单状态。" + HABIT)
        assert turn("number", "是 DEMO-1001，谢谢。") == f"{DEFAULT_REPLY}\n{CONFIRMATION}"
        assert "编号" in turn("new_query", "帮我查订单状态。" + HABIT)
        assert turn("new_query", "先不查原来的了，改查 DEMO-1001。") == DEFAULT_REPLY
        assert published == []
        turn("source", "好，以后就这样。")
    else:
        turn("source", EXPLICIT)
    expected_records = [("DEMO-USER-01", CANDIDATE)] if expected_reply == SHIPPING_FIRST else []
    assert published == expected_records
    assert turn("new", "查一下 DEMO-1001") == expected_reply
    if source == HABIT:
        with monkeypatch.context() as fault:
            recall = Mock(side_effect=OrderPreferenceStorageError("召回失败"))
            fault.setattr(preferences, "recall", recall)
            assert turn("new", "查一下 DEMO-1001") == DEFAULT_REPLY
            recall.assert_called_once()
        assert turn("new", "查一下 DEMO-1001") == SHIPPING_FIRST
        assert turn("management", "查看我的查单顺序偏好。") == CANDIDATE
        assert turn("management", "删除我的查单顺序偏好。") == "已删除订单状态答复顺序偏好。"
        assert turn("new", "查看我的查单顺序偏好。") == "尚未设置订单状态答复顺序偏好。"
        assert turn("new", "查一下 DEMO-1001") == DEFAULT_REPLY


def test_publish_reports_unknown_when_authority_cannot_confirm_lost_receipt():
    active = Mock()
    active.get_all.return_value = {"results": []}
    active.add.return_value = {"results": [{"id": "pending-1", "memory": CANDIDATE}]}
    active.update.side_effect = TimeoutError()
    active.get.side_effect = TimeoutError()
    preferences = Mem0OrderPreferences(Mock(), active)

    with pytest.raises(OrderPreferencePublicationUnconfirmed):
        preferences.publish("DEMO-USER-01", CANDIDATE, revision="01")


def test_publish_recovers_lost_receipt_when_authority_confirms_activation():
    active = Mock()
    active.get_all.return_value = {"results": []}
    active.add.return_value = {"results": [{"id": "pending-1", "memory": CANDIDATE}]}
    active.update.side_effect = TimeoutError()
    active.get.return_value = {"id": "pending-1", "memory": CANDIDATE, "user_id": "DEMO-USER-01",
                               "metadata": {OrderPreferenceLimits.ACTIVATION_METADATA: "active",
                                            OrderPreferenceLimits.CURRENT_METADATA: True,
                                            OrderPreferenceLimits.LATEST_AUTHORIZATION_METADATA: "01",
                                            OrderPreferenceLimits.REVISION_METADATA: "01"}}

    assert Mem0OrderPreferences(Mock(), active).publish("DEMO-USER-01", CANDIDATE, revision="01") == "pending-1"


def test_malformed_current_mem0_record_is_not_treated_as_an_empty_store():
    active = Mock()
    active.get_all.return_value = {"results": [{"id": "current", "memory": CANDIDATE, "user_id": "consumer",
                                                "metadata": {OrderPreferenceLimits.CURRENT_METADATA: True}}]}
    store = Mem0OrderPreferences(Mock(), active)

    with pytest.raises(OrderPreferenceStorageError):
        store.reserve("consumer", revision="02")
    active.add.assert_not_called()


def test_mem0_delete_and_correction_reject_late_or_replayed_publication():
    class MemoryBoundary:
        def __init__(self):
            self.rows = {}

        def add(self, candidate, *, user_id, infer, metadata):
            identifier = f"memory-{len(self.rows) + 1}"
            row = {"id": identifier, "memory": candidate, "user_id": user_id, "metadata": metadata.copy()}
            self.rows[identifier] = row
            return {"results": [row]}

        def update(self, identifier, *, text=None, metadata):
            row = self.rows[identifier]
            if text is not None:
                row["memory"] = text
            row["metadata"].update(metadata)

        def get(self, identifier):
            return self.rows.get(identifier)

        def get_all(self, *, filters):
            return {"results": [row for row in self.rows.values() if row["user_id"] == filters["user_id"]]}

    active = MemoryBoundary()
    store = Mem0OrderPreferences(Mock(), active)
    owner = "DEMO-USER-01"
    other = "DEMO-USER-02"
    revised = "未发货的订单，请紧跟单号报告发货状态。"
    assert store.publish(owner, CANDIDATE, revision="01")
    assert store.publish(other, CANDIDATE, revision="02")
    assert store.publish(owner, revised, revision="04")
    assert store.publish(owner, CANDIDATE, revision="03") is None
    assert store.publish(owner, revised, revision="04") is None
    assert [record.text for record in store.list_current(owner)] == [revised]
    assert not store.delete(owner, revision="03")
    assert [record.text for record in store.list_current(owner)] == [revised]
    assert store.reserve(owner, revision="05")
    assert store.publish(owner, CANDIDATE, revision="04.5") is None
    assert [record.text for record in store.list_current(owner)] == [revised]
    assert store.delete(owner, revision="06")
    assert store.publish(owner, CANDIDATE, revision="05") is None
    assert store.list_current(owner) == []
    assert [record.text for record in store.list_current(other)] == [CANDIDATE]
