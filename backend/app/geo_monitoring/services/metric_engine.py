"""Unified Metric Engine over ObservationScope + Metric Registry.

Aggregation is SQL conditional aggregation (``count(distinct Observation.id)`` /
``CASE``), not Python row-loads. Day-level Trends use day-grouped SQL.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace as dataclass_replace
from datetime import date
from decimal import Decimal
from typing import Literal, cast

from sqlalchemy import (
    BigInteger,
    Integer,
    String,
    and_,
    case,
    exists,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement

from app.geo_monitoring.analysis.comprehensive_rankings import (
    assign_competition_ranks,
    metric_sort_key,
)
from app.geo_monitoring.analysis.metric_registry import (
    METRIC_DEFINITIONS,
    MetricDefinition,
)
from app.geo_monitoring.models import Prompt
from app.geo_monitoring.observation_models import (
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.brand_scope import configured_metric_key
from app.geo_monitoring.services.observation_scope import ObservationScope

SentimentOutcome = Literal[
    "positive",
    "neutral",
    "negative",
    "mixed",
    "not_mentioned",
    "unavailable",
]

DataStatus = Literal["complete", "incomplete", "unavailable"]

_VALID_SENTIMENT_LABELS = frozenset({"positive", "neutral", "negative", "mixed"})


@dataclass(frozen=True)
class MetricQuality:
    expected_count: int
    collected_answer_count: int
    valid_answer_count: int
    organic_answer_count: int
    brand_directed_answer_count: int
    collection_completeness_rate: Decimal | None
    answer_validity_rate: Decimal | None
    usable_answer_rate: Decimal | None
    analyzer_coverage: Mapping[str, Decimal | None]


@dataclass(frozen=True)
class SentimentSampleStats:
    """Presence 样本池的原始整数计数（只读，不落库）。

    ``mentioned_answer_count`` 为 D，``analyzed_answer_count`` 为 K，
    ``unavailable_answer_count`` 为 D-K。比率必须由这些原始计数计算，
    不得从覆盖率或四舍五入后的字符串反推。
    """

    mentioned_answer_count: int
    analyzed_answer_count: int
    unavailable_answer_count: int

    def __post_init__(self) -> None:
        if self.mentioned_answer_count < 0 or self.analyzed_answer_count < 0:
            raise ValueError("sentiment sample counts must be non-negative")
        if self.analyzed_answer_count > self.mentioned_answer_count:
            raise ValueError("analyzed answers cannot exceed mentioned answers")
        if self.unavailable_answer_count != (
            self.mentioned_answer_count - self.analyzed_answer_count
        ):
            raise ValueError("unavailable answers must equal mentioned - analyzed")


@dataclass(frozen=True)
class MetricAggregate:
    metric_code: str
    metric_version: int
    group_key: tuple[object, ...]
    numerator: Decimal | None
    denominator: Decimal | None
    metric_value: Decimal | None
    data_status: DataStatus
    quality: MetricQuality
    sentiment_sample_stats: SentimentSampleStats | None = None


def classify_target_sentiment_outcome(
    target: ObservationBrand | None,
    brand_state: ObservationAnalysisState,
    sentiment_state: ObservationAnalysisState | None,
) -> SentimentOutcome:
    if brand_state.status != "success":
        return "unavailable"
    if target is None:
        raise ValueError("successful brand analysis is missing target fact")
    if not target.is_mentioned:
        return "not_mentioned"
    if (
        sentiment_state is None
        or sentiment_state.status != "success"
        or target.sentiment_label is None
    ):
        return "unavailable"
    if target.sentiment_label not in _VALID_SENTIMENT_LABELS:
        raise ValueError("unsupported target sentiment label")
    return cast(SentimentOutcome, target.sentiment_label)


def aggregate_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> MetricAggregate | list[MetricAggregate]:
    group_fields = tuple(group_by)
    quality_by_group = _sql_quality_by_group(db, scope, group_fields)
    overall_quality = quality_by_group.get((), _empty_quality())

    results: list[MetricAggregate] = []
    sentiment_codes = [
        code
        for code in metric_codes
        if _require_definition(code).executor_code
        in {"sentiment_outcome_rate", "sentiment_presence_rate"}
    ]
    citation_codes = [
        code
        for code in metric_codes
        if _require_definition(code).executor_code == "citation_rate"
    ]

    sentiment_rows: dict[str, list[MetricAggregate]] = {}
    if sentiment_codes:
        sentiment_rows = _sql_sentiment_metrics(
            db, scope, sentiment_codes, group_fields, quality_by_group
        )

    citation_rows: dict[str, list[MetricAggregate]] = {}
    if citation_codes:
        citation_rows = _sql_citation_metrics(
            db, scope, citation_codes, group_fields, quality_by_group
        )

    for code in metric_codes:
        definition = _require_definition(code)
        if definition.executor_code in {
            "sentiment_outcome_rate",
            "sentiment_presence_rate",
        }:
            results.extend(sentiment_rows.get(code, []))
            continue
        if definition.executor_code == "citation_rate":
            results.extend(citation_rows.get(code, []))
            continue
        if definition.requires_brand and (
            definition.executor_code.startswith("brand_")
            or definition.executor_code == "comprehensive_rank"
        ):
            results.append(
                _aggregate_with_null_value(
                    definition, overall_quality, group_key=()
                )
            )
            continue
        results.append(
            _aggregate_with_null_value(definition, overall_quality, group_key=())
        )

    if len(metric_codes) == 1 and not group_by:
        return results[0]
    return results


def count_valid_answers_by_prompt(
    db: Session, scope: ObservationScope
) -> dict[int, int]:
    """按 prompt_id 统计有效回答数（status=success && is_valid=True）。

    供报告样本规模按核心词归组使用；无数据返回空 dict。
    """
    quality_by_group = _sql_quality_by_group(db, scope, ("prompt_id",))
    return {
        int(key[0]): quality.valid_answer_count
        for key, quality in quality_by_group.items()
    }


def aggregate_brand_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> dict[str, MetricAggregate]:
    if group_by:
        raise ValueError("aggregate_brand_metrics does not support group_by yet")
    quality = _sql_quality_by_group(db, scope, ()).get((), _empty_quality())
    definitions = [_require_definition(code) for code in metric_codes]
    for definition in definitions:
        if not definition.requires_brand:
            raise ValueError(f"{definition.metric_code} is not a brand metric")

    members = _brand_stat_members(scope)
    if members is not None:
        # 新口径：品牌比较范围成员表 + 每品牌专属分母（一次 SQL，无逐品牌查询）。
        stats_by_scope: dict[str, dict[str, _BrandStat]] = {}
        for sample_scope, scoped_defs in _group_brand_definitions(definitions).items():
            stats_by_scope[sample_scope] = _sql_member_stats_for_scope(
                db, scope, members, sample_scope, scoped_defs
            )
        out: dict[str, MetricAggregate] = {}
        for definition in definitions:
            brand_rows = _member_aggregates_from_stats(
                definition,
                members,
                stats_by_scope[definition.sample_scope],
                quality=quality,
            )
            if len(metric_codes) == 1:
                out.update(brand_rows)
            else:
                for brand_key, aggregate in brand_rows.items():
                    out[f"{definition.metric_code}:{brand_key}"] = aggregate
        return out

    cohort = _sql_cohort_brand_keys(db, scope)

    # One SQL stats pass per sample_scope, with distinct top-N columns for every
    # requested n (so top1/top3/top10 stay correct when batched together).
    legacy_stats_by_scope: dict[str, dict[str, _BrandStat]] = {}
    for sample_scope, scoped_defs in _group_brand_definitions(definitions).items():
        legacy_stats_by_scope[sample_scope] = _sql_brand_stats_for_scope(
            db, scope, sample_scope, scoped_defs
        )

    out = {}
    for definition in definitions:
        brand_rows = _brand_aggregates_from_stats(
            definition,
            cohort,
            quality,
            legacy_stats_by_scope[definition.sample_scope],
        )
        if len(metric_codes) == 1:
            out.update(brand_rows)
        else:
            for brand_key, aggregate in brand_rows.items():
                out[f"{definition.metric_code}:{brand_key}"] = aggregate
    return out


def aggregate_brand_metrics_by_day(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
) -> dict[date, dict[str, MetricAggregate]]:
    """Day-grouped brand metrics for year-daily Trends (one SQL set, not N loads)."""
    if not metric_codes:
        return {}

    partitions = _day_partitions(scope)
    if not partitions:
        return {}

    definitions = [_require_definition(code) for code in metric_codes]
    for definition in definitions:
        if not definition.requires_brand:
            raise ValueError(f"{definition.metric_code} is not a brand metric")

    members = _brand_stat_members(scope)
    if members is not None:
        # 无额外维度的成员路径直接委托多维实现，避免同一套日合并逻辑两份。
        grouped = aggregate_brand_metrics_by_day_filters(
            db, scope, metric_codes, group_by=()
        )
        aggregated: dict[date, dict[str, MetricAggregate]] = {
            day: {} for day, _ in partitions
        }
        for aggregate in grouped.get((), []):
            day = cast(date, aggregate.group_key[0])
            brand_key = cast(str, aggregate.group_key[-1])
            # 保持既有读取契约：day 是外层键，group_key 仍为 (member_key,)。
            day_aggregate = dataclass_replace(aggregate, group_key=(brand_key,))
            day_rows = aggregated.setdefault(day, {})
            if len(metric_codes) == 1:
                day_rows[brand_key] = day_aggregate
            else:
                day_rows[f"{aggregate.metric_code}:{brand_key}"] = day_aggregate
        return aggregated

    quality_by_day = _sql_quality_by_day(db, scope)
    cohort = _sql_cohort_brand_keys(db, scope)
    legacy_stats_by_scope: dict[str, dict[date, dict[str, _BrandStat]]] = {}
    for sample_scope, scoped_defs in _group_brand_definitions(definitions).items():
        legacy_stats_by_scope[sample_scope] = _sql_brand_day_stats_for_scope(
            db, scope, sample_scope, scoped_defs
        )

    legacy_out: dict[date, dict[str, MetricAggregate]] = {
        day: {} for day, _ in partitions
    }
    for definition in definitions:
        day_stats = legacy_stats_by_scope[definition.sample_scope]
        for day, _run_ids in partitions:
            quality = quality_by_day.get((day,), _empty_quality())
            day_rows = _brand_aggregates_from_stats(
                definition, cohort, quality, day_stats.get(day, {})
            )
            if len(metric_codes) == 1:
                legacy_out[day].update(day_rows)
            else:
                for brand_key, aggregate in day_rows.items():
                    legacy_out[day][f"{definition.metric_code}:{brand_key}"] = aggregate
    return legacy_out


def _require_definition(metric_code: str) -> MetricDefinition:
    definition = METRIC_DEFINITIONS.get(metric_code)
    if definition is None:
        raise KeyError(f"unknown metric_code: {metric_code}")
    return definition


MetricGroupDimension = Literal["core_keyword_id", "platform_code"]

_SUPPORTED_GROUP_DIMENSIONS = frozenset({"core_keyword_id", "platform_code"})

# 综合排名输入列：与 compute_comprehensive_brand_ranks 的排序键同源。
_RANK_INPUT_DEFINITIONS = ("rank_score", "rank_coverage_rate", "average_rank")


def aggregate_brand_metrics_by_day_filters(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    *,
    group_by: Sequence[MetricGroupDimension],
) -> dict[tuple[object, ...], list[MetricAggregate]]:
    """按指定维度批量聚合，统一排除品牌导向问题。

    自然样本池固定为 Metric Registry 的 ``organic_brand``（
    ``Observation.contains_brand = false``）：八项品牌指标及其分母共享同一
    过滤口径，品牌导向问题只进入 ``MetricQuality.brand_directed_answer_count``。

    返回 ``{分组维度值元组: [MetricAggregate, ...]}``：外层键按 ``group_by``
    给定顺序取值（``core_keyword_id`` 为 ``None`` 表示「未归类」）；内层覆盖
    所有请求指标 × 所有自然日 × 所有冻结品牌成员，每个聚合的
    ``group_key`` 为 ``(day, *分组维度值, member_key)``。

    无额外维度时覆盖 scope 的每个自然日（含无观测日）；带维度时只覆盖实际
    存在的组合。查询形状固定：每维度组合一次分母集合 + 一次成员统计 + 一次
    每日质量，不随核心词 × 平台 × 指标 × 日期数增长。

    ``scope`` 必须已附加冻结品牌比较范围（``attach_brand_comparison_scope``）；
    ``comprehensive_rank`` 在同一分组内对目标品牌与冻结竞品集合排名。
    """
    dimensions = _validated_group_dimensions(group_by)
    if not metric_codes:
        return {}

    partitions = _day_partitions(scope)
    if not partitions:
        return {}

    return _aggregate_brand_metrics_by_cells(
        db,
        scope,
        metric_codes,
        dimensions=dimensions,
        run_key=_run_day_map(scope),
        empty_cells=[(day,) for day, _run_ids in partitions],
    )


def aggregate_brand_metrics_by_period_filters(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    *,
    group_by: Sequence[MetricGroupDimension],
    period_of_run: Mapping[int, str],
) -> dict[tuple[object, ...], list[MetricAggregate]]:
    """按业务周期（本期 / 对比期）批量聚合，口径与日聚合完全一致。

    与 ``aggregate_brand_metrics_by_day_filters`` 的唯一区别是单元格首键：本函数
    按 ``period_of_run`` 给出的周期归属跨自然日池化，先对分子分母（以及排名类
    指标的输入统计）求和再重算指标值，绝不做「每日指标值的平均」。

    返回 ``{分组维度值元组: [MetricAggregate, ...]}``（与日口径同一形状，首键
    不进入外层键）；每个聚合的 ``group_key`` 为
    ``(周期标签, *分组维度值, member_key)``。本期与对比期来自同一份 Run 集的两组
    单元格，``share_of_voice`` 与 ``comprehensive_rank`` 都在各自周期内重算，
    不跨期混合。

    ``period_of_run`` 必须覆盖 scope 内全部 Run（缺失即调用方 bug，显式失败，
    避免周期单元格静默少算）；键值一律为非空字符串周期标签。
    """
    dimensions = _validated_group_dimensions(group_by)
    if not metric_codes:
        return {}
    covered = {int(run_id) for run_id in scope.eligible.run_ids}
    missing = sorted(covered - {int(run_id) for run_id in period_of_run})
    if missing:
        raise ValueError(f"period_of_run missing run ids: {missing}")
    return _aggregate_brand_metrics_by_cells(
        db,
        scope,
        metric_codes,
        dimensions=dimensions,
        run_key=period_of_run,
        empty_cells=[
            (period,) for period in sorted(set(period_of_run.values()), key=str)
        ],
    )


def _validated_group_dimensions(
    group_by: Sequence[MetricGroupDimension],
) -> tuple[str, ...]:
    dimensions = tuple(dict.fromkeys(str(dimension) for dimension in group_by))
    for dimension in dimensions:
        if dimension not in _SUPPORTED_GROUP_DIMENSIONS:
            raise ValueError(f"unsupported group_by field: {dimension}")
    return dimensions


def _aggregate_brand_metrics_by_cells(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    *,
    dimensions: tuple[str, ...],
    run_key: Mapping[int, object],
    empty_cells: Sequence[tuple[object, ...]],
) -> dict[tuple[object, ...], list[MetricAggregate]]:
    """按 ``run_key`` 归并单元格的品牌指标聚合（日口径与周期口径共用实现）。

    ``run_key`` 为 Run → 单元格首键（自然日或周期标签）；``empty_cells`` 在无
    分组维度时保留没有观测的空单元格，使单期空窗口仍能产出显式 null 行。
    """
    definitions = [_require_definition(code) for code in metric_codes]
    for definition in definitions:
        if not definition.requires_brand:
            raise ValueError(f"{definition.metric_code} is not a brand metric")
    members = _brand_stat_members(scope)
    if members is None:
        raise ValueError(
            "filtered brand metric aggregation requires brand_comparison_scope"
        )

    requested_codes = {definition.metric_code for definition in definitions}
    needs_rank = any(
        definition.executor_code == "comprehensive_rank"
        for definition in definitions
    )
    stat_definitions = [
        definition
        for definition in definitions
        if definition.executor_code != "comprehensive_rank"
    ]
    if needs_rank:
        stat_definitions.extend(
            METRIC_DEFINITIONS[code]
            for code in _RANK_INPUT_DEFINITIONS
            if code not in requested_codes
        )

    definitions_by_scope = _group_brand_definitions(stat_definitions)
    stats_by_scope: dict[str, dict[tuple[object, ...], dict[str, _BrandStat]]] = {}
    for sample_scope, scoped_definitions in definitions_by_scope.items():
        stats_by_scope[sample_scope] = _sql_member_day_stats_for_scope(
            db,
            scope,
            members,
            sample_scope,
            scoped_definitions,
            group_dimensions=dimensions,
            run_key=run_key,
        )
    quality_by_cell = _sql_quality_by_day(db, scope, dimensions, run_key=run_key)

    if dimensions:
        cells = sorted(
            {
                *quality_by_cell,
                *(
                    cell
                    for per_scope in stats_by_scope.values()
                    for cell in per_scope
                ),
            },
            key=_cell_order_key,
        )
    else:
        cells = list(empty_cells)

    out: dict[tuple[object, ...], list[MetricAggregate]] = {}
    for cell in cells:
        quality = quality_by_cell.get(cell, _empty_quality())
        aggregates_by_code: dict[str, dict[str, MetricAggregate]] = {}
        for sample_scope, scoped_definitions in definitions_by_scope.items():
            cell_stats = stats_by_scope[sample_scope].get(cell, {})
            for definition in scoped_definitions:
                aggregates_by_code[definition.metric_code] = (
                    _member_aggregates_from_stats(
                        definition, members, cell_stats, quality=quality
                    )
                )
        if needs_rank:
            aggregates_by_code["comprehensive_rank"] = (
                _member_comprehensive_ranks(members, aggregates_by_code)
            )
        rows = out.setdefault(cell[1:], [])
        for definition in definitions:
            member_rows = aggregates_by_code.get(definition.metric_code)
            if member_rows is None:
                continue
            for member in members:
                aggregate = member_rows.get(member.key)
                if aggregate is None:
                    continue
                rows.append(
                    dataclass_replace(
                        aggregate, group_key=(cell[0], *cell[1:], member.key)
                    )
                )
    return out


def _cell_order_key(cell: tuple[object, ...]) -> tuple[object, ...]:
    """分组值稳定排序键：日期在前，缺失值（未归类）与数值统一可比较。"""
    return (
        cell[0],
        *(
            (1, "") if value is None else (0, str(value))
            for value in cell[1:]
        ),
    )


def _member_comprehensive_ranks(
    members: Sequence[_BrandMember],
    aggregates_by_code: Mapping[str, Mapping[str, MetricAggregate]],
) -> dict[str, MetricAggregate]:
    """同一分组内对目标品牌与冻结竞品集合分配 competition ranking 综合名次。

    复用 ``metric_sort_key`` / ``assign_competition_ranks``，与
    ``compute_comprehensive_brand_ranks(ranking_scope="configured")`` 同口径：
    排序键来自同一分组内已聚合的成员桶（rank_score / 覆盖率 / 观测数 /
    平均排名），零分母成员保留行并返回 null 但不占名次，并列仍为 ``1, 1, 3``。
    """
    definition = METRIC_DEFINITIONS["comprehensive_rank"]
    score_rows = aggregates_by_code.get("rank_score", {})
    coverage_rows = aggregates_by_code.get("rank_coverage_rate", {})
    average_rows = aggregates_by_code.get("average_rank", {})

    entries: list[tuple[_BrandMember, tuple, bool]] = []
    for member in members:
        score = score_rows.get(member.key)
        coverage = coverage_rows.get(member.key)
        average = average_rows.get(member.key)
        observation_count = (
            int(average.denominator)
            if average is not None and average.denominator is not None
            else 0
        )
        denominator = (
            int(coverage.denominator)
            if coverage is not None and coverage.denominator is not None
            else 0
        )
        entries.append(
            (
                member,
                metric_sort_key(
                    rank_score=score.metric_value if score is not None else None,
                    rank_coverage_rate=(
                        coverage.metric_value if coverage is not None else None
                    ),
                    rank_observation_count=observation_count,
                    average_rank=average.metric_value if average is not None else None,
                ),
                denominator > 0,
            )
        )

    rankable = sorted(
        (entry for entry in entries if entry[2]),
        key=lambda entry: (entry[1], entry[0].brand_id),
    )
    ranks = assign_competition_ranks([entry[1] for entry in rankable])
    rank_by_key = {
        entry[0].key: rank
        for entry, rank in zip(rankable, ranks, strict=True)
    }

    out: dict[str, MetricAggregate] = {}
    for member, _sort_key, _rankable in entries:
        score = score_rows.get(member.key)
        rank = rank_by_key.get(member.key)
        out[member.key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(member.key,),
            numerator=None,
            denominator=None,
            metric_value=Decimal(rank) if rank is not None else None,
            data_status=score.data_status if score is not None else "unavailable",
            quality=score.quality if score is not None else _empty_quality(),
        )
    return out


def _group_brand_definitions(
    definitions: Sequence[MetricDefinition],
) -> dict[str, list[MetricDefinition]]:
    grouped: dict[str, list[MetricDefinition]] = {}
    for definition in definitions:
        grouped.setdefault(definition.sample_scope, []).append(definition)
    return grouped


def _top_n_values(definitions: Sequence[MetricDefinition]) -> tuple[int, ...]:
    values = sorted(
        {
            int(definition.parameters.get("n", 0) or 0)
            for definition in definitions
            if definition.executor_code == "brand_top_n_rate"
            and int(definition.parameters.get("n", 0) or 0) > 0
        }
    )
    return tuple(values)


def _decay_factor_for_stats(definitions: Sequence[MetricDefinition]) -> Decimal:
    for definition in definitions:
        if "decay_factor" in definition.parameters:
            return Decimal(str(definition.parameters["decay_factor"]))
    return Decimal("0.5")


def _ratio(numerator: int | Decimal, denominator: int | Decimal) -> Decimal | None:
    den = Decimal(denominator)
    if den == 0:
        return None
    return Decimal(numerator) / den


def _empty_quality() -> MetricQuality:
    return MetricQuality(
        expected_count=0,
        collected_answer_count=0,
        valid_answer_count=0,
        organic_answer_count=0,
        brand_directed_answer_count=0,
        collection_completeness_rate=None,
        answer_validity_rate=None,
        usable_answer_rate=None,
        analyzer_coverage={},
    )


def _quality_from_counts(
    *,
    expected: int,
    collected: int,
    valid: int,
    organic: int,
    directed: int,
    brand_success: int = 0,
    brand_total_valid: int | None = None,
) -> MetricQuality:
    coverage_den = brand_total_valid if brand_total_valid is not None else valid
    return MetricQuality(
        expected_count=expected,
        collected_answer_count=collected,
        valid_answer_count=valid,
        organic_answer_count=organic,
        brand_directed_answer_count=directed,
        collection_completeness_rate=_ratio(collected, expected),
        answer_validity_rate=_ratio(valid, collected),
        usable_answer_rate=_ratio(valid, expected),
        analyzer_coverage={"brand": _ratio(brand_success, coverage_den)},
    )


def _aggregate_with_null_value(
    definition: MetricDefinition,
    quality: MetricQuality,
    *,
    group_key: tuple[object, ...],
) -> MetricAggregate:
    status: DataStatus = "unavailable" if quality.expected_count == 0 else "complete"
    return MetricAggregate(
        metric_code=definition.metric_code,
        metric_version=definition.metric_version,
        group_key=group_key,
        numerator=None,
        denominator=None,
        metric_value=None,
        data_status=status,
        quality=quality,
    )


def _scope_observation_filters(scope: ObservationScope) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids or (-1,)),
    ]
    if scope.prompt_ids is not None:
        filters.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        filters.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    return filters


def _group_columns(group_by: tuple[str, ...]) -> list[ColumnElement]:
    cols: list[ColumnElement] = []
    for field in group_by:
        if field == "platform_code":
            cols.append(Observation.platform_code)
        elif field == "prompt_id":
            cols.append(Observation.prompt_id)
        elif field == "run_id":
            cols.append(Observation.run_id)
        elif field == "core_keyword_id":
            # 核心词归属在 Prompt；Observation 只保存 prompt_id。
            cols.append(Prompt.core_keyword_id)
        else:
            raise ValueError(f"unsupported group_by field: {field}")
    return cols


def _join_group_dimensions(stmt, group_by: tuple[str, ...]):
    """为需要额外表的维度补连接：``core_keyword_id`` 外连 Prompt。

    外连保证缺失 Prompt 或 ``core_keyword_id IS NULL`` 的观测归入 NULL 分组，
    不被静默丢弃。
    """
    if "core_keyword_id" in group_by:
        return stmt.outerjoin(Prompt, Prompt.id == Observation.prompt_id)
    return stmt


def _sample_predicate(sample_scope: str) -> ColumnElement[bool]:
    base = and_(Observation.status == "success", Observation.is_valid.is_(True))
    if sample_scope == "all_valid":
        return base
    if sample_scope == "organic_brand":
        return and_(base, Observation.contains_brand.is_(False))
    if sample_scope == "brand_directed_valid":
        return and_(base, Observation.contains_brand.is_(True))
    raise ValueError(f"unknown sample_scope: {sample_scope}")


def _brand_key_expr() -> ColumnElement:
    """配置品牌稳定内部指标键 ``configured:{brand_id}``；provider-only 为 ``provider:{key}``。"""
    return case(
        (
            RunBrandScope.configured_brand_id_snapshot.is_not(None),
            func.concat(
                literal("configured:"),
                func.cast(RunBrandScope.configured_brand_id_snapshot, String),
            ),
        ),
        else_=func.concat(literal("provider:"), RunBrandScope.brand_key_snapshot),
    )


def _legacy_brand_key_expr() -> ColumnElement:
    """旧路径内部键：target 专用键或展示名快照（仅未附加品牌范围的兼容读取）。"""
    return case(
        (RunBrandScope.brand_role == "target", literal("target")),
        else_=RunBrandScope.brand_key_snapshot,
    )


def _day_partitions(scope: ObservationScope) -> list[tuple[date, tuple[int, ...]]]:
    by_day: dict[date, list[int]] = {}
    for run_id, day in scope.eligible.run_dates:
        by_day.setdefault(day, []).append(int(run_id))
    return [
        (day, tuple(sorted(run_ids)))
        for day, run_ids in sorted(by_day.items(), key=lambda item: item[0])
    ]


def _run_day_map(scope: ObservationScope) -> dict[int, date]:
    return {int(run_id): day for run_id, day in scope.eligible.run_dates}


def _sql_quality_by_day(
    db: Session,
    scope: ObservationScope,
    group_dimensions: tuple[str, ...] = (),
    *,
    run_key: Mapping[int, object] | None = None,
) -> dict[tuple[object, ...], MetricQuality]:
    """Quality per calendar day via run_id aggregation + Python day merge.

    返回键为 ``(day, *分组维度值)``；``group_dimensions`` 为空时即 ``(day,)``，
    兼容既有按日调用。``run_key`` 覆盖默认的自然日映射（Run → 周期标签），
    归并键随之变为周期；Run 集与计数口径不变，SQL 仍按 ``run_id`` 聚合。
    """
    if not scope.eligible.run_ids:
        return {}
    cell_key_by_run = _run_day_map(scope) if run_key is None else run_key
    group_cols = _group_columns(group_dimensions)
    BrandState = aliased(ObservationAnalysisState)
    brand_success = and_(
        Observation.status == "success",
        Observation.is_valid.is_(True),
        BrandState.status == "success",
    )
    stmt = (
        select(
            Observation.run_id.label("run_id"),
            *(
                column.label(dimension)
                for dimension, column in zip(group_dimensions, group_cols)
            ),
            func.count(Observation.id).label("expected"),
            func.coalesce(
                func.sum(case((Observation.status == "success", 1), else_=0)), 0
            ).label("collected"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("valid"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(False),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("organic"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("directed"),
            func.coalesce(
                func.sum(case((brand_success, 1), else_=0)), 0
            ).label("brand_success"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    stmt = _join_group_dimensions(stmt, group_dimensions).group_by(
        Observation.run_id, *group_cols
    )
    acc: dict[tuple[object, ...], dict[str, int]] = {}
    for row in db.execute(stmt).all():
        key = cell_key_by_run.get(int(row.run_id))
        if key is None:
            continue
        cell = (key, *(row[index] for index in range(1, len(group_cols) + 1)))
        bucket = acc.setdefault(
            cell,
            {
                "expected": 0,
                "collected": 0,
                "valid": 0,
                "organic": 0,
                "directed": 0,
                "brand_success": 0,
            },
        )
        bucket["expected"] += int(row.expected or 0)
        bucket["collected"] += int(row.collected or 0)
        bucket["valid"] += int(row.valid or 0)
        bucket["organic"] += int(row.organic or 0)
        bucket["directed"] += int(row.directed or 0)
        bucket["brand_success"] += int(row.brand_success or 0)
    return {
        cell: _quality_from_counts(
            expected=vals["expected"],
            collected=vals["collected"],
            valid=vals["valid"],
            organic=vals["organic"],
            directed=vals["directed"],
            brand_success=vals["brand_success"],
            brand_total_valid=vals["valid"],
        )
        for cell, vals in acc.items()
    }


def _sql_quality_by_group(
    db: Session,
    scope: ObservationScope,
    group_by: tuple[str, ...],
) -> dict[tuple[object, ...], MetricQuality]:
    if not scope.eligible.run_ids:
        return {(): _empty_quality()} if not group_by else {}

    BrandState = aliased(ObservationAnalysisState)
    group_cols = _group_columns(group_by)
    brand_success = and_(
        Observation.status == "success",
        Observation.is_valid.is_(True),
        BrandState.status == "success",
    )
    stmt = (
        select(
            *group_cols,
            func.count(Observation.id).label("expected"),
            func.coalesce(
                func.sum(case((Observation.status == "success", 1), else_=0)), 0
            ).label("collected"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("valid"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(False),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("organic"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("directed"),
            func.coalesce(
                func.sum(case((brand_success, 1), else_=0)), 0
            ).label("brand_success"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    stmt = _join_group_dimensions(stmt, group_by)
    if group_cols:
        stmt = stmt.group_by(*group_cols)

    out: dict[tuple[object, ...], MetricQuality] = {}
    for row in db.execute(stmt).all():
        n = len(group_cols)
        key = tuple(row[i] for i in range(n))
        out[key] = _quality_from_counts(
            expected=int(row.expected or 0),
            collected=int(row.collected or 0),
            valid=int(row.valid or 0),
            organic=int(row.organic or 0),
            directed=int(row.directed or 0),
            brand_success=int(row.brand_success or 0),
            brand_total_valid=int(row.valid or 0),
        )
    if not group_by and not out:
        out[()] = _empty_quality()
    return out


def _sql_cohort_brand_keys(
    db: Session,
    scope: ObservationScope,
) -> dict[str, RunBrandScope]:
    if not scope.eligible.run_ids:
        return {}
    rows = list(
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(scope.eligible.run_ids)
            )
        )
        .scalars()
        .all()
    )
    by_key: dict[str, RunBrandScope] = {}
    for scope_row in rows:
        key = (
            "target"
            if scope_row.brand_role == "target"
            else scope_row.brand_key_snapshot
        )
        if key not in by_key or scope_row.is_configured:
            by_key[key] = scope_row
    return by_key


@dataclass(frozen=True)
class _BrandStat:
    mention_obs: int = 0
    top_n_by_n: Mapping[int, int] = field(default_factory=dict)
    rank_sum: int = 0
    rank_count: int = 0
    score_sum: Decimal = Decimal("0")
    text_occurrences: int = 0
    sample_den: int = 0
    incomplete: bool = False

    def top_n_obs(self, n: int) -> int:
        return int(self.top_n_by_n.get(int(n), 0))


@dataclass(frozen=True)
class _BrandMember:
    """品牌比较范围的单一成员：品牌专属分母与代次的解析单元。"""

    key: str
    brand_id: int
    display_name: str
    brand_role: str
    activation_generation: int


def _brand_stat_members(scope: ObservationScope) -> list[_BrandMember] | None:
    """解析品牌行成员表；``None`` 表示 scope 未附加品牌范围（旧全局分母路径）。

    未附加品牌范围的读取（目标品牌单品牌场景与情感诊断）继续使用旧路径；
    所有竞品指标入口必须先 ``attach_brand_comparison_scope``。
    """
    comparison = scope.brand_comparison_scope
    if comparison is None:
        return None
    members = [
        _BrandMember(
            key=configured_metric_key(comparison.target.brand_id),
            brand_id=comparison.target.brand_id,
            display_name=comparison.target.display_name,
            brand_role=comparison.target.brand_role,
            activation_generation=comparison.target.activation_generation,
        )
    ]
    for member in comparison.competitors:
        members.append(
            _BrandMember(
                key=configured_metric_key(member.brand_id),
                brand_id=member.brand_id,
                display_name=member.display_name,
                brand_role=member.brand_role,
                activation_generation=member.activation_generation,
            )
        )
    return members


def _members_cte(members: Sequence[_BrandMember]):
    selects = [
        select(
            literal(member.brand_id, BigInteger).label("brand_id"),
            literal(member.activation_generation, Integer).label("generation"),
            literal(member.brand_role).label("role"),
            literal(member.key).label("member_key"),
        )
        for member in members
    ]
    return union_all(*selects).cte(name="brand_members")



def _brand_aggregates_from_stats(
    definition: MetricDefinition,
    cohort: dict[str, RunBrandScope],
    quality: MetricQuality,
    stats: dict[str, _BrandStat],
) -> dict[str, MetricAggregate]:
    executor = definition.executor_code
    usable_stats = {k: v for k, v in stats.items() if k != "__sample__"}
    sample_den = 0
    incomplete = False
    if stats:
        sample_den = next(iter(stats.values())).sample_den
        incomplete = any(stat.incomplete for stat in stats.values())
    if quality.expected_count == 0:
        status: DataStatus = "unavailable"
    elif incomplete:
        status = "incomplete"
    else:
        status = "complete"

    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        stat = usable_stats.get(
            key, _BrandStat(sample_den=sample_den, incomplete=incomplete)
        )
        if executor == "brand_share_of_voice":
            cohort_total = sum(s.mention_obs for s in usable_stats.values())
            numerator = Decimal(stat.mention_obs)
            denominator = Decimal(cohort_total) if cohort_total else None
            value = _ratio(numerator, cohort_total) if cohort_total else None
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=numerator,
                denominator=denominator,
                metric_value=value,
                data_status=status,
                quality=quality,
            )
        elif executor == "brand_mention_rate":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.mention_obs),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.mention_obs, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_top_n_rate":
            den = sample_den
            n = int(definition.parameters.get("n", 0) or 0)
            top_n = stat.top_n_obs(n)
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(top_n),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(top_n, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_average_rank":
            if stat.rank_count == 0:
                out[key] = MetricAggregate(
                    metric_code=definition.metric_code,
                    metric_version=definition.metric_version,
                    group_key=(key,),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status=status,
                    quality=quality,
                )
            else:
                avg = Decimal(stat.rank_sum) / Decimal(stat.rank_count)
                out[key] = MetricAggregate(
                    metric_code=definition.metric_code,
                    metric_version=definition.metric_version,
                    group_key=(key,),
                    numerator=Decimal(stat.rank_sum),
                    denominator=Decimal(stat.rank_count),
                    metric_value=avg,
                    data_status=status,
                    quality=quality,
                )
        elif executor == "brand_rank_score":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=stat.score_sum,
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.score_sum, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_rank_coverage_rate":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.rank_count),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.rank_count, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_mention_total_count":
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.mention_obs),
                denominator=None,
                metric_value=Decimal(stat.mention_obs),
                data_status=status,
                quality=quality,
            )
        elif executor == "brand_text_occurrence_count":
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.text_occurrences),
                denominator=None,
                metric_value=Decimal(stat.text_occurrences),
                data_status=status,
                quality=quality,
            )
        else:
            raise ValueError(f"unsupported brand executor: {executor}")
    return out



def _sql_brand_stats_for_scope(
    db: Session,
    scope: ObservationScope,
    sample_scope: str,
    definitions: Sequence[MetricDefinition],
) -> dict[str, _BrandStat]:
    """旧全局分母路径：scope 未附加品牌比较范围时的兼容读取。"""
    if not scope.eligible.run_ids:
        return {}
    sample_pred = _sample_predicate(sample_scope)
    n_values = _top_n_values(definitions)
    decay = _decay_factor_for_stats(definitions)

    BrandState = aliased(ObservationAnalysisState)
    brand_key = _legacy_brand_key_expr()
    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )
    top_n_cols = [
        _count_distinct_case(
            and_(ranked, ObservationBrand.rank_no <= n), Observation.id
        ).label(f"top_n_{n}")
        for n in n_values
    ]

    den_row = db.execute(
        select(
            func.count(Observation.id).label("sample_den"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(BrandState.id.is_(None), BrandState.status != "success"),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("incomplete_count"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope), sample_pred)
    ).one()
    sample_den = int(den_row.sample_den or 0)
    incomplete = int(den_row.incomplete_count or 0) > 0

    stmt = (
        select(
            brand_key.label("brand_key"),
            _count_distinct_case(mentioned, Observation.id).label("mention_obs"),
            *top_n_cols,
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)),
                0,
            ).label("rank_sum"),
            _count_distinct_case(ranked, Observation.id).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(Observation)
        .join(ObservationBrand, ObservationBrand.observation_id == Observation.id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(brand_key)
    )

    out: dict[str, _BrandStat] = {}
    for row in db.execute(stmt).all():
        top_n_by_n = {
            n: int(getattr(row, f"top_n_{n}") or 0) for n in n_values
        }
        out[str(row.brand_key)] = _BrandStat(
            mention_obs=int(row.mention_obs or 0),
            top_n_by_n=top_n_by_n,
            rank_sum=int(row.rank_sum or 0),
            rank_count=int(row.rank_count or 0),
            score_sum=Decimal(str(row.score_sum or 0)),
            text_occurrences=int(row.text_occurrences or 0),
            sample_den=sample_den,
            incomplete=incomplete,
        )
    if not out and (sample_den or incomplete):
        out["__sample__"] = _BrandStat(
            sample_den=sample_den, incomplete=incomplete
        )
    return out


def _count_distinct_case(condition: ColumnElement[bool], col: ColumnElement) -> ColumnElement:
    return func.count(func.distinct(case((condition, col))))


def _count_case(condition: ColumnElement[bool]) -> ColumnElement:
    """``count(*)`` 的条件计数：观测行在其分组内至多一行（ObservationBrand
    唯一约束 uq_geo_observation_brand_observation_scope + 每 Run 每品牌一个
    RBS），故 ``count(DISTINCT CASE WHEN cond THEN id END)`` 与其等价，
    但免去 DISTINCT 排序。仅用于成员统计路径。"""
    return func.count(case((condition, 1)))



def _sql_brand_day_stats_for_scope(
    db: Session,
    scope: ObservationScope,
    sample_scope: str,
    definitions: Sequence[MetricDefinition],
) -> dict[date, dict[str, _BrandStat]]:
    """Brand stats per calendar day: SQL group by run_id, merge days in Python."""
    if not scope.eligible.run_ids:
        return {}
    run_day = _run_day_map(scope)

    sample_pred = _sample_predicate(sample_scope)
    n_values = _top_n_values(definitions)
    decay = _decay_factor_for_stats(definitions)
    BrandState = aliased(ObservationAnalysisState)
    brand_key = _legacy_brand_key_expr()
    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )
    top_n_cols = [
        _count_distinct_case(
            and_(ranked, ObservationBrand.rank_no <= n), Observation.id
        ).label(f"top_n_{n}")
        for n in n_values
    ]

    den_rows = db.execute(
        select(
            Observation.run_id.label("run_id"),
            func.count(Observation.id).label("sample_den"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(BrandState.id.is_(None), BrandState.status != "success"),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("incomplete_count"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(Observation.run_id)
    ).all()
    den_by_day: dict[date, list[tuple[int, int]]] = {}
    for row in den_rows:
        day = run_day.get(int(row.run_id))
        if day is None:
            continue
        den_by_day.setdefault(day, []).append(
            (int(row.sample_den or 0), int(row.incomplete_count or 0))
        )

    stmt = (
        select(
            Observation.run_id.label("run_id"),
            brand_key.label("brand_key"),
            _count_distinct_case(mentioned, Observation.id).label("mention_obs"),
            *top_n_cols,
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)),
                0,
            ).label("rank_sum"),
            _count_distinct_case(ranked, Observation.id).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(Observation)
        .join(ObservationBrand, ObservationBrand.observation_id == Observation.id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(Observation.run_id, brand_key)
    )

    merged: dict[date, dict[str, dict[str, object]]] = {}
    for row in db.execute(stmt).all():
        day = run_day.get(int(row.run_id))
        if day is None:
            continue
        brand = str(row.brand_key)
        bucket = merged.setdefault(day, {}).setdefault(
            brand,
            {
                "mention_obs": 0,
                "top_n_by_n": {n: 0 for n in n_values},
                "rank_sum": 0,
                "rank_count": 0,
                "score_sum": Decimal("0"),
                "text_occurrences": 0,
            },
        )
        bucket["mention_obs"] = int(bucket["mention_obs"]) + int(row.mention_obs or 0)
        top_map = cast(dict[int, int], bucket["top_n_by_n"])
        for n in n_values:
            top_map[n] = int(top_map[n]) + int(getattr(row, f"top_n_{n}") or 0)
        bucket["rank_sum"] = int(bucket["rank_sum"]) + int(row.rank_sum or 0)
        bucket["rank_count"] = int(bucket["rank_count"]) + int(row.rank_count or 0)
        bucket["score_sum"] = Decimal(str(bucket["score_sum"])) + Decimal(
            str(row.score_sum or 0)
        )
        bucket["text_occurrences"] = int(bucket["text_occurrences"]) + int(
            row.text_occurrences or 0
        )

    out: dict[date, dict[str, _BrandStat]] = {}
    for day, brands in merged.items():
        den_parts = den_by_day.get(day, [])
        sample_den = sum(part[0] for part in den_parts)
        incomplete = any(part[1] > 0 for part in den_parts)
        out[day] = {
            brand: _BrandStat(
                mention_obs=int(vals["mention_obs"]),
                top_n_by_n=dict(cast(dict[int, int], vals["top_n_by_n"])),
                rank_sum=int(vals["rank_sum"]),
                rank_count=int(vals["rank_count"]),
                score_sum=Decimal(str(vals["score_sum"])),
                text_occurrences=int(vals["text_occurrences"]),
                sample_den=sample_den,
                incomplete=incomplete,
            )
            for brand, vals in brands.items()
        }
        if not out[day] and (sample_den or incomplete):
            out[day]["__sample__"] = _BrandStat(
                sample_den=sample_den, incomplete=incomplete
            )

    for day, den_parts in den_by_day.items():
        if day in out:
            continue
        sample_den = sum(part[0] for part in den_parts)
        incomplete = any(part[1] > 0 for part in den_parts)
        if sample_den or incomplete:
            out[day] = {
                "__sample__": _BrandStat(
                    sample_den=sample_den, incomplete=incomplete
                )
            }
    return out


# --- 品牌比较范围新口径：每品牌专属分母（members CTE，单批 SQL，无 N+1） ---


def _member_rbs_cte(members_cte, cohort_ids: tuple[int, ...]):
    """成员匹配的 RBS 小表 CTE：``(member_key, run_id, brand_id, 展示名, 角色)``。

    只扫 ``geo_run_brand_scope``（每品牌每 Run 一行，规模远小于 Observation），
    把 ``coalesce(代次快照, 1) = 成员代次`` 这类非等值连接限制在小表内完成；
    观察行热路径随后只用 ``rbs_id`` 做等值连接，避免 PostgreSQL 因无法等值
    hash join 而按成员数重复扫描 observation 链路。
    """
    return (
        select(
            RunBrandScope.id.label("rbs_id"),
            RunBrandScope.run_id.label("run_id"),
            RunBrandScope.configured_brand_id_snapshot.label("brand_id"),
            RunBrandScope.brand_key_snapshot.label("brand_key"),
            RunBrandScope.display_name_snapshot.label("display_name"),
            RunBrandScope.brand_role.label("brand_role"),
            members_cte.c.member_key.label("member_key"),
        )
        .select_from(members_cte)
        .join(
            RunBrandScope,
            and_(
                RunBrandScope.run_id.in_(cohort_ids or (-1,)),
                RunBrandScope.is_configured.is_(True),
                RunBrandScope.configured_brand_id_snapshot
                == members_cte.c.brand_id,
                func.coalesce(RunBrandScope.activation_generation_snapshot, 1)
                == members_cte.c.generation,
            ),
        )
        # DISTINCT 强制 PG 物化该 CTE（含 DISTINCT 的 CTE 不会被内联），否则
        # coalesce 连接会被内联回观察行热路径逐行求值；rbs_id 本身唯一，
        # DISTINCT 是语义无操作，SQLite 同样支持。
        .distinct()
        .cte("member_rbs")
    )


def _build_member_den_stmt(
    scope: ObservationScope,
    members_cte,
    cohort_ids: tuple[int, ...],
    sample_pred,
    *,
    by_run: bool,
    group_dimensions: tuple[str, ...] = (),
):
    """每成员分母：按 Run 预聚合 + 成员 Run 集，避免 成员 × 观察 笛卡尔积。

    run_stats 一次扫描公共 cohort 观察并按 Run 聚合；member_runs 表达"该成员
    参与的 Run"（target=全部 cohort Run，competitor=代次匹配的 RBS Run），
    两者按 run_id 外连求和。语义与"target 统计公共自然样本、competitor 与
    专属 Run 集相交"一致，无逐行相关子查询（PG 上关联子查询会执行数百万次）。

    ``group_dimensions`` 追加分组维度列（如 ``core_keyword_id``），仅支持
    ``by_run=True``：分母集合与成员统计必须按同一维度键对齐。
    """
    if group_dimensions and not by_run:
        raise ValueError("group_dimensions requires by_run=True")
    group_cols = _group_columns(group_dimensions)
    BrandState = aliased(ObservationAnalysisState)
    run_stats = (
        select(
            Observation.run_id.label("run_id"),
            *(
                column.label(dimension)
                for dimension, column in zip(group_dimensions, group_cols)
            ),
            # 每 Run 内 Observation.id 唯一且 BrandState 外连至多一行
            # （uq_geo_analysis_state_observation_analyzer 部分唯一），
            # count(DISTINCT id) ≡ count(*)，免 DISTINCT 排序。
            func.count().label("sample_den"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(
                                BrandState.id.is_(None),
                                BrandState.status != "success",
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("incomplete_count"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(
            Observation.project_id == scope.project_id,
            Observation.run_id.in_(cohort_ids or (-1,)),
            *_member_observation_extra_filters(scope),
            sample_pred,
        )
    )
    run_stats = (
        _join_group_dimensions(run_stats, group_dimensions)
        .group_by(Observation.run_id, *group_cols)
        .cte("run_stats")
    )
    all_runs = (
        union_all(
            *(
                select(literal(run_id, BigInteger).label("run_id"))
                for run_id in cohort_ids
            )
        ).cte("all_cohort_runs")
    )
    member_runs = (
        select(
            members_cte.c.member_key.label("member_key"),
            all_runs.c.run_id.label("run_id"),
        )
        .select_from(members_cte)
        .join(all_runs, true())
        .where(
            or_(
                members_cte.c.role == "target",
                exists(
                    select(RunBrandScope.id).where(
                        RunBrandScope.run_id == all_runs.c.run_id,
                        RunBrandScope.is_configured.is_(True),
                        RunBrandScope.configured_brand_id_snapshot
                        == members_cte.c.brand_id,
                        func.coalesce(
                            RunBrandScope.activation_generation_snapshot, 1
                        )
                        == members_cte.c.generation,
                    )
                ),
            )
        )
        .cte("member_runs")
    )
    if by_run:
        # 列顺序固定为 (run_id, member_key, *分组维度, ...)：调用方按位置读取维度。
        return (
            select(
                member_runs.c.run_id.label("run_id"),
                member_runs.c.member_key.label("member_key"),
                *(run_stats.c[dimension] for dimension in group_dimensions),
                func.coalesce(run_stats.c.sample_den, 0).label("sample_den"),
                func.coalesce(run_stats.c.incomplete_count, 0).label(
                    "incomplete_count"
                ),
            )
            .select_from(member_runs)
            .outerjoin(run_stats, run_stats.c.run_id == member_runs.c.run_id)
        )
    return (
        select(
            member_runs.c.member_key.label("member_key"),
            func.coalesce(func.sum(run_stats.c.sample_den), 0).label("sample_den"),
            func.coalesce(func.sum(run_stats.c.incomplete_count), 0).label(
                "incomplete_count"
            ),
        )
        .select_from(member_runs)
        .outerjoin(run_stats, run_stats.c.run_id == member_runs.c.run_id)
        .group_by(member_runs.c.member_key)
    )


def _sql_member_stats_for_scope(
    db: Session,
    scope: ObservationScope,
    members: Sequence[_BrandMember],
    sample_scope: str,
    definitions: Sequence[MetricDefinition],
) -> dict[str, _BrandStat]:
    if not scope.eligible.run_ids:
        return {member.key: _BrandStat() for member in members}
    cohort_ids = tuple(int(run_id) for run_id in scope.eligible.run_ids)
    sample_pred = _sample_predicate(sample_scope)
    n_values = _top_n_values(definitions)
    decay = _decay_factor_for_stats(definitions)

    # scope 级去重：统计 SQL 只依赖 (sample_scope, n_values, decay)，与 executor
    # 无关——(mention_rate) 与 (mention_rate, share_of_voice) 实证返回完全相同的
    # 结果。memo 挂在 scope 对象上，随请求生命周期释放，不跨请求缓存。
    cache = getattr(scope, "_member_stats_cache", None)
    if cache is None:
        cache = {}
        object.__setattr__(scope, "_member_stats_cache", cache)
    stats_key = (sample_scope, n_values, str(decay))
    cached = cache.get(stats_key)
    if cached is not None:
        return dict(cached)

    members_cte = _members_cte(members)

    den_stmt = _build_member_den_stmt(
        scope, members_cte, cohort_ids, sample_pred, by_run=False
    )
    den_by_member: dict[str, tuple[int, bool]] = {}
    for row in db.execute(den_stmt).all():
        den_by_member[str(row.member_key)] = (
            int(row.sample_den or 0),
            int(row.incomplete_count or 0) > 0,
        )

    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )
    top_n_cols = [
        _count_case(and_(ranked, ObservationBrand.rank_no <= n)).label(
            f"top_n_{n}"
        )
        for n in n_values
    ]

    # 成员匹配走 RBS 小表 CTE（coalesce 非等值连接在小表内完成），
    # 观察行热路径只按 rbs_id 等值连接，避免按成员数重扫 observation 链路。
    member_rbs = _member_rbs_cte(members_cte, cohort_ids)
    stats_stmt = (
        select(
            member_rbs.c.member_key.label("member_key"),
            _count_case(mentioned).label("mention_obs"),
            *top_n_cols,
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)),
                0,
            ).label("rank_sum"),
            _count_case(ranked).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(member_rbs)
        .join(
            ObservationBrand,
            ObservationBrand.run_brand_scope_id == member_rbs.c.rbs_id,
        )
        .join(
            Observation,
            and_(
                Observation.id == ObservationBrand.observation_id,
                Observation.project_id == scope.project_id,
                Observation.run_id.in_(cohort_ids or (-1,)),
                *_member_observation_extra_filters(scope),
                sample_pred,
            ),
        )
        .group_by(member_rbs.c.member_key)
    )
    stats_by_member: dict[str, dict[str, object]] = {}
    for row in db.execute(stats_stmt).all():
        stats_by_member[str(row.member_key)] = {
            "mention_obs": int(row.mention_obs or 0),
            "top_n_by_n": {n: int(getattr(row, f"top_n_{n}") or 0) for n in n_values},
            "rank_sum": int(row.rank_sum or 0),
            "rank_count": int(row.rank_count or 0),
            "score_sum": Decimal(str(row.score_sum or 0)),
            "text_occurrences": int(row.text_occurrences or 0),
        }

    out: dict[str, _BrandStat] = {}
    for member in members:
        sample_den, incomplete = den_by_member.get(member.key, (0, False))
        values = stats_by_member.get(
            member.key,
            {
                "mention_obs": 0,
                "top_n_by_n": {n: 0 for n in n_values},
                "rank_sum": 0,
                "rank_count": 0,
                "score_sum": Decimal("0"),
                "text_occurrences": 0,
            },
        )
        out[member.key] = _BrandStat(
            mention_obs=int(values["mention_obs"]),
            top_n_by_n=dict(values["top_n_by_n"]),  # type: ignore[arg-type]
            rank_sum=int(values["rank_sum"]),
            rank_count=int(values["rank_count"]),
            score_sum=Decimal(str(values["score_sum"])),
            text_occurrences=int(values["text_occurrences"]),
            sample_den=sample_den,
            incomplete=incomplete,
        )
    cache[stats_key] = out
    return dict(out)


def _sql_member_day_stats_for_scope(
    db: Session,
    scope: ObservationScope,
    members: Sequence[_BrandMember],
    sample_scope: str,
    definitions: Sequence[MetricDefinition],
    group_dimensions: tuple[str, ...] = (),
    *,
    run_key: Mapping[int, object] | None = None,
) -> dict[tuple[object, ...], dict[str, _BrandStat]]:
    """每成员 × 每自然日（× 分组维度）：SQL 按 run_id 聚合，Python 按日合并。

    返回键为 ``(day, *分组维度值)``；``group_dimensions`` 为空时即 ``(day,)``。
    分母逐单元格重算，成员 Run 集与观察行均按同一维度切片。``run_key`` 覆盖
    默认的自然日映射（Run → 周期标签），归并键随之变为周期：同周期内各 Run 的
    可加统计（提及数 / 排名和 / 得分和 / 自然分母）直接求和，比率仍在指标层
    由求和后的分子分母重算，与整段 scope 一次聚合同值。
    """
    if not scope.eligible.run_ids:
        return {}
    cell_key_by_run = _run_day_map(scope) if run_key is None else run_key
    cohort_ids = tuple(int(run_id) for run_id in scope.eligible.run_ids)
    sample_pred = _sample_predicate(sample_scope)
    n_values = _top_n_values(definitions)
    decay = _decay_factor_for_stats(definitions)
    group_cols = _group_columns(group_dimensions)
    members_cte = _members_cte(members)

    # 两个语句的列前缀固定为 (run_id, member_key, *分组维度)：维度从索引 2 起。
    def _cell(row) -> tuple[object, ...] | None:
        key = cell_key_by_run.get(int(row.run_id))
        if key is None:
            return None
        return (
            key,
            *(row[index] for index in range(2, 2 + len(group_dimensions))),
        )

    den_stmt = _build_member_den_stmt(
        scope,
        members_cte,
        cohort_ids,
        sample_pred,
        by_run=True,
        group_dimensions=group_dimensions,
    )
    den_by_cell: dict[tuple[object, ...], dict[str, list[int]]] = {}
    for row in db.execute(den_stmt).all():
        cell = _cell(row)
        if cell is None:
            continue
        bucket = den_by_cell.setdefault(cell, {})
        sample_den, incomplete = bucket.get(str(row.member_key), [0, 0])
        bucket[str(row.member_key)] = [
            sample_den + int(row.sample_den or 0),
            incomplete + int(row.incomplete_count or 0),
        ]

    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )
    top_n_cols = [
        _count_case(and_(ranked, ObservationBrand.rank_no <= n)).label(
            f"top_n_{n}"
        )
        for n in n_values
    ]
    # 与 scope 级一致：成员匹配走 RBS 小表 CTE，观察行热路径只做 rbs_id 等值连接。
    member_rbs = _member_rbs_cte(members_cte, cohort_ids)
    stats_stmt = (
        select(
            member_rbs.c.run_id.label("run_id"),
            member_rbs.c.member_key.label("member_key"),
            *(column.label(dimension) for dimension, column in zip(group_dimensions, group_cols)),
            _count_case(mentioned).label("mention_obs"),
            *top_n_cols,
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)),
                0,
            ).label("rank_sum"),
            _count_case(ranked).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(member_rbs)
        .join(
            ObservationBrand,
            ObservationBrand.run_brand_scope_id == member_rbs.c.rbs_id,
        )
        .join(
            Observation,
            and_(
                Observation.id == ObservationBrand.observation_id,
                Observation.project_id == scope.project_id,
                Observation.run_id.in_(cohort_ids or (-1,)),
                *_member_observation_extra_filters(scope),
                sample_pred,
            ),
        )
    )
    stats_stmt = _join_group_dimensions(stats_stmt, group_dimensions).group_by(
        member_rbs.c.run_id,
        member_rbs.c.member_key,
        *group_cols,
    )
    merged: dict[tuple[object, ...], dict[str, dict[str, object]]] = {}
    for row in db.execute(stats_stmt).all():
        cell = _cell(row)
        if cell is None:
            continue
        bucket = merged.setdefault(cell, {}).setdefault(
            str(row.member_key),
            {
                "mention_obs": 0,
                "top_n_by_n": {n: 0 for n in n_values},
                "rank_sum": 0,
                "rank_count": 0,
                "score_sum": Decimal("0"),
                "text_occurrences": 0,
            },
        )
        bucket["mention_obs"] = int(bucket["mention_obs"]) + int(
            row.mention_obs or 0
        )
        top_map = cast(dict[int, int], bucket["top_n_by_n"])
        for n in n_values:
            top_map[n] = int(top_map[n]) + int(getattr(row, f"top_n_{n}") or 0)
        bucket["rank_sum"] = int(bucket["rank_sum"]) + int(row.rank_sum or 0)
        bucket["rank_count"] = int(bucket["rank_count"]) + int(
            row.rank_count or 0
        )
        bucket["score_sum"] = Decimal(str(bucket["score_sum"])) + Decimal(
            str(row.score_sum or 0)
        )
        bucket["text_occurrences"] = int(bucket["text_occurrences"]) + int(
            row.text_occurrences or 0
        )

    member_keys = [member.key for member in members]
    out: dict[tuple[object, ...], dict[str, _BrandStat]] = {}
    all_cells = set(den_by_cell) | set(merged)
    for cell in all_cells:
        dens = den_by_cell.get(cell, {})
        stats = merged.get(cell, {})
        cell_out: dict[str, _BrandStat] = {}
        for key in member_keys:
            sample_den, incomplete_count = dens.get(key, [0, 0])
            values = stats.get(
                key,
                {
                    "mention_obs": 0,
                    "top_n_by_n": {n: 0 for n in n_values},
                    "rank_sum": 0,
                    "rank_count": 0,
                    "score_sum": Decimal("0"),
                    "text_occurrences": 0,
                },
            )
            cell_out[key] = _BrandStat(
                mention_obs=int(values["mention_obs"]),
                top_n_by_n=dict(cast(dict[int, int], values["top_n_by_n"])),
                rank_sum=int(values["rank_sum"]),
                rank_count=int(values["rank_count"]),
                score_sum=Decimal(str(values["score_sum"])),
                text_occurrences=int(values["text_occurrences"]),
                sample_den=sample_den,
                incomplete=incomplete_count > 0,
            )
        out[cell] = cell_out
    return out


def _member_observation_extra_filters(
    scope: ObservationScope,
) -> list[ColumnElement[bool]]:
    """scope 的 Prompt/平台筛选（run_id 过滤由调用方显式给出）。"""
    filters: list[ColumnElement[bool]] = []
    if scope.prompt_ids is not None:
        filters.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        filters.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    return filters


def _member_data_status(stat: _BrandStat) -> DataStatus:
    if stat.sample_den == 0:
        return "unavailable"
    if stat.incomplete:
        return "incomplete"
    return "complete"


def _member_aggregates_from_stats(
    definition: MetricDefinition,
    members: Sequence[_BrandMember],
    stats: Mapping[str, _BrandStat],
    *,
    quality: MetricQuality,
) -> dict[str, MetricAggregate]:
    """品牌专属分母聚合输出；无分母成员保留行并返回 null，不返回 0。"""
    executor = definition.executor_code
    stat_by_key = {member.key: stats.get(member.key, _BrandStat()) for member in members}

    # SOV：先算各品牌提及率，再按 N>0 品牌的提及率之和归一化（新旧口径不可混用）。
    mention_rate_by_key: dict[str, Decimal | None] = {
        key: _ratio(stat.mention_obs, stat.sample_den)
        for key, stat in stat_by_key.items()
    }
    sov_denominator = Decimal(0)
    for rate in mention_rate_by_key.values():
        if rate is not None:
            sov_denominator += rate

    out: dict[str, MetricAggregate] = {}
    for member in members:
        stat = stat_by_key[member.key]
        status = _member_data_status(stat)
        den: int = stat.sample_den
        common = dict(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(member.key,),
            data_status=status,
        )
        if executor == "brand_share_of_voice":
            rate = mention_rate_by_key[member.key]
            if sov_denominator == 0 or rate is None:
                out[member.key] = MetricAggregate(
                    numerator=Decimal(stat.mention_obs) if den else None,
                    denominator=None,
                    metric_value=None,
                    quality=quality,
                    **common,
                )
            else:
                out[member.key] = MetricAggregate(
                    numerator=Decimal(stat.mention_obs),
                    denominator=sov_denominator,
                    metric_value=rate / sov_denominator,
                    quality=quality,
                    **common,
                )
            continue
        if executor == "brand_average_rank":
            if stat.rank_count == 0 or den == 0:
                out[member.key] = MetricAggregate(
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    quality=quality,
                    **common,
                )
            else:
                out[member.key] = MetricAggregate(
                    numerator=Decimal(stat.rank_sum),
                    denominator=Decimal(stat.rank_count),
                    metric_value=Decimal(stat.rank_sum) / Decimal(stat.rank_count),
                    quality=quality,
                    **common,
                )
            continue
        if executor in {"brand_mention_total_count", "brand_text_occurrence_count"}:
            count = (
                stat.mention_obs
                if executor == "brand_mention_total_count"
                else stat.text_occurrences
            )
            out[member.key] = MetricAggregate(
                numerator=Decimal(count) if den else None,
                denominator=None,
                metric_value=Decimal(count) if den else None,
                quality=quality,
                **common,
            )
            continue
        # 比率类：mention_rate / topN / rank_score / rank_coverage_rate
        if executor == "brand_top_n_rate":
            n = int(definition.parameters.get("n", 0) or 0)
            numerator = stat.top_n_obs(n)
        elif executor == "brand_rank_score":
            numerator = stat.score_sum
        elif executor == "brand_rank_coverage_rate":
            numerator = Decimal(stat.rank_count)
        elif executor == "brand_mention_rate":
            numerator = Decimal(stat.mention_obs)
        else:
            raise ValueError(f"unsupported brand executor: {executor}")
        if den == 0:
            out[member.key] = MetricAggregate(
                numerator=None,
                denominator=None,
                metric_value=None,
                quality=quality,
                **common,
            )
        else:
            out[member.key] = MetricAggregate(
                numerator=Decimal(numerator),
                denominator=Decimal(den),
                metric_value=_ratio(numerator, den),
                quality=quality,
                **common,
            )
    return out

def _sql_citation_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: tuple[str, ...],
    quality_by_group: dict[tuple[object, ...], MetricQuality],
) -> dict[str, list[MetricAggregate]]:
    if not metric_codes:
        return {}
    definition = _require_definition(metric_codes[0])
    sample_pred = _sample_predicate(definition.sample_scope)
    group_cols = _group_columns(group_by)

    cited = and_(
        sample_pred,
        ObservationCitation.is_citation.is_(True),
        or_(
            and_(
                ObservationCitation.normalized_domain.is_not(None),
                ObservationCitation.normalized_domain != "",
            ),
            and_(
                ObservationCitation.domain.is_not(None),
                ObservationCitation.domain != "",
            ),
            and_(
                ObservationCitation.url.is_not(None),
                func.trim(ObservationCitation.url) != "",
            ),
        ),
    )

    if not scope.eligible.run_ids:
        quality = quality_by_group.get((), _empty_quality())
        return {
            code: [
                MetricAggregate(
                    metric_code=_require_definition(code).metric_code,
                    metric_version=_require_definition(code).metric_version,
                    group_key=(),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=quality,
                )
            ]
            for code in metric_codes
        }

    stmt = (
        select(
            *group_cols,
            _count_distinct_case(sample_pred, Observation.id).label("denominator"),
            _count_distinct_case(cited, Observation.id).label("numerator"),
        )
        .select_from(Observation)
        .outerjoin(
            ObservationCitation,
            and_(
                ObservationCitation.observation_id == Observation.id,
                ObservationCitation.is_citation.is_(True),
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    stmt = _join_group_dimensions(stmt, group_by)
    if group_cols:
        stmt = stmt.group_by(*group_cols)

    rows = list(db.execute(stmt).all())
    out: dict[str, list[MetricAggregate]] = {code: [] for code in metric_codes}
    if not rows and not group_by:
        for code in metric_codes:
            defn = _require_definition(code)
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=(),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=quality_by_group.get((), _empty_quality()),
                )
            )
        return out

    for row in rows:
        n = len(group_cols)
        group_key = tuple(row[i] for i in range(n))
        quality = (
            quality_by_group.get((), _empty_quality())
            if not group_by
            else quality_by_group.get(group_key, _empty_quality())
        )
        den = int(row.denominator or 0)
        num = int(row.numerator or 0)
        status: DataStatus = (
            "unavailable" if quality.expected_count == 0 else "complete"
        )
        for code in metric_codes:
            defn = _require_definition(code)
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=group_key,
                    numerator=Decimal(num) if den else None,
                    denominator=Decimal(den) if den else None,
                    metric_value=_ratio(num, den),
                    data_status=status,
                    quality=quality,
                )
            )
    return out


def _sentiment_outcome_sql_expr(
    *,
    brand_state: ObservationAnalysisState,
    target_brand: ObservationBrand,
    sentiment_state: ObservationAnalysisState,
) -> ColumnElement[str]:
    """SQL CASE mirroring classify_target_sentiment_outcome.

    Integrity failures are emitted as sentinel outcomes and raised after fetch.
    """
    return case(
        (
            and_(
                brand_state.status == "success",
                target_brand.id.is_(None),
            ),
            literal("__integrity_missing_target__"),
        ),
        (
            and_(
                brand_state.status == "success",
                target_brand.id.is_not(None),
                target_brand.is_mentioned.is_(True),
                target_brand.sentiment_label.is_not(None),
                target_brand.sentiment_label.notin_(tuple(_VALID_SENTIMENT_LABELS)),
            ),
            literal("__integrity_bad_label__"),
        ),
        (
            or_(brand_state.id.is_(None), brand_state.status != "success"),
            literal("unavailable"),
        ),
        (
            target_brand.is_mentioned.is_(False),
            literal("not_mentioned"),
        ),
        (
            or_(
                sentiment_state.id.is_(None),
                sentiment_state.status != "success",
                target_brand.sentiment_label.is_(None),
            ),
            literal("unavailable"),
        ),
        else_=target_brand.sentiment_label,
    )


def _sentiment_pool_counts(
    db: Session,
    scope: ObservationScope,
    sample_scope: str,
    group_by: tuple[str, ...],
) -> dict[tuple[object, ...], tuple[dict[str, int], int]]:
    """Aggregate one sentiment sample pool as ``{group_key: (outcomes, D)}``.

    ``brand_directed_valid`` returns the six-outcome diagnostic distribution;
    ``target_brand_mentioned_valid`` scans every valid answer and counts the
    subset whose frozen target fact confirms a mention (D). Integrity sentinels
    are raised for any row where successful brand analysis lacks the target
    fact or emits an unsupported sentiment label — the new pool must not hide
    those rows behind an ``is_mentioned`` filter.
    """
    if sample_scope not in {
        "brand_directed_valid",
        "target_brand_mentioned_valid",
    }:
        raise ValueError(f"unknown sentiment sample_scope: {sample_scope}")

    BrandState = aliased(ObservationAnalysisState)
    SentimentState = aliased(ObservationAnalysisState)
    TargetBrand = aliased(ObservationBrand)
    TargetScope = aliased(RunBrandScope)
    group_cols = _group_columns(group_by)
    outcome_expr = _sentiment_outcome_sql_expr(
        brand_state=BrandState,
        target_brand=TargetBrand,
        sentiment_state=SentimentState,
    )
    columns = [
        *group_cols,
        outcome_expr.label("outcome"),
        func.count(func.distinct(Observation.id)).label("cnt"),
    ]
    mentioned_flag = and_(
        BrandState.status == "success",
        TargetBrand.id.is_not(None),
        TargetBrand.is_mentioned.is_(True),
    )
    if sample_scope == "target_brand_mentioned_valid":
        columns.append(
            func.count(
                func.distinct(case((mentioned_flag, Observation.id), else_=None))
            ).label("mentioned_cnt")
        )

    base = (
        select(*columns)
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .outerjoin(
            TargetScope,
            and_(
                TargetScope.run_id == Observation.run_id,
                TargetScope.brand_role == "target",
            ),
        )
        .outerjoin(
            TargetBrand,
            and_(
                TargetBrand.observation_id == Observation.id,
                TargetBrand.run_brand_scope_id == TargetScope.id,
            ),
        )
        .outerjoin(
            SentimentState,
            and_(
                SentimentState.observation_id == Observation.id,
                SentimentState.analyzer_code == "sentiment",
                SentimentState.observation_brand_id == TargetBrand.id,
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    if sample_scope == "brand_directed_valid":
        base = base.where(_sample_predicate("brand_directed_valid"))
    else:
        base = base.where(_sample_predicate("all_valid"))
    stmt = (
        base.group_by(*group_cols, outcome_expr)
        if group_cols
        else base.group_by(outcome_expr)
    )

    outcome_counts: dict[tuple[object, ...], dict[str, int]] = {}
    mentioned_counts: dict[tuple[object, ...], int] = {}
    for row in db.execute(stmt).all():
        n = len(group_cols)
        group_key = tuple(row[i] for i in range(n))
        outcome = str(row.outcome)
        if outcome == "__integrity_missing_target__":
            raise ValueError("successful brand analysis is missing target fact")
        if outcome == "__integrity_bad_label__":
            raise ValueError("unsupported target sentiment label")
        outcome_counts.setdefault(group_key, {})[outcome] = int(row.cnt or 0)
        if sample_scope == "target_brand_mentioned_valid":
            # COUNT(DISTINCT ...) is per outcome row; summing across the
            # outcome rows in one group yields D (each observation belongs to
            # exactly one outcome).
            mentioned_counts[group_key] = (
                mentioned_counts.get(group_key, 0) + int(row.mentioned_cnt or 0)
            )

    return {
        group_key: (
            counts,
            mentioned_counts.get(group_key, sum(counts.values())),
        )
        for group_key, counts in outcome_counts.items()
    }


def _sql_sentiment_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: tuple[str, ...],
    quality_by_group: dict[tuple[object, ...], MetricQuality],
) -> dict[str, list[MetricAggregate]]:
    definitions = {code: _require_definition(code) for code in metric_codes}
    presence_codes = {
        code
        for code, definition in definitions.items()
        if definition.executor_code == "sentiment_presence_rate"
    }
    if not scope.eligible.run_ids:
        overall = quality_by_group.get((), _empty_quality())
        return {
            code: [
                MetricAggregate(
                    metric_code=definitions[code].metric_code,
                    metric_version=definitions[code].metric_version,
                    group_key=(),
                    numerator=Decimal(0),
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=overall,
                    sentiment_sample_stats=(
                        SentimentSampleStats(0, 0, 0)
                        if code in presence_codes
                        else None
                    ),
                )
            ]
            for code in metric_codes
        }

    sample_scopes = {
        definition.sample_scope for definition in definitions.values()
    }
    counts_by_scope = {
        sample_scope: _sentiment_pool_counts(
            db, scope, sample_scope, group_by
        )
        for sample_scope in sample_scopes
    }

    # Ensure groups with quality but zero samples still emit.
    group_keys: set[tuple[object, ...]] = set()
    for scope_counts in counts_by_scope.values():
        group_keys.update(scope_counts)
    if not group_by:
        group_keys.add(())
    else:
        group_keys.update(quality_by_group)

    out: dict[str, list[MetricAggregate]] = {code: [] for code in metric_codes}
    for group_key in group_keys:
        quality = quality_by_group.get(
            () if not group_by else group_key,
            _empty_quality(),
        )
        directed_outcomes, directed_denominator = counts_by_scope.get(
            "brand_directed_valid", {}
        ).get(group_key, ({}, 0))
        directed_incomplete = directed_outcomes.get("unavailable", 0) > 0
        if quality.expected_count == 0 or (
            not group_by
            and quality.brand_directed_answer_count == 0
            and directed_denominator == 0
        ):
            base_status: DataStatus = "unavailable"
        elif directed_incomplete:
            base_status = "incomplete"
        else:
            base_status = "complete"

        for code in metric_codes:
            defn = definitions[code]
            if defn.executor_code == "sentiment_outcome_rate":
                outcome = str(defn.parameters["outcome"])
                numerator = directed_outcomes.get(outcome, 0)
                status: DataStatus = (
                    "unavailable" if directed_denominator == 0 else base_status
                )
                out[code].append(
                    MetricAggregate(
                        metric_code=defn.metric_code,
                        metric_version=defn.metric_version,
                        group_key=group_key,
                        numerator=Decimal(numerator),
                        denominator=(
                            Decimal(directed_denominator)
                            if directed_denominator
                            else None
                        ),
                        metric_value=_ratio(numerator, directed_denominator),
                        data_status=status,
                        quality=quality,
                    )
                )
                continue

            assert defn.executor_code == "sentiment_presence_rate"
            presence_outcomes, mentioned = counts_by_scope[
                defn.sample_scope
            ].get(group_key, ({}, 0))
            analyzed = sum(
                presence_outcomes.get(label, 0)
                for label in _VALID_SENTIMENT_LABELS
            )
            polarity = str(defn.parameters["polarity"])
            matched = (
                {"positive", "mixed"}
                if polarity == "positive"
                else {"negative", "mixed"}
            )
            numerator = sum(presence_outcomes.get(label, 0) for label in matched)
            brand_coverage = quality.analyzer_coverage.get("brand")
            if mentioned == 0 or analyzed == 0:
                status = "unavailable"
            elif analyzed < mentioned or brand_coverage != Decimal(1):
                status = "incomplete"
            else:
                status = "complete"
            presence_quality = dataclass_replace(
                quality,
                analyzer_coverage={
                    **quality.analyzer_coverage,
                    "sentiment": _ratio(analyzed, mentioned),
                },
            )
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=group_key,
                    numerator=Decimal(numerator),
                    denominator=Decimal(mentioned) if mentioned else None,
                    metric_value=(
                        _ratio(numerator, mentioned)
                        if mentioned > 0 and analyzed > 0
                        else None
                    ),
                    data_status=status,
                    quality=presence_quality,
                    sentiment_sample_stats=SentimentSampleStats(
                        mentioned_answer_count=mentioned,
                        analyzed_answer_count=analyzed,
                        unavailable_answer_count=mentioned - analyzed,
                    ),
                )
            )
    return out


# --- Ranking support (SQL histograms; no full Observation row-load) ---



def sql_rank_histograms(
    db: Session,
    scope: ObservationScope,
    *,
    ranking_scope: Literal["configured", "all"],
) -> tuple[int, list[tuple[str, int | None, str, str, bool, bool, int, int]]]:
    """Return (organic_count, histogram rows).

    Histogram row:
    (identity_key, brand_id, brand_key, brand_name, is_target, is_configured, rank_no, count)

    附加品牌比较范围时，仅与 ``(brand_id, 当前生效代次)`` 匹配的 RunBrandScope
    投影为 configured identity（``brand:{id}``）；配置品牌旧代次与其余身份一律
    作为 provider 观察事实（``provider:{key}``）保留在全池，不并入当前竞品分数。
    """
    if not scope.eligible.run_ids:
        return 0, []

    sample = (
        select(Observation.id.label("id"), Observation.run_id.label("run_id"))
        .where(
            *_scope_observation_filters(scope),
            _sample_predicate("organic_brand"),
        )
        .cte("organic_obs")
    )
    organic_count = int(
        db.execute(select(func.count()).select_from(sample)).scalar_one() or 0
    )

    members = _brand_stat_members(scope)
    filters = [
        ObservationBrand.is_mentioned.is_(True),
        ObservationBrand.rank_no.is_not(None),
    ]
    cohort_ids = tuple(int(run_id) for run_id in scope.eligible.run_ids)

    if members is not None:
        # 成员匹配收进 RBS 小表 CTE（每品牌每 Run 一行）：coalesce(代次) 非等值
        # 连接只在小表上求值一次；观察行热路径只做 rbs_id 等值连接，避免 PG 按
        # 成员数重复扫描 observation 链路（Nested Loop loops≈26 万）。
        members_cte = _members_cte(members)
        member_rbs = _member_rbs_cte(members_cte, cohort_ids)
        if ranking_scope == "configured":
            # 分组只用原始列（brand_id/brand_key/display_name/brand_role/rank_no），
            # identity 与 is_target 等派生值在外层投影，避免 CASE/concat 进入
            # sort key 膨胀排序成本。
            stmt = (
                select(
                    func.concat(
                        literal("brand:"),
                        func.cast(member_rbs.c.brand_id, String),
                    ).label("identity_key"),
                    member_rbs.c.brand_id.label("brand_id"),
                    member_rbs.c.brand_key.label("brand_key"),
                    member_rbs.c.display_name.label("brand_name"),
                    (member_rbs.c.brand_role == "target").label("is_target"),
                    literal(True).label("is_configured"),
                    ObservationBrand.rank_no.label("rank_no"),
                    func.count().label("obs_count"),
                )
                .select_from(sample)
                .join(
                    ObservationBrand,
                    ObservationBrand.observation_id == sample.c.id,
                )
                .join(member_rbs, member_rbs.c.rbs_id == ObservationBrand.run_brand_scope_id)
                .where(*filters)
                .group_by(
                    member_rbs.c.brand_id,
                    member_rbs.c.brand_key,
                    member_rbs.c.display_name,
                    member_rbs.c.brand_role,
                    ObservationBrand.rank_no,
                )
            )
        else:
            # all 范围：provider 行继续从原始 RBS 取品牌键/名称；命中成员的 RBS
            # 投影为 configured identity（brand_id 非空），未命中为 provider。
            stmt = (
                select(
                    case(
                        (
                            member_rbs.c.brand_id.is_not(None),
                            func.concat(
                                literal("brand:"),
                                func.cast(member_rbs.c.brand_id, String),
                            ),
                        ),
                        else_=func.concat(
                            literal("provider:"), RunBrandScope.brand_key_snapshot
                        ),
                    ).label("identity_key"),
                    member_rbs.c.brand_id.label("brand_id"),
                    RunBrandScope.brand_key_snapshot.label("brand_key"),
                    RunBrandScope.display_name_snapshot.label("brand_name"),
                    (RunBrandScope.brand_role == "target").label("is_target"),
                    member_rbs.c.brand_id.is_not(None).label("is_configured"),
                    ObservationBrand.rank_no.label("rank_no"),
                    func.count().label("obs_count"),
                )
                .select_from(sample)
                .join(
                    ObservationBrand,
                    ObservationBrand.observation_id == sample.c.id,
                )
                .join(
                    RunBrandScope,
                    RunBrandScope.id == ObservationBrand.run_brand_scope_id,
                )
                .outerjoin(member_rbs, member_rbs.c.rbs_id == RunBrandScope.id)
                .where(*filters)
                .group_by(
                    member_rbs.c.brand_id,
                    RunBrandScope.brand_key_snapshot,
                    RunBrandScope.display_name_snapshot,
                    RunBrandScope.brand_role,
                    ObservationBrand.rank_no,
                )
            )
    else:
        identity = case(
            (
                RunBrandScope.configured_brand_id_snapshot.is_not(None),
                func.concat(
                    literal("brand:"),
                    func.cast(RunBrandScope.configured_brand_id_snapshot, String),
                ),
            ),
            else_=func.concat(literal("provider:"), RunBrandScope.brand_key_snapshot),
        )
        brand_id_col = RunBrandScope.configured_brand_id_snapshot
        is_configured_col = RunBrandScope.is_configured.is_(True)
        if ranking_scope == "configured":
            filters.append(RunBrandScope.is_configured.is_(True))

        stmt = (
            select(
                identity.label("identity_key"),
                brand_id_col.label("brand_id"),
                RunBrandScope.brand_key_snapshot.label("brand_key"),
                RunBrandScope.display_name_snapshot.label("brand_name"),
                (RunBrandScope.brand_role == "target").label("is_target"),
                is_configured_col.label("is_configured"),
                ObservationBrand.rank_no.label("rank_no"),
                func.count(func.distinct(sample.c.id)).label("obs_count"),
            )
            .select_from(sample)
            .join(
                ObservationBrand,
                ObservationBrand.observation_id == sample.c.id,
            )
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(*filters)
            .group_by(
                identity,
                brand_id_col,
                RunBrandScope.brand_key_snapshot,
                RunBrandScope.display_name_snapshot,
                RunBrandScope.brand_role,
                is_configured_col,
                ObservationBrand.rank_no,
            )
        )
    rows = []
    for row in db.execute(stmt).all():
        rows.append(
            (
                str(row.identity_key),
                int(row.brand_id) if row.brand_id is not None else None,
                str(row.brand_key),
                str(row.brand_name),
                bool(row.is_target),
                bool(row.is_configured),
                int(row.rank_no),
                int(row.obs_count),
            )
        )
    return organic_count, rows


def cast_str(col: ColumnElement) -> ColumnElement:
    return func.cast(col, String)


def sql_configured_brand_profiles(
    db: Session,
    scope: ObservationScope,
) -> list[tuple[int, str, str]]:
    """(brand_id, brand_name, category) for current configured members.

    附加品牌比较范围时直接从范围成员生成（当前配置与展示名），不从历史
    RunBrandScope 猜当前配置；未附加时回退 cohort RBS 兼容读取。
    """
    members = _brand_stat_members(scope)
    if members is not None:
        return [
            (member.brand_id, member.display_name, member.brand_role)
            for member in members
        ]
    if not scope.eligible.run_ids:
        return []
    rows = db.execute(
        select(RunBrandScope).where(
            RunBrandScope.run_id.in_(scope.eligible.run_ids),
            RunBrandScope.is_configured.is_(True),
            RunBrandScope.configured_brand_id_snapshot.is_not(None),
        )
    ).scalars().all()
    seen: set[int] = set()
    out: list[tuple[int, str, str]] = []
    for scope_row in rows:
        brand_id = scope_row.configured_brand_id_snapshot
        if brand_id is None or brand_id in seen:
            continue
        seen.add(brand_id)
        category = "target" if scope_row.brand_role == "target" else "competitor"
        out.append((brand_id, scope_row.display_name_snapshot, category))
    return out
