"""统一投影派发器：8 槽全局背压、P0/P1 硬配额与可恢复 P0 Barrier。

职责（设计 §10.3 / §10.4）：
- 全局在飞上限（默认 8）由两张状态表的 ``dispatched/running + 有效租约`` 行共同
  构成；P0（Run 级）与 P1（作品级，priority=1）并存时 P0 预留 1 槽、P1 预留
  7 槽，无 P0 候选时 P1 可用全部 8 槽，P2/P3 只借用 P0/P1 空闲槽位；
- P0 候选项目存在在飞 Works 时，先在 ``geo_work_citation_project_projection_state``
  以 ``run_state_id + token + lease`` 建立屏障等待排空，RunState 保持 pending 且
  不占活动槽位；排空后在同一短事务把 RunState 置 ``dispatched`` 并沿用屏障 token；
- 认领循环在全局调度锁内（PostgreSQL 事务级 advisory lock；SQLite 进程锁）：
  仅屏障回收/续租、活动计数与候选 CAS 在锁内；Broker 发送在事务提交后进行，
  发送失败按 token CAS 恢复为可重试并释放 P0 屏障，绝不允许丢失任务或消耗
  执行尝试次数；
- 60 秒恢复语义：回收过期 ``dispatched/running``、处理到期 ``failed.next_retry_at``、
  续租排空中的屏障；本模块不补建缺失 RunState、不扫描 Citation/Event/Daily、
  不执行 URL 周期复查（属后续维护任务）。

唯一认领函数：``dispatch_available_projection_tasks``（即时 kick 与 60 秒扫描
共用同一入口），``kick_work_citation_projection_dispatch`` 是生产环境壳。
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Literal
from uuid import uuid4

from sqlalchemy import and_, exists, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)

logger = logging.getLogger(__name__)

_PENDING = "pending"
_DISPATCHED = "dispatched"
_RUNNING = "running"
_COMPLETED = "completed"
_STALE = "stale"
_FAILED = "failed"

# P2/P3 借槽闸门：最老可派发 P1 等待超过该时长后停止派发 P2/P3（设计 §10.2）
_P1_STARVATION_GATE_SECONDS = 600

# 全局调度锁 key（与 schedules.py 相同的 sha256 派生约定）
_SCHEDULING_LOCK_KEY = "work_citation_projection_dispatch"

# SQLite 测试库进程锁：与 PG 事务级 advisory lock 同语义的并发互斥（dialect 分支约定）
_SQLITE_PROCESS_LOCK = threading.Lock()

# 设置缺省兜底（与 app/core/config.py 默认值一致）：Worker/调度器测试以部分
# SimpleNamespace 打桩时缺少配额键，必须用 getattr 容错读取（scheduler/jobs.py 先例）。
_DEFAULTS = {
    "WORK_CITATION_PROJECTION_ENABLED": False,
    "WORK_CITATION_PROJECTION_BATCH_SIZE": 100,
    "WORK_CITATION_PROJECTION_MAX_IN_FLIGHT": 8,
    "WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS": 7,
    "WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS": 1,
    "WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED": True,
    "WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS": 120,
    "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS": 360,
    "WORK_CITATION_PROJECTION_MAX_ATTEMPTS": 4,
}


@dataclass(frozen=True, slots=True)
class ProjectionDispatch:
    """认领成功、待事务提交后发送的派发事件。"""

    subject_type: Literal["run", "work"]
    subject_id: int
    generation: int | None
    dispatch_token: str
    project_id: int


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _token_hash(token: str) -> str:
    """token 只以短 hash 进入日志（可关联状态行，绝不泄露完整 token）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def log_projection_event(
    logger: logging.Logger,
    event: str,
    *,
    project_id: int,
    subject_type: str,
    duration_ms: int,
    token: str | None = None,
) -> None:
    """结构化观测事件：``extra={"event", "project_id", "subject_type", "duration_ms"}``。

    任务 11 可观测性契约（设计 §14.2）：Dispatcher/Actors/维护以统一 extra 记录
    认领、发送失败、执行完成、锁超时、补位延迟、barrier 等待与对账水位推进。
    """
    record = {
        "event": event,
        "project_id": int(project_id),
        "subject_type": subject_type,
        "duration_ms": int(duration_ms),
    }
    if token is not None:
        record["token_hash"] = _token_hash(token)
    logger.info(
        "work citation projection event=%s subject_type=%s project_id=%s",
        event,
        subject_type,
        project_id,
        extra=record,
    )


