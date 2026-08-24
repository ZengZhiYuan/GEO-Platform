"""失败采集数据手工补录服务。

只编排任务 runtime、候选查询与外部查询隔离；provider 结果统一进入
``handle_molizhishu_callback`` 唯一写入路径，本模块不复制字段映射或事实持久化。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services import runs as run_service

POLL_LIMIT_ERROR_FRAGMENT = "batch poll limit exceeded"
ACTIVE_BACKFILL_STATUSES = frozenset({"queued", "running"})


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
class CollectionBackfillTrigger:
    run_id: int
    job_id: str | None
    status: Literal["queued", "running", "noop_completed", "no_eligible_attempts"]
    eligible_attempt_count: int
    queued: bool
    deduplicated: bool


def list_collection_backfill_candidates(
    db: Session, run_id: int, attempt_id: int | None = None
) -> list[CollectionBackfillCandidate]:
    """只选择「本地轮询超限假失败」候选（精确谓词矩阵，见设计 §6.1）。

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
            CollectionAttempt.error_code == "pending",
            CollectionAttempt.error_message.contains(POLL_LIMIT_ERROR_FRAGMENT),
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


def claim_collection_backfill(db: Session, run_id: int) -> CollectionBackfillTrigger:
    """在 Run 行锁内认领补录任务：校验状态、统计候选、幂等去重并写 queued。"""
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
        candidates = list_collection_backfill_candidates(db, run.id)
        db.commit()
        return CollectionBackfillTrigger(
            run.id,
            str(current["job_id"]),
            str(current["status"]),
            int(current.get("eligible_attempt_count") or len(candidates)),
            True,
            True,
        )
    candidates = list_collection_backfill_candidates(db, run.id)
    if not candidates:
        db.commit()
        return CollectionBackfillTrigger(
            run.id, None, "no_eligible_attempts", 0, False, False
        )
    job_id = str(uuid4())
    _write_collection_backfill_runtime(
        run,
        {
            "job_id": job_id,
            "status": "queued",
            "eligible_attempt_count": len(candidates),
            "queued_at": now_store().isoformat(),
            "started_at": None,
            "finished_at": None,
            "error_summary": None,
        },
    )
    db.commit()
    return CollectionBackfillTrigger(
        run.id, job_id, "queued", len(candidates), True, False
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


@dataclass
class CollectionBackfillCounters:
    eligible_attempt_count: int = 0
    checked_batch_count: int = 0
    provider_incomplete_batch_count: int = 0
    request_failed_batch_count: int = 0
    checked_attempt_count: int = 0
    recovered_attempt_count: int = 0
    duplicate_attempt_count: int = 0
    provider_failed_attempt_count: int = 0
    request_failed_attempt_count: int = 0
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


def _load_candidate_snapshot(
    session_factory, run_id: int
) -> list[CollectionBackfillCandidate]:
    with session_factory() as db:
        return list_collection_backfill_candidates(db, run_id)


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


def _store_batch_status_response(
    session_factory, batch_id: int, status_response: dict
) -> None:
    """把最新第三方主任务状态合并进 raw_status_json，保留既有 poll 数据。"""
    with session_factory() as db:
        batch = db.get(ProviderBatch, batch_id)
        if batch is None:
            db.rollback()
            return
        raw = dict(batch.raw_status_json or {})
        raw["backfill_last_provider_status"] = status_response
        batch.raw_status_json = raw
        db.commit()


def _mark_invalid_payload_attempt(
    session_factory, candidate: CollectionBackfillCandidate, message: str
) -> bool:
    """completed 但结果非法：锁内重验仍为 poll-limit 候选才收敛为 invalid_request。

    返回 True 表示已收敛；callback 已成功恢复 / Attempt 已非候选 / Run 已软删时
    返回 False（按 duplicate/skip 处理），不反向改写并发成功事实（P1）。
    """
    from app.geo_monitoring.adapters.errors import ErrorCategory

    with session_factory() as db:
        observation = db.execute(
            select(Observation)
            .where(Observation.id == candidate.observation_id)
            .with_for_update()
        ).scalar_one_or_none()
        if observation is None or observation.status != "failed":
            db.rollback()
            return False
        attempt = db.execute(
            select(CollectionAttempt)
            .where(CollectionAttempt.id == candidate.attempt_id)
            .with_for_update()
        ).scalar_one_or_none()
        if attempt is None:
            db.rollback()
            return False
        if (
            attempt.error_code != ErrorCategory.PENDING.value
            or POLL_LIMIT_ERROR_FRAGMENT not in (attempt.error_message or "")
        ):
            # 已非 poll-limit 候选（可能已被 callback/其他进程改写）
            db.rollback()
            return False
        run = db.get(MonitorRun, observation.run_id)
        if run is None or run.is_deleted or run.status == "cancelled":
            db.rollback()
            return False
        sanitized = str(message or "invalid payload")[:512]
        attempt.provider_status = "failed"
        attempt.error_code = ErrorCategory.INVALID_REQUEST.value
        attempt.error_message = sanitized
        attempt.finished_at = now_store()
        observation.status = "failed"
        observation.is_valid = False
        observation.invalid_reason = sanitized
        db.commit()
        return True


def _apply_backfill_result(
    session_factory,
    candidate: CollectionBackfillCandidate,
    payload: dict,
) -> MolizhishuCallbackResult:
    """新会话复用 handle_molizhishu_callback 唯一写入路径；invalid_payload 单独收敛。"""
    from app.geo_monitoring.services import collection as collection_service

    with session_factory() as db:
        outcome = collection_service.handle_molizhishu_callback(db, payload)
    if outcome.outcome == "invalid_payload":
        marked = _mark_invalid_payload_attempt(
            session_factory, candidate, outcome.message or "invalid payload"
        )
        if not marked:
            # 并发 callback 已恢复或 Attempt 已非候选：按 duplicate 计数，不反向改写
            outcome = collection_service.MolizhishuCallbackResult(
                outcome="duplicate", task_id=candidate.observation_id
            )
    return outcome


def _count_outcome(
    counters: CollectionBackfillCounters, outcome: MolizhishuCallbackResult
) -> None:
    if outcome.outcome == "success":
        counters.recovered_attempt_count += 1
    elif outcome.outcome == "duplicate":
        counters.duplicate_attempt_count += 1
    elif outcome.outcome in {"failed_task", "invalid_payload"}:
        counters.provider_failed_attempt_count += 1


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
                "checked_batch_count": counters.checked_batch_count,
                "provider_incomplete_batch_count": counters.provider_incomplete_batch_count,
                "request_failed_batch_count": counters.request_failed_batch_count,
                "checked_attempt_count": counters.checked_attempt_count,
                "recovered_attempt_count": counters.recovered_attempt_count,
                "duplicate_attempt_count": counters.duplicate_attempt_count,
                "provider_failed_attempt_count": counters.provider_failed_attempt_count,
                "request_failed_attempt_count": counters.request_failed_attempt_count,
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
    """补录 Actor 主体：job 门禁 → 逐 Batch/Attempt 扫描，HTTP 全部在事务外。"""
    from app.geo_monitoring.adapters.errors import AdapterError
    from app.geo_monitoring.adapters.molizhishu import (
        MolizhishuPendingError,
        extract_molizhishu_task_status_payload,
        get_molizhishu_subtask_result,
        get_molizhishu_task_status,
    )
    from app.geo_monitoring.services import collection as collection_service

    runtime = collection_service.get_runtime()
    if not _start_job(runtime.session_factory, run_id, job_id):
        return
    counters = CollectionBackfillCounters()
    touched_batch_ids: set[int] = set()
    try:
        candidates = _load_candidate_snapshot(runtime.session_factory, run_id)
        counters.eligible_attempt_count = len(candidates)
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
            try:
                status_response = await get_molizhishu_task_status(
                    batch_candidates[0].provider_task_id,
                    api_key=credential.api_key or "",
                    base_url=runtime.settings.MOLIZHISHU_BASE_URL,
                    timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                )
            except AdapterError as exc:
                counters.request_failed_batch_count += 1
                _append_sanitized_error(counters, exc.sanitized_message())
                continue
            counters.checked_batch_count += 1
            _store_batch_status_response(
                runtime.session_factory, batch_id, status_response
            )
            if (
                extract_molizhishu_task_status_payload(status_response)
                != "completed"
            ):
                counters.provider_incomplete_batch_count += 1
                continue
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
                        last_status="completed",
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
                    # 保持本地 poll-limit failed/error_code=pending，供下一次手工补录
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
