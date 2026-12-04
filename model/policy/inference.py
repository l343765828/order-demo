"""描述政策向量编码和候选重排所用的 HTTP 载荷。"""

from pydantic import ConfigDict, NonNegativeInt

from model.base import StrictModel


# 对一段政策条目或查询文本发起向量编码。
class PolicyEmbeddingRequest(StrictModel):
    # 部署配置中声明的向量模型。
    model: str
    # 每次请求只编码一段文本，对外发送单元素 JSON 数组。
    input: tuple[str]


# 从向量服务返回的单条记录读取向量，忽略模型和索引等旁路元数据。
class PolicyEmbeddingItem(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 向量服务返回的原始浮点向量，使用前核对维度并归一化。
    embedding: list[float]


# 从向量服务回执中读取和请求中一段文本对应的单条记录。
class PolicyEmbeddingResponse(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 与单条输入对应的编码结果。
    data: tuple[PolicyEmbeddingItem]


# 使用消费者查询和候选原文请求已配置模型重排。
class PolicyRerankRequest(StrictModel):
    # 部署配置中声明的排序模型。
    model: str
    # 本轮经 Host 确定的政策查询。
    query: str
    # 按召回顺序排列的候选条目原文。
    documents: list[str]


# 从重排服务的单条结果读取候选位置。
class PolicyRankedItem(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 对原候选列表的零基整数索引。
    index: NonNegativeInt


# 从重排服务回执读取有序索引，忽略评分等应用无需使用的元数据。
class PolicyRerankResponse(StrictModel):
    model_config = ConfigDict(extra="ignore")

    # 服务按相关性排序的候选索引，后续核对是否为原候选的完整排列。
    results: list[PolicyRankedItem]
