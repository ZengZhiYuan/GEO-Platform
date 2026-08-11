"""文章生成 Dramatiq actor：队列声明、流水线调用与受控失败日志。"""

from __future__ import annotations

import logging

import pytest

from app.worker.actors import article_generation as actor_module


def test_article_generation_actor_contract():
    assert actor_module.generate_article.queue_name == "article_generation"
    assert actor_module.generate_article.options["max_retries"] == 0


def test_actor_invokes_pipeline_with_open_session(monkeypatch, session_factory):
    calls = []
    monkeypatch.setattr(
        actor_module,
        "run_article_generation",
        lambda **kwargs: calls.append(kwargs),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.generate_article.fn(123)
    finally:
        actor_module.reset_session_factory()
    assert calls == [{
        "session_factory": actor_module._open_session,
        "article_id": 123,
    }]


def test_actor_failure_logs_controlled_error_without_exception_body(
    monkeypatch, session_factory, caplog
):
    def _boom(*, session_factory, article_id):
        raise RuntimeError(
            "secret https://example.com/leak?token=abc Prompt=SYSTEM"
        )

    monkeypatch.setattr(actor_module, "run_article_generation", _boom)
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
    assert records[0].getMessage() == "文章生成 Actor 失败 article_id=789"
    assert records[0].exc_info is None
    assert "example.com" not in caplog.text
    assert "token=abc" not in caplog.text
    assert "Prompt=" not in caplog.text
