"""业务状态快照：有界、聚合 SQL，供 state exporter 周期刷新。

口径原则：

- 状态计数排除软删除；终态/取消不进入 pending/running/stalled；
- 状态计数使用 lookback + “非终态全量”，避免全历史扫描；
- pending/running 年龄使用各自可靠时间字段，不用单一 ``updated_at`` 判定全部；
- 真实零值（查询成功且无行）输出 0；采集失败由 exporter 层处理，不伪造 0；
- 每次刷新固定数量聚合 SQL，不加载全表对象、不读取 JSON 大字段。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Mapping

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    and_,
    case,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.orm import sessionmaker

from app.core.timezone import as_utc, now_utc
from app.observability.core_results import collect_core_results_snapshot
from app.geo_monitoring.models import (
    MonitorRun,
    ProviderBatch,
    TrackedWork,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)

logger = logging.getLogger(__name__)

RUN_TERMINAL_STATUSES = frozenset(
    {"completed", "partial_success", "failed", "cancelled"}
)
COLLECTION_SUCCESS_STATUSES = frozenset({"completed", "partial_success"})
ANALYSIS_SUCCESS_STATUSES = frozenset({"completed", "partial_success"})
PROJECTION_TERMINAL_STATUSES = frozenset({"completed", "stale", "failed"})

RUN_STATUSES = (
    "pending",
    "collecting",
    "analyzing",
    "reporting",
    "completed",
    "partial_success",
    "failed",
    "cancelled",
)
COLLECTION_STATUSES = (
    "pending",
    "running",
    "completed",
    "partial_success",
    "failed",
    "cancelled",
)
ANALYSIS_STATUSES = (
    "pending",
    "running",
    "completed",
    "partial_success",
    "failed",
    "skipped",
)
REPORT_STAGE_STATUSES = ("pending", "running", "completed", "failed", "skipped")
PROVIDER_BATCH_STATUSES = (
    "pending",
    "submitted",
    "processing",
    "completed",
    "partial_completed",
    "failed",
    "cancelled",
)
REPORT_STATUSES = ("pending", "generating", "completed", "failed")
PROJECTION_STATUSES = (
    "pending",
    "dispatched",
    "running",
    "completed",
    "stale",
    "failed",
)

#: 只读投影，避免 import 报告渲染/Agent 服务模块带来的重依赖与副作用。
_REPORT_TABLE = Table(
    "geo_report",
    MetaData(),
    Column("id", BigInteger),
    Column("status", String(20)),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
    Column("completed_at", DateTime(timezone=True)),
    Column("is_deleted", Boolean),
)
_AGENT_EXECUTION_TABLE = Table(
    "geo_agent_execution",
    MetaData(),
    Column("id", BigInteger),
    Column("agent_code", String(64)),
    Column("status", String(20)),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("is_deleted", Boolean),
)


def _sum_case(condition) -> Any:
    return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)


def _counts(row, prefix: str, statuses: tuple[str, ...]) -> dict[str, int]:
    mapping = row._mapping
    return {
        status: int(mapping.get(f"{prefix}_{status}") or 0) for status in statuses
    }


def _epoch(value: datetime | None) -> float | None:
    return as_utc(value).timestamp() if value is not None else None


def _age(now: datetime, value: datetime | None) -> float:
    if value is None:
        return 0.0
    return max(0.0, (now - as_utc(value)).total_seconds())


def _status_count_exprs(prefix: str, column, statuses: tuple[str, ...]):
    return [
        _sum_case(column == status).label(f"{prefix}_{status}")
        for status in statuses
    ]


def _run_metrics(db, now: datetime, cutoff: datetime, settings) -> dict[str, Any]:
    run_pending_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_RUN_PENDING_SECONDS
    )
    collection_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_COLLECTION_RUNNING_SECONDS
    )
    analysis_pending_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_ANALYSIS_PENDING_SECONDS
    )
    base = and_(
        MonitorRun.is_deleted.is_(False),
        or_(
            MonitorRun.status.notin_(RUN_TERMINAL_STATUSES),
            MonitorRun.created_at >= cutoff,
            and_(
                MonitorRun.collection_status.in_(COLLECTION_SUCCESS_STATUSES),
                MonitorRun.completed_at >= cutoff,
            ),
            # 阶段已就绪但尚未推进的旧行必须纳入，否则“最老 pending”会漏报。
            and_(
                MonitorRun.collection_status.in_(COLLECTION_SUCCESS_STATUSES),
                MonitorRun.analysis_status == "pending",
            ),
            and_(
                MonitorRun.analysis_status.in_(ANALYSIS_SUCCESS_STATUSES),
                MonitorRun.report_status == "pending",
            ),
        ),
    )
    running_expr = func.coalesce(MonitorRun.started_at, MonitorRun.created_at)
    analysis_ready_expr = func.coalesce(
        MonitorRun.completed_at, MonitorRun.created_at
    )
    exprs = [
        *_status_count_exprs("run_status", MonitorRun.status, RUN_STATUSES),
        *_status_count_exprs(
            "run_collection_status",
            MonitorRun.collection_status,
            COLLECTION_STATUSES,
        ),
        *_status_count_exprs(
            "run_analysis_status",
            MonitorRun.analysis_status,
            ANALYSIS_STATUSES,
        ),
        *_status_count_exprs(
            "run_report_status", MonitorRun.report_status, REPORT_STAGE_STATUSES
        ),
        func.min(
            case(
                (MonitorRun.status == "pending", MonitorRun.created_at),
                else_=None,
            )
        ).label("oldest_run_pending"),
        _sum_case(
            and_(
                MonitorRun.status == "pending",
                MonitorRun.created_at < run_pending_cutoff,
            )
        ).label("stalled_run_pending"),
        func.min(
            case(
                (
                    and_(
                        MonitorRun.status == "collecting",
                        MonitorRun.collection_status == "running",
                    ),
                    running_expr,
                ),
                else_=None,
            )
        ).label("oldest_run_collection_running"),
        _sum_case(
            and_(
                MonitorRun.status == "collecting",
                MonitorRun.collection_status == "running",
                running_expr < collection_cutoff,
            )
        ).label("stalled_run_collection_running"),
        func.min(
            case(
                (
                    and_(
                        MonitorRun.collection_status.in_(
                            COLLECTION_SUCCESS_STATUSES
                        ),
                        MonitorRun.analysis_status == "pending",
                    ),
                    analysis_ready_expr,
                ),
                else_=None,
            )
        ).label("oldest_analysis_pending"),
        _sum_case(
            and_(
                MonitorRun.collection_status.in_(COLLECTION_SUCCESS_STATUSES),
                MonitorRun.analysis_status == "pending",
                analysis_ready_expr < analysis_pending_cutoff,
            )
        ).label("stalled_analysis_pending"),
        func.max(
            case(
                (
                    MonitorRun.collection_status.in_(
                        COLLECTION_SUCCESS_STATUSES
                    ),
                    MonitorRun.completed_at,
                ),
                else_=None,
            )
        ).label("last_collection_success"),
    ]
    row = db.execute(select(*exprs).select_from(MonitorRun).where(base)).one()
    return {
        "status_counts": {
            "run_status": _counts(row, "run_status", RUN_STATUSES),
            "run_collection_status": _counts(
                row, "run_collection_status", COLLECTION_STATUSES
            ),
            "run_analysis_status": _counts(
                row, "run_analysis_status", ANALYSIS_STATUSES
            ),
            "run_report_status": _counts(
                row, "run_report_status", REPORT_STAGE_STATUSES
            ),
        },
        "oldest_pending": {
            "run_collection_pending": _age(now, row._mapping["oldest_run_pending"]),
            "run_analysis_pending": _age(now, row._mapping["oldest_analysis_pending"]),
        },
        "oldest_running": {
            "run_collection_running": _age(
                now, row._mapping["oldest_run_collection_running"]
            ),
        },
        "stalled": {
            "run_collection_pending": int(
                row._mapping["stalled_run_pending"] or 0
            ),
            "run_collection_running": int(
                row._mapping["stalled_run_collection_running"] or 0
            ),
            "run_analysis_pending": int(
                row._mapping["stalled_analysis_pending"] or 0
            ),
        },
        "last_success": {
            "run_collection": _epoch(row._mapping["last_collection_success"]),
        },
    }


def _analysis_metrics(db, now: datetime, cutoff: datetime, settings) -> dict[str, Any]:
    running_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_ANALYSIS_RUNNING_SECONDS
    )
    table = _AGENT_EXECUTION_TABLE
    base = and_(
        table.c.is_deleted.is_(False),
        table.c.agent_code == "analysis_orchestrator",
        or_(
            table.c.status == "running",
            and_(
                table.c.status == "success",
                table.c.finished_at >= cutoff,
            ),
        ),
    )
    row = db.execute(
        select(
            func.min(
                case(
                    (table.c.status == "running", table.c.started_at),
                    else_=None,
                )
            ).label("oldest"),
            _sum_case(
                and_(
                    table.c.status == "running",
                    table.c.started_at < running_cutoff,
                )
            ).label("stalled"),
            func.max(
                case(
                    (table.c.status == "success", table.c.finished_at),
                    else_=None,
                )
            ).label("last_success"),
        )
        .select_from(table)
        .where(base)
    ).one()
    return {
        "oldest_running": {
            "run_analysis_running": _age(now, row._mapping["oldest"]),
        },
        "stalled": {"run_analysis_running": int(row._mapping["stalled"] or 0)},
        "last_success": {"run_analysis": _epoch(row._mapping["last_success"])},
    }


def _report_metrics(db, now: datetime, cutoff: datetime, settings) -> dict[str, Any]:
    pending_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_REPORT_PENDING_SECONDS
    )
    generating_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_REPORT_GENERATING_SECONDS
    )
    table = _REPORT_TABLE
    base = and_(
        table.c.is_deleted.is_(False),
        or_(
            table.c.status.in_(("pending", "generating")),
            table.c.created_at >= cutoff,
            table.c.completed_at >= cutoff,
        ),
    )
    expr = select(
        *_status_count_exprs("report_status", table.c.status, REPORT_STATUSES),
        func.min(
            case((table.c.status == "pending", table.c.created_at), else_=None)
        ).label("oldest_pending"),
        _sum_case(
            and_(
                table.c.status == "pending",
                table.c.created_at < pending_cutoff,
            )
        ).label("stalled_pending"),
        func.min(
            case(
                (table.c.status == "generating", table.c.updated_at),
                else_=None,
            )
        ).label("oldest_generating"),
        _sum_case(
            and_(
                table.c.status == "generating",
                table.c.updated_at < generating_cutoff,
            )
        ).label("stalled_generating"),
        func.max(
            case(
                (table.c.status == "completed", table.c.completed_at),
                else_=None,
            )
        ).label("last_success"),
    ).select_from(table).where(base)
    row = db.execute(expr).one()
    return {
        "status_counts": {
            "report_status": _counts(row, "report_status", REPORT_STATUSES)
        },
        "oldest_pending": {
            "report_pending": _age(now, row._mapping["oldest_pending"]),
        },
        "oldest_running": {
            "report_generating": _age(now, row._mapping["oldest_generating"]),
        },
        "stalled": {
            "report_pending": int(row._mapping["stalled_pending"] or 0),
            "report_generating": int(row._mapping["stalled_generating"] or 0),
        },
        "last_success": {"report": _epoch(row._mapping["last_success"])},
    }


def _provider_batch_metrics(
    db, now: datetime, cutoff: datetime, settings
) -> dict[str, Any]:
    stall_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_PROVIDER_BATCH_SECONDS
    )
    base = and_(
        ProviderBatch.is_deleted.is_(False),
        or_(
            ProviderBatch.status.in_(("pending", "submitted", "processing")),
            ProviderBatch.created_at >= cutoff,
            ProviderBatch.completed_at >= cutoff,
        ),
    )
    pending_expr = ProviderBatch.created_at
    submitted_expr = func.coalesce(
        ProviderBatch.submitted_at, ProviderBatch.created_at
    )
    row = db.execute(
        select(
            *_status_count_exprs(
                "provider_batch_status",
                ProviderBatch.status,
                PROVIDER_BATCH_STATUSES,
            ),
            func.min(
                case(
                    (ProviderBatch.status == "pending", pending_expr),
                    else_=None,
                )
            ).label("oldest_pending"),
            func.min(
                case(
                    (ProviderBatch.status == "submitted", submitted_expr),
                    else_=None,
                )
            ).label("oldest_submitted"),
            func.min(
                case(
                    (ProviderBatch.status == "processing", submitted_expr),
                    else_=None,
                )
            ).label("oldest_processing"),
            _sum_case(
                and_(
                    ProviderBatch.status.in_(
                        ("pending", "submitted", "processing")
                    ),
                    submitted_expr < stall_cutoff,
                )
            ).label("stalled"),
            func.max(
                case(
                    (
                        ProviderBatch.status.in_(
                            ("completed", "partial_completed")
                        ),
                        ProviderBatch.completed_at,
                    ),
                    else_=None,
                )
            ).label("last_success"),
        )
        .select_from(ProviderBatch)
        .where(base)
    ).one()
    return {
        "status_counts": {
            "provider_batch_status": _counts(
                row, "provider_batch_status", PROVIDER_BATCH_STATUSES
            )
        },
        "provider_batch_oldest": {
            "pending": _age(now, row._mapping["oldest_pending"]),
            "submitted": _age(now, row._mapping["oldest_submitted"]),
            "processing": _age(now, row._mapping["oldest_processing"]),
        },
        "stalled": {"provider_batch": int(row._mapping["stalled"] or 0)},
        "last_success": {
            "provider_batch": _epoch(row._mapping["last_success"])
        },
    }


def _projection_run_metrics(
    db, now: datetime, cutoff: datetime, settings
) -> dict[str, Any]:
    pending_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_PROJECTION_PENDING_SECONDS
    )
    active = and_(
        WorkCitationProjectionState.status.in_(("dispatched", "running")),
        WorkCitationProjectionState.lease_until.is_not(None),
        WorkCitationProjectionState.lease_until > now,
    )
    expired = and_(
        WorkCitationProjectionState.status.in_(("dispatched", "running")),
        WorkCitationProjectionState.lease_until.is_not(None),
        WorkCitationProjectionState.lease_until <= now,
    )
    base = and_(
        WorkCitationProjectionState.is_deleted.is_(False),
        or_(
            WorkCitationProjectionState.status.notin_(
                PROJECTION_TERMINAL_STATUSES
            ),
            WorkCitationProjectionState.created_at >= cutoff,
            WorkCitationProjectionState.processed_at >= cutoff,
        ),
    )
    row = db.execute(
        select(
            *_status_count_exprs(
                "projection_run_status",
                WorkCitationProjectionState.status,
                PROJECTION_STATUSES,
            ),
            func.min(
                case(
                    (
                        WorkCitationProjectionState.status == "pending",
                        WorkCitationProjectionState.created_at,
                    ),
                    else_=None,
                )
            ).label("oldest_pending"),
            _sum_case(
                and_(
                    WorkCitationProjectionState.status == "pending",
                    WorkCitationProjectionState.created_at < pending_cutoff,
                )
            ).label("stalled_pending"),
            _sum_case(active).label("active_slots"),
            _sum_case(expired).label("expired_leases"),
            func.max(
                case(
                    (
                        WorkCitationProjectionState.status == "completed",
                        WorkCitationProjectionState.processed_at,
                    ),
                    else_=None,
                )
            ).label("last_success"),
        )
        .select_from(WorkCitationProjectionState)
        .where(base)
    ).one()
    return {
        "status_counts": {
            "projection_run_status": _counts(
                row, "projection_run_status", PROJECTION_STATUSES
            )
        },
        "oldest_pending": {
            "projection_run_pending": _age(now, row._mapping["oldest_pending"])
        },
        "stalled": {
            "projection_run_pending": int(
                row._mapping["stalled_pending"] or 0
            )
        },
        "active_slots": {"run": int(row._mapping["active_slots"] or 0)},
        "expired_leases": {"run": int(row._mapping["expired_leases"] or 0)},
        "last_success": {
            "projection_run": _epoch(row._mapping["last_success"])
        },
    }


def _projection_work_metrics(
    db, now: datetime, cutoff: datetime, settings
) -> dict[str, Any]:
    pending_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_PROJECTION_PENDING_SECONDS
    )
    active = and_(
        WorkCitationWorkProjectionState.status.in_(("dispatched", "running")),
        WorkCitationWorkProjectionState.lease_until.is_not(None),
        WorkCitationWorkProjectionState.lease_until > now,
    )
    expired = and_(
        WorkCitationWorkProjectionState.status.in_(("dispatched", "running")),
        WorkCitationWorkProjectionState.lease_until.is_not(None),
        WorkCitationWorkProjectionState.lease_until <= now,
    )
    base = and_(
        WorkCitationWorkProjectionState.is_deleted.is_(False),
        or_(
            WorkCitationWorkProjectionState.status.notin_(
                PROJECTION_TERMINAL_STATUSES
            ),
            WorkCitationWorkProjectionState.requested_at >= cutoff,
            WorkCitationWorkProjectionState.completed_at >= cutoff,
        ),
    )
    row = db.execute(
        select(
            *_status_count_exprs(
                "projection_work_status",
                WorkCitationWorkProjectionState.status,
                PROJECTION_STATUSES,
            ),
            func.min(
                case(
                    (
                        WorkCitationWorkProjectionState.status == "pending",
                        WorkCitationWorkProjectionState.requested_at,
                    ),
                    else_=None,
                )
            ).label("oldest_pending"),
            _sum_case(
                and_(
                    WorkCitationWorkProjectionState.status == "pending",
                    WorkCitationWorkProjectionState.requested_at < pending_cutoff,
                )
            ).label("stalled_pending"),
            _sum_case(active).label("active_slots"),
            _sum_case(expired).label("expired_leases"),
            func.max(
                case(
                    (
                        WorkCitationWorkProjectionState.status == "completed",
                        func.coalesce(
                            WorkCitationWorkProjectionState.completed_at,
                            WorkCitationWorkProjectionState.processed_at,
                        ),
                    ),
                    else_=None,
                )
            ).label("last_success"),
        )
        .select_from(WorkCitationWorkProjectionState)
        .where(base)
    ).one()
    return {
        "status_counts": {
            "projection_work_status": _counts(
                row, "projection_work_status", PROJECTION_STATUSES
            )
        },
        "oldest_pending": {
            "projection_work_pending": _age(now, row._mapping["oldest_pending"])
        },
        "stalled": {
            "projection_work_pending": int(
                row._mapping["stalled_pending"] or 0
            )
        },
        "active_slots": {"work": int(row._mapping["active_slots"] or 0)},
        "expired_leases": {"work": int(row._mapping["expired_leases"] or 0)},
        "last_success": {
            "projection_work": _epoch(row._mapping["last_success"])
        },
    }


def _projection_maintenance(db, now: datetime) -> dict[str, Any]:
    watermark = db.execute(
        select(
            WorkCitationProjectProjectionState.reconcile_watermark_at
        ).where(
            WorkCitationProjectProjectionState.project_id == 0,
            WorkCitationProjectProjectionState.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if watermark is None:
        return {
            "projection_maintenance_cursor_lag": None,
            "projection_maintenance_has_cursor": 0,
        }
    return {
        "projection_maintenance_cursor_lag": max(
            0.0, (now - as_utc(watermark)).total_seconds()
        ),
        "projection_maintenance_has_cursor": 1,
    }


def _work_tracking_metrics(
    db, now: datetime, settings
) -> dict[str, Any]:
    stall_cutoff = now - timedelta(
        seconds=settings.OBSERVABILITY_STALL_WORK_TRACKING_DUE_SECONDS
    )
    due = or_(
        TrackedWork.next_check_at.is_(None),
        TrackedWork.next_check_at <= now,
    )
    due_expr = func.coalesce(TrackedWork.next_check_at, TrackedWork.created_at)
    row = db.execute(
        select(
            _sum_case(due).label("due_total"),
            func.min(case((due, due_expr), else_=None)).label("oldest_due"),
            _sum_case(and_(due, due_expr < stall_cutoff)).label("stalled"),
        )
        .select_from(TrackedWork)
        .where(TrackedWork.is_deleted.is_(False))
    ).one()
    return {
        "work_tracking_due": int(row._mapping["due_total"] or 0),
        "work_tracking_oldest_due_age": _age(
            now, row._mapping["oldest_due"]
        ),
        "stalled": {"work_tracking_due": int(row._mapping["stalled"] or 0)},
    }


def _merge(base: dict[str, Any], extra: Mapping[str, Any]) -> None:
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(base.get(key), dict):
            base[key].update(value)
        elif key == "status_counts" and isinstance(value, Mapping):
            base["status_counts"].update(value)
        elif key == "stalled" and isinstance(value, Mapping):
            base["stalled"].update(value)
        elif key == "last_success" and isinstance(value, Mapping):
            base["last_success"].update(value)
        else:
            base[key] = value


def collect_business_snapshot(
    session_factory: sessionmaker,
    *,
    now: datetime | None = None,
    settings=None,
) -> dict[str, Any]:
    """执行固定数量的聚合 SQL，返回可直接导出的业务状态快照。"""
    from app.core.config import settings as default_settings

    runtime = settings or default_settings
    moment = now or now_utc()
    cutoff = moment - timedelta(
        days=runtime.OBSERVABILITY_BUSINESS_LOOKBACK_DAYS
    )
    with session_factory() as db:
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            # SET 不接受通用 bind 参数；值来自经过 ge/le 校验的 int 配置。
            timeout_ms = int(runtime.STATE_EXPORTER_QUERY_TIMEOUT_SECONDS) * 1000
            db.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
        snapshot: dict[str, Any] = {
            "collected_at": moment.timestamp(),
            "status_counts": {},
            "oldest_pending": {},
            "oldest_running": {},
            "stalled": {},
            "last_success": {},
            "provider_batch_oldest": {},
            "active_slots": {},
            "expired_leases": {},
        }
        for collector in (
            lambda: _run_metrics(db, moment, cutoff, runtime),
            lambda: _analysis_metrics(db, moment, cutoff, runtime),
            lambda: _report_metrics(db, moment, cutoff, runtime),
            lambda: _provider_batch_metrics(db, moment, cutoff, runtime),
            lambda: _projection_run_metrics(db, moment, cutoff, runtime),
            lambda: _projection_work_metrics(db, moment, cutoff, runtime),
            lambda: _projection_maintenance(db, moment),
            lambda: _work_tracking_metrics(db, moment, runtime),
        ):
            _merge(snapshot, collector())
        snapshot["core_results"] = collect_core_results_snapshot(
            db, now=moment, settings=runtime
        )
    return snapshot
