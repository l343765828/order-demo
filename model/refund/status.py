"""退款业务流程及会话状态模型使用的枚举。"""

from enum import StrEnum


# 区分能携带退款授权的消费者原文和助手回复。
class ConversationRole(StrEnum):
    USER = "user"  # 消费者亲自发出的消息，可作为本次授权的依据。
    ASSISTANT = "assistant"  # 演示助理发出的回复，无消费者授权效力。


# 表示消费者本轮的业务意图。
class ConversationIntent(StrEnum):
    ORDER_QUESTION = "order_question"  # 查询本人订单状态或咨询该订单能否退款。
    POLICY_QUESTION = "policy_question"  # 咨询通用退款规则，例如退款条件或到账时间。
    REFUND_REQUEST = "refund_request"  # 明确请求办理退款，包括满足条件时办理的请求。
    CANCEL = "cancel"  # 请求取消尚未执行的退款办理。
    CHANGE_ORDER = "change_order"  # 请求更换本次退款办理的目标订单。
    MEMORY_REQUEST = "memory_request"  # 单独提出旧详略要求或回应历史详略确认。
    OUT_OF_SCOPE = "out_of_scope"  # 请求超出退款演示支持的业务范围。
    UNCLEAR = "unclear"  # 当前消息不足以确定意图，例如无法区分咨询和办理，需要先澄清。


# 区分订单状态查询和退款资格咨询。
class OrderGoal(StrEnum):
    STATUS = "status"  # 查询订单的支付、发货或模拟退款状态。
    ELIGIBILITY = "eligibility"  # 结合订单事实和政策解释能否退款，本轮只做咨询。


# 区分消费者索要依据和要求先确认条款的政策需求。
class PolicyRequest(StrEnum):
    # 消费者主动索要政策依据，可独立咨询或附在当轮办理指令后。
    BASIS = "basis"
    # 消费者要先看条款再决定，或将查到正式条款设为办理条件，本轮只调查。
    BEFORE_REFUND = "before_refund"


# 区分模型对本轮订单号提取的三种结果。
class OrderIdExtractionStatus(StrEnum):
    EXTRACTED = "extracted"  # 本轮消息明确指定唯一目标，保留编号的原样写法。
    MISSING = "missing"  # 本轮未给出目标编号，仅指代历史订单也属于缺号。
    AMBIGUOUS = "ambiguous"  # 本轮提到多个不同编号，无法确定唯一目标。


# 标记本轮意图判断及其模型提取观测事件。
class IntentEvent(StrEnum):
    DECISION = "intent"  # 记录应用采用的本轮业务意图。
    ORDER_ID_EXTRACTION = "order_id_extraction"  # 记录模型返回的原样编号、提取状态和原文依据。


# 表示调查后继续、结束或失败。
class ReplanAction(StrEnum):
    CONTINUE = "continue"  # 根据已有观察继续调查或补查政策。
    FINISH = "finish"  # 调查已得出结果，可以结束本轮。
    FAIL = "fail"  # 查询失败或证据不足，结束本轮并说明原因。


# 标记调查节点、委派和只读工具的结构化过程事件。
class InvestigationEvent(StrEnum):
    NODE = "graph_node"  # 开始执行当前流程节点。
    NODE_FAILED = "node_failed"  # 节点无法完成时记录错误类型。
    PLAN = "plan"  # 调查计划通过校验并被采用。
    PLAN_REJECTED = "plan_rejected"  # 模型计划违背当前调查目标或依赖约束。
    EXECUTE = "execute"  # 开始当前调查步骤并记录调用额度。
    OBSERVE = "observe"  # 已核对并采用本轮工具回执。
    OBSERVATION_REJECTED = "observation_rejected"  # 回执与当前轮次或步骤不符。
    REPLAN = "replan"  # 记录继续调查、结束或失败的原因。
    AGENT_TOOL_REJECTED = "agent_tool_rejected"  # 拒绝不符合当前调查约束的模型工具调用。
    REACT_CALL = "react_call"  # 子 Agent 按步骤发送只读工具请求。
    MCP_CALL_FAILED = "mcp_call_failed"  # MCP 工具调用无法取得可信结果。
    MCP_OBSERVATION = "mcp_observation"  # 记录实际工具结果供核验。
    REACT_OBSERVATION = "react_observation"  # 实际工具结果已回传给子 Agent。
    DEEPAGENT_DELEGATE = "deepagent_delegate"  # 已把当前步骤委派给指定子 Agent。
    AGENT_OBSERVATION_REJECTED = "agent_observation_rejected"  # 未能核实调查回执的回传或委派结果。
    INVESTIGATION_FAILED = "investigation_failed"  # 调查连接或模型循环不能完成。


