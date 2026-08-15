"""文章生成 Dramatiq actor：队列声明、流水线调用与受控失败日志。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from app.worker.actors import article_generation as actor_module


def _patch_async_pipeline(
    monkeypatch: pytest.MonkeyPatch, *, outcome: str
) -> tuple[list[dict[str, Any]], list[Callable[[], Awaitable[Any]]]]:
    """注入 async fake pipeline 与记录调用次数的同步边界，返回 (pipeline calls, boundary calls)。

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

    monkeypatch.setattr(actor_module, "run_article_generation", _run)
    monkeypatch.setattr(actor_module, "run_async_from_sync", _boundary)
    return calls, boundary_calls


def test_article_generation_actor_contract():
    assert actor_module.generate_article.queue_name == "article_generation"
    assert actor_module.generate_article.options["max_retries"] == 0


def test_actor_invokes_pipeline_once_through_sync_boundary(
    monkeypatch, session_factory
):
    """一次 Actor 消费只调用同步边界一次，且只经边界进入 async pipeline。"""
    calls, boundary_calls = _patch_async_pipeline(monkeypatch, outcome="succeeded")
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.generate_article.fn(123)
    finally:
        actor_module.reset_session_factory()
    assert calls == [{
        "session_factory": actor_module._open_session,
        "article_id": 123,
    }]
    assert len(boundary_calls) == 1


def test_actor_success_logs_structured_status(monkeypatch, session_factory, caplog):
    _, _ = _patch_async_pipeline(monkeypatch, outcome="succeeded")
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            actor_module.generate_article.fn(321)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    msg = records[0].getMessage()
    assert "[geo-generate] queue=article_generation biz_id=321" in msg
    assert "status=succeeded" in msg


def test_actor_failure_logs_controlled_error_without_exception_body(
    monkeypatch, session_factory, caplog
):
    async def _boom(*, session_factory, article_id):
        raise RuntimeError(
            "secret https://example.com/leak?token=abc Prompt=SYSTEM"
        )

    monkeypatch.setattr(actor_module, "run_article_generation", _boom)

    def _boundary(operation):
        return asyncio.run(operation())

    monkeypatch.setattr(actor_module, "run_async_from_sync", _boundary)
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
            with pytest.raises(RuntimeError):
                actor_module.generate_article.fn(789)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=article_generation biz_id=789" in msg
    assert "status=failed" in msg
    assert "exc_type=RuntimeError" in msg
    assert records[0].exc_info is None
    assert "example.com" not in caplog.text
    assert "token=abc" not in caplog.text
    assert "Prompt=" not in caplog.text


def test_actor_does_not_log_succeeded_when_pipeline_records_business_failure(
    monkeypatch, session_factory, caplog
):
    """流水线已吞掉业务失败并 return failed 时，Actor 不得误报 succeeded。"""

    _, _ = _patch_async_pipeline(monkeypatch, outcome="failed")
    actor_module.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=actor_module.logger.name):
            with caplog.at_level(logging.ERROR, logger=actor_module.logger.name):
                actor_module.generate_article.fn(555)
    finally:
        actor_module.reset_session_factory()

    records = [r for r in caplog.records if r.name == actor_module.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=article_generation biz_id=555" in msg
    assert "status=failed" in msg
    assert "status=succeeded" not in msg
