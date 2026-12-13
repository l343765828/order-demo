"""协调退款调查节点对订单、退款意图和政策能力的调用。"""

from collections.abc import Callable
from typing import cast

from config.limits import RefundLimits
from implementations.orders.reply import ORDER_QUERY_INCOMPLETE, SERVICE_ERROR, order_reply
from implementations.policy.answer import NO_EVIDENCE, POLICY_UNAVAILABLE, answer_policy
from implementations.policy.eligibility import answer_eligibility, eligibility_query, eligibility_reply
from implementations.refund.intent import ORDER_NUMBER, resolve_intent
from implementations.refund.execution import RefundExecution
from implementations.refund.qualification import qualify_refund
from implementations.refund.reply import refund_reply
from interfaces.refund.decision import Decide
from model.orders.query import OrderQueryResult
from model.orders.status import OrderQueryStatus
from model.policy.status import PolicyEntryType, PolicyEvent, PolicyEvidenceStatus, PolicySearchMode, PolicySearchStatus
from model.refund.flow import (
    ConversationDecision,
    InvestigationPlan,
    InvestigationStep,
    OrderFlowNode,
    OrderState,
    OrderStateUpdate,
    OrderToolEvent,
    PolicyStep,
    PolicyToolEvent,
    ReplanDecision,
    TaskObservation,
)
from model.refund.status import (
    ConversationIntent, ConversationRole, HostStepId, InvestigationEvent, InvestigationKind, ObservationStatus,
    OrderGoal, PolicyRequest, ReplanAction, RefundEvent, RefundOutcome, RefundQualification, RefundReason,
)
from model.refund.submission import AuthorizedRefundIntent, PreparedRefund, RefundResult

InvestigateOrder = Callable[[InvestigationStep, str], OrderToolEvent | None]
SearchPolicy = Callable[[PolicyStep, str, PolicySearchMode], PolicyToolEvent | None]
InvestigationNodeHandler = Callable[[OrderState], OrderStateUpdate]


