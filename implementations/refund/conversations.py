"""MySQL 中的会话归属和原文记录。"""

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import ResourceClosedError

from config.limits import ConnectionLimits, ConversationStorage
from model.refund.flow import ExchangeMessage
from model.refund.order_preference import OrderPreferenceFollowUp, OrderPreferenceFollowUpRecord
from repositories import conversation_repository
from utils.mysql_lock import mysql_named_lock


# 表示会话不存在、消费者归属不匹配或会话正被占用。
class SessionUnavailable(Exception):
    """会话不存在、归属不匹配或正在处理。"""


# 持有已验证的会话与数据库连接，提供原文读取和追加操作。
class Conversation:
    # 绑定当前会话编号与已获取的数据库连接。
    def __init__(self, connection: Connection, session_id: str):

        # region 绑定当前会话编号与已获取的数据库连接
        self._connection = connection
        self.session_id = session_id
        # endregion

    # 在仍持有会话锁的连接上开启短事务，连接丢失时终止本轮访问。
    @contextmanager
    def _transaction(self) -> Iterator[Connection]:

        # region 确认持锁连接仍可用并开启短事务
        if self._connection.invalidated:

            # region 原连接失效时拒绝在自动重连的新连接上操作会话
            raise ResourceClosedError("会话持锁连接已断开")
            # endregion

        with self._connection.begin():
            yield self._connection
        # endregion

    # 按消息序号读取当前会话的消费者和助手原文。
    def history(self) -> list[ExchangeMessage]:

        # region 按会话编号限定读取范围并按原始序号恢复消息
        with self._transaction() as connection:
            rows = conversation_repository.get_history(connection, session_id=self.session_id)
        return [ExchangeMessage.model_construct(role=row.role, content=row.content) for row in rows]
        # endregion

    # 持有会话锁时读取指定回复的顺序偏好待办，无待办时返回空值。
    def order_preference_follow_up(self, sequence: int) -> OrderPreferenceFollowUp | None:

        # region 读取已通过归属核验的会话待办并提取业务字段
        with self._transaction() as connection:
            record = conversation_repository.get_order_preference_follow_up(
                connection, session_id=self.session_id, sequence=sequence,
            )
        if record is None:

            # region 当前回复没有新版偏好待办时返回空值
            return None
            # endregion

        return OrderPreferenceFollowUp.model_construct(stage=record.stage, detail=record.detail)
        # endregion

    # 按消费者授权消息的持久化时刻生成可跨进程排序的固定顺序。
    def order_preference_revision(self, sequence: int) -> str:

        # region 使用数据库时间作为顺序，时间相等时用会话与消息标识稳定区分
        with self._transaction() as connection:
            created_at = conversation_repository.get_user_message_created_at(
                connection, session_id=self.session_id, sequence=sequence,
            )
        return f"{created_at.isoformat(timespec='microseconds')}:{self.session_id}:{sequence}"
        # endregion

    # 为当前会话分配下一消息序号，在同一事务内写入原文和可选待办。
    def append(self, message: ExchangeMessage, *, order_preference_follow_up: OrderPreferenceFollowUp | None = None) -> int:

        # region 当前会话独占期间提交原文，保证序号和落库顺序
        with self._transaction() as connection:
            sequence = conversation_repository.get_last_sequence(connection, session_id=self.session_id) + 1
            conversation_repository.insert_message(connection, session_id=self.session_id, sequence=sequence,
                                                   message=message)
            if order_preference_follow_up is not None:

                # region 助手回复发起后续处理时原子保存对应的待办
                record = OrderPreferenceFollowUpRecord(
                    session_id=self.session_id, sequence=sequence, stage=order_preference_follow_up.stage,
                    detail=order_preference_follow_up.detail,
                )
                conversation_repository.insert_order_preference_follow_up(
                    connection, record=record,
                )
                # endregion

            conversation_repository.touch_session(connection, session_id=self.session_id)
        return sequence
        # endregion


# 管理退款会话的创建事务和访问连接，在 MySQL 命名锁保护下核对消费者归属。
# 另提供消费者级命名锁，用于串行化同一消费者跨会话的 Mem0 偏好写入。
class MySQLConversationService:
    # 接收调用方管理生命周期的 SQLAlchemy Engine，供会话操作和偏好加锁取得连接。
    def __init__(self, engine: Engine):

        # region 绑定调用方提供的 SQLAlchemy Engine
        self._engine = engine
        # endregion

    # 为 consumer_id 指定的消费者创建退款会话，提交事务后返回会话的 UUID 字符串。
    def create(self, consumer_id: str) -> str:

        # region 生成会话 UUID 并提交会话归属记录
        session_id = str(uuid4())
        with self._engine.begin() as connection:
            # 在 conversation_sessions 中写入 session_id 和 consumer_id 的对应关系。
            conversation_repository.create_session(connection, session_id=session_id, consumer_id=consumer_id)
        return session_id
        # endregion

    # 按 consumer_id 申请 MySQL 命名锁，供调用方串行执行同一消费者的跨会话偏好写入。
    # 向调用方提供是否取得锁的结果，退出作用域时清理锁和连接。
    @contextmanager
    def order_preference_lock(self, consumer_id: str) -> Iterator[bool]:

        # region 由消费者编号生成 MySQL 偏好锁名称
        digest = sha256(consumer_id.encode()).hexdigest()[:ConversationStorage.ORDER_PREFERENCE_LOCK_DIGEST_CHARS]
        # endregion

        # region 申请消费者偏好锁并交付获取结果
        with self._engine.connect() as connection, mysql_named_lock(
            connection, name=f"{ConversationStorage.ORDER_PREFERENCE_LOCK_PREFIX}{digest}",
            wait_seconds=ConnectionLimits.MYSQL_ORDER_PREFERENCE_LOCK_WAIT_SECONDS,
        ) as acquired:
            yield acquired
        # endregion

    # 按 session_id 取得 MySQL 会话锁，确认会话属于 consumer_id 后交付 Conversation。
    # 调用方在 with 作用域内使用会话，退出时释放锁并归还连接。
    @contextmanager
    def open(self, session_id: str, consumer_id: str) -> Iterator[Conversation]:

        # region 规范化会话 UUID 并生成 MySQL 会话锁名称
        try:
            session_id = str(UUID(session_id))
        except ValueError:

            # region 会话编号不是有效的 UUID 时拒绝访问
            raise SessionUnavailable from None
            # endregion

        lock_name = f"{ConversationStorage.LOCK_PREFIX}{session_id}"
        # endregion

        # region 获取 MySQL 会话锁、核对归属并交付持锁会话
        with self._engine.connect() as connection, mysql_named_lock(
            connection, name=lock_name, wait_seconds=ConnectionLimits.MYSQL_CONVERSATION_LOCK_WAIT_SECONDS,
        ) as acquired:
            if not acquired:

                # region 未取得会话锁时拒绝访问
                raise SessionUnavailable
                # endregion

            # 在短事务内查询归属。事务结束后，原物理连接继续持有会话锁。
            with connection.begin():
                stored = conversation_repository.get_session(connection, session_id=session_id)

            # 以下任意条件满足时，抛出 SessionUnavailable。
            # 1. conversation_sessions 中没有 session_id 对应的会话。
            # 2. 查到会话，但 conversation_sessions.consumer_id 与传入的 consumer_id 不一致。
            if (
                stored is None
                or stored.consumer_id != consumer_id
            ):

                # region 会话不存在或归属不匹配时拒绝访问
                raise SessionUnavailable
                # endregion

            yield Conversation(connection, session_id)
        # endregion
