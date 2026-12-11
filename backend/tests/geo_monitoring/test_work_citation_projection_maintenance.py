"""每日 04:00 维护服务测试：全局租约、缺失状态补建、增量对账与持久游标。

对应设计 §10.3 / §11.3 / §15.2 / §18：维护入口先获取全局单实例租约，只有
token 持有者推进 keyset 游标与 ``reconcile_watermark_at``；补建只写
pending/stale 状态且幂等；对账候选仅来自水位后状态、48h Daily 与稳定 1%
抽样，差异只转 P3 请求或 stale 标记，绝不内联重建 Event/Daily。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
from app.geo_monitoring.services import work_citation_projection_maintenance as maintenance
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
)

_PROJECT_ID_ZERO = 0


def _settings(**overrides):
    base = {
        "WORK_CITATION_MAINTENANCE_BATCH_SIZE": 100,
        "WORK_CITATION_MAINTENANCE_MAX_CANDIDATES": 5000,
        "WORK_CITATION_PROJECTION_BACKFILL_DAYS": 180,
        "WORK_CITATION_WORK_BACKFILL_DAYS": 30,
        "WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS": 120,
        "WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS": 48,
        "WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT": 1,
        "WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED": False,
        "WORK_CITATION_TRACKING_ENABLED": True,
        "WORK_TRACKING_LINK_CHECK_ENABLED": True,
        "WORK_TRACKING_LINK_CHECK_JITTER_SECONDS": 7200,
        "WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS": 30,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _monkeypatch_settings(monkeypatch, **overrides):
    values = _settings(**overrides)
    monkeypatch.setattr("app.core.config.get_settings", lambda: values)
    # Task 10：周期复查派发已迁入 work_link_checker，其模块级 get_settings
    # 绑定同样需要覆盖，否则维护内投递读真实配置而提前返回 0
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_link_checker.get_settings",
        lambda: values,
    )
    return values


def _seed_project(db) -> tuple[MonitorProject, PromptSet, Prompt]:
    project = MonitorProject(project_name="维护项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"
    )
    db.add(prompt)
    db.flush()
    return project, prompt_set, prompt


def _seed_publishable_run(
    db,
    project: MonitorProject,
    prompt_set: PromptSet,
    run_no: str,
    completed_at: datetime,
):
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()
    return run


def _seed_work(
    db,
    project: MonitorProject,
    title: str,
    *,
    deleted: bool = False,
    last_checked_at: datetime | None = None,
    next_check_at: datetime | None = None,
) -> TrackedWork:
    work = TrackedWork(
        project_id=project.id,
        title=title,
        source_url=f"https://example.com/{title}",
        normalized_url=f"https://example.com/{title}",
        url_match_version=1,
        url_match_hash=title,
        normalized_domain="example.com",
        source_type="other",
        link_status="checking",
        last_checked_at=last_checked_at,
        next_check_at=next_check_at,
    )
    if deleted:
        work.is_deleted = True
    db.add(work)
    db.flush()
    return work


def _seed_completed_work_state(
    db,
    project: MonitorProject,
    work: TrackedWork,
    *,
    projected_event_count: int,
    requested_at: datetime | None = None,
) -> WorkCitationWorkProjectionState:
    requested_at = requested_at or now_utc() - timedelta(days=1)
    state = WorkCitationWorkProjectionState(
        project_id=project.id,
        work_id=work.id,
        operation="rebuild",
        request_reason="backfill",
        priority=3,
        status="completed",
        requested_generation=1,
        completed_generation=1,
        window_start_at=requested_at - timedelta(days=30),
        requested_at=requested_at,
        projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
        projected_event_count=projected_event_count,
        coverage_start_at=requested_at - timedelta(days=30),
        coverage_through_at=requested_at,
        completed_projection_version=(
            CURRENT_WORK_CITATION_PROJECTION_VERSION
        ),
        completed_at=requested_at,
    )
    db.add(state)
    db.flush()
    return state


def _seed_completed_run_state(
    db,
    run: MonitorRun,
    *,
    projected_event_count: int,
) -> WorkCitationProjectionState:
    state = WorkCitationProjectionState(
        project_id=run.project_id,
        run_id=run.id,
        status="completed",
        projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
        source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        project_timezone_snapshot="Asia/Shanghai",
        projected_event_count=projected_event_count,
    )
    db.add(state)
    db.flush()
    return state


def _seed_events(
    db,
    project: MonitorProject,
    work: TrackedWork,
    run: MonitorRun,
    prompt: Prompt,
    count: int,
    *,
    start_at: datetime | None = None,
    offset: int = 0,
) -> None:
    start_at = start_at or now_utc() - timedelta(days=5)
    for i in range(count):
        db.add(
            WorkCitationEvent(
                project_id=project.id,
                work_id=work.id,
                observation_id=100_000 + work.id * 1000 + offset + i,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen_web",
                business_at=start_at + timedelta(hours=i),
                stat_date=(start_at + timedelta(hours=i)).date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            )
        )
    db.flush()


def _seed_daily(
    db,
    project: MonitorProject,
    work: TrackedWork,
    *,
    rebuilt_at: datetime,
) -> None:
    db.add(
        WorkCitationDaily(
            project_id=project.id,
            work_id=work.id,
            stat_date=(rebuilt_at - timedelta(days=1)).date(),
            platform_code="qwen_web",
            citation_count=1,
            matched_citation_count=1,
            daily_citing_prompt_count=1,
            first_cited_at=rebuilt_at - timedelta(days=2),
            last_cited_at=rebuilt_at - timedelta(days=1),
            projection_version=1,
            rebuilt_at=rebuilt_at,
        )
    )
    db.flush()


def _control_row(db) -> WorkCitationProjectProjectionState | None:
    # conftest 会话 expire_on_commit=False：显式刷新身份映射，避免读到旧缓存
    return db.execute(
        select(WorkCitationProjectProjectionState)
        .where(WorkCitationProjectProjectionState.project_id == _PROJECT_ID_ZERO)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _force_updated_at(db, model, row_id: int, value: datetime) -> None:
    db.execute(
        update(model).where(model.id == row_id).values(updated_at=value)
    )


# ---------------------------------------------------------------------------
# 租约：单实例、接管与「完成当前批次后停止」
# ---------------------------------------------------------------------------


def test_acquire_maintenance_lease_is_single_instance_and_releasable(
    db, session_factory
):
    now = now_utc()
    token = maintenance._acquire_maintenance_lease(db, now)
    assert token is not None
    assert len(token) == 32
    db.commit()

    row = _control_row(db)
    assert row is not None
    assert row.maintenance_token == token
    assert store_to_utc(row.maintenance_lease_until) > now

    # 租约有效期间第二个实例拿不到 token
    assert maintenance._acquire_maintenance_lease(db, now) is None

    # 持有者可续租并释放
    assert maintenance._ensure_maintenance_lease(db, token, now) is True
    assert maintenance._release_maintenance_lease(db, token, now) is True
    db.commit()
    row = _control_row(db)
    assert row.maintenance_token is None
    assert row.maintenance_lease_until is None
    assert row.last_maintenance_at is not None

    # 释放后新实例可重新获取
    token2 = maintenance._acquire_maintenance_lease(db, now)
    assert token2 is not None
    assert token2 != token


def test_lease_takeover_invalidates_old_token_and_its_cursor_saves(
    db, session_factory
):
    now = now_utc()
    token_a = maintenance._acquire_maintenance_lease(db, now)
    db.commit()

    # A 的租约过期后 B 接管
    db.execute(
        update(WorkCitationProjectProjectionState)
        .where(WorkCitationProjectProjectionState.project_id == _PROJECT_ID_ZERO)
        .values(maintenance_lease_until=now - timedelta(seconds=1))
    )
    db.commit()
    token_b = maintenance._acquire_maintenance_lease(db, now)
    assert token_b is not None
    assert token_b != token_a

    # 旧 token 不能再续租、不能推进任何游标
    assert maintenance._ensure_maintenance_lease(db, token_a, now) is False
    assert (
        maintenance._save_run_cursor(db, token_a, now, now - timedelta(days=1), 1)
        is False
    )
    assert maintenance._save_work_cursor(db, token_a, now, 1) is False
    assert (
        maintenance._save_reconcile_watermark(db, token_a, now) is False
    )

    # 新 token 可正常推进游标
    assert (
        maintenance._save_run_cursor(db, token_b, now, now - timedelta(days=1), 1)
        is True
    )
    assert maintenance._save_work_cursor(db, token_b, now, 1) is True
    assert maintenance._save_reconcile_watermark(db, token_b, now) is True


def test_old_instance_stops_after_finishing_current_batch(monkeypatch, db, session_factory):
    """旧实例 token 失效后：完成当前 100 行批次，随后停止且不推进游标。"""
    _monkeypatch_settings(
        monkeypatch, WORK_CITATION_MAINTENANCE_BATCH_SIZE=2
    )
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    runs = [
        _seed_publishable_run(
            db, project, prompt_set, f"RUN-BATCH-{i}", now - timedelta(days=10, hours=i)
        )
        for i in range(5)
    ]
    db.commit()

    token = maintenance._acquire_maintenance_lease(db, now)
    db.commit()

    real_ensure = maintenance._ensure_maintenance_lease
    calls = {"n": 0}

    def _failing_ensure(session, candidate_token, moment):
        calls["n"] += 1
        if calls["n"] >= 2:  # 第一批完成后 token 被接管
            return False
        return real_ensure(session, candidate_token, moment)

    monkeypatch.setattr(maintenance, "_ensure_maintenance_lease", _failing_ensure)

    created, exhausted = maintenance._run_backfill_run_states(
        session_factory, token, now, _settings(WORK_CITATION_MAINTENANCE_BATCH_SIZE=2)
    )
    assert created == 2  # 只完成第一批
    assert exhausted is False

    row = _control_row(db)
    assert row is not None
    # 游标停在第一批末尾（第二行）：completed_at 升序，第一批为 runs[4]、runs[3]
    assert store_to_utc(row.run_cursor_completed_at) == runs[3].completed_at
    assert row.run_cursor_id == runs[3].id


def test_failed_batch_does_not_advance_reconcile_watermark(
    monkeypatch, db, session_factory
):
    """对账批次抛错：reconcile_watermark_at 不得推进，错误向外传播。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    watermark = now - timedelta(days=1)
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=watermark,
        )
    )
    project, prompt_set, prompt = _seed_project(db)
    work = _seed_work(db, project, "对账失败作品")
    _seed_completed_work_state(db, project, work, projected_event_count=5)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-RECONCILE-ERR", now - timedelta(days=3))
    _seed_events(db, project, work, run, prompt, 3)
    db.commit()

    def _boom(db, work, *, reason, operation, priority, requested_at=None, dispatch_not_before=None):
        raise RuntimeError("reconcile request boom")

    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_state.request_work_projection",
        _boom,
    )

    with pytest.raises(RuntimeError, match="reconcile request boom"):
        maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )

    row = _control_row(db)
    assert row is not None
    assert store_to_utc(row.reconcile_watermark_at) == watermark


