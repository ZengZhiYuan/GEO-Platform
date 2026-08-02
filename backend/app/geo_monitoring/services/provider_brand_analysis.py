"""模力指数第三方品牌排名页面级聚合服务。

直接基于 geo_answer_provider_brand_ranking 聚合，覆盖 allRankings 中的未知品牌
（brand_id 可空），average_rank / TopN 均从原始 effective_rank 计算。仅
collection_source=molizhishu 的运行存在结构化排名；其它来源返回 rank_source=local
与空列表。

两个服务入口均先调用 ``require_active_project`` 做租户归属校验，避免跨租户读取。
榜单聚合采用两层去重直方图：先按 (answer_id, brand_id 或 normalized_brand_name) 取
``MIN(effective_rank)`` 去重，再按 (brand_id 或 normalized_brand_name, effective_rank)
统计频次；查询仅 SELECT 标量列，不加载 ORM 对象、不调用 DB 指数函数。综合排名与指数
排名价值复用 Task 1 的 ``compute_comprehensive_brand_ranks`` 纯 Python Decimal 计算。
趋势按 Run 一次 GROUP BY 查询避免 N+1，并按同一 ``prompt_set_version`` 锚定，避免跨
版本混合比较。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ComprehensiveBrandRank,
    ProviderRankHistogram,
    compute_comprehensive_brand_ranks,
)
from app.geo_monitoring.analysis.provider_rankings import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
    normalize_provider_brand_name,
)
from app.geo_monitoring.analysis.scopes import ProviderAnswerScope
from app.geo_monitoring.models import (
    Answer,
    AnswerProviderBrandRanking,
    Brand,
    MonitorRun,
    QueryTask,
)
from app.geo_monitoring.services.dashboard import _ANALYZED, _RUN_TERMINAL
from app.geo_monitoring.observation_models import ObservationBrand, RunBrandScope
from app.geo_monitoring.services.brand_ranking_engine import build_comprehensive_ranking
from app.geo_monitoring.services.observation_readers import resolve_reader_scope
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
_RANK_QUANT = Decimal("0.1")
_SCORE_QUANT = Decimal("0.000001")


def _decimal_str(value: Decimal | None, *, quant: Decimal = _RATE_QUANT) -> str | None:
    if value is None:
        return None
    return str(value.quantize(quant, rounding=ROUND_HALF_UP))


def _rate_str(numerator: int, denominator: int) -> str | None:
    if denominator == 0:
        return None
    return _decimal_str(Decimal(numerator) / Decimal(denominator))


def _validate_time_range(start_at: datetime | None, end_at: datetime | None) -> None:
    if start_at is not None and end_at is not None and start_at > end_at:
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")


def _resolve_run(db: Session, project_id: int, *, run_id: int | None) -> MonitorRun | None:
    """解析目标 run：显式 run_id 校验归属；缺省取最新 molizhishu 运行。

    本服务面向模力指数第三方排名，缺省 run 必须限定 collection_source=molizhishu，
    否则项目最新 Run 为官方采集时会错误返回 rank_source=local 与空序列。
    """
    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
        return run
    return _select_latest_molizhishu_run(db, project_id)


def _select_latest_molizhishu_run(db: Session, project_id: int) -> MonitorRun | None:
    """最新模力指数运行（优先已分析，其次终态），与 _select_latest_run 口径一致但限定 molizhishu。"""
    analyzed = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.collection_source == RANK_SOURCE_MOLIZHISHU,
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
            MonitorRun.collection_source == RANK_SOURCE_MOLIZHISHU,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(_RUN_TERMINAL),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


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


def _valid_answer_scope_conditions(
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    answer_scope: ProviderAnswerScope,
    prompt_ids: Collection[int] | None = None,
) -> list[Any]:
    """有效回答作用域条件（仅 Answer + QueryTask，不含排名表）。

    与 ``analysis.metrics.is_valid_answer`` 同口径：
    - ``QueryTask.run_id`` 限定为单 Run 或 ``run_ids``
    - ``QueryTask.is_deleted is False``
    - ``QueryTask.status == "success"``
    - ``Answer.is_deleted is False``
    - 文本非空（``normalized_text`` 非空 OR ``raw_text`` 非空），等价于
      ``bool(normalize_metric_text(answer.normalized_text))`` 在 SQL 侧的可表达近似。
    - 平台 / 时间过滤同 ``_base_conditions``。

    用于 ``_count_valid_answers`` 分母统计，并被 ``_base_conditions`` 复用到直方图查询，
    保证 observation_count 也只在有效回答上统计。

    ``answer_scope`` 为必填（无默认值），调用方必须显式选择：

    - ``ProviderAnswerScope.ALL_VALID``：Provider 原始排名语义——全部有效回答；
    - ``ProviderAnswerScope.ORGANIC_BRAND``：业务综合排名语义——在 ``contains_brand``
      快照上追加 ``request_json["contains_brand"].as_boolean() == False`` 过滤，
      排除品牌导向问题，仅保留自然样本池。

    ``prompt_ids``（Task 2）：可选 Prompt 作用域，非空时按
    ``QueryTask.prompt_id IN (...)`` 进一步收窄，仅统计选定 Prompt 的回答——用于
    业务综合排名按 Prompt 维度切片聚合（``aggregate_all_rankings_mentioned_brands``）。
    缺省 ``None`` 保留全部 Prompt（与 Provider 原始排名榜口径一致）。

    SQLAlchemy JSON 类型 ``[key].as_boolean()`` 在 Postgres(JSONB) / SQLite(JSON)
    双方言下均能编译（PG: ``CAST((data ->> key) AS BOOLEAN)``；
    SQLite: ``JSON_EXTRACT(data, '$.key') = 0``）。缺失字段在两种方言下都解析为
    NULL，``NULL == False`` 比较结果为 false，即等价于“必须存在且 == false”。
    与 Task 6 ``calculation_version`` 路径取值的 ``.as_integer()`` 是同一兼容方案。
    """
    resolved = _normalize_run_ids(run_id=run_id, run_ids=run_ids)
    conditions: list[Any] = [
        QueryTask.run_id.in_(resolved),
        QueryTask.is_deleted.is_(False),
        QueryTask.status == "success",
        Answer.is_deleted.is_(False),
        or_(
            Answer.normalized_text.is_not(None) & (Answer.normalized_text != ""),
            Answer.raw_text != "",
        ),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)
    if prompt_ids:
        conditions.append(QueryTask.prompt_id.in_(tuple(prompt_ids)))
    if answer_scope is ProviderAnswerScope.ORGANIC_BRAND:
        # 自然样本池：排除品牌导向问题（contains_brand == False）。
        # ``as_boolean()`` 兼容 SQLite(JSON) / Postgres(JSONB)；缺失字段为 NULL，
        # NULL == False 在两种方言下都为 false，即“必须存在且 == False”。
        conditions.append(
            QueryTask.request_json["contains_brand"].as_boolean() == False  # noqa: E712
        )
    return conditions


def _base_conditions(
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    answer_scope: ProviderAnswerScope,
    prompt_ids: Collection[int] | None = None,
) -> list[Any]:
    """运行 / 平台 / 时间基础过滤（不含品牌过滤，用于直方图聚合）。

    在 ``_valid_answer_scope_conditions``（task success + 文本非空 + 平台/时间 +
    ``answer_scope`` 样本池口径）之上追加排名表 ``is_deleted`` 过滤；直方图查询本身通过
    ``_ranking_joins`` 关联 Answer+QueryTask，故 validity 条件被同步应用到
    observation_count。``answer_scope`` 与 ``prompt_ids`` 透传给
    ``_valid_answer_scope_conditions``，保证 denominator 与 histogram 共用同一作用域。
    """
    return [
        *_valid_answer_scope_conditions(
            run_id=run_id,
            run_ids=run_ids,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
            answer_scope=answer_scope,
            prompt_ids=prompt_ids,
        ),
        AnswerProviderBrandRanking.is_deleted.is_(False),
    ]


def _ranking_joins(stmt):
    return stmt.join(
        Answer, Answer.id == AnswerProviderBrandRanking.answer_id
    ).join(QueryTask, QueryTask.id == Answer.task_id)


def _quantized_average(rank_sum: int, ranked_count: int) -> Decimal | None:
    if not ranked_count:
        return None
    return (Decimal(rank_sum) / Decimal(ranked_count)).quantize(
        _RANK_QUANT, rounding=ROUND_HALF_UP
    )


def _count_query_tasks_missing_brand_snapshot(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    prompt_ids: Collection[int] | None = None,
) -> int:
    """统计作用域内 *缺少有效 contains_brand 快照* 的 QueryTask 数（Task 9 review fix）。

    用于 ``ORGANIC_BRAND`` 业务综合排名路径的前置预检：当部分任务的
    ``request_json.contains_brand`` 快照缺失或不是严格 bool 时，SQL 过滤
    ``.as_boolean() == False`` 会把这些样本 *静默* 排除出自然样本池，
    导致 denominator 缩小但调用方无感。本预检在 SQL 过滤之前显式报错，
    要求先执行历史修复（见 ``scopes.read_contains_brand_snapshot`` 同口径）。

    作用域口径：与 ``_valid_answer_scope_conditions`` 同 run_id / platform_codes /
    start_at / end_at 过滤，但 **不含 Answer 有效性过滤**（task success + 文本非空）。
    平台 / 时间过滤在 Answer 侧，故通过 ``QueryTask → Answer`` join 复用；
    按 ``QueryTask.id`` 去重，避免一个 task 在多个 answer 下被重复计数（平台/时间
    过滤可能让同一 task 的部分 answer 命中过滤区间，但缺失快照的判定属于 task 本身，
    应只计一次）。

    ``prompt_ids``（Task 2）：可选 Prompt 作用域，非空时只校验选定 Prompt 的 task。
    避免未选 Prompt 的坏历史 contains_brand 快照阻断当前查询——缺失快照预检应当与
    业务排名查询使用同一 Prompt 子集口径。

    "缺少有效快照" 的定义（与 ``scopes.read_contains_brand_snapshot`` 严格校验一致）：
    - ``request_json`` IS NULL，或
    - ``request_json["contains_brand"]`` IS NULL（缺失键 / null json / 显式 null 值），或
    - ``request_json["contains_brand"].as_boolean()`` NOT IN (True, False)
      （非严格 bool：字符串 / 整数等脏数据，避免 ``"true"`` / ``1`` 之类被 ``bool()``
      宽松归一化导致的口径漂移）。

    SQLAlchemy JSON ``[key].as_boolean()`` 在 SQLite 渲染为
    ``JSON_EXTRACT(data, '$.key')``（PG: ``CAST((data ->> key) AS BOOLEAN)``），
    缺失键 / null json / null 值均解析为 SQL NULL；``NOT IN (1, 0)`` 兜底非 bool 脏数据。
    """
    resolved_run_ids = _normalize_run_ids(run_id=run_id, run_ids=run_ids)
    missing = (
        select(QueryTask.id)
        .join(Answer, Answer.task_id == QueryTask.id)
        .where(
            QueryTask.run_id.in_(resolved_run_ids),
            QueryTask.is_deleted.is_(False),
            Answer.is_deleted.is_(False),
        )
        .distinct()
    )
    if platform_codes:
        missing = missing.where(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        missing = missing.where(Answer.collected_at >= start_at)
    if end_at is not None:
        missing = missing.where(Answer.collected_at <= end_at)
    if prompt_ids:
        missing = missing.where(QueryTask.prompt_id.in_(tuple(prompt_ids)))
    missing = missing.where(
        or_(
            QueryTask.request_json.is_(None),
            QueryTask.request_json["contains_brand"].as_boolean().is_(None),
            QueryTask.request_json["contains_brand"]
            .as_boolean()
            .notin_([True, False]),
        )
    )
    return int(
        db.scalar(select(func.count()).select_from(missing.subquery())) or 0
    )


def _count_valid_answers(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    answer_scope: ProviderAnswerScope,
    prompt_ids: Collection[int] | None = None,
) -> int:
    """有效回答分母 N：与 ``is_valid_answer`` 同口径，在 Answer+QueryTask 上独立统计。

    不关联 ``AnswerProviderBrandRanking``，避免分母退化为「有排名行的回答数」。
    task_status==success + 文本非空 + 平台/时间过滤由 ``_valid_answer_scope_conditions``
    提供，``answer_scope`` 与 ``prompt_ids`` 同步透传，保证分母与直方图使用同一样本池
    口径（Task 9：业务综合排名仅在自然样本池上算分母；Task 2：按 Prompt 子集切片）。
    """
    return (
        db.scalar(
            select(func.count(func.distinct(Answer.id)))
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                *_valid_answer_scope_conditions(
                    run_id=run_id,
                    run_ids=run_ids,
                    platform_codes=platform_codes,
                    start_at=start_at,
                    end_at=end_at,
                    answer_scope=answer_scope,
                    prompt_ids=prompt_ids,
                )
            )
        )
        or 0
    )


def _load_configured_brand_profiles(
    db: Session, *, project_id: int
) -> tuple[BrandProfile, ...]:
    """加载项目下 active 配置品牌（target + competitor），转换为 BrandProfile。

    与 competitor_analysis 服务保持同一来源（project brand config），用于
    compute_comprehensive_brand_ranks 的零分桶补齐与 target 标记。
    """
    rows = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.brand_type.in_(("target", "competitor")),
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
        )
        .scalars()
        .all()
    )
    return tuple(
        BrandProfile(
            brand_id=brand.id,
            brand_name=brand.brand_name,
            category=brand.brand_type,
        )
        for brand in rows
    )


def _query_configured_brand_histogram(
    db: Session,
    *,
    base_conditions: list[Any],
    rank_column=AnswerProviderBrandRanking.effective_rank,
    extra_conditions: tuple[Any, ...] = (),
) -> tuple[list[ProviderRankHistogram], dict[int, str]]:
    """配置品牌去重直方图：先按 (answer_id, brand_id) 取 min(rank_column)，
    再按 (brand_id, rank_value) 统计频次。

    ``rank_column``（Task 2）：选择参与去重 / 分组 / DTO 构造的排名列。缺省
    ``effective_rank``（Provider 原始排名榜口径，``/provider-brand-rankings``）；
    严格 allRankings 聚合（``aggregate_all_rankings_mentioned_brands``）传入
    ``AnswerProviderBrandRanking.all_rank``。子查询统一用
    ``func.min(rank_column).label("rank_value")`` 产出列，后续 group-by 与 DTO 构造
    均基于 ``rank_value``，与具体列解耦。

    ``extra_conditions``（Task 2）：附加 where 条件元组（在 ``brand_id.is_not(None)`` /
    ``rank_column.is_not(None)`` / ``base_conditions`` 之外）。严格 allRankings 聚合
    传入 ``(AnswerProviderBrandRanking.in_all_rankings.is_(True),)``，确保只统计真正
    出现在 allRankings 中的品牌事实；缺省空元组保持 Provider 原始排名榜语义不变。

    Returns:
        histograms: 每个 (brand_id, rank_value) 频次的 ProviderRankHistogram 行。
        observed_keys: brand_id -> 观察到的 normalized_brand_name（用于 brand_key 与
            provider_brand_name 富化，保留历史 API 输出口径）。来自独立按 brand_id 的
            标量聚合（``MAX(normalized_brand_name)`` over 全部 dedup 行），与直方图分组
            解耦，保证同一 brand_id 即使存在多个不同 rank_value 分组也得到唯一确定值。
    """
    dedup = (
        _ranking_joins(
            select(
                AnswerProviderBrandRanking.answer_id.label("answer_id"),
                AnswerProviderBrandRanking.brand_id.label("brand_id"),
                func.min(rank_column).label("rank_value"),
                func.min(AnswerProviderBrandRanking.normalized_brand_name).label(
                    "normalized_brand_name"
                ),
            )
        )
        .where(
            AnswerProviderBrandRanking.brand_id.is_not(None),
            rank_column.is_not(None),
            *extra_conditions,
            *base_conditions,
        )
        .group_by(
            AnswerProviderBrandRanking.answer_id,
            AnswerProviderBrandRanking.brand_id,
        )
    ).subquery()

    rows = db.execute(
        select(
            dedup.c.brand_id.label("brand_id"),
            dedup.c.rank_value.label("rank_value"),
            func.count().label("observation_count"),
            func.max(dedup.c.normalized_brand_name).label("normalized_brand_name"),
        )
        .select_from(dedup)
        .group_by(
            dedup.c.brand_id,
            dedup.c.rank_value,
        )
    ).all()

    histograms: list[ProviderRankHistogram] = []
    for row in rows:
        normalized_name = row.normalized_brand_name or ""
        histograms.append(
            ProviderRankHistogram(
                brand_id=row.brand_id,
                brand_key=normalized_name,
                brand_name=normalized_name,
                effective_rank=int(row.rank_value),
                observation_count=int(row.observation_count or 0),
                is_target=False,
            )
        )

    # observed_keys 单独按 brand_id 聚合 MAX(normalized_brand_name)，与直方图分组行无关，
    # 保证 DB 行序无关的确定性（一个 brand_id 对应唯一值）。
    observed_name_rows = db.execute(
        select(
            dedup.c.brand_id.label("brand_id"),
            func.max(dedup.c.normalized_brand_name).label("normalized_brand_name"),
        )
        .select_from(dedup)
        .group_by(dedup.c.brand_id)
    ).all()
    observed_keys: dict[int, str] = {
        row.brand_id: (row.normalized_brand_name or "") for row in observed_name_rows
    }
    return histograms, observed_keys


def _query_unknown_brand_histogram(
    db: Session,
    *,
    base_conditions: list[Any],
    rank_column=AnswerProviderBrandRanking.effective_rank,
    extra_conditions: tuple[Any, ...] = (),
) -> list[ProviderRankHistogram]:
    """未知品牌去重直方图：先按 (answer_id, normalized_brand_name) 取 min(rank_column)，
    再按 (normalized_brand_name, rank_value) 统计频次。

    ``rank_column`` / ``extra_conditions``（Task 2）：与
    ``_query_configured_brand_histogram`` 同口径，默认 ``effective_rank`` + 空附加条件，
    保持 ``/provider-brand-rankings`` 语义不变；严格 allRankings 聚合传入 ``all_rank``
    与 ``in_all_rankings=true``。

    brand_id 为 None；brand_key/brand_name 均使用归一化名称（Task 1 据此填充
    ComprehensiveBrandRank.provider_brand_name）。
    """
    dedup = (
        _ranking_joins(
            select(
                AnswerProviderBrandRanking.answer_id.label("answer_id"),
                AnswerProviderBrandRanking.normalized_brand_name.label(
                    "normalized_brand_name"
                ),
                func.min(rank_column).label("rank_value"),
            )
        )
        .where(
            AnswerProviderBrandRanking.brand_id.is_(None),
            rank_column.is_not(None),
            *extra_conditions,
            *base_conditions,
        )
        .group_by(
            AnswerProviderBrandRanking.answer_id,
            AnswerProviderBrandRanking.normalized_brand_name,
        )
    ).subquery()

    rows = db.execute(
        select(
            dedup.c.normalized_brand_name.label("normalized_brand_name"),
            dedup.c.rank_value.label("rank_value"),
            func.count().label("observation_count"),
        )
        .select_from(dedup)
        .group_by(
            dedup.c.normalized_brand_name,
            dedup.c.rank_value,
        )
    ).all()

    histograms: list[ProviderRankHistogram] = []
    for row in rows:
        normalized_name = row.normalized_brand_name or ""
        histograms.append(
            ProviderRankHistogram(
                brand_id=None,
                brand_key=normalized_name,
                brand_name=normalized_name,
                effective_rank=int(row.rank_value),
                observation_count=int(row.observation_count or 0),
                is_target=False,
            )
        )
    return histograms


def aggregate_all_observed_brand_rankings(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    answer_scope: ProviderAnswerScope,
    decay_factor: Decimal | None = None,
    prompt_ids: Collection[int] | None = None,
) -> list[ComprehensiveBrandRank]:
    """两类去重直方图聚合全部 Provider 品牌，返回排序后的 ComprehensiveBrandRank 列表。

    - 有效回答分母 N 与 ``is_valid_answer`` 同口径：在 Answer+QueryTask 上独立统计
      （task success + 文本非空 + 平台/时间），不依赖 ``AnswerProviderBrandRanking``，
      避免漏算「有效回答但未被排到」的样本。
    - 直方图查询复用同一 ``_base_conditions``，observation_count 同样只在有效回答上统计。
    - 配置品牌种子来自 project brand config，确保未观察的 target/competitor 也有零分桶。
    - 指数排名价值由 Task 1 的 Python Decimal 函数计算，SQL 仅产出直方图。
    - ``decay_factor`` 不显式传入时继续使用当前 ``settings.RANK_COMPETITIVENESS_DECAY_FACTOR``，
      保持实时分析与历史回填口径不变；多平台历史趋势重算历史 Run 时由调用方从该 Run
      整体快照 ``metric_json.decay_factor`` 显式传入，避免历史结果随当前配置漂移。
    - ``answer_scope`` 为必填（Task 9）：业务综合排名调用方传 ``ORGANIC_BRAND``，
      Provider 原始排名榜调用方传 ``ALL_VALID``。SQL 过滤在 ``_base_conditions`` /
      ``_count_valid_answers`` 内部统一注入，denominator 与直方图共用同一作用域。
    - **缺失快照预检（Task 9 review fix）**：仅在 ``ORGANIC_BRAND`` 作用域下，
      在 SQL 过滤之前调用 ``_count_query_tasks_missing_brand_snapshot``。若存在缺失
      ``request_json.contains_brand`` 快照（或非严格 bool）的任务，抛 ``BusinessException``
      （code=422）要求先执行历史修复——避免 SQL 过滤把这些样本 *静默* 排除导致
      denominator 缩小而无信号。``ALL_VALID`` 路径不预检（Provider 原始诊断榜应容忍
      缺失快照，保持诊断语义）。
    - ``run_ids`` 期间路径与单 ``run_id`` wrapper 并存；多 Run 时仍可附带 Answer 时间过滤。
    - ``prompt_ids``（competitor-analysis-prompt-metric Task 1）：可选 Prompt 作用域，
      透传给缺失快照预检、有效回答分母和直方图条件三处（``_count_query_tasks_missing_brand_snapshot``
      / ``_count_valid_answers`` / ``_base_conditions``），非空时按
      ``QueryTask.prompt_id IN (...)`` 仅统计选定 Prompt 的回答并在该子集上重算综合排名。
      缺省 ``None`` 不过滤 Prompt，保留所有既有调用方（Provider 原始榜 ``ALL_VALID``、
      业务综合排名 ``ORGANIC_BRAND``）默认语义不变。
    """
    resolved_run_ids = _normalize_run_ids(run_id=run_id, run_ids=run_ids)
    if not resolved_run_ids:
        return []
    resolved_decay_factor = (
        decay_factor
        if decay_factor is not None
        else settings.RANK_COMPETITIVENESS_DECAY_FACTOR
    )
    if answer_scope is ProviderAnswerScope.ORGANIC_BRAND:
        # 缺失快照预检：SQL 过滤会静默排除缺快照样本，这里在过滤前显式报错，
        # 要求先历史修复。仅 ORGANIC_BRAND（业务路径）触发；ALL_VALID 不预检。
        missing_count = _count_query_tasks_missing_brand_snapshot(
            db,
            run_ids=resolved_run_ids,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
        )
        if missing_count > 0:
            raise BusinessException(
                code=422,
                message=(
                    f"Run {run_id} 存在 {missing_count} 个 QueryTask 缺少 contains_brand "
                    "快照，需先执行历史修复再计算业务自然排名"
                ),
            )
    base = _base_conditions(
        run_ids=resolved_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        answer_scope=answer_scope,
    )
    valid_answer_count = _count_valid_answers(
        db,
        run_ids=resolved_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        answer_scope=answer_scope,
    )
    configured_brands = _load_configured_brand_profiles(db, project_id=project_id)
    configured_hists, observed_keys = _query_configured_brand_histogram(
        db, base_conditions=base
    )
    unknown_hists = _query_unknown_brand_histogram(db, base_conditions=base)

    ranked = compute_comprehensive_brand_ranks(
        tuple(configured_hists) + tuple(unknown_hists),
        valid_answer_count=valid_answer_count,
        configured_brands=configured_brands,
        decay_factor=resolved_decay_factor,
    )
    return _enrich_observed_provider_names(ranked, observed_keys)


def aggregate_all_rankings_mentioned_brands(
    db: Session,
    *,
    project_id: int,
    run_ids: Collection[int],
    prompt_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[list[ComprehensiveBrandRank], int]:
    """严格 allRankings 提及品牌聚合（Task 2）：仅统计出现在 ``allRankings`` 榜单中的
    品牌（``in_all_rankings=true AND all_rank IS NOT NULL``），并按 ``prompt_ids``
    切片到选定 Prompt 子集。

    与 ``aggregate_all_observed_brand_rankings``（Provider 原始排名榜，基于
    ``effective_rank``）的关键区别（spec §8.1 / §8.2 / §8.3）：

    - **作用域**：``ProviderAnswerScope.ORGANIC_BRAND``——排除品牌导向问题
      （``contains_brand=true``），仅在自然样本池上算分母与直方图。
    - **排名列**：固定 ``AnswerProviderBrandRanking.all_rank``，而非 ``effective_rank``；
      附加条件 ``in_all_rankings=true``。绝不读 ``effective_rank`` / ``competitor_rank``
      / ``mention_position`` 单独的榜——「提及」语义就是被模型排进了 allRankings。
    - **独立分母**：``valid_answer_count`` 在 Answer+QueryTask 上独立计数，**不** join
      排名表；一条有效 Answer 即使没有任何 allRankings 行仍计入分母，避免分母退化为
      「被排到的回答数」。
    - **不补零分桶**：``compute_comprehensive_brand_ranks(..., include_unobserved_configured=False)``，
      未观察的配置 target / competitor 不强制出现——提及榜单只展示真正被提及的品牌。
    - **不读 raw_response_json**：整个调用链只依赖结构化排名事实表。

    缺失快照预检与 ``aggregate_all_observed_brand_rankings`` 同口径：若选定范围内存在
    缺失 ``request_json.contains_brand`` 快照（或非严格 bool）的 QueryTask，抛
    ``BusinessException``（code=422）要求先历史修复，避免 SQL 过滤静默排除样本。

    Returns:
        (rows, valid_answer_count)：rows 为按综合排名排序并富化 provider 名称后的
        ``ComprehensiveBrandRank`` 列表；valid_answer_count 为独立统计的有效回答分母。
    """
    resolved_run_ids = _normalize_run_ids(run_ids=run_ids)
    if not resolved_run_ids:
        return [], 0

    missing_count = _count_query_tasks_missing_brand_snapshot(
        db,
        run_ids=resolved_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    if missing_count > 0:
        raise BusinessException(
            code=422,
            message=(
                f"所选范围存在 {missing_count} 个 QueryTask 缺少 contains_brand "
                "快照，需先执行历史修复再计算业务自然排名"
            ),
        )

    base_conditions = _base_conditions(
        run_ids=resolved_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
    )
    valid_answer_count = _count_valid_answers(
        db,
        run_ids=resolved_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
    )
    configured_brands = _load_configured_brand_profiles(
        db,
        project_id=project_id,
    )
    extra_conditions = (
        AnswerProviderBrandRanking.in_all_rankings.is_(True),
    )
    configured_hists, observed_keys = _query_configured_brand_histogram(
        db,
        base_conditions=base_conditions,
        rank_column=AnswerProviderBrandRanking.all_rank,
        extra_conditions=extra_conditions,
    )
    unknown_hists = _query_unknown_brand_histogram(
        db,
        base_conditions=base_conditions,
        rank_column=AnswerProviderBrandRanking.all_rank,
        extra_conditions=extra_conditions,
    )
    rows = compute_comprehensive_brand_ranks(
        tuple(configured_hists) + tuple(unknown_hists),
        valid_answer_count=valid_answer_count,
        configured_brands=configured_brands,
        decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
        include_unobserved_configured=False,
    )
    return _enrich_observed_provider_names(rows, observed_keys), valid_answer_count


def _enrich_observed_provider_names(
    ranked: list[ComprehensiveBrandRank],
    observed_keys: dict[int, str],
) -> list[ComprehensiveBrandRank]:
    """用排名表观察到的 normalized_brand_name 富化配置品牌的 brand_key / provider_brand_name。

    Task 1 对配置品牌强制使用 profile.brand_name 作为 brand_key，并把 provider_brand_name
    置 None；历史 API 输出以排名表 normalized_brand_name 作为 brand_key（与 brand_key
    过滤参数一致），且 provider-brand 榜单语义是展示 provider 侧名称。仅对“有观察”的
    配置品牌覆盖回观察到的归一化名称；未观察者保留 Task 1 口径。不修改任何数值指标。
    """
    enriched: list[ComprehensiveBrandRank] = []
    for row in ranked:
        if (
            row.brand_id is not None
            and row.rank_observation_count > 0
            and row.brand_id in observed_keys
            and observed_keys[row.brand_id]
        ):
            observed_name = observed_keys[row.brand_id]
            enriched.append(
                replace(
                    row,
                    brand_key=observed_name,
                    provider_brand_name=observed_name,
                )
            )
        else:
            enriched.append(row)
    return enriched


def _serialize_ranking_row(
    row: ComprehensiveBrandRank,
    *,
    brand_identity_id: int | None = None,
) -> dict[str, Any]:
    """ComprehensiveBrandRank -> API item dict（字段映射见 plan §Task 2 Step 5）。"""
    return {
        "brand_id": row.brand_id,
        "brand_identity_id": None if row.brand_id is not None else brand_identity_id,
        "provider_brand_name": row.provider_brand_name,
        "brand_name": row.brand_name,
        "brand_key": row.brand_key,
        "is_configured": row.is_configured,
        "is_target": row.is_target,
        "average_rank": _decimal_str(row.average_rank, quant=_RANK_QUANT),
        "rank_score": _decimal_str(row.rank_score, quant=_SCORE_QUANT),
        "rank_observation_count": row.rank_observation_count,
        "rank_coverage_rate": _decimal_str(row.rank_coverage_rate, quant=_RATE_QUANT),
        "comprehensive_rank": row.comprehensive_rank,
        # 历史字段（additive）：保留 top1/top3/top10 比率与 observation_count，避免破坏调用方
        "observation_count": row.rank_observation_count,
        "top1_rate": _rate_str(row.top1_count, row.rank_denominator),
        "top3_rate": _rate_str(row.top3_count, row.rank_denominator),
        "top10_rate": _rate_str(row.top10_count, row.rank_denominator),
    }


def _provider_identity_ids(db: Session, scope: ObservationScope) -> dict[str, int]:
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


def _configured_brand_alias_index(
    db: Session, *, base_conditions: list[Any]
) -> dict[int, set[str]]:
    """配置品牌（brand_id 非空）的「观察别名索引」：``{brand_id: {normalized_brand_name}}``。

    用于 ``aggregate_provider_brand_rankings`` 的 ``brand_key`` 过滤——配置品牌可能
    在不同回答下被观察到多个不同别名（``normalized_brand_name``），响应输出的
    ``brand_key`` 仍由 ``observed_keys`` 单值确定（输出稳定性），但 FILTER 应当匹配
    任一观察别名，避免遗漏（``observed_keys`` 仅保留 MAX 单值，无法表达全部别名）。

    覆盖 base_conditions（已包含 ``task success + 文本非空 + 排名表 is_deleted``），
    与直方图统计同口径，避免无效回答的排名行污染别名集合。
    """
    rows = db.execute(
        _ranking_joins(
            select(
                AnswerProviderBrandRanking.brand_id.label("brand_id"),
                AnswerProviderBrandRanking.normalized_brand_name.label(
                    "normalized_brand_name"
                ),
            ).distinct()
        ).where(
            AnswerProviderBrandRanking.brand_id.is_not(None),
            AnswerProviderBrandRanking.normalized_brand_name.is_not(None),
            *base_conditions,
        )
    ).all()
    index: dict[int, set[str]] = {}
    for row in rows:
        index.setdefault(int(row.brand_id), set()).add(row.normalized_brand_name or "")
    return index


def aggregate_provider_brand_rankings(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    brand_key: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """Aggregate provider full-brand pool from ObservationScope + ranking engine."""
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)

    if run_ids is not None:
        selected = tuple(sorted({int(v) for v in run_ids})) if run_ids else ()
        if not selected:
            return []
        anchor = run_id if run_id is not None else max(selected)
        request = ObservationScopeRequest(
            project_id=project_id,
            anchor_run_id=anchor,
            platform_codes=platform_codes,
            required_collection_source="molizhishu",
            latest_snapshot=False,
        )
        scope = resolve_observation_scope(db, request)
        allowed = set(selected)
        filtered = tuple(rid for rid in scope.eligible.run_ids if rid in allowed)
        from app.geo_monitoring.services.observation_scope import EligibleRunScope

        if filtered != scope.eligible.run_ids:
            eligible = EligibleRunScope(
                anchor_run_id=scope.eligible.anchor_run_id,
                run_ids=filtered,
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
            )
    else:
        _project, scope, _ds = resolve_reader_scope(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
        )

    if not scope.eligible.run_ids:
        return []
    anchor = get_run(db, scope.eligible.anchor_run_id) if scope.eligible.anchor_run_id else None
    if anchor is None or anchor.collection_source != "molizhishu":
        return []

    ranked_rows = build_comprehensive_ranking(db, scope, ranking_scope="all")
    identity_ids = _provider_identity_ids(db, scope)
    normalized_key = normalize_provider_brand_name(brand_key) if brand_key else None
    # Match configured brands by canonical name, observed brand_key, or any
    # RunBrandScope / BrandIdentityAlias key (same resolver as trends).
    matching_configured_ids: set[int] = set()
    if normalized_key:
        matching_configured_ids = _resolve_configured_brand_ids_for_key(
            db, project_id=project_id, normalized_key=normalized_key
        )
    keyword_text = (keyword or "").strip().lower()

    items: list[dict[str, Any]] = []
    for row in ranked_rows:
        if normalized_key:
            if row.is_configured:
                if row.brand_id not in matching_configured_ids:
                    continue
            elif row.brand_key != normalized_key:
                continue
        if keyword_text:
            haystack_parts = [row.brand_name or ""]
            if row.provider_brand_name:
                haystack_parts.append(row.provider_brand_name)
            haystack = " ".join(haystack_parts).lower()
            if keyword_text not in haystack:
                continue
        items.append(
            _serialize_ranking_row(
                row,
                brand_identity_id=identity_ids.get(row.brand_key),
            )
        )
    return items



def _build_provider_brand_rankings_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    brand_key: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """模力指数第三方品牌排名页唯一 DB builder（API / 预热 Actor 共用）。"""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) > 1
            else None
        )
        data = get_provider_brand_rankings(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            brand_key=brand_key,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
        project = require_active_project(db, project_id)
        mode = "daily_latest" if period_run_ids else "single_run"
        data["data_scope"] = observation_scope_payload(
            scope,
            mode=mode,
            timezone=project.timezone,
            start_at=request_start_at,
            end_at=request_end_at,
        )
        if scope.eligible.anchor_run_id is not None:
            data["run_id"] = scope.eligible.anchor_run_id
        return data

    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = None if scope.mode == "single_run" else tuple(scope.run_ids)
    data = get_provider_brand_rankings(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        brand_key=brand_key,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return data


def get_provider_brand_rankings(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    brand_key: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)

    if run_ids is not None:
        selected_run_ids = _normalize_run_ids(run_ids=run_ids)
        if selected_run_ids:
            anchor_id = run_id if run_id is not None else max(selected_run_ids)
            run = _resolve_run(db, project_id, run_id=anchor_id)
        else:
            run = None
    else:
        run = _resolve_run(db, project_id, run_id=run_id)
        selected_run_ids = (run.id,) if run is not None else ()

    rank_source = (
        RANK_SOURCE_MOLIZHISHU
        if run is not None and run.collection_source == "molizhishu"
        else RANK_SOURCE_LOCAL
    )
    empty = {
        "run_id": run.id if run is not None else None,
        "rank_source": rank_source,
        "items": [],
        "total": 0,
        "page": page,
        "page_size": page_size,
    }
    if run is None or run.collection_source != "molizhishu" or not selected_run_ids:
        return empty

    items = aggregate_provider_brand_rankings(
        db,
        project_id=project_id,
        run_ids=selected_run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        brand_key=brand_key,
        keyword=keyword,
    )
    total = len(items)
    start_index = (page - 1) * page_size
    paged = items[start_index : start_index + page_size]
    return {
        "run_id": run.id,
        "rank_source": rank_source,
        "items": paged,
        "total": total,
        "page": page,
        "page_size": page_size,
    }



def _resolve_configured_brand_ids_for_key(
    db: Session, *, project_id: int, normalized_key: str
) -> set[int]:
    """解析 ``brand_key`` 对应的项目级配置 brand_id 集合（target + competitor）。

    匹配口径：canonical ``Brand.brand_name`` 归一化后等于 ``normalized_key``，或
    RunBrandScope / BrandIdentityAlias 快照键等于 ``normalized_key``。
    返回空集合表示该 brand_key 不解析到任何配置品牌（走未知品牌分支）。
    """
    from app.geo_monitoring.observation_models import BrandIdentityAlias

    configured = _load_configured_brand_profiles(db, project_id=project_id)
    configured_ids = {profile.brand_id for profile in configured}
    if not configured_ids:
        return set()

    resolved: set[int] = set()
    for profile in configured:
        if normalize_provider_brand_name(profile.brand_name) == normalized_key:
            resolved.add(profile.brand_id)

    scope_ids = db.execute(
        select(RunBrandScope.configured_brand_id_snapshot)
        .where(
            RunBrandScope.configured_brand_id_snapshot.in_(configured_ids),
            RunBrandScope.is_configured.is_(True),
            or_(
                RunBrandScope.brand_key_snapshot == normalized_key,
                RunBrandScope.display_name_snapshot == normalized_key,
            ),
        )
        .distinct()
    ).scalars().all()
    resolved.update(int(v) for v in scope_ids if v is not None)

    alias_ids = db.execute(
        select(RunBrandScope.configured_brand_id_snapshot)
        .select_from(BrandIdentityAlias)
        .join(
            RunBrandScope,
            RunBrandScope.brand_identity_id == BrandIdentityAlias.brand_identity_id,
        )
        .where(
            BrandIdentityAlias.project_id == project_id,
            BrandIdentityAlias.normalized_alias_key == normalized_key,
            RunBrandScope.configured_brand_id_snapshot.in_(configured_ids),
            RunBrandScope.is_configured.is_(True),
        )
        .distinct()
    ).scalars().all()
    resolved.update(int(v) for v in alias_ids if v is not None)
    return resolved


def get_provider_brand_ranking_trends(
    db: Session,
    project_id: int,
    *,
    brand_key: str,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    """Provider raw-rank diagnostics from ObservationBrand.rank_no.

    Business average uses canonical ``rank_no``. ``source_rank_json`` remains on
    ObservationBrand for diagnostics but is not mixed into metric values.
    """
    from sqlalchemy import func

    from app.geo_monitoring.observation_models import Observation

    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)
    normalized_key = normalize_provider_brand_name(brand_key)

    if run_ids is not None:
        scoped_run_ids = _normalize_run_ids(run_ids=run_ids)
        if not scoped_run_ids:
            prompt_set_version = None
            rank_source = RANK_SOURCE_LOCAL
            if run_id is not None:
                anchor_run = _resolve_run(db, project_id, run_id=run_id)
                if anchor_run is not None:
                    prompt_set_version = anchor_run.prompt_set_version
                    if anchor_run.collection_source == "molizhishu":
                        rank_source = RANK_SOURCE_MOLIZHISHU
            return {
                "brand_key": normalized_key,
                "rank_source": rank_source,
                "prompt_set_version": prompt_set_version,
                "series": [],
            }
    else:
        scoped_run_ids = _normalize_run_ids(run_id=run_id)

    anchor_run = _resolve_run(db, project_id, run_id=run_id)
    if anchor_run is None or anchor_run.collection_source != "molizhishu":
        return {
            "brand_key": normalized_key,
            "rank_source": RANK_SOURCE_LOCAL,
            "prompt_set_version": (
                anchor_run.prompt_set_version if anchor_run is not None else None
            ),
            "series": [],
        }
    anchor_version = anchor_run.prompt_set_version

    conditions = [
        MonitorRun.project_id == project_id,
        MonitorRun.collection_source == "molizhishu",
        MonitorRun.is_deleted.is_(False),
        MonitorRun.prompt_set_version == anchor_version,
        Observation.is_valid.is_(True),
        ObservationBrand.is_mentioned.is_(True),
        ObservationBrand.rank_no.is_not(None),
    ]
    if scoped_run_ids:
        conditions.append(MonitorRun.id.in_(scoped_run_ids))
    if platform_codes:
        conditions.append(Observation.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at <= end_at)

    configured_brand_ids = _resolve_configured_brand_ids_for_key(
        db, project_id=project_id, normalized_key=normalized_key
    )
    if configured_brand_ids:
        dedup = (
            select(
                MonitorRun.id.label("run_id"),
                MonitorRun.run_no.label("run_no"),
                Observation.id.label("observation_id"),
                RunBrandScope.configured_brand_id_snapshot.label("brand_id"),
                func.min(ObservationBrand.rank_no).label("effective_rank"),
            )
            .select_from(ObservationBrand)
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(
                *conditions,
                RunBrandScope.configured_brand_id_snapshot.in_(configured_brand_ids),
            )
            .group_by(
                MonitorRun.id,
                MonitorRun.run_no,
                Observation.id,
                RunBrandScope.configured_brand_id_snapshot,
            )
        ).subquery()
        rows = db.execute(
            select(
                dedup.c.run_id.label("run_id"),
                dedup.c.run_no.label("run_no"),
                func.count().label("observation_count"),
                func.count(dedup.c.effective_rank).label("ranked_count"),
                func.sum(dedup.c.effective_rank).label("rank_sum"),
            )
            .select_from(dedup)
            .group_by(dedup.c.run_id, dedup.c.run_no)
            .order_by(dedup.c.run_id)
        ).all()
    else:
        rows = db.execute(
            select(
                MonitorRun.id.label("run_id"),
                MonitorRun.run_no.label("run_no"),
                func.count(ObservationBrand.id).label("observation_count"),
                func.count(ObservationBrand.rank_no).label("ranked_count"),
                func.sum(ObservationBrand.rank_no).label("rank_sum"),
            )
            .select_from(ObservationBrand)
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(
                *conditions,
                RunBrandScope.is_configured.is_(False),
                RunBrandScope.brand_key_snapshot == normalized_key,
            )
            .group_by(MonitorRun.id, MonitorRun.run_no)
            .order_by(MonitorRun.id)
        ).all()

    series = []
    for row in rows:
        avg = None
        if row.ranked_count:
            avg = _decimal_str(
                Decimal(row.rank_sum) / Decimal(row.ranked_count),
                quant=_RANK_QUANT,
            )
        series.append(
            {
                "run_id": row.run_id,
                "run_no": row.run_no,
                "average_rank": avg,
                "observation_count": int(row.observation_count),
            }
        )
    return {
        "brand_key": normalized_key,
        "rank_source": RANK_SOURCE_MOLIZHISHU,
        "prompt_set_version": anchor_version,
        "series": series,
    }
