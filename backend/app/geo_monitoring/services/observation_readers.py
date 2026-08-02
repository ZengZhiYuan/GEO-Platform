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
from app.geo_monitoring.observation_models import PlatformInsight
from app.geo_monitoring.services.brand_ranking_engine import build_comprehensive_ranking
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
_PLATFORM_INSIGHT_CODE = "platform_summary"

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


def _load_platform_insights(
    db: Session, *, run_id: int | None
) -> dict[str, PlatformInsight]:
    if run_id is None:
        return {}
    rows = (
        db.execute(
            select(PlatformInsight).where(
                PlatformInsight.run_id == run_id,
                PlatformInsight.insight_code == _PLATFORM_INSIGHT_CODE,
            )
        )
        .scalars()
        .all()
    )
    # Prefer highest analysis_version per platform
    by_code: dict[str, PlatformInsight] = {}
    for row in rows:
        current = by_code.get(row.platform_code)
        if current is None or row.analysis_version >= current.analysis_version:
            by_code[row.platform_code] = row
    return by_code


def _insight_fields(insight: PlatformInsight | None) -> dict[str, Any]:
    if insight is None or not insight.content_json:
        return {
            "improvement_json": None,
            "summary_json": None,
            "status": insight.status if insight is not None else None,
        }
    content = insight.content_json
    return {
        "improvement_json": content.get("insights"),
        "summary_json": {"risk": content.get("risk")},
        "status": insight.status,
    }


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
    ranks = build_comprehensive_ranking(db, scope, ranking_scope="configured")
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
    """Return (kpis, platforms) from Metric Engine; insights from PlatformInsight."""
    if not scope.eligible.run_ids:
        return _empty_kpis(data_status="unavailable"), []

    overall_brand = aggregate_brand_metrics(
        db, scope, list(_OVERVIEW_BRAND_METRICS), ()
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
    insights = _load_platform_insights(db, run_id=scope.eligible.anchor_run_id)
    platforms: list[dict[str, Any]] = []
    for code in codes:
        platform_scope = ObservationScope(
            project_id=scope.project_id,
            eligible=scope.eligible,
            prompt_ids=scope.prompt_ids,
            platform_codes=(code,),
            configured_brand_ids=scope.configured_brand_ids,
        )
        brand_aggs = aggregate_brand_metrics(
            db, platform_scope, list(_OVERVIEW_BRAND_METRICS), ()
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
        insight = _insight_fields(insights.get(code))
        analysis.update(
            {
                "platform_code": code,
                "improvement_json": insight["improvement_json"],
                "summary_json": insight["summary_json"],
                "status": insight["status"] or "success",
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

    brand_name_by_id = {
        row.id: row.brand_name
        for row in db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    }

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
    if public_metric_code == PublicMetricCode.COMPREHENSIVE_RANK.value:
        # Day-level comprehensive rank via ranking engine per day partition
        items = _trend_items_comprehensive(
            db,
            scope,
            platform_scope=platform_scope,
            brand_id=brand_id,
            brand_ids=resolved_brand_ids,
            brand_name_by_id=brand_name_by_id,
        )
    else:
        by_day = aggregate_brand_metrics_by_day(db, scope, [engine_code])
        items = _trend_items_from_day_aggs(
            scope,
            by_day,
            metric_code=engine_code,
            platform_scope=platform_scope,
            brand_id=brand_id,
            brand_ids=resolved_brand_ids,
            brand_name_by_id=brand_name_by_id,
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
    brand_key: str | None = None,
    brand_id: int | None = None,
    brand_ids: list[int] | None = None,
) -> list[tuple[str | None, int | None, MetricAggregate]]:
    """Select brand aggregates for a day; returns (brand_key, brand_id, agg)."""
    rows: list[tuple[str | None, int | None, MetricAggregate]] = []
    # single metric → keys are brand_key
    for key, agg in day_aggs.items():
        if ":" in key and not key.startswith(f"{metric_code}:"):
            continue
        brand_key_value = key.split(":", 1)[-1] if ":" in key else key
        if brand_key is not None and brand_key_value != brand_key:
            continue
        if brand_ids is not None or brand_id is not None:
            # configured brand filter applied at scope; keep all remaining
            pass
        rows.append((brand_key_value, None, agg))
    if brand_key == "target" or (brand_id is None and not brand_ids):
        # Prefer target row when no brand filter
        target_rows = [r for r in rows if r[0] == "target"]
        if target_rows:
            return target_rows
    return rows


def _trend_items_from_day_aggs(
    scope: ObservationScope,
    by_day: dict[date, dict[str, MetricAggregate]],
    *,
    metric_code: str,
    platform_scope: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    brand_name_by_id: dict[int, str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    partitions = _day_partitions(scope)
    for day, run_ids in partitions:
        day_aggs = by_day.get(day) or {}
        selected = _pick_brand_aggregate(
            day_aggs,
            metric_code,
            brand_id=brand_id,
            brand_ids=brand_ids,
        )
        if not selected:
            # unavailable day still emits a null-value point for target
            selected = [("target", brand_id, None)]  # type: ignore[list-item]
        for brand_key, resolved_brand_id, agg in selected:
            num, den, value = metric_triplet(agg)
            data_status = agg.data_status if agg is not None else "unavailable"
            completeness = None
            if agg is not None:
                completeness = decimal_str(agg.quality.usable_answer_rate)
            items.append(
                {
                    "run_id": run_ids[-1] if run_ids else None,
                    "platform_code": (
                        None
                        if platform_scope == "overall"
                        else (
                            scope.platform_codes[0]
                            if scope.platform_codes and len(scope.platform_codes) == 1
                            else None
                        )
                    ),
                    "brand_id": resolved_brand_id or brand_id,
                    "brand_name": (
                        brand_name_by_id.get(resolved_brand_id)
                        if resolved_brand_id is not None
                        else ("目标品牌" if brand_key == "target" else brand_key)
                    ),
                    "metric_code": metric_code,
                    "numerator": num,
                    "denominator": den,
                    "metric_value": value,
                    "prompt_set_version": (
                        scope.eligible.versions.prompt_set_version
                        if scope.eligible.versions
                        else None
                    ),
                    "snapshot_at": None,
                    "completeness_rate": completeness,
                    "data_date": day.isoformat(),
                    "data_status": data_status,
                    "platform_scope": platform_scope,
                }
            )
    return items


def _trend_items_comprehensive(
    db: Session,
    scope: ObservationScope,
    *,
    platform_scope: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    brand_name_by_id: dict[int, str],
) -> list[dict[str, Any]]:
    from dataclasses import replace

    items: list[dict[str, Any]] = []
    for day, run_ids in _day_partitions(scope):
        day_eligible = replace(
            scope.eligible,
            anchor_run_id=run_ids[-1],
            run_ids=run_ids,
            run_dates=tuple((run_id, day) for run_id in run_ids),
        )
        day_scope = replace(scope, eligible=day_eligible)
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
            # default target
            for row in ranks:
                if getattr(row, "brand_key", None) == "target":
                    matched = [row]
                    break
            if not matched and ranks:
                matched = [ranks[0]]
        for row in matched:
            row_brand_id = getattr(row, "brand_id", None) or getattr(
                row, "configured_brand_id", None
            )
            rank_value = int(row.comprehensive_rank)
            items.append(
                {
                    "run_id": run_ids[-1],
                    "platform_code": None if platform_scope == "overall" else (
                        scope.platform_codes[0]
                        if scope.platform_codes and len(scope.platform_codes) == 1
                        else None
                    ),
                    "brand_id": row_brand_id,
                    "brand_name": brand_name_by_id.get(row_brand_id) if row_brand_id else None,
                    "metric_code": PublicMetricCode.COMPREHENSIVE_RANK.value,
                    "numerator": str(rank_value),
                    "denominator": "1",
                    "metric_value": f"{rank_value}.000000",
                    "prompt_set_version": (
                        scope.eligible.versions.prompt_set_version
                        if scope.eligible.versions
                        else None
                    ),
                    "snapshot_at": None,
                    "completeness_rate": None,
                    "data_date": day.isoformat(),
                    "data_status": "complete",
                    "platform_scope": platform_scope,
                }
            )
    return items
