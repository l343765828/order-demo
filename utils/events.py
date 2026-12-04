"""输出演示进程的结构化事件。"""

import json
import os
import sys
from threading import Lock


_event_output = Lock()


# 向标准错误输出附带进程编号的结构化事件。
def log_event(event: str, **fields) -> None:

    # region 向标准错误输出附带进程编号的结构化事件
    line = json.dumps({"event": event, "pid": os.getpid(), **fields}, ensure_ascii=False)
    try:
        with _event_output:
            print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):

        # region 日志输出中断时让业务继续按照已经确定的结果运行
        return
        # endregion

    # endregion
