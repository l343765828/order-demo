"""从 JSON 加载演示服务配置。"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from urllib.parse import urlsplit

from pydantic import (AfterValidator, AnyHttpUrl, ConfigDict, Field, NonNegativeInt, PositiveInt, StringConstraints,
                      TypeAdapter, ValidationError)

from config.demo import DEMO_DATABASE
from config.limits import ConnectionLimits, ExecutorPool, MilvusSettings, OrderPreferenceLimits, PolicyLimits
from model.base import StrictModel

DEFAULT_PATH: Final = Path(__file__).with_name("local.json")
_config_path = DEFAULT_PATH
_ORDER_PREFERENCE_PREFIX_FIELD: Final = "order_preference_collection_prefix"
_EXECUTORS_FIELD: Final = "executors"
_DEFAULT_MCP_LISTEN_HOST: Final = "127.0.0.1"

# 校验 HTTP 地址并保留配置中的完整请求路径。
def _validate_http_url(value: str) -> str:

    # region 校验 HTTP 地址并返回原始地址
    TypeAdapter(AnyHttpUrl).validate_python(value)
    return value
    # endregion


ModelURL = Annotated[str, StringConstraints(strict=True, pattern=r"(?i)^https?://[^/\\\x00-\x20\x7f\s?#]+[^\\\x00-\x20\x7f\s]*$"),
                     AfterValidator(_validate_http_url)]
_RequiredText = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]
_HostName = Annotated[str, StringConstraints(strict=True, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
_MySQLDatabase = Annotated[_RequiredText, Field(max_length=ConnectionLimits.MYSQL_DATABASE_NAME_MAX_CHARS,
                                               pattern=r"^[^\x00]*[^ \x00]$")]
_MilvusCollection = Annotated[str, StringConstraints(strict=True, max_length=MilvusSettings.COLLECTION_NAME_MAX_CHARS,
                                                     pattern=MilvusSettings.COLLECTION_NAME_PATTERN)]
_TCPPort = Annotated[int, Field(strict=True, ge=1, le=ConnectionLimits.TCP_MAX_PORT)]
_MCPToken = Annotated[str, StringConstraints(strict=True, min_length=ConnectionLimits.MCP_TOKEN_MIN_CHARS,
                                             pattern=r"^[!-~]+$")]


# 保存 MySQL 主机、端口和连接账号配置。
@dataclass(frozen=True)
class MySQLConfig:
    __pydantic_config__ = ConfigDict(extra="forbid")

    # 保存订单、退款模拟记录和会话数据的 MySQL 主机地址。
    host: _HostName
    # 应用连接 MySQL 使用的 TCP 端口。
    port: _TCPPort
    # 应用连接 MySQL 使用的数据库账号。
    user: _RequiredText
    # 数据库账号的连接密码，从本地配置读取。
    password: Annotated[str, StringConstraints(strict=True, min_length=1)]
    # 订单、会话和检查点所在库，隔离验收可指向专用库。
    database: _MySQLDatabase = DEMO_DATABASE


# 保存 MCP 服务地址、监听端口和只读访问凭据。
@dataclass(frozen=True)
class MCPConfig:
    __pydantic_config__ = ConfigDict(extra="forbid")

    # Host 调用独立 MCP 查单和政策检索服务的地址。
    url: ModelURL
    # MCP 服务启动时监听的 TCP 端口。
    port: _TCPPort
    # MCP 服务用于验证只读调用的 Bearer 凭据。
    read_token: _MCPToken
    # MCP 服务的监听地址，默认只接受本机连接。
    host: _HostName = _DEFAULT_MCP_LISTEN_HOST
    # 固定执行节点和 MCP Server 共用的独立凭据。为空时保持只读运行。
    write_token: _MCPToken | None = None


# 拒绝会使 HTTP 客户端从 Qwen 地址生成认证头的用户信息。
def _validate_qwen_url(value: str) -> str:

    # region 检查免鉴权地址并返回请求基址
    if urlsplit(value).username is not None:
        raise ValueError("Qwen 地址不能包含用户信息")
    return value
    # endregion


ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


# 保存免鉴权 Qwen 服务的地址和模型参数。
class QwenConfig(StrictModel):
    model_config = ConfigDict(frozen=True)

    # Host 和调查子 Agent 调用 Qwen 的 API 基址。
    base_url: Annotated[ModelURL, AfterValidator(_validate_qwen_url)]
    # 意图识别、计划生成和调查使用的模型标识。
    model: ModelName
    # 单次模型请求允许生成的最大 token 数。
    max_completion_tokens: PositiveInt
    # 模型 HTTP 调用的超时设置，单位为秒。
    timeout: PositiveInt


# 保存政策向量编码所用的模型服务配置。
class EmbeddingConfig(StrictModel):
    model_config = ConfigDict(frozen=True)

    # 向量编码请求的完整 HTTP API 地址。
    url: ModelURL
    # 政策条目和查询文本使用的向量模型标识。
    model: ModelName
    # 向量编码请求超时，单位为秒。
    timeout: PositiveInt


# 保存政策候选重排所用的模型服务配置。
class RerankerConfig(StrictModel):
    model_config = ConfigDict(frozen=True)

    # 候选重排请求的完整 HTTP API 地址。
    url: ModelURL
    # 对召回候选排序使用的重排模型标识。
    model: ModelName
    # 候选重排请求超时，单位为秒。
    timeout: PositiveInt


# 保存政策检索使用的 Milvus 与发布目录连接配置。
@dataclass(frozen=True)
class PolicyConfig:
    __pydantic_config__ = ConfigDict(extra="forbid")

    # 保存并检索退款政策向量的 Milvus 服务地址。
    milvus_uri: str
    # 连接 Milvus 政策集合所需的访问凭据。
    milvus_token: str
    # 政策目录所在的 MySQL 数据库，隔离验收时与独立集合配套配置。
    catalog_database: _MySQLDatabase = DEMO_DATABASE
    # 政策索引集合，与上述目录配套管理。
    milvus_collection: _MilvusCollection = PolicyLimits.MILVUS_COLLECTION_NAME


# 保存一个命名线程池的并发与等待容量。
class ExecutorConfig(StrictModel):
    model_config = ConfigDict(frozen=True)

    # 可同时工作的最大线程数。
    max_workers: PositiveInt
    # 工作线程之外可受理的未完成任务数，零表示不留额外名额。
    queue_capacity: NonNegativeInt


_MYSQL_CONFIG = TypeAdapter(MySQLConfig)
_MCP_CONFIG = TypeAdapter(MCPConfig)
_POLICY_CONFIG = TypeAdapter(PolicyConfig)
_EXECUTOR_CONFIGS = TypeAdapter(dict[str, ExecutorConfig])


# 汇总演示应用使用的 MySQL、MCP、Qwen 和政策检索配置。
@dataclass(frozen=True)
class AppConfig:
    # 订单、模拟退款和会话持久化使用的数据库配置。
    mysql: MySQLConfig
    # 只读业务工具的 MCP 服务连接、监听和认证配置。
    mcp: MCPConfig
    # 退款对话和调查使用的模型服务配置。
    qwen: QwenConfig
    # 政策检索和发布所需的后端配置，未提供时为 None。
    policy: PolicyConfig | None = None
    # 旧流程的政策事件目录，只保留读取已有运行配置的兼容字段。
    refund_policy_events_dir: str | None = None
    # 用于政策编码和查单长期偏好的模型，启动对话或启用政策时必填。
    embedding: EmbeddingConfig | None = None
    # 政策候选重排使用的模型，启用政策时必填。
    reranker: RerankerConfig | None = None
    # 查单长期偏好的 Mem0 集合前缀，启动对话时必填。
    order_preference_collection_prefix: str | None = None
    # 按名称显式声明的线程池，维护命令可省略。
    executors: dict[str, ExecutorConfig] = field(default_factory=dict)


# 校验 Milvus 连接地址的格式，保留 SDK 支持的本地文件和 Unix 套接字地址。
def _valid_milvus_uri(value: object) -> bool:

    # region 拒绝缺少地址或使用其他数据类型的配置
    if not isinstance(value, str):
        return False
    # endregion

    # region 保留 SDK 支持的本地数据库文件
    if value.endswith(".db"):
        return True
    # endregion

    # region 校验套接字或网络地址，拒绝解析器会移除的空白及控制字符
    try:
        address = urlsplit(value)
        if value.startswith("unix:"):

            # region Unix 套接字须显式指定路径
            return bool(address.path)
            # endregion

        return (
            re.search(r"[\s\\\x00-\x1f\x7f]", value) is None
            and address.scheme in ("http", "https", "tcp")
            and bool(address.hostname)
            and address.port != 0
        )
    except ValueError:

        # region 无法解析主机或端口时拒绝配置
        return False
        # endregion

    # endregion


# 读取并校验 JSON 配置。对话入口要求显式提供查单长期偏好的存储和编码配置。
def load_config(path: str | Path | None = None, *, require_order_preferences: bool = False) -> AppConfig:

    # region 加载并校验应用配置，失败时报告文件路径
    source = Path(path) if path is not None else _config_path
    invalid_fields: list[str] = []
    try:

        # region 读取 JSON 并核对 Milvus 连接配置
        data = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(data, dict):

            # region JSON 根节点无配置字段时报错
            raise ValueError
            # endregion

        # 启动消费者对话或声明了政策后端时，Milvus 地址和凭据是必填配置。
        if (
            # 当前命令需要处理消费者对话。
            require_order_preferences
            # 此配置已声明政策检索所用的 Milvus 连接。
            or "policy" in data
        ):

            # region 核对 Milvus 地址和凭据并收集错误字段
            policy = data.get("policy")
            if isinstance(policy, dict):
                if not _valid_milvus_uri(policy.get("milvus_uri")):
                    invalid_fields.append("policy.milvus_uri")
                token = policy.get("milvus_token")
                # 缺少非空文本凭据时，报告 Milvus 凭据字段。
                if (
                    # Milvus 凭据缺失或不是文本。
                    not isinstance(token, str)
                    # 该部署未填写非空的 Milvus 凭据。
                    or not token.strip()
                ):
                    invalid_fields.append("policy.milvus_token")
            else:

                # region Milvus 配置块缺失或不是对象时标记整块配置
                invalid_fields.append("policy（Milvus）")
                # endregion

            # endregion

        # endregion

        # region 核对对话启动所需的 Embedding 配置和集合前缀
        if require_order_preferences:

            # region 收集对话依赖的 Embedding 缺项
            embedding = data.get("embedding")
            if isinstance(embedding, dict):
                invalid_fields.extend(f"embedding.{field}" for field in EmbeddingConfig.model_fields
                                      if embedding.get(field) is None)
            else:

                # region 编码配置块缺失或不是对象时标记整块配置
                invalid_fields.append("embedding")
                # endregion

            # endregion

        prefix = data.get(_ORDER_PREFERENCE_PREFIX_FIELD)
        # 对话入口所需或部署显式提供的集合前缀必须符合命名约定。
        if (
            (
                # 对话模式必须显式选择集合。
                require_order_preferences
                # 维护配置中已填写集合前缀。
                or _ORDER_PREFERENCE_PREFIX_FIELD in data
            )
            # 前缀未填写、类型无效或不符合约定的命名规则。
            and (
                # 配置未提供文本形式的集合前缀。
                not isinstance(prefix, str)
                # 前缀含有非法字符或长度超出限制。
                or re.fullmatch(OrderPreferenceLimits.COLLECTION_PREFIX_PATTERN, prefix) is None
            )
        ):
            invalid_fields.append(_ORDER_PREFERENCE_PREFIX_FIELD)
        if invalid_fields:

            # region 有缺失或无效字段时报告字段名并停止加载
            raise ValueError
            # endregion

        # endregion

        # region 校验命名池及对话所需的记忆池
        section = _EXECUTORS_FIELD
        executors = _EXECUTOR_CONFIGS.validate_python(data.get(section, {}), strict=True)
        # 消费者对话缺少用于登记已受理偏好的记忆池配置。
        if (
            # 当前入口需要处理消费者对话。
            require_order_preferences
            # 运行配置未声明所需的记忆池。
            and ExecutorPool.MEMORY.value not in executors
        ):

            # region 对话缺少记忆池时报告配置路径
            invalid_fields.append(f"{section}.{ExecutorPool.MEMORY.value}")
            raise ValueError
            # endregion

        # endregion

        # region 构造配置对象并校验外部模型参数
        section = "mysql"
        mysql = _MYSQL_CONFIG.validate_python(data.get(section))
        section = "mcp"
        mcp = _MCP_CONFIG.validate_python(data.get(section))
        section = "qwen"
        qwen = QwenConfig.model_validate(data.get(section))
        section = "embedding"
        embedding_config = EmbeddingConfig.model_validate(data[section]) if section in data else None
        section = "reranker"
        reranker = RerankerConfig.model_validate(data[section]) if section in data else None
        section = "policy"
        policy_config = _POLICY_CONFIG.validate_python(data[section]) if section in data else None
        # endregion

        # region 配置了政策后端时要求显式填写两种模型
        if policy_config is not None:
            if embedding_config is None:
                invalid_fields.append("embedding")
            if reranker is None:
                invalid_fields.append("reranker")
        # endregion

        # region 核对执行凭据与历史配置字段
        if mcp.write_token == mcp.read_token:
            invalid_fields.append("mcp.write_token")
        events_dir = data.get("refund_policy_events_dir")
        if events_dir is not None:
            section = "refund_policy_events_dir"
            events_dir = TypeAdapter(_RequiredText).validate_python(events_dir)
        # endregion

        # region 报告缺失或无效字段，完整配置可用于当前入口组装
        if invalid_fields:
            raise ValueError
        return AppConfig(mysql=mysql, mcp=mcp, qwen=qwen, policy=policy_config, embedding=embedding_config,
                         reranker=reranker, refund_policy_events_dir=events_dir,
                         order_preference_collection_prefix=prefix, executors=executors)
        # endregion

    except ValidationError as exc:

        # region 只报告校验失败的字段路径，避免回显配置内容
        fields = (".".join(map(str, (section, *error["loc"]))) for error in exc.errors(include_input=False))
        raise ValueError(f"无法加载配置 {source}，以下字段缺失或无效：{', '.join(fields)}。") from None
        # endregion

    except (OSError, ValueError, TypeError, KeyError):

        # region 配置无法读取、解析或校验时抛出统一错误
        if invalid_fields:
            raise ValueError(f"无法加载配置 {source}，以下字段缺失或无效：{', '.join(invalid_fields)}。") from None
        raise ValueError(f"无法加载配置 {source}，请检查 JSON 字段和取值。") from None
        # endregion

    # endregion


# 设置后续加载配置时使用的路径，未指定时恢复默认路径。
def use_config(path: str | Path | None) -> None:

    # region 设置后续加载配置时使用的路径，未指定时恢复默认路径
    global _config_path
    _config_path = Path(path) if path is not None else DEFAULT_PATH
    # endregion