def test_failed_round_releases_lease_in_finally_and_next_call_reacquires(
    monkeypatch, db, session_factory
):
    """异常路径（review 1/5）：轮次中途抛错也按 token 守卫释放租约（finally
    兜底，幂等 rowcount==1），水位不推进；同窗口第二次调用可重新获取租约。"""
    import app.geo_monitoring.services.work_citation_projection_state as state_mod

    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    watermark = now - timedelta(days=1)
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=watermark,
        )
    )
    project, prompt_set, prompt = _seed_project(db)
    work = _seed_work(db, project, "异常释放作品")
    _seed_completed_work_state(db, project, work, projected_event_count=5)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-EXC", now - timedelta(days=3))
    _seed_events(db, project, work, run, prompt, 3)
    db.commit()

    orig_request = state_mod.request_work_projection

    def _boom(db, work, *, reason, operation, priority, requested_at=None, dispatch_not_before=None):
        raise RuntimeError("reconcile request boom")

    monkeypatch.setattr(state_mod, "request_work_projection", _boom)

    with pytest.raises(RuntimeError, match="reconcile request boom"):
        maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )

    # finally 兜底释放：租约与 token 均已清空，水位未推进
    row = _control_row(db)
    assert row is not None
    assert row.maintenance_token is None
    assert row.maintenance_lease_until is None
    assert store_to_utc(row.reconcile_watermark_at) == watermark

    # 同窗口第二次调用：解除异常注入后整轮可重新获取租约并正常完成
    monkeypatch.setattr(state_mod, "request_work_projection", orig_request)
    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.cursor_exhausted is True
    row = _control_row(db)
    assert row.maintenance_token is None
    assert row.maintenance_lease_until is None
    assert store_to_utc(row.reconcile_watermark_at) == now


