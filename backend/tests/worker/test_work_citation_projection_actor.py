"""作品引用投影 Actor 与状态机测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    WorkCitationProjectionState,
)
from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
from app.geo_monitoring.services.work_citation_projection import (
    claim_run_projection,
    execute_run_projection,
    mark_run_projection_pending,
    mark_run_projection_stale,
)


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


def _state(db, run_id: int) -> WorkCitationProjectionState | None:
    return db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run_id
        )
    ).scalar_one_or_none()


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


def test_scheduler_reservation_then_actor_executes_and_completes(
    db, session_factory
):
    """P0 回归：Scheduler 预留 running+token 后，Actor 同 token 必须实际执行投影。"""
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()

    # Scheduler 预留：pending -> running + token
    token = "scheduler-token"
    with session_factory() as s:
        assert claim_run_projection(s, run.id, token) is True
        s.commit()

    # Actor 收到同 token 消息：不得 no-op，必须完成（无引用事实时事件数为 0）
    execute_run_projection(run.id, token, session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, run.id)
        assert state.status == "completed"
        assert state.dispatch_token == token
        assert state.lease_until is None


def test_actor_with_mismatched_token_is_noop(db, session_factory):
    run = _make_run(db, completed_at=datetime(2026, 8, 10, 18, 30, 0))
    mark_run_projection_pending(db, run)
    db.commit()
    with session_factory() as s:
        assert claim_run_projection(s, run.id, "scheduler-token") is True
        s.commit()

    # 令牌不匹配：不执行、不改状态
    execute_run_projection(run.id, "wrong-token", session_factory=session_factory)

    with session_factory() as s:
        state = _state(s, run.id)
        assert state.status == "running"
        assert state.dispatch_token == "scheduler-token"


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


def test_executing_actor_not_reclaimed_by_scheduler(monkeypatch, session_factory):
    """P0 回归：Actor 已开始执行（processed_at 非空、租约未到期）时，
    Scheduler 扫描不得重新认领并覆盖 token。"""
    from types import SimpleNamespace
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
