"""落库时剥离正文中与 citations 不一致的引用标记。"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.core.config import get_settings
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


@pytest.fixture
def fixed_store_now() -> datetime:
    return datetime(2026, 7, 14, 10, 0, 0)


@pytest.fixture
def patch_now_store(monkeypatch, fixed_store_now):
    monkeypatch.setattr("app.core.timezone.now_store", lambda: fixed_store_now)
    monkeypatch.setattr(
        "app.geo_monitoring.services.collection.now_store",
        lambda: fixed_store_now,
    )


def _seed_running_task(db) -> QueryTask:
    project = MonitorProject(
        project_name="引用标记测试项目",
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
        platform_code="molizhishu_deepseek_web",
        platform_name="DeepSeek Web",
        enabled=True,
    )
    db.add(platform)
    db.flush()

    run = MonitorRun(
        run_no="RUN-CIT-001",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["molizhishu_deepseek_web"],
    )
    db.add(run)
    db.flush()

    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_deepseek_web",
        idempotency_key="cit-orphan-task-1",
        status="running",
        max_attempts=3,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def test_write_platform_answer_strips_orphan_citation_markers(
    db, session_factory, patch_now_store
):
    """正文含 citationList 以外的 [citation:N]/[reference:N] 时，落库应剥离孤儿标记。"""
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

    text = (
        "开头[citation:0]保留[citation:1]与[citation:30]，"
        "丢弃[citation:31][citation:32]以及[reference:33]。"
    )
    platform_answer = PlatformAnswer(
        text=text,
        model="deepseek",
        usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        latency_ms=100,
        citations=[
            {"citation_no": 1, "title": "源1", "url": "https://a.example/1"},
            {"citation_no": 30, "title": "源30", "url": "https://a.example/30"},
        ],
        provider_request_id="req-orphan-1",
        raw_response={"result": {"data": {"answerContent": text}}},
    )

    written = collection_service._write_platform_answer_to_session(
        db,
        snapshot,
        platform_answer,
        require_running=True,
    )
    assert written is True
    db.commit()

    answer = db.query(Answer).filter(Answer.task_id == task.id).one()
    assert "[citation:1]" in answer.raw_text
    assert "[citation:30]" in answer.raw_text
    assert "[citation:0]" not in answer.raw_text
    assert "[citation:31]" not in answer.raw_text
    assert "[citation:32]" not in answer.raw_text
    assert "[reference:33]" not in answer.raw_text
    assert "[citation:0]" not in (answer.normalized_text or "")
    assert "[citation:31]" not in (answer.normalized_text or "")
