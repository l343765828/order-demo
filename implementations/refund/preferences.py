"""访问 MySQL 中留存的旧版消费者偏好。"""

from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from interfaces.refund.preference import ManagePreferences
from model.refund.preference import (
    DeletePreference, ListPreferences, PreferenceCommand,
    PreferenceKey, PreferenceResult, PreferenceStatus, SetPreference,
)
from repositories.preference_repository import delete_preference, get_preference, save_preference


# 按可信消费者限定所有读写，命令不携带消费者编号。
class MySQLPreferences(ManagePreferences):
    # 接收访问旧偏好所需的 MySQL Engine 和可信消费者编号。
    def __init__(self, engine: Engine, *, consumer_id: str) -> None:

        # region 绑定消费者身份和业务连接来源
        self._engine = engine
        self._consumer_id = consumer_id
        # endregion

    # 执行查看、设置或删除，只有读到记录或确认提交后才返回相应成功状态。
    def __call__(self, command: PreferenceCommand, /) -> PreferenceResult:

        # region 执行偏好操作，在事务结束并归还连接后返回结果
        try:
            match command:
                case ListPreferences():

                    # region 查看本人当前偏好，缺失时返回空值
                    with self._engine.connect() as connection:
                        preference = get_preference(
                            connection, consumer_id=self._consumer_id, key=PreferenceKey.RESPONSE_DETAIL,
                        )
                    return PreferenceResult(
                        status=PreferenceStatus.LISTED, detail=preference.value if preference is not None else None,
                    )
                    # endregion

                case SetPreference():

                    # region 在独立短事务中保存本人偏好，确认提交后返回新值
                    with self._engine.begin() as connection:
                        save_preference(connection, consumer_id=self._consumer_id, key=command.key, value=command.value)
                    return PreferenceResult(status=PreferenceStatus.UPDATED, detail=command.value)
                    # endregion

                case DeletePreference():

                    # region 在独立短事务中删除本人偏好，提交后确认无当前值
                    with self._engine.begin() as connection:
                        delete_preference(connection, consumer_id=self._consumer_id, key=command.key)
                    return PreferenceResult(status=PreferenceStatus.DELETED)
                    # endregion

        except (SQLAlchemyError, ValidationError):

            # region 读取、写入或回执出错时返回失败，避免使用旧值
            return PreferenceResult(status=PreferenceStatus.FAILED)
            # endregion

        # endregion