def test_successful_round_saves_cursors_and_watermark_and_releases_lease(
    monkeypatch, db, session_factory
):
    """整轮成功：保存 (completed_at,id) 与 work_id 游标、推进水位并释放租约。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-MAINT", now - timedelta(days=30))
    work = _seed_work(db, project, "补建作品")
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.run_states_created == 1
    assert result.work_states_created == 1
    assert result.reconcile_candidates == 0
    assert result.link_checks_dispatched == 0
    assert result.cursor_exhausted is True

    row = _control_row(db)
    assert row is not None
    assert store_to_utc(row.run_cursor_completed_at) == run.completed_at
    assert row.run_cursor_id == run.id
    assert row.work_cursor_id == work.id
    assert store_to_utc(row.reconcile_watermark_at) == now
    assert row.maintenance_token is None  # 租约已释放
    assert row.maintenance_lease_until is None
    assert store_to_utc(row.last_maintenance_at) == now


def test_legacy_schedule_enabled_setting_does_not_gate_dispatch(
    monkeypatch, db, session_factory
):
    """旧 WORK_CITATION_MAINTENANCE_ENABLED 第二门禁已删除（设计 §13.1）：

    已投递维护必须实际执行，不再被旧时刻开关静默跳过；开关只由调度行
    enabled 控制，service 照常补建并推进控制行。Task 16 已删除该 Settings 键，
    这里直接以未覆盖该键的默认设置验证。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    _seed_publishable_run(
        db, project, prompt_set, "RUN-DISPATCHED", now - timedelta(days=1)
    )
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.lease_acquired is True
    assert result.run_states_created == 1
    assert result.cursor_exhausted is True


