"""按配置创建 Mem0 客户端并管理全部连接的生命周期。"""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
import json
from os import environ
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final

import httpx2
from openai import omit

from config import EmbeddingConfig, PolicyConfig, QwenConfig
from config.limits import MilvusSettings, ModelHTTP, OrderPreferenceLimits
from model.refund.order_preference import Mem0ExtractionResponse
from utils.qwen_client import require_unauthenticated_qwen_url

_MEM0_TELEMETRY_VARIABLE: Final = "MEM0_TELEMETRY"
_MEM0_TELEMETRY_DISABLED: Final = "false"

# Mem0 在首次导入时读取 MEM0_TELEMETRY。应用进程始终关闭 SDK 使用情况上报。
environ[_MEM0_TELEMETRY_VARIABLE] = _MEM0_TELEMETRY_DISABLED

if TYPE_CHECKING:
    from mem0 import Memory


_UNUSED_API_KEY: Final = "unused-local-probe"


# 打开 collection 对应的 Mem0 客户端，dimensions 是集合的向量维度，history_path 是 SQLite 历史文件。
# 调用方在上下文内使用客户端，退出时由本函数关闭连接。response_callback 由 SDK 在收到模型响应后调用，
# 缺省时不调用回调。extraction_prompt 缺省时沿用 SDK 的提取提示。strong_reads 为真时对主集合启用强一致读取。
@contextmanager
def open_mem0_client(
    *, vector: PolicyConfig, embedding: EmbeddingConfig, qwen: QwenConfig, dimensions: int,
    collection: str, history_path: Path, response_callback: Callable | None = None,
    extraction_prompt: str | None = None, strong_reads: bool = False,
) -> Iterator["Memory"]:

    # region 加载 Mem0 SDK 并核对 Qwen 免鉴权约束
    from mem0 import Memory
    from mem0.configs.base import MemoryConfig
    from mem0.memory.main import ADDITIVE_EXTRACTION_PROMPT
    from mem0.memory.utils import extract_json, remove_code_blocks
    from mem0.utils.factory import VectorStoreFactory

    from utils.mem0_milvus import TimedMem0Milvus

    # qwen.base_url 中的用户信息会让 HTTP 客户端生成认证头，打开连接前拒绝这种地址。
    require_unauthenticated_qwen_url(qwen.base_url)
    # endregion

    # region 定义 Mem0 客户端的资源回收和实体集合初始化
    entity_lock = Lock()

    # 为 Mem0 补充连接释放，并串行访问按需初始化的 Milvus 实体集合。
    class ManagedMemory(Memory):
        # 使用 configuration 初始化 SDK。resources 持有 SQLite 和各后端客户端的关闭回调。
        def __init__(self, configuration: MemoryConfig, resources: ExitStack) -> None:

            # region 登记 SQLite 历史和 Mem0 已创建的后端连接
            resources.callback(self.close)
            try:
                super().__init__(configuration)
            finally:
                # Mem0 依次初始化 embedding_model、vector_store、llm。中途失败时，后续属性尚未赋值。
                for name in ("vector_store", "llm", "embedding_model"):
                    component = getattr(self, name, None)
                    if component is not None:

                        # region 将已取得的后端客户端登记到 ExitStack
                        resources.callback(component.client.close)
                        # endregion

            # endregion

        # 由 Mem0 按主集合定位实体集合，串行访问以避免并发时重复初始化。
        @property
        def entity_store(self):

            # region 串行取得当前 Memory 实例持有的实体集合
            with entity_lock:
                return super().entity_store
            # endregion

    # endregion

    # region 构造 Mem0 SDK 配置并注册项目的 Milvus 适配器
    # 订单助手传入从 config/local.json 或 use_config() 所选文件读取的 policy、embedding 和 qwen。
    # policy.milvus_uri 和 policy.milvus_token 用于连接 Milvus，collection 由调用方指定。
    configuration = MemoryConfig(
        vector_store={"provider": "milvus", "config": {
            "url": vector.milvus_uri, "token": vector.milvus_token, "collection_name": collection,
            "embedding_model_dims": dimensions, "metric_type": OrderPreferenceLimits.MILVUS_METRIC,
        }},
        embedder={"provider": "openai", "config": {
            "model": embedding.model, "openai_base_url": embedding.url,
            "api_key": _UNUSED_API_KEY,
        }},
        llm={"provider": "openai", "config": {
            # Mem0 2.2.1 可选择 OpenAI 或 OpenRouter 构造路径，两者均指向配置的 qwen.base_url。
            "model": qwen.model, "openai_base_url": qwen.base_url, "openrouter_base_url": qwen.base_url,
            "api_key": _UNUSED_API_KEY,
            "temperature": 0, "max_tokens": qwen.max_completion_tokens, "response_callback": response_callback,
        }},
        history_db_path=str(history_path),
    )
    # MemoryConfig 使用 milvus 构造 MilvusDBConfig，随后通过工厂标识选用带超时的项目适配器。
    provider = OrderPreferenceLimits.TIMED_MILVUS_PROVIDER
    VectorStoreFactory.provider_to_class[provider] = f"{TimedMem0Milvus.__module__}.{TimedMem0Milvus.__name__}"
    configuration.vector_store.provider = provider
    # endregion

    # region 打开 Mem0，绑定模型传输及读一致性，并管理连接生命周期
    with ExitStack() as resources:

        # region 打开记忆客户端并登记已取得的连接
        memory = ManagedMemory(configuration, resources)
        # endregion

        # region 按 qwen.base_url 和 qwen.timeout 发送免鉴权请求并校验原生提取响应
        omitted = dict.fromkeys(ModelHTTP.OMITTED_OPENAI_HEADERS, omit)
        model_http = resources.enter_context(httpx2.Client(trust_env=False))
        memory.llm.client = memory.llm.client.with_options(
            http_client=model_http, api_key=_UNUSED_API_KEY,
        )
        chat = memory.llm.client.chat.completions
        completion = partial(chat.create, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                             extra_headers=omitted, timeout=qwen.timeout)

        # 转发 Mem0 的模型请求。原生提取可使用调用方提供的系统提示，模型响应先按提取契约校验。
        def complete(*, messages, **kwargs):

            # region 识别原生提取并应用调用方指定的系统提示
            native_extraction = messages[0]["content"] == ADDITIVE_EXTRACTION_PROMPT
            # 以下条件全部满足时，替换 Mem0 发给模型的首条系统消息内容。
            # 1. messages[0]["content"] 等于 Mem0 的 ADDITIVE_EXTRACTION_PROMPT。
            # 2. 调用方传入了 extraction_prompt。
            if native_extraction and extraction_prompt is not None:

                # region 保留角色及其他消息，只替换 SDK 提取规则的内容
                messages = [{**messages[0], "content": extraction_prompt}, *messages[1:]]
                # endregion

            # endregion

            # region 转发模型请求并在 Mem0 解析前校验原生提取响应
            response = completion(messages=messages, **kwargs)
            if native_extraction:

                # region 按 Mem0 支持的文本格式解析提取响应并验证 memory 数组
                # choices[0].message.content 来自 OpenAI Chat Completions 响应，由 Mem0ExtractionResponse 校验。
                content = remove_code_blocks(response.choices[0].message.content)
                try:
                    payload = json.loads(content, strict=False)
                except json.JSONDecodeError:

                    # region 清理后的文本无法直接解析时，按 Mem0 的规则提取 JSON 对象
                    payload = json.loads(extract_json(content), strict=False)
                    # endregion

                Mem0ExtractionResponse.model_validate(payload)
                # endregion

            return response
            # endregion

        chat.create = complete
        # endregion

        # region 使用 embedding.url 的完整地址和 embedding.timeout 发送编码请求
        embedding_url = httpx2.URL(embedding.url)

        # 用完整配置地址替换 OpenAI SDK 拼接的默认编码路径。
        def use_embedding_url(request: httpx2.Request) -> None:

            # region 保留 SDK 的 JSON 请求体并选定唯一编码端点
            request.url = embedding_url
            # endregion

        embedding_http = resources.enter_context(httpx2.Client(
            trust_env=False, event_hooks={"request": [use_embedding_url]},
        ))
        memory.embedding_model.client = memory.embedding_model.client.with_options(
            http_client=embedding_http, api_key=_UNUSED_API_KEY,
        )
        embeddings = memory.embedding_model.client.embeddings
        embeddings.create = partial(embeddings.create, extra_headers=omitted, timeout=embedding.timeout)
        # endregion

        # region 按调用方要求绑定 Milvus 主集合的强一致读取
        if strong_reads:

            # region 为主集合的回读和语义召回启用强一致读取
            milvus = memory.vector_store.client
            for method in ("get", "query", "search"):
                setattr(milvus, method, partial(getattr(milvus, method),
                                               consistency_level=MilvusSettings.STRONG_CONSISTENCY))
            # endregion

        # endregion

        # region 交付客户端并在退出时释放按需打开的实体集合连接
        try:
            yield memory
        finally:

            # region 只释放运行中实际打开的实体 Milvus 客户端
            # 读取 _entity_store 可判断是否已有连接，访问 entity_store 则会触发初始化。
            if memory._entity_store is not None:
                memory._entity_store.client.close()
            # endregion

        # endregion

    # endregion
