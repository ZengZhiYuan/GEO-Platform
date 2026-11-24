"""核心业务结果监控：每日 Run、每周报告与全部定时任务的只读聚合。

本模块只被 state exporter 周期调用，输出可直接导出的普通 dict；不写业务表，
不触发重试、报告生成或外部调用。所有查询都有行数/槽位上限，超过上限时
``evidence_complete=0`` 并输出 unknown 原因，而不是猜测为 0 或 completed。

判定原则：

- 只有业务终态 ``completed``（分析为 ``completed``）才算完整完成；
- 调度执行日志 ``success`` 只表示投递/Handler 成功，不直接等于业务完成；
- 新执行日志创建时写 ``business_status='pending'``，旧日志为 NULL，用于区分
  历史无证据与新任务处理中/超时；
- 计划槽位按任务配置时区计算，再换算北京时间归属自然日/周；
- 旧序列或缺失关联不反推成功。
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    case,
    func,
    select,
)
from sqlalchemy.orm import Session

from app.core.timezone import as_utc, to_store
from app.geo_generate.models import OptimizationAnalysis, SkeletonAnalysisRun
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.reports.period import compute_previous_period
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog

#: 只读投影，避免导入报告渲染/LLM/OSS 等重模块。
_REPORT_TABLE = Table(
    "geo_report",
    MetaData(),
    Column("id", BigInteger),
    Column("project_id", BigInteger),
    Column("report_type", String(20)),
    Column("template_code", String(64)),
    Column("period_start", DateTime(timezone=True)),
    Column("period_end", DateTime(timezone=True)),
    Column("generation_no", BigInteger),
    Column("schedule_execution_log_id", BigInteger),
    Column("status", String(20)),
    Column("created_at", DateTime(timezone=True)),
    Column("completed_at", DateTime(timezone=True)),
    Column("is_deleted", Boolean),
)

logger = logging.getLogger(__name__)

BEIJING = ZoneInfo("Asia/Shanghai")
DAILY_WINDOWS = ("today", "yesterday")
WEEKLY_WINDOWS = ("this_week", "last_week")

#: 注册表内全部 task_type → 完成证据来源（与 docs 对照表同步）。
TASK_EVIDENCE_SOURCES: dict[str, str] = {
    "monitor_run": "execution_log.subject -> MonitorRun collection/analysis completed",
    "competitive_subscription": "linked GeoReport rows all completed",
    "optimization_analysis": "linked OptimizationAnalysis rows all succeeded",
    "skeleton_analysis": "linked SkeletonAnalysisRun rows all succeeded",
    "skeleton_reconciliation": "execution_log.business_status completed",
    "fact_integrity_audit": "execution_log.business_status completed",
    "llm_failure_log_purge": "execution_log.business_status completed/skipped",
    "schedule_execution_log_purge": "execution_log.business_status completed",
    "work_citation_projection_recovery": "execution_log.business_status completed",
    "work_citation_daily_maintenance": "execution_log.business_status completed",
    "failed_collection_backfill": "scan actor execution_log.business_status completed",
}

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
REPORT_STATUSES = ("pending", "generating", "completed", "failed")

TASK_STATES = (
    "completed",
    "partial_success",
    "failed",
    "cancelled",
    "skipped",
    "in_progress",
    "not_yet_due",
    "timed_out",
    "missed",
    "unknown",
)
TASK_BAD_STATES = frozenset(
    {"failed", "timed_out", "missed", "partial_success", "cancelled", "unknown"}
)
UNFINISHED_REASONS = (
    "failed",
    "timed_out",
    "missed",
    "partial_success",
    "cancelled",
    "unknown",
)
UNKNOWN_REASONS = (
    "historical_without_business_evidence",
    "historical_without_subject",
    "expected_count_missing",
    "no_expected_in_horizon",
    "invalid_schedule_config",
    "schedules_truncated",
    "logs_truncated",
    "runs_truncated",
    "children_truncated",
    "subject_missing",
    "child_missing",
    "unknown_status",
    "missing_planned_time",
)
DAILY_NOT_COMPLETED_REASONS = (
    "not_yet_due",
    "in_progress",
    "timed_out",
    "missed",
    "terminal_non_completed",
    "analysis_non_completed",
    "unknown",
)
WEEKLY_NOT_COMPLETED_REASONS = (
    "pending",
    "generating",
    "failed",
    "batch_failed",
    "partial_success",
    "cancelled",
    "skipped",
    "missing",
    "timed_out",
    "schedule_missed",
    "unknown",
)
WEEKLY_SKIPPED_REASONS = ("no_data", "disabled", "deleted")
DAILY_OUTCOMES = ("empty", "all_completed", "in_progress", "anomaly", "unknown")
WEEKLY_OUTCOMES = (
    "empty",
    "all_completed",
    "in_progress",
    "not_yet_due",
    "skipped",
    "anomaly",
    "unknown",
)


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    id: int
    code: str | None
    name: str
    task_class: str | None
    task_type: str | None
    trigger_type: str | None
    cron_expr: str | None
    interval_seconds: int | None
    timezone: str | None
    anchor_at: datetime | None


@dataclass(frozen=True, slots=True)
class LogRow:
    id: int
    schedule_id: int
    planned_fire_time: datetime
    finished_at: datetime | None
    status: str
    skip_reason: str | None
    error_code: str | None
    task_type: str | None
    subject_type: str | None
    subject_id: str | None
    business_status: str | None
    business_finished_at: datetime | None
    business_expected_count: int | None
    business_error_code: str | None
    business_detail: Mapping[str, object] | None


@dataclass(frozen=True, slots=True)
class RunRow:
    id: int
    trigger_type: str
    triggered_by: int | None
    status: str
    collection_status: str
    analysis_status: str
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReportRow:
    id: int
    schedule_execution_log_id: int | None
    status: str
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ChildRow:
    id: int
    schedule_execution_log_id: int | None
    status: str
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class Evaluation:
    state: str
    reason: str
    unknown_reason: str | None = None


def _epoch(value: datetime | None) -> float | None:
    return as_utc(value).timestamp() if value is not None else None


def _status_counts(statuses: Iterable[str], allowed: tuple[str, ...]) -> dict[str, int]:
    counts = {status: 0 for status in allowed}
    for status in statuses:
        if status in counts:
            counts[status] += 1
    return counts


def _task_timeout_seconds(task_type: str | None, settings) -> int:
    default = int(
        getattr(settings, "OBSERVABILITY_TASK_DEFAULT_TIMEOUT_SECONDS", 21600)
    )
    raw = getattr(settings, "OBSERVABILITY_TASK_TIMEOUT_OVERRIDES", "") or ""
    if not raw or not task_type:
        return default
    for item in str(raw).split(","):
        key, separator, value = item.partition("=")
        if not separator or key.strip() != task_type:
            continue
        try:
            seconds = int(value.strip())
        except ValueError:
            logger.warning(
                "invalid task timeout override ignored task_type=%s value=%r",
                task_type,
                value,
            )
            return default
        return seconds if seconds > 0 else default
    return default


def _beijing_day(now: datetime, offset: int) -> tuple[date, datetime, datetime]:
    local = as_utc(now).astimezone(BEIJING)
    target = local.date() + timedelta(days=offset)
    start_local = datetime.combine(target, time.min, BEIJING)
    end_local = start_local + timedelta(days=1)
    return target, to_store(start_local), to_store(end_local)


def _beijing_week(now: datetime, offset: int) -> tuple[date, datetime, datetime]:
    local = as_utc(now).astimezone(BEIJING)
    monday = local.date() - timedelta(days=local.weekday())
    target = monday + timedelta(days=7 * offset)
    start_local = datetime.combine(target, time.min, BEIJING)
    end_local = start_local + timedelta(days=7)
    return target, to_store(start_local), to_store(end_local)


def _weekly_report_inventory(
    db: Session, *, start: datetime, end: datetime, settings: Any
) -> dict[str, Any]:
    """按内容周统计已有报告；版本排序与报告中心的五列逻辑身份一致。

    SQL 在完整候选集上排序、汇总，仅返回至多四行状态聚合，不读取大 JSON。
    达到现有报告查询额度时拒绝发布数量；不能 LIMIT 后冒充全量。
    statement timeout 由同一 state-exporter 刷新事务设置。
    """
    report = _REPORT_TABLE.c
    identity = [report.project_id, report.report_type, report.period_start,
                report.period_end, report.template_code]
    ranked = select(
        report.status,
        report.schedule_execution_log_id,
        func.row_number().over(
            partition_by=identity,
            order_by=(report.generation_no.desc(), report.id.desc()),
        ).label("version_rank"),
        func.count().over(partition_by=identity).label("version_rows"),
    ).where(
        report.report_type == "weekly",
        report.template_code == "competitive_periodic_v2",
        report.is_deleted.is_(False),
        report.period_start == as_utc(start),
        report.period_end == as_utc(end),
    ).subquery()
    rows = db.execute(
        select(
            ranked.c.status,
            func.count().label("created"),
            func.sum(ranked.c.version_rows).label("version_rows"),
            func.sum(case((ranked.c.schedule_execution_log_id.is_(None), 1), else_=0))
                .label("unlinked_latest"),
        ).where(ranked.c.version_rank == 1).group_by(ranked.c.status)
    ).all()
    created = sum(int(row.created) for row in rows)
    version_rows = sum(int(row.version_rows) for row in rows)
    unlinked = sum(int(row.unlinked_latest) for row in rows)
    counts = {status: 0 for status in REPORT_STATUSES}
    for row in rows:
        if row.status in counts:
            counts[row.status] = int(row.created)
    complete = (
        version_rows < int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
        and sum(counts.values()) == created
        and version_rows >= created
        and 0 <= unlinked <= created
    )
    return {
        "created": created if complete else None,
        "status_counts": counts if complete else {},
        "version_rows": version_rows if complete else None,
        "unlinked_latest": unlinked if complete else None,
        "query_complete": int(complete),
        "content_start": _epoch(start),
        "content_end": _epoch(end),
    }


def _cron_trigger(schedule: ScheduleRow) -> CronTrigger | None:
    if (
        schedule.trigger_type != "cron"
        or not schedule.cron_expr
        or not schedule.timezone
        or schedule.interval_seconds is not None
        or schedule.anchor_at is not None
    ):
        return None
    try:
        return CronTrigger.from_crontab(
            schedule.cron_expr, timezone=ZoneInfo(schedule.timezone)
        )
    except Exception:  # noqa: BLE001 - 非法配置只输出 unknown
        return None


def _cron_occurrences(
    trigger: CronTrigger,
    start: datetime,
    end: datetime,
    limit: int,
    *,
    include_end: bool = False,
) -> tuple[list[datetime], bool]:
    occurrences: list[datetime] = []
    previous: datetime | None = None
    cursor = as_utc(start)
    while len(occurrences) < limit:
        fire = trigger.get_next_fire_time(previous, cursor)
        if fire is None:
            return occurrences, True
        fire_utc = as_utc(fire)
        if fire_utc > as_utc(end) or (
            not include_end and fire_utc == as_utc(end)
        ):
            return occurrences, True
        if fire_utc >= as_utc(start):
            occurrences.append(fire_utc)
        previous = fire
        cursor = fire + timedelta(microseconds=1)
    return occurrences, False


def _interval_anchor(schedule: ScheduleRow) -> tuple[datetime, int] | None:
    if schedule.trigger_type != "interval":
        return None
    if (
        not schedule.interval_seconds
        or schedule.interval_seconds <= 0
        or schedule.anchor_at is None
        or schedule.cron_expr is not None
        or schedule.timezone is not None
    ):
        return None
    return as_utc(schedule.anchor_at), int(schedule.interval_seconds)


def _interval_occurrence_count(
    anchor: datetime, interval_seconds: int, start: datetime, end: datetime
) -> int:
    if end <= start:
        return 0
    interval_us = interval_seconds * 1_000_000
    start_us = int((as_utc(start) - anchor).total_seconds() * 1_000_000)
    end_us = int((as_utc(end) - anchor).total_seconds() * 1_000_000)
    k_min = max(0, math.ceil(start_us / interval_us))
    k_max = math.floor((end_us - 1) / interval_us)
    return max(0, k_max - k_min + 1)


def _interval_latest(
    anchor: datetime, interval_seconds: int, now: datetime
) -> tuple[datetime | None, datetime | None]:
    interval = timedelta(seconds=interval_seconds)
    if anchor > as_utc(now):
        return None, anchor
    elapsed = as_utc(now) - anchor
    index = int(elapsed.total_seconds() // interval_seconds)
    latest = anchor + interval * index
    return latest, latest + interval


def _schedule_occurrences(
    schedule: ScheduleRow,
    start: datetime,
    end: datetime,
    limit: int,
) -> tuple[list[datetime], datetime | None, bool]:
    """返回窗口内计划槽位、下一个计划时刻与配置是否有效。"""
    trigger = _cron_trigger(schedule)
    if trigger is not None:
        occurrences, complete = _cron_occurrences(trigger, start, end, limit)
        next_fire = trigger.get_next_fire_time(None, as_utc(end))
        return occurrences, as_utc(next_fire) if next_fire else None, complete
    interval = _interval_anchor(schedule)
    if interval is not None:
        anchor, seconds = interval
        expected = _interval_occurrence_count(anchor, seconds, start, end)
        if expected > limit:
            return [], None, False
        occurrences = []
        cursor = anchor
        if cursor < as_utc(start):
            index = math.ceil(
                int((as_utc(start) - anchor).total_seconds() * 1_000_000)
                / (seconds * 1_000_000)
            )
            cursor = anchor + timedelta(seconds=seconds * max(0, index))
        while cursor < as_utc(end) and len(occurrences) < limit:
            if cursor >= as_utc(start):
                occurrences.append(cursor)
            cursor += timedelta(seconds=seconds)
        next_fire = cursor
        return occurrences, next_fire, True
    return [], None, False


def _latest_expected(
    schedule: ScheduleRow, now: datetime, max_days: int, limit: int
) -> tuple[datetime | None, datetime | None, bool]:
    """最近一个已到点计划时刻、下一个计划时刻、配置是否有效/未超上限。"""
    interval = _interval_anchor(schedule)
    if interval is not None:
        return (*_interval_latest(interval[0], interval[1], now), True)
    trigger = _cron_trigger(schedule)
    if trigger is None:
        return None, None, False
    next_fire = trigger.get_next_fire_time(None, as_utc(now))
    for days in (2, 8, 16, 35):
        if days > max_days:
            break
        start = as_utc(now) - timedelta(days=days)
        occurrences, complete = _cron_occurrences(
            trigger, start, now, limit, include_end=True
        )
        if not complete:
            return None, as_utc(next_fire) if next_fire else None, False
        if occurrences:
            return occurrences[-1], as_utc(next_fire) if next_fire else None, True
    return None, as_utc(next_fire) if next_fire else None, True


def _load_schedules(
    db: Session, settings, *, daily_runs_only: bool = False
) -> tuple[list[ScheduleRow], bool]:
    limit = int(getattr(settings, "OBSERVABILITY_MAX_SCHEDULES", 2000))
    conditions = [
        GeoSchedule.enabled.is_(True),
        GeoSchedule.is_deleted.is_(False),
    ]
    if daily_runs_only:
        # 每日计划和实际 Run 使用同一项目范围，并在查询上限前排除暂停项目。
        conditions.extend(
            (
                func.coalesce(GeoSchedule.task_type, "monitor_run") == "monitor_run",
                GeoSchedule.scope_type == "project",
                GeoSchedule.scope_id.in_(
                    select(MonitorProject.id).where(
                        MonitorProject.monitoring_paused.is_(False)
                    )
                ),
            )
        )
    rows = db.execute(
        select(
            GeoSchedule.id,
            GeoSchedule.code,
            GeoSchedule.name,
            GeoSchedule.task_class,
            GeoSchedule.task_type,
            GeoSchedule.trigger_type,
            GeoSchedule.cron_expr,
            GeoSchedule.interval_seconds,
            GeoSchedule.timezone,
            GeoSchedule.anchor_at,
        )
        .where(*conditions)
        .order_by(GeoSchedule.id)
        .limit(limit + 1)
    ).all()
    complete = len(rows) <= limit
    return [ScheduleRow(*row) for row in rows[:limit]], complete


def _load_logs(
    db: Session,
    start: datetime,
    end: datetime,
    settings,
    *,
    task_type: str | None = None,
    daily_runs_only: bool = False,
) -> tuple[list[LogRow], bool]:
    limit = int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
    conditions = [
        GeoScheduleExecutionLog.planned_fire_time >= as_utc(start),
        GeoScheduleExecutionLog.planned_fire_time <= as_utc(end),
    ]
    if task_type is not None:
        conditions.append(GeoScheduleExecutionLog.task_type == task_type)
    if daily_runs_only:
        # 保留停用/软删调度的已有 Run 归属；不依赖旧日志可能缺失的 scope 快照。
        conditions.extend(
            (
                GeoScheduleExecutionLog.subject_type == "monitor_run",
                GeoScheduleExecutionLog.schedule_id.in_(
                    select(GeoSchedule.id).where(
                        GeoSchedule.scope_type == "project",
                        GeoSchedule.scope_id.in_(
                            select(MonitorProject.id).where(
                                MonitorProject.monitoring_paused.is_(False)
                            )
                        ),
                    )
                ),
            )
        )
    rows = db.execute(
        select(
            GeoScheduleExecutionLog.id,
            GeoScheduleExecutionLog.schedule_id,
            GeoScheduleExecutionLog.planned_fire_time,
            GeoScheduleExecutionLog.finished_at,
            GeoScheduleExecutionLog.status,
            GeoScheduleExecutionLog.skip_reason,
            GeoScheduleExecutionLog.error_code,
            GeoScheduleExecutionLog.task_type,
            GeoScheduleExecutionLog.subject_type,
            GeoScheduleExecutionLog.subject_id,
            GeoScheduleExecutionLog.business_status,
            GeoScheduleExecutionLog.business_finished_at,
            GeoScheduleExecutionLog.business_expected_count,
            GeoScheduleExecutionLog.business_error_code,
            GeoScheduleExecutionLog.business_detail,
        )
        .where(*conditions)
        .order_by(
            GeoScheduleExecutionLog.planned_fire_time,
            GeoScheduleExecutionLog.id,
        )
        .limit(limit + 1)
    ).all()
    complete = len(rows) <= limit
    return [LogRow(*row) for row in rows[:limit]], complete


def _load_latest_logs(
    db: Session, start: datetime, end: datetime, settings
) -> tuple[dict[int, LogRow], bool]:
    limit = int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
    subquery = (
        select(
            GeoScheduleExecutionLog.id,
            GeoScheduleExecutionLog.schedule_id,
            GeoScheduleExecutionLog.planned_fire_time,
            GeoScheduleExecutionLog.finished_at,
            GeoScheduleExecutionLog.status,
            GeoScheduleExecutionLog.skip_reason,
            GeoScheduleExecutionLog.error_code,
            GeoScheduleExecutionLog.task_type,
            GeoScheduleExecutionLog.subject_type,
            GeoScheduleExecutionLog.subject_id,
            GeoScheduleExecutionLog.business_status,
            GeoScheduleExecutionLog.business_finished_at,
            GeoScheduleExecutionLog.business_expected_count,
            GeoScheduleExecutionLog.business_error_code,
            GeoScheduleExecutionLog.business_detail,
            func.row_number()
            .over(
                partition_by=GeoScheduleExecutionLog.schedule_id,
                order_by=GeoScheduleExecutionLog.planned_fire_time.desc(),
            )
            .label("rn"),
        )
        .where(
            GeoScheduleExecutionLog.planned_fire_time >= as_utc(start),
            GeoScheduleExecutionLog.planned_fire_time <= as_utc(end),
        )
        .subquery()
    )
    rows = db.execute(
        select(subquery).where(subquery.c.rn == 1).limit(limit + 1)
    ).all()
    complete = len(rows) <= limit
    latest: dict[int, LogRow] = {}
    for row in rows[:limit]:
        values = tuple(row)[:15]
        latest[int(values[1])] = LogRow(*values)
    return latest, complete


def _load_runs(
    db: Session, start: datetime, end: datetime, settings
) -> tuple[list[RunRow], bool]:
    limit = int(getattr(settings, "OBSERVABILITY_MAX_RUNS", 20000))
    rows = db.execute(
        select(
            MonitorRun.id,
            MonitorRun.trigger_type,
            MonitorRun.triggered_by,
            MonitorRun.status,
            MonitorRun.collection_status,
            MonitorRun.analysis_status,
            MonitorRun.created_at,
            MonitorRun.completed_at,
        )
        .where(
            MonitorRun.is_deleted.is_(False),
            MonitorRun.project_id.in_(
                select(MonitorProject.id).where(
                    MonitorProject.monitoring_paused.is_(False)
                )
            ),
            MonitorRun.created_at >= as_utc(start),
            MonitorRun.created_at < as_utc(end),
        )
        .order_by(MonitorRun.created_at, MonitorRun.id)
        .limit(limit + 1)
    ).all()
    complete = len(rows) <= limit
    return [RunRow(*row) for row in rows[:limit]], complete


def _load_runs_by_ids(
    db: Session, run_ids: set[int], settings
) -> tuple[dict[int, RunRow], bool]:
    if not run_ids:
        return {}, True
    limit = int(getattr(settings, "OBSERVABILITY_MAX_RUNS", 20000))
    ids = sorted(run_ids)
    complete = len(ids) <= limit
    rows: dict[int, RunRow] = {}
    for chunk in _chunks(ids[:limit], 800):
        for row in db.execute(
            select(
                MonitorRun.id,
                MonitorRun.trigger_type,
                MonitorRun.triggered_by,
                MonitorRun.status,
                MonitorRun.collection_status,
                MonitorRun.analysis_status,
                MonitorRun.created_at,
                MonitorRun.completed_at,
            ).where(MonitorRun.id.in_(chunk))
        ).all():
            rows[int(row[0])] = RunRow(*row)
    return rows, complete


def _load_reports(
    db: Session, log_ids: set[int], settings
) -> tuple[dict[int, list[ReportRow]], bool]:
    if not log_ids:
        return {}, True
    limit = int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
    ids = sorted(log_ids)
    complete = len(ids) <= limit
    reports: dict[int, list[ReportRow]] = defaultdict(list)
    for chunk in _chunks(ids[:limit], 800):
        for row in db.execute(
            select(
                _REPORT_TABLE.c.id,
                _REPORT_TABLE.c.schedule_execution_log_id,
                _REPORT_TABLE.c.status,
                _REPORT_TABLE.c.created_at,
                _REPORT_TABLE.c.completed_at,
            ).where(
                _REPORT_TABLE.c.schedule_execution_log_id.in_(chunk),
                _REPORT_TABLE.c.is_deleted.is_(False),
            )
        ).all():
            reports[int(row[1])].append(ReportRow(*row))
    return reports, complete


def _load_optimization_children(
    db: Session, log_ids: set[int], settings
) -> tuple[dict[int, list[ChildRow]], bool]:
    if not log_ids:
        return {}, True
    limit = int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
    ids = sorted(log_ids)
    complete = len(ids) <= limit
    children: dict[int, list[ChildRow]] = defaultdict(list)
    for chunk in _chunks(ids[:limit], 800):
        for row in db.execute(
            select(
                OptimizationAnalysis.id,
                OptimizationAnalysis.schedule_execution_log_id,
                OptimizationAnalysis.status,
                OptimizationAnalysis.created_at,
                OptimizationAnalysis.completed_at,
            ).where(
                OptimizationAnalysis.schedule_execution_log_id.in_(chunk),
                OptimizationAnalysis.is_deleted.is_(False),
            )
        ).all():
            children[int(row[1])].append(ChildRow(*row))
    return children, complete


def _load_skeleton_children(
    db: Session, log_ids: set[int], settings
) -> tuple[dict[int, list[ChildRow]], bool]:
    if not log_ids:
        return {}, True
    limit = int(getattr(settings, "OBSERVABILITY_MAX_EXECUTION_LOGS", 50000))
    ids = sorted(log_ids)
    complete = len(ids) <= limit
    children: dict[int, list[ChildRow]] = defaultdict(list)
    for chunk in _chunks(ids[:limit], 800):
        for row in db.execute(
            select(
                SkeletonAnalysisRun.id,
                SkeletonAnalysisRun.schedule_execution_log_id,
                SkeletonAnalysisRun.status,
                SkeletonAnalysisRun.created_at,
                SkeletonAnalysisRun.completed_at,
            ).where(
                SkeletonAnalysisRun.schedule_execution_log_id.in_(chunk),
                SkeletonAnalysisRun.is_deleted.is_(False),
            )
        ).all():
            children[int(row[1])].append(ChildRow(*row))
    return children, complete


def _chunks(values: list[int], size: int) -> Iterable[list[int]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def _detail_int(detail: Mapping[str, object] | None, key: str) -> int:
    if not detail:
        return 0
    value = detail.get(key)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _deadline(planned: datetime, task_type: str | None, settings) -> datetime:
    return as_utc(planned) + timedelta(
        seconds=_task_timeout_seconds(task_type, settings)
    )


def _in_progress_or_timeout(
    now: datetime, planned: datetime, task_type: str | None, settings, reason: str
) -> Evaluation:
    if as_utc(now) > _deadline(planned, task_type, settings):
        return Evaluation("timed_out", reason)
    return Evaluation("in_progress", reason)


def _evaluate_monitor_run(
    log: LogRow, now: datetime, settings, context: "_EvaluationContext"
) -> Evaluation:
    if log.subject_type != "monitor_run" or log.subject_id is None:
        if log.business_status is None:
            return Evaluation(
                "unknown", "subject_missing", "historical_without_subject"
            )
        return _in_progress_or_timeout(
            now, log.planned_fire_time, "monitor_run", settings, "subject_missing"
        )
    try:
        run_id = int(log.subject_id)
    except (TypeError, ValueError):
        return Evaluation("unknown", "subject_missing", "subject_missing")
    run = context.runs_by_id.get(run_id)
    if run is None:
        if log.business_status is None:
            return Evaluation(
                "unknown", "subject_missing", "historical_without_subject"
            )
        return _in_progress_or_timeout(
            now, log.planned_fire_time, "monitor_run", settings, "subject_missing"
        )
    run_deadline = _deadline(log.planned_fire_time, "monitor_run", settings)
    analysis_base = as_utc(run.completed_at or run.created_at)
    analysis_deadline = analysis_base + timedelta(
        seconds=int(
            getattr(settings, "OBSERVABILITY_RUN_ANALYSIS_TIMEOUT_SECONDS", 14400)
        )
    )
    if run.status == "failed":
        return Evaluation("failed", "run_failed")
    if run.status == "cancelled":
        return Evaluation("cancelled", "run_cancelled")
    if run.status == "partial_success":
        return Evaluation("partial_success", "run_partial_success")
    if run.status == "completed":
        if run.analysis_status == "completed":
            return Evaluation("completed", "run_completed")
        if run.analysis_status == "skipped":
            return Evaluation("skipped", "analysis_skipped")
        if run.analysis_status == "failed":
            return Evaluation("failed", "analysis_failed")
        if run.analysis_status == "partial_success":
            return Evaluation("partial_success", "analysis_partial_success")
        if as_utc(now) > analysis_deadline or as_utc(now) > run_deadline:
            return Evaluation("timed_out", "analysis_running")
        return Evaluation("in_progress", "analysis_running")
    if as_utc(now) > run_deadline:
        return Evaluation("timed_out", "run_running")
    return Evaluation("in_progress", "run_running")


def _evaluate_reports(
    log: LogRow, now: datetime, settings, context: "_EvaluationContext"
) -> Evaluation:
    reports = context.reports_by_log.get(log.id, [])
    if log.business_status is None:
        return Evaluation(
            "unknown",
            "batch_evidence_missing",
            "historical_without_business_evidence",
        )
    if log.business_status == "failed":
        return Evaluation("failed", log.business_error_code or "batch_failed")
    expected = log.business_expected_count
    if expected is None:
        if not reports and log.business_status in {"completed", "skipped"}:
            expected = 0
        else:
            return Evaluation(
                "unknown", "expected_count_missing", "expected_count_missing"
            )
    if expected < len(reports):
        # 已有报告行必须纳入完成判定，不能被较小的预期数掩盖。
        expected = len(reports)
    statuses = [report.status for report in reports]
    completed = sum(1 for status in statuses if status == "completed")
    failed = sum(1 for status in statuses if status == "failed")
    pending = sum(1 for status in statuses if status in {"pending", "generating"})
    deadline = _deadline(
        log.planned_fire_time, "competitive_subscription", settings
    )
    if expected == 0 and not reports:
        return Evaluation("completed", "no_expected_reports")
    if failed:
        return Evaluation("failed", "report_failed")
    if len(reports) < expected:
        if as_utc(now) > deadline:
            return Evaluation("missed", "report_missing")
        return Evaluation("in_progress", "report_missing")
    if completed >= expected:
        return Evaluation("completed", "reports_completed")
    if pending:
        if as_utc(now) > deadline:
            return Evaluation("timed_out", "report_not_completed")
        return Evaluation("in_progress", "report_pending")
    if as_utc(now) > deadline:
        return Evaluation("timed_out", "report_not_completed")
    return Evaluation("in_progress", "report_not_completed")


def _evaluate_children(
    log: LogRow,
    now: datetime,
    settings,
    children: list[ChildRow],
    *,
    task_type: str,
    completed_status: str,
) -> Evaluation:
    if log.business_status is None:
        return Evaluation(
            "unknown",
            "batch_evidence_missing",
            "historical_without_business_evidence",
        )
    if log.business_status == "failed":
        return Evaluation("failed", log.business_error_code or "batch_failed")
    expected = log.business_expected_count
    if expected is None:
        expected = len(children) if children else None
    if expected is None:
        return Evaluation(
            "unknown", "expected_count_missing", "expected_count_missing"
        )
    if expected < len(children):
        # 已创建的子业务行必须纳入完成判定。
        expected = len(children)
    statuses = [child.status for child in children]
    completed = sum(1 for status in statuses if status == completed_status)
    failed = sum(1 for status in statuses if status == "failed")
    partial = sum(1 for status in statuses if status == "partial_success")
    pending = sum(1 for status in statuses if status in {"pending", "running"})
    deadline = _deadline(log.planned_fire_time, task_type, settings)
    if expected == 0 and not children:
        return Evaluation("completed", "no_expected_children")
    if failed:
        if completed or partial:
            return Evaluation("partial_success", "child_failed")
        return Evaluation("failed", "child_failed")
    if partial:
        return Evaluation("partial_success", "child_partial_success")
    if len(children) < expected:
        if as_utc(now) > deadline:
            return Evaluation("missed", "child_missing")
        return Evaluation("in_progress", "child_missing")
    if completed >= expected:
        if _detail_int(log.business_detail, "failed") > 0:
            return Evaluation("partial_success", "batch_project_failures")
        return Evaluation("completed", "children_completed")
    if pending:
        if as_utc(now) > deadline:
            return Evaluation("timed_out", "child_not_completed")
        return Evaluation("in_progress", "child_pending")
    if as_utc(now) > deadline:
        return Evaluation("timed_out", "child_not_completed")
    return Evaluation("in_progress", "child_not_completed")


def _evaluate_direct(
    log: LogRow, now: datetime, settings
) -> Evaluation:
    task_type = log.task_type
    if log.business_status is None:
        return Evaluation(
            "unknown",
            "business_evidence_missing",
            "historical_without_business_evidence",
        )
    if log.business_status == "completed":
        return Evaluation("completed", "business_completed")
    if log.business_status == "failed":
        return Evaluation("failed", log.business_error_code or "business_failed")
    if log.business_status == "partial_success":
        return Evaluation("partial_success", "business_partial_success")
    if log.business_status == "skipped":
        return Evaluation("skipped", "business_skipped")
    if log.business_status in {"pending", "dispatched"}:
        return _in_progress_or_timeout(
            now, log.planned_fire_time, task_type, settings, "business_pending"
        )
    return Evaluation("unknown", "unknown_status", "unknown_status")


@dataclass
class _EvaluationContext:
    runs_by_id: dict[int, RunRow]
    reports_by_log: dict[int, list[ReportRow]]
    optimization_by_log: dict[int, list[ChildRow]]
    skeleton_by_log: dict[int, list[ChildRow]]
    planned_by_run_id: dict[int, datetime]


def _evaluate_log(
    log: LogRow,
    now: datetime,
    settings,
    context: _EvaluationContext,
) -> Evaluation:
    if log.status == "failed":
        return Evaluation("failed", log.error_code or "dispatch_failed")
    if log.status == "skipped":
        return Evaluation("skipped", log.skip_reason or "skipped")
    if log.status == "started":
        return _in_progress_or_timeout(
            now, log.planned_fire_time, log.task_type, settings, "execution_started"
        )
    task_type = log.task_type
    if task_type == "monitor_run":
        return _evaluate_monitor_run(log, now, settings, context)
    if task_type == "competitive_subscription":
        return _evaluate_reports(log, now, settings, context)
    if task_type == "optimization_analysis":
        return _evaluate_children(
            log,
            now,
            settings,
            context.optimization_by_log.get(log.id, []),
            task_type=task_type,
            completed_status="succeeded",
        )
    if task_type == "skeleton_analysis":
        return _evaluate_children(
            log,
            now,
            settings,
            context.skeleton_by_log.get(log.id, []),
            task_type=task_type,
            completed_status="succeeded",
        )
    return _evaluate_direct(log, now, settings)


def _count_state(
    state_counts: dict[str, int],
    unknown_counts: dict[str, int],
    skipped_counts: dict[str, int],
    evaluation: Evaluation,
) -> None:
    state_counts[evaluation.state] = state_counts.get(evaluation.state, 0) + 1
    if evaluation.unknown_reason:
        unknown_counts[evaluation.unknown_reason] = (
            unknown_counts.get(evaluation.unknown_reason, 0) + 1
        )
    if evaluation.state == "skipped":
        reason = evaluation.reason or "skipped"
        skipped_counts[reason] = skipped_counts.get(reason, 0) + 1


def _daily_run_window(
    db: Session,
    now: datetime,
    settings,
    window_name: str,
    schedules: list[ScheduleRow],
    schedules_complete: bool,
    logs_complete: bool,
    planned_by_run_id: dict[int, datetime],
) -> dict[str, Any]:
    offset = 0 if window_name == "today" else -1
    target_date, start, end = _beijing_day(now, offset)
    lookback_hours = int(
        getattr(settings, "OBSERVABILITY_DAILY_RUN_LOOKBACK_HOURS", 72)
    )
    # 计划 Run 可能在计划触发日之后的午夜才创建；加载窗口两侧都放宽，
    # 再按计划触发日/创建日归属，避免跨午夜计划 Run 被漏计。
    runs, runs_complete = _load_runs(
        db,
        start - timedelta(hours=lookback_hours),
        end + timedelta(hours=lookback_hours),
        settings,
    )
    expected_slots: list[tuple[int, datetime]] = []
    invalid_schedules = 0
    occurrence_cap = int(
        getattr(settings, "OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE", 5000)
    )
    for schedule in schedules:
        if (schedule.task_type or "monitor_run") != "monitor_run":
            continue
        occurrences, _, complete = _schedule_occurrences(
            schedule, start, end, occurrence_cap
        )
        if not complete:
            invalid_schedules += 1
            continue
        expected_slots.extend((schedule.id, slot) for slot in occurrences)
    expected_slot_keys = set(expected_slots)
    runs_by_slot: dict[tuple[int, datetime], list[RunRow]] = defaultdict(list)
    daily_runs: list[RunRow] = []
    missing_planned = 0
    for run in runs:
        created_date = as_utc(run.created_at).astimezone(BEIJING).date()
        planned = None
        if run.trigger_type == "schedule":
            # 计划归属只使用执行日志 subject 关联，不读取 result_json 大字段；
            # 历史无关联的计划 Run 按创建日兜底并显式计入 unknown。
            planned = planned_by_run_id.get(run.id)
        bucket_date = (
            as_utc(planned).astimezone(BEIJING).date()
            if planned is not None
            else created_date
        )
        if bucket_date != target_date:
            continue
        # 回看窗口只用于发现跨午夜创建的计划 Run；只有归属目标日自身的
        # 关联缺口才计入本窗口，不能把昨天或更早的缺口带到今天。
        if run.trigger_type == "schedule" and planned is None:
            missing_planned += 1
        daily_runs.append(run)
        if planned is not None and run.triggered_by is not None:
            runs_by_slot[(int(run.triggered_by), planned)].append(run)

    status_counts = {status: 0 for status in RUN_STATUSES}
    collection_counts = {status: 0 for status in COLLECTION_STATUSES}
    analysis_counts = {status: 0 for status in ANALYSIS_STATUSES}
    not_completed = {reason: 0 for reason in DAILY_NOT_COMPLETED_REASONS}
    unknown = {reason: 0 for reason in UNKNOWN_REASONS}
    evidence_complete = schedules_complete and runs_complete and logs_complete
    if not logs_complete:
        unknown["logs_truncated"] += 1
    if invalid_schedules:
        evidence_complete = False
        unknown["invalid_schedule_config"] += invalid_schedules
    if missing_planned:
        unknown["missing_planned_time"] += missing_planned

    created = len(daily_runs)
    scheduled_created = sum(
        1 for run in daily_runs if run.trigger_type == "schedule"
    )
    for run in daily_runs:
        status_counts[run.status] = status_counts.get(run.status, 0) + 1
        collection_counts[run.collection_status] = (
            collection_counts.get(run.collection_status, 0) + 1
        )
        analysis_counts[run.analysis_status] = (
            analysis_counts.get(run.analysis_status, 0) + 1
        )
        if run.status in {"failed", "cancelled", "partial_success"}:
            not_completed["terminal_non_completed"] += 1
        elif run.status == "completed":
            if run.analysis_status == "completed":
                pass
            elif run.analysis_status in {"pending", "running"}:
                analysis_deadline = as_utc(
                    run.completed_at or run.created_at
                ) + timedelta(
                    seconds=int(
                        getattr(
                            settings,
                            "OBSERVABILITY_RUN_ANALYSIS_TIMEOUT_SECONDS",
                            14400,
                        )
                    )
                )
                if as_utc(now) > analysis_deadline:
                    not_completed["timed_out"] += 1
                else:
                    not_completed["in_progress"] += 1
            else:
                not_completed["analysis_non_completed"] += 1
        else:
            collection_deadline = as_utc(run.created_at) + timedelta(
                seconds=int(
                    getattr(
                        settings,
                        "OBSERVABILITY_RUN_COLLECTION_TIMEOUT_SECONDS",
                        14400,
                    )
                )
            )
            if as_utc(now) > collection_deadline:
                not_completed["timed_out"] += 1
            else:
                not_completed["in_progress"] += 1

    grace = int(getattr(settings, "OBSERVABILITY_RUN_CREATION_GRACE_SECONDS", 300))
    for schedule_id, slot in expected_slots:
        if runs_by_slot.get((schedule_id, slot)):
            continue
        if slot > as_utc(now):
            not_completed["not_yet_due"] += 1
        elif (as_utc(now) - slot).total_seconds() <= grace:
            not_completed["in_progress"] += 1
        else:
            not_completed["missed"] += 1

    not_completed["unknown"] = sum(unknown.values())
    bad = (
        not_completed["missed"]
        + not_completed["timed_out"]
        + not_completed["terminal_non_completed"]
        + not_completed["analysis_non_completed"]
        + not_completed["unknown"]
    )
    if not evidence_complete:
        outcome = "unknown"
    elif bad > 0:
        outcome = "anomaly"
    elif expected_slots and all(slot > as_utc(now) for _, slot in expected_slots):
        outcome = "in_progress"
    elif not_completed["in_progress"] or not_completed["not_yet_due"]:
        outcome = "in_progress"
    elif created == 0 and not expected_slots:
        outcome = "empty"
    elif created > 0:
        outcome = "all_completed"
    else:
        outcome = "empty"

    return {
        "window": window_name,
        "window_start": _epoch(start),
        "window_end": _epoch(end),
        "expected": len(expected_slots),
        "created": created,
        "scheduled_created": scheduled_created,
        "collection_completed": collection_counts.get("completed", 0),
        "analysis_completed": analysis_counts.get("completed", 0),
        "completed": status_counts.get("completed", 0),
        "status_counts": status_counts,
        "collection_status_counts": collection_counts,
        "analysis_status_counts": analysis_counts,
        "not_completed": not_completed,
        "unknown": unknown,
        "evidence_complete": 1 if evidence_complete else 0,
        "outcome": outcome,
        "scheduled_run_ids": sorted(
            run.id for run in daily_runs if run.trigger_type == "schedule"
        ),
        "expected_slot_count": len(expected_slot_keys),
    }


def _weekly_report_window(
    now: datetime,
    settings: Any,
    window_name: str,
    schedules: list[ScheduleRow],
    weekly_logs: list[LogRow],
    reports_by_log: dict[int, list[ReportRow]],
    related_complete: bool = True,
    schedules_complete: bool = True,
    logs_complete: bool = True,
) -> dict[str, Any]:
    offset = 0 if window_name == "this_week" else -1
    _, start, end = _beijing_week(now, offset)
    window_logs = [
        log
        for log in weekly_logs
        if as_utc(start) <= as_utc(log.planned_fire_time) < as_utc(end)
    ]
    occurrence_cap = int(
        getattr(settings, "OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE", 5000)
    )
    expected_fires: list[datetime] = []
    expected_slots: list[tuple[int, datetime]] = []
    invalid = 0
    next_fire: datetime | None = None
    for schedule in schedules:
        if (schedule.task_type or "") != "competitive_subscription":
            continue
        occurrences, schedule_next, complete = _schedule_occurrences(
            schedule, start, min(end, as_utc(now) + timedelta(microseconds=1)), occurrence_cap
        )
        if not complete:
            invalid += 1
            continue
        expected_fires.extend(occurrences)
        expected_slots.extend((schedule.id, fire) for fire in occurrences)
        if schedule_next is not None and (
            next_fire is None or schedule_next < next_fire
        ):
            next_fire = schedule_next
    expected_fires.sort()
    planned_generation = expected_fires[0] if expected_fires else (
        next_fire if next_fire is not None and as_utc(next_fire) < as_utc(end) else None
    )
    if invalid or not schedules_complete:
        planned_generation = None

    status_counts = {status: 0 for status in REPORT_STATUSES}
    not_completed = {reason: 0 for reason in WEEKLY_NOT_COMPLETED_REASONS}
    skipped = {reason: 0 for reason in WEEKLY_SKIPPED_REASONS}
    unknown = {reason: 0 for reason in UNKNOWN_REASONS}
    evidence_complete = (
        not invalid and related_complete and schedules_complete and logs_complete
    )
    if invalid:
        unknown["invalid_schedule_config"] += invalid
    if not related_complete:
        unknown["children_truncated"] += 1
    if not schedules_complete:
        unknown["schedules_truncated"] += 1
    if not logs_complete:
        unknown["logs_truncated"] += 1

    # 未到本周计划触发时间：输出 not_yet_due，不判失败。
    if window_name == "this_week" and not expected_fires and next_fire is not None:
        content_start, content_end = compute_previous_period(
            "weekly", as_utc(next_fire)
        )
        return {
            "window": window_name,
            "generation_start": _epoch(start),
            "generation_end": _epoch(end),
            "planned_generation": _epoch(planned_generation),
            "content_start": _epoch(content_start),
            "content_end": _epoch(content_end),
            "schedule_expected": 0 if schedules_complete and not invalid else None,
            "schedule_created": len(window_logs) if logs_complete else None,
            "expected": 0,
            "created": 0,
            "completed": 0,
            "status_counts": status_counts,
            "not_completed": not_completed,
            "skipped": skipped,
            "unknown": unknown,
            "evidence_complete": 1 if evidence_complete else 0,
            "outcome": "not_yet_due" if evidence_complete else "unknown",
        }

    expected_count = 0
    created_count = 0
    completed_count = 0
    state_counts = {state: 0 for state in TASK_STATES}
    context = _EvaluationContext(
        runs_by_id={},
        reports_by_log=reports_by_log,
        optimization_by_log={},
        skeleton_by_log={},
        planned_by_run_id={},
    )
    for log in window_logs:
        evaluation = _evaluate_log(log, now, settings, context)
        state_counts[evaluation.state] = state_counts.get(evaluation.state, 0) + 1
        reports = reports_by_log.get(log.id, [])
        expected = log.business_expected_count
        if expected is None:
            if not reports and log.business_status in {"completed", "skipped"}:
                expected = 0
            else:
                evidence_complete = False
                unknown["expected_count_missing"] += 1
                expected = 0
        expected_count += int(expected or 0)
        created_count += len(reports)
        for report in reports:
            status_counts[report.status] = status_counts.get(report.status, 0) + 1
            if report.status == "completed":
                completed_count += 1
        for reason in WEEKLY_SKIPPED_REASONS:
            skipped[reason] += _detail_int(log.business_detail, reason)
        # 报告状态存在时，未完成原因按报告行计数；没有报告行时才按批次
        # 执行证据计数，避免同一批次失败被重复累计。
        if not reports:
            if evaluation.state == "failed":
                not_completed["batch_failed"] += 1
            elif evaluation.state == "timed_out":
                not_completed["timed_out"] += 1
            elif evaluation.state == "partial_success":
                not_completed["partial_success"] += 1
            elif evaluation.state == "cancelled":
                not_completed["cancelled"] += 1
            elif evaluation.state == "skipped":
                not_completed["skipped"] += 1
            elif evaluation.state == "in_progress":
                not_completed["pending"] += 1
        if evaluation.state == "unknown":
            not_completed["unknown"] += 1
            unknown[evaluation.unknown_reason or "unknown_status"] += 1
            evidence_complete = False

    grace = timedelta(seconds=int(
        getattr(settings, "OBSERVABILITY_SCHEDULE_DISPATCH_GRACE_SECONDS", 300)
    ))
    logged_slots = {(log.schedule_id, as_utc(log.planned_fire_time)) for log in window_logs}
    missing_executions = sum(
        1 for schedule_id, fire in expected_slots
        if (schedule_id, as_utc(fire)) not in logged_slots and as_utc(now) - fire > grace
    )
    if missing_executions:
        not_completed["schedule_missed"] += missing_executions
    missing_reports = max(0, expected_count - created_count)
    if missing_reports:
        not_completed["missing"] += missing_reports
    for report_status, reason in (
        ("pending", "pending"),
        ("generating", "generating"),
        ("failed", "failed"),
    ):
        if status_counts.get(report_status, 0):
            not_completed[reason] += status_counts[report_status]

    content_start: datetime | None = None
    content_end: datetime | None = None
    if window_logs:
        content_start, content_end = compute_previous_period(
            "weekly", as_utc(window_logs[-1].planned_fire_time)
        )
    elif expected_fires:
        content_start, content_end = compute_previous_period(
            "weekly", as_utc(expected_fires[-1])
        )
    elif next_fire is not None:
        content_start, content_end = compute_previous_period(
            "weekly", as_utc(next_fire)
        )

    bad = (
        not_completed["failed"]
        + not_completed["batch_failed"]
        + not_completed["timed_out"]
        + not_completed["partial_success"]
        + not_completed["cancelled"]
        + not_completed["missing"]
        + not_completed["schedule_missed"]
        + not_completed["unknown"]
    )
    if not evidence_complete:
        outcome = "unknown"
    elif bad > 0:
        outcome = "anomaly"
    elif not_completed["pending"] or not_completed["generating"]:
        outcome = "in_progress"
    elif expected_fires and not window_logs:
        outcome = "in_progress"
    elif expected_count == 0 and created_count == 0 and not window_logs:
        outcome = "empty"
    elif expected_count > 0 and completed_count >= expected_count:
        outcome = "all_completed"
    elif window_logs and all(
        state == "completed" for state in state_counts if state_counts[state]
    ):
        # 批次明确无需生成报告（全部 no_data/disabled 或已复用完成）。
        outcome = "all_completed"
    elif window_logs and all(
        state == "skipped" for state in state_counts if state_counts[state]
    ):
        outcome = "skipped"
    else:
        outcome = "in_progress"

    return {
        "window": window_name,
        "generation_start": _epoch(start),
        "generation_end": _epoch(end),
        "planned_generation": _epoch(planned_generation),
        "content_start": _epoch(content_start),
        "content_end": _epoch(content_end),
        "schedule_expected": len(expected_fires) if schedules_complete and not invalid else None,
        "schedule_created": len(window_logs) if logs_complete else None,
        "expected": expected_count,
        "created": created_count,
        "completed": completed_count,
        "status_counts": status_counts,
        "not_completed": not_completed,
        "skipped": skipped,
        "unknown": unknown,
        "evidence_complete": 1 if evidence_complete else 0,
        "outcome": outcome,
    }


def _schedule_task_summary(
    now: datetime,
    settings: Any,
    schedules: list[ScheduleRow],
    logs_by_slot: dict[tuple[int, datetime], LogRow],
    latest_logs: dict[int, LogRow],
    context: _EvaluationContext,
    logs_complete: bool,
    schedules_complete: bool,
    related_complete: bool = True,
) -> dict[str, Any]:
    lookback_hours = int(
        getattr(settings, "OBSERVABILITY_SCHEDULE_EXECUTION_LOOKBACK_HOURS", 48)
    )
    window_start = as_utc(now) - timedelta(hours=lookback_hours)
    latest_days = int(
        getattr(settings, "OBSERVABILITY_SCHEDULE_LATEST_LOOKBACK_DAYS", 35)
    )
    occurrence_cap = int(
        getattr(settings, "OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE", 5000)
    )
    grace = int(
        getattr(settings, "OBSERVABILITY_SCHEDULE_DISPATCH_GRACE_SECONDS", 300)
    )
    tasks: list[dict[str, Any]] = []
    total_unfinished_tasks = 0
    total_unfinished_executions = 0
    total_in_progress = 0
    total_not_yet_due = 0
    total_skipped = 0
    total_unknown_tasks = 0
    total_unknown_evidence = 0
    evidence_complete = logs_complete and schedules_complete and related_complete

    logs_in_window: dict[int, list[LogRow]] = defaultdict(list)
    for log in logs_by_slot.values():
        if as_utc(window_start) <= as_utc(log.planned_fire_time) <= as_utc(now):
            logs_in_window[log.schedule_id].append(log)

    for schedule in schedules:
        task_type = schedule.task_type or ""
        occurrences, next_fire, config_complete = _schedule_occurrences(
            schedule, window_start, as_utc(now), occurrence_cap
        )
        latest_expected, latest_next, latest_complete = _latest_expected(
            schedule, now, latest_days, occurrence_cap
        )
        if not config_complete or not latest_complete:
            evidence_complete = False
        task_logs = logs_in_window.get(schedule.id, [])
        state_counts = {state: 0 for state in TASK_STATES}
        unfinished_counts = {reason: 0 for reason in UNFINISHED_REASONS}
        skipped_counts: dict[str, int] = defaultdict(int)
        unknown_counts: dict[str, int] = defaultdict(int)

        if not config_complete:
            state_counts["unknown"] += 1
            unknown_counts["invalid_schedule_config"] += 1
        else:
            # Cron 与 interval 都按计划槽位逐一匹配执行日志；interval 在
            # _schedule_occurrences 中同样受槽位上限约束。
            expected_keys = {(schedule.id, slot) for slot in occurrences}
            for slot in occurrences:
                log = logs_by_slot.get((schedule.id, slot))
                if log is None:
                    if as_utc(now) - slot <= timedelta(seconds=grace):
                        state_counts["in_progress"] += 1
                    else:
                        state_counts["missed"] += 1
                    continue
                _count_state(
                    state_counts,
                    unknown_counts,
                    skipped_counts,
                    _evaluate_log(log, now, settings, context),
                )
            # 执行期间配置变化时，旧计划时刻的日志仍计入实际执行，不因当前
            # 计划槽位集合不同而被静默丢弃。
            for log in task_logs:
                key = (schedule.id, as_utc(log.planned_fire_time))
                if key in expected_keys:
                    continue
                _count_state(
                    state_counts,
                    unknown_counts,
                    skipped_counts,
                    _evaluate_log(log, now, settings, context),
                )

        latest_state = "unknown"
        latest_evaluation: Evaluation | None = None
        if not config_complete or not latest_complete:
            latest_state = "unknown"
            latest_evaluation = Evaluation(
                "unknown", "schedule_config", "invalid_schedule_config"
            )
        elif latest_expected is None:
            if latest_next is not None and as_utc(latest_next) > as_utc(now):
                latest_state = "not_yet_due"
                latest_evaluation = Evaluation("not_yet_due", "not_yet_due")
            else:
                latest_state = "unknown"
                latest_evaluation = Evaluation(
                    "unknown", "no_expected", "no_expected_in_horizon"
                )
        else:
            latest_log = latest_logs.get(schedule.id)
            if latest_log is not None and as_utc(
                latest_log.planned_fire_time
            ) >= as_utc(latest_expected):
                latest_evaluation = _evaluate_log(
                    latest_log, now, settings, context
                )
            elif as_utc(now) - as_utc(latest_expected) <= timedelta(seconds=grace):
                latest_evaluation = Evaluation("in_progress", "dispatch_grace")
            else:
                latest_evaluation = Evaluation("missed", "no_execution_log")
            latest_state = latest_evaluation.state
            # 窗口内日志已在上面计数；仅最新日志来自窗口外时补充 unknown，
            # 避免同一执行重复累计。
            if (
                latest_evaluation.unknown_reason
                and latest_log is not None
                and latest_log.id not in {item.id for item in task_logs}
            ):
                unknown_counts[latest_evaluation.unknown_reason] += 1

        bad_executions = sum(
            state_counts[state]
            for state in TASK_BAD_STATES
            if state in state_counts
        )
        latest_bad = latest_state in TASK_BAD_STATES
        unfinished_task = 1 if bad_executions > 0 or latest_bad else 0
        total_unfinished_tasks += unfinished_task
        total_unfinished_executions += bad_executions
        total_in_progress += state_counts["in_progress"]
        total_not_yet_due += state_counts["not_yet_due"] + (
            1 if latest_state == "not_yet_due" else 0
        )
        total_skipped += sum(skipped_counts.values())
        # 任务数与证据条次分开：同一任务多次未知执行/多个未知原因只算
        # 一个未知任务；unknown_counts 保留按原因的未知证据条次。
        unknown_evidence = sum(unknown_counts.values())
        total_unknown_evidence += unknown_evidence
        if unknown_evidence or latest_state == "unknown":
            total_unknown_tasks += 1
        reason_counts = {
            state: state_counts[state]
            for state in UNFINISHED_REASONS
            if state_counts[state] > 0
        }
        tasks.append(
            {
                "task_type": task_type,
                "schedule_id": schedule.id,
                "schedule_name": schedule.name or "",
                "task_class": schedule.task_class or "",
                "expected": len(occurrences),
                "latest_expected": _epoch(latest_expected),
                "next_expected": _epoch(latest_next or next_fire),
                "state": latest_state,
                "unfinished": unfinished_task,
                "unfinished_executions": reason_counts,
                "skipped_executions": dict(skipped_counts),
                "unknown": dict(unknown_counts),
                "state_counts": state_counts,
            }
        )

    if total_unknown_tasks:
        # 任一任务无法证明结果时，整体证据不完整；面板必须显式展示 unknown，
        # 不能把只读查询成功误当成业务结果全部已知。查询截断等全局不完整
        # 标记单独保留，不把全部任务直接计为未知。
        evidence_complete = False

    return {
        "tasks": tasks,
        "summary": {
            "unfinished_tasks": total_unfinished_tasks,
            "unfinished_executions": total_unfinished_executions,
            "in_progress_executions": total_in_progress,
            "not_yet_due_tasks": total_not_yet_due,
            "skipped_executions": total_skipped,
            "unknown_tasks": total_unknown_tasks,
            "unknown_evidence_records": total_unknown_evidence,
            "evidence_complete": 1 if evidence_complete else 0,
        },
    }


def collect_core_results_snapshot(
    db: Session,
    *,
    now: datetime,
    settings: Any,
) -> dict[str, Any]:
    """执行一次核心结果聚合，返回 daily_runs/weekly_reports/schedule_tasks。"""
    moment = as_utc(now)
    schedules, schedules_complete = _load_schedules(db, settings)
    daily_schedules, daily_schedules_complete = _load_schedules(
        db, settings, daily_runs_only=True
    )
    latest_days = int(
        getattr(settings, "OBSERVABILITY_SCHEDULE_LATEST_LOOKBACK_DAYS", 35)
    )
    schedule_log_start = moment - timedelta(days=latest_days)
    window_log_start = moment - timedelta(
        hours=int(
            getattr(settings, "OBSERVABILITY_SCHEDULE_EXECUTION_LOOKBACK_HOURS", 48)
        )
    )
    logs, logs_complete = _load_logs(db, window_log_start, moment, settings)
    daily_logs, daily_logs_complete = _load_logs(
        db, window_log_start, moment, settings, daily_runs_only=True
    )
    latest_logs, latest_complete = _load_latest_logs(
        db, schedule_log_start, moment, settings
    )
    if not latest_complete:
        logs_complete = False
    logs_by_slot: dict[tuple[int, datetime], LogRow] = {}
    for log in logs:
        logs_by_slot[(log.schedule_id, as_utc(log.planned_fire_time))] = log

    # 周报窗口最多覆盖上周与本周；只查询 competitive_subscription，避免
    # 60 秒级 interval 任务在 14 天窗口内放大查询。
    _, last_week_start, _ = _beijing_week(moment, -1)
    _, _, this_week_end = _beijing_week(moment, 0)
    weekly_logs, weekly_logs_complete = _load_logs(
        db,
        last_week_start,
        min(this_week_end, moment),
        settings,
        task_type="competitive_subscription",
    )
    if not weekly_logs_complete:
        logs_complete = False

    # 最新状态可能来自 48h 执行窗口之外的周/日任务；关联对象加载必须覆盖
    # 窗口日志 + 每任务最新日志 + 周报窗口日志，且按 log id 去重。
    relevant_logs: dict[int, LogRow] = {log.id: log for log in logs}
    relevant_logs.update({log.id: log for log in latest_logs.values()})
    relevant_logs.update({log.id: log for log in weekly_logs})

    monitor_run_ids = {
        int(log.subject_id)
        for log in relevant_logs.values()
        if log.subject_type == "monitor_run"
        and log.subject_id is not None
        and str(log.subject_id).isdigit()
    }
    runs_by_id, runs_by_id_complete = _load_runs_by_ids(
        db, monitor_run_ids, settings
    )
    planned_by_run_id = {
        run_id: as_utc(log.planned_fire_time)
        for log in daily_logs
        if log.subject_type == "monitor_run"
        and log.subject_id is not None
        and str(log.subject_id).isdigit()
        for run_id in [int(log.subject_id)]
    }

    report_log_ids = {
        log.id
        for log in relevant_logs.values()
        if (log.task_type or "") == "competitive_subscription"
    }
    optimization_log_ids = {
        log.id
        for log in relevant_logs.values()
        if (log.task_type or "") == "optimization_analysis"
    }
    skeleton_log_ids = {
        log.id
        for log in relevant_logs.values()
        if (log.task_type or "") == "skeleton_analysis"
    }
    reports_by_log, reports_complete = _load_reports(
        db, report_log_ids, settings
    )
    optimization_by_log, optimization_complete = _load_optimization_children(
        db, optimization_log_ids, settings
    )
    skeleton_by_log, skeleton_complete = _load_skeleton_children(
        db, skeleton_log_ids, settings
    )
    related_complete = all(
        (
            runs_by_id_complete,
            reports_complete,
            optimization_complete,
            skeleton_complete,
        )
    )
    context = _EvaluationContext(
        runs_by_id=runs_by_id,
        reports_by_log=reports_by_log,
        optimization_by_log=optimization_by_log,
        skeleton_by_log=skeleton_by_log,
        planned_by_run_id=planned_by_run_id,
    )

    daily_runs = {
        window: _daily_run_window(
            db,
            moment,
            settings,
            window,
            daily_schedules,
            daily_schedules_complete,
            daily_logs_complete,
            planned_by_run_id,
        )
        for window in DAILY_WINDOWS
    }

    weekly_reports = {
        window: _weekly_report_window(
            moment,
            settings,
            window,
            schedules,
            weekly_logs,
            reports_by_log,
            related_complete,
            schedules_complete,
            weekly_logs_complete,
        )
        for window in WEEKLY_WINDOWS
    }

    schedule_tasks = _schedule_task_summary(
        moment,
        settings,
        schedules,
        logs_by_slot,
        latest_logs,
        context,
        logs_complete,
        schedules_complete,
        related_complete,
    )
    return {
        "daily_runs": daily_runs,
        "weekly_reports": weekly_reports,
        "weekly_report_inventory": {
            window: _weekly_report_inventory(
                db, start=start, end=end, settings=settings
            )
            for window, offset in (("last_week", -1), ("week_before_last", -2))
            for _, start, end in [_beijing_week(moment, offset)]
        },
        "schedule_tasks": schedule_tasks,
    }
