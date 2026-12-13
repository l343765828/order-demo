"""在现有 SQLAlchemy 连接上管理 MySQL 连接级命名锁。"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

_ACQUIRE_LOCK: Final = text("SELECT GET_LOCK(:name, :wait_seconds)")
_RELEASE_LOCK: Final = text("SELECT RELEASE_LOCK(:name)")
_LOCK_CONFIRMED: Final = 1  # MySQL 确认当前连接取得或释放了命名锁。


# 借用调用方的连接持锁，等待秒数由调用方指定，返回是否取得锁。
@contextmanager
def mysql_named_lock(connection: Connection, *, name: str, wait_seconds: int) -> Iterator[bool]:

    # region 在短事务内加锁，未能确认加锁结果时丢弃连接
    try:
        with connection.begin():
            result = connection.execute(_ACQUIRE_LOCK, {"name": name, "wait_seconds": wait_seconds}).scalar_one()
            if result is None:

                # region MySQL 报告锁操作失败时中止当前操作
                raise SQLAlchemyError("MySQL 获取命名锁失败")
                # endregion

            acquired = result == _LOCK_CONFIRMED
    except BaseException:

        # region 无法获知加锁结果时丢弃物理连接并传播异常
        connection.invalidate()
        raise
        # endregion

    # endregion

    # region 允许调用方在同一物理连接上持锁跨事务工作，退出时清理锁
    try:
        yield acquired
    finally:
        # 只在原物理连接仍持有本次取得的锁时解锁。
        # 以下条件全部满足时，在原物理连接释放本次取得的命名锁。
        # 1. 本次已经取得命名锁。
        # 2. 持有锁的物理连接仍然可用。
        if (
            acquired
            and not connection.invalidated
        ):

            # region 原物理连接仍持锁时执行解锁，未确认释放则丢弃连接
            released = False
            try:
                with connection.begin():
                    confirmed = connection.execute(_RELEASE_LOCK, {"name": name}).scalar_one() == _LOCK_CONFIRMED
                released = confirmed
            finally:
                if not released:

                    # region 解锁未确认时阻止该物理连接回到池中
                    connection.invalidate()
                    # endregion

            # endregion

    # endregion