# 构建退款调查节点。
def create_investigation_nodes(
    decide: Decide,
    investigate: InvestigateOrder,
    emit: Callable[..., None],
    search: SearchPolicy,
    refund: RefundExecution | None = None,
    is_live: Callable[[str], bool] | None = None,
    investigate_status: InvestigateOrder | None = None,
) -> dict[OrderFlowNode, InvestigationNodeHandler]:

    # region 定义意图识别节点
    # 调用退款意图判断并将结果写入图状态，入口节点负责重置上一轮字段。
    def intent(state: OrderState) -> OrderStateUpdate:

        # region 识别消费者意图并生成本轮状态更新
        status_number_required = (
            # 上一次业务答复正在等待查单编号。
            state.status_number_required
            # 当前消息紧接一条已保存的助手答复。
            and len(state.history) >= 2
            and state.history[-2].role is ConversationRole.ASSISTANT
            # 紧邻答复是此业务待办所对应的答复。
            and state.history[-2].content == state.reply
        )
        result = resolve_intent(state.history, state.eligibility_question, decide, emit,
                                status_number_required=status_number_required)
        authorization = None
        # 意图解析只有取得明确决定后才会进入后续节点。
        decision = cast(ConversationDecision, result.decision)
        # 本轮有明确办理指令且无需追问时，才可以建立退款办理授权。
        # 以下条件全部满足时，建立本轮退款办理授权。
        # 1. 目前没有需要先澄清的事项。
        # 2. 资格咨询不会或不能生成办理授权。
        if (
            result.reply is None
            and decision.intent is ConversationIntent.REFUND_REQUEST
        ):

            # region 仅关联当前已保存的真实消费者消息和唯一订单
            source = state.refund_source
            # 意图解析在办理目标缺失或不明确时已生成回复。
            order_id = cast(str, decision.order_id)
            # 入口具备可信原文和固定退款能力时才能关联本轮授权。
            # 以下条件全部满足时，将本轮可信输入关联到办理授权。
            # 1. 调用来自具备本轮可信输入的会话 Host。
            # 2. 图已经配置固定退款能力。
            if (
                source is not None
                and refund is not None
            ):
                authorization = AuthorizedRefundIntent(
                    consumer_id=source.consumer_id, session_id=source.session_id,
                    source_message_sequence=source.source_message_sequence, order_id=order_id,
                )
            else:
                result.reply = "暂时无法办理退款。"
            # endregion

        return OrderStateUpdate(
            question=result.question,
            decision=result.decision,
            eligibility_question=result.eligibility_question,
            eligibility_question_continued=result.eligibility_question_continued,
            status_number_required=result.status_number_required,
            reply=result.reply,
            refund_authorization=authorization,
        )
        # endregion

    # endregion

    # region 定义调查计划节点
    # 生成政策计划或严格核对模型给出的单步查单计划。
    def plan(state: OrderState) -> OrderStateUpdate:

        # region 读取本轮已识别的意图，政策查询文本按检索契约截断
        decision = cast(ConversationDecision, state.decision)
        question = state.question[:RefundLimits.MAX_POLICY_QUERY_CHARS]
        # endregion

        # region 按咨询类型生成政策、资格或查单计划
        if decision.intent is ConversationIntent.POLICY_QUESTION:

            # region 通用退款政策咨询只安排政策检索
            investigation = InvestigationPlan(steps=[PolicyStep(
                step_id=HostStepId.POLICY.value, kind=InvestigationKind.RETRIEVE_POLICY, query=question, depends_on=[],
                completion="取得本轮当前政策候选并核验依据",
            )])
            # endregion

        # 指定订单的资格咨询或已有授权的办理均先查本人订单。
        # 以下任意条件满足时，安排本人订单查询。
        # 1. 当前路径仅解释资格。
        # 2. 当前路径已取得明确的办理授权。
        elif (
            decision.order_goal is OrderGoal.ELIGIBILITY
            or state.refund_authorization is not None
        ):

            # region 指定订单的资格咨询和办理先取得本人订单事实
            investigation = InvestigationPlan(steps=[
                InvestigationStep(step_id=HostStepId.ORDER.value, kind=InvestigationKind.INSPECT_ORDER,
                                  order_id=cast(str, decision.order_id), depends_on=[], completion="取得本人订单事实"),
            ])
            # endregion

        else:

            # region 其他订单查询只接受目标一致、无依赖的单步计划
            investigation = decide(
                InvestigationPlan, f"为 {decision.order_id} 生成唯一的 inspect_order 步骤。"
                "步骤没有依赖（depends_on 为空数组），完成条件是取得该订单的查询结果。",
            )
            step = investigation.steps[0]
            # 查单计划必须只有一个目标一致且无前置依赖的订单步骤。
            # 以下任意条件满足时，拒绝查单计划。
            # 1. 普通查单计划没有恰好一个步骤。
            # 2. 计划安排的首步不是订单调查步骤。
            # 3. 计划中的订单号与当前意图确认的订单号不一致。
            # 4. 唯一的查单步骤声明了前置依赖。
            if (
                len(investigation.steps) != 1
                or not isinstance(step, InvestigationStep)
                or step.order_id != decision.order_id
                or step.depends_on
            ):
                emit(InvestigationEvent.PLAN_REJECTED.value, plan=investigation.model_dump(mode="json"))
                return OrderStateUpdate(reply=ORDER_QUERY_INCOMPLETE)
            # endregion

        # endregion

        # region 记录已接受的计划并写入流程状态
        emit(InvestigationEvent.PLAN.value, plan=investigation.model_dump(mode="json"))
        return OrderStateUpdate(plan=investigation)
        # endregion

    # endregion

    # region 定义步骤准备和工具执行
    # 读取当前步骤，政策补查沿用首次回执的目录版本。
    def current_step(state: OrderState) -> InvestigationStep | PolicyStep:

        # region 读取正在执行的计划步骤，政策补查替换查询并沿用目录版本
        plan = cast(InvestigationPlan, state.plan)
        step = plan.steps[state.step_index]
        if isinstance(step, PolicyStep):

            # region 政策步用当前查询和本轮首个目录版本执行
            step = step.model_copy()
            step.query = state.retry_query or step.query
            step.catalog_revision = state.policy_results[0].catalog_revision if state.policy_results else None
            # endregion

        return step
        # endregion

    # 执行已验证的当前步骤，每个步骤最多发送一次工具调用。
    def execute(state: OrderState) -> OrderStateUpdate:

        # region 按当前步骤调用政策或查单工具并提交回执
        step = current_step(state)
        emit(InvestigationEvent.EXECUTE.value, step_id=step.step_id, tool_budget=RefundLimits.TOOL_CALLS_PER_STEP)
        event: OrderToolEvent | PolicyToolEvent | None
        if isinstance(step, PolicyStep):
            event = search(step, state.trace_id, policy_mode(state))
        else:
            decision = cast(ConversationDecision, state.decision)
            status_only = decision.order_goal is OrderGoal.STATUS
            query_order = (investigate_status or investigate) if status_only else investigate
            event = query_order(step, state.trace_id)
        return OrderStateUpdate(event=event)
        # endregion

    # endregion

    # region 固定政策调查使用范围
    # 按订单解释、先看正式条款和补查均限正式条款，通用咨询可含 FAQ。
    def policy_mode(state: OrderState) -> PolicySearchMode:

        # region 从召回前选择政策范围
        formal = (
            state.denial_qualification is not None
            or state.policy_qualification is not None
            or state.retry_query is not None
            or (state.decision is not None and state.decision.policy_request is PolicyRequest.BEFORE_REFUND)
        )
        return PolicySearchMode.FORMAL if formal else PolicySearchMode.CONSULTATION
        # endregion

    # endregion

    # region 定义工具回执核验节点
    # 核对事件属于当前请求及步骤，保留真实订单结果或政策候选。
    def observe(state: OrderState) -> OrderStateUpdate:

        # region 读取当前步骤和工具调用回执
        step = current_step(state)
        event = state.event
        # endregion

        # region 政策步骤核对本轮查询和回执，区分检索失败与已收到候选结果
        if isinstance(step, PolicyStep):
            # 没有当前轮次和查询对应的政策回执时，按政策不可核实处理。
            # 以下任意条件满足时，按政策依据不可核实处理。
            # 1. 当前政策检索步骤没有收到政策工具回执。
            # 2. 回执不属于当前会话轮次。
            # 3. 工具实际查询的文本与当前步骤指定的文本不一致。
            if (
                not isinstance(event, PolicyToolEvent)
                or event.trace_id != state.trace_id
                or event.query != step.query
            ):
                emit(InvestigationEvent.OBSERVATION_REJECTED.value, step_id=step.step_id)
                return OrderStateUpdate(reply=policy_reply(state, emit))
            if event.result.status is PolicySearchStatus.OK:

                # region 补查修订或条目类型超出本轮范围时停止咨询
                # 拒绝混用目录版本或把 FAQ 当作指定的正式条款。
                # 以下任意条件满足时，拒绝采用政策检索回执。
                # 1. PolicyStep.catalog_revision 已指定，且回执的目录修订不同。
                # 2. 本轮检索范围为正式条款，且回执的候选包含非正式政策条目。
                if (
                    (
                        step.catalog_revision is not None
                        and event.result.catalog_revision != step.catalog_revision
                    )
                    or (
                        policy_mode(state) is PolicySearchMode.FORMAL
                        and any(item.entry_type is not PolicyEntryType.POLICY for item in event.result.candidates)
                    )
                ):
                    emit(InvestigationEvent.OBSERVATION_REJECTED.value, step_id=step.step_id)
                    return OrderStateUpdate(reply=policy_reply(state, emit))
                # endregion

            observation = TaskObservation(
                step_id=step.step_id, status=(
                    ObservationStatus.FAILED if event.result.status is PolicySearchStatus.FAILED
                    else ObservationStatus.COMPLETED
                ),
                tool_event_id=event.event_id, policy_result=event.result,
            )
            emit(InvestigationEvent.OBSERVE.value, observation=observation.model_dump(mode="json"))
            return OrderStateUpdate(observation=observation)
        # endregion

        # region 查单步骤核对订单和回执归属，区分查到、无可操作订单及服务失败
        # 缺少本轮的查单回执，或回执与本次订单查询不符时，无法采用结果。
        # 以下任意条件满足时，拒绝采用查单回执。
        # 1. 本步未收到 OrderToolEvent。
        # 2. 回执的 trace_id 与 OrderState.trace_id 不同，或回执查询的 order_id 与 InvestigationStep.order_id 不同。
        # 3. OrderToolEvent.result.order 存在，且其 order_id 与 InvestigationStep.order_id 不同。
        if (
            not isinstance(event, OrderToolEvent)
            or event.trace_id != state.trace_id
            or event.order_id != step.order_id
            or (
                event.result.order is not None
                and event.result.order.order_id != step.order_id
            )
        ):
            emit(InvestigationEvent.OBSERVATION_REJECTED.value, step_id=step.step_id)
            return OrderStateUpdate(reply=SERVICE_ERROR)
        statuses = {
            OrderQueryStatus.FOUND: ObservationStatus.COMPLETED,
            OrderQueryStatus.UNAVAILABLE: ObservationStatus.NO_EVIDENCE,
            OrderQueryStatus.FAILED: ObservationStatus.FAILED,
        }
        observation = TaskObservation(
            step_id=step.step_id, status=statuses[event.result.status],
            tool_event_id=event.event_id, order_result=event.result,
        )
        emit(InvestigationEvent.OBSERVE.value, observation=observation.model_dump(mode="json"))
        return OrderStateUpdate(observation=observation, order_result=event.result)
        # endregion

    # endregion

    # region 定义调查重规划和结束节点
    # 取得消费者主动索要的政策问题，供检索和解释使用，省去订单编号。
    def explicit_policy_question(state: OrderState) -> str | None:

        # region 普通业务拒绝只用已确认的业务原因查询政策
        decision = cast(ConversationDecision, state.decision)
        if decision.policy_request is None:
            return None
        # endregion

        # region 查找主动请求的内容时删除订单编号并限制文本长度
        return ORDER_NUMBER.sub("", state.question)[:RefundLimits.MAX_POLICY_QUERY_CHARS]
        # endregion

    # 按已确认的资格追加唯一的只读政策步骤，保留解释需要的事实和业务回执。
    def investigate_order_policy(
        state: OrderState, qualification: RefundQualification, *, order_result: OrderQueryResult | None = None,
        refund_result: RefundResult | None = None, denial: bool = False,
    ) -> OrderStateUpdate:

        # region 在唯一的本人订单步骤后追加条款解释步骤
        order_plan = cast(InvestigationPlan, state.plan)
        policy_step = PolicyStep(
            step_id=HostStepId.POLICY.value, kind=InvestigationKind.RETRIEVE_POLICY,
            query=eligibility_query(qualification, policy_question=None if denial else explicit_policy_question(state)),
            depends_on=[HostStepId.ORDER.value],
            completion="按已确认的退款资格查找适用条款",
        )
        plan = InvestigationPlan(steps=[*order_plan.steps, policy_step])
        # endregion

        # region 记录已确认的业务结果并推进到可恢复的政策步骤
        if refund_result is not None:

            # region 在政策调查之前记录实际办理回执
            emit(RefundEvent.RESULT.value, result=refund_result.model_dump(mode="json"))
            # endregion

        emit(InvestigationEvent.REPLAN.value, decision=ReplanDecision(
            action=ReplanAction.CONTINUE, reason="按已确认的退款资格调查适用条款",
        ).model_dump(mode="json"))
        return OrderStateUpdate(plan=plan, step_index=len(plan.steps) - 1,
                                denial_qualification=qualification if denial else None,
                                policy_qualification=None if denial else qualification, order_result=order_result,
                                refund_result=refund_result)
        # endregion

    # 按真实观察继续、限次补查或结束，消费者回复只采用核验后的结果。
    def replan(state: OrderState) -> OrderStateUpdate:

        # region 采用上一节点生成的已核验工具观察
        observation = cast(TaskObservation, state.observation)
        # endregion

        # region 根据政策观察决定补查、答复或降级
        if observation.policy_result is not None:

            # region 检索失败时记录失败决定并返回政策不可用提示
            if observation.status is ObservationStatus.FAILED:
                emit(InvestigationEvent.REPLAN.value, decision=ReplanDecision(
                    action=ReplanAction.FAIL, reason="政策检索失败",
                ).model_dump(mode="json"))
                return OrderStateUpdate(reply=policy_reply(state, emit))
            # endregion

            # region 核验政策候选并记录本轮证据
            step = cast(PolicyStep, current_step(state))
            results = [*state.policy_results, observation.policy_result]
            qualification = state.denial_qualification or state.policy_qualification
            if qualification is not None:

                # region 从正式候选提取规则，核对订单事实和程序资格结论
                answer = answer_eligibility(
                    decide, state.question, step.query, results, state.order_result,
                    qualification=qualification, handling=state.refund_authorization is not None,
                    policy_question=explicit_policy_question(state),
                )
                reply = policy_reply(state, emit, answer.policy_message) if answer.policy_message is not None else None
                evidence = answer.evidence
                retry = answer.retry_query
                # endregion

            else:

                # region 普通政策咨询保留按问题选择依据的流程
                reply, evidence, retry = answer_policy(decide, state.question, step.query, results)
                if reply is not None:
                    reply = policy_reply(state, emit, reply)
                # endregion

            observation = observation.model_copy()
            observation.policy_evidence = evidence
            emit(PolicyEvent.EVIDENCE.value, evidence=evidence.model_dump(mode="json"))
            # endregion

            # region 尚无答复且本轮未补查时仅补查一次正式条款
            # 已给出补查文本且本轮尚无答复、也没有补查过时，才安排一次补查。
            # 以下条件全部满足时，安排一次正式条款补查。
            # 1. 本轮已检索的政策依据还不足以给出答复。
            # 2. 政策答复模块提供了补查正式条款的查询文本。
            # 3. 本轮调查尚未安排政策补查。
            if (
                reply is None
                and retry
                and not state.retry_query
            ):
                emit(InvestigationEvent.REPLAN.value, decision=ReplanDecision(
                    action=ReplanAction.CONTINUE, reason="仅补查一次正式条款",
                ).model_dump(mode="json"))
                return OrderStateUpdate(retry_query=retry, policy_results=results, observation=observation)
            # endregion

            # region 结束政策调查并返回答复或依据不足提示
            emit(InvestigationEvent.REPLAN.value, decision=ReplanDecision(
                action=ReplanAction.FAIL if evidence.status is PolicyEvidenceStatus.CONFLICT or not reply
                else ReplanAction.FINISH, reason=evidence.status.value,
            ).model_dump(mode="json"))
            business_decision = cast(ConversationDecision, state.decision)
            explicit = business_decision.policy_request is not None
            fallback = POLICY_UNAVAILABLE if qualification is not None or explicit else NO_EVIDENCE
            return OrderStateUpdate(reply=reply or policy_reply(state, emit, fallback), observation=observation,
                                    policy_results=results)
            # endregion

        # endregion

        # region 已授权时先检查本人订单、原退款及未决提交
        # 观察模型保证在没有政策检索结果时携带订单查询结果。
        result = cast(OrderQueryResult, observation.order_result)
        if state.refund_authorization is not None:

            # region 办理优先核对原退款及未决提交，资格拒绝继续只读检索
            assert refund is not None
            refund_result = refund.preflight(state.refund_authorization, result, state.trace_id)
            if refund_result is not None:
                denial = refund_result.order_state_denial
                if denial is not None:

                    # region 订单因支付或发货状态被拒时保留结果并调查正式条款
                    return investigate_order_policy(state, denial, order_result=result, refund_result=refund_result,
                                                    denial=True)
                    # endregion

                # region 已有退款结果或无法操作时直接回复该业务结果
                return OrderStateUpdate(refund_result=refund_result)
                # endregion

            # endregion

            # region 初查允许办理时进入独立的业务复核
            decision = ReplanDecision(action=ReplanAction.CONTINUE, reason="初查允许办理，复核本人订单")
            emit(InvestigationEvent.REPLAN.value, decision=decision.model_dump(mode="json"))
            return OrderStateUpdate(replan_decision=decision)
            # endregion

        # endregion

        # region 对取得可信订单事实的资格咨询直接判断资格
        order = result.order
        business_decision = cast(ConversationDecision, state.decision)
        # 资格咨询查到本人订单且取得发货状态后，才按订单事实判断资格。
        # 以下条件全部满足时，按本人订单事实判断退款资格。
        # 1. 本轮是只读资格咨询。
        # 2. 本轮已经从订单服务取得本人订单事实。
        # 3. 资格咨询必须取得完整发货事实。
        if (
            business_decision.order_goal is OrderGoal.ELIGIBILITY
            and order is not None
            and order.shipping_status is not None
        ):
            qualification = qualify_refund(payment_status=order.payment_status, shipping_status=order.shipping_status,
                                           refund_status=order.refund_status)
            # 已确认订单合格且消费者没有索要依据时，直接回答资格。
            # 以下条件全部满足时，直接回答已经核实的退款资格。
            # 1. 订单符合退款资格。
            # 2. 普通资格咨询没有请求政策依据。
            if (
                qualification is RefundQualification.ELIGIBLE
                and business_decision.policy_request is None
            ):

                # region 合格咨询按业务事实答复，省去政策调查
                return OrderStateUpdate(reply=eligibility_reply(result, qualification))
                # endregion

            # region 有明确资格拒绝或消费者要求依据时调查正式条款
            return investigate_order_policy(state, qualification, order_result=result,
                                            denial=qualification is not RefundQualification.ELIGIBLE)
            # endregion

        # endregion

        # region 根据普通查单的实际观察记录决定，并按订单事实回复
        if observation.status is ObservationStatus.FAILED:

            # region 订单服务查询失败时记录失败决定
            decision = ReplanDecision(action=ReplanAction.FAIL, reason="订单查询失败")
            # endregion

        else:

            # region 订单服务正常返回查询结果时记录完成决定
            decision = ReplanDecision(action=ReplanAction.FINISH, reason="唯一的查单步骤已结束")
            # endregion

        emit(InvestigationEvent.REPLAN.value, decision=decision.model_dump(mode="json"))
        return OrderStateUpdate(replan_decision=decision, reply=order_reply(result))
        # endregion

    # endregion

    # region 定义复核、受控发送及确定性回复节点
    # 重查本人订单，按最新事实复核授权对应的办理资格。
    def review_refund(state: OrderState) -> OrderStateUpdate:

        # region 将已核验的本轮输入交给固定业务能力进行最终复核
        assert refund is not None
        assert state.refund_authorization is not None
        current = refund.read_current_order(state.refund_authorization, state.trace_id)
        result = refund.review(state.refund_authorization, state.trace_id, current)
        if isinstance(result, PreparedRefund):

            # region 最新状态仍允许办理时准备受控发送
            return OrderStateUpdate(prepared_refund=result, order_result=current)
            # endregion

        denial = result.order_state_denial
        if denial is not None:

            # region 复核发现资格变化时按最新订单事实调查拒绝依据
            return investigate_order_policy(state, denial, order_result=current, refund_result=result, denial=True)
            # endregion

        return OrderStateUpdate(refund_result=result, order_result=current)
        # endregion

    # 仅对活跃会话轮次完成复核的提交尝试发送一次，拒绝 checkpoint 自动重放。
    def send_refund(state: OrderState) -> OrderStateUpdate:

        # region 验证当前正在处理原授权轮次及其已复核的提交信息
        prepared = state.prepared_refund
        # 提交必须来自当前活跃轮次，且仍与本轮已复核的授权一致。
        # 以下任意条件满足时，阻止发送本次退款提交。
        # 1. 图正在恢复而没有本轮消费者输入。
        # 2. 该轮不是当前 CLI 正在处理的输入。
        # 3. 本轮没有已复核的提交信息。
        # 4. 提交来自其他轮次的追踪标识。
        # 5. 提交关联的办理授权与当前授权不一致。
        if (
            is_live is None
            or not is_live(state.trace_id)
            or prepared is None
            or prepared.trace_id != state.trace_id
            or prepared.authorization != state.refund_authorization
        ):

            # region 轮次或授权不匹配时返回待核对结果
            return OrderStateUpdate(refund_result=RefundResult(
                status=RefundOutcome.UNCONFIRMED, reason=RefundReason.RECEIPT_UNKNOWN,
            ))
            # endregion

        # endregion

        # region 使用当前有效提交继续单次发送
        assert refund is not None
        result = refund.send(prepared)
        denial = result.order_state_denial
        if denial is not None:

            # region 事务已结束且确认资格拒绝时按该次回执调查政策
            return investigate_order_policy(state, denial, refund_result=result, denial=True)
            # endregion

        return OrderStateUpdate(refund_result=result)
        # endregion

    # 根据真实业务回执输出消费者回复，不再调用模型。
    def render_refund(state: OrderState) -> OrderStateUpdate:

        # region 记录业务结果并按确定性模板生成回复
        result = cast(RefundResult, state.refund_result)
        # 消费者本轮明确索要依据时先核对能否解释，恢复的办理回执可直接回复。
        # 以下条件全部满足时，核对本轮办理依据是否可解释。
        # 1. 当前快照保留了本轮办理请求。
        # 2. 消费者同时要求解释退款依据。
        if (
            state.decision is not None
            and state.decision.policy_request is PolicyRequest.BASIS
        ):

            # region 取得真实退款单后，按可核实的办理前事实调查政策
            order_result = state.order_result
            order = order_result.order if order_result is not None else None
            # 原单及其对应的本人订单事实齐全时，才按这些事实查找依据。
            # 以下条件全部满足时，用本人订单事实调查办理依据。
            # 1. 办理已经确认退款单及其目标。
            # 2. 最新一次已核验的本人订单与退款单一致。
            # 3. 核验提交依据需要可信发货状态。
            # 4. 真实回执属于该订单。
            if (
                result.refund is not None
                and order is not None
                and order.shipping_status is not None
                and result.refund.order_id == order.order_id
            ):
                qualification = qualify_refund(payment_status=order.payment_status,
                                               shipping_status=order.shipping_status,
                                               refund_status=order.refund_status)
                # 按退款成功前的事实或已核实的已有退款状态解释条款。
                # 以下任意条件满足时，确定用于条款解释的资格。
                # 1. 退款成功以提交前已核验的合格状态解释。
                # 2. 回复原退款时，已有退款状态也经过可信查单核实。
                if (
                    result.status is RefundOutcome.SIMULATED_SUCCEEDED
                    or qualification is RefundQualification.ALREADY_REFUNDED
                ):

                    # region 按真实退款单和已核验的资格追加只读调查
                    return investigate_order_policy(state, qualification, order_result=order_result,
                                                    refund_result=result)
                    # endregion

            # endregion

            # region 缺少可解释的资格事实时保留业务回执并说明依据不可核实
            emit(RefundEvent.RESULT.value, result=result.model_dump(mode="json"))
            return OrderStateUpdate(reply=policy_reply(state, emit))
            # endregion

        emit(RefundEvent.RESULT.value, result=result.model_dump(mode="json"))
        return OrderStateUpdate(reply=refund_reply(result, emit))
        # endregion

    # endregion

    # region 按流程节点标识返回各处理函数
    return {
        OrderFlowNode.INTENT: intent,
        OrderFlowNode.PLAN: plan,
        OrderFlowNode.EXECUTE: execute,
        OrderFlowNode.OBSERVE: observe,
        OrderFlowNode.REPLAN: replan,
        OrderFlowNode.REVIEW_REFUND: review_refund,
        OrderFlowNode.SEND_REFUND: send_refund,
        OrderFlowNode.REFUND_REPLY: render_refund,
    }
    # endregion


