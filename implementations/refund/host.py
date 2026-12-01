"""接续退款会话、执行当前轮调查并保存原文。"""

from concurrent.futures import Executor
from functools import partial
from uuid import uuid4

import httpx

from config import AppConfig
from config.demo import CONSUMER_ID
from implementations.orders.reply import order_reply
from implementations.refund.conversations import MySQLConversationService
from implementations.refund.decision import QwenDecider
from implementations.refund.execution import RefundExecution
from implementations.refund.investigation import execute_order
from implementations.refund.order_preferences import OrderPreferences, continued_order_preference_habit
from interfaces.refund.order_preference import OrderPreferenceStore
from interfaces.refund.storage import RefundDispatchService
from model.policy.status import PolicySearchMode
from model.refund.flow import ExchangeMessage, InvestigationStep, OrderToolEvent, OrderTurn, PolicyStep, PolicyToolEvent
from model.refund.order_preference import OrderPreferenceFollowUpStage
from model.refund.submission import RefundTurnSource
from model.refund.status import ConversationRole
from utils.events import log_event
from utils.qwen_client import create_qwen_client
from workflows.refund import build_graph, load_refund_state, run_refund_turn


# 按启动配置载入或创建消费者会话，处理消息并保存原文与检查点。
def run_cli(
    args, saver, http: httpx.Client, *,
    settings: AppConfig, conversations: MySQLConversationService,
    dispatches: RefundDispatchService,
    order_preferences: OrderPreferenceStore | None = None,
    preference_executor: Executor | None = None,
) -> int:

    # region 创建模型客户端并确定会话编号
    model = create_qwen_client(settings.qwen, http_client=http)
    session_id = args.session or conversations.create(CONSUMER_ID)
    trace_id: str | None = None
    live_trace: str | None = None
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

    # 隔离查询可展示仍然可用的事实，退款调查使用完整契约。
    def investigate_status(step: InvestigationStep, trace_id: str) -> OrderToolEvent | None:

        # region 读取可用于状态展示的本人订单事实
        event = execute_order(step, trace_id, emit, settings=settings, allow_missing_shipping=True)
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

    decide = QwenDecider(model, emit)
    preferences = (OrderPreferences(order_preferences, decide, CONSUMER_ID, serialize=conversations.order_preference_lock)
                   if order_preferences is not None else None)
    graph = build_graph(decide, investigate, emit, saver, search=search,
                        refund=RefundExecution(dispatches, settings, emit), is_live=is_live,
                        investigate_status=investigate_status if preferences is not None else None)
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

                # region 在会话锁内识别当前顺序要求并验证紧邻待办
                turn = OrderTurn(history=conversation.history(), trace_id=trace_id, refund_source=RefundTurnSource(
                    consumer_id=CONSUMER_ID, session_id=session_id, source_message_sequence=sequence,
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
                    if (
                        # 当前原文的序号前还有消息。
                        sequence > 1
                        # 会话历史包含可核对的紧邻原文。
                        and len(turn.history) >= 2
                        # 紧邻原文是助手发出的，不可能来自当前消费者。
                        and turn.history[-2].role is ConversationRole.ASSISTANT
                    ):

                        # region 按当前会话和紧邻助手回复读取待办
                        previous = conversation.order_preference_follow_up(sequence - 1)
                        # endregion

                    preference_intent = preferences.recognize(turn.history, emit, follow_up=previous)
                    # endregion

                    # region 有效确认只提交问答，明确长期请求沿用原话路径
                    if preference_intent is not None:

                        # region 判断本轮可使用的授权与习惯原话
                        authorized = preferences.confirmed_messages(turn.history, preference_intent, previous, emit)
                        if (
                            # 同会话问答没有形成有效授权。
                            not authorized
                            # 本轮没有被识别为对某个确认问题的答复。
                            and preference_intent.affirmation_quote is None
                        ):

                            # region 本轮没有有效问答时使用明确长期请求入口
                            authorized = preferences.authorized_messages(turn.history, preference_intent)
                            if (
                                # 模型把当轮识别成独立的未来要求。
                                authorized
                                # 这其实是针对刚提出的确认问题的答复，可能只有附加条件。
                                and previous is not None
                                # 只有确认回复可能错误借用问题中的适用范围。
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
                            habit_quote = (preference_intent.habit_quote or "").strip()
                            # endregion

                        # endregion

                    # endregion

                    # region 无需处理当轮长期授权或习惯时，识别独立的偏好管理请求
                    if (
                        # 本轮没有需要发布的新设置。
                        not authorized
                        # 本轮没有需要进一步澄清或确认的习惯。
                        and habit is None
                    ):

                        # region 明确管理本人的偏好时交给 Mem0 当前记录入口
                        management = preferences.management(turn.history[-1], emit)
                        # endregion

                    if (
                        # 新的长效设置已经获得可信授权。
                        authorized
                        # 本轮准备调用已生效偏好的管理操作。
                        or management is not None
                    ):

                        # region 用本轮消费者原文的持久化顺序处理重试及并发
                        revision = conversation.order_preference_revision(sequence)
                        # endregion

                    # endregion

                # endregion

                # region 独立顺序请求直接答复，其余请求使用现有业务流程
                waiting = None
                if (
                    # 当前入口已启用偏好处理。
                    preferences is not None
                    # 消费者明确独立查看或删除本人偏好。
                    and management is not None
                    # 本轮原话已存入同一会话。
                    and revision is not None
                ):

                    # region 读取或删除本人当前偏好并使用真实结果生成答复
                    reply = preferences.manage(management, revision)
                    # endregion

                elif (
                    # 本轮存在经过核验的长期授权。
                    authorized
                    # 授权原话覆盖本轮全文，无独立业务请求。
                    and authorized[-1].content.strip() == message.strip()
                ):

                    # region 回应已经理解独立的长期顺序要求
                    reply = "我了解你的订单状态答复顺序要求。"
                    # endregion

                elif habit_quote == message.strip():

                    # region 只有习惯内容时直接进入偏好澄清或确认
                    reply = ""
                    # endregion

                else:

                    # region 使用本轮原文执行既有业务流程
                    live_trace = trace_id
                    try:
                        state = run_refund_turn(graph, session_id, turn)
                    finally:
                        live_trace = None
                    assert isinstance(state.reply, str)
                    reply = state.reply
                    # endregion

                    # region 读取业务图返回的本人订单和查询目标
                    result = state.order_result
                    goal = state.decision.order_goal if state.decision is not None else None
                    # endregion

                    # region 从实际业务结果判断是否先等待补号或恢复此前的习惯
                    if state.status_number_required:

                        # region 状态查询尚未取得编号
                        waiting = OrderPreferenceFollowUpStage.STATUS_NUMBER
                        # endregion

                    elif state.eligibility_question is not None:

                        # region 资格咨询尚未取得编号
                        waiting = OrderPreferenceFollowUpStage.ELIGIBILITY_NUMBER
                        # endregion

                    if (
                        # 本轮没有提出新的习惯。
                        habit is None
                        # 紧邻回复有偏好待办可供判断。
                        and previous is not None
                        # 当前入口启用了顺序偏好处理。
                        and preferences is not None
                    ):

                        # region 只有同类业务接续补号时才沿用此前的习惯
                        habit = continued_order_preference_habit(
                            previous, state, status_number_reply=partial(preferences.status_number_reply, message, emit),
                        )
                        if (
                            # 本轮只是接续补号，习惯来自此前的短期待办。
                            habit is not None
                            # 模型识别结果可能带入上一轮答复顺序。
                            and preference_intent is not None
                        ):

                            # region 补号使用已有生效偏好或默认顺序
                            preference_intent = preference_intent.model_copy(update={"temporary_first": None})
                            # endregion

                        # endregion

                    # endregion

                    # region 对真实订单状态结果应用本轮或已生效的展示顺序
                    if (
                        # 隔离入口已注入完整偏好路径。
                        preferences is not None
                        # 业务图返回订单结果。
                        and result is not None
                        # 已取得查到的本人订单事实。
                        and result.order is not None
                        # 本轮目的是查看状态或资格咨询。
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

                # region 保存实际显示的答复及其对应的短期待办
                if (
                    # 当前入口已接入顺序偏好。
                    preferences is not None
                    # 本轮或刚接续的业务补号有待处理的习惯。
                    and habit is not None
                ):

                    # region 普通业务答复在前，必要时在末尾追加偏好问题
                    question, follow_up = preferences.follow_up_reply(habit, waiting=waiting)
                    reply = "\n".join(part for part in (reply, question) if part)
                    conversation.append(ExchangeMessage(role=ConversationRole.ASSISTANT, content=reply),
                                        order_preference_follow_up=follow_up)
                    # endregion

                else:

                    # region 没有新的偏好问题时只保存实际答复
                    conversation.append(ExchangeMessage(role=ConversationRole.ASSISTANT, content=reply))
                    # endregion

                # endregion

            # endregion

            # region 显示本轮答复
            emit("turn_completed")
            print(reply, flush=True)
            # endregion

            # region 答复发布后仅将本轮授权交给独立后台处理
            if (
                # 隔离接入配置了偏好存储。
                preferences is not None
                # 调用方管理后台执行和结束时的资源回收。
                and preference_executor is not None
                # 本轮原话确有可信长期授权。
                and authorized
                # 授权绑定在已确认的消费者消息序号和时间上。
                and revision is not None
            ):
                trace_event = partial(log_event, session_id=session_id, trace_id=trace_id)
                if preferences.reserve(revision, trace_event):

                    # region 将登记成功的授权异步提取，避免队列中的任务阻挡后来的授权
                    preference_executor.submit(preferences.activate, authorized, message, trace_event,
                                               revision=revision, scope_checked=scope_checked)
                    # endregion
            # endregion

        # region 单条消息模式处理结束后退出
        if args.message is not None:
            return 0
        # endregion

    # endregion
