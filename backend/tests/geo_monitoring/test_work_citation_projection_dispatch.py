"""统一 Dispatcher 测试：8 槽背压、P0/P1 硬配额、P0 Barrier 生命周期与 60 秒恢复。

约定（与 worker/state 测试一致）：服务内部使用 ``synchronize_session=False`` 的
条件 UPDATE 改写状态行，断言前统一用新会话读取或 ``expire_all()``；SQLite 回读
datetime 为 naive，比较前经 ``store_to_utc`` 归一化到 aware UTC。

Barrier 语义要点（设计 §6.4）：P0 候选项目存在在飞 Works 时先建屏障等待排空；
屏障激活期间同项目 Works 一律不派发，因此「配额 7/1」类测试的 Works 必须放在
与被派发 Run 不同的项目，才能验证配额而非屏障阻断。
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select, update

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    MonitorProject,
    TrackedWork,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.services.work_citation_projection_dispatch import (
    dispatch_available_projection_tasks,
)

_FROZEN = datetime(2026, 8, 16, 12, 0, 0, tzinfo=timezone.utc)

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
}


def _install_settings(monkeypatch, **overrides) -> SimpleNamespace:
    values = dict(_DEFAULT_SETTINGS)
    values.update(overrides)
    settings = SimpleNamespace(**values)
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    return settings


def _make_project(db) -> MonitorProject:
    project = MonitorProject(project_name="派发项目", status="active")
    db.add(project)
    db.flush()
    return project


def _make_work(db, project_id: int, *, url: str = "https://example.com/a") -> TrackedWork:
    import hashlib

    work = TrackedWork(
        project_id=project_id,
        title="派发作品",
        source_url=url,
        normalized_url=url,
        url_match_version=1,
        url_match_hash=hashlib.sha256(url.encode("utf-8")).hexdigest(),
        normalized_domain="example.com",
    )
    db.add(work)
    db.flush()
    return work


def _run_state(
    db,
    project_id: int,
    run_id: int,
    *,
    status: str = "pending",
    lease_until=None,
    attempt_count: int = 0,
    next_retry_at=None,
) -> WorkCitationProjectionState:
    state = WorkCitationProjectionState(
        project_id=project_id,
        run_id=run_id,
        status=status,
        projection_version=1,
        project_timezone_snapshot="Asia/Shanghai",
        lease_until=lease_until,
        attempt_count=attempt_count,
        next_retry_at=next_retry_at,
    )
    db.add(state)
    db.flush()
    return state


def _work_state(
    db,
    project_id: int,
    work_id: int,
    *,
    priority: int = 1,
    status: str = "pending",
    requested_at=_FROZEN,
    dispatch_not_before=None,
    lease_until=None,
    next_retry_at=None,
    attempt_count: int = 0,
    requested_generation: int = 1,
) -> WorkCitationWorkProjectionState:
    if dispatch_not_before is None:
        dispatch_not_before = requested_at
    state = WorkCitationWorkProjectionState(
        project_id=project_id,
        work_id=work_id,
        operation="rebuild",
        request_reason="new_work",
        priority=priority,
        status=status,
        requested_generation=requested_generation,
        completed_generation=0,
        window_start_at=requested_at - timedelta(days=30),
        requested_at=requested_at,
        projection_version=1,
        dispatch_not_before=dispatch_not_before,
        lease_until=lease_until,
        attempt_count=attempt_count,
        next_retry_at=next_retry_at,
    )
    db.add(state)
    db.flush()
    return state


def _simulate_claim(db, state, token: str, *, lease_until) -> None:
    db.execute(
        update(type(state))
        .where(type(state).id == state.id)
        .values(status="dispatched", dispatch_token=token, lease_until=lease_until)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _active_count(session_factory, now: datetime) -> int:
    with session_factory() as db:
        run_active = db.scalar(
            select(func.count())
            .select_from(WorkCitationProjectionState)
            .where(
                WorkCitationProjectionState.status.in_(("dispatched", "running")),
                WorkCitationProjectionState.lease_until > now,
            )
        )
        work_active = db.scalar(
            select(func.count())
            .select_from(WorkCitationWorkProjectionState)
            .where(
                WorkCitationWorkProjectionState.status.in_(("dispatched", "running")),
                WorkCitationWorkProjectionState.lease_until > now,
            )
        )
        return int(run_active or 0) + int(work_active or 0)


def _dispatch(
    session_factory,
    *,
    run_sender,
    work_sender,
    now: datetime = _FROZEN,
) -> int:
    return dispatch_available_projection_tasks(
        session_factory,
        run_sender=run_sender,
        work_sender=work_sender,
        now=now,
    )


def _noop_run_sender(run_id: int, token: str) -> None:
    pass


def _noop_work_sender(work_id: int, generation: int, token: str) -> None:
    pass


def _barrier_state(session_factory, project_id: int) -> WorkCitationProjectProjectionState:
    with session_factory() as s:
        return s.execute(
            select(WorkCitationProjectProjectionState).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one()


class TestActivityCapAndQuotas:
    def test_disabled_returns_zero(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch, WORK_CITATION_PROJECTION_ENABLED=False)

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0

    def test_both_p0_and_p1_candidates_split_7_1(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        run_id = 9001
        _run_state(db, project_a.id, run_id)
        project_b = _make_project(db)
        for index in range(7):
            work = _make_work(db, project_b.id, url=f"https://example.com/p1/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
        db.commit()

        work_sent: list[tuple[int, int, str]] = []
        run_sent: list[tuple[int, str]] = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 8
        assert _active_count(session_factory, _FROZEN) == 8
        assert len(work_sent) == 7
        assert len(run_sent) == 1
        assert run_sent[0][0] == run_id
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == run_id
                )
            ).scalar_one()
            assert run_state.status == "dispatched"
            assert run_state.dispatch_token == run_sent[0][1]

    def test_no_p0_candidates_p1_uses_all_eight(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project = _make_project(db)
        for index in range(8):
            work = _make_work(db, project.id, url=f"https://example.com/np0/{index}")
            _work_state(db, project.id, work.id, priority=1)
        db.commit()

        work_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 8
        assert len(work_sent) == 8
        assert _active_count(session_factory, _FROZEN) == 8

    def test_p1_capped_at_seven_when_p0_exists(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9100)
        project_b = _make_project(db)
        for index in range(9):
            work = _make_work(db, project_b.id, url=f"https://example.com/cap/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 8
        assert len(run_sent) == 1
        assert len(work_sent) == 7
        with session_factory() as s:
            pending = s.scalar(
                select(func.count())
                .select_from(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.status == "pending")
            )
            assert pending == 2

    def test_p2_p3_borrow_idle_slots_after_p1(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9200)
        project_b = _make_project(db)
        for index in range(2):
            work = _make_work(db, project_b.id, url=f"https://example.com/p1/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
        for index in range(5):
            work = _make_work(db, project_b.id, url=f"https://example.com/p2/{index}")
            _work_state(db, project_b.id, work.id, priority=2)
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 8
        assert len(run_sent) == 1
        assert len(work_sent) == 7
        assert _active_count(session_factory, _FROZEN) == 8

    def test_p2_borrows_nothing_when_p1_fills_all_slots(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9300)
        project_b = _make_project(db)
        for index in range(7):
            work = _make_work(db, project_b.id, url=f"https://example.com/full/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
        for index in range(3):
            work = _make_work(db, project_b.id, url=f"https://example.com/p2full/{index}")
            _work_state(db, project_b.id, work.id, priority=2)
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 8
        assert len(run_sent) == 1
        assert len(work_sent) == 7
        with session_factory() as s:
            pending_p2 = s.scalar(
                select(func.count())
                .select_from(WorkCitationWorkProjectionState)
                .where(
                    WorkCitationWorkProjectionState.status == "pending",
                    WorkCitationWorkProjectionState.priority == 2,
                )
            )
            assert pending_p2 == 3

    def test_oldest_p1_over_ten_minutes_blocks_p2_p3(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project = _make_project(db)
        old_p1 = _make_work(db, project.id, url="https://example.com/old-p1")
        old_requested = _FROZEN - timedelta(minutes=11)
        _work_state(
            db,
            project.id,
            old_p1.id,
            priority=1,
            requested_at=old_requested,
            dispatch_not_before=old_requested,
        )
        p2_work = _make_work(db, project.id, url="https://example.com/p2")
        _work_state(db, project.id, p2_work.id, priority=2)
        db.commit()

        work_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        # P1 自身继续派发；P2/P3 被最老 P1 等待超 10 分钟阻断
        assert dispatched == 1
        assert [wid for wid, _gen, _token in work_sent] == [old_p1.id]
        with session_factory() as s:
            p2_state = s.get(WorkCitationWorkProjectionState, p2_work.id)
            assert p2_state.status == "pending"

    def test_dispatch_respects_debounce(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project = _make_project(db)
        blocked = _make_work(db, project.id, url="https://example.com/debounce")
        _work_state(
            db,
            project.id,
            blocked.id,
            priority=1,
            dispatch_not_before=_FROZEN + timedelta(seconds=300),
        )
        due = _make_work(db, project.id, url="https://example.com/due")
        _work_state(db, project.id, due.id, priority=1, dispatch_not_before=_FROZEN)
        db.commit()

        work_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 1
        assert [wid for wid, _gen, _token in work_sent] == [due.id]

    def test_stale_work_with_prior_snapshot_is_dispatched(
        self, db, session_factory, monkeypatch
    ):
        """历史状态引导的 stale 作品必须能重建其请求中的新一代。"""
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id, url="https://example.com/stale")
        state = _work_state(
            db,
            project.id,
            work.id,
            priority=3,
            status="stale",
            requested_generation=2,
        )
        state.completed_generation = 1
        db.commit()

        work_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 1
        assert [(wid, gen) for wid, gen, _token in work_sent] == [(work.id, 2)]
        with session_factory() as s:
            refreshed = s.get(WorkCitationWorkProjectionState, work.id)
            assert refreshed.status == "dispatched"
            assert refreshed.dispatch_token == work_sent[0][2]
            assert store_to_utc(refreshed.lease_until) == _FROZEN + timedelta(
                seconds=120
            )

    def test_run_dispatch_sets_delivery_lease_without_attempt(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project = _make_project(db)
        _run_state(db, project.id, 9400)
        db.commit()

        run_sent: list = []

        _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=_noop_work_sender,
        )

        assert len(run_sent) == 1
        with session_factory() as s:
            state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9400
                )
            ).scalar_one()
            assert state.status == "dispatched"
            assert state.dispatch_token == run_sent[0][1]
            assert store_to_utc(state.lease_until) == _FROZEN + timedelta(seconds=120)
            assert state.attempt_count == 0

    def test_concurrent_kicks_never_exceed_eight(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project = _make_project(db)
        for index in range(12):
            work = _make_work(db, project.id, url=f"https://example.com/conc/{index}")
            _work_state(db, project.id, work.id, priority=1)
        db.commit()

        results: list[int] = []
        results_lock = threading.Lock()
        start = threading.Barrier(4)

        def kick() -> None:
            start.wait()
            count = _dispatch(
                session_factory,
                run_sender=_noop_run_sender,
                work_sender=_noop_work_sender,
            )
            with results_lock:
                results.append(count)

        threads = [threading.Thread(target=kick) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # 确定性说明：进程锁贯穿「认领+提交」，未抢到锁的 kick 直接返回 0；
        # 抢到锁的 kick 提交后，后续 kick 的活动计数观察到 8 个 active，
        # 因此总和恒等于 8（并发 kick 永不超额认领）。
        assert sum(results) == 8
        assert _active_count(session_factory, _FROZEN) == 8
        assert all(count <= 8 for count in results)


class TestP0Barrier:
    def test_barrier_established_while_same_project_works_active(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id)
        _simulate_claim(
            db,
            _work_state(db, project.id, work.id, status="pending"),
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9500)
        db.commit()

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9500
                )
            ).scalar_one()
            assert run_state.status == "pending"
            assert run_state.dispatch_token is None
            project_state = _barrier_state(session_factory, project.id)
            assert project_state.run_barrier_active is True
            assert project_state.run_barrier_run_state_id == 9500
            assert project_state.run_barrier_token
            assert store_to_utc(project_state.run_barrier_lease_until) == (
                _FROZEN + timedelta(seconds=360)
            )
        # 排空屏障不占活动槽位：活动数只包含该 Work
        assert _active_count(session_factory, _FROZEN) == 1

    def test_run_not_dispatched_while_same_cycle_works_claimed(
        self, db, session_factory, monkeypatch
    ):
        """排空语义：同项目 Works 与本 cycle 预选并存时，RunState 延后派发。

        设计（Step 2 验收：「同项目有 running Work 时……RunState 保持 pending
        且不计活动数；Work 排空后的下一次 kick 才将 RunState 置 dispatched」）。
        实测缺陷：Works 候选在屏障建立前完成预选，同 cycle 认领时排空检查
        （仅在飞 Works）看不到即将认领的 Works，RunState 被提前派发；Run Actor
        入口复核（同项目活动 Works 为零）被同 cycle 认领的 Works 拦截，Run 停留
        dispatched 直到 120 秒交付租约过期才重派，期间屏障阻塞全部 Works
        （容量验收实测全项目 120 秒停滞）。本测试锁定修复：有同项目 Works 候选
        时 Run 不派发，排空后的下一次 kick 才派发。
        """
        _install_settings(monkeypatch)
        project = _make_project(db)
        for index in range(3):
            work = _make_work(
                db, project.id, url=f"https://example.com/drain/{index}"
            )
            _work_state(db, project.id, work.id, priority=1)
        _run_state(db, project.id, 9800)
        db.commit()

        work_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 3
        assert len(work_sent) == 3
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9800
                )
            ).scalar_one()
            # RunState 保持 pending（排空语义），屏障已建立等待排空
            assert run_state.status == "pending"
            assert run_state.dispatch_token is None
            project_state = _barrier_state(session_factory, project.id)
            assert project_state.run_barrier_active is True
            assert project_state.run_barrier_run_state_id == 9800
        # 排空屏障不占活动槽位：活动数只包含 3 个 Works
        assert _active_count(session_factory, _FROZEN) == 3

        # Works 排空（置 completed）后的下一次 kick 才派发 RunState
        with session_factory() as s:
            s.execute(
                update(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.project_id == project.id)
                .values(status="completed")
                .execution_options(synchronize_session=False)
            )
            s.commit()
        run_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=_noop_work_sender,
        )
        assert dispatched == 1
        assert len(run_sent) == 1
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9800
                )
            ).scalar_one()
            assert run_state.status == "dispatched"
            assert run_state.dispatch_token == run_sent[0][1]

    def test_barrier_lease_renewed_and_blocks_new_same_project_works(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        active_work = _make_work(db, project.id, url="https://example.com/active")
        _simulate_claim(
            db,
            _work_state(db, project.id, active_work.id, status="pending"),
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=2),
        )
        _run_state(db, project.id, 9600)
        db.commit()

        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        first_token = _barrier_state(session_factory, project.id).run_barrier_token

        later = _FROZEN + timedelta(seconds=60)
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
            now=later,
        )
        project_state = _barrier_state(session_factory, project.id)
        # 续租保留 token（Actor 完成 CAS 依赖同 token），仅刷新租约
        assert project_state.run_barrier_active is True
        assert project_state.run_barrier_token == first_token
        assert store_to_utc(project_state.run_barrier_lease_until) == later + timedelta(
            seconds=360
        )

        # 屏障期间同项目新 P1 不得派发
        new_work = _make_work(db, project.id, url="https://example.com/new")
        _work_state(db, project.id, new_work.id, priority=1)
        db.commit()
        sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: sent.append((wid, gen, token)),
            now=later,
        )
        assert dispatched == 0
        assert sent == []
        with session_factory() as s:
            new_state = s.get(WorkCitationWorkProjectionState, new_work.id)
            assert new_state.status == "pending"

    def test_drained_works_dispatch_run_with_same_barrier_token(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        active_work = _make_work(db, project.id, url="https://example.com/drain")
        work_state = _work_state(db, project.id, active_work.id, status="pending")
        _simulate_claim(
            db,
            work_state,
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9700)
        db.commit()

        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        # Work 排空：置 completed（不再属于活动）
        with session_factory() as s:
            s.execute(
                update(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.work_id == active_work.id)
                .values(status="completed", lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.commit()

        run_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=_noop_work_sender,
        )

        assert dispatched == 1
        assert len(run_sent) == 1
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9700
                )
            ).scalar_one()
            assert run_state.status == "dispatched"
            # 使用与屏障一致的 token 派发 RunState
            assert run_state.dispatch_token == run_sent[0][1]
            project_state = _barrier_state(session_factory, project.id)
            assert run_state.dispatch_token == project_state.run_barrier_token

    def test_barrier_drain_occupies_no_slot_and_other_projects_unaffected(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        work_a = _make_work(db, project_a.id, url="https://example.com/a-active")
        # A 项目在飞 Work 为 P2 类：不占用 P1 预留 7 槽，B 项目 P1 可全部使用
        _simulate_claim(
            db,
            _work_state(db, project_a.id, work_a.id, status="pending", priority=2),
            "work-a",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project_a.id, 9800)
        project_b = _make_project(db)
        for index in range(7):
            work = _make_work(db, project_b.id, url=f"https://example.com/b/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        # A 项目 P0 排空等待不占槽位；B 项目 7 件 P1 正常使用全部空闲槽位
        assert dispatched == 7
        assert run_sent == []
        assert len(work_sent) == 7
        with session_factory() as s:
            run_a = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9800
                )
            ).scalar_one()
            assert run_a.status == "pending"
        assert _active_count(session_factory, _FROZEN) == 8

    def test_barrier_released_when_run_state_terminal(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id)
        _simulate_claim(
            db,
            _work_state(db, project.id, work.id, status="pending"),
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9900)
        db.commit()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        # 模拟成功执行：RunState completed（_write_projection_completed 行为）
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == 9900)
                .values(status="completed", lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.commit()

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0
        project_state = _barrier_state(session_factory, project.id)
        assert project_state.run_barrier_active is False
        assert project_state.run_barrier_token is None

    def test_barrier_released_when_run_state_failed(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id)
        _simulate_claim(
            db,
            _work_state(db, project.id, work.id, status="pending"),
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9910)
        db.commit()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        # 终态失败（尝试次数耗尽）：屏障解除，Run 不再候选
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == 9910)
                .values(status="failed", attempt_count=4, lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.commit()

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0
        project_state = _barrier_state(session_factory, project.id)
        assert project_state.run_barrier_active is False

    def test_expired_barrier_released_and_reestablished_for_candidate_run(
        self, db, session_factory, monkeypatch
    ):
        """租约过期 → 恢复阶段先 token CAS 解除；Run 仍为 P0 候选时认领循环以
        新 token 重建屏障（跨周期重建 token 符合 §6.4，单次排空→dispatch 内连续）。"""
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id)
        _simulate_claim(
            db,
            _work_state(db, project.id, work.id, status="pending"),
            "work-tok",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9920)
        db.commit()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        first_token = _barrier_state(session_factory, project.id).run_barrier_token
        # 屏障租约过期（Scheduler 崩溃后恢复场景），RunState 仍 pending
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectProjectionState)
                .where(WorkCitationProjectProjectionState.project_id == project.id)
                .values(run_barrier_lease_until=_FROZEN - timedelta(seconds=30))
                .execution_options(synchronize_session=False)
            )
            s.commit()

        later = _FROZEN + timedelta(seconds=60)
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
            now=later,
        )

        assert dispatched == 0
        project_state = _barrier_state(session_factory, project.id)
        assert project_state.run_barrier_active is True
        assert project_state.run_barrier_token != first_token
        assert store_to_utc(project_state.run_barrier_lease_until) == later + timedelta(
            seconds=360
        )

    def test_retryable_failed_run_releases_barrier_and_unblocks_same_project_works(
        self, db, session_factory, monkeypatch
    ):
        """退避窗口内的可重试 failed 不得保持屏障：同项目新 Works 可立即派发。"""
        _install_settings(monkeypatch)
        project = _make_project(db)
        work_a = _make_work(db, project.id, url="https://example.com/backoff-a")
        _simulate_claim(
            db,
            _work_state(db, project.id, work_a.id, status="pending"),
            "work-a",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9921)
        db.commit()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        # Run 进入退避：attempt 未耗尽、next_retry_at 在未来；同项目 Work 排空
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == 9921)
                .values(
                    status="failed",
                    attempt_count=1,
                    next_retry_at=_FROZEN + timedelta(seconds=300),
                    lease_until=None,
                )
                .execution_options(synchronize_session=False)
            )
            s.execute(
                update(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.work_id == work_a.id)
                .values(status="completed", lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.commit()
        new_work = _make_work(db, project.id, url="https://example.com/backoff-b")
        _work_state(db, project.id, new_work.id, priority=1)
        db.commit()

        work_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
            now=_FROZEN + timedelta(seconds=60),
        )

        assert dispatched == 1
        assert [wid for wid, _gen, _token in work_sent] == [new_work.id]
        project_state = _barrier_state(session_factory, project.id)
        assert project_state.run_barrier_active is False
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9921
                )
            ).scalar_one()
            assert run_state.status == "failed"

    def test_barrier_reestablished_when_retryable_failed_becomes_due(
        self, db, session_factory, monkeypatch
    ):
        """退避到期后：恢复阶段已解除屏障 → 认领循环以新 token 重建并派发 Run。"""
        _install_settings(monkeypatch)
        project = _make_project(db)
        work_a = _make_work(db, project.id, url="https://example.com/due-a")
        _simulate_claim(
            db,
            _work_state(db, project.id, work_a.id, status="pending"),
            "work-a",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        _run_state(db, project.id, 9922)
        db.commit()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        first_token = _barrier_state(session_factory, project.id).run_barrier_token
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == 9922)
                .values(
                    status="failed",
                    attempt_count=1,
                    next_retry_at=_FROZEN + timedelta(seconds=300),
                    lease_until=None,
                )
                .execution_options(synchronize_session=False)
            )
            s.execute(
                update(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.work_id == work_a.id)
                .values(status="completed", lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.commit()

        # 退避窗口内：屏障解除且不再重建（Run 非候选）
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
            now=_FROZEN + timedelta(seconds=60),
        )
        assert _barrier_state(session_factory, project.id).run_barrier_active is False

        # 到期后：重建屏障并以屏障 token 派发 Run
        run_sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=_noop_work_sender,
            now=_FROZEN + timedelta(seconds=301),
        )
        assert dispatched == 1
        assert len(run_sent) == 1
        project_state = _barrier_state(session_factory, project.id)
        assert project_state.run_barrier_active is True
        assert project_state.run_barrier_token != first_token
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9922
                )
            ).scalar_one()
            assert run_state.status == "dispatched"
            assert run_state.dispatch_token == project_state.run_barrier_token

    def test_old_token_cannot_release_new_barrier(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        _run_state(db, project.id, 9930)
        db.commit()

        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        first_token = _barrier_state(session_factory, project.id).run_barrier_token

        # 模拟发送失败恢复：RunState 回 pending 且屏障被释放
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectionState)
                .where(WorkCitationProjectionState.run_id == 9930)
                .values(status="pending", dispatch_token=None, lease_until=None)
                .execution_options(synchronize_session=False)
            )
            s.execute(
                update(WorkCitationProjectProjectionState)
                .where(WorkCitationProjectProjectionState.project_id == project.id)
                .values(
                    run_barrier_active=False,
                    run_barrier_run_state_id=None,
                    run_barrier_token=None,
                    run_barrier_lease_until=None,
                )
                .execution_options(synchronize_session=False)
            )
            s.commit()

        # 下一次 kick 以新 token 重建屏障
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )
        current = _barrier_state(session_factory, project.id)
        assert current.run_barrier_active is True
        assert current.run_barrier_token != first_token

        # 旧 token 的过期释放（Run Actor 崩溃后遗留）必须无效果
        with session_factory() as s:
            s.execute(
                update(WorkCitationProjectProjectionState)
                .where(
                    WorkCitationProjectProjectionState.project_id == project.id,
                    WorkCitationProjectProjectionState.run_barrier_token
                    == first_token,
                )
                .values(
                    run_barrier_active=False,
                    run_barrier_run_state_id=None,
                    run_barrier_token=None,
                    run_barrier_lease_until=None,
                )
                .execution_options(synchronize_session=False)
            )
            s.commit()
        after = _barrier_state(session_factory, project.id)
        assert after.run_barrier_active is True
        assert after.run_barrier_token == current.run_barrier_token

    def test_p0_waits_for_freed_slot_when_all_slots_busy(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9940)
        project_b = _make_project(db)
        for index in range(8):
            work = _make_work(db, project_b.id, url=f"https://example.com/busy/{index}")
            _simulate_claim(
                db,
                _work_state(db, project_b.id, work.id, status="pending", priority=1),
                f"busy-{index}",
                lease_until=_FROZEN + timedelta(hours=1),
            )
        db.commit()

        sent: list = []
        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: sent.append(("run", rid, token)),
            work_sender=lambda wid, gen, token: sent.append(("work", wid, gen, token)),
        )

        # P0 不抢占正在运行的 P1：8 槽全满时等待释放槽位
        assert dispatched == 0
        assert sent == []
        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9940
                )
            ).scalar_one()
            assert run_state.status == "pending"
        assert _active_count(session_factory, _FROZEN) == 8


class TestSendFailureRecovery:
    def test_send_failure_restores_run_and_releases_barrier(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        _run_state(db, project.id, 9950)
        db.commit()

        with pytest.raises(RuntimeError, match="broker down"):
            _dispatch(
                session_factory,
                run_sender=lambda *_args: (_ for _ in ()).throw(
                    RuntimeError("broker down")
                ),
                work_sender=_noop_work_sender,
            )

        with session_factory() as s:
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9950
                )
            ).scalar_one()
            assert run_state.status == "pending"
            assert run_state.dispatch_token is None
            assert run_state.lease_until is None
            # 恢复不消耗执行尝试次数：dispatched 阶段不递增 attempt_count
            assert run_state.attempt_count == 0
            project_state = _barrier_state(session_factory, project.id)
            assert project_state.run_barrier_active is False
            assert project_state.run_barrier_token is None

    def test_send_failure_restores_remaining_dispatches_only(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9960)
        project_b = _make_project(db)
        works = []
        for index in range(3):
            work = _make_work(db, project_b.id, url=f"https://example.com/sf/{index}")
            _work_state(db, project_b.id, work.id, priority=1)
            works.append(work.id)
        db.commit()

        calls: list[int] = []
        work_ids: list[int] = []

        def failing_work_sender(work_id: int, generation: int, token: str) -> None:
            calls.append(work_id)
            work_ids.append(work_id)
            if len(calls) == 2:
                raise RuntimeError("broker unavailable")

        with pytest.raises(RuntimeError, match="broker unavailable"):
            _dispatch(
                session_factory,
                run_sender=_noop_run_sender,
                work_sender=failing_work_sender,
            )

        # 首个 work 已发送成功保持 dispatched；失败及后续 work 恢复为 pending
        assert work_ids == [works[0], works[1]]
        with session_factory() as s:
            for index, work_id in enumerate(works):
                state = s.get(WorkCitationWorkProjectionState, work_id)
                if index == 0:
                    assert state.status == "dispatched"
                    assert state.dispatch_token is not None
                else:
                    assert state.status == "pending"
                    assert state.dispatch_token is None
                    assert state.lease_until is None
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9960
                )
            ).scalar_one()
            assert run_state.status == "dispatched"


class TestSixtySecondRecovery:
    def test_reclaims_expired_dispatched_and_running(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(
            db,
            project_a.id,
            9970,
            status="running",
            lease_until=_FROZEN - timedelta(seconds=10),
        )
        project_b = _make_project(db)
        work = _make_work(db, project_b.id, url="https://example.com/expired")
        _simulate_claim(
            db,
            _work_state(db, project_b.id, work.id, status="pending"),
            "old-work-token",
            lease_until=_FROZEN - timedelta(seconds=10),
        )
        live_work = _make_work(db, project_b.id, url="https://example.com/live")
        _simulate_claim(
            db,
            _work_state(db, project_b.id, live_work.id, status="pending"),
            "live-work-token",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 2
        assert [rid for rid, _token in run_sent] == [9970]
        assert [wid for wid, _gen, _token in work_sent] == [work.id]
        with session_factory() as s:
            work_state = s.get(WorkCitationWorkProjectionState, work.id)
            assert work_state.status == "dispatched"
            assert work_state.dispatch_token == work_sent[0][2]
            assert store_to_utc(work_state.lease_until) == _FROZEN + timedelta(seconds=120)
            live_state = s.get(WorkCitationWorkProjectionState, live_work.id)
            assert live_state.status == "dispatched"
            assert live_state.dispatch_token == "live-work-token"
            run_state = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9970
                )
            ).scalar_one()
            assert run_state.status == "dispatched"

    def test_retries_due_failed_and_skips_future_and_terminal(
        self, db, session_factory, monkeypatch
    ):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(db, project_a.id, 9980, status="failed", attempt_count=2, lease_until=None)
        _run_state(db, project_a.id, 9990, status="failed", attempt_count=4, lease_until=None)
        project_b = _make_project(db)
        due_work = _make_work(db, project_b.id, url="https://example.com/due-failed")
        _work_state(
            db,
            project_b.id,
            due_work.id,
            priority=1,
            status="failed",
            attempt_count=1,
            next_retry_at=_FROZEN - timedelta(seconds=5),
        )
        future_work = _make_work(db, project_b.id, url="https://example.com/future-failed")
        _work_state(
            db,
            project_b.id,
            future_work.id,
            priority=1,
            status="failed",
            attempt_count=1,
            next_retry_at=_FROZEN + timedelta(seconds=300),
        )
        terminal_work = _make_work(db, project_b.id, url="https://example.com/terminal-failed")
        _work_state(
            db,
            project_b.id,
            terminal_work.id,
            priority=1,
            status="failed",
            attempt_count=4,
            next_retry_at=None,
        )
        db.commit()

        work_sent: list = []
        run_sent: list = []

        dispatched = _dispatch(
            session_factory,
            run_sender=lambda rid, token: run_sent.append((rid, token)),
            work_sender=lambda wid, gen, token: work_sent.append((wid, gen, token)),
        )

        assert dispatched == 2
        assert [wid for wid, _gen, _token in work_sent] == [due_work.id]
        assert [rid for rid, _token in run_sent] == [9980]
        with session_factory() as s:
            assert s.get(WorkCitationWorkProjectionState, future_work.id).status == "failed"
            assert s.get(WorkCitationWorkProjectionState, terminal_work.id).status == "failed"
            terminal_run = s.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == 9990
                )
            ).scalar_one()
            assert terminal_run.status == "failed"

    def test_recovery_path_does_not_touch_citation_event_daily(
        self, db, session_factory, monkeypatch
    ):
        """守卫：60 秒恢复路径不得查询 Citation/Event/Daily 大表（SQL 捕获断言）。"""
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        _run_state(
            db,
            project_a.id,
            9995,
            status="failed",
            attempt_count=2,
            lease_until=None,
        )
        project_b = _make_project(db)
        work = _make_work(db, project_b.id)
        _simulate_claim(
            db,
            _work_state(db, project_b.id, work.id, status="pending"),
            "old-token",
            lease_until=_FROZEN - timedelta(seconds=10),
        )
        db.commit()

        engine = session_factory().get_bind()
        statements: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _capture_sql(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        statements.clear()
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        joined = "\n".join(statements)
        assert "geo_work_citation_event" not in joined
        assert "geo_work_citation_daily" not in joined
        assert "geo_observation_citation" not in joined

    def test_idle_scan_is_bounded_without_candidates(self, db, session_factory, monkeypatch):
        _install_settings(monkeypatch)
        _make_project(db)
        db.commit()

        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0


class TestStructuredLogEvents:
    """Task 11 可观测性：认领/发送失败/屏障等待结构化事件（extra 字段 + token 只记 hash）。"""

    @staticmethod
    def _events(caplog, name: str) -> list:
        return [
            r
            for r in caplog.records
            if getattr(r, "event", None) == name
        ]

    def test_claim_event_logged_for_run_and_work(
        self, db, session_factory, monkeypatch, caplog
    ):
        _install_settings(monkeypatch)
        project_a = _make_project(db)
        run_id = 9101
        run_state = _run_state(db, project_a.id, run_id)
        run_state.created_at = _FROZEN - timedelta(minutes=5)
        project_b = _make_project(db)
        work = _make_work(db, project_b.id, url="https://example.com/ev1")
        _work_state(
            db,
            project_b.id,
            work.id,
            priority=1,
            requested_at=_FROZEN - timedelta(minutes=2),
        )
        db.commit()

        caplog.set_level(logging.INFO)
        _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        claims = self._events(caplog, "projection_dispatch_claim")
        assert len(claims) == 2
        run_claim = next(c for c in claims if c.subject_type == "run")
        assert run_claim.project_id == project_a.id
        assert run_claim.duration_ms >= 300_000
        assert len(run_claim.token_hash) == 12
        assert all(ch in "0123456789abcdef" for ch in run_claim.token_hash)
        work_claim = next(c for c in claims if c.subject_type == "work")
        assert work_claim.project_id == project_b.id
        assert work_claim.duration_ms >= 120_000
        assert len(work_claim.token_hash) == 12
        with session_factory() as s:
            run_token = s.execute(
                select(WorkCitationProjectionState.dispatch_token).where(
                    WorkCitationProjectionState.run_id == run_id
                )
            ).scalar_one()
            work_token = s.execute(
                select(WorkCitationWorkProjectionState.dispatch_token).where(
                    WorkCitationWorkProjectionState.work_id == work.id
                )
            ).scalar_one()
        joined = "\n".join(r.getMessage() for r in caplog.records)
        assert run_token not in joined
        assert work_token not in joined

    def test_send_failure_event_logged_with_token_hash(
        self, db, session_factory, monkeypatch, caplog
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        work = _make_work(db, project.id, url="https://example.com/ev2")
        _work_state(db, project.id, work.id, priority=1)
        db.commit()

        caplog.set_level(logging.INFO)

        def boom(work_id, generation, token):
            raise RuntimeError("broker down")

        with pytest.raises(RuntimeError):
            _dispatch(
                session_factory,
                run_sender=_noop_run_sender,
                work_sender=boom,
            )

        failures = self._events(caplog, "projection_dispatch_send_failure")
        assert len(failures) == 1
        record = failures[0]
        assert record.subject_type == "work"
        assert record.project_id == project.id
        assert record.duration_ms >= 0
        assert len(record.token_hash) == 12
        assert all(ch in "0123456789abcdef" for ch in record.token_hash)
        # token 只允许以 hash 出现：任何日志消息不得包含 32 位十六进制完整 token
        joined = "\n".join(r.getMessage() for r in caplog.records)
        assert not re.search(r"\b[0-9a-f]{32}\b", joined)

    def test_barrier_wait_event_logged_when_same_project_works_inflight(
        self, db, session_factory, monkeypatch, caplog
    ):
        _install_settings(monkeypatch)
        project = _make_project(db)
        run_state = _run_state(db, project.id, 9102)
        run_state.created_at = _FROZEN - timedelta(minutes=7)
        work = _make_work(db, project.id, url="https://example.com/ev3")
        _work_state(
            db,
            project.id,
            work.id,
            priority=1,
            status="running",
            lease_until=_FROZEN + timedelta(hours=1),
        )
        db.commit()

        caplog.set_level(logging.INFO)
        dispatched = _dispatch(
            session_factory,
            run_sender=_noop_run_sender,
            work_sender=_noop_work_sender,
        )

        assert dispatched == 0
        waits = self._events(caplog, "projection_barrier_wait")
        assert len(waits) == 1
        record = waits[0]
        assert record.subject_type == "run"
        assert record.project_id == project.id
        assert record.duration_ms >= 420_000
        assert len(record.token_hash) == 12


# ---------------------------------------------------------------------------
# Task 10：投影恢复合并执行（execute_projection_recovery_branches，设计 §13.2）
# ---------------------------------------------------------------------------


from app.geo_monitoring.services import work_citation_projection as projection_service  # noqa: E402
from app.geo_monitoring.services import work_link_checker as link_checker_service  # noqa: E402


def _recovery_settings(projection: bool, tracking: bool, link_check: bool) -> SimpleNamespace:
    return SimpleNamespace(
        WORK_CITATION_PROJECTION_ENABLED=projection,
        WORK_CITATION_TRACKING_ENABLED=tracking,
        WORK_TRACKING_LINK_CHECK_ENABLED=link_check,
    )


@pytest.mark.parametrize(
    "projection,tracking,link_check,proj_calls,link_calls",
    [
        (False, False, False, 0, 0),
        (True, False, False, 1, 0),
        (False, True, True, 0, 1),
        (True, True, True, 1, 1),
    ],
)
def test_recovery_branches_follow_or_gate(
    monkeypatch,
    session_factory,
    projection,
    tracking,
    link_check,
    proj_calls,
    link_calls,
):
    """projection_branch OR link_check_branch；两分支均开时分别执行、分别计数。"""
    counts = {"projection": 0, "link": 0}

    def _fake_projection(session_factory):
        counts["projection"] += 1
        return 3

    def _fake_link(*, session_factory, maintenance_timezone=None):
        assert maintenance_timezone == "Asia/Shanghai"
        counts["link"] += 1
        return 2

    monkeypatch.setattr(
        projection_service, "work_citation_projection_scan_callback", _fake_projection
    )
    monkeypatch.setattr(link_checker_service, "work_link_check_scan_callback", _fake_link)

    result = projection_service.execute_projection_recovery_branches(
        session_factory,
        _recovery_settings(projection, tracking, link_check),
        maintenance_timezone="Asia/Shanghai",
    )
    assert counts == {"projection": proj_calls, "link": link_calls}
    assert result.projection_dispatched == 3 * proj_calls
    assert result.link_checks_dispatched == 2 * link_calls
    assert result.branch_errors == ()


def test_recovery_branches_isolate_failures(monkeypatch, session_factory):
    """一分支失败不抹掉另一分支结果：错误单独记录，另一分支照常计数。"""
    link_count = {"n": 0}

    def _boom(_session_factory):
        raise RuntimeError("projection branch boom")

    def _fake_link(*, session_factory, maintenance_timezone=None):
        link_count["n"] += 1
        return 2

    monkeypatch.setattr(
        projection_service, "work_citation_projection_scan_callback", _boom
    )
    monkeypatch.setattr(link_checker_service, "work_link_check_scan_callback", _fake_link)

    result = projection_service.execute_projection_recovery_branches(
        session_factory,
        _recovery_settings(True, True, True),
        maintenance_timezone="Asia/Shanghai",
    )
    assert link_count["n"] == 1
    assert result.projection_dispatched == 0
    assert result.link_checks_dispatched == 2
    assert len(result.branch_errors) == 1
    assert "projection" in result.branch_errors[0]


def test_recovery_branches_none_enabled_returns_zeroes(monkeypatch, session_factory):
    result = projection_service.execute_projection_recovery_branches(
        session_factory,
        _recovery_settings(False, False, False),
        maintenance_timezone="Asia/Shanghai",
    )
    assert result.projection_dispatched == 0
    assert result.link_checks_dispatched == 0
    assert result.branch_errors == ()
