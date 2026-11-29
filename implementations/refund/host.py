"""接续退款会话、执行当前轮调查并保存原文。"""

from uuid import uuid4

import httpx

from config import AppConfig
from config.demo import CONSUMER_ID
from implementations.refund.conversations import MySQLConversationService
from implementations.refund.decision import QwenDecider
from implementations.refund.execution import RefundExecution
from implementations.refund.intent import PREFERENCE_GUIDANCE
from implementations.refund.investigation import execute_order
from implementations.refund.preference_intent import preference_confirmation, resolve_preference_turn
from implementations.refund.preferences import preference_reply
from interfaces.refund.preference import ManagePreferences
from interfaces.refund.storage import RefundDispatchService
from model.orders.status import OrderQueryStatus
from model.policy.status import PolicySearchMode
from model.refund.flow import ExchangeMessage, InvestigationStep, OrderToolEvent, OrderTurn, PolicyStep, PolicyToolEvent
from model.refund.preference import (
    ListPreferences, PreferenceAction, PreferenceEvent, PreferenceFollowUp, PreferenceFollowUpStage, PreferenceIntent,
    PreferenceResult, PreferenceStatus, ResponseDetail,
)
from model.refund.submission import RefundTurnSource
from model.refund.status import ConversationIntent, ConversationRole, OrderGoal
from utils.events import log_event
from utils.qwen_client import create_qwen_client
from workflows.refund import build_graph, load_refund_state, run_refund_turn


