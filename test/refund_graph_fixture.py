from unittest.mock import Mock

from langgraph.checkpoint.memory import InMemorySaver

from implementations.refund.execution import RefundExecution
from workflows.refund import build_graph


def build_test_graph(decide, investigate, emit, checkpointer=None, *, search, refund=None, is_live=None):
    def forbidden(*args):
        raise AssertionError("本场景不应办理退款")

    if refund is None:
        refund = Mock(spec=RefundExecution)
        for operation in ("preflight", "read_current_order", "review", "send"):
            getattr(refund, operation).side_effect = forbidden
    return build_graph(
        decide, investigate, emit, checkpointer if checkpointer is not None else InMemorySaver(),
        search=search, refund=refund, is_live=is_live if is_live is not None else forbidden,
        investigate_status=investigate,
    )
