"""作品引用投影 Actor 与状态机测试。

约定（与 worker/state/dispatch 测试一致）：服务内部使用
``synchronize_session=False`` 的条件 UPDATE 改写状态行，断言前统一用新会话读取
或 ``expire_all()``；SQLite 回读的 datetime 为 naive，比较前经 ``store_to_utc``
归一化到 aware UTC。

覆盖（Task 5）：Work Actor 的 dispatched→running 认领（执行租约 + attempt）、
重复消息 no-op、交付失败不消耗尝试、执行租约回收恢复、superseded 不覆盖新一代、
成功/失败/superseded 恰好一次即时补位；Run Actor 的 P0 barrier 入口复核、
计算期间续租、token CAS 释放与旧 token 不触碰新屏障。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, update

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_projection import (
    claim_run_projection,
    execute_run_projection,
    execute_work_projection,
    mark_run_projection_pending,
    mark_run_projection_stale,
)
from app.geo_monitoring.services.work_citation_projection_dispatch import (
    dispatch_available_projection_tasks,
)
from app.geo_monitoring.services.work_citation_projection_state import (
    bump_project_source_generation,
    claim_work_execution,
    request_work_projection,
)

# 造数固定在 2026-08-10；作品投影窗口自 requested_at 起回看
# WORK_CITATION_WORK_BACKFILL_DAYS（30 天），断言投影事件的用例需冻结请求时刻。
REQUESTED_AT = datetime(2026, 8, 11, tzinfo=timezone.utc)

_DEFAULT_SETTINGS = {
    "WORK_CITATION_PROJECTION_ENABLED": True,
    "WORK_CITATION_PROJECTION_BATCH_SIZE": 100,
    "WORK_CITATION_PROJECTION_MAX_IN_FLIGHT": 8,
    "WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS": 7,
    "WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS": 1,
    "WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED": True,
    "WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS": 120,
    "WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS": 360,
    "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS": 360,
    "WORK_CITATION_PROJECTION_MAX_ATTEMPTS": 4,
    "WORK_CITATION_PROJECTION_BACKFILL_DAYS": 180,
    "WORK_CITATION_WORK_BACKFILL_DAYS": 30,
    "WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS": 120,
    "parsed_work_citation_projection_retry_delays": lambda: [30, 120, 300],
}


def _install_settings(monkeypatch, **overrides) -> SimpleNamespace:
    values = dict(_DEFAULT_SETTINGS)
    values.update(overrides)
    settings = SimpleNamespace(**values)
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    return settings


def _make_run(db, *, status: str = "completed", completed_at=None) -> MonitorRun:
    project = MonitorProject(project_name="状态机项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="问题",
    )
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no=f"RUN-STATE-{status}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status=status,
        collection_status=status,
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.commit()
    return run


def _seed_work_scenario(db) -> dict:
    """项目 + 可发布 Run + 作品（两条别名）+ 两个命中引用的 Observation。"""
    project = MonitorProject(
        project_name="Actor投影项目", status="active", timezone="Asia/Shanghai"
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="问题集",
        version_no="v1",
        status="active",
        prompt_count=2,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个作品更好？",
        enabled=True,
    )
    prompt2 = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p2",
        prompt_text="作品讲了什么？",
        enabled=True,
    )
    db.add_all([prompt, prompt2])
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问网页",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-ACTOR",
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
        completed_at=datetime(2026, 8, 10, 18, 30, 0),
        finished_at=datetime(2026, 8, 10, 18, 30, 0),
    )
    db.add(run)
    db.flush()

    key_a = build_citation_url_match_key("https://example.com/articles/a")
    key_b = build_citation_url_match_key("https://example.com/articles/b")
    assert key_a is not None and key_b is not None
    work = TrackedWork(
        project_id=project.id,
        title="测试文章",
        source_url=key_a.normalized_url,
        normalized_url=key_a.normalized_url,
        url_match_version=key_a.version,
        url_match_hash=key_a.sha256,
        normalized_domain="example.com",
    )
    db.add(work)
    db.flush()
    db.add_all(
        [
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="submitted",
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
                url_match_version=key_a.version,
                url_match_hash=key_a.sha256,
                discovered_at=datetime(2026, 8, 1),
            ),
            TrackedWorkUrlAlias(
                project_id=project.id,
                work_id=work.id,
                alias_type="canonical",
                url=key_b.normalized_url,
                normalized_url=key_b.normalized_url,
                url_match_version=key_b.version,
                url_match_hash=key_b.sha256,
                discovered_at=datetime(2026, 8, 1),
            ),
        ]
    )
    db.flush()

    obs1 = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=datetime(2026, 8, 10, 10, 0, 0),
    )
    obs2 = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt2.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=datetime(2026, 8, 10, 11, 0, 0),
    )
    db.add_all([obs1, obs2])
    db.flush()
    db.add_all(
        [
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=1,
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
                url_match_version=key_a.version,
                url_match_hash=key_a.sha256,
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs1.id,
                citation_no=2,
                url=key_b.normalized_url,
                normalized_url=key_b.normalized_url,
                url_match_version=key_b.version,
                url_match_hash=key_b.sha256,
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs2.id,
                citation_no=1,
                url=key_a.normalized_url,
                normalized_url=key_a.normalized_url,
                url_match_version=key_a.version,
                url_match_hash=key_a.sha256,
                is_citation=True,
            ),
        ]
    )
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "work_id": work.id}


def _state(db, run_id: int) -> WorkCitationProjectionState | None:
    db.expire_all()
    return db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run_id
        )
    ).scalar_one_or_none()


def _work_state(db, work_id: int) -> WorkCitationWorkProjectionState | None:
    db.expire_all()
    return db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work_id
        )
    ).scalar_one_or_none()


def _request_and_dispatch(
    db,
    work_id: int,
    token: str,
    *,
    reason: str = "alias_changed",
    operation: str = "rebuild",
    priority: int = 2,
    lease_seconds: int = 119,
    requested_at: datetime | None = None,
) -> None:
    """请求新一代并模拟 Dispatcher 派发（dispatched + token + 交付租约）。

    ``requested_at`` 冻结投影回看窗口起点；断言投影事件的用例必须显式传入，
    否则窗口按当前时刻滚动，会随造数的固定日期过期而失配。
    """
    db.expire_all()
    work = db.execute(
        select(TrackedWork).where(TrackedWork.id == work_id)
    ).scalar_one()
    request_work_projection(
        db,
        work,
        reason=reason,
        operation=operation,
        priority=priority,
        requested_at=requested_at,
    )
    db.commit()
    db.execute(
        update(WorkCitationWorkProjectionState)
        .where(WorkCitationWorkProjectionState.work_id == work_id)
        .values(
            status="dispatched",
            dispatch_token=token,
            lease_until=now_utc() + timedelta(seconds=lease_seconds),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _prepare_run_claim(db, run_id: int, token: str) -> None:
    """模拟 Scheduler 预留：pending → running + token + 交付租约。"""
    db.expire_all()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one()
    mark_run_projection_pending(db, run)
    db.commit()
    assert claim_run_projection(db, run_id, token) is True
    db.commit()


def _prepare_run_dispatched(
    db,
    run_id: int,
    token: str,
    *,
    lease_seconds: int = 119,
    status: str = "dispatched",
    processed_at=None,
) -> None:
    """直接构造 RunState 派发态（模拟 Task 4 Dispatcher 的 dispatched + token + 交付租约）。

    生产路径中 Run 由 Dispatcher 认领到 ``dispatched``（120 秒交付租约、不消耗
    执行尝试），Actor 执行认领走 dispatched→running token CAS；本 helper 直接写
    状态行，绕过 legacy ``claim_run_projection`` 的 running 预留路径。
    """
    db.expire_all()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one()
    mark_run_projection_pending(db, run)
    db.commit()
    db.execute(
        update(WorkCitationProjectionState)
        .where(WorkCitationProjectionState.run_id == run_id)
        .values(
            status=status,
            dispatch_token=token,
            lease_until=now_utc() + timedelta(seconds=lease_seconds),
            processed_at=processed_at,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _establish_barrier(
    db, project_id: int, run_id: int, token: str, *, lease_seconds: int = 360
) -> None:
    """建立 P0 项目屏障（模拟 Dispatcher 排空期建立 + token 租约）。"""
    db.expire_all()
    row = db.execute(
        select(WorkCitationProjectProjectionState).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    if row is None:
        row = WorkCitationProjectProjectionState(project_id=project_id)
        db.add(row)
    row.run_barrier_active = True
    row.run_barrier_run_state_id = run_id
    row.run_barrier_token = token
    row.run_barrier_lease_until = now_utc() + timedelta(seconds=lease_seconds)
    db.commit()


def _barrier_row(db, project_id: int) -> WorkCitationProjectProjectionState:
    return db.execute(
        select(WorkCitationProjectProjectionState).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one()


def _spy_kick(monkeypatch) -> list:
    """把即时补位替换为计数器；返回 (calls, factory) 列表。"""
    calls: list = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch"
        ".kick_work_citation_projection_dispatch",
        lambda factory=None: calls.append(factory),
    )
    return calls


# ---------------------------------------------------------------------------
# Run 状态机（沿用既有断言）
# ---------------------------------------------------------------------------


def test_mark_pending_creates_state(db) -> None:
    run = _make_run(db)

    state = mark_run_projection_pending(db, run)
    db.commit()

    assert state.id is not None
    assert state.status == "pending"
    assert state.attempt_count == 0


def test_mark_pending_resets_completed_state(db) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()
    state = _state(db, run.id)
    state.status = "completed"
    state.processed_at = datetime(2026, 8, 10, 10, 0, 0)
    db.commit()

    mark_run_projection_pending(db, run)
    db.commit()

    assert _state(db, run.id).status == "pending"


def test_mark_stale_only_flips_completed(db) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    state = _state(db, run.id)
    state.status = "completed"
    db.commit()

    mark_run_projection_stale(db, run.id)
    db.commit()

    assert _state(db, run.id).status == "stale"


def test_mark_stale_ignores_missing_state(db) -> None:
    run = _make_run(db)

    mark_run_projection_stale(db, run.id)
    db.commit()

    assert _state(db, run.id) is None


def test_claim_pending_to_running(db) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()

    assert claim_run_projection(db, run.id, "tok-1") is True
    db.commit()

    state = _state(db, run.id)
    assert state.status == "running"
    assert state.dispatch_token == "tok-1"
    assert state.attempt_count == 1
    assert state.lease_until is not None


def test_claim_running_with_token_mismatch_is_noop(db) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()

    assert claim_run_projection(db, run.id, "tok-2") is False
    db.commit()

    assert _state(db, run.id).dispatch_token == "tok-1"


def test_claim_expired_running_is_reclaimable(db, monkeypatch) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()
    state = _state(db, run.id)
    state.lease_until = datetime(2026, 1, 1, 0, 0, 0)
    db.commit()

    assert claim_run_projection(db, run.id, "tok-2") is True
    db.commit()
    db.expire_all()

    state = _state(db, run.id)
    assert state.dispatch_token == "tok-2"
    assert state.attempt_count == 2


def test_claim_failed_below_max_attempts_is_retryable(db, monkeypatch) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()
    state = _state(db, run.id)
    state.status = "failed"
    state.attempt_count = 2
    state.lease_until = None
    db.commit()

    assert claim_run_projection(db, run.id, "tok-3") is True
    db.commit()
    db.expire_all()

    assert _state(db, run.id).status == "running"
    assert _state(db, run.id).attempt_count == 3


def test_claim_failed_at_max_attempts_is_not_retryable(db, monkeypatch) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()
    state = _state(db, run.id)
    state.status = "failed"
    state.attempt_count = 5
    state.lease_until = None
    db.commit()

    assert claim_run_projection(db, run.id, "tok-9") is False
    db.commit()

    assert _state(db, run.id).status == "failed"


def test_claim_stale_is_not_claimable(db) -> None:
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    state = _state(db, run.id)
    state.status = "stale"
    db.commit()

    assert claim_run_projection(db, run.id, "tok-1") is False


def test_claim_missing_state_is_false(db) -> None:
    run = _make_run(db)

    assert claim_run_projection(db, run.id, "tok-1") is False


def test_claim_is_atomic_single_row_update(db, monkeypatch):
    """P1 回归：认领必须是单条条件 UPDATE，令牌不匹配时对已 running 行不再覆盖。"""
    run = _make_run(db)
    mark_run_projection_pending(db, run)
    db.commit()
    claim_run_projection(db, run.id, "tok-1")
    db.commit()

    # 同 Run 再次用不同 token 认领（未过期 running）：原子 UPDATE 命中 0 行
    assert claim_run_projection(db, run.id, "tok-2") is False
    db.commit()
    db.expire_all()

    state = _state(db, run.id)
    assert state.dispatch_token == "tok-1"
    assert state.attempt_count == 1


def test_same_token_duplicate_actor_message_runs_once(db, session_factory, monkeypatch):
    """P1 回归：同 token 的重复 Actor 消息只执行一次重建。"""
    from app.core.timezone import now_utc

    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()
    with session_factory() as s:
        assert claim_run_projection(s, run.id, "tok-dup") is True
        s.commit()

    # 第二个会话模拟并发消费同一 token 的重复消息，必须 no-op
    with session_factory() as s:
        from app.geo_monitoring.services.work_citation_projection import (
            claim_run_execution,
        )

        first = claim_run_execution(s, run.id, "tok-dup")
        s.commit()
        second = claim_run_execution(s, run.id, "tok-dup")
        s.commit()

    assert first is True
    assert second is False


# ---------------------------------------------------------------------------
# Run Actor：P0 barrier 复核、续租与释放
# ---------------------------------------------------------------------------


def test_scheduler_reservation_then_actor_executes_and_completes(
    db, session_factory
):
    """P0 回归：Scheduler 预留 running+token 并建立 barrier 后，Actor 必须完成投影。"""
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()

    # Scheduler 预留：pending -> running + token
    token = "scheduler-token"
    with session_factory() as s:
        assert claim_run_projection(s, run.id, token) is True
        s.commit()
    _establish_barrier(db, run.project_id, run.id, token)

    # Actor 收到同 token 消息：必须实际执行投影（无引用事实时事件数为 0）
    execute_run_projection(run.id, token, session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, run.id)
        assert state.status == "completed"
        assert state.dispatch_token == token
        assert state.lease_until is None
        # 完成后必须解除同一 token 的屏障
        barrier = _barrier_row(s, run.project_id)
        assert barrier.run_barrier_active is False
        assert barrier.run_barrier_token is None


def test_actor_with_mismatched_token_is_noop(db, session_factory):
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()
    with session_factory() as s:
        assert claim_run_projection(s, run.id, "scheduler-token") is True
        s.commit()
    _establish_barrier(db, run.project_id, run.id, "scheduler-token")

    # 令牌不匹配：执行认领失败，不执行、不改状态、不解除屏障
    execute_run_projection(run.id, "wrong-token", session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, run.id)
        assert state.status == "running"
        assert state.dispatch_token == "scheduler-token"
        barrier = _barrier_row(s, run.project_id)
        assert barrier.run_barrier_token == "scheduler-token"


def test_run_actor_revalidation_wrong_barrier_token_skips_compute(
    db, session_factory, monkeypatch
):
    """入口复核：屏障已被新 token 接管时不得进入锁外计算。"""
    seeded = _seed_work_scenario(db)
    _prepare_run_claim(db, seeded["run_id"], "run-tok")
    _establish_barrier(db, seeded["project_id"], seeded["run_id"], "new-barrier-tok")

    from app.geo_monitoring.services import work_citation_projection as svc

    called = {"n": 0}
    monkeypatch.setattr(
        svc,
        "replace_run_projection_claim",
        lambda *args, **kwargs: called.__setitem__("n", called["n"] + 1),
    )
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(seeded["run_id"], "run-tok", session_factory=session_factory)

    assert called["n"] == 0
    with session_factory() as s:
        state = _state(s, seeded["run_id"])
        assert state.status == "running"
        assert state.dispatch_token == "run-tok"
    assert len(kicks) == 1


def test_run_actor_revalidation_active_same_project_works_skips_compute(
    db, session_factory, monkeypatch
):
    """入口复核：同项目存在在飞 Works 时不得进入锁外计算（交由 Dispatcher 重新排空）。"""
    seeded = _seed_work_scenario(db)
    _prepare_run_claim(db, seeded["run_id"], "run-tok")
    _establish_barrier(db, seeded["project_id"], seeded["run_id"], "run-tok")
    with session_factory() as s:
        s.add(
            WorkCitationWorkProjectionState(
                project_id=seeded["project_id"],
                work_id=seeded["work_id"],
                operation="rebuild",
                request_reason="new_work",
                priority=1,
                status="dispatched",
                requested_generation=1,
                completed_generation=0,
                window_start_at=now_utc() - timedelta(days=30),
                requested_at=now_utc(),
                projection_version=1,
                dispatch_not_before=now_utc(),
                dispatch_token="work-tok",
                lease_until=now_utc() + timedelta(seconds=120),
            )
        )
        s.commit()

    from app.geo_monitoring.services import work_citation_projection as svc

    called = {"n": 0}
    monkeypatch.setattr(
        svc,
        "replace_run_projection_claim",
        lambda *args, **kwargs: called.__setitem__("n", called["n"] + 1),
    )
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(seeded["run_id"], "run-tok", session_factory=session_factory)

    assert called["n"] == 0
    with session_factory() as s:
        state = _state(s, seeded["run_id"])
        assert state.status == "running"
        assert state.dispatch_token == "run-tok"
    assert len(kicks) == 1


def test_run_actor_renews_barrier_during_compute_and_releases_on_completion(
    db, session_factory, monkeypatch
):
    """计算期间按固定间隔续租（进入计算前 + 最终写入前），完成后 token CAS 释放。"""
    seeded = _seed_work_scenario(db)
    token = "run-tok"
    _prepare_run_claim(db, seeded["run_id"], token)
    _establish_barrier(db, seeded["project_id"], seeded["run_id"], token, lease_seconds=120)

    from app.geo_monitoring.services import work_citation_projection as svc

    real = svc.replace_run_projection_claim
    observed = {}

    def _fake(factory, run_id_, token_, source_generation, *, renew_barrier=None):
        with session_factory() as s:
            observed["at_entry"] = store_to_utc(
                _barrier_row(s, seeded["project_id"]).run_barrier_lease_until
            )
        assert renew_barrier is not None
        renew_barrier()  # 暂存完成后、最终写入前的续租
        with session_factory() as s:
            observed["before_write"] = store_to_utc(
                _barrier_row(s, seeded["project_id"]).run_barrier_lease_until
            )
        return real(factory, run_id_, token_, source_generation, renew_barrier=renew_barrier)

    monkeypatch.setattr(svc, "replace_run_projection_claim", _fake)
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(seeded["run_id"], token, session_factory=session_factory)

    assert observed["at_entry"] > now_utc() + timedelta(seconds=60)
    assert observed["before_write"] > observed["at_entry"]
    with session_factory() as s:
        state = _state(s, seeded["run_id"])
        assert state.status == "completed"
        barrier = _barrier_row(s, seeded["project_id"])
        assert barrier.run_barrier_active is False
        assert barrier.run_barrier_run_state_id is None
        assert barrier.run_barrier_token is None
    assert len(kicks) == 1


def test_run_actor_old_token_does_not_touch_new_barrier(db, session_factory, monkeypatch):
    """屏障已被新 token 接管后，旧 Actor 完成时不得解除或改写新屏障。"""
    seeded = _seed_work_scenario(db)
    token = "old-tok"
    _prepare_run_claim(db, seeded["run_id"], token)
    _establish_barrier(db, seeded["project_id"], seeded["run_id"], token)

    from app.geo_monitoring.services import work_citation_projection as svc

    real = svc.replace_run_projection_claim

    def _fake(factory, run_id_, token_, source_generation, *, renew_barrier=None):
        # 入口复核通过后、计算期间屏障被新一代接管（新 token）
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectProjectionState)
                .where(
                    WorkCitationProjectProjectionState.project_id
                    == seeded["project_id"]
                )
                .values(
                    run_barrier_token="new-tok",
                    run_barrier_lease_until=now_utc() + timedelta(seconds=360),
                )
                .execution_options(synchronize_session=False)
            )
            s.commit()
        return real(factory, run_id_, token_, source_generation, renew_barrier=renew_barrier)

    monkeypatch.setattr(svc, "replace_run_projection_claim", _fake)
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(seeded["run_id"], token, session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, seeded["run_id"])
        assert state.status == "completed"
        barrier = _barrier_row(s, seeded["project_id"])
        assert barrier.run_barrier_active is True
        assert barrier.run_barrier_run_state_id == seeded["run_id"]
        assert barrier.run_barrier_token == "new-tok"
    assert len(kicks) == 1


def test_run_actor_failure_records_error_and_releases_barrier(
    db, session_factory, monkeypatch
):
    """缺失 Run completed_at：失败记录稳定错误码，且仍解除同一 token 的屏障。"""
    run = _make_run(db, status="completed", completed_at=None)
    mark_run_projection_pending(db, run)
    db.commit()
    token = "run-tok"
    with session_factory() as s:
        assert claim_run_projection(s, run.id, token) is True
        s.commit()
    _establish_barrier(db, run.project_id, run.id, token)

    kicks = _spy_kick(monkeypatch)

    execute_run_projection(run.id, token, session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, run.id)
        assert state.status == "failed"
        assert state.error_code == "projection_missing_run_completed_at"
        assert state.lease_until is None
        barrier = _barrier_row(s, run.project_id)
        assert barrier.run_barrier_active is False
        assert barrier.run_barrier_token is None
    assert len(kicks) == 1


def test_run_actor_superseded_during_compute_does_not_clobber_state(
    db, session_factory, monkeypatch
):
    """计算期间被新 token 重新派发：失败记录 CAS 不命中，新派发状态不被覆盖。"""
    seeded = _seed_work_scenario(db)
    token = "old-run-tok"
    _prepare_run_claim(db, seeded["run_id"], token)
    _establish_barrier(db, seeded["project_id"], seeded["run_id"], token)

    from app.geo_monitoring.services import work_citation_projection as svc

    real = svc.replace_run_projection_claim

    def _fake(factory, run_id_, token_, source_generation, *, renew_barrier=None):
        # 计算期间调度器以新 token 重新派发
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == run_id_)
                .values(
                    status="dispatched",
                    dispatch_token="new-run-tok",
                    lease_until=now_utc() + timedelta(seconds=120),
                    processed_at=None,
                )
                .execution_options(synchronize_session=False)
            )
            s.commit()
        return real(factory, run_id_, token_, source_generation, renew_barrier=renew_barrier)

    monkeypatch.setattr(svc, "replace_run_projection_claim", _fake)
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(seeded["run_id"], token, session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, seeded["run_id"])
        assert state.status == "dispatched"
        assert state.dispatch_token == "new-run-tok"
        assert state.error_code is None
    assert len(kicks) == 1


def test_run_actor_dispatched_claim_branch_dual_lease_semantics(
    db, session_factory, monkeypatch
):
    """生产派发态（dispatched）执行认领：CAS 递增 attempt + 重复消息 no-op + 交付租约过期不消耗尝试。

    评审修复：既有 Run Actor 测试全部经 ``_prepare_run_claim``（legacy
    ``claim_run_projection`` → running 预留）构造，``claim_run_execution`` 的
    dispatched→running 分支——生产唯一可达分支——缺少覆盖；本测试直接构造
    ``status='dispatched' + token + 未来交付租约`` 后调用 ``execute_run_projection``。
    """
    from app.geo_monitoring.services import work_citation_projection as svc

    seeded = _seed_work_scenario(db)
    run_id = seeded["run_id"]
    project_id = seeded["project_id"]
    token = "run-disp-tok"

    real = svc.replace_run_projection_claim
    compute_calls = {"n": 0}
    observed = {}

    def _spy(factory, run_id_, token_, source_generation, *, renew_barrier=None):
        compute_calls["n"] += 1
        with session_factory() as s:
            state = _state(s, run_id_)
            observed["status"] = state.status
            observed["attempt"] = state.attempt_count
            observed["lease"] = store_to_utc(state.lease_until)
        return real(factory, run_id_, token_, source_generation, renew_barrier=renew_barrier)

    monkeypatch.setattr(svc, "replace_run_projection_claim", _spy)
    kicks = _spy_kick(monkeypatch)

    # 阶段 1：dispatched→running token CAS 才递增 attempt 并重置 360 秒执行租约
    _prepare_run_dispatched(db, run_id, token, lease_seconds=119)
    _establish_barrier(db, project_id, run_id, token)
    execute_run_projection(run_id, token, session_factory=session_factory)

    assert compute_calls["n"] == 1
    assert observed["status"] == "running"
    assert observed["attempt"] == 1
    # 执行租约从认领时刻起算完整 360 秒（交付租约 119 秒内到达不侵蚀执行租约）
    assert observed["lease"] > now_utc() + timedelta(seconds=300)
    with session_factory() as s:
        state = _state(s, run_id)
        assert state.status == "completed"
        assert state.attempt_count == 1
        assert state.lease_until is None

    # 阶段 2：首执行在飞（running + processed_at 非空 + 同 token）时重复消息 no-op
    _establish_barrier(db, project_id, run_id, token)
    _prepare_run_dispatched(
        db,
        run_id,
        token,
        status="running",
        processed_at=now_utc(),
        lease_seconds=360,
    )
    execute_run_projection(run_id, token, session_factory=session_factory)

    assert compute_calls["n"] == 1
    with session_factory() as s:
        state = _state(s, run_id)
        assert state.status == "running"
        assert state.attempt_count == 1

    # 阶段 3：交付租约过期（消息迟到）时执行认领失败、不消耗尝试、不进入计算
    _establish_barrier(db, project_id, run_id, token)
    _prepare_run_dispatched(db, run_id, token, lease_seconds=-1)
    execute_run_projection(run_id, token, session_factory=session_factory)

    assert compute_calls["n"] == 1
    with session_factory() as s:
        state = _state(s, run_id)
        assert state.status == "dispatched"
        assert state.dispatch_token == token
        assert state.attempt_count == 1
    # 每次消息终结（含 no-op）都恰好补位一次
    assert len(kicks) == 3


# ---------------------------------------------------------------------------
# Work Actor：双租约认领、重复消息、失败与补位
# ---------------------------------------------------------------------------


def test_work_actor_claim_starts_execution_lease_and_increments_attempt(
    db, session_factory, monkeypatch
):
    """dispatched→running CAS 才启动 360 秒执行租约并递增 attempt（Broker 等待不侵蚀租约）。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(
        db,
        seeded["work_id"],
        "tok-lease",
        lease_seconds=119,
        requested_at=REQUESTED_AT,
    )

    from app.geo_monitoring.services import work_citation_projection as svc

    real = svc.replace_work_projection_claim
    observed = {}

    def _spy(factory, claim):
        with session_factory() as s:
            state = s.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id == claim.work_id
                )
            ).scalar_one()
            observed["status"] = state.status
            observed["attempt"] = state.attempt_count
            observed["lease"] = store_to_utc(state.lease_until)
        return real(factory, claim)

    monkeypatch.setattr(svc, "replace_work_projection_claim", _spy)
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-lease", session_factory=session_factory)

    assert observed["status"] == "running"
    assert observed["attempt"] == 1
    # 租约从认领时刻起算完整 360 秒（交付租约 119 秒内到达也不侵蚀执行租约）
    assert observed["lease"] > now_utc() + timedelta(seconds=300)
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "completed"
        assert state.completed_generation == 1
        assert state.projected_event_count == 2
    assert len(kicks) == 1


