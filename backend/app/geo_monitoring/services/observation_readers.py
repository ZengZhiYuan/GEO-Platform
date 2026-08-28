"""Dashboard / Analysis / Trends readers over ObservationScope + Metric Engine."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.analysis.public_metrics import (
    PublicMetricCode,
    to_snapshot_metric_code,
)
from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun
from app.geo_monitoring.services.brand_ranking_engine import (
    build_comprehensive_ranking,
    ranking_scope_for_collection_source,
)
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    aggregate_brand_metrics,
    aggregate_brand_metrics_by_day,
    aggregate_metrics,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    observation_scope_payload,
    resolve_observation_scope,
    resolve_scope_mode,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")
# Public short code → overview KPI field name
_PUBLIC_TO_KPI_FIELD = {
    "mention_rate": "brand_mention_rate",
    "top1_rate": "brand_top1_mention_rate",
    "top3_rate": "brand_top3_mention_rate",
    "top10_rate": "brand_top10_mention_rate",
    "share_of_voice": "share_of_voice",
    "average_rank": "average_rank",
    "rank_score": "rank_score",
    "rank_coverage_rate": "rank_coverage_rate",
}

_OVERVIEW_BRAND_METRICS = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "rank_coverage_rate",
    "brand_mention_total_count",
)

_SENTIMENT_TO_KPI = {
    "sentiment_positive_only_rate": "positive_rate",
    "sentiment_neutral_rate": "neutral_rate",
    "sentiment_negative_only_rate": "negative_rate",
}


def decimal_str(value: Decimal | None, *, quant: Decimal = _RATE_QUANT) -> str | None:
    if value is None:
        return None
    return str(value.quantize(quant, rounding=ROUND_HALF_UP))


def metric_triplet(aggregate: MetricAggregate | None) -> tuple[str | None, str | None, str | None]:
    if aggregate is None:
        return (None, None, None)
    num = None if aggregate.numerator is None else str(int(aggregate.numerator))
    den = None if aggregate.denominator is None else str(int(aggregate.denominator))
    return (num, den, decimal_str(aggregate.metric_value))


def _empty_kpis(*, data_status: str = "unavailable") -> dict[str, Any]:
    return {
        "brand_mention_rate": None,
        "brand_top1_mention_rate": None,
        "brand_top3_mention_rate": None,
        "brand_top10_mention_rate": None,
        "valid_answer_count": None,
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
        "data_status": data_status,
    }


def _quality_counts(aggregate: MetricAggregate | None) -> dict[str, Any]:
    if aggregate is None:
        return {
            "valid_answer_count": None,
            "brand_metric_answer_count": None,
            "excluded_brand_answer_count": None,
        }
    quality = aggregate.quality
    valid = quality.valid_answer_count
    organic = quality.organic_answer_count
    return {
        "valid_answer_count": valid,
        "brand_metric_answer_count": organic,
        "excluded_brand_answer_count": max(valid - organic, 0),
    }


def _with_target_alias(
    aggregates: dict[str, MetricAggregate],
    scope: ObservationScope,
) -> dict[str, MetricAggregate]:
    """附加品牌范围时为 configured:{target_id} 键补 "target" 兼容别名。

    读取层历史代码以 "target" 键取目标品牌指标；引擎新口径键为
    configured:{brand_id}。别名只添加、不改写，避免分支化两套读取。
    """
    comparison = scope.brand_comparison_scope
    if comparison is None:
        return aggregates
    from app.geo_monitoring.services.brand_scope import configured_metric_key

    configured = configured_metric_key(comparison.target.brand_id)
    has_configured_key = any(
        key == configured or key.endswith(f":{configured}") for key in aggregates
    )
    if not has_configured_key:
        return aggregates
    out = dict(aggregates)
    for key, value in aggregates.items():
        if key == configured:
            out.setdefault("target", value)
        elif key.endswith(f":{configured}"):
            prefix = key[: -(len(configured) + 1)]
            out.setdefault(f"{prefix}:target", value)
    return out


def _brand_key_for_aggregate(
    aggregates: dict[str, MetricAggregate],
    metric_code: str,
    *,
    brand_key: str = "target",
) -> MetricAggregate | None:
    if metric_code in aggregates and aggregates[metric_code].metric_code == metric_code:
        # single-metric shape: keys are brand_key
        return aggregates.get(brand_key)
    return aggregates.get(f"{metric_code}:{brand_key}")


def _load_platform_catalog(db: Session, platform_codes: Sequence[str]) -> dict[str, str]:
    if not platform_codes:
        return {}
    rows = (
        db.execute(
            select(AIPlatform).where(AIPlatform.platform_code.in_(list(platform_codes)))
        )
        .scalars()
        .all()
    )
    return {row.platform_code: row.platform_name for row in rows}


def _retired_insight_fields() -> dict[str, Any]:
    """保持旧 API 字段兼容，但不再读取或展示历史平台洞察。"""
    return {
        "improvement_json": None,
        "summary_json": None,
        "status": None,
    }


def _anchor_analysis_status(db: Session, scope: ObservationScope) -> str | None:
    """锚定 Run 的确定性分析状态；无锚定时返回 None。"""
    if scope.eligible.anchor_run_id is None:
        return None
    run = db.get(MonitorRun, scope.eligible.anchor_run_id)
    return run.analysis_status if run is not None else None


def _platform_analysis_status(analysis_status: str | None) -> str:
    """平台状态来自确定性分析状态；completed 保持历史值 success。"""
    if analysis_status == "completed":
        return "success"
    return analysis_status or "success"


def _kpis_from_brand_metrics(
    brand_aggs: dict[str, MetricAggregate],
    *,
    sentiment_aggs: Sequence[MetricAggregate] = (),
    comprehensive_rank: int | None = None,
) -> dict[str, Any]:
    target_mention = _brand_key_for_aggregate(brand_aggs, "mention_rate")
    if target_mention is None and not brand_aggs:
        payload = _empty_kpis(data_status="unavailable")
        payload["comprehensive_rank"] = comprehensive_rank
        return payload

    probe = target_mention or next(iter(brand_aggs.values()), None)
    payload = _empty_kpis(
        data_status=probe.data_status if probe is not None else "unavailable"
    )
    payload.update(_quality_counts(probe))

    for public_code, field in _PUBLIC_TO_KPI_FIELD.items():
        agg = _brand_key_for_aggregate(brand_aggs, public_code)
        if agg is None:
            continue
        if public_code == "average_rank":
            payload[field] = decimal_str(agg.metric_value, quant=Decimal("0.000001"))
        elif public_code == "rank_score":
            payload[field] = decimal_str(agg.metric_value, quant=Decimal("0.000001"))
            payload["rank_observation_count"] = (
                int(agg.numerator) if agg.numerator is not None else 0
            )
        else:
            payload[field] = decimal_str(agg.metric_value)

    mention = _brand_key_for_aggregate(brand_aggs, "mention_rate")
    if mention is not None and mention.numerator is not None:
        payload["brand_mention_count"] = int(mention.numerator)

    total = _brand_key_for_aggregate(brand_aggs, "brand_mention_total_count")
    if total is not None and total.numerator is not None:
        payload["brand_mention_total_count"] = int(total.numerator)

    for agg in sentiment_aggs:
        field = _SENTIMENT_TO_KPI.get(agg.metric_code)
        if field:
            payload[field] = decimal_str(agg.metric_value)

    payload["comprehensive_rank"] = comprehensive_rank
    return payload


def _resolve_target_rank(db: Session, scope: ObservationScope) -> int | None:
    if not scope.eligible.run_ids:
        return None
    ranking_scope = "configured"
    if scope.eligible.anchor_run_id is not None:
        run = get_run(db, scope.eligible.anchor_run_id)
        ranking_scope = ranking_scope_for_collection_source(run.collection_source)
    ranks = build_comprehensive_ranking(db, scope, ranking_scope=ranking_scope)
    for row in ranks:
        if row.is_target and row.comprehensive_rank is not None:
            return int(row.comprehensive_rank)
    target = db.execute(
        select(Brand).where(
            Brand.project_id == scope.project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalar_one_or_none()
    if target is None:
        return None
    for row in ranks:
        if row.brand_id == target.id and row.comprehensive_rank is not None:
            return int(row.comprehensive_rank)
    return None


def build_observation_request(
    *,
    project_id: int,
    run_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    prompt_ids: Collection[int] | None = None,
    platform_codes: Collection[str] | None = None,
    brand_ids: Collection[int] | None = None,
    latest_snapshot: bool | None = None,
) -> ObservationScopeRequest:
    if latest_snapshot is None:
        latest_snapshot = run_id is None and start_at is None and end_at is None
    return ObservationScopeRequest(
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
        latest_snapshot=latest_snapshot,
    )


def resolve_reader_scope(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    prompt_ids: Collection[int] | None = None,
    platform_codes: Collection[str] | None = None,
    brand_ids: Collection[int] | None = None,
    latest_snapshot: bool | None = None,
) -> tuple[MonitorProject, ObservationScope, dict[str, Any]]:
    project = require_active_project(db, project_id)
    if latest_snapshot is None:
        latest_snapshot = run_id is None and start_at is None and end_at is None
    request = build_observation_request(
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
        latest_snapshot=latest_snapshot,
    )
    scope = resolve_observation_scope(db, request)
    mode = resolve_scope_mode(
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        latest_snapshot=latest_snapshot,
    )
    data_scope = observation_scope_payload(
        scope,
        mode=mode,
        timezone=project.timezone,
        start_at=start_at,
        end_at=end_at,
    )
    return project, scope, data_scope


def build_overview_metrics_payload(
    db: Session,
    scope: ObservationScope,
    *,
    platform_codes: Sequence[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return KPI and platform payloads from deterministic Metric Engine facts."""
    if not scope.eligible.run_ids:
        return _empty_kpis(data_status="unavailable"), []

    overall_brand = _with_target_alias(
        aggregate_brand_metrics(db, scope, list(_OVERVIEW_BRAND_METRICS), ()), scope
    )
    sentiment = aggregate_metrics(
        db,
        scope,
        list(_SENTIMENT_TO_KPI.keys()),
        (),
    )
    if isinstance(sentiment, MetricAggregate):
        sentiment_list: list[MetricAggregate] = [sentiment]
    else:
        sentiment_list = list(sentiment)

    comprehensive_rank = _resolve_target_rank(db, scope)
    kpis = _kpis_from_brand_metrics(
        overall_brand,
        sentiment_aggs=sentiment_list,
        comprehensive_rank=comprehensive_rank,
    )

    # Platform cards: same formulas with group_by platform_code via per-platform scopes
    codes = list(platform_codes or scope.platform_codes or ())
    if not codes:
        # Discover platforms from cohort runs
        runs = (
            db.execute(
                select(MonitorRun).where(MonitorRun.id.in_(list(scope.eligible.run_ids)))
            )
            .scalars()
            .all()
        )
        ordered: list[str] = []
        for run in runs:
            for code in run.platform_codes or []:
                if code not in ordered:
                    ordered.append(code)
        codes = ordered

    catalog = _load_platform_catalog(db, codes)
    anchor_analysis_status = _anchor_analysis_status(db, scope)
    platforms: list[dict[str, Any]] = []
    for code in codes:
        platform_scope = ObservationScope(
            project_id=scope.project_id,
            eligible=scope.eligible,
            prompt_ids=scope.prompt_ids,
            platform_codes=(code,),
            configured_brand_ids=scope.configured_brand_ids,
            # 手工构造子 scope 必须复制品牌比较范围与指标定义指纹，防止下游静默丢失口径
            brand_comparison_scope=scope.brand_comparison_scope,
            metric_definition_fingerprint=scope.metric_definition_fingerprint,
        )
        brand_aggs = _with_target_alias(
            aggregate_brand_metrics(
                db, platform_scope, list(_OVERVIEW_BRAND_METRICS), ()
            ),
            platform_scope,
        )
        sent = aggregate_metrics(
            db, platform_scope, list(_SENTIMENT_TO_KPI.keys()), ()
        )
        sent_list = [sent] if isinstance(sent, MetricAggregate) else list(sent)
        platform_rank = _resolve_target_rank(db, platform_scope)
        analysis = _kpis_from_brand_metrics(
            brand_aggs,
            sentiment_aggs=sent_list,
            comprehensive_rank=platform_rank,
        )
        insight = _retired_insight_fields()
        analysis.update(
            {
                "platform_code": code,
                "improvement_json": insight["improvement_json"],
                "summary_json": insight["summary_json"],
                "status": _platform_analysis_status(anchor_analysis_status),
                "insight_run_id": scope.eligible.anchor_run_id,
                # Compat aliases used by legacy platform card consumers
                "brand_first_count": analysis.get("brand_mention_count"),
                "brand_first_rate": analysis.get("brand_top1_mention_rate"),
                "brand_top1_mention_count": (
                    int(_brand_key_for_aggregate(brand_aggs, "top1_rate").numerator)
                    if _brand_key_for_aggregate(brand_aggs, "top1_rate")
                    and _brand_key_for_aggregate(brand_aggs, "top1_rate").numerator
                    is not None
                    else 0
                ),
                "brand_top3_mention_count": (
                    int(_brand_key_for_aggregate(brand_aggs, "top3_rate").numerator)
                    if _brand_key_for_aggregate(brand_aggs, "top3_rate")
                    and _brand_key_for_aggregate(brand_aggs, "top3_rate").numerator
                    is not None
                    else 0
                ),
                "data_completeness_rate": decimal_str(
                    (
                        _brand_key_for_aggregate(brand_aggs, "mention_rate")
                        or next(iter(brand_aggs.values()), None)
                    ).quality.usable_answer_rate
                    if brand_aggs
                    else None
                )
                or "0.0000",
            }
        )
        platforms.append(
            {
                "platform_code": code,
                "platform_name": catalog.get(code, code),
                "analysis": analysis,
            }
        )
    return kpis, platforms


