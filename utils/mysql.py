"""管理使用应用连接配置的独立 MySQL 连接。"""

from collections.abc import Iterator
from contextlib import contextmanager

import pymysql
from pymysql.connections import Connection
from pymysql.cursors import Cursor

from config import MySQLConfig
from config.limits import ConnectionLimits


# 从调用方已读取的配置生成使用 UTC 的管理和检查点连接参数。
def connection_config(mysql: MySQLConfig):

    # region 将注入的配置转换为 PyMySQL 连接参数
    return dict(host=mysql.host, port=mysql.port, user=mysql.user, password=mysql.password,
                charset=ConnectionLimits.MYSQL_CHARSET, connect_timeout=ConnectionLimits.MYSQL_CONNECT_SECONDS,
                init_command=ConnectionLimits.MYSQL_UTC_INIT_COMMAND)
    # endregion


# 打开数据库连接，在调用结束时释放连接及未提交事务。
@contextmanager
def mysql_connection(database: str | None, **options) -> Iterator[Connection]:

    # region 按指定库名连接或由管理命令在连接后选库，退出时释放资源
    with pymysql.connect(database=database, autocommit=True, **options) as connection:
        yield connection
    # endregion


# 在调用方管理的连接上执行已展开的项目内置 DDL 脚本。
def execute_mysql_schema(cursor: Cursor, schema: str) -> None:

    # region 依次执行脚本中的独立语句，忽略末尾分隔符后的空白
    for statement in schema.split(";"):
        if statement.strip():
            cursor.execute(statement)
    # endregion
