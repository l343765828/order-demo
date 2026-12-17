"""通过真实 CLI、MySQL、MCP 和隔离 Mem0 验证明示长期偏好的端到端路径。"""

import argparse
import json
import logging
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from contextlib import ExitStack, contextmanager, nullcontext
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from pymilvus import MilvusClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import load_config
from config.demo import CONSUMER_ID
from config.limits import OrderPreferenceLimits
from implementations.refund.mem0_order_preferences import Mem0OrderPreferences
from implementations.refund.order_preference_prompts import MEM0_ORDER_PREFERENCE_SYSTEM
from interfaces.refund.order_preference import OrderPreferenceStorageError
from model.orders.presentation import OrderFact
from model.orders.query import OrderQueryResult
from model.refund.order_preference import (
    OrderPreferenceAnswersConfirmation, OrderPreferenceApplicability, OrderPreferenceConversationIntent,
    OrderPreferenceEvent, OrderPreferenceIntent, OrderPreferenceManagementIntent,
    OrderPreferenceProposal,
    OrderPreferenceReview, OrderPreferenceState, OrderPreferenceStatusNumberReply, PreferenceScopeCoverage,
)
from utils.events import log_event
from utils.mem0_client import open_mem0_client
from launch_with_config import CaptureEvent, capture_schema_responses, use_isolated_config
from order_mysql_fixture import isolated_order_database, order_mcp_process
from verify_preferences_cli import run


class EvidenceEvent(StrEnum):
    NATIVE_OUTPUT = "mem0_native_output"
    EXTRACTION = "mem0_extraction"
    FAULT = "mem0_fault"


EXPLICIT = "以后查到订单未发货时，把发货状态放在订单号后第一项。"
CROSS_BORDER_EXCEPTION = "以后查到订单未发货时，把发货状态放在订单号后第一项，跨境订单除外。"
UNSUPPORTED_TARGET = "以后查到订单未发货时，把实付金额放在订单号后第一项。"
AMBIGUOUS_CONDITION = "今后查单，如果订单状态有点不对，把发货状态放在订单号后第一项。"
LOOKUP = "查一下 DEMO-1001"
DEFAULT = "订单 DEMO-1001：已支付，未发货，无模拟退款记录，实付 19900 分。"
PRIORITY = "订单 DEMO-1001：未发货，已支付，无模拟退款记录，实付 19900 分。"
ORDER_NUMBER_REQUIRED = "请提供一个要查询的演示订单编号。"
HABIT = "我平时查到订单未发货时，想在订单号后第一项看到发货状态。"
CONFIRMATION = "以后查询未发货的订单时，要在订单号后第一项展示发货状态吗？"
CLARIFICATION = "你希望在查到什么样的订单时优先展示发货状态？要把它放在订单号后第一项吗？"
WITHOUT_SHIPPING = "订单 DEMO-1001：已支付，无模拟退款记录，实付 19900 分。"
AMOUNT_FIRST = "订单 DEMO-1001：实付 19900 分，已支付，未发货，无模拟退款记录。"
TEMPORARY = f"{LOOKUP}，这次先说实付金额。"


@contextmanager
def memories(services, prefix):
    os.environ["MEM0_TELEMETRY"] = "false"
    os.environ.pop("OPENROUTER_API_KEY", None)
    logging.disable(logging.CRITICAL)
    settings = load_config(services)
    assert settings.policy is not None and settings.embedding is not None
    names = (f"{prefix}_candidates", f"{prefix}_active")
    create = MilvusClient.create_collection

    def create_strong(client, collection_name, *args, **kwargs):
        if collection_name in names:
            kwargs["consistency_level"] = "Strong"
        return create(client, collection_name, *args, **kwargs)

    def native_output(_model, response, _params):
        choice = response.choices[0]
        log_event(EvidenceEvent.NATIVE_OUTPUT.value, raw=choice.message.content, model=response.model,
                  finish_reason=choice.finish_reason)

    with TemporaryDirectory(prefix="order-preference-02-history-") as folder, ExitStack() as resources:
        with patch.dict(os.environ, {"MEM0_DIR": folder}), patch.object(MilvusClient, "create_collection", create_strong):
            clients = [resources.enter_context(open_mem0_client(
                vector=settings.policy, embedding=settings.embedding, qwen=settings.qwen,
                dimensions=OrderPreferenceLimits.EMBEDDING_DIMENSIONS, collection=name,
                history_path=Path(folder) / f"{name}.sqlite", extraction_prompt=MEM0_ORDER_PREFERENCE_SYSTEM,
            )) for name in names]
            for client in clients:
                client.llm.config.response_callback = native_output
            yield clients