# 在已确认的业务结果后附上核验的依据或政策降级说明。
def policy_reply(state: OrderState, emit: Callable[..., None], message: str = POLICY_UNAVAILABLE) -> str:

    # region 提交前拒绝或只读资格咨询使用可信的查单事实
    qualification = state.denial_qualification or state.policy_qualification
    # 查单事实与资格结论均已核实时，解释只读咨询或提交前拒绝的资格。
    # 以下条件全部满足时，用政策依据解释只读咨询或提交前拒绝的结果。
    # 1. OrderState.order_result 已提供可信的本人订单详情。
    # 2. qualification 已取得本次调查采用的资格结论。
    # 3. OrderState.refund_result 为空，或 OrderState.denial_qualification 记录了提交前拒绝的资格。
    if (
        state.order_result is not None
        and state.order_result.order is not None
        and qualification is not None
        and (
            state.refund_result is None
            or state.denial_qualification is not None
        )
    ):

        # region 以查单事实解释退款资格并附政策说明
        message = eligibility_reply(
            state.order_result, qualification, message, handling=state.refund_authorization is not None,
        )
        # endregion

    elif state.refund_result is not None:

        # region 已有办理回执时先回复真实结果，再解释政策
        message = f"{refund_reply(state.refund_result, emit)}\n{message}"
        # endregion

    # endregion

    # region 等待条款时告知本轮未提交及后续明确办理所需的输入
    # 本轮明确要先看条款时，告知消费者须重新给出办理指令。
    # 以下条件全部满足时，提示消费者需再发明确办理指令。
    # 1. 快照已保存本轮意图。
    # 2. 消费者要先看条款或把正式条款设为前提。
    if (
        state.decision is not None
        and state.decision.policy_request is PolicyRequest.BEFORE_REFUND
    ):

        # region 等待条款的消费者可在后续消息重新明确授权
        return f"{message}\n本轮未提交退款。如要办理，请在同一条新消息中明确要求退款，并写出唯一的演示订单编号。"
        # endregion

    return message
    # endregion


