"""失败采集数据手工补录服务。

只编排任务 runtime、候选查询与外部查询隔离；provider 结果统一进入
``handle_molizhishu_callback`` 唯一写入路径，本模块不复制字段映射或事实持久化。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services import runs as run_service

ACTIVE_BACKFILL_STATUSES = frozenset({"queued", "running"})


class CollectionBackfillDispatchError(RuntimeError):
    """补录 job 已认领，但 Broker 明确未接受消息。"""


@dataclass(frozen=True)
class CollectionBackfillCandidate:
    batch_id: int
    attempt_id: int
    observation_id: int
    provider_task_id: str
    provider_subtask_id: str
    provider_platform_code: str
    provider_mode: str
    molizhishu_platform: str


@dataclass(frozen=True)
class CollectionBackfillScan:
    """失败 Attempt 扫描快照：可查询候选 + 因缺少 provider 标识无法重查的失败数。"""

    candidates: list[CollectionBackfillCandidate]
    skipped_unqueryable_attempt_count: int


@dataclass(frozen=True)
class CollectionBackfillTrigger:
    run_id: int
    job_id: str | None
    status: Literal["queued", "running", "noop_completed", "no_eligible_attempts"]
    eligible_attempt_count: int
    queued: bool
    deduplicated: bool


def _list_collection_backfill_candidates(
    db: Session, run_id: int, attempt_id: int | None = None
) -> list[CollectionBackfillCandidate]:
    """选择「具备完整且一致 provider task/subtask 标识」的失败 Attempt（设计 §4.1）。

    谓词：Batch 未软删除；Batch/Attempt task ID 非空且一致；Attempt 有 subtask/
    平台/模式；request_json.molizhishu_platform 非空；Observation 与 Attempt 均为
    failed。不再限制 error_code/error_message（poll-limit 专属条件已删除）。

    attempt_id 非空时按 Attempt 精确过滤，供扫描中逐条重验（避免每 Attempt
    全量重查候选，P2）。
    """
    rows = db.execute(
        select(ProviderBatch, CollectionAttempt, Observation)
        .join(
            CollectionAttempt,
            CollectionAttempt.provider_batch_id == ProviderBatch.id,
        )
        .join(Observation, Observation.id == CollectionAttempt.observation_id)
        .where(
            ProviderBatch.run_id == run_id,
            *( [CollectionAttempt.id == attempt_id] if attempt_id is not None else [] ),
            ProviderBatch.is_deleted.is_(False),
            ProviderBatch.provider_task_id.is_not(None),
            CollectionAttempt.provider_task_id == ProviderBatch.provider_task_id,
            CollectionAttempt.provider_subtask_id.is_not(None),
            CollectionAttempt.provider_status == "failed",
            Observation.run_id == run_id,
            Observation.status == "failed",
        )
        .order_by(ProviderBatch.id.asc(), CollectionAttempt.id.asc())
    ).all()
    candidates: list[CollectionBackfillCandidate] = []
    for batch, attempt, observation in rows:
        request_json = attempt.request_json or {}
        task_id = str(batch.provider_task_id or "").strip()
        subtask_id = str(attempt.provider_subtask_id or "").strip()
        platform_code = str(attempt.provider_platform_code or "").strip()
        provider_mode = str(attempt.provider_mode or "").strip()
        molizhishu_platform = str(request_json.get("molizhishu_platform") or "").strip()
        if not all((task_id, subtask_id, platform_code, provider_mode, molizhishu_platform)):
            continue
        candidates.append(
            CollectionBackfillCandidate(
                batch_id=batch.id,
                attempt_id=attempt.id,
                observation_id=observation.id,
                provider_task_id=task_id,
                provider_subtask_id=subtask_id,
                provider_platform_code=platform_code,
                provider_mode=provider_mode,
                molizhishu_platform=molizhishu_platform,
            )
        )
    return candidates


def list_collection_backfill_candidates(
    db: Session, run_id: int, attempt_id: int | None = None
) -> list[CollectionBackfillCandidate]:
    return _list_collection_backfill_candidates(db, run_id, attempt_id=attempt_id)


def _count_failed_backfill_attempts(db: Session, run_id: int) -> int:
    """统计该 Run 中 Observation 与 Attempt 均为 failed 的全部 Attempt。

    与候选谓词共用同一基础联表事实（不含 provider 标识完整性），
    使「不可查询失败数 = 全部失败 - 候选数」的划分保持一致（设计 §4.2）。
    """
    return int(
        db.execute(
            select(func.count(CollectionAttempt.id))
            .join(
                ProviderBatch,
                CollectionAttempt.provider_batch_id == ProviderBatch.id,
            )
            .join(Observation, Observation.id == CollectionAttempt.observation_id)
            .where(
                ProviderBatch.run_id == run_id,
                ProviderBatch.is_deleted.is_(False),
                CollectionAttempt.provider_status == "failed",
                Observation.run_id == run_id,
                Observation.status == "failed",
            )
        ).scalar_one()
    )


def scan_collection_backfill_candidates(
    db: Session, run_id: int
) -> CollectionBackfillScan:
    """先枚举全部失败 Attempt，再按完整标识划分为候选与不可查询失败（设计 §4.2）。"""
    failed_attempt_count = _count_failed_backfill_attempts(db, run_id)
    candidates = _list_collection_backfill_candidates(db, run_id)
    return CollectionBackfillScan(
        candidates=candidates,
        skipped_unqueryable_attempt_count=failed_attempt_count - len(candidates),
    )


def collection_backfill_runtime(run: MonitorRun) -> dict:
    """读取 Run 最近一次补录任务 runtime（不存在返回空 dict）。"""
    result_json = run.result_json or {}
    runtime = result_json.get("collection_backfill_runtime")
    return dict(runtime) if isinstance(runtime, dict) else {}


def collection_backfill_is_active(run: MonitorRun) -> bool:
    """活动补录任务判定（queued/running），供手工分析互斥门禁使用。"""
    return collection_backfill_runtime(run).get("status") in ACTIVE_BACKFILL_STATUSES


def _write_collection_backfill_runtime(run: MonitorRun, runtime: dict) -> None:
    """合并写入 runtime，只覆盖 collection_backfill_runtime，保留其他字段。"""
    result_json = dict(run.result_json or {})
    result_json["collection_backfill_runtime"] = runtime
    run.result_json = result_json


def claim_collection_backfill(
    db: Session,
    run_id: int,
    *,
    trigger_source: Literal["manual", "scheduled"] = "manual",
    trigger_slot: datetime | None = None,
    schedule_code: str | None = None,
) -> CollectionBackfillTrigger:
    """在 Run 行锁内认领补录任务：校验状态、统计候选、幂等去重并写 queued。

    trigger_source/trigger_slot/schedule_code 只在新 job 的 runtime 中落审计字段；
    重复认领活动 job 保留原触发来源，不覆盖为本次调用来源（设计 §7.3）。
    """
    run = run_service.get_run_for_update(db, run_id)
    if run.collection_source != "molizhishu":
        raise BusinessException(
            message="当前补录接口仅支持模力指数采集任务",
            code=40912,
            status_code=409,
        )
    if run.collection_status == "completed":
        db.commit()
        return CollectionBackfillTrigger(
            run.id, None, "noop_completed", 0, False, False
        )
    if (
        run.status not in run_service.RUN_TERMINAL_STATUSES
        or run.status == "cancelled"
        or run.collection_status not in {"partial_success", "failed"}
    ):
        raise BusinessException(
            message="当前运行不是已结束且结果不完整的采集任务",
            code=40913,
            status_code=409,
        )
    if run.analysis_status in {"pending", "running"}:
        # pending（已排队未消费）与 running 都视为分析进行中：否则旧分析消息
        # 会在补录认领后启动，与补录恢复后的 force 重分析竞态（P0 互斥）
        raise BusinessException(
            message="分析正在进行中，请稍后再补录",
            code=40911,
            status_code=409,
        )
    current = collection_backfill_runtime(run)
    if current.get("status") in ACTIVE_BACKFILL_STATUSES:
        scan = scan_collection_backfill_candidates(db, run.id)
        db.commit()
        return CollectionBackfillTrigger(
            run.id,
            str(current["job_id"]),
            str(current["status"]),
            int(current.get("eligible_attempt_count") or len(scan.candidates)),
            True,
            True,
        )
    scan = scan_collection_backfill_candidates(db, run.id)
    if not scan.candidates:
        db.commit()
        return CollectionBackfillTrigger(
            run.id, None, "no_eligible_attempts", 0, False, False
        )
    if trigger_slot is not None and trigger_slot.tzinfo is None:
        raise ValueError("trigger_slot must be timezone-aware")
    job_id = str(uuid4())
    _write_collection_backfill_runtime(
        run,
        {
            "job_id": job_id,
            "status": "queued",
            "eligible_attempt_count": len(scan.candidates),
            "skipped_unqueryable_attempt_count": scan.skipped_unqueryable_attempt_count,
            "queued_at": now_store().isoformat(),
            "started_at": None,
            "finished_at": None,
            "error_summary": None,
            "trigger_source": trigger_source,
            "trigger_slot": (
                trigger_slot.astimezone(timezone.utc).isoformat()
                if trigger_slot is not None
                else None
            ),
            "schedule_code": schedule_code,
        },
    )
    db.commit()
    return CollectionBackfillTrigger(
        run.id, job_id, "queued", len(scan.candidates), True, False
    )


def mark_collection_backfill_dispatch_failed(
    db: Session, run_id: int, job_id: str, error_class_name: str
) -> None:
    """broker 投递失败收尾：同一 job 仍 queued 时收敛为 failed，不留假 queued。"""
    run = run_service.get_run_for_update(db, run_id)
    current = collection_backfill_runtime(run)
    if current.get("job_id") == job_id and current.get("status") == "queued":
        _write_collection_backfill_runtime(
            run,
            {
                **current,
                "status": "failed",
                "finished_at": now_store().isoformat(),
                "error_summary": f"dispatch_failed:{error_class_name}",
            },
        )
    db.commit()


def trigger_collection_backfill(
    db: Session,
    run_id: int,
    *,
    dispatch: Callable[[int, str], object],
    trigger_source: Literal["manual", "scheduled"],
    trigger_slot: datetime | None = None,
    schedule_code: str | None = None,
) -> CollectionBackfillTrigger:
    """人工 API 与每日扫描共用的「认领 → 投递 → 失败收尾」编排。

    只在新 job 认领成功时投递一次；去重、noop 与无候选均视为正常结果。
    Broker 明确拒绝时收敛 runtime 并抛 CollectionBackfillDispatchError，
    由调用方决定映射（API 503 / 扫描逐 Run 隔离计数）。
    """
    claimed = claim_collection_backfill(
        db,
        run_id,
        trigger_source=trigger_source,
        trigger_slot=trigger_slot,
        schedule_code=schedule_code,
    )
    if not claimed.queued or claimed.deduplicated or claimed.job_id is None:
        return claimed
    try:
        dispatch(run_id, claimed.job_id)
    except Exception as exc:
        mark_collection_backfill_dispatch_failed(
            db, run_id, claimed.job_id, exc.__class__.__name__
        )
        raise CollectionBackfillDispatchError(
            f"collection backfill dispatch failed: {exc.__class__.__name__}"
        ) from exc
    return claimed


@dataclass
class CollectionBackfillCounters:
    eligible_attempt_count: int = 0
    checked_attempt_count: int = 0
    recovered_attempt_count: int = 0
    duplicate_attempt_count: int = 0
    pending_attempt_count: int = 0
    provider_failed_attempt_count: int = 0
    request_failed_attempt_count: int = 0
    invalid_result_attempt_count: int = 0
    skipped_unqueryable_attempt_count: int = 0
    # 扫描期脱敏错误摘要：绑定单次执行，避免并发补录任务互相清空/串扰（P1）
    scan_errors: list[str] = field(default_factory=list)


# 扫描期脱敏错误摘要：限量、限长，finalize 时合并写入 runtime
_SCAN_ERROR_LIMIT = 3
_SCAN_ERROR_FRAGMENT_LENGTH = 512
_SCAN_ERROR_MAX_LENGTH = 2000


def _append_sanitized_error(
    counters: CollectionBackfillCounters, message: str
) -> None:
    if len(counters.scan_errors) >= _SCAN_ERROR_LIMIT:
        return
    counters.scan_errors.append(str(message)[:_SCAN_ERROR_FRAGMENT_LENGTH])


def _merged_scan_error_summary(counters: CollectionBackfillCounters) -> str | None:
    merged = "\n".join(counters.scan_errors)[:_SCAN_ERROR_MAX_LENGTH]
    return merged or None


def _synthetic_result_payload(
    candidate: CollectionBackfillCandidate,
    result_response: dict,
    job_id: str,
) -> dict:
    """把第三方子任务结果补成标准 callback payload（taskId/subTaskId 来自本地候选）。"""
    raw_data = result_response.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else dict(result_response)
    data["taskId"] = candidate.provider_task_id
    data["subTaskId"] = candidate.provider_subtask_id
    return {
        "data": data,
        "_meta": {
            "source": "manual_collection_backfill",
            "job_id": job_id,
        },
    }


def _start_job(session_factory, run_id: int, job_id: str) -> bool:
    """Run 行锁内把匹配 queued 的 job 收敛为 running；旧/重复/终态消息返回 False。"""
    with session_factory() as db:
        try:
            run = run_service.get_run_for_update(db, run_id)
        except BusinessException:
            # Run 已软删除/不可见：无行可锁，job 门禁失败，静默收敛不写任何事实
            db.rollback()
            return False
        current = collection_backfill_runtime(run)
        if current.get("job_id") != job_id or current.get("status") != "queued":
            db.rollback()
            return False
        _write_collection_backfill_runtime(
            run,
            {
                **current,
                "status": "running",
                "started_at": now_store().isoformat(),
            },
        )
        db.commit()
        return True


def _load_candidate_scan(session_factory, run_id: int) -> CollectionBackfillScan:
    with session_factory() as db:
        return scan_collection_backfill_candidates(db, run_id)


def _group_candidates_by_batch(
    candidates: list[CollectionBackfillCandidate],
) -> list[tuple[int, list[CollectionBackfillCandidate]]]:
    grouped: list[tuple[int, list[CollectionBackfillCandidate]]] = []
    for candidate in candidates:
        if grouped and grouped[-1][0] == candidate.batch_id:
            grouped[-1][1].append(candidate)
        else:
            grouped.append((candidate.batch_id, [candidate]))
    return grouped


def _job_and_run_still_writable(session_factory, run_id: int, job_id: str) -> bool:
    """扫描中每 Batch 前复查：job 仍活动、Run 未软删除/取消。"""
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        if run is None or run.is_deleted or run.status == "cancelled":
            return False
        current = collection_backfill_runtime(run)
        return current.get("job_id") == job_id and current.get("status") == "running"


def _candidate_still_eligible(
    session_factory, run_id: int, candidate: CollectionBackfillCandidate
) -> bool:
    """外部请求前重跑候选谓词，不信任扫描初始快照（callback/补录并发防线）。"""
    with session_factory() as db:
        return bool(
            list_collection_backfill_candidates(
                db, run_id, attempt_id=candidate.attempt_id
            )
        )


def _apply_backfill_result(
    session_factory,
    candidate: CollectionBackfillCandidate,
    payload: dict,
) -> MolizhishuCallbackResult:
    """新会话调用可信内部手工重查恢复入口（不走公网 callback 路径）。

    非法 completed payload 只返回 invalid_payload 供 counter 记录，绝不覆盖
    原失败事实；并发 callback 已恢复时按 duplicate 收敛。
    """
    from app.geo_monitoring.services import collection as collection_service

    with session_factory() as db:
        return collection_service.recover_failed_observation_from_manual_recheck(
            db,
            observation_id=candidate.observation_id,
            attempt_id=candidate.attempt_id,
            provider_task_id=candidate.provider_task_id,
            provider_subtask_id=candidate.provider_subtask_id,
            provider_mode=candidate.provider_mode,
            payload=payload,
        )


def _count_outcome(
    counters: CollectionBackfillCounters, outcome: MolizhishuCallbackResult
) -> None:
    if outcome.outcome == "success":
        counters.recovered_attempt_count += 1
    elif outcome.outcome == "duplicate":
        counters.duplicate_attempt_count += 1
    elif outcome.outcome == "invalid_payload":
        counters.invalid_result_attempt_count += 1


def _safe_adapter_message(exc: BaseException) -> str:
    from app.geo_monitoring.adapters.errors import AdapterError

    if isinstance(exc, AdapterError):
        return exc.sanitized_message()
    return exc.__class__.__name__


def _finish_job_failed(
    session_factory, run_id: int, job_id: str, error_code: str
) -> None:
    """Actor 级失败收尾：同一 job 仍 queued/running 时收敛 failed，不留假活动态。"""
    with session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        current = collection_backfill_runtime(run)
        if (
            current.get("job_id") != job_id
            or current.get("status") not in {"queued", "running"}
        ):
            db.rollback()
            return
        _write_collection_backfill_runtime(
            run,
            {
                **current,
                "status": "failed",
                "finished_at": now_store().isoformat(),
                "error_summary": f"backfill_failed:{error_code}",
            },
        )
        db.commit()


def _refresh_touched_batches(session_factory, batch_ids: set[int]) -> None:
    """对受影响 Batch 按 Observation 当前事实全量重算计数（不按恢复数增减）。"""
    from app.geo_monitoring.services import collection as collection_service
    from app.geo_monitoring.services.provider_batches import refresh_batch_counters

    with session_factory() as db:
        for batch_id in sorted(batch_ids):
            batch = db.get(ProviderBatch, batch_id)
            if batch is None or batch.is_deleted:
                continue
            refresh_batch_counters(db, batch)
            if (
                batch.status in collection_service.TERMINAL_BATCH_STATUSES
                and batch.completed_at is None
            ):
                batch.completed_at = now_store()
        db.commit()


def _refresh_run_after_scan(session_factory, run_id: int) -> None:
    """全部 Attempt/Batch 写入提交后，对 Run 做一次全量事实恢复聚合。"""
    with session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        run_service.refresh_run_aggregation_after_backfill(db, run)
        db.commit()


def _finalize_collection_backfill(
    session_factory, run_id: int, job_id: str, counters: CollectionBackfillCounters
) -> None:
    """扫描收尾：先原子提交「补录 completed + 有恢复时 analysis pending + 完整性失效」，
    再投递 force 分析消息，最后把投递结果写回 runtime。

    analysis 消息必须在补录 runtime 收敛为 completed 之后才入队：否则 analysis
    worker 快速消费时 begin_run_analysis 的补录门禁（40911）会把消息静默丢弃，
    runtime 却标记 analysis_queued=true（P0 时序）。
    """
    requeue_needed = counters.recovered_attempt_count > 0
    with session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        current = collection_backfill_runtime(run)
        if current.get("job_id") != job_id or current.get("status") != "running":
            db.rollback()
            return
        if requeue_needed:
            # 与补录完成同事务提交：分析消息被消费时补录已非活动，门禁放行
            run.fact_integrity_status = "pending"
            run.fact_integrity_checked_at = None
            run.fact_integrity_report_json = None
            run.analysis_status = "pending"
            from app.core.config import get_settings
            from app.geo_monitoring.services.work_citation_projection import (
                mark_run_projection_stale,
            )
            from app.geo_monitoring.services.work_citation_projection_state import (
                bump_project_source_generation,
            )

            if get_settings().WORK_CITATION_PROJECTION_ENABLED:
                # 实际恢复后先把旧投影标 stale，不在此直接重算（重算由重分析→
                # 完整性通过→Scheduler 投递的完整替换链路完成）；事实水位清理
                # 与 source_generation 递增同事务提交（设计 §6.4），使在途
                # Work Actor 按旧来源代数算出的暂存结果必然失效重排。
                mark_run_projection_stale(db, run.id)
                bump_project_source_generation(db, run.project_id)
        remaining_count = len(list_collection_backfill_candidates(db, run.id))
        summary = _merged_scan_error_summary(counters)
        _write_collection_backfill_runtime(
            run,
            {
                **current,
                "status": "completed",
                "eligible_attempt_count": counters.eligible_attempt_count,
                "checked_attempt_count": counters.checked_attempt_count,
                "recovered_attempt_count": counters.recovered_attempt_count,
                "duplicate_attempt_count": counters.duplicate_attempt_count,
                "pending_attempt_count": counters.pending_attempt_count,
                "provider_failed_attempt_count": counters.provider_failed_attempt_count,
                "request_failed_attempt_count": counters.request_failed_attempt_count,
                "invalid_result_attempt_count": counters.invalid_result_attempt_count,
                "skipped_unqueryable_attempt_count": counters.skipped_unqueryable_attempt_count,
                "remaining_eligible_attempt_count": remaining_count,
                "analysis_queued": False,
                "finished_at": now_store().isoformat(),
                "error_summary": summary,
            },
        )
        db.commit()
    if not requeue_needed:
        return
    analysis_queued = False
    try:
        with session_factory() as db:
            analysis_queued = bool(
                run_service.retrigger_run_analysis_after_recovery(db, run_id)
            )
    except Exception as exc:
        _append_sanitized_error(
            counters, f"analysis_enqueue_failed:{exc.__class__.__name__}"
        )
    # 把投递结果写回 runtime（job_id 匹配幂等；失败时错误摘要并入 error_summary）
    with session_factory() as db:
        run = run_service.get_run_for_update(db, run_id)
        current = collection_backfill_runtime(run)
        if current.get("job_id") != job_id:
            db.rollback()
            return
        updated = dict(current)
        updated["analysis_queued"] = analysis_queued
        if not analysis_queued:
            error_summary = _merged_scan_error_summary(counters)
            if error_summary:
                updated["error_summary"] = error_summary
        _write_collection_backfill_runtime(run, updated)
        db.commit()


async def execute_collection_backfill(run_id: int, job_id: str) -> None:
    """补录 Actor 主体：job 门禁 → 逐 Batch/Attempt 直查 subtask，HTTP 全部在事务外。

    不查询 /task/status/{taskId}：Provider 主任务状态不作为 subtask 结果查询门禁。
    只有 subtask 返回可解析的 completed 才恢复事实；其余状态保持原失败事实。
    """
    from app.geo_monitoring.adapters.errors import AdapterError
    from app.geo_monitoring.adapters.molizhishu import (
        MolizhishuPendingError,
        get_molizhishu_subtask_result,
    )
    from app.geo_monitoring.services import collection as collection_service

    runtime = collection_service.get_runtime()
    if not _start_job(runtime.session_factory, run_id, job_id):
        return
    counters = CollectionBackfillCounters()
    touched_batch_ids: set[int] = set()
    try:
        scan = _load_candidate_scan(runtime.session_factory, run_id)
        candidates = scan.candidates
        counters.eligible_attempt_count = len(candidates)
        counters.skipped_unqueryable_attempt_count = (
            scan.skipped_unqueryable_attempt_count
        )
        for batch_id, batch_candidates in _group_candidates_by_batch(candidates):
            if not _job_and_run_still_writable(
                runtime.session_factory, run_id, job_id
            ):
                _finish_job_failed(
                    runtime.session_factory, run_id, job_id, "run_not_writable"
                )
                return
            credential = await runtime.key_pool.acquire(
                batch_candidates[0].provider_platform_code,
                request_id=f"collection-backfill-{job_id}-{batch_id}",
            )
            for candidate in batch_candidates:
                if not _candidate_still_eligible(
                    runtime.session_factory, run_id, candidate
                ):
                    counters.duplicate_attempt_count += 1
                    continue
                counters.checked_attempt_count += 1
                try:
                    result_response = await get_molizhishu_subtask_result(
                        candidate.provider_task_id,
                        candidate.provider_subtask_id,
                        api_key=credential.api_key or "",
                        base_url=runtime.settings.MOLIZHISHU_BASE_URL,
                        timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                        molizhishu_platform=candidate.molizhishu_platform,
                        mode=candidate.provider_mode,
                        last_status=None,
                    )
                except (AdapterError, MolizhishuPendingError) as exc:
                    counters.request_failed_attempt_count += 1
                    _append_sanitized_error(counters, _safe_adapter_message(exc))
                    continue
                result_data = result_response.get("data")
                result_status = (
                    str(result_data.get("status") or "").strip()
                    if isinstance(result_data, dict)
                    else ""
                )
                if result_status in {"pending", "assigned", "processing"}:
                    # 仍未完成：保持原失败事实，供下一次手工重查
                    counters.pending_attempt_count += 1
                    continue
                if result_status in {"failed", "stopped"}:
                    # 上游终态失败：保持原失败事实，不覆盖本地 error 字段
                    counters.provider_failed_attempt_count += 1
                    continue
                if result_status != "completed":
                    counters.invalid_result_attempt_count += 1
                    _append_sanitized_error(
                        counters,
                        f"unsupported subtask status: {result_status or 'unknown'}",
                    )
                    continue
                outcome = _apply_backfill_result(
                    runtime.session_factory,
                    candidate,
                    _synthetic_result_payload(candidate, result_response, job_id),
                )
                _count_outcome(counters, outcome)
                touched_batch_ids.add(candidate.batch_id)
        # 单条写入全部提交后，先按 Observation 当前事实刷新 Batch，再刷新 Run 聚合；
        # 分析重排队必须发生在 Batch/Run 聚合提交之后（设计 §8.3 顺序）。
        _refresh_touched_batches(runtime.session_factory, touched_batch_ids)
        _refresh_run_after_scan(runtime.session_factory, run_id)
        _finalize_collection_backfill(
            runtime.session_factory, run_id, job_id, counters
        )
    except Exception as exc:
        # Actor 级不可恢复错误：收敛 failed，不把异常抛给队列重试
        _finish_job_failed(
            runtime.session_factory,
            run_id,
            job_id,
            exc.__class__.__name__,
        )