class ObservedMemory(Mem0OrderPreferences):
    def __init__(self, candidates, active, fault):
        super().__init__(candidates, active)
        self.fault = fault

    def extract(self, consumer_id, messages):
        if self.fault == "timeout":
            log_event(EvidenceEvent.FAULT.value, stage="capture", reason=self.fault)
            raise OrderPreferenceStorageError("隔离验收注入提取超时")
        candidates = super().extract(consumer_id, messages)
        if self.fault.startswith("wait@"):
            assert candidates
            gate = Path(self.fault.removeprefix("wait@"))
            (gate / "waiting").touch()
            deadline = monotonic() + 100
            while not (gate / "release").exists():
                if monotonic() >= deadline:
                    raise TimeoutError("验收等待另一条授权发布超时")
                sleep(0.1)
        chosen = {
            "equivalent": ["查询尚未发货的订单时，希望紧接订单号展示发货状态。"],
            "omit_condition": ["以后查单时，请在订单号后第一项展示发货状态。"],
            "omit_position": ["以后查询尚未发货的订单时，优先说发货状态。"],
            "omit_exception": ["以后查询未发货的订单时，发货情况紧挨订单号展示。"],
            "assumed_unshipped": ["消费者希望以后查到订单未发货时，将发货状态放在订单号后的第一项。"],
            "unclear": ["以后有些订单可能要先说一些状态。"],
            "empty": [],
        }.get(self.fault, candidates)
        log_event(EvidenceEvent.EXTRACTION.value, input=[m.model_dump(mode="json") for m in messages],
                  native_candidates=candidates, candidates=chosen)
        return chosen

    def publish(self, consumer_id, candidate, *, revision):
        if self.fault == "duplicate":
            identifier = super().publish(consumer_id, candidate, revision=revision)
            replay = super().publish(consumer_id, candidate, revision=revision)
            log_event(EvidenceEvent.FAULT.value, stage="publish", reason=self.fault, replay_ignored=replay is None)
            return identifier
        if self.fault == "save":
            def lost_history(*_args, **_kwargs):
                log_event(EvidenceEvent.FAULT.value, stage="publish", reason=self.fault)
                raise OSError("隔离验收注入向量已写入后的历史保存失败")

            with patch.object(self._active, "update", side_effect=lost_history):
                return super().publish(consumer_id, candidate, revision=revision)
        if self.fault == "lost_receipt":
            with patch.object(self._active.db, "add_history", side_effect=OSError("隔离验收注入写入后回执失败")):
                log_event(EvidenceEvent.FAULT.value, stage="publish", reason=self.fault)
                return super().publish(consumer_id, candidate, revision=revision)
        if self.fault == "mark":
            with patch.object(self._active, "update", side_effect=TimeoutError("隔离验收注入生效前超时")):
                log_event(EvidenceEvent.FAULT.value, stage="publish", reason=self.fault)
                return super().publish(consumer_id, candidate, revision=revision)
        return super().publish(consumer_id, candidate, revision=revision)

    def recall(self, consumer_id, question):
        if self.fault == "read":
            log_event(EvidenceEvent.FAULT.value, stage="recall", reason=self.fault)
            raise OrderPreferenceStorageError("隔离验收注入召回失败")
        return super().recall(consumer_id, question)


def launch(argv):
    import cli
    from implementations.refund import mem0_order_preferences
    from implementations.refund.decision import QwenDecider

    config, services, prefix, fault, *args = argv
    if fault == "other_consumer":
        cli.CONSUMER_ID = "DEMO-USER-02"
    capture_schema_responses(CaptureEvent.ORDER_PREFERENCE, OrderPreferenceIntent,
                             OrderPreferenceApplicability, OrderPreferenceReview, OrderPreferenceProposal,
                             OrderPreferenceStatusNumberReply, OrderPreferenceConversationIntent,
                             OrderPreferenceAnswersConfirmation, OrderPreferenceManagementIntent)
    sys.argv = ["cli.py", *args]
    with ExitStack() as resources:
        active_config = json.loads(Path(services).read_text(encoding="utf-8-sig"))
        active_config.pop("refund_policy_events_dir", None)
        isolated = json.loads(Path(config).read_text(encoding="utf-8-sig"))
        active_config.update(mysql=isolated["mysql"], mcp=isolated["mcp"], qwen=isolated["qwen"])
        active_config["order_preference_collection_prefix"] = prefix
        folder = resources.enter_context(TemporaryDirectory())
        settings = Path(folder) / "settings.json"
        settings.write_text(json.dumps(active_config), encoding="utf-8")
        resources.enter_context(use_isolated_config(settings))
        if fault == "configured_init_error":
            resources.enter_context(patch.object(mem0_order_preferences, "open_mem0_client",
                                                 side_effect=ConnectionError("隔离验收注入初始化失败")))
        if fault == "configured_recall_error":
            from mem0 import Memory

            resources.enter_context(patch.object(Memory, "search", side_effect=TimeoutError("隔离验收注入召回失败")))
        if fault.startswith("configured"):
            return cli.main()
        candidates, active = resources.enter_context(memories(services, prefix))
        if fault == "invalid_proposal":
            original_decide = QwenDecider.__call__

            def decide(self, schema, prompt):
                result = original_decide(self, schema, prompt)
                if schema is OrderPreferenceProposal:
                    log_event(EvidenceEvent.FAULT.value, stage="proposal", reason=fault)
                    return result.model_copy(update={"fields": [OrderFact.ORDER_ID, OrderFact.SHIPPING]})
                return result

            resources.enter_context(patch.object(QwenDecider, "__call__", decide))
        if fault == "missing_shipping":
            original_decode = OrderQueryResult.from_mcp

            def decode(cls, raw, *, allow_missing_shipping=False):
                if allow_missing_shipping and raw.get("order"):
                    log_event(EvidenceEvent.FAULT.value, stage="facts", reason=fault)
                    order = {key: value for key, value in raw["order"].items() if key != OrderFact.SHIPPING.value}
                    raw = {**raw, "order": order}
                return original_decode(raw, allow_missing_shipping=allow_missing_shipping)

            resources.enter_context(patch.object(OrderQueryResult, "from_mcp", classmethod(decode)))
        resources.enter_context(patch.object(cli, "open_order_preference_store",
                                             return_value=nullcontext(ObservedMemory(candidates, active, fault))))
        return cli.main()


