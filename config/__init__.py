"""从 JSON 加载演示服务配置。"""
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from config.demo import DEMO_DATABASE
from config.limits import ExecutorPool, PolicyLimits

DEFAULT_PATH: Final = Path(__file__).with_name("local.json")
_config_path = DEFAULT_PATH
_ORDER_PREFERENCE_PREFIX_FIELD: Final = "order_preference_collection_prefix"
_EXECUTORS_FIELD: Final = "executors"
_DEFAULT_MCP_LISTEN_HOST: Final = "127.0.0.1"


# 保存 MySQL 主机、端口和连接账号配置。
@dataclass(frozen=True)
class MySQLConfig:
    # 保存订单、退款模拟记录和会话数据的 MySQL 主机地址。
    host: str
    # 应用连接 MySQL 使用的 TCP 端口。
    port: int
    # 应用连接 MySQL 使用的数据库账号。
    user: str
    # 数据库账号的连接密码，从本地配置读取。
    password: str
    # 订单、会话和检查点所在库，隔离验收可指向专用库。
    database: str = DEMO_DATABASE


# 保存 MCP 服务地址、监听端口和只读访问凭据。
@dataclass(frozen=True)
class MCPConfig:
    # Host 调用独立 MCP 查单和政策检索服务的地址。
    url: str
    # MCP 服务启动时监听的 TCP 端口。
    port: int
    # MCP 服务用于验证只读调用的 Bearer 凭据。
    read_token: str
    # MCP 服务的监听地址，默认只接受本机连接。
    host: str = _DEFAULT_MCP_LISTEN_HOST
    # 固定执行节点和 MCP Server 共用的独立凭据。为空时保持只读运行。
    write_token: str | None = None


# 保存免鉴权 Qwen 服务的地址和模型参数。
@dataclass(frozen=True)
class QwenConfig:
    # Host 和调查子 Agent 调用 Qwen 的 API 基址。
    base_url: str
    # 意图识别、计划生成和调查使用的模型标识。
    model: str
    # 单次模型请求允许生成的最大 token 数。
    max_completion_tokens: int
    # 模型 HTTP 调用的超时设置，单位为秒。
    timeout: int


# 保存政策向量编码所用的模型服务配置。
@dataclass(frozen=True)
class EmbeddingConfig:
    # 向量编码请求的完整 HTTP API 地址。
    url: str
    # 政策条目和查询文本使用的向量模型标识。
    model: str
    # 向量编码请求超时，单位为秒。
    timeout: int


# 保存政策候选重排所用的模型服务配置。
@dataclass(frozen=True)
class RerankerConfig:
    # 候选重排请求的完整 HTTP API 地址。
    url: str
    # 对召回候选排序使用的重排模型标识。
    model: str
    # 候选重排请求超时，单位为秒。
    timeout: int


# 保存政策检索使用的 Milvus 与发布目录连接配置。
@dataclass(frozen=True)
class PolicyConfig:
    # 保存并检索退款政策向量的 Milvus 服务地址。
    milvus_uri: str
    # 连接 Milvus 政策集合所需的访问凭据。
    milvus_token: str
    # 政策目录所在的 MySQL 数据库，隔离验收时与独立集合配套配置。
    catalog_database: str = DEMO_DATABASE
    # 政策索引集合，与上述目录配套管理。
    milvus_collection: str = PolicyLimits.MILVUS_COLLECTION_NAME


# 保存一个命名线程池的并发与等待容量。
@dataclass(frozen=True)
class ExecutorConfig:
    # 可同时工作的最大线程数。
    max_workers: int
    # 工作线程之外可受理的未完成任务数，零表示不留额外名额。
    queue_capacity: int


# 汇总各启动入口共用的完整应用配置。
@dataclass(frozen=True)
class AppConfig:
    # 订单、模拟退款和会话持久化使用的数据库配置。
    mysql: MySQLConfig
    # 只读业务工具的 MCP 服务连接、监听和认证配置。
    mcp: MCPConfig
    # 退款对话和调查使用的模型服务配置。
    qwen: QwenConfig
    # 政策检索、发布和查单长期偏好共用的 Milvus 配置。
    policy: PolicyConfig
    # 政策向量编码和查单长期偏好使用的模型。
    embedding: EmbeddingConfig
    # 政策候选重排使用的模型。
    reranker: RerankerConfig
    # 查单长期偏好的 Mem0 集合前缀。
    order_preference_collection_prefix: str
    # 应用命名线程池配置，包含查单长期偏好的 memory 池。
    executors: dict[str, ExecutorConfig]
    # 旧流程的政策事件目录，旧配置未提供时为 None。
    refund_policy_events_dir: str | None = None


# 读取一份完整的 JSON 配置并构造 AppConfig。读取失败时向启动入口报告配置文件及异常类型。
# path 指定本次读取的文件。省略时沿用 use_config() 选定的路径，初始默认为 config/local.json。
def load_config(path: str | Path | None = None) -> AppConfig:

    # region 选定本次启动使用的配置文件
    source = Path(path) if path is not None else _config_path
    # endregion

    # region 读取所选配置并构造应用配置
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
        # 所选 JSON 的 executors 顶层字段按池名提供各启动入口共用的线程池配置。
        pool_configs = data[_EXECUTORS_FIELD]
        return AppConfig(
            mysql=MySQLConfig(**data["mysql"]),
            mcp=MCPConfig(**data["mcp"]),
            qwen=QwenConfig(**data["qwen"]),
            policy=PolicyConfig(**data["policy"]),
            embedding=EmbeddingConfig(**data["embedding"]),
            reranker=RerankerConfig(**data["reranker"]),
            order_preference_collection_prefix=data[_ORDER_PREFERENCE_PREFIX_FIELD],
            executors={pool.value: ExecutorConfig(**pool_configs[pool.value]) for pool in ExecutorPool},
            refund_policy_events_dir=data.get("refund_policy_events_dir"),
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:

        # region 将读取和构造失败报告给启动入口并省略可能含凭据的原始异常
        raise ValueError(f"无法加载配置 {source}（{type(exc).__name__}）。") from None
        # endregion

    # endregion


# 设置后续加载配置时使用的路径，未指定时恢复默认路径。
def use_config(path: str | Path | None) -> None:

    # region 设置后续加载配置时使用的路径，未指定时恢复默认路径
    global _config_path
    _config_path = Path(path) if path is not None else DEFAULT_PATH
    # endregion
