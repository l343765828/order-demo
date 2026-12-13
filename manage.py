"""演示数据库初始化、种子装载和重置入口。"""
import argparse
from pathlib import Path

from pymysql import MySQLError
from sqlalchemy.exc import SQLAlchemyError

from config import load_config
from implementations.refund.demo_data import MySQLSeedService, initialize_demo_database
from model.refund.status import DemoDataCommand
from utils.database import create_mysql_engine


# 解析管理命令，按指定配置初始化、装载或重置演示库。
def main() -> None:

    # region 读取命令和可选配置路径
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, help="应用配置文件路径")
    parser.add_argument("command", type=DemoDataCommand, choices=tuple(DemoDataCommand))
    args = parser.parse_args()
    # 清空演示数据前须通过独立配置文件明确目标。
    # 以下条件全部满足时，提示操作者显式指定重置目标配置。
    # 1. 本次管理操作将清空演示数据。
    # 2. 操作者未明确指定目标库所使用的配置文件。
    if (
        args.command is DemoDataCommand.RESET
        and args.config is None
    ):

        # region 缺少重置目标配置时在打开连接前结束
        parser.error("reset 需要 --config 指定目标开发库配置")
        # endregion

    # endregion

    # region 读取所选的完整 JSON 并报告配置加载失败
    try:
        mysql = load_config(args.config).mysql
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    # endregion

    # region 执行管理命令并报告结果
    try:
        match args.command:

            # region init 使用独立管理连接补齐数据库结构
            case DemoDataCommand.INIT:
                initialize_demo_database(mysql)
            # endregion

            # region 装载或重置演示数据并释放连接池
            case DemoDataCommand.SEED | DemoDataCommand.RESET:
                engine = create_mysql_engine(mysql)
                try:
                    service = MySQLSeedService(engine)
                    if args.command is DemoDataCommand.RESET:

                        # region 显式重置时清空数据并重建种子
                        service.reset()
                        # endregion

                    else:

                        # region 装载种子时仅补齐缺失的样例
                        service.seed()
                        # endregion

                finally:
                    engine.dispose()
            # endregion

    except (ValueError, MySQLError, SQLAlchemyError):

        # region 数据库操作失败时返回非零退出码并隐藏数据库详情
        parser.exit(1, "演示数据库操作失败。\n")
        # endregion

    print(args.command + " completed")
    # endregion


if __name__ == "__main__":
    main()
