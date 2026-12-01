"""订单状态答复可调整的展示项及默认顺序。"""

from enum import StrEnum


# 使用订单快照中的业务字段标识展示项。
class OrderFact(StrEnum):
    ORDER_ID = "order_id"  # 本人订单号，固定为首项。
    PAYMENT = "payment_status"  # 是否完成支付。
    SHIPPING = "shipping_status"  # 实际发货状态。
    REFUND = "refund_status"  # 是否存在模拟退款记录。
    PAID_AMOUNT = "paid_amount_fen"  # 实际支付金额，单位为分。


DEFAULT_ORDER_FACTS = tuple(OrderFact)
