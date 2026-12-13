"""接续退款会话、执行当前轮调查并保存原文。"""

from functools import partial
from typing import cast
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver

from config import AppConfig
from config.demo import CONSUMER_ID
from implementations.orders.reply import order_reply
from implementations.refund.conversations import MySQLConversationService
from implementations.refund.decision import QwenDecider
from implementations.refund.execution import RefundExecution
from implementations.refund.investigation import execute_order
from implementations.refund.order_preferences import OrderPreferences, continued_order_preference_habit
from interfaces.refund.order_preference import OrderPreferenceScheduler
from interfaces.refund.storage import RefundDispatchService
from model.policy.status import PolicySearchMode
from model.refund.flow import ExchangeMessage, InvestigationStep, OrderToolEvent, OrderTurn, PolicyStep, PolicyToolEvent
from model.refund.order_preference import OrderPreferenceExtraction, OrderPreferenceFollowUpStage
from model.refund.submission import RefundTurnSource
from model.refund.status import ConversationRole, HostEvent
from utils.events import log_event
from utils.qwen_client import QwenChatOpenAI
from workflows.refund import RefundGraph, build_graph, build_refund_history_graph, load_refund_state, run_refund_turn


# 核对会话归属，读取退款检查点和原文，并记录这次读取对应的会话状态。
def _restore_conversation(
    session_id: str, consumer_id: str, conversations: MySQLConversationService, graph: RefundGraph,
) -> tuple[str, str | None, list[ExchangeMessage]]:

    # region 在本人会话锁内读取原文和检查点状态
    with conversations.open(session_id, consumer_id) as conversation:
        session_id = conversation.session_id
        restored, pending_nodes = load_refund_state(graph, session_id)
        trace_id = restored.trace_id if restored is not None else None
        history = conversation.history()
        log_event(HostEvent.SESSION_LOADED.value, session_id=session_id, trace_id=trace_id,
                  messages=len(history), checkpoint=restored is not None, pending_nodes=list(pending_nodes))
    print(f"会话：{session_id}", flush=True)
    return session_id, trace_id, history
    # endregion


# 输出指定消费者会话的原文及检查点日志，只读取已有会话。
def print_refund_history(
    session_id: str, saver: BaseCheckpointSaver, *, conversations: MySQLConversationService, consumer_id: str,
) -> None:

    # region 读取本人会话并按保存顺序输出原文
    graph = build_refund_history_graph(saver)
    _, _, history = _restore_conversation(session_id, consumer_id, conversations, graph)
    for stored in history:
        print(f"{stored.role}：{stored.content}")
    # endregion