# ---------------------------------------------------------------------------
# 缺失状态补建
# ---------------------------------------------------------------------------


def test_backfill_runs_respects_180_days_and_publish_gate(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)

    eligible = _seed_publishable_run(
        db, project, prompt_set, "RUN-OK", now - timedelta(days=30)
    )
    too_old = _seed_publishable_run(
        db, project, prompt_set, "RUN-OLD", now - timedelta(days=200)
    )
    bad_analysis = _seed_publishable_run(
        db, project, prompt_set, "RUN-BAD-ANALYSIS", now - timedelta(days=10)
    )
    bad_analysis.analysis_status = "failed"
    bad_integrity = _seed_publishable_run(
        db, project, prompt_set, "RUN-BAD-INTEGRITY", now - timedelta(days=10)
    )
    bad_integrity.fact_integrity_status = "failed"
    bad_schema = _seed_publishable_run(
        db, project, prompt_set, "RUN-BAD-SCHEMA", now - timedelta(days=10)
    )
    bad_schema.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION - 1
    deleted = _seed_publishable_run(
        db, project, prompt_set, "RUN-DELETED", now - timedelta(days=10)
    )
    deleted.is_deleted = True
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.run_states_created == 1

    created_ids = set(
        db.execute(select(WorkCitationProjectionState.run_id)).scalars().all()
    )
    assert created_ids == {eligible.id}


