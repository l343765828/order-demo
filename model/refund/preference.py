"""消费者跨会话答复偏好的命令、结果和持久化实体。"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, model_validator

from config.limits import PreferenceLimits
from model.base import StrictModel


# 限定首版可由消费者管理的长期偏好。
class PreferenceKey(StrEnum):
    RESPONSE_DETAIL = "response_detail"  # 订单状态答复的详略。


# 定义可用于当轮答复或持久化的详略值。
class ResponseDetail(StrEnum):
    BRIEF = "brief"  # 紧凑列出全部订单事实。
    DETAILED = "detailed"  # 按项目分别列出订单事实。


# 定义消费者可发出的长期偏好操作。
class PreferenceAction(StrEnum):
    LIST = "list"  # 查看本人当前有效的偏好。
    SET = "set"  # 保存一个受控值，替换同一键的旧值。
    DELETE = "delete"  # 删除一个受控键的当前值。


# 区分成功读取、成功变更和无法确认的操作结果。
class PreferenceStatus(StrEnum):
    LISTED = "listed"  # 已读取本人偏好，也可能没有保存值。
    UPDATED = "updated"  # 已提交新值，包含覆盖已有值。
    DELETED = "deleted"  # 已确认该偏好键无当前值。
    FAILED = "failed"  # 操作失败或持久化结果无法确认。


# 定义 Host 对外记录的偏好事件。
class PreferenceEvent(StrEnum):
    RESULT = "preference_result"  # 当前显式命令的实际持久化结果。
    RECOGNITION = "preference_recognition"  # 自然表达识别的模型响应及校验结果。


DetailValue = Annotated[ResponseDetail, BeforeValidator(ResponseDetail)]
KeyValue = Annotated[PreferenceKey, BeforeValidator(PreferenceKey)]


# 区分自然表达所声明的偏好适用范围。
class PreferenceScope(StrEnum):
    NONE = "none"  # 当前原话未表达可用的答复要求或习惯。
    TURN = "turn"  # 只针对正在处理的一次查询。
    HABIT = "habit"  # 表达了答复习惯，仍需确认是否用于以后查单。
    FUTURE_ORDER = "future_order"  # 本轮明确要求以后查询本人订单状态时沿用。


# 限定模型从本轮原话提取的候选信息，持久化判断由应用完成。
class PreferenceRecognition(StrictModel):
    # 原话表达的适用范围。
    scope: Annotated[PreferenceScope, BeforeValidator(PreferenceScope)]
    # 明确可识别的答复详略，无答复偏好时为空。
    detail: DetailValue | None
    # 证明期限、场景及详略的连续原话，无答复偏好时为空。
    evidence: str | None

    # 核对模型候选的范围、详略和原文是否同时存在。
    @model_validator(mode="after")
    def check_evidence(self) -> Self:

        # region 按范围核对模型是否提供了所需字段
        match self.scope:
            case PreferenceScope.NONE if self.detail is not None or self.evidence is not None:

                # region 无偏好却包含详略或原文时拒绝候选
                raise ValueError("无偏好时详略和原文必须为空")
                # endregion

            case PreferenceScope.TURN | PreferenceScope.HABIT | PreferenceScope.FUTURE_ORDER if not self.detail or not self.evidence:

                # region 已识别偏好但缺少详略或原文时拒绝候选
                raise ValueError("有偏好时必须提供详略和原文")
                # endregion

        return self
        # endregion


# 记录助手实际提出的后续问题，区分补单号和保存确认。
class PreferenceFollowUpStage(StrEnum):
    ORDER_NUMBER = "order_number"  # 本次查单需要补号，取得状态后应用本轮详略。
    CONFIRMATION = "confirmation"  # 助手已经询问是否将该详略用于以后查单。


# 持久化助手答复关联的待办，只有紧接该答复的新消息可以接续。
class PreferenceFollowUp(StrictModel):
    # 已经向消费者提出的后续问题类型。
    stage: Annotated[PreferenceFollowUpStage, BeforeValidator(PreferenceFollowUpStage)]
    # 待应用或待确认的答复详略。
    detail: DetailValue
    # 补号后需要询问是否保存的习惯详略，只有本轮要求时为空。
    confirmation_detail: DetailValue | None = None

    # 保证已经提出的确认问题只持有一个被询问的详略值。
    @model_validator(mode="after")
    def check_confirmation_detail(self) -> Self:

        # region 拒绝把补号后待确认的详略附在已发起的确认状态上
        if (
            # 已向消费者提出偏好确认问题。
            self.stage is PreferenceFollowUpStage.CONFIRMATION
            # 仍携带只供补号使用的额外详略。
            and self.confirmation_detail is not None
        ):

            # region 持久化的确认状态不一致时拒绝继续处理
            raise ValueError("已提出的确认问题只能包含一个被询问的详略")
            # endregion

        return self
        # endregion


# 查看当前消费者的全部有效偏好，消费者身份由 Host 提供。
class ListPreferences(StrictModel):
    # 查看操作不携带偏好键和值。
    action: Annotated[Literal[PreferenceAction.LIST], BeforeValidator(PreferenceAction)]


# 保存或更正当前消费者的单项长期偏好。
class SetPreference(StrictModel):
    # 设置或覆盖同类偏好时使用的固定操作。
    action: Annotated[Literal[PreferenceAction.SET], BeforeValidator(PreferenceAction)]
    # 当前消费者要保存的受控偏好键。
    key: KeyValue
    # 该键要持久保存的新值。
    value: DetailValue


# 删除当前消费者的单项长期偏好。
class DeletePreference(StrictModel):
    # 删除操作只接收受控偏好键。
    action: Annotated[Literal[PreferenceAction.DELETE], BeforeValidator(PreferenceAction)]
    # 要删除的偏好键，无当前记录时仍可确认删除结果。
    key: KeyValue


PreferenceCommand = ListPreferences | SetPreference | DeletePreference


# 记录当前消息中的偏好指令和独立的业务请求原文。
class PreferenceIntent(StrictModel):
    # 剥离明确偏好指令后剩余的当前业务请求，只有偏好时为空。
    business_text: str
    # 本轮明确识别的长期命令，无管理请求时为空。
    command: PreferenceCommand | None = None
    # 对订单答复一次有效的详略要求，不参与持久化。
    temporary_detail: DetailValue | None = None
    # 答复习惯的详略，允许用于当前查单，是否保存需要另行确认。
    habit_detail: DetailValue | None = None
    # 同会话接续订单状态补号时校验后的唯一订单号，无接续时为空。
    status_order_id: str | None = None
    # 已处理的当前消费者答复需要直接回应时使用的文本。
    reply: str | None = None
    # 需要重问已经提出的补号问题时，随新回复保留同一个待办。
    repeated_follow_up: PreferenceFollowUp | None = None


# 返回实际读写结果，供 Host 生成回执和选取当轮详略。
class PreferenceResult(StrictModel):
    # 已确认的读写结果，失败时不可据此宣称持久化成功。
    status: Annotated[PreferenceStatus, BeforeValidator(PreferenceStatus)]
    # 已读取或更新的当前详略值，未设置、已删除或失败时为空。
    detail: DetailValue | None = None


# 描述 consumer_preferences 中首版支持读取的记录。
class ConsumerPreference(StrictModel):
    # 偏好所属消费者，也是组合主键的一部分。
    consumer_id: str = Field(min_length=1, max_length=PreferenceLimits.MAX_CONSUMER_ID_CHARS)
    # 用于唯一定位同类偏好的受控键。
    preference_key: KeyValue
    # 该键当前有效的受控值。
    value: DetailValue
    # 最后一次保存的 UTC 时间。
    updated_at: datetime
