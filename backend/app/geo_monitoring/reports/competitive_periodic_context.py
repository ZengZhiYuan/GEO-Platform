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
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorProject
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
    build_competitive_scope_snapshot,
    build_competitive_scope_snapshot_from_frozen,
    validate_frozen_scope_snapshot,
)
from app.geo_monitoring.reports.period import PERIODIC_REPORT_TIMEZONE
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
    resolve_observation_scope,
)

_RATE_QUANT = Decimal("0.0001")
_PERCENT_QUANT = Decimal("0.01")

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


_TREND_METRIC_CODES = ("mention_rate", "top1_rate", "share_of_voice")


def _trend_points(
    by_day: dict[date, dict[str, MetricAggregate]],
    snapshot: CompetitiveScopeSnapshot,
    report_type: str,
    timezone: str,
) -> dict[str, list[dict[str, Any]]]:
    """生成三序列趋势点：覆盖完整窗口（周=14 日、月=两月周粒度、季=两季月粒度）。

    缺失时点保留为空点（gap），不补零；``by_day`` 的 key 为项目本地日期。
    多指标调用下内层 key 为 ``{metric_code}:target``（目标品牌 cohort 固定
    key "target"），各序列独立归并聚合。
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

    series: dict[str, list[dict[str, Any]]] = {}
    for code in _TREND_METRIC_CODES:
        points: list[dict[str, Any]] = []
        for key in buckets:
            aggs = [by_day.get(d, {}).get(f"{code}:target") for d in buckets[key]]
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
        series[code] = points
    return series


_SERIES_SPECS = [
    ("mention_rate", "提及率", "#14508C", 3.0),
    ("top1_rate", "首位提及率", "#4777E6", 2.0),
    ("share_of_voice", "SOV", "#B7791F", 2.0),
]


def _axis_label(label: str, report_type: str) -> str:
    """x 轴日期标签：周报 MM-DD、月报 Wnn、季报 YYYY-MM。"""
    if report_type == "weekly":
        return label[5:] if len(label) > 5 else label
    if report_type == "monthly":
        return f"W{label.rsplit('W', 1)[-1]}"
    return label


def _smooth_path(coords: list[tuple[float, float]]) -> str:
    """Catmull-Rom 采样点 -> 三次贝塞尔路径（标准 1/6 控制点公式）。

    端点按首/末点重复做边界处理，折线变为连续平滑曲线；无数据日跳过
    （坐标只来自实际监测日），不插值、不补零。
    """
    if len(coords) < 2:
        return ""
    parts = [f"M {coords[0][0]:.1f},{coords[0][1]:.1f}"]
    for i in range(len(coords) - 1):
        p0 = coords[i - 1] if i > 0 else coords[i]
        p1 = coords[i]
        p2 = coords[i + 1]
        p3 = coords[i + 2] if i + 2 < len(coords) else p2
        cp1 = (p1[0] + (p2[0] - p0[0]) / 6.0, p1[1] + (p2[1] - p0[1]) / 6.0)
        cp2 = (p2[0] - (p3[0] - p1[0]) / 6.0, p2[1] - (p3[1] - p1[1]) / 6.0)
        parts.append(
            f"C {cp1[0]:.1f},{cp1[1]:.1f} {cp2[0]:.1f},{cp2[1]:.1f} "
            f"{p2[0]:.1f},{p2[1]:.1f}"
        )
    return " ".join(parts)


def _build_trend_svg(
    series: dict[str, list[dict[str, Any]]], report_type: str = "weekly"
) -> str | None:
    """从已计算趋势点生成内联 SVG（纯函数）。序列色固定；上下期虚线分隔。

    无数据日跳过点但不断线（跨缺口直连），折线改 Catmull-Rom 平滑曲线；
    平坦序列（span==0）：曲线画在绘图区垂直中点，网格标签按该常数输出，
    不再让同值线贴底边并与四条网格线混淆。底部周期词随报告类型输出
    （周报上周/本周、月报上月/本月、季报上季/本季）。
    """
    width, height = 1000.0, 220.0
    pad = 40.0  # 左 y 轴刻度与底 x 轴说明预留
    drawable_any = [
        (code, [(i, p) for i, p in enumerate(points) if not p["gap"]])
        for code, points in series.items()
    ]
    if not any(len(d) >= 2 for _, d in drawable_any):
        return None
    all_values = [
        float(p["value"])
        for _, drawable in drawable_any
        for _, p in drawable
        if p["value"] is not None
    ]
    if not all_values:
        return None
    vmin, vmax = min(all_values), max(all_values)
    flat = vmax == vmin
    span = (vmax - vmin) or 1.0
    if flat:
        mid_y = height - pad - 0.5 * (height - 2 * pad)
        def y_of(value: float) -> float:
            return mid_y
    else:
        def y_of(value: float) -> float:
            return height - pad - ((value - vmin) / span) * (height - 2 * pad)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
        f'role="img" aria-label="趋势图">',
        f'<rect x="0" y="0" width="{int(width)}" height="{int(height)}" fill="#ffffff"/>',
    ]
    for frac in (0.25, 0.5, 0.75, 1.0):
        gy = height - pad - frac * (height - 2 * pad)
        label_val = vmax if flat else vmin + frac * span
        parts.append(
            f'<line x1="{pad}" y1="{gy:.1f}" x2="{width - pad}" y2="{gy:.1f}" stroke="#E4E9E6"/>'
        )
        parts.append(
            f'<text x="{pad - 6.0}" y="{gy + 3.5:.1f}" font-size="11" text-anchor="end" '
            f'fill="#5E6B7A">{label_val * 100:.0f}%</text>'
        )
    # 上下期分界线：取 mention_rate 序列首个 current 点索引（只输出一条）
    mention_points = series.get("mention_rate") or []
    for i, p in enumerate(mention_points):
        if p["period"] == "current":
            split_x = pad + i * (width - 2 * pad) / max(len(mention_points) - 1, 1)
            parts.append(
                f'<line x1="{split_x:.1f}" y1="{pad}" x2="{split_x:.1f}" '
                f'y2="{height - pad}" stroke="#CFD8D3" stroke-dasharray="4 4"/>'
            )
            break
    for code, label, color, sw in _SERIES_SPECS:
        points = series.get(code) or []
        drawable = [(i, p) for i, p in enumerate(points) if not p["gap"]]
        if len(drawable) < 2:
            continue
        coords: list[tuple[float, float]] = []
        for index, point in drawable:
            x = pad + (index * (width - 2 * pad) / max(len(points) - 1, 1))
            y = y_of(float(point["value"]))
            coords.append((x, y))
        # 连续平滑曲线：无数据日跳过点但不断线（跨缺口直连）
        parts.append(
            f'<path fill="none" stroke="{color}" stroke-width="{sw}" '
            f'd="{_smooth_path(coords)}"/>'
        )
    # 底部 x 轴：逐点输出日期标签（周=日、月=周、季=月）
    mention_points = series.get("mention_rate") or []
    for i, p in enumerate(mention_points):
        x = pad + (i * (width - 2 * pad) / max(len(mention_points) - 1, 1))
        parts.append(
            f'<text x="{x:.1f}" y="{height - 4.0}" font-size="10" '
            f'text-anchor="middle" fill="#5E6B7A">{_axis_label(p["label"], report_type)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _trend_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    report_type: str,
    project_id: int,
    prompt_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    # 趋势窗口 = 当前周期 + 紧邻上期；冻结路径直接使用快照内合并 Run 集，
    # 实时路径保持原有解析（同一版本兼容 cohort）
    combined_scope = snapshot.combined_scope
    if combined_scope is None:
        combined_scope = resolve_observation_scope(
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
    if not combined_scope.eligible.run_ids:
        return {
            "status": NO_DATA_STATUS.to_dict(),
            "granularity": report_type,
            "series": [
                {"code": code, "label": label, "color": color}
                for code, label, color, _sw in _SERIES_SPECS
            ],
            "points": {code: [] for code, _label, _color, _sw in _SERIES_SPECS},
            "svg": None,
            "gaps": 0,
        }
    by_day = aggregate_brand_metrics_by_day(
        db, combined_scope, ["mention_rate", "top1_rate", "share_of_voice"]
    )
    timezone = _project_timezone(db, project_id)
    points_by_code = _trend_points(by_day, snapshot, report_type, timezone)
    primary = points_by_code["mention_rate"]
    gaps = sum(1 for p in primary if p["gap"])
    svg = _build_trend_svg(points_by_code, report_type)
    status = (
        section_status(SECTION_STATUS_COMPLETE, "complete", "趋势数据完整")
        if svg is not None
        else section_status(
            SECTION_STATUS_PARTIAL, "partial_gaps", "趋势数据不足，无法绘制曲线"
        )
    )
    return {
        "status": status.to_dict(),
        "granularity": report_type,
        "series": [
            {"code": code, "label": label, "color": color}
            for code, label, color, _sw in _SERIES_SPECS
        ],
        "points": points_by_code,
        "svg": svg,
        "gaps": gaps,
    }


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
        "trend_series": _trend_section(db, snapshot, report_type, project_id, prompt_ids),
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
