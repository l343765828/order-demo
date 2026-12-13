"""把候选和已生效偏好保存在两个独立的 Mem0 作用域。"""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Final
from uuid import uuid4

from config import AppConfig
from config.limits import OrderPreferenceLimits
from implementations.refund.order_preference_prompts import MEM0_ORDER_PREFERENCE_SYSTEM
from interfaces.refund.order_preference import (
    OrderPreferencePublicationUnconfirmed, OrderPreferenceStorageError, OrderPreferenceStore,
)
from model.refund.flow import ExchangeMessage
from model.refund.order_preference import (
    ActiveOrderPreference, Mem0CurrentOrderPreference, Mem0OrderPreferenceRecord, OrderPreferencePublication,
    OrderPreferenceState,
)
from utils.mem0_client import open_mem0_client

if TYPE_CHECKING:
    from mem0 import Memory


_EXTRACT_INSTRUCTIONS = (
    "只提取消费者明确要求日后沿用的订单状态答复顺序。每个候选用中文写成一条规则。"
    "完整保留场景、适用条件、例外和目标字段的位置，尤其区分尚未发货和所有订单。"
    "若原话要求紧接订单号，保留这一具体位置。临时表达、引用、转述或敏感内容不形成候选。"
)
_DELETED_TEXT: Final = "订单状态答复顺序偏好已删除"
_EMPTY_TEXT: Final = "尚无已生效的订单状态答复顺序偏好"


# 校验通过 SDK 当前值过滤取得的原始记录，并核对受信任的消费者归属。
def _read_current_record(row: object, consumer_id: str) -> Mem0CurrentOrderPreference:

    # region 只接受契约完整且属于本次消费者的权威记录
    record = Mem0CurrentOrderPreference.model_validate(row)
    if record.consumer_id != consumer_id:
        raise OrderPreferenceStorageError("订单偏好记录与请求消费者不匹配")
    return record
    # endregion


# 使用 settings 打开候选偏好和已生效偏好的独立 Mem0 客户端，交付给对话入口。
# 退出上下文时关闭客户端并删除临时 SQLite 历史。初始化失败时由 CLI 报告。
@contextmanager
def open_order_preference_store(settings: AppConfig) -> Iterator["Mem0OrderPreferences"]:

    # region 按运行配置打开偏好存储并管理客户端和临时历史的生命周期
    # settings 来自默认的 config/local.json 或 use_config() 选定的配置文件。
    # order_preference_collection_prefix 与两个固定后缀分别组成候选偏好和已生效偏好的 Milvus 集合名。
    prefix = settings.order_preference_collection_prefix
    with ExitStack() as resources:
        try:
            folder = Path(resources.enter_context(TemporaryDirectory()))
            # policy.milvus_uri 和 policy.milvus_token 提供 Milvus 连接参数，embedding 和 qwen 提供模型配置。
            candidates, active = [
                resources.enter_context(open_mem0_client(
                    vector=settings.policy, embedding=settings.embedding, qwen=settings.qwen,
                    dimensions=OrderPreferenceLimits.EMBEDDING_DIMENSIONS, collection=f"{prefix}{suffix}",
                    history_path=folder / f"{suffix}.sqlite", extraction_prompt=MEM0_ORDER_PREFERENCE_SYSTEM,
                    strong_reads=True,
                ))
                for suffix in (OrderPreferenceLimits.CANDIDATE_COLLECTION_SUFFIX, OrderPreferenceLimits.ACTIVE_COLLECTION_SUFFIX)
            ]
        except Exception as exc:

            # region 初始化失败时保留异常链，并由 CLI 报告失败
            raise OrderPreferenceStorageError("订单偏好存储初始化失败") from exc
            # endregion

        yield Mem0OrderPreferences(candidates=candidates, active=active)
    # endregion


