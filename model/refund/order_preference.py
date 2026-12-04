"""订单状态答复顺序偏好的识别、生效及召回契约。"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AliasPath, BeforeValidator, ConfigDict, Field

from config.limits import OrderPreferenceLimits
from model.base import StrictModel
from model.orders.presentation import OrderFact
from model.refund.flow import ExchangeMessage
from model.refund.submission import RefundIdentifier

FactValue = Annotated[OrderFact, BeforeValidator(OrderFact)]


# 标记已核对候选在权威集合中的可见性。
class OrderPreferenceState(StrEnum):
    PENDING = "pending"  # 已写入待确认记录，禁止下游召回。
    ACTIVE = "active"  # 发布已完成，可以参加本人语义召回。
    DELETED = "deleted"  # 当前无已生效偏好，仅保留阻止旧授权复活的顺序。


# 记录订单偏好隔离路径的实际进度。
class OrderPreferenceEvent(StrEnum):
    SUBMITTED = "order_preference_submitted"  # 已将当轮授权交给后台提取。
    TASK_REJECTED = "order_preference_task_rejected"  # 已登记的授权无法安排后台提取。
    EXTRACTION_EMPTY = "order_preference_extraction_empty"  # 原生提取未返回候选，保留当前值。
    SCOPE_CHECKED = "order_preference_scope_checked"  # 已从单一文本实际判定适用的业务范围。
    REVIEWED = "order_preference_reviewed"  # 模型已对候选偏好完成语义核对。
    REVIEW_REJECTED = "order_preference_review_rejected"  # 未找到通过语义核对的候选偏好。
    ACTIVATED = "order_preference_activated"  # 已生效偏好收到持久化成功回执。
    PUBLICATION_UNCONFIRMED = "order_preference_publication_unconfirmed"  # 无法确认权威存储是否提交生效。
    RECALLED = "order_preference_recalled"  # 搜索返回本消费者已生效的记录。
    FAILED = "order_preference_failed"  # 外部依赖或结构化输出无法完成本阶段。
    STORE_UNAVAILABLE = "order_preference_store_unavailable"  # 启动阶段无法打开偏好存储，对话退出。


# 区分后台任务失败时正在执行的业务阶段。
class OrderPreferenceTaskStage(StrEnum):
    EXTRACTION = "extraction"  # 从本轮可信授权提取候选。
    REVIEW = "review"  # 核对候选的场景、例外和展示位置。
    PUBLICATION = "publication"  # 核对授权顺序并写入当前生效记录。


# 描述答复完成后交给后台的独立授权快照。
class OrderPreferenceExtraction(StrictModel):
    model_config = ConfigDict(frozen=True)

    # 会话经过归属核验后确定的消费者标识。
    consumer_id: str
    # 已保存授权和本轮答复的会话编号。
    session_id: str
    # 本轮固定追踪标识，也用来关联执行器日志。
    trace_id: str
    # 最近一次成功登记的授权顺序。
    revision: str
    # 独立复制的相关用户原话或同会话确认问答。
    messages: tuple[ExchangeMessage, ...]
    # 当前用户消息原文，供后台核对授权语境。
    current_original: str
    # 为真时表示本轮已经核验独立请求的适用范围。
    scope_checked: bool


# 区分消费者习惯需要澄清还是已经可以提出具体确认。
class OrderPreferenceHabit(StrEnum):
    CLARIFY = "clarify"  # 顺序相关习惯缺少明确的适用条件或位置。
    CONFIRM = "confirm"  # 已明确在未发货时紧接订单号展示发货状态。


# 会话待办使用独立标识，历史详略待办不参与顺序偏好确认。
class OrderPreferenceFollowUpStage(StrEnum):
    CLARIFICATION = "order_sequence_clarification"  # 助手已询问尚缺的适用条件或位置。
    CONFIRMATION = "order_sequence_confirmation"  # 助手已提出具体的长期确认问题。
    STATUS_NUMBER = "order_sequence_status_number"  # 先等待状态查询补号，尚未提出偏好问题。
    ELIGIBILITY_NUMBER = "order_sequence_eligibility_id"  # 先等待资格咨询补号，尚未提出偏好问题。


# 随当前助手回复保存的短期偏好待办。
class OrderPreferenceFollowUp(StrictModel):
    # 助手在这一条回复中实际进入的阶段。
    stage: Annotated[OrderPreferenceFollowUpStage, BeforeValidator(OrderPreferenceFollowUpStage)]
    # 当前习惯所需的澄清或确认动作，业务补号后沿用。
    detail: Annotated[OrderPreferenceHabit, BeforeValidator(OrderPreferenceHabit)]


# 表示持久化会话待办中的新版顺序偏好记录。
class OrderPreferenceFollowUpRecord(OrderPreferenceFollowUp):
    # 持有会话锁并核对归属后使用的会话编号。
    session_id: RefundIdentifier
    # 发起待办的助手原文序号，从 1 开始递增。
    sequence: int = Field(gt=0)
    # 旧详略使用的字段，顺序偏好待办始终为空。
    confirmation_detail: None = None


# 区分消费者明确的长期要求、习惯、确认答复和本轮要求。
class OrderPreferenceIntent(StrictModel):
    # 本轮明确长期授权对应的一段连续原话，无授权时为空。
    explicit_quote: str | None
    # 只有授权包含明确指代时，才抄录解释指代所需的一段先前用户原话。
    context_quote: str | None
    # 本轮要求优先展示的业务项，位于订单号之后。未明确要求时为空。
    temporary_first: FactValue | None
    # 说明本轮候选含不受支持或不允许持久化的内容。
    unsupported_or_private: bool


# 扩展隔离识别契约以理解会话中的习惯和紧邻答复。
class OrderPreferenceConversationIntent(OrderPreferenceIntent):
    model_config = ConfigDict(title="OrderPreferenceIntent")

    # 本轮表达或澄清习惯的连续原话，无习惯依据时为空。
    habit_quote: str | None = None
    # 来自本人习惯原话的未发货适用条件，没有明确条件时为空。
    habit_unshipped_quote: str | None = None
    # 说明紧接订单号展示发货状态的本人原话，位置不明确时为空。
    habit_position_quote: str | None = None
    # 模型识别出的习惯类型，程序以原话依据判断能否发确认问题。
    habit: Annotated[OrderPreferenceHabit, BeforeValidator(OrderPreferenceHabit)] | None = None
    # 本轮针对紧邻确认问题的明确肯定原话，其余答复为空。
    affirmation_quote: str | None = None
    # 正在等待查单补号时，本轮只补充编号并未提出新需求。
    status_number_reply: bool = False


# 独立区分消费者正在补交原查单编号，还是发出了新指令。
class OrderPreferenceStatusNumberReply(StrictModel):
    # 本轮仅回答紧邻的查单补号问题时为真。
    status_number_reply: bool


# 判断完整答复是否原样采纳已核验的长期确认问题。
class OrderPreferenceAnswersConfirmation(StrictModel):
    # 完整答复同意原范围、展示及期限，没有例外或另起需求时为真。
    confirms_unchanged: bool


# 表示当前消费者可对本人已生效偏好执行的管理动作。
class OrderPreferenceManagement(StrEnum):
    VIEW = "view"  # 查看本人的当前有效值。
    DELETE = "delete"  # 删除本人的当前值，并结束较旧的写入授权。


# 对独立查看和删除请求提出操作及对应的本轮原话。
class OrderPreferenceManagementIntent(StrictModel):
    # 明确的本人管理动作，引用、无关或含糊指令填空。
    action: Annotated[OrderPreferenceManagement, BeforeValidator(OrderPreferenceManagement)] | None
    # 本轮独立管理动作的原话，供程序检查调用来源。
    quote: str | None


# 区分同一发货状态内的订单是否一致适用某条规则。
class PreferenceScopeCoverage(StrEnum):
    ALWAYS = "always"  # 此类订单全部适用规则。
    NEVER = "never"  # 此类订单均不适用规则。
    OTHER_FACTS = "depends_on_other_facts"  # 是否适用仍取决于此组内的其他事实。


# 将单一文本表示的适用范围投影到首批已支持的发货状态。
class OrderPreferenceApplicability(StrictModel):
    # 未发货适用条件的连续原话，没有明确条件时为空。
    unshipped_condition_quote: str | None
    # 未发货订单对该偏好规则的适用情况。
    when_unshipped: Annotated[PreferenceScopeCoverage, BeforeValidator(PreferenceScopeCoverage)]
    # 已发货订单对该偏好规则的适用情况。
    when_shipped: Annotated[PreferenceScopeCoverage, BeforeValidator(PreferenceScopeCoverage)]
    # 当还依赖额外事实时摘录对应原文，否则为空。
    other_fact_quote: str | None


# 表示候选场景、例外和位置与授权原话的核对结果。
class OrderPreferenceReview(StrictModel):
    # 候选与原话针对同一订单查询场景，且原话确有明确授权。
    same_scenario: bool
    # 候选完整保留原话中的例外及其作用范围。
    same_exceptions: bool
    # 候选保留所需优先项及其在答复中的位置。
    same_position: bool
    # 候选指定紧接订单号的唯一展示项，未明确指定时为空。
    candidate_first_after_order_id: FactValue | None


# 表示从当前消费者的已生效集合召回的一条偏好。
class ActiveOrderPreference(StrictModel):
    # Mem0 返回的已生效记录标识，用于校验排序提案的引用。
    identifier: str = Field(min_length=1)
    # 生效时通过语义核对的偏好文本。
    text: str = Field(min_length=1)


# 读取 Mem0 SDK 回执中发布和召回所需的字段，其余 SDK 字段不进入业务层。
class Mem0OrderPreferenceRecord(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 候选或已生效记录在 Mem0 中的标识。
    identifier: str = Field(validation_alias="id", min_length=1)
    # 原生提取或持久化的偏好文字。
    text: str = Field(validation_alias="memory", min_length=1)
    # 记录归属。写入回执可能省略，召回时必须与当前消费者一致。
    consumer_id: str | None = Field(default=None, validation_alias="user_id")
    # 应用写入的发布状态。原生候选和部分写入回执可能没有此值。
    state: Annotated[OrderPreferenceState, BeforeValidator(OrderPreferenceState)] | None = Field(
        default=None, validation_alias=AliasPath("metadata", OrderPreferenceLimits.ACTIVATION_METADATA),
    )
    # 当前值对应的授权顺序。工单 02 的隔离记录尚无此字段。
    revision: str | None = Field(default=None, validation_alias=AliasPath("metadata", OrderPreferenceLimits.REVISION_METADATA))
    # 写入及核对均已完成的当前权威记录。候选与待发布记录不携带此标记。
    current: bool = Field(default=False, validation_alias=AliasPath("metadata", OrderPreferenceLimits.CURRENT_METADATA))
    # 最近受理的授权顺序，即使提取或发布失败也可阻止较早任务覆盖。
    latest_authorization: str | None = Field(
        default=None, validation_alias=AliasPath("metadata", OrderPreferenceLimits.LATEST_AUTHORIZATION_METADATA),
    )


# 描述权威集合里经当前标记过滤后返回的一条本人偏好记录。
class Mem0CurrentOrderPreference(Mem0OrderPreferenceRecord):
    # 权威记录必须带有消费者标识，由接入层核对是否属于本次请求。
    consumer_id: str = Field(validation_alias="user_id", min_length=1)
    # 权威记录必须区分已登记、已生效及已删除状态。
    state: Annotated[OrderPreferenceState, BeforeValidator(OrderPreferenceState)] = Field(
        validation_alias=AliasPath("metadata", OrderPreferenceLimits.ACTIVATION_METADATA),
    )
    # SDK 按当前标记筛选后返回的记录必须带此标记。
    current: Literal[True] = Field(validation_alias=AliasPath("metadata", OrderPreferenceLimits.CURRENT_METADATA))


# 表示应用保存到 Mem0 权威集合的生命周期字段，沿用已约定的外部键名。
class OrderPreferencePublication(StrictModel):
    # 记录目前是待发布、已生效还是已删除。
    state: OrderPreferenceState = Field(serialization_alias=OrderPreferenceLimits.ACTIVATION_METADATA)
    # 确认为本人当前权威记录时为真，首次写入待核对时不设置。
    current: bool | None = Field(default=None, serialization_alias=OrderPreferenceLimits.CURRENT_METADATA)
    # 实际生效或删除的授权顺序，首次登记尚未发布时不设置。
    revision: str | None = Field(default=None, serialization_alias=OrderPreferenceLimits.REVISION_METADATA)
    # 已经受理的最新授权顺序，用于跳过旧任务。
    latest_authorization: str | None = Field(
        default=None, serialization_alias=OrderPreferenceLimits.LATEST_AUTHORIZATION_METADATA,
    )


# 表示答复模型结合当次订单事实提出的展示方案。
class OrderPreferenceProposal(StrictModel):
    # 本轮采用的一条已生效记录标识，无适用偏好时为空。
    identifier: str | None
    # 按建议顺序排列的业务字段，字段值仍由程序从业务结果读取。
    fields: list[FactValue]


# 读取 Mem0 原生提取响应中的候选，SDK 保留其他提取元数据。
class Mem0ExtractedCandidate(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 候选的非空偏好原文，交由 Mem0 写入隔离存储。
    text: str = Field(pattern=r"\S")


# 区分成功返回的候选数组和无法采用的模型回执。
class Mem0ExtractionResponse(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 没有候选时返回空数组，字段仍须存在。
    memory: list[Mem0ExtractedCandidate]