def build_run_analysis_payload(db: Session, run_id: int) -> dict[str, Any]:
    run = get_run(db, run_id)
    _project, scope, _data_scope = resolve_reader_scope(
        db, project_id=run.project_id, run_id=run_id
    )
    _kpis, platforms = build_overview_metrics_payload(
        db,
        scope,
        platform_codes=list(run.platform_codes or []),
    )
    # Flatten to analysis API shape (platform list with metric fields at top level)
    out_platforms: list[dict[str, Any]] = []
    for item in platforms:
        analysis = dict(item.get("analysis") or {})
        analysis["platform_code"] = item["platform_code"]
        out_platforms.append(analysis)
    return {
        "run_id": run_id,
        "analysis_status": run.analysis_status,
        "platforms": out_platforms,
        "data_status": (
            "unavailable" if not scope.eligible.run_ids else "complete"
        ),
    }


def build_trends_from_observations(
    db: Session,
    *,
    project_id: int,
    metric_code: str,
    platform_code: str | None,
    platform_codes: list[str] | None,
    brand_id: int | None,
    brand_ids: list[int] | None,
    platform_scope: Literal["per_platform", "overall"],
    start_at: datetime | None,
    end_at: datetime | None,
    prompt_ids: Collection[int] | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    public_metric_code = metric_code
    try:
        to_snapshot_metric_code(public_metric_code)
    except ValueError as exc:
        from app.core.exceptions import BusinessException

        raise BusinessException(
            code=422,
            message=f"unsupported public metric_code: {public_metric_code}",
        ) from exc

    resolved_brand_ids: list[int] | None = None
    if brand_ids:
        resolved_brand_ids = list(brand_ids)
    elif brand_id is not None:
        resolved_brand_ids = [brand_id]

    resolved_platforms: list[str] | None = None
    if platform_codes:
        resolved_platforms = list(dict.fromkeys(platform_codes))
    elif platform_code:
        resolved_platforms = [platform_code]

    project, scope, data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=resolved_platforms,
        brand_ids=resolved_brand_ids,
        latest_snapshot=False,
    )

    if not scope.eligible.run_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
            "data_status": "unavailable",
        }

    engine_code = public_metric_code
    brand_map = _configured_brand_key_map(db, scope)
    if public_metric_code == PublicMetricCode.COMPREHENSIVE_RANK.value:
        # Day-level comprehensive rank via ranking engine per day partition
        items = _trend_items_comprehensive(
            db,
            scope,
            platform_scope=platform_scope,
            brand_id=brand_id,
            brand_ids=resolved_brand_ids,
            brand_map=brand_map,
            explicit_platforms=resolved_platforms,
        )
    elif platform_scope == "per_platform":
        from dataclasses import replace

        platform_list = list(resolved_platforms or ())
        if not platform_list:
            platform_list = _discover_scope_platform_codes(db, scope)
        items = []
        for code in platform_list:
            plat_scope = replace(scope, platform_codes=(code,))
            by_day = aggregate_brand_metrics_by_day(db, plat_scope, [engine_code])
            items.extend(
                _trend_items_from_day_aggs(
                    plat_scope,
                    by_day,
                    metric_code=engine_code,
                    platform_scope=platform_scope,
                    platform_code=code,
                    brand_id=brand_id,
                    brand_ids=resolved_brand_ids,
                    brand_map=brand_map,
                )
            )
    else:
        by_day = aggregate_brand_metrics_by_day(db, scope, [engine_code])
        items = _trend_items_from_day_aggs(
            scope,
            by_day,
            metric_code=engine_code,
            platform_scope=platform_scope,
            platform_code=None,
            brand_id=brand_id,
            brand_ids=resolved_brand_ids,
            brand_map=brand_map,
        )

    total = len(items)
    start = max(page - 1, 0) * page_size
    page_items = items[start : start + page_size]
    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
        "data_status": "complete",
    }


