"""消费者 CLI 通过独立 MCP 服务查单、咨询政策和办理模拟退款。"""

import argparse
import sys
from contextlib import ExitStack
from io import TextIOWrapper
from typing import cast

import pymysql
from sqlalchemy.exc import SQLAlchemyError

from config import load_config
from config.demo import CONSUMER_ID
from config.limits import ConnectionLimits, ExecutorPool
from implementations.refund.conversations import MySQLConversationService, SessionUnavailable
from implementations.refund.decision import QwenDecider
from implementations.refund.dispatches import MySQLRefundDispatchService
from implementations.refund.host import run_cli
from implementations.refund.mem0_order_preferences import open_order_preference_store
from implementations.refund.order_preference_tasks import BackgroundOrderPreferenceScheduler
from implementations.refund.order_preferences import OrderPreferences
from interfaces.refund.order_preference import OrderPreferenceStorageError, OrderPreferenceStore
from model.refund.order_preference import OrderPreferenceEvent
from model.refund.status import HostEvent
from utils import qwen_client
from utils.checkpoint import open_mysql_checkpointer
from utils.database import create_mysql_engine
from utils.events import log_event
from utils.managed_executors import ExecutorEvent, ExecutorManager
from utils.mysql import connection_config


# 解析命令行参数，初始化存储并运行会话；返回进程退出码。
def main(*, order_preferences: OrderPreferenceStore | None = None) -> int:

    # region 解析命令行参数并核对历史模式所需的会话编号
    parser = argparse.ArgumentParser(description="演示订单查询、退款政策咨询与模拟退款。查单展示完整订单事实，并使用适用的本人答复顺序偏好。")
    parser.add_argument("--session", help="继续本人已有会话")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--message", help="发送一条消费者消息后退出")
    mode.add_argument("--history", action="store_true", help="读取原文与当前 checkpoint 状态")
    mode.add_argument("--init-checkpoints", action="store_true", help="显式初始化 checkpoint 表")
    args = parser.parse_args()
    # 历史模式必须指定会话，普通对话仍可从新会话开始。
    if (
        args.history
        and not args.session
    ):

        # region 查看历史未指定会话时报告命令用法错误
        parser.error("--history 需要 --session")
        # endregion

    # endregion

    # region 连接 MySQL 前校验当前命令需要的运行配置
    require_order_preferences = not (args.history or args.init_checkpoints)
    try:
        settings = load_config(require_order_preferences=require_order_preferences)
    except ValueError as exc:

        # region 配置缺失或无效时输出诊断并退出
        log_event(HostEvent.UNAVAILABLE.value, error_type=type(exc).__name__)
        print(exc, file=sys.stderr)
        return 1
        # endregion

    # endregion

    # region 按命令模式初始化检查点或运行会话并处理启动失败
    try:
        mysql = settings.mysql
        with open_mysql_checkpointer(mysql.database, **connection_config(mysql)) as saver:

            # region 仅初始化检查点时创建所需表并退出
            if args.init_checkpoints:
                saver.setup()
                print("checkpoint 初始化完成。")
                return 0
            # endregion

            # region 用同一 Engine 组装会话和退款提交服务，运行结束后释放连接
            engine = create_mysql_engine(mysql)
            with ExitStack() as resources:
                resources.callback(engine.dispose)
                conversations = MySQLConversationService(engine)
                # 对话模式在未注入隔离存储时必须初始化配置指定的 Mem0 存储。
                if (
                    require_order_preferences
                    and order_preferences is None
                ):

                    # region 在处理消息前初始化查单长期偏好的 Mem0 存储
                    try:
                        order_preferences = resources.enter_context(open_order_preference_store(settings))
                    except OrderPreferenceStorageError:

                        # region 初始化失败时记录事件、提示故障并退出
                        log_event(OrderPreferenceEvent.STORE_UNAVAILABLE.value)
                        print("查单长期偏好的 Mem0 初始化失败。", file=sys.stderr)
                        return 1
                        # endregion

                    # endregion

                # region 创建 HTTP 客户端并将线程池注册在后台依赖之后
                http = resources.enter_context(qwen_client.open_qwen_http_client())
                preferences = scheduler = None
                if require_order_preferences:

                    # region 为偏好命名锁使用可完整等待的独立连接池
                    preference_lock_engine = create_mysql_engine(
                        mysql, read_timeout_seconds=ConnectionLimits.MYSQL_ORDER_PREFERENCE_LOCK_READ_SECONDS,
                    )
                    resources.callback(preference_lock_engine.dispose)
                    preference_locks = MySQLConversationService(preference_lock_engine)
                    # endregion

                    # region 对话模式启动记忆池，启动失败时按反序释放资源
                    pool_name = ExecutorPool.MEMORY.value
                    try:
                        manager = ExecutorManager()
                        resources.callback(manager.close)
                        pool = manager.start(pool_name, settings.executors[pool_name])
                    except Exception as exc:

                        # region 报告指定池启动失败并退出
                        log_event(ExecutorEvent.START_FAILED.value, pool=pool_name, error_type=type(exc).__name__)
                        print(f"无法启动线程池 {pool_name}。", file=sys.stderr)
                        return 1
                        # endregion

                    # endregion

                # endregion

                # region 组装偏好业务与 Host，退出时先等待后台任务再关闭连接
                model = qwen_client.create_qwen_client(settings.qwen, http_client=http)
                if require_order_preferences:

                    # region 将已组装的偏好服务和安排提取接口注入 Host
                    # 对话模式已注入存储，或已成功打开 Mem0 存储。
                    store = cast(OrderPreferenceStore, order_preferences)
                    preferences = OrderPreferences(store, QwenDecider(model, log_event), CONSUMER_ID,
                                                   serialize=preference_locks.order_preference_lock)
                    scheduler = BackgroundOrderPreferenceScheduler(preferences.activate, pool.submit)
                    # endregion

                return run_cli(
                    args, saver, model, settings=settings, conversations=conversations,
                    dispatches=MySQLRefundDispatchService(engine), consumer_id=CONSUMER_ID,
                    preferences=preferences, preference_scheduler=scheduler,
                )
                # endregion

            # endregion

    except SessionUnavailable:

        # region 会话不可用时提示并返回退出码 2
        print("会话不可用。", file=sys.stderr)
        return 2
        # endregion

    except (ValueError, pymysql.MySQLError, SQLAlchemyError) as exc:

        # region 启动或数据库出错时记录失败并返回退出码 1
        log_event(HostEvent.UNAVAILABLE.value, error_type=type(exc).__name__)
        print("无法运行查单 Host，请检查运行配置和 MySQL 初始化。", file=sys.stderr)
        return 1
        # endregion

    # endregion


if __name__ == "__main__":
    # 管道与 Windows 控制台都使用 UTF-8 保存原消息。
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
