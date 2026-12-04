"""退款会话归属和消息原文的持久化记录。"""

from datetime import datetime

from pydantic import Field

from config.limits import ConversationStorage, RefundLimits
from model.base import StrictModel
from model.refund.flow import ExchangeMessage
from model.refund.submission import RefundIdentifier


# 表示退款会话表的一行，供读取边界核对会话归属。
class ConversationSessionRecord(StrictModel):
    # 会话主键，也是 LangGraph 的线程编号。
    session_id: RefundIdentifier
    # 会话记录中的消费者编号，遗留空字符串与当前可信消费者不匹配。
    consumer_id: str = Field(max_length=RefundLimits.MAX_REFUND_IDENTIFIER_CHARS)
    # 会话创建时间，按 UTC 保存。
    created_at: datetime
    # 最近一次成功追加原文的时间，按 UTC 保存。
    updated_at: datetime


# 表示原文表的一行，复用原有会话角色与正文契约。
class ConversationMessageRecord(ExchangeMessage):
    # 会话编号，与序号共同标识一条原文。
    session_id: RefundIdentifier
    # 会话内从 1 开始递增的原文序号。
    sequence: int = Field(gt=0, le=ConversationStorage.MAX_MESSAGE_SEQUENCE)
    # 原文写入时间，按 UTC 保存。
    created_at: datetime


# 表示会话摘要表的一行，记录摘要覆盖的原文范围及生成来源。
class ConversationSummaryRecord(StrictModel):
    # 摘要所属会话，与版本号共同标识一条记录。
    session_id: RefundIdentifier
    # 同一会话内从 1 开始递增的摘要版本。
    revision: int = Field(gt=0, le=ConversationStorage.MAX_SUMMARY_REVISION)
    # 已摘要的最后一条消息序号，必须对应本会话的一条原文。
    covered_through_sequence: int = Field(gt=0, le=ConversationStorage.MAX_MESSAGE_SEQUENCE)
    # 较早会话的摘要文本，原文仍保存在消息表。
    summary_text: str
    # 关联本次生成摘要的事件，供回溯生成过程。
    generation_event_id: RefundIdentifier
    # 摘要生成并保存的 UTC 时间。
    created_at: datetime


# 表示数据库计算出的当前会话最末原文序号。
class ConversationSequenceRow(StrictModel):
    # 最末原文的序号，空会话取 0。
    last_sequence: int = Field(ge=0)


# 表示只读取原文入库时刻时的查询回执。
class ConversationMessageTimestamp(StrictModel):
    # 从 MySQL UTC 时钟取得的入库时刻，用于比较同一消费者跨会话的授权。
    created_at: datetime
