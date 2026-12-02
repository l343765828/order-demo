"""把明确授权转为已生效偏好，并提议本人订单的答复顺序。"""

import json
import re
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Final

from openai import OpenAIError
from sqlalchemy.exc import SQLAlchemyError

from config.limits import OrderPreferenceLimits, RefundLimits
from implementations.refund.intent import ORDER_NUMBER, QUOTED_TEXT, status_number_answer
from implementations.refund.order_preference_prompts import (
    CHECK_ORDER_PREFERENCE_ANSWER, CLASSIFY_ORDER_PREFERENCE_SCOPE, CLARIFY_ORDER_PREFERENCE, MANAGE_ORDER_PREFERENCE,
    PROPOSE_ORDER_PREFERENCE,
    RECOGNIZE_EXPLICIT_ORDER_PREFERENCE,
    RECOGNIZE_ORDER_PREFERENCE, RECOGNIZE_STATUS_NUMBER_REPLY, REVIEW_CONFIRMED_ORDER_PREFERENCE,
    REVIEW_ORDER_PREFERENCE,
)
from interfaces.refund.decision import Decide
from interfaces.refund.order_preference import (
    OrderPreferencePublicationUnconfirmed, OrderPreferenceStorageError, OrderPreferenceStore,
)
from model.orders.presentation import DEFAULT_ORDER_FACTS, OrderFact
from model.orders.query import OrderDetails
from model.orders.status import ShippingStatus
from model.refund.flow import ExchangeMessage, OrderState
from model.refund.order_preference import (
    OrderPreferenceAnswersConfirmation, OrderPreferenceApplicability, OrderPreferenceConversationIntent,
    OrderPreferenceEvent, OrderPreferenceExtraction, OrderPreferenceFollowUp,
    OrderPreferenceFollowUpStage,
    OrderPreferenceHabit, OrderPreferenceIntent, OrderPreferenceManagement, OrderPreferenceManagementIntent,
    OrderPreferenceProposal, OrderPreferenceReview,
    OrderPreferenceStatusNumberReply, OrderPreferenceTaskStage, PreferenceScopeCoverage,
)
from model.refund.status import ConversationRole, OrderGoal

_PRIVATE_CONTENT = re.compile(
    r"验证码|密码|密钥|身份证|手机号|访问令牌|\b(?:Bearer|api[_ -]?key)\b|"
    r"(?<![0-9])(?:1[3-9][0-9]{9}|[0-9]{17}[0-9X])(?![0-9])",
    re.IGNORECASE,
)
_ATTRIBUTED_QUOTE_LEAD = re.compile(r"(?:引用|转述|示例|举例|比如|例如|假设)[^。！？!?；;\n：:]*[：:]\s*$")
_SHIPPING_FIRST = (OrderFact.ORDER_ID, OrderFact.SHIPPING,
                   *(fact for fact in DEFAULT_ORDER_FACTS[1:] if fact is not OrderFact.SHIPPING))
_CONFIRMATION_QUESTION: Final = "以后查询未发货的订单时，要在订单号后第一项展示发货状态吗？"
_CLARIFICATION_QUESTION: Final = "你希望在查到什么样的订单时优先展示发货状态？要把它放在订单号后第一项吗？"
_AFFIRMATIVE_ANSWER: Final = "是"
_MANAGEMENT_TOPIC: Final = re.compile(r"偏好|顺序|顺位|记忆|记住|忘掉|忘记|设置|沿用|删除|删掉|移除|清除|取消")


# 核对一段原话确实来自消费者本人，而非引语或转述。
def _direct_quote(current: ExchangeMessage, quote: str) -> bool:

    # region 核对消费者角色及至少一处未被引用的原话
    quoted = list(QUOTED_TEXT.finditer(current.content))
    return current.role is ConversationRole.USER and any(
        not any(span.start() <= match.start() <= match.end() <= span.end() for span in quoted)
        and not _ATTRIBUTED_QUOTE_LEAD.search(current.content[:match.start()])
        for match in re.finditer(re.escape(quote), current.content)
    )
    # endregion


