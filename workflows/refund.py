"""将退款调查步骤接入 LangGraph。"""

from collections.abc import Callable
from typing import NoReturn

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from openai import OpenAIError

from implementations.refund.execution import RefundExecution
from interfaces.refund.decision import Decide
from model.refund.flow import OrderFlowNode, OrderState, OrderTurn, PolicyStep
from model.refund.status import InvestigationEvent
from utils.checkpoint import thread_config
from workflows.refund_nodes import (
    InvestigateOrder, SearchPolicy, create_investigation_nodes, investigation_failure,
)

RefundGraph = CompiledStateGraph[OrderState, None, OrderTurn, OrderState]


# 按固定节点和条件边装配退款调查图。
def build_graph(
    decide: Decide,
    investigate: InvestigateOrder,
    emit: Callable[..., None],
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    search: SearchPolicy,
    refund: RefundExecution | None = None,
    is_live: Callable[[str], bool] | None = None,
    investigate_status: InvestigateOrder | None = None,
) -> RefundGraph:

    # region 创建退款调查节点和流程图
    nodes = create_investigation_nodes(decide, investigate, emit, search, refund, is_live, investigate_status)
    graph = StateGraph(OrderState, input_schema=OrderTurn)
    # endregion

    # region 注册调查节点并统一处理执行和失败
    for name, node in nodes.items():
        # 记录节点执行并统一处理可预期的模型或数据校验错误。
        def run_node(state: OrderState, node=node, name=name) -> dict:

            # region 节点执行失败时记录错误并按当前调查路径生成降级回复
            emit(InvestigationEvent.NODE.value, node=name.value)
            try:
                update = node(state)
            except (ValueError, OpenAIError) as exc:
                emit(InvestigationEvent.NODE_FAILED.value, node=name.value, error_type=type(exc).__name__)
                update = investigation_failure(name, state, emit)
            # endregion

            # region 序列化节点更新，意图节点重置整轮状态
            # 意图节点重置整轮状态，其余节点只提交显式更新的字段，并保留嵌套模型的序列化格式。
            fields = None if name is OrderFlowNode.INTENT else update.model_fields_set
            return update.model_dump(mode="json", include=fields)
            # endregion

        graph.add_node(name.value, run_node)
    # endregion

    # region 编译流程并绑定检查点存储
    return _compile_graph(graph, checkpointer)
    # endregion


# 使用现有退款流程拓扑读取检查点，历史查询无需装配实际业务节点。
def build_refund_history_graph(checkpointer: BaseCheckpointSaver) -> RefundGraph:

    # region 注册只读快照使用的节点并编译流程
    # 只读拓扑暴露检查点中的节点名称，拒绝执行实际业务步骤。
    def read_only_node(_state: OrderState) -> NoReturn:

        # region 拒绝执行历史查询中的业务节点
        raise RuntimeError("历史查询只允许读取退款检查点")
        # endregion

    graph = StateGraph(OrderState, input_schema=OrderTurn)
    for node in OrderFlowNode:
        graph.add_node(node.value, read_only_node)
    return _compile_graph(graph, checkpointer)
    # endregion


# 为对话和历史查询使用同一套节点连线与检查点状态规则。
def _compile_graph(graph: StateGraph, checkpointer: BaseCheckpointSaver | None) -> RefundGraph:

    # region 定义路由，已有回复时结束，否则创建条件边，进入指定节点
    # 添加条件边，使已给出本轮答复的来源节点直接结束。
    def connect_or_finish(source: OrderFlowNode, target: OrderFlowNode) -> None:

        # region 将来源节点连到下一节点或流程终点
        # 从本轮结果判断图是否应继续。
        def route(state: OrderState) -> str:

            # region 已有回复时结束流程，否则进入下一个节点
            return END if state.reply is not None else target.value
            # endregion

        graph.add_conditional_edges(source.value, route, [target.value, END])
        # endregion

    # endregion

    # region 连接意图识别、调查执行和重规划节点
    graph.add_edge(START, OrderFlowNode.INTENT.value)
    connect_or_finish(OrderFlowNode.INTENT, OrderFlowNode.PLAN)
    connect_or_finish(OrderFlowNode.PLAN, OrderFlowNode.EXECUTE)
    graph.add_edge(OrderFlowNode.EXECUTE.value, OrderFlowNode.OBSERVE.value)
    connect_or_finish(OrderFlowNode.OBSERVE, OrderFlowNode.REPLAN)
    # 按本轮已有的答复、待执行调查或业务结果决定去向。
    def after_investigation(state: OrderState) -> str:

        # region 已答复时结束，存在待执行的政策步骤时继续调查
        if state.reply is not None:

            # region 本轮已生成答复时结束
            return END
            # endregion

        # 尚有只读政策步骤时继续调查，缺少计划的已准备快照仍走办理核对。
        # 以下条件全部满足时，继续执行只读政策步骤。
        # 1. 当前快照包含可继续执行的计划。
        # 2. 当前步骤须继续进行只读政策调查。
        if (
            state.plan is not None
            and isinstance(state.plan.steps[state.step_index], PolicyStep)
        ):

            # region 本轮仍有只读政策步骤时继续调查
            return OrderFlowNode.EXECUTE.value
            # endregion

        # endregion

        # region 按业务结果、已复核提交或初查状态推进办理
        if state.refund_result is not None:

            # region 已有业务结果时返回确定性回复
            return OrderFlowNode.REFUND_REPLY.value
            # endregion

        if state.prepared_refund is not None:

            # region 复核通过时进入单次受控发送
            return OrderFlowNode.SEND_REFUND.value
            # endregion

        # region 初查通过时复核最新订单
        return OrderFlowNode.REVIEW_REFUND.value
        # endregion

        # endregion

    for source in (OrderFlowNode.REPLAN, OrderFlowNode.REVIEW_REFUND, OrderFlowNode.SEND_REFUND):
        graph.add_conditional_edges(source.value, after_investigation, [
            END, OrderFlowNode.EXECUTE.value, OrderFlowNode.REVIEW_REFUND.value,
            OrderFlowNode.SEND_REFUND.value, OrderFlowNode.REFUND_REPLY.value,
        ])
    graph.add_conditional_edges(OrderFlowNode.REFUND_REPLY.value, after_investigation, [END, OrderFlowNode.EXECUTE.value])
    # endregion

    # region 使用指定的检查点存储编译流程图
    return graph.compile(checkpointer=checkpointer)
    # endregion


# 读取指定会话的图快照，返回已校验的退款状态及待执行的节点名称。
def load_refund_state(graph: RefundGraph, session_id: str) -> tuple[OrderState | None, tuple[str, ...]]:

    # region 读取指定会话的图快照，返回已校验的退款状态及待执行的节点名称
    snapshot = graph.get_state(thread_config(session_id))
    state = OrderState.model_validate(snapshot.values) if snapshot.values else None
    return state, snapshot.next
    # endregion


# 在指定会话的图线程执行本轮输入，返回已校验的完整状态。
def run_refund_turn(graph: RefundGraph, session_id: str, turn: OrderTurn) -> OrderState:

    # region 在指定会话的图线程执行本轮输入，返回已校验的完整状态
    result = graph.invoke(turn, thread_config(session_id))
    return OrderState.model_validate(result)
    # endregion
