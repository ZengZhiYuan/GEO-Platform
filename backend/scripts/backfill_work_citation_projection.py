r"""作品引用投影历史回填、三层对账与存量作品状态引导（默认 dry-run）。

用法（backend/ 目录，必须使用 backend/.venv）::

    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py
    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py --apply
    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py \
        --project-id 7 --start-at 2026-07-01T00:00:00+08:00 \
        --end-at 2026-08-01T00:00:00+08:00 --batch-size 20
    .venv\Scripts\python.exe scripts\backfill_work_citation_projection.py \
        --bootstrap-work-states --apply --resume-cursor 12345 --max-candidates 2000

``--bootstrap-work-states`` 按项目执行只读审计（设计 §15.2）后，复用维护服务
的缺失 WorkState 扫描补建 P3 状态：审计通过项目建 ``completed_generation=1 /
requested_generation=2 / stale``（旧投影保留、渐进重建），未通过项目建
``completed_generation=0 / pending``（无快照时 API 返回 null）；冻结窗口取
``WORK_CITATION_WORK_BACKFILL_DAYS``（30 天），默认回看范围取
``WORK_CITATION_PROJECTION_BACKFILL_DAYS``（180 天），无 366 天回退。
``--resume-cursor`` 按 ``work_id`` 续扫中断的引导。

默认只做 dry-run 并输出三层对账计数与引导计划；只有显式 ``--apply`` 才写数据库。
输出只包含项目/作品/Run ID、数量和稳定错误码，不打印 URL、回答、引用摘要、
品牌文本、密钥、SQL 或 DATABASE_URL。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.exc import IntegrityError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.core.timezone import now_utc, store_to_utc, to_store  # noqa: E402
from app.geo_monitoring.models import (  # noqa: E402
    MonitorProject,
    MonitorRun,
    TrackedWork,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
    WorkCitationProjectProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (  # noqa: E402
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services import (  # noqa: E402
    work_citation_projection_maintenance as maintenance,
)
from app.geo_monitoring.services.citation_urls import (  # noqa: E402
    normalize_citation_domain,
    normalize_citation_match_url,
)
from app.geo_monitoring.services.work_citation_matching import (  # noqa: E402
    MATCHING_POLICY_XHS_TITLE_V1,
    WorkCitationMatchPolicy,
    build_work_citation_matches,
    build_xhs_domain_condition,
    load_work_citation_match_policy,
    normalize_work_citation_title,
)
from app.geo_monitoring.services.work_citation_projection import (  # noqa: E402
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    mark_run_projection_completed,
    projection_state_is_current,
    replace_run_projection,
    replace_work_projection,
)
from app.geo_monitoring.services.work_citation_projection_state import (  # noqa: E402
    begin_work_citation_matching_change,
    publish_work_citation_matching,
    request_work_projection,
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
    """日表行是否与事件桶总口径聚合完全一致（含时间字段与投影版本）。"""
    return (
        int(daily.citation_count) == int(ev.citation_count or 0)
        and int(daily.matched_citation_count) == int(ev.matched_citation_count or 0)
        and int(daily.daily_citing_prompt_count) == int(ev.prompt_count or 0)
        and int(daily.projection_version) == int(ev.projection_version)
        and _aware(daily.first_cited_at) == _aware(ev.first_cited_at)
        and _aware(daily.last_cited_at) == _aware(ev.last_cited_at)
    )


def _daily_actual_matches_event(daily, ev) -> bool:
    """日表行的 actual 口径是否与事件桶聚合一致（计数与时间）。"""
    return (
        int(daily.actual_citation_count) == int(ev.actual_citation_count or 0)
        and int(daily.actual_matched_citation_count)
        == int(ev.actual_matched_citation_count or 0)
        and int(daily.actual_daily_citing_prompt_count)
        == int(ev.actual_prompt_count or 0)
        and _aware(daily.actual_first_cited_at)
        == _aware(ev.actual_first_cited_at)
        and _aware(daily.actual_last_cited_at) == _aware(ev.actual_last_cited_at)
    )


def _reconcile_daily(
    db, *, project_id, run_id, start_utc, end_utc
) -> tuple[int, int, int]:
    """三层对账第三层：事件表聚合 vs 日表，双向逐桶核对总/actual 双口径。

    事件侧按 business_at 窗口聚合；日表侧只核对「完整落在窗口内」的自然日，
    避免任意小时边界把首尾不完整日错误计入。完整日边界按各桶所属项目的时区分别
    计算，避免多项目不同时区误报/漏报。除数量指标外，还校验首末时间与投影版本；
    反向校验可发现无事件的残留/孤儿日桶。actual 口径额外逐桶比较实际事件数、
    实际来源条数、实际 Prompt 数与实际首末时间，能识别总计数相等但实际标记
    分布错误的日桶。
    返回 (已核对日桶数, 总口径不一致桶数, actual 口径不一致桶数)。
    """
    event_conditions = _event_time_conditions(project_id, run_id, start_utc, end_utc)
    actual_event = WorkCitationEvent.actual_matched_citation_count > 0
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
            func.sum(case((actual_event, 1), else_=0)).label(
                "actual_citation_count"
            ),
            func.sum(WorkCitationEvent.actual_matched_citation_count).label(
                "actual_matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case((actual_event, WorkCitationEvent.prompt_id))
                )
            ).label("actual_prompt_count"),
            func.min(
                case((actual_event, WorkCitationEvent.business_at))
            ).label("actual_first_cited_at"),
            func.max(
                case((actual_event, WorkCitationEvent.business_at))
            ).label("actual_last_cited_at"),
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
    actual_mismatch = 0
    # 事件桶 → 日表：每个事件桶必须存在且字段一致（仅核对完整日，按项目时区）
    for key, ev in event_buckets.items():
        tz_name = tz_map.get(key[0]) or "Asia/Shanghai"
        if not _day_fully_in_window(key[2], tz_name, start_utc, end_utc):
            continue
        d = daily_buckets.get(key)
        if d is None:
            mismatch += 1
            actual_mismatch += 1
        else:
            if not _daily_matches_event(d, ev):
                mismatch += 1
            if not _daily_actual_matches_event(d, ev):
                actual_mismatch += 1
    # 日表 → 事件：完整日的日表桶若无事件即为孤儿/残留
    for key in daily_buckets:
        tz_name = tz_map.get(key[0]) or "Asia/Shanghai"
        if not _day_fully_in_window(key[2], tz_name, start_utc, end_utc):
            continue
        if key not in event_buckets:
            mismatch += 1
            actual_mismatch += 1

    return len(daily_buckets), mismatch, actual_mismatch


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


def _expected_event_values(
    db,
    *,
    project_id,
    run_id,
    start_at_store,
    end_at_store,
    actual_only: bool = False,
):
    """原始来源事实按 (work_id, observation_id) 的期望总/actual 值。

    返回 SQL 子查询；``actual_only=True`` 时只保留实际来源计数列，用于识别
    “总事件数相等但 true/false 分布对调”的错误。
    """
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
    actual_expr = func.count(
        func.distinct(
            case(
                (ObservationCitation.is_citation.is_(True), ObservationCitation.id)
            )
        )
    ).label("actual_matched_citation_count")
    columns = [
        TrackedWorkUrlAlias.work_id.label("work_id"),
        Observation.id.label("observation_id"),
    ]
    if not actual_only:
        columns.append(
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            )
        )
    columns.append(actual_expr)
    return (
        select(*columns)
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
        .group_by(TrackedWorkUrlAlias.work_id, Observation.id)
    )


def _stored_event_values(
    db,
    *,
    project_id,
    run_id,
    start_utc,
    end_utc,
    actual_only: bool = False,
):
    """已落库作品引用事件按 (work_id, observation_id) 的当前值子查询。"""
    conditions = _event_time_conditions(project_id, run_id, start_utc, end_utc)
    columns = [
        WorkCitationEvent.work_id.label("work_id"),
        WorkCitationEvent.observation_id.label("observation_id"),
    ]
    if not actual_only:
        columns.append(
            WorkCitationEvent.matched_citation_count.label(
                "matched_citation_count"
            )
        )
    columns.append(
        WorkCitationEvent.actual_matched_citation_count.label(
            "actual_matched_citation_count"
        )
    )
    return select(*columns).where(*conditions)


def _event_value_mismatches(
    db,
    *,
    project_id,
    run_id,
    start_at_store,
    end_at_store,
    actual_only: bool = False,
) -> int:
    """按事件键与数值双向比较期望/已存事件；返回不一致键数量。"""
    start_utc = store_to_utc(start_at_store) if start_at_store is not None else None
    end_utc = store_to_utc(end_at_store) if end_at_store is not None else None
    expected = _expected_event_values(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
        actual_only=actual_only,
    )
    stored = _stored_event_values(
        db,
        project_id=project_id,
        run_id=run_id,
        start_utc=start_utc,
        end_utc=end_utc,
        actual_only=actual_only,
    )
    # 两侧均按 (work_id, observation_id) 唯一，SQLite 与 PostgreSQL 均可用 EXCEPT
    missing = expected.except_(stored).subquery()
    extra = stored.except_(expected).subquery()
    return int(
        db.scalar(select(func.count()).select_from(missing)) or 0
    ) + int(db.scalar(select(func.count()).select_from(extra)) or 0)


def _count_actual_raw_events(
    db, *, project_id, run_id, start_at_store, end_at_store
) -> int:
    expected = _expected_event_values(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
        actual_only=True,
    ).subquery()
    return int(
        db.scalar(
            select(func.count())
            .select_from(expected)
            .where(expected.c.actual_matched_citation_count > 0)
        )
        or 0
    )


def _count_actual_stored_events(
    db, *, project_id, run_id, start_utc, end_utc
) -> int:
    conditions = _event_time_conditions(project_id, run_id, start_utc, end_utc)
    conditions.append(WorkCitationEvent.actual_matched_citation_count > 0)
    return int(
        db.scalar(
            select(func.count()).select_from(WorkCitationEvent).where(*conditions)
        )
        or 0
    )


def _count_remaining_runs(
    db,
    *,
    project_id: int | None,
    run_id: int | None,
    start_at_store,
    end_at_store,
) -> int:
    """范围内尚无「当前版本 completed」RunState 的 Run 数。

    含无状态、stale、failed、版本/事实版本/完整性水位/时区失配的 completed；
    回填对账与项目只读审计共用同一口径。
    """
    conditions = _eligible_conditions(
        project_id=project_id,
        run_id=run_id,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
    )
    rows = db.execute(
        select(MonitorRun, WorkCitationProjectionState)
        .outerjoin(
            WorkCitationProjectionState,
            WorkCitationProjectionState.run_id == MonitorRun.id,
        )
        .where(*conditions)
        .order_by(MonitorRun.completed_at, MonitorRun.id)
    ).all()
    timezone_by_project = {
        int(project_id): timezone
        for project_id, timezone in db.execute(
            select(MonitorProject.id, MonitorProject.timezone)
        ).all()
    }
    remaining = 0
    for run, state in rows:
        if state is None:
            remaining += 1
        elif state.status != "completed":
            remaining += 1
        elif not projection_state_is_current(
            state,
            fact_schema_version=run.fact_schema_version,
            fact_integrity_checked_at=run.fact_integrity_checked_at,
            project_timezone=timezone_by_project.get(run.project_id),
        ):
            remaining += 1
    return remaining


def _audit_project_read_only(
    db,
    *,
    project_id: int,
    start_at_store,
    end_at_store,
) -> dict:
    """项目级只读审计（设计 §15.2）：只读不修复，三轴全过才判定通过。

    1. RunState 覆盖目标 Run 范围：范围内每个满足发布门禁的 Run 都必须有
       「当前版本 completed」RunState（复用 ``projection_state_is_current``，
       该检查同时覆盖逐状态的版本/完整性水位/时区快照一致性），且至少存在
       一个可验证的 Run（空项目无从验证，一律按未通过处理）；
    2. Event 与 Daily 一致：复用三层对账（原始事件 vs 已存事件、事件桶 vs
       日桶），任何不一致即失败；
    3. 项目时区与完整性水位：完整性校验时间不早于 Run 完成时间。
    审计结果只含项目 ID、计数与布尔值，不输出任何 URL/正文/SQL/凭证。
    """
    eligible_runs = int(
        db.scalar(
            select(func.count())
            .select_from(
                select(MonitorRun.id)
                .where(*_eligible_conditions(
                    project_id=project_id,
                    run_id=None,
                    start_at_store=start_at_store,
                    end_at_store=end_at_store,
                ))
                .subquery()
            )
        )
        or 0
    )
    missing_run_states = _count_remaining_runs(
        db,
        project_id=project_id,
        run_id=None,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
    )
    coverage_ok = eligible_runs > 0 and missing_run_states == 0

    start_utc = store_to_utc(start_at_store) if start_at_store is not None else None
    end_utc = store_to_utc(end_at_store) if end_at_store is not None else None
    raw_events = _raw_expected_event_count(
        db,
        project_id=project_id,
        run_id=None,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
    )
    stored_events = _count_events(
        db,
        project_id=project_id,
        run_id=None,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    event_mismatches = _event_value_mismatches(
        db,
        project_id=project_id,
        run_id=None,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
    )
    actual_event_mismatches = _event_value_mismatches(
        db,
        project_id=project_id,
        run_id=None,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
        actual_only=True,
    )
    _daily_rows, daily_mismatches, actual_daily_mismatches = _reconcile_daily(
        db,
        project_id=project_id,
        run_id=None,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    event_daily_ok = (
        event_mismatches == 0
        and actual_event_mismatches == 0
        and daily_mismatches == 0
        and actual_daily_mismatches == 0
    )

    watermark_bad = 0
    if eligible_runs > 0:
        conditions = _eligible_conditions(
            project_id=project_id,
            run_id=None,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
        conditions.append(
            or_(
                MonitorRun.fact_integrity_checked_at.is_(None),
                MonitorRun.fact_integrity_checked_at < MonitorRun.completed_at,
            )
        )
        watermark_bad = int(
            db.scalar(
                select(func.count())
                .select_from(select(MonitorRun.id).where(*conditions).subquery())
            )
            or 0
        )
    watermark_ok = watermark_bad == 0

    return {
        "project_id": project_id,
        "passed": coverage_ok and event_daily_ok and watermark_ok,
        "eligible_runs": eligible_runs,
        "missing_current_run_states": missing_run_states,
        "event_mismatches": event_mismatches,
        "actual_event_mismatches": actual_event_mismatches,
        "daily_mismatches": daily_mismatches,
        "actual_daily_mismatches": actual_daily_mismatches,
        "watermark_ok": watermark_ok,
    }


def _bootstrap_stale_state(db, work, *, requested_at) -> None:
    """审计通过项目的存量作品初始状态：声明旧成功快照并标记 stale 渐进重建。

    与 ``request_work_projection`` 默认语义的差异仅在初始代际：审计通过即视为
    已存在可读的旧快照（``completed_generation=1``），请求第 2 代重建
    （``requested_generation=2``），API 在渐进重建期间继续返回旧数据；冻结窗口
    与 ``request_work_projection`` 一致（``requested_at - WORK_CITATION_WORK_
    BACKFILL_DAYS``）。
    """
    settings = get_settings()
    db.add(
        WorkCitationWorkProjectionState(
            project_id=work.project_id,
            work_id=work.id,
            operation="rebuild",
            request_reason="version_upgrade",
            priority=3,
            status="stale",
            requested_generation=2,
            completed_generation=1,
            window_start_at=requested_at
            - timedelta(days=settings.WORK_CITATION_WORK_BACKFILL_DAYS),
            requested_at=requested_at,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            # 引导沿用旧投影快照：成功版本记录为旧算法版本，不能冒充新口径完成。
            completed_projection_version=1,
            dispatch_not_before=requested_at,
        )
    )
    db.flush()


def _bootstrap_work_states(
    *,
    apply: bool,
    project_id: int | None,
    resume_cursor: int | None,
    max_candidates: int,
    batch_size: int,
    start_at_store,
    end_at_store,
) -> dict:
    """存量作品状态引导：按项目只读审计，复用维护服务缺失状态扫描补建 WorkState。

    - 审计通过项目：``completed_generation=1 / requested_generation=2 /
      status=stale / priority=3``，旧投影保留且明确标记 stale；
    - 审计未通过项目：``completed_generation=0 / requested_generation=1 /
      status=pending / priority=3``，无快照时 API 返回 null，不把未验证数据
      标为有效；
    - 复用 ``work_citation_projection_maintenance._backfill_missing_work_states``
      的缺失状态扫描（不创建第二套 SQL），只通过 ``state_factory`` 切换写入
      语义；``--resume-cursor`` 按 ``work_id`` keyset 续扫，``--max-candidates``
      限制单轮候选数；
    - 默认（不传 ``--apply``）只输出审计与计划计数，零写入；不投递真实 URL
      检查，不开启任何读开关。
    """
    requested_at = now_utc()
    with SessionLocal() as db:
        if project_id is not None:
            has_works = bool(
                db.scalar(
                    select(func.count())
                    .select_from(TrackedWork)
                    .where(
                        TrackedWork.project_id == project_id,
                        TrackedWork.is_deleted.is_(False),
                    )
                )
                or 0
            )
            candidate_project_ids = [project_id] if has_works else []
        else:
            candidate_project_ids = sorted(
                int(pid)
                for pid in db.execute(
                    select(TrackedWork.project_id)
                    .where(TrackedWork.is_deleted.is_(False))
                    .distinct()
                ).scalars().all()
            )
        audits = {
            pid: _audit_project_read_only(
                db,
                project_id=pid,
                start_at_store=start_at_store,
                end_at_store=end_at_store,
            )
            for pid in candidate_project_ids
        }

    counts = {"stale": 0, "pending": 0}

    def _factory(db, work) -> None:
        audit = audits.get(work.project_id) or {"passed": False}
        if audit["passed"]:
            _bootstrap_stale_state(db, work, requested_at=requested_at)
            counts["stale"] += 1
        else:
            request_work_projection(
                db, work, reason="version_upgrade", operation="rebuild", priority=3
            )
            counts["pending"] += 1

    created_total = 0
    last_work_id = resume_cursor
    last_project_id = None
    error = None
    while created_total < max_candidates:
        with SessionLocal() as db:
            try:
                created, last_cursor = maintenance._backfill_missing_work_states(
                    db,
                    limit=min(batch_size, max_candidates - created_total),
                    cursor_id=last_work_id,
                    project_id=project_id,
                    state_factory=_factory,
                )
            except Exception as exc:  # noqa: BLE001
                error_code = (
                    "projection_state_conflict"
                    if isinstance(exc, IntegrityError)
                    else getattr(exc, "code", None) or exc.__class__.__name__
                )
                db.rollback()
                error = {"error_code": error_code, "resume_cursor": last_work_id}
                break
            if created == 0:
                db.rollback()
                break
            if apply:
                db.commit()
            else:
                db.rollback()
            created_total += created
            last_work_id = last_cursor
    if last_work_id is not None and last_work_id > 0:
        with SessionLocal() as db:
            last_project_id = db.scalar(
                select(TrackedWork.project_id).where(TrackedWork.id == last_work_id)
            )

    return {
        "apply": apply,
        "projects_audited": len(audits),
        "audit_passed_projects": sorted(
            pid for pid, audit in audits.items() if audit["passed"]
        ),
        "audit_failed_projects": sorted(
            pid for pid, audit in audits.items() if not audit["passed"]
        ),
        "candidate_works": created_total,
        "stale_works": counts["stale"],
        "pending_works": counts["pending"],
        "cursor": {"last_work_id": last_work_id, "last_project_id": last_project_id},
        "audits": [audits[pid] for pid in sorted(audits)],
        "error": error,
    }


def _freeze_finalize_inputs(db, *, project_id: int) -> dict:
    """冻结覆盖发布前的项目来源代次、作品代次与别名指纹。

    发布时逐项复核；运行期间出现新请求、URL/别名变化或项目来源代次变化时，
    受控完成方法会拒绝覆盖，避免把未验证结果标成完成。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        _load_alias_fingerprint,
    )

    source_generation = db.scalar(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    )
    works = list(
        db.execute(
            select(TrackedWork).where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
            )
        ).scalars()
    )
    work_ids = [work.id for work in works]
    states = {
        state.work_id: state
        for state in db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id.in_(work_ids or [-1])
            )
        ).scalars()
    }
    return {
        "source_generation": int(source_generation or 0),
        "works": {
            work.id: {
                "work": work,
                "generation": (
                    states[work.id].requested_generation
                    if work.id in states
                    else None
                ),
                "alias_fingerprint": _load_alias_fingerprint(
                    db, project_id, work.id
                ),
            }
            for work in works
        },
    }


