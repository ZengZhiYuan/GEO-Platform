"""AI 对话记录问题聚合服务。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.brands import (
    compute_average_mention_rank,
    compute_brand_mention_count,
    compute_sentiment_rates,
    compute_share_of_voice,
)
from app.geo_monitoring.analysis.dto import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
    AnswerInput,
)
from app.geo_monitoring.analysis.metrics import (
    _collect_brand_ids,
    compute_brand_rank_rate,
    compute_brand_visibility,
    compute_rate,
    is_valid_answer,
)
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.models import (
    Answer,
    AnswerBrandResult,
    Brand,
    MonitorRun,
    Prompt,
    QueryTask,
)
from app.geo_monitoring.schemas import CitationRead
from app.geo_monitoring.services.answer_metadata import (
    extract_answer_metadata,
    truncate_text,
)
from app.geo_monitoring.services.dashboard import _select_latest_run
from app.geo_monitoring.services.exports import (
    format_export_datetime,
    format_export_rate_percent,
)
from app.geo_monitoring.services.metadata import resolve_prompt_type_label
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")
_RANK_QUANT = Decimal("0.1")
_SENTIMENT_LABELS = ("positive", "neutral", "negative")


def _decimal_str(value: Decimal | None, *, quant: Decimal = _RATE_QUANT) -> str | None:
    if value is None:
        return None
    return str(value.quantize(quant))


def _rate_str(numerator: int, denominator: int) -> str | None:
    return _decimal_str(compute_rate(numerator, denominator))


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


def _answer_filter_conditions(
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int | None = None,
    prompt_ids: list[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Any]:
    resolved = _normalize_run_ids(run_id=run_id, run_ids=run_ids)
    conditions: list[Any] = [
        QueryTask.run_id.in_(resolved),
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
    ]
    if prompt_id is not None:
        conditions.append(Answer.prompt_id == prompt_id)
    elif prompt_ids:
        conditions.append(Answer.prompt_id.in_(prompt_ids))
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)
    return conditions


def _answers_base_query(*, conditions: list[Any]):
    return (
        select(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(*conditions)
    )


def _load_summary_answers(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_ids: list[int],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
    if not prompt_ids:
        return []
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    return list(
        db.execute(
            _answers_base_query(conditions=conditions)
            .options(
                selectinload(Answer.brand_results),
                selectinload(Answer.provider_brand_rankings),
                selectinload(Answer.task),
            )
            .order_by(Answer.prompt_id, Answer.platform_code, Answer.id)
        )
        .scalars()
        .all()
    )


def _count_prompt_answers(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> int:
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    return (
        db.scalar(
            select(func.count())
            .select_from(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(*conditions)
        )
        or 0
    )


def _load_prompt_answers_page(
    db: Session,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    page: int,
    page_size: int,
) -> list[Answer]:
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    return list(
        db.execute(
            _answers_base_query(conditions=conditions)
            .options(
                selectinload(Answer.citations),
                selectinload(Answer.brand_results),
                selectinload(Answer.provider_brand_rankings),
                selectinload(Answer.reasoning),
                selectinload(Answer.task),
            )
            .order_by(Answer.platform_code, Answer.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )


def _prompts_with_answers_query(
    *,
    prompt_set_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
):
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    stmt = (
        select(Prompt)
        .join(Answer, Answer.prompt_id == Prompt.id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            Prompt.prompt_set_id == prompt_set_id,
            Prompt.is_deleted.is_(False),
            *conditions,
        )
        .distinct()
    )
    if keyword and keyword.strip():
        stmt = stmt.where(Prompt.prompt_text.ilike(f"%{keyword.strip()}%"))
    return stmt


def _count_matching_prompts(
    db: Session,
    *,
    prompt_set_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
) -> int:
    stmt = _prompts_with_answers_query(
        prompt_set_id=prompt_set_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
    )
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def _load_matching_prompts_page(
    db: Session,
    *,
    prompt_set_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    page: int,
    page_size: int,
) -> list[Prompt]:
    stmt = _prompts_with_answers_query(
        prompt_set_id=prompt_set_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
    )
    return list(
        db.execute(
            stmt.order_by(Prompt.id).offset((page - 1) * page_size).limit(page_size)
        )
        .scalars()
        .all()
    )


def _target_brand_result(answer: Answer, target_brand_id: int):
    for result in answer.brand_results:
        if result.brand_id == target_brand_id:
            return result
    return None


def _is_answer_valid(answer: Answer) -> bool:
    task_status = answer.task.status if answer.task is not None else "failed"
    text = answer.normalized_text or answer.raw_text or ""
    return is_valid_answer(
        AnswerInput(
            answer_id=answer.id,
            prompt_id=answer.prompt_id,
            platform_code=answer.platform_code,
            task_status=task_status,
            normalized_text=text,
        )
    )


def _answer_inputs_from_answers(
    answers: list[Answer], *, collection_source: str = "official"
) -> list[AnswerInput]:
    rows: list[AnswerInput] = []
    for answer in answers:
        task_status = answer.task.status if answer.task is not None else "failed"
        rows.append(
            AnswerInput(
                answer_id=answer.id,
                prompt_id=answer.prompt_id,
                platform_code=answer.platform_code,
                task_status=task_status,
                normalized_text=answer.normalized_text or answer.raw_text or "",
                brand_mentions=build_brand_mentions(answer, collection_source=collection_source),
                rank_source=rank_source_for(collection_source),
            )
        )
    return rows


def _sentiment_summary_from_rates(
    sentiment_rates: dict[str, Any],
) -> dict[str, int]:
    return {
        label: int(sentiment_rates[f"{label}_rate"].numerator)
        for label in _SENTIMENT_LABELS
    }


def _conversation_at(answers: list[Answer]) -> str | None:
    """返回当前问题下各平台答案中最新的采集时间。"""
    if not answers:
        return None
    latest = max(answer.collected_at for answer in answers)
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    else:
        latest = latest.astimezone(timezone.utc)
    return latest.isoformat()


def _compute_metrics(
    answers: list[Answer],
    *,
    target_brand_id: int,
    collection_source: str = "official",
) -> dict[str, Any]:
    answer_inputs = _answer_inputs_from_answers(
        answers, collection_source=collection_source
    )
    visibility = compute_brand_visibility(
        answer_inputs,
        target_brand_id=target_brand_id,
    )
    top1 = compute_brand_rank_rate(
        answer_inputs,
        target_brand_id=target_brand_id,
        max_rank=1,
    )
    top3 = compute_brand_rank_rate(
        answer_inputs,
        target_brand_id=target_brand_id,
        max_rank=3,
    )
    top10 = compute_brand_rank_rate(
        answer_inputs,
        target_brand_id=target_brand_id,
        max_rank=10,
    )
    brand_ids = _collect_brand_ids(answer_inputs, seed_ids=(target_brand_id,))
    share_of_voice = compute_share_of_voice(answer_inputs, brand_ids=brand_ids).get(
        target_brand_id
    )
    sentiment_rates = compute_sentiment_rates(answer_inputs, target_brand_id)
    average_rank = compute_average_mention_rank(answer_inputs, target_brand_id)
    mention_count = compute_brand_mention_count(answer_inputs, target_brand_id)

    return {
        "valid_answer_count": visibility.denominator,
        "visibility_rate": _rate_str(visibility.numerator, visibility.denominator),
        "mention_count": mention_count,
        "brand_mention_total_count": mention_count,
        "average_rank": _decimal_str(average_rank, quant=_RANK_QUANT)
        if average_rank is not None
        else None,
        "top1_rate": _rate_str(top1.numerator, top1.denominator),
        "top3_rate": _rate_str(top3.numerator, top3.denominator),
        "top10_rate": _rate_str(top10.numerator, top10.denominator),
        "share_of_voice": _decimal_str(share_of_voice),
        "positive_rate": _rate_str(
            sentiment_rates["positive_rate"].numerator,
            sentiment_rates["positive_rate"].denominator,
        ),
        "neutral_rate": _rate_str(
            sentiment_rates["neutral_rate"].numerator,
            sentiment_rates["neutral_rate"].denominator,
        ),
        "negative_rate": _rate_str(
            sentiment_rates["negative_rate"].numerator,
            sentiment_rates["negative_rate"].denominator,
        ),
        "sentiment": _sentiment_summary_from_rates(sentiment_rates),
    }


def _build_platform_metrics(
    answers: list[Answer],
    *,
    target_brand_id: int,
    platform_codes: list[str] | None,
    collection_source: str = "official",
) -> list[dict[str, Any]]:
    grouped: dict[str, list[Answer]] = defaultdict(list)
    for answer in answers:
        grouped[answer.platform_code].append(answer)

    ordered_codes = platform_codes or sorted(grouped)
    metrics: list[dict[str, Any]] = []
    for code in ordered_codes:
        platform_answers = grouped.get(code, [])
        if not platform_answers:
            continue
        payload = _compute_metrics(
            platform_answers,
            target_brand_id=target_brand_id,
            collection_source=collection_source,
        )
        metrics.append({"platform_code": code, **payload})
    return metrics


def _build_question_row(
    *,
    prompt: Prompt,
    run_id: int,
    answers: list[Answer],
    target_brand_id: int,
    platform_codes: list[str] | None,
    collection_source: str = "official",
) -> dict[str, Any]:
    summary = _compute_metrics(
        answers,
        target_brand_id=target_brand_id,
        collection_source=collection_source,
    )
    return {
        "prompt_id": prompt.id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "run_id": run_id,
        "conversation_at": _conversation_at(answers),
        **summary,
        "platform_metrics": _build_platform_metrics(
            answers,
            target_brand_id=target_brand_id,
            platform_codes=platform_codes,
            collection_source=collection_source,
        ),
    }


def _build_conversation_questions_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 10,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """对话记录主表唯一 DB builder（API / 预热 Actor 共用）。"""
    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = None if scope.mode == "single_run" else tuple(scope.run_ids)
    data = list_conversation_questions(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return data


def list_conversation_questions(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """按 prompt 聚合对话记录主表。

    ``run_ids`` 用于期间 recent questions（Dashboard overview）；未传时保持单 Run。
    """
    require_active_project(db, project_id)
    platform_codes = _normalize_platform_codes(platform_codes)

    if run_ids is not None:
        # 期间调用方传入的 selected run_ids（可为空）；勿回退到最新单 Run。
        selected_run_ids = _normalize_run_ids(run_ids=run_ids)
        if not selected_run_ids:
            return {
                "run_id": None,
                "items": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        anchor_id = run_id if run_id is not None else max(selected_run_ids)
        run = _resolve_run(db, project_id, run_id=anchor_id)
    else:
        run = _resolve_run(db, project_id, run_id=run_id)
        selected_run_ids = (run.id,) if run is not None else ()

    if run is None:
        return {
            "run_id": None,
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
        }

    target = _load_target_brand(db, project_id)
    total = _count_matching_prompts(
        db,
        prompt_set_id=run.prompt_set_id,
        run_ids=selected_run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
    )
    prompts = _load_matching_prompts_page(
        db,
        prompt_set_id=run.prompt_set_id,
        run_ids=selected_run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    if not prompts:
        return {
            "run_id": run.id,
            "items": [],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    answers = _load_summary_answers(
        db,
        run_ids=selected_run_ids,
        prompt_ids=[prompt.id for prompt in prompts],
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    grouped: dict[int, list[Answer]] = defaultdict(list)
    for answer in answers:
        grouped[answer.prompt_id].append(answer)

    rows = [
        _build_question_row(
            prompt=prompt,
            run_id=run.id,
            answers=grouped.get(prompt.id, []),
            target_brand_id=target.id,
            platform_codes=platform_codes,
            collection_source=run.collection_source,
        )
        for prompt in prompts
    ]
    return {
        "run_id": run.id,
        "items": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _local_rank_by_brand_id(
    mentioned: list[AnswerBrandResult],
) -> dict[int, int]:
    """对 is_mentioned 且 first_position 非空的品牌，按 first_position 升序编号（从 1 起）。"""
    ranked = [
        result
        for result in mentioned
        if result.first_position is not None
    ]
    ranked.sort(key=lambda item: (item.first_position or 0, item.brand_id))
    return {result.brand_id: index for index, result in enumerate(ranked, start=1)}


def _brand_result_rank_fields(
    result: AnswerBrandResult,
    *,
    collection_source: str | None,
    local_ranks: dict[int, int],
    provider_by_brand: dict[int, Any],
) -> dict[str, Any]:
    """按采集来源为单条 brand_result 填充 rank / rank_source / rank_source_detail / rank_conflict。"""
    empty = {
        "rank": None,
        "rank_source": None,
        "rank_source_detail": None,
        "rank_conflict": None,
    }
    source = rank_source_for(collection_source)
    if source == RANK_SOURCE_MOLIZHISHU:
        provider = provider_by_brand.get(result.brand_id)
        if provider is None or provider.effective_rank is None:
            return empty
        return {
            "rank": provider.effective_rank,
            "rank_source": RANK_SOURCE_MOLIZHISHU,
            "rank_source_detail": provider.effective_rank_source,
            "rank_conflict": provider.rank_conflict,
        }

    rank = local_ranks.get(result.brand_id)
    if rank is None:
        return empty
    return {
        "rank": rank,
        "rank_source": RANK_SOURCE_LOCAL,
        "rank_source_detail": "first_position",
        "rank_conflict": None,
    }


def _serialize_mentioned_brand_results(
    answer: Answer,
    *,
    brand_names: dict[int, str],
    collection_source: str | None,
) -> list[dict[str, Any]]:
    mentioned = [result for result in answer.brand_results if result.is_mentioned]
    if not mentioned:
        return []

    source = rank_source_for(collection_source)
    local_ranks: dict[int, int] = {}
    provider_by_brand: dict[int, Any] = {}
    if source == RANK_SOURCE_LOCAL:
        local_ranks = _local_rank_by_brand_id(mentioned)
    else:
        for row in getattr(answer, "provider_brand_rankings", None) or []:
            if row.brand_id is None:
                continue
            provider_by_brand.setdefault(row.brand_id, row)

    rows: list[dict[str, Any]] = []
    for result in mentioned:
        rows.append(
            {
                "brand_id": result.brand_id,
                "brand_name": brand_names.get(result.brand_id, ""),
                "is_mentioned": result.is_mentioned,
                "mention_count": result.mention_count,
                "first_position": result.first_position,
                "sentiment": result.sentiment,
                **_brand_result_rank_fields(
                    result,
                    collection_source=collection_source,
                    local_ranks=local_ranks,
                    provider_by_brand=provider_by_brand,
                ),
            }
        )
    return rows


def _serialize_answer_detail(
    answer: Answer,
    *,
    prompt: Prompt,
    brand_names: dict[int, str],
    collection_source: str | None,
    run_no_by_id: dict[int, str],
) -> dict[str, Any]:
    metadata = extract_answer_metadata(answer.raw_response_json)
    reasoning = answer.reasoning
    reasoning_content = reasoning.reasoning_content if reasoning else None
    reasoning_summary = reasoning.reasoning_summary if reasoning else None
    # 有独立推理记录时，reasoning_text 优先取完整推理内容（截断展示）；
    # 否则回退 raw_response metadata。会话列表不返回完整 reasoning_content。
    reasoning_text = (
        truncate_text(reasoning_content)
        if reasoning_content is not None
        else metadata.reasoning_text
    )
    answer_run_id = answer.task.run_id if answer.task is not None else None
    return {
        "answer_id": answer.id,
        "run_id": answer_run_id,
        "run_no": run_no_by_id.get(answer_run_id) if answer_run_id is not None else None,
        "platform_code": answer.platform_code,
        "prompt_id": answer.prompt_id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "raw_text": answer.raw_text,
        "normalized_text": answer.normalized_text,
        "collected_at": answer.collected_at.isoformat(),
        "page_screenshot_url": answer.page_screenshot_url,
        "provider_sentiment": answer.provider_sentiment,
        "reasoning_text": reasoning_text,
        "reasoning_summary": reasoning_summary,
        "search_keywords": metadata.search_keywords,
        "citations": [
            CitationRead.model_validate(citation).model_dump(mode="json")
            for citation in answer.citations
        ],
        "brand_results": _serialize_mentioned_brand_results(
            answer,
            brand_names=brand_names,
            collection_source=collection_source,
        ),
    }


def list_conversation_question_answers(
    db: Session,
    project_id: int,
    prompt_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """返回指定问题下的各平台回答详情。"""
    require_active_project(db, project_id)
    platform_codes = _normalize_platform_codes(platform_codes)

    if run_ids is not None:
        # 期间调用方传入的 selected run_ids（可为空）；勿回退到最新单 Run。
        selected_run_ids = _normalize_run_ids(run_ids=run_ids)
        if not selected_run_ids:
            return {
                "run_id": None,
                "prompt_id": prompt_id,
                "items": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        anchor_id = run_id if run_id is not None else max(selected_run_ids)
        run = _resolve_run(db, project_id, run_id=anchor_id)
    else:
        run = _resolve_run(db, project_id, run_id=run_id)
        selected_run_ids = (run.id,) if run is not None else ()

    if run is None:
        return {
            "run_id": None,
            "prompt_id": prompt_id,
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
        }

    prompt = db.execute(
        select(Prompt).where(
            Prompt.id == prompt_id,
            Prompt.prompt_set_id == run.prompt_set_id,
            Prompt.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if prompt is None:
        raise BusinessException(code=40400, message="监测问题不存在")

    total = _count_prompt_answers(
        db,
        run_ids=selected_run_ids,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    answers = _load_prompt_answers_page(
        db,
        run_ids=selected_run_ids,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        page=page,
        page_size=page_size,
    )

    brand_ids = {
        result.brand_id for answer in answers for result in answer.brand_results
    }
    brand_names: dict[int, str] = {}
    if brand_ids:
        brands = list(
            db.execute(
                select(Brand).where(
                    Brand.id.in_(brand_ids),
                    Brand.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        brand_names = {brand.id: brand.brand_name for brand in brands}

    answer_run_ids = {
        answer.task.run_id
        for answer in answers
        if answer.task is not None
    }
    run_no_by_id: dict[int, str] = {run.id: run.run_no}
    collection_source_by_run: dict[int, str] = {run.id: run.collection_source}
    if answer_run_ids:
        run_rows = list(
            db.execute(
                select(
                    MonitorRun.id,
                    MonitorRun.run_no,
                    MonitorRun.collection_source,
                ).where(MonitorRun.id.in_(tuple(answer_run_ids)))
            ).all()
        )
        run_no_by_id = {row.id: row.run_no for row in run_rows}
        collection_source_by_run = {
            row.id: row.collection_source for row in run_rows
        }

    items = [
        _serialize_answer_detail(
            answer,
            prompt=prompt,
            brand_names=brand_names,
            collection_source=collection_source_by_run.get(
                answer.task.run_id if answer.task is not None else run.id,
                run.collection_source,
            ),
            run_no_by_id=run_no_by_id,
        )
        for answer in answers
    ]
    return {
        "run_id": run.id,
        "prompt_id": prompt_id,
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


_EXPORT_BATCH_SIZE = 1000
_CONVERSATION_EXPORT_HEADERS = [
    "问题文本",
    "问题类型",
    "对话时间",
    "有效答案数",
    "可见度",
    "提及次数",
    "品牌提及总次数",
    "平均排名",
    "Top1率",
    "Top3率",
    "Top10率",
    "SOV",
    "正面率",
    "中性率",
    "负面率",
    "正向提及答案数",
    "中性提及答案数",
    "负向提及答案数",
]


def _collect_all_conversation_question_items(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """分批拉取全部匹配问题行，避免导出静默截断。"""
    page = 1
    items: list[dict[str, Any]] = []
    total: int | None = None
    while True:
        data = list_conversation_questions(
            db,
            project_id,
            run_id=run_id,
            run_ids=run_ids,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
            keyword=keyword,
            page=page,
            page_size=_EXPORT_BATCH_SIZE,
        )
        if total is None:
            total = int(data.get("total") or 0)
        batch = data.get("items") or []
        if not batch:
            break
        items.extend(batch)
        if len(items) >= total:
            break
        page += 1
    return items


def export_conversation_questions_rows(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    keyword: str | None = None,
) -> tuple[list[str], list[list[Any]]]:
    """导出对话记录主表 CSV 行（筛选条件与列表接口一致，列做展示格式化）。"""
    rows: list[list[Any]] = []
    for item in _collect_all_conversation_question_items(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
    ):
        sentiment = item.get("sentiment") or {}
        if not isinstance(sentiment, dict):
            sentiment = {
                "positive": getattr(sentiment, "positive", 0),
                "neutral": getattr(sentiment, "neutral", 0),
                "negative": getattr(sentiment, "negative", 0),
            }
        brand_mention_total = item.get("brand_mention_total_count")
        if brand_mention_total is None:
            brand_mention_total = item["mention_count"]
        rows.append(
            [
                item["prompt_text"],
                resolve_prompt_type_label(item["prompt_type"]),
                format_export_datetime(item.get("conversation_at")),
                item["valid_answer_count"],
                format_export_rate_percent(item.get("visibility_rate")),
                item["mention_count"],
                brand_mention_total,
                item.get("average_rank"),
                format_export_rate_percent(item.get("top1_rate")),
                format_export_rate_percent(item.get("top3_rate")),
                format_export_rate_percent(item.get("top10_rate")),
                format_export_rate_percent(item.get("share_of_voice")),
                format_export_rate_percent(item.get("positive_rate")),
                format_export_rate_percent(item.get("neutral_rate")),
                format_export_rate_percent(item.get("negative_rate")),
                int(sentiment.get("positive") or 0),
                int(sentiment.get("neutral") or 0),
                int(sentiment.get("negative") or 0),
            ]
        )
    return _CONVERSATION_EXPORT_HEADERS, rows
