"""当日零点失败 Run 扫描 Service（每日调度补采）。

只负责「找候选 Run 并逐 Run 委托补录编排」：粗筛按调度时区当日的
``created_at`` 窗口取页，再用 ``result_json.planned_fire_time`` 精筛零点槽位；
最终资格仍由 ``claim_collection_backfill`` 在行锁内裁定，本模块不复制门禁。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import validate_timezone_name
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.services import collection_backfill

SCHEDULE_CODE = "monitoring.failed_collection_backfill"
SCAN_BATCH_SIZE = 100
logger = logging.getLogger(__name__)


@dataclass
class ScheduledBackfillScanSummary:
    target_date: date
    scanned_run_count: int = 0
    eligible_run_count: int = 0
    queued_run_count: int = 0
    deduplicated_run_count: int = 0
    noop_completed_count: int = 0
    no_eligible_attempts_count: int = 0
    skipped_run_count: int = 0
    dispatch_failed_count: int = 0


@dataclass(frozen=True)
class ScheduledBackfillCandidatePage:
    run_ids: list[int]
    scanned_count: int
    last_id: int | None


def _scan_window(planned_fire_time: datetime, schedule_timezone: str) -> date:
    """解析目标日：只做朴素时间守卫与调度时区本地日期换算。

    粗筛窗口边界（调度时区当日零点起止）由
    ``load_scheduled_backfill_candidate_page`` 按 ``target_date`` 单点计算，
    不在两处重复推导同一窗口。
    """
    if planned_fire_time.tzinfo is None:
        raise ValueError("planned_fire_time must be timezone-aware")
    zone = ZoneInfo(validate_timezone_name(schedule_timezone))
    return planned_fire_time.astimezone(zone).date()


def _planned_slot_status(
    result_json: dict | None, *, target_date: date, zone: ZoneInfo
) -> Literal["missing", "invalid", "naive", "not_midnight", "matched"]:
    raw = (result_json or {}).get("planned_fire_time")
    if not isinstance(raw, str):
        return "missing"
    try:
        planned = datetime.fromisoformat(raw)
    except ValueError:
        return "invalid"
    if planned.tzinfo is None:
        return "naive"
    local = planned.astimezone(zone)
    if local.date() == target_date and local.hour == 0 and local.minute == 0:
        return "matched"
    return "not_midnight"


def load_scheduled_backfill_candidate_page(
    db: Session,
    *,
    target_date: date,
    schedule_timezone: str,
    after_id: int,
    limit: int,
) -> ScheduledBackfillCandidatePage:
    if limit <= 0:
        raise ValueError("limit must be positive")
    zone = ZoneInfo(validate_timezone_name(schedule_timezone))
    local_start = datetime.combine(target_date, time.min, tzinfo=zone)
    local_end = datetime.combine(
        target_date + timedelta(days=1), time.min, tzinfo=zone
    )
    rows = db.execute(
        select(MonitorRun.id, MonitorRun.result_json)
        .where(
            MonitorRun.id > after_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.trigger_type == "schedule",
            MonitorRun.collection_source == "molizhishu",
            MonitorRun.status.in_({"partial_success", "failed"}),
            MonitorRun.collection_status.in_({"partial_success", "failed"}),
            MonitorRun.analysis_status.notin_({"pending", "running"}),
            MonitorRun.created_at >= local_start.astimezone(timezone.utc),
            MonitorRun.created_at < local_end.astimezone(timezone.utc),
        )
        .order_by(MonitorRun.id.asc())
        .limit(limit)
    ).all()
    run_ids = []
    for run_id, result_json in rows:
        slot_status = _planned_slot_status(
            result_json, target_date=target_date, zone=zone
        )
        if slot_status == "matched":
            run_ids.append(run_id)
        else:
            logger.warning(
                "scheduled_collection_backfill_skip run_id=%s reason=%s",
                run_id,
                slot_status,
            )
    return ScheduledBackfillCandidatePage(
        run_ids=run_ids,
        scanned_count=len(rows),
        last_id=rows[-1][0] if rows else None,
    )


def _count_trigger(
    summary: ScheduledBackfillScanSummary,
    result: collection_backfill.CollectionBackfillTrigger,
) -> None:
    if result.deduplicated:
        summary.deduplicated_run_count += 1
    elif result.queued:
        summary.queued_run_count += 1
    elif result.status == "noop_completed":
        summary.noop_completed_count += 1
    elif result.status == "no_eligible_attempts":
        summary.no_eligible_attempts_count += 1
    else:
        # 未知状态不静默丢弃：只记录稳定状态枚举，不带 Run 内容或 Prompt/token 数据
        logger.warning(
            "scheduled_collection_backfill_unknown_trigger_status status=%s",
            result.status,
        )


def execute_scheduled_collection_backfill_scan(
    session_factory,
    *,
    planned_fire_time: datetime,
    schedule_timezone: str,
    dispatch: Callable[[int, str], object],
    batch_size: int = SCAN_BATCH_SIZE,
) -> ScheduledBackfillScanSummary:
    target_date = _scan_window(planned_fire_time, schedule_timezone)
    summary = ScheduledBackfillScanSummary(target_date=target_date)
    after_id = 0
    while True:
        with session_factory() as db:
            page = load_scheduled_backfill_candidate_page(
                db,
                target_date=target_date,
                schedule_timezone=schedule_timezone,
                after_id=after_id,
                limit=batch_size,
            )
        if page.last_id is None:
            break
        summary.scanned_run_count += page.scanned_count
        summary.eligible_run_count += len(page.run_ids)
        for run_id in page.run_ids:
            try:
                with session_factory() as db:
                    result = collection_backfill.trigger_collection_backfill(
                        db,
                        run_id,
                        dispatch=dispatch,
                        trigger_source="scheduled",
                        trigger_slot=planned_fire_time,
                        schedule_code=SCHEDULE_CODE,
                    )
                _count_trigger(summary, result)
            except collection_backfill.CollectionBackfillDispatchError:
                summary.dispatch_failed_count += 1
            except BusinessException:
                summary.skipped_run_count += 1
        after_id = page.last_id
    logger.info(
        "scheduled_collection_backfill_scan_completed",
        extra={"summary": asdict(summary)},
    )
    return summary