# 标识当前只读调查允许委派的 Agent，以及被关闭的默认子 Agent。
class InvestigationAgent(StrEnum):
    ORDER = "order-agent"  # 仅查询本轮指定的本人订单。
    POLICY = "policy-agent"  # 仅检索本轮指定范围的退款政策。
    GENERAL = "general-purpose"  # SDK 的默认子 Agent 在本演示中禁止委派。


# 标识 Host 拒绝转发模型工具调用的原因。
class InvestigationRejection(StrEnum):
    BAD_ARGUMENTS = "bad_arguments"  # 工具参数无法按业务模型解析。
    WRONG_TOOL_OR_ORDER = "wrong_tool_or_order"  # 工具或参数与当前步骤不一致。
    TOOL_BUDGET = "tool_budget"  # 当前步骤已经尝试过一次工具调用。
    WRONG_DELEGATE = "wrong_delegate"  # 请求的委派工具或目标子 Agent 不被允许。
    DELEGATION_BUDGET = "delegation_budget"  # 已安排本次调查的唯一委派。


# 标识 CLI Host 启动、会话恢复和答复完成事件。
class HostEvent(StrEnum):
    UNAVAILABLE = "host_unavailable"  # 配置或业务存储不可用，对话无法运行。
    SESSION_LOADED = "session_loaded"  # 已载入本人原文和当前检查点。
    TURN_COMPLETED = "turn_completed"  # 本轮实际答复已保存，准备向消费者显示。


# 区分订单与政策调查步骤。
class InvestigationKind(StrEnum):
    INSPECT_ORDER = "inspect_order"  # 按当前消费者身份读取一笔订单的业务事实。
    RETRIEVE_POLICY = "retrieve_policy"  # 检索并重排当前版本的退款政策候选。


# 定义由 Host 固定生成的调查计划步骤标识。
class HostStepId(StrEnum):
    ORDER = "order"  # 在退款资格咨询中读取本人订单事实，供政策检索使用。
    POLICY = "policy"  # 在通用咨询或订单资格咨询中检索退款政策。


# 表示调查步骤是否完成、缺少依据或失败。
class ObservationStatus(StrEnum):
    COMPLETED = "completed"  # 步骤正常取得订单结果或政策检索结果。
    NO_EVIDENCE = "no_evidence"  # 步骤正常返回，但未找到可继续调查的本人订单。
    FAILED = "failed"  # 工具查询失败，无法取得本步骤的业务结果。


# 管理命令显式选择初始化、装载或重置退款演示数据。
class DemoDataCommand(StrEnum):
    INIT = "init"  # 创建缺失的库及包含当前约束的应用表。
    SEED = "seed"  # 补齐演示订单和示例退款，保留现有业务记录。
    RESET = "reset"  # 清空现有退款演示状态并重新装载种子。


# 区分模拟退款执行及回执核对后的业务结果。
class RefundOutcome(StrEnum):
    SIMULATED_SUCCEEDED = "simulated_succeeded"  # 本次执行产生了真实的模拟业务记录。
    ALREADY_REFUNDED = "already_refunded"  # 已有原单，直接返回既有业务记录。
    DENIED = "denied"  # 业务条件未通过，未产生新退款。
    FAILED = "failed"  # 明确没有成功写入，原因属于技术故障。
    UNCONFIRMED = "unconfirmed"  # 当前无法确定结果，保留未决拦截。


