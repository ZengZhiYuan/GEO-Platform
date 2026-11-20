"""骨架分析 Dramatiq actor：短 Planner、分类/组合 task、批次投递。"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from app.geo_generate.services.skeleton.pipeline import SkeletonBatchEnqueueResult
from app.geo_generate.services.skeleton.preparation import PreparationResult
from app.worker.actors import skeleton_analysis as actor_module


def test_prepare_actor_declares_queue_and_time_limit():
    assert actor_module.prepare_skeleton_run.queue_name == "skeleton_analysis"
    assert actor_module.prepare_skeleton_run.options["max_retries"] == 0
    assert actor_module.prepare_skeleton_run.options["time_limit"] == 240_000


def test_classify_and_combo_declare_skeleton_task_queue():
    assert actor_module.classify_skeleton_source.queue_name == "skeleton_task"
    assert actor_module.classify_skeleton_source.options["max_retries"] == 0
    assert actor_module.analyze_skeleton_combo.queue_name == "skeleton_task"
    assert actor_module.analyze_skeleton_combo.options["max_retries"] == 0


def test_classify_actor_time_limit_defaults_to_15_minutes():
    assert actor_module.classify_skeleton_source.options["time_limit"] == 900_000
    assert actor_module.skeleton_classify_actor_time_limit_ms(object()) == 900_000


def test_combo_actor_time_limit_defaults_to_30_minutes():
    assert actor_module.analyze_skeleton_combo.options["time_limit"] == 1_800_000
    assert actor_module.skeleton_combo_actor_time_limit_ms(object()) == 1_800_000


def test_classify_actor_time_limit_ms_from_settings():
    assert actor_module.skeleton_classify_actor_time_limit_ms(
        type("S", (), {"GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS": 600})()
    ) == 600_000


def test_combo_actor_time_limit_ms_from_settings():
    assert actor_module.skeleton_combo_actor_time_limit_ms(
        type("S", (), {"GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS": 900})()
    ) == 900_000


def test_prepare_actor_only_calls_preparation_service(monkeypatch, session_factory):
    called: dict = {}

    def _fake_prepare(session_factory, run_id, **kwargs):
        called["session_factory"] = session_factory
        called["run_id"] = run_id
        called["kwargs"] = kwargs
        return PreparationResult(
            run_id=run_id,
            status="running",
            source_count=1,
            url_total=2,
            elapsed_ms=10,
        )

    monkeypatch.setattr(actor_module, "_prepare_skeleton_run_service", _fake_prepare)
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.prepare_skeleton_run.fn(123)
    finally:
        actor_module.reset_session_factory()

    assert called["run_id"] == 123
    assert called["session_factory"] is actor_module._open_session
    assert called["kwargs"].get("dispatch") is actor_module._dispatch_bound_tasks
    assert "classify_llm_factory" not in called["kwargs"]
    assert "agent_model" not in called["kwargs"]


def test_classify_actor_only_calls_execute_classification_task(
    monkeypatch, session_factory
):
    called: dict = {}

    def _fake_execute(session_factory, task_id, **kwargs):
        called["session_factory"] = session_factory
        called["task_id"] = task_id
        called["kwargs"] = kwargs
        return "succeeded"

    monkeypatch.setattr(actor_module, "execute_classification_task", _fake_execute)
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.classify_skeleton_source.fn(45)
    finally:
        actor_module.reset_session_factory()

    assert called["task_id"] == 45
    assert called["session_factory"] is actor_module._open_session
    assert called["kwargs"].get("dispatch_combos") is actor_module._dispatch_bound_tasks
    assert "agent_model" not in called["kwargs"]


def test_combo_actor_only_calls_execute_combo_task(monkeypatch, session_factory):
    called: dict = {}

    def _fake_execute(session_factory, task_id, **kwargs):
        called["session_factory"] = session_factory
        called["task_id"] = task_id
        called["kwargs"] = kwargs
        return "succeeded"

    monkeypatch.setattr(actor_module, "execute_combo_task", _fake_execute)
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.analyze_skeleton_combo.fn(67)
    finally:
        actor_module.reset_session_factory()

    assert called["task_id"] == 67
    assert called["session_factory"] is actor_module._open_session
    assert "classify_llm_factory" not in called["kwargs"]


def test_prepare_success_logs_structured_status(monkeypatch, session_factory, caplog):
    monkeypatch.setattr(
        actor_module,
        "_prepare_skeleton_run_service",
        lambda *args, **kwargs: PreparationResult(
            run_id=321, status="running", source_count=1, url_total=1, elapsed_ms=1
        ),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            actor_module.prepare_skeleton_run.fn(321)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_analysis biz_id=321" in msg
    assert "status=succeeded" in msg


def test_batch_actor_declares_same_queue():
    assert actor_module.run_skeleton_analysis_batch.queue_name == "skeleton_analysis"
    assert actor_module.run_skeleton_analysis_batch.options["max_retries"] == 0


def test_batch_actor_calls_enqueue_and_dispatches_prepare(monkeypatch, session_factory):
    """批次 actor：调用 enqueue_skeleton_batch，并将 prepare.send 作为 dispatch。"""
    actor_module.configure_session_factory(session_factory)
    sent: list[int] = []
    captured: dict = {}

    def fake_enqueue(
        db, *, dispatch, now=None, settings=None, schedule_execution_log_id=None
    ):
        captured["dispatch"] = dispatch
        captured["now"] = now
        captured["schedule_execution_log_id"] = schedule_execution_log_id
        dispatch(42)
        return SkeletonBatchEnqueueResult(enqueued=1, skipped_in_progress=0, failed=0)

    monkeypatch.setattr(actor_module, "enqueue_skeleton_batch", fake_enqueue)
    monkeypatch.setattr(
        actor_module.prepare_skeleton_run,
        "send",
        lambda run_id: sent.append(run_id),
    )
    monkeypatch.setattr(
        actor_module,
        "execute_classification_task",
        lambda *args, **kwargs: pytest.fail("批次不得调用分类执行"),
    )
    try:
        result = actor_module.run_skeleton_analysis_batch.fn(
            "2026-10-18T14:00:00+00:00"
        )
    finally:
        actor_module.reset_session_factory()

    assert result == {"enqueued": 1, "skipped_in_progress": 0, "failed": 0}
    assert sent == [42]
    assert captured["dispatch"] is actor_module._dispatch_prepare
    assert captured["now"].isoformat() == "2026-10-18T14:00:00+00:00"


def test_reconcile_actor_declares_queue_and_no_retries():
    assert actor_module.reconcile_skeleton_tasks.queue_name == "skeleton_analysis"
    assert actor_module.reconcile_skeleton_tasks.options["max_retries"] == 0


def test_reconcile_actor_calls_service_with_bound_dispatch(monkeypatch, session_factory):
    from app.geo_generate.services.skeleton.reconciliation import ReconciliationResult

    called: dict = {}

    def _fake_reconcile(session_factory, **kwargs):
        called["session_factory"] = session_factory
        called["kwargs"] = kwargs
        return ReconciliationResult(dispatched=1, planners_dispatched=1)

    monkeypatch.setattr(actor_module, "_reconcile_skeleton_tasks_service", _fake_reconcile)
    actor_module.configure_session_factory(session_factory)
    try:
        payload = actor_module.reconcile_skeleton_tasks.fn()
    finally:
        actor_module.reset_session_factory()

    assert payload["dispatched"] == 1
    assert payload["planners_dispatched"] == 1
    assert called["session_factory"] is actor_module._open_session
    assert called["kwargs"]["dispatch_tasks"] is actor_module._dispatch_bound_tasks
    assert called["kwargs"]["dispatch_planner"] is actor_module._dispatch_prepare
    assert called["kwargs"]["task_limit"] == 200
    assert called["kwargs"]["run_limit"] == 50
    assert "now" in called["kwargs"]


def test_skeleton_analysis_handler_dispatches_batch_actor(
    monkeypatch, session_factory
):
    """调度 Handler 只投递周批次 Actor，并传计划触发时刻。"""
    from app.scheduler.handlers.geo_generate import handle_skeleton_analysis
    from tests.scheduler.test_schedule_handlers import global_context

    sent: list[tuple] = []
    monkeypatch.setattr(
        actor_module.run_skeleton_analysis_batch,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    planned = datetime(2026, 10, 18, 14, tzinfo=timezone.utc)
    result = handle_skeleton_analysis(
        global_context("skeleton_analysis", planned=planned),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "skeleton_analysis"}
    assert sent == [(("2026-10-18T14:00:00+00:00", 1), {})]


def test_skeleton_reconcile_handler_dispatches_actor(monkeypatch, session_factory):
    """调度 Handler 只投递 reconcile Actor（同一领域队列；设计 §8）。"""
    from app.scheduler.handlers.geo_generate import handle_skeleton_reconciliation
    from tests.scheduler.test_schedule_handlers import global_context

    sent: list[tuple] = []
    monkeypatch.setattr(
        actor_module.reconcile_skeleton_tasks,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    result = handle_skeleton_reconciliation(
        global_context("skeleton_reconciliation"), session_factory=session_factory
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "skeleton_analysis"}
    assert sent == [((1,), {})]


def test_classify_time_limit_exceeded_logs_failed(monkeypatch, session_factory, caplog):
    class TimeLimitExceeded(BaseException):
        pass

    def _boom(*args, **kwargs):
        raise TimeLimitExceeded("actor time limit exceeded")

    monkeypatch.setattr(actor_module, "execute_classification_task", _boom)
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
            with pytest.raises(TimeLimitExceeded):
                actor_module.classify_skeleton_source.fn(789)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_task biz_id=789" in msg
    assert "status=failed" in msg
    assert "exc_type=TimeLimitExceeded" in msg
    assert records[0].exc_info is None


def test_classify_failure_logs_controlled_error_without_exception_traceback(
    monkeypatch, session_factory, caplog
):
    def _boom(*args, **kwargs):
        raise RuntimeError("secret https://example.com/leak?token=abc")

    monkeypatch.setattr(actor_module, "execute_classification_task", _boom)
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
            with pytest.raises(RuntimeError):
                actor_module.classify_skeleton_source.fn(456)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_task biz_id=456" in msg
    assert "status=failed" in msg
    assert "exc_type=RuntimeError" in msg
    assert records[0].exc_info is None
    assert "example.com" not in caplog.text
    assert "token=abc" not in caplog.text


def test_classify_does_not_log_succeeded_when_business_failed(
    monkeypatch, session_factory, caplog
):
    monkeypatch.setattr(
        actor_module,
        "execute_classification_task",
        lambda *args, **kwargs: "failed",
    )
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
                actor_module.classify_skeleton_source.fn(555)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_task biz_id=555" in msg
    assert "status=failed" in msg
    assert "status=succeeded" not in msg


def test_combo_does_not_log_succeeded_when_skipped(monkeypatch, session_factory, caplog):
    monkeypatch.setattr(
        actor_module,
        "execute_combo_task",
        lambda *args, **kwargs: "skipped",
    )
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            actor_module.analyze_skeleton_combo.fn(556)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    msg = records[0].getMessage()
    assert "[geo-generate] queue=skeleton_task biz_id=556" in msg
    assert "status=skipped" in msg
    assert "status=succeeded" not in msg


def test_prepare_does_not_log_succeeded_when_business_failed(
    monkeypatch, session_factory, caplog
):
    monkeypatch.setattr(
        actor_module,
        "_prepare_skeleton_run_service",
        lambda *args, **kwargs: PreparationResult(
            run_id=555, status="failed", source_count=0, url_total=0, elapsed_ms=1
        ),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
                actor_module.prepare_skeleton_run.fn(555)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "status=failed" in msg
    assert "status=succeeded" not in msg


def test_invalid_task_ids_do_not_enter_classification_service(
    monkeypatch, session_factory
):
    called: list[int] = []
    monkeypatch.setattr(
        actor_module,
        "execute_classification_task",
        lambda *args, **kwargs: called.append(kwargs.get("task_id") or args[1]),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.classify_skeleton_source.fn(0)
        actor_module.classify_skeleton_source.fn(-3)
        actor_module.classify_skeleton_source.fn(True)
    finally:
        actor_module.reset_session_factory()
    assert called == []


def test_invalid_task_ids_do_not_enter_combo_service(monkeypatch, session_factory):
    called: list[int] = []
    monkeypatch.setattr(
        actor_module,
        "execute_combo_task",
        lambda *args, **kwargs: called.append(kwargs.get("task_id") or args[1]),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.analyze_skeleton_combo.fn(0)
        actor_module.analyze_skeleton_combo.fn(-3)
        actor_module.analyze_skeleton_combo.fn(True)
    finally:
        actor_module.reset_session_factory()
    assert called == []
