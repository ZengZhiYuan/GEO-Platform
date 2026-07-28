"""项目看板汇总：总体指标与分平台指标统计。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.dto import AnswerInput
from app.geo_monitoring.analysis.brands import (
    compute_average_mention_rank,
    compute_brand_mention_count,
    compute_rank_competitiveness,
    compute_sentiment_rates,
    compute_share_of_voice,
)
from app.geo_monitoring.analysis.metrics import (
    _collect_brand_ids,
    compute_brand_rank_rate,
    compute_brand_visibility,
    compute_rate,
    filter_valid_answers,
)
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.analysis.scopes import (
    ProviderAnswerScope,
    filter_organic_brand_answers,
    read_contains_brand_snapshot,
)
from app.geo_monitoring.models import AIPlatform, Answer, Brand, MonitorRun, QueryTask
from app.geo_monitoring.services.analysis import MetricSnapshot, PlatformAnalysis
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_OVERVIEW_RECENT_QUESTIONS_LIMIT = 5
_OVERVIEW_SOURCE_PREVIEW_LIMIT = 5

# 平台级目标品牌可见度在快照中写入 brand_visibility；brand_mention_rate 为历史/展示别名。
_TREND_METRIC_ALIASES: dict[str, str] = {
    "brand_mention_rate": "brand_visibility",
}

# 趋势查询的平台聚合范围。
PLATFORM_SCOPE_PER_PLATFORM = "per_platform"
PLATFORM_SCOPE_OVERALL = "overall"
_PLATFORM_SCOPE_VALUES = frozenset(
    {PLATFORM_SCOPE_PER_PLATFORM, PLATFORM_SCOPE_OVERALL}
)
# overall 聚合下需要确定性求和的计数类指标（numerator 即计数值）。
_OVERALL_SUM_COUNT_METRICS = frozenset({"brand_mention_total_count"})
# 标量指标：仅 metric_value 有值，缺少 numerator/denominator，跨平台无可靠聚合口径。
_OVERALL_UNSUPPORTED_METRICS = frozenset({"average_mention_rank", "share_of_voice"})
# 比率类指标中 numerator 为小数（指数排名价值分子 p**(r-1)），overall 聚合必须用 Decimal 除法，禁止 int() 截断。
_OVERALL_DECIMAL_RATIO_METRICS = frozenset({"brand_rank_score"})
# 预计算整体标量指标（如综合排名）：由分析链路提前算好整体序数，整体趋势直接读取
# platform_code IS NULL 快照，禁止进入比率聚合（序数不能跨平台求和/平均/池化）。
_OVERALL_PRECOMPUTED_SCALAR_METRICS = frozenset({"brand_comprehensive_rank"})
# 整数序数序列化为 6 位小数，对齐 metric_value 列精度（Numeric(18, 6)）。
_PRECOMPUTED_VALUE_QUANT = Decimal("0.000001")
# Task 6：受 v2 同口径过滤约束的“品牌自然池”指标编码。
# 这些指标在 v2 口径下 metric_scope=organic_brand、calculation_version=2，
# 趋势序列必须排除 v1 / 缺失字段的历史快照，避免把不同样本池的分子分母混合。
# 引用率 / 信源覆盖 / 情感率 / 推荐率属 all_valid 全量池口径，不在此列；
# brand_comprehensive_rank 是预计算 v1 序数路径，独立分派，同样不在此列。
_BRAND_SCOPE_TREND_METRICS = frozenset(
    {
        "brand_visibility",
        "brand_mention_rate",
        "brand_top1_mention_rate",
        "brand_top3_mention_rate",
        "brand_top10_mention_rate",
        "average_mention_rank",
        "share_of_voice",
        "brand_mention_total_count",
        "brand_rank_score",
    }
)


def resolve_trend_metric_code(metric_code: str, *, has_brand_dimension: bool) -> str:
    """解析趋势查询指标编码；平台级 brand_mention_rate 兼容映射为 brand_visibility。

    传品牌维度（brand_id 或 brand_ids）时保持 brand_mention_rate 品牌提及率语义，不做别名转换。
    """
    if has_brand_dimension:
        return metric_code
    return _TREND_METRIC_ALIASES.get(metric_code, metric_code)


def _is_brand_scope_trend_metric(metric_code: str) -> bool:
    """Task 6：判断指标是否属于“品牌自然池”口径，需应用 v2 同口径趋势过滤。

    包含别名映射前的原始编码（``brand_mention_rate``）以及解析后的规范编码，
    保证 ``resolve_trend_metric_code`` 把 ``brand_mention_rate`` 转成
    ``brand_visibility`` 后仍可识别。
    """
    return metric_code in _BRAND_SCOPE_TREND_METRICS


def _dec(value: Decimal | int | float | None) -> Decimal:
    """聚合时把可能为空的数值统一转为 Decimal，避免 None/float 干扰求和。"""
    if value is None:
        return Decimal(0)
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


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


def _snapshot_trend_payload(
    row: MetricSnapshot,
    *,
    platform_scope: str | None,
) -> dict[str, Any]:
    """单条快照序列化；per_platform 模式不引入新字段以保持旧客户端兼容。"""
    payload: dict[str, Any] = {
        "run_id": row.run_id,
        "platform_code": row.platform_code,
        "brand_id": row.brand_id,
        "metric_code": row.metric_code,
        "numerator": str(row.numerator) if row.numerator is not None else None,
        "denominator": str(row.denominator) if row.denominator is not None else None,
        "metric_value": str(row.metric_value) if row.metric_value is not None else None,
        "prompt_set_version": row.prompt_set_version,
        "snapshot_at": row.snapshot_at.isoformat(),
        "completeness_rate": str(row.completeness_rate),
    }
    # brand_rank_score 携带 decay_factor，供趋势跨运行可比性判断（不同 p 不可比）
    metric_json = row.metric_json or {}
    if isinstance(metric_json, dict) and metric_json.get("decay_factor") is not None:
        payload["decay_factor"] = str(metric_json["decay_factor"])
    if platform_scope is not None:
        payload["platform_code"] = None
        payload["platform_scope"] = platform_scope
    return payload


def _normalize_trend_platform_codes(
    platform_codes: list[str] | None,
) -> list[str] | None:
    if not platform_codes:
        return None
    return list(dict.fromkeys(code.strip() for code in platform_codes if code.strip()))


def _snapshot_calendar_date(snapshot_at: datetime):
    """按 UTC 日历日分组趋势点，避免跨时区同日多次 run 被前端误聚合。"""
    return func.date(MetricSnapshot.snapshot_at)


def _build_per_platform_brand_trend_page(
    db: Session,
    *,
    conditions: list[Any],
    page: int,
    page_size: int,
) -> dict[str, Any]:
    """品牌维度 per_platform：同一品牌同一平台同一日历日只保留最新 snapshot。

    先取同日最大 ``snapshot_at``，再在该时刻集合内取最大 ``id``，避免
    ``max(snapshot_at)`` 与 ``max(id)`` 分属不同行时 join 不到任何记录。
    """
    snap_date = _snapshot_calendar_date(MetricSnapshot.snapshot_at).label("snap_date")
    max_at_per_day = (
        select(
            MetricSnapshot.brand_id.label("brand_id"),
            MetricSnapshot.platform_code.label("platform_code"),
            snap_date,
            func.max(MetricSnapshot.snapshot_at).label("max_snapshot_at"),
        )
        .where(*conditions)
        .group_by(MetricSnapshot.brand_id, MetricSnapshot.platform_code, snap_date)
        .subquery()
    )
    latest_id_per_day = (
        select(
            MetricSnapshot.brand_id.label("brand_id"),
            MetricSnapshot.platform_code.label("platform_code"),
            snap_date,
            func.max(MetricSnapshot.id).label("max_id"),
        )
        .join(
            max_at_per_day,
            and_(
                MetricSnapshot.brand_id == max_at_per_day.c.brand_id,
                MetricSnapshot.platform_code == max_at_per_day.c.platform_code,
                _snapshot_calendar_date(MetricSnapshot.snapshot_at)
                == max_at_per_day.c.snap_date,
                MetricSnapshot.snapshot_at == max_at_per_day.c.max_snapshot_at,
            ),
        )
        .where(*conditions)
        .group_by(MetricSnapshot.brand_id, MetricSnapshot.platform_code, snap_date)
        .subquery()
    )
    total = db.scalar(select(func.count()).select_from(latest_id_per_day)) or 0
    rows = list(
        db.execute(
            select(MetricSnapshot)
            .join(
                latest_id_per_day,
                MetricSnapshot.id == latest_id_per_day.c.max_id,
            )
            .order_by(MetricSnapshot.snapshot_at.desc(), MetricSnapshot.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    items = [_snapshot_trend_payload(row, platform_scope=None) for row in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _build_overall_trend_page(
    db: Session,
    *,
    conditions: list[Any],
    metric_code: str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    """platform_scope=overall：用 SQL GROUP BY 聚合所有平台为整体趋势序列并分页。

    聚合维度 run_id + brand_id + prompt_set_version（metric_code 在查询层已固定）：
    - 比率类指标：metric_value = sum(numerator) / sum(denominator)，按分子/分母加权。
    - 计数类指标（_OVERALL_SUM_COUNT_METRICS）：metric_value = sum(numerator)，确定性求和。
    - 完整率：按 denominator 加权平均，无 denominator 时退化为简单平均。
    - 同一日历日多次 run：仅保留 snapshot_at 最新的那次 run（同刻取 max(run_id)）。
    聚合与分页下推到数据库，避免一次性拉全量快照再在内存分页。
    """
    if metric_code in _OVERALL_UNSUPPORTED_METRICS:
        raise BusinessException(
            code=40064,
            message=f"指标 {metric_code} 暂不支持跨平台整体聚合",
        )
    is_count_metric = metric_code in _OVERALL_SUM_COUNT_METRICS

    run_snapshot = (
        select(
            MetricSnapshot.run_id.label("run_id"),
            MetricSnapshot.prompt_set_version.label("prompt_set_version"),
            func.max(MetricSnapshot.snapshot_at).label("snapshot_at"),
        )
        .where(*conditions)
        .group_by(MetricSnapshot.run_id, MetricSnapshot.prompt_set_version)
        .subquery()
    )
    # 同一日历日多次 run 只保留最新一次：先 max(snapshot_at)，同刻再 max(run_id)。
    run_snapshot_date = func.date(run_snapshot.c.snapshot_at)
    latest_at_per_day = (
        select(
            run_snapshot_date.label("snap_date"),
            func.max(run_snapshot.c.snapshot_at).label("max_snapshot_at"),
        )
        .group_by(run_snapshot_date)
        .subquery()
    )
    latest_run_per_day = (
        select(func.max(run_snapshot.c.run_id).label("run_id"))
        .join(
            latest_at_per_day,
            and_(
                func.date(run_snapshot.c.snapshot_at) == latest_at_per_day.c.snap_date,
                run_snapshot.c.snapshot_at == latest_at_per_day.c.max_snapshot_at,
            ),
        )
        .group_by(func.date(run_snapshot.c.snapshot_at))
        .subquery()
    )
    run_snapshot_at = run_snapshot.c.snapshot_at
    grouped_query = (
        select(
            MetricSnapshot.run_id,
            MetricSnapshot.brand_id,
            MetricSnapshot.prompt_set_version,
            func.sum(MetricSnapshot.numerator).label("numerator"),
            func.sum(MetricSnapshot.denominator).label("denominator"),
            run_snapshot_at.label("snapshot_at"),
            func.sum(MetricSnapshot.completeness_rate * MetricSnapshot.denominator).label(
                "completeness_weighted"
            ),
            func.sum(MetricSnapshot.completeness_rate).label("completeness_sum"),
            func.count().label("row_count"),
        )
        .join(
            run_snapshot,
            and_(
                MetricSnapshot.run_id == run_snapshot.c.run_id,
                MetricSnapshot.prompt_set_version == run_snapshot.c.prompt_set_version,
            ),
        )
        .join(
            latest_run_per_day,
            MetricSnapshot.run_id == latest_run_per_day.c.run_id,
        )
        .where(*conditions)
        .group_by(
            MetricSnapshot.run_id,
            MetricSnapshot.brand_id,
            MetricSnapshot.prompt_set_version,
            run_snapshot_at,
        )
    )

    total = db.scalar(select(func.count()).select_from(grouped_query.subquery())) or 0

    rows = list(
        db.execute(
            grouped_query.order_by(
                run_snapshot_at.desc(),
                MetricSnapshot.run_id.desc(),
                MetricSnapshot.brand_id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )

    items: list[dict[str, Any]] = []
    for row in rows:
        numerator = _dec(row.numerator)
        denominator = _dec(row.denominator)
        if is_count_metric:
            metric_value: Decimal | None = numerator
        elif denominator > 0 and metric_code in _OVERALL_DECIMAL_RATIO_METRICS:
            metric_value = (numerator / denominator).quantize(
                Decimal("0.000001"),
                rounding=ROUND_HALF_UP,
            )
        elif denominator > 0:
            metric_value = compute_rate(int(numerator), int(denominator))
        else:
            metric_value = None

        if denominator > 0:
            completeness = _dec(row.completeness_weighted) / denominator
        elif row.row_count:
            completeness = _dec(row.completeness_sum) / Decimal(int(row.row_count))
        else:
            completeness = Decimal(0)

        snapshot_at = row.snapshot_at
        items.append(
            {
                "run_id": row.run_id,
                "platform_code": None,
                "brand_id": row.brand_id,
                "metric_code": metric_code,
                "numerator": str(numerator),
                "denominator": str(denominator),
                "metric_value": str(metric_value) if metric_value is not None else None,
                "prompt_set_version": row.prompt_set_version,
                "snapshot_at": snapshot_at.isoformat() if snapshot_at is not None else None,
                "completeness_rate": str(completeness.quantize(Decimal("0.0001"))),
                "platform_scope": PLATFORM_SCOPE_OVERALL,
            }
        )
    # brand_rank_score 暴露 decay_factor 供跨运行可比性判断；同一 (run, brand) 下各平台
    # decay_factor 必须一致，否则抛 40064，禁止 overall 趋势静默混合不同 p 的分子。
    if metric_code in _OVERALL_DECIMAL_RATIO_METRICS and items:
        decay_by_key = _resolve_overall_rank_score_decay_factors(
            db,
            conditions=conditions,
            keys={(item["run_id"], item["brand_id"]) for item in items},
        )
        for item in items:
            key = (item["run_id"], item["brand_id"])
            if key in decay_by_key:
                item["decay_factor"] = decay_by_key[key]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _resolve_overall_rank_score_decay_factors(
    db: Session,
    *,
    conditions: list[Any],
    keys: set[tuple[int, int | None]],
) -> dict[tuple[int, int | None], str]:
    """按 (run_id, brand_id) 解析 brand_rank_score 的 decay_factor。

    同一 (run, brand) 下各平台快照必须具备唯一且一致的 decay_factor；缺失或不一致时
    抛 BusinessException(40064)，避免 overall 趋势把不同 p 的分子静默相加。
    """
    if not keys:
        return {}
    run_ids = {run_id for run_id, _ in keys}
    rows = db.execute(
        select(
            MetricSnapshot.run_id,
            MetricSnapshot.brand_id,
            MetricSnapshot.metric_json,
        ).where(
            *conditions,
            MetricSnapshot.run_id.in_(run_ids),
        )
    ).all()
    factors_by_key: dict[tuple[int, int | None], set[Decimal]] = {}
    missing: set[tuple[int, int | None]] = set()
    for run_id, brand_id, metric_json in rows:
        key = (run_id, brand_id)
        raw = (
            metric_json.get("decay_factor") if isinstance(metric_json, dict) else None
        )
        if raw in (None, ""):
            missing.add(key)
            continue
        try:
            factors_by_key.setdefault(key, set()).add(Decimal(str(raw)))
        except (ArithmeticError, ValueError):
            missing.add(key)
    result: dict[tuple[int, int | None], str] = {}
    for key in keys:
        factors = factors_by_key.get(key)
        # 任一快照缺失/非法 decay_factor（含"全部缺失"）即视为不可聚合，抛 40064；
        # 必须先于 `not factors` 判断，否则全部缺失会静默跳过并产出无 decay_factor 的趋势点。
        if key in missing:
            raise BusinessException(
                code=40064,
                message="指标 brand_rank_score 的平台快照 decay_factor 缺失或不一致，无法聚合",
            )
        if not factors:
            continue
        if len(factors) > 1:
            raise BusinessException(
                code=40064,
                message="指标 brand_rank_score 的平台快照 decay_factor 缺失或不一致，无法聚合",
            )
        result[key] = str(next(iter(factors)))
    return result


def _resolve_precomputed_baseline_metadata(
    db: Session,
    *,
    conditions: list[Any],
    brand_ids: set[int],
) -> dict[int, dict[str, Any]]:
    """每个 brand 在过滤条件下的最新 (snapshot_at, id) 快照元数据，作为跨运行可比性基线。

    基线全局选取（不受分页影响），保证跨页 ``is_comparable`` 一致；序数排名可比性
    依赖 prompt_set_version + decay_factor + ranking_scope + calculation_version 四元组。
    """
    if not brand_ids:
        return {}
    rows = db.execute(
        select(
            MetricSnapshot.brand_id,
            MetricSnapshot.prompt_set_version,
            MetricSnapshot.metric_json,
            MetricSnapshot.snapshot_at,
            MetricSnapshot.id,
        ).where(*conditions, MetricSnapshot.brand_id.in_(brand_ids))
    ).all()
    latest_by_brand: dict[int, tuple[Any, ...]] = {}
    for brand_id, prompt_set_version, metric_json, snapshot_at, snapshot_id in rows:
        current = latest_by_brand.get(brand_id)
        if current is None or (snapshot_at, snapshot_id) > (current[1], current[2]):
            latest_by_brand[brand_id] = (
                prompt_set_version,
                snapshot_at,
                snapshot_id,
                metric_json or {},
            )
    return {
        brand_id: {"prompt_set_version": psv, "metric_json": mj}
        for brand_id, (psv, _at, _sid, mj) in latest_by_brand.items()
    }


def _precomputed_overall_trend_payload(
    row: MetricSnapshot,
    *,
    metric_code: str,
    baseline: dict[str, Any] | None,
) -> dict[str, Any]:
    """序列化预计算整体标量趋势行，并按基线计算跨运行可比性。

    出参附加 ``rank_score`` / ``cohort_size`` / ``ranking_scope`` / ``decay_factor`` /
    ``calculation_version`` / ``is_comparable`` 六个解释字段；``metric_value`` 直接取
    预计算序数（quantize 到 6 位小数对齐列精度），不进入比率聚合。
    """
    metric_json = row.metric_json or {}
    rank_score = metric_json.get("rank_score")
    cohort_size = metric_json.get("cohort_size")
    ranking_scope = metric_json.get("ranking_scope")
    decay_factor = metric_json.get("decay_factor")
    calculation_version = metric_json.get("calculation_version")

    baseline = baseline or {}
    baseline_metric_json = baseline.get("metric_json") or {}
    is_comparable = (
        row.prompt_set_version == baseline.get("prompt_set_version")
        and decay_factor == baseline_metric_json.get("decay_factor")
        and ranking_scope == baseline_metric_json.get("ranking_scope")
        and calculation_version == baseline_metric_json.get("calculation_version")
    )

    metric_value = row.metric_value
    metric_value_str = (
        str(metric_value.quantize(_PRECOMPUTED_VALUE_QUANT))
        if metric_value is not None
        else None
    )

    return {
        "run_id": row.run_id,
        "platform_code": row.platform_code,
        "brand_id": row.brand_id,
        "metric_code": metric_code,
        "numerator": None,
        "denominator": None,
        "metric_value": metric_value_str,
        "prompt_set_version": row.prompt_set_version,
        "snapshot_at": row.snapshot_at.isoformat(),
        "completeness_rate": str(row.completeness_rate),
        "platform_scope": PLATFORM_SCOPE_OVERALL,
        "rank_score": rank_score,
        "cohort_size": cohort_size,
        "ranking_scope": ranking_scope,
        "decay_factor": str(decay_factor) if decay_factor is not None else None,
        "calculation_version": calculation_version,
        "is_comparable": is_comparable,
    }


def _select_precomputed_trend_candidates(
    db: Session,
    *,
    conditions: list[Any],
    page: int,
    page_size: int,
) -> tuple[list[MetricSnapshot], int]:
    """按品牌维度同一日历日保留最新快照，返回分页候选行 + 总数。

    复用于整体(NULL)/单平台快照读取与多平台组合实时计算：同一品牌同一日历日多次 run
    只保留 ``snapshot_at`` 最新一条（同刻以 ``max(id)`` 兜底），保证三种模式同日去重与分页口径一致。
    """
    snap_date = _snapshot_calendar_date(MetricSnapshot.snapshot_at).label("snap_date")
    max_at_per_day = (
        select(
            MetricSnapshot.brand_id.label("brand_id"),
            snap_date,
            func.max(MetricSnapshot.snapshot_at).label("max_snapshot_at"),
        )
        .where(*conditions)
        .group_by(MetricSnapshot.brand_id, snap_date)
        .subquery()
    )
    latest_id_per_day = (
        select(
            MetricSnapshot.brand_id.label("brand_id"),
            snap_date,
            func.max(MetricSnapshot.id).label("max_id"),
        )
        .join(
            max_at_per_day,
            and_(
                MetricSnapshot.brand_id == max_at_per_day.c.brand_id,
                _snapshot_calendar_date(MetricSnapshot.snapshot_at)
                == max_at_per_day.c.snap_date,
                MetricSnapshot.snapshot_at == max_at_per_day.c.max_snapshot_at,
            ),
        )
        .where(*conditions)
        .group_by(MetricSnapshot.brand_id, snap_date)
        .subquery()
    )

    total = db.scalar(select(func.count()).select_from(latest_id_per_day)) or 0
    rows = list(
        db.execute(
            select(MetricSnapshot)
            .join(
                latest_id_per_day,
                MetricSnapshot.id == latest_id_per_day.c.max_id,
            )
            .order_by(MetricSnapshot.snapshot_at.desc(), MetricSnapshot.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, total


def _precomputed_trend_conditions(
    *,
    project_id: int,
    metric_code: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_code: str | None,
) -> list[Any]:
    """预计算标量指标趋势基础条件；``platform_code=None`` 限定整体(IS NULL)，单平台限等值。"""
    conditions: list[Any] = [
        MetricSnapshot.project_id == project_id,
        MetricSnapshot.metric_code == metric_code,
        MetricSnapshot.is_deleted.is_(False),
        MetricSnapshot.prompt_id.is_(None),
    ]
    if platform_code is None:
        conditions.append(MetricSnapshot.platform_code.is_(None))
    else:
        conditions.append(MetricSnapshot.platform_code == platform_code)
    if brand_id is not None:
        conditions.append(MetricSnapshot.brand_id == brand_id)
    elif brand_ids:
        conditions.append(MetricSnapshot.brand_id.in_(brand_ids))
    if start_at is not None:
        conditions.append(MetricSnapshot.snapshot_at >= start_at)
    if end_at is not None:
        conditions.append(MetricSnapshot.snapshot_at <= end_at)
    return conditions


def _build_precomputed_overall_trend_page(
    db: Session,
    *,
    project_id: int,
    metric_code: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    page: int,
    page_size: int,
    platform_code: str | None = None,
) -> dict[str, Any]:
    """预计算标量指标（如 brand_comprehensive_rank）的快照趋势序列。

    与 ``_build_overall_trend_page`` 的核心差异：
    - 读取整体或单平台快照（``platform_code=None``=整体 IS NULL，单平台=该平台等值）；
    - 直接返回 ``metric_value``，不进入分子分母比率聚合（序数排名不可求和/平均/池化）；
    - 沿用既有“同一日历日只保留最新 run”的去重规则（按 brand + 日历日分组），同刻以 max(id) 兜底；
    - 基线比较条件同样包含 ``platform_code`` 条件，保证单平台基线不与整体或其它平台混合。
    """
    conditions = _precomputed_trend_conditions(
        project_id=project_id,
        metric_code=metric_code,
        brand_id=brand_id,
        brand_ids=brand_ids,
        start_at=start_at,
        end_at=end_at,
        platform_code=platform_code,
    )
    rows, total = _select_precomputed_trend_candidates(
        db, conditions=conditions, page=page, page_size=page_size
    )

    brand_ids_in_page = {row.brand_id for row in rows if row.brand_id is not None}
    baseline_metadata_by_brand = _resolve_precomputed_baseline_metadata(
        db,
        conditions=conditions,
        brand_ids=brand_ids_in_page,
    )

    items = [
        _precomputed_overall_trend_payload(
            row,
            metric_code=metric_code,
            baseline=baseline_metadata_by_brand.get(row.brand_id),
        )
        for row in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _build_multi_platform_combo_trend_page(
    db: Session,
    *,
    project_id: int,
    metric_code: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    platform_codes: list[str],
    start_at: datetime | None,
    end_at: datetime | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    """多平台组合实时趋势：候选点来自整体快照(platform_code IS NULL)，按归一化平台组合在所选平台 Anser 全集上重算。

    - 候选点 / 总数 / 同日去重 / 分页与整体快照路径同口径（整体快照决定候选）；
    - 每个不同 ``run_id`` 调一次 ``aggregate_all_observed_brand_rankings``，``decay_factor`` / ``calculation_version``
      取自该 Run 整体快照 ``metric_json``，显式传入聚合，避免历史结果随当前配置漂移；
    - 缺失合法 ``decay_factor``、不支持的计算版本或组合内无有效 Anser 时返回 null 指标点且
      ``is_comparable=false``，不回退整体名次；只读，不写、不更新、不删除任何快照。
    """
    # 候选点始终来自整体快照（platform_code IS NULL），保证 total 不随实时过滤漂移。
    conditions = _precomputed_trend_conditions(
        project_id=project_id,
        metric_code=metric_code,
        brand_id=brand_id,
        brand_ids=brand_ids,
        start_at=start_at,
        end_at=end_at,
        platform_code=None,
    )
    rows, total = _select_precomputed_trend_candidates(
        db, conditions=conditions, page=page, page_size=page_size
    )

    brand_ids_in_page = {row.brand_id for row in rows if row.brand_id is not None}
    baseline_metadata_by_brand = _resolve_precomputed_baseline_metadata(
        db,
        conditions=conditions,
        brand_ids=brand_ids_in_page,
    )

    # 每个不同 run_id 聚合一次（懒导入避免与 provider_brand_analysis 形成模块级循环依赖）。
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    candidate_metric_json_by_run: dict[int, dict[str, Any]] = {}
    for row in rows:
        candidate_metric_json_by_run.setdefault(row.run_id, row.metric_json or {})

    # 所选平台在每个候选 Run 的有效 Anser 覆盖集合（与聚合 valid_answer 同口径：task success + 正文非空）。
    # 只有覆盖全部请求平台时才允许 is_comparable 生效；部分平台缺有效 Anser 时强制 is_comparable=false（仍返回实际计算的 rank）。
    requested_platform_codes = list(platform_codes)
    covered_platforms_by_run: dict[int, set[str]] = {
        run_id: set() for run_id in candidate_metric_json_by_run
    }
    if candidate_metric_json_by_run:
        coverage_rows = db.execute(
            select(QueryTask.run_id, Answer.platform_code)
            .select_from(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                QueryTask.run_id.in_(candidate_metric_json_by_run.keys()),
                QueryTask.is_deleted.is_(False),
                QueryTask.status == "success",
                Answer.is_deleted.is_(False),
                Answer.platform_code.in_(requested_platform_codes),
                or_(
                    Answer.normalized_text.is_not(None) & (Answer.normalized_text != ""),
                    Answer.raw_text != "",
                ),
            )
            .distinct()
        ).all()
        for run_id, platform_code in coverage_rows:
            if platform_code:
                covered_platforms_by_run.setdefault(run_id, set()).add(platform_code)

    aggregate_by_run: dict[int, list | None] = {}
    for run_id, run_metric_json in candidate_metric_json_by_run.items():
        decay_raw = run_metric_json.get("decay_factor")
        calculation_version = run_metric_json.get("calculation_version")
        if calculation_version != 1 or decay_raw is None:
            aggregate_by_run[run_id] = None
            continue
        try:
            decay_factor = Decimal(str(decay_raw))
        except (ArithmeticError, ValueError):
            aggregate_by_run[run_id] = None
            continue
        # NaN/Infinity 解析不抛错但会污染排名计算甚至触发 InvalidOperation；视为非法 decay，该点返回 null。
        if not decay_factor.is_finite():
            aggregate_by_run[run_id] = None
            continue
        aggregate_by_run[run_id] = aggregate_all_observed_brand_rankings(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_codes=list(platform_codes),
            start_at=None,
            end_at=None,
            decay_factor=decay_factor,
            answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
        )

    items: list[dict[str, Any]] = []
    for row in rows:
        metric_json = row.metric_json or {}
        decay_raw = metric_json.get("decay_factor")
        calculation_version = metric_json.get("calculation_version")
        ranking_scope = metric_json.get("ranking_scope")

        baseline = baseline_metadata_by_brand.get(row.brand_id) or {}
        baseline_metric_json = baseline.get("metric_json") or {}
        metadata_comparable = (
            row.prompt_set_version == baseline.get("prompt_set_version")
            and decay_raw == baseline_metric_json.get("decay_factor")
            and ranking_scope == baseline_metric_json.get("ranking_scope")
            and calculation_version == baseline_metric_json.get("calculation_version")
        )

        aggregated_rows = aggregate_by_run.get(row.run_id)
        brand_result = None
        cohort_size = 0
        if aggregated_rows is not None:
            cohort_size = len(aggregated_rows)
            brand_result = next(
                (r for r in aggregated_rows if r.brand_id == row.brand_id),
                None,
            )

        valid_version = calculation_version == 1
        valid_decay = decay_raw is not None
        has_rank = (
            brand_result is not None and brand_result.comprehensive_rank is not None
        )
        # 只有覆盖全部请求平台时元数据可比性才生效；部分平台缺有效 Anser 强制不可比。
        all_platforms_covered = set(requested_platform_codes).issubset(
            covered_platforms_by_run.get(row.run_id, set())
        )
        if has_rank and valid_version and valid_decay:
            metric_value_str = str(
                Decimal(brand_result.comprehensive_rank).quantize(_PRECOMPUTED_VALUE_QUANT)
            )
            rank_score = (
                str(brand_result.rank_score)
                if brand_result.rank_score is not None
                else None
            )
            is_comparable = bool(metadata_comparable and all_platforms_covered)
        else:
            metric_value_str = None
            rank_score = None
            is_comparable = False
            cohort_size = 0

        items.append(
            {
                "run_id": row.run_id,
                "platform_code": None,
                "brand_id": row.brand_id,
                "metric_code": metric_code,
                "numerator": None,
                "denominator": None,
                "metric_value": metric_value_str,
                "prompt_set_version": row.prompt_set_version,
                "snapshot_at": row.snapshot_at.isoformat(),
                "completeness_rate": str(row.completeness_rate),
                "platform_scope": PLATFORM_SCOPE_OVERALL,
                "rank_score": rank_score,
                "cohort_size": cohort_size,
                "ranking_scope": ranking_scope,
                "decay_factor": str(decay_raw) if decay_raw is not None else None,
                "calculation_version": calculation_version,
                "is_comparable": is_comparable,
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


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
) -> dict[str, Any]:
    """按指标、平台范围、品牌维度和时间范围查询趋势。

    - platform_scope=per_platform（默认）：沿用历史按平台维度返回的逻辑，出参不变。
    - platform_scope=overall：聚合所有平台为一条整体趋势序列，platform_code 出参为 null。
    - platform_scope=overall / per_platform 均可传 platform_codes 限定平台集合。
    - platform_scope=overall：同一日历日多次 run 仅保留最新一次。
    - per_platform + 品牌维度 + 平台过滤：同一品牌同一平台同一日历日仅保留最新 snapshot。
    - brand_id / brand_ids 二选一；brand_ids 一次返回多个品牌的品牌维度趋势。
    """
    require_active_project(db, project_id)

    normalized_platform_codes = _normalize_trend_platform_codes(platform_codes)

    if platform_scope not in _PLATFORM_SCOPE_VALUES:
        raise BusinessException(code=422, message="platform_scope 取值非法")

    has_brand_dimension = brand_id is not None or bool(brand_ids)
    resolved_metric_code = resolve_trend_metric_code(
        metric_code,
        has_brand_dimension=has_brand_dimension,
    )

    # 预计算标量指标（如 brand_comprehensive_rank）：序数不可作为比率聚合，必须固定 platform_scope=overall、指定品牌维度。
    # 平台范围归一化后分派三条只读路径：
    #   - 无平台过滤            -> 整体快照(platform_code IS NULL)
    #   - 单平台(code/去重后 1 个) -> 单平台快照(platform_code == code)
    #   - 多平台(去重后 >=2 个) -> 所选平台 Anser 全集实时重算，不写快照
    if resolved_metric_code in _OVERALL_PRECOMPUTED_SCALAR_METRICS:
        if platform_scope != PLATFORM_SCOPE_OVERALL:
            raise BusinessException(
                code=40066,
                message="brand_comprehensive_rank 仅支持 platform_scope=overall",
            )
        if brand_id is None and not brand_ids:
            raise BusinessException(
                code=40067,
                message="brand_comprehensive_rank 必须指定 brand_id 或 brand_ids",
            )
        if platform_code and normalized_platform_codes:
            raise BusinessException(
                code=40065,
                message="brand_comprehensive_rank 的 platform_code 与 platform_codes 不能同时传入",
            )
        _validate_trend_brand_scope(db, project_id, brand_id, brand_ids)
        # 归一化平台范围：platform_code 优先；否则看 platform_codes 去重后个数决定单平台/多平台；均缺省走整体。
        if platform_code is not None:
            single_platform_code: str | None = platform_code
            combo_platform_codes: list[str] | None = None
        elif normalized_platform_codes and len(normalized_platform_codes) >= 2:
            single_platform_code = None
            combo_platform_codes = list(normalized_platform_codes)
        else:
            single_platform_code = (
                normalized_platform_codes[0] if normalized_platform_codes else None
            )
            combo_platform_codes = None
        if combo_platform_codes is not None:
            return _build_multi_platform_combo_trend_page(
                db,
                project_id=project_id,
                metric_code=resolved_metric_code,
                brand_id=brand_id,
                brand_ids=brand_ids,
                platform_codes=combo_platform_codes,
                start_at=start_at,
                end_at=end_at,
                page=page,
                page_size=page_size,
            )
        return _build_precomputed_overall_trend_page(
            db,
            project_id=project_id,
            metric_code=resolved_metric_code,
            brand_id=brand_id,
            brand_ids=brand_ids,
            start_at=start_at,
            end_at=end_at,
            page=page,
            page_size=page_size,
            platform_code=single_platform_code,
        )

    if platform_scope == PLATFORM_SCOPE_OVERALL and platform_code:
        raise BusinessException(
            code=40061,
            message="platform_scope=overall 时不能同时指定 platform_code",
        )
    if platform_code and normalized_platform_codes:
        raise BusinessException(
            code=40065,
            message="platform_code 与 platform_codes 不能同时传入",
        )
    _validate_trend_brand_scope(db, project_id, brand_id, brand_ids)

    conditions: list[Any] = [
        MetricSnapshot.project_id == project_id,
        MetricSnapshot.metric_code == resolved_metric_code,
        MetricSnapshot.is_deleted.is_(False),
        MetricSnapshot.prompt_id.is_(None),
    ]
    if brand_id is not None:
        conditions.append(MetricSnapshot.brand_id == brand_id)
    elif brand_ids:
        conditions.append(MetricSnapshot.brand_id.in_(brand_ids))
    else:
        conditions.append(MetricSnapshot.brand_id.is_(None))
    if platform_code:
        conditions.append(MetricSnapshot.platform_code == platform_code)
    elif normalized_platform_codes:
        conditions.append(MetricSnapshot.platform_code.in_(normalized_platform_codes))
    if start_at is not None:
        conditions.append(MetricSnapshot.snapshot_at >= start_at)
    if end_at is not None:
        conditions.append(MetricSnapshot.snapshot_at <= end_at)
    # Task 6：品牌自然池指标必须限制为 calculation_version=2 同口径，避免 v1 / 缺字段
    # 历史快照与 v2 自然样本池在同一时间点混合（分子分母口径不同，不可加和）。
    # SQLAlchemy JSON 类型的 [key].as_integer() 在 Postgres(JSONB) / SQLite(JSON) 双方言下
    # 都能编译为对应路径取值；缺失字段在 SQLite/JSONB 下均为 NULL，比较结果为 false，
    # 即等价于“必须存在且 == 2”。
    if _is_brand_scope_trend_metric(resolved_metric_code):
        conditions.append(
            MetricSnapshot.metric_json["calculation_version"].as_integer() == 2
        )
        conditions.append(MetricSnapshot.is_comparable.is_(True))

    has_platform_filter = bool(platform_code or normalized_platform_codes)

    if platform_scope == PLATFORM_SCOPE_OVERALL:
        return _build_overall_trend_page(
            db,
            conditions=conditions,
            metric_code=resolved_metric_code,
            page=page,
            page_size=page_size,
        )

    if has_brand_dimension and has_platform_filter:
        return _build_per_platform_brand_trend_page(
            db,
            conditions=conditions,
            page=page,
            page_size=page_size,
        )

    total = db.scalar(
        select(func.count()).select_from(MetricSnapshot).where(*conditions)
    ) or 0
    rows = list(
        db.execute(
            select(MetricSnapshot)
            .where(*conditions)
            .order_by(MetricSnapshot.snapshot_at.desc(), MetricSnapshot.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).scalars().all()
    )
    items = [
        _snapshot_trend_payload(row, platform_scope=None) for row in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


_RUN_TERMINAL = frozenset({"completed", "partial_success", "failed", "cancelled"})
_ANALYZED = frozenset({"completed", "partial_success"})


def _decimal_str(value: Decimal | None, *, quant: Decimal | None = None) -> str:
    if value is None:
        return "0"
    if quant is not None:
        return str(value.quantize(quant))
    return str(value)


def _summary_metric(row: PlatformAnalysis, metric_code: str) -> dict[str, Any]:
    metrics = ((row.summary_json or {}).get("metrics") or {})
    return metrics.get(metric_code) or {}


def _summary_metric_int(row: PlatformAnalysis, key: str) -> int:
    """Task 6：从 summary_json["metrics"] 读取裸整数计数（valid/brand_metric/excluded_brand）。

    与 rate dict 读取助手（``_summary_metric_count`` 读 numerator）区分：
    v2 口径下这三个计数是 metrics 顶层裸整数，不在 numerator/denominator 结构内。
    """
    metrics = (row.summary_json or {}).get("metrics") or {}
    return int(metrics.get(key) or 0)


def _summary_metric_count(row: PlatformAnalysis, metric_code: str) -> int:
    metric = _summary_metric(row, metric_code)
    return int(metric.get("numerator") or 0)


def _summary_metric_rate(row: PlatformAnalysis, metric_code: str) -> str:
    metric = _summary_metric(row, metric_code)
    value = metric.get("rate")
    if value is None:
        return "0.0000"
    return str(Decimal(str(value)).quantize(Decimal("0.0001")))


def _rate_metric_payload(
    *,
    metric_code: str,
    numerator: int | Decimal,
    denominator: int | Decimal,
    platform_code: str | None = None,
) -> dict[str, Any]:
    numerator_dec = _dec(numerator)
    denominator_dec = _dec(denominator)
    if metric_code in _OVERALL_DECIMAL_RATIO_METRICS:
        # 指数排名价值分子为小数，必须用 Decimal 除法，禁止 int() 截断
        rate: Decimal | None = (
            (numerator_dec / denominator_dec).quantize(
                Decimal("0.000001"),
                rounding=ROUND_HALF_UP,
            )
            if denominator_dec > 0
            else None
        )
        num_out: int | Decimal = numerator_dec
        den_out: int | Decimal = denominator_dec
    else:
        num_int = int(numerator_dec)
        den_int = int(denominator_dec)
        rate = compute_rate(num_int, den_int)
        num_out = num_int
        den_out = den_int
    return {
        "metric_code": metric_code,
        "platform_code": platform_code,
        "numerator": str(num_out),
        "denominator": str(den_out),
        "metric_value": _decimal_str(rate),
    }


def _platform_analysis_payload(
    row: PlatformAnalysis,
    *,
    comprehensive_rank: int | None = None,
) -> dict[str, Any]:
    return {
        "platform_code": row.platform_code,
        "status": row.status,
        "valid_answer_count": row.valid_answer_count,
        # Task 6：暴露品牌可见度样本池计数，与 api/analysis.py 同口径
        # （均从 summary_json["metrics"] 读取 v2 裸整数）。
        "brand_metric_answer_count": _summary_metric_int(
            row, "brand_metric_answer_count"
        ),
        "excluded_brand_answer_count": _summary_metric_int(
            row, "excluded_brand_answer_count"
        ),
        "data_completeness_rate": str(row.data_completeness_rate),
        "brand_mention_count": row.brand_mention_count,
        "brand_mention_rate": str(row.brand_mention_rate),
        "brand_first_count": row.brand_first_count,
        "brand_first_rate": str(row.brand_first_rate),
        "brand_first_among_mentions_rate": str(row.brand_first_among_mentions_rate),
        "brand_top1_mention_count": _summary_metric_count(
            row,
            "brand_top1_mention_rate",
        )
        or row.brand_first_count,
        "brand_top1_mention_rate": _summary_metric_rate(
            row,
            "brand_top1_mention_rate",
        )
        if row.summary_json
        else str(row.brand_first_rate),
        "brand_top3_mention_count": _summary_metric_count(
            row,
            "brand_top3_mention_rate",
        ),
        "brand_top3_mention_rate": _summary_metric_rate(
            row,
            "brand_top3_mention_rate",
        ),
        "brand_top10_mention_rate": _summary_metric_rate(
            row,
            "brand_top10_mention_rate",
        ),
        "average_mention_rank": _summary_metric_scalar(row, "average_mention_rank"),
        "share_of_voice": _summary_metric_scalar(row, "share_of_voice"),
        "brand_mention_total_count": _summary_metric_total_count(
            row,
            "brand_mention_total_count",
        ),
        "positive_rate": _summary_metric_rate(row, "positive_rate"),
        "neutral_rate": _summary_metric_rate(row, "neutral_rate"),
        "negative_rate": _summary_metric_rate(row, "negative_rate"),
        "top_competitors": row.top_competitors,
        "top_sources": row.top_sources,
        "prompt_competitiveness_summary": row.prompt_competitiveness_summary,
        "improvement_json": row.improvement_json,
        "summary_json": row.summary_json,
        "comprehensive_rank": comprehensive_rank,
    }


def _metric_snapshot_payload(row: MetricSnapshot) -> dict[str, Any]:
    return {
        "metric_code": row.metric_code,
        "platform_code": row.platform_code,
        "brand_id": row.brand_id,
        "numerator": _decimal_str(row.numerator),
        "denominator": _decimal_str(row.denominator),
        "metric_value": _decimal_str(row.metric_value),
        "prompt_set_version": row.prompt_set_version,
        "snapshot_at": row.snapshot_at.isoformat(),
        "completeness_rate": str(row.completeness_rate),
    }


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
                QueryTask.platform_code,
                QueryTask.status,
                func.count().label("count"),
            )
            .where(
                QueryTask.run_id == run_id,
                QueryTask.is_deleted.is_(False),
            )
            .group_by(QueryTask.platform_code, QueryTask.status)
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


def _summary_metric_scalar(row: PlatformAnalysis, metric_code: str) -> str | None:
    metric = _summary_metric(row, metric_code)
    if metric in (None, {}):
        return None
    if isinstance(metric, (int, float, Decimal, str)):
        return str(metric)
    if not isinstance(metric, dict):
        return str(metric)
    value = metric.get("rate")
    if value is None:
        value = metric.get("metric")
    if value is None:
        return None
    return str(value)


def _summary_metric_total_count(row: PlatformAnalysis, metric_code: str) -> int:
    metric = _summary_metric(row, metric_code)
    if isinstance(metric, int):
        return metric
    if isinstance(metric, dict):
        if metric.get("numerator") is not None:
            return int(metric["numerator"])
        if metric.get("metric") is not None:
            return int(metric["metric"])
    return 0


def _aggregate_metric_snapshots(
    snapshots: list[MetricSnapshot],
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Decimal]] = {}
    # brand_rank_score 的 decay_factor 必须跨平台一致才能池化；不一致则明确暴露，禁止静默相加。
    decay_factors: dict[str, set[Decimal]] = {}
    decay_missing: dict[str, int] = {}
    for row in snapshots:
        if row.prompt_id is not None or row.brand_id is not None:
            continue
        bucket = grouped.setdefault(
            row.metric_code,
            {"numerator": Decimal("0"), "denominator": Decimal("0")},
        )
        bucket["numerator"] += _dec(row.numerator)
        bucket["denominator"] += _dec(row.denominator)
        if row.metric_code in _OVERALL_DECIMAL_RATIO_METRICS:
            metric_json = row.metric_json or {}
            raw = metric_json.get("decay_factor") if isinstance(metric_json, dict) else None
            if raw in (None, ""):
                decay_missing[row.metric_code] = decay_missing.get(row.metric_code, 0) + 1
            else:
                try:
                    decay_factors.setdefault(row.metric_code, set()).add(Decimal(str(raw)))
                except (ArithmeticError, ValueError):
                    decay_missing[row.metric_code] = decay_missing.get(row.metric_code, 0) + 1
    for metric_code in grouped:
        if metric_code not in _OVERALL_DECIMAL_RATIO_METRICS:
            continue
        factors = decay_factors.get(metric_code, set())
        missing = decay_missing.get(metric_code, 0)
        if missing > 0 or len(factors) > 1:
            raise BusinessException(
                code=40064,
                message=f"指标 {metric_code} 的平台快照 decay_factor 不一致，无法聚合",
            )
    return [
        _rate_metric_payload(
            metric_code=metric_code,
            numerator=values["numerator"],
            denominator=values["denominator"],
            platform_code=None,
        )
        for metric_code, values in sorted(grouped.items())
    ]


def _aggregate_extended_from_analysis(rows: list[PlatformAnalysis]) -> dict[str, Any]:
    if not rows:
        return {}
    total_mention_count = 0
    top10_num = 0
    top10_den = 0
    pos_num = 0
    pos_den = 0
    neu_num = 0
    neu_den = 0
    neg_num = 0
    neg_den = 0
    for row in rows:
        total_mention_count += _summary_metric_total_count(
            row,
            "brand_mention_total_count",
        )
        top10 = _summary_metric(row, "brand_top10_mention_rate")
        top10_num += int(top10.get("numerator") or 0)
        top10_den += int(top10.get("denominator") or 0)
        pos_metric = _summary_metric(row, "positive_rate")
        pos_num += int(pos_metric.get("numerator") or 0)
        pos_den += int(pos_metric.get("denominator") or 0)
        neu_metric = _summary_metric(row, "neutral_rate")
        neu_num += int(neu_metric.get("numerator") or 0)
        neu_den += int(neu_metric.get("denominator") or 0)
        neg_metric = _summary_metric(row, "negative_rate")
        neg_num += int(neg_metric.get("numerator") or 0)
        neg_den += int(neg_metric.get("denominator") or 0)

    return {
        "brand_mention_total_count": total_mention_count or None,
        "brand_top10_mention_rate": _decimal_str(
            compute_rate(top10_num, top10_den),
            quant=Decimal("0.0001"),
        )
        if top10_den > 0
        else None,
        "positive_rate": _decimal_str(compute_rate(pos_num, pos_den), quant=Decimal("0.0001"))
        if pos_den > 0
        else None,
        "neutral_rate": _decimal_str(compute_rate(neu_num, neu_den), quant=Decimal("0.0001"))
        if neu_den > 0
        else None,
        "negative_rate": _decimal_str(compute_rate(neg_num, neg_den), quant=Decimal("0.0001"))
        if neg_den > 0
        else None,
    }


def _aggregate_analysis_summary(rows: list[PlatformAnalysis]) -> dict[str, Any] | None:
    if not rows:
        return None

    valid = sum(row.valid_answer_count for row in rows)
    mentions = sum(row.brand_mention_count for row in rows)
    first = sum(row.brand_first_count for row in rows)
    top1 = sum(
        _summary_metric_count(row, "brand_top1_mention_rate") or row.brand_first_count
        for row in rows
    )
    top3 = sum(_summary_metric_count(row, "brand_top3_mention_rate") for row in rows)
    top10 = sum(_summary_metric_count(row, "brand_top10_mention_rate") for row in rows)
    extended = _aggregate_extended_from_analysis(rows)
    if valid > 0:
        completeness = sum(
            row.data_completeness_rate * row.valid_answer_count for row in rows
        ) / Decimal(valid)
    else:
        completeness = Decimal("0")

    # Task 6：池化两个样本池计数；旧版 v1 快照缺少这两个字段时按 0 兜底，
    # 不使用 valid 伪造自然分母（brief Step 2：缺失即视为旧口径，禁止顶替）。
    brand_metric_count = sum(
        _summary_metric_int(row, "brand_metric_answer_count") for row in rows
    )
    excluded_brand_count = sum(
        _summary_metric_int(row, "excluded_brand_answer_count") for row in rows
    )

    return {
        "scope": "all",
        "valid_answer_count": valid,
        # Task 6：暴露池化后的样本池计数，保持 valid = brand_metric + excluded 不变式
        "brand_metric_answer_count": brand_metric_count,
        "excluded_brand_answer_count": excluded_brand_count,
        "brand_mention_count": mentions,
        "brand_mention_rate": _decimal_str(compute_rate(mentions, valid)),
        "brand_first_count": first,
        "brand_first_rate": _decimal_str(compute_rate(first, valid)),
        "brand_top1_mention_count": top1,
        "brand_top1_mention_rate": _decimal_str(compute_rate(top1, valid)),
        "brand_top3_mention_count": top3,
        "brand_top3_mention_rate": _decimal_str(compute_rate(top3, valid)),
        "brand_top10_mention_count": top10,
        "brand_top10_mention_rate": extended.get("brand_top10_mention_rate")
        or _decimal_str(compute_rate(top10, valid)),
        "data_completeness_rate": _decimal_str(
            completeness.quantize(Decimal("0.0001"))
        ),
        "brand_mention_total_count": extended.get("brand_mention_total_count"),
        "positive_rate": extended.get("positive_rate"),
        "neutral_rate": extended.get("neutral_rate"),
        "negative_rate": extended.get("negative_rate"),
        "metrics": [],
    }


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
    """构建项目看板：总体汇总 + 分平台采集/分析指标。"""
    require_active_project(db, project_id)

    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
    else:
        run = _select_latest_run(db, project_id)

    if run is None:
        return {
            "project_id": project_id,
            "latest_run": None,
            "summary": None,
            "platforms": [],
        }

    platform_codes = list(run.platform_codes or [])
    catalog = _load_platform_catalog(db, platform_codes)
    collection_stats = _load_collection_stats(db, run.id)

    analysis_rows = list(
        db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run.id,
                PlatformAnalysis.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    analysis_by_code = {row.platform_code: row for row in analysis_rows}

    snapshots = list(
        db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run.id,
                MetricSnapshot.is_deleted.is_(False),
                MetricSnapshot.prompt_id.is_(None),
                MetricSnapshot.brand_id.is_(None),
            )
        )
        .scalars()
        .all()
    )
    snapshots_by_platform: dict[str, list[MetricSnapshot]] = {}
    for row in snapshots:
        if not row.platform_code:
            continue
        snapshots_by_platform.setdefault(row.platform_code, []).append(row)

    summary = _aggregate_analysis_summary(analysis_rows)
    if summary is not None:
        summary["metrics"] = _aggregate_metric_snapshots(snapshots)

    platforms: list[dict[str, Any]] = []
    ordered_codes = platform_codes or sorted(
        set(collection_stats) | set(analysis_by_code)
    )
    for code in ordered_codes:
        analysis_row = analysis_by_code.get(code)
        platform_snapshots = snapshots_by_platform.get(code, [])
        platforms.append(
            {
                "platform_code": code,
                "platform_name": catalog.get(code, code),
                "collection": collection_stats.get(
                    code,
                    {
                        "total_tasks": 0,
                        "succeeded_tasks": 0,
                        "failed_tasks": 0,
                        "cancelled_tasks": 0,
                    },
                ),
                "analysis": _platform_analysis_payload(analysis_row)
                if analysis_row is not None
                else None,
                "metrics": [
                    _metric_snapshot_payload(item) for item in platform_snapshots
                ],
            }
        )

    return {
        "project_id": project_id,
        "latest_run": _run_summary(run),
        "summary": summary,
        "platforms": platforms,
    }


def _normalize_platform_codes(platform_codes: list[str] | None) -> list[str] | None:
    if not platform_codes:
        return None
    return list(dict.fromkeys(code.strip() for code in platform_codes if code.strip()))


def _resolve_platform_codes(
    run: MonitorRun,
    platform_codes: list[str] | None,
) -> list[str]:
    if platform_codes:
        return platform_codes
    return list(run.platform_codes or [])


def _load_target_brand(db: Session, project_id: int) -> Brand | None:
    return db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalar_one_or_none()


def _load_platform_comprehensive_ranks(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    brand_id: int | None,
    platform_codes: list[str],
) -> dict[str, int]:
    """读取目标品牌在各平台的单平台综合名次快照：platform_code -> comprehensive_rank。

    复用 Task 4 写入的 ``brand_comprehensive_rank`` 单平台快照
    （``metric_value`` 为整数名次），不在 overview 内重新实现排名算法。
    仅消费 ``prompt_id`` 为 NULL 的 run/平台级规范快照（与报告渲染同口径，避免 prompt 级
    或脏数据行覆盖平台名次）；无 target brand、无快照或快照非正整数名次时返回空映射，
    由调用方缺失键即视为 null。
    """
    if brand_id is None or not platform_codes:
        return {}
    rows = (
        db.execute(
            select(MetricSnapshot.platform_code, MetricSnapshot.metric_value).where(
                MetricSnapshot.project_id == project_id,
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.platform_code.in_(platform_codes),
                MetricSnapshot.brand_id == brand_id,
                MetricSnapshot.prompt_id.is_(None),
                MetricSnapshot.is_deleted.is_(False),
            )
        )
        .all()
    )
    result: dict[str, int] = {}
    for platform_code, metric_value in rows:
        if platform_code is None or metric_value is None:
            continue
        # 综合名次为正整数序数：拒绝小数（如 3.9）、0、负数等损坏值，缺值即视为 null。
        if metric_value != metric_value.to_integral_value() or int(metric_value) < 1:
            continue
        result[platform_code] = int(metric_value)
    return result


def _extract_extended_kpis_from_competitor_data(
    competitor_data: dict[str, Any],
) -> dict[str, Any]:
    """扩展 KPI 与竞品分析服务保持一致，避免跨平台 SOV 被错误加权平均。"""
    if not competitor_data.get("has_analysis_data"):
        return {
            "average_rank": None,
            "share_of_voice": None,
            "brand_mention_total_count": None,
            "rank_score": None,
            "rank_observation_count": 0,
            "rank_coverage_rate": None,
            "comprehensive_rank": None,
        }
    kpis = competitor_data.get("kpis") or {}
    mention_count = kpis.get("mention_count")
    return {
        "average_rank": kpis.get("average_rank"),
        "share_of_voice": kpis.get("share_of_voice"),
        "brand_mention_total_count": mention_count,
        "rank_score": kpis.get("rank_score"),
        "rank_observation_count": kpis.get("rank_observation_count") or 0,
        "rank_coverage_rate": kpis.get("rank_coverage_rate"),
        # 目标品牌综合名次：直接读取竞品分析结果，避免在此重新排名。
        "comprehensive_rank": kpis.get("comprehensive_rank"),
    }


def _load_overview_answers(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
    conditions: list[Any] = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)
    return list(
        db.execute(
            select(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(*conditions)
            .options(
                selectinload(Answer.brand_results),
                selectinload(Answer.provider_brand_rankings),
                selectinload(Answer.task),
            )
            .order_by(Answer.id)
        )
        .scalars()
        .all()
    )


def _answer_input_from_row(
    answer: Answer, *, collection_source: str = "official"
) -> AnswerInput:
    task_status = answer.task.status if answer.task is not None else "failed"
    # Task 5：严格读取 QueryTask.request_json.contains_brand 快照
    request_json = answer.task.request_json if answer.task is not None else None
    contains_brand = read_contains_brand_snapshot(request_json)
    return AnswerInput(
        answer_id=answer.id,
        prompt_id=answer.prompt_id,
        platform_code=answer.platform_code,
        task_status=task_status,
        normalized_text=answer.normalized_text or answer.raw_text or "",
        contains_brand=contains_brand,
        brand_mentions=build_brand_mentions(answer, collection_source=collection_source),
        rank_source=rank_source_for(collection_source),
    )


def _summary_from_filtered_answers(
    answers: list[Answer],
    *,
    target_brand_id: int,
    brand_ids: tuple[int, ...] | None = None,
    collection_source: str = "official",
) -> dict[str, Any] | None:
    # Task 6 Step 4：复用 scopes.py 的官方样本池助手，不在 Dashboard 层复制过滤规则。
    # - all_valid：全量有效回答，用于 valid_answer_count 与情感率（与 compute_platform_metrics 同口径）
    # - organic_inputs：自然样本池，用于一切品牌可见度类指标（与快照路径同口径）
    answer_inputs = [
        _answer_input_from_row(answer, collection_source=collection_source)
        for answer in answers
    ]
    all_valid = filter_valid_answers(answer_inputs)
    organic_inputs = filter_organic_brand_answers(answer_inputs)
    visibility = compute_brand_visibility(
        organic_inputs,
        target_brand_id=target_brand_id,
    )
    top1 = compute_brand_rank_rate(
        organic_inputs,
        target_brand_id=target_brand_id,
        max_rank=1,
    )
    top3 = compute_brand_rank_rate(
        organic_inputs,
        target_brand_id=target_brand_id,
        max_rank=3,
    )
    top10 = compute_brand_rank_rate(
        organic_inputs,
        target_brand_id=target_brand_id,
        max_rank=10,
    )
    if visibility.denominator == 0:
        return None

    resolved_brand_ids = brand_ids or _collect_brand_ids(
        organic_inputs,
        seed_ids=(target_brand_id,),
    )
    sov = compute_share_of_voice(organic_inputs, brand_ids=resolved_brand_ids).get(
        target_brand_id
    )
    # 情感率继续基于全量有效回答（compute_platform_metrics 的 sentiment_answers=all_valid 同口径）
    sentiment_rates = compute_sentiment_rates(answer_inputs, target_brand_id)
    average_rank = compute_average_mention_rank(organic_inputs, target_brand_id)
    rank_metric = compute_rank_competitiveness(
        organic_inputs,
        target_brand_id,
        decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
    )

    # Task 6：3 计数不变式 valid = brand_metric + excluded；
    # visibility.denominator 即自然样本池大小，与 brand_metric_answer_count 一致。
    valid_count = len(all_valid)
    brand_metric_count = len(organic_inputs)
    excluded_count = valid_count - brand_metric_count

    return {
        "scope": "all",
        "valid_answer_count": valid_count,
        "brand_metric_answer_count": brand_metric_count,
        "excluded_brand_answer_count": excluded_count,
        "brand_mention_count": visibility.numerator,
        "brand_mention_rate": _decimal_str(visibility.rate),
        "brand_top1_mention_count": top1.numerator,
        "brand_top1_mention_rate": _decimal_str(top1.rate),
        "brand_top3_mention_count": top3.numerator,
        "brand_top3_mention_rate": _decimal_str(top3.rate),
        "brand_top10_mention_count": top10.numerator,
        "brand_top10_mention_rate": _decimal_str(top10.rate),
        "average_rank": _decimal_str(average_rank, quant=Decimal("0.1"))
        if average_rank is not None
        else None,
        "share_of_voice": _decimal_str(sov, quant=Decimal("0.0001")),
        "brand_mention_total_count": compute_brand_mention_count(
            organic_inputs,
            target_brand_id,
        ),
        "positive_rate": _decimal_str(sentiment_rates["positive_rate"].rate),
        "neutral_rate": _decimal_str(sentiment_rates["neutral_rate"].rate),
        "negative_rate": _decimal_str(sentiment_rates["negative_rate"].rate),
        "rank_score": _decimal_str(rank_metric.score, quant=Decimal("0.000001")),
        "rank_observation_count": rank_metric.observation_count,
        "rank_coverage_rate": _decimal_str(
            rank_metric.coverage_rate,
            quant=Decimal("0.0001"),
        ),
    }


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
    }


def _summary_to_kpis_payload(
    summary: dict[str, Any] | None,
    *,
    extended: dict[str, Any],
) -> dict[str, Any]:
    if summary is None:
        return _empty_kpis_payload()
    return {
        "brand_mention_rate": summary.get("brand_mention_rate"),
        "brand_top1_mention_rate": summary.get("brand_top1_mention_rate"),
        "brand_top3_mention_rate": summary.get("brand_top3_mention_rate"),
        "brand_top10_mention_rate": summary.get("brand_top10_mention_rate")
        or extended.get("brand_top10_mention_rate"),
        "valid_answer_count": summary.get("valid_answer_count"),
        # Task 6：从 summary 直接映射两个样本池计数（快照读取 + 重算两条路径都已写入）
        "brand_metric_answer_count": summary.get("brand_metric_answer_count"),
        "excluded_brand_answer_count": summary.get("excluded_brand_answer_count"),
        "brand_mention_count": summary.get("brand_mention_count"),
        "average_rank": summary.get("average_rank") or extended.get("average_rank"),
        "share_of_voice": summary.get("share_of_voice") or extended.get("share_of_voice"),
        "brand_mention_total_count": extended.get("brand_mention_total_count")
        or summary.get("brand_mention_total_count"),
        "positive_rate": summary.get("positive_rate") or extended.get("positive_rate"),
        "neutral_rate": summary.get("neutral_rate") or extended.get("neutral_rate"),
        "negative_rate": summary.get("negative_rate") or extended.get("negative_rate"),
        # rank_score 显式用 is not None 选择，避免合法值 "0.000000" 被回退覆盖
        "rank_score": summary["rank_score"]
        if summary.get("rank_score") is not None
        else extended.get("rank_score"),
        "rank_observation_count": summary.get("rank_observation_count")
        if summary.get("rank_observation_count") is not None
        else extended.get("rank_observation_count", 0),
        "rank_coverage_rate": summary.get("rank_coverage_rate")
        if summary.get("rank_coverage_rate") is not None
        else extended.get("rank_coverage_rate"),
        # comprehensive_rank 仅来源于竞品分析目标品牌 KPI，不在此重新排名。
        "comprehensive_rank": extended.get("comprehensive_rank"),
    }


def _empty_competitor_preview() -> dict[str, Any]:
    return {
        "boards": {
            "mention_rate": [],
            "average_rank": [],
            "rank_competitiveness": [],
            "mention_count": [],
        }
    }


def _competitor_preview_payload(
    competitor_data: dict[str, Any],
) -> dict[str, Any]:
    boards = competitor_data.get("boards") or {}
    return {
        "boards": {
            "mention_rate": list(boards.get("mention_rate") or []),
            "average_rank": list(boards.get("average_rank") or []),
            "rank_competitiveness": list(boards.get("rank_competitiveness") or [])[:5],
            "mention_count": list(boards.get("mention_count") or []),
        }
    }


def _source_preview_payload(source_data: dict[str, Any]) -> dict[str, Any]:
    sites = source_data.get("sites") or {}
    return {
        "items": list(sites.get("items") or []),
        "total": int(sites.get("total") or 0),
    }


def _recent_questions_preview_payload(
    conversation_data: dict[str, Any],
) -> dict[str, Any]:
    return {
        "items": list(conversation_data.get("items") or []),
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
) -> dict[str, Any]:
    """构建数据大盘首屏：KPI、平台表现与竞品/信源/问题预览。"""
    from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
    from app.geo_monitoring.services import conversations as conversations_service
    from app.geo_monitoring.services import source_analysis as source_analysis_service

    require_active_project(db, project_id)
    platform_codes = _normalize_platform_codes(platform_codes)

    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
    else:
        run = _select_latest_run(db, project_id)

    if run is None:
        return _empty_overview_payload(project_id)

    selected_codes = _resolve_platform_codes(run, platform_codes)
    catalog = _load_platform_catalog(db, selected_codes)
    collection_stats = _load_collection_stats(db, run.id)

    analysis_conditions = [
        PlatformAnalysis.run_id == run.id,
        PlatformAnalysis.is_deleted.is_(False),
    ]
    if platform_codes:
        analysis_conditions.append(PlatformAnalysis.platform_code.in_(platform_codes))
    analysis_rows = list(
        db.execute(select(PlatformAnalysis).where(*analysis_conditions))
        .scalars()
        .all()
    )
    analysis_by_code = {row.platform_code: row for row in analysis_rows}

    competitor_data = competitor_analysis_service.get_competitor_analysis(
        db,
        project_id,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        brand_scope="top5",
    )

    use_time_filter = start_at is not None or end_at is not None
    target_brand = _load_target_brand(db, project_id)
    if use_time_filter and target_brand is not None:
        filtered_answers = _load_overview_answers(
            db,
            run_id=run.id,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
        )
        summary = _summary_from_filtered_answers(
            filtered_answers,
            target_brand_id=target_brand.id,
            collection_source=run.collection_source,
        )
    else:
        summary = _aggregate_analysis_summary(analysis_rows)

    extended = _extract_extended_kpis_from_competitor_data(competitor_data)
    kpis = _summary_to_kpis_payload(summary, extended=extended)

    ordered_codes = selected_codes or sorted(
        set(collection_stats) | set(analysis_by_code)
    )
    comprehensive_rank_by_code = _load_platform_comprehensive_ranks(
        db,
        project_id=project_id,
        run_id=run.id,
        brand_id=target_brand.id if target_brand is not None else None,
        platform_codes=list(ordered_codes),
    )
    platforms: list[dict[str, Any]] = []
    for code in ordered_codes:
        analysis_row = analysis_by_code.get(code)
        platforms.append(
            {
                "platform_code": code,
                "platform_name": catalog.get(code, code),
                "analysis": _platform_analysis_payload(
                    analysis_row,
                    comprehensive_rank=comprehensive_rank_by_code.get(code),
                )
                if analysis_row is not None
                else None,
            }
        )

    source_data = source_analysis_service.get_source_analysis(
        db,
        project_id,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        page=1,
        page_size=_OVERVIEW_SOURCE_PREVIEW_LIMIT,
    )
    conversation_data = conversations_service.list_conversation_questions(
        db,
        project_id,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        page=1,
        page_size=_OVERVIEW_RECENT_QUESTIONS_LIMIT,
    )

    return {
        "project_id": project_id,
        "run_id": run.id,
        "kpis": kpis,
        "platforms": platforms,
        "competitor_preview": _competitor_preview_payload(
            competitor_data,
        ),
        "source_preview": _source_preview_payload(source_data),
        "recent_questions": _recent_questions_preview_payload(conversation_data),
    }
