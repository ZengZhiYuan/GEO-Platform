"""作品级投影状态服务：请求代际、双租约与项目来源代数测试。

与 worker 状态机测试同约定：服务内部用 ``synchronize_session=False`` 的条件
UPDATE 改写状态行，因此每次重新读取前先 ``expire_all()``，避免命中 identity
map 里的过期对象；SQLite 回读的 datetime 为 naive，统一经 ``store_to_utc``
归一化到 aware UTC 后再比较。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    MonitorProject,
    TrackedWork,
    WorkCitationProjectProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
)
from app.geo_monitoring.services.work_citation_matching import (
    load_work_citation_match_policy,
)
from app.geo_monitoring.services.work_citation_projection_state import (
    STABLE_ERROR_CODES,
    WorkProjectionClaim,
    begin_work_citation_matching_change,
    bump_project_source_generation,
    claim_work_execution,
    complete_work_projection,
    fail_work_projection,
    publish_work_citation_matching,
    request_work_projection,
)

_FROZEN = datetime(2026, 8, 10, 10, 0, 0, tzinfo=timezone.utc)


def _make_project(db) -> MonitorProject:
    project = MonitorProject(project_name="投影状态项目", status="active")
    db.add(project)
    db.flush()
    return project


def _make_work(db, project_id: int) -> TrackedWork:
    work = TrackedWork(
        project_id=project_id,
        title="测试作品",
        source_url="https://example.com/article/1",
        normalized_url="https://example.com/article/1",
        url_match_version=1,
        url_match_hash="a" * 64,
        normalized_domain="example.com",
    )
    db.add(work)
    db.flush()
    return work


def _state(db, work_id: int) -> WorkCitationWorkProjectionState | None:
    db.expire_all()
    return db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work_id
        )
    ).scalar_one_or_none()


def _request(db, work: TrackedWork, **kwargs) -> WorkCitationWorkProjectionState:
    db.expire_all()
    return request_work_projection(db, work, **kwargs)


def _simulate_dispatch(db, work_id: int, token: str, *, lease_until=None) -> None:
    """模拟 Dispatcher（Task 4）的派发动作：dispatched + token + 交付租约。"""
    from app.core.config import get_settings

    settings = get_settings()
    if lease_until is None:
        lease_until = now_utc() + timedelta(
            seconds=settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS
        )
    db.execute(
        update(WorkCitationWorkProjectionState)
        .where(WorkCitationWorkProjectionState.work_id == work_id)
        .values(status="dispatched", dispatch_token=token, lease_until=lease_until)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _complete(
    db, work_id: int, generation: int, token: str, *, event_count: int = 0
) -> bool:
    return complete_work_projection(
        db,
        work_id,
        generation,
        token,
        event_count=event_count,
        coverage_start_at=_FROZEN - timedelta(days=30),
        coverage_through_at=_FROZEN,
        completed_projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
        source_generation_snapshot=0,
    )


class TestGeneration:
    def test_request_new_work_freezes_generation_and_window(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)

        state = _request(
            db, work, reason="new_work", priority=1, requested_at=_FROZEN
        )
        db.commit()

        assert state.requested_generation == 1
        assert state.completed_generation == 0
        assert state.status == "pending"
        assert state.window_start_at == _FROZEN - timedelta(days=30)
        assert state.requested_at == _FROZEN
        assert state.dispatch_not_before == _FROZEN + timedelta(seconds=120)
        assert state.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        assert state.operation == "rebuild"
        assert state.request_reason == "new_work"
        assert state.attempt_count == 0

    def test_second_request_bumps_generation_without_snapshot_stays_pending(
        self, db
    ) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        later = _FROZEN + timedelta(hours=1)

        again = _request(
            db, work, reason="alias_changed", priority=2, requested_at=later
        )
        db.commit()

        assert again.requested_generation == 2
        assert again.status == "pending"
        assert again.completed_generation == 0
        assert again.priority == 2
        assert again.window_start_at == later - timedelta(days=30)
        # 非 new_work 默认立即可派发（不晚于请求时刻）
        assert again.dispatch_not_before == later

    def test_request_after_snapshot_enters_stale(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        claim = claim_work_execution(db, work.id, generation, "tok-1")
        assert claim is not None
        assert _complete(db, work.id, generation, "tok-1", event_count=2) is True
        db.commit()

        again = _request(
            db,
            work,
            reason="alias_changed",
            priority=2,
            requested_at=_FROZEN + timedelta(minutes=5),
        )
        db.commit()

        assert again.requested_generation == 2
        assert again.status == "stale"
        assert again.completed_generation == 1

    def test_purge_then_restore_bumps_generation(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        claim = claim_work_execution(db, work.id, generation, "tok-1")
        assert claim is not None
        assert _complete(db, work.id, generation, "tok-1", event_count=1) is True
        db.commit()

        purge = _request(
            db,
            work,
            reason="delete",
            operation="purge",
            priority=3,
            requested_at=_FROZEN + timedelta(hours=2),
        )
        db.commit()
        assert purge.requested_generation == 2
        assert purge.operation == "purge"
        assert purge.status == "stale"

        restored = _request(
            db,
            work,
            reason="manual_retry",
            priority=2,
            requested_at=_FROZEN + timedelta(hours=3),
        )
        db.commit()
        assert restored.requested_generation == 3
        assert restored.operation == "rebuild"
        assert restored.status == "stale"
        assert restored.completed_generation == 1

    def test_higher_generation_overrides_old_dispatch_token(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")

        newer = _request(
            db,
            work,
            reason="alias_changed",
            priority=2,
            requested_at=_FROZEN + timedelta(minutes=1),
        )
        db.commit()

        assert newer.requested_generation == 2
        # 旧代 token 与新代输入均无法完成
        assert claim_work_execution(db, work.id, 1, "tok-1") is None
        assert _complete(db, work.id, 1, "tok-1") is False
        fresh = _state(db, work.id)
        assert fresh.status == "pending"
        assert fresh.dispatch_token is None
        assert fresh.lease_until is None

    def test_zero_event_completion_still_has_snapshot(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        claim = claim_work_execution(db, work.id, generation, "tok-1")
        assert claim is not None

        assert _complete(db, work.id, generation, "tok-1", event_count=0) is True
        db.commit()
        completed = _state(db, work.id)
        assert completed.status == "completed"
        assert completed.completed_generation == 1
        assert completed.projected_event_count == 0
        # 零事件成功仍是合法快照：completed_generation > 0
        assert completed.completed_generation > 0

        again = _request(
            db,
            work,
            reason="alias_changed",
            priority=2,
            requested_at=_FROZEN + timedelta(minutes=2),
        )
        db.commit()
        assert again.status == "stale"

    def test_request_defaults_to_aware_utc_now(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)

        state = _request(db, work, reason="new_work", priority=1)
        db.commit()

        assert state.requested_at.tzinfo is not None
        assert state.requested_at.utcoffset() == timedelta(0)
        assert state.window_start_at == state.requested_at - timedelta(days=30)
        assert state.dispatch_not_before == state.requested_at + timedelta(seconds=120)


class TestDualLease:
    def test_dispatched_does_not_increment_attempt_count(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()

        _simulate_dispatch(db, work.id, "tok-1")

        state = _state(db, work.id)
        assert state.status == "dispatched"
        assert state.attempt_count == 0
        assert state.dispatch_token == "tok-1"
        assert state.lease_until is not None

    def test_claim_cas_into_running_increments_attempt_and_starts_execution_lease(
        self, db
    ) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        before = now_utc()

        claim = claim_work_execution(db, work.id, generation, "tok-1")
        db.commit()

        assert claim is not None
        claimed_state = _state(db, work.id)
        assert claimed_state.status == "running"
        assert claimed_state.attempt_count == 1
        assert claimed_state.dispatch_token == "tok-1"
        lease = store_to_utc(claimed_state.lease_until)
        assert timedelta(seconds=360) <= lease - before <= timedelta(seconds=361)

    def test_claim_wrong_token_is_noop(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")

        assert claim_work_execution(db, work.id, state.requested_generation, "tok-2") is None
        db.commit()

        state = _state(db, work.id)
        assert state.status == "dispatched"
        assert state.attempt_count == 0
        assert state.dispatch_token == "tok-1"

    def test_claim_wrong_generation_is_noop(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")

        assert claim_work_execution(db, work.id, 99, "tok-1") is None
        db.commit()

        state = _state(db, work.id)
        assert state.status == "dispatched"
        assert state.attempt_count == 0

    def test_claim_after_delivery_lease_expiry_is_noop(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        # 交付租约已过期：消息虽到，但不得消耗执行尝试次数
        _simulate_dispatch(
            db, work.id, "tok-1", lease_until=datetime(2026, 1, 1, 0, 0, 0)
        )

        assert claim_work_execution(db, work.id, state.requested_generation, "tok-1") is None
        db.commit()

        state = _state(db, work.id)
        assert state.status == "dispatched"
        assert state.attempt_count == 0
        assert state.dispatch_token == "tok-1"

    def test_claim_recovery_with_new_token_consumes_no_extra_attempt(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        # 旧消息：交付租约已过期，claim 失败且不消耗尝试
        _simulate_dispatch(
            db, work.id, "tok-1", lease_until=datetime(2026, 1, 1, 0, 0, 0)
        )
        assert claim_work_execution(db, work.id, generation, "tok-1") is None
        db.commit()
        # 60 秒兜底以新 token 重新派发
        _simulate_dispatch(db, work.id, "tok-2")
        claim = claim_work_execution(db, work.id, generation, "tok-2")
        db.commit()

        assert claim is not None
        assert claim_work_execution(db, work.id, generation, "tok-1") is None
        state = _state(db, work.id)
        assert state.attempt_count == 1
        assert state.dispatch_token == "tok-2"

    def test_duplicate_claim_same_token_is_noop(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-dup")

        assert claim_work_execution(db, work.id, state.requested_generation, "tok-dup") is not None
        db.commit()
        assert claim_work_execution(db, work.id, state.requested_generation, "tok-dup") is None
        db.commit()

        state = _state(db, work.id)
        assert state.status == "running"
        assert state.attempt_count == 1

    def test_claim_missing_state_returns_none(self, db) -> None:
        assert claim_work_execution(db, 424242, 1, "tok-1") is None

    def test_claim_returns_frozen_work_projection_claim(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-claim")

        claim = claim_work_execution(db, work.id, generation, "tok-claim")

        assert isinstance(claim, WorkProjectionClaim)
        assert claim.work_id == work.id
        assert claim.project_id == project.id
        assert claim.generation == 1
        assert claim.operation == "rebuild"
        assert claim.window_start_at == _FROZEN - timedelta(days=30)
        assert claim.requested_at == _FROZEN
        assert claim.projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
        assert claim.dispatch_token == "tok-claim"
        assert claim.source_generation == 0
        # 所有 datetime 均为 aware UTC
        for value in (claim.window_start_at, claim.requested_at):
            assert value.tzinfo is not None
            assert value.utcoffset() == timedelta(0)


class TestAttemptAndRetry:
    def test_fail_sets_next_retry_at_per_30_120_300_attempts(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(
            db, work, reason="manual_retry", priority=2, requested_at=_FROZEN
        )
        generation = state.requested_generation
        db.commit()

        for expected_seconds in (30, 120, 300):
            token = f"tok-{expected_seconds}"
            _simulate_dispatch(db, work.id, token)
            claim = claim_work_execution(db, work.id, generation, token)
            assert claim is not None
            assert fail_work_projection(
                db,
                work.id,
                generation,
                token,
                error_code="projection_actor_timeout",
            ) is True
            db.commit()

            failed = _state(db, work.id)
            assert failed.status == "failed"
            assert failed.error_code == "projection_actor_timeout"
            delay = store_to_utc(failed.next_retry_at) - store_to_utc(failed.processed_at)
            assert delay == timedelta(seconds=expected_seconds)

        assert _state(db, work.id).attempt_count == 3

    def test_fourth_failure_is_terminal_without_next_retry_at(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(
            db, work, reason="manual_retry", priority=2, requested_at=_FROZEN
        )
        generation = state.requested_generation
        db.commit()
        for token in (f"tok-{i}" for i in range(1, 4)):
            _simulate_dispatch(db, work.id, token)
            claim = claim_work_execution(db, work.id, generation, token)
            assert claim is not None
            assert fail_work_projection(
                db, work.id, generation, token, error_code="projection_database_error"
            ) is True
            db.commit()

        _simulate_dispatch(db, work.id, "tok-4")
        claim = claim_work_execution(db, work.id, generation, "tok-4")
        assert claim is not None
        assert fail_work_projection(
            db, work.id, generation, "tok-4", error_code="projection_database_error"
        ) is True
        db.commit()

        terminal = _state(db, work.id)
        assert terminal.status == "failed"
        assert terminal.attempt_count == 4
        assert terminal.next_retry_at is None
        assert terminal.error_code == "projection_database_error"
        assert terminal.lease_until is None

    def test_new_request_after_terminal_failure_resets_attempt_count(self, db) -> None:
        """attempt_count 按代计数：终态失败后人工重试产生新代，尝试计数归零，
        新代第一次失败仍按 30 秒安排重试，而不是立即终态。"""
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(
            db, work, reason="manual_retry", priority=2, requested_at=_FROZEN
        )
        generation = state.requested_generation
        db.commit()
        for token in (f"tok-{i}" for i in range(1, 4)):
            _simulate_dispatch(db, work.id, token)
            claim = claim_work_execution(db, work.id, generation, token)
            assert claim is not None
            assert fail_work_projection(
                db, work.id, generation, token, error_code="projection_database_error"
            ) is True
            db.commit()
        _simulate_dispatch(db, work.id, "tok-4")
        claim = claim_work_execution(db, work.id, generation, "tok-4")
        assert claim is not None
        assert fail_work_projection(
            db, work.id, generation, "tok-4", error_code="projection_database_error"
        ) is True
        db.commit()
        assert _state(db, work.id).attempt_count == 4

        # 新一代人工重试：attempt_count 必须重置为 0
        newer = _request(
            db,
            work,
            reason="manual_retry",
            priority=2,
            requested_at=_FROZEN + timedelta(hours=1),
        )
        db.commit()
        assert newer.requested_generation == 2
        assert newer.attempt_count == 0
        assert newer.status == "pending"

        # 新代第一次失败：按 30 秒设置 next_retry_at，不得立即终态
        _simulate_dispatch(db, work.id, "tok-new")
        claim = claim_work_execution(db, work.id, 2, "tok-new")
        assert claim is not None
        assert fail_work_projection(
            db, work.id, 2, "tok-new", error_code="projection_database_error"
        ) is True
        db.commit()

        failed = _state(db, work.id)
        assert failed.attempt_count == 1
        assert failed.status == "failed"
        assert failed.next_retry_at is not None
        delay = store_to_utc(failed.next_retry_at) - store_to_utc(failed.processed_at)
        assert delay == timedelta(seconds=30)

    def test_fail_with_old_token_cannot_change_newest_generation(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        assert claim_work_execution(db, work.id, 1, "tok-1") is not None
        db.commit()
        _request(
            db,
            work,
            reason="alias_changed",
            priority=2,
            requested_at=_FROZEN + timedelta(minutes=1),
        )
        db.commit()

        assert fail_work_projection(
            db, work.id, 1, "tok-1", error_code="projection_actor_timeout"
        ) is False
        db.commit()

        latest = _state(db, work.id)
        assert latest.requested_generation == 2
        assert latest.status == "pending"
        assert latest.error_code is None

    def test_fail_accepts_only_stable_error_codes(self, db) -> None:
        assert len(STABLE_ERROR_CODES) == 13
        project = _make_project(db)
        work = _make_work(db, project.id)
        for code in sorted(STABLE_ERROR_CODES):
            state = _request(
                db, work, reason="manual_retry", priority=2, requested_at=now_utc()
            )
            generation = state.requested_generation
            token = f"tok-{code}"
            _simulate_dispatch(db, work.id, token)
            claim = claim_work_execution(db, work.id, generation, token)
            assert claim is not None
            assert fail_work_projection(
                db, work.id, generation, token, error_code=code
            ) is True
            db.commit()
            assert _state(db, work.id).error_code == code

    def test_fail_rejects_unstable_error_code(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        assert claim_work_execution(db, work.id, 1, "tok-1") is not None
        db.commit()

        with pytest.raises(ValueError):
            fail_work_projection(
                db, work.id, 1, "tok-1", error_code="projection_write_failed"
            )


class TestCompletion:
    def test_complete_success_records_snapshot_and_clears_token(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        generation = state.requested_generation
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        claim = claim_work_execution(db, work.id, generation, "tok-1")
        assert claim is not None
        db.commit()

        completed = complete_work_projection(
            db,
            work.id,
            generation,
            "tok-1",
            event_count=5,
            coverage_start_at=_FROZEN - timedelta(days=10),
            coverage_through_at=_FROZEN,
            completed_projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            source_generation_snapshot=7,
        )
        db.commit()

        assert completed is True
        state = _state(db, work.id)
        assert state.status == "completed"
        assert state.completed_generation == generation
        assert state.projected_event_count == 5
        assert store_to_utc(state.coverage_start_at) == _FROZEN - timedelta(days=10)
        assert state.source_generation_snapshot == 7
        assert state.completed_at is not None
        assert state.processed_at is not None
        assert state.dispatch_token is None
        assert state.lease_until is None
        assert state.next_retry_at is None
        assert state.error_code is None

    def test_complete_old_token_or_generation_cannot_change_newest_state(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")
        assert claim_work_execution(db, work.id, 1, "tok-1") is not None
        db.commit()
        _request(
            db,
            work,
            reason="alias_changed",
            priority=2,
            requested_at=_FROZEN + timedelta(minutes=1),
        )
        db.commit()

        # 旧 token + 旧 generation：不能覆盖新一代 pending 状态
        assert _complete(db, work.id, 1, "tok-1", event_count=9) is False
        db.commit()
        assert _state(db, work.id).status == "pending"

        # 新一代重新派发并认领后，旧代仍不能完成，新代可以
        _simulate_dispatch(db, work.id, "tok-2")
        claim2 = claim_work_execution(db, work.id, 2, "tok-2")
        assert claim2 is not None
        db.commit()
        assert _complete(db, work.id, 1, "tok-1", event_count=9) is False
        db.commit()
        assert _complete(db, work.id, 2, "tok-2", event_count=3) is True
        db.commit()

        state = _state(db, work.id)
        assert state.status == "completed"
        assert state.completed_generation == 2
        assert state.projected_event_count == 3
        # attempt_count 按代计数：新一代请求已重置为 0，仅计当前代 1 次执行
        assert state.attempt_count == 1

    def test_complete_wrong_status_is_noop(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()

        # pending 未派发：不能完成
        assert _complete(db, work.id, 1, "tok-1") is False
        db.commit()
        assert _state(db, work.id).status == "pending"

        # dispatched 未认领：不能完成
        _simulate_dispatch(db, work.id, "tok-1")
        assert _complete(db, work.id, 1, "tok-1") is False
        db.commit()
        state = _state(db, work.id)
        assert state.status == "dispatched"
        assert state.attempt_count == 0


class TestProjectSourceGeneration:
    def test_bump_source_generation_upserts_and_increments(self, db) -> None:
        assert bump_project_source_generation(db, 7001) == 1
        assert bump_project_source_generation(db, 7001) == 2
        db.commit()
        assert bump_project_source_generation(db, 7001) == 3
        assert bump_project_source_generation(db, 7002) == 1
        db.commit()

        rows = db.execute(
            select(
                WorkCitationProjectProjectionState.project_id,
                WorkCitationProjectProjectionState.source_generation,
            ).order_by(WorkCitationProjectProjectionState.project_id)
        ).all()
        assert [(int(r[0]), int(r[1])) for r in rows] == [(7001, 3), (7002, 1)]

    def test_bump_source_generation_shares_caller_transaction(self, db) -> None:
        assert bump_project_source_generation(db, 7003) == 1
        assert bump_project_source_generation(db, 7003) == 2
        db.rollback()

        assert bump_project_source_generation(db, 7003) == 1

    def test_claim_includes_latest_project_source_generation(self, db) -> None:
        project = _make_project(db)
        work = _make_work(db, project.id)
        assert bump_project_source_generation(db, project.id) == 1
        assert bump_project_source_generation(db, project.id) == 2
        db.commit()
        state = _request(db, work, reason="new_work", priority=1, requested_at=_FROZEN)
        db.commit()
        _simulate_dispatch(db, work.id, "tok-1")

        claim = claim_work_execution(db, work.id, state.requested_generation, "tok-1")

        assert claim is not None
        assert claim.source_generation == 2


class TestMatchingPolicyControl:
    def _set_xhs_projects(self, monkeypatch, *project_ids: int) -> None:
        from app.core.config import get_settings

        monkeypatch.setenv(
            "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS",
            ",".join(str(value) for value in project_ids),
        )
        get_settings.cache_clear()

    def test_config_and_database_mismatch_reports_policy_mismatch(
        self, db, monkeypatch
    ) -> None:
        from app.core.config import get_settings

        project = _make_project(db)
        try:
            self._set_xhs_projects(monkeypatch, project.id)
            policy = load_work_citation_match_policy(db, project.id)

            assert policy.code == "url_v1"
            assert policy.expected_code == "xhs_title_v1"
            assert policy.unavailable_reason == "matching_policy_mismatch"
        finally:
            get_settings.cache_clear()

    def test_unpublished_generation_reports_rebuild_pending(
        self, db, monkeypatch
    ) -> None:
        from app.core.config import get_settings

        project = _make_project(db)
        try:
            self._set_xhs_projects(monkeypatch, project.id)
            db.add(
                WorkCitationProjectProjectionState(
                    project_id=project.id,
                    matching_policy_code="xhs_title_v1",
                    matching_generation=2,
                    matching_published_generation=1,
                )
            )
            db.commit()

            policy = load_work_citation_match_policy(db, project.id)

            assert policy.unavailable_reason == "matching_rebuild_pending"
        finally:
            get_settings.cache_clear()

    def test_begin_is_idempotent_recovers_and_force_bumps(
        self, db, monkeypatch
    ) -> None:
        from app.core.config import get_settings

        project = _make_project(db)
        try:
            self._set_xhs_projects(monkeypatch, project.id)
            first = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=0,
            )
            assert (first.code, first.generation, first.published_generation) == (
                "xhs_title_v1",
                1,
                0,
            )

            retry = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=1,
            )
            assert retry.generation == 1
            assert publish_work_citation_matching(
                db, retry, expected_source_generation=0
            ) is True
            published = load_work_citation_match_policy(db, project.id)
            assert published.published_generation == 1

            idempotent = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=1,
            )
            assert idempotent.generation == 1

            forced = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=1,
                force_new_generation=True,
            )
            assert forced.generation == 2
            assert forced.published_generation == 1

            with pytest.raises(ValueError, match="matching_generation_changed"):
                begin_work_citation_matching_change(
                    db,
                    project.id,
                    policy_code="xhs_title_v1",
                    expected_generation=1,
                )
        finally:
            get_settings.cache_clear()

    def test_publish_requires_matching_generation_and_source_generation(
        self, db, monkeypatch
    ) -> None:
        from app.core.config import get_settings

        project = _make_project(db)
        try:
            self._set_xhs_projects(monkeypatch, project.id)
            snapshot = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=0,
            )
            assert bump_project_source_generation(db, project.id) == 1

            stale_generation = begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=1,
                force_new_generation=True,
            )
            assert publish_work_citation_matching(
                db, snapshot, expected_source_generation=1
            ) is False
            assert publish_work_citation_matching(
                db, stale_generation, expected_source_generation=0
            ) is False
            assert publish_work_citation_matching(
                db, stale_generation, expected_source_generation=1
            ) is True
        finally:
            get_settings.cache_clear()

    def test_claim_freezes_matching_policy_and_generation(
        self, db, monkeypatch
    ) -> None:
        from app.core.config import get_settings

        project = _make_project(db)
        work = _make_work(db, project.id)
        try:
            self._set_xhs_projects(monkeypatch, project.id)
            begin_work_citation_matching_change(
                db,
                project.id,
                policy_code="xhs_title_v1",
                expected_generation=0,
            )
            state = _request(
                db, work, reason="new_work", priority=1, requested_at=_FROZEN
            )
            db.commit()
            _simulate_dispatch(db, work.id, "tok-1")

            claim = claim_work_execution(
                db, work.id, state.requested_generation, "tok-1"
            )

            assert claim is not None
            assert claim.matching_policy_code == "xhs_title_v1"
            assert claim.matching_generation == 1
        finally:
            get_settings.cache_clear()