# 为 consumer_id 恢复或创建退款会话，使用 saver 保存 LangGraph checkpoint，并返回命令退出码。
# args.message 指定单条消息，省略时持续读取交互输入。正常 CLI 同时注入 preferences 和 preference_scheduler，
# 分别用于处理查单答复偏好和调度已授权的提取任务。隔离验证可省略偏好依赖。
def run_cli(
    args, saver: BaseCheckpointSaver, model: QwenChatOpenAI, *,
    settings: AppConfig, conversations: MySQLConversationService,
    dispatches: RefundDispatchService,
    consumer_id: str = CONSUMER_ID,
    preferences: OrderPreferences | None = None,
    preference_scheduler: OrderPreferenceScheduler | None = None,
) -> int:

    # region 使用指定会话编号或为当前消费者创建会话
    session_id = args.session or conversations.create(consumer_id)
    trace_id: str | None = None
    live_trace: str | None = None
    # endregion

    # region 绑定调查和日志回调并构建退款流程
    # 为当前会话和请求关联标识输出结构化过程事件。
    def emit(event: str, **fields) -> None:

        # region 为当前会话和请求关联标识输出结构化过程事件
        log_event(event, session_id=session_id, trace_id=trace_id, **fields)
        # endregion

    # 执行退款调查中的订单查询，要求取得完整订单事实。
    def investigate(step: InvestigationStep, trace_id: str) -> OrderToolEvent | None:

        # region 按应用配置执行退款调查的订单查询
        return execute_order(step, trace_id, emit, settings=settings)
        # endregion

    # 查看订单状态时允许发货状态缺失，仍可展示已取得的订单事实。
    def investigate_status(step: InvestigationStep, trace_id: str) -> OrderToolEvent | None:

        # region 读取可用于状态展示的本人订单事实
        return execute_order(step, trace_id, emit, settings=settings, allow_missing_shipping=True)
        # endregion

    # 执行退款流程给出的政策调查步骤，mode 指定政策检索范围。
    def search(step: PolicyStep, trace_id: str, mode: PolicySearchMode) -> PolicyToolEvent | None:

        # region 按外层流程指定的范围执行政策调查
        return execute_order(step, trace_id, emit, settings=settings, mode=mode)
        # endregion

    # 判断候选追踪标识是否属于本次调用正在处理的新消息，供退款提交前核对。
    def is_live(candidate_trace: str) -> bool:

        # region 核对本次退款提交所属轮次
        return candidate_trace == live_trace
        # endregion

    decide = QwenDecider(model, emit)
    graph = build_graph(decide, investigate, emit, saver, search=search,
                        refund=RefundExecution(dispatches, settings, emit), is_live=is_live,
                        investigate_status=investigate_status if preferences is not None else None)
    # endregion

    # region 恢复本人会话和检查点以接续对话
    session_id, trace_id, _ = _restore_conversation(session_id, consumer_id, conversations, graph)
    # endregion

    # region 逐轮处理消费者消息，保存并输出答复
    while True:

        # region 读取单条消息或交互输入，输入结束或中断时退出
        try:
            message = args.message if args.message is not None else input("你：")
        except (EOFError, KeyboardInterrupt):
            return 0
        # endregion

        # 去除首尾空白只用于判断消息内容，持久化始终使用消费者原文。
        trimmed_message = message.strip()
        if trimmed_message:

            # region 核对归属并在会话锁内保存原文、处理请求和记录答复
            with conversations.open(session_id, consumer_id) as conversation:
                trace_id = str(uuid4())
                sequence = conversation.append(ExchangeMessage(role=ConversationRole.USER, content=message))

                # region 从会话原文识别偏好请求并为授权或管理操作生成顺序标识
                # OrderTurn.history 来自当前会话按 conversation_messages.sequence 排序的原文，包含刚写入的消息。
                turn = OrderTurn(history=conversation.history(), trace_id=trace_id, refund_source=RefundTurnSource(
                    consumer_id=consumer_id, session_id=session_id, source_message_sequence=sequence,
                ))
                previous = None
                preference_intent = None
                habit = None
                habit_quote = None
                authorized: list[ExchangeMessage] = []
                scope_checked = False
                revision = None
                management = None
                if preferences is not None:

                    # region 读取紧邻回复的待办并识别本轮意愿
                    # 以下条件全部满足时，读取紧邻助手回复关联的偏好待办。
                    # 1. 本轮原文的 sequence 大于 1，即退款会话中还有前一条消息。
                    # 2. OrderTurn.history 中紧邻本轮原文的消息角色为 ConversationRole.ASSISTANT。
                    if sequence > 1 and turn.history[-2].role is ConversationRole.ASSISTANT:

                        # region 按当前会话和紧邻助手回复读取待办
                        previous = conversation.order_preference_follow_up(sequence - 1)
                        # endregion

                    preference_intent = preferences.recognize(turn.history, emit, follow_up=previous)
                    # endregion

                    # region 核对长期授权并识别需要追问的答复习惯
                    if preference_intent is not None:

                        # region 判断本轮可使用的授权与习惯原话
                        authorized = preferences.confirmed_messages(turn.history, preference_intent, previous, emit)
                        # 以下条件全部满足时，检查本轮原话能否独立形成长期授权。
                        # 1. confirmed_messages() 未从同会话问答取得有效授权。
                        # 2. 意图识别结果 preference_intent.affirmation_quote 未给出回答确认问题的原话。
                        if not authorized and preference_intent.affirmation_quote is None:

                            # region 本轮没有有效问答时使用明确长期请求入口
                            authorized = preferences.authorized_messages(turn.history, preference_intent)
                            # 以下条件全部满足时，核查本轮请求能否独立形成长期授权。
                            # 1. authorized_messages() 已取得本轮长期请求原话。
                            # 2. previous 是紧邻助手回复关联的偏好待办。
                            # 3. previous.stage 为 OrderPreferenceFollowUpStage.CONFIRMATION。
                            if (
                                authorized
                                and previous is not None
                                and previous.stage is OrderPreferenceFollowUpStage.CONFIRMATION
                            ):

                                # region 拦截不能独立成立的新授权，避免把附加条件送去提取
                                scope_checked = preferences.independently_supported(authorized, emit)
                                if not scope_checked:

                                    # region 当轮没有独立的可支持偏好时不启动后台任务
                                    authorized = []
                                    # endregion

                                # endregion

                            # endregion

                        habit = preferences.habit(turn.history, preference_intent, previous)
                        if habit is not None:

                            # region 仅用已验证的习惯原话判断是否还需执行业务
                            habit_quote = cast(str, preference_intent.habit_quote).strip()
                            # endregion

                        # endregion

                    # endregion

                    # region 识别偏好管理请求并取得所需的顺序标识
                    # 以下条件全部满足时，从本轮原话识别偏好查看或删除请求。
                    # 1. authorized 为空，本轮未取得新的长期授权。
                    # 2. habit 为空，本轮没有需要澄清或确认的答复习惯。
                    if not authorized and habit is None:

                        # region 识别本轮是否要求查看或删除本人偏好
                        management = preferences.management(turn.history[-1], emit)
                        # endregion

                    # 以下任意条件满足时，读取本轮原文对应的偏好操作顺序标识。
                    # 1. authorized 含有新的长期授权原话。
                    # 2. management 是本轮已识别的本人偏好管理操作。
                    if authorized or management is not None:

                        # region 根据本轮原文的存储时间和序号取得顺序标识
                        revision = conversation.order_preference_revision(sequence)
                        # endregion

                    # endregion

                # endregion

                # region 处理独立偏好请求或执行退款业务流程
                waiting = None
                if management is not None:

                    # region 读取或删除本人当前偏好并使用真实结果生成答复
                    # 管理操作由偏好服务识别，识别后已从本轮原文取得顺序标识。
                    reply = cast(OrderPreferences, preferences).manage(management, cast(str, revision))
                    # endregion

                # 以下条件全部满足时，答复已理解本轮独立的长期顺序要求。
                # 1. authorized 含有已经核验的长期授权原话。
                # 2. 授权中的最后一条消费者原话覆盖本轮消息全文。
                elif authorized and authorized[-1].content.strip() == trimmed_message:

                    # region 回应已经理解独立的长期顺序要求
                    reply = "我了解你的订单状态答复顺序要求。"
                    # endregion

                elif habit_quote == trimmed_message:

                    # region 只有习惯内容时直接进入偏好澄清或确认
                    reply = ""
                    # endregion

                else:

                    # region 执行本轮退款业务流程并取得答复
                    live_trace = trace_id
                    try:
                        state = run_refund_turn(graph, session_id, turn)
                    finally:
                        live_trace = None
                    # 退款图在 OrderState.reply 已生成时才到达 END，run_refund_turn() 将输出解析为 OrderState。
                    reply = cast(str, state.reply)
                    # endregion

                    # region 读取业务图返回的本人订单和查询目标
                    result = state.order_result
                    goal = state.decision.order_goal if state.decision is not None else None
                    # endregion

                    # region 根据业务结果安排补号或接续此前的偏好待办
                    if state.status_number_required:

                        # region 状态查询尚未取得编号
                        waiting = OrderPreferenceFollowUpStage.STATUS_NUMBER
                        # endregion

                    elif state.eligibility_question is not None:

                        # region 资格咨询尚未取得编号
                        waiting = OrderPreferenceFollowUpStage.ELIGIBILITY_NUMBER
                        # endregion

                    # 以下条件全部满足时，核对本轮是否接续紧邻回复留下的补号待办。
                    # 1. habit 为空，本轮没有识别出新的答复习惯。
                    # 2. previous 是紧邻助手回复关联的偏好待办。
                    if habit is None and previous is not None:

                        # region 只有同类业务接续补号时才沿用此前的习惯
                        habit = continued_order_preference_habit(
                            previous, state,
                            status_number_reply=partial(cast(OrderPreferences, preferences).status_number_reply,
                                                        message, emit),
                        )
                        # 以下条件全部满足时，清除偏好识别结果中的本轮临时顺序。
                        # 1. habit 来自已恢复的补号待办。
                        # 2. preference_intent 有本轮的偏好识别结果。
                        if habit is not None and preference_intent is not None:

                            # region 补号使用已有生效偏好或默认顺序
                            preference_intent = preference_intent.model_copy(update={"temporary_first": None})
                            # endregion

                        # endregion

                    # endregion

                    # region 对真实订单状态结果应用本轮或已生效的展示顺序
                    # 以下条件全部满足时，评估本人订单答复的展示优先项。
                    # 1. 当前入口已注入 preferences。
                    # 2. OrderState.order_result 已返回订单查询结果。
                    # 3. 查询结果的 order 含有本人订单事实。
                    # 4. OrderState.decision.order_goal 给出了本轮订单查询目标。
                    if (
                        preferences is not None
                        and result is not None
                        and result.order is not None
                        and goal is not None
                    ):

                        # region 只有验证通过的优先项能调整订单答复
                        priority = preferences.priority(turn.history, result.order, goal, preference_intent, emit)
                        if priority is not None:

                            # region 按经核验的顺序显示实际订单事实
                            reply = order_reply(result, priority=priority)
                            # endregion

                        # endregion

                    # endregion

                # endregion

                # region 持久化本轮答复及关联的偏好待办
                if habit is not None:

                    # region 普通业务答复在前，必要时在末尾追加偏好问题
                    question, follow_up = cast(OrderPreferences, preferences).follow_up_reply(habit, waiting=waiting)
                    reply = "\n".join(part for part in (reply, question) if part)
                    conversation.append(ExchangeMessage(role=ConversationRole.ASSISTANT, content=reply),
                                        order_preference_follow_up=follow_up)
                    # endregion

                else:

                    # region 本轮无偏好待办时只保存答复原文
                    conversation.append(ExchangeMessage(role=ConversationRole.ASSISTANT, content=reply))
                    # endregion

                # endregion

            # endregion

            # region 显示本轮答复
            emit(HostEvent.TURN_COMPLETED.value)
            print(reply, flush=True)
            # endregion

            # region 答复发布后仅将本轮授权交给独立后台处理
            # 以下条件全部满足时，登记本轮长期授权，登记成功后交给后台调度。
            # 1. 当前入口已注入 preference_scheduler。
            # 2. authorized 含有本轮已核验的长期授权原话。
            if preference_scheduler is not None and authorized:
                trace_event = partial(log_event, session_id=session_id, trace_id=trace_id)
                # 已授权的本轮消息经过偏好服务处理，并已取得顺序标识。
                authorized_revision = cast(str, revision)
                if cast(OrderPreferences, preferences).reserve(authorized_revision, trace_event):

                    # region 将登记成功的本轮授权快照交给偏好提取接口
                    preference_scheduler.schedule(OrderPreferenceExtraction(
                        consumer_id=consumer_id, session_id=session_id, trace_id=trace_id, revision=authorized_revision,
                        messages=tuple(item.model_copy() for item in authorized),
                        current_original=message, scope_checked=scope_checked,
                    ))
                    # endregion

            # endregion

        # region 单条消息模式处理结束后退出
        if args.message is not None:
            return 0
        # endregion

    # endregion
