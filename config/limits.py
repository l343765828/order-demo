"""退款演示使用的固定配置和约束。"""

from enum import StrEnum
from typing import Final


# 组装层显式启用的命名池。
class ExecutorPool(StrEnum):
    # 处理答复完成后的查单长期偏好提取。
    MEMORY = "memory"


# 限制订单偏好模型调用和召回所需的规模。
class OrderPreferenceLimits:
    CONTEXT_MESSAGES: Final = 6  # 语义识别保留的最近消息条数。
    MAX_SOURCE_CHARS: Final = 1600  # 可以持久化的相关原话总字符数。
    SEARCH_RESULTS: Final = 3  # 每次语义召回返回的最大记录数。
    EMBEDDING_DIMENSIONS: Final = 1024  # 项目当前偏好向量所需的向量维数。
    ACTIVATION_METADATA: Final = "preference_state"  # Mem0 记录的发布状态字段。
    REVISION_METADATA: Final = "preference_revision"  # Mem0 记录的授权顺序，取自已持久化的消费者消息。
    LATEST_AUTHORIZATION_METADATA: Final = "preference_latest_authorization"  # 最近受理的设置授权或删除操作。
    CURRENT_METADATA: Final = "preference_current"  # 过滤当前权威记录，剔除不可见的写入候补。
    COLLECTION_PREFIX_PATTERN: Final = r"[A-Za-z_][A-Za-z0-9_]{0,95}"  # 为候选和生效集合后缀保留名称空间。
    CANDIDATE_COLLECTION_SUFFIX: Final = "_candidates"  # 尚未通过应用核对的独立集合。
    ACTIVE_COLLECTION_SUFFIX: Final = "_active"  # 存放当前生效值与删除顺序的独立集合。
    MILVUS_METRIC: Final = "COSINE"  # 对偏好文本做语义召回时使用余弦相似度。
    TIMED_MILVUS_PROVIDER: Final = "order_demo_timed_milvus"  # Mem0 SDK 的项目专用向量适配器标识。


# 统一退款业务流程和请求契约使用的长度上限，按字符计数。
class RefundLimits:
    FEN_PER_YUAN: Final[int] = 100  # 一元人民币对应的整数分数。
    MAX_REFUND_IDENTIFIER_CHARS: Final[int] = 64  # 退款单、提交、会话和追踪标识的字符上限。
    MAX_POLICY_QUERY_CHARS: Final[int] = 2_000  # 政策首次查询及补查文本的字符上限。
    MAX_CONVERSATION_HISTORY_CHARS: Final[int] = 3_500  # 本轮累计会话消息正文的字符上限。
    MAX_ORDER_ID_CHARS: Final[int] = 64  # 订单调查和查单请求接受的订单号字符上限。
    MAX_STEP_ID_CHARS: Final[int] = 64  # 调查步骤编号的字符上限。
    MAX_DECISION_TEXT_CHARS: Final[int] = 160  # 步骤完成条件和重规划原因的字符上限。
    MAX_INVESTIGATION_STEPS: Final[int] = 2  # 单次计划中的调查步骤上限。
    TOOL_CALLS_PER_STEP: Final[int] = 1  # 每个调查步骤最多发送一次只读工具请求。
    SUBAGENT_RECURSION_LIMIT: Final[int] = 20  # 调查执行器最多执行的图超步数。
    DEEPAGENT_TASK_TOOL: Final[str] = "task"  # DeepAgents 原生子任务委派工具。


