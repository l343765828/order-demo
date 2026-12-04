"""统一 Milvus 客户端的配置和凭据传递。"""

from pymilvus import MilvusClient


# 创建指定后端的连接，调用方持有并负责关闭返回的客户端。
def create_milvus_client(
    uri: str, *, token: str, timeout: float, database: str = "", dedicated: bool = False,
) -> MilvusClient:

    # region 向 SDK 传递已选定的数据库、连接期限和凭据
    return MilvusClient(uri=uri, token=token, timeout=timeout, db_name=database, dedicated=dedicated)
    # endregion
