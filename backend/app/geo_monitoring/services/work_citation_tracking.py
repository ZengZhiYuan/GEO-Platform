"""作品引用追踪的写入、聚合与明细查询。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import logging
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import BusinessException
from app.core.config import get_settings
from app.core.timezone import from_store, now_store, to_store
from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.work_citation_schemas import (
    TrackedWorkBatchCreate,
    TrackedWorkCreateInput,
)
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.citation_urls import (
    LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
    build_citation_url_match_key,
)
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    list_tenant_filter,
    stamp_tenant_fields,
    stamp_updated_by,
)


_LINK_STATUS_LABELS = {
    "checking": "待检查",
    "unknown": "待检查",
    "normal": "正常",
    "invalid": "失效",
}
logger = logging.getLogger(__name__)
_DEFAULT_QUERY_PERIOD_DAYS = 7
_CREATE_RESPONSE_PERIOD_DAYS = 90


def _effective_link_status(work: TrackedWork) -> str:
    if work.link_status == "checking" and work.last_checked_at is None:
        return "normal"
    return work.link_status


def _link_status_condition(link_status: str) -> ColumnElement[bool]:
    if link_status == "normal":
        return or_(
            TrackedWork.link_status == "normal",
            and_(
                TrackedWork.link_status == "checking",
                TrackedWork.last_checked_at.is_(None),
            ),
        )
    return TrackedWork.link_status == link_status


@dataclass(frozen=True, slots=True)
class _CitationEvent:
    work_id: int
    observation_id: int
    run_id: int
    prompt_id: int
    platform_code: str
    collected_at: datetime


def _get_project(db: Session, project_id: int) -> MonitorProject:
    ensure_project_tenant_access(db, project_id)
    project = db.execute(
        select(MonitorProject).where(
            MonitorProject.id == project_id,
            MonitorProject.is_deleted.is_(False),
        )
    ).scalar_one()
    return project


def ensure_project_access(db: Session, project_id: int) -> None:
    """供无项目数据响应的入口复用轻量项目/租户校验。"""
    _get_project(db, project_id)


def _project_timezone(project: MonitorProject) -> ZoneInfo:
    try:
        return ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover - 项目时区由项目配置入口保证
        raise BusinessException("项目时区配置无效", code=50044) from exc


def _resolve_default_period(
    project: MonitorProject,
    *,
    days: int,
) -> tuple[datetime, datetime]:
    project_tz = _project_timezone(project)
    today = datetime.now(project_tz).date()
    start_at = datetime.combine(
        today - timedelta(days=days - 1), time.min, project_tz
    )
    end_at = datetime.combine(today + timedelta(days=1), time.min, project_tz)
    return to_store(start_at), to_store(end_at)


def _resolve_period(
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[datetime, datetime]:
    if (start_at is None) != (end_at is None):
        raise BusinessException("start_at 与 end_at 必须同时提供", code=422)
    if start_at is None or end_at is None:
        return _resolve_default_period(project, days=_DEFAULT_QUERY_PERIOD_DAYS)
    _project_timezone(project)
    if start_at.tzinfo is None or end_at.tzinfo is None:
        raise BusinessException("时间范围必须包含时区", code=422)
    if start_at >= end_at:
        raise BusinessException("end_at 必须晚于 start_at", code=422)
    if end_at - start_at > timedelta(days=366):
        raise BusinessException("查询时间范围不能超过 366 天", code=422)
    return to_store(start_at), to_store(end_at)


def _work_conditions(project_id: int) -> list:
    conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
    ]
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWork.tenant_id == tenant_id)
    return conditions


def _alias_conditions(project_id: int, *, work_id: int | None = None) -> list:
    conditions = [
        TrackedWorkUrlAlias.project_id == project_id,
        TrackedWorkUrlAlias.is_deleted.is_(False),
    ]
    if work_id is not None:
        conditions.append(TrackedWorkUrlAlias.work_id == work_id)
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWorkUrlAlias.tenant_id == tenant_id)
    return conditions


def _citation_alias_match_condition(
    alias_version,
    alias_hash,
    alias_normalized_url,
):
    """构造统一的哈希匹配与历史完整 URL 兜底条件。"""
    alias_prefix = (
        alias_normalized_url[:LEGACY_CITATION_URL_INDEX_PREFIX_CHARS]
        if isinstance(alias_normalized_url, str)
        else func.substr(
            alias_normalized_url,
            1,
            LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
        )
    )
    return or_(
        and_(
            ObservationCitation.url_match_version == alias_version,
            ObservationCitation.url_match_hash == alias_hash,
            ObservationCitation.normalized_url == alias_normalized_url,
        ),
        and_(
            ObservationCitation.url_match_version.is_(None),
            ObservationCitation.url_match_hash.is_(None),
            func.substr(
                ObservationCitation.normalized_url,
                1,
                LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
            )
            == alias_prefix,
            ObservationCitation.normalized_url == alias_normalized_url,
        ),
    )


def _eligible_observation_fact_conditions(
    project_id: int,
    *,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    run_id: int | None = None,
    require_citation: bool = True,
) -> list:
    """Build the shared deterministic fact gate for read and Run aggregates."""
    conditions = [
        Observation.project_id == project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        or_(
            and_(
                MonitorRun.workflow_mode == "full",
                MonitorRun.analysis_status.in_(("completed", "partial_success")),
                MonitorRun.fact_integrity_status == "passed",
            ),
            and_(
                MonitorRun.workflow_mode == "collection_only",
                MonitorRun.workflow_finalized_at.is_not(None),
                MonitorRun.analysis_status == "skipped",
                MonitorRun.fact_integrity_status.is_(None),
            ),
        ),
    ]
    if require_citation:
        conditions.append(ObservationCitation.is_citation.is_(True))
    if run_id is not None:
        conditions.extend(
            [
                Observation.run_id == run_id,
                MonitorRun.id == run_id,
            ]
        )
        return conditions
    if start_at is None or end_at is None:  # pragma: no cover - internal contract
        raise ValueError("date-range eligibility requires both boundaries")
    conditions.extend(
        [
            Observation.collected_at.is_not(None),
            Observation.collected_at >= start_at,
            Observation.collected_at < end_at,
        ]
    )
    return conditions


def _get_work(db: Session, project_id: int, work_id: int) -> TrackedWork:
    work = db.execute(
        select(TrackedWork).where(
            TrackedWork.id == work_id,
            *_work_conditions(project_id),
        )
    ).scalar_one_or_none()
    if work is None:
        raise BusinessException("追踪作品不存在", code=40400)
    return work


def create_works_batch(
    db: Session,
    project_id: int,
    payload: TrackedWorkBatchCreate,
) -> dict:
    """手工接口入口；1～100 条限制由请求 Schema 保证。"""
    return create_works(db, project_id, payload.items)


def create_works(
    db: Session,
    project_id: int,
    items: list[TrackedWorkCreateInput],
) -> dict:
    """原子批量新增作品；任意一行非法或重复则整批不写入。"""
    project = _get_project(db, project_id)
    prepared: list[tuple[str, str, object, str]] = []
    seen: set[tuple[int, str, str]] = set()

    def row_error(
        row_no: int,
        *,
        field: str,
        reason: str,
        message: str,
        code: int,
        status_code: int = 200,
    ) -> BusinessException:
        return BusinessException(
            "作品批次校验失败",
            code=code,
            status_code=status_code,
            data={
                "errors": [
                    {
                        "row_no": row_no,
                        "field": field,
                        "reason": reason,
                        "message": message,
                    }
                ]
            },
        )

    for index, item in enumerate(items, start=1):
        key = build_citation_url_match_key(item.url)
        if key is None:
            raise row_error(
                index,
                field="url",
                reason="invalid_url",
                message="作品链接无效",
                code=42215,
            )
        dedupe_key = (key.version, key.sha256, key.normalized_url)
        if dedupe_key in seen:
            raise row_error(
                index,
                field="url",
                reason="duplicate_in_batch",
                message="作品链接在本批次内重复",
                code=40944,
                status_code=409,
            )
        seen.add(dedupe_key)
        hostname = urlsplit(key.normalized_url).hostname
        if not hostname:
            raise row_error(
                index,
                field="url",
                reason="invalid_url",
                message="作品链接无效",
                code=42215,
            )
        prepared.append((item.title, item.url, key, hostname.lower()))

    hashes = [entry[2].sha256 for entry in prepared]
    existing_keys = {
        (int(version), str(digest), str(normalized_url))
        for version, digest, normalized_url in db.execute(
            select(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ).where(
                TrackedWorkUrlAlias.project_id == project_id,
                TrackedWorkUrlAlias.is_deleted.is_(False),
                TrackedWorkUrlAlias.url_match_hash.in_(hashes),
            )
        ).all()
    }
    if existing_keys:
        duplicate_index = next(
            index
            for index, entry in enumerate(prepared, start=1)
            if (
                entry[2].version,
                entry[2].sha256,
                entry[2].normalized_url,
            )
            in existing_keys
        )
        raise row_error(
            duplicate_index,
            field="url",
            reason="duplicate_in_project",
            message="作品链接已在当前项目追踪",
            code=40944,
            status_code=409,
        )

    created: list[TrackedWork] = []
    created_items: list[dict] = []
    discovered_at = now_store()
    try:
        for title, url, key, domain in prepared:
            work = TrackedWork(
                project_id=project_id,
                title=title,
                source_url=url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain=domain,
                source_name=domain,
                source_type="other",
                link_status="normal",
            )
            stamp_tenant_fields(work)
            db.add(work)
            db.flush()
            alias = TrackedWorkUrlAlias(
                project_id=project_id,
                work_id=work.id,
                alias_type="submitted",
                url=url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                discovered_at=discovered_at,
            )
            stamp_tenant_fields(alias)
            db.add(alias)
            created.append(work)
        db.flush()
        period_start, period_end = _resolve_default_period(
            project,
            days=_CREATE_RESPONSE_PERIOD_DAYS,
        )
        summaries = _load_work_analytics(
            db,
            created,
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            platform_codes=None,
        )
        created_items = [
            {
                **_serialize_work_base(work),
                "row_no": row_no,
                "work_id": work.id,
                "citation_summary": summaries[work.id],
            }
            for row_no, work in enumerate(created, start=1)
        ]
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise row_error(
            1,
            field="url",
            reason="duplicate_concurrent",
            message="作品链接已由并发请求添加，请刷新列表",
            code=40944,
            status_code=409,
        ) from exc
    except Exception:
        db.rollback()
        raise

    link_check_queued = False
    runtime_settings = get_settings()
    if (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        from app.worker.actors.work_tracking import check_tracked_work_link

        try:
            for work in created:
                check_tracked_work_link.send(work.id)
            link_check_queued = True
        except Exception:
            # 数据已提交；由 scheduler 补偿扫描 checking 作品，避免客户端重试造成重复。
            logger.exception("failed to enqueue tracked work link checks")
    return {
        "created_count": len(created),
        "items": created_items,
        "link_check_queued": link_check_queued,
    }


def _eligible_event_select(
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
    work_ids: list[int] | None = None,
):
    conditions = [
        *_alias_conditions(project_id),
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
        TrackedWork.tenant_id.is_not_distinct_from(TrackedWorkUrlAlias.tenant_id),
        *_eligible_observation_fact_conditions(
            project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    ]
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWork.tenant_id == tenant_id)
    if platform_codes:
        conditions.append(Observation.platform_code.in_(platform_codes))
    if work_ids is not None:
        if not work_ids:
            return None
        conditions.append(TrackedWorkUrlAlias.work_id.in_(work_ids))
    return (
        select(
            TrackedWorkUrlAlias.work_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            Observation.collected_at,
        )
        .join(TrackedWork, TrackedWork.id == TrackedWorkUrlAlias.work_id)
        .join(
            ObservationCitation,
            _citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*conditions)
        .distinct()
    )


def compute_run_citation_snapshot(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    tenant_id: int | None,
    inventory_evaluated_at: datetime,
) -> dict[str, int]:
    """Aggregate one Run against the work inventory visible at claim time.

    The inventory total and all matched-event counts are scalar aggregates in
    one SQL statement, so a single database visibility point supplies the
    entire published snapshot.
    """
    work_conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.tenant_id.is_not_distinct_from(tenant_id),
        TrackedWork.created_at <= inventory_evaluated_at,
        or_(
            TrackedWork.is_deleted.is_(False),
            TrackedWork.deleted_at > inventory_evaluated_at,
        ),
    ]
    alias_conditions = [
        TrackedWorkUrlAlias.project_id == project_id,
        TrackedWorkUrlAlias.tenant_id.is_not_distinct_from(tenant_id),
        TrackedWorkUrlAlias.discovered_at <= inventory_evaluated_at,
        or_(
            TrackedWorkUrlAlias.is_deleted.is_(False),
            TrackedWorkUrlAlias.deleted_at > inventory_evaluated_at,
        ),
    ]
    inventory = (
        select(
            TrackedWork.id.label("work_id"),
            TrackedWork.tenant_id.label("tenant_id"),
        )
        .where(*work_conditions)
        .cte("run_tracking_inventory")
    )
    events = (
        select(
            inventory.c.work_id,
            Observation.id.label("observation_id"),
            Observation.prompt_id.label("prompt_id"),
        )
        .select_from(inventory)
        .join(
            TrackedWorkUrlAlias,
            and_(
                TrackedWorkUrlAlias.work_id == inventory.c.work_id,
                TrackedWorkUrlAlias.tenant_id.is_not_distinct_from(
                    inventory.c.tenant_id
                ),
            ),
        )
        .join(
            ObservationCitation,
            _citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            *alias_conditions,
            *_eligible_observation_fact_conditions(
                project_id,
                run_id=run_id,
            ),
            MonitorRun.tenant_id.is_not_distinct_from(tenant_id),
        )
        .distinct()
        .cte("run_tracking_events")
    )
    tracked_work_count, citation_count, cited_work_count, citing_prompt_count = (
        db.execute(
            select(
                select(func.count()).select_from(inventory).scalar_subquery(),
                func.count(events.c.observation_id),
                func.count(func.distinct(events.c.work_id)),
                func.count(func.distinct(events.c.prompt_id)),
            ).select_from(events)
        ).one()
    )
    return {
        "tracked_work_count": int(tracked_work_count or 0),
        "cited_work_count": int(cited_work_count or 0),
        "citation_count": int(citation_count or 0),
        "citing_prompt_count": int(citing_prompt_count or 0),
    }


def _eligible_events(
    db: Session,
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
    work_ids: list[int] | None = None,
    limit: int | None = None,
) -> list[_CitationEvent]:
    statement = _eligible_event_select(
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if statement is None:
        return []
    if limit is not None:
        statement = statement.limit(limit)
    rows = db.execute(statement).all()
    return [
        _CitationEvent(
            work_id=int(row[0]),
            observation_id=int(row[1]),
            run_id=int(row[2]),
            prompt_id=int(row[3]),
            platform_code=str(row[4]),
            collected_at=row[5],
        )
        for row in rows
    ]


def _platform_map(db: Session, codes: set[str]) -> dict[str, dict]:
    if not codes:
        return {}
    platforms = (
        db.execute(select(AIPlatform).where(AIPlatform.platform_code.in_(codes)))
        .scalars()
        .all()
    )
    result: dict[str, dict] = {}
    for platform in platforms:
        extra = platform.extra_config or {}
        result[platform.platform_code] = {
            "platform_code": platform.platform_code,
            "platform_name": platform.platform_name,
            "base_platform": extra.get("base_platform") or platform.platform_code,
            "base_platform_label": extra.get("base_platform_label")
            or platform.platform_name,
            "endpoint_type": extra.get("endpoint_type"),
            "endpoint_label": extra.get("endpoint_label"),
            "logo_url": extra.get("logo_url"),
        }
    for code in codes - result.keys():
        result[code] = {
            "platform_code": code,
            "platform_name": code,
            "base_platform": code,
            "base_platform_label": code,
            "endpoint_type": None,
            "endpoint_label": None,
            "logo_url": None,
        }
    return result


def _prompt_map(db: Session, prompt_ids: set[int]) -> dict[int, str]:
    if not prompt_ids:
        return {}
    return {
        int(prompt_id): prompt_text
        for prompt_id, prompt_text in db.execute(
            select(Prompt.id, Prompt.prompt_text).where(Prompt.id.in_(prompt_ids))
        ).all()
    }


def _iso(value: datetime | None) -> str | None:
    return from_store(value).isoformat() if value is not None else None


def _serialize_work_base(work: TrackedWork) -> dict:
    source_type, source_type_label = resolve_display_source_type(work.source_type)
    link_status = _effective_link_status(work)
    source = {
        "domain": work.normalized_domain,
        "name": work.source_name or work.normalized_domain,
        "type": source_type,
        "type_name": source_type_label,
    }
    return {
        "id": work.id,
        "title": work.title,
        "source_url": work.source_url,
        "normalized_url": work.normalized_url,
        "normalized_domain": work.normalized_domain,
        "source_name": work.source_name or work.normalized_domain,
        "source_type": source_type,
        "source_type_label": source_type_label,
        "source": source,
        "published_at": _iso(work.published_at),
        "published_at_source": work.published_at_source,
        "link_status": link_status,
        "link_status_label": _LINK_STATUS_LABELS.get(link_status, link_status),
        "last_http_status": work.last_http_status,
        "last_checked_at": _iso(work.last_checked_at),
        "created_at": _iso(work.created_at),
    }


def _load_work_analytics(
    db: Session,
    works: list[TrackedWork],
    *,
    project_id: int,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
) -> dict[int, dict]:
    work_ids = [work.id for work in works]
    summaries = {
        work_id: {
            "is_cited": False,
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
    statement = _eligible_event_select(
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if statement is None:
        return summaries
    event_cte = statement.cte("work_analytics_eligible_events")

    aggregate_rows = db.execute(
        select(
            event_cte.c.work_id,
            func.count().label("citation_count"),
            func.count(func.distinct(event_cte.c.prompt_id)).label(
                "citing_prompt_count"
            ),
            func.min(event_cte.c.collected_at).label("first_cited_at"),
            func.max(event_cte.c.collected_at).label("last_cited_at"),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id)
    ).all()
    for row in aggregate_rows:
        work_id = int(row.work_id)
        summaries[work_id].update(
            {
                "is_cited": int(row.citation_count) > 0,
                "citation_count": int(row.citation_count),
                "citing_prompt_count": int(row.citing_prompt_count),
                "first_cited_at": _iso(row.first_cited_at),
                "last_cited_at": _iso(row.last_cited_at),
                "remaining_prompt_count": int(row.citing_prompt_count),
            }
        )

    platform_rows = db.execute(
        select(
            event_cte.c.work_id,
            event_cte.c.platform_code,
            func.count().label("citation_count"),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id, event_cte.c.platform_code)
        .order_by(
            event_cte.c.work_id,
            func.count().desc(),
            event_cte.c.platform_code,
        )
    ).all()
    platforms = _platform_map(db, {str(row.platform_code) for row in platform_rows})
    for row in platform_rows:
        work_id = int(row.work_id)
        code = str(row.platform_code)
        summaries[work_id]["platforms"].append(
            {**platforms[code], "citation_count": int(row.citation_count)}
        )

    prompt_first = (
        select(
            event_cte.c.work_id,
            event_cte.c.prompt_id,
            func.min(event_cte.c.collected_at).label("first_cited_at"),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id, event_cte.c.prompt_id)
        .subquery()
    )
    ranked_prompts = select(
        prompt_first.c.work_id,
        prompt_first.c.prompt_id,
        func.row_number()
        .over(
            partition_by=prompt_first.c.work_id,
            order_by=(
                prompt_first.c.first_cited_at,
                prompt_first.c.prompt_id,
            ),
        )
        .label("row_no"),
    ).subquery()
    preview_rows = db.execute(
        select(ranked_prompts.c.work_id, ranked_prompts.c.prompt_id)
        .where(ranked_prompts.c.row_no == 1)
        .order_by(ranked_prompts.c.work_id)
    ).all()
    prompts = _prompt_map(db, {int(row.prompt_id) for row in preview_rows})
    for row in preview_rows:
        work_id = int(row.work_id)
        prompt_id = int(row.prompt_id)
        summaries[work_id]["citing_prompts_preview"] = [
            {
                "prompt_id": prompt_id,
                "prompt_text": prompts.get(prompt_id, ""),
            }
        ]
        summaries[work_id]["remaining_prompt_count"] = max(
            0, summaries[work_id]["citing_prompt_count"] - 1
        )
    return summaries


def get_summary(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
) -> dict:
    project = _get_project(db, project_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    work_conditions = _work_conditions(project_id)
    tracked_work_count = int(
        db.scalar(select(func.count()).select_from(TrackedWork).where(*work_conditions))
        or 0
    )
    event_statement = _eligible_event_select(
        project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
    )
    if event_statement is None:  # pragma: no cover - 未限定 work_ids
        raise AssertionError("eligible event statement unexpectedly empty")
    event_cte = event_statement.cte("summary_eligible_events")
    citation_count, cited_work_count, citing_prompt_count = db.execute(
        select(
            func.count(),
            func.count(func.distinct(event_cte.c.work_id)),
            func.count(func.distinct(event_cte.c.prompt_id)),
        ).select_from(event_cte)
    ).one()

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
    event_source_rows = db.execute(
        select(
            TrackedWork.normalized_domain,
            func.count(),
            func.count(func.distinct(event_cte.c.work_id)),
        )
        .select_from(event_cte)
        .join(TrackedWork, TrackedWork.id == event_cte.c.work_id)
        .group_by(TrackedWork.normalized_domain)
    ).all()
    event_by_domain = {
        str(domain): (int(events), int(cited_works))
        for domain, events, cited_works in event_source_rows
    }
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

    scope_conditions = _eligible_observation_fact_conditions(
        project_id,
        start_at=period_start,
        end_at=period_end,
        require_citation=False,
    )
    if platform_codes:
        scope_conditions.append(Observation.platform_code.in_(platform_codes))
    eligible_observation_count, eligible_run_count, latest_collected = db.execute(
        select(
            func.count(Observation.id),
            func.count(func.distinct(Observation.run_id)),
            func.max(Observation.collected_at),
        )
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*scope_conditions)
    ).one()
    fact_schema_versions = list(
        db.execute(
            select(MonitorRun.fact_schema_version)
            .join(Observation, Observation.run_id == MonitorRun.id)
            .where(*scope_conditions)
            .distinct()
            .order_by(MonitorRun.fact_schema_version)
        ).scalars()
    )
    return {
        "period": {"start_at": _iso(period_start), "end_at": _iso(period_end)},
        "data_scope": {
            "timezone": project.timezone,
            "start_at": _iso(period_start),
            "end_at": _iso(period_end),
            "platform_codes": platform_codes or [],
            "eligible_run_count": int(eligible_run_count or 0),
            "eligible_observation_count": int(eligible_observation_count or 0),
            "fact_schema_versions": [int(value) for value in fact_schema_versions],
            "has_observation_data": bool(eligible_observation_count),
            "has_citation_data": bool(citation_count),
            "latest_collected_at": _iso(latest_collected),
        },
        "overview": {
            "tracked_work_count": tracked_work_count,
            "cited_work_count": int(cited_work_count or 0),
            "citation_count": int(citation_count or 0),
            "citing_prompt_count": int(citing_prompt_count or 0),
        },
        "source_performance": sources,
    }


def list_works(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    keyword: str | None,
    source_name: str | None,
    link_status: str | None,
    sort_by: str,
    sort_order: str,
    page: int,
    page_size: int,
) -> tuple[list[dict], int]:
    project = _get_project(db, project_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    conditions = _work_conditions(project_id)
    if keyword and keyword.strip():
        term = f"%{keyword.strip()}%"
        conditions.append(TrackedWork.title.ilike(term))
    if source_name and source_name.strip():
        term = f"%{source_name.strip()}%"
        conditions.append(
            or_(
                TrackedWork.source_name.ilike(term),
                TrackedWork.normalized_domain.ilike(term),
            )
        )
    if link_status:
        conditions.append(_link_status_condition(link_status))
    total = int(
        db.scalar(select(func.count()).select_from(TrackedWork).where(*conditions)) or 0
    )
    reverse = sort_order == "desc"
    if sort_by == "first_cited_at":
        event_statement = _eligible_event_select(
            project_id,
            start_at=period_start,
            end_at=period_end,
            platform_codes=platform_codes,
        )
        if event_statement is None:  # pragma: no cover - 未限定 work_ids
            raise AssertionError("eligible event statement unexpectedly empty")
        event_cte = event_statement.cte("work_list_eligible_events")
        first_cited = (
            select(
                event_cte.c.work_id,
                func.min(event_cte.c.collected_at).label("first_cited_at"),
            )
            .group_by(event_cte.c.work_id)
            .subquery()
        )
        cited_order = (
            first_cited.c.first_cited_at.desc().nullslast()
            if reverse
            else first_cited.c.first_cited_at.asc().nullslast()
        )
        work_statement = (
            select(TrackedWork)
            .outerjoin(first_cited, first_cited.c.work_id == TrackedWork.id)
            .where(*conditions)
            .order_by(cited_order, TrackedWork.id.desc() if reverse else TrackedWork.id)
        )
    else:
        work_statement = (
            select(TrackedWork)
            .where(*conditions)
            .order_by(
                TrackedWork.created_at.desc() if reverse else TrackedWork.created_at,
                TrackedWork.id.desc() if reverse else TrackedWork.id,
            )
        )
    works = list(
        db.execute(
            work_statement.offset((page - 1) * page_size).limit(page_size)
        ).scalars()
    )
    summaries = _load_work_analytics(
        db,
        works,
        project_id=project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
    )
    items: list[dict] = []
    for work in works:
        item = _serialize_work_base(work)
        item["citation_summary"] = summaries[work.id]
        items.append(item)
    return items, total


def get_work_detail(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
) -> dict:
    project = _get_project(db, project_id)
    work = _get_work(db, project_id, work_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    summaries = _load_work_analytics(
        db,
        [work],
        project_id=project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
    )
    aliases = (
        db.execute(
            select(TrackedWorkUrlAlias)
            .where(
                *_alias_conditions(project_id, work_id=work.id),
            )
            .order_by(TrackedWorkUrlAlias.id)
        )
        .scalars()
        .all()
    )
    data = _serialize_work_base(work)
    data.update(
        {
            "resolved_url": work.resolved_url,
            "canonical_url": work.canonical_url,
            "check_error_code": work.check_error_code,
            "aliases": [
                {
                    "id": alias.id,
                    "alias_type": alias.alias_type,
                    "url": alias.url,
                    "normalized_url": alias.normalized_url,
                    "discovered_at": _iso(alias.discovered_at),
                }
                for alias in aliases
            ],
            "citation_summary": summaries[work.id],
        }
    )
    return data


def list_work_citations(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    page: int,
    page_size: int,
) -> tuple[list[dict], int]:
    project = _get_project(db, project_id)
    _get_work(db, project_id, work_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    event_statement = _eligible_event_select(
        project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
        work_ids=[work_id],
    )
    if event_statement is None:  # pragma: no cover - work_id 始终非空
        return [], 0
    event_subquery = event_statement.subquery()
    total = int(db.scalar(select(func.count()).select_from(event_subquery)) or 0)
    rows = db.execute(
        select(event_subquery)
        .order_by(
            event_subquery.c.collected_at.desc(),
            event_subquery.c.id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    events = [
        _CitationEvent(
            work_id=int(row.work_id),
            observation_id=int(row.id),
            run_id=int(row.run_id),
            prompt_id=int(row.prompt_id),
            platform_code=str(row.platform_code),
            collected_at=row.collected_at,
        )
        for row in rows
    ]
    prompts = _prompt_map(db, {event.prompt_id for event in events})
    platforms = _platform_map(db, {event.platform_code for event in events})
    observation_ids = {event.observation_id for event in events}

    matched_by_observation: dict[int, list[dict]] = defaultdict(list)
    if observation_ids:
        alias_keys = db.execute(
            select(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
                TrackedWorkUrlAlias.alias_type,
            ).where(
                *_alias_conditions(project_id, work_id=work_id),
            )
        ).all()
        key_conditions = [
            _citation_alias_match_condition(
                version,
                digest,
                normalized_url,
            )
            for version, digest, normalized_url, _alias_type in alias_keys
        ]
        alias_type_by_key = {
            (version, digest, normalized_url): alias_type
            for version, digest, normalized_url, alias_type in alias_keys
        }
        legacy_alias_type_by_url = {
            normalized_url: alias_type
            for _version, _digest, normalized_url, alias_type in alias_keys
        }
        if key_conditions:
            citations = (
                db.execute(
                    select(ObservationCitation)
                    .where(
                        ObservationCitation.observation_id.in_(observation_ids),
                        ObservationCitation.is_citation.is_(True),
                        or_(*key_conditions),
                    )
                    .order_by(
                        ObservationCitation.observation_id,
                        ObservationCitation.citation_no,
                    )
                )
                .scalars()
                .all()
            )
            for citation in citations:
                matched_by_observation[citation.observation_id].append(
                    {
                        "citation_id": citation.id,
                        "citation_no": citation.citation_no,
                        "title": citation.title,
                        "url": citation.url,
                        "site_name": citation.site_name,
                        "quoted_text": citation.quoted_text,
                        "matched_alias_type": (
                            legacy_alias_type_by_url.get(
                                citation.normalized_url, "submitted"
                            )
                            if citation.url_match_version is None
                            and citation.url_match_hash is None
                            else alias_type_by_key.get(
                                (
                                    citation.url_match_version,
                                    citation.url_match_hash,
                                    citation.normalized_url,
                                ),
                                "submitted",
                            )
                        ),
                    }
                )

    brands_by_observation: dict[int, list[dict]] = defaultdict(list)
    if observation_ids:
        brand_rows = db.execute(
            select(
                ObservationBrand.observation_id,
                RunBrandScope.display_name_snapshot,
                RunBrandScope.brand_role,
                RunBrandScope.brand_identity_id,
                ObservationBrand.rank_no,
                ObservationBrand.first_position,
            )
            .join(
                RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id
            )
            .where(
                ObservationBrand.observation_id.in_(observation_ids),
                ObservationBrand.is_mentioned.is_(True),
            )
            .order_by(
                ObservationBrand.observation_id,
                case((RunBrandScope.brand_role == "target", 0), else_=1),
                ObservationBrand.rank_no.asc().nulls_last(),
                ObservationBrand.first_position.asc().nulls_last(),
                RunBrandScope.display_name_snapshot,
                RunBrandScope.id,
            )
        ).all()
        for (
            observation_id,
            brand_name,
            brand_role,
            brand_identity_id,
            rank_no,
            _first_position,
        ) in brand_rows:
            brands_by_observation[int(observation_id)].append(
                {
                    "brand_identity_id": brand_identity_id,
                    "brand_name": brand_name,
                    "brand_role": brand_role,
                    "rank_no": rank_no,
                }
            )

    items = [
        {
            "observation_id": event.observation_id,
            "answer_id": event.observation_id,
            "run_id": event.run_id,
            "prompt_id": event.prompt_id,
            "prompt_text": prompts.get(event.prompt_id, ""),
            "platform": platforms[event.platform_code],
            "collected_at": _iso(event.collected_at),
            "matched_citations": matched_by_observation.get(event.observation_id, []),
            "mentioned_brands": brands_by_observation.get(event.observation_id, []),
        }
        for event in events
    ]
    return items, total


def get_export_citation_rows(
    db: Session,
    project_id: int,
    *,
    work_ids: list[int],
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    max_events: int,
) -> list[dict]:
    """批量加载导出事件，查询次数不随作品数量增长。"""
    project = _get_project(db, project_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    event_statement = _eligible_event_select(
        project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if event_statement is None:
        return []
    event_subquery = event_statement.subquery()
    event_count = int(db.scalar(select(func.count()).select_from(event_subquery)) or 0)
    if event_count > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    events = _eligible_events(
        db,
        project_id,
        start_at=period_start,
        end_at=period_end,
        platform_codes=platform_codes,
        work_ids=work_ids,
        limit=max_events + 1,
    )
    if len(events) > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    prompts = _prompt_map(db, {event.prompt_id for event in events})
    platforms = _platform_map(db, {event.platform_code for event in events})
    event_keys = {(event.work_id, event.observation_id) for event in events}
    matches: dict[tuple[int, int], list[tuple[str, str, str]]] = defaultdict(list)
    brands_by_observation: dict[int, list[str]] = defaultdict(list)
    if event_keys:
        observation_ids = {event.observation_id for event in events}
        rows = db.execute(
            select(
                TrackedWorkUrlAlias.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.url,
                ObservationCitation.title,
                ObservationCitation.quoted_text,
            )
            .join(
                ObservationCitation,
                _citation_alias_match_condition(
                    TrackedWorkUrlAlias.url_match_version,
                    TrackedWorkUrlAlias.url_match_hash,
                    TrackedWorkUrlAlias.normalized_url,
                ),
            )
            .where(
                *_alias_conditions(project_id),
                TrackedWorkUrlAlias.work_id.in_(work_ids),
                ObservationCitation.observation_id.in_(observation_ids),
                ObservationCitation.is_citation.is_(True),
            )
            .order_by(
                TrackedWorkUrlAlias.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.citation_no,
            )
        ).all()
        for work_id, observation_id, url, title, quoted_text in rows:
            key = (int(work_id), int(observation_id))
            if key in event_keys:
                matches[key].append((url or "", title or "", quoted_text or ""))
        brand_rows = db.execute(
            select(
                ObservationBrand.observation_id,
                RunBrandScope.display_name_snapshot,
            )
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(
                ObservationBrand.observation_id.in_(observation_ids),
                ObservationBrand.is_mentioned.is_(True),
            )
            .order_by(
                ObservationBrand.observation_id,
                case((RunBrandScope.brand_role == "target", 0), else_=1),
                ObservationBrand.rank_no.asc().nulls_last(),
                ObservationBrand.first_position.asc().nulls_last(),
                RunBrandScope.display_name_snapshot,
                RunBrandScope.id,
            )
        ).all()
        for observation_id, brand_name in brand_rows:
            brands_by_observation[int(observation_id)].append(str(brand_name))
    events.sort(key=lambda item: (item.collected_at, item.observation_id), reverse=True)
    return [
        {
            "work_id": event.work_id,
            "answer_id": event.observation_id,
            "collected_at": _iso(event.collected_at),
            "prompt_text": prompts.get(event.prompt_id, ""),
            "platform_name": platforms[event.platform_code]["base_platform_label"],
            "matched_urls": [
                item[0]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "quoted_texts": [
                item[2]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "citation_titles": [
                item[1]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "mentioned_brand_names": brands_by_observation.get(
                event.observation_id, []
            ),
        }
        for event in events
    ]


def delete_work(db: Session, project_id: int, work_id: int) -> None:
    _get_project(db, project_id)
    work = _get_work(db, project_id, work_id)
    deleted_at = now_store()
    work.is_deleted = True
    work.deleted_at = deleted_at
    stamp_updated_by(work)
    aliases = (
        db.execute(
            select(TrackedWorkUrlAlias).where(
                *_alias_conditions(project_id, work_id=work.id),
            )
        )
        .scalars()
        .all()
    )
    for alias in aliases:
        alias.is_deleted = True
        alias.deleted_at = deleted_at
        stamp_updated_by(alias)
    db.commit()
