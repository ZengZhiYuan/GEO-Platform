"""作品引用投影读取层。

仅在 ``WORK_CITATION_PROJECTION_READ_ENABLED=true`` 时由查询服务切换使用；
关闭时完整保留旧实时实现作为灰度回滚路径。读取只用事件表与日表，不再对
``geo_observation_citation`` 做全链路实时聚合。``eligible_*`` 等数据范围指标
继续读取监测事实，不从命中事件反推。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.core.timezone import store_to_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    TrackedWork,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
)
from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    _PENDING,
    _RUNNING,
    _COMPLETED,
    _STALE,
    _FAILED,
    _EMPTY,
    _to_store_naive,
    projection_state_is_current,
)

_UTC = ZoneInfo("UTC")


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_UTC)
    return value


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _aware(value).isoformat()


def _boundary_utc(value: datetime) -> datetime:
    """把 _resolve_period 返回的 naive 存储边界转为 aware UTC（比较 TIMESTAMPTZ）。"""
    return store_to_utc(value)


def _event_range_conditions(
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
    work_ids: list[int] | None = None,
) -> list:
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.business_at >= _boundary_utc(start_at),
        WorkCitationEvent.business_at < _boundary_utc(end_at),
    ]
    if platform_codes:
        conditions.append(WorkCitationEvent.platform_code.in_(platform_codes))
    if work_ids is not None:
        if not work_ids:
            return conditions + [WorkCitationEvent.id.is_(None)]
        conditions.append(WorkCitationEvent.work_id.in_(work_ids))
    return conditions


def get_projection_scope(
    db: Session,
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
) -> dict:
    """评估本次查询业务时间范围内可发布 Run 的投影状态与水位。

    范围覆盖「分析就绪 + 当前事实版本 + 未删除」的 Run（不按完整性过滤），
    这样完整性审计把 Run 从 passed 降级为 failed/stale 后，其 stale 状态仍能被
    水位识别，避免返回 empty/completed 且 has_stale_projection=false。
    """
    start_store = _to_store_naive(start_at)
    end_store = _to_store_naive(end_at)
    range_runs = db.execute(
        select(
            MonitorRun.id,
            MonitorRun.fact_integrity_status,
            MonitorRun.fact_schema_version,
            MonitorRun.fact_integrity_checked_at,
        )
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.completed_at.is_not(None),
            MonitorRun.completed_at >= start_store,
            MonitorRun.completed_at < end_store,
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        )
        .order_by(MonitorRun.completed_at, MonitorRun.id)
    ).all()
    if not range_runs:
        return {
            "status": "empty",
            "version": CURRENT_WORK_CITATION_PROJECTION_VERSION,
            "updated_at": None,
            "calculated_through": None,
            "has_stale_projection": False,
        }
    run_meta = {
        int(row[0]): {
            "integrity_status": row[1],
            "fact_schema_version": row[2],
            "fact_integrity_checked_at": row[3],
        }
        for row in range_runs
    }
    run_ids = list(run_meta.keys())
    passed_ids = {
        run_id
        for run_id, meta in run_meta.items()
        if meta["integrity_status"] == "passed"
    }
    states = db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id.in_(run_ids)
        )
    ).scalars().all()
    state_by_run = {state.run_id: state for state in states}

    # 项目当前时区；与投影快照不一致时按 stale 处理，禁止静默混用两种日桶
    current_timezone = db.scalar(
        select(MonitorProject.timezone).where(MonitorProject.id == project_id)
    )

    stale_run_ids: set[int] = set()
    pending_run_ids: set[int] = set()
    completed_processed: list[datetime] = []

    for state in state_by_run.values():
        meta = run_meta.get(state.run_id)
        if state.status in (_STALE, _FAILED):
            stale_run_ids.add(state.run_id)
        elif state.status == _COMPLETED:
            if not _completed_state_is_current(state, meta, current_timezone):
                # 旧投影（版本/来源事实版本/完整性时间/时区不一致）视为需重建
                stale_run_ids.add(state.run_id)
            elif meta is not None and meta["integrity_status"] != "passed":
                stale_run_ids.add(state.run_id)
            else:
                if state.processed_at is not None:
                    completed_processed.append(_aware(state.processed_at))
        elif state.status in (_PENDING, _RUNNING):
            pending_run_ids.add(state.run_id)

    # 可发布但无状态行的 Run 视为 pending（等待 Scheduler 补建）
    for run_id in passed_ids:
        if run_id not in state_by_run:
            pending_run_ids.add(run_id)

    has_stale = bool(stale_run_ids)
    if has_stale:
        status = _STALE
    elif pending_run_ids:
        status = _PENDING
    elif not passed_ids:
        status = _EMPTY
    else:
        status = _COMPLETED

    updated_at = max(completed_processed) if completed_processed else None

    # 连续完成水位：按 Run 顺序，遇到非当前 completed 或无状态即停止
    calculated_through = None
    for row in range_runs:
        run_id = int(row[0])
        state = state_by_run.get(run_id)
        if state is None or state.status != _COMPLETED:
            break
        meta = run_meta[run_id]
        if not _completed_state_is_current(state, meta, current_timezone):
            break
        if meta["integrity_status"] != "passed":
            break
        processed = _aware(state.processed_at) if state.processed_at else None
        if processed is None:
            break
        if calculated_through is None or processed > calculated_through:
            calculated_through = processed

    return {
        "status": status,
        "version": CURRENT_WORK_CITATION_PROJECTION_VERSION,
        "updated_at": updated_at,
        "calculated_through": calculated_through,
        "has_stale_projection": has_stale,
    }


def _completed_state_is_current(state, meta, current_timezone: str | None) -> bool:
    """completed 状态是否对应当前投影算法版本、来源事实版本与完整性水位。"""
    if meta is None:
        return False
    return projection_state_is_current(
        state,
        fact_schema_version=meta["fact_schema_version"],
        fact_integrity_checked_at=meta["fact_integrity_checked_at"],
        project_timezone=current_timezone,
    )


def serialize_projection_scope(scope: dict) -> dict:
    return {
        "projection_status": scope["status"],
        "projection_version": scope["version"],
        "projection_updated_at": (
            scope["updated_at"].isoformat() if scope["updated_at"] else None
        ),
        "calculated_through": (
            scope["calculated_through"].isoformat()
            if scope["calculated_through"]
            else None
        ),
        "has_stale_projection": scope["has_stale_projection"],
    }


def get_projected_summary(
    db: Session,
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
) -> dict:
    """投影读路径概览：事件/日表聚合。"""
    conditions = _event_range_conditions(
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
    )
    # 概览计数必须排除已软删除作品的残留事件（异步 purge 完成前的窗口）
    citation_count, cited_work_count, citing_prompt_count = db.execute(
        select(
            func.count(WorkCitationEvent.id),
            func.count(func.distinct(WorkCitationEvent.work_id)),
            func.count(func.distinct(WorkCitationEvent.prompt_id)),
        )
        .select_from(WorkCitationEvent)
        .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
        .where(*conditions, TrackedWork.is_deleted.is_(False))
    ).one()

    event_source_rows = db.execute(
        select(
            TrackedWork.normalized_domain,
            func.count(WorkCitationEvent.id),
            func.count(func.distinct(WorkCitationEvent.work_id)),
        )
        .select_from(WorkCitationEvent)
        .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
        .where(*conditions, TrackedWork.is_deleted.is_(False))
        .group_by(TrackedWork.normalized_domain)
    ).all()
    event_by_domain = {
        str(domain): (int(events), int(cited_works))
        for domain, events, cited_works in event_source_rows
    }

    work_conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
    ]
    ranked_source = (
        select(
            TrackedWork.normalized_domain.label("normalized_domain"),
            TrackedWork.source_name.label("source_name"),
            TrackedWork.source_type.label("source_type"),
            func.row_number()
            .over(
                partition_by=TrackedWork.normalized_domain,
                order_by=(
                    case(
                        (
                            and_(
                                TrackedWork.source_name.is_not(None),
                                TrackedWork.source_name
                                != TrackedWork.normalized_domain,
                            ),
                            0,
                        ),
                        else_=1,
                    ),
                    TrackedWork.last_checked_at.desc().nullslast(),
                    TrackedWork.id.asc(),
                ),
            )
            .label("row_no"),
        )
        .where(*work_conditions)
        .subquery()
    )
    inventory_rows = db.execute(
        select(
            TrackedWork.normalized_domain,
            ranked_source.c.source_name,
            ranked_source.c.source_type,
            func.count(TrackedWork.id),
        )
        .join(
            ranked_source,
            and_(
                ranked_source.c.normalized_domain == TrackedWork.normalized_domain,
                ranked_source.c.row_no == 1,
            ),
        )
        .where(*work_conditions)
        .group_by(
            TrackedWork.normalized_domain,
            ranked_source.c.source_name,
            ranked_source.c.source_type,
        )
    ).all()
    by_domain: dict[str, dict] = {}
    for domain, source_name, source_type, published_works in inventory_rows:
        display_type, display_type_label = resolve_display_source_type(source_type)
        domain_key = str(domain)
        domain_events, domain_cited_works = event_by_domain.get(domain_key, (0, 0))
        by_domain[domain_key] = {
            "source_name": source_name or domain_key,
            "normalized_domain": domain_key,
            "source_type": display_type,
            "source_type_label": display_type_label,
            "published_work_count": int(published_works),
            "cited_work_count": domain_cited_works,
            "citation_count": domain_events,
        }
    sources = sorted(
        by_domain.values(),
        key=lambda item: (
            -item["citation_count"],
            -item["cited_work_count"],
            -item["published_work_count"],
            item["normalized_domain"],
        ),
    )
    for rank_no, item in enumerate(sources, start=1):
        item["rank_no"] = rank_no
        item["source_domain"] = item["normalized_domain"]
        item["source_type_name"] = item["source_type_label"]

    return {
        "overview": {
            "cited_work_count": int(cited_work_count or 0),
            "citation_count": int(citation_count or 0),
            "citing_prompt_count": int(citing_prompt_count or 0),
        },
        "source_performance": sources,
    }


def load_projected_work_analytics(
    db: Session,
    works: list[TrackedWork],
    *,
    project_id: int,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
) -> dict[int, dict]:
    """投影读路径作品页批量统计：一次查询，不按作品逐行。"""
    work_ids = [work.id for work in works]
    summaries = {
        work_id: {
            "citation_count": 0,
            "citing_prompt_count": 0,
            "first_cited_at": None,
            "last_cited_at": None,
            "platforms": [],
            "citing_prompts_preview": [],
            "remaining_prompt_count": 0,
        }
        for work_id in work_ids
    }
    if not work_ids:
        return summaries
    conditions = _event_range_conditions(
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    aggregate_rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.count(func.distinct(WorkCitationEvent.prompt_id)).label(
                "citing_prompt_count"
            ),
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.max(WorkCitationEvent.business_at).label("last_cited_at"),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id)
    ).all()
    for row in aggregate_rows:
        summaries[int(row.work_id)].update(
            {
                "citation_count": int(row.citation_count),
                "citing_prompt_count": int(row.citing_prompt_count),
                "first_cited_at": _iso_utc(row.first_cited_at),
                "last_cited_at": _iso_utc(row.last_cited_at),
                "remaining_prompt_count": int(row.citing_prompt_count),
            }
        )

    platform_rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.platform_code,
            func.count(WorkCitationEvent.id).label("citation_count"),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.platform_code)
        .order_by(
            WorkCitationEvent.work_id,
            func.count().desc(),
            WorkCitationEvent.platform_code,
        )
    ).all()
    codes = {str(row.platform_code) for row in platform_rows}
    platform_map: dict[str, dict] = {}
    if codes:
        for platform in db.execute(
            select(AIPlatform).where(AIPlatform.platform_code.in_(codes))
        ).scalars():
            extra = platform.extra_config or {}
            platform_map[platform.platform_code] = {
                "platform_code": platform.platform_code,
                "platform_name": platform.platform_name,
                "base_platform": extra.get("base_platform") or platform.platform_code,
                "base_platform_label": extra.get("base_platform_label")
                or platform.platform_name,
                "endpoint_type": extra.get("endpoint_type"),
                "endpoint_label": extra.get("endpoint_label"),
                "logo_url": extra.get("logo_url"),
            }
    for code in codes - platform_map.keys():
        platform_map[code] = {
            "platform_code": code,
            "platform_name": code,
            "base_platform": code,
            "base_platform_label": code,
            "endpoint_type": None,
            "endpoint_label": None,
            "logo_url": None,
        }
    for row in platform_rows:
        work_id = int(row.work_id)
        code = str(row.platform_code)
        summaries[work_id]["platforms"].append(
            {**platform_map[code], "citation_count": int(row.citation_count)}
        )

    prompt_first = (
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.prompt_id,
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.prompt_id)
        .subquery()
    )
    ranked_prompts = (
        select(
            prompt_first.c.work_id,
            prompt_first.c.prompt_id,
            func.row_number()
            .over(
                partition_by=prompt_first.c.work_id,
                order_by=(prompt_first.c.first_cited_at, prompt_first.c.prompt_id),
            )
            .label("row_no"),
        )
        .subquery()
    )
    preview_rows = db.execute(
        select(ranked_prompts.c.work_id, ranked_prompts.c.prompt_id).where(
            ranked_prompts.c.row_no == 1
        )
    ).all()
    prompt_ids = {int(row.prompt_id) for row in preview_rows}
    prompt_map: dict[int, str] = {}
    if prompt_ids:
        prompt_map = {
            int(prompt_id): prompt_text
            for prompt_id, prompt_text in db.execute(
                select(Prompt.id, Prompt.prompt_text).where(Prompt.id.in_(prompt_ids))
            ).all()
        }
    for row in preview_rows:
        work_id = int(row.work_id)
        prompt_id = int(row.prompt_id)
        summaries[work_id]["citing_prompts_preview"] = [
            {"prompt_id": prompt_id, "prompt_text": prompt_map.get(prompt_id, "")}
        ]
        summaries[work_id]["remaining_prompt_count"] = max(
            0, summaries[work_id]["citing_prompt_count"] - 1
        )
    return summaries
