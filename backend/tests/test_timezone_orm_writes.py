"""ORM 写入层上海时间存储测试。"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.core.config import get_settings
from app.core.timezone import STORE_TIMEZONE, now_store
from app.geo_monitoring.adapters.base import PlatformAnswer
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.analysis import MetricSnapshot


@pytest.fixture
def fixed_store_now() -> datetime:
    return datetime(2026, 7, 2, 15, 30, 45)


@pytest.fixture
def patch_now_store(monkeypatch, fixed_store_now):
    monkeypatch.setattr("app.core.timezone.now_store", lambda: fixed_store_now)
    monkeypatch.setattr(
        "app.geo_monitoring.services.collection.now_store",
        lambda: fixed_store_now,
    )


def _seed_running_task(db) -> QueryTask:
    project = MonitorProject(
        project_name="时区测试项目",
        industry="测试",
        status="active",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="测试集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="测试问题",
        sort_order=0,
    )
    db.add(prompt)
    db.flush()

    platform = AIPlatform(
        platform_code="qwen",
        platform_name="通义",
        enabled=True,
    )
    db.add(platform)
    db.flush()

    run = MonitorRun(
        run_no="RUN-TZ-001",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen"],
    )
    db.add(run)
    db.flush()

    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key="tz-test-task-1",
        status="running",
        max_attempts=3,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def test_basemodel_persists_shanghai_naive_timestamps(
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

    assert project.created_at == fixed_store_now
    assert project.updated_at == fixed_store_now
    assert project.created_at.tzinfo is None
    assert project.updated_at.tzinfo is None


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

    updated_at = datetime(2026, 7, 2, 18, 0, 0)
    monkeypatch.setattr("app.core.timezone.now_store", lambda: updated_at)
    project.industry = "更新"
    db.commit()
    db.refresh(project)

    assert project.created_at == fixed_store_now
    assert project.updated_at == updated_at


def test_answer_collected_at_default_is_shanghai_naive(
    db, patch_now_store, fixed_store_now
):
    task = _seed_running_task(db)

    answer = Answer(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=task.prompt_id,
        raw_text="测试回答",
        normalized_text="测试回答",
        model_name="test-model",
    )
    db.add(answer)
    db.commit()
    db.refresh(answer)

    assert answer.collected_at == fixed_store_now
    assert answer.collected_at.tzinfo is None


def test_write_platform_answer_sets_collected_at_explicitly(
    db, session_factory, patch_now_store, fixed_store_now
):
    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )
    task = _seed_running_task(db)
    runtime = collection_service.get_runtime()
    snapshot = collection_service._build_snapshot_for_task(db, runtime, task)
    assert snapshot is not None

    platform_answer = PlatformAnswer(
        text="测试回答",
        model="test-model",
        usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        latency_ms=100,
        citations=[],
        provider_request_id="req-1",
        raw_response={"answer": "测试回答"},
    )

    written = collection_service._write_platform_answer_to_session(
        db,
        snapshot,
        platform_answer,
        require_running=True,
    )
    assert written is True

    answer = db.query(Answer).filter(Answer.task_id == task.id).one()
    assert answer.collected_at == fixed_store_now
    assert answer.collected_at.tzinfo is None


def test_metric_snapshot_at_default_is_shanghai_naive(
    db, patch_now_store, fixed_store_now
):
    task = _seed_running_task(db)
    run = db.get(MonitorRun, task.run_id)
    assert run is not None

    snapshot = MetricSnapshot(
        project_id=run.project_id,
        run_id=run.id,
        platform_code="qwen",
        metric_code="brand_visibility",
        prompt_set_version="v1",
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)

    assert snapshot.snapshot_at == fixed_store_now
    assert snapshot.snapshot_at.tzinfo is None


def test_store_timezone_constant_is_shanghai():
    assert STORE_TIMEZONE == "Asia/Shanghai"
    assert now_store().tzinfo is None
