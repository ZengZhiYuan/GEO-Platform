"""无外键事实完整性门禁：分析终态后发布校验，失败不改写阶段状态。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import (
    CollectionAttempt,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.services.analytics_cache import invalidate_project_scope_cache

logger = logging.getLogger(__name__)

_SAMPLE_BOUND = 20
_ANALYSIS_READY = frozenset({"completed", "partial_success"})
_BRAND_SUCCESS_REQUIRES_COVERAGE = "success"


@dataclass
class FactIntegrityReport:
    passed: bool
    checked_at: datetime
    issue_counts: dict[str, int] = field(default_factory=dict)
    issue_samples: dict[str, list[int]] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_at": self.checked_at.replace(tzinfo=None).isoformat(
                sep="T", timespec="seconds"
            ),
            "issue_counts": dict(self.issue_counts),
            "issue_samples": {
                code: list(ids) for code, ids in self.issue_samples.items()
            },
        }


@dataclass
class FactIntegrityAuditResult:
    checked_run_count: int
    failed_run_count: int
    failed_run_ids: list[int] = field(default_factory=list)


def _append_samples(
    samples: dict[str, list[int]],
    code: str,
    ids: list[int],
) -> None:
    bucket = samples.setdefault(code, [])
    for item_id in ids:
        if len(bucket) >= _SAMPLE_BOUND:
            break
        if item_id not in bucket:
            bucket.append(item_id)


def _count_ids(db: Session, id_stmt) -> int:
    """对无 LIMIT 的 id 选择语句做 COUNT(*)。"""
    return int(
        db.scalar(select(func.count()).select_from(id_stmt.subquery())) or 0
    )


def _sample_ids(db: Session, id_stmt) -> list[int]:
    """有界 ID 样本，与计数查询分离。"""
    return [
        int(row)
        for row in db.execute(id_stmt.limit(_SAMPLE_BOUND)).scalars().all()
    ]


def _add_issue(
    db: Session,
    counts: dict[str, int],
    samples: dict[str, list[int]],
    code: str,
    id_stmt,
) -> None:
    total = _count_ids(db, id_stmt)
    if total <= 0:
        return
    counts[code] = counts.get(code, 0) + total
    _append_samples(samples, code, _sample_ids(db, id_stmt))


def validate_run_fact_integrity(db: Session, run_id: int) -> FactIntegrityReport:
    """集合化校验 Run 事实图；禁止逐 Observation 往返。"""
    checked_at = now_store()
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)

    counts: dict[str, int] = {}
    samples: dict[str, list[int]] = {}

    run_obs = select(Observation.id).where(Observation.run_id == run_id).subquery()
    run_scopes = (
        select(RunBrandScope.id).where(RunBrandScope.run_id == run_id).subquery()
    )

    # ORPHAN_OBSERVATION：本 Run scope 下 ObservationBrand 的 observation 不存在
    orphan_obs_brand_stmt = (
        select(ObservationBrand.id)
        .where(ObservationBrand.run_brand_scope_id.in_(select(run_scopes.c.id)))
        .where(
            ~exists(
                select(Observation.id).where(
                    Observation.id == ObservationBrand.observation_id
                )
            )
        )
    )
    _add_issue(db, counts, samples, "ORPHAN_OBSERVATION", orphan_obs_brand_stmt)

    orphan_state_stmt = (
        select(ObservationAnalysisState.id)
        .where(
            ObservationAnalysisState.observation_brand_id.in_(
                select(ObservationBrand.id).where(
                    ObservationBrand.run_brand_scope_id.in_(select(run_scopes.c.id))
                )
            )
        )
        .where(
            ~exists(
                select(Observation.id).where(
                    Observation.id == ObservationAnalysisState.observation_id
                )
            )
        )
    )
    _add_issue(db, counts, samples, "ORPHAN_OBSERVATION", orphan_state_stmt)

    # ORPHAN_COLLECTION_ATTEMPT：本 Run 批任务下 Attempt 的 observation 不存在
    orphan_attempt_stmt = (
        select(CollectionAttempt.id)
        .where(
            CollectionAttempt.provider_batch_id.in_(
                select(ProviderBatch.id).where(ProviderBatch.run_id == run_id)
            )
        )
        .where(
            ~exists(
                select(Observation.id).where(
                    Observation.id == CollectionAttempt.observation_id
                )
            )
        )
    )
    _add_issue(db, counts, samples, "ORPHAN_COLLECTION_ATTEMPT", orphan_attempt_stmt)

    # CROSS_PROJECT_OBSERVATION
    cross_project_stmt = (
        select(Observation.id)
        .where(Observation.run_id == run_id)
        .where(Observation.project_id != run.project_id)
    )
    _add_issue(db, counts, samples, "CROSS_PROJECT_OBSERVATION", cross_project_stmt)

    # CROSS_RUN_BRAND_SCOPE：ObservationBrand 两端不属于同一 Run
    cross_run_brand_stmt = (
        select(ObservationBrand.id)
        .join(Observation, Observation.id == ObservationBrand.observation_id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(
            or_(
                Observation.run_id == run_id,
                RunBrandScope.run_id == run_id,
            )
        )
        .where(Observation.run_id != RunBrandScope.run_id)
    )
    _add_issue(db, counts, samples, "CROSS_RUN_BRAND_SCOPE", cross_run_brand_stmt)

    # ANALYSIS_STATE_TARGET_MISMATCH：sentiment 行的 brand 不属于同一 Observation
    mismatch_state_stmt = (
        select(ObservationAnalysisState.id)
        .join(
            ObservationBrand,
            ObservationBrand.id == ObservationAnalysisState.observation_brand_id,
        )
        .where(ObservationAnalysisState.observation_id.in_(select(run_obs.c.id)))
        .where(
            ObservationAnalysisState.observation_id
            != ObservationBrand.observation_id
        )
    )
    _add_issue(
        db, counts, samples, "ANALYSIS_STATE_TARGET_MISMATCH", mismatch_state_stmt
    )

    # EXPECTED_OBSERVATION_COUNT_MISMATCH
    actual_count = (
        db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(Observation.run_id == run_id)
        )
        or 0
    )
    expected = int(run.expected_query_count or 0)
    if actual_count != expected:
        counts["EXPECTED_OBSERVATION_COUNT_MISMATCH"] = abs(actual_count - expected)
        _append_samples(samples, "EXPECTED_OBSERVATION_COUNT_MISMATCH", [run_id])

    # CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH：
    # brand analyzer=success 的 Observation 必须具备本 Run 全部 active 配置品牌事实
    configured_scope_ids = (
        select(RunBrandScope.id)
        .where(
            RunBrandScope.run_id == run_id,
            RunBrandScope.is_configured.is_(True),
            RunBrandScope.is_active.is_(True),
            RunBrandScope.brand_role.in_(("target", "competitor")),
        )
        .subquery()
    )
    success_brand_obs = (
        select(ObservationAnalysisState.observation_id)
        .where(
            ObservationAnalysisState.observation_id.in_(select(run_obs.c.id)),
            ObservationAnalysisState.analyzer_code == "brand",
            ObservationAnalysisState.status == _BRAND_SUCCESS_REQUIRES_COVERAGE,
            ObservationAnalysisState.observation_brand_id.is_(None),
        )
        .subquery()
    )
    configured_count = (
        db.scalar(select(func.count()).select_from(configured_scope_ids)) or 0
    )
    if configured_count > 0:
        coverage_gap_stmt = (
            select(Observation.id)
            .where(Observation.id.in_(select(success_brand_obs.c.observation_id)))
            .where(
                (
                    select(func.count())
                    .select_from(ObservationBrand)
                    .where(
                        ObservationBrand.observation_id == Observation.id,
                        ObservationBrand.run_brand_scope_id.in_(
                            select(configured_scope_ids.c.id)
                        ),
                    )
                    .correlate(Observation)
                    .scalar_subquery()
                )
                < configured_count
            )
        )
        _add_issue(
            db,
            counts,
            samples,
            "CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH",
            coverage_gap_stmt,
        )

    passed = not counts
    return FactIntegrityReport(
        passed=passed,
        checked_at=checked_at,
        issue_counts=counts,
        issue_samples=samples,
    )


def publish_run_after_integrity_check(db: Session, run_id: int) -> MonitorRun:
    """分析就绪后原子写入 integrity 状态；不改写采集/分析终态或 completed_at。"""
    run = db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == run_id, MonitorRun.is_deleted.is_(False))
        .with_for_update()
    ).scalar_one()
    if run.fact_schema_version is None:
        # 旧 schema Run 不走新事实门禁，保持 integrity 字段为空
        return run
    if run.analysis_status not in _ANALYSIS_READY:
        raise BusinessException(
            code=40910,
            status_code=409,
            message="分析尚未就绪",
        )
    report = validate_run_fact_integrity(db, run_id)
    run.fact_integrity_status = "passed" if report.passed else "failed"
    run.fact_integrity_checked_at = report.checked_at
    run.fact_integrity_report_json = report.to_json()
    if report.passed:
        from app.core.config import get_settings
        from app.geo_monitoring.services.work_citation_projection import (
            mark_run_projection_pending,
        )
        from app.geo_monitoring.services.work_citation_projection_state import (
            bump_project_source_generation,
        )

        if get_settings().WORK_CITATION_PROJECTION_ENABLED:
            # passed、RunState pending 与项目 source_generation 递增同事务提交
            # （设计 §5.2/§6.4）；Scheduler 负责投递，不在此同步重建或发消息。
            mark_run_projection_pending(db, run)
            bump_project_source_generation(db, run.project_id)
    db.commit()
    invalidate_project_scope_cache(run.project_id)
    if report.passed:
        from app.core.config import get_settings
        from app.geo_monitoring.services.work_citation_projection_dispatch import (
            kick_work_citation_projection_dispatch,
        )

        if get_settings().WORK_CITATION_PROJECTION_ENABLED:
            # 数据已提交后即时补位；异常只记日志，由 60 秒扫描兜底，不回滚发布。
            try:
                kick_work_citation_projection_dispatch()
            except Exception:
                logger.exception(
                    "failed to kick work citation projection dispatch after "
                    "integrity publish run_id=%s",
                    run_id,
                )
    return run


def audit_recent_eligible_run_integrity(
    db: Session,
    *,
    within_hours: int = 24,
) -> FactIntegrityAuditResult:
    """复查最近已发布（passed）Run；发现异常只改 integrity 并失效缓存。"""
    cutoff = now_store() - timedelta(hours=within_hours)
    runs = list(
        db.execute(
            select(MonitorRun).where(
                MonitorRun.is_deleted.is_(False),
                MonitorRun.fact_integrity_status == "passed",
                MonitorRun.fact_schema_version.is_not(None),
                or_(
                    MonitorRun.fact_integrity_checked_at >= cutoff,
                    and_(
                        MonitorRun.fact_integrity_checked_at.is_(None),
                        MonitorRun.completed_at >= cutoff,
                    ),
                    MonitorRun.completed_at >= cutoff,
                ),
            )
        )
        .scalars()
        .all()
    )
    failed_ids: list[int] = []
    for run in runs:
        report = validate_run_fact_integrity(db, run.id)
        if report.passed:
            continue
        locked = db.execute(
            select(MonitorRun)
            .where(MonitorRun.id == run.id, MonitorRun.is_deleted.is_(False))
            .with_for_update()
        ).scalar_one()
        # 不改写真实阶段状态
        locked.fact_integrity_status = "failed"
        locked.fact_integrity_checked_at = report.checked_at
        locked.fact_integrity_report_json = report.to_json()
        from app.core.config import get_settings
        from app.geo_monitoring.services.work_citation_projection import (
            mark_run_projection_stale,
        )
        from app.geo_monitoring.services.work_citation_projection_state import (
            bump_project_source_generation,
        )

        if get_settings().WORK_CITATION_PROJECTION_ENABLED:
            # 审计把 passed 改 failed 时，既有 completed 投影状态改 stale，
            # 并同事务递增项目 source_generation（设计 §6.4：退出可发布状态）
            mark_run_projection_stale(db, locked.id)
            bump_project_source_generation(db, locked.project_id)
        db.commit()
        invalidate_project_scope_cache(locked.project_id)
        failed_ids.append(locked.id)
        logger.warning(
            "fact integrity audit failed run_id=%s issues=%s",
            locked.id,
            sorted(report.issue_counts),
        )
    return FactIntegrityAuditResult(
        checked_run_count=len(runs),
        failed_run_count=len(failed_ids),
        failed_run_ids=failed_ids,
    )
