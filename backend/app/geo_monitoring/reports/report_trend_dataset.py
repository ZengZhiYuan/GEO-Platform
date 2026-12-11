"""报告第 1.2 节交互趋势数据集：预计算核心词 × 平台 × 指标的全部筛选组合。

只组合指标层已经算好的确定性结果，不在本模块复刻任何指标公式：

- 核心词筛选组通过冻结 Prompt ID 集映射到 ``Prompt.core_keyword_id``，
  无核心词的问题（``core_keyword_id IS NULL``）归入「未归类」组；
- 四个固定分组形状（无维度 / 核心词 / 平台 / 核心词 + 平台）各一次集合聚合，
  四个组合在 Python 内组装，查询数不随核心词 × 平台 × 指标 × 日期数增长；
- 总体对比（``overall_by_filter``）复用同一批分组形状，按「本期 / 对比期」两个
  周期桶各聚合一次：周期值由指标层对同一周期内的分子分母求和后重算，不是每日
  指标值的平均；无本期边界时整块为空，不臆测对比期；
- 自然样本池由指标层统一限定为 ``organic_brand``（排除品牌导向问题），
  ``organic_answer_count`` / ``excluded_brand_directed_count`` 直接取自同一
  单元格的 ``MetricQuality``，不进入业务指标分母；
- Decimal 一律序列化为十进制字符串，``None`` 原样保留（缺日不补 0、不插值）。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace as dataclass_replace
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import Prompt
from app.geo_monitoring.reports.competitive_periodic_scope import _fresh_scope_platforms
from app.geo_monitoring.services.brand_scope import configured_metric_key
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    MetricGroupDimension,
    aggregate_brand_metrics_by_day_filters,
    aggregate_brand_metrics_by_period_filters,
)
from app.geo_monitoring.services.observation_scope import ObservationScope

# 第 1.2 节固定指标集合（顺序即前端下拉顺序）
REPORT_TREND_METRIC_CODES: tuple[str, ...] = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "comprehensive_rank",
)

# code -> (label, unit, direction)；unit/direction 决定前端格式化与 Y 轴方向
_METRIC_METADATA: dict[str, tuple[str, str, str]] = {
    "mention_rate": ("提及率", "percent", "higher"),
    "top1_rate": ("首位提及率", "percent", "higher"),
    "top3_rate": ("Top3 提及率", "percent", "higher"),
    "top10_rate": ("Top10 提及率", "percent", "higher"),
    "share_of_voice": ("声量占比 SOV", "percent", "higher"),
    "average_rank": ("被提及时平均排名", "rank", "lower"),
    "rank_score": ("排名竞争力", "score", "higher"),
    "comprehensive_rank": ("综合排名", "rank_int", "lower"),
}

# 名次位置类指标 Y 轴反向（名次 1 在上）。
# 只包含「值即名次、越小越好」的指标：``rank_score`` 是排名竞争力得分
# （``u(r) = p**(r-1)``，p∈(0.5,1)，第 1 名为 1.0 且得分越高越好），属于分值而非
# 名次位置，反向会把最优值画到图底，因此不在此集合内（``direction="higher"``）。
_AXIS_REVERSED_CODES = frozenset({"average_rank", "comprehensive_rank"})

_DEFAULT_METRIC_CODE = "mention_rate"

_ALL_FILTER_LABEL = "*"

# 四个固定分组形状：无维度 / 核心词 / 平台 / 核心词 + 平台
_GROUP_SHAPES: tuple[tuple[MetricGroupDimension, ...], ...] = (
    (),
    ("core_keyword_id",),
    ("platform_code",),
    ("core_keyword_id", "platform_code"),
)


@dataclass(frozen=True)
class ReportTrendFilterGroup:
    """单个核心词筛选组：稳定 value、展示 label 与冻结 Prompt ID 集。

    ``cell_declared=True`` 时 ``core_keyword_id`` 为调用方声明的权威单元格
    （``None`` 表示「未归类」），数据集不再按当前 ``Prompt.core_keyword_id``
    解析该组，也不做跨核心词校验：冻结快照的筛选维度就是口径本身，冻结之后被
    重新归类/清空核心词的 Prompt 只是落在该单元格之外，不会让报告生成失败。

    ``cell_declared=False``（默认）保持原有行为：按当前归类解析每个 Prompt 的
    ``core_keyword_id``，解析不到或同组跨越多个核心词时显式失败 —— 实时预览与
    历史 v2/v3 快照路径依赖该校验。
    """

    value: str
    label: str
    prompt_ids: tuple[int, ...]
    core_keyword_id: int | None = None
    cell_declared: bool = False


def build_report_trend_dataset(
    db: Session,
    scope: ObservationScope,
    *,
    metric_codes: tuple[str, ...],
    core_keyword_groups: tuple[ReportTrendFilterGroup, ...],
    platform_codes: tuple[str, ...],
    timezone: str,
    current_period_start: date | None = None,
) -> dict[str, object]:
    """生成前端可直接切换的全部筛选组合和元数据。

    ``scope`` 为报告自身的冻结 ObservationScope（已附加品牌比较范围）：
    本期返回本期 Run 的自然日，如需同时给出对比期点，请传入覆盖两期的合并
    scope 并通过 ``current_period_start``（本期首个自然日，按报告时区）划分；
    未传入时全部点标记为 ``current``（单期 scope 的默认语义），不在缺少边界
    信息时臆测对比期。

    ``timezone`` 为报告业务时区，用于校验 —— 自然日边界由冻结 scope 的
    ``run_dates`` 决定（与指标层按日聚合同一口径），不在报告层重新折算日期。

    输出契约见模块文档：``metrics`` / ``core_keywords`` / ``platforms`` /
    ``series_by_filter`` / ``overall_by_filter`` / ``default_selection``。
    ``overall_by_filter`` 仅在传入 ``current_period_start`` 时非空。
    """
    ZoneInfo(timezone)
    requested_codes = tuple(dict.fromkeys(str(code) for code in metric_codes))
    if not requested_codes:
        raise ValueError("metric_codes must not be empty")
    unknown = [code for code in requested_codes if code not in _METRIC_METADATA]
    if unknown:
        raise ValueError(f"unsupported trend metric_code: {unknown}")
    if scope.brand_comparison_scope is None:
        raise ValueError(
            "build_report_trend_dataset requires brand_comparison_scope"
        )
    target_key = configured_metric_key(scope.brand_comparison_scope.target.brand_id)

    keyword_options = _keyword_options(db, core_keyword_groups)
    platform_options = [
        {"value": item["code"], "label": item["label"]}
        for item in _fresh_scope_platforms(
            db, platform_codes=tuple(sorted(set(platform_codes)))
        )
    ]

    # 冻结 Prompt 集 = 全部核心词筛选组的并集；核心词分组只在该集合内统计，
    # 不把范围外同名核心词的 Prompt 混入趋势。
    frozen_prompt_ids = tuple(
        sorted({int(pid) for group in core_keyword_groups for pid in group.prompt_ids})
    )
    frozen_scope = dataclass_replace(scope, prompt_ids=frozen_prompt_ids)

    aggregates_by_shape: dict[tuple[str, ...], _ShapeIndex] = {}
    for shape in _GROUP_SHAPES:
        aggregates_by_shape[shape] = _index_shape(
            aggregate_brand_metrics_by_day_filters(
                db, frozen_scope, requested_codes, group_by=shape
            )
        )

    axis = _date_axis(scope)
    # 总体对比：仅在已知本期起点（能划出对比期）时聚合，两个周期桶各一次分组聚合
    period_of_run = (
        {
            int(run_id): ("current" if day >= current_period_start else "comparison")
            for run_id, day in frozen_scope.eligible.run_dates
        }
        if current_period_start is not None
        else None
    )
    overall_by_shape: dict[tuple[str, ...], _ShapeIndex] = {}
    if period_of_run is not None:
        for shape in _GROUP_SHAPES:
            overall_by_shape[shape] = _index_shape(
                aggregate_brand_metrics_by_period_filters(
                    db,
                    frozen_scope,
                    requested_codes,
                    group_by=shape,
                    period_of_run=period_of_run,
                )
            )

    series_by_filter: dict[str, list[dict[str, Any]]] = {}
    overall_by_filter: dict[str, dict[str, Any]] = {}
    for metric_code in requested_codes:
        for keyword_option, platform_option, dimensions, cell_values in _filter_cells(
            keyword_options, platform_options
        ):
            # 全部 与 单个筛选值 都用同一份预聚合结果查表，不重算指标
            key = _series_key(metric_code, keyword_option, platform_option)
            series_by_filter[key] = _series_points(
                aggregates_by_shape[dimensions],
                values=cell_values,
                metric_code=metric_code,
                member_key=target_key,
                axis=axis,
                current_period_start=current_period_start,
            )
            if period_of_run is None:
                continue
            index = overall_by_shape[dimensions]
            overall_by_filter[key] = {
                "metric_code": metric_code,
                "current": _overall_point(
                    index,
                    values=cell_values,
                    metric_code=metric_code,
                    member_key=target_key,
                    period="current",
                ),
                "comparison": _overall_point(
                    index,
                    values=cell_values,
                    metric_code=metric_code,
                    member_key=target_key,
                    period="comparison",
                ),
            }

    return {
        "metrics": [
            {
                "code": code,
                "label": _METRIC_METADATA[code][0],
                "unit": _METRIC_METADATA[code][1],
                "direction": _METRIC_METADATA[code][2],
                "axis_reversed": code in _AXIS_REVERSED_CODES,
            }
            for code in requested_codes
        ],
        "core_keywords": [
            {"value": option["value"], "label": option["label"]}
            for option in keyword_options
        ],
        "platforms": list(platform_options),
        "series_by_filter": series_by_filter,
        "overall_by_filter": overall_by_filter,
        "default_selection": {
            "metric_code": (
                _DEFAULT_METRIC_CODE
                if _DEFAULT_METRIC_CODE in requested_codes
                else requested_codes[0]
            ),
            "core_keyword_id": None,
            "platform_code": None,
        },
    }


# 单元格索引：分组维度值 -> (首键, member_key) -> {metric_code: MetricAggregate}
# 首键为自然日（按日聚合）或周期标签（按周期聚合）。
_ShapeIndex = dict[tuple[object, ...], dict[tuple[object, str], dict[str, MetricAggregate]]]

# 单个筛选组合的产出：(核心词选项, 平台选项, 分组形状, 维度值)；None 表示「全部」
_FilterCell = tuple[
    dict[str, Any] | None, dict[str, Any] | None, tuple[str, ...], tuple[object, ...]
]


def _index_shape(
    cells: dict[tuple[object, ...], list[MetricAggregate]],
) -> _ShapeIndex:
    """单元格索引：分组维度值 -> (首键, member_key) -> {metric_code: 聚合}。

    首键是聚合 ``group_key[0]``，按日聚合法为自然日、按周期聚合法为周期标签。
    """
    index: _ShapeIndex = {}
    for values, aggregates in cells.items():
        bucket = index.setdefault(values, {})
        for aggregate in aggregates:
            first_key = aggregate.group_key[0]
            member_key = aggregate.group_key[-1]
            bucket.setdefault((first_key, member_key), {})[
                aggregate.metric_code
            ] = aggregate
    return index


def _filter_cells(
    keyword_options: Sequence[dict[str, Any]],
    platform_options: Sequence[dict[str, Any]],
) -> Iterator[_FilterCell]:
    """枚举核心词 × 平台的全部筛选组合及其单元格查表键。

    产出 ``(核心词选项, 平台选项, 分组形状, 维度值)``：前两者用 ``None`` 表示
    「全部」，后两者与 ``_GROUP_SHAPES`` 的元素同值同序，直接用于按形状查表。
    """
    for keyword_option in (None, *keyword_options):
        for platform_option in (None, *platform_options):
            dimensions: list[str] = []
            cell_values: list[object] = []
            if keyword_option is not None:
                dimensions.append("core_keyword_id")
                cell_values.append(keyword_option["cell"])
            if platform_option is not None:
                dimensions.append("platform_code")
                cell_values.append(platform_option["value"])
            yield keyword_option, platform_option, tuple(dimensions), tuple(
                cell_values
            )


def _overall_point(
    index: _ShapeIndex,
    *,
    values: tuple[object, ...],
    metric_code: str,
    member_key: str,
    period: str,
) -> dict[str, Any]:
    """周期整段聚合点；该周期该筛选组合没有观测时返回全 null 点（不补 0）。

    ``period`` 与趋势点使用同一套标签（``current`` / ``comparison``）；形状与
    趋势点字段一致，消费者只需处理一种空值形态。
    """
    aggregate = index.get(values, {}).get((period, member_key), {}).get(metric_code)
    if aggregate is None:
        return _empty_metric_fields()
    return {
        "value": _decimal_text(aggregate.metric_value),
        "numerator": _decimal_text(aggregate.numerator),
        "denominator": _decimal_text(aggregate.denominator),
        "organic_answer_count": aggregate.quality.organic_answer_count,
        "excluded_brand_directed_count": (
            aggregate.quality.brand_directed_answer_count
        ),
        "data_status": aggregate.data_status,
    }


def _keyword_options(
    db: Session, groups: Sequence[ReportTrendFilterGroup]
) -> list[dict[str, Any]]:
    """核心词选项 = 传入分组顺序 + 解析出的 ``core_keyword_id`` 单元格值。

    ``cell`` 为组内 Prompt 的 ``core_keyword_id``：全部为 NULL 时即「未归类」
    桶（``None``）。

    调用方义务（``cell_declared=False``，即按当前归类解析的分组）：每个分组的
    ``prompt_ids`` 必须全部指向真实存在的 Prompt，且至少解析出一个。
    ``prompt_ids`` 为空、全部或部分指向不存在的 Prompt 时显式失败（既不生成
    永远为空、无法渲染的序列，也不静默丢弃无法解析的 ID）；同一组跨越多个
    核心词同样显式失败。核心词选项只应包含冻结范围内实际有观测的核心词。

    ``cell_declared=True``（冻结维度）的分组直接使用声明的 ``core_keyword_id``
    作为单元格，跳过上述解析与校验：冻结快照本身就是口径，冻结后重新归类只会
    让 Prompt 落在声明的单元格之外（序列收窄），不会让报告生成失败。
    """
    values = [group.value for group in groups]
    duplicates = {value for value in values if values.count(value) > 1}
    if duplicates:
        raise ValueError(f"duplicate core keyword filter value: {sorted(duplicates)}")

    # 只有未声明单元格的分组需要当前归类解析
    prompt_ids = sorted(
        {
            int(pid)
            for group in groups
            if not group.cell_declared
            for pid in group.prompt_ids
        }
    )
    keyword_by_prompt: dict[int, int | None] = {}
    if prompt_ids:
        rows = db.execute(
            select(Prompt.id, Prompt.core_keyword_id).where(
                Prompt.id.in_(tuple(prompt_ids))
            )
        ).all()
        keyword_by_prompt = {
            int(prompt_id): (int(keyword_id) if keyword_id is not None else None)
            for prompt_id, keyword_id in rows
        }

    options: list[dict[str, Any]] = []
    for group in groups:
        if not group.prompt_ids:
            raise ValueError(
                f"core keyword filter group {group.value!r} has no prompt_ids"
            )
        if group.cell_declared:
            options.append(
                {
                    "value": group.value,
                    "label": group.label,
                    "cell": (
                        int(group.core_keyword_id)
                        if group.core_keyword_id is not None
                        else None
                    ),
                }
            )
            continue
        group_prompt_ids = {int(prompt_id) for prompt_id in group.prompt_ids}
        unresolved = group_prompt_ids - set(keyword_by_prompt)
        if unresolved:
            raise ValueError(
                f"core keyword filter group {group.value!r} references unknown "
                f"prompt ids: {sorted(unresolved)}"
            )
        cells = {keyword_by_prompt[prompt_id] for prompt_id in group_prompt_ids}
        if len(cells) > 1:
            raise ValueError(
                f"core keyword filter group {group.value!r} spans multiple "
                "core_keyword_id values"
            )
        options.append(
            {
                "value": group.value,
                "label": group.label,
                "cell": cells.pop(),
            }
        )
    return options


def _series_key(
    metric_code: str,
    keyword_option: dict[str, Any] | None,
    platform_option: dict[str, Any] | None,
) -> str:
    keyword = (
        _ALL_FILTER_LABEL if keyword_option is None else str(keyword_option["value"])
    )
    platform = (
        _ALL_FILTER_LABEL if platform_option is None else str(platform_option["value"])
    )
    return f"{metric_code}|{keyword}|{platform}"


def _date_axis(scope: ObservationScope) -> list[date]:
    """自然日横轴：冻结 scope 内最早到最晚 Run 日的连续日历日。

    中间没有 Run 的自然日保留为 ``None`` 点：既不补 0 也不插值，只用于占住横轴
    位置，使监测间隔（例如两日一采）在图上可见为一段更长的连线；渲染层跳过空点
    并以单调三次曲线平滑连接，不抬笔断开。
    """
    days = sorted({day for _run_id, day in scope.eligible.run_dates})
    if not days:
        return []
    return [
        days[0] + timedelta(days=offset)
        for offset in range((days[-1] - days[0]).days + 1)
    ]


def _series_points(
    index: _ShapeIndex,
    *,
    values: tuple[object, ...],
    metric_code: str,
    member_key: str,
    axis: Sequence[date],
    current_period_start: date | None,
) -> list[dict[str, Any]]:
    cell = index.get(values, {})
    points: list[dict[str, Any]] = []
    for day in axis:
        period = (
            "comparison"
            if current_period_start is not None and day < current_period_start
            else "current"
        )
        aggregate = cell.get((day, member_key), {}).get(metric_code)
        if aggregate is None:
            points.append(_empty_point(day, period))
            continue
        points.append(
            {
                "date": day.isoformat(),
                "period": period,
                "value": _decimal_text(aggregate.metric_value),
                "numerator": _decimal_text(aggregate.numerator),
                "denominator": _decimal_text(aggregate.denominator),
                "organic_answer_count": aggregate.quality.organic_answer_count,
                "excluded_brand_directed_count": (
                    aggregate.quality.brand_directed_answer_count
                ),
                "data_status": aggregate.data_status,
            }
        )
    return points


def _empty_point(day: date, period: str) -> dict[str, Any]:
    return {"date": day.isoformat(), "period": period, **_empty_metric_fields()}


def report_metric_labels() -> dict[str, str]:
    """报告可复用的指标中文名称；展示与趋势图保持同一来源。"""
    return {code: meta[0] for code, meta in _METRIC_METADATA.items()}


def _empty_metric_fields() -> dict[str, Any]:
    """无观测单元格的指标字段：一律 null / 0，绝不补 0 值。"""
    return {
        "value": None,
        "numerator": None,
        "denominator": None,
        "organic_answer_count": 0,
        "excluded_brand_directed_count": 0,
        "data_status": "unavailable",
    }


def _decimal_text(value: object) -> str | None:
    """Decimal 一律转十进制字符串；``None`` 原样保留，绝不补 0。"""
    return None if value is None else str(value)