# 统一外部连接和工具调用的超时。
class ConnectionLimits:
    TCP_MAX_PORT: Final[int] = 65535  # 可配置的 TCP 服务端口上限。
    MCP_TOKEN_MIN_CHARS: Final[int] = 32  # MCP 读取及执行凭据的最小字符数。
    REFUND_CALL_SECONDS: Final[int] = 15  # 固定退款读写工具单次调用超时秒数。
    MYSQL_CONNECT_SECONDS: Final[int] = 5  # MySQL 连接超时秒数。
    MYSQL_READ_SECONDS: Final[int] = 5  # MySQL 等待读取数据库响应的秒数。
    MYSQL_WRITE_SECONDS: Final[int] = 5  # MySQL 等待发送数据库请求的秒数。
    MYSQL_POOL_CONNECTIONS: Final[int] = 5  # 连接池中的常驻连接容量。
    MYSQL_POOL_OVERFLOW_CONNECTIONS: Final[int] = 0  # 连接池用满时允许的额外连接数。
    MYSQL_POOL_WAIT_SECONDS: Final[int] = 5  # 等待池中可用连接的秒数。
    MYSQL_POOL_RECYCLE_SECONDS: Final[int] = 1800  # 重新借用连接时允许的最长连接存续秒数。
    MYSQL_CONVERSATION_LOCK_WAIT_SECONDS: Final[int] = 0  # 同一会话已被占用时立即拒绝。
    MYSQL_ORDER_PREFERENCE_LOCK_WAIT_SECONDS: Final[int] = 15  # 给并发偏好发布等待消费者锁的时间。
    MYSQL_ORDER_PREFERENCE_LOCK_READ_SECONDS: Final[int] = (
        MYSQL_ORDER_PREFERENCE_LOCK_WAIT_SECONDS + MYSQL_READ_SECONDS
    )  # 偏好锁等待结束后仍留出普通数据库响应的读取时间。
    MYSQL_POLICY_LOCK_WAIT_SECONDS: Final[int] = 0  # 同一文档版本已在发布时立即拒绝。
    MYSQL_CHARSET: Final[str] = "utf8mb4"  # MySQL 连线使用的 UTF-8 字符集。
    MYSQL_DATABASE_NAME_MAX_CHARS: Final[int] = 64  # MySQL 8.0 数据库标识符字符上限。
    MYSQL_DATABASE_COLLATION: Final[str] = "utf8mb4_0900_ai_ci"  # 演示库初始化使用的排序规则。
    MYSQL_UTC_INIT_COMMAND: Final[str] = "SET time_zone = '+00:00'"  # 新建 MySQL 会话时统一使用 UTC。
    MCP_HTTP_SECONDS: Final[int] = 90  # MCP HTTP 传输超时秒数。
    POLICY_SESSION_SECONDS: Final[int] = 90  # 政策调查会话读取超时秒数。
    POLICY_CALL_SECONDS: Final[int] = 60  # 政策调查工具调用超时秒数。
    POLICY_BOUND_TOOL_SECONDS: Final[int] = 90  # 独立政策工具调用超时秒数。
    ORDER_CALL_SECONDS: Final[int] = 8  # 查单会话和工具调用超时秒数。


# 声明内网模型客户端不发送的 OpenAI 鉴权和租户请求头。
class ModelHTTP:
    OMITTED_OPENAI_HEADERS: Final = ("Authorization", "OpenAI-Organization", "OpenAI-Project")


# MCP 调用中 Host 和服务端用于关联业务事件的协议字段。
class McpCorrelationField(StrEnum):
    TRACE_ID = "trace_id"  # 标识同一轮调查和办理。
    TOOL_EVENT_ID = "tool_event_id"  # 标识同一轮内的单次工具调用。


# 声明模拟退款业务读写共用的持久化名称。
class RefundTables:
    ORDERS: Final = "orders"  # 本人订单及实付事实。
    REFUNDS: Final = "refunds"  # 已确认的模拟退款。
    DISPATCHES: Final = "refund_dispatches"  # Host 保存的授权和提交状态。
    SESSIONS: Final = "conversation_sessions"  # 会话归属。
    MESSAGES: Final = "conversation_messages"  # 授权来源原文。
    SUMMARIES: Final = "conversation_summaries"  # 按退款会话保存的历史摘要。
    ORDER_PREFERENCE_FOLLOW_UPS: Final = "conversation_preference_follow_ups"  # 与助手原文绑定的会话待办。
    CONSUMER_PREFERENCES: Final = "consumer_preferences"  # 演示重置及隔离验证所用的旧版偏好表。


# LangGraph MySQL Saver 保存本退款流程快照和相关通道的表名。
class RefundCheckpointTables:
    CHECKPOINTS: Final = "checkpoints"  # 图状态的历史快照。
    BLOBS: Final = "checkpoint_blobs"  # 各通道版本的序列化值。
    WRITES: Final = "checkpoint_writes"  # 图节点已提交的中间写入。