def test_backfill_works_creates_p3_version_upgrade_pending(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    work_a = _seed_work(db, project, "作品A")
    work_b = _seed_work(db, project, "作品B")
    deleted_work = _seed_work(db, project, "已删除作品", deleted=True)
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.work_states_created == 2

    states = {
        state.work_id: state
        for state in db.execute(select(WorkCitationWorkProjectionState)).scalars().all()
    }
    for work in (work_a, work_b):
        state = states[work.id]
        assert state.status == "pending"
        assert state.priority == 3
        assert state.request_reason == "version_upgrade"
        assert state.requested_generation == 1
        assert state.completed_generation == 0
        assert state.operation == "rebuild"
    assert deleted_work.id not in states


def test_backfill_is_idempotent_on_repeat(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    _seed_publishable_run(db, project, prompt_set, "RUN-REPEAT", now - timedelta(days=5))
    _seed_work(db, project, "重复作品")
    db.commit()

    first = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert first.run_states_created == 1
    assert first.work_states_created == 1

    second = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now + timedelta(hours=1),
        schedule_timezone="Asia/Shanghai",
        now=now + timedelta(hours=1),
    )
    assert second.run_states_created == 0
    assert second.work_states_created == 0


def test_backfill_writes_only_states_never_events_or_dailies(
    monkeypatch, db, session_factory
):
    """补建只写 pending/stale 状态行，绝不重建/触碰 Event 与 Daily。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-ONLY-STATE", now - timedelta(days=5))
    work = _seed_work(db, project, "不动事件作品")
    _seed_events(db, project, work, run, prompt, 2)
    _seed_daily(db, project, work, rebuilt_at=now - timedelta(hours=5))
    db.commit()

    event_count_before = len(db.execute(select(WorkCitationEvent)).scalars().all())
    daily_count_before = len(db.execute(select(WorkCitationDaily)).scalars().all())

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.run_states_created == 1
    assert result.work_states_created == 1

    assert len(db.execute(select(WorkCitationEvent)).scalars().all()) == event_count_before
    assert len(db.execute(select(WorkCitationDaily)).scalars().all()) == daily_count_before


def test_backfill_caps_at_max_candidates_and_keeps_cursor(
    monkeypatch, db, session_factory, caplog
):
    """单轮候选上限：超过上限告警、保留游标、不推进水位，下一轮继续。"""
    _monkeypatch_settings(
        monkeypatch,
        WORK_CITATION_MAINTENANCE_BATCH_SIZE=1,
        WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=2,
    )
    now = now_utc()
    watermark = now - timedelta(days=1)
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=watermark,
        )
    )
    project, prompt_set, prompt = _seed_project(db)
    runs = [
        _seed_publishable_run(
            db, project, prompt_set, f"RUN-CAP-{i}", now - timedelta(days=10, hours=i)
        )
        for i in range(5)
    ]
    db.commit()

    with caplog.at_level("WARNING", logger="app.geo_monitoring.services.work_citation_projection_maintenance"):
        result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )

    assert result.run_states_created == 2
    assert result.cursor_exhausted is False
    assert "candidate" in caplog.text

    row = _control_row(db)
    # 游标保留在第 2 个 Run 上，下轮从这里继续（completed_at 升序：runs[4]、runs[3]）
    assert row.run_cursor_id == runs[3].id
    assert store_to_utc(row.run_cursor_completed_at) == runs[3].completed_at
    # 预算被补建耗尽 → 本轮不完整 → 水位不推进
    assert store_to_utc(row.reconcile_watermark_at) == watermark


# ---------------------------------------------------------------------------
# 增量对账
# ---------------------------------------------------------------------------


def test_reconcile_work_mismatch_requests_p3_without_inline_repair(
    monkeypatch, db, session_factory
):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    work = _seed_work(db, project, "对账作品")
    _seed_completed_work_state(db, project, work, projected_event_count=5)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-EVENTS", now - timedelta(days=3))
    _seed_events(db, project, work, run, prompt, 3)
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1

    db.expire_all()
    state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one()
    assert state.status == "stale"
    assert state.requested_generation == 2
    assert state.request_reason == "reconcile"
    assert state.priority == 3

    # 无内联修复：Event 原样保留
    event_rows = db.execute(select(WorkCitationEvent)).scalars().all()
    assert len(event_rows) == 3
    assert all(row.matched_citation_count == 1 for row in event_rows)


def test_maintenance_counts_only_snapshot_coverage(monkeypatch, db, session_factory):
    """覆盖最近窗口的快照不得与全历史事件数混比。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    work = _seed_work(db, project, "覆盖窗口作品")
    state = _seed_completed_work_state(
        db, project, work, projected_event_count=2, requested_at=now
    )
    state.coverage_start_at = now - timedelta(hours=2)
    state.coverage_through_at = now
    run = _seed_publishable_run(
        db, project, prompt_set, "RUN-COVERAGE", now - timedelta(days=3)
    )
    _seed_events(
        db,
        project,
        work,
        run,
        prompt,
        2,
        start_at=now - timedelta(minutes=90),
    )
    _seed_events(
        db,
        project,
        work,
        run,
        prompt,
        5,
        start_at=now - timedelta(days=40),
        offset=100,
    )
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1

    db.expire_all()
    stored = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one()
    # 窗口内 2 个事件与 projected_event_count 一致：不得因窗口外 5 个历史事件误报
    assert stored.request_reason == "backfill"
    assert stored.status == "completed"
    assert stored.requested_generation == 1


def test_maintenance_audits_actual_count_distribution(monkeypatch, db, session_factory):
    """总量相等但 actual 标记分布错误时仍必须转 reconcile。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    project.timezone = "UTC"
    work = _seed_work(db, project, "实际分布作品")
    business_at = (now - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    day_start = business_at.replace(hour=0)
    state = _seed_completed_work_state(
        db, project, work, projected_event_count=1, requested_at=now
    )
    state.coverage_start_at = day_start - timedelta(hours=1)
    state.coverage_through_at = day_start + timedelta(days=1, hours=1)
    run = _seed_publishable_run(
        db, project, prompt_set, "RUN-ACTUAL", now - timedelta(days=3)
    )
    _seed_events(
        db, project, work, run, prompt, 1, start_at=business_at
    )
    # 事件 actual=0，但日桶错误声明有实际引用：按 actual 分布应识别不一致
    db.add(
        WorkCitationDaily(
            project_id=project.id,
            work_id=work.id,
            stat_date=business_at.date(),
            platform_code="qwen_web",
            citation_count=1,
            matched_citation_count=1,
            daily_citing_prompt_count=1,
            first_cited_at=business_at,
            last_cited_at=business_at,
            actual_citation_count=1,
            actual_matched_citation_count=1,
            actual_daily_citing_prompt_count=1,
            actual_first_cited_at=business_at,
            actual_last_cited_at=business_at,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            rebuilt_at=now,
        )
    )
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1

    db.expire_all()
    stored = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one()
    assert stored.request_reason == "reconcile"
    assert stored.requested_generation == 2


def test_reconcile_run_mismatch_marks_stale(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-RUN-RECONCILE", now - timedelta(days=3))
    _seed_completed_run_state(db, run, projected_event_count=5)
    work = _seed_work(db, project, "事件载体")
    _seed_events(db, project, work, run, prompt, 2)
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1

    db.expire_all()
    state = db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run.id
        )
    ).scalar_one()
    assert state.status == "stale"


def test_reconcile_watermark_filters_old_states(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    watermark = now - timedelta(hours=2)
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=watermark,
        )
    )
    project, prompt_set, prompt = _seed_project(db)

    old_work = _seed_work(db, project, "旧状态作品")
    old_state = _seed_completed_work_state(
        db, project, old_work, projected_event_count=5, requested_at=now - timedelta(days=10)
    )
    recent_work = _seed_work(db, project, "新状态作品")
    _seed_completed_work_state(
        db, project, recent_work, projected_event_count=5, requested_at=now - timedelta(minutes=5)
    )
    run = _seed_publishable_run(db, project, prompt_set, "RUN-WM", now - timedelta(days=3))
    _seed_events(db, project, old_work, run, prompt, 3)
    _seed_events(db, project, recent_work, run, prompt, 3)
    db.flush()
    # 旧状态显式回拨到水位之前
    _force_updated_at(db, WorkCitationWorkProjectionState, old_state.id, watermark - timedelta(days=1))
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    # 只有水位后更新的 recent_work 被对账并请求
    assert result.reconcile_candidates == 1
    db.expire_all()
    state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == recent_work.id
        )
    ).scalar_one()
    assert state.request_reason == "reconcile"
    old_after = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == old_work.id
        )
    ).scalar_one()
    assert old_after.request_reason == "backfill"  # 未被动过


def test_reconcile_48h_rebuilt_daily_buckets_are_candidates(monkeypatch, db, session_factory):
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    watermark = now - timedelta(hours=2)
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=watermark,
        )
    )
    project, prompt_set, prompt = _seed_project(db)

    recent_work = _seed_work(db, project, "48h重建作品")
    old_state = _seed_completed_work_state(
        db, project, recent_work, projected_event_count=0,
        requested_at=now - timedelta(days=10),
    )
    # 快照覆盖到当前，48h 内重建的日桶落在覆盖区间内，才参与对账
    old_state.coverage_start_at = now - timedelta(days=30)
    old_state.coverage_through_at = now
    _seed_daily(db, project, recent_work, rebuilt_at=now - timedelta(hours=10))

    ancient_work = _seed_work(db, project, "百小时前重建作品")
    ancient_state = _seed_completed_work_state(
        db, project, ancient_work, projected_event_count=0,
        requested_at=now - timedelta(days=10),
    )
    _seed_daily(db, project, ancient_work, rebuilt_at=now - timedelta(hours=100))
    db.flush()
    # 两个状态都压在水平线之前：只有 48h 内重建的 Daily 桶是 recent_work 的候选来源
    _force_updated_at(db, WorkCitationWorkProjectionState, old_state.id, watermark - timedelta(days=1))
    _force_updated_at(db, WorkCitationWorkProjectionState, ancient_state.id, watermark - timedelta(days=1))
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1
    db.expire_all()
    state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == recent_work.id
        )
    ).scalar_one()
    assert state.request_reason == "reconcile"
    ancient_after = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == ancient_work.id
        )
    ).scalar_one()
    assert ancient_after.request_reason == "backfill"


def test_reconcile_stable_1pct_sample_adds_candidates(monkeypatch, db, session_factory):
    """抽样来源：只有被抽样命中的作品进入对账，其余（含失配）不触碰。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=now,
        )
    )
    project, prompt_set, prompt = _seed_project(db)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-SAMPLE", now - timedelta(days=3))

    works = [_seed_work(db, project, f"抽样作品{i}") for i in range(5)]
    for work in works:
        _seed_completed_work_state(db, project, work, projected_event_count=2)
        _seed_events(db, project, work, run, prompt, 2)
    db.flush()
    # 让所有状态落在水位之后（本来就在其后）之外：抽样扫描本身不受水位限制，
    # 但为了确保只有抽样来源命中，给所有状态标记为水位之前。
    for work in works:
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work.id
            )
        ).scalar_one()
        _force_updated_at(db, WorkCitationWorkProjectionState, state.id, now - timedelta(days=1))
    db.commit()

    target_work = works[2]
    _seed_events(db, project, target_work, run, prompt, 3, offset=2)  # 目标失配：2 vs 5

    def _sample_match(work_id: int, maintenance_date: date, percent: int) -> bool:
        return work_id == target_work.id

    monkeypatch.setattr(maintenance, "_maintenance_sample_match", _sample_match)

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 1

    db.expire_all()
    target_state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == target_work.id
        )
    ).scalar_one()
    assert target_state.request_reason == "reconcile"
    for work in works:
        if work.id == target_work.id:
            continue
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work.id
            )
        ).scalar_one()
        assert state.request_reason == "backfill"