def test_work_actor_duplicate_message_is_noop(db, session_factory, monkeypatch):
    """同 token 重复消息：第二次认领 CAS 失败，不重复计算、不重复消耗尝试。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-dup")

    from app.geo_monitoring.services import work_citation_projection as svc

    real = svc.replace_work_projection_claim
    calls = {"n": 0}

    def _spy(factory, claim):
        calls["n"] += 1
        return real(factory, claim)

    monkeypatch.setattr(svc, "replace_work_projection_claim", _spy)
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-dup", session_factory=session_factory)
    execute_work_projection(seeded["work_id"], 1, "tok-dup", session_factory=session_factory)

    assert calls["n"] == 1
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "completed"
        assert state.attempt_count == 1
    # 每次消息终结（含 no-op）都触发一次补位
    assert len(kicks) == 2


def test_work_actor_expired_delivery_lease_consumes_no_attempt(
    db, session_factory, monkeypatch
):
    """交付租约过期（消息迟到）：不消耗执行尝试，不进入计算，仍补位一次。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-late", lease_seconds=-1)

    from app.geo_monitoring.services import work_citation_projection as svc

    called = {"n": 0}
    monkeypatch.setattr(
        svc,
        "replace_work_projection_claim",
        lambda *args, **kwargs: called.__setitem__("n", called["n"] + 1),
    )
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-late", session_factory=session_factory)

    assert called["n"] == 0
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "dispatched"
        assert state.dispatch_token == "tok-late"
        assert state.attempt_count == 0
    assert len(kicks) == 1