# 按既有业务图的补号结果判断是否接续此前推迟的偏好问题。
def continued_order_preference_habit(previous: OrderPreferenceFollowUp, state: OrderState, *,
                                     status_number_reply: Callable[[], bool]) -> OrderPreferenceHabit | None:

    # region 采用当前业务图已经确认的查询目标和查单结果
    goal = state.decision.order_goal if state.decision is not None else None
    order_found = state.order_result is not None and state.order_result.order is not None
    match previous.stage:
        case OrderPreferenceFollowUpStage.STATUS_NUMBER:

            # region 状态查询继续等待补号或取得订单时保留习惯
            still_waiting = state.status_number_required and state.decision is None
            if (
                # 消费者只回应了补号问题，仍需重复询问编号。
                still_waiting
                or (
                    # 业务已取得本人订单的状态。
                    goal is OrderGoal.STATUS
                    # 本轮有可展示的实际订单事实。
                    and order_found
                    # 消费者补交原查询的编号。
                    and status_number_reply()
                )
            ):

                # region 沿用原状态查询附带的习惯
                return previous.detail
                # endregion

            # endregion

        case OrderPreferenceFollowUpStage.ELIGIBILITY_NUMBER:

            # region 资格咨询恢复原问题且取得本人订单时保留习惯
            if (
                # 业务结果属于退款资格咨询。
                goal is OrderGoal.ELIGIBILITY
                # 业务图沿用了原咨询问题。
                and state.eligibility_question_continued
                # 当次查询取得了本人订单事实。
                and order_found
            ):

                # region 沿用原资格咨询附带的习惯
                return previous.detail
                # endregion

            # endregion

    return None
    # endregion


