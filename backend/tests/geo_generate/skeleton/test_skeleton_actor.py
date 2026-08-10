"""骨架分析 Dramatiq actor：队列声明与 pipeline 调用。"""

from __future__ import annotations

import logging

import pytest

from app.worker.actors import skeleton_analysis as actor_module


def test_actor_invokes_pipeline_once(monkeypatch, session_factory):
    called_run_ids: list[int] = []
    seen_factories: list[object] = []

    def _fake_pipeline(*, session_factory, run_id, settings=None, **kwargs):
        called_run_ids.append(run_id)
        seen_factories.append(session_factory)

    monkeypatch.setattr(actor_module, "run_skeleton_pipeline", _fake_pipeline)
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.analyze_skeleton_run.fn(123)
    finally:
        actor_module.reset_session_factory()

    assert called_run_ids == [123]
    assert seen_factories == [actor_module._open_session]


def test_actor_declares_dedicated_queue():
    assert actor_module.analyze_skeleton_run.queue_name == "skeleton_analysis"
    assert actor_module.analyze_skeleton_run.options["max_retries"] == 0


def test_actor_failure_logs_controlled_error_without_exception_traceback(
    monkeypatch, session_factory, caplog
):
    def _boom(*, session_factory, run_id, settings=None, **kwargs):
        raise RuntimeError("secret https://example.com/leak?token=abc")

    monkeypatch.setattr(actor_module, "run_skeleton_pipeline", _boom)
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
    assert records[0].getMessage() == "skeleton analysis failed run_id=456"
    assert records[0].exc_info is None
    assert "example.com" not in caplog.text
    assert "token=abc" not in caplog.text