@dataclass(frozen=True, slots=True)
class _CollectResult:
    dispatches: list[ProjectionDispatch]
    # run 派发对应的项目 id（发送失败恢复屏障时需要）
    run_project_ids: dict[int, int]


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _setting(settings, key: str):
    return getattr(settings, key, _DEFAULTS[key])


def _is_postgresql(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _try_acquire_global_lock(db: Session) -> bool:
    """尝试获取全局调度锁：PG 用事务级 advisory lock，其他方言用进程锁。

    非阻塞语义：拿不到锁说明另一派发器正在认领，本轮直接跳过（返回 0），
    保证并发 kick 的活动认领总数永不超过上限。
    """
    if _is_postgresql(db):
        digest = hashlib.sha256(_SCHEDULING_LOCK_KEY.encode("utf-8")).digest()[:8]
        lock_key = int.from_bytes(digest, "big") & 0x7FFFFFFFFFFFFFFF
        return bool(
            db.execute(
                text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
                {"lock_key": lock_key},
            ).scalar()
        )
    return _SQLITE_PROCESS_LOCK.acquire(blocking=False)


def _release_global_lock(db: Session) -> None:
    if not _is_postgresql(db):
        _SQLITE_PROCESS_LOCK.release()


def dispatch_available_projection_tasks(
    session_factory,
    *,
    run_sender: Callable[[int, str], None],
    work_sender: Callable[[int, int, str], None],
    now: datetime | None = None,
) -> int:
    """唯一认领函数：在全局调度锁内认领候选并提交，提交后按序发送 Broker。

    返回成功发送的派发数量；任一发送失败会按 token CAS 恢复失败及后续全部未发送
    认领（Run 同步释放 P0 屏障），并向上抛出原异常。
    """
    settings = _settings()
    if not _setting(settings, "WORK_CITATION_PROJECTION_ENABLED"):
        return 0
    if now is None:
        now = now_utc()

    with session_factory() as db:
        if not _try_acquire_global_lock(db):
            return 0
        try:
            result = _collect_dispatches(db, settings, now)
            db.commit()
        finally:
            _release_global_lock(db)
    return _send_dispatches(
        session_factory, result.dispatches, result.run_project_ids, run_sender, work_sender
    )


def kick_work_citation_projection_dispatch(session_factory=None) -> int:
    """生产环境派发入口：60 秒扫描与即时 kick 共用；默认使用应用 session factory。

    Run 发送走 ``rebuild_run_work_citation_projection``（既有 Actor）；Work 发送走
    ``rebuild_work_citation_projection``（后续任务实现的 Actor，惰性导入）。
    """
    if session_factory is None:
        from app.core.database import SessionLocal

        session_factory = SessionLocal

    from app.worker.actors.work_tracking import rebuild_run_work_citation_projection

    def run_sender(run_id: int, token: str) -> None:
        rebuild_run_work_citation_projection.send(run_id, token)

    def work_sender(work_id: int, generation: int, token: str) -> None:
        from app.worker.actors.work_tracking import rebuild_work_citation_projection

        rebuild_work_citation_projection.send(work_id, generation, token)

    return dispatch_available_projection_tasks(
        session_factory,
        run_sender=run_sender,
        work_sender=work_sender,
    )


# ---------------------------------------------------------------- 锁内认领阶段


def _collect_dispatches(
    db: Session, settings, now: datetime
) -> _CollectResult:
    """锁内阶段：屏障回收 → 活动计数 → 候选筛选（FOR UPDATE SKIP LOCKED）→ 认领 CAS。"""
    barrier_enabled = _setting(
        settings, "WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED"
    )
    batch = _setting(settings, "WORK_CITATION_PROJECTION_BATCH_SIZE")
    max_attempts = _setting(settings, "WORK_CITATION_PROJECTION_MAX_ATTEMPTS")

    if barrier_enabled:
        _recover_barriers(db, settings, now)

    active_runs, active_p1_works, active_works = _count_active(db, now)
    max_in_flight = _setting(settings, "WORK_CITATION_PROJECTION_MAX_IN_FLIGHT")
    free = max(0, max_in_flight - active_runs - active_works)

    run_candidates = _select_run_candidates(db, now, batch, max_attempts, barrier_enabled)
    work_candidates = _select_work_candidates(db, now, batch, max_attempts, barrier_enabled)
    p1_candidates = [c for c in work_candidates if c.priority == 1]
    p23_candidates = [c for c in work_candidates if c.priority > 1]

    has_p0 = bool(run_candidates)
    has_p1 = bool(p1_candidates)
    has_p23 = bool(p23_candidates)
    if has_p0 and (has_p1 or has_p23):
        # P0/P1 并存：P0 预留 1 槽、P1 预留 7 槽（config 校验保证二者之和 = 上限）
        run_cap = _setting(settings, "WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS")
        work_cap = _setting(settings, "WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS")
    else:
        # 只有一类候选时可用全部槽位
        run_cap = max_in_flight
        work_cap = max_in_flight

    dispatches: list[ProjectionDispatch] = []
    run_project_ids: dict[int, int] = {}
    remaining = free

    # 1) P0 认领：先建/续屏障（排空管理），排空且有空槽才派发 RunState
    run_claim_budget = min(remaining, max(0, run_cap - active_runs))
    run_claimed = 0
    for candidate in run_candidates:
        if run_claimed >= run_claim_budget and not barrier_enabled:
            break
        if barrier_enabled:
            if _barrier_guarded_by_other_run(db, candidate.project_id, candidate.run_id, now):
                continue
            token = _renew_or_takeover_barrier(
                db,
                settings,
                candidate.project_id,
                candidate.run_id,
                now,
            )
            if _project_has_inflight_works(db, candidate.project_id, now):
                # 同项目 Works 尚未排空：屏障等待，不占活动槽位
                log_projection_event(
                    logger,
                    "projection_barrier_wait",
                    project_id=candidate.project_id,
                    subject_type="run",
                    duration_ms=_wait_ms(candidate, now),
                    token=token,
                )
                continue
            if _project_has_selected_works(candidate.project_id, work_candidates):
                # 本 cycle 预选含同项目 Works（步骤 2 即将认领），同样未排空：
                # 若此刻派发 RunState，Run Actor 入口复核（同项目活动 Works 为零）
                # 会被同 cycle 认领的 Works 拦截，Run 停留 dispatched 直到 120 秒
                # 交付租约过期才重派，期间屏障阻塞全部 Works（容量验收实测全项目
                # 120 秒停滞）。按设计「Work 排空后的下一次 kick 才将 RunState 置
                # dispatched」延后派发，本次 kick 只认领 Works。
                log_projection_event(
                    logger,
                    "projection_barrier_wait",
                    project_id=candidate.project_id,
                    subject_type="run",
                    duration_ms=_wait_ms(candidate, now),
                    token=token,
                )
                continue
        else:
            token = uuid4().hex
        if run_claimed >= run_claim_budget:
            continue
        if _claim_run_dispatched(db, settings, candidate.run_id, token, now):
            dispatches.append(
                ProjectionDispatch("run", candidate.run_id, None, token, candidate.project_id)
            )
            run_project_ids[candidate.run_id] = candidate.project_id
            run_claimed += 1
            remaining -= 1
            log_projection_event(
                logger,
                "projection_dispatch_claim",
                project_id=candidate.project_id,
                subject_type="run",
                duration_ms=_wait_ms(candidate, now),
                token=token,
            )

    # 2) P1 认领（P1 类在飞总量不超预留槽数，含既有在飞 P1 Works）
    p1_claim_budget = min(remaining, max(0, work_cap - active_p1_works))
    p1_claimed = 0
    for candidate in p1_candidates:
        if p1_claimed >= p1_claim_budget:
            break
        token = uuid4().hex
        if _claim_work_dispatched(db, settings, candidate, token, now):
            dispatches.append(
                ProjectionDispatch(
                    "work",
                    candidate.work_id,
                    candidate.requested_generation,
                    token,
                    candidate.project_id,
                )
            )
            p1_claimed += 1
            remaining -= 1
            log_projection_event(
                logger,
                "projection_dispatch_claim",
                project_id=candidate.project_id,
                subject_type="work",
                duration_ms=_wait_ms(candidate, now),
                token=token,
            )

    # 3) P2/P3 借用 P0/P1 空闲槽位（最老 P1 等待超过 10 分钟时暂停借用）
    if p23_candidates and not _p1_starvation_active(p1_candidates, now):
        for candidate in p23_candidates:
            if remaining <= 0:
                break
            token = uuid4().hex
            if _claim_work_dispatched(db, settings, candidate, token, now):
                dispatches.append(
                    ProjectionDispatch(
                        "work",
                        candidate.work_id,
                        candidate.requested_generation,
                        token,
                        candidate.project_id,
                    )
                )
                remaining -= 1
                log_projection_event(
                    logger,
                    "projection_dispatch_claim",
                    project_id=candidate.project_id,
                    subject_type="work",
                    duration_ms=_wait_ms(candidate, now),
                    token=token,
                )

    return _CollectResult(dispatches=dispatches, run_project_ids=run_project_ids)


def _wait_ms(candidate, now: datetime) -> int:
    """候选认领/屏障等待毫秒数：Work 从 ``requested_at`` 起算，Run 从状态创建起算。"""
    if isinstance(candidate, WorkCitationWorkProjectionState):
        started = store_to_utc(candidate.requested_at)
    else:
        started = store_to_utc(candidate.created_at)
    return max(0, int((now - started).total_seconds() * 1000))


def _recover_barriers(db: Session, settings, now: datetime) -> None:
    """回收/续租全部激活屏障（设计 §6.4 解除语义，与 brief Step 2「租约过期均解除」一致）。

    - barrier 租约过期 → token CAS 解除（CAS 先核对 run_state_id + token 与真实
      RunState，旧 token 永不解除新屏障）；
    - RunState 为 failed（退避/可重试/终态）、completed、stale 或缺失 → 解除
      （退避期间不保持屏障，同项目新 Works 可派发；重试到期后由认领循环重建）；
    - 仅 RunState 为 pending/dispatched/running 且 barrier 租约仍有效 → 续租并
      保留 token（排空→dispatch 周期内 token 连续性由本分支保证）。

    注：``run_barrier_run_state_id`` 存的是 MonitorRun 主键 run_id（非状态行 PK）；
    Task 5 Actor 的 §9.3 交叉核对以 run_id 匹配真实 RunState。
    """
    target = WorkCitationProjectProjectionState
    batch = _setting(settings, "WORK_CITATION_PROJECTION_BATCH_SIZE")
    rows = db.execute(
        select(target).where(target.run_barrier_active.is_(True)).limit(batch)
    ).scalars().all()
    for row in rows:
        run_status = db.execute(
            select(WorkCitationProjectionState.status).where(
                WorkCitationProjectionState.run_id == row.run_barrier_run_state_id
            )
        ).scalar_one_or_none()
        lease_valid = (
            row.run_barrier_lease_until is not None
            and store_to_utc(row.run_barrier_lease_until) > now
        )
        if run_status in (_PENDING, _DISPATCHED, _RUNNING) and lease_valid:
            lease = now + timedelta(
                seconds=_setting(settings, "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS")
            )
            db.execute(
                update(target)
                .where(
                    target.project_id == row.project_id,
                    target.run_barrier_run_state_id == row.run_barrier_run_state_id,
                    target.run_barrier_token == row.run_barrier_token,
                )
                .values(run_barrier_lease_until=lease)
                .execution_options(synchronize_session=False)
            )
        else:
            _release_barrier(
                db, row.project_id, row.run_barrier_run_state_id, row.run_barrier_token
            )


def _release_barrier(db: Session, project_id: int, run_state_id: int | None, token: str | None) -> None:
    """token CAS 释放屏障；旧 token 永不解除新屏障。"""
    target = WorkCitationProjectProjectionState
    db.execute(
        update(target)
        .where(
            target.project_id == project_id,
            target.run_barrier_run_state_id == run_state_id,
            target.run_barrier_token == token,
        )
        .values(
            run_barrier_active=False,
            run_barrier_run_state_id=None,
            run_barrier_token=None,
            run_barrier_lease_until=None,
        )
        .execution_options(synchronize_session=False)
    )


def renew_run_projection_barrier(
    db: Session,
    project_id: int,
    run_id: int,
    token: str,
    now: datetime | None = None,
) -> bool:
    """token CAS 续租 P0 barrier（Task 5 Run Actor 计算期间按固定间隔调用）。

    仅当屏障仍归属同一 Run 且持有同 token（未激活/已释放/被新 token 接管时
    不命中）才延长 ``run_barrier_lease_until``；命中返回 True。Actor 发现返回
    False 时不得以新 token 接管，屏障周期交给 Dispatcher 排空循环管理。
    """
    if now is None:
        now = now_utc()
    target = WorkCitationProjectProjectionState
    lease = now + timedelta(
        seconds=_setting(_settings(), "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS")
    )
    result = db.execute(
        update(target)
        .where(
            target.project_id == project_id,
            target.run_barrier_active.is_(True),
            target.run_barrier_run_state_id == run_id,
            target.run_barrier_token == token,
        )
        .values(run_barrier_lease_until=lease)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def release_run_projection_barrier(
    db: Session, project_id: int, run_id: int, token: str
) -> None:
    """token CAS 释放 P0 barrier（Run Actor 完成/失败/superseded 后调用）。

    同 token 才解除；屏障已被新 token 接管时不触碰，扫描器会按新 Run 周期
    管理该屏障。
    """
    _release_barrier(db, project_id, run_id, token)


def _barrier_guarded_by_other_run(
    db: Session, project_id: int, run_id: int, now: datetime
) -> bool:
    """同项目已有其他 Run 的激活屏障（有效租约）时，本 Run 候选不得抢占。"""
    target = WorkCitationProjectProjectionState
    guarded_run_id = db.execute(
        select(target.run_barrier_run_state_id).where(
            target.project_id == project_id,
            target.run_barrier_active.is_(True),
            target.run_barrier_lease_until.is_not(None),
            target.run_barrier_lease_until > now,
        )
    ).scalar_one_or_none()
    return guarded_run_id is not None and guarded_run_id != run_id


def _renew_or_takeover_barrier(
    db: Session, settings, project_id: int, run_id: int, now: datetime
) -> str:
    """屏障续租或接管：同一 Run 且租约有效 → 仅续租并保留 token（Actor 完成 CAS
    依赖同 token）；无行/非激活/租约过期/其他 Run → 以新 token 接管（upsert）。"""
    target = WorkCitationProjectProjectionState
    lease = now + timedelta(
        seconds=_setting(settings, "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS")
    )
    token = db.execute(
        update(target)
        .where(
            target.project_id == project_id,
            target.run_barrier_active.is_(True),
            target.run_barrier_run_state_id == run_id,
            target.run_barrier_lease_until.is_not(None),
            target.run_barrier_lease_until > now,
        )
        .values(run_barrier_lease_until=lease)
        .returning(target.run_barrier_token)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if token is not None:
        return str(token)

    # 接管分支（新 token）：_recover_barriers 先于本循环执行——活跃且租约有效的
    # 屏障已被续租，本分支不会命中「同 Run 租约有效」的过期情形；租约过期或 Run
    # 状态不合（failed/终态/缺失）的屏障已被 token CAS 解除，其他 Run 的屏障已被
    # _barrier_guarded_by_other_run 过滤。因此此处仅剩 fresh 路径（屏障从未建立、
    # 已解除或无行）；跨退避重建屏障也走此分支，符合 §6.4「解除后待下次可重试
    # 再建立」，token 连续性只需存在于单次排空→dispatch 周期内。
    fresh_token = uuid4().hex
    values = {
        "project_id": project_id,
        "run_barrier_active": True,
        "run_barrier_run_state_id": run_id,
        "run_barrier_token": fresh_token,
        "run_barrier_lease_until": lease,
    }
    conflict_set = {
        "run_barrier_active": True,
        "run_barrier_run_state_id": run_id,
        "run_barrier_token": fresh_token,
        "run_barrier_lease_until": lease,
    }
    if _is_postgresql(db):
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(target).values(**values).on_conflict_do_update(
            index_elements=[target.project_id],
            set_=conflict_set,
        )
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt = sqlite_insert(target).values(**values).on_conflict_do_update(
            index_elements=[target.project_id],
            set_=conflict_set,
        )
    db.execute(stmt)
    return fresh_token


def _project_has_selected_works(project_id: int, work_candidates) -> bool:
    """本 cycle 预选 Works 中是否含同项目候选（步骤 2 即将认领、尚未在飞）。

    与 ``_project_has_inflight_works`` 互补：在飞检查覆盖既往 cycle 的 Works，
    本检查覆盖同 cycle 即将认领的 Works，两者并集才是 Run 派发前需要排空的
    全部在飞集合（设计「排空且有空槽才派发 RunState」）。
    """
    return any(
        candidate.project_id == project_id for candidate in work_candidates
    )


def _project_has_inflight_works(db: Session, project_id: int, now: datetime) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.project_id == project_id,
            WorkCitationWorkProjectionState.status.in_((_DISPATCHED, _RUNNING)),
            WorkCitationWorkProjectionState.lease_until.is_not(None),
            WorkCitationWorkProjectionState.lease_until > now,
        )
    )
    return bool(count)


def _count_active(db: Session, now: datetime) -> tuple[int, int, int]:
    """返回 (在飞 Run 数, 在飞 P1 Works 数, 在飞 Works 总数)。"""
    active_condition = (
        WorkCitationWorkProjectionState.status.in_((_DISPATCHED, _RUNNING)),
        WorkCitationWorkProjectionState.lease_until.is_not(None),
        WorkCitationWorkProjectionState.lease_until > now,
    )
    run_active = db.scalar(
        select(func.count())
        .select_from(WorkCitationProjectionState)
        .where(
            WorkCitationProjectionState.status.in_((_DISPATCHED, _RUNNING)),
            WorkCitationProjectionState.lease_until.is_not(None),
            WorkCitationProjectionState.lease_until > now,
        )
    )
    work_active = db.scalar(
        select(func.count()).select_from(WorkCitationWorkProjectionState).where(*active_condition)
    )
    p1_active = db.scalar(
        select(func.count())
        .select_from(WorkCitationWorkProjectionState)
        .where(*active_condition, WorkCitationWorkProjectionState.priority == 1)
    )
    return int(run_active or 0), int(p1_active or 0), int(work_active or 0)


def _candidate_conditions(
    model, now: datetime, max_attempts: int, *, include_stale: bool = False
):
    """候选判定：pending / 交付或执行租约过期的 dispatched、running / 到期可重试 failed。

    ``stale`` 仅适用于作品级状态：已有快照的作品请求新一代重建时会进入该状态，
    但 RunState 的 stale 表示运行级水位不可用，不能重新派发。
    """
    return or_(
        model.status == _PENDING,
        and_(
            model.status.in_((_DISPATCHED, _RUNNING)),
            model.lease_until.is_not(None),
            model.lease_until <= now,
        ),
        and_(
            model.status == _FAILED,
            model.attempt_count < max_attempts,
            or_(
                model.next_retry_at.is_(None),
                model.next_retry_at <= now,
            ),
        ),
        *([model.status == _STALE] if include_stale else []),
    )


def _project_has_active_barrier(db: Session, now: datetime):
    """Works 候选排除条件：项目存在激活且租约有效的屏障。"""
    target = WorkCitationProjectProjectionState
    return (
        select(target.project_id)
        .where(
            target.project_id == WorkCitationWorkProjectionState.project_id,
            target.run_barrier_active.is_(True),
            target.run_barrier_lease_until.is_not(None),
            target.run_barrier_lease_until > now,
        )
        .correlate(WorkCitationWorkProjectionState)
    )


def _select_run_candidates(
    db: Session, now: datetime, batch: int, max_attempts: int, barrier_enabled: bool
):
    stmt = (
        select(WorkCitationProjectionState)
        .where(_candidate_conditions(WorkCitationProjectionState, now, max_attempts))
        .order_by(
            WorkCitationProjectionState.lease_until.asc().nullsfirst(),
            WorkCitationProjectionState.id,
        )
        .limit(batch)
    )
    if barrier_enabled:
        # 同项目已有其他 Run 的激活屏障时排除（防止同项目多 Run 互抢屏障）
        target = WorkCitationProjectProjectionState
        other_barrier = (
            select(target.project_id)
            .where(
                target.project_id == WorkCitationProjectionState.project_id,
                target.run_barrier_active.is_(True),
                target.run_barrier_lease_until.is_not(None),
                target.run_barrier_lease_until > now,
                target.run_barrier_run_state_id != WorkCitationProjectionState.run_id,
            )
            .correlate(WorkCitationProjectionState)
        )
        stmt = stmt.where(~exists(other_barrier))
    if _is_postgresql(db):
        stmt = stmt.with_for_update(skip_locked=True)
    return db.execute(stmt).scalars().all()


def _select_work_candidates(
    db: Session, now: datetime, batch: int, max_attempts: int, barrier_enabled: bool
):
    stmt = (
        select(WorkCitationWorkProjectionState)
        .where(
            _candidate_conditions(
                WorkCitationWorkProjectionState,
                now,
                max_attempts,
                include_stale=True,
            ),
            # 作品已有旧快照并请求新代时处于 stale，必须进入重建派发队列；
            # RunState 不传该开关，仍不会重派 stale Run。
            WorkCitationWorkProjectionState.dispatch_not_before.is_not(None),
            WorkCitationWorkProjectionState.dispatch_not_before <= now,
        )
        .order_by(
            WorkCitationWorkProjectionState.priority.asc(),
            WorkCitationWorkProjectionState.requested_at.asc(),
            WorkCitationWorkProjectionState.id,
        )
        .limit(batch)
    )
    if barrier_enabled:
        stmt = stmt.where(~exists(_project_has_active_barrier(db, now)))
    if _is_postgresql(db):
        stmt = stmt.with_for_update(skip_locked=True)
    return db.execute(stmt).scalars().all()


def _claim_run_dispatched(
    db: Session, settings, run_id: int, token: str, now: datetime
) -> bool:
    """RunState 认领：置 dispatched + 交付租约；不递增 attempt_count。"""
    lease = now + timedelta(
        seconds=_setting(settings, "WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS")
    )
    result = db.execute(
        update(WorkCitationProjectionState)
        .where(
            WorkCitationProjectionState.run_id == run_id,
            WorkCitationProjectionState.status.in_(
                (_PENDING, _DISPATCHED, _RUNNING, _FAILED)
            ),
        )
        .values(
            status=_DISPATCHED,
            dispatch_token=token,
            lease_until=lease,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _claim_work_dispatched(
    db: Session,
    settings,
    candidate: WorkCitationWorkProjectionState,
    token: str,
    now: datetime,
) -> bool:
    """Works 认领：置 dispatched + 交付租约；不递增 attempt_count。"""
    lease = now + timedelta(
        seconds=_setting(settings, "WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS")
    )
    result = db.execute(
        update(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.work_id == candidate.work_id,
            WorkCitationWorkProjectionState.requested_generation
            == candidate.requested_generation,
            WorkCitationWorkProjectionState.status.in_(
                (_PENDING, _DISPATCHED, _RUNNING, _STALE, _FAILED)
            ),
        )
        .values(
            status=_DISPATCHED,
            dispatch_token=token,
            lease_until=lease,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _p1_starvation_active(p1_candidates, now: datetime) -> bool:
    """最老可派发 P1 等待超过 10 分钟时停止派发 P2/P3。"""
    if not p1_candidates:
        return False
    oldest = store_to_utc(p1_candidates[0].requested_at)
    return (now - oldest).total_seconds() > _P1_STARVATION_GATE_SECONDS


# ------------------------------------------------------------ 提交后发送阶段


def _send_dispatches(
    session_factory,
    dispatches: list[ProjectionDispatch],
    run_project_ids: dict[int, int],
    run_sender: Callable[[int, str], None],
    work_sender: Callable[[int, int, str], None],
) -> int:
    """提交后按序发送 Broker；失败即恢复失败及后续全部未发送认领后重抛。"""
    sent = 0
    for index, dispatch in enumerate(dispatches):
        attempt_started = time.monotonic()
        try:
            if dispatch.subject_type == "run":
                run_sender(dispatch.subject_id, dispatch.dispatch_token)
            else:
                work_sender(
                    dispatch.subject_id,
                    dispatch.generation,
                    dispatch.dispatch_token,
                )
            sent += 1
        except Exception:
            log_projection_event(
                logger,
                "projection_dispatch_send_failure",
                project_id=dispatch.project_id,
                subject_type=dispatch.subject_type,
                duration_ms=_elapsed_ms(attempt_started),
                token=dispatch.dispatch_token,
            )
            _restore_undelivered(
                session_factory, dispatches[index:], run_project_ids
            )
            raise
    return sent


def _restore_undelivered(
    session_factory,
    dispatches: list[ProjectionDispatch],
    run_project_ids: dict[int, int],
) -> None:
    """token CAS 恢复未发送认领为 pending（不消耗执行尝试次数）；Run 同步释放屏障。"""
    with session_factory() as db:
        for dispatch in dispatches:
            if dispatch.subject_type == "run":
                db.execute(
                    update(WorkCitationProjectionState)
                    .where(
                        WorkCitationProjectionState.run_id == dispatch.subject_id,
                        WorkCitationProjectionState.status == _DISPATCHED,
                        WorkCitationProjectionState.dispatch_token
                        == dispatch.dispatch_token,
                    )
                    .values(
                        status=_PENDING,
                        dispatch_token=None,
                        lease_until=None,
                    )
                    .execution_options(synchronize_session=False)
                )
                project_id = run_project_ids.get(dispatch.subject_id)
                if project_id is not None:
                    _release_barrier(
                        db,
                        project_id,
                        dispatch.subject_id,
                        dispatch.dispatch_token,
                    )
            else:
                db.execute(
                    update(WorkCitationWorkProjectionState)
                    .where(
                        WorkCitationWorkProjectionState.work_id == dispatch.subject_id,
                        WorkCitationWorkProjectionState.requested_generation
                        == dispatch.generation,
                        WorkCitationWorkProjectionState.status == _DISPATCHED,
                        WorkCitationWorkProjectionState.dispatch_token
                        == dispatch.dispatch_token,
                    )
                    .values(
                        status=_PENDING,
                        dispatch_token=None,
                        lease_until=None,
                    )
                    .execution_options(synchronize_session=False)
                )
        db.commit()