def test_work_actor_source_generation_changed_records_failed(
    db, session_factory, monkeypatch
):
    """项目来源代数在「执行认领之后、交换复核之前」演进：暂存丢弃并记录稳定错误码。

    修复轮 4/5 重写（分支回归）：旧场景在 claim 之前 bump —— claim 冻结的
    ``source_generation`` 是已演进后的值，交换复核与快照无差异，作品合法完成
    （旧测试断言 failed 是在断言 9ef85b9 修复前的恒真值缺陷行为）。正确语义
    与 PG 暂存丢弃契约（``lock_tracked_works`` 钩子）同构：bump 必须发生在
    claim 之后、TX2 交换复核之前，交换复核才会检测到来源代数变化。
    """
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-sg")
    project_id = seeded["project_id"]

    from app.geo_monitoring.services import work_citation_projection as svc

    orig_lock = svc.lock_tracked_works
    observed = {}

    def _bump_source_then_lock(lock_db, pid, work_ids):
        # hook 位于 TX2 行锁前：此刻 claim 已完成（running），项目来源代数
        # 仍是 claim 冻结的旧值（项目状态行尚未创建，读作 0）
        observed["claimed_status"] = lock_db.execute(
            select(WorkCitationWorkProjectionState.status).where(
                WorkCitationWorkProjectionState.work_id == seeded["work_id"]
            )
        ).scalar_one()
        observed["pre_bump_source_generation"] = lock_db.execute(
            select(WorkCitationProjectProjectionState.source_generation).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one_or_none()
        with session_factory() as bump_db:
            bump_project_source_generation(bump_db, project_id)
            bump_db.commit()
        return orig_lock(lock_db, pid, work_ids)

    monkeypatch.setattr(svc, "lock_tracked_works", _bump_source_then_lock)
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-sg", session_factory=session_factory)

    # 排序证明：bump 严格发生在 claim（running）之后、交换复核之前
    assert observed["claimed_status"] == "running"
    assert observed["pre_bump_source_generation"] in (None, 0)
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "failed"
        assert state.error_code == "projection_source_generation_changed"
        assert state.attempt_count == 1
        assert state.lease_until is None
        assert state.next_retry_at is not None
    assert len(kicks) == 1


def test_work_actor_generation_superseded_does_not_clobber_state(
    db, session_factory, monkeypatch
):
    """旧代消息迟到：新一代请求已清空 token，认领失败且不得覆盖新一代状态。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-g1")
    # 新一代请求：代数递增、token 清空
    db.expire_all()
    work = db.execute(
        select(TrackedWork).where(TrackedWork.id == seeded["work_id"])
    ).scalar_one()
    request_work_projection(
        db, work, reason="alias_changed", operation="rebuild", priority=2
    )
    db.commit()

    from app.geo_monitoring.services import work_citation_projection as svc

    called = {"n": 0}
    monkeypatch.setattr(
        svc,
        "replace_work_projection_claim",
        lambda *args, **kwargs: called.__setitem__("n", called["n"] + 1),
    )
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-g1", session_factory=session_factory)

    assert called["n"] == 0
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.requested_generation == 2
        assert state.status in ("pending", "stale")
        assert state.dispatch_token is None
        assert state.attempt_count == 0
        assert state.error_code is None
    assert len(kicks) == 1


def test_work_actor_killed_before_commit_recovered_via_execution_lease(
    db, session_factory, monkeypatch
):
    """Actor 认领后提交前被终止：执行租约到期后由 Dispatcher 回收重派发并正常完成。"""
    _install_settings(monkeypatch)
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-kill")

    # Actor 认领（running + 执行租约）后、提交前被终止：无完成/失败记录
    with session_factory() as s:
        assert claim_work_execution(s, seeded["work_id"], 1, "tok-kill") is not None
        s.commit()
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "running"
        assert state.attempt_count == 1

    # 执行租约到期
    with session_factory() as s:
        s.execute(
            update(WorkCitationWorkProjectionState)
            .where(WorkCitationWorkProjectionState.work_id == seeded["work_id"])
            .values(lease_until=now_utc() - timedelta(seconds=1))
            .execution_options(synchronize_session=False)
        )
        s.commit()

    # Dispatcher 回收并重派发（新 token、代数不变、不消耗新尝试）
    work_sent: list[tuple[int, int, str]] = []
    dispatched = dispatch_available_projection_tasks(
        session_factory,
        run_sender=lambda run_id, token: None,
        work_sender=lambda work_id, generation, token: work_sent.append(
            (work_id, generation, token)
        ),
    )
    assert dispatched == 1
    assert len(work_sent) == 1
    assert work_sent[0][0] == seeded["work_id"]
    assert work_sent[0][1] == 1

    # 新 Actor 完成投影
    kicks = _spy_kick(monkeypatch)
    execute_work_projection(
        seeded["work_id"], work_sent[0][1], work_sent[0][2], session_factory=session_factory
    )

    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "completed"
        assert state.attempt_count == 2
    assert len(kicks) == 1


def test_work_actor_purge_operation_removes_events(db, session_factory, monkeypatch):
    """purge 由认领的 operation 派生：同一 Actor 入口清理全部事件并完成状态。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(
        db, seeded["work_id"], "tok-build", requested_at=REQUESTED_AT
    )
    execute_work_projection(seeded["work_id"], 1, "tok-build", session_factory=session_factory)
    with session_factory() as s:
        count = s.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_id"])
        )
        assert count == 2

    # 软删除 → 新一代 purge 请求
    db.expire_all()
    work = db.execute(
        select(TrackedWork).where(TrackedWork.id == seeded["work_id"])
    ).scalar_one()
    request_work_projection(db, work, reason="delete", operation="purge", priority=3)
    db.commit()
    db.execute(
        update(WorkCitationWorkProjectionState)
        .where(WorkCitationWorkProjectionState.work_id == seeded["work_id"])
        .values(
            status="dispatched",
            dispatch_token="tok-purge",
            lease_until=now_utc() + timedelta(seconds=120),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()

    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 2, "tok-purge", session_factory=session_factory)

    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "completed"
        assert state.completed_generation == 2
        assert state.projected_event_count == 0
        count = s.scalar(
            select(func.count())
            .select_from(WorkCitationEvent)
            .where(WorkCitationEvent.work_id == seeded["work_id"])
        )
        assert count == 0
    assert len(kicks) == 1


def test_work_actor_unknown_error_records_stable_code(
    db, session_factory, monkeypatch
):
    """非受控异常：独立短事务记录 projection_unknown_error，仍补位一次。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-err")

    from app.geo_monitoring.services import work_citation_projection as svc

    def _boom(factory, claim):
        raise RuntimeError("boom")

    monkeypatch.setattr(svc, "replace_work_projection_claim", _boom)
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(seeded["work_id"], 1, "tok-err", session_factory=session_factory)

    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "failed"
        assert state.error_code == "projection_unknown_error"
        assert state.lease_until is None
    assert len(kicks) == 1


def test_executing_actor_not_reclaimed_by_scheduler(monkeypatch, session_factory):
    """P0 回归：Actor 已开始执行（processed_at 非空、租约未到期）时，
    Scheduler 扫描不得重新认领并覆盖 token。"""
    from app.geo_monitoring.services.work_citation_projection import (
        claim_run_execution,
        work_citation_projection_scan_callback,
    )

    # 构造一个带 pending 状态的 Run
    with session_factory() as s:
        project = MonitorProject(project_name="执行中项目", status="active")
        s.add(project)
        s.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        s.add(prompt_set)
        s.flush()
        s.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        s.flush()
        r = MonitorRun(
            run_no="RUN-EXECUTING",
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
            fact_schema_version=1,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        s.add(r)
        s.flush()
        from app.geo_monitoring.services.work_citation_projection import (
            mark_run_projection_pending,
        )
        mark_run_projection_pending(s, r)
        s.commit()
        run_id = r.id

    # Scheduler 预留 running + token + 未来租约
    with session_factory() as s:
        from app.geo_monitoring.services.work_citation_projection import (
            claim_run_projection,
        )
        assert claim_run_projection(s, run_id, "tok-exec") is True
        s.commit()

    # Actor 执行认领：置 processed_at + 延长租约
    with session_factory() as s:
        assert claim_run_execution(s, run_id, "tok-exec") is True
        s.commit()

    # Scheduler 再次扫描：不得重新认领（token 不覆盖、不重复派发）
    sent: list = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )
    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    assert dispatched == 0
    assert sent == []
    with session_factory() as s:
        state = _state(s, run_id)
        assert state.status == "running"
        assert state.dispatch_token == "tok-exec"
        assert state.processed_at is not None


# ---------------------------------------------------------------------------
# Task 11 可观测性：Actor 终结 / 锁超时 / 回填延迟结构化事件
# ---------------------------------------------------------------------------


def _event_records(caplog, name: str) -> list:
    return [r for r in caplog.records if getattr(r, "event", None) == name]


def test_work_actor_completed_and_backfill_events_logged(
    db, session_factory, monkeypatch, caplog
):
    """成功路径：projection_actor_completed + projection_backfill_delay 结构化事件。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-ev")
    caplog.set_level(logging.INFO)
    kicks = _spy_kick(monkeypatch)

    execute_work_projection(
        seeded["work_id"], 1, "tok-ev", session_factory=session_factory
    )

    completed = _event_records(caplog, "projection_actor_completed")
    assert len(completed) == 1
    record = completed[0]
    assert record.subject_type == "work"
    assert record.project_id == seeded["project_id"]
    assert record.duration_ms >= 0
    assert len(record.token_hash) == 12
    assert all(ch in "0123456789abcdef" for ch in record.token_hash)
    backfills = _event_records(caplog, "projection_backfill_delay")
    assert len(backfills) == 1
    assert backfills[0].subject_type == "work"
    assert backfills[0].project_id == seeded["project_id"]
    # token 绝不完整出现在任何日志消息中
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "tok-ev" not in joined
    assert len(kicks) == 1


def test_work_actor_lock_timeout_event_logged(
    db, session_factory, monkeypatch, caplog
):
    """ProjectionBuildError(projection_lock_timeout)：只记 lock_timeout，不记完成。"""
    seeded = _seed_work_scenario(db)
    _request_and_dispatch(db, seeded["work_id"], "tok-lt")

    from app.geo_monitoring.services import work_citation_projection as svc
    from app.geo_monitoring.services.work_citation_projection import (
        ProjectionBuildError,
    )

    def _lock_timeout(factory, claim):
        raise ProjectionBuildError("projection_lock_timeout")

    monkeypatch.setattr(svc, "replace_work_projection_claim", _lock_timeout)
    caplog.set_level(logging.INFO)
    _spy_kick(monkeypatch)

    execute_work_projection(
        seeded["work_id"], 1, "tok-lt", session_factory=session_factory
    )

    lock_timeouts = _event_records(caplog, "projection_lock_timeout")
    assert len(lock_timeouts) == 1
    record = lock_timeouts[0]
    assert record.subject_type == "work"
    assert record.project_id == seeded["project_id"]
    assert record.duration_ms >= 0
    assert len(record.token_hash) == 12
    assert not _event_records(caplog, "projection_actor_completed")
    with session_factory() as s:
        state = _work_state(s, seeded["work_id"])
        assert state.status == "failed"
        assert state.error_code == "projection_lock_timeout"


def test_run_actor_completed_and_backfill_events_logged(
    db, session_factory, monkeypatch, caplog
):
    """Run Actor 成功路径：completed + backfill 事件（no-op 终结不产生回填事件）。"""
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()
    token = "run-ev-token"
    with session_factory() as s:
        assert claim_run_projection(s, run.id, token) is True
        s.commit()
    _establish_barrier(db, run.project_id, run.id, token)

    caplog.set_level(logging.INFO)
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(run.id, token, session_factory=session_factory)

    completed = _event_records(caplog, "projection_actor_completed")
    assert len(completed) == 1
    record = completed[0]
    assert record.subject_type == "run"
    assert record.project_id == run.project_id
    assert record.duration_ms >= 0
    assert len(record.token_hash) == 12
    backfills = _event_records(caplog, "projection_backfill_delay")
    assert len(backfills) == 1
    assert backfills[0].subject_type == "run"
    assert backfills[0].project_id == run.project_id
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert token not in joined
    assert len(kicks) == 1


def test_run_actor_noop_finish_produces_no_backfill_event(
    db, session_factory, monkeypatch, caplog
):
    """入口复核失败 / 认领失败的 no-op 终结：不产生 completed / backfill 事件。"""
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()
    token = "scheduler-token"
    with session_factory() as s:
        assert claim_run_projection(s, run.id, token) is True
        s.commit()
    _establish_barrier(db, run.project_id, run.id, token)

    caplog.set_level(logging.INFO)
    kicks = _spy_kick(monkeypatch)

    execute_run_projection(run.id, "wrong-token", session_factory=session_factory)

    assert not _event_records(caplog, "projection_actor_completed")
    assert not _event_records(caplog, "projection_backfill_delay")
    assert len(kicks) == 1
