"""适配免鉴权 Qwen 服务的 LangChain 请求。"""
from typing import Any
from urllib.parse import urlsplit

import httpx
from langchain_openai import ChatOpenAI
from openai import omit

from config import QwenConfig
from config.limits import ModelHTTP


# 创建由调用方使用上下文关闭的 Qwen HTTP 传输，不读取代理环境变量。
def open_qwen_http_client() -> httpx.Client:

    # region 为会话和后台核对共用一个 HTTP 客户端
    return httpx.Client(trust_env=False)
    # endregion


# 创建只读调查模型使用的 HTTP 传输，由调用方负责关闭。
def open_qwen_async_http_client() -> httpx.AsyncClient:

    # region 用独立异步传输访问配置指定的模型地址
    return httpx.AsyncClient(trust_env=False)
    # endregion


# 适配 Qwen 服务所需的 LangChain 请求消息格式。
class QwenChatOpenAI(ChatOpenAI):
    # 省略认证头，移除助手名称并拒绝 Qwen 不支持的工具选择方式。
    def _get_request_payload(self, *args: Any, **kwargs: Any) -> dict:

        # region 构造不带认证头的请求并适配 Qwen 原生消息格式
        payload = super()._get_request_payload(*args, **kwargs)
        omitted = {name.lower() for name in ModelHTTP.OMITTED_OPENAI_HEADERS}
        headers = {
            name: value
            for name, value in (payload.get("extra_headers") or {}).items()
            if name.lower() not in omitted
        }
        payload["extra_headers"] = {**headers, **dict.fromkeys(ModelHTTP.OMITTED_OPENAI_HEADERS, omit)}
        choice = payload.get("tool_choice")
        # 以下条件全部满足时，拒绝工具选择。
        # 调用方传入字符串形式的 choice，且其值为 required 或 any。
        if (
            isinstance(choice, str)
            and choice in {"required", "any"}
        ):
            raise ValueError("Qwen tool_choice required/any is not supported")
        for message in payload["messages"]:
            if message.get("role") == "assistant":
                message.pop("name", None)
        return payload
        # endregion


# 用空值提供器初始化 SDK，同时禁止从环境回退获取 API 密钥。
def _empty_api_key() -> str:

    # region 返回空凭据供免鉴权客户端使用
    return ""
    # endregion


# 保证 Qwen 使用免鉴权协议，拒绝会让 HTTP 客户端生成认证头的地址内凭据。
def require_unauthenticated_qwen_url(base_url: str) -> None:

    # region 拒绝 QwenConfig.base_url 中的隐式认证信息
    if urlsplit(base_url).username is not None:
        raise ValueError("Qwen 地址不能包含用户信息")
    # endregion


# 使用配置创建 Qwen 聊天模型客户端，并接入指定的网络传输。
def create_qwen_client(config: QwenConfig, **transport) -> QwenChatOpenAI:

    # region 创建免鉴权的 Qwen 聊天模型客户端
    require_unauthenticated_qwen_url(config.base_url)
    return QwenChatOpenAI(
        model=config.model,
        base_url=config.base_url,
        api_key=_empty_api_key,
        openai_proxy=None,
        temperature=0,
        max_completion_tokens=config.max_completion_tokens,
        max_retries=0,
        timeout=config.timeout,
        http_socket_options=(),
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        **transport,
    )
    # endregion
