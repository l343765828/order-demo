"""只读订单查询契约；调用者必须先认证消费者身份。"""
from typing import Annotated, Any, Self

from pydantic import BeforeValidator, Field, model_validator

from config.limits import RefundLimits
from model.base import StrictModel
from model.base import status_schema
from model.orders.status import OrderQueryStatus, PaymentStatus, RefundStatus, ShippingStatus


# 查单允许的订单号类型和字符数范围，由工具签名和请求模型共用。
OrderQueryId = Annotated[str, Field(strict=True, min_length=1, max_length=RefundLimits.MAX_ORDER_ID_CHARS)]


# 定义查单工具可接收的订单编号，不包含消费者身份。
class GetOrderRequest(StrictModel):
    # 消费者要查询的订单号，服务端会结合认证身份核对订单归属。
    order_id: OrderQueryId


# 描述本人订单的支付、发货、退款状态及实付金额。
class OrderDetails(StrictModel):
    # 已通过归属校验的订单编号，用于核对查单结果与请求一致。
    order_id: OrderQueryId
    # 订单是否完成支付，未支付时没有可退的实付款项。
    payment_status: Annotated[PaymentStatus, BeforeValidator(PaymentStatus), status_schema(PaymentStatus, "Payment Status")]
    # 订单是否已经发货。仅隔离订单状态查询可接收缺失值，退款流程仍要求完整事实。
    shipping_status: Annotated[ShippingStatus, BeforeValidator(ShippingStatus), status_schema(ShippingStatus, "Shipping Status")] | None
    # 订单是否已有模拟退款记录，用于识别重复退款。
    refund_status: Annotated[RefundStatus, BeforeValidator(RefundStatus), status_schema(RefundStatus, "Refund Status")]
    # 消费者实际支付的金额，单位为人民币分。
    paid_amount_fen: int = Field(ge=0)


# 区分查到订单、订单不可操作和查询失败三种结果。
class OrderQueryResult(StrictModel):
    # 查单结果状态，用于区分查到本人订单、订单不可操作和服务失败。
    status: Annotated[OrderQueryStatus, BeforeValidator(OrderQueryStatus), status_schema(OrderQueryStatus)]
    # 仅查到本人订单时携带订单详情，其余状态为 None。
    order: OrderDetails | None = None
    # 查询失败时供调用方使用的错误说明，其他状态为 None。
    error: str | None = None

    # 按查单结果契约解析 MCP 回执，只有隔离的状态查询接收缺失的发货状态。
    @classmethod
    def from_mcp(cls, data: dict[str, Any], *, allow_missing_shipping: bool = False) -> Self:

        # region 隔离的状态查询允许将省略的发货事实读作空值
        if allow_missing_shipping:

            # region 在兼容路径中为旧回执补齐发货字段
            details = data.get("order")
            # 以下条件全部满足时，给隔离状态查询补入可空的发货字段。
            # 外部回执的 order 是字典，且该字典未提供 shipping_status。
            if (
                isinstance(details, dict)
                and "shipping_status" not in details
            ):
                data = {**data, "order": {**details, "shipping_status": None}}
            # endregion

        # endregion

        # region 校验状态与载荷，退款调查只接受完整的订单事实
        result = cls.model_validate(data)
        # 以下条件全部满足时，拒绝采用退款调查回执。
        # 调用方要求完整发货事实，OrderQueryResult.order 存在，但其 shipping_status 为空。
        if (
            not allow_missing_shipping
            and result.order is not None
            and result.order.shipping_status is None
        ):

            # region 拒绝无法用于退款资格判断的订单详情
            raise ValueError("退款调查需要订单发货状态")
            # endregion

        return result
        # endregion

    # 校验查询状态、订单详情与错误信息之间的对应关系。
    @model_validator(mode="after")
    def check_result(self):

        # region 按查询状态限制对外结果，只有查到本人订单时返回详情
        match self.status:
            case OrderQueryStatus.FOUND if self.order is not None and self.error is None:
                return self
            case OrderQueryStatus.UNAVAILABLE if self.order is None and self.error is None:
                return self
            case OrderQueryStatus.FAILED if self.order is None and self.error:
                return self
        raise ValueError("订单结果与状态不一致")
        # endregion
