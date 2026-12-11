"""可观测性配置：token fail-fast、脱敏与队列清单归一化。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings

BASE_ENV = {
    "APP_ENV": "test",
    "APP_DEBUG": "false",
    "APP_TIMEZONE": "UTC",
    "DATABASE_URL": "sqlite+pysqlite:///:memory:",
    "REDIS_URL": "redis://test-redis.invalid:6379/15",
    "ID_SEGMENT_NAMESPACE": "12",
    "NACOS_ENABLED": "false",
}


@pytest.fixture
def base_env(monkeypatch):
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)


def test_metrics_enabled_requires_long_token(base_env, monkeypatch):
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_TOKEN", "")
    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings()

    monkeypatch.setenv("METRICS_TOKEN", "short")
    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings()


def test_metrics_token_is_not_in_runtime_summary(base_env, monkeypatch):
    token = "t" * 32
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_TOKEN", token)
    settings = Settings()

    summary = settings.runtime_summary()
    assert summary["observability"]["api_metrics_enabled"] is True
    assert summary["observability"]["api_metrics_token_configured"] is True
    assert token not in str(summary)


def test_observability_queues_are_normalized(base_env, monkeypatch):
    monkeypatch.setenv(
        "OBSERVABILITY_QUEUES",
        " collection,analysis, collection , skeleton_task ",
    )
    settings = Settings()
    assert settings.observability_queue_names() == (
        "collection",
        "analysis",
        "skeleton_task",
    )

    monkeypatch.setenv("OBSERVABILITY_QUEUES", "Collection")
    with pytest.raises(ValidationError, match="OBSERVABILITY_QUEUES"):
        Settings()
