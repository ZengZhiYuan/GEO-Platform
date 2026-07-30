"""Trends overall 标量指标（share_of_voice / average_mention_rank）Answer 实时重算。

不读、不写 geo_metric_snapshot；候选点来自 history scope 的 run_ids。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.brands import (
    compute_average_mention_rank,
    compute_brand_mention_rate,
    compute_share_of_voice,
)
from app.geo_monitoring.analysis.dto import AnswerInput
from app.geo_monitoring.analysis.metrics import _collect_brand_ids
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.analysis.scopes import (
    filter_organic_brand_answers,
    read_contains_brand_snapshot,
)
from app.geo_monitoring.models import Answer, Brand, QueryTask

_OVERALL_REALTIME_SCALAR_METRICS = frozenset(
    {
        "share_of_voice",
        "average_mention_rank",
    }
)

PLATFORM_SCOPE_OVERALL = "overall"


def is_overall_realtime_scalar_metric(metric_code: str) -> bool:
    return metric_code in _OVERALL_REALTIME_SCALAR_METRICS


def _answer_input_from_row(
    answer: Answer,
    *,
    collection_source: str,
) -> AnswerInput:
    task_status = answer.task.status if answer.task is not None else "failed"
    request_json = answer.task.request_json if answer.task is not None else None
    contains_brand = read_contains_brand_snapshot(request_json)
    return AnswerInput(
        answer_id=answer.id,
        prompt_id=answer.prompt_id,
        platform_code=answer.platform_code,
        task_status=task_status,
        normalized_text=answer.normalized_text or answer.raw_text or "",
        contains_brand=contains_brand,
        brand_mentions=build_brand_mentions(
            answer, collection_source=collection_source
        ),
        rank_source=rank_source_for(collection_source),
    )


def _load_answers_by_run(
    db: Session,
    *,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    collection_source: str,
) -> dict[int, list[AnswerInput]]:
    if not run_ids:
        return {}
    conditions: list[Any] = [
        QueryTask.run_id.in_(tuple(run_ids)),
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

    rows = list(
        db.execute(
            select(Answer, QueryTask.run_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(*conditions)
            .options(
                selectinload(Answer.brand_results),
                selectinload(Answer.provider_brand_rankings),
                selectinload(Answer.task),
            )
            .order_by(Answer.id)
        ).all()
    )
    by_run: dict[int, list[AnswerInput]] = defaultdict(list)
    for answer, run_id in rows:
        by_run[int(run_id)].append(
            _answer_input_from_row(answer, collection_source=collection_source)
        )
    return dict(by_run)


def _load_task_counts_by_run(
    db: Session,
    *,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
) -> dict[int, tuple[int, int]]:
    """返回 run_id -> (success_nonempty_answer_tasks, total_tasks)。"""
    if not run_ids:
        return {}
    total_conditions: list[Any] = [
        QueryTask.run_id.in_(tuple(run_ids)),
        QueryTask.is_deleted.is_(False),
    ]
    if platform_codes:
        total_conditions.append(QueryTask.platform_code.in_(platform_codes))
    total_rows = db.execute(
        select(QueryTask.run_id, func.count())
        .where(*total_conditions)
        .group_by(QueryTask.run_id)
    ).all()
    total_by_run = {int(run_id): int(count) for run_id, count in total_rows}

    success_conditions: list[Any] = [
        QueryTask.run_id.in_(tuple(run_ids)),
        QueryTask.is_deleted.is_(False),
        QueryTask.status == "success",
        Answer.is_deleted.is_(False),
        or_(
            Answer.normalized_text.is_not(None) & (Answer.normalized_text != ""),
            Answer.raw_text != "",
        ),
    ]
    if platform_codes:
        success_conditions.append(QueryTask.platform_code.in_(platform_codes))
    success_rows = db.execute(
        select(QueryTask.run_id, func.count(func.distinct(QueryTask.id)))
        .select_from(QueryTask)
        .join(Answer, Answer.task_id == QueryTask.id)
        .where(*success_conditions)
        .group_by(QueryTask.run_id)
    ).all()
    success_by_run = {int(run_id): int(count) for run_id, count in success_rows}

    result: dict[int, tuple[int, int]] = {}
    for run_id in run_ids:
        rid = int(run_id)
        result[rid] = (success_by_run.get(rid, 0), total_by_run.get(rid, 0))
    return result


def _load_seed_brand_ids(db: Session, project_id: int) -> tuple[int, ...]:
    rows = db.execute(
        select(Brand.id, Brand.brand_type)
        .where(
            Brand.project_id == project_id,
            Brand.is_deleted.is_(False),
            Brand.brand_type.in_(("target", "competitor")),
        )
        .order_by(Brand.id)
    ).all()
    return tuple(int(brand_id) for brand_id, _ in rows)


def _load_target_brand_id(db: Session, project_id: int) -> int | None:
    brand_id = db.execute(
        select(Brand.id)
        .where(
            Brand.project_id == project_id,
            Brand.is_deleted.is_(False),
            Brand.brand_type == "target",
        )
        .order_by(Brand.id)
        .limit(1)
    ).scalar_one_or_none()
    return int(brand_id) if brand_id is not None else None


def _resolve_return_brand_ids(
    db: Session,
    project_id: int,
    *,
    brand_id: int | None,
    brand_ids: list[int] | None,
) -> list[int]:
    if brand_id is not None:
        return [brand_id]
    if brand_ids:
        return list(dict.fromkeys(brand_ids))
    target_id = _load_target_brand_id(db, project_id)
    if target_id is None:
        return []
    return [target_id]


def _completeness_str(success_count: int, total_count: int) -> str:
    if total_count <= 0:
        return "0"
    rate = (Decimal(success_count) / Decimal(total_count)).quantize(Decimal("0.0001"))
    return str(rate)


def build_overall_scalar_trend_page(
    db: Session,
    *,
    project_id: int,
    metric_code: str,
    brand_id: int | None,
    brand_ids: list[int] | None,
    platform_codes: list[str] | None,
    run_ids: Collection[int],
    run_dates: dict[int, str],
    run_completed_at: dict[int, datetime],
    prompt_set_version: str | None,
    collection_source: str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    """按 history scope run 实时重算 overall SOV / average_mention_rank。

    返回 ``{items, total, page, page_size}``；items 不含 ``is_comparable``。
    """
    if metric_code not in _OVERALL_REALTIME_SCALAR_METRICS:
        raise BusinessException(
            code=40064,
            message=f"指标 {metric_code} 暂不支持跨平台整体聚合",
        )

    return_brand_ids = _resolve_return_brand_ids(
        db,
        project_id,
        brand_id=brand_id,
        brand_ids=brand_ids,
    )
    ordered_run_ids = list(run_ids)
    if not ordered_run_ids or not return_brand_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
        }

    candidates: list[tuple[int, int]] = [
        (run_id, brand)
        for run_id in ordered_run_ids
        for brand in return_brand_ids
    ]
    candidates.sort(
        key=lambda item: (
            run_completed_at.get(item[0]) or datetime.min,
            item[0],
            item[1],
        ),
        reverse=True,
    )
    total = len(candidates)
    start = max(0, (page - 1) * page_size)
    page_candidates = candidates[start : start + page_size]
    page_run_ids = list(dict.fromkeys(run_id for run_id, _ in page_candidates))

    seed_brand_ids = _load_seed_brand_ids(db, project_id)
    answers_by_run = _load_answers_by_run(
        db,
        run_ids=page_run_ids,
        platform_codes=platform_codes,
        collection_source=collection_source,
    )
    task_counts = _load_task_counts_by_run(
        db,
        run_ids=page_run_ids,
        platform_codes=platform_codes,
    )

    items: list[dict[str, Any]] = []
    for run_id, item_brand_id in page_candidates:
        answer_inputs = answers_by_run.get(run_id, [])
        organic = filter_organic_brand_answers(answer_inputs)
        success_count, total_count = task_counts.get(run_id, (0, 0))
        completeness = _completeness_str(success_count, total_count)
        completed_at = run_completed_at.get(run_id)
        snapshot_at = completed_at.isoformat() if completed_at is not None else None

        if metric_code == "share_of_voice":
            run_cohort = _collect_brand_ids(organic, seed_ids=seed_brand_ids)
            sov_brand_ids = tuple(
                sorted(set(run_cohort) | {item_brand_id} | set(return_brand_ids))
            )
            if not sov_brand_ids:
                sov_brand_ids = (item_brand_id,)
            sov_map = compute_share_of_voice(organic, brand_ids=sov_brand_ids)
            rate = sov_map.get(item_brand_id)
            numerator = int(
                compute_brand_mention_rate(organic, item_brand_id).numerator
            )
            denominator = sum(
                int(compute_brand_mention_rate(organic, bid).numerator)
                for bid in sov_brand_ids
            )
            items.append(
                {
                    "run_id": run_id,
                    "platform_code": None,
                    "brand_id": item_brand_id,
                    "metric_code": metric_code,
                    "numerator": str(numerator),
                    "denominator": str(denominator),
                    "metric_value": str(rate) if rate is not None else None,
                    "prompt_set_version": prompt_set_version,
                    "snapshot_at": snapshot_at,
                    "completeness_rate": completeness,
                    "platform_scope": PLATFORM_SCOPE_OVERALL,
                    "data_date": run_dates.get(run_id),
                }
            )
            continue

        # average_mention_rank
        rank_value = compute_average_mention_rank(organic, item_brand_id)
        items.append(
            {
                "run_id": run_id,
                "platform_code": None,
                "brand_id": item_brand_id,
                "metric_code": metric_code,
                "numerator": None,
                "denominator": None,
                "metric_value": str(rank_value) if rank_value is not None else None,
                "prompt_set_version": prompt_set_version,
                "snapshot_at": snapshot_at,
                "completeness_rate": completeness,
                "platform_scope": PLATFORM_SCOPE_OVERALL,
                "data_date": run_dates.get(run_id),
            }
        )

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }
