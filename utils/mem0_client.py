"""按配置创建 Mem0 客户端并管理全部连接的生命周期。"""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
import json
from logging import getLogger
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final

import httpx2
from openai import omit

from config import EmbeddingConfig, PolicyConfig, QwenConfig
from config.limits import MilvusSettings, ModelHTTP, OrderPreferenceLimits
from model.refund.order_preference import Mem0ExtractionResponse

if TYPE_CHECKING:
    from mem0 import Memory


_sdk_diagnostics_lock = Lock()
_sdk_diagnostics = ExitStack()
_sdk_users = 0
_UNUSED_API_KEY: Final = "unused-local-probe"


# 在本进程仍有记忆客户端时停用遥测及可能回显偏好原文的 SDK 诊断。
@contextmanager
def _private_sdk_diagnostics() -> Iterator[None]:

    # region 首次接入时暂停 SDK 遥测和原始故障日志
    from mem0.memory import main as mem0_runtime, telemetry

    global _sdk_users
    with _sdk_diagnostics_lock:
        if _sdk_users == 0:

            # region 保存 SDK 诊断设置并改由应用记录结构化事件
            for module in (telemetry, mem0_runtime):
                _sdk_diagnostics.callback(setattr, module, "MEM0_TELEMETRY", module.MEM0_TELEMETRY)
                module.MEM0_TELEMETRY = False
            for logger in (mem0_runtime.logger, getLogger("pymilvus.decorators")):
                _sdk_diagnostics.callback(setattr, logger, "disabled", logger.disabled)
                logger.disabled = True
            # endregion

        _sdk_users += 1
    # endregion

    # region 持有诊断设置，最后一个客户端退出时恢复
    try:
        yield
    finally:
        with _sdk_diagnostics_lock:
            _sdk_users -= 1
            if _sdk_users == 0:

                # region 没有运行中的记忆客户端时恢复原设置
                _sdk_diagnostics.close()
                # endregion

    # endregion


