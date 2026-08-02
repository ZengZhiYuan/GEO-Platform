"""AI 对话记录服务：主表按回答粒度，问题聚合供 Dashboard 复用。"""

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
from app.geo_monitoring.analysis.scopes import read_contains_brand_snapshot
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    Brand,
    CoreKeyword,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.schemas import CitationRead, PlatformEndpointType
from app.geo_monitoring.services.answer_metadata import (
    extract_answer_metadata,
    truncate_text,
)
from app.geo_monitoring.services.answers import (
    ObservationChildren,
    load_observation_children,
    load_observation_page,
    serialize_observation_citations,
)
from app.geo_monitoring.services.dashboard import _select_latest_run
from app.geo_monitoring.services.exports import (
    format_export_datetime,
)
from app.geo_monitoring.services.metadata import (
    resolve_prompt_type_label,
    serialize_platform_endpoint_summary,
)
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
from app.geo_monitoring.services.prompt_taxonomy_filter import resolve_filtered_prompt_ids

_RATE_QUANT = Decimal("0.0001")
_RANK_QUANT = Decimal("0.1")
_SENTIMENT_LABELS = ("positive", "neutral", "negative")
_ENDPOINT_TYPE_SHORT_LABELS = {
    PlatformEndpointType.WEB.value: "网页",
    PlatformEndpointType.APP.value: "手机",
}
_SENTIMENT_EXPORT_LABELS = {
    "positive": "正面",
    "neutral": "中性",
    "negative": "负面",
    "mixed": "褒贬不一",
}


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
    """解析运行范围。evaluation-tags 等仍依赖「不传则取最近 run」语义。"""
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
    project_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int | None = None,
    prompt_ids: list[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Any]:
    """构建答案过滤条件。

    - 指定 `run_id` / `run_ids`：限定运行范围
    - 仅指定 `project_id`：跨该项目全部历史 run（调用方需 join MonitorRun）
    """
    resolved_run_ids = (
        _normalize_run_ids(run_ids=run_ids)
        if run_ids is not None
        else _normalize_run_ids(run_id=run_id)
    )
    if not resolved_run_ids and project_id is None:
        raise ValueError("run_id、run_ids 或 project_id 至少提供一个")

    conditions: list[Any] = [
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
    ]
    if resolved_run_ids:
        conditions.append(QueryTask.run_id.in_(resolved_run_ids))
    else:
        conditions.extend(
            [
                MonitorRun.project_id == project_id,
                MonitorRun.is_deleted.is_(False),
            ]
        )
    if prompt_id is not None:
        conditions.append(Answer.prompt_id == prompt_id)
    elif prompt_ids is not None:
        # ``[]`` 必须保持空范围，禁止因 falsy 回退为不过滤。
        conditions.append(Answer.prompt_id.in_(tuple(prompt_ids)))
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)
    return conditions


def _answers_base_query(
    *,
    conditions: list[Any],
    join_monitor_run: bool = False,
):
    stmt = select(Answer).join(QueryTask, QueryTask.id == Answer.task_id)
    if join_monitor_run:
        stmt = stmt.join(MonitorRun, MonitorRun.id == QueryTask.run_id)
    return stmt.where(*conditions)


