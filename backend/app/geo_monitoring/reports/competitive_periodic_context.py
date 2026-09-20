"""二期竞争周期报告：确定性 context 构建器（不调用 LLM / Agent）。

构建流程严格复用现有确定性服务：
- scope：``build_competitive_scope_snapshot`` -> ``resolve_observation_scope``（end_exclusive）；
- 指标：``build_overview_metrics_payload`` / ``aggregate_brand_metrics_by_day`` /
  ``get_competitor_analysis``（Top10 等全部来自统一指标层，本模块不复制公式）；
- 周期：``compute_previous_period`` / ``PERIODIC_REPORT_TIMEZONE``。

叙述组装器只根据已计算 KPI、可比状态、数据缺口与章节状态输出固定可审计句式，
绝不调用 LLM，也不把 ``optimization_reason`` 当作确定性结论。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorProject, Prompt
from app.geo_monitoring.reports.competitive_periodic_model import (
    NO_DATA_STATUS,
    NOT_CONFIGURED_STATUS,
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_APPLICABLE,
    SECTION_STATUS_NOT_CONFIGURED,
    SECTION_STATUS_PARTIAL,
    SectionStatus,
    section_status,
)
from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
    build_work_citation_history_snapshot,
    validate_work_citation_history_snapshot,
    work_citation_history_section,
)
from app.geo_monitoring.reports.competitive_periodic_scope import (
    SCOPE_SCHEMA_VERSION,
    CompetitiveScopeSnapshot,
    _fresh_scope_core_keywords,
    _fresh_scope_observation_prompt_ids,
    build_competitive_scope_snapshot,
    build_competitive_scope_snapshot_from_frozen,
    validate_frozen_scope_snapshot,
)
from app.geo_monitoring.reports.period import PERIODIC_REPORT_TIMEZONE
from app.geo_monitoring.reports.report_trend_dataset import (
    REPORT_TREND_METRIC_CODES,
    ReportTrendFilterGroup,
    build_report_trend_dataset,
)
from app.geo_monitoring.services.competitor_analysis import get_competitor_analysis
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    aggregate_brand_metrics_by_day,
)
from app.geo_monitoring.services.observation_readers import (
    build_overview_metrics_payload,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)

_RATE_QUANT = Decimal("0.0001")
_PERCENT_QUANT = Decimal("0.01")
_TREND_PERCENT_QUANT = Decimal("0.01")
_TREND_RANK_QUANT = Decimal("0.01")

# 首屏四 KPI：提及率 / 首位提及率 / Top3 / Top10（均为确定性指标）
_OVERVIEW_KPI_KEYS = (
    ("brand_mention_rate", "提及率", "rate"),
    ("brand_top1_mention_rate", "首位提及率", "rate"),
    ("brand_top3_mention_rate", "Top3 提及率", "rate"),
    ("brand_top10_mention_rate", "Top10 提及率", "rate"),
)
# 核心指标环比表：在四 KPI 基础上增加 SOV / 综合排名 / 平均排名
_COMPARISON_KPI_KEYS = _OVERVIEW_KPI_KEYS + (
    ("share_of_voice", "声量占比 SOV", "rate"),
    ("average_rank", "平均排名", "rank"),
    ("comprehensive_rank", "综合排名", "rank"),
)


@dataclass(frozen=True)
class _KpiRow:
    key: str
    label: str
    current: str | None
    previous: str | None
    change: str | None
    comparable: bool
    reason: str | None


def _project_timezone(db: Session, project_id: int) -> str:
    project = db.get(MonitorProject, project_id)
    return (project.timezone if project and project.timezone else PERIODIC_REPORT_TIMEZONE)


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (TypeError, ValueError, ArithmeticError):
        return None


def _fmt_percent(value: Decimal | None) -> str | None:
    """比率小数 -> '12.34%'；None 保持 None（无分母不是 0）。

    ``normalize()`` 后整百值会呈现为科学计数（1E+2），固定用 ``'f'`` 格式
    还原为普通十进制（100%）。
    """
    if value is None:
        return None
    percent = value * 100
    text = percent.quantize(_PERCENT_QUANT).normalize()
    return f"{format(text, 'f')}%"


def _fmt_rank(value: Decimal | None, *, precision: int = 2) -> str | None:
    if value is None:
        return None
    quant = Decimal("1").scaleb(-precision)
    return str(value.quantize(quant).normalize())


def _trend_value_filter(value: Any, unit: str) -> str:
    """趋势点展示格式：由后端 unit 元数据决定精度，口径与前端 JS 一致。

    percent 两位小数百分比、rank / score 两位小数、rank_int 整数；``null``
    （空分母或缺日）显示「—」，绝不补 0。固定两位小数（不做 ``normalize``），
    并且统一按 **ROUND_HALF_UP** 处理末位进位，与前端 ``toFixed(2)`` /
    ``Math.round`` 的「远离零进位」一致（等价：0.03125 → 3.13%）。

    第 1.2 节所有展示值（趋势数据表、总体对比）都经本函数格式化；渲染层把它
    注册为 Jinja ``trend_value`` filter，避免服务端与前端两套口径。

    已知边界：前端把 JSON 里的十进制字符串转成 IEEE-754 双精度再格式化，
    因此当末位进位发生在**非二进制精确**的十进制 tie 上时仍可能相差 1 个末位
    （例：``0.28495`` → 服务端 28.50%、前端 28.49%）。带 4 位小数量化
    （``_RATE_QUANT``）的常规比率取值不会命中这一类 tie。
    """
    if value is None or value == "":
        return "—"
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    if unit == "percent":
        percent = (decimal * 100).quantize(
            _TREND_PERCENT_QUANT, rounding=ROUND_HALF_UP
        )
        return f"{format(percent, 'f')}%"
    if unit == "rank_int":
        return str(int(decimal.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
    return format(decimal.quantize(_TREND_RANK_QUANT, rounding=ROUND_HALF_UP), "f")


def _change_text(
    current: Decimal | None,
    previous: Decimal | None,
    kind: str,
) -> str | None:
    """环比变化文本；任一缺失或不可比时返回 None。"""
    if current is None or previous is None:
        return None
    if kind == "rate":
        diff = (current - previous) * 100
        quant = Decimal("0.01")
        rounded = diff.quantize(quant)
        if rounded == 0:
            return "持平"
        return f"{'+' if rounded > 0 else ''}{rounded}%"
    if kind == "rank":
        diff = current - previous
        if diff == 0:
            return "持平"
        direction = "提升" if diff < 0 else "下降"
        return f"{direction} {abs(int(diff))} 位"
    return None


def _kpi_row(
    key: str,
    label: str,
    kind: str,
    current: Any,
    previous: Any,
    comparable: bool,
    reason: str | None,
) -> dict[str, Any]:
    cur = _parse_decimal(current)
    prev = _parse_decimal(previous)
    if kind == "rate":
        cur_text = _fmt_percent(cur)
        prev_text = _fmt_percent(prev)
    else:
        cur_text = _fmt_rank(cur)
        prev_text = _fmt_rank(prev)
    change = _change_text(cur, prev, kind) if comparable else None
    return {
        "key": key,
        "label": label,
        "current": cur_text,
        "previous": prev_text if comparable else None,
        "change": change,
        "comparable": comparable,
        "reason": reason,
    }


def _overview_section(
    current_payload: dict[str, Any] | None,
    previous_payload: dict[str, Any] | None,
    snapshot: CompetitiveScopeSnapshot,
    *,
    completeness: str,
) -> dict[str, Any]:
    comparable = snapshot.comparison.comparable
    reason = snapshot.comparison.reason_text
    current = current_payload or {}
    previous = previous_payload or {}
    kpis = [
        _kpi_row(
            key,
            label,
            kind,
            current.get(key),
            previous.get(key) if comparable else None,
            comparable,
            reason,
        )
        for key, label, kind in _OVERVIEW_KPI_KEYS
    ]
    status = (
        SECTION_STATUS_COMPLETE
        if completeness == "complete"
        else SECTION_STATUS_PARTIAL
    )
    status_obj = section_status(
        status,
        "complete" if status == SECTION_STATUS_COMPLETE else "partial_data",
        "监测数据完整" if status == SECTION_STATUS_COMPLETE else "监测数据部分可用",
    )
    return {
        "status": status_obj.to_dict(),
        "kpis": kpis,
        "summary": _assemble_narration(kpis, snapshot, completeness),
    }


def _comparison_section(
    current_payload: dict[str, Any] | None,
    previous_payload: dict[str, Any] | None,
    snapshot: CompetitiveScopeSnapshot,
) -> dict[str, Any]:
    comparable = snapshot.comparison.comparable
    reason = snapshot.comparison.reason_text
    current = current_payload or {}
    previous = previous_payload or {}
    rows = [
        _kpi_row(
            key,
            label,
            kind,
            current.get(key),
            previous.get(key) if comparable else None,
            comparable,
            reason,
        )
        for key, label, kind in _COMPARISON_KPI_KEYS
    ]
    if comparable:
        status = section_status(
            SECTION_STATUS_COMPLETE, "comparable", "两期口径一致，环比有效"
        )
    else:
        status = section_status(
            SECTION_STATUS_PARTIAL, "not_comparable", reason or "两期口径不一致，无法环比"
        )
    return {
        "status": status.to_dict(),
        "comparable": comparable,
        "reason_code": snapshot.comparison.reason_code,
        "reason": reason,
        "rows": rows,
    }


def _bucket_key(day: date, report_type: str) -> tuple[tuple[Any, ...], str]:
    """桶 key（排序键, 标签）：周报=日、月报=ISO 周、季报=自然月。"""
    if report_type == "weekly":
        return (day.isoformat(),), day.isoformat()
    if report_type == "monthly":
        iso_year, iso_week, _ = day.isocalendar()
        return (iso_year, iso_week), f"{iso_year}-W{iso_week:02d}"
    return (day.year, day.month), f"{day.year}-{day.month:02d}"


def _reaggregate(aggs: list[MetricAggregate | None]) -> Decimal | None:
    """对归并桶重算比率：分子分母求和后重算，空分母返回 None（不补零）。"""
    numerator = sum(
        (a.numerator for a in aggs if a is not None and a.numerator is not None),
        Decimal("0"),
    )
    denominator = sum(
        (a.denominator for a in aggs if a is not None and a.denominator is not None),
        Decimal("0"),
    )
    if denominator == 0:
        return None
    return numerator / denominator


# 章节状态与缺口计数只需提及率序列：交互式第 1.2 节由 trend_interactive 承载，
# 静态 SVG 已下线，不再为无人消费的 top1_rate / SOV 序列重复聚合。
_TREND_GAP_METRIC_CODE = "mention_rate"
# 目标品牌在指标层 cohort 中的固定成员键（单指标调用的内层 key）
_TREND_TARGET_MEMBER_KEY = "target"


def _trend_points(
    by_day: dict[date, dict[str, MetricAggregate]],
    snapshot: CompetitiveScopeSnapshot,
    report_type: str,
    timezone: str,
) -> list[dict[str, Any]]:
    """生成提及率趋势点：覆盖完整窗口（周=14 日、月=两月周粒度、季=两季月粒度）。

    缺失时点保留为空点（gap），不补零；``by_day`` 的 key 为项目本地日期。
    只聚合单个指标，因此内层 key 为目标品牌成员键（``target``）；多指标调用会
    加 ``{metric_code}:`` 前缀，本函数已不再使用该形态。
    """
    zone = ZoneInfo(timezone)
    start_date = snapshot.previous_start.astimezone(zone).date()
    end_date = snapshot.period_end.astimezone(zone).date()
    current_start_local = snapshot.period_start.astimezone(zone).date()

    days: list[date] = []
    day = start_date
    while day < end_date:
        days.append(day)
        day += timedelta(days=1)

    buckets: dict[tuple[Any, ...], list[date]] = {}
    bucket_days: dict[tuple[Any, ...], date] = {}
    bucket_labels: dict[tuple[Any, ...], str] = {}
    for d in days:
        key, label = _bucket_key(d, report_type)
        buckets.setdefault(key, []).append(d)
        bucket_days.setdefault(key, d)
        bucket_labels[key] = label

    points: list[dict[str, Any]] = []
    for key in buckets:
        aggs = [
            by_day.get(d, {}).get(_TREND_TARGET_MEMBER_KEY) for d in buckets[key]
        ]
        value = _reaggregate(aggs)
        anchor_day = bucket_days[key]
        points.append(
            {
                "label": bucket_labels[key],
                "value": value,
                "period": (
                    "current" if anchor_day >= current_start_local else "previous"
                ),
                "gap": value is None,
            }
        )
    points.sort(key=lambda p: p["label"])
    return points
def _resolve_combined_scope(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    project_id: int,
    prompt_ids: tuple[int, ...] | None,
):
    """当前周期 + 紧邻上期合并窗口 scope（趋势复用）。

    冻结路径直接复用快照内的合并 Run 集（不触发实时 cohort 解析）；实时路径按
    同一兼容 cohort 语义解析，勾选 Prompt 范围与报告其它章节一致。
    """
    combined_scope = snapshot.combined_scope
    if combined_scope is not None:
        return combined_scope
    return resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=snapshot.previous_start,
            end_at=snapshot.period_end,
            end_exclusive=True,
            prompt_ids=(
                tuple(int(pid) for pid in prompt_ids)
                if prompt_ids
                else None
            ),
        ),
    )


def _trend_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    report_type: str,
    project_id: int,
    prompt_ids: tuple[int, ...] | None = None,
    *,
    combined_scope=None,
) -> dict[str, Any]:
    """章节状态与缺口计数：只保留仍被消费的最小趋势计算。

    第 1.2 节的图表已由 ``trend_interactive`` 承载，静态趋势 SVG 下线；本函数
    不再渲染任何曲线，只产出：

    - ``status``：模板的小字说明行按它取值；
    - ``gaps``：报告 LLM 事实快照（``report_source_optimization``）读取的缺口数，
      因此必须保留提及率的分桶序列；
    - ``points``：上述缺口计数的来源（仅提及率一条），供审计与既有断言使用。
    """
    # 趋势窗口 = 当前周期 + 紧邻上期；冻结路径直接使用快照内合并 Run 集，
    # 实时路径按同一兼容 cohort 解析（每份报告只解析一次，由调用方传入）
    if combined_scope is None:
        combined_scope = _resolve_combined_scope(db, snapshot, project_id, prompt_ids)
    if combined_scope is None or not combined_scope.eligible.run_ids:
        return {
            "status": NO_DATA_STATUS.to_dict(),
            "granularity": report_type,
            "points": {_TREND_GAP_METRIC_CODE: []},
            "gaps": 0,
        }
    by_day = aggregate_brand_metrics_by_day(
        db, combined_scope, [_TREND_GAP_METRIC_CODE]
    )
    timezone = _project_timezone(db, project_id)
    points = _trend_points(by_day, snapshot, report_type, timezone)
    gaps = sum(1 for point in points if point["gap"])
    status = (
        section_status(SECTION_STATUS_COMPLETE, "complete", "趋势数据完整")
        if gaps < len(points)
        else section_status(
            SECTION_STATUS_PARTIAL, "partial_gaps", "趋势数据不足，无法绘制曲线"
        )
    )
    return {
        "status": status.to_dict(),
        "granularity": report_type,
        "points": {_TREND_GAP_METRIC_CODE: points},
        "gaps": gaps,
    }


# 第 1.2 节「未归类」筛选值必须非空且稳定：前端 ``keyword || "*"`` 会把空串
# 当成「全部核心词」，导致未归类问题静默混入全部序列。
_UNCLASSIFIED_KEYWORD_VALUE = "unclassified"
_UNCLASSIFIED_KEYWORD_LABEL = "未归类"


def _empty_trend_interactive() -> dict[str, Any]:
    """无可用趋势 Run：返回结构完整的空数据集（模板走空态分支，不渲染曲线）。"""
    return {
        "metrics": [],
        "core_keywords": [],
        "platforms": [],
        "series_by_filter": {},
        "overall_by_filter": {},
        "default_selection": {
            "metric_code": None,
            "core_keyword_id": None,
            "platform_code": None,
        },
    }


# 第 1.2 节总体对比的周期标签：与趋势点 period 标签（current / comparison）对应
_OVERALL_PERIOD_LABELS: dict[str, dict[str, str]] = {
    "weekly": {"current": "本周", "comparison": "上周"},
    "monthly": {"current": "本月", "comparison": "上月"},
    "quarterly": {"current": "本季", "comparison": "上季"},
}
_OVERALL_PERIOD_LABELS_DEFAULT = {"current": "本期", "comparison": "上期"}


def _overall_periods(
    snapshot: CompetitiveScopeSnapshot, report_type: str, timezone: str
) -> dict[str, dict[str, str]]:
    """两列表头：『（2026.09.07 ~ 2026.09.13）上周』（左闭右开转显示末日）。"""
    zone = ZoneInfo(timezone)
    labels = _OVERALL_PERIOD_LABELS.get(report_type, _OVERALL_PERIOD_LABELS_DEFAULT)

    def _header(start: datetime, end_exclusive: datetime, label: str) -> str:
        local_start = start.astimezone(zone) if start.tzinfo else start
        local_end = (
            end_exclusive.astimezone(zone)
            if end_exclusive.tzinfo
            else end_exclusive
        )
        last_day = (local_end - timedelta(seconds=1)).date()
        return f"（{local_start:%Y.%m.%d} ~ {last_day:%Y.%m.%d}）{label}"

    return {
        key: {
            "label": labels[key],
            "header": _header(start, end, labels[key]),
        }
        for key, (start, end) in (
            ("comparison", (snapshot.previous_start, snapshot.previous_end)),
            ("current", (snapshot.period_start, snapshot.period_end)),
        )
    }


def _overall_change(
    metric: dict[str, Any], current: Any, comparison: Any
) -> dict[str, Any]:
    """两期变化文案与方向：由指标单位与好坏方向决定，任一期缺值即不可比。

    - 比率与分值给「上升 / 下降 绝对值」（按该指标的展示精度）；
    - 名次位置类（名次越小越好）给「提升 / 下降 N 位」，数值变小是提升；
    - 两期相等（按展示精度量化后）为「持平」。
    """
    current_value = _parse_decimal(current)
    comparison_value = _parse_decimal(comparison)
    if current_value is None or comparison_value is None:
        return {"text": "—", "change_class": "", "comparable": False}
    unit = metric["unit"]
    delta = current_value - comparison_value
    quantum = Decimal("1") if unit == "rank_int" else Decimal("0.01")
    if delta.quantize(quantum) == 0:
        return {"text": "持平", "change_class": "v-flat", "comparable": True}
    improved = delta < 0 if metric["direction"] == "lower" else delta > 0
    magnitude = _trend_value_filter(abs(delta), unit)
    if unit in {"rank", "rank_int"}:
        text = f"{'提升' if improved else '下降'} {magnitude} 位"
    else:
        text = f"{'上升' if improved else '下降'} {magnitude}"
    return {
        "text": text,
        "change_class": "v-up" if improved else "v-down",
        "comparable": True,
    }


def _trend_overall_section(
    dataset: dict[str, Any],
    snapshot: CompetitiveScopeSnapshot,
    *,
    report_type: str,
    timezone: str,
) -> dict[str, Any]:
    """第 1.2 节总体对比：把数据集的两期周期聚合格式化为可直接渲染的文本行。

    行内容按筛选键与趋势图完全对齐（``metric|keyword|platform``），值由
    ``_trend_value_filter`` 统一格式化，因此服务端渲染的默认行、打印版与前端
    切换后的行三者口径一致。数据集没有周期切分（``overall_by_filter`` 为空）时
    整块不可用，模板不渲染该表。
    """
    raw = dataset.get("overall_by_filter") or {}
    if not raw:
        return {"available": False, "periods": {}, "rows_by_filter": {}}
    metrics = {str(item["code"]): item for item in dataset.get("metrics") or []}
    rows: dict[str, dict[str, Any]] = {}
    for key, entry in raw.items():
        metric = metrics.get(str(entry.get("metric_code")))
        if metric is None:
            continue
        change = _overall_change(
            metric,
            entry["current"].get("value"),
            entry["comparison"].get("value"),
        )
        rows[key] = {
            "metric_label": metric["label"],
            "current": _trend_value_filter(
                entry["current"].get("value"), metric["unit"]
            ),
            "comparison": _trend_value_filter(
                entry["comparison"].get("value"), metric["unit"]
            ),
            "change": change["text"],
            "change_class": change["change_class"],
            "comparable": change["comparable"],
        }
    return {
        "available": bool(rows),
        "periods": _overall_periods(snapshot, report_type, timezone),
        "rows_by_filter": rows,
    }


def _unclassified_prompt_ids(
    db: Session,
    *,
    candidates: tuple[int, ...],
) -> tuple[int, ...]:
    """候选中当前未关联核心词（``core_keyword_id IS NULL``）的 Prompt（去重升序）。

    只做「无核心词」判定，不把候选整体当成未归类：候选里因软删除等其它原因被排除
    的 Prompt 若被扫入，会让同一分组跨越多个 ``core_keyword_id``，触发数据集校验
    并把报告生成打成失败（显式失败优于静默少算，但仍不应人为制造）。
    ``candidates`` 为空时不查询。
    """
    if not candidates:
        return ()
    rows = db.execute(
        select(Prompt.id).where(
            Prompt.id.in_(candidates),
            Prompt.is_deleted.is_(False),
            Prompt.core_keyword_id.is_(None),
        )
    ).scalars().all()
    return tuple(sorted({int(pid) for pid in rows}))


def _unclassified_group(
    db: Session,
    *,
    observed: tuple[int, ...],
    covered: set[int],
) -> ReportTrendFilterGroup | None:
    """「未归类」分组（冻结路径与实时路径共用同一策略，避免两条路径漂移）。

    value / label / 单元格（声明为 NULL）与筛选策略只有这一处定义；候选 = 本次观测
    Prompt 集 − 已归类集，再按「当前无核心词」收窄（见 ``_unclassified_prompt_ids``）。
    """
    unclassified = _unclassified_prompt_ids(
        db, candidates=tuple(pid for pid in observed if pid not in covered)
    )
    if not unclassified:
        return None
    return ReportTrendFilterGroup(
        value=_UNCLASSIFIED_KEYWORD_VALUE,
        label=_UNCLASSIFIED_KEYWORD_LABEL,
        prompt_ids=unclassified,
        core_keyword_id=None,
        cell_declared=True,
    )


def _frozen_trend_dimension(
    frozen_scope_snapshot: dict[str, Any] | None,
) -> tuple[tuple[dict[str, Any], ...], tuple[int, ...], tuple[int, ...] | None] | None:
    """本行冻结的趋势筛选维度（schema v4 快照）。

    返回 ``(核心词条目, 本期冻结 Run 集, 冻结的请求 Prompt 范围)``；快照缺失或没有
    ``trend_filter_scope``（schema v2 / v3 历史快照）时返回 None，由调用方按当前
    归类重建。三个来源字段（均来自本行 ``data_scope_snapshot``）：

    - ``trend_filter_scope.core_keywords``：核心词维度条目 ``{id, label, prompt_ids}``；
    - ``current.run_ids``：本期冻结 Run 集 —— 冻结时 ``_fresh_scope_core_keywords``
      的输入「有观测 Prompt 集」由这些 Run 的有效观测决定，快照未单独保存该 Prompt 集，
      因此按同一 Run 集重放同一查询；
    - ``prompt_ids``：请求受理时冻结的 Prompt 范围（None = 全量）。
    """
    if not isinstance(frozen_scope_snapshot, dict):
        return None
    trend_filter_scope = frozen_scope_snapshot.get("trend_filter_scope")
    if not isinstance(trend_filter_scope, dict):
        return None
    entries = tuple(
        entry
        for entry in (trend_filter_scope.get("core_keywords") or [])
        if isinstance(entry, dict) and "id" in entry and "label" in entry
    )
    current = frozen_scope_snapshot.get("current")
    run_ids: tuple[int, ...] = ()
    if isinstance(current, dict) and isinstance(current.get("run_ids"), list):
        run_ids = tuple(int(run_id) for run_id in current["run_ids"])
    requested = frozen_scope_snapshot.get("prompt_ids")
    requested_prompt_ids = (
        tuple(int(pid) for pid in requested) if isinstance(requested, list) else None
    )
    return entries, run_ids, requested_prompt_ids


def _frozen_trend_filter_groups(
    db: Session,
    *,
    project_id: int,
    fallback_run_ids: tuple[int, ...],
    dimension: tuple[tuple[dict[str, Any], ...], tuple[int, ...], tuple[int, ...] | None],
) -> tuple[ReportTrendFilterGroup, ...]:
    """冻结路径：分组完全由本行冻结筛选维度决定，不按当前归类重建。

    ``value`` / ``label`` / ``prompt_ids`` 逐字取自 ``trend_filter_scope.core_keywords``，
    并把条目 ``id`` 作为**已声明单元格**（``cell_declared=True``）交给数据集：冻结之后
    重新归类核心词、软删除核心词或删除 Prompt 都不会改动本行分组，也不会触发数据集的
    「同组跨越多个 core_keyword_id」校验，排队、失败重试与强制再生都从同一份冻结维度
    重建（设计 §4 scope_materialized）。

    「全部核心词」序列由分组并集定义，因此并集必须覆盖冻结时实际有观测的 Prompt：
    未归类候选 = 冻结观测 Prompt 集 − 冻结核心词维度并集（观测集来源见
    ``_frozen_trend_dimension``），再用「当前无核心词」判定收窄一次 —— 只做排除、
    不新增成员，避免把因软删除等其它原因被排除的 Prompt 扫进来（那会让同一分组跨越
    多个 ``core_keyword_id``，触发数据集校验）。

    已知代价（保持冻结口径的取舍）：若某 Prompt 在冻结时为「无核心词」、冻结后被挂上
    核心词，它会被这次收窄排除 —— 于是第 1.2 节「全部核心词」序列会**静默变小**，
    并可能与第 1 章「样本规模」的样本数不一致（同一份报告出现两个「全部」口径），
    该 Prompt 所属的「未归类」选项也可能消失。这是冻结维度优先于当前分类的直接结果；
    若产品要求两处口径始终一致，需要在冻结时把未归类 Prompt 集一并写入快照。
    """
    entries, frozen_run_ids, frozen_prompt_ids = dimension
    groups = tuple(
        ReportTrendFilterGroup(
            value=str(entry["id"]),
            label=str(entry["label"]),
            prompt_ids=tuple(int(pid) for pid in entry.get("prompt_ids") or ()),
            core_keyword_id=int(entry["id"]),
            cell_declared=True,
        )
        for entry in entries
        if entry.get("prompt_ids")
    )
    observed = _fresh_scope_observation_prompt_ids(
        db, project_id=project_id, run_ids=frozen_run_ids or fallback_run_ids
    )
    if frozen_prompt_ids:
        requested = set(frozen_prompt_ids)
        observed = tuple(pid for pid in observed if pid in requested)
    covered = {pid for group in groups for pid in group.prompt_ids}
    unclassified = _unclassified_group(db, observed=observed, covered=covered)
    if unclassified is not None:
        return (*groups, unclassified)
    return groups


def _live_trend_filter_groups(
    db: Session,
    *,
    project_id: int,
    run_ids: tuple[int, ...],
    prompt_ids: tuple[int, ...] | None,
) -> tuple[ReportTrendFilterGroup, ...]:
    """未冻结路径（实时预览 / schema v2·v3 历史快照）：按当前归类重建分组。

    分组并集即数据集内部的「全部核心词」序列口径，必须精确覆盖本期有观测的
    Prompt：缺一个分组不会有任何报错，只会静默少算。归类规则复用冻结范围使用的
    ``_fresh_scope_core_keywords``（同源、同排序）；「未归类」只收当前
    ``core_keyword_id IS NULL`` 的 Prompt，不用补集。
    """
    observed = _fresh_scope_observation_prompt_ids(
        db, project_id=project_id, run_ids=run_ids
    )
    if prompt_ids:
        requested = {int(pid) for pid in prompt_ids}
        observed = tuple(pid for pid in observed if pid in requested)
    if not observed:
        return ()
    groups = [
        ReportTrendFilterGroup(
            value=str(entry["id"]),
            label=str(entry["label"]),
            prompt_ids=tuple(int(pid) for pid in entry["prompt_ids"]),
            core_keyword_id=int(entry["id"]),
            cell_declared=True,
        )
        for entry in _fresh_scope_core_keywords(db, prompt_ids=observed)
    ]
    covered = {pid for group in groups for pid in group.prompt_ids}
    unclassified = _unclassified_group(db, observed=observed, covered=covered)
    if unclassified is not None:
        groups.append(unclassified)
    return tuple(groups)


def _trend_filter_groups(
    db: Session,
    *,
    project_id: int,
    run_ids: tuple[int, ...],
    prompt_ids: tuple[int, ...] | None,
    frozen_scope_snapshot: dict[str, Any] | None,
) -> tuple[ReportTrendFilterGroup, ...]:
    """核心词筛选组：冻结维度优先（``scope_materialized``），否则按当前归类重建。"""
    dimension = _frozen_trend_dimension(frozen_scope_snapshot)
    if dimension is not None:
        return _frozen_trend_filter_groups(
            db,
            project_id=project_id,
            fallback_run_ids=run_ids,
            dimension=dimension,
        )
    return _live_trend_filter_groups(
        db, project_id=project_id, run_ids=run_ids, prompt_ids=prompt_ids
    )


def _trend_interactive_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    *,
    project_id: int,
    timezone: str,
    prompt_ids: tuple[int, ...] | None,
    frozen_scope_snapshot: dict[str, Any] | None,
    combined_scope=None,
) -> dict[str, Any]:
    """第 1.2 节交互趋势数据集：直通 ``build_report_trend_dataset`` 的输出。

    合并两期 scope 保证同一张图里有本期与对比期两类点；``current_period_start``
    为本期首个自然日（项目时区），缺失时全部点会被标记为本期 —— 对比期序列消失
    且不会有任何报错，因此必须显式传入。
    """
    if combined_scope is None:
        combined_scope = _resolve_combined_scope(db, snapshot, project_id, prompt_ids)
    if combined_scope is None or not combined_scope.eligible.run_ids:
        return _empty_trend_interactive()
    if combined_scope.brand_comparison_scope is None:
        # 实时路径：附加建档时冻结的品牌比较范围，保证样本池与第 1 章一致
        combined_scope = attach_brand_comparison_scope(
            db, combined_scope, frozen_scope=snapshot.brand_comparison_scope
        )
    groups = _trend_filter_groups(
        db,
        project_id=project_id,
        run_ids=tuple(snapshot.current.run_ids) if snapshot.current else (),
        prompt_ids=prompt_ids,
        frozen_scope_snapshot=frozen_scope_snapshot,
    )
    period_start = snapshot.period_start
    current_period_start = (
        period_start.astimezone(ZoneInfo(timezone))
        if period_start.tzinfo
        else period_start
    ).date()
    return build_report_trend_dataset(
        db,
        combined_scope,
        metric_codes=REPORT_TREND_METRIC_CODES,
        core_keyword_groups=groups,
        platform_codes=(
            tuple(sorted(snapshot.current.platform_codes)) if snapshot.current else ()
        ),
        timezone=timezone,
        current_period_start=current_period_start,
    )


def _platform_rank_extremes(
    platforms: list[dict[str, Any]],
) -> tuple[
    dict[str, Any] | None, Decimal | None, dict[str, Any] | None, Decimal | None
]:
    """单处计算最强/最弱平台（含值）：仅使用非空提及率平台（无分母不补零）。

    并列时按平台顺序确定性取位：最强取并列首位、最弱取并列末位，保证
    多平台并列时两个极端仍可同时给出；仅一个有效平台时最弱为 None
    （best 标记、weak 不标记）。
    """
    rates = [
        (p, _parse_decimal((p.get("analysis") or {}).get("brand_mention_rate")))
        for p in platforms
    ]
    rates = [(p, r) for p, r in rates if r is not None]
    if not rates:
        return None, None, None, None
    best_platform, best_rate = max(rates, key=lambda item: item[1])
    if len(rates) > 1:
        worst_platform, worst_rate = min(rates[::-1], key=lambda item: item[1])
    else:
        worst_platform, worst_rate = None, None
    return best_platform, best_rate, worst_platform, worst_rate


def _platform_summary(
    best_platform: dict[str, Any] | None,
    best_rate: Decimal | None,
    worst_platform: dict[str, Any] | None,
    worst_rate: Decimal | None,
) -> str | None:
    """规则化最强/最弱句：由 ``_platform_section`` 单次计算结果组句（不再重算）。

    仅一个有效平台时输出“各平台表现相近”；并列最优时最弱句附加
    「与最强并列」限定，避免误导。
    """
    if best_platform is None:
        return None
    text = f"最强：{best_platform['platform_name']}（提及率 {_fmt_percent(best_rate)}）；"
    if (
        worst_platform is not None
        and worst_platform["platform_name"] != best_platform["platform_name"]
    ):
        if worst_rate == best_rate:
            # 并列最优的平台不应被误导性标为「最弱」：附加并列限定
            text += (
                f"最弱：{worst_platform['platform_name']}（提及率 "
                f"{_fmt_percent(worst_rate)}，与最强并列）。"
            )
        else:
            text += (
                f"最弱：{worst_platform['platform_name']}（提及率 "
                f"{_fmt_percent(worst_rate)}）。"
            )
    else:
        text += "各平台表现相近。"
    return text


def _platform_section(
    current_platforms: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    platforms = current_platforms or []
    if not platforms:
        return {
            "status": NO_DATA_STATUS.to_dict(),
            "platforms": [],
            "summary": None,
        }
    best_platform, best_rate, worst_platform, worst_rate = _platform_rank_extremes(
        platforms
    )
    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "平台快照数据完整"
        ).to_dict(),
        "platforms": [
            {
                "platform_code": item["platform_code"],
                "platform_name": item["platform_name"],
                "analysis": item.get("analysis") or {},
                "best": best_platform is not None and item is best_platform,
                "weak": worst_platform is not None and item is worst_platform,
            }
            for item in platforms
        ],
        "summary": _platform_summary(
            best_platform, best_rate, worst_platform, worst_rate
        ),
    }


def _competitor_summary(target: dict, competitors: list[dict]) -> str | None:
    """领先/落后差距句：仅使用提及率（确定性，任一缺失返回 None）。

    delta == 0（本品牌与最强竞品持平）输出持平句；delta > 0（落后）与
    delta < 0（领先）维持既有差距措辞。
    """
    target_rate = _parse_decimal(target.get("mention_rate"))
    if target_rate is None:
        return None
    peers = [(c, _parse_decimal(c.get("mention_rate"))) for c in competitors]
    peers = [(c, r) for c, r in peers if r is not None]
    if not peers:
        return None
    leader = max(peers, key=lambda item: item[1])
    leader_rate = leader[1]
    delta = leader_rate - target_rate
    if delta == 0:
        text = f"本品牌与竞品「{leader[0]['brand_name']}」提及率持平（{_fmt_percent(leader_rate)}）。"
    elif delta > 0:
        text = f"领先竞品「{leader[0]['brand_name']}」提及率 {_fmt_percent(leader_rate)}，本品牌 {_fmt_percent(target_rate)}，落后 {abs(delta) * 100:.1f}%。"
    else:
        text = f"本品牌提及率 {_fmt_percent(target_rate)}，领先竞品「{leader[0]['brand_name']}」{abs(delta) * 100:.1f}%。"
    return text


def _competitor_board_rows(
    target: dict[str, Any] | None,
    competitors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """target + 竞品按提及率降序全局排序（并列按提及数降序、brand_id 升序）。"""
    if target is None:
        return []
    rows = [target, *competitors]
    return sorted(
        rows,
        key=lambda r: (
            -(_parse_decimal(r.get("mention_rate")) or Decimal("0")),
            -(r.get("mention_count") or 0),
            r.get("brand_id") or 0,
        ),
    )


def _competitor_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    project_id: int,
) -> dict[str, Any]:
    if snapshot.current_scope is None:
        return {
            "status": NO_DATA_STATUS.to_dict(),
            "target": None,
            "competitors": [],
            "note": None,
            "summary": None,
        }
    run_ids = tuple(snapshot.current.run_ids) if snapshot.current else ()
    payload = get_competitor_analysis(
        db,
        project_id,
        run_id=snapshot.current_scope.eligible.anchor_run_id,
        run_ids=run_ids if len(run_ids) > 1 else None,
        brand_scope="top5",
        # 同一报告记录重试严格复用建档时冻结的品牌比较范围
        frozen_brand_scope=snapshot.brand_comparison_scope,
    )
    boards = payload.get("boards") or {}
    mention_board = boards.get("mention_rate") or []
    competitors = [row for row in mention_board if not row.get("is_target")]
    target_row = next((row for row in mention_board if row.get("is_target")), None)
    if target_row is None:
        return {
            "status": NO_DATA_STATUS.to_dict(),
            "target": None,
            "competitors": [],
            "note": None,
            "summary": None,
        }
    if not competitors:
        status = section_status(
            SECTION_STATUS_PARTIAL,
            "no_competitors",
            "未配置关注竞品，仅展示目标品牌",
        )
    else:
        status = section_status(
            SECTION_STATUS_COMPLETE, "complete", "竞品榜单数据完整"
        )
    return {
        "status": status.to_dict(),
        "target": target_row,
        "competitors": competitors,
        "rows": _competitor_board_rows(target_row, competitors),
        "note": None if competitors else "未配置关注竞品",
        # 无竞品时 summary 显式为 None（与早退分支一致）
        "summary": (
            _competitor_summary(target_row, competitors) if competitors else None
        ),
        "rank_source": payload.get("rank_source"),
        "comprehensive_rank_scope": payload.get("comprehensive_rank_scope"),
        "brand_comparison_fingerprint": payload.get("brand_comparison_fingerprint"),
        "metric_definition_fingerprint": payload.get("metric_definition_fingerprint"),
    }


def _sample_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    current_payload: dict[str, Any] | None,
    current_scope,
) -> dict[str, Any]:
    current = snapshot.current
    if current is None or current_scope is None:
        return {"status": NO_DATA_STATUS.to_dict()}
    kpis = current_payload or {}
    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "样本口径与监测窗口一致"
        ).to_dict(),
        "run_count": len(current.run_ids),
        "anchor_run_id": current_scope.eligible.anchor_run_id,
        "platform_count": len(current.platform_codes),
        "prompt_set_count": len(current.prompt_set_ids),
        "valid_answer_count": kpis.get("valid_answer_count"),
        "brand_metric_answer_count": kpis.get("brand_metric_answer_count"),
        "excluded_brand_answer_count": kpis.get("excluded_brand_answer_count"),
        "core_keyword_dialogs": _core_keyword_dialogs(db, current_scope),
    }


def _core_keyword_dialogs(db: Session, scope) -> list[dict[str, Any]]:
    """每核心词有效对话数（口径 = 有效回答）；未关联核心词的 prompt 归「未分组」。"""
    from app.geo_monitoring.models import CoreKeyword, Prompt
    from app.geo_monitoring.services.metric_engine import count_valid_answers_by_prompt

    counts = count_valid_answers_by_prompt(db, scope)
    if not counts:
        return []
    prompt_rows = db.execute(
        select(
            Prompt.id.label("prompt_id"),
            Prompt.core_keyword_id.label("core_keyword_id"),
        ).where(Prompt.id.in_(tuple(counts) or (-1,)))
    ).all()
    kw_ids = {
        row.core_keyword_id for row in prompt_rows if row.core_keyword_id is not None
    }
    keywords = (
        db.execute(
            select(CoreKeyword).where(CoreKeyword.id.in_(tuple(kw_ids) or (-1,)))
        )
        .scalars()
        .all()
    )
    kw_map = {kw.id: kw for kw in keywords}
    items: list[dict[str, Any]] = []
    for kw_id in sorted(kw_map, key=lambda i: (kw_map[i].sort_order, i)):
        total = sum(
            counts[row.prompt_id] for row in prompt_rows if row.core_keyword_id == kw_id
        )
        if total > 0:
            items.append({"label": f"{kw_map[kw_id].keyword}总对话数", "count": total})
    ungrouped = sum(
        counts[row.prompt_id] for row in prompt_rows if row.core_keyword_id is None
    )
    if ungrouped > 0:
        items.append({"label": "未分组总对话数", "count": ungrouped})
    return items


def _assemble_narration(
    kpis: list[dict[str, Any]],
    snapshot: CompetitiveScopeSnapshot,
    completeness: str,
) -> list[str]:
    """确定性叙述组装：固定可审计句式，不调用 LLM。"""
    sentences: list[str] = []
    mention = next((k for k in kpis if k["key"] == "brand_mention_rate"), None)
    if mention is not None:
        if mention["comparable"]:
            change = mention["change"] or ""
            if change.startswith("-"):
                change_text = f"下降 {change[1:]}"
            elif change.startswith("+"):
                change_text = f"上升 {change[1:]}"
            else:
                change_text = change  # 持平 / 排名提升 / 排名下降等既有句式
            sentences.append(
                f"本期目标品牌提及率为 {mention['current']}，上期为 "
                f"{mention['previous']}，环比{change_text}。"
            )
        else:
            sentences.append(
                f"本期目标品牌提及率为 {mention['current']}；"
                f"与上期环比：{mention['reason']}。"
            )
    if completeness == SECTION_STATUS_PARTIAL:
        sentences.append("本期监测数据部分可用，报告标记为部分完整。")
    return sentences


def build_data_scope_snapshot(
    db: Session,
    project_id: int,
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    snapshot: CompetitiveScopeSnapshot,
    *,
    completeness: str,
    prompt_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """二期 data_scope_snapshot：仅保存 ID、时间边界、完整度与选择规则。

    不得写入完整回答、URL 查询参数、token 或密钥。
    """
    timezone = _project_timezone(db, project_id)
    current = snapshot.current
    previous = snapshot.previous
    payload: dict[str, Any] = {
        "template_code": "competitive_periodic_v2",
        "report_type": report_type,
        "timezone": timezone,
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "previous_period_start": snapshot.previous_start.isoformat(),
        "previous_period_end": snapshot.previous_end.isoformat(),
        # 冻结范围 schema v3：双周期 Run 集合 + 指标定义指纹 + 冻结品牌比较范围
        "scope_schema_version": SCOPE_SCHEMA_VERSION,
        "current": {
            "run_ids": list(current.run_ids) if current else [],
            "data_completeness": completeness,
        },
        "previous": {
            "run_ids": list(previous.run_ids) if previous else [],
            "data_completeness": (
                "complete"
                if previous is not None and previous.analysis_complete
                else ("partial" if previous is not None else "unavailable")
            ),
        },
        "run_ids": list(current.run_ids) if current else [],
        "prompt_set_ids": sorted(current.prompt_set_ids) if current else [],
        "platform_codes": sorted(current.platform_codes) if current else [],
        "prompt_ids": sorted(prompt_ids) if prompt_ids else None,
        "comparison": {
            "comparable": snapshot.comparison.comparable,
            "reason_code": snapshot.comparison.reason_code,
            "reason_text": snapshot.comparison.reason_text,
        },
        "data_completeness": completeness,
        "selection_rule": "time-window compatible cohort via resolve_observation_scope(end_exclusive=True)",
    }
    # schema v3：建档时刻冻结的品牌比较范围与指标定义指纹（同记录重试复用）
    if snapshot.brand_comparison_scope is not None:
        from app.geo_monitoring.services.brand_scope import (
            serialize_brand_comparison_scope,
        )

        payload["brand_comparison_scope"] = serialize_brand_comparison_scope(
            snapshot.brand_comparison_scope
        )
        payload["metric_definition_fingerprint"] = (
            snapshot.metric_definition_fingerprint
        )
    return payload


def build_competitive_periodic_context(
    db: Session,
    project_id: int,
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    *,
    options: dict[str, Any] | None = None,
    frozen_scope_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建二期竞争周期报告 context（第 1 章 + 章节占位）。

    当前周期无有效观测数据时抛出 PeriodicReportNoData（维持一期
    “无周期数据不创建空 PDF”规则）；上期无数据时生成 partial 报告并说明缺口。

    ``frozen_scope_snapshot`` 非空（强制再生）时只使用冻结快照重建双周期范围，
    快照元数据与传入报告身份不一致或结构不合格时抛出 40923；
    未传入时沿用实时 ``build_competitive_scope_snapshot`` 路径。
    """
    from app.geo_monitoring.reports.renderer import PeriodicReportNoData

    prompt_ids = None
    if options and options.get("prompt_ids"):
        prompt_ids = tuple(int(pid) for pid in options["prompt_ids"])
    if frozen_scope_snapshot is not None:
        validate_frozen_scope_snapshot(
            frozen_scope_snapshot,
            report_type=report_type,
            period_start=period_start,
            period_end=period_end,
        )
        snapshot = build_competitive_scope_snapshot_from_frozen(
            db,
            project_id=project_id,
            data_scope_snapshot=frozen_scope_snapshot,
        )
    else:
        snapshot = build_competitive_scope_snapshot(
            db,
            project_id,
            report_type,
            period_start,
            period_end,
            prompt_ids=prompt_ids,
        )
    if snapshot.current is None:
        raise PeriodicReportNoData(
            f"project_id={project_id} no eligible runs in current period"
        )
    current_scope = snapshot.current_scope

    current_payload = None
    current_platforms: list[dict[str, Any]] | None = None
    if current_scope is not None:
        current_payload, current_platforms = build_overview_metrics_payload(
            db, current_scope
        )
    previous_payload = None
    if snapshot.previous_scope is not None:
        previous_payload = build_overview_metrics_payload(db, snapshot.previous_scope)[0]

    analysis_complete = (
        snapshot.current.analysis_complete if snapshot.current is not None else False
    )
    completeness = "complete" if analysis_complete else "partial"

    if frozen_scope_snapshot is None:
        # 完整度纳入可比性判定（设计 §5.2 条件 4）；冻结路径直接复用快照
        # 中持久化的 comparison 结论，不按运行时 Run 元数据重算
        from app.geo_monitoring.reports.competitive_periodic_scope import (
            evaluate_scope_comparability,
        )

        refined = evaluate_scope_comparability(
            snapshot.current,
            snapshot.previous,
            current_data_status=completeness,
            previous_data_status=(
                "complete"
                if snapshot.previous and snapshot.previous.analysis_complete
                else (
                    "partial"
                    if snapshot.previous
                    else None
                )
            ),
        )
        snapshot = CompetitiveScopeSnapshot(
            report_type=snapshot.report_type,
            period_start=snapshot.period_start,
            period_end=snapshot.period_end,
            previous_start=snapshot.previous_start,
            previous_end=snapshot.previous_end,
            current=snapshot.current,
            previous=snapshot.previous,
            current_scope=snapshot.current_scope,
            previous_scope=snapshot.previous_scope,
            comparison=refined,
            combined_scope=snapshot.combined_scope,
            brand_comparison_scope=snapshot.brand_comparison_scope,
            metric_definition_fingerprint=snapshot.metric_definition_fingerprint,
        )

    timezone = _project_timezone(db, project_id)
    report_meta = _build_report_meta(report_type, period_start, period_end, timezone)
    subscription = (options or {}).get("subscription") or {}
    if subscription.get("display_title"):
        report_meta["title"] = subscription["display_title"]
    report_meta["location_label"] = subscription.get("location_label")
    if subscription.get("display_subtitle"):
        report_meta["subtitle"] = subscription["display_subtitle"]
    section_statuses = _build_section_statuses()
    # 合并两期窗口 scope 每份报告只解析一次：章节状态/缺口计数与交互数据集共用同一
    # cohort（实时路径各自解析会多一次 cohort 查询，也让两条趋势口径可能漂移）
    combined_scope = _resolve_combined_scope(db, snapshot, project_id, prompt_ids)
    # 2.6 全部追踪文章历史引用数据：预览实时构建；正式生成由 Worker 注入已冻结
    # 并校验的快照（只读快照，不再查询实时历史事实）。
    work_citation_history = _work_citation_history_section(
        db,
        project_id,
        report_type,
        period_end,
        timezone,
        options=options,
    )
    trend_interactive = _trend_interactive_section(
        db,
        snapshot,
        project_id=project_id,
        timezone=timezone,
        prompt_ids=prompt_ids,
        frozen_scope_snapshot=frozen_scope_snapshot,
        combined_scope=combined_scope,
    )

    context: dict[str, Any] = {
        "report_meta": report_meta,
        "data_scope": build_data_scope_snapshot(
            db,
            project_id,
            report_type,
            period_start,
            period_end,
            snapshot,
            completeness=completeness,
            prompt_ids=prompt_ids,
        ),
        "overview": _overview_section(
            current_payload, previous_payload, snapshot, completeness=completeness
        ),
        "periodic_comparison": _comparison_section(
            current_payload, previous_payload, snapshot
        ),
        "trend_series": _trend_section(
            db,
            snapshot,
            report_type,
            project_id,
            prompt_ids,
            combined_scope=combined_scope,
        ),
        # 1.2：交互式趋势图数据集（八指标 × 核心词 × 平台，全部后端预计算）
        "trend_interactive": trend_interactive,
        # 1.2：总体对比展示行（两期周期聚合的格式化文本，与筛选键一一对应）
        "trend_overall": _trend_overall_section(
            trend_interactive,
            snapshot,
            report_type=report_type,
            timezone=timezone,
        ),
        "platform_snapshots": _platform_section(current_platforms),
        "competitor_board": _competitor_section(db, snapshot, project_id),
        "sample_coverage": _sample_section(
            db,
            snapshot,
            current_payload,
            current_scope,
        ),
        # 阶段 B/C：信源优化、作品引用追踪与 3.4 自动总结（只读监测域事实）。
        # 第 3 章（指标分析·优化哪个信源）由报告 Worker 在生成阶段注入已校验的
        # section；预览/占位路径只生成无副作用提示，绝不读取生成域投影或调用 LLM。
        "source_optimization": (
            options["source_optimization_section"]
            if options and options.get("source_optimization_section") is not None
            else _source_optimization_placeholder()
        ),
        "work_citation_tracking": _work_citation_section(
            db,
            project_id,
            period_start,
            period_end,
            timezone,
            run_ids=_report_citation_run_ids(snapshot),
        ),
        "work_citation_summary": _work_citation_summary_section(
            db,
            project_id,
            period_start,
            period_end,
            timezone,
            run_ids=_report_citation_run_ids(snapshot),
        ),
        # 2.6：跨周历史引用事实（逐作品 [created_at, period_end)），与 2.1～2.5
        # 的发布窗口 / 本周引用窗口口径互相独立；不并入 data_scope。
        "work_citation_history": work_citation_history,
        "section_statuses": section_statuses,
    }
    context["section_statuses"] = {
        "overview": context["overview"]["status"],
        "periodic_comparison": context["periodic_comparison"]["status"],
        "trend_series": context["trend_series"]["status"],
        "platform_snapshots": context["platform_snapshots"]["status"],
        "competitor_board": context["competitor_board"]["status"],
        "sample_coverage": context["sample_coverage"]["status"],
        "source_optimization": context["source_optimization"]["status"],
        "work_citation_tracking": context["work_citation_tracking"]["status"],
        "work_citation_summary": context["work_citation_summary"]["status"],
        "work_citation_history": context["work_citation_history"]["status"],
    }
    return context



