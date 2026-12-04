"""创建供业务 Service 复用的 MySQL Engine。"""

from pymysql.constants import ER
from pymysql.err import IntegrityError as MySQLIntegrityError
from sqlalchemy import Engine, URL, create_engine
from sqlalchemy.exc import IntegrityError

from config import MySQLConfig
from config.limits import ConnectionLimits


# 区分 MySQL 的唯一键冲突和其他须传播的完整性故障。
def is_mysql_duplicate_key(error: IntegrityError) -> bool:

    # region 读取 PyMySQL 原始错误码，只有重复键代表已有记录
    return isinstance(error.orig, MySQLIntegrityError) and error.orig.args[0] == ER.DUP_ENTRY
    # endregion


# 使用应用配置创建 Engine，调用方可指定库名及特殊用途连接的读取超时秒数。
def create_mysql_engine(
    mysql: MySQLConfig, *, database: str | None = None, read_timeout_seconds: int = ConnectionLimits.MYSQL_READ_SECONDS,
) -> Engine:

    # region 用原始凭据以及选定的库名构造 MySQL 地址
    url = URL.create(
        "mysql+pymysql", username=mysql.user, password=mysql.password, host=mysql.host,
        port=mysql.port, database=mysql.database if database is None else database,
        query={"charset": ConnectionLimits.MYSQL_CHARSET},
    )
    # endregion

    # region 配置 UTC 会话、连接超时及有界连接池并返回 Engine
    return create_engine(
        url,
        connect_args={
            "connect_timeout": ConnectionLimits.MYSQL_CONNECT_SECONDS,
            "read_timeout": read_timeout_seconds,
            "write_timeout": ConnectionLimits.MYSQL_WRITE_SECONDS,
            "init_command": ConnectionLimits.MYSQL_UTC_INIT_COMMAND,
        },
        pool_size=ConnectionLimits.MYSQL_POOL_CONNECTIONS,
        max_overflow=ConnectionLimits.MYSQL_POOL_OVERFLOW_CONNECTIONS,
        pool_timeout=ConnectionLimits.MYSQL_POOL_WAIT_SECONDS,
        pool_recycle=ConnectionLimits.MYSQL_POOL_RECYCLE_SECONDS,
        pool_pre_ping=True,
        hide_parameters=True,
    )
    # endregion