def _question_pair_agg_query(
    *,
    project_id: int,
    run_id: int | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
):
    """按 (run_id, prompt_id) 聚合，附带 conversation_at = max(collected_at)。"""
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        prompt_ids_condition,
    )

    conditions = _answer_filter_conditions(
        run_id=run_id,
        project_id=None if run_id is not None else project_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    conversation_at = func.max(Answer.collected_at).label("conversation_at")
    stmt = (
        select(
            QueryTask.run_id.label("run_id"),
            Prompt.id.label("prompt_id"),
            conversation_at,
        )
        .select_from(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .join(Prompt, Prompt.id == Answer.prompt_id)
    )
    if run_id is None:
        stmt = stmt.join(MonitorRun, MonitorRun.id == QueryTask.run_id)
    stmt = stmt.where(
        Prompt.is_deleted.is_(False),
        *conditions,
        *prompt_ids_condition(
            prompt_ids=prompt_ids,
        ),
    )
    if keyword and keyword.strip():
        stmt = stmt.where(Prompt.prompt_text.ilike(f"%{keyword.strip()}%"))
    return stmt.group_by(QueryTask.run_id, Prompt.id), conversation_at


def _count_matching_question_pairs(
    db: Session,
    *,
    project_id: int,
    run_id: int | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
) -> int:
    stmt, _ = _question_pair_agg_query(
        project_id=project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def _load_matching_question_pairs_page(
    db: Session,
    *,
    project_id: int,
    run_id: int | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
    page: int,
    page_size: int,
) -> list[tuple[int, int]]:
    """返回分页后的 (run_id, prompt_id)，按对话时间倒序。"""
    stmt, conversation_at = _question_pair_agg_query(
        project_id=project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    rows = db.execute(
        stmt.order_by(
            conversation_at.desc(),
            QueryTask.run_id.desc(),
            Prompt.id.asc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return [(int(row.run_id), int(row.prompt_id)) for row in rows]


def _load_summary_answers_for_pairs(
    db: Session,
    *,
    pairs: list[tuple[int, int]],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
    if not pairs:
        return []
    run_ids = list({run_id for run_id, _ in pairs})
    prompt_ids = list({prompt_id for _, prompt_id in pairs})
    pair_set = set(pairs)
    conditions = _answer_filter_conditions(
        run_ids=run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    answers = list(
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
    return [
        answer
        for answer in answers
        if answer.task is not None
        and (answer.task.run_id, answer.prompt_id) in pair_set
    ]


def _count_prompt_answers(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> int:
    use_project = run_id is None and run_ids is None
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        project_id=project_id if use_project else None,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    stmt = (
        select(func.count())
        .select_from(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
    )
    if use_project:
        stmt = stmt.join(MonitorRun, MonitorRun.id == QueryTask.run_id)
    return db.scalar(stmt.where(*conditions)) or 0


def _load_prompt_answers_page(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    page: int,
    page_size: int,
) -> list[Answer]:
    use_project = run_id is None and run_ids is None
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        project_id=project_id if use_project else None,
        prompt_id=prompt_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    return list(
        db.execute(
            _answers_base_query(
                conditions=conditions,
                join_monitor_run=use_project,
            )
            .options(
                selectinload(Answer.citations),
                selectinload(Answer.brand_results),
                selectinload(Answer.provider_brand_rankings),
                selectinload(Answer.reasoning),
                selectinload(Answer.task),
            )
            .order_by(Answer.collected_at.desc(), Answer.platform_code, Answer.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )


def _load_prompt_summary_answers(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    prompt_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
    """加载详情当前作用域内的全部回答，用于校验问题级 contains_brand 快照。"""
    use_project = run_id is None and run_ids is None
    conditions = _answer_filter_conditions(
        run_id=run_id,
        run_ids=run_ids,
        project_id=project_id if use_project else None,
        prompt_id=prompt_id,
        platform_codes=None,
        start_at=start_at,
        end_at=end_at,
    )
    return list(
        db.execute(
            _answers_base_query(
                conditions=conditions,
                join_monitor_run=use_project,
            )
            .options(selectinload(Answer.task))
            .order_by(Answer.id)
        )
        .scalars()
        .all()
    )


def _load_prompt_for_project(
    db: Session,
    *,
    project_id: int,
    prompt_id: int,
    prompt_set_id: int | None = None,
) -> Prompt:
    conditions = [
        Prompt.id == prompt_id,
        Prompt.is_deleted.is_(False),
        PromptSet.project_id == project_id,
        PromptSet.is_deleted.is_(False),
    ]
    if prompt_set_id is not None:
        conditions.append(Prompt.prompt_set_id == prompt_set_id)
    prompt = db.execute(
        select(Prompt)
        .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
        .where(*conditions)
    ).scalar_one_or_none()
    if prompt is None:
        raise BusinessException(code=40400, message="监测问题不存在")
    return prompt


def _load_runs_by_ids(db: Session, run_ids: list[int]) -> dict[int, MonitorRun]:
    if not run_ids:
        return {}
    runs = list(
        db.execute(
            select(MonitorRun).where(
                MonitorRun.id.in_(run_ids),
                MonitorRun.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {run.id: run for run in runs}


def _load_prompts_by_ids(db: Session, prompt_ids: list[int]) -> dict[int, Prompt]:
    if not prompt_ids:
        return {}
    prompts = list(
        db.execute(
            select(Prompt).where(
                Prompt.id.in_(prompt_ids),
                Prompt.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {prompt.id: prompt for prompt in prompts}


def _target_brand_result(answer: Answer, target_brand_id: int):
    for result in answer.brand_results:
        if result.brand_id == target_brand_id:
            return result
    return None


def _is_answer_valid(answer: Answer) -> bool:
    task_status = answer.task.status if answer.task is not None else "failed"
    text = answer.normalized_text or answer.raw_text or ""
    # Task 5：严格读取 QueryTask.request_json.contains_brand 快照
    request_json = answer.task.request_json if answer.task is not None else None
    contains_brand = read_contains_brand_snapshot(request_json)
    return is_valid_answer(
        AnswerInput(
            answer_id=answer.id,
            prompt_id=answer.prompt_id,
            platform_code=answer.platform_code,
            task_status=task_status,
            normalized_text=text,
            contains_brand=contains_brand,
        )
    )


def _answer_inputs_from_answers(
    answers: list[Answer], *, collection_source: str = "official"
) -> list[AnswerInput]:
    rows: list[AnswerInput] = []
    for answer in answers:
        task_status = answer.task.status if answer.task is not None else "failed"
        # Task 5：严格读取 QueryTask.request_json.contains_brand 快照
        request_json = answer.task.request_json if answer.task is not None else None
        contains_brand = read_contains_brand_snapshot(request_json)
        rows.append(
            AnswerInput(
                answer_id=answer.id,
                prompt_id=answer.prompt_id,
                platform_code=answer.platform_code,
                task_status=task_status,
                normalized_text=answer.normalized_text or answer.raw_text or "",
                contains_brand=contains_brand,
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
    contains_brand: bool = False,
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

    # Task 7：品牌导向问题（contains_brand=True）的自然可见度类指标统一返回 None。
    # 这 6 项是“自然品牌率”，品牌导向样本不应参与；其余字段（有效回答数/情感/提及次数）
    # 仍基于全量有效回答正常计算。
    visibility_rate = (
        None
        if contains_brand
        else _rate_str(visibility.numerator, visibility.denominator)
    )
    average_rank_str = (
        None
        if contains_brand
        else (
            _decimal_str(average_rank, quant=_RANK_QUANT)
            if average_rank is not None
            else None
        )
    )
    top1_rate = None if contains_brand else _rate_str(top1.numerator, top1.denominator)
    top3_rate = None if contains_brand else _rate_str(top3.numerator, top3.denominator)
    top10_rate = None if contains_brand else _rate_str(top10.numerator, top10.denominator)
    share_of_voice_str = None if contains_brand else _decimal_str(share_of_voice)

    return {
        "valid_answer_count": visibility.denominator,
        "visibility_rate": visibility_rate,
        "mention_count": mention_count,
        "brand_mention_total_count": mention_count,
        "average_rank": average_rank_str,
        "top1_rate": top1_rate,
        "top3_rate": top3_rate,
        "top10_rate": top10_rate,
        "share_of_voice": share_of_voice_str,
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
    contains_brand: bool = False,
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
            contains_brand=contains_brand,
        )
        metrics.append({"platform_code": code, **payload})
    return metrics


def _resolve_contains_brand_from_answers(answers: list[Answer]) -> bool:
    """按 Prompt 维度聚合 contains_brand 快照。

    Task 7：同一 Prompt 多平台 QueryTask 的 contains_brand 快照必须一致；
    若出现 True/False 混合，明确报错而非任取一条。
    """
    seen: set[bool] = set()
    for answer in answers:
        if answer.task is None:
            continue
        seen.add(read_contains_brand_snapshot(answer.task.request_json))
    if not seen:
        # 没有任何 task 关联的退化场景：按自然样本池处理
        return False
    if len(seen) != 1:
        raise BusinessException(
            code=42200,
            message="contains_brand 快照跨平台不一致，无法判定该问题是否为品牌导向",
        )
    return next(iter(seen))


def _build_question_row(
    *,
    prompt: Prompt,
    run_id: int,
    answers: list[Answer],
    target_brand_id: int,
    platform_codes: list[str] | None,
    collection_source: str = "official",
    include_question_metrics: bool = True,
) -> dict[str, Any]:
    # 总览最小预览分支：只组装五个基础字段后立即返回，跳过品牌快照解析与全部
    # 问题/平台指标计算（有效回答数、可见度、提及、排名、SOV、情感、platform_metrics）。
    # 仅为 conversation_at 保留已加载的回答事实；既有筛选/排序在调用方完成。
    if not include_question_metrics:
        return {
            "prompt_id": prompt.id,
            "prompt_text": prompt.prompt_text,
            "prompt_type": prompt.prompt_type,
            "run_id": run_id,
            "conversation_at": _conversation_at(answers),
        }
    # Task 7：从 Run 的 QueryTask 快照聚合问题级 contains_brand，并校验跨平台一致性
    contains_brand = _resolve_contains_brand_from_answers(answers)
    summary = _compute_metrics(
        answers,
        target_brand_id=target_brand_id,
        collection_source=collection_source,
        contains_brand=contains_brand,
    )
    return {
        "prompt_id": prompt.id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "run_id": run_id,
        "contains_brand": contains_brand,
        "conversation_at": _conversation_at(answers),
        **summary,
        "platform_metrics": _build_platform_metrics(
            answers,
            target_brand_id=target_brand_id,
            platform_codes=platform_codes,
            collection_source=collection_source,
            contains_brand=contains_brand,
        ),
    }


def _prompts_with_answers_query(
    *,
    prompt_set_id: int,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
):
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        prompt_ids_condition,
    )

    conditions = _answer_filter_conditions(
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
            *prompt_ids_condition(
                prompt_ids=prompt_ids,
            ),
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
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
) -> int:
    stmt = _prompts_with_answers_query(
        prompt_set_id=prompt_set_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def _load_matching_prompts_page(
    db: Session,
    *,
    prompt_set_id: int,
    run_ids: Collection[int],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
    page: int,
    page_size: int,
) -> list[Prompt]:
    stmt = _prompts_with_answers_query(
        prompt_set_id=prompt_set_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    return list(
        db.execute(
            stmt.order_by(Prompt.id).offset((page - 1) * page_size).limit(page_size)
        )
        .scalars()
        .all()
    )


def _load_summary_answers_for_runs(
    db: Session,
    *,
    run_ids: Collection[int],
    prompt_ids: list[int],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[Answer]:
    if not prompt_ids:
        return []
    conditions = _answer_filter_conditions(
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


def _list_conversation_questions_for_runs(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    selected_run_ids: tuple[int, ...],
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None = None,
    page: int,
    page_size: int,
    include_question_metrics: bool = True,
) -> dict[str, Any]:
    """期间 / Dashboard：按 prompt 聚合，答案跨 selected runs 汇总。"""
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
        prompt_ids=prompt_ids,
    )
    prompts = _load_matching_prompts_page(
        db,
        prompt_set_id=run.prompt_set_id,
        run_ids=selected_run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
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

    answers = _load_summary_answers_for_runs(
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
            include_question_metrics=include_question_metrics,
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


def _resolve_conversation_observation_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    prompt_ids: Collection[int] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    latest_snapshot: bool | None = None,
) -> tuple[Any, ObservationScope, dict[str, Any]]:
    """Resolve ObservationScope for conversation list/detail/export."""
    filtered_prompt_ids = resolve_filtered_prompt_ids(
        db, project_id, prompt_ids=prompt_ids
    )
    if run_ids is not None:
        selected = _normalize_run_ids(run_ids=run_ids)
        if not selected:
            project, scope, data_scope = resolve_reader_scope(
                db,
                project_id=project_id,
                run_id=run_id,
                start_at=start_at,
                end_at=end_at,
                prompt_ids=filtered_prompt_ids,
                platform_codes=platform_codes,
                latest_snapshot=True if latest_snapshot is None else latest_snapshot,
            )
            return project, scope, data_scope
        anchor = run_id if run_id is not None else max(selected)
        request = ObservationScopeRequest(
            project_id=project_id,
            anchor_run_id=anchor,
            prompt_ids=filtered_prompt_ids,
            platform_codes=platform_codes,
            latest_snapshot=False,
        )
        scope = resolve_observation_scope(db, request)
        allowed = set(selected)
        from app.geo_monitoring.services.observation_scope import EligibleRunScope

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
            )
        project = require_active_project(db, project_id)
        mode = "compatible_cohort" if len(filtered_ids) > 1 else "single_run"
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

    # Full history (no run/time): compatible cohort of current fact schema, not latest-only.
    if (
        run_id is None
        and start_at is None
        and end_at is None
        and latest_snapshot is None
    ):
        project = require_active_project(db, project_id)
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=project_id,
                prompt_ids=filtered_prompt_ids,
                platform_codes=platform_codes,
                latest_snapshot=False,
            ),
        )
        return (
            project,
            scope,
            observation_scope_payload(
                scope,
                mode="compatible_cohort",
                timezone=project.timezone,
            ),
        )

    return resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=filtered_prompt_ids,
        platform_codes=platform_codes,
        latest_snapshot=latest_snapshot,
    )


def _serialize_observation_conversation_record(
    observation: Observation,
    *,
    prompt: Prompt,
    target_brand_id: int,
    children: ObservationChildren,
    platform: AIPlatform | None,
    core_keyword: CoreKeyword | None,
    run: MonitorRun | None,
) -> dict[str, Any]:
    if platform is not None:
        endpoint = serialize_platform_endpoint_summary(platform)
        platform_name = str(endpoint["platform_name"])
        endpoint_type = endpoint["endpoint_type"]
        if isinstance(endpoint_type, PlatformEndpointType):
            endpoint_type_value = endpoint_type.value
        else:
            endpoint_type_value = str(endpoint_type)
        logo_url = endpoint.get("logo_url")
    else:
        platform_name = observation.platform_code
        endpoint_type_value = PlatformEndpointType.WEB.value
        logo_url = None

    mentioned = False
    sentiment = None
    for brand, scope in children.brands:
        if scope.configured_brand_id_snapshot == target_brand_id and brand.is_mentioned:
            mentioned = True
            sentiment = (brand.sentiment_label or "").strip().lower() or None
            if sentiment is None:
                sentiment = (observation.provider_sentiment or "").strip().lower() or None
            break

    return {
        "answer_id": observation.id,
        "run_id": observation.run_id,
        "run_no": run.run_no if run is not None else None,
        "platform_code": observation.platform_code,
        "platform_name": platform_name,
        "endpoint_type": endpoint_type_value,
        "endpoint_type_label": _ENDPOINT_TYPE_SHORT_LABELS.get(
            endpoint_type_value, "网页"
        ),
        "logo_url": logo_url,
        "prompt_id": prompt.id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "prompt_type_label": resolve_prompt_type_label(prompt.prompt_type),
        "core_keyword_id": prompt.core_keyword_id,
        "core_keyword": core_keyword.keyword if core_keyword is not None else None,
        "collected_at": observation.collected_at,
        "is_brand_mentioned": mentioned,
        "sentiment": sentiment,
    }


def _serialize_observation_brand_results(
    children: ObservationChildren,
    *,
    collection_source: str | None,
) -> list[dict[str, Any]]:
    mentioned = [
        (brand, scope)
        for brand, scope in children.brands
        if brand.is_mentioned
    ]
    if not mentioned:
        return []

    source = rank_source_for(collection_source)
    local_ranks: dict[int, int] = {}
    if source == RANK_SOURCE_LOCAL:
        ordered = sorted(
            mentioned,
            key=lambda item: (
                item[0].first_position is None,
                item[0].first_position if item[0].first_position is not None else 0,
                item[0].id,
            ),
        )
        for index, (brand, _scope) in enumerate(ordered, start=1):
            local_ranks[brand.id] = index

    rows: list[dict[str, Any]] = []
    for brand, scope in mentioned:
        configured_id = scope.configured_brand_id_snapshot
        identity_id = None
        if scope.brand_role == "provider_only" or configured_id is None:
            identity_id = scope.brand_identity_id
        rank = brand.rank_no
        rank_source = brand.rank_source
        rank_source_detail = brand.rank_source_detail
        rank_conflict = None
        if source == RANK_SOURCE_LOCAL:
            rank = local_ranks.get(brand.id)
            rank_source = RANK_SOURCE_LOCAL
            rank_source_detail = "first_position"
        elif source == RANK_SOURCE_MOLIZHISHU and brand.source_rank_json:
            conflict = brand.source_rank_json.get("rank_conflict")
            rank_conflict = bool(conflict) if conflict is not None else None
        rows.append(
            {
                "brand_id": configured_id,
                "brand_identity_id": identity_id,
                "brand_name": scope.display_name_snapshot,
                "is_mentioned": brand.is_mentioned,
                "mention_count": brand.mention_count,
                "first_position": brand.first_position,
                "sentiment": brand.sentiment_label,
                "rank": rank,
                "rank_source": rank_source,
                "rank_source_detail": rank_source_detail,
                "rank_conflict": rank_conflict,
            }
        )
    return rows


def _serialize_observation_answer_detail(
    observation: Observation,
    *,
    prompt: Prompt,
    children: ObservationChildren,
    collection_source: str | None,
    run_no: str | None = None,
) -> dict[str, Any]:
    reasoning_content = observation.reasoning_content
    reasoning_summary = observation.reasoning_summary
    metadata = extract_answer_metadata(observation.raw_response_json)
    reasoning_text = (
        truncate_text(reasoning_content)
        if reasoning_content is not None
        else metadata.reasoning_text
    )
    search_keywords = observation.search_keywords
    if isinstance(search_keywords, dict):
        search_keywords = list(search_keywords.values())
    elif not isinstance(search_keywords, list):
        search_keywords = metadata.search_keywords

    collected_at = observation.collected_at
    collected_at_value = (
        collected_at.isoformat() if collected_at is not None else None
    )
    return {
        "answer_id": observation.id,
        "run_id": observation.run_id,
        "run_no": run_no,
        "platform_code": observation.platform_code,
        "prompt_id": observation.prompt_id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "prompt_type_label": resolve_prompt_type_label(prompt.prompt_type),
        "raw_text": observation.raw_text or "",
        "normalized_text": observation.normalized_text,
        "collected_at": collected_at_value,
        "page_screenshot_url": observation.page_screenshot_url,
        "provider_sentiment": observation.provider_sentiment,
        "reasoning_text": reasoning_text,
        "reasoning_summary": reasoning_summary,
        "search_keywords": list(search_keywords or []),
        "citations": [
            CitationRead.model_validate(item).model_dump(mode="json")
            for item in serialize_observation_citations(observation.id, children.citations)
        ],
        "brand_results": _serialize_observation_brand_results(
            children, collection_source=collection_source
        ),
    }


def _build_conversation_questions_from_scope(
    db: Session,
    project_id: int,
    scope=None,
    *,
    platform_codes: list[str] | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
    page: int = 1,
    page_size: int = 10,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """对话记录主表唯一 DB builder（API / 预热 Actor 共用）。"""
    if scope is None:
        return list_conversation_questions(
            db,
            project_id,
            run_id=None,
            run_ids=None,
            platform_codes=platform_codes,
            start_at=None,
            end_at=None,
            keyword=keyword,
            prompt_ids=prompt_ids,
            page=page,
            page_size=page_size,
        )

    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) != 1
            else None
        )
        data = list_conversation_questions(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            keyword=keyword,
            prompt_ids=prompt_ids or scope.prompt_ids,
            page=page,
            page_size=page_size,
            _pre_resolved_scope=scope,
        )
        return data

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
        prompt_ids=prompt_ids,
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
    prompt_ids: Collection[int] | None = None,
    page: int = 1,
    page_size: int = 10,
    _pre_resolved_scope: ObservationScope | None = None,
) -> dict[str, Any]:
    """AI 对话记录主表：一行 = 一条平台 Observation（all_valid）。"""
    platform_codes = _normalize_platform_codes(platform_codes)
    if _pre_resolved_scope is not None:
        project = require_active_project(db, project_id)
        scope = _pre_resolved_scope
        # Multi-run period/cohort: do not force single_run just because anchor run_id is set.
        mode = resolve_scope_mode(
            run_id=run_id if run_ids is None else None,
            start_at=start_at,
            end_at=end_at,
            latest_snapshot=False,
        )
        data_scope = observation_scope_payload(
            scope,
            mode=mode,
            timezone=project.timezone,
            start_at=start_at,
            end_at=end_at,
        )
    else:
        project, scope, data_scope = _resolve_conversation_observation_scope(
            db,
            project_id,
            run_id=run_id,
            run_ids=run_ids,
            platform_codes=platform_codes,
            prompt_ids=prompt_ids,
            start_at=start_at,
            end_at=end_at,
        )

    empty = {
        "run_id": scope.eligible.anchor_run_id,
        "items": [],
        "total": 0,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }
    if not scope.eligible.run_ids:
        return empty

    # Keyword filter via Prompt join when needed.
    filtered_prompt_ids = scope.prompt_ids
    if keyword and keyword.strip():
        prompt_stmt = select(Prompt.id).where(
            Prompt.is_deleted.is_(False),
            Prompt.prompt_text.ilike(f"%{keyword.strip()}%"),
        )
        if filtered_prompt_ids is not None:
            prompt_stmt = prompt_stmt.where(
                Prompt.id.in_(filtered_prompt_ids or (-1,))
            )
        matched = list(db.execute(prompt_stmt).scalars().all())
        filtered_prompt_ids = tuple(matched)

    use_time_filter = (
        start_at is not None or end_at is not None
    ) and (
        (run_ids is None and run_id is not None)
        or (run_ids is not None and len(tuple(run_ids)) == 1)
    )
    observations, total = load_observation_page(
        db,
        project_id=project_id,
        run_ids=scope.eligible.run_ids,
        prompt_ids=filtered_prompt_ids,
        platform_codes=scope.platform_codes
        if scope.platform_codes is not None
        else (tuple(platform_codes) if platform_codes else None),
        start_at=start_at if use_time_filter else None,
        end_at=end_at if use_time_filter else None,
        page=page,
        page_size=page_size,
    )
    if not observations:
        empty["total"] = total
        return empty

    children = load_observation_children(db, tuple(row.id for row in observations))
    target = _load_target_brand(db, project_id)
    prompts_by_id = _load_prompts_by_ids(
        db, [observation.prompt_id for observation in observations]
    )
    runs_by_id = _load_runs_by_ids(
        db, [observation.run_id for observation in observations]
    )
    platforms_by_code = _load_platforms_by_codes(
        db, [observation.platform_code for observation in observations]
    )
    keywords_by_id = _load_core_keywords_by_ids(
        db,
        [
            prompts_by_id[observation.prompt_id].core_keyword_id
            for observation in observations
            if observation.prompt_id in prompts_by_id
            and prompts_by_id[observation.prompt_id].core_keyword_id is not None
        ],
    )

    items: list[dict[str, Any]] = []
    for observation in observations:
        prompt = prompts_by_id.get(observation.prompt_id)
        if prompt is None:
            continue
        core_keyword = None
        if prompt.core_keyword_id is not None:
            core_keyword = keywords_by_id.get(prompt.core_keyword_id)
        items.append(
            _serialize_observation_conversation_record(
                observation,
                prompt=prompt,
                target_brand_id=target.id,
                children=children[observation.id],
                platform=platforms_by_code.get(observation.platform_code),
                core_keyword=core_keyword,
                run=runs_by_id.get(observation.run_id),
            )
        )

    top_run_id = scope.eligible.anchor_run_id
    if run_ids is None and run_id is None and start_at is None and end_at is None:
        # Full-history envelope keeps top-level run_id null (legacy contract).
        top_run_id = None
        data_scope = None

    return {
        "run_id": top_run_id,
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }


def _answer_record_filter_conditions(
    *,
    project_id: int,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None,
) -> tuple[list[Any], bool]:
    """构建回答粒度主表过滤条件；返回 (conditions, join_monitor_run)。"""
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        prompt_ids_condition,
    )

    use_project = run_id is None and run_ids is None
    conditions = _answer_filter_conditions(
        run_id=run_id if run_ids is None else None,
        run_ids=run_ids,
        project_id=project_id if use_project else None,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    # 与指标口径 is_valid_answer 对齐：仅成功任务且 normalized_text 非空
    conditions.extend(
        [
            Prompt.is_deleted.is_(False),
            QueryTask.status == "success",
            func.length(func.trim(func.coalesce(Answer.normalized_text, ""))) > 0,
            *prompt_ids_condition(prompt_ids=prompt_ids),
        ]
    )
    if keyword and keyword.strip():
        conditions.append(Prompt.prompt_text.ilike(f"%{keyword.strip()}%"))
    return conditions, use_project


def _count_matching_answer_records(
    db: Session,
    *,
    project_id: int,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None,
) -> int:
    conditions, join_monitor_run = _answer_record_filter_conditions(
        project_id=project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    stmt = (
        select(func.count(Answer.id))
        .select_from(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .join(Prompt, Prompt.id == Answer.prompt_id)
    )
    if join_monitor_run:
        stmt = stmt.join(MonitorRun, MonitorRun.id == QueryTask.run_id)
    return db.scalar(stmt.where(*conditions)) or 0


def _load_matching_answer_records_page(
    db: Session,
    *,
    project_id: int,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    prompt_ids: Collection[int] | None,
    page: int,
    page_size: int,
) -> list[Answer]:
    conditions, join_monitor_run = _answer_record_filter_conditions(
        project_id=project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    stmt = (
        select(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .join(Prompt, Prompt.id == Answer.prompt_id)
    )
    if join_monitor_run:
        stmt = stmt.join(MonitorRun, MonitorRun.id == QueryTask.run_id)
    return list(
        db.execute(
            stmt.where(*conditions)
            .options(
                selectinload(Answer.brand_results),
                selectinload(Answer.task),
            )
            .order_by(Answer.collected_at.desc(), Answer.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )


def _load_platforms_by_codes(
    db: Session, platform_codes: Collection[str]
) -> dict[str, AIPlatform]:
    codes = list({code for code in platform_codes if code})
    if not codes:
        return {}
    platforms = list(
        db.execute(select(AIPlatform).where(AIPlatform.platform_code.in_(codes)))
        .scalars()
        .all()
    )
    return {platform.platform_code: platform for platform in platforms}


def _load_core_keywords_by_ids(
    db: Session, keyword_ids: Collection[int]
) -> dict[int, CoreKeyword]:
    ids = list({int(value) for value in keyword_ids if value is not None})
    if not ids:
        return {}
    keywords = list(
        db.execute(
            select(CoreKeyword).where(
                CoreKeyword.id.in_(ids),
                CoreKeyword.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {keyword.id: keyword for keyword in keywords}


def _resolve_record_brand_mention(
    answer: Answer,
    *,
    target_brand_id: int,
) -> tuple[bool, str | None]:
    """目标品牌是否提及，以及列表展示用情绪（未提及时为 null）。"""
    brand_result = next(
        (
            result
            for result in answer.brand_results
            if result.brand_id == target_brand_id
        ),
        None,
    )
    if brand_result is None or not brand_result.is_mentioned:
        return False, None
    sentiment = (brand_result.sentiment or "").strip().lower() or None
    if sentiment is None:
        provider = (answer.provider_sentiment or "").strip().lower() or None
        sentiment = provider
    return True, sentiment


def _serialize_conversation_record(
    answer: Answer,
    *,
    prompt: Prompt,
    target_brand_id: int,
    platform: AIPlatform | None,
    core_keyword: CoreKeyword | None,
    run: MonitorRun | None,
) -> dict[str, Any]:
    if platform is not None:
        endpoint = serialize_platform_endpoint_summary(platform)
        platform_name = str(endpoint["platform_name"])
        endpoint_type = endpoint["endpoint_type"]
        if isinstance(endpoint_type, PlatformEndpointType):
            endpoint_type_value = endpoint_type.value
        else:
            endpoint_type_value = str(endpoint_type)
        logo_url = endpoint.get("logo_url")
    else:
        platform_name = answer.platform_code
        endpoint_type_value = PlatformEndpointType.WEB.value
        logo_url = None

    mentioned, sentiment = _resolve_record_brand_mention(
        answer, target_brand_id=target_brand_id
    )
    run_id = answer.task.run_id
    return {
        "answer_id": answer.id,
        "run_id": run_id,
        "run_no": run.run_no if run is not None else None,
        "platform_code": answer.platform_code,
        "platform_name": platform_name,
        "endpoint_type": endpoint_type_value,
        "endpoint_type_label": _ENDPOINT_TYPE_SHORT_LABELS.get(
            endpoint_type_value, "网页"
        ),
        "logo_url": logo_url,
        "prompt_id": prompt.id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "prompt_type_label": resolve_prompt_type_label(prompt.prompt_type),
        "core_keyword_id": prompt.core_keyword_id,
        "core_keyword": core_keyword.keyword if core_keyword is not None else None,
        "collected_at": answer.collected_at,
        "is_brand_mentioned": mentioned,
        "sentiment": sentiment,
    }


def list_conversation_question_aggregates(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
    page: int = 1,
    page_size: int = 10,
    include_question_metrics: bool = True,
) -> dict[str, Any]:
    """按问题聚合对话记录（Dashboard recent_questions 等内部复用）。

    - 显式传入 `run_ids`（含空）：期间 / Dashboard 路径，按 prompt 跨 Run 汇总
    - 未传 `run_ids` 且未传 `run_id`：项目全历史，一行 = (run × prompt)
    - 仅传 `run_id`：限定单 Run，仍按 (run × prompt) 行结构返回
    - ``include_question_metrics=False``（总览预览内部使用）：问题行只返回五个基础字段，
      跳过 contains_brand 解析与全部问题/平台指标计算；独立对话接口保持默认完整数据。
    """
    require_active_project(db, project_id)
    platform_codes = _normalize_platform_codes(platform_codes)
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        resolve_filtered_prompt_ids,
    )

    prompt_ids = resolve_filtered_prompt_ids(
        db, project_id, prompt_ids=prompt_ids
    )

    if run_ids is not None:
        return _list_conversation_questions_for_runs(
            db,
            project_id,
            run_id=run_id,
            selected_run_ids=_normalize_run_ids(run_ids=run_ids),
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
            keyword=keyword,
            prompt_ids=prompt_ids,
            page=page,
            page_size=page_size,
            include_question_metrics=include_question_metrics,
        )

    scoped_run_id: int | None = None
    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
        scoped_run_id = run.id

    total = _count_matching_question_pairs(
        db,
        project_id=project_id,
        run_id=scoped_run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
    )
    pairs = _load_matching_question_pairs_page(
        db,
        project_id=project_id,
        run_id=scoped_run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        prompt_ids=prompt_ids,
        page=page,
        page_size=page_size,
    )
    if not pairs:
        return {
            "run_id": scoped_run_id,
            "items": [],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    target = _load_target_brand(db, project_id)
    prompts_by_id = _load_prompts_by_ids(
        db, [prompt_id for _, prompt_id in pairs]
    )
    runs_by_id = _load_runs_by_ids(db, [pair_run_id for pair_run_id, _ in pairs])
    answers = _load_summary_answers_for_pairs(
        db,
        pairs=pairs,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    grouped: dict[tuple[int, int], list[Answer]] = defaultdict(list)
    for answer in answers:
        if answer.task is None:
            continue
        grouped[(answer.task.run_id, answer.prompt_id)].append(answer)

    rows: list[dict[str, Any]] = []
    for pair_run_id, prompt_id in pairs:
        prompt = prompts_by_id.get(prompt_id)
        run = runs_by_id.get(pair_run_id)
        if prompt is None or run is None:
            continue
        rows.append(
            _build_question_row(
                prompt=prompt,
                run_id=pair_run_id,
                answers=grouped.get((pair_run_id, prompt_id), []),
                target_brand_id=target.id,
                platform_codes=platform_codes,
                collection_source=run.collection_source,
                include_question_metrics=include_question_metrics,
            )
        )
    return {
        "run_id": scoped_run_id,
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
    run_id: int,
    run_no: str | None = None,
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
    return {
        "answer_id": answer.id,
        "run_id": run_id,
        "run_no": run_no,
        "platform_code": answer.platform_code,
        "prompt_id": answer.prompt_id,
        "prompt_text": prompt.prompt_text,
        "prompt_type": prompt.prompt_type,
        "prompt_type_label": resolve_prompt_type_label(prompt.prompt_type),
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
    """返回指定问题下各平台 Observation 详情（all_valid）。"""
    platform_codes = _normalize_platform_codes(platform_codes)
    project, scope, data_scope = _resolve_conversation_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=[prompt_id],
        start_at=start_at,
        end_at=end_at,
    )
    empty = {
        "run_id": scope.eligible.anchor_run_id,
        "prompt_id": prompt_id,
        "contains_brand": False,
        "items": [],
        "total": 0,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }
    if not scope.eligible.run_ids:
        return empty

    prompt = _load_prompt_for_project(
        db,
        project_id=project_id,
        prompt_id=prompt_id,
    )

    use_time_filter = (
        start_at is not None or end_at is not None
    ) and (
        (run_ids is None and run_id is not None)
        or (run_ids is not None and len(tuple(run_ids)) == 1)
    )
    observations, total = load_observation_page(
        db,
        project_id=project_id,
        run_ids=scope.eligible.run_ids,
        prompt_ids=(prompt_id,),
        platform_codes=scope.platform_codes
        if scope.platform_codes is not None
        else (tuple(platform_codes) if platform_codes else None),
        start_at=start_at if use_time_filter else None,
        end_at=end_at if use_time_filter else None,
        page=page,
        page_size=page_size,
    )

    # contains_brand：同一 Prompt 下全部 all_valid Observation 快照一致性。
    all_obs, _ = load_observation_page(
        db,
        project_id=project_id,
        run_ids=scope.eligible.run_ids,
        prompt_ids=(prompt_id,),
        platform_codes=None,
        start_at=start_at if use_time_filter else None,
        end_at=end_at if use_time_filter else None,
        page=1,
        page_size=10_000,
    )
    contains_flags = {bool(row.contains_brand) for row in all_obs}
    if len(contains_flags) > 1:
        raise BusinessException(
            code=42200,
            message="contains_brand 快照跨平台不一致，无法判定该问题是否为品牌导向",
        )
    contains_brand = next(iter(contains_flags)) if contains_flags else False

    children = load_observation_children(db, tuple(row.id for row in observations))
    runs_by_id = _load_runs_by_ids(
        db, [observation.run_id for observation in observations]
    )
    default_source = (
        scope.eligible.versions.collection_source
        if scope.eligible.versions is not None
        else "official"
    )

    items = [
        _serialize_observation_answer_detail(
            observation,
            prompt=prompt,
            children=children[observation.id],
            collection_source=(
                runs_by_id[observation.run_id].collection_source
                if observation.run_id in runs_by_id
                else default_source
            ),
            run_no=(
                runs_by_id[observation.run_id].run_no
                if observation.run_id in runs_by_id
                else None
            ),
        )
        for observation in observations
    ]
    payload = {
        "run_id": scope.eligible.anchor_run_id,
        "prompt_id": prompt_id,
        "contains_brand": contains_brand,
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }
    if run_ids is None and run_id is None and start_at is None and end_at is None:
        payload["run_id"] = None
        payload["data_scope"] = None
    return payload


_EXPORT_BATCH_SIZE = 1000
_CONVERSATION_EXPORT_HEADERS = [
    "AI平台",
    "端点",
    "意图",
    "核心词",
    "问题内容",
    "监测时间",
    "是否提及品牌",
    "情绪倾向",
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
    prompt_ids: Collection[int] | None = None,
) -> list[dict[str, Any]]:
    """分批拉取全部匹配回答行，避免导出静默截断。"""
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
            prompt_ids=prompt_ids,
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
    prompt_ids: Collection[int] | None = None,
) -> tuple[list[str], list[list[Any]]]:
    """导出对话记录主表 CSV 行（筛选条件与列表接口一致，列对齐原型）。"""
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
        prompt_ids=prompt_ids,
    ):
        sentiment = item.get("sentiment")
        sentiment_label = (
            _SENTIMENT_EXPORT_LABELS.get(str(sentiment), str(sentiment))
            if sentiment
            else ""
        )
        rows.append(
            [
                item.get("platform_name") or item.get("platform_code") or "",
                item.get("endpoint_type_label") or "",
                item.get("prompt_type_label")
                or resolve_prompt_type_label(item.get("prompt_type")),
                item.get("core_keyword") or "",
                item.get("prompt_text") or "",
                format_export_datetime(item.get("collected_at")),
                "是" if item.get("is_brand_mentioned") else "否",
                sentiment_label,
            ]
        )
    return _CONVERSATION_EXPORT_HEADERS, rows
