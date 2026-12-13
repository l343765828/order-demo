"""DeepAgent 调查执行器及受限的订单与政策子 Agent。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import Context
from functools import partial
from typing import cast, overload
from uuid import uuid4

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call, wrap_tool_call
from langchain.tools import ToolRuntime
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from pydantic import ValidationError

from config import AppConfig
from config.limits import ConnectionLimits, RefundLimits
from utils.mcp_client import bind_mcp_tool, mcp_correlation_meta, open_mcp_client
from model.refund.flow import InvestigationStep, OrderToolEvent, PolicyStep, PolicyToolEvent
from model.policy.search import PolicyQuery, PolicySearchResult, SearchPolicyRequest
from model.orders.query import GetOrderRequest, OrderQueryResult
from model.policy.status import PolicySearchMode
from model.refund.status import InvestigationAgent, InvestigationEvent, InvestigationRejection
from model.refund.tool_name import McpToolName
from utils.qwen_client import create_qwen_client, open_qwen_async_http_client

FetchOrder = Callable[[GetOrderRequest, str], Awaitable[OrderQueryResult]]


FetchPolicy = Callable[[PolicyQuery, str], Awaitable[PolicySearchResult]]


# 声明订单调查的输入和真实工具事件类型。
@overload
async def investigate_order(model: BaseChatModel, step: InvestigationStep, trace_id: str,
                            fetch: FetchOrder, emit: Callable[..., None]) -> OrderToolEvent | None:

    # region 声明查单步骤及其工具事件类型
    ...
    # endregion


# 声明政策调查的输入和真实工具事件类型。
@overload
async def investigate_order(model: BaseChatModel, step: PolicyStep, trace_id: str,
                            fetch: FetchPolicy, emit: Callable[..., None]) -> PolicyToolEvent | None:

    # region 声明政策步骤及其工具事件类型
    ...
    # endregion


# 委派当前步骤对应的只读子 Agent，并仅返回已回传给模型的真实工具事件。
async def investigate_order(
    model: BaseChatModel, step: InvestigationStep | PolicyStep, trace_id: str,
    fetch: FetchOrder | FetchPolicy, emit: Callable[..., None],
) -> OrderToolEvent | PolicyToolEvent | None:

    # region 按订单或政策步骤固定子 Agent、工具和参数，初始化本次调用额度
    attempted_call = False
    delegation_id: str | None = None
    evidence: OrderToolEvent | PolicyToolEvent | None = None
    observation_returned = False
    is_order = isinstance(step, InvestigationStep)
    agent = (InvestigationAgent.ORDER if is_order else InvestigationAgent.POLICY).value
    name = (McpToolName.GET_ORDER if is_order else McpToolName.SEARCH_POLICY).value
    expected = (GetOrderRequest(order_id=step.order_id) if isinstance(step, InvestigationStep)
                else PolicyQuery(query=step.query))
    arguments = expected.model_dump_json() if is_order else "{}"
    task = f"Call {name} exactly once with these exact arguments: {arguments}."
    # endregion

    # region 定义查单和政策检索工具及其结果记录
    # 记录被拒绝的工具调用，并生成关联原调用编号的错误消息。
    def reject(request, reason: InvestigationRejection) -> ToolMessage:

        # region 记录被拒绝的工具调用，并生成关联原调用编号的错误消息
        emit(InvestigationEvent.AGENT_TOOL_REJECTED.value, reason=reason.value)
        return ToolMessage(content="Tool call disallowed.", tool_call_id=request.tool_call["id"], status="error")
        # endregion

    # 调用已绑定的 MCP 工具，保存请求追踪及结构化观察。
    async def invoke_tool(args: GetOrderRequest | PolicyQuery, runtime: ToolRuntime) -> str:

        # region 关联本轮 MCP 调用和真实结果，调用异常时返回服务不可用
        nonlocal evidence
        assert runtime.tool_call_id
        event_id = str(uuid4())
        emit(InvestigationEvent.REACT_CALL.value, tool=name, model_tool_call_id=runtime.tool_call_id, tool_event_id=event_id)
        try:
            if isinstance(args, GetOrderRequest):
                result = await cast(FetchOrder, fetch)(args, event_id)
                evidence = OrderToolEvent(event_id=event_id, trace_id=trace_id, order_id=args.order_id,
                                          model_tool_call_id=runtime.tool_call_id, result=result)
            else:
                policy = await cast(FetchPolicy, fetch)(args, event_id)
                evidence = PolicyToolEvent(event_id=event_id, trace_id=trace_id, query=args.query,
                                           model_tool_call_id=runtime.tool_call_id, result=policy)
        except Exception as exc:
            emit(InvestigationEvent.MCP_CALL_FAILED.value, error_type=type(exc).__name__, tool_event_id=event_id)
            return "Service unavailable."
        emit(InvestigationEvent.MCP_OBSERVATION.value, tool_event_id=event_id,
             result=evidence.result.model_dump(mode="json"))
        return evidence.result.model_dump_json()
        # endregion

    # 提供当前消费者的精确订单查询。
    @tool(McpToolName.GET_ORDER.value)
    async def get_order(order_id: str, runtime: ToolRuntime) -> str:

        # region 提供当前消费者的精确订单查询
        """Get the authenticated consumer's order by its exact order ID."""
        return await invoke_tool(expected, runtime)
        # endregion

    # 执行 Host 已绑定的政策查询，检索词和范围均来自当前步骤。
    @tool(McpToolName.SEARCH_POLICY.value)
    async def search_policy(runtime: ToolRuntime) -> str:

        # region 使用 Host 保留的原始检索词读取政策候选
        """Retrieve ranked refund policy candidates for the current investigation step."""
        return await invoke_tool(expected, runtime)
        # endregion

    # endregion

    # region 配置工具参数校验、结果回传核验和委派限制
    # 在转发前核对工具、参数与预算，平行调用也只能发送一次。
    @wrap_tool_call
    async def check_tool_call(request, handler):

        # region 只转发工具和参数都匹配当前步骤的首次调用
        nonlocal attempted_call
        call = request.tool_call
        if call["name"] != name:
            return reject(request, InvestigationRejection.WRONG_TOOL_OR_ORDER)

        if is_order:

            # region 查单仍要求模型提供与当前步骤一致的订单号
            try:
                args = GetOrderRequest.model_validate(call["args"])
            except ValidationError:
                return reject(request, InvestigationRejection.BAD_ARGUMENTS)
            if args != expected:
                return reject(request, InvestigationRejection.WRONG_TOOL_OR_ORDER)
            # endregion

        elif call["args"]:

            # region 政策工具拒绝模型提供的任何参数
            return reject(request, InvestigationRejection.BAD_ARGUMENTS)
            # endregion

        if attempted_call:
            return reject(request, InvestigationRejection.TOOL_BUDGET)
        attempted_call = True
        return await handler(request)
        # endregion

    # 核对回传模型的工具消息是否与实际调用编号及结果一致。
    @wrap_model_call
    async def verify_observation(request, handler):

        # region 按调用编号和正文核对模型收到的工具结果
        nonlocal observation_returned
        # 取得真实结果且尚未记录回传时，检查当前模型请求中的回执。
        # 以下条件全部满足时，核对本次模型请求中的工具回执。
        # 1. 本次调查已取得实际工具结果，可以核对回传内容。
        # 2. 尚未确认实际工具结果已经回传给模型。
        if (
            evidence is not None
            and not observation_returned
        ):
            for msg in request.messages:
                # 回传记录必须对应产生真实结果的工具调用。
                # 以下条件全部满足时，继续核对该工具回执的正文。
                # 1. 这条消息可作为模型收到的工具回执。
                # 2. 回执对应产生实际调查结果的那次工具调用。
                if (
                    isinstance(msg, ToolMessage)
                    and msg.tool_call_id == evidence.model_tool_call_id
                ):
                    if msg.content == evidence.result.model_dump_json():
                        observation_returned = True
                        emit(InvestigationEvent.REACT_OBSERVATION.value, model_tool_call_id=evidence.model_tool_call_id,
                             tool_event_id=evidence.event_id)
                    break
        # endregion

        # region 将模型请求交给下一处理器
        return await handler(request)
        # endregion

    # 限制监督 Agent 的可见工具，只允许它发起子任务委派。
    @wrap_model_call
    async def delegate_only(request, handler):

        # region 限制监督 Agent 的可见工具，只允许它发起子任务委派
        return await handler(request.override(tools=[t for t in request.tools if t.name == RefundLimits.DEEPAGENT_TASK_TOOL]))
        # endregion

    # 只允许委派给当前步骤对应的子 Agent，并使用 Host 校验过的任务描述。
    @wrap_tool_call
    async def check_delegation(request, handler):

        # region 只允许首次委派对应的子 Agent，并由 Host 提供已校验的任务描述
        nonlocal delegation_id
        call = request.tool_call
        # 监督模型只能委派给当前步骤指定的专用子 Agent。
        # 以下任意条件满足时，拒绝委派请求。
        # 1. 监督模型请求的工具不是用于委派子任务的工具。
        # 2. 委派目标与当前调查步骤指定的子 Agent 不一致。
        if (
            call["name"] != RefundLimits.DEEPAGENT_TASK_TOOL
            or call["args"].get("subagent_type") != agent
        ):
            return reject(request, InvestigationRejection.WRONG_DELEGATE)
        if delegation_id is not None:
            return reject(request, InvestigationRejection.DELEGATION_BUDGET)
        delegation_id = call["id"]
        emit(InvestigationEvent.DEEPAGENT_DELEGATE.value, delegation_id=delegation_id, agent=agent)
        # 子任务只接收已校验步骤，监督模型的任意文字不进入任务描述。
        return await handler(request.override(tool_call={
            **call, "args": {"description": task, "subagent_type": agent},
        }))
        # endregion

    # endregion

    # region 以受限的子 Agent 和委派工具运行本次只读调查
    worker = create_agent(
        model, tools=[get_order if is_order else search_policy],
        system_prompt=f"You are {agent}. Call {name} with the specified exact arguments once. After the tool returns, reply only DONE.",
        middleware=[check_tool_call, verify_observation],
    )
    supervisor = create_deep_agent(
        model=model, backend=StateBackend(),
        system_prompt=f"Delegate to {agent} using task exactly once. After it returns, reply only DONE.",
        middleware=[delegate_only, check_delegation],
        subagents=[
            {"name": agent, "description": f"Uses the read-only {name} tool.", "runnable": worker},
            {"name": InvestigationAgent.GENERAL.value, "description": "Unavailable for order investigations.",
             "runnable": create_agent(model)},
        ],
    )
    result = await supervisor.ainvoke(
        {"messages": [{"role": "user", "content": f"Delegate to {agent} with this task: {task}"}]},
        {"recursion_limit": RefundLimits.SUBAGENT_RECURSION_LIMIT},
    )
    # endregion

    # region 委派成功且真实结果已回传时接收观察，否则拒绝采用模型回复
    # 同时核对本次委派的成功回执和已回传模型的真实观察。
    # 以下条件全部满足时，采用本次调查的真实工具结果。
    # 1. Host 已记录本次子任务的 delegation_id。
    # 2. observation_returned 表示实际工具结果已核实回传给模型。
    # 3. DeepAgent 的 result["messages"] 中至少有一条 ToolMessage，其 tool_call_id 匹配委派编号且 status 不为 error。
    if (
        delegation_id
        and observation_returned
        and any(
            (
                isinstance(msg, ToolMessage)
                and msg.tool_call_id == delegation_id
                and msg.status != "error"
            )
            for msg in result["messages"]
        )
    ):
        return evidence
    emit(InvestigationEvent.AGENT_OBSERVATION_REJECTED.value)
    return None
    # endregion


