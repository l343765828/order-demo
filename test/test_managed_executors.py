from concurrent.futures import ThreadPoolExecutor
import sys
from io import StringIO
from threading import Barrier, Event

import pytest

from config import ExecutorConfig
from utils import managed_executors
from utils.managed_executors import ExecutorManager, Submission


@pytest.mark.parametrize("queue_capacity", [0, 1])
def test_pool_bounds_unfinished_work_and_drains_on_close(queue_capacity):
    manager = ExecutorManager()
    pool = manager.start("memory", ExecutorConfig(max_workers=1, queue_capacity=queue_capacity))
    running, release, queued = Event(), Event(), Event()

    def block():
        running.set()
        assert release.wait(5)

    try:
        assert pool.submit(block, task_id="running") is Submission.ACCEPTED
        assert running.wait(5)
        if queue_capacity:
            assert pool.submit(queued.set, task_id="queued") is Submission.ACCEPTED
        assert pool.submit(lambda: pytest.fail("rejected work ran"), task_id="full") is Submission.FULL
        counts = pool.counts()
        assert (counts.accepted, counts.running, counts.waiting, counts.rejected) == (1 + queue_capacity, 1, queue_capacity, 1)
    finally:
        release.set()
        manager.close()

    assert queued.is_set() is bool(queue_capacity)
    assert pool.submit(lambda: pytest.fail("closed work ran"), task_id="closed") is Submission.CLOSED
    counts = pool.counts()
    assert (counts.running, counts.waiting, counts.finished, counts.failed, counts.rejected) == (0, 0, 1 + queue_capacity, 0, 2)
    manager.close()


def test_concurrent_start_reuses_pool_and_names_have_independent_capacity():
    manager = ExecutorManager()
    settings = ExecutorConfig(max_workers=1, queue_capacity=0)
    gate = Barrier(2)
    release = Event()

    def start():
        gate.wait(5)
        return manager.start("memory", settings)

    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            first, second = callers.submit(start), callers.submit(start)
            memory = first.result(5)
            assert second.result(5) is memory is manager.get("memory")
        with pytest.raises(KeyError, match="other"):
            manager.get("other")
        other = manager.start("other", settings)
        assert memory.submit(release.wait, task_id="first") is Submission.ACCEPTED
        assert memory.submit(release.wait, task_id="excess") is Submission.FULL
        assert other.submit(release.wait, task_id="independent") is Submission.ACCEPTED
    finally:
        release.set()
        manager.close()
    with pytest.raises(RuntimeError, match="other"):
        manager.start("other", settings)


def test_submission_failure_and_task_exception_each_release_capacity(monkeypatch, capsys):
    finished = Event()
    log = managed_executors.log_event

    def observe(event, **fields):
        log(event, **fields)
        if event == "executor_task_finished":
            finished.set()

    class FailFirstThreadStart(ThreadPoolExecutor):
        def _adjust_thread_count(self):
            if not hasattr(self, "failed"):
                self.failed = True
                raise RuntimeError("cannot start thread")
            return super()._adjust_thread_count()

    monkeypatch.setattr(managed_executors, "ThreadPoolExecutor", FailFirstThreadStart)
    monkeypatch.setattr(managed_executors, "log_event", observe)
    manager = ExecutorManager()
    pool = manager.start("memory", ExecutorConfig(max_workers=1, queue_capacity=0))
    rejected, ran = Event(), Event()

    def crash():
        raise LookupError("sensitive task input")

    try:
        assert pool.submit(rejected.set, task_id="native_failure") is Submission.SUBMIT_FAILED
        assert pool.submit(crash, task_id="crash") is Submission.ACCEPTED
        assert finished.wait(5)
        assert pool.submit(ran.set, task_id="recovered") is Submission.ACCEPTED
    finally:
        manager.close()
    assert ran.is_set() and not rejected.is_set()
    counts = pool.counts()
    assert (counts.accepted, counts.finished, counts.failed, counts.rejected) == (2, 2, 1, 1)
    logs = capsys.readouterr().err
    assert "LookupError" in logs and "sensitive task input" not in logs


def test_concurrent_submit_and_close_drain_exactly_the_accepted_tasks():
    manager = ExecutorManager()
    pool = manager.start("memory", ExecutorConfig(max_workers=1, queue_capacity=1))
    race, release, raced_work = Barrier(2), Event(), Event()

    def submit():
        race.wait(5)
        return pool.submit(raced_work.set, task_id="racer")

    def close():
        race.wait(5)
        manager.close()

    with ThreadPoolExecutor(max_workers=3) as callers:
        assert pool.submit(release.wait, task_id="already_accepted") is Submission.ACCEPTED
        submission, closing = callers.submit(submit), callers.submit(close)
        try:
            result = submission.result(5)
            repeated_close = callers.submit(manager.close)
            assert not closing.done()
        finally:
            release.set()
        closing.result(5)
        repeated_close.result(5)

    assert result in (Submission.CLOSED, Submission.ACCEPTED)
    assert raced_work.is_set() is (result is Submission.ACCEPTED)
    counts = pool.counts()
    assert (counts.running, counts.waiting, counts.finished, counts.rejected) == (
        0, 0, 2 if raced_work.is_set() else 1, 0 if raced_work.is_set() else 1,
    )


def test_close_releases_started_pool_after_another_pool_fails_to_start(monkeypatch):
    executor = managed_executors.ThreadPoolExecutor

    def construct(**kwargs):
        if kwargs["thread_name_prefix"] == "unavailable":
            raise RuntimeError("cannot create pool")
        return executor(**kwargs)

    monkeypatch.setattr(managed_executors, "ThreadPoolExecutor", construct)
    manager = ExecutorManager()
    settings = ExecutorConfig(max_workers=1, queue_capacity=0)
    first = manager.start("working", settings)
    finished = Event()
    try:
        assert first.submit(finished.set, task_id="accepted") is Submission.ACCEPTED
        with pytest.raises(RuntimeError, match="cannot create pool"):
            manager.start("unavailable", settings)
    finally:
        manager.close()
    assert finished.is_set()
    assert first.submit(finished.clear, task_id="later") is Submission.CLOSED


@pytest.mark.parametrize("broken_pipe", [False, True])
def test_closed_log_sink_does_not_change_submission_or_execution(monkeypatch, broken_pipe):
    class BrokenStderr:
        def write(self, text):
            raise BrokenPipeError()

    manager = ExecutorManager()
    pool = manager.start("memory", ExecutorConfig(max_workers=1, queue_capacity=0))
    work = Event()
    closed_stream = StringIO()
    closed_stream.close()
    with monkeypatch.context() as fault:
        fault.setattr(sys, "stderr", BrokenStderr() if broken_pipe else closed_stream)
        try:
            result = pool.submit(work.set, task_id="accepted")
        finally:
            manager.close()
    assert result is Submission.ACCEPTED
    assert work.is_set()
    assert pool.counts().finished == 1
