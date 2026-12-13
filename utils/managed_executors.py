"""管理显式启动的命名线程池及其未完成任务容量。"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from enum import StrEnum
from threading import BoundedSemaphore, Lock, RLock
from time import perf_counter

from config import ExecutorConfig
from utils.events import log_event


# 标明一次非阻塞提交的处理结果。
class Submission(StrEnum):
    ACCEPTED = "accepted"  # 已受理，正常关闭会等待任务结束。
    FULL = "full"  # 未完成任务已占满全部名额。
    CLOSED = "closed"  # 管理器已停止受理。
    SUBMIT_FAILED = "submit_failed"  # 底层提交失败，任务不会执行。


# 区分线程池事件与业务任务自己的结果事件。
class ExecutorEvent(StrEnum):
    START_FAILED = "executor_start_failed"  # 组装时未能启动指定池。
    SUBMISSION = "executor_submission"  # 记录受理结果或拒绝原因。
    STARTED = "executor_task_started"  # 任务开始执行，记录等待时间。
    FINISHED = "executor_task_finished"  # 任务已结束，可包含未捕获异常类型。


# 记录一个池在同一时刻的计数，finished 包含抛出异常的任务。
@dataclass(frozen=True)
class ExecutorCounts:
    accepted: int
    running: int
    waiting: int
    finished: int
    failed: int
    rejected: int


# 按同一个容量闸门处理提交、开始和完成，关闭由管理器统一负责。
class ManagedExecutor:
    # 初始化指定名称的线程池和未完成任务名额，并共享管理器的受理锁。
    def __init__(self, name: str, settings: ExecutorConfig, gate: RLock) -> None:

        # region 按配置创建线程池并初始化任务计数
        self._name = name
        self._gate = gate
        self._slots = BoundedSemaphore(settings.max_workers + settings.queue_capacity)
        self._executor = ThreadPoolExecutor(max_workers=settings.max_workers, thread_name_prefix=name)
        self._closed = False
        self._accepted = self._running = self._finished = self._failed = self._rejected = 0
        # endregion

    # 返回同一时刻的累计任务计数和当前运行、等待数。
    def counts(self) -> ExecutorCounts:

        # region 在受理锁下读取一致的任务计数
        with self._gate:
            return ExecutorCounts(accepted=self._accepted, running=self._running,
                                  waiting=self._accepted - self._running - self._finished,
                                  finished=self._finished, failed=self._failed, rejected=self._rejected)
        # endregion

    # 投递无参任务，返回受理结果；日志使用调用方提供的固定关联标识。
    def submit(self, task: Callable[[], None], *, task_id: str, session_id: str | None = None) -> Submission:

        # region 绑定本次提交的日志字段和执行回调
        submitted_at = perf_counter()
        started_at = submitted_at
        accepted = False

        # 工作线程在确认底层提交已成功后开始业务任务。
        def run() -> None:

            # region 登记开始时间并在线程池锁之外运行任务
            nonlocal started_at
            with self._gate:
                if not accepted:

                    # region 底层提交失败但工作项已入原生队列时跳过任务
                    return
                    # endregion

                started_at = perf_counter()
                self._running += 1
            log_event(ExecutorEvent.STARTED.value, pool=self._name, task_id=task_id, session_id=session_id,
                      queue_seconds=started_at - submitted_at)
            task()
            # endregion

        # 观察工作线程的异常类型并归还一次受理名额。
        def finish(future: Future[None]) -> None:

            # region 回收名额并记录执行时间与异常类型
            execution_seconds = perf_counter() - started_at
            error = future.exception()
            with self._gate:
                self._running -= 1
                self._finished += 1
                self._failed += int(error is not None)
                self._slots.release()
            log_event(ExecutorEvent.FINISHED.value, pool=self._name, task_id=task_id, session_id=session_id,
                      execution_seconds=execution_seconds, error_type=type(error).__name__ if error is not None else None)
            # endregion

        # endregion

        # region 与管理器关闭同步地申请名额并提交任务
        error_type = None
        with self._gate:
            if self._closed:

                # region 池已关闭时拒绝提交
                result = Submission.CLOSED
                # endregion

            elif not self._slots.acquire(blocking=False):

                # region 未完成任务满载时立即拒绝
                result = Submission.FULL
                # endregion

            else:

                # region 将取得名额的任务交给原生执行器
                try:
                    future = self._executor.submit(run)
                except Exception as exc:

                    # region 原生提交失败时立即归还名额并保存异常类型
                    self._slots.release()
                    result = Submission.SUBMIT_FAILED
                    error_type = type(exc).__name__
                    # endregion

                else:

                    # region 原生提交成功后登记结果并交由回调回收名额
                    accepted = True
                    self._accepted += 1
                    future.add_done_callback(finish)
                    result = Submission.ACCEPTED
                    # endregion

                # endregion

            if result is not Submission.ACCEPTED:

                # region 未取得执行名额时累计一次拒绝
                self._rejected += 1
                # endregion

        # endregion

        # region 在受理锁之外记录提交结果，避免日志阻塞池容量更新
        log_event(ExecutorEvent.SUBMISSION.value, pool=self._name, task_id=task_id, session_id=session_id,
                  result=result.value, error_type=error_type)
        return result
        # endregion


# 管理应用显式启动的命名线程池，统一停止受理并等待已受理任务完成。
class ExecutorManager:
    # 创建空的线程池注册表和用于协调启动、提交与关闭的锁。
    def __init__(self) -> None:

        # region 初始化线程池注册表和生命周期状态
        self._gate = RLock()
        self._closing = Lock()
        self._pools: dict[str, ManagedExecutor] = {}
        self._closed = False
        # endregion

    # 使用 settings 中的最大线程数和额外等待容量启动名为 name 的线程池。
    # 同名线程池已启动时，直接返回已登记的实例。
    def start(self, name: str, settings: ExecutorConfig) -> ManagedExecutor:

        # region 在受理锁内复用或启动命名线程池
        with self._gate:
            if self._closed:

                # region 管理器已停止受理时拒绝启动线程池
                raise RuntimeError(f"执行器管理器已关闭，无法启动线程池 {name}。")
                # endregion

            if name not in self._pools:

                # region 指定名称尚未登记时创建线程池并登记
                self._pools[name] = ManagedExecutor(name, settings, self._gate)
                # endregion

            return self._pools[name]
        # endregion

    # 返回 name 对应的已登记线程池。尚未登记时抛出包含该名称的 KeyError。
    def get(self, name: str) -> ManagedExecutor:

        # region 在受理锁内查询已登记的线程池
        with self._gate:
            return self._pools[name]
        # endregion

    # 停止所有线程池受理新任务，等待已受理任务完成。并发调用同样等待排空。
    def close(self) -> None:

        # region 停止线程池受理并等待已受理任务完成
        # _closing 持有至 ExitStack 执行完关闭回调，使并发的 close() 调用也等待排空。
        with self._closing, ExitStack() as shutdown:
            # 先释放 _gate，再由 ExitStack 等待线程池关闭，使工作线程仍可更新任务计数。
            with self._gate:
                if self._closed:

                    # region 前一次关闭结束后直接返回
                    return
                    # endregion

                self._closed = True
                for pool in self._pools.values():
                    pool._closed = True
                    shutdown.callback(pool._executor.shutdown, wait=True)
        # endregion
