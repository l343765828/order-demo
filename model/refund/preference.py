"""演示数据重置涉及的旧版消费者答复偏好实体。"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BeforeValidator, Field

from config.limits import PreferenceLimits
from model.base import StrictModel


# 限定首版可由消费者管理的长期偏好。
class PreferenceKey(StrEnum):
    RESPONSE_DETAIL = "response_detail"  # 订单状态答复的详略。


# 定义可用于当轮答复或持久化的详略值。
class ResponseDetail(StrEnum):
    BRIEF = "brief"  # 紧凑列出全部订单事实。
    DETAILED = "detailed"  # 按项目分别列出订单事实。


DetailValue = Annotated[ResponseDetail, BeforeValidator(ResponseDetail)]
KeyValue = Annotated[PreferenceKey, BeforeValidator(PreferenceKey)]


# 描述演示数据重置清理的 consumer_preferences 记录。
class ConsumerPreference(StrictModel):
    # 偏好所属消费者，也是组合主键的一部分。
    consumer_id: str = Field(min_length=1, max_length=PreferenceLimits.MAX_CONSUMER_ID_CHARS)
    # 用于唯一定位同类偏好的受控键。
    preference_key: KeyValue
    # 该键当前有效的受控值。
    value: DetailValue
    # 最后一次保存的 UTC 时间。
    updated_at: datetime
