"""从 JSON 加载演示服务配置。"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from urllib.parse import urlsplit

from pydantic import (AfterValidator, AnyHttpUrl, ConfigDict, NonNegativeInt, PositiveInt, StringConstraints,
                      TypeAdapter, ValidationError)

from config.demo import DEMO_DATABASE
from config.limits import ConnectionLimits, ExecutorPool, OrderPreferenceLimits, PolicyLimits
from model.base import StrictModel

DEFAULT_PATH = Path(__file__).with_name("local.json")
_config_path = DEFAULT_PATH
_ORDER_PREFERENCE_PREFIX_FIELD: Final = "order_preference_collection_prefix"
_EXECUTORS_FIELD: Final = "executors"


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
    host: str = "127.0.0.1"
    # 固定执行节点和 MCP Server 共用的独立凭据。为空时保持只读运行。
    write_token: str | None = None


# 校验 HTTP 地址并保留用户填写的完整请求路径。
def _validate_model_url(value: str) -> str:

    # region 校验模型服务地址并返回原始地址
    TypeAdapter(AnyHttpUrl).validate_python(value)
    return value
    # endregion


# 拒绝会使 HTTP 客户端从 Qwen 地址生成认证头的用户信息。
def _validate_qwen_url(value: str) -> str:

    # region 检查免鉴权地址并返回请求基址
    if urlsplit(value).username is not None:
        raise ValueError("Qwen 地址不能包含用户信息")
    return value
    # endregion


ModelURL = Annotated[str, StringConstraints(pattern=r"(?i)^https?://[^/\\\x00-\x20\x7f\s?#]+[^\\\x00-\x20\x7f\s]*$"),
                     AfterValidator(_validate_model_url)]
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
    # 保存并检索退款政策向量的 Milvus 服务地址。
    milvus_uri: str
    # 连接 Milvus 政策集合所需的访问凭据。
    milvus_token: str
    # 政策目录所在的 MySQL 数据库，隔离验收时与独立集合配套配置。
    catalog_database: str = PolicyLimits.CATALOG_DATABASE
    # 政策索引集合，与上述目录配套管理。
    milvus_collection: str = PolicyLimits.MILVUS_COLLECTION_NAME


# 保存一个命名线程池的并发与等待容量。
class ExecutorConfig(StrictModel):
    model_config = ConfigDict(frozen=True)

    # 可同时工作的最大线程数。
    max_workers: PositiveInt
    # 工作线程之外可受理的未完成任务数，零表示不留额外名额。
    queue_capacity: NonNegativeInt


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
    # Host 保存最终政策事件的目录。为空时暂停新写入，原结果仍可查询。
    refund_policy_events_dir: str | None = None
    # 用于政策编码和查单长期偏好的模型，启动对话或启用政策时必填。
    embedding: EmbeddingConfig | None = None
    # 政策候选重排使用的模型，启用政策时必填。
    reranker: RerankerConfig | None = None
    # 查单长期偏好的 Mem0 集合前缀，启动对话时必填。
    order_preference_collection_prefix: str | None = None
    # 按名称显式声明的线程池，维护命令可省略。
    executors: dict[str, ExecutorConfig] = field(default_factory=dict)


# 校验 MCP 凭据为足够长且可安全放入 HTTP 请求头的字符串。
def _valid_mcp_token(token: object) -> bool:

    # region 核对长度、ASCII 编码及可见字符
    return isinstance(token, str) and len(token) >= ConnectionLimits.MCP_TOKEN_MIN_CHARS and all(
        "!" <= character <= "~" for character in token
    )
    # endregion


# 校验 Milvus 连接地址的格式，保留 SDK 支持的本地文件和 Unix 套接字地址。
def _valid_milvus_uri(value: object) -> bool:

    # region 拒绝缺少地址或使用其他数据类型的配置
    if not isinstance(value, str):
        return False
    # endregion

    # region 校验 SDK 支持的地址形式
    if value.endswith(".db"):
        return True
    try:
        address = urlsplit(value)
        if address.scheme == "unix":

            # region Unix 套接字须显式指定路径
            return bool(address.path)
            # endregion

        return address.scheme in ("http", "https", "tcp") and bool(address.hostname) and address.port != 0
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
        section = "qwen"
        qwen = QwenConfig.model_validate(data[section])
        section = "embedding"
        embedding_config = EmbeddingConfig.model_validate(data[section]) if section in data else None
        section = "reranker"
        reranker = RerankerConfig.model_validate(data[section]) if section in data else None
        config = AppConfig(mysql=MySQLConfig(**data["mysql"]), mcp=MCPConfig(**data["mcp"]),
                           qwen=qwen,
                           policy=PolicyConfig(**data["policy"]) if "policy" in data else None,
                           embedding=embedding_config, reranker=reranker,
                           refund_policy_events_dir=data.get("refund_policy_events_dir"),
                           order_preference_collection_prefix=prefix, executors=executors)
        # endregion

        # region 校验 MySQL 和 MCP 连接字段及端口
        if (
            # 必填连接或凭据字段中有值不是非空字符串。
            not all(
                (
                    # 连接配置字段使用字符串。
                    isinstance(value, str)
                    # 必填字段已填写。
                    and value
                )
                for value in (
                    config.mysql.host, config.mysql.user, config.mysql.password, config.mcp.url,
                    config.mysql.database, config.mcp.read_token, config.mcp.host,
                )
            )
            # MySQL 端口未配置为整数。
            or type(config.mysql.port) is not int
            # MySQL 端口不在有效范围内。
            or not 1 <= config.mysql.port <= 65535
            # MCP 服务端口未配置为整数。
            or type(config.mcp.port) is not int
            # MCP 服务端口不在有效范围内。
            or not 1 <= config.mcp.port <= 65535
        ):
            raise ValueError
        # endregion

        # region 启用政策时校验连接字段和模型配置的完整性
        if (
            # 已提供可选的政策检索配置。
            config.policy is not None
            # 向量库配置不完整，或未提供政策所需的两个模型。
            and (
                # 政策目录或集合没有填写为有效文本。
                not all(
                    isinstance(value, str) and value.strip()
                    for value in (config.policy.catalog_database, config.policy.milvus_collection)
                )
                # 未提供用于政策编码的模型。
                or config.embedding is None
                # 未提供用于候选重排的模型。
                or config.reranker is None
            )
        ):
            raise ValueError
        # endregion

        # region 校验 MCP 凭据后返回配置
        if (
            # 只读凭据格式不适合 HTTP 认证。
            not _valid_mcp_token(config.mcp.read_token)
            # 已启用执行身份但凭据不合规或与只读凭据相同。
            or (
                # 配置启用了 MCP 受控执行。
                config.mcp.write_token is not None
                # 两个身份未形成独立的有效凭据。
                and (not _valid_mcp_token(config.mcp.write_token) or config.mcp.write_token == config.mcp.read_token)
            )
            # 配置提供了无效的政策事件目录。
            or (
                # Host 配置了关键事件的保存目录。
                config.refund_policy_events_dir is not None
                # 目录值不是可用的非空路径文本。
                and (not isinstance(config.refund_policy_events_dir, str) or not config.refund_policy_events_dir.strip())
            )
        ):
            raise ValueError
        return config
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
    _config_path = Path(path) if path else DEFAULT_PATH
    # endregion