def verify_confirmation(turn, check, active_records):
    def extraction(events):
        return [event["input"] for event in events if event["event"] == EvidenceEvent.EXTRACTION.value]

    def not_submitted(events):
        return not any(event["event"] == OrderPreferenceEvent.SUBMITTED.value for event in events)

    source, reply, events = turn("我平时查订单喜欢先看有没有发货。")
    check("clarification", reply == CLARIFICATION and not_submitted(events) and not active_records())
    clarification = "只是订单还没寄出的时候，在订单号后面马上说有没有发货。"
    _, reply, events = turn(clarification, session=source)
    check("clarification_to_confirmation", reply == CONFIRMATION and not_submitted(events) and not active_records())
    _, _, events = turn("是")
    check("cross_session_affirmation", not_submitted(events) and not active_records())

    for incomplete, key in (("我平时查订单时，想在订单号后第一项看到发货状态。", "missing_condition"),
                            ("我平时查到订单未发货时，总是先看有没有发货。", "missing_position")):
        session, reply, events = turn(incomplete)
        check(key, reply == CLARIFICATION and not_submitted(events))
        missing = "只在没寄出的时候。" if key == "missing_condition" else "在单号后面马上说有没有发货。"
        _, reply, events = turn(missing, session=session)
        check(f"{key}_incremental_clarification", reply == CONFIRMATION and not_submitted(events) and not active_records())

    for first_answer, key in (("不用以后沿用。", "refusal"), (LOOKUP, "changed_topic"),
                              ("是的。跨境单依旧照原来的答法。", "qualified_affirmation")):
        session, reply, events = turn(HABIT)
        check(f"{key}_asked_first", reply == CONFIRMATION and not_submitted(events))
        _, reply, events = turn(first_answer, session=session)
        check(f"{key}_no_submission", not_submitted(events) and (first_answer != LOOKUP or reply == DEFAULT))
        _, _, events = turn("是", session=session)
        check(f"{key}_invalidates_confirmation", not_submitted(events) and not active_records())

    _, _, events = turn("是")
    check("standalone_affirmation", not_submitted(events) and not active_records())
    _, reply, events = turn(f"{LOOKUP}。{HABIT}")
    check("mixed_order_request", reply == f"{DEFAULT}\n{CONFIRMATION}" and not_submitted(events))
    for request, key in (("帮我查订单状态。", "status_number"), ("这单能退款吗？", "eligibility_number")):
        session, reply, events = turn(request + HABIT)
        check(f"{key}_only_asks_order_number", "编号" in reply and CONFIRMATION not in reply and not_submitted(events))
        number = "是 DEMO-1001，谢谢。" if key == "status_number" else "DEMO-1001"
        _, reply, events = turn(number, session=session)
        expected = reply.startswith(DEFAULT) and reply.endswith(CONFIRMATION)
        if key == "eligibility_number":
            expected = expected and "本轮仅解释资格" in reply and "符合整单原路退款条件" in reply
        check(f"{key}_continues_business", expected and not_submitted(events))
    for message, key in (("先不查原来的了，改查 DEMO-1004 的发货状态。", "long"),
                         ("改查 DEMO-1004 的状态。", "short")):
        session, _, _ = turn("帮我查订单状态。" + HABIT)
        _, reply, events = turn(message, session=session)
        check(f"{key}_new_status_request_does_not_resume_habit", "已发货" in reply and CONFIRMATION not in reply
              and not_submitted(events))

    _, reply, events = turn("是", session=source)
    check("only_confirmed_exchange_extracted", extraction(events) == [[
        {"role": "assistant", "content": CONFIRMATION}, {"role": "user", "content": "是"},
    ]])
    phase = [event["event"] for event in events]
    check("confirmation_activates_after_reply", "turn_completed" in phase and OrderPreferenceEvent.SUBMITTED.value in phase
          and phase.index("turn_completed") < phase.index(OrderPreferenceEvent.SUBMITTED.value)
          and OrderPreferenceEvent.REVIEWED.value in phase and OrderPreferenceEvent.ACTIVATED.value in phase
          and "保存成功" not in reply and len(active_records()) == 1)
    _, reply, events = turn(LOOKUP)
    check("unshipped_new_session", reply == PRIORITY and not_submitted(events))
    _, reply, events = turn("查一下 DEMO-1004")
    check("shipped_new_session", reply == "订单 DEMO-1004：已支付，已发货，无模拟退款记录，实付 29900 分。"
          and not_submitted(events))