def _finalize_work_coverage(
    *,
    apply: bool,
    frozen: dict,
    start_utc: datetime,
    coverage_through_at: datetime,
) -> dict:
    """在完成重建与双口径对账后逐作品受控发布成功版本与覆盖区间。

    每件作品使用独立短事务：冲突只计入 conflicts，不覆盖新一代请求/有效租约；
    异常只计入 failed 并回滚该作品，已发布作品保留。``apply=False`` 时执行
    模拟写入后回滚，不持久化任何状态。
    """
    from app.geo_monitoring.services.work_citation_projection_state import (
        complete_work_projection_from_backfill,
    )

    finalized = 0
    conflicts = 0
    failed = 0
    for work_id, snapshot in frozen["works"].items():
        try:
            with SessionLocal() as db:
                work = db.get(TrackedWork, work_id)
                if work is None:
                    conflicts += 1
                    continue
                event_count = int(
                    db.scalar(
                        select(func.count())
                        .select_from(WorkCitationEvent)
                        .where(
                            WorkCitationEvent.project_id == work.project_id,
                            WorkCitationEvent.work_id == work_id,
                            WorkCitationEvent.business_at >= start_utc,
                            WorkCitationEvent.business_at < coverage_through_at,
                        )
                    )
                    or 0
                )
                published = complete_work_projection_from_backfill(
                    db,
                    work,
                    expected_generation=snapshot["generation"],
                    expected_source_generation=frozen["source_generation"],
                    expected_alias_fingerprint=snapshot["alias_fingerprint"],
                    coverage_start_at=start_utc,
                    coverage_through_at=coverage_through_at,
                    event_count=event_count,
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                )
                if published:
                    if apply:
                        db.commit()
                        finalized += 1
                    else:
                        db.rollback()
                        finalized += 1
                else:
                    db.rollback()
                    conflicts += 1
        except Exception:  # noqa: BLE001 - 单作品失败不阻断其余作品
            failed += 1
    return {
        "work_coverage_finalized": finalized,
        "work_coverage_conflicts": conflicts,
        "work_coverage_failed": failed,
    }