def _discover_scope_platform_codes(db: Session, scope: ObservationScope) -> list[str]:
    if scope.platform_codes:
        return list(scope.platform_codes)
    if not scope.eligible.run_ids:
        return []
    runs = (
        db.execute(
            select(MonitorRun).where(MonitorRun.id.in_(list(scope.eligible.run_ids)))
        )
        .scalars()
        .all()
    )
    ordered: list[str] = []
    for run in runs:
        for code in run.platform_codes or []:
            if code not in ordered:
                ordered.append(code)
    return ordered


def _configured_brand_key_map(
    db: Session, scope: ObservationScope
) -> dict[str, tuple[int | None, str | None]]:
    """Map Metric Engine brand_key → (configured_brand_id, display_name)."""
    from app.geo_monitoring.observation_models import RunBrandScope

    if not scope.eligible.run_ids:
        return {}
    rows = (
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(list(scope.eligible.run_ids)),
                RunBrandScope.is_configured.is_(True),
                RunBrandScope.brand_role.in_(("target", "competitor")),
            )
        )
        .scalars()
        .all()
    )
    mapping: dict[str, tuple[int | None, str | None]] = {}
    for row in rows:
        key = "target" if row.brand_role == "target" else row.brand_key_snapshot
        brand_id = row.configured_brand_id_snapshot
        if scope.configured_brand_ids is not None and brand_id is not None:
            if brand_id not in scope.configured_brand_ids:
                continue
        # Prefer target/competitor rows from the anchor-ish latest run when keys collide.
        if key not in mapping:
            mapping[key] = (brand_id, row.display_name_snapshot)
    return mapping


