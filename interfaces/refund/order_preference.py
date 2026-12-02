"""按消费者限定候选提取、发布和召回的订单偏好存储接口。"""

from typing import Protocol

from model.refund.flow import ExchangeMessage
from model.refund.order_preference import ActiveOrderPreference, OrderPreferenceExtraction


# 答复完成后安排已登记授权的偏好提取。
class OrderPreferenceScheduler(Protocol):
    # 接收本轮授权快照，受理结果由后台事件记录。
    def schedule(self, request: OrderPreferenceExtraction) -> None:

        # region 声明安排偏好提取的业务接口
        ...
        # endregion


# 由存储适配器统一报告第三方依赖失败，供 Host 降级处理。
class OrderPreferenceStorageError(RuntimeError):
    pass


# 生效回执和权威状态均暂时无法取得，提交结果仍待核对。
class OrderPreferencePublicationUnconfirmed(OrderPreferenceStorageError):
    pass


# 提取候选和读取已生效记录使用分开的存储作用域。
class OrderPreferenceStore(Protocol):
    # 确认最新授权顺序，保持已生效的当前值，较早操作返回假。
    def reserve(self, consumer_id: str, *, revision: str) -> bool:

        # region 声明本人新授权的登记接口
        ...
        # endregion

    # 使用当前消费者的相关原话提取未生效候选。
    def extract(self, consumer_id: str, messages: list[ExchangeMessage]) -> list[str]:

        # region 声明候选提取接口
        ...
        # endregion

    # 发布一条已核对候选，返回生效标识，已处理或更早时返回空值。
    def publish(self, consumer_id: str, candidate: str, *, revision: str) -> str | None:

        # region 声明生效记录发布接口
        ...
        # endregion

    # 查看当前消费者的生效偏好，无有效偏好时返回空列表。
    def list_current(self, consumer_id: str) -> list[ActiveOrderPreference]:

        # region 声明本人当前生效记录读取接口
        ...
        # endregion

    # 删除当前值并保留写入顺序。已有更新的授权时返回假。
    def delete(self, consumer_id: str, *, revision: str) -> bool:

        # region 声明本人当前偏好删除接口
        ...
        # endregion

    # 根据本轮问题语义召回当前消费者的已生效记录。
    def recall(self, consumer_id: str, question: str) -> list[ActiveOrderPreference]:

        # region 声明已生效记录召回接口
        ...
        # endregion
