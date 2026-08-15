"""骨架分析 Dramatiq actor：队列声明、单 run 与批次投递（经同步边界进入 async pipeline）。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from app.geo_generate.services.skeleton_pipeline import SkeletonBatchEnqueueResult
from app.scheduler import jobs as scheduler_jobs
from app.worker.actors import skeleton_analysis as actor_module


def _patch_async_pipeline(
    monkeypatch: pytest.MonkeyPatch, *, outcome: str
) -> tuple[list[dict[str, Any]], list[Callable[[], Awaitable[Any]]]]:
    """注入 async fake pipeline 与记录调用次数的同步边界。

    一次 Actor 消费只允许经 ``run_async_from_sync`` 调用一次 async pipeline。
    """

    calls: list[dict[str, Any]] = []
    boundary_calls: list[Callable[[], Awaitable[Any]]] = []

    async def _run(**kwargs: Any) -> str:
        calls.append(kwargs)
        return outcome

    def _boundary(operation: Callable[[], Awaitable[Any]]) -> Any:
        boundary_calls.append(operation)
        return asyncio.run(operation())

    monkeypatch.setattr(actor_module, "run_skeleton_pipeline", _run)
    monkeypatch.setattr(actor_module, "run_async_from_sync", _boundary)
    return calls, boundary_calls


def test_actor_invokes_pipeline_once_through_sync_boundary(
    monkeypatch, session_factory
):
    """一次 Actor 消费只调用同步边界一次，且只经边界进入 async pipeline。"""
    calls, boundary_calls = _patch_async_pipeline(monkeypatch, outcome="succeeded")
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.analyze_skeleton_run.fn(123)
    finally:
        actor_module.reset_session_factory()

    assert calls == [{
        "session_factory": actor_module._open_session,
        "run_id": 123,
    }]
    assert len(boundary_calls) == 1


def test_actor_success_logs_structured_status(monkeypatch, session_factory, caplog):
    _, _ = _patch_async_pipeline(monkeypatch, outcome="succeeded")
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            actor_module.analyze_skeleton_run.fn(321)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_analysis biz_id=321" in msg
    assert "status=succeeded" in msg


def test_actor_declares_dedicated_queue():
    assert actor_module.analyze_skeleton_run.queue_name == "skeleton_analysis"
    assert actor_module.analyze_skeleton_run.options["max_retries"] == 0


def test_analyze_actor_time_limit_defaults_to_30_minutes():
    """单 run actor 的 Dramatiq time_limit 默认 30 分钟（秒配置 ×1000）。"""
    assert actor_module.analyze_skeleton_run.options["time_limit"] == 1_800_000


def test_skeleton_actor_time_limit_ms_from_settings():
    assert actor_module.skeleton_actor_time_limit_ms(
        type("S", (), {"GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS": 900})()
    ) == 900_000


def test_batch_actor_declares_same_queue():
    assert actor_module.run_skeleton_analysis_batch.queue_name == "skeleton_analysis"
    assert actor_module.run_skeleton_analysis_batch.options["max_retries"] == 0


def test_batch_actor_calls_enqueue_and_dispatches(monkeypatch, session_factory):
    """批次 actor：调用 enqueue_skeleton_batch，并将 analyze.send 作为 dispatch。"""
    actor_module.configure_session_factory(session_factory)
    sent: list[int] = []
    captured: dict = {}

    def fake_enqueue(db, *, dispatch, now=None, settings=None):
        captured["dispatch"] = dispatch
        dispatch(42)
        return SkeletonBatchEnqueueResult(enqueued=1, skipped_recent=0, failed=0)

    monkeypatch.setattr(actor_module, "enqueue_skeleton_batch", fake_enqueue)
    monkeypatch.setattr(
        actor_module.analyze_skeleton_run,
        "send",
        lambda run_id: sent.append(run_id),
    )
    try:
        result = actor_module.run_skeleton_analysis_batch.fn()
    finally:
        actor_module.reset_session_factory()

    assert result == {"enqueued": 1, "skipped_recent": 0, "failed": 0}
    assert sent == [42]
    assert captured["dispatch"] is actor_module._dispatch_analyze


def test_register_skeleton_analysis_job_daily_03_shanghai():
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.start()
    try:
        scheduler_jobs.register_skeleton_analysis_job(scheduler)
        job = scheduler.get_job("skeleton_analysis:daily_scan")
        assert job is not None
        nxt = job.next_run_time
        assert nxt.hour == 3 and nxt.minute == 0
        assert str(nxt.tzinfo) in {"Asia/Shanghai", "CST"}
    finally:
        scheduler.shutdown()


def test_skeleton_analysis_fire_callback_only_sends_batch(monkeypatch):
    sent: list[tuple] = []
    monkeypatch.setattr(
        scheduler_jobs.run_skeleton_analysis_batch,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    scheduler_jobs.skeleton_analysis_fire_callback()
    assert len(sent) == 1
    assert sent[0][0] == ()
    assert sent[0][1] == {}


def test_actor_time_limit_exceeded_logs_failed(monkeypatch, session_factory, caplog):
    class TimeLimitExceeded(BaseException):
        pass

    async def _boom(*, session_factory, run_id, settings=None, **kwargs):
        raise TimeLimitExceeded("actor time limit exceeded")

    monkeypatch.setattr(actor_module, "run_skeleton_pipeline", _boom)

    def _boundary(operation):
        return asyncio.run(operation())

    monkeypatch.setattr(actor_module, "run_async_from_sync", _boundary)
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
            with pytest.raises(TimeLimitExceeded):
                actor_module.analyze_skeleton_run.fn(789)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_analysis biz_id=789" in msg
    assert "status=failed" in msg
    assert "exc_type=TimeLimitExceeded" in msg
    assert records[0].exc_info is None


def test_actor_failure_logs_controlled_error_without_exception_traceback(
    monkeypatch, session_factory, caplog
):
    async def _boom(*, session_factory, run_id, settings=None, **kwargs):
        raise RuntimeError("secret https://example.com/leak?token=abc")

    monkeypatch.setattr(actor_module, "run_skeleton_pipeline", _boom)

    def _boundary(operation):
        return asyncio.run(operation())

    monkeypatch.setattr(actor_module, "run_async_from_sync", _boundary)
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
            with pytest.raises(RuntimeError):
                actor_module.analyze_skeleton_run.fn(456)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_analysis biz_id=456" in msg
    assert "status=failed" in msg
    assert "exc_type=RuntimeError" in msg
    assert records[0].exc_info is None
    assert "example.com" not in caplog.text
    assert "token=abc" not in caplog.text


def test_actor_does_not_log_succeeded_when_pipeline_records_business_failure(
    monkeypatch, session_factory, caplog
):
    """流水线已吞掉业务失败并 return failed 时，Actor 不得误报 succeeded。"""

    _, _ = _patch_async_pipeline(monkeypatch, outcome="failed")
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
                actor_module.analyze_skeleton_run.fn(555)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_analysis biz_id=555" in msg
    assert "status=failed" in msg
    assert "status=succeeded" not in msg