# 声明退款会话持久化使用的固定标识。
class ConversationStorage:
    MAX_SUMMARY_REVISION: Final[int] = (1 << 32) - 1  # 摘要版本列使用 MySQL 无符号 INT。
    MAX_MESSAGE_SEQUENCE: Final[int] = (1 << 64) - 1  # 会话消息序号列使用 MySQL 无符号 BIGINT。
    LOCK_PREFIX: Final[str] = "order_demo:conversation:"  # 拼接会话 UUID，保持原 MySQL 命名锁。
    ORDER_PREFERENCE_LOCK_PREFIX: Final[str] = "order_demo:pref:"  # 稳定串行化同一消费者的 Mem0 写入。
    ORDER_PREFERENCE_LOCK_DIGEST_CHARS: Final[int] = 32  # 兼容 MySQL 命名锁的长度上限。


# MySQL 政策发布目录使用的表名，建表和读写操作共用。
class PolicyCatalogTables:
    HEAD: Final[str] = 'policy_catalog_head'  # 保存对新调查开放的最新修订。
    RELEASES: Final[str] = 'policy_releases'  # 保存每份文档版本的发布历史。
    VERSION_LOCK_NAMESPACE: Final[str] = 'policy'  # 标识政策版本发布使用的命名锁。


# 统一政策向量存储和检索使用的集合名称与约束。
class PolicyLimits:
    MILVUS_COLLECTION_NAME: Final[str] = 'order_demo_refund_policy'  # 退款政策在 Milvus 中的专用集合。
    CATALOG_REVISION_MAX: Final[int] = (1 << 64) - 1  # MySQL 目录修订字段可保存的最大无符号整数。
    PUBLISHER_MAX_CHARS: Final[int] = 128  # 发布者标识的字符上限。
    READBACK_BATCH_SIZE: Final[int] = 128  # 强一致回读时 Milvus 每批条数。
    EXISTS_PROBE_ROWS: Final[int] = 1  # 存在性查询最多读取一个主键。
    CHUNK_FIELD: Final = "chunk_id"  # 向量条目的稳定主键。
    VECTOR_FIELD: Final = "embedding"  # 用于召回的归一化向量字段。
    INDEX_TYPE: Final = "FLAT"  # 政策发布使用的精确向量索引。
    INDEX_METRIC: Final = "IP"  # 采用归一化向量内积比较政策条目。
    # 政策字段在 Milvus 中允许的最大 UTF-8 字节数。
    FIELD_BYTES: Final[dict[str, int]] = {
        CHUNK_FIELD: 64, 'document_id': 64, 'title': 256, 'version': 32,
        'clause_id': 32, 'entry_type': 16, 'text': 4096,
    }
    VECTOR_DIMENSIONS: Final[int] = 1024  # 政策向量的维度。
    VECTOR_NORM_TOLERANCE: Final[float] = 0.0001  # 单位向量模长的允许误差。
    MAX_RECALLED_ENTRIES: Final[int] = 8  # 单次检索最多召回的条目数。
    MAX_RANKED_ENTRIES: Final[int] = 3  # 单次检索最多返回的重排条目数。
    EXCERPT_BOUNDARIES: Final[str] = "。！？；\n"  # 中文条款原文可用的句段分隔符。
    EXPLICIT_SCOPE_WORD: Final[str] = "仅限"  # 提示原文具有明确适用范围的词。
    # 匹配以退款办理为结论的必要条件句。
    REFUND_SCOPE_CONDITION_PATTERN: Final[str] = (
        r"(?:只有|须)[^。！？；\n]*?(?:才能|才可|方可)"
        r"(?:(?:办理)?(?:模拟)?退款|办理)[ \t]*(?=[。！？；，,\n]|$)"
    )
    EXPLICIT_EXCEPTION_WORD: Final[str] = "除外"  # 提示原文有独立排除条件的词。
    MILVUS_CONNECT_TIMEOUT_SECONDS: Final[int] = 10  # 连接 Milvus 的超时秒数。
    MILVUS_SEARCH_TIMEOUT_SECONDS: Final[int] = 15  # Milvus 检索的超时秒数。
    MILVUS_WRITE_TIMEOUT_SECONDS: Final[int] = 30  # Milvus 建表及写入的超时秒数。


# 声明 Milvus 业务集合共用的命名规范和一致性标识。
class MilvusSettings:
    COLLECTION_NAME_MAX_CHARS: Final[int] = 255  # 标准部署的集合名字符上限。
    COLLECTION_NAME_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*$"
    STRONG_CONSISTENCY: Final = "Strong"  # 读取最新可见的政策索引和偏好权威记录。


# 统一长期偏好表使用的字段长度。
class PreferenceLimits:
    MAX_CONSUMER_ID_CHARS: Final[int] = 64  # 消费者编号的字符上限。
