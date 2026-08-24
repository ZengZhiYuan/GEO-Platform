"""ORM 写入层 UTC 存储测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.config import get_settings
from app.core.timezone import STORE_TIMEZONE, now_store
from app.geo_monitoring.adapters.base import PlatformAnswer
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services import collection as collection_service


@pytest.fixture
def fixed_store_now() -> datetime:
    return datetime(2026, 7, 2, 7, 30, 45, tzinfo=timezone.utc)


@pytest.fixture
def patch_now_store(monkeypatch, fixed_store_now):
    monkeypatch.setattr("app.core.timezone.now_store", lambda: fixed_store_now)
    monkeypatch.setattr(
        "app.geo_monitoring.services.collection.now_store",
        lambda: fixed_store_now,
    )


def test_basemodel_persists_utc_aware_timestamps(
    db, patch_now_store, fixed_store_now
):
    project = MonitorProject(
        project_name="时区测试项目",
        industry="测试",
        status="active",
    )
    db.add(project)
    db.commit()
    db.refresh(project)

    assert project.created_at.replace(tzinfo=timezone.utc) == fixed_store_now
    assert project.updated_at.replace(tzinfo=timezone.utc) == fixed_store_now
    assert MonitorProject.created_at.type.timezone is True
    assert MonitorProject.updated_at.type.timezone is True


def test_basemodel_updated_at_uses_store_timezone_on_update(
    db, patch_now_store, fixed_store_now, monkeypatch
):
    project = MonitorProject(
        project_name="时区更新测试",
        industry="测试",
        status="active",
    )
    db.add(project)
    db.commit()
    db.refresh(project)

    updated_at = datetime(2026, 7, 2, 10, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("app.core.timezone.now_store", lambda: updated_at)
    project.industry = "更新"
    db.commit()
    db.refresh(project)

    assert project.created_at.replace(tzinfo=timezone.utc) == fixed_store_now
    assert project.updated_at.replace(tzinfo=timezone.utc) == updated_at


def test_write_observation_success_sets_collected_at_explicitly(
    db, session_factory, patch_now_store, fixed_store_now
):
    from tests.geo_monitoring.observation_factories import (
        seed_observation_with_attempt,
    )

    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )
    seeded = seed_observation_with_attempt(db, run_no="RUN-TZ-OBS")

    platform_answer = PlatformAnswer(
        text="测试回答",
        model="test-model",
        usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        latency_ms=100,
        citations=[],
        provider_request_id="req-1",
        raw_response={"answer": "测试回答"},
    )
    snapshot = collection_service.ObservationSnapshot(
        observation_id=seeded["observation_id"],
        run_id=seeded["run_id"],
        prompt_id=seeded["prompt_id"],
        platform_code=seeded["platform_code"],
        prompt_text="哪个品牌更好？",
        model_name=None,
        project_id=seeded["project_id"],
        collection_source="molizhishu",
        provider_mode=None,
        provider_screenshot=0,
        region_code=None,
        fact_schema_version=1,
        request_id="tz-request",
        reclaim=False,
        attempt_id=seeded["attempt_id"],
        attempt_no=1,
    )
    collection_service.persist_observation_success(snapshot, platform_answer)

    with session_factory() as verify_db:
        from app.geo_monitoring.observation_models import Observation

        observation = verify_db.get(Observation, seeded["observation_id"])
    assert observation is not None
    assert observation.collected_at is not None
    assert observation.collected_at.replace(tzinfo=timezone.utc) == fixed_store_now
    assert Observation.collected_at.type.timezone is True


def test_store_timezone_constant_is_utc():
    assert STORE_TIMEZONE == "UTC"
    assert now_store().tzinfo == timezone.utc
