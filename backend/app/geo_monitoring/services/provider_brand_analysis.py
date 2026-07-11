"""模力指数第三方品牌排名页面级聚合服务。

直接基于 geo_answer_provider_brand_ranking 聚合，覆盖 allRankings 中的未知品牌
（brand_id 可空），average_rank / TopN 均从原始 effective_rank 计算。仅
collection_source=molizhishu 的运行存在结构化排名；其它来源返回 rank_source=local
与空列表。

两个服务入口均先调用 ``require_active_project`` 做租户归属校验，避免跨租户读取。
聚合在数据库侧用 GROUP BY / 聚合函数完成，避免一次性把全部排名行读入内存；趋势按
Run 一次 GROUP BY 查询，避免 N+1。趋势按同一 ``prompt_set_version`` 锚定，避免跨
版本混合比较。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.provider_rankings import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
    normalize_provider_brand_name,
)
from app.geo_monitoring.models import (
    Answer,
    AnswerProviderBrandRanking,
    MonitorRun,
    QueryTask,
)
from app.geo_monitoring.services.dashboard import _ANALYZED, _RUN_TERMINAL
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")
_RANK_QUANT = Decimal("0.1")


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


def _base_conditions(
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Any]:
    """运行 / 平台 / 时间基础过滤（不含品牌过滤，用于有效回答分母统计）。"""
    conditions: list[Any] = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
        AnswerProviderBrandRanking.is_deleted.is_(False),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)
    return conditions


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


def aggregate_provider_brand_rankings(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    brand_key: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """数据库侧 GROUP BY 聚合全部品牌排名项（不分页），返回已排序的 item 列表。

    TopN 分母为该（过滤后）运行的有效回答数（排名表去重 answer_id），与品牌过滤无关。
    """
    base = _base_conditions(
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    # 有效回答分母：不受 brand_key / keyword 影响
    valid_answer_count = (
        db.scalar(
            _ranking_joins(
                select(func.count(func.distinct(AnswerProviderBrandRanking.answer_id)))
            ).where(*base)
        )
        or 0
    )

    item_conditions = list(base)
    normalized_key = normalize_provider_brand_name(brand_key) if brand_key else None
    if normalized_key:
        item_conditions.append(
            AnswerProviderBrandRanking.normalized_brand_name == normalized_key
        )
    keyword_text = (keyword or "").strip()
    if keyword_text:
        item_conditions.append(
            AnswerProviderBrandRanking.provider_brand_name.ilike(f"%{keyword_text}%")
        )

    rows = db.execute(
        _ranking_joins(
            select(
                AnswerProviderBrandRanking.normalized_brand_name.label("brand_key"),
                func.min(AnswerProviderBrandRanking.provider_brand_name).label(
                    "provider_brand_name"
                ),
                func.max(AnswerProviderBrandRanking.brand_id).label("brand_id"),
                func.max(cast(AnswerProviderBrandRanking.is_target, Integer)).label(
                    "is_target"
                ),
                func.count(AnswerProviderBrandRanking.id).label("observation_count"),
                func.count(AnswerProviderBrandRanking.effective_rank).label("ranked_count"),
                func.sum(AnswerProviderBrandRanking.effective_rank).label("rank_sum"),
                func.sum(
                    case(
                        (AnswerProviderBrandRanking.effective_rank <= 1, 1),
                        else_=0,
                    )
                ).label("top1"),
                func.sum(
                    case(
                        (AnswerProviderBrandRanking.effective_rank <= 3, 1),
                        else_=0,
                    )
                ).label("top3"),
                func.sum(
                    case(
                        (AnswerProviderBrandRanking.effective_rank <= 10, 1),
                        else_=0,
                    )
                ).label("top10"),
            )
        )
        .where(*item_conditions)
        .group_by(AnswerProviderBrandRanking.normalized_brand_name)
    ).all()

    items: list[dict[str, Any]] = []
    for row in rows:
        ranked_count = row.ranked_count or 0
        rank_sum = row.rank_sum or 0
        average_rank = _quantized_average(rank_sum, ranked_count)
        items.append(
            {
                "brand_id": row.brand_id,
                "provider_brand_name": row.provider_brand_name,
                "brand_key": row.brand_key,
                "is_configured": row.brand_id is not None,
                "is_target": bool(row.is_target),
                "average_rank": _decimal_str(average_rank, quant=_RANK_QUANT),
                "top1_rate": _rate_str(row.top1 or 0, valid_answer_count),
                "top3_rate": _rate_str(row.top3 or 0, valid_answer_count),
                "top10_rate": _rate_str(row.top10 or 0, valid_answer_count),
                "observation_count": row.observation_count or 0,
            }
        )
    # 默认按 average_rank 升序（无排名的排后），再按品牌键稳定排序
    items.sort(
        key=lambda item: (
            Decimal(item["average_rank"])
            if item["average_rank"] is not None
            else Decimal("Infinity"),
            item["brand_key"],
        )
    )
    return items


def get_provider_brand_rankings(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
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
    run = _resolve_run(db, project_id, run_id=run_id)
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
    if run is None or run.collection_source != "molizhishu":
        return empty

    items = aggregate_provider_brand_rankings(
        db,
        run_id=run.id,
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


def get_provider_brand_ranking_trends(
    db: Session,
    project_id: int,
    *,
    brand_key: str,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    """按 Run 聚合指定 brand_key 的平均排名。

    趋势限定同一 ``prompt_set_version``（以 ``run_id`` 锚定，缺省取最新模力指数运行），
    避免跨版本混合比较；average_rank 取自原始 effective_rank，单次 GROUP BY 查询。
    """
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)
    normalized_key = normalize_provider_brand_name(brand_key)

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
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
        AnswerProviderBrandRanking.is_deleted.is_(False),
        AnswerProviderBrandRanking.normalized_brand_name == normalized_key,
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)

    rows = db.execute(
        select(
            MonitorRun.id.label("run_id"),
            MonitorRun.run_no.label("run_no"),
            func.count(AnswerProviderBrandRanking.id).label("observation_count"),
            func.count(AnswerProviderBrandRanking.effective_rank).label("ranked_count"),
            func.sum(AnswerProviderBrandRanking.effective_rank).label("rank_sum"),
        )
        .select_from(MonitorRun)
        .join(QueryTask, QueryTask.run_id == MonitorRun.id)
        .join(Answer, Answer.task_id == QueryTask.id)
        .join(
            AnswerProviderBrandRanking,
            AnswerProviderBrandRanking.answer_id == Answer.id,
        )
        .where(*conditions)
        .group_by(MonitorRun.id, MonitorRun.run_no)
        .order_by(MonitorRun.id)
    ).all()

    series: list[dict[str, Any]] = []
    for row in rows:
        average_rank = _quantized_average(row.rank_sum or 0, row.ranked_count or 0)
        series.append(
            {
                "run_id": row.run_id,
                "run_no": row.run_no,
                "average_rank": _decimal_str(average_rank, quant=_RANK_QUANT),
                "observation_count": row.observation_count or 0,
            }
        )
    return {
        "brand_key": normalized_key,
        "rank_source": RANK_SOURCE_MOLIZHISHU,
        "prompt_set_version": anchor_version,
        "series": series,
    }