# 区分只读查询找到原单、暂未找到和无法查询。
class RefundLookupStatus(StrEnum):
    FOUND = "found"  # 已读取可信退款记录。
    NOT_FOUND = "not_found"  # 当前未查到本人退款，不能据此认定未发送。
    UNAVAILABLE = "unavailable"  # 业务存储或传输未能给出可信观察。


# 标记提交记录对同订单后续办理的拦截和结果。
class DispatchStatus(StrEnum):
    PENDING = "pending"  # 已记录授权并等待一次执行或核对。
    UNCONFIRMED = "unconfirmed"  # 已尝试发送但目前无法确定结果。
    SUCCEEDED = "succeeded"  # 已关联可信的原模拟退款单。
    CLOSED_NO_REFUND = "closed_no_refund"  # 已拒绝或已确认无退款并关闭。


# 为拒绝、技术失败和未决结果记录可追踪的业务原因。
class RefundReason(StrEnum):
    UNAVAILABLE_ORDER = "unavailable_order"  # 本人没有可操作的该订单。
    UNPAID = "unpaid"  # 订单未支付。
    SHIPPED = "shipped"  # 订单已发货。
    INVALID_DISPATCH = "invalid_dispatch"  # 请求缺少匹配的有效提交和授权。
    POLICY_UNAVAILABLE = "policy_unavailable"  # 当前政策依据无法支持执行。
    POLICY_NOT_SAVED = "policy_not_saved"  # 保存最终政策事件未得到确认。
    DISPATCH_NOT_SAVED = "dispatch_not_saved"  # 保存本次提交未得到确认。
    EXECUTION_UNAVAILABLE = "execution_unavailable"  # 执行通道未配置或确认无法使用。
    DATABASE_FAILURE = "database_failure"  # 数据库明确没有提交退款。
    RECEIPT_UNKNOWN = "receipt_unknown"  # 暂时无法确认已尝试的业务结果。


# 表示本人订单按可信状态得出的退款资格。
class RefundQualification(StrEnum):
    ELIGIBLE = "eligible"  # 已支付、未发货且无原退款，可以首次办理。
    ALREADY_REFUNDED = RefundOutcome.ALREADY_REFUNDED.value  # 已有原退款，办理时优先返回原回执。
    UNPAID = RefundReason.UNPAID.value  # 尚未支付，优先于发货状态说明拒绝。
    SHIPPED = RefundReason.SHIPPED.value  # 已支付但已发货，不能首次办理。

    # 将首次办理的状态拒绝转换为执行原因，其他资格结果由调用方分别处理。
    @property
    def denial_reason(self) -> RefundReason | None:

        # region 将支付或发货拒绝转换为对应的办理回执原因
        match self:
            case RefundQualification.UNPAID:
                return RefundReason.UNPAID
            case RefundQualification.SHIPPED:
                return RefundReason.SHIPPED
            case _:

                # region 原退款或合格结果由调用方各自处理
                return None
                # endregion

        # endregion


# 区分预置模拟退款与实际执行创建的记录。
class RefundSource(StrEnum):
    SEED = "seed"  # 初始化时装载的模拟结果，未关联运行时提交。
    EXECUTION = "execution"  # 由受控执行创建，关联实际幂等键。


# 记录退款执行中特有的结构化事件。
class RefundEvent(StrEnum):
    POLICY_VERIFIED = "refund_policy_verified"  # 已保存最终政策依据。
    DISPATCH_SAVED = "refund_dispatch_saved"  # 已确认本次带授权提交。
    SUBMIT = "refund_submit"  # Host 开始唯一一次受控调用。
    LOOKUP = "refund_lookup"  # 固定节点只读核对原退款。
    RESULT = "refund_result"  # 业务结果已经确定或仍待核对。
    STORE_FAILED = "refund_store_failed"  # 关键保存或结果状态回写失败。
    TOOL_FAILED = "refund_tool_failed"  # 本次受控 MCP 调用无法提供可信回执。
    REPLY_FAILED = "refund_reply_failed"  # 确定性模板展示发生故障。