# ---------------------------------------------------------------------------
# 小红书标题匹配：派生值回填与受控规则切换
# ---------------------------------------------------------------------------


def _citation_scope_conditions(
    project_id: int, start_at_store, end_at_store
) -> list:
    conditions = [
        Observation.project_id == project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ]
    if start_at_store is not None:
        conditions.append(MonitorRun.completed_at >= start_at_store)
    if end_at_store is not None:
        conditions.append(MonitorRun.completed_at < end_at_store)
    return conditions


def _derived_title(source_title: str | None) -> str | None:
    return normalize_work_citation_title(source_title)


def _derived_domain(*, url: str | None, normalized_url: str | None) -> str | None:
    candidate = normalize_citation_match_url(url or normalized_url)
    if candidate is None:
        return None
    from urllib.parse import urlsplit

    hostname = urlsplit(candidate).hostname
    return normalize_citation_domain(hostname)


def _apply_title_values(
    db,
    *,
    project_id: int,
    start_at_store,
    end_at_store,
    apply: bool,
    batch_size: int,
) -> dict:
    """作品全库存 + 范围内引用派生值检查/回填；默认只读。"""
    counts = {
        "works_scanned": 0,
        "citations_scanned": 0,
        "title_values_missing": 0,
        "title_values_stale": 0,
        "empty_titles": 0,
        "unknown_sources": 0,
        "title_values_updated": 0,
        "unknown_sources_filled_domains": 0,
    }
    last_id = 0
    while True:
        rows = db.execute(
            select(
                TrackedWork.id,
                TrackedWork.title,
                TrackedWork.title_match_value,
            )
            .where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
                TrackedWork.id > last_id,
            )
            .order_by(TrackedWork.id)
            .limit(batch_size)
        ).all()
        if not rows:
            break
        for work_id, title, stored in rows:
            last_id = int(work_id)
            counts["works_scanned"] += 1
            expected = _derived_title(title)
            if expected is None:
                counts["empty_titles"] += 1
            elif stored is None:
                counts["title_values_missing"] += 1
            elif stored != expected:
                counts["title_values_stale"] += 1
            if stored != expected:
                counts["title_values_updated"] += 1
                if apply:
                    db.execute(
                        update(TrackedWork)
                        .where(TrackedWork.id == work_id)
                        .values(title_match_value=expected)
                        .execution_options(synchronize_session=False)
                    )
        if apply:
            db.commit()
        else:
            db.rollback()

    last_id = 0
    citation_conditions = _citation_scope_conditions(
        project_id, start_at_store, end_at_store
    )
    while True:
        rows = db.execute(
            select(
                ObservationCitation.id,
                ObservationCitation.title,
                ObservationCitation.title_match_value,
                ObservationCitation.normalized_domain,
                ObservationCitation.url,
                ObservationCitation.normalized_url,
            )
            .select_from(ObservationCitation)
            .join(
                Observation,
                Observation.id == ObservationCitation.observation_id,
            )
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(*citation_conditions, ObservationCitation.id > last_id)
            .order_by(ObservationCitation.id)
            .limit(batch_size)
        ).all()
        if not rows:
            break
        for (
            citation_id,
            title,
            stored,
            normalized_domain,
            url,
            normalized_url,
        ) in rows:
            last_id = int(citation_id)
            counts["citations_scanned"] += 1
            expected = _derived_title(title)
            if expected is None:
                counts["empty_titles"] += 1
            elif stored is None:
                counts["title_values_missing"] += 1
            elif stored != expected:
                counts["title_values_stale"] += 1
            derived_domain = None
            if normalized_domain is None:
                derived_domain = _derived_domain(
                    url=url, normalized_url=normalized_url
                )
                if derived_domain is None:
                    counts["unknown_sources"] += 1
                else:
                    counts["unknown_sources_filled_domains"] += 1
            if stored != expected or (
                normalized_domain is None and derived_domain is not None
            ):
                counts["title_values_updated"] += 1
                if apply:
                    values = {"title_match_value": expected}
                    if normalized_domain is None and derived_domain is not None:
                        values["normalized_domain"] = derived_domain
                    db.execute(
                        update(ObservationCitation)
                        .where(ObservationCitation.id == citation_id)
                        .values(**values)
                        .execution_options(synchronize_session=False)
                    )
        if apply:
            db.commit()
        else:
            db.rollback()
    return counts