def verify_lifecycle(turn, check, active_records, folder, cursor):
    view = "查看我的查单顺序偏好。"
    delete = "删除我的查单顺序偏好。"
    unset = "尚未设置订单状态答复顺序偏好。"
    deleted = "已删除订单状态答复顺序偏好。"
    active_event = OrderPreferenceEvent.ACTIVATED.value

    def applied(rows):
        return [(row["id"], row["memory"], row["metadata"].get(OrderPreferenceLimits.REVISION_METADATA)) for row in rows]
    view_session, reply, _ = turn(view)
    check("initially_unset", reply == unset)
    _, _, events = turn(EXPLICIT, fault="duplicate")
    first, = active_records()
    check("duplicate_ignores_same_authorization", any(e.get("replay_ignored") for e in events))
    _, reply, _ = turn(view, session=view_session)
    check("restart_reads_saved_value", reply == first["memory"])
    _, reply, _ = turn(view, fault="other_consumer")
    check("other_consumer_cannot_view", reply == unset)
    _, reply, _ = turn(delete, fault="other_consumer")
    check("other_consumer_cannot_delete", reply == deleted and active_records() == [first])

    def overlap(new_command, new_fault):
        prior, = active_records()
        with TemporaryDirectory(dir=folder) as place, ThreadPoolExecutor(max_workers=1) as executor:
            directory = Path(place)
            older = executor.submit(turn, EXPLICIT, fault=f"wait@{directory}")
            try:
                deadline = monotonic() + 70
                while not (directory / "waiting").exists() and monotonic() < deadline and not older.done():
                    sleep(0.1)
                assert (directory / "waiting").exists(), "待比较的旧授权没有到达提取入口"
                if new_command == EXPLICIT:
                    _, reply, _ = turn(view, session=view_session)
                    key = f"candidate_invisible_before_review_{new_fault}"
                    check(key, reply == prior["memory"])
                newer = turn(new_command, fault=new_fault)
            finally:
                (directory / "release").touch()
            return older.result(), newer

    old, new = overlap(EXPLICIT, "equivalent")
    revised, = active_records()
    check("concurrent_correction_keeps_single_current", revised["id"] == first["id"]
          and revised["memory"] != first["memory"]
          and any(e["event"] == active_event for e in new[2])
          and not any(e["event"] == active_event for e in old[2]))
    _, reply, _ = turn(view, session=view_session)
    check("old_session_reads_corrected_value", reply == revised["memory"])
    _, reply, _ = turn(LOOKUP)
    check("new_session_uses_corrected_value", reply == PRIORITY)

    _, _, events = turn(EXPLICIT, fault="save")
    check("write_failure_preserves_active", not any(e["event"] == active_event for e in events)
          and applied(active_records()) == applied([revised]))
    old, new = overlap(EXPLICIT, "save")
    check("failed_newest_request_blocks_earlier_completion", not any(
        entry["event"] == active_event for turn_events in (old[2], new[2]) for entry in turn_events
    ) and applied(active_records()) == applied([revised]))
    _, reply, _ = turn(LOOKUP)
    check("write_failure_preserves_reply", reply == PRIORITY)
    _, _, events = turn(EXPLICIT)
    check("retry_publishes_once", any(e["event"] == active_event for e in events) and len(active_records()) == 1)

    before_receipt, = active_records()
    _, _, events = turn(EXPLICIT, fault="lost_receipt")
    recovered, = active_records()
    revision_key = OrderPreferenceLimits.REVISION_METADATA
    check("lost_receipt_uses_authoritative_readback", any(e["event"] == active_event for e in events)
          and any(e.get("reason") == "lost_receipt" for e in events) and recovered["id"] == before_receipt["id"]
          and recovered["metadata"][revision_key] > before_receipt["metadata"][revision_key])

    old, new = overlap(delete, "none")
    check("concurrent_delete_blocks_late_activation", new[1] == deleted and active_records() == []
          and not any(e["event"] == active_event for e in old[2]))
    cursor.execute(
        "INSERT INTO conversation_summaries "
        "(session_id, revision, covered_through_sequence, summary_text, generation_event_id, created_at) "
        "VALUES (%s, 1, 1, %s, 'isolated-old-habit', UTC_TIMESTAMP(6))",
        (old[0], EXPLICIT),
    )
    _, reply, events = turn("", session=old[0], history=True)
    check("reading_old_conversation_does_not_replay", EXPLICIT in reply
          and not any(e["event"] == OrderPreferenceEvent.SUBMITTED.value for e in events) and active_records() == [])
    _, reply, events = turn(view, session=old[0])
    check("archived_summary_does_not_restore_deleted_value", reply == unset
          and not any(e["event"] == OrderPreferenceEvent.SUBMITTED.value for e in events))
    _, reply, _ = turn(view, session=view_session)
    check("old_session_reads_deleted_value", reply == unset)
    _, reply, _ = turn(LOOKUP)
    check("new_session_uses_default_after_delete", reply == DEFAULT)
    turn(EXPLICIT)
    check("new_instruction_can_set_after_delete", len(active_records()) == 1)
    _, reply, _ = turn("把那条查到未发货订单就先报发货状态的设置删掉。")
    check("natural_deletion", reply == deleted and active_records() == [])