# 使用独立 Mem0 客户端访问候选和生效集合，第三方失败统一为存储失败。
class Mem0OrderPreferences(OrderPreferenceStore):
    # 接收由入口组装和关闭的两个已配置客户端。
    def __init__(self, candidates: "Memory", active: "Memory") -> None:

        # region 绑定隔离候选存储和权威已生效存储
        self._candidates = candidates
        self._active = active
        # endregion

    # 每次提取用独立运行标识，旧候选和旧提取历史不进入本次输入。
    def extract(self, consumer_id: str, messages: list[ExchangeMessage]) -> list[str]:

        # region 调用原生推断以取得已写入隔离作用域的候选文本
        try:
            records = self._candidates.add([message.model_dump(mode="json") for message in messages],
                                           user_id=consumer_id, run_id=uuid4().hex, infer=True,
                                           prompt=_EXTRACT_INSTRUCTIONS)["results"]
            return [Mem0OrderPreferenceRecord.model_validate(row).text for row in records]
        except Exception:
            raise OrderPreferenceStorageError("候选提取不可用") from None
        # endregion

    # 发布审核通过的文本，收到确切回执后返回记录标识。
    def publish(self, consumer_id: str, candidate: str, *, revision: str) -> str | None:

        # region 调用方持有消费者命名锁，仅发布顺序更新的权威记录
        return self._change(consumer_id, candidate, OrderPreferenceState.ACTIVE, revision)
        # endregion

    # 登记最近受理的授权，保留当前可见值直至发布完成。
    def reserve(self, consumer_id: str, *, revision: str) -> bool:

        # region 消费者锁内查验顺序，记录更新的授权
        current = self._current(consumer_id)
        if current is None:

            # region 初次登记仅创建不可召回的权威占位记录
            self._add(consumer_id, _EMPTY_TEXT, OrderPreferenceState.PENDING, revision=revision)
            return True
            # endregion

        if revision == current.latest_authorization:

            # region 同一授权发布之前允许重试，已发布时跳过重放
            return revision != current.revision
            # endregion

        # 授权顺序早于最新登记值或旧格式的生效修订时，从提取前拦截旧任务。
        if revision < (current.latest_authorization or current.revision or ""):

            # region 已有更新的授权，从提取之前丢弃较早任务
            return False
            # endregion

        self._mark(consumer_id, current.identifier, current.text, current.state, current.revision,
                   authorization=revision, replace=False)
        return True
        # endregion

    # 查看未被删除的本人当前偏好，排除提取候选和未发布记录。
    def list_current(self, consumer_id: str) -> list[ActiveOrderPreference]:

        # region 从 Mem0 读取当前值并转换为面向消费者的字段
        current = self._current(consumer_id)
        # 以下条件全部满足时，展示当前偏好。
        # Mem0 返回消费者的权威记录，且记录的 state 已生效。
        if (
            current is not None
            and current.state is OrderPreferenceState.ACTIVE
        ):

            # region 返回当前生效偏好的内容
            return [ActiveOrderPreference(identifier=current.identifier, text=current.text)]
            # endregion

        return []
        # endregion

    # 删除本人当前偏好，同时记录删除位置以拦截早先授权。
    def delete(self, consumer_id: str, *, revision: str) -> bool:

        # region 由调用方持有消费者命名锁，将当前权威记录置为已删除
        return self._change(consumer_id, _DELETED_TEXT, OrderPreferenceState.DELETED, revision) is not None
        # endregion

    # 从闭环的权威作用域读出本人唯一当前记录，内含已删除位置。
    def _current(self, consumer_id: str) -> Mem0CurrentOrderPreference | None:

        # region 核对 Mem0 返回的归属与发布标记，待确认项不能成为当前值
        try:
            rows = self._active.get_all(filters={"user_id": consumer_id, OrderPreferenceLimits.CURRENT_METADATA: True})["results"]
            current = [_read_current_record(row, consumer_id) for row in rows]
            if len(current) > 1:

                # region 遇到不一致的历史权威记录时暂停变更
                raise OrderPreferenceStorageError("存在多个当前偏好记录")
                # endregion

            return current[0] if current else None
        except OrderPreferenceStorageError:
            raise
        except Exception as exc:

            # region 将外部读失败转换成应用的存储错误
            raise OrderPreferenceStorageError(f"当前订单偏好读取失败（{type(exc).__name__}）") from None
            # endregion

        # endregion

    # 比较用户消息顺序，再更新或创建当前权威记录。
    def _change(self, consumer_id: str, contents: str, state: OrderPreferenceState, revision: str) -> str | None:

        # region 跳过较早或已完成的授权，首次写入沿用两阶段发布
        current = self._current(consumer_id)
        if current is None:

            # region 无当前记录时追加独立的待发布记录
            return self._add(consumer_id, contents, state, revision=revision)
            # endregion

        # 以下任意条件满足时，跳过旧任务或重放。
        # 请求 revision 早于权威记录的 latest_authorization，或未超过已提交的 revision。
        if (
            revision < (current.latest_authorization or "")
            or revision <= (current.revision or "")
        ):

            # region 重复完成事件或更早的后台任务不会恢复旧值
            return None
            # endregion

        self._mark(consumer_id, current.identifier, contents, state, revision, authorization=revision, replace=True)
        return current.identifier
        # endregion

    # 首次保存时先写入不可见的记录，SDK 回执确认后再标记目标状态。
    def _add(self, consumer_id: str, candidate: str, state: OrderPreferenceState, *, revision: str) -> str:

        # region 写入不可召回的记录，等待 SDK 确认完成向量及历史写入
        try:
            pending = OrderPreferencePublication(state=OrderPreferenceState.PENDING)
            record, = self._active.add(
                candidate, user_id=consumer_id, infer=False,
                metadata=pending.model_dump(mode="json", by_alias=True, exclude_none=True),
            )["results"]
            identifier = Mem0OrderPreferenceRecord.model_validate(record).identifier
        except Exception:
            raise OrderPreferenceStorageError("已生效偏好保存结果未确认") from None
        # endregion

        # region 标记已经确认存在的首条权威记录
        applied = None if state is OrderPreferenceState.PENDING else revision
        self._mark(consumer_id, identifier, candidate, state, applied, authorization=revision, replace=False)
        return identifier
        # endregion

    # 更新一条 Mem0 记录的文字和权威标记，回执丢失时直接回读核验。
    def _mark(self, consumer_id: str, identifier: str, contents: str, state: OrderPreferenceState,
              revision: str | None, *, authorization: str, replace: bool) -> None:

        # region 标记为已生效，回执丢失时核对权威记录的实际状态
        publication = OrderPreferencePublication(state=state, current=True, revision=revision,
                                                 latest_authorization=authorization)
        try:
            metadata = publication.model_dump(mode="json", by_alias=True, exclude_none=True)
            self._active.update(identifier, text=contents if replace else None, metadata=metadata)
        except Exception:

            # region 回执失败时只有确实读到已生效状态才确认发布结果
            try:
                raw = self._active.get(identifier)
                stored = Mem0OrderPreferenceRecord.model_validate(raw) if raw is not None else None
            except Exception:

                # region 读取权威状态也失败时记录未知提交结果
                raise OrderPreferencePublicationUnconfirmed("无法核对偏好发布结果") from None
                # endregion

            # 读回的权威记录须匹配本人、目标状态、当前标志、正文及本次授权顺序。
            # 以下条件全部满足时，确认本次操作写入了预期的权威记录。
            # 1. 权威记录存在。
            # 2. 权威记录属于当前消费者及本次待发布记录。
            # 3. 向量存储确认生效标记已经写入。
            # 4. 权威记录已标记为当前值。
            # 5. 权威记录仍对应本次授权和应展示的值。
            if (
                stored is not None
                and (stored.consumer_id, stored.identifier) == (consumer_id, identifier)
                and stored.state is state
                and stored.current
                and (stored.revision, stored.text, stored.latest_authorization) == (revision, contents, authorization)
            ):

                # region 权威记录已生效，采用核对结果
                return
                # endregion

            raise OrderPreferenceStorageError("权威记录未确认生效") from None
            # endregion

        # endregion

    # 所有语义搜索限定可信消费者，并核对回执中的数据归属。
    def recall(self, consumer_id: str, question: str) -> list[ActiveOrderPreference]:

        # region 只从已生效集合读取同消费者的有效偏好
        key = OrderPreferenceLimits.ACTIVATION_METADATA
        try:
            rows = self._active.search(question, filters={"user_id": consumer_id,
                                                          key: OrderPreferenceState.ACTIVE.value,
                                                          OrderPreferenceLimits.CURRENT_METADATA: True},
                                       top_k=OrderPreferenceLimits.SEARCH_RESULTS)["results"]
            records = [_read_current_record(row, consumer_id) for row in rows]
            if any(record.state is not OrderPreferenceState.ACTIVE for record in records):
                raise OrderPreferenceStorageError("订单偏好召回结果包含未生效记录")
            return [ActiveOrderPreference(identifier=record.identifier, text=record.text) for record in records]
        except OrderPreferenceStorageError:
            raise
        except Exception as exc:
            raise OrderPreferenceStorageError(f"已生效偏好查询不可用（{type(exc).__name__}）") from None
        # endregion
