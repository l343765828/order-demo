"""消费者 CLI 通过独立 MCP 服务查单、咨询政策和办理模拟退款。"""

import argparse
import sys
from contextlib import ExitStack
from io import TextIOWrapper

import pymysql
from sqlalchemy.exc import SQLAlchemyError

from config import load_config
from config.demo import CONSUMER_ID
from config.limits import ConnectionLimits, ExecutorPool
from implementations.refund.conversations import MySQLConversationService, SessionUnavailable
from implementations.refund.decision import QwenDecider
from implementations.refund.dispatches import MySQLRefundDispatchService
from implementations.refund.host import print_refund_history, run_cli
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


# 按启动参数初始化 LangGraph checkpoint 表、查询退款会话历史或运行退款对话，返回进程退出码。
# order_preferences 由调用方按需注入。运行对话且未注入时，按应用配置打开 Mem0 偏好存储。
def main(*, order_preferences: OrderPreferenceStore | None = None) -> int:

    # region 解析命令模式与会话编号
    parser = argparse.ArgumentParser(description="演示订单查询、退款政策咨询与模拟退款。查单展示完整订单事实，并使用适用的本人答复顺序偏好。")
    parser.add_argument("--session", help="继续本人已有会话")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--message", help="发送一条消费者消息后退出")
    mode.add_argument("--history", action="store_true", help="读取原文与当前 checkpoint 状态")
    mode.add_argument("--init-checkpoints", action="store_true", help="显式初始化 checkpoint 表")
    args = parser.parse_args()
    # 以下条件全部满足时，报告历史查询缺少会话编号并终止命令。
    # 1. 命令行指定 --history。
    # 2. 命令行未指定 --session，或提供了空字符串。
    if args.history and not args.session:
        parser.error("--history 需要 --session")
    # endregion

    # region 读取所有启动命令共用的完整配置
    try:
        # 默认读取 config/local.json，调用方可通过 use_config() 指定其他完整配置文件。
        settings = load_config()
    except ValueError as exc:

        # region 输出配置读取失败信息并退出
        log_event(HostEvent.UNAVAILABLE.value, error_type=type(exc).__name__)
        print(exc, file=sys.stderr)
        return 1
        # endregion

    # endregion

    # region 执行 LangGraph checkpoint 初始化、退款会话历史查询或退款对话
    try:
        with ExitStack() as resources:

            # region 打开 LangGraph checkpoint 存储
            # 使用所选配置的 mysql 连接参数，AppConfig.mysql.database 指定 checkpoint 所在的 MySQL 数据库。
            mysql = settings.mysql
            saver = resources.enter_context(open_mysql_checkpointer(mysql.database, **connection_config(mysql)))
            if args.init_checkpoints:

                # region 指定 --init-checkpoints 时初始化 LangGraph checkpoint 表并退出
                saver.setup()
                print("checkpoint 初始化完成。")
                return 0
                # endregion

            # endregion

            # region 创建 MySQL 会话连接池并处理历史查询
            engine = create_mysql_engine(mysql)
            resources.callback(engine.dispose)
            conversations = MySQLConversationService(engine)
            if args.history:

                # region 指定 --history 时输出本人会话原文、记录 LangGraph checkpoint 状态并退出
                # --session 提供会话编号，CONSUMER_ID 指定会话所属消费者。
                print_refund_history(args.session, saver, conversations=conversations, consumer_id=CONSUMER_ID)
                return 0
                # endregion

            # endregion

            # region 准备对话使用的查单答复偏好存储
            if order_preferences is None:

                # region 未传入 order_preferences 时按配置打开 Mem0 偏好存储
                try:
                    # 所选配置的 order_preference_collection_prefix 用于生成候选偏好和已生效偏好的集合名。
                    order_preferences = resources.enter_context(open_order_preference_store(settings))
                except OrderPreferenceStorageError:

                    # region Mem0 初始化失败时报告错误并退出
                    log_event(OrderPreferenceEvent.STORE_UNAVAILABLE.value)
                    print("查单长期偏好的 Mem0 初始化失败。", file=sys.stderr)
                    return 1
                    # endregion

                # endregion

            # endregion

            # region 创建 Qwen HTTP 客户端和偏好锁的 MySQL 连接池
            http = resources.enter_context(qwen_client.open_qwen_http_client())
            preference_lock_engine = create_mysql_engine(
                mysql, read_timeout_seconds=ConnectionLimits.MYSQL_ORDER_PREFERENCE_LOCK_READ_SECONDS,
            )
            resources.callback(preference_lock_engine.dispose)
            preference_locks = MySQLConversationService(preference_lock_engine)
            # endregion

            # region 按 executors.memory 配置启动查单偏好处理线程池
            pool_name = ExecutorPool.MEMORY.value
            try:
                manager = ExecutorManager()
                resources.callback(manager.close)
                pool = manager.start(pool_name, settings.executors[pool_name])
            except Exception as exc:

                # region 查单偏好处理线程池启动失败时报告错误并退出
                log_event(ExecutorEvent.START_FAILED.value, pool=pool_name, error_type=type(exc).__name__)
                print(f"无法启动线程池 {pool_name}。", file=sys.stderr)
                return 1
                # endregion

            # endregion

            # region 组装 Qwen 模型、查单偏好和退款服务并运行对话
            model = qwen_client.create_qwen_client(settings.qwen, http_client=http)
            preferences = OrderPreferences(order_preferences, QwenDecider(model, log_event), CONSUMER_ID,
                                           serialize=preference_locks.order_preference_lock)
            scheduler = BackgroundOrderPreferenceScheduler(preferences.activate, pool.submit)
            return run_cli(
                args, saver, model, settings=settings, conversations=conversations,
                dispatches=MySQLRefundDispatchService(engine), consumer_id=CONSUMER_ID,
                preferences=preferences, preference_scheduler=scheduler,
            )
            # endregion

    except SessionUnavailable:

        # region 会话不可用时输出诊断并返回退出码 2
        print("会话不可用。", file=sys.stderr)
        return 2
        # endregion

    except (ValueError, pymysql.MySQLError, SQLAlchemyError) as exc:

        # region 报告启动或数据库访问失败并返回退出码 1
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
