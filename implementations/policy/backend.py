"""政策向量服务和 Milvus 的独立发布、检索接入。"""
from collections.abc import Iterator
from contextlib import contextmanager
import json
from typing import Final

from pymilvus import DataType
from config import AppConfig
from config.limits import MilvusSettings, PolicyLimits
from interfaces.policy.search import PolicySearchBackend
from model.policy.catalog import PolicyVersion
from model.policy.inference import (
    PolicyEmbeddingRequest, PolicyEmbeddingResponse, PolicyRerankRequest, PolicyRerankResponse,
)
from model.policy.search import PolicyEntry, PolicyVectorRecord
from model.policy.status import PolicyEntryType, PolicySearchMode
from utils.http_client import post_json
from utils.milvus import create_milvus_client
from utils.vectors import normalize_vector

_ENTRY_FIELDS: Final = list(PolicyEntry.model_fields)


# 生成只匹配一份文档特定版本的 Milvus 过滤式。
def version_filter(target: PolicyVersion) -> str:

    # region 用完整文档版本对限定检索或维护的索引范围
    return f'(document_id == {json.dumps(target.document_id)} and version == {json.dumps(target.version)})'
    # endregion


# 连接固定政策集合及配置文件中的向量、重排服务。
class PolicyBackend(PolicySearchBackend):
    # 用调用方启动时读取的设置创建 Milvus 客户端，并保存两种模型配置。
    def __init__(self, settings: AppConfig):

        # region 检查是否启用政策后端
        policy, embedding, reranker = settings.policy, settings.embedding, settings.reranker
        if policy is None:

            # region 未启用政策时拒绝创建政策后端
            raise ValueError('配置文件缺少 policy 设置')
            # endregion

        assert embedding is not None and reranker is not None
        # endregion

        # region 连接指定的 Milvus 集合并保存独立的模型设置
        self.client = create_milvus_client(
            policy.milvus_uri, token=policy.milvus_token, timeout=PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS,
        )
        self.collection = policy.milvus_collection
        self.embedding = embedding
        self.reranker = reranker
        # endregion

    # 关闭 Milvus 连接。
    def close(self):

        # region 关闭 Milvus 连接
        self.client.close()
        # endregion

    # 用部署所选模型编码文本，返回符合政策维度的归一化向量。
    def embed(self, text: str) -> list[float]:

        # region 调用指定向量服务并校验单条编码回执
        request = PolicyEmbeddingRequest(model=self.embedding.model, input=(text,))
        content = post_json(self.embedding.url, request, timeout=self.embedding.timeout)
        response = PolicyEmbeddingResponse.model_validate_json(content)
        # endregion

        # region 按政策向量维度校验并归一化
        return normalize_vector(response.data[0].embedding, expected_dimensions=PolicyLimits.VECTOR_DIMENSIONS)
        # endregion

    # 在服务端按目录快照的文档版本组合预过滤，统一召回最多八条。
    def recall(self, vector: list[float], mode: PolicySearchMode, versions: list[PolicyVersion]) -> list[PolicyEntry]:

        # region 以目录中的完整文档版本对过滤，正式范围再限定条目类型
        match mode:
            case PolicySearchMode.FORMAL:
                entry_type_filter = f' and entry_type == "{PolicyEntryType.POLICY.value}"'
            case PolicySearchMode.CONSULTATION:
                entry_type_filter = ''
            case _:
                raise ValueError('无效检索范围')
        if not versions:
            raise ValueError('政策版本快照为空')
        expression = '(' + ' or '.join(version_filter(target) for target in versions) + ')' + entry_type_filter
        # endregion

        # region 按限定范围召回候选并核对条目契约
        results = self.client.search(
            self.collection, data=[vector], anns_field=PolicyLimits.VECTOR_FIELD, filter=expression,
            consistency_level=MilvusSettings.STRONG_CONSISTENCY, limit=PolicyLimits.MAX_RECALLED_ENTRIES,
            output_fields=_ENTRY_FIELDS, search_params={'metric_type': PolicyLimits.INDEX_METRIC},
            timeout=PolicyLimits.MILVUS_SEARCH_TIMEOUT_SECONDS,
        )
        return [PolicyEntry.model_validate(hit['entity']) for hit in results[0]]
        # endregion

    # 重排全部候选并严格验证返回的索引，最多返回前三条。
    def rerank(self, query: str, candidates: list[PolicyEntry]) -> list[PolicyEntry]:

        # region 将本轮候选原文与查询一起送重排，校验响应为整数索引序列
        request = PolicyRerankRequest(model=self.reranker.model, query=query,
                                      documents=[item.text for item in candidates])
        content = post_json(self.reranker.url, request, timeout=self.reranker.timeout)
        response = PolicyRerankResponse.model_validate_json(content)
        # endregion

        # region 重排索引完整且无重复时按顺序取前三条，否则拒绝本轮结果
        indexes = [item.index for item in response.results]
        # 以下任意条件满足时，拒绝采用重排回执。
        # PolicyRerankResponse.results 的索引数与候选数不同，或索引集合不是原候选的完整位置集合。
        if (
            len(indexes) != len(candidates)
            or set(indexes) != set(range(len(candidates)))
        ):
            raise ValueError('无效重排结果')
        return [candidates[index] for index in indexes[:PolicyLimits.MAX_RANKED_ENTRIES]]
        # endregion

    # 仅创建缺失的专用集合和固定索引；不删除已有集合。
    def create_collection(self):

        # region 已有政策集合时核对字段和索引，发现不兼容时停止发布
        timeout = PolicyLimits.MILVUS_CONNECT_TIMEOUT_SECONDS
        if self.client.has_collection(self.collection, timeout=timeout):

            # region 已存在的集合不重建，检查已登记的 Milvus 结构与索引
            description = self.client.describe_collection(self.collection, timeout=timeout)
            fields = {field['name']: field for field in description['fields']}
            lengths = PolicyLimits.FIELD_BYTES
            # 字段、主键、动态字段和向量定义必须与政策索引契约一致。
            # 以下任意条件满足时，拒绝使用现有 Milvus 集合。
            # 1. describe_collection 的字段集合与 PolicyLimits.FIELD_BYTES 和 PolicyLimits.VECTOR_FIELD 不一致。
            # 2. 回执的 auto_id 或 enable_dynamic_field 已启用，或政策条目标识字段的 is_primary 未启用。
            # 3. 任一文本字段的 type 与 VARCHAR 不符，或其 params.max_length 与 PolicyLimits.FIELD_BYTES 不符。
            # 4. 向量字段的 type 与 FLOAT_VECTOR 不符，或其 params.dim 与 PolicyLimits.VECTOR_DIMENSIONS 不符。
            if (
                set(fields) != set(lengths) | {PolicyLimits.VECTOR_FIELD}
                or description['auto_id']
                or description['enable_dynamic_field']
                or not fields[PolicyLimits.CHUNK_FIELD].get('is_primary')
                or any(
                    (
                        fields[name]['type'] != DataType.VARCHAR
                        or fields[name]['params']['max_length'] != size
                    )
                    for name, size in lengths.items()
                )
                or fields[PolicyLimits.VECTOR_FIELD]['type'] != DataType.FLOAT_VECTOR
                or fields[PolicyLimits.VECTOR_FIELD]['params']['dim'] != PolicyLimits.VECTOR_DIMENSIONS
            ):
                raise ValueError('现有政策集合结构不兼容')
            index = self.client.describe_index(self.collection, PolicyLimits.VECTOR_FIELD, timeout=timeout)
            # 以下任意条件满足时，拒绝使用现有向量索引。
            # describe_index 未返回索引，或 index_type 与 PolicyLimits.INDEX_TYPE 不符，或 metric_type 与 PolicyLimits.INDEX_METRIC 不符。
            if (
                index is None
                or index.get('index_type') != PolicyLimits.INDEX_TYPE
                or index.get('metric_type') != PolicyLimits.INDEX_METRIC
            ):
                raise ValueError('现有政策集合索引不兼容')
            return
            # endregion

        # endregion

        # region 专用政策集合缺失时创建所需字段和向量索引
        schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
        for name, size in PolicyLimits.FIELD_BYTES.items():
            schema.add_field(name, DataType.VARCHAR, max_length=size, is_primary=name == PolicyLimits.CHUNK_FIELD)
        schema.add_field(PolicyLimits.VECTOR_FIELD, DataType.FLOAT_VECTOR, dim=PolicyLimits.VECTOR_DIMENSIONS)
        indexes = self.client.prepare_index_params()
        indexes.add_index(field_name=PolicyLimits.VECTOR_FIELD, index_type=PolicyLimits.INDEX_TYPE,
                          metric_type=PolicyLimits.INDEX_METRIC)
        self.client.create_collection(
            self.collection, schema=schema, index_params=indexes,
            timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS,
        )
        # endregion

    # 写入调用方已取得发布许可的完整版本条目，并等待服务确认写入。
    def publish(self, entries: list[PolicyEntry]) -> None:

        # region 结合已校验的政策条目与已归一化的向量，按稳定主键写入专用集合
        records = [PolicyVectorRecord.model_construct(**entry.model_dump(), embedding=self.embed(entry.text))
                   for entry in entries]
        self.client.upsert(
            self.collection, [record.model_dump(mode='json') for record in records],
            timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS,
        )
        self.client.flush(self.collection, timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)
        # endregion

    # 强一致检查此文档版本是否已有索引记录。
    def has_entries(self, target: PolicyVersion) -> bool:

        # region 只读取一个主键以核对文档版本是否为空
        return bool(self.client.query(self.collection, filter=version_filter(target),
                                      output_fields=[PolicyLimits.CHUNK_FIELD], limit=PolicyLimits.EXISTS_PROBE_ROWS,
                                      consistency_level=MilvusSettings.STRONG_CONSISTENCY,
                                      timeout=PolicyLimits.MILVUS_SEARCH_TIMEOUT_SECONDS))
        # endregion

    # 清理从未生效的单一文档版本，并核对没有残留条目。
    def clear_version(self, target: PolicyVersion) -> None:

        # region 仅删除目标文档版本并等待删除确认
        self.client.delete(self.collection, filter=version_filter(target),
                           timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)
        self.client.flush(self.collection, timeout=PolicyLimits.MILVUS_WRITE_TIMEOUT_SECONDS)
        # endregion

        # region 强一致查询确认残留已经清空
        if self.has_entries(target):
            raise ValueError('政策版本清理后仍有残留条目')
        # endregion

    # 强一致回读一个完整版本，逐条解析公开字段和已存储的向量。
    def read_version(self, target: PolicyVersion) -> list[PolicyEntry]:

        # region 遍历全部目标条目，验证存储字段和向量后返回可与原件比对的条目
        iterator = self.client.query_iterator(
            collection_name=self.collection, filter=version_filter(target),
            output_fields=[*_ENTRY_FIELDS, PolicyLimits.VECTOR_FIELD],
            batch_size=PolicyLimits.READBACK_BATCH_SIZE, consistency_level=MilvusSettings.STRONG_CONSISTENCY,
            timeout=PolicyLimits.MILVUS_SEARCH_TIMEOUT_SECONDS,
        )
        try:
            entries = []
            while batch := iterator.next():
                for row in batch:
                    record = PolicyVectorRecord.model_validate(row)
                    entries.append(PolicyEntry.model_construct(**record.model_dump(exclude={PolicyLimits.VECTOR_FIELD})))
            return entries
        finally:
            iterator.close()
        # endregion


# 在检索或发布需要使用 Milvus 时创建并释放后端连接。
@contextmanager
def open_policy_backend(settings: AppConfig) -> Iterator[PolicyBackend]:

    # region 创建政策后端并在使用结束后释放连接
    backend = PolicyBackend(settings)
    try:
        yield backend
    finally:
        backend.close()
    # endregion
