"""为 Mem0 的 Milvus 集合设置建连、建表和读写期限。"""

from functools import partial

from mem0.vector_stores.milvus import MilvusDB
from config.limits import PolicyLimits
from utils.milvus import create_milvus_client


# 使用 Mem0 的原生集合定义，为主集合和惰性实体集合提供有期限的客户端。
class TimedMem0Milvus(MilvusDB):
    # 使用 SDK 工厂传入的连接和集合配置建立专用客户端。
    def __init__(self, url: str, token: str, collection_name: str, embedding_model_dims: int,
                 metric_type: str, db_name: str) -> None:

        # region 初始化 SDK 集合属性并建立独立连接
        self.collection_name = collection_name
        self.embedding_model_dims = embedding_model_dims
        self.metric_type = metric_type
        self._has_bm25_schema = False
        self.client = create_milvus_client(url, token=token, database=db_name, dedicated=True,
                                           timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS)
        # endregion

        # region 在初始化和业务调用前绑定全部实际使用的 RPC 期限
        try:
            for method in ("has_collection", "describe_collection"):
                setattr(self.client, method, partial(getattr(self.client, method),
                                                     timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS))
            for method in ("get", "query", "search"):
                setattr(self.client, method, partial(getattr(self.client, method),
                                                     timeout=PolicyLimits.MILVUS_SEARCH_TIMEOUT_SECONDS))
            for method in ("insert", "upsert", "delete", "create_collection"):
                setattr(self.client, method, partial(getattr(self.client, method),
                                                     timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS))
            # PyMilvus 2.6.17 等待索引时取时间戳，未向内层 RPC 传递建表期限。
            handler = self.client._get_connection()
            handler.alloc_timestamp = partial(handler.alloc_timestamp,
                                              timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)
            self.create_col(collection_name=collection_name, vector_size=embedding_model_dims, metric_type=metric_type)
        except Exception:

            # region 集合初始化失败时释放本次已取得的向量连接
            self.client.close()
            raise
            # endregion

        # endregion