def _day_partitions(scope: ObservationScope) -> list[tuple[date, tuple[int, ...]]]:
    by_day: dict[date, list[int]] = {}
    for run_id, day in scope.eligible.run_dates:
        by_day.setdefault(day, []).append(int(run_id))
    return [
        (day, tuple(sorted(run_ids)))
        for day, run_ids in sorted(by_day.items(), key=lambda item: item[0])
    ]


def _pick_brand_aggregate(
    day_aggs: dict[str, MetricAggregate],
    metric_code: str,
    *,
    brand_map: dict[str, tuple[int | None, str | None]],
    brand_id: int | None = None,
    brand_ids: list[int] | None = None,
) -> list[tuple[str | None, int | None, MetricAggregate | None]]:
    """Select brand aggregates for a day; returns (brand_key, brand_id, agg).

    Default (no brand_id/brand_ids): all configured brands from RunBrandScope.
    """
    by_key: dict[str, MetricAggregate] = {}
    for key, agg in day_aggs.items():
        if ":" in key and not key.startswith(f"{metric_code}:"):
            continue
        brand_key_value = key.split(":", 1)[-1] if ":" in key else key
        by_key[brand_key_value] = agg

    selected_keys: list[str]
    if brand_id is not None or brand_ids:
        wanted = set(brand_ids or [])
        if brand_id is not None:
            wanted.add(brand_id)
        selected_keys = [
            key
            for key, (mapped_id, _name) in brand_map.items()
            if mapped_id in wanted
        ]
        # Also keep engine keys that map to wanted ids even if not in brand_map
        for key in by_key:
            if key in selected_keys:
                continue
            mapped_id = brand_map.get(key, (None, None))[0]
            if mapped_id in wanted:
                selected_keys.append(key)
    else:
        selected_keys = list(brand_map.keys()) if brand_map else list(by_key.keys())
        # Prefer configured map order: target first
        selected_keys.sort(key=lambda k: (0 if k == "target" else 1, k))

    rows: list[tuple[str | None, int | None, MetricAggregate | None]] = []
    for brand_key_value in selected_keys:
        mapped_id, _name = brand_map.get(brand_key_value, (None, None))
        rows.append((brand_key_value, mapped_id, by_key.get(brand_key_value)))
    return rows