def _duplicate_title_groups(db, project_id: int) -> tuple[int, int]:
    """完整库存中同一租户/整理标题下多于一篇小红书作品的分组。"""
    rows = db.execute(
        select(
            TrackedWork.tenant_id,
            TrackedWork.title_match_value,
            func.count(func.distinct(TrackedWork.id)).label("works"),
        )
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.title_match_value.is_not(None),
            build_xhs_domain_condition(TrackedWork.normalized_domain),
        )
        .group_by(TrackedWork.tenant_id, TrackedWork.title_match_value)
        .having(func.count(func.distinct(TrackedWork.id)) > 1)
    ).all()
    return len(rows), sum(int(row.works) for row in rows)


def _expected_matching_events(
    db,
    policy: WorkCitationMatchPolicy,
    *,
    start_at_store,
    end_at_store,
    actual_only: bool = False,
) -> int:
    matches = build_work_citation_matches(
        policy.project_id, policy=policy
    ).cte("script_matching_expected")
    conditions = [
        TrackedWork.project_id == policy.project_id,
        TrackedWork.is_deleted.is_(False),
        Observation.project_id == policy.project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ]
    if start_at_store is not None:
        conditions.append(MonitorRun.completed_at >= start_at_store)
    if end_at_store is not None:
        conditions.append(MonitorRun.completed_at < end_at_store)
    if actual_only:
        conditions.append(ObservationCitation.is_citation.is_(True))
    events = (
        select(matches.c.work_id, Observation.id.label("observation_id"))
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*conditions)
        .distinct()
        .subquery()
    )
    return int(db.scalar(select(func.count()).select_from(events)) or 0)