def _report_citation_run_ids(snapshot: CompetitiveScopeSnapshot) -> tuple[int, ...]:
    """报告作品引用 Run 范围：当前 + 上一周期已选 Run 的稳定去重并集。

    实时与冻结路径统一使用该并集（引用事件同时按报告时间窗过滤），保证同一
    报告预览、重试与正式 PDF 的作品引用口径一致；业务报告不暴露 query_scope
    等投影技术状态，底层通用作品引用服务与审计字段保持不变。
    """
    run_ids: list[int] = []
    for scope in (snapshot.current_scope, snapshot.previous_scope):
        if scope is None:
            continue
        for run_id in scope.eligible.run_ids:
            if run_id not in run_ids:
                run_ids.append(run_id)
    return tuple(run_ids)


def _work_citation_summary_section(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
    timezone: str = "Asia/Shanghai",
    *,
    run_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """3.4 作品引用总结与行动建议：全部来自作品引用追踪计算数据（非人工录入）。"""
    from app.geo_monitoring.reports.competitive_periodic_work_citations import (
        build_work_citation_summary_section,
    )

    return build_work_citation_summary_section(
        db, project_id, period_start, period_end, timezone, run_ids=run_ids
    )



def _source_optimization_placeholder() -> dict[str, Any]:
    """第 3 章占位：预览 / 未生成时的无副作用提示（不读取生成域投影、不调用 LLM）。

    正式报告生成时由 report-worker 在生成阶段以已校验的 section 覆盖此占位。
    """
    return {
        "status": section_status(
            SECTION_STATUS_NOT_CONFIGURED,
            "report_llm_not_run",
            "正式报告生成时形成信源优化分析",
        ).to_dict(),
        "overall_analysis": None,
        "issues": [],
        "note": "正式报告生成时形成信源优化分析",
    }


def _work_citation_history_section(
    db: Session,
    project_id: int,
    report_type: str,
    period_end: datetime,
    timezone: str,
    *,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """2.6 章节：仅周报构建；收到冻结快照时先校验再取展示数据，不查实时历史。

    设计范围仅 ``competitive_periodic_v2`` 的 ``weekly`` 报告；月报/季报保持
    not_applicable，既不查询历史事实也不改变既有章节。
    """
    if report_type != "weekly":
        return {
            "status": section_status(
                SECTION_STATUS_NOT_APPLICABLE,
                "not_weekly_report",
                "该章节仅适用于周报",
            ).to_dict(),
            "as_of": None,
            "active_tracked_work_count": 0,
            "historically_cited_work_count": 0,
            "works": [],
        }
    snapshot = (options or {}).get("work_citation_history_snapshot")
    if snapshot is None:
        snapshot = build_work_citation_history_snapshot(
            db, project_id, period_end, timezone
        )
    else:
        # 冻结路径：身份 / Schema 不合格统一 40923，绝不回退实时历史事实
        snapshot = validate_work_citation_history_snapshot(
            snapshot, project_id=project_id, period_end=period_end
        )
    return work_citation_history_section(snapshot)


def _work_citation_section(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
    timezone: str = "Asia/Shanghai",
    *,
    run_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    from app.geo_monitoring.reports.competitive_periodic_work_citations import (
        build_work_citation_section,
    )

    return build_work_citation_section(
        db, project_id, period_start, period_end, timezone, run_ids=run_ids
    )


def _build_report_meta(
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    timezone: str,
) -> dict[str, Any]:
    zone = ZoneInfo(timezone)
    local_start = (
        period_start.astimezone(zone) if period_start.tzinfo else period_start
    )
    local_end = period_end.astimezone(zone) if period_end.tzinfo else period_end
    if report_type == "weekly":
        iso_year, iso_week, _ = local_start.isocalendar()
        period_label = f"{iso_year} 年第 {iso_week} 周"
        title = "GEO 品牌竞争分析周报"
        type_label = "周报"
    elif report_type == "monthly":
        period_label = f"{local_start.year} 年 {local_start.month} 月"
        title = "GEO 品牌竞争分析月报"
        type_label = "月报"
    elif report_type == "quarterly":
        quarter = (local_start.month - 1) // 3 + 1
        period_label = f"{local_start.year} 年 第 {quarter} 季度"
        title = "GEO 品牌竞争分析季报"
        type_label = "季报"
    else:
        period_label = ""
        title = "GEO 品牌竞争分析报告"
        type_label = report_type
    # 左闭右开周期展示：结束日显示为 (end - 1 秒) 所在日期
    end_display = local_end - timedelta(seconds=1)
    previous_start = (
        period_start - timedelta(weeks=1)
        if report_type == "weekly"
        else (
            period_start - timedelta(days=1)
        )
    )
    # 显示标签必须按项目时区计算（UTC 墙钟可能在周一/月初边界跨期）
    previous_local = (
        previous_start.astimezone(zone) if previous_start.tzinfo else previous_start
    )
    previous_display = f"上一{type_label}"
    if report_type == "weekly":
        prev_iso = previous_local.isocalendar()
        previous_display = f"{prev_iso[0]} 年第 {prev_iso[1]} 周"
    elif report_type == "monthly":
        previous_display = f"{previous_local.year} 年 {previous_local.month} 月"
    elif report_type == "quarterly":
        prev_quarter = (previous_local.month - 1) // 3 + 1
        previous_display = f"{previous_local.year} 年 第 {prev_quarter} 季度"
    return {
        "template_code": "competitive_periodic_v2",
        "report_type": report_type,
        "report_type_label": type_label,
        "title": title,
        "period_label": period_label,
        "previous_period_label": previous_display,
        "current_period_label": (
            f"本期 {local_start.strftime('%Y.%m.%d')} 至 {end_display.strftime('%Y.%m.%d')}"
        ),
        # 时间显示：上海/项目时区 'YYYY-MM-DD HH:MM:SS'（快照仍持久化 ISO 边界）
        "period_start": local_start.strftime("%Y-%m-%d %H:%M:%S"),
        "period_end": end_display.strftime("%Y-%m-%d %H:%M:%S"),
        "previous_period_start": (
            previous_start.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")
            if previous_start.tzinfo
            else previous_start.strftime("%Y-%m-%d %H:%M:%S")
        ),
        "previous_period_end": (
            (period_start - timedelta(seconds=1)).astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")
            if period_start.tzinfo
            else (period_start - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        ),
        "timezone": timezone,
        "generated_at": datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M:%S"),
    }


def _build_section_statuses() -> dict[str, dict[str, str]]:
    return {
        code: NOT_CONFIGURED_STATUS.to_dict()
        for code in (
            "overview",
            "periodic_comparison",
            "trend_series",
            "platform_snapshots",
            "competitor_board",
            "sample_coverage",
            "source_optimization",
            "work_citation_tracking",
            "work_citation_summary",
            "work_citation_history",
        )
    }
