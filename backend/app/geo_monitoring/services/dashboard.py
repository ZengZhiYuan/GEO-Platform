"""项目看板汇总：总体指标与分平台指标统计。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import AIPlatform, Brand, MonitorRun
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_UNRECOVERABLE_HISTORY_CODE = 40930

_OVERVIEW_RECENT_QUESTIONS_LIMIT = 5
_OVERVIEW_SOURCE_PREVIEW_LIMIT = 5

# 趋势查询的平台聚合范围。
PLATFORM_SCOPE_PER_PLATFORM = "per_platform"
PLATFORM_SCOPE_OVERALL = "overall"
_PLATFORM_SCOPE_VALUES = frozenset(
    {PLATFORM_SCOPE_PER_PLATFORM, PLATFORM_SCOPE_OVERALL}
)
# 整数序数序列化为 6 位小数，对齐 metric_value 列精度（Numeric(18, 6)）。
_PRECOMPUTED_VALUE_QUANT = Decimal("0.000001")



def _validate_trend_brand_scope(
    db: Session,
    project_id: int,
    brand_id: int | None,
    brand_ids: list[int] | None,
) -> None:
    """校验品牌维度参数：brand_id 与 brand_ids 互斥，且 brand_ids 必须属于当前项目。"""
    if brand_id is not None and brand_ids:
        raise BusinessException(
            code=40062,
            message="brand_id 与 brand_ids 不能同时传入",
        )
    if not brand_ids:
        return
    owned = set(
        db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id,
                Brand.id.in_(brand_ids),
                Brand.is_deleted.is_(False),
            )
        ).scalars().all()
    )
    missing = set(brand_ids) - owned
    if missing:
        raise BusinessException(
            code=40063,
            message="品牌不存在或不属于当前项目",
        )




def build_project_trends(
    db: Session,
    project_id: int,
    *,
    metric_code: str,
    platform_code: str | None,
    platform_codes: list[str] | None,
    brand_id: int | None,
    brand_ids: list[int] | None,
    platform_scope: str,
    start_at: datetime | None,
    end_at: datetime | None,
    page: int,
    page_size: int,
    prompt_ids: Collection[int] | None = None,
) -> dict[str, Any]:
    """按指标、平台范围、品牌维度和时间范围查询趋势（Observation + Metric Engine）。"""
    from app.geo_monitoring.services.observation_readers import (
        build_trends_from_observations,
    )

    if platform_scope not in _PLATFORM_SCOPE_VALUES:
        raise BusinessException(code=422, message="platform_scope 取值非法")
    if platform_scope == PLATFORM_SCOPE_OVERALL and platform_code:
        raise BusinessException(
            code=40061,
            message="platform_scope=overall 时不能同时指定 platform_code",
        )
    if platform_code and platform_codes:
        raise BusinessException(
            code=40065,
            message="platform_code 与 platform_codes 不能同时传入",
        )
    _validate_trend_brand_scope(db, project_id, brand_id, brand_ids)
    return build_trends_from_observations(
        db,
        project_id=project_id,
        metric_code=metric_code,
        platform_code=platform_code,
        platform_codes=platform_codes,
        brand_id=brand_id,
        brand_ids=brand_ids,
        platform_scope=platform_scope,  # type: ignore[arg-type]
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        page=page,
        page_size=page_size,
    )



_RUN_TERMINAL = frozenset({"completed", "partial_success", "failed", "cancelled"})
_ANALYZED = frozenset({"completed", "partial_success"})


def _decimal_str(value: Decimal | None, *, quant: Decimal | None = None) -> str:
    if value is None:
        return "0"
    if quant is not None:
        return str(value.quantize(quant))
    return str(value)













def _run_summary(run: MonitorRun) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "run_no": run.run_no,
        "status": run.status,
        "collection_status": run.collection_status,
        "analysis_status": run.analysis_status,
        "platform_codes": list(run.platform_codes or []),
        "valid_answer_count": run.valid_answer_count,
        "data_completeness_rate": str(run.data_completeness_rate),
        "total_tasks": run.total_tasks,
        "succeeded_tasks": run.succeeded_tasks,
        "failed_tasks": run.failed_tasks,
        "cancelled_tasks": run.cancelled_tasks,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
    }


def _load_platform_catalog(db: Session, platform_codes: list[str]) -> dict[str, str]:
    if not platform_codes:
        return {}
    rows = list(
        db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code.in_(platform_codes),
                AIPlatform.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    from app.geo_monitoring.services.metadata import (
        _BASE_PLATFORM_LABELS,
        _resolve_base_platform,
    )

    return {
        row.platform_code: _BASE_PLATFORM_LABELS.get(
            _resolve_base_platform(row), row.platform_name
        )
        for row in rows
    }


def _load_collection_stats(db: Session, run_id: int) -> dict[str, dict[str, int]]:
    rows = list(
        db.execute(
            select(
                Observation.platform_code,
                Observation.status,
                func.count().label("count"),
            )
            .where(
                Observation.run_id == run_id,
            )
            .group_by(Observation.platform_code, Observation.status)
        ).all()
    )
    stats: dict[str, dict[str, int]] = {}
    for platform_code, status, count in rows:
        bucket = stats.setdefault(
            platform_code,
            {
                "total_tasks": 0,
                "succeeded_tasks": 0,
                "failed_tasks": 0,
                "cancelled_tasks": 0,
            },
        )
        bucket["total_tasks"] += int(count)
        if status == "success":
            bucket["succeeded_tasks"] += int(count)
        elif status == "failed":
            bucket["failed_tasks"] += int(count)
        elif status == "cancelled":
            bucket["cancelled_tasks"] += int(count)
    return stats




def _select_latest_run(db: Session, project_id: int) -> MonitorRun | None:
    analyzed = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.analysis_status.in_(_ANALYZED),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if analyzed is not None:
        return analyzed

    return db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(_RUN_TERMINAL),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def build_project_dashboard(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
) -> dict[str, Any]:
    """构建项目看板：总体汇总 + 分平台采集/分析指标（Observation + Metric Engine）。"""
    from app.geo_monitoring.services.observation_readers import (
        build_overview_metrics_payload,
        resolve_reader_scope,
    )

    project, scope, data_scope = resolve_reader_scope(
        db, project_id=project_id, run_id=run_id
    )
    if not scope.eligible.run_ids or scope.eligible.anchor_run_id is None:
        return {
            "project_id": project_id,
            "latest_run": None,
            "summary": None,
            "platforms": [],
            "data_scope": data_scope,
            "data_status": "unavailable",
        }

    run = get_run(db, scope.eligible.anchor_run_id)
    kpis, platforms = build_overview_metrics_payload(
        db,
        scope,
        platform_codes=list(run.platform_codes or []),
    )
    collection_stats = _load_collection_stats(db, run.id)
    catalog = _load_platform_catalog(db, list(run.platform_codes or []))
    out_platforms: list[dict[str, Any]] = []
    for item in platforms:
        code = item["platform_code"]
        out_platforms.append(
            {
                "platform_code": code,
                "platform_name": catalog.get(code, item.get("platform_name", code)),
                "collection": collection_stats.get(
                    code,
                    {
                        "total_tasks": 0,
                        "succeeded_tasks": 0,
                        "failed_tasks": 0,
                        "cancelled_tasks": 0,
                    },
                ),
                "analysis": item.get("analysis"),
                "metrics": [],
            }
        )
    return {
        "project_id": project_id,
        "latest_run": _run_summary(run),
        "summary": kpis,
        "platforms": out_platforms,
        "data_scope": data_scope,
        "data_status": kpis.get("data_status", "complete"),
    }


def _normalize_platform_codes(platform_codes: list[str] | None) -> list[str] | None:
    if not platform_codes:
        return None
    return list(dict.fromkeys(code.strip() for code in platform_codes if code.strip()))



def _load_target_brand(db: Session, project_id: int) -> Brand | None:
    return db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalar_one_or_none()






def _empty_kpis_payload() -> dict[str, Any]:
    return {
        "brand_mention_rate": None,
        "brand_top1_mention_rate": None,
        "brand_top3_mention_rate": None,
        "brand_top10_mention_rate": None,
        "valid_answer_count": None,
        # Task 6：KPI 同样暴露样本池计数；summary 为空时为 None
        "brand_metric_answer_count": None,
        "excluded_brand_answer_count": None,
        "brand_mention_count": None,
        "average_rank": None,
        "rank_score": None,
        "rank_observation_count": 0,
        "rank_coverage_rate": None,
        "share_of_voice": None,
        "brand_mention_total_count": None,
        "positive_rate": None,
        "neutral_rate": None,
        "negative_rate": None,
        "comprehensive_rank": None,
        "data_status": "unavailable",
    }



def _empty_competitor_preview() -> dict[str, Any]:
    return {"boards": {"mention_rate": []}}


def _comprehensive_rank_from_competitor_preview(
    competitor_data: dict[str, Any],
) -> int | None:
    boards = competitor_data.get("boards") or {}
    for row in boards.get("mention_rate") or []:
        if row.get("is_target"):
            return row.get("comprehensive_rank")
    kpis = competitor_data.get("kpis") or {}
    return kpis.get("comprehensive_rank")


def _competitor_preview_payload(
    competitor_data: dict[str, Any],
) -> dict[str, Any]:
    boards = competitor_data.get("boards") or {}
    return {"boards": {"mention_rate": list(boards.get("mention_rate") or [])}}


# 总览预览只投影站点公共字段（与 DashboardOverviewSourcePreviewItemRead 对齐），
# 不透传共享信源服务可能附加的平台维度 platform_values。
_OVERVIEW_SOURCE_PREVIEW_FIELDS = (
    "domain",
    "source_name",
    "source_type",
    "source_type_label",
    "link_count",
    "citation_rate",
    "display_value",
)


def _source_preview_payload(source_data: dict[str, Any]) -> dict[str, Any]:
    sites = source_data.get("sites") or {}
    items = [
        {field: site[field] for field in _OVERVIEW_SOURCE_PREVIEW_FIELDS if field in site}
        for site in (sites.get("items") or [])
    ]
    return {
        "items": items,
        "total": int(sites.get("total") or 0),
    }


# 总览最近问题预览只投影五个基础字段（与 DashboardOverviewRecentQuestionRead 严格对齐），
# 不透传共享对话服务可能附加的任何问题/平台指标。
# 对话主表已切换 Observation（一行 = 一条回答）：conversation_at 由 collected_at 投影而来。
_OVERVIEW_RECENT_QUESTION_FIELDS = (
    "prompt_id",
    "prompt_text",
    "prompt_type",
    "run_id",
    "conversation_at",
)


def _recent_questions_preview_payload(
    conversation_data: dict[str, Any],
) -> dict[str, Any]:
    items = []
    for item in (conversation_data.get("items") or []):
        row = {
            field: item[field]
            for field in _OVERVIEW_RECENT_QUESTION_FIELDS
            if field in item
        }
        if "conversation_at" not in row:
            collected_at = item.get("collected_at")
            if collected_at is not None:
                row["conversation_at"] = (
                    collected_at.isoformat()
                    if hasattr(collected_at, "isoformat")
                    else collected_at
                )
        items.append(row)
    return {
        "items": items,
        "total": int(conversation_data.get("total") or 0),
    }


def _empty_overview_payload(project_id: int) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "run_id": None,
        "kpis": _empty_kpis_payload(),
        "platforms": [],
        "competitor_preview": _empty_competitor_preview(),
        "source_preview": {"items": [], "total": 0},
        "recent_questions": {"items": [], "total": 0},
    }


def build_dashboard_overview(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    prompt_ids: Collection[int] | None = None,
) -> dict[str, Any]:
    """构建数据大盘首屏：KPI、平台表现与竞品/信源/问题预览（Observation + Metric Engine）。"""
    from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build
    from app.geo_monitoring.services.observation_readers import resolve_reader_scope
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        normalize_id_list,
        taxonomy_cache_params,
    )

    platform_codes = _normalize_platform_codes(platform_codes)
    project, scope, data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
    )
    params: dict[str, Any] = {"shape": "overview_preview_v3"}
    if platform_codes or normalize_id_list(prompt_ids) is not None:
        params.update(
            {
                **({"platform_codes": sorted(platform_codes)} if platform_codes else {}),
                **taxonomy_cache_params(prompt_ids=prompt_ids),
            }
        )
    return cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="dashboard_overview",
        params=params,
        builder=lambda: _build_dashboard_overview_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            prompt_ids=prompt_ids,
            request_start_at=start_at,
            request_end_at=end_at,
            request_run_id=run_id,
            data_scope=data_scope,
        ),
        request_start_at=start_at,
        request_end_at=end_at,
    )


def _build_dashboard_overview_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    prompt_ids: Collection[int] | None = None,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
    request_run_id: int | None = None,
    data_scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dashboard overview 唯一 DB builder（API 与预热 Actor 共用）。"""
    from app.geo_monitoring.services.observation_readers import (
        build_overview_metrics_payload,
    )
    from app.geo_monitoring.services.observation_scope import (
        observation_scope_payload,
        resolve_scope_mode,
    )
    from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
    from app.geo_monitoring.services import conversations as conversations_service
    from app.geo_monitoring.services import source_analysis as source_analysis_service

    if data_scope is None:
        project = require_active_project(db, project_id)
        data_scope = observation_scope_payload(
            scope,
            mode=resolve_scope_mode(
                run_id=request_run_id,
                start_at=request_start_at,
                end_at=request_end_at,
                latest_snapshot=(
                    request_run_id is None
                    and request_start_at is None
                    and request_end_at is None
                ),
            ),
            timezone=project.timezone,
            start_at=request_start_at,
            end_at=request_end_at,
        )

    platform_codes = _normalize_platform_codes(platform_codes)
    if not scope.eligible.run_ids or scope.eligible.anchor_run_id is None:
        payload = _empty_overview_payload(project_id)
        payload["data_scope"] = data_scope
        payload["data_status"] = "unavailable"
        payload["kpis"]["data_status"] = "unavailable"
        return payload

    anchor = get_run(db, scope.eligible.anchor_run_id)
    kpis, platforms = build_overview_metrics_payload(
        db, scope, platform_codes=platform_codes or list(anchor.platform_codes or [])
    )

    # Previews still reuse existing services for response shape (Task 14/15/16 own cutover).
    period_run_ids = tuple(scope.eligible.run_ids)
    try:
        competitor_data = competitor_analysis_service.get_competitor_analysis(
            db,
            project_id,
            run_id=anchor.id,
            run_ids=period_run_ids if len(period_run_ids) > 1 else None,
            platform_codes=platform_codes,
            prompt_ids=prompt_ids,
            start_at=None,
            end_at=None,
        )
    except Exception:  # noqa: BLE001
        competitor_data = {"boards": {"mention_rate": []}, "kpis": {}}
        kpis["comprehensive_rank"] = None
    else:
        kpis["comprehensive_rank"] = _comprehensive_rank_from_competitor_preview(
            competitor_data
        )

    try:
        source_data = source_analysis_service.get_source_analysis(
            db,
            project_id,
            run_id=anchor.id,
            run_ids=period_run_ids if len(period_run_ids) > 1 else None,
            platform_codes=platform_codes,
            start_at=None,
            end_at=None,
            prompt_ids=prompt_ids,
            page=1,
            page_size=_OVERVIEW_SOURCE_PREVIEW_LIMIT,
            include_platform_values=False,
        )
    except Exception:  # noqa: BLE001
        source_data = {"items": [], "total": 0}

    try:
        conversation_data = conversations_service.list_conversation_questions(
            db,
            project_id,
            run_id=anchor.id,
            run_ids=period_run_ids if len(period_run_ids) > 1 else None,
            platform_codes=platform_codes,
            start_at=None,
            end_at=None,
            prompt_ids=prompt_ids,
            page=1,
            page_size=_OVERVIEW_RECENT_QUESTIONS_LIMIT,
        )
    except Exception:  # noqa: BLE001
        conversation_data = {"items": [], "total": 0}

    return {
        "project_id": project_id,
        "run_id": anchor.id,
        "kpis": kpis,
        "platforms": platforms,
        "competitor_preview": _competitor_preview_payload(competitor_data),
        "source_preview": _source_preview_payload(source_data),
        "recent_questions": _recent_questions_preview_payload(conversation_data),
        "data_scope": data_scope,
        "data_status": kpis.get("data_status", "complete"),
    }
