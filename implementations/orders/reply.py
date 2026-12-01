"""将核验过的订单事实转换为消费者回复。"""

from model.orders.presentation import DEFAULT_ORDER_FACTS, OrderFact
from model.orders.query import OrderQueryResult
from model.orders.status import OrderQueryStatus, PaymentStatus, RefundStatus, ShippingStatus

UNAVAILABLE = "未找到可操作的订单。"
SERVICE_ERROR = "订单服务暂时不可用，请稍后再试。"
ORDER_QUERY_INCOMPLETE = "本轮未能完成订单查询，请稍后再试。"


# 根据已校验的订单查询结果生成面向消费者的中文回复。
def order_reply(result: OrderQueryResult, *, priority: OrderFact | None = None) -> str:

    # region 订单不可操作时隐藏详情，查询失败时提示服务不可用
    if result.status is OrderQueryStatus.UNAVAILABLE:
        return UNAVAILABLE
    if result.order is None:
        return SERVICE_ERROR
    # endregion

    # region 取得本人订单详情时说明支付、发货、模拟退款状态和实付金额
    order = result.order
    fields = {
        OrderFact.PAYMENT: "已支付" if order.payment_status is PaymentStatus.PAID else "未支付",
        OrderFact.REFUND: "有模拟退款记录" if order.refund_status is RefundStatus.REFUNDED else "无模拟退款记录",
        OrderFact.PAID_AMOUNT: f"实付 {order.paid_amount_fen} 分",
    }
    shipping = order.shipping_status
    if shipping is not None:

        # region 业务事实包含发货状态时按实际值显示
        fields[OrderFact.SHIPPING] = "已发货" if shipping is ShippingStatus.SHIPPED else "未发货"
        # endregion

    ordered = [fact for fact in DEFAULT_ORDER_FACTS if fact in fields and fact is not priority]
    if (
        # 本轮已有通过校验的优先项。
        priority is not None
        # 拟前置的字段确实出现在订单事实中。
        and priority in fields
    ):

        # region 按已核验的优先项前置，保留其余事实相对顺序
        ordered.insert(0, priority)
        # endregion

    return f"订单 {order.order_id}：{'，'.join(fields[fact] for fact in ordered)}。"
    # endregion
