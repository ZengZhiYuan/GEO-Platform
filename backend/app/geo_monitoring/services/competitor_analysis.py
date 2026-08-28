"""竞品分析页面级聚合服务。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.comprehensive_rankings import (
    order_by_mention_count,
)
from app.geo_monitoring.analysis.metrics import compute_rate
from app.geo_monitoring.analysis.provider_rankings import (
    rank_source_for,
)
from app.geo_monitoring.models import (
    Brand,
    CoreKeyword,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services.dashboard import (
    _select_latest_run,
)
from app.geo_monitoring.services.metadata import (
    list_prompt_types,
    resolve_prompt_type_label,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.observation_models import RunBrandScope
from app.geo_monitoring.services.brand_ranking_engine import (
    build_comprehensive_ranking,
    ranking_scope_for_collection_source,
)
from app.geo_monitoring.services.metric_engine import MetricAggregate, aggregate_brand_metrics
from app.geo_monitoring.services.observation_readers import (
    decimal_str,
    resolve_reader_scope,
)
from app.geo_monitoring.services.brand_scope import configured_metric_key
from app.geo_monitoring.services.observation_scope import (
    EligibleRunScope,
    ObservationScope,
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    observation_scope_payload,
    resolve_observation_scope,
    resolve_scope_mode,
)
from app.geo_monitoring.services.runs import get_run


_COMPETITOR_BRAND_METRICS = (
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


def _brand_agg(
    aggregates: dict[str, MetricAggregate],
    metric_code: str,
    brand_key: str,
) -> MetricAggregate | None:
    prefixed = f"{metric_code}:{brand_key}"
    if prefixed in aggregates:
        return aggregates[prefixed]
    # Single-metric aggregate_brand_metrics returns bare brand keys.
    found = aggregates.get(brand_key)
    if found is not None and found.metric_code == metric_code:
        return found
    return None


def _pick_brand_metric(
    aggregates: dict[str, MetricAggregate],
    metric_code: str,
    *,
    brand: Brand,
    target_brand_id: int,
    brand_key_hint: str | None,
) -> MetricAggregate | None:
    # 稳定配置品牌键优先；target/competitor 统一按 configured:{brand_id} 取数
    primary = _brand_agg(
        aggregates, metric_code, configured_metric_key(brand.id)
    )
    if primary is not None:
        return primary
    if brand.id == target_brand_id:
        return _brand_agg(aggregates, metric_code, "target")
    candidates: list[str] = []
    if brand_key_hint:
        candidates.append(brand_key_hint)
    from app.geo_monitoring.analysis.provider_rankings import normalize_provider_brand_name

    candidates.append(normalize_provider_brand_name(brand.brand_name))
    candidates.append(brand.brand_name)
    for key in candidates:
        found = _brand_agg(aggregates, metric_code, key)
        if found is not None:
            return found
    return None


def _observation_scope_for_competitor(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    prompt_ids: Collection[int] | None = None,
    start_at: datetime | None,
    end_at: datetime | None,
    required_collection_source: str | None = None,
) -> tuple[Any, ObservationScope, dict[str, Any]]:
    project = require_active_project(db, project_id)
    if run_ids is not None:
        selected = _normalize_run_ids(run_ids=run_ids)
        if not selected:
            request = ObservationScopeRequest(
                project_id=project_id,
                run_id=run_id,
                prompt_ids=prompt_ids,
                platform_codes=platform_codes,
                required_collection_source=required_collection_source,
                latest_snapshot=True,
            )
            scope = resolve_observation_scope(db, request)
            mode = resolve_scope_mode(
                run_id=run_id, start_at=None, end_at=None, latest_snapshot=True
            )
            return (
                project,
                scope,
                observation_scope_payload(
                    scope,
                    mode=mode,
                    timezone=project.timezone,
                    start_at=start_at,
                    end_at=end_at,
                ),
            )
        anchor = run_id if run_id is not None else max(selected)
        request = ObservationScopeRequest(
            project_id=project_id,
            anchor_run_id=anchor,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
            required_collection_source=required_collection_source,
            latest_snapshot=False,
        )
        scope = resolve_observation_scope(db, request)
        allowed = set(selected)
        filtered_ids = tuple(rid for rid in scope.eligible.run_ids if rid in allowed)
        if filtered_ids != scope.eligible.run_ids:
            eligible = EligibleRunScope(
                anchor_run_id=scope.eligible.anchor_run_id,
                run_ids=filtered_ids,
                run_dates=tuple(
                    item for item in scope.eligible.run_dates if item[0] in allowed
                ),
                versions=scope.eligible.versions,
                exclusions=scope.eligible.exclusions,
                data_fingerprint=scope.eligible.data_fingerprint,
                scope_meta_fingerprint=scope.eligible.scope_meta_fingerprint,
            )
            scope = ObservationScope(
                project_id=scope.project_id,
                eligible=eligible,
                prompt_ids=scope.prompt_ids,
                platform_codes=scope.platform_codes,
                configured_brand_ids=scope.configured_brand_ids,
                # 手工构造子 scope 必须复制品牌比较范围与指标定义指纹，防止下游静默丢失口径
                brand_comparison_scope=scope.brand_comparison_scope,
                metric_definition_fingerprint=scope.metric_definition_fingerprint,
            )
        mode = "daily_latest" if len(filtered_ids) > 1 else "single_run"
        return (
            project,
            scope,
            observation_scope_payload(
                scope,
                mode=mode,
                timezone=project.timezone,
                start_at=start_at,
                end_at=end_at,
            ),
        )

    return resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
    )


def _identity_id_by_brand_key(
    db: Session, scope: ObservationScope
) -> dict[str, int]:
    if not scope.eligible.run_ids:
        return {}
    rows = (
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(list(scope.eligible.run_ids)),
                RunBrandScope.is_configured.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {row.brand_key_snapshot: int(row.brand_identity_id) for row in rows}


def _brand_key_hints_from_ranks(
    ranks: list[Any],
) -> dict[int, str]:
    return {
        row.brand_id: row.brand_key
        for row in ranks
        if row.brand_id is not None
    }


_RATE_QUANT = Decimal("0.0001")
_RANK_QUANT = Decimal("0.1")
_SCORE_QUANT = Decimal("0.000001")

_RANK_SCOPE_ALL_OBSERVED = "all_observed"
_RANK_SCOPE_CONFIGURED = "configured"
# allRankings 提及榜单固定 scope：仅含被模型排进 allRankings 的品牌
_RANK_SCOPE_ALL_RANKINGS = "all_rankings"
_COLLECTION_SOURCE_MOLIZHISHU = "molizhishu"
# 配置榜按 comprehensive_rank 排序时，空名次居后；该常量仅作排序哨兵，不进入响应。
_RANK_SENTINEL_HIGH = 10**9


@dataclass
class _AggBrandRow:
    brand_id: int
    brand_name: str
    mention_count: int = 0
    mention_numerator: int = 0
    mention_denominator: int = 0
    rank_weighted_sum: Decimal = Decimal("0")
    rank_weight: int = 0
    share_of_voice: Decimal | None = None
    rank_value_sum: Decimal = Decimal("0")
    rank_observation_count: int = 0
    rank_denominator: int = 0
    rank_metric_available: bool = False
    rank_decay_factor: Decimal | None = None
    top1_rate: Decimal | None = None
    # 品牌专属有效回答分母与统一数据状态（unavailable|incomplete|complete）
    eligible_answer_count: int = 0
    data_status: str = "unavailable"


def _decimal_str(value: Decimal | None, *, quant: Decimal = _RATE_QUANT) -> str | None:
    if value is None:
        return None
    return str(value.quantize(quant))


def _rate_str(numerator: int, denominator: int) -> str | None:
    return _decimal_str(compute_rate(numerator, denominator))


# TopN 指标 max_rank 映射；comprehensive_rank 走独立分支，不在该表内。
_RATE_METRIC_MAX_RANK = {
    "top1_rate": 1,
    "top3_rate": 3,
    "top10_rate": 10,
}



def _normalize_platform_codes(platform_codes: list[str] | None) -> list[str] | None:
    if not platform_codes:
        return None
    return list(dict.fromkeys(code.strip() for code in platform_codes if code.strip()))


def _resolve_run(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
) -> MonitorRun | None:
    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
        return run
    return _select_latest_run(db, project_id)


def _load_target_brand(db: Session, project_id: int) -> Brand:
    target = db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalar_one_or_none()
    if target is None:
        raise BusinessException(code=40400, message="目标品牌不存在")
    return target


def _load_competitor_brands(db: Session, project_id: int) -> list[Brand]:
    return list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.brand_type == "competitor",
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
            .order_by(Brand.id)
        )
        .scalars()
        .all()
    )


def _normalize_run_ids(
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
) -> tuple[int, ...]:
    if run_ids is not None:
        return tuple(dict.fromkeys(int(value) for value in run_ids))
    if run_id is not None:
        return (int(run_id),)
    return ()



def _rank_metric_decay_factor(metric: dict[str, Any] | None) -> Decimal | None:
    """读取 rank_competitiveness.decay_factor；缺失或非法返回 None。"""
    if not isinstance(metric, dict):
        return None
    raw = metric.get("decay_factor")
    if raw in (None, ""):
        return None
    try:
        return Decimal(str(raw))
    except (ArithmeticError, ValueError):
        return None



def _allowed_brand_ids(
    target_brand: Brand,
    competitor_brands: list[Brand],
) -> frozenset[int]:
    return frozenset({target_brand.id, *(brand.id for brand in competitor_brands)})


def _validate_time_range(
    start_at: datetime | None,
    end_at: datetime | None,
) -> None:
    if start_at is not None and end_at is not None and start_at > end_at:
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")









def _board_payload(
    bucket: _AggBrandRow,
    *,
    target_brand_id: int,
    comprehensive_rank: int | None = None,
) -> dict[str, Any]:
    average_rank = None
    if bucket.rank_weight > 0:
        average_rank = _decimal_str(
            bucket.rank_weighted_sum / Decimal(bucket.rank_weight),
            quant=_RANK_QUANT,
        )
    rank_score = None
    rank_coverage_rate = None
    if bucket.rank_metric_available and bucket.rank_denominator > 0:
        rank_score = _decimal_str(
            bucket.rank_value_sum / Decimal(bucket.rank_denominator),
            quant=_SCORE_QUANT,
        )
        rank_coverage_rate = _decimal_str(
            Decimal(bucket.rank_observation_count) / Decimal(bucket.rank_denominator),
            quant=_RATE_QUANT,
        )
    return {
        "brand_id": bucket.brand_id,
        "brand_name": bucket.brand_name,
        "mention_rate": _rate_str(bucket.mention_numerator, bucket.mention_denominator),
        "mention_count": bucket.mention_count,
        "average_rank": average_rank,
        "share_of_voice": _decimal_str(bucket.share_of_voice),
        "is_target": bucket.brand_id == target_brand_id,
        "rank_score": rank_score,
        "rank_observation_count": bucket.rank_observation_count,
        "rank_coverage_rate": rank_coverage_rate,
        "comprehensive_rank": comprehensive_rank,
        "top1_rate": _decimal_str(bucket.top1_rate),
        "eligible_answer_count": bucket.eligible_answer_count,
        "data_status": bucket.data_status,
    }



def _build_boards(
    buckets: dict[int, _AggBrandRow],
    *,
    target_brand_id: int,
    rank_by_brand_id: dict[int, int | None] | None = None,
    sort_by_comprehensive_rank: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    rows = [
        _board_payload(
            bucket,
            target_brand_id=target_brand_id,
            comprehensive_rank=(rank_by_brand_id or {}).get(bucket.brand_id),
        )
        for bucket in buckets.values()
    ]

    mention_rate_board = sorted(
        rows,
        key=lambda item: (
            -(Decimal(item["mention_rate"] or "0")),
            -item["mention_count"],
            item["brand_id"],
        ),
    )
    average_rank_board = sorted(
        rows,
        key=lambda item: (
            # 有效平均排名在前，空值居后；同值再按提及率降序、brand_id 升序稳定排序
            item["average_rank"] is None,
            Decimal(item["average_rank"] or "0"),
            -(Decimal(item["mention_rate"] or "0")),
            item["brand_id"],
        ),
    )
    mention_count_board = sorted(
        rows,
        key=lambda item: (-item["mention_count"], item["brand_id"]),
    )
    rank_competitiveness_board = sorted(
        rows,
        key=lambda item: _rank_competitiveness_sort_key(
            item, sort_by_comprehensive_rank=sort_by_comprehensive_rank
        ),
    )
    return {
        "mention_rate": mention_rate_board,
        "average_rank": average_rank_board,
        "rank_competitiveness": rank_competitiveness_board,
        "mention_count": mention_count_board,
    }


def _rank_competitiveness_sort_key(
    item: dict[str, Any],
    *,
    sort_by_comprehensive_rank: bool,
) -> tuple:
    """rank_competitiveness 榜单排序键。

    默认按 rank_score / coverage / 观测数 / 平均排名/ 提及率/ 提及数 回退；
    molizhishu 分支额外前置 comprehensive_rank（空名次居后），保证配置榜次序与
    全品牌榜一致，并保留原有 9 元组作为同分时的稳定回退。
    """
    if sort_by_comprehensive_rank:
        comp_rank = item["comprehensive_rank"]
        comp_prefix = (
            comp_rank is None,
            comp_rank if comp_rank is not None else _RANK_SENTINEL_HIGH,
        )
    else:
        comp_prefix = ()
    return comp_prefix + (
        item["rank_score"] is None,
        -(Decimal(item["rank_score"] or "0")),
        -(Decimal(item["rank_coverage_rate"] or "0")),
        -(Decimal(item["mention_rate"] or "0")),
        -item["rank_observation_count"],
        -item["mention_count"],
        item["average_rank"] is None,
        Decimal(item["average_rank"] or "0"),
        item["brand_id"],
    )


def _empty_payload(
    *,
    run_id: int | None,
    brand_scope: str,
    target_brand: Brand,
    rank_source: str = "local",
    comprehensive_rank_scope: str = _RANK_SCOPE_CONFIGURED,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "brand_scope": brand_scope,
        "comprehensive_rank_scope": comprehensive_rank_scope,
        "rank_source": rank_source,
        "target_brand": {
            "brand_id": target_brand.id,
            "brand_name": target_brand.brand_name,
        },
        "has_analysis_data": False,
        "kpis": {
            "mention_rate": None,
            "mention_count": None,
            "average_rank": None,
            "rank_score": None,
            "rank_observation_count": 0,
            "rank_coverage_rate": None,
            "top1_rate": None,
            "share_of_voice": None,
            "comprehensive_rank": None,
        },
        "boards": {
            "mention_rate": [],
            "average_rank": [],
            "rank_competitiveness": [],
            "mention_count": [],
        },
    }






def _build_competitor_analysis_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    brand_scope: str = "top5",
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """竞品分析页唯一 DB builder（API / 预热 Actor 共用）。"""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) > 1
            else None
        )
        data = get_competitor_analysis(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            brand_scope=brand_scope,
        )
        return data

    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = (
        tuple(scope.run_ids) if scope.mode == "daily_latest" else None
    )
    data = get_competitor_analysis(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        brand_scope=brand_scope,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return data


def _build_global_rank_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    page: int = 1,
    page_size: int = 20,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
    followed_only: bool = False,
) -> dict[str, Any]:
    """全品牌综合排名页唯一 DB builder。"""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) > 1
            else None
        )
        return get_global_rank_competitiveness(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            page=page,
            page_size=page_size,
            followed_only=followed_only,
        )

    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = (
        tuple(scope.run_ids) if scope.mode == "daily_latest" else None
    )
    data = get_global_rank_competitiveness(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        page=page,
        page_size=page_size,
        followed_only=followed_only,
    )
    data["data_scope"] = scope_payload(scope)
    return data


def get_competitor_analysis(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    prompt_ids: Collection[int] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    brand_scope: str = "top5",
    frozen_brand_scope: Any | None = None,
) -> dict[str, Any]:
    """Aggregate competitor KPIs/boards from ObservationScope + Metric Engine."""
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)
    normalized_scope = brand_scope
    platform_codes = _normalize_platform_codes(platform_codes)
    target_brand = _load_target_brand(db, project_id)
    competitor_brands = _load_competitor_brands(db, project_id)

    _project, scope, data_scope = _observation_scope_for_competitor(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )
    # 竞品指标统一入口：附加品牌比较范围（每品牌专属分母口径）；
    # 报告/重试传 frozen_brand_scope 时严格复用冻结竞品集合
    scope = attach_brand_comparison_scope(
        db, scope, frozen_scope=frozen_brand_scope
    )
    anchor_id = scope.eligible.anchor_run_id
    run = get_run(db, anchor_id) if anchor_id is not None else None
    rank_source = (
        rank_source_for(run.collection_source) if run is not None else "local"
    )
    is_molizhishu = (
        run is not None and run.collection_source == _COLLECTION_SOURCE_MOLIZHISHU
    )
    comprehensive_rank_scope = (
        _RANK_SCOPE_ALL_OBSERVED if is_molizhishu else _RANK_SCOPE_CONFIGURED
    )
    if not scope.eligible.run_ids or run is None:
        payload = _empty_payload(
            run_id=anchor_id,
            brand_scope=normalized_scope,
            target_brand=target_brand,
            rank_source=rank_source,
            comprehensive_rank_scope=comprehensive_rank_scope,
        )
        payload["data_scope"] = data_scope
        return payload

    brand_aggs = aggregate_brand_metrics(
        db, scope, list(_COMPETITOR_BRAND_METRICS), ()
    )
    ranks = build_comprehensive_ranking(
        db,
        scope,
        ranking_scope=ranking_scope_for_collection_source(
            run.collection_source if run is not None else None
        ),
    )
    rank_by_brand_id = {
        row.brand_id: row.comprehensive_rank
        for row in ranks
        if row.brand_id is not None
    }
    key_hints = _brand_key_hints_from_ranks(ranks)
    buckets: dict[int, _AggBrandRow] = {}
    for brand in [target_brand, *competitor_brands]:
        hint = key_hints.get(brand.id)
        mention = _pick_brand_metric(
            brand_aggs,
            "mention_rate",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        average = _pick_brand_metric(
            brand_aggs,
            "average_rank",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        score = _pick_brand_metric(
            brand_aggs,
            "rank_score",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        sov = _pick_brand_metric(
            brand_aggs,
            "share_of_voice",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        top1 = _pick_brand_metric(
            brand_aggs,
            "top1_rate",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        avg_val = average.metric_value if average is not None else None
        avg_n = int(average.numerator) if average and average.numerator is not None else 0
        score_val = score.metric_value if score is not None else None
        score_d = int(score.denominator) if score and score.denominator is not None else 0
        buckets[brand.id] = _AggBrandRow(
            brand_id=brand.id,
            brand_name=brand.brand_name,
            mention_count=int(mention.numerator)
            if mention and mention.numerator is not None
            else 0,
            mention_numerator=int(mention.numerator)
            if mention and mention.numerator is not None
            else 0,
            mention_denominator=int(mention.denominator)
            if mention and mention.denominator is not None
            else 0,
            rank_weighted_sum=(avg_val or Decimal("0")) * Decimal(avg_n)
            if avg_n
            else Decimal("0"),
            rank_weight=avg_n,
            share_of_voice=sov.metric_value if sov is not None else None,
            rank_value_sum=(score_val or Decimal("0")) * Decimal(score_d)
            if score_d
            else Decimal("0"),
            rank_observation_count=int(score.numerator)
            if score and score.numerator is not None
            else 0,
            rank_denominator=score_d,
            rank_metric_available=score_val is not None,
            top1_rate=top1.metric_value if top1 is not None else None,
            eligible_answer_count=int(mention.denominator)
            if mention and mention.denominator is not None
            else 0,
            data_status=mention.data_status if mention is not None else "unavailable",
        )

    boards = _build_boards(
        buckets,
        target_brand_id=target_brand.id,
        rank_by_brand_id=rank_by_brand_id,
        sort_by_comprehensive_rank=is_molizhishu,
    )
    target_bucket = buckets[target_brand.id]
    target_row = _board_payload(
        target_bucket,
        target_brand_id=target_brand.id,
        comprehensive_rank=rank_by_brand_id.get(target_brand.id),
    )
    top1 = _brand_agg(
        brand_aggs, "top1_rate", configured_metric_key(target_brand.id)
    )
    top1_rate = decimal_str(top1.metric_value) if top1 is not None else None
    return {
        "run_id": run.id,
        "brand_scope": normalized_scope,
        "comprehensive_rank_scope": comprehensive_rank_scope,
        "rank_source": rank_source,
        # 审计指纹：品牌比较范围与指标定义口径（报告/缓存输入 hash 使用）
        "brand_comparison_fingerprint": (
            scope.brand_comparison_scope.fingerprint
            if scope.brand_comparison_scope is not None
            else None
        ),
        "metric_definition_fingerprint": scope.metric_definition_fingerprint,
        "target_brand": {
            "brand_id": target_brand.id,
            "brand_name": target_brand.brand_name,
        },
        "has_analysis_data": True,
        "kpis": {
            "mention_rate": target_row["mention_rate"],
            "mention_count": target_row["mention_count"],
            "average_rank": target_row["average_rank"],
            "rank_score": target_row["rank_score"],
            "rank_observation_count": target_row["rank_observation_count"],
            "rank_coverage_rate": target_row["rank_coverage_rate"],
            "top1_rate": top1_rate,
            "share_of_voice": target_row["share_of_voice"],
            "comprehensive_rank": rank_by_brand_id.get(target_brand.id),
            "eligible_answer_count": target_row["eligible_answer_count"],
            "data_status": target_row["data_status"],
        },
        "boards": boards,
        "data_scope": data_scope,
    }



def _normalize_prompt_ids(
    prompt_ids: Collection[int] | None,
) -> tuple[int, ...] | None:
    """归一化 Prompt ID：None 透传；否则去重 + 升序 int 元组。"""
    if prompt_ids is None:
        return None
    return tuple(sorted({int(value) for value in prompt_ids}))


def _validate_prompt_ids_for_run(
    db: Session,
    *,
    project_id: int,
    run: MonitorRun,
    prompt_ids: tuple[int, ...] | None,
) -> None:
    """校验 Prompt 归属：每个 ID 必须属于锚点 Run 的 PromptSet 且未被软删，
    且该 PromptSet 归属当前项目。任一不满足 -> BusinessException(40400)。"""
    if not prompt_ids:
        return
    matched = set(
        db.execute(
            select(Prompt.id)
            .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
            .where(
                Prompt.id.in_(prompt_ids),
                Prompt.prompt_set_id == run.prompt_set_id,
                Prompt.is_deleted.is_(False),
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
            )
        ).scalars()
    )
    if matched != set(prompt_ids):
        raise BusinessException(
            code=40400,
            message="提示词不存在或不属于当前数据范围",
        )


@dataclass(frozen=True)
class _CompetitorMetricPromptMeta:
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    prompt_sort_order: int
    core_keyword_id: int
    core_keyword: str
    core_keyword_sort_order: int


@dataclass(frozen=True)
class _CompetitorMetricPromptGroup:
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    core_keyword_sort_order: int
    prompts: tuple[_CompetitorMetricPromptMeta, ...]


def _load_competitor_metric_prompt_metas(
    db: Session,
    *,
    project_id: int,
    run: MonitorRun | None,
    prompt_ids: tuple[int, ...],
) -> tuple[_CompetitorMetricPromptMeta, ...]:
    """单次联表查询加载 Prompt 元数据，并构造分组用 meta。

    Prompt 归属集合只由 Prompt + PromptSet 决定；keyword=None、跨项目或软删除核心词
    在构造 meta 时统一报 422（提示词缺少有效意图或核心词），不误报为 Prompt 40400。
    """
    statement = (
        select(Prompt, CoreKeyword)
        .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
        .outerjoin(CoreKeyword, CoreKeyword.id == Prompt.core_keyword_id)
        .where(
            Prompt.id.in_(prompt_ids),
            Prompt.is_deleted.is_(False),
            PromptSet.project_id == project_id,
            PromptSet.is_deleted.is_(False),
        )
    )
    if run is not None:
        statement = statement.where(Prompt.prompt_set_id == run.prompt_set_id)
    else:
        statement = statement.where(PromptSet.status == "active")

    rows_by_id = {
        prompt.id: (prompt, keyword)
        for prompt, keyword in db.execute(statement).all()
    }
    if set(rows_by_id) != set(prompt_ids):
        raise BusinessException(
            code=40400,
            message="提示词不存在或不属于当前数据范围",
        )

    metas = []
    for prompt_id in prompt_ids:
        prompt, keyword = rows_by_id[prompt_id]
        prompt_type = (prompt.prompt_type or "").strip()
        if (
            not prompt_type
            or prompt.core_keyword_id is None
            or keyword is None
            or keyword.project_id != project_id
            or keyword.is_deleted
        ):
            raise BusinessException(code=422, message="提示词缺少有效意图或核心词")
        metas.append(
            _CompetitorMetricPromptMeta(
                prompt_id=prompt.id,
                prompt_text=prompt.prompt_text,
                prompt_type=prompt_type,
                prompt_type_label=resolve_prompt_type_label(prompt_type),
                prompt_sort_order=int(prompt.sort_order or 0),
                core_keyword_id=keyword.id,
                core_keyword=keyword.keyword,
                core_keyword_sort_order=int(keyword.sort_order or 0),
            )
        )
    return tuple(metas)


def _prompt_type_order() -> dict[str, int]:
    """以 list_prompt_types() 的声明顺序作为意图字典序依据。

    每个 item 的 code 与 compatible_values 全部映射到同一个索引，使别名也能参与排序。
    """
    order: dict[str, int] = {}
    for index, item in enumerate(list_prompt_types()["items"]):
        values = [item["code"], *item["compatible_values"]]
        for value in values:
            order[str(value).strip().lower()] = index
    return order


def _group_competitor_metric_prompts(
    metas: tuple[_CompetitorMetricPromptMeta, ...],
    *,
    result_level: str,
) -> tuple[_CompetitorMetricPromptGroup, ...]:
    """按 (意图, 核心词) 分组并确定性排序。

    core_keyword 模式允许多组；prompt 模式要求所有 prompt 必须属于同一核心词和同一意图，
    否则报 422。组间按 意图声明顺序 → CoreKeyword.sort_order → core_keyword_id 排序；
    组内按 Prompt.sort_order → prompt_id 排序。
    """
    grouped: dict[tuple[str, int], list[_CompetitorMetricPromptMeta]] = defaultdict(list)
    for meta in metas:
        grouped[(meta.prompt_type, meta.core_keyword_id)].append(meta)
    if result_level == "prompt" and len(grouped) != 1:
        raise BusinessException(
            code=422,
            message="prompt 模式下 prompt_ids 必须属于同一核心词和同一意图",
        )
    intent_order = _prompt_type_order()
    groups = [
        _CompetitorMetricPromptGroup(
            prompt_type=items[0].prompt_type,
            prompt_type_label=items[0].prompt_type_label,
            core_keyword_id=items[0].core_keyword_id,
            core_keyword=items[0].core_keyword,
            core_keyword_sort_order=items[0].core_keyword_sort_order,
            prompts=tuple(
                sorted(
                    items, key=lambda item: (item.prompt_sort_order, item.prompt_id)
                )
            ),
        )
        for items in grouped.values()
    ]
    return tuple(
        sorted(
            groups,
            key=lambda group: (
                intent_order.get(group.prompt_type.lower(), len(intent_order)),
                group.core_keyword_sort_order,
                group.core_keyword_id,
            ),
        )
    )





def _valid_question_list_for_group(
    prompts: tuple[_CompetitorMetricPromptMeta, ...],
) -> list[int]:
    """请求落入该组的全部 prompt_id（组内已按 sort_order → prompt_id 排序）。

    与自然样本池无关：不反查核心词下未传入的 Prompt，也不因品牌导向/无回答剔除。
    """
    return [prompt.prompt_id for prompt in prompts]



def get_competitor_metric_table(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int],
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
    result_level: str,
) -> dict[str, Any]:
    """Competitor metric table from ObservationScope + Metric Engine / ranking."""
    require_active_project(db, project_id)
    brands = [
        _load_target_brand(db, project_id),
        *_load_competitor_brands(db, project_id),
    ]
    target_brand = brands[0]
    selected_run_ids = _normalize_run_ids(run_ids=run_ids)
    normalized_prompt_ids = _normalize_prompt_ids(prompt_ids)
    if not normalized_prompt_ids:
        raise BusinessException(code=422, message="prompt_ids 为必填参数")
    run = _resolve_run(db, project_id, run_id=run_id) if run_id is not None else None
    metas = _load_competitor_metric_prompt_metas(
        db,
        project_id=project_id,
        run=run,
        prompt_ids=normalized_prompt_ids,
    )
    groups = _group_competitor_metric_prompts(metas, result_level=result_level)

    _project, base_scope, _data_scope = _observation_scope_for_competitor(
        db,
        project_id,
        run_id=run_id,
        run_ids=selected_run_ids if selected_run_ids else None,
        platform_codes=_normalize_platform_codes(platform_codes),
        prompt_ids=normalized_prompt_ids,
        start_at=None,
        end_at=None,
    )
    base_scope = attach_brand_comparison_scope(db, base_scope)

    def _metric_for_prompts(prompt_id_list: list[int]) -> dict[str, Any]:
        scoped = ObservationScope(
            project_id=base_scope.project_id,
            eligible=base_scope.eligible,
            prompt_ids=tuple(sorted(set(prompt_id_list))),
            platform_codes=base_scope.platform_codes,
            configured_brand_ids=base_scope.configured_brand_ids,
            # 手工构造 Prompt 子 scope 必须复制品牌比较范围与指标定义指纹
            brand_comparison_scope=base_scope.brand_comparison_scope,
            metric_definition_fingerprint=base_scope.metric_definition_fingerprint,
        )
        if metric == "comprehensive_rank":
            ranks = build_comprehensive_ranking(
                db,
                scoped,
                ranking_scope=ranking_scope_for_collection_source(
                    run.collection_source if run is not None else None
                ),
            )
            by_id = {row.brand_id: row for row in ranks if row.brand_id is not None}
            brand_rows = []
            for brand in brands:
                row = by_id.get(brand.id)
                brand_rows.append(
                    {
                        "brand_id": brand.id,
                        "brand_name": brand.brand_name,
                        "brand_type": "target"
                        if brand.id == target_brand.id
                        else "competitor",
                        "value": int(row.comprehensive_rank)
                        if row is not None and row.comprehensive_rank is not None
                        else None,
                    }
                )
            organic = ranks[0].rank_denominator if ranks else 0
            return {"valid_answer_count": organic, "brands": brand_rows}

        metric_code = metric
        aggs = aggregate_brand_metrics(db, scoped, [metric_code], ())
        ranks = build_comprehensive_ranking(db, scoped, ranking_scope="configured")
        hints = _brand_key_hints_from_ranks(ranks)
        brand_rows = []
        organic = 0
        for brand in brands:
            agg = _pick_brand_metric(
                aggs,
                metric_code,
                brand=brand,
                target_brand_id=target_brand.id,
                brand_key_hint=hints.get(brand.id),
            )
            if agg is not None and agg.denominator is not None:
                organic = max(organic, int(agg.denominator))
            value = None
            if agg is not None and agg.metric_value is not None:
                if metric_code in {"mention_rate", "top1_rate", "top3_rate", "top10_rate"}:
                    value = decimal_str(agg.metric_value)
                else:
                    value = decimal_str(agg.metric_value)
            brand_rows.append(
                {
                    "brand_id": brand.id,
                    "brand_name": brand.brand_name,
                    "brand_type": "target"
                    if brand.id == target_brand.id
                    else "competitor",
                    "value": value,
                    # 分组后重新计算的品牌专属分母与统一数据状态
                    "eligible_answer_count": int(agg.denominator)
                    if agg is not None and agg.denominator is not None
                    else 0,
                    "data_status": agg.data_status if agg is not None else "unavailable",
                }
            )
        return {"valid_answer_count": organic, "brands": brand_rows}

    if result_level == "core_keyword":
        items = []
        for group in groups:
            prompt_id_list = [p.prompt_id for p in group.prompts]
            metric_item = _metric_for_prompts(prompt_id_list)
            items.append(
                {
                    "prompt_type": group.prompt_type,
                    "prompt_type_label": group.prompt_type_label,
                    "core_keyword_id": group.core_keyword_id,
                    "core_keyword": group.core_keyword,
                    "valid_question_list": _valid_question_list_for_group(group.prompts),
                    **metric_item,
                }
            )
        return {"result_level": "core_keyword", "items": items}

    group = groups[0]
    items = []
    for prompt in group.prompts:
        metric_item = _metric_for_prompts([prompt.prompt_id])
        items.append(
            {
                "prompt_id": prompt.prompt_id,
                "prompt_text": prompt.prompt_text,
                **metric_item,
            }
        )
    return {
        "result_level": "prompt",
        "prompt_type": group.prompt_type,
        "prompt_type_label": group.prompt_type_label,
        "core_keyword_id": group.core_keyword_id,
        "core_keyword": group.core_keyword,
        "items": items,
    }



def _build_competitor_metric_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    prompt_ids: Collection[int],
    platform_codes: list[str] | None,
    metric: str,
    result_level: str,
) -> dict[str, Any]:
    """精简竞品指标 scope builder（公开 API 使用）。"""
    if isinstance(scope, ObservationScope):
        return get_competitor_metric_table(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=tuple(scope.eligible.run_ids),
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
            metric=metric,
            result_level=result_level,
        )
    return get_competitor_metric_table(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=tuple(scope.run_ids),
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        metric=metric,
        result_level=result_level,
    )


def _load_current_brand_types(
    db: Session,
    *,
    project_id: int,
    brand_ids: Collection[int],
) -> dict[int, str]:
    """加载当前项目下 active 且未软删品牌的 brand_type 映射。

    UI 标签事实（is_target / is_followed_competitor）只由该映射决定；
    candidate / disabled / 软删除 / 未知品牌均不在映射中，统一得到 (False, False)。
    历史 Provider 行的 is_target 不作为标签来源。
    """
    if not brand_ids:
        return {}
    return dict(
        db.execute(
            select(Brand.id, Brand.brand_type).where(
                Brand.project_id == project_id,
                Brand.id.in_(tuple(brand_ids)),
                Brand.status == "active",
                Brand.is_deleted.is_(False),
            )
        ).all()
    )


def get_global_rank_competitiveness(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
    followed_only: bool = False,
) -> dict[str, Any]:
    """All-mentioned brand ranking page from ObservationBrand + ranking engine.

    followed_only=True 时仅保留目标品牌与当前 active 竞品行；名次保持全池名次，
    过滤后可能出现跳号（如 1、3、5），不重排。
    """
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)
    platform_codes = _normalize_platform_codes(platform_codes)
    normalized_prompt_ids = _normalize_prompt_ids(prompt_ids)

    _project, scope, data_scope = _observation_scope_for_competitor(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=normalized_prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )
    anchor_id = scope.eligible.anchor_run_id
    run = get_run(db, anchor_id) if anchor_id is not None else None
    if run is None:
        payload = _empty_mentioned_brand_ranking_envelope(page=page, page_size=page_size)
        payload["data_scope"] = data_scope
        return payload

    _validate_prompt_ids_for_run(
        db,
        project_id=project_id,
        run=run,
        prompt_ids=normalized_prompt_ids,
    )
    if run.collection_source != _COLLECTION_SOURCE_MOLIZHISHU:
        payload = _empty_mentioned_brand_ranking_envelope(page=page, page_size=page_size)
        payload["data_scope"] = data_scope
        return payload

    ranks = build_comprehensive_ranking(db, scope, ranking_scope="all")
    # Keep allRankings-mentioned semantics: only brands observed with global flag.
    # Rank rows already come from rank_no histograms; filter provider+configured that
    # appeared in organic pool. Zero-filled configured brands without observations
    # are excluded from the all_rankings mention board.
    mentioned = [
        row
        for row in ranks
        if row.rank_observation_count > 0
    ]
    ordered = order_by_mention_count(mentioned)
    brand_types = _load_current_brand_types(
        db,
        project_id=project_id,
        brand_ids=[row.brand_id for row, _ in ordered if row.brand_id is not None],
    )
    identity_ids = _identity_id_by_brand_key(db, scope)
    items = []
    for row, mention_rank in ordered:
        item = {
            "mention_rank": mention_rank,
            "brand_id": row.brand_id,
            "brand_name": row.brand_name,
            "is_target": brand_types.get(row.brand_id) == "target"
            if row.brand_id is not None
            else False,
            "is_followed_competitor": brand_types.get(row.brand_id) == "competitor"
            if row.brand_id is not None
            else False,
            "mention_answer_count": row.rank_observation_count,
            "mention_rate": _decimal_str(row.rank_coverage_rate, quant=_RATE_QUANT),
            "average_rank": _decimal_str(row.average_rank, quant=_RANK_QUANT),
            "rank_score": _decimal_str(row.rank_score, quant=_SCORE_QUANT),
            "comprehensive_rank": row.comprehensive_rank,
            "brand_identity_id": None
            if row.brand_id is not None
            else identity_ids.get(row.brand_key),
        }
        items.append(item)
    if followed_only:
        items = [
            item
            for item in items
            if item["is_target"] or item["is_followed_competitor"]
        ]

    start_index = (page - 1) * page_size
    organic = next(
        (
            row.rank_denominator
            for row in ranks
            if row.rank_denominator
        ),
        0,
    )
    return {
        "items": items[start_index : start_index + page_size],
        "valid_answer_count": organic,
        "total": len(items),
        "page": page,
        "page_size": page_size,
        "cohort_size": len(items),
        "ranking_scope": _RANK_SCOPE_ALL_RANKINGS,
        "data_scope": data_scope,
    }



def _empty_mentioned_brand_ranking_envelope(
    *, page: int, page_size: int
) -> dict[str, Any]:
    """allRankings 提及榜单统一空响应：与非空响应共享同一组键。"""
    return {
        "items": [],
        "valid_answer_count": 0,
        "total": 0,
        "page": page,
        "page_size": page_size,
        "cohort_size": 0,
        "ranking_scope": _RANK_SCOPE_ALL_RANKINGS,
    }