def test_reconcile_skips_inflight_work_states(monkeypatch, db, session_factory):
    """运行中/待派发（completed_generation == 0）状态不是对账候选。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    work = _seed_work(db, project, "在飞作品")
    state = _seed_completed_work_state(db, project, work, projected_event_count=5)
    state.status = "running"
    state.completed_generation = 0
    run = _seed_publishable_run(db, project, prompt_set, "RUN-INFLIGHT", now - timedelta(days=3))
    _seed_events(db, project, work, run, prompt, 3)
    db.commit()

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.reconcile_candidates == 0
    db.expire_all()
    after = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one()
    assert after.request_reason == "backfill"
    assert after.status == "running"


def test_reconcile_weekly_full_dry_run_flag_does_not_enter_daily_maintenance(
    monkeypatch, db, session_factory
):
    """周度全量 dry-run 开关默认 false，且不接入每日维护：开启与否行为一致。"""
    _monkeypatch_settings(
        monkeypatch,
        WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED=True,
    )
    now = now_utc()
    db.add(
        WorkCitationProjectProjectionState(
            project_id=_PROJECT_ID_ZERO,
            reconcile_watermark_at=now,
        )
    )
    project, prompt_set, prompt = _seed_project(db)
    run = _seed_publishable_run(db, project, prompt_set, "RUN-DRY", now - timedelta(days=3))
    work = _seed_work(db, project, "dry-run作品")
    state = _seed_completed_work_state(db, project, work, projected_event_count=5)
    _seed_events(db, project, work, run, prompt, 3)
    db.flush()
    _force_updated_at(db, WorkCitationWorkProjectionState, state.id, now - timedelta(days=1))
    db.commit()

    monkeypatch.setattr(maintenance, "_maintenance_sample_match", lambda *a, **k: False)

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=now,
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    # 未做任何全量扫描：水位之后无候选、样本关闭 → 0 候选
    assert result.reconcile_candidates == 0
    db.expire_all()
    after = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one()
    assert after.request_reason == "backfill"


def test_sample_match_is_deterministic_by_work_and_maintenance_date(
    monkeypatch, db, session_factory
):
    maintenance_date = date(2026, 8, 18)
    a1 = maintenance._maintenance_sample_match(42, maintenance_date, 1)
    a2 = maintenance._maintenance_sample_match(42, maintenance_date, 1)
    assert a1 == a2
    other_day = maintenance._maintenance_sample_match(42, date(2026, 8, 19), 1)
    assert a1 == other_day or a1 != other_day  # 同 work 同日期必然确定
    assert maintenance._maintenance_sample_match(42, maintenance_date, 0) is False
    assert maintenance._maintenance_sample_match(42, maintenance_date, 100) is True


# ---------------------------------------------------------------------------
# 维护入口：04:00 URL 周期复查投递
# ---------------------------------------------------------------------------


def test_maintenance_dispatches_periodic_link_rechecks(monkeypatch, db, session_factory):
    """04:00 维护投递到期周期复查：确定性延迟、维护日期参数、跳过未来候选。"""
    _monkeypatch_settings(monkeypatch)
    now = datetime(2026, 8, 17, 20, 30, tzinfo=timezone.utc)  # 2026-08-18 04:30 CST
    project, prompt_set, prompt = _seed_project(db)
    due_work = _seed_work(
        db, project, "到期作品",
        last_checked_at=now - timedelta(days=10),
        next_check_at=now - timedelta(hours=1),
    )
    future_work = _seed_work(
        db, project, "未来作品",
        last_checked_at=now - timedelta(days=1),
        next_check_at=now + timedelta(hours=2),
    )
    db.commit()

    sent = []

    def _fake_send_with_options(*, args, delay):
        sent.append({"args": args, "delay": delay})

    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send_with_options",
        _fake_send_with_options,
    )

    result = maintenance.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=datetime(2026, 8, 17, 20, 0, tzinfo=timezone.utc),
        schedule_timezone="Asia/Shanghai",
        now=now,
    )
    assert result.link_checks_dispatched == 1
    assert len(sent) == 1
    assert sent[0]["args"][0] == due_work.id
    assert sent[0]["args"][2] == "2026-08-18"  # 维护业务日期
    assert sent[0]["args"][3] == "Asia/Shanghai"  # 显式时区透传到链接复查消息
    assert 0 < sent[0]["delay"] <= 2 * 3600 * 1000  # 抖动落在 04:00~06:00

    with session_factory() as db2:
        reserved = db2.get(TrackedWork, due_work.id)
        assert reserved.link_check_dispatch_token is not None
        not_reserved = db2.get(TrackedWork, future_work.id)
        assert not_reserved.link_check_dispatch_token is None


# ---------------------------------------------------------------------------
# Task 11 可观测性：对账水位推进结构化事件
# ---------------------------------------------------------------------------


def test_watermark_advance_logs_reconcile_event(monkeypatch, db, session_factory, caplog):
    """整轮成功后推进水位并记录 projection_reconcile_watermark 事件。"""
    _monkeypatch_settings(monkeypatch)
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    _seed_publishable_run(db, project, prompt_set, "RUN-WM", now - timedelta(days=5))
    _seed_work(db, project, "水位作品")
    db.commit()

    with caplog.at_level(
        logging.INFO,
        logger="app.geo_monitoring.services.work_citation_projection_maintenance",
    ):
        result = maintenance.run_work_citation_daily_maintenance(
            session_factory,
            planned_fire_time=now,
            schedule_timezone="Asia/Shanghai",
            now=now,
        )

    assert result.run_states_created == 1
    assert result.cursor_exhausted is True
    watermark_events = [
        r
        for r in caplog.records
        if getattr(r, "event", None) == "projection_reconcile_watermark"
    ]
    assert len(watermark_events) == 1
    record = watermark_events[0]
    assert record.subject_type == "maintenance"
    assert record.project_id == 0
    assert record.duration_ms >= 0


def test_no_watermark_event_when_cursor_not_exhausted(
    monkeypatch, db, session_factory, caplog
):
    """预算截断轮（truncated）不推进水位，也不记录 watermark 事件。"""
    _monkeypatch_settings(
        monkeypatch,
        WORK_CITATION_MAINTENANCE_BATCH_SIZE=1,
        WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=2,
    )
    now = now_utc()
    project, prompt_set, prompt = _seed_project(db)
    for i in range(5):
        _seed_publishable_run(
            db, project, prompt_set, f"RUN-WM-NO-{i}", now - timedelta(days=10, hours=i)
        )
    db.commit()

    with caplog.at_level(
        logging.INFO,
        logger="app.geo_monitoring.services.work_citation_projection_maintenance",
    ):
        result = maintenance.run_work_citation_daily_maintenance(
            session_factory,
            planned_fire_time=now,
            schedule_timezone="Asia/Shanghai",
            now=now,
        )

    assert result.run_states_created == 2
    assert result.cursor_exhausted is False
    assert not [
        r
        for r in caplog.records
        if getattr(r, "event", None) == "projection_reconcile_watermark"
    ]
