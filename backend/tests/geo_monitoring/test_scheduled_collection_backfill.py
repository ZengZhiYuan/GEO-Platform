"""当日零点失败 Run 扫描 Service 专项测试。

覆盖：零点槽位精筛（计划时刻而非创建时刻）、粗筛否定用例、keyset 分页游标
推进、逐 Run 失败隔离与摘要计数，以及真实认领路径的审计字段与投递。测试只
使用 SQLite 与注入的 dispatch 桩，不访问真实模力指数、Broker 或 LLM。
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.services import collection_backfill
from app.geo_monitoring.services import scheduled_collection_backfill as service

# 目标日 2026-09-09（Asia/Shanghai）内的零点槽位：UTC 前一日 16:00
MIDNIGHT_SLOT = "2026-09-08T16:00:00+00:00"


def utc(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def seed_run(
    db,
    *,
    planned_fire_time: str,
    created_at: datetime,
    trigger_type="schedule",
    collection_source="molizhishu",
    status="partial_success",
    collection_status="partial_success",
    analysis_status="completed",
):
    run = MonitorRun(
        run_no=f"RUN-SCHEDULED-BACKFILL-{uuid4()}",
        project_id=1,
        prompt_set_id=1,
        prompt_set_version="v1",
        trigger_type=trigger_type,
        status=status,
        collection_status=collection_status,
        analysis_status=analysis_status,
        report_status="skipped",
        collection_source=collection_source,
        platform_codes=["molizhishu_deepseek_web"],
        expected_query_count=1,
        total_tasks=1,
        created_at=created_at,
        result_json={"planned_fire_time": planned_fire_time},
    )
    db.add(run)
    db.commit()
    return run.id


def seed_project(db, *, project_id: int = 1):
    """建立真实认领路径所需的最小项目：租户门禁按 Run.project_id 反查项目。"""
    project = MonitorProject(
        id=project_id,
        project_name=f"调度补录扫描测试-{project_id}",
        status="active",
    )
    db.add(project)
    db.commit()
    return project.id


def test_list_candidates_uses_planned_midnight_not_created_minute(db):
    expected = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 7),
    )
    seed_run(
        db,
        planned_fire_time="2026-09-08T22:00:00+00:00",
        created_at=utc(2026, 9, 8, 22, 1),
    )

    page = service.load_scheduled_backfill_candidate_page(
        db,
        target_date=datetime(2026, 9, 9).date(),
        schedule_timezone="Asia/Shanghai",
        after_id=0,
        limit=100,
    )

    assert page.run_ids == [expected]
    assert page.scanned_count == 2
    assert page.last_id is not None


@pytest.mark.parametrize(
    ("overrides", "planned_fire_time", "expected_scanned_count"),
    [
        pytest.param(
            {"status": "completed", "collection_status": "completed"},
            MIDNIGHT_SLOT,
            0,
            id="completed",
        ),
        pytest.param(
            {"status": "cancelled", "collection_status": "cancelled"},
            MIDNIGHT_SLOT,
            0,
            id="cancelled",
        ),
        pytest.param(
            {"status": "collecting", "collection_status": "running"},
            MIDNIGHT_SLOT,
            0,
            id="collecting",
        ),
        pytest.param(
            {"status": "analyzing", "analysis_status": "running"},
            MIDNIGHT_SLOT,
            0,
            id="analyzing",
        ),
        pytest.param(
            {"analysis_status": "pending"}, MIDNIGHT_SLOT, 0, id="analysis-pending"
        ),
        pytest.param(
            {"analysis_status": "running"}, MIDNIGHT_SLOT, 0, id="analysis-running"
        ),
        pytest.param({"trigger_type": "manual"}, MIDNIGHT_SLOT, 0, id="manual-trigger"),
        pytest.param({"trigger_type": "retry"}, MIDNIGHT_SLOT, 0, id="retry-trigger"),
        pytest.param(
            {"collection_source": "official"},
            MIDNIGHT_SLOT,
            0,
            id="official-source",
        ),
        pytest.param(
            {}, "2026-09-08T15:00:00+00:00", 1, id="not-midnight-local-hour"
        ),
        pytest.param({}, "not-a-timestamp", 1, id="invalid-planned-fire-time"),
        pytest.param({}, None, 1, id="missing-planned-fire-time"),
        pytest.param({}, "2026-09-08T16:00:00", 1, id="naive-planned-fire-time"),
    ],
)
def test_list_candidates_excludes_non_midnight_or_ineligible_runs(
    db, overrides, planned_fire_time, expected_scanned_count
):
    seed_run(
        db,
        planned_fire_time=planned_fire_time,
        created_at=utc(2026, 9, 8, 16, 7),
        **overrides,
    )

    page = service.load_scheduled_backfill_candidate_page(
        db,
        target_date=datetime(2026, 9, 9).date(),
        schedule_timezone="Asia/Shanghai",
        after_id=0,
        limit=100,
    )

    assert page.run_ids == []
    assert page.scanned_count == expected_scanned_count


def test_page_advances_cursor_past_coarse_page_without_midnight_match(db):
    matched_first = seed_run(
        db,
        planned_fire_time=MIDNIGHT_SLOT,
        created_at=utc(2026, 9, 8, 16, 1),
    )
    not_midnight = seed_run(
        db,
        planned_fire_time="2026-09-08T15:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 2),
    )
    matched_second = seed_run(
        db,
        planned_fire_time=MIDNIGHT_SLOT,
        created_at=utc(2026, 9, 8, 16, 3),
    )

    empty_page = service.load_scheduled_backfill_candidate_page(
        db,
        target_date=datetime(2026, 9, 9).date(),
        schedule_timezone="Asia/Shanghai",
        after_id=matched_first,
        limit=1,
    )

    # 粗筛命中但精筛全不匹配：游标必须推进到最后一行，不得提前结束扫描
    assert empty_page.run_ids == []
    assert empty_page.scanned_count == 1
    assert empty_page.last_id == not_midnight

    next_page = service.load_scheduled_backfill_candidate_page(
        db,
        target_date=datetime(2026, 9, 9).date(),
        schedule_timezone="Asia/Shanghai",
        after_id=empty_page.last_id,
        limit=1,
    )
    assert next_page.run_ids == [matched_second]


def test_execute_scan_continues_past_coarse_page_without_midnight_match(
    db, session_factory, monkeypatch
):
    first = seed_run(
        db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 1)
    )
    seed_run(
        db,
        planned_fire_time="2026-09-08T15:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 2),
    )
    third = seed_run(
        db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 3)
    )
    calls = []

    def fake_trigger(db, run_id, **kwargs):
        calls.append(run_id)
        return collection_backfill.CollectionBackfillTrigger(
            run_id, "job-1", "queued", 1, True, False
        )

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", fake_trigger
    )

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: None,
        batch_size=1,
    )

    assert calls == [first, third]
    assert summary.scanned_run_count == 3
    assert summary.eligible_run_count == 2
    assert summary.queued_run_count == 2


def test_execute_scan_isolates_one_run_failure(
    db, session_factory, monkeypatch
):
    first = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 1),
    )
    second = seed_run(
        db,
        planned_fire_time="2026-09-08T16:00:00+00:00",
        created_at=utc(2026, 9, 8, 16, 2),
    )
    calls = []

    def fake_trigger(db, run_id, **kwargs):
        calls.append(run_id)
        if run_id == first:
            raise BusinessException(message="state changed", code=40913, status_code=409)
        return collection_backfill.CollectionBackfillTrigger(
            run_id, "job-2", "queued", 1, True, False
        )

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", fake_trigger
    )

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: None,
        batch_size=1,
    )

    assert calls == [first, second]
    assert summary.skipped_run_count == 1
    assert summary.queued_run_count == 1


def test_execute_scan_visits_each_run_once_across_batches(
    db, session_factory, monkeypatch
):
    run_ids = [
        seed_run(
            db,
            planned_fire_time=MIDNIGHT_SLOT,
            created_at=utc(2026, 9, 8, 16, minute),
        )
        for minute in (1, 2, 3)
    ]
    calls = []

    def fake_trigger(db, run_id, **kwargs):
        calls.append(run_id)
        return collection_backfill.CollectionBackfillTrigger(
            run_id, "job-x", "queued", 1, True, False
        )

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", fake_trigger
    )

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: None,
        batch_size=1,
    )

    assert calls == run_ids
    assert len(calls) == len(set(calls))
    assert summary.scanned_run_count == 3
    assert summary.queued_run_count == 3


def test_execute_scan_counts_dispatch_error_without_touching_other_runs(
    db, session_factory, monkeypatch
):
    rejected = seed_run(
        db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 1)
    )
    accepted = seed_run(
        db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 2)
    )
    calls = []

    def fake_trigger(db, run_id, **kwargs):
        calls.append(run_id)
        if run_id == rejected:
            raise collection_backfill.CollectionBackfillDispatchError(
                "collection backfill dispatch failed: RuntimeError"
            )
        return collection_backfill.CollectionBackfillTrigger(
            run_id, "job-3", "queued", 1, True, False
        )

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", fake_trigger
    )

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: None,
        batch_size=1,
    )

    assert calls == [rejected, accepted]
    assert summary.dispatch_failed_count == 1
    assert summary.queued_run_count == 1
    assert summary.skipped_run_count == 0
    assert summary.scanned_run_count == 2


def test_execute_scan_propagates_unexpected_run_failure(
    db, session_factory, monkeypatch
):
    """扫描级非预期异常必须上抛给 Actor 重试，不得被逐 Run 隔离吞掉。"""
    seed_run(db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 1))

    def exploding_trigger(db, run_id, **kwargs):
        raise RuntimeError("broker connection lost")

    monkeypatch.setattr(
        service.collection_backfill, "trigger_collection_backfill", exploding_trigger
    )

    with pytest.raises(RuntimeError, match="broker connection lost"):
        service.execute_scheduled_collection_backfill_scan(
            session_factory,
            planned_fire_time=utc(2026, 9, 9, 0),
            schedule_timezone="Asia/Shanghai",
            dispatch=lambda run_id, job_id: None,
            batch_size=10,
        )


def test_execute_scan_deduplicates_active_job_without_dispatch(
    db, session_factory
):
    seed_project(db)
    run_id = seed_run(
        db, planned_fire_time=MIDNIGHT_SLOT, created_at=utc(2026, 9, 8, 16, 1)
    )
    with session_factory() as session:
        run = session.get(MonitorRun, run_id)
        run.result_json = {
            "planned_fire_time": MIDNIGHT_SLOT,
            "collection_backfill_runtime": {
                "job_id": "job-active",
                "status": "queued",
                "eligible_attempt_count": 1,
            },
        }
        session.commit()
    dispatched = []

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        planned_fire_time=utc(2026, 9, 9, 0),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: dispatched.append((run_id, job_id)),
        batch_size=10,
    )

    assert dispatched == []
    assert summary.scanned_run_count == 1
    assert summary.eligible_run_count == 1
    assert summary.deduplicated_run_count == 1
    assert summary.queued_run_count == 0


def test_execute_scan_queues_midnight_run_with_scheduled_audit_and_dispatch(
    db, session_factory
):
    """真实认领路径：零点槽位 Run 落 scheduled 审计字段并恰好投递一次。

    不 monkeypatch ``trigger_collection_backfill``：复用 API 专项的完整候选种子
    （Batch/Attempt/Observation 失败集 + 完整 provider 标识），覆盖扫描器到领域
    编排的端到端成功路径。
    """
    from tests.geo_monitoring.test_collection_backfill_api import _seed_backfill_run

    seeded = _seed_backfill_run(db, task_suffix="scheduled-scan")
    with session_factory() as session:
        run = session.get(MonitorRun, seeded["run_id"])
        run.trigger_type = "schedule"
        run.created_at = utc(2026, 9, 8, 16, 1)
        run.result_json = {"planned_fire_time": MIDNIGHT_SLOT}
        session.commit()
    dispatched: list[tuple[int, str]] = []

    summary = service.execute_scheduled_collection_backfill_scan(
        session_factory,
        # Asia/Shanghai 08:00 触发，对应 UTC 前一日 16:00（目标日 2026-09-09）
        planned_fire_time=datetime(2026, 9, 9, 8, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        schedule_timezone="Asia/Shanghai",
        dispatch=lambda run_id, job_id: dispatched.append((run_id, job_id)),
        batch_size=10,
    )

    with session_factory() as session:
        runtime = session.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
    assert len(dispatched) == 1
    assert dispatched[0][0] == seeded["run_id"]
    assert dispatched[0][1] == runtime["job_id"]
    assert runtime["status"] == "queued"
    assert runtime["trigger_source"] == "scheduled"
    assert runtime["trigger_slot"] == "2026-09-09T00:00:00+00:00"
    assert runtime["schedule_code"] == "monitoring.failed_collection_backfill"
    assert summary.scanned_run_count == 1
    assert summary.eligible_run_count == 1
    assert summary.queued_run_count == 1
    assert summary.deduplicated_run_count == 0