# 按失败的调查步骤和消费者意图生成本轮降级回复。
def investigation_failure(node: OrderFlowNode, state: OrderState, emit: Callable[..., None]) -> OrderStateUpdate:

    # region 意图识别失败时保留待补号问题并提示本轮未能查单
    if node is OrderFlowNode.INTENT:
        return OrderStateUpdate(question=state.question, eligibility_question=state.eligibility_question,
                                reply=ORDER_QUERY_INCOMPLETE)
    # endregion

    # region 政策调查失败时保留已确认的资格或办理结果
    # 资格拒绝、正在检索条款或通用政策咨询时，按政策调查路径生成降级答复。
    # 以下任意条件满足时，按政策调查生成降级答复。
    # 1. OrderState.denial_qualification 已记录待解释的拒绝原因。
    # 2. OrderState.plan 已建立，且当前步骤是只读 PolicyStep。
    # 3. OrderState.decision 已记录本轮决定，且 intent 为通用政策咨询。
    if (
        state.denial_qualification is not None
        or (
            state.plan is not None
            and isinstance(state.plan.steps[state.step_index], PolicyStep)
        )
        or (
            state.decision is not None
            and state.decision.intent is ConversationIntent.POLICY_QUESTION
        )
    ):
        return OrderStateUpdate(reply=policy_reply(state, emit))
    # endregion

    # region 其他调查失败时提示本轮未能查单
    return OrderStateUpdate(reply=ORDER_QUERY_INCOMPLETE)
    # endregion
