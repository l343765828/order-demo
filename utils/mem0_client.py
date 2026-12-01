"""按配置创建 Mem0 客户端并管理全部连接的生命周期。"""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from openai import omit

from config import EmbeddingConfig, PolicyConfig, QwenConfig
from config.limits import OrderPreferenceLimits

if TYPE_CHECKING:
    from mem0 import Memory


# 创建指定集合的客户端，使用配置的 Embedding 和真实模型，不读取应用环境变量。
@contextmanager
def open_mem0_client(*, vector: PolicyConfig, embedding: EmbeddingConfig, qwen: QwenConfig, dimensions: int,
                     collection: str, history_path: Path, response_callback: Callable | None = None,
                     extraction_prompt: str | None = None, strong_reads: bool = False) -> Iterator["Memory"]:

    # region 按配置创建 SDK 所需的向量、编码、模型和历史连接
    from mem0 import Memory
    from mem0.memory import telemetry
    from mem0.memory.main import ADDITIVE_EXTRACTION_PROMPT

    config = {
        "vector_store": {"provider": "milvus", "config": {
            "url": vector.milvus_uri, "token": vector.milvus_token, "collection_name": collection,
            "embedding_model_dims": dimensions, "metric_type": "COSINE",
        }},
        "embedder": {"provider": "openai", "config": {
            "model": embedding.model, "openai_base_url": embedding.url.rsplit("/embeddings", 1)[0],
            "api_key": "unused-local-probe",
        }},
        "llm": {"provider": "openai", "config": {
            "model": qwen.model, "openai_base_url": qwen.base_url, "api_key": "unused-local-probe",
            "temperature": 0, "max_tokens": qwen.max_completion_tokens, "response_callback": response_callback,
        }},
        "history_db_path": str(history_path),
    }
    with ExitStack() as resources:
        resources.callback(setattr, telemetry, "MEM0_TELEMETRY", telemetry.MEM0_TELEMETRY)
        telemetry.MEM0_TELEMETRY = False
        memory = resources.enter_context(Memory.from_config(config))
        for client in (memory.vector_store.client, memory.llm.client, memory.embedding_model.client):
            resources.callback(client.close)
        # endregion

        # region 为项目内免鉴权端点固定请求参数，并在退出时释放已取得的资源
        chat = memory.llm.client.chat.completions
        completion = partial(chat.create, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                             extra_headers={"Authorization": omit}, timeout=qwen.timeout)

        # 在 SDK 原生提取请求中替换预设系统提示，保留 SDK 组装的问答和当前候选上下文。
        def complete(*, messages, **kwargs):

            # region 只替换原生加法提取的系统消息
            if (
                # 调用者提供了适配模型上下文预算的提取规则。
                extraction_prompt is not None
                # SDK 提供了具备系统提示的消息数组。
                and messages
                # 当前请求是 SDK 的原生加法提取。
                and messages[0].get("content") == ADDITIVE_EXTRACTION_PROMPT
            ):

                # region 保留角色及其他消息，只替换 SDK 提取规则的内容
                messages = [{**messages[0], "content": extraction_prompt}, *messages[1:]]
                # endregion

            return completion(messages=messages, **kwargs)
            # endregion

        chat.create = complete
        embeddings = memory.embedding_model.client.embeddings
        embeddings.create = partial(embeddings.create, timeout=embedding.timeout)
        if strong_reads:

            # region 在实际读回、列表和召回请求上显式启用强一致读取
            milvus = memory.vector_store.client
            for method in ("get", "query", "search"):
                setattr(milvus, method, partial(getattr(milvus, method),
                                               consistency_level=OrderPreferenceLimits.STRONG_CONSISTENCY))
            # endregion

        try:
            yield memory
        finally:

            # region 只释放运行中实际打开的实体 Milvus 客户端
            if memory._entity_store is not None:
                memory._entity_store.client.close()
            # endregion

        # endregion
