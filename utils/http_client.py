"""统一应用短生命周期的 JSON HTTP 请求。"""

import httpx
from pydantic import BaseModel


# 按调用方给定的接口和超时发送模型载荷，关闭连接后返回待解析的 JSON。
def post_json(url: str, request: BaseModel, *, timeout: float) -> bytes:

    # region 使用部署给定的地址和期限发送请求，HTTP 错误交给调用边界
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response = client.post(url, json=request.model_dump(mode="json"))
        response.raise_for_status()
        return response.content
    # endregion
