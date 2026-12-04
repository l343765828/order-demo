import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool
from model.orders.query import GetOrderRequest, OrderQueryResult
from model.orders.status import OrderQueryStatus, PaymentStatus, RefundStatus, ShippingStatus


def test_request_rejects_identity_and_invalid_order():
    with pytest.raises(ValidationError):
        GetOrderRequest.model_validate({'order_id': 'DEMO-1001', 'consumer_id': 'DEMO-USER-02'})
    with pytest.raises(ValidationError):
        GetOrderRequest.model_validate({'order_id': ''})


def test_result_cannot_leak_order_on_unavailable():
    with pytest.raises(ValidationError):
        OrderQueryResult.model_validate({'status': 'unavailable', 'order': {
            'order_id': 'DEMO-2001', 'payment_status': 'paid',
            'shipping_status': 'unshipped', 'refund_status': 'not_refunded',
            'paid_amount_fen': 19900,
        }})


@pytest.mark.parametrize('payload', [
    {'status': 'found'},
    {'status': 'failed'},
    {'status': 'failed', 'error': '错误', 'order': {
        'order_id': 'DEMO-1001', 'payment_status': 'paid',
        'shipping_status': 'unshipped', 'refund_status': 'not_refunded',
        'paid_amount_fen': 19900,
    }},
])
def test_result_rejects_inconsistent_status(payload):
    with pytest.raises(ValidationError):
        OrderQueryResult.model_validate(payload)
    with pytest.raises(ValidationError):
        OrderQueryResult.from_mcp(payload)


@pytest.mark.parametrize('missing', [True, False])
def test_mcp_status_query_allows_missing_shipping_but_refund_investigation_rejects_it(missing):
    order = {'order_id': 'DEMO-1001', 'payment_status': 'paid',
             'refund_status': 'not_refunded', 'paid_amount_fen': 19900}
    if not missing:
        order['shipping_status'] = None
    payload = {'status': 'found', 'order': order}
    assert OrderQueryResult.from_mcp(payload, allow_missing_shipping=True).order.shipping_status is None
    with pytest.raises(ValueError):
        OrderQueryResult.from_mcp(payload)


def test_database_failure_hides_details_and_returns_connection():
    from implementations.orders.query import MySQLOrderQueryService

    engine = create_engine('sqlite://', poolclass=QueuePool, pool_size=1)
    try:
        result = MySQLOrderQueryService(engine).query_order(
            GetOrderRequest(order_id="sensitive'order"), authenticated_consumer_id='DEMO-USER-01',
        )
        assert result.model_dump(mode='json') == {
            'status': 'failed', 'order': None, 'error': '订单服务暂时不可用',
        }
        assert engine.pool.checkedout() == 0
        with engine.connect() as connection:
            assert connection.execute(text('SELECT 1')).scalar_one() == 1
    finally:
        engine.dispose()


def test_order_statuses_round_trip_the_existing_payload():
    payload = {'status': 'found', 'error': None, 'order': {
        'order_id': 'DEMO-1001', 'payment_status': 'paid',
        'shipping_status': 'unshipped', 'refund_status': 'not_refunded',
        'paid_amount_fen': 19900,
    }}
    result = OrderQueryResult.from_mcp(payload)
    assert result.order is not None
    assert result.status is OrderQueryStatus.FOUND
    assert result.order.payment_status is PaymentStatus.PAID
    assert result.order.shipping_status is ShippingStatus.UNSHIPPED
    assert result.order.refund_status is RefundStatus.NOT_REFUNDED
    serialized = result.model_dump(mode='json')
    assert type(serialized['status']) is str
    assert serialized == payload
    assert OrderQueryResult.model_json_schema()['properties']['status'] == {
        'type': 'string', 'enum': ['found', 'unavailable', 'failed'], 'title': 'Status',
    }
    with pytest.raises(ValidationError):
        OrderQueryResult.model_validate({'status': b'unavailable'})