# 创建指定集合的客户端，使用配置的 Embedding 和真实模型，不读取应用环境变量。
@contextmanager
def open_mem0_client(*, vector: PolicyConfig, embedding: EmbeddingConfig, qwen: QwenConfig, dimensions: int,
                     collection: str, history_path: Path, response_callback: Callable | None = None,
                     extraction_prompt: str | None = None, strong_reads: bool = False) -> Iterator["Memory"]:

    # region 按配置创建 SDK 所需的向量、编码、模型和历史连接
    from mem0 import Memory
    from mem0.configs.base import MemoryConfig
    from mem0.memory.main import ADDITIVE_EXTRACTION_PROMPT
    from mem0.memory.utils import extract_json, remove_code_blocks
    from mem0.utils.factory import VectorStoreFactory

    from utils.mem0_milvus import TimedMem0Milvus

    entity_lock = Lock()

    # 在前台召回和后台发布同时触达实体集合时，只允许一次惰性初始化。
    class ManagedMemory(Memory):
        # 初始化 SDK 并将已经取得的客户端交给外层，构造失败时同样回收。
        def __init__(self, configuration: MemoryConfig, resources: ExitStack) -> None:

            # region 管理 SQLite 历史和 SDK 各阶段成功取得的客户端
            resources.callback(self.close)
            try:
                super().__init__(configuration)
            finally:
                for name in ("vector_store", "llm", "embedding_model"):
                    component = getattr(self, name, None)
                    if component is not None:

                        # region 只登记已成功构造的存储或模型组件
                        resources.callback(component.client.close)
                        # endregion

            # endregion

        # 保留 SDK 对实体集合的发现、命名和创建逻辑。
        @property
        def entity_store(self):

            # region 串行取得当前 Memory 实例持有的实体集合
            with entity_lock:
                return super().entity_store
            # endregion

    config = {
        "vector_store": {"provider": "milvus", "config": {
            "url": vector.milvus_uri, "token": vector.milvus_token, "collection_name": collection,
            "embedding_model_dims": dimensions, "metric_type": OrderPreferenceLimits.MILVUS_METRIC,
        }},
        "embedder": {"provider": "openai", "config": {
            "model": embedding.model, "openai_base_url": embedding.url,
            "api_key": _UNUSED_API_KEY,
        }},
        "llm": {"provider": "openai", "config": {
            # Mem0 2.2.1 可能选择 OpenRouter 构造路径，两条路径均使用配置中的内网地址。
            "model": qwen.model, "openai_base_url": qwen.base_url, "openrouter_base_url": qwen.base_url,
            "api_key": _UNUSED_API_KEY,
            "temperature": 0, "max_tokens": qwen.max_completion_tokens, "response_callback": response_callback,
        }},
        "history_db_path": str(history_path),
    }
    configuration = MemoryConfig(**config)
    provider = OrderPreferenceLimits.TIMED_MILVUS_PROVIDER
    VectorStoreFactory.provider_to_class.setdefault(provider, f"{TimedMem0Milvus.__module__}.{TimedMem0Milvus.__name__}")
    configuration.vector_store.provider = provider
    # endregion

    # region 打开 SDK 并在任务结束后释放本进程持有的客户端
    with _private_sdk_diagnostics(), ExitStack() as resources:

        # region 打开记忆客户端并登记已取得的连接
        memory = ManagedMemory(configuration, resources)
        # endregion

        # region 将模型请求限定到配置的内网连接，并剔除 SDK 的环境凭据和租户请求头
        omitted = dict.fromkeys(ModelHTTP.OMITTED_OPENAI_HEADERS, omit)
        model_http = resources.enter_context(httpx2.Client(trust_env=False))
        memory.llm.client = memory.llm.client.with_options(
            http_client=model_http, api_key=_UNUSED_API_KEY,
        )
        chat = memory.llm.client.chat.completions
        completion = partial(chat.create, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                             extra_headers=omitted, timeout=qwen.timeout)

        # 在 SDK 原生提取请求中替换预设系统提示，保留 SDK 组装的问答和当前候选上下文。
        def complete(*, messages, **kwargs):

            # region 识别原生提取并应用调用方指定的系统提示
            native_extraction = messages[0]["content"] == ADDITIVE_EXTRACTION_PROMPT
            # 本次请求使用 SDK 原生提取，且调用方提供了系统提示替换文本。
            if (
                native_extraction
                and extraction_prompt is not None
            ):

                # region 保留角色及其他消息，只替换 SDK 提取规则的内容
                messages = [{**messages[0], "content": extraction_prompt}, *messages[1:]]
                # endregion

            # endregion

            # region 在 SDK 将无效提取解释成空候选前验证响应
            response = completion(messages=messages, **kwargs)
            if native_extraction:

                # region 沿用 SDK 接受的 JSON 包装，要求响应提供有效的候选数组
                content = remove_code_blocks(response.choices[0].message.content)
                try:
                    payload = json.loads(content, strict=False)
                except json.JSONDecodeError:
                    payload = json.loads(extract_json(content), strict=False)
                Mem0ExtractionResponse.model_validate(payload)
                # endregion

            return response
            # endregion

        chat.create = complete
        # endregion

        # region 向量编码始终使用配置中的完整地址和超时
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

        # region 在请求前绑定约定的强一致读取，并释放实际打开的实体集合
        if strong_reads:

            # region 为主集合的回读和语义召回启用强一致读取
            milvus = memory.vector_store.client
            for method in ("get", "query", "search"):
                setattr(milvus, method, partial(getattr(milvus, method),
                                               consistency_level=MilvusSettings.STRONG_CONSISTENCY))
            # endregion

        try:
            yield memory
        finally:

            # region 只释放运行中实际打开的实体 Milvus 客户端
            if memory._entity_store is not None:
                memory._entity_store.client.close()
            # endregion

        # endregion

    # endregion