# 复用当前消费者身份、结构化模型和偏好存储边界处理隔离验收路径。
class OrderPreferences:
    # 绑定本会话已经验证的消费者，不接收从原话提取的消费者标识。
    def __init__(self, store: OrderPreferenceStore, decide: Decide, consumer_id: str, *,
                 serialize: Callable[[str], AbstractContextManager[bool]]) -> None:

        # region 绑定模型、存储和可信消费者
        self._store = store
        self._decide = decide
        self._consumer_id = consumer_id
        self._serialize = serialize
        # endregion

    # 写入或登记偏好时等待当前消费者的锁，未取得锁时终止本次写操作。
    @contextmanager
    def _locked(self, consumer_id: str) -> Iterator[None]:

        # region 统一校验写入锁并在操作结束后由调用策略释放
        with self._serialize(consumer_id) as acquired:
            if not acquired:

                # region 写入锁被占用时保留当前权威状态
                raise OrderPreferenceStorageError("当前消费者的偏好写入正忙")
                # endregion

            yield
        # endregion

    # 在退款工作流之外识别本轮答复顺序要求，模型失效时不启用任何偏好。
    def recognize(self, history: list[ExchangeMessage], emit: Callable[..., None], *,
                  follow_up: OrderPreferenceFollowUp | None = None) -> OrderPreferenceConversationIntent | None:

        # region 与本轮业务意图共享会话长度限制
        if sum(len(message.content) for message in history) > RefundLimits.MAX_CONVERSATION_HISTORY_CHARS:

            # region 会话过长时由业务流程给出提示，无需识别偏好
            return None
            # endregion

        # endregion

        # region 复用已验收的独立契约识别当前长期授权和临时要求
        recent = history[-OrderPreferenceLimits.CONTEXT_MESSAGES:]
        dialogue = json.dumps([message.model_dump(mode="json") for message in recent], ensure_ascii=False)
        direct = None
        try:
            direct = self._decide(OrderPreferenceIntent, RECOGNIZE_EXPLICIT_ORDER_PREFERENCE.substitute(history=dialogue))
        except (OpenAIError, ValueError):

            # region 识别失败时仍可处理同会话偏好问答
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceIntent.__name__)
            # endregion

        # endregion

        # region 有独立长期原话时直接沿用既有授权，其他轮次理解习惯和肯定答复
        trusted = direct.model_dump() if direct is not None else {
            "explicit_quote": None, "context_quote": None, "temporary_first": None, "unsupported_or_private": False,
        }
        if (
            # 本轮直接要求长期沿用的原话已经得到识别。
            direct is not None
            # 授权片段具备可信来源及可持久化的原话。
            and self.authorized_messages(history, direct)
            # 可核验的指代请求保留本人原话，其他请求先判断是不是紧邻确认。
            and (
                # 指代独立请求有可回查的同一消费者原话。
                direct.context_quote is not None
                # 会话不存在紧邻的偏好待办。
                or follow_up is None
                # 紧邻待办不是需要判断当前答复的确认问题。
                or follow_up.stage is not OrderPreferenceFollowUpStage.CONFIRMATION
            )
        ):

            # region 直接授权独立处理，无需识别未经确认的习惯
            return OrderPreferenceConversationIntent(**trusted)
            # endregion

        try:
            prompt = RECOGNIZE_ORDER_PREFERENCE.substitute(
                follow_up=follow_up.stage.value if follow_up is not None else "无",
                history=dialogue,
            )
            if (
                # 当前会话有经过核验的紧邻待办。
                follow_up is not None
                # 本轮回复针对正在等待的场景或位置澄清。
                and follow_up.stage is OrderPreferenceFollowUpStage.CLARIFICATION
            ):

                # region 允许使用这次澄清所针对的前一条消费者原话
                instructions, _, data = prompt.rpartition("\n")
                prompt = f"{instructions}\n{CLARIFY_ORDER_PREFERENCE}\n{data}"
                # endregion

            contextual = self._decide(OrderPreferenceConversationIntent, prompt)
            if (
                # 当前确有紧邻的偏好澄清待办。
                follow_up is not None
                # 只有澄清可以承接提问之前的本人习惯。
                and follow_up.stage is OrderPreferenceFollowUpStage.CLARIFICATION
                # 识别把早前习惯当作本轮需要核对的片段。
                and contextual.habit_quote != history[-1].content
                # 本轮全文可以回查为消费者补充的条件或位置。
                and history[-1].content in (contextual.habit_unshipped_quote, contextual.habit_position_quote)
            ):

                # region 用本轮补充的原话接续澄清，保留模型摘录的前一项依据
                contextual = contextual.model_copy(update={"habit_quote": history[-1].content})
                # endregion

            return contextual.model_copy(update=trusted)
        except (OpenAIError, ValueError):

            # region 识别失败时使用正常业务路径
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceConversationIntent.__name__)
            return OrderPreferenceConversationIntent(**trusted)
            # endregion

        # endregion

    # 校验长期要求取自当轮用户，并按需保留解释指代所需的先前用户原话。
    def authorized_messages(self, history: list[ExchangeMessage], intent: OrderPreferenceIntent) -> list[ExchangeMessage]:

        # region 验证长期授权确实出现在本轮消费者原话中
        current = history[-1]
        quote = intent.explicit_quote
        if (
            # 本轮没有明确长期请求。
            not quote
            # 模型标记包含不允许持久化的内容。
            or intent.unsupported_or_private
            # 候选授权原话没有出现在本轮消费者本人发言中。
            or not _direct_quote(current, quote)
        ):

            # region 无可信授权时跳过提取
            return []
            # endregion

        # endregion

        # region 只在请求包含需要解释的指代时补充具备来源的用户原文
        texts = [quote]
        context = intent.context_quote
        if context is not None:
            recent = history[-OrderPreferenceLimits.CONTEXT_MESSAGES:-1]
            if (
                # 模型未提供足以解释指代的原话。
                not context.strip()
                # 该片段不属于近期消费者原话。
                or not any(message.role is ConversationRole.USER and context in message.content for message in recent)
            ):

                # region 指代缺少对应的用户原文时跳过提取
                return []
                # endregion

            texts.insert(0, context)

        # endregion

        # region 过滤提交大小及禁止持久化的内容后保留用户角色
        if (
            # 原话总长度超出偏好提取所需范围。
            sum(map(len, texts)) > OrderPreferenceLimits.MAX_SOURCE_CHARS
            # 用户提供了不可持久化的凭据或身份信息。
            or any(_PRIVATE_CONTENT.search(text) is not None for text in texts)
        ):

            # region 禁止提交超限或敏感内容
            return []
            # endregion

        return [ExchangeMessage(role=ConversationRole.USER, content=text) for text in texts]
        # endregion

    # 核对会话待办与紧邻问答，仅返回自动提取所需的两条消息。
    def confirmed_messages(self, history: list[ExchangeMessage], intent: OrderPreferenceConversationIntent,
                           follow_up: OrderPreferenceFollowUp | None, emit: Callable[..., None]) -> list[ExchangeMessage]:

        # region 核对有效确认阶段、紧邻的助手问题与本轮肯定原话
        quote = intent.affirmation_quote
        if (
            # 当前同会话没有与紧邻回复关联的确认待办。
            follow_up is None
            # 当前待办仍处于澄清或业务补号阶段。
            or follow_up.stage is not OrderPreferenceFollowUpStage.CONFIRMATION
            # 识别结果没有明确的肯定原话。
            or not quote
            # 会话中没有前一条消息可供核对。
            or len(history) < 2
            # 前一条消息不是助手发出的回复。
            or history[-2].role is not ConversationRole.ASSISTANT
            # 前一条回复没有提出程序生成的具体确认问题。
            or history[-2].content.split("\n")[-1] != _CONFIRMATION_QUESTION
            # 肯定分句无法定位到当前消费者原话。
            or not _direct_quote(history[-1], quote)
            # 本轮包含不允许持久化的内容。
            or intent.unsupported_or_private
            # 拦截模型漏报的敏感内容。
            or _PRIVATE_CONTENT.search(history[-1].content) is not None
            # 问答合计超过提交限额。
            or len(_CONFIRMATION_QUESTION) + len(history[-1].content) > OrderPreferenceLimits.MAX_SOURCE_CHARS
        ):

            # region 未通过归属或授权检查时不提交任何消息
            return []
            # endregion

        # endregion

        # region 构造保留真实角色的问答，仅在整条答复原样采纳规则时提交
        exchange = [ExchangeMessage(role=ConversationRole.ASSISTANT, content=_CONFIRMATION_QUESTION), history[-1]]
        if history[-1].content.strip() == _AFFIRMATIVE_ANSWER:

            # region 工单明确约定紧邻具体确认时单说「是」足以授权
            return exchange
            # endregion

        try:
            answer = self._decide(OrderPreferenceAnswersConfirmation, CHECK_ORDER_PREFERENCE_ANSWER.substitute(
                exchange=json.dumps([message.model_dump(mode="json") for message in exchange], ensure_ascii=False),
            ))
            return exchange if answer.confirms_unchanged else []
        except (OpenAIError, ValueError):

            # region 无法确定消费者是否原样采纳规则时停止提取
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceAnswersConfirmation.__name__)
            return []
            # endregion

        # endregion

    # 取得本人当前习惯，调用方使用原话区分独立习惯与同轮业务请求。
    def habit(self, history: list[ExchangeMessage], intent: OrderPreferenceConversationIntent,
              follow_up: OrderPreferenceFollowUp | None) -> OrderPreferenceHabit | None:

        # region 只接受可回查且可以处理的当前习惯
        current = history[-1]
        quote = (intent.habit_quote or "").strip()
        if (
            # 模型未识别到需要处理的习惯原话。
            not quote
            # 结构化识别未认出消费者习惯。
            or intent.habit is None
            # 模型识别出不支持或不可持久化的内容。
            or intent.unsupported_or_private
            # 识别结果属于引用或无法在当轮消费者消息中找到。
            or not _direct_quote(current, quote)
            # 原话含不能进入偏好处理的敏感信息。
            or _PRIVATE_CONTENT.search(current.content) is not None
            # 将本轮具体订单的查询或补号误标为偏好时，没有独立的习惯分句。
            or ORDER_NUMBER.search(quote) is not None
        ):

            # region 保留通常的业务处理入口
            return None
            # endregion

        # endregion

        # region 条件与位置必须分别回查到本轮或同一次澄清针对的原话
        source = [quote]
        if (
            # 当前会话有与紧邻助手回复关联的待办。
            follow_up is not None
            # 助手正等待消费者补充习惯细节。
            and follow_up.stage is OrderPreferenceFollowUpStage.CLARIFICATION
            # 会话中有引起澄清的前一条消费者原话。
            and len(history) >= 3
            # 该条消息来自消费者本人。
            and history[-3].role is ConversationRole.USER
        ):

            # region 同一次澄清允许沿用紧邻的本人习惯依据
            source.append(history[-3].content)
            # endregion

        evidence = (intent.habit_unshipped_quote, intent.habit_position_quote)
        return (OrderPreferenceHabit.CONFIRM if all(part and part.strip() and any(part in text for text in source)
                                                   for part in evidence)
                else OrderPreferenceHabit.CLARIFY)
        # endregion

    # 在状态查询已取得订单且仍需区分自然补号和新查单时识别用户这句话。
    def status_number_reply(self, current: str, emit: Callable[..., None]) -> bool:

        # region 只能补号的现有格式直接确认，其他说法由模型理解
        if status_number_answer(current) is not None:

            # region 业务已有确定性补号结果时直接采用
            return True
            # endregion

        try:
            return self._decide(OrderPreferenceStatusNumberReply, RECOGNIZE_STATUS_NUMBER_REPLY.substitute(
                current=json.dumps(current, ensure_ascii=False),
            )).status_number_reply
        except (OpenAIError, ValueError):

            # region 无法识别为补号时保留业务答复并结束旧偏好待办
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceStatusNumberReply.__name__)
            return False
            # endregion

        # endregion

    # 根据当前习惯及业务补号状态生成将要显示的问题及对应会话待办。
    def follow_up_reply(self, habit: OrderPreferenceHabit, *, waiting: OrderPreferenceFollowUpStage | None,
                        ) -> tuple[str, OrderPreferenceFollowUp]:

        # region 等待业务补号时先只呈现业务问题
        if waiting is not None:

            # region 保留待处理习惯，等待业务接续后再询问
            return "", OrderPreferenceFollowUp(stage=waiting, detail=habit)
            # endregion

        # endregion

        # region 根据已具备的信息选择澄清或发出具体确认问题
        match habit:
            case OrderPreferenceHabit.CLARIFY:

                # region 条件或位置未明确时询问缺少的信息
                return _CLARIFICATION_QUESTION, OrderPreferenceFollowUp(
                    stage=OrderPreferenceFollowUpStage.CLARIFICATION, detail=habit,
                )
                # endregion

            case OrderPreferenceHabit.CONFIRM:

                # region 条件和位置明确后才提出长期确认问题
                return _CONFIRMATION_QUESTION, OrderPreferenceFollowUp(
                    stage=OrderPreferenceFollowUpStage.CONFIRMATION, detail=habit,
                )
                # endregion
        # endregion

    # 答复完成后在交给后台之前登记授权，即使后台仍忙也可阻止旧任务晚到。
    def reserve(self, revision: str, emit: Callable[..., None]) -> bool:

        # region 在消费者锁内登记授权，失败时记录原因并保留已生效状态
        try:
            with self._locked(self._consumer_id):
                return self._store.reserve(self._consumer_id, revision=revision)
        except OrderPreferencePublicationUnconfirmed:

            # region 无法核验登记回执时不启动提取
            emit(OrderPreferenceEvent.PUBLICATION_UNCONFIRMED.value)
            return False
            # endregion

        except (OrderPreferenceStorageError, SQLAlchemyError):

            # region 登记失败时正常保留本轮答复
            emit(OrderPreferenceEvent.FAILED.value)
            return False
            # endregion

        # endregion

    # 根据已登记的授权快照提取并发布候选；本轮原文只供模型核对授权语境。
    def activate(self, request: OrderPreferenceExtraction, emit: Callable[..., None]) -> None:

        # region 提取候选、核对授权范围并发布通过核对的偏好
        stage = OrderPreferenceTaskStage.EXTRACTION
        try:

            # region 从隔离存储提取候选并检查原话的适用范围
            emit(OrderPreferenceEvent.SUBMITTED.value)
            messages = list(request.messages)
            candidates = self._store.extract(request.consumer_id, messages)
            if not candidates:

                # region 原生提取为空，保留当前生效记录
                emit(OrderPreferenceEvent.EXTRACTION_EMPTY.value)
                return
                # endregion

            stage = OrderPreferenceTaskStage.REVIEW
            confirmed = messages[0].role is ConversationRole.ASSISTANT
            if (
                # 直接授权来自用户原话，尚未获得程序生成的适用条件。
                not confirmed
                # 消费者保留条件的独立请求尚未经程序核验。
                and not request.scope_checked
                # 用户原话缺少或扩大了首批可判定的范围。
                and not self._supports_shipping_scope("\n".join(message.content for message in messages), emit)
            ):

                # region 原话超出首批可判定范围，保留已有偏好
                return
                # endregion

            # endregion

            # region 逐条核对原话与提取结果，首次成功发布即结束
            for candidate in candidates:
                if _PRIVATE_CONTENT.search(candidate) is not None:

                    # region 候选含敏感内容时跳过核对及发布
                    continue
                    # endregion

                if not self._supports_shipping_scope(candidate, emit):

                    # region 候选条件缺失或依赖其他事实时不发布
                    continue
                    # endregion

                review_prompt = REVIEW_CONFIRMED_ORDER_PREFERENCE if confirmed else REVIEW_ORDER_PREFERENCE
                authorization = ([message.model_dump(mode="json") for message in messages] if confirmed
                                 else [message.content for message in messages])
                review = self._decide(OrderPreferenceReview, review_prompt.substitute(inputs=json.dumps({
                    "current_message": request.current_original,
                    "authorization": authorization, "candidate": candidate,
                }, ensure_ascii=False)))
                emit(OrderPreferenceEvent.REVIEWED.value, decision=review.model_dump(mode="json"))
                if (
                    # 候选完整保留用户授权的场景、例外及展示位置。
                    all((review.same_scenario, review.same_exceptions, review.same_position))
                    # 候选将首批支持的发货状态放在订单号后第一项。
                    and review.candidate_first_after_order_id is OrderFact.SHIPPING
                ):

                    # region 完整语义核对通过后才发布到已生效存储
                    stage = OrderPreferenceTaskStage.PUBLICATION
                    with self._locked(request.consumer_id):
                        identifier = self._store.publish(request.consumer_id, candidate, revision=request.revision)
                    if identifier is not None:

                        # region 只有当前授权实际生效时记录发布事件
                        emit(OrderPreferenceEvent.ACTIVATED.value, identifier=identifier)
                        # endregion

                    return
                    # endregion

            emit(OrderPreferenceEvent.REVIEW_REJECTED.value)
            # endregion

        except OrderPreferencePublicationUnconfirmed:

            # region 记录权威存储尚未核实的发布结果
            emit(OrderPreferenceEvent.PUBLICATION_UNCONFIRMED.value)
            # endregion

        except (OpenAIError, ValueError, OrderPreferenceStorageError, SQLAlchemyError):

            # region 提取、核对或保存失败时仅记录后台结果
            emit(OrderPreferenceEvent.FAILED.value, stage=stage.value)
            # endregion

        # endregion

    # 识别当前独立的偏好管理请求，受理范围只包含查看和删除本人记录。
    def management(self, current: ExchangeMessage, emit: Callable[..., None]) -> OrderPreferenceManagement | None:

        # region 会话普通业务不会调用偏好管理模型
        if _MANAGEMENT_TOPIC.search(current.content) is None:

            # region 当前未提及任何偏好管理主题，进入正常业务处理
            return None
            # endregion

        # endregion

        # region 对管理动作及原话归属做语义识别和程序校验
        try:
            result = self._decide(OrderPreferenceManagementIntent, MANAGE_ORDER_PREFERENCE.substitute(
                current=json.dumps(current.content, ensure_ascii=False),
            ))
        except (OpenAIError, ValueError):

            # region 无法识别时不改变偏好存储
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceManagementIntent.__name__)
            return None
            # endregion

        quote = result.quote or ""
        if (
            # 管理指令必须覆盖本轮，不能吞掉独立业务请求。
            quote.strip() == current.content.strip()
            # 不执行引用、示例和转述中的指令。
            and _direct_quote(current, quote)
        ):

            # region 只采用能够定位到消费者本人的动作
            return result.action
            # endregion

        return None
        # endregion

    # 从 Mem0 执行查看或删除，用户答复使用真实读取及删除结果。
    def manage(self, action: OrderPreferenceManagement, revision: str) -> str:

        # region 根据已核验的管理动作调用当前消费者的 Mem0 记录
        try:
            match action:
                case OrderPreferenceManagement.VIEW:

                    # region 直接读取权威生效值并返回当前内容
                    active = self._store.list_current(self._consumer_id)
                    return "\n".join(record.text for record in active) if active else "尚未设置订单状态答复顺序偏好。"
                    # endregion

                case OrderPreferenceManagement.DELETE:

                    # region 按消费者串行删除当前值，写入删除顺序以拒绝较早授权
                    with self._locked(self._consumer_id):
                        deleted = self._store.delete(self._consumer_id, revision=revision)
                    return ("已删除订单状态答复顺序偏好。" if deleted else "已有更新的偏好操作，本次删除没有生效。")
                    # endregion

        except (OrderPreferenceStorageError, SQLAlchemyError):

            # region 无法确认当前操作结果时提示稍后核对
            return "暂时无法确认订单状态答复顺序偏好的操作结果，请稍后再试。"
            # endregion

        # endregion

    # 若消费者在确认时转为另提长期要求，验证当轮原话能独立支撑适用范围。
    def independently_supported(self, messages: list[ExchangeMessage], emit: Callable[..., None]) -> bool:

        # region 只检查当轮与已核验的本人指代原话，排除助手确认问题
        try:
            return self._supports_shipping_scope("\n".join(message.content for message in messages), emit)
        except (OpenAIError, ValueError):

            # region 无法确认是完整的新要求时不触发提取
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceApplicability.__name__)
            return False
            # endregion

        # endregion

    # 每次只根据一段文本判断适用范围，避免核对候选时从授权补全遗漏的信息。
    def _supports_shipping_scope(self, text: str, emit: Callable[..., None]) -> bool:

        # region 独立分类，并按两项真实发货状态核对首批适用范围
        scope = self._decide(OrderPreferenceApplicability, CLASSIFY_ORDER_PREFERENCE_SCOPE.substitute(
            text=json.dumps(text, ensure_ascii=False),
        ))
        condition_quote = scope.unshipped_condition_quote
        supported = (
            scope.when_unshipped is PreferenceScopeCoverage.ALWAYS
            and scope.when_shipped is PreferenceScopeCoverage.NEVER
            and scope.other_fact_quote is None
            and condition_quote is not None
            and bool(condition_quote.strip())
            and condition_quote in text
        )
        emit(OrderPreferenceEvent.SCOPE_CHECKED.value, supported=supported)
        return supported
        # endregion

    # 依据已取得的订单事实校验排序，只返回需要前置的独立状态字段。
    def priority(self, history: list[ExchangeMessage], order: OrderDetails, goal: OrderGoal,
                 intent: OrderPreferenceIntent | None, emit: Callable[..., None]) -> OrderFact | None:

        # region 临时要求优先且只适用于普通订单状态查询
        if goal is OrderGoal.STATUS:
            temporary = intent.temporary_first if intent is not None else None
            if temporary in DEFAULT_ORDER_FACTS[1:]:

                # region 采用本轮明确提出的独立事实项
                return temporary
                # endregion

        # endregion

        # region 从本人已生效记录中语义召回，资格答复保留自己的业务展示项
        recent = history[-OrderPreferenceLimits.CONTEXT_MESSAGES:]
        query = "\n".join(message.content for message in recent if message.role is ConversationRole.USER)
        try:
            recalled = self._store.recall(self._consumer_id, query)
            emit(OrderPreferenceEvent.RECALLED.value, identifiers=[item.identifier for item in recalled])
            if (
                # 本人没有可用于本轮的已生效偏好。
                not recalled
                # 资格咨询沿用资格结论和依据的展示方法。
                or goal is OrderGoal.ELIGIBILITY
                # 现有记录的发货条件缺少业务事实，无法用于本轮。
                or order.shipping_status is None
            ):

                # region 无适用展示项或本轮为资格咨询时保留业务默认答复
                return None
                # endregion

            proposal = self._decide(OrderPreferenceProposal, PROPOSE_ORDER_PREFERENCE.substitute(inputs=json.dumps({
                "question": history[-1].content, "context": query, "facts": order.model_dump(mode="json"),
                "default_fields": DEFAULT_ORDER_FACTS,
                "active_preferences": [item.model_dump(mode="json") for item in recalled],
            }, ensure_ascii=False)))
        except (OpenAIError, ValueError, OrderPreferenceStorageError):

            # region 召回或模型输出异常时沿用业务默认顺序
            emit(OrderPreferenceEvent.FAILED.value, stage=OrderPreferenceProposal.__name__)
            return None
            # endregion

        # endregion

        # region 只接受引用本人已生效记录且保留完整原值的首批排序
        if (
            # 排序采用的记录确实来自本轮本人召回。
            proposal.identifier in {item.identifier for item in recalled}
            # 所有独立字段各出现一次，且只将发货状态提前到订单号后。
            and tuple(proposal.fields) == _SHIPPING_FIRST
            # 业务回执包含首批偏好要求的实际未发货状态。
            and order.shipping_status is ShippingStatus.UNSHIPPED
        ):

            # region 接受经过条件和字段顺序核验的前置项
            return OrderFact.SHIPPING
            # endregion

        return None
        # endregion