def _policy_with_code(
    policy: WorkCitationMatchPolicy, code: str
) -> WorkCitationMatchPolicy:
    return WorkCitationMatchPolicy(
        project_id=policy.project_id,
        code=code,  # type: ignore[arg-type]
        expected_code=policy.expected_code,
        generation=policy.generation,
        published_generation=policy.published_generation,
    )


def _rebuild_runs_for_matching(
    *,
    project_id: int,
    start_at_store,
    end_at_store,
    policy: WorkCitationMatchPolicy,
    batch_size: int,
) -> int:
    rebuilt = 0
    last_completed_at = None
    last_id = 0
    while True:
        with SessionLocal() as db:
            conditions = _eligible_conditions(
                project_id=project_id,
                run_id=None,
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
                replace_run_projection(db, run.id, policy=policy)
                timezone_snapshot = (
                    db.scalar(
                        select(MonitorProject.timezone).where(
                            MonitorProject.id == run.project_id
                        )
                    )
                    or "Asia/Shanghai"
                )
                mark_run_projection_completed(
                    db,
                    run,
                    event_count=int(
                        db.scalar(
                            select(func.count())
                            .select_from(WorkCitationEvent)
                            .where(WorkCitationEvent.run_id == run.id)
                        )
                        or 0
                    ),
                    timezone_snapshot=timezone_snapshot,
                )
                rebuilt += 1
            db.commit()
    return rebuilt


def _rebuild_works_for_matching(
    *,
    project_id: int,
    start_at_utc: datetime,
    policy: WorkCitationMatchPolicy,
    batch_size: int,
) -> int:
    rebuilt = 0
    last_id = 0
    while True:
        with SessionLocal() as db:
            work_ids = list(
                db.execute(
                    select(TrackedWork.id)
                    .where(
                        TrackedWork.project_id == project_id,
                        TrackedWork.is_deleted.is_(False),
                        TrackedWork.id > last_id,
                    )
                    .order_by(TrackedWork.id)
                    .limit(batch_size)
                ).scalars()
            )
            if not work_ids:
                break
            for work_id in work_ids:
                last_id = int(work_id)
                replace_work_projection(
                    db,
                    work_id,
                    start_at=start_at_utc,
                    policy=policy,
                )
                rebuilt += 1
            db.commit()
    return rebuilt


def _run_backfill_title_values(
    *,
    apply: bool,
    project_id: int,
    start_at_store,
    end_at_store,
    batch_size: int,
) -> dict:
    with SessionLocal() as db:
        counts = _apply_title_values(
            db,
            project_id=project_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            apply=apply,
            batch_size=batch_size,
        )
    return {
        "apply": apply,
        "mode": "backfill_title_values",
        "backfill_title_values": True,
        "project_id": project_id,
        "coverage_start_at": _aware(start_at_store).astimezone(
            ZoneInfo("UTC")
        ).isoformat(),
        "coverage_end_at": _aware(end_at_store).astimezone(
            ZoneInfo("UTC")
        ).isoformat(),
        **counts,
    }


def _run_matching_switch(
    *,
    apply: bool,
    project_id: int,
    start_at_store,
    end_at_store,
    target_policy: str,
    expected_matching_generation: int | None,
    batch_size: int,
) -> dict:
    settings = get_settings()
    expected_code = settings.work_citation_expected_matching_policy_code(project_id)
    if expected_code != target_policy:
        raise ValueError("matching_policy_config_mismatch")
    if target_policy not in ("url_v1", "xhs_title_v1"):
        raise ValueError("invalid_matching_policy")
    if start_at_store is None or end_at_store is None:
        raise ValueError("matching_switch_requires_explicit_range")
    start_utc = store_to_utc(start_at_store)
    end_utc = store_to_utc(end_at_store)
    frozen_now = now_utc()
    if start_utc >= end_utc:
        raise ValueError("invalid_coverage_window")
    if end_utc > frozen_now:
        raise ValueError("coverage_end_in_future")
    if apply and expected_matching_generation is None:
        raise ValueError("expected_matching_generation_required")

    with SessionLocal() as db:
        before = load_work_citation_match_policy(db, project_id)
        if (
            expected_matching_generation is not None
            and int(expected_matching_generation) != before.generation
        ):
            raise ValueError("matching_generation_changed")
        title_counts = _apply_title_values(
            db,
            project_id=project_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            apply=False,
            batch_size=batch_size,
        )
        duplicate_groups, duplicate_works = _duplicate_title_groups(db, project_id)
        target = _policy_with_code(before, target_policy)
        expected_before = _expected_matching_events(
            db, before, start_at_store=start_at_store, end_at_store=end_at_store
        )
        expected_actual_before = _expected_matching_events(
            db,
            before,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            actual_only=True,
        )
        expected_after = _expected_matching_events(
            db, target, start_at_store=start_at_store, end_at_store=end_at_store
        )
        expected_actual_after = _expected_matching_events(
            db,
            target,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            actual_only=True,
        )

    matching = {
        "policy_before": before.code,
        "policy_target": target_policy,
        "generation": before.generation,
        "target_generation": (
            before.generation
            if before.code == target_policy
            else before.generation + 1
        ),
        "published": False,
        "title_values_missing": title_counts["title_values_missing"],
        "empty_titles": title_counts["empty_titles"],
        "unknown_sources": title_counts["unknown_sources"],
        "duplicate_groups": duplicate_groups,
        "duplicate_works": duplicate_works,
        "expected_events_before": expected_before,
        "expected_actual_events_before": expected_actual_before,
        "expected_events_after": expected_after,
        "expected_actual_events_after": expected_actual_after,
        "coverage_start_at": start_utc.isoformat(),
        "coverage_end_at": end_utc.isoformat(),
    }
    result = {"apply": apply, "mode": "switch_matching_policy", "matching": matching}
    if not apply:
        return result
    if (
        target_policy == MATCHING_POLICY_XHS_TITLE_V1
        and (
            title_counts["title_values_missing"] > 0
            or title_counts["title_values_stale"] > 0
        )
    ):
        matching["error_code"] = "title_values_incomplete"
        return result

    with SessionLocal() as db:
        snapshot = begin_work_citation_matching_change(
            db,
            project_id,
            policy_code=target_policy,
            expected_generation=(
                expected_matching_generation
                if expected_matching_generation is not None
                else before.generation
            ),
        )
        db.commit()
    matching["target_generation"] = snapshot.generation
    target_snapshot = _policy_with_code(snapshot, target_policy)

    rebuilt_runs = _rebuild_runs_for_matching(
        project_id=project_id,
        start_at_store=start_at_store,
        end_at_store=end_at_store,
        policy=target_snapshot,
        batch_size=batch_size,
    )
    rebuilt_works = _rebuild_works_for_matching(
        project_id=project_id,
        start_at_utc=start_utc,
        policy=target_snapshot,
        batch_size=batch_size,
    )

    coverage_through_at = min(end_utc, frozen_now)
    with SessionLocal() as db:
        frozen = _freeze_finalize_inputs(db, project_id=project_id)
    coverage = _finalize_work_coverage(
        apply=True,
        frozen=frozen,
        start_utc=start_utc,
        coverage_through_at=coverage_through_at,
    )
    with SessionLocal() as db:
        policy = load_work_citation_match_policy(db, project_id)
        audit = maintenance.audit_matching_rebuild(
            db,
            policy=policy,
            start_at=start_utc,
            end_at=coverage_through_at,
        )
        clean = (
            coverage["work_coverage_failed"] == 0
            and coverage["work_coverage_conflicts"] == 0
            and all(
                int(audit[key]) == 0
                for key in (
                    "event_mismatches",
                    "actual_event_mismatches",
                    "daily_mismatches",
                    "actual_daily_mismatches",
                    "remaining_runs",
                    "pending_work_states",
                    "source_generation_changed",
                )
            )
        )
        published = False
        if clean:
            published = publish_work_citation_matching(
                db,
                policy,
                expected_source_generation=audit["source_generation"],
            )
            if published:
                db.commit()
            else:
                db.rollback()
        else:
            db.rollback()
    matching.update(
        {
            "published": published,
            "rebuilt_runs": rebuilt_runs,
            "rebuilt_works": rebuilt_works,
            "audit": audit,
            **coverage,
        }
    )
    if not published:
        matching["error_code"] = "matching_rebuild_not_published"
    return result


def run(
    *,
    apply: bool,
    project_id: int | None,
    run_id: int | None,
    start_at_store,
    end_at_store,
    batch_size: int,
    bootstrap_work_states: bool = False,
    resume_cursor: int | None = None,
    max_candidates: int | None = None,
    finalize_work_coverage: bool = False,
    backfill_title_values: bool = False,
    switch_matching_policy: str | None = None,
    expected_matching_generation: int | None = None,
) -> dict:
    if backfill_title_values or switch_matching_policy is not None:
        if backfill_title_values and switch_matching_policy is not None:
            raise ValueError(
                "--backfill-title-values 与 --switch-matching-policy 互斥"
            )
        if run_id is not None:
            raise ValueError("匹配派生值/规则切换模式不能与 --run-id 组合")
        if bootstrap_work_states or finalize_work_coverage:
            raise ValueError(
                "匹配派生值/规则切换模式不能与 bootstrap/finalize 组合"
            )
        if project_id is None or start_at_store is None or end_at_store is None:
            raise ValueError("匹配派生值/规则切换模式需要项目与显式起止时间")
        if expected_matching_generation is not None and switch_matching_policy is None:
            raise ValueError(
                "--expected-matching-generation 仅用于 --switch-matching-policy"
            )
        if backfill_title_values:
            return _run_backfill_title_values(
                apply=apply,
                project_id=project_id,
                start_at_store=start_at_store,
                end_at_store=end_at_store,
                batch_size=batch_size,
            )
        return _run_matching_switch(
            apply=apply,
            project_id=project_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            target_policy=str(switch_matching_policy),
            expected_matching_generation=expected_matching_generation,
            batch_size=batch_size,
        )
    # 默认范围：最近 WORK_CITATION_PROJECTION_BACKFILL_DAYS 天；显式 --start-at 可覆盖
    if start_at_store is None and run_id is None:
        start_at_store = _default_start_at_store()

    if finalize_work_coverage:
        if run_id is not None:
            raise ValueError("--finalize-work-coverage 不能与 --run-id 组合")
        if project_id is None or start_at_store is None or end_at_store is None:
            raise ValueError(
                "--finalize-work-coverage 需要 --project-id 与显式 --start-at/--end-at"
            )
        if start_at_store >= end_at_store:
            raise ValueError("--start-at 必须早于 --end-at")

    frozen_cutoff_at = now_utc()
    frozen_finalize_inputs = None
    if finalize_work_coverage:
        with SessionLocal() as db:
            frozen_finalize_inputs = _freeze_finalize_inputs(
                db, project_id=project_id
            )
        coverage_through_at = min(
            store_to_utc(end_at_store), frozen_cutoff_at
        )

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
        actual_raw_events = _count_actual_raw_events(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
        actual_stored_events = _count_actual_stored_events(
            db,
            project_id=project_id,
            run_id=run_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        event_mismatches = _event_value_mismatches(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
        actual_event_mismatches = _event_value_mismatches(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            actual_only=True,
        )
        daily_rows, daily_mismatches, actual_daily_mismatches = _reconcile_daily(
            db,
            project_id=project_id,
            run_id=run_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        # remaining_runs：范围内尚未处于「当前版本 completed」的 Run 数
        remaining_runs = _count_remaining_runs(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )

    result = {
        "apply": apply,
        "eligible_runs": eligible_runs,
        "projected_runs": projected_runs,
        "raw_events": raw_events,
        "stored_events": stored_events,
        "actual_raw_events": actual_raw_events,
        "actual_stored_events": actual_stored_events,
        "daily_rows": daily_rows,
        "event_mismatches": event_mismatches,
        "actual_event_mismatches": actual_event_mismatches,
        "daily_mismatches": daily_mismatches,
        "actual_daily_mismatches": actual_daily_mismatches,
        "remaining_runs": remaining_runs,
    }
    if finalize_work_coverage:
        start_utc = store_to_utc(start_at_store)
        coverage_clean = (
            remaining_runs == 0
            and event_mismatches == 0
            and actual_event_mismatches == 0
            and daily_mismatches == 0
            and actual_daily_mismatches == 0
        )
        if not coverage_clean or start_utc >= coverage_through_at:
            # 对账未全绿或覆盖窗口为空时整体不发布，避免把失败项目标为全量完成
            result.update(
                {
                    "work_coverage_finalized": 0,
                    "work_coverage_conflicts": 0,
                    "work_coverage_failed": len(
                        frozen_finalize_inputs["works"]
                    ),
                    "coverage_error_code": (
                        "invalid_coverage_window"
                        if start_utc >= coverage_through_at
                        else "reconciliation_not_clean"
                    ),
                    "coverage_start_at": start_utc.isoformat(),
                    "coverage_through_at": coverage_through_at.isoformat(),
                }
            )
        else:
            coverage = _finalize_work_coverage(
                apply=apply,
                frozen=frozen_finalize_inputs,
                start_utc=start_utc,
                coverage_through_at=coverage_through_at,
            )
            result.update(coverage)
            result.update(
                {
                    "coverage_start_at": start_utc.isoformat(),
                    "coverage_through_at": coverage_through_at.isoformat(),
                }
            )
            if coverage["work_coverage_failed"]:
                result["coverage_error_code"] = (
                    "work_coverage_publication_failed"
                )
            elif coverage["work_coverage_conflicts"]:
                result["coverage_error_code"] = "work_coverage_conflict"
    if bootstrap_work_states:
        if max_candidates is None:
            max_candidates = get_settings().WORK_CITATION_MAINTENANCE_MAX_CANDIDATES
        result["bootstrap"] = _bootstrap_work_states(
            apply=apply,
            project_id=project_id,
            resume_cursor=resume_cursor,
            max_candidates=max_candidates,
            batch_size=batch_size,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
        )
    return result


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
        "actual_raw_events": None,
        "actual_stored_events": None,
        "daily_rows": None,
        "event_mismatches": None,
        "actual_event_mismatches": None,
        "daily_mismatches": None,
        "actual_daily_mismatches": None,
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
    parser.add_argument(
        "--bootstrap-work-states",
        action="store_true",
        help="存量作品状态引导：按项目只读审计后复用维护缺失状态扫描补建 P3 "
        "WorkState（配合 --apply 才写库）",
    )
    parser.add_argument(
        "--resume-cursor",
        type=int,
        default=None,
        help="引导续扫游标：从上一次中断的 work_id 继续（仅与 "
        "--bootstrap-work-states 搭配）",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=None,
        help="单轮引导候选上限，默认取配置 WORK_CITATION_MAINTENANCE_MAX_CANDIDATES",
    )
    parser.add_argument(
        "--finalize-work-coverage",
        action="store_true",
        help="完成重建与总/actual 对账后，在 --project-id 与显式时间范围内逐作品"
        "受控发布成功版本与覆盖区间；--run-id 模式禁止",
    )
    parser.add_argument(
        "--backfill-title-values",
        action="store_true",
        help="检查/回填作品与引用标题派生值（含可确定的历史域名）；默认 dry-run，"
        "--apply 才写入",
    )
    parser.add_argument(
        "--switch-matching-policy",
        choices=["url_v1", "xhs_title_v1"],
        default=None,
        help="受控切换项目匹配规则并重建指定历史范围；默认 dry-run，--apply 才写入",
    )
    parser.add_argument(
        "--expected-matching-generation",
        type=int,
        default=None,
        help="switch --apply 必填：dry-run 读取的当前匹配代次",
    )
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 1000:
        parser.error("--batch-size 必须在 1..1000")
    if (args.start_at is None) != (args.end_at is None):
        parser.error("--start-at 与 --end-at 必须同时提供")
    if args.run_id is not None and (
        args.project_id is not None or args.start_at is not None
    ):
        parser.error("--run-id 不能与 --project-id / 时间范围组合")
    if args.bootstrap_work_states and args.run_id is not None:
        parser.error("--bootstrap-work-states 不能与 --run-id 组合")
    if args.finalize_work_coverage and args.run_id is not None:
        parser.error("--finalize-work-coverage 不能与 --run-id 组合")
    if args.finalize_work_coverage and (
        args.project_id is None
        or args.start_at is None
        or args.end_at is None
    ):
        parser.error(
            "--finalize-work-coverage 需要 --project-id 与显式 --start-at/--end-at"
        )
    if (
        args.resume_cursor is not None or args.max_candidates is not None
    ) and not args.bootstrap_work_states:
        parser.error("--resume-cursor / --max-candidates 需要 --bootstrap-work-states")
    if args.resume_cursor is not None and args.resume_cursor < 0:
        parser.error("--resume-cursor 必须 >= 0")
    if args.max_candidates is not None and args.max_candidates < 1:
        parser.error("--max-candidates 必须 >= 1")
    if args.backfill_title_values and args.switch_matching_policy is not None:
        parser.error("--backfill-title-values 与 --switch-matching-policy 互斥")
    matching_mode = (
        args.backfill_title_values or args.switch_matching_policy is not None
    )
    if matching_mode:
        if args.run_id is not None:
            parser.error("匹配派生值/规则切换模式不能与 --run-id 组合")
        if args.bootstrap_work_states or args.finalize_work_coverage:
            parser.error("匹配派生值/规则切换模式不能与 bootstrap/finalize 组合")
        if args.project_id is None or args.start_at is None or args.end_at is None:
            parser.error("匹配派生值/规则切换模式需要 --project-id 与显式起止时间")
        if args.expected_matching_generation is not None and (
            args.switch_matching_policy is None
        ):
            parser.error(
                "--expected-matching-generation 仅用于 --switch-matching-policy"
            )
        if (
            args.apply
            and args.switch_matching_policy is not None
            and args.expected_matching_generation is None
        ):
            parser.error("--switch-matching-policy --apply 需要 "
                         "--expected-matching-generation")
    try:
        start_aware = _parse_boundary(args.start_at)
        end_aware = _parse_boundary(args.end_at)
    except ValueError as exc:
        parser.error(str(exc))
    from app.core.timezone import to_store

    start_at_store = to_store(start_aware) if start_aware is not None else None
    end_at_store = to_store(end_aware) if end_aware is not None else None
    try:
        result = run(
            apply=args.apply,
            project_id=args.project_id,
            run_id=args.run_id,
            start_at_store=start_at_store,
            end_at_store=end_at_store,
            batch_size=args.batch_size,
            bootstrap_work_states=args.bootstrap_work_states,
            resume_cursor=args.resume_cursor,
            max_candidates=args.max_candidates,
            finalize_work_coverage=args.finalize_work_coverage,
            backfill_title_values=args.backfill_title_values,
            switch_matching_policy=args.switch_matching_policy,
            expected_matching_generation=args.expected_matching_generation,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if result.get("mode") in ("backfill_title_values", "switch_matching_policy"):
        matching = result.get("matching") or {}
        failed = bool(result.get("error_code") or matching.get("error_code"))
        return 1 if failed else 0
    failed = bool(result.get("error_code")) or any(
        int(result.get(key) or 0) > 0
        for key in (
            "event_mismatches",
            "actual_event_mismatches",
            "daily_mismatches",
            "actual_daily_mismatches",
            "remaining_runs",
            "work_coverage_failed",
            "work_coverage_conflicts",
        )
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
