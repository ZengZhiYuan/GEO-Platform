r"""作品引用投影历史回填与三层对账（默认 dry-run）。

用法（backend/ 目录，必须使用 backend/.venv）::

    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py
    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py --apply
    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py \
        --project-id 7 --start-at 2026-07-01T00:00:00+08:00 \
        --end-at 2026-08-01T00:00:00+08:00 --batch-size 20

默认只做 dry-run 并输出三层对账计数；只有显式 ``--apply`` 才写数据库。
输出只包含 ID、数量和稳定错误码，不打印 URL、回答、引用摘要、品牌文本、密钥
或 DATABASE_URL。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.core.timezone import store_to_utc  # noqa: E402
from app.geo_monitoring.models import (  # noqa: E402
    MonitorProject,
    MonitorRun,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
)
from app.geo_monitoring.observation_models import (  # noqa: E402
    CURRENT_FACT_SCHEMA_VERSION,
)
from app.geo_monitoring.services.work_citation_projection import (  # noqa: E402
    mark_run_projection_completed,
    projection_state_is_current,
    replace_run_projection,
)


def _aware(value) -> datetime:
    if value is None:
        return value
    if value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo("UTC"))
    return value


def _parse_boundary(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"时间参数必须带时区: {value}")
    return parsed


def _default_start_at_store() -> datetime:
    from app.core.timezone import to_store

    settings = get_settings()
    now = datetime.now(ZoneInfo("UTC"))
    return to_store(
        now - timedelta(days=settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS)
    )


def _eligible_conditions(
    *,
    project_id: int | None,
    run_id: int | None,
    start_at_store,
    end_at_store,
) -> list:
    conditions = [
        MonitorRun.is_deleted.is_(False),
        MonitorRun.completed_at.is_not(None),
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
    ]
    if project_id is not None:
        conditions.append(MonitorRun.project_id == project_id)
    if run_id is not None:
        conditions.append(MonitorRun.id == run_id)
    if start_at_store is not None:
        conditions.append(MonitorRun.completed_at >= start_at_store)
    if end_at_store is not None:
        conditions.append(MonitorRun.completed_at < end_at_store)
    return conditions


def _event_time_conditions(project_id, run_id, start_utc, end_utc) -> list:
    """事件表范围条件：business_at 为 aware UTC。"""
    conditions = []
    if project_id is not None:
        conditions.append(WorkCitationEvent.project_id == project_id)
    if run_id is not None:
        conditions.append(WorkCitationEvent.run_id == run_id)
    if start_utc is not None:
        conditions.append(WorkCitationEvent.business_at >= start_utc)
    if end_utc is not None:
        conditions.append(WorkCitationEvent.business_at < end_utc)
    return conditions


def _count_events(db, *, project_id, run_id, start_utc, end_utc) -> int:
    conditions = _event_time_conditions(project_id, run_id, start_utc, end_utc)
    return int(
        db.scalar(
            select(func.count()).select_from(WorkCitationEvent).where(*conditions)
        )
        or 0
    )


def _daily_matches_event(daily, ev) -> bool:
    """日表行是否与事件桶聚合完全一致（含时间字段与投影版本）。"""
    return (
        int(daily.citation_count) == int(ev.citation_count or 0)
        and int(daily.matched_citation_count) == int(ev.matched_citation_count or 0)
        and int(daily.daily_citing_prompt_count) == int(ev.prompt_count or 0)
        and int(daily.projection_version) == int(ev.projection_version)
        and _aware(daily.first_cited_at) == _aware(ev.first_cited_at)
        and _aware(daily.last_cited_at) == _aware(ev.last_cited_at)
    )


def _reconcile_daily(
    db, *, project_id, run_id, start_utc, end_utc
) -> tuple[int, int]:
    """三层对账第三层：事件表聚合 vs 日表，双向逐桶核对。

    事件侧按 business_at 窗口聚合；日表侧只核对「完整落在窗口内」的自然日，
    避免任意小时边界把首尾不完整日错误计入。完整日边界按各桶所属项目的时区分别
    计算，避免多项目不同时区误报/漏报。除数量指标外，还校验 first_cited_at、
    last_cited_at 与投影版本；反向校验可发现无事件的残留/孤儿日桶。
    返回 (已核对日桶数, 不一致桶数)。
    """
    event_conditions = _event_time_conditions(project_id, run_id, start_utc, end_utc)
    event_rows = db.execute(
        select(
            WorkCitationEvent.project_id,
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.sum(WorkCitationEvent.matched_citation_count).label(
                "matched_citation_count"
            ),
            func.count(func.distinct(WorkCitationEvent.prompt_id)).label("prompt_count"),
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.max(WorkCitationEvent.business_at).label("last_cited_at"),
            func.max(WorkCitationEvent.projection_version).label("projection_version"),
        )
        .where(*event_conditions)
        .group_by(
            WorkCitationEvent.project_id,
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
        )
    ).all()

    # 日表在范围内的行（限定项目与可选 run 触及作品）
    daily_conditions = []
    scope_project_ids = {int(r.project_id) for r in event_rows}
    if project_id is not None:
        daily_conditions.append(WorkCitationDaily.project_id == project_id)
    elif scope_project_ids:
        daily_conditions.append(WorkCitationDaily.project_id.in_(scope_project_ids))
    if run_id is not None:
        touched_works = select(WorkCitationEvent.work_id).where(
            WorkCitationEvent.run_id == run_id
        )
        daily_conditions.append(WorkCitationDaily.work_id.in_(touched_works))
    daily_rows = db.execute(
        select(WorkCitationDaily).where(*daily_conditions)
    ).scalars().all()

    # 涉及项目的时区映射
    all_project_ids = scope_project_ids | {int(d.project_id) for d in daily_rows}
    tz_map = {
        int(pid): str(tz)
        for pid, tz in db.execute(
            select(MonitorProject.id, MonitorProject.timezone).where(
                MonitorProject.id.in_(all_project_ids)
            )
        ).all()
    }

    event_buckets = {
        (int(r.project_id), r.work_id, r.stat_date, r.platform_code): r
        for r in event_rows
    }
    daily_buckets = {
        (int(d.project_id), d.work_id, d.stat_date, d.platform_code): d
        for d in daily_rows
    }

    mismatch = 0
    # 事件桶 → 日表：每个事件桶必须存在且字段一致（仅核对完整日，按项目时区）
    for key, ev in event_buckets.items():
        tz_name = tz_map.get(key[0]) or "Asia/Shanghai"
        if not _day_fully_in_window(key[2], tz_name, start_utc, end_utc):
            continue
        d = daily_buckets.get(key)
        if d is None:
            mismatch += 1
        elif not _daily_matches_event(d, ev):
            mismatch += 1
    # 日表 → 事件：完整日的日表桶若无事件即为孤儿/残留
    for key in daily_buckets:
        tz_name = tz_map.get(key[0]) or "Asia/Shanghai"
        if not _day_fully_in_window(key[2], tz_name, start_utc, end_utc):
            continue
        if key not in event_buckets:
            mismatch += 1

    return len(daily_buckets), mismatch


def _day_fully_in_window(stat_date, tz_name: str, start_utc, end_utc) -> bool:
    """判断某自然日（按项目时区）是否完整落在 [start_utc, end_utc) 内。"""
    tz = ZoneInfo(tz_name)
    day_start = datetime.combine(stat_date, time.min, tzinfo=tz)
    day_end = datetime.combine(stat_date + timedelta(days=1), time.min, tzinfo=tz)
    if start_utc is not None and day_start < start_utc:
        return False
    if end_utc is not None and day_end > end_utc:
        return False
    return True


def _raw_expected_event_count(
    db, *, project_id, run_id, start_at_store, end_at_store
) -> int:
    """三层对账第一层：原始实时匹配事件数（work_id + observation_id 唯一）。"""
    from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
    from app.geo_monitoring.observation_models import Observation, ObservationCitation
    from app.geo_monitoring.services.work_citation_matching import (
        build_citation_alias_match_condition,
    )

    conditions = [
        TrackedWorkUrlAlias.project_id == TrackedWork.project_id,
        TrackedWorkUrlAlias.is_deleted.is_(False),
        TrackedWork.is_deleted.is_(False),
        TrackedWork.tenant_id.is_not_distinct_from(TrackedWorkUrlAlias.tenant_id),
        Observation.project_id == TrackedWork.project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        ObservationCitation.is_citation.is_(True),
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ]
    if project_id is not None:
        conditions.append(TrackedWork.project_id == project_id)
    if run_id is not None:
        conditions.append(MonitorRun.id == run_id)
    if start_at_store is not None:
        conditions.append(MonitorRun.completed_at >= start_at_store)
    if end_at_store is not None:
        conditions.append(MonitorRun.completed_at < end_at_store)
    # 事件粒度为 (work_id, observation_id)；同一回答命中同一作品的多条 Citation 只算一次
    distinct_stmt = (
        select(TrackedWorkUrlAlias.work_id, Observation.id)
        .select_from(TrackedWorkUrlAlias)
        .join(TrackedWork, TrackedWork.id == TrackedWorkUrlAlias.work_id)
        .join(
            ObservationCitation,
            build_citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*conditions)
        .distinct()
        .subquery()
    )
    return int(db.scalar(select(func.count()).select_from(distinct_stmt)) or 0)


def run(
    *,
    apply: bool,
    project_id: int | None,
    run_id: int | None,
    start_at_store,
    end_at_store,
    batch_size: int,
) -> dict:
    # 默认范围：最近 WORK_CITATION_PROJECTION_BACKFILL_DAYS 天；显式 --start-at 可覆盖
    if start_at_store is None and run_id is None:
        start_at_store = _default_start_at_store()

    with SessionLocal() as db:
        eligible_runs = int(
            db.scalar(
                select(func.count())
                .select_from(
                    select(MonitorRun.id)
                    .where(*_eligible_conditions(
                        project_id=project_id,
                        run_id=run_id,
                        start_at_store=start_at_store,
                        end_at_store=end_at_store,
                    ))
                    .subquery()
                )
            )
            or 0
        )

    projected_runs = 0
    # keyset 分页游标：(completed_at, id)；两者同向严格递增，避免乱序 Run 被永久跳过
    last_completed_at = None
    last_id = 0
    while True:
        with SessionLocal() as db:
            conditions = _eligible_conditions(
                project_id=project_id,
                run_id=run_id,
                start_at_store=start_at_store,
                end_at_store=end_at_store,
            )
            if last_completed_at is not None:
                conditions.append(
                    (MonitorRun.completed_at > last_completed_at)
                    | (
                        (MonitorRun.completed_at == last_completed_at)
                        & (MonitorRun.id > last_id)
                    )
                )
            batch = list(
                db.execute(
                    select(MonitorRun)
                    .where(*conditions)
                    .order_by(MonitorRun.completed_at, MonitorRun.id)
                    .limit(batch_size)
                ).scalars()
            )
            if not batch:
                break
            for run in batch:
                last_completed_at = run.completed_at
                last_id = run.id
                try:
                    event_count = replace_run_projection(db, run.id)
                except Exception as exc:  # noqa: BLE001
                    error_code = getattr(exc, "code", None) or exc.__class__.__name__
                    db.rollback()
                    return _error_result(
                        eligible_runs,
                        projected_runs,
                        run.id,
                        f"projection_failed:{error_code}",
                    )
                if apply:
                    timezone_snapshot = (
                        db.scalar(
                            select(MonitorProject.timezone).where(
                                MonitorProject.id == run.project_id
                            )
                        )
                        or "Asia/Shanghai"
                    )
                    mark_run_projection_completed(
                        db, run, event_count=event_count, timezone_snapshot=timezone_snapshot
                    )
                projected_runs += 1
            if apply:
                db.commit()
            else:
                db.rollback()

    with SessionLocal() as db:
        start_utc = store_to_utc(start_at_store) if start_at_store is not None else None
        end_utc = store_to_utc(end_at_store) if end_at_store is not None else None
        raw_events = _raw_expected_event_count(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
        stored_events = _count_events(
            db,
            project_id=project_id,
            run_id=run_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        event_mismatches = abs(raw_events - stored_events)
        daily_rows, daily_mismatches = _reconcile_daily(
            db,
            project_id=project_id,
            run_id=run_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        # remaining_runs：范围内尚未处于「当前版本 completed」的 Run 数（含无状态、
        # stale、failed、版本/事实版本/完整性水位/时区失配的 completed）
        remaining_conditions = _eligible_conditions(
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
        remaining_rows = db.execute(
            select(MonitorRun, WorkCitationProjectionState)
            .outerjoin(
                WorkCitationProjectionState,
                WorkCitationProjectionState.run_id == MonitorRun.id,
            )
            .where(*remaining_conditions)
            .order_by(MonitorRun.completed_at, MonitorRun.id)
        ).all()
        timezone_by_project = {
            int(project_id): timezone
            for project_id, timezone in db.execute(
                select(MonitorProject.id, MonitorProject.timezone)
            ).all()
        }
        remaining_runs = 0
        for run, state in remaining_rows:
            if state is None:
                remaining_runs += 1
            elif state.status != "completed":
                remaining_runs += 1
            elif not projection_state_is_current(
                state,
                fact_schema_version=run.fact_schema_version,
                fact_integrity_checked_at=run.fact_integrity_checked_at,
                project_timezone=timezone_by_project.get(run.project_id),
            ):
                remaining_runs += 1

    return {
        "apply": apply,
        "eligible_runs": eligible_runs,
        "projected_runs": projected_runs,
        "raw_events": raw_events,
        "stored_events": stored_events,
        "daily_rows": daily_rows,
        "event_mismatches": event_mismatches,
        "daily_mismatches": daily_mismatches,
        "remaining_runs": remaining_runs,
    }


def _error_result(
    eligible_runs: int, projected_runs: int, run_id: int, error_code: str
) -> dict:
    return {
        "error_code": error_code,
        "run_id": run_id,
        "eligible_runs": eligible_runs,
        "projected_runs": projected_runs,
        "raw_events": None,
        "stored_events": None,
        "daily_rows": None,
        "event_mismatches": None,
        "daily_mismatches": None,
        "remaining_runs": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="作品引用投影历史回填与三层对账")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际分批提交；省略时只做 dry-run 对账",
    )
    parser.add_argument("--project-id", type=int, default=None)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--start-at", type=str, default=None)
    parser.add_argument("--end-at", type=str, default=None)
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 1000:
        parser.error("--batch-size 必须在 1..1000")
    if (args.start_at is None) != (args.end_at is None):
        parser.error("--start-at 与 --end-at 必须同时提供")
    if args.run_id is not None and (
        args.project_id is not None or args.start_at is not None
    ):
        parser.error("--run-id 不能与 --project-id / 时间范围组合")
    try:
        start_aware = _parse_boundary(args.start_at)
        end_aware = _parse_boundary(args.end_at)
    except ValueError as exc:
        parser.error(str(exc))
    from app.core.timezone import to_store

    start_at_store = to_store(start_aware) if start_aware is not None else None
    end_at_store = to_store(end_aware) if end_aware is not None else None
    result = run(
        apply=args.apply,
        project_id=args.project_id,
        run_id=args.run_id,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
        batch_size=args.batch_size,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