def verify(development, services, evidence, *, confirmation=False, answer_check=False, lifecycle=False, configured=False):
    settings = load_config(services)
    assert settings.policy is not None and settings.embedding is not None
    evidence["model"] = settings.qwen.model
    evidence["embedding"] = settings.embedding.model
    ticket = "04" if lifecycle or configured else "03" if confirmation or answer_check else "02"
    prefix = f"order_pref_{ticket}_{uuid4().hex}"
    mixed_scope = f"{prefix}_mixed"
    context_scope = f"{prefix}_context"
    configured_scope = f"{prefix}_configured"
    names = tuple(f"{scope}_{suffix}" for scope in (prefix, mixed_scope, context_scope, configured_scope)
                  for suffix in ("candidates", "active", "candidates_entities", "active_entities"))
    with TemporaryDirectory(prefix="order-preference-02-config-") as folder:
        payload = json.loads(development.read_text(encoding="utf-8-sig"))
        payload["qwen"] = asdict(settings.qwen)
        db_config = Path(folder) / "settings.json"
        db_config.write_text(json.dumps(payload), encoding="utf-8")

        with (
            isolated_order_database(db_config) as (config, cursor),
            order_mcp_process(config),
            ExitStack() as resources,
        ):
            cursor.execute("SELECT VERSION()")
            evidence["mysql"] = cursor.fetchone()[0]
            evidence["isolated_mysql_database"] = load_config(config).mysql.database
            if configured:
                evidence["isolated_collection_prefix"] = configured_scope
            run("cli", config, "--init-checkpoints")

            def turn(message, *, session=None, fault="none", scope=prefix, history=False):
                args = ("--session", session) if session else ()
                mode = ("--history",) if history else ("--message", message)
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, "--run-cli", str(config),
                                         str(services), scope, fault, *args, *mode],
                                        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=180)
                events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
                keep = {event.value for group in (OrderPreferenceEvent, EvidenceEvent) for event in group}
                keep.update((CaptureEvent.ORDER_PREFERENCE.value, "turn_completed", "intent", "node_failed"))
                observed = [e for e in events if e["event"] in keep]
                child_errors = [line for line in result.stderr.splitlines() if line.isidentifier()]
                evidence["turns"].append({"message": message, "stdout": result.stdout, "events": observed,
                                          "exit_code": result.returncode, "fault": fault, "child_errors": child_errors,
                                          "history": history})
                if fault == "configured_init_error":
                    diagnostic = "查单长期偏好的 Mem0 初始化失败。"
                    evidence["turns"][-1]["startup_diagnostic"] = diagnostic if diagnostic in result.stderr else None
                    return None, result.stdout, observed
                assert result.returncode == 0, (message, result.returncode, child_errors)
                sid, reply = result.stdout.rstrip("\n").split("\n", 1)
                print(message, "=>", reply.replace("\n", " / "), flush=True)
                return sid.removeprefix("会话："), reply, observed

            def occurs(events, event):
                return any(row["event"] == event.value for row in events)

            def check(name, condition):
                evidence.setdefault("checks", {})[name] = bool(condition)
                if not condition:
                    print(f"验收断言失败：{name}", flush=True)

            active_filter = {"user_id": CONSUMER_ID,
                             OrderPreferenceLimits.ACTIVATION_METADATA: OrderPreferenceState.ACTIVE.value}
            control = MilvusClient(uri=settings.policy.milvus_uri, token=settings.policy.milvus_token, timeout=10)
            resources.callback(control.close)
            evidence["milvus"] = control.get_server_version(timeout=10)
            assert not any(control.has_collection(name, timeout=10) for name in names)

            try:
                def active_records():
                    with memories(services, prefix) as (_, active):
                        return active.get_all(filters=active_filter)["results"]

                if configured:
                    _, stdout, events = turn(LOOKUP, scope=configured_scope, fault="configured_init_error")
                    startup = evidence["turns"][-1]
                    check("configured_cli_stops_on_mem0_init_error", startup["exit_code"] != 0 and not stdout
                          and startup["startup_diagnostic"] and occurs(events, OrderPreferenceEvent.STORE_UNAVAILABLE))
                    _, reply, _ = turn("查看我的查单顺序偏好。", scope=configured_scope, fault="configured")
                    check("configured_cli_uses_isolated_store", reply == "尚未设置订单状态答复顺序偏好。")
                    _, _, events = turn(EXPLICIT, scope=configured_scope, fault="configured")
                    check("configured_cli_activates", occurs(events, OrderPreferenceEvent.ACTIVATED))
                    _, reply, events = turn(LOOKUP, scope=configured_scope, fault="configured_recall_error")
                    check("configured_cli_uses_default_after_recall_error", reply == DEFAULT
                          and occurs(events, OrderPreferenceEvent.FAILED))
                    _, reply, _ = turn(LOOKUP, scope=configured_scope, fault="configured")
                    check("configured_cli_recalls_across_processes", reply == PRIORITY)
                    _, reply, _ = turn("删除我的查单顺序偏好。", scope=configured_scope, fault="configured")
                    check("configured_cli_deletes", reply == "已删除订单状态答复顺序偏好。")
                    session, reply, _ = turn(HABIT, scope=configured_scope, fault="configured")
                    check("configured_cli_asks_confirmation", reply == CONFIRMATION)
                    _, _, events = turn("是", session=session, scope=configured_scope, fault="configured")
                    check("configured_cli_confirms", occurs(events, OrderPreferenceEvent.ACTIVATED))
                    _, reply, _ = turn(LOOKUP, scope=configured_scope, fault="configured")
                    check("configured_cli_uses_confirmed_preference", reply == PRIORITY)
                    reference = "我说的顺序是查到未发货订单时，在订单号后先说发货状态。"
                    session, _, _ = turn(reference, scope=configured_scope, fault="configured")
                    _, _, events = turn("今后查订单，就按我刚才说的顺序回答。", session=session,
                                        scope=configured_scope, fault="configured")
                    check("configured_cli_uses_explicit_user_reference", occurs(events, OrderPreferenceEvent.ACTIVATED))
                elif lifecycle:
                    verify_lifecycle(turn, check, active_records, folder, cursor)
                    evidence["strong_consistency"] = all(
                        control.describe_collection(name, timeout=10)["consistency_level"] == 0 for name in names[:2]
                    )
                    check("strong_consistency", evidence["strong_consistency"])
                elif answer_check:
                    session, reply, _ = turn(HABIT)
                    check("qualified_answer_started", reply == CONFIRMATION)
                    _, _, events = turn("可以不过只限海外件", session=session)
                    check("scope_change_never_submitted", not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    session, reply, _ = turn(HABIT)
                    check("affirmation_started", reply == CONFIRMATION)
                    courtesy = "好，以后就这样。"
                    _, _, events = turn(courtesy, session=session)
                    check("natural_affirmation_activated", occurs(events, OrderPreferenceEvent.ACTIVATED))
                    check("natural_affirmation_full_text", [e["input"] for e in events
                          if e["event"] == EvidenceEvent.EXTRACTION.value] == [[
                              {"role": "assistant", "content": CONFIRMATION}, {"role": "user", "content": courtesy},
                          ]])
                    _, reply, _ = turn(LOOKUP)
                    check("natural_affirmation_used", reply == PRIORITY)
                elif confirmation:
                    verify_confirmation(turn, check, active_records)
                    evidence["active"] = active_records()
                    evidence["strong_consistency"] = all(
                        control.describe_collection(name, timeout=10)["consistency_level"] == 0 for name in names[:2]
                    )
                    assert evidence["strong_consistency"]
                else:
                    _, reply, events = turn(EXPLICIT)
                    assert occurs(events, OrderPreferenceEvent.ACTIVATED), events
                    phases = [e["event"] for e in events]
                    assert phases.index("turn_completed") < phases.index(OrderPreferenceEvent.SUBMITTED.value)
                    assert "保存成功" not in reply
                    _, reply, events = turn(LOOKUP)
                    assert reply == PRIORITY, reply
                    check("ordinary_lookup", not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    with memories(services, prefix) as (candidates, active):
                        evidence["active"] = active.get_all(filters=active_filter)["results"]
                        assert len(evidence["active"]) == 1
                        assert Mem0OrderPreferences(candidates, active).recall("DEMO-USER-02", LOOKUP) == []
                    evidence["other_consumer_no_match"] = True
                    evidence["strong_consistency"] = all(control.describe_collection(name, timeout=10)["consistency_level"] == 0
                                                         for name in names[:2])
                    assert evidence["strong_consistency"]

                    for name, message in (
                        ("quoted", f"我在引用这句话：『{EXPLICIT}』"),
                        ("reported", f"客服转述了别人的要求：{EXPLICIT}"),
                        ("example", f"这只是一个示例：{EXPLICIT}"),
                        ("private", "今后查到订单未发货时，请紧接订单号说明发货状态和验证码 DEMO-TEST-ONE。"),
                    ):
                        _, _, events = turn(message)
                        check(name, not occurs(events, OrderPreferenceEvent.SUBMITTED))

                    session, reply, events = turn(TEMPORARY)
                    check("temporary", reply == AMOUNT_FIRST and not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    _, reply, events = turn(TEMPORARY, session=session)
                    check("repeated_temporary", reply == AMOUNT_FIRST and not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    _, reply, events = turn("那 DEMO-1001 现在怎么样了？", session=session)
                    check("natural_continuation", reply == PRIORITY and not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    _, reply, events = turn("这单现在怎么样？", session=session)
                    check("natural_followup_requires_number", reply == ORDER_NUMBER_REQUIRED
                          and not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    _, reply, events = turn("是 DEMO-1001，谢谢。", session=session)
                    check("natural_followup_after_number", reply == PRIORITY
                          and occurs(events, OrderPreferenceEvent.RECALLED)
                          and not occurs(events, OrderPreferenceEvent.SUBMITTED))

                    _, reply, events = turn(f"{TEMPORARY}{EXPLICIT}", scope=mixed_scope, fault="equivalent")
                    check("mixed_reply_and_activation", reply == AMOUNT_FIRST and occurs(events, OrderPreferenceEvent.ACTIVATED))
                    extracted = [e["input"] for e in events if e["event"] == EvidenceEvent.EXTRACTION.value]
                    check("mixed_authorization", [[m["content"] for m in messages] for messages in extracted] == [[EXPLICIT]])
                    _, reply, _ = turn(LOOKUP, scope=mixed_scope)
                    check("equivalent_candidate_read_back", reply == PRIORITY)

                    reference = "我说的顺序是查到未发货订单时，在订单号后先说发货状态。"
                    session, _, events = turn(reference, scope=context_scope)
                    check("context_without_authorization", not occurs(events, OrderPreferenceEvent.SUBMITTED))
                    _, _, events = turn("今后查订单，就按我刚才说的顺序回答。", session=session, scope=context_scope)
                    extracted = [e["input"] for e in events if e["event"] == EvidenceEvent.EXTRACTION.value]
                    check("reference_payload", len(extracted) == 1 and len(extracted[0]) == 2
                          and extracted[0][0]["content"] in reference)
                    check("reference_activation", occurs(events, OrderPreferenceEvent.ACTIVATED))
                    _, reply, events = turn(LOOKUP, scope=context_scope)
                    check("reference_read_back", reply == PRIORITY and occurs(events, OrderPreferenceEvent.RECALLED))

                    for fault in ("omit_condition", "omit_position", "unclear", "empty", "timeout", "save", "mark"):
                        _, reply, events = turn(EXPLICIT, fault=fault)
                        check(fault, reply == "我了解你的订单状态答复顺序要求。"
                              and not occurs(events, OrderPreferenceEvent.ACTIVATED))
                        if fault in {"omit_condition", "unclear"}:
                            scopes = [e["supported"] for e in events if e["event"] == OrderPreferenceEvent.SCOPE_CHECKED.value]
                            check(f"{fault}_candidate_checked", scopes == [True, False])
                        if fault == "omit_position":
                            reviews = [e["decision"] for e in events if e["event"] == OrderPreferenceEvent.REVIEWED.value]
                            check("omitted_position_review", len(reviews) == 1 and reviews[0]["same_position"] is False)
                        if fault in {"timeout", "save", "mark"}:
                            check(f"{fault}_observed", occurs(events, EvidenceEvent.FAULT)
                                  and occurs(events, OrderPreferenceEvent.FAILED))

                    unsupported = "以后查到订单因仓库积压还没发货时，把发货状态放在订单号后第一项。"
                    for name, message, fault in (
                        ("unsupported_condition", unsupported, "none"),
                        ("unsupported_exception", CROSS_BORDER_EXCEPTION, "none"),
                        ("omitted_exception", CROSS_BORDER_EXCEPTION, "omit_exception"),
                        ("ambiguous_condition", AMBIGUOUS_CONDITION, "assumed_unshipped"),
                    ):
                        _, _, events = turn(message, fault=fault)
                        extracted = [e["input"] for e in events if e["event"] == EvidenceEvent.EXTRACTION.value]
                        scopes = [json.loads(e["raw"]) for e in events if e["event"] == CaptureEvent.ORDER_PREFERENCE.value
                                  and e.get("schema") == OrderPreferenceApplicability.__name__ and e["valid"]]
                        check(name, [[m["content"] for m in messages] for messages in extracted] == [[message]]
                              and len(scopes) == 1
                              and scopes[0]["when_unshipped"] == PreferenceScopeCoverage.OTHER_FACTS.value
                              and isinstance(scopes[0]["other_fact_quote"], str)
                              and bool(scopes[0]["other_fact_quote"])
                              and scopes[0]["other_fact_quote"] in message
                              and not occurs(events, OrderPreferenceEvent.ACTIVATED))
                    _, _, events = turn(UNSUPPORTED_TARGET)
                    reviews = [e["decision"] for e in events if e["event"] == OrderPreferenceEvent.REVIEWED.value]
                    check("unsupported_priority_fact", len(reviews) == 1
                          and reviews[0]["candidate_first_after_order_id"] == OrderFact.PAID_AMOUNT.value
                          and not occurs(events, OrderPreferenceEvent.ACTIVATED))
                    _, reply, _ = turn(LOOKUP)
                    check("prior_record_survives_failures", reply == PRIORITY)
                    with memories(services, prefix) as (_, active):
                        actual = active.get_all(filters=active_filter)["results"]
                        key = OrderPreferenceLimits.REVISION_METADATA
                        check("active_records_unchanged", [
                            (row["id"], row["memory"], row["metadata"].get(key)) for row in actual
                        ] == [(row["id"], row["memory"], row["metadata"].get(key)) for row in evidence["active"]])
                        pending_filter = {**active_filter,
                                          OrderPreferenceLimits.ACTIVATION_METADATA: OrderPreferenceState.PENDING.value}
                        check("failed_updates_leave_no_new_pending_record", not active.get_all(filters=pending_filter)["results"])

                    for fault in ("read", "invalid_proposal", "missing_shipping"):
                        _, reply, events = turn(LOOKUP, fault=fault)
                        expected = WITHOUT_SHIPPING if fault == "missing_shipping" else DEFAULT
                        check(fault, reply == expected and occurs(events, EvidenceEvent.FAULT))
                    _, reply, _ = turn("查一下 DEMO-1004")
                    check("shipped", reply == "订单 DEMO-1004：已支付，已发货，无模拟退款记录，实付 29900 分。")
                    _, reply, events = turn("DEMO-1001 能退吗？")
                    check("eligibility", reply.startswith(DEFAULT) and "本轮仅解释资格" in reply
                          and "符合整单原路退款条件" in reply
                          and any(e.get("identifiers") for e in events if e["event"] == OrderPreferenceEvent.RECALLED.value))
                cursor.execute("SELECT COUNT(*) FROM refund_dispatches")
                assert cursor.fetchone() == (0,)
            finally:
                for name in names:
                    if control.has_collection(name, timeout=10):
                        control.drop_collection(name, timeout=10)
                evidence["isolated_mem0_removed"] = not any(control.has_collection(name, timeout=10) for name in names)
            assert evidence["isolated_mem0_removed"]
    evidence["isolated_mysql_removed"] = True
    assert all(evidence["checks"].values()), [name for name, passed in evidence["checks"].items() if not passed]


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run-cli"]:
        try:
            raise SystemExit(launch(sys.argv[2:]))
        except ImportError as error:
            name = error.name or "unknown_module"
            print(f"ImportError_{name.replace('.', '_')}", file=sys.stderr)
            raise SystemExit(1) from None
        except Exception as error:
            print(type(error).__name__, file=sys.stderr)
            raise SystemExit(1) from None
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--services-config", type=Path, default=ROOT / "config/local.json")
    parser.add_argument("--evidence", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--confirmation", action="store_true")
    mode.add_argument("--confirmation-answer-check", action="store_true")
    mode.add_argument("--lifecycle", action="store_true")
    mode.add_argument("--configured", action="store_true")
    opts = parser.parse_args()
    report = {"turns": []}
    try:
        verify(opts.config, opts.services_config, report, confirmation=opts.confirmation,
               answer_check=opts.confirmation_answer_check, lifecycle=opts.lifecycle, configured=opts.configured)
    finally:
        opts.evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
