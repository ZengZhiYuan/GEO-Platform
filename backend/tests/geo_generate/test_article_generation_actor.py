"""文章生成 Dramatiq actor：队列声明、流水线调用与受控失败日志。"""

from __future__ import annotations

import logging

import pytest

from app.worker.actors import article_generation as actor_module


def test_article_generation_actor_contract():
    assert actor_module.generate_article.queue_name == "article_generation"
    assert actor_module.generate_article.options["max_retries"] == 0
    assert actor_module.generate_article.options["time_limit"] == 1_800_000


def test_article_actor_time_limit_defaults_to_30_minutes():
    assert actor_module.article_actor_time_limit_ms(object()) == 1_800_000


def test_article_actor_time_limit_ms_from_settings():
    assert actor_module.article_actor_time_limit_ms(
        type("S", (), {"GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS": 900})()
    ) == 900_000


def test_actor_invokes_pipeline_with_open_session(monkeypatch, session_factory):
    calls = []

    def _run(**kwargs):
        calls.append(kwargs)
        return "succeeded"

    monkeypatch.setattr(actor_module, "run_article_generation", _run)
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.generate_article.fn(123)
    finally:
        actor_module.reset_session_factory()
    assert calls == [{
        "session_factory": actor_module._open_session,
        "article_id": 123,
    }]


def test_actor_success_logs_structured_status(monkeypatch, session_factory, caplog):
    monkeypatch.setattr(
        actor_module,
        "run_article_generation",
        lambda **kwargs: "succeeded",
    )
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

    monkeypatch.setattr(
        actor_module,
        "run_article_generation",
        lambda **kwargs: "failed",
    )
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