# 使用 Host 启动时读取的配置连接 MCP 和模型，执行只读调查并返回观察。
@overload
def execute_order(
    step: InvestigationStep, trace_id: str, emit: Callable[..., None],
    *, settings: AppConfig, allow_missing_shipping: bool = False,
) -> OrderToolEvent | None:

    # region 声明查单执行入口和对应的回执类型
    ...
    # endregion


# 使用现有政策配置执行只读检索，返回本轮政策观察或无可信回执。
@overload
def execute_order(
    step: PolicyStep, trace_id: str, emit: Callable[..., None],
    *, settings: AppConfig, mode: PolicySearchMode = PolicySearchMode.CONSULTATION,
) -> PolicyToolEvent | None:

    # region 声明政策调查入口和对应的回执类型
    ...
    # endregion


# 连接配置指定的模型和 MCP 后执行当前唯一只读步骤。
def execute_order(
    step: InvestigationStep | PolicyStep, trace_id: str, emit: Callable[..., None],
    *, settings: AppConfig, mode: PolicySearchMode = PolicySearchMode.CONSULTATION, allow_missing_shipping: bool = False,
) -> OrderToolEvent | PolicyToolEvent | None:

    # region 定义异步调查所需的 MCP 会话和工具绑定
    # 在异步连接生命周期内绑定当前步骤需要的 MCP 工具。
    async def run():

        # region 使用启动时的 MCP 配置并确定本次会话的读取超时
        mcp = settings.mcp
        read_timeout = ConnectionLimits.POLICY_SESSION_SECONDS if isinstance(step, PolicyStep) else ConnectionLimits.ORDER_CALL_SECONDS
        # endregion

        # region 建立 MCP 和 HTTP 连接并执行当前调查步骤
        async with open_qwen_async_http_client() as http, open_mcp_client(
            mcp.url, token=mcp.read_token, read_timeout_seconds=read_timeout,
        ) as client:

            # region 政策步骤绑定 Host 指定的检索范围并关联检索事件
            if isinstance(step, PolicyStep):
                policy_tool = await bind_mcp_tool(client, McpToolName.SEARCH_POLICY.value, PolicySearchResult.from_mcp)

                # 绑定 Host 选择的范围并关联服务端检索事件。
                async def fetch_policy(request: PolicyQuery, event_id: str) -> PolicySearchResult:

                    # region 绑定 Host 选择的范围并关联服务端检索事件
                    return await policy_tool.call(SearchPolicyRequest(
                        query=request.query, mode=mode, catalog_revision=step.catalog_revision,
                    ),
                        timeout=ConnectionLimits.POLICY_CALL_SECONDS, meta=mcp_correlation_meta(trace_id, event_id))
                    # endregion

                model = create_qwen_client(settings.qwen, http_async_client=http)
                return await investigate_order(model, step, trace_id, fetch_policy, emit)
            # endregion

            # region 查单步骤绑定只读查单工具并关联订单读取事件
            decoder = partial(OrderQueryResult.from_mcp, allow_missing_shipping=True) if allow_missing_shipping else OrderQueryResult.from_mcp
            bound = await bind_mcp_tool(client, McpToolName.GET_ORDER.value, decoder)

            # 携带追踪和工具事件标识，调用 MCP 查单并返回结构化结果。
            async def fetch(request: GetOrderRequest, event_id: str) -> OrderQueryResult:

                # region 携带追踪和工具事件标识，调用 MCP 查单并返回结构化结果
                return await bound.call(
                    request, timeout=ConnectionLimits.ORDER_CALL_SECONDS,
                    meta=mcp_correlation_meta(trace_id, event_id),
                )
                # endregion

            model = create_qwen_client(settings.qwen, http_async_client=http)
            return await investigate_order(model, step, trace_id, fetch, emit)
            # endregion

        # endregion

    # endregion

    # region 隔离异步调查上下文，异常时只记录错误类型并返回无观察
    try:
        # 异步 Agent 不继承外层图的同步 checkpoint 和线程配置。
        return Context().run(asyncio.run, run())
    except Exception as exc:
        cause: BaseException = exc
        while isinstance(cause, BaseExceptionGroup) and len(cause.exceptions) == 1:
            cause = cause.exceptions[0]
        emit(InvestigationEvent.INVESTIGATION_FAILED.value, error_type=type(cause).__name__)
        return None
    # endregion