# 按启动配置载入或创建消费者会话，处理消息并保存原文与检查点。
def run_cli(
    args, saver, http: httpx.Client, *,
    settings: AppConfig, conversations: MySQLConversationService,
    dispatches: RefundDispatchService, preferences: ManagePreferences,
) -> int:

    # region 创建模型客户端并确定会话编号
    model = create_qwen_client(settings.qwen, http_client=http)
    session_id = args.session or conversations.create(CONSUMER_ID)
    trace_id: str | None = None
    live_trace: str | None = None
    preference: PreferenceIntent
    preference_result: PreferenceResult | None
    requested_detail: ResponseDetail | None
    # endregion

    # region 绑定调查和日志回调并构建退款流程
    # 为当前会话和请求关联标识输出结构化过程事件。
    def emit(event: str, **fields) -> None:

        # region 为当前会话和请求关联标识输出结构化过程事件
        log_event(event, session_id=session_id, trace_id=trace_id, **fields)
        # endregion

    # 将已验证的查单步骤交给订单调查执行器。-> EXECUTE用
    def investigate(step: InvestigationStep, trace_id: str) -> OrderToolEvent | None:

        # region 将已验证的查单步骤交给订单调查执行器
        event = execute_order(step, trace_id, emit, settings=settings)
        return event if isinstance(event, OrderToolEvent) else None
        # endregion

    # 将政策步骤交给 PolicyAgent，检索范围由外层图指定。
    def search(step: PolicyStep, trace_id: str, mode: PolicySearchMode) -> PolicyToolEvent | None:

        # region 按外层流程指定的范围执行政策调查
        event = execute_order(step, trace_id, emit, settings=settings, mode=mode)
        return event if isinstance(event, PolicyToolEvent) else None
        # endregion

    # 核对发送节点所属的轮次确实来自当前进程正在处理的新用户输入。
    def is_live(candidate_trace: str) -> bool:

        # region 与当前调用关联，恢复 checkpoint 时不把历史追踪标识当作授权
        return candidate_trace == live_trace
        # endregion

    # 按 candidate_trace 核对活跃轮次并选取本人订单状态答复详略，返回 None 时采用默认格式。
    def detail_for_status_reply(candidate_trace: str) -> ResponseDetail | None:

        # region 核对请求来自正在处理的新输入
        if not is_live(candidate_trace):

            # region 历史轮次采用默认详略
            return None
            # endregion

        # endregion

        # region 采用临时要求或显式命令取得的当前值，必要时查库
        if requested_detail is not None:

            # region 本轮明确指定的临时详略优先使用
            return requested_detail
            # endregion

        if (
            # 本轮未显式管理偏好，尚未取得当前值。
            preference_result is None
            or (
                # 本轮显式变更长期偏好的结果未确认。
                preference_result.status is PreferenceStatus.FAILED
                # 显式查看失败时沿用该结果，避免重复读取。
                and not isinstance(preference.command, ListPreferences)
            )
        ):

            # region 未取得当前值或写入失败时读取偏好，读不到时使用默认详略
            return preferences(ListPreferences(action=PreferenceAction.LIST)).detail
            # endregion

        return preference_result.detail
        # endregion

    decide = QwenDecider(model, emit)
    graph = build_graph(decide, investigate, emit, saver, search=search,
                        refund=RefundExecution(dispatches, settings, emit), is_live=is_live,
                        detail_for_status_reply=detail_for_status_reply)
    # endregion

    # region 校验会话归属，恢复历史和检查点并显示会话编号
    with conversations.open(session_id, CONSUMER_ID) as conversation:
        session_id = conversation.session_id
        restored, pending_nodes = load_refund_state(graph, session_id)
        trace_id = restored.trace_id if restored else None
        history = conversation.history()
        emit("session_loaded", messages=len(history), checkpoint=restored is not None,
             pending_nodes=list(pending_nodes))
    print(f"会话：{session_id}", flush=True)
    # endregion

    # region 仅请求历史时，输出已保存原文并结束本次命令
    if args.history:
        for stored in history:
            print(f"{stored.role}：{stored.content}")
        return 0
    # endregion

    # region 读取消费者消息，执行退款调查并输出回复
    while True:

        # region 读到输入结束或消费者中断时退出会话
        try:
            message = args.message if args.message is not None else input("你：")
        except (EOFError, KeyboardInterrupt):
            return 0
        # endregion

        if message.strip():

            # region 核对归属并在会话锁内保存原文、处理请求和记录答复
            with conversations.open(session_id, CONSUMER_ID) as conversation:
                trace_id = str(uuid4())
                sequence = conversation.append(ExchangeMessage(role=ConversationRole.USER, content=message))

                # region 仅接续当前消息紧邻的同会话待办，并执行本轮明确的偏好命令
                previous = conversation.preference_follow_up(sequence - 1) if sequence > 1 else None
                preference = resolve_preference_turn(message, previous, decide)
                requested_detail = preference.temporary_detail or preference.habit_detail
                command = preference.command
                preference_result = None
                follow_up = preference.repeated_follow_up
                confirm_detail = None
                outcome = None
                reply: str | None
                if command is not None:

                    # region 当前消息有显式命令时执行并记录偏好操作的真实回执
                    preference_result = preferences(command)
                    emit(PreferenceEvent.RESULT.value, action=command.action.value,
                         result=preference_result.model_dump(mode="json"))
                    outcome = preference_reply(command, preference_result)
                    # endregion

                # endregion

                if not preference.business_text:

                    # region 只有偏好内容时由 Host 直接回复并保留退款图状态
                    reply = outcome or preference.reply or PREFERENCE_GUIDANCE
                    confirm_detail = preference.habit_detail
                    # endregion

                else:

                    # region 执行分离后的业务请求并取得业务答复
                    turn = OrderTurn(history=conversation.history(), trace_id=trace_id, refund_source=RefundTurnSource(
                        consumer_id=CONSUMER_ID, session_id=session_id, source_message_sequence=sequence,
                    ), business_text=preference.business_text, status_order_id=preference.status_order_id)
                    live_trace = trace_id
                    try:
                        state = run_refund_turn(graph, session_id, turn)
                    finally:
                        live_trace = None
                    reply = state.reply
                    # endregion

                    # region 只在订单状态查询成功后确认，缺号时保存继续这次查单所需的详略
                    if (
                        # 本轮明确表达了详略。
                        requested_detail is not None
                        # 退款图已识别本轮请求。
                        and state.decision is not None
                        # 本轮是只读订单状态查询。
                        and state.decision.intent is ConversationIntent.ORDER_QUESTION
                        # 资格咨询仍使用原有待办机制。
                        and state.decision.order_goal is not OrderGoal.ELIGIBILITY
                    ):

                        # region 查单需要补号时保存本轮详略和待确认习惯，查到状态时才发起确认
                        if state.status_number_required:

                            # region 缺订单号时只保留查单待办，偏好确认尚未生效
                            follow_up = PreferenceFollowUp(stage=PreferenceFollowUpStage.ORDER_NUMBER,
                                                           detail=requested_detail,
                                                           confirmation_detail=preference.habit_detail)
                            # endregion

                        elif (
                            # 本轮得到可信订单事实。
                            state.order_result is not None
                            # 返回了消费者本人订单的状态。
                            and state.order_result.status is OrderQueryStatus.FOUND
                            # 状态答复采用了本轮选定的详略。
                            and state.response_detail is not None
                        ):

                            # region 取得状态以后按习惯详略询问是否用于以后查单
                            confirm_detail = preference.habit_detail
                            # endregion

                        # endregion

                    # endregion

                    # region 混合请求同时报告业务结果和确认的偏好操作回执
                    if outcome is not None:

                        # region 有偏好回执时合并独立的业务和偏好结果
                        if state.intent_failed:

                            # region 未识别到业务时使用兼顾查单和政策咨询的降级提示
                            reply = "本轮未能识别业务请求，请稍后再试。"
                            # endregion

                        reply = f"{reply}\n{outcome}" if reply else outcome
                        # endregion

                    # endregion

                # region 生成偏好确认问题，并将实际答复及关联待办一并保存
                if confirm_detail is not None:

                    # region 有适用的习惯时现在才开始等待偏好确认
                    question = preference_confirmation(confirm_detail)
                    reply = f"{reply}\n{question}" if preference.business_text or outcome else question
                    follow_up = PreferenceFollowUp(stage=PreferenceFollowUpStage.CONFIRMATION, detail=confirm_detail)
                    # endregion

                assert isinstance(reply, str)
                conversation.append(ExchangeMessage(role=ConversationRole.ASSISTANT, content=reply),
                                    preference_follow_up=follow_up)
                # endregion

            # endregion

            # region 显示本轮答复
            emit("turn_completed")
            print(reply, flush=True)
            # endregion

        # region 单条消息模式处理结束后退出
        if args.message is not None:
            return 0
        # endregion

    # endregion
