"""将本轮授权快照交给后台执行，关联固定的偏好日志。"""

from collections.abc import Callable
from functools import partial

from interfaces.refund.order_preference import OrderPreferenceScheduler
from model.refund.order_preference import OrderPreferenceEvent, OrderPreferenceExtraction
from utils.events import log_event
from utils.managed_executors import Submission


# 绑定偏好任务所需的受理能力，隐藏池名和资源生命周期。
class BackgroundOrderPreferenceScheduler(OrderPreferenceScheduler):
    # 接收已组装的偏好处理与后台提交器。
    def __init__(self, activate: Callable[[OrderPreferenceExtraction, Callable[..., None]], None],
                 submit: Callable[..., Submission]) -> None:

        # region 保存偏好处理函数和注入的提交能力
        self._activate = activate
        self._submit = submit
        # endregion

    # 绑定本轮授权和日志标识，提交失败时记录拒绝事件。
    def schedule(self, request: OrderPreferenceExtraction) -> None:

        # region 用固定的本轮信息提交现有提取、核对及发布流程
        emit = partial(log_event, session_id=request.session_id, trace_id=request.trace_id)
        task = partial(self._activate, request, emit)
        result = self._submit(task, task_id=request.trace_id, session_id=request.session_id)
        if result is not Submission.ACCEPTED:

            # region 已登记的授权未受理时记录原因并正常结束本轮
            emit(OrderPreferenceEvent.TASK_REJECTED.value, reason=result.value)
            # endregion

        # endregion