def _trend_item_payload(
    *,
    run_id: int | None,
    platform_code: str | None,
    brand_id: int | None,
    brand_name: str | None,
    metric_code: str,
    agg: MetricAggregate | None,
    prompt_set_version: str | None,
    data_date: str,
    platform_scope: str,
) -> dict[str, Any]:
    num, den, value = metric_triplet(agg)
    data_status = agg.data_status if agg is not None else "unavailable"
    completeness = None
    if agg is not None:
        completeness = decimal_str(agg.quality.usable_answer_rate)
    item: dict[str, Any] = {
        "run_id": run_id,
        "platform_code": platform_code,
        "brand_id": brand_id,
        "brand_name": brand_name,
        "metric_code": metric_code,
        "numerator": num,
        "denominator": den,
        "metric_value": value,
        "prompt_set_version": prompt_set_version,
        "snapshot_at": None,
        "completeness_rate": completeness,
        "data_date": data_date,
        "data_status": data_status,
    }
    # Default per_platform omits platform_scope for slim-item compatibility.
    if platform_scope != "per_platform":
        item["platform_scope"] = platform_scope
    return item


def _trend_items_from_day_aggs(
    scope: ObservationScope,
    by_day: dict[date, dict[str, MetricAggregate]],
    *,
    metric_code: str,
    platform_scope: str,
    platform_code: str | None,
    brand_id: int | None,
    brand_ids: list[int] | None,
    brand_map: dict[str, tuple[int | None, str | None]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    partitions = _day_partitions(scope)
    prompt_set_version = (
        scope.eligible.versions.prompt_set_version if scope.eligible.versions else None
    )
    for day, run_ids in partitions:
        day_aggs = by_day.get(day) or {}
        selected = _pick_brand_aggregate(
            day_aggs,
            metric_code,
            brand_map=brand_map,
            brand_id=brand_id,
            brand_ids=brand_ids,
        )
        if not selected:
            selected = [("target", brand_id, None)]
        for brand_key, resolved_brand_id, agg in selected:
            mapped_name = brand_map.get(brand_key or "", (None, None))[1]
            brand_name = mapped_name or (
                "目标品牌" if brand_key == "target" else brand_key
            )
            resolved_platform = (
                None
                if platform_scope == "overall"
                else platform_code
            )
            items.append(
                _trend_item_payload(
                    run_id=run_ids[-1] if run_ids else None,
                    platform_code=resolved_platform,
                    brand_id=resolved_brand_id if resolved_brand_id is not None else brand_id,
                    brand_name=brand_name,
                    metric_code=metric_code,
                    agg=agg,
                    prompt_set_version=prompt_set_version,
                    data_date=day.isoformat(),
                    platform_scope=platform_scope,
                )
            )
    return items


def _trend_items_comprehensive(
    db: Session,
    scope: ObservationScope,
    *,
    platform_scope: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    brand_map: dict[str, tuple[int | None, str | None]],
    explicit_platforms: list[str] | None,
) -> list[dict[str, Any]]:
    from dataclasses import replace

    items: list[dict[str, Any]] = []
    platform_list: list[str | None]
    if platform_scope == "per_platform":
        platform_list = list(explicit_platforms or ())
        if not platform_list:
            platform_list = _discover_scope_platform_codes(db, scope)
    else:
        platform_list = [None]

    prompt_set_version = (
        scope.eligible.versions.prompt_set_version if scope.eligible.versions else None
    )
    for code in platform_list:
        iter_scope = (
            replace(scope, platform_codes=(code,))
            if code is not None
            else scope
        )
        for day, run_ids in _day_partitions(iter_scope):
            day_eligible = replace(
                iter_scope.eligible,
                anchor_run_id=run_ids[-1],
                run_ids=run_ids,
                run_dates=tuple((run_id, day) for run_id in run_ids),
            )
            day_scope = replace(iter_scope, eligible=day_eligible)
            ranks = build_comprehensive_ranking(db, day_scope, ranking_scope="configured")
            matched = []
            for row in ranks:
                row_brand_id = getattr(row, "brand_id", None) or getattr(
                    row, "configured_brand_id", None
                )
                if brand_ids and row_brand_id not in brand_ids:
                    continue
                if brand_id is not None and row_brand_id != brand_id:
                    continue
                matched.append(row)
            if not matched and (brand_id is None and not brand_ids):
                # Default: all configured brands present in ranking rows
                configured_ids = {
                    mapped_id
                    for mapped_id, _name in brand_map.values()
                    if mapped_id is not None
                }
                for row in ranks:
                    row_brand_id = getattr(row, "brand_id", None) or getattr(
                        row, "configured_brand_id", None
                    )
                    if row_brand_id in configured_ids or not configured_ids:
                        matched.append(row)
                if not matched and ranks:
                    matched = [ranks[0]]
            for row in matched:
                row_brand_id = getattr(row, "brand_id", None) or getattr(
                    row, "configured_brand_id", None
                )
                # 无有效回答的时间窗不发放名次（comprehensive_rank=None），跳过不输出趋势点。
                if row.comprehensive_rank is None:
                    continue
                rank_value = int(row.comprehensive_rank)
                brand_name = None
                for _key, (mapped_id, mapped_name) in brand_map.items():
                    if mapped_id == row_brand_id:
                        brand_name = mapped_name
                        break
                item = _trend_item_payload(
                    run_id=run_ids[-1],
                    platform_code=None if platform_scope == "overall" else code,
                    brand_id=row_brand_id,
                    brand_name=brand_name,
                    metric_code=PublicMetricCode.COMPREHENSIVE_RANK.value,
                    agg=None,
                    prompt_set_version=prompt_set_version,
                    data_date=day.isoformat(),
                    platform_scope=platform_scope,
                )
                # comprehensive_rank uses ordinal as metric_value
                item["numerator"] = str(rank_value)
                item["denominator"] = "1"
                item["metric_value"] = f"{rank_value}.000000"
                item["data_status"] = "complete"
                items.append(item)
    return items
