"""答案采集结果服务（读路径：eligible Observation）。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import CoreKeyword, Prompt
from app.geo_monitoring.observation_models import (
    MAX_FACT_ID,
    MIN_FACT_ID,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import core_keywords as core_keyword_repo
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.schemas import (
    AnswerDetailRead,
    AnswerRead,
    BrandResultRead,
    CitationRead,
)
from app.geo_monitoring.services.answer_metadata import (
    build_answer_metadata_fields,
    truncate_text,
)
from app.geo_monitoring.services.metadata import resolve_prompt_type_label
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)


def require_fact_answer_id(answer_id: int) -> int:
    """Validate 12-digit Observation ID used as compatible answer_id."""
    if answer_id < MIN_FACT_ID or answer_id > MAX_FACT_ID:
        raise BusinessException(message="答案 ID 非法", code=42200, status_code=422)
    return answer_id


@dataclass
class ObservationChildren:
    citations: list[ObservationCitation] = field(default_factory=list)
    brands: list[tuple[ObservationBrand, RunBrandScope]] = field(default_factory=list)


def load_observation_children(
    db: Session, observation_ids: tuple[int, ...]
) -> dict[int, ObservationChildren]:
    """Batch-load citations and brand facts for Observation IDs (no lazy N+1)."""
    ids = list(dict.fromkeys(int(value) for value in observation_ids if value))
    result: dict[int, ObservationChildren] = {
        observation_id: ObservationChildren() for observation_id in ids
    }
    if not ids:
        return result

    citations = list(
        db.execute(
            select(ObservationCitation)
            .where(ObservationCitation.observation_id.in_(ids))
            .order_by(
                ObservationCitation.observation_id,
                ObservationCitation.citation_no,
            )
        )
        .scalars()
        .all()
    )
    for row in citations:
        result[row.observation_id].citations.append(row)

    brand_rows = list(
        db.execute(
            select(ObservationBrand, RunBrandScope)
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(ObservationBrand.observation_id.in_(ids))
            .order_by(ObservationBrand.observation_id, ObservationBrand.id)
        ).all()
    )
    for brand, scope in brand_rows:
        result[brand.observation_id].brands.append((brand, scope))
    return result


def _observation_all_valid_conditions(
    *,
    project_id: int | None = None,
    run_ids: tuple[int, ...] | None = None,
    prompt_ids: tuple[int, ...] | None = None,
    platform_codes: tuple[str, ...] | None = None,
    start_at=None,
    end_at=None,
) -> list[Any]:
    conditions: list[Any] = [
        Observation.status == "success",
        Observation.is_valid.is_(True),
    ]
    if project_id is not None:
        conditions.append(Observation.project_id == project_id)
    if run_ids is not None:
        conditions.append(Observation.run_id.in_(run_ids or (-1,)))
    if prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(prompt_ids or (-1,)))
    if platform_codes is not None:
        conditions.append(Observation.platform_code.in_(platform_codes or ("__none__",)))
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at <= end_at)
    return conditions


def load_observation_page(
    db: Session,
    *,
    project_id: int | None = None,
    run_ids: tuple[int, ...] | None = None,
    prompt_ids: tuple[int, ...] | None = None,
    platform_codes: tuple[str, ...] | None = None,
    start_at=None,
    end_at=None,
    page: int = 1,
    page_size: int = 10,
    order_desc: bool = True,
) -> tuple[list[Observation], int]:
    conditions = _observation_all_valid_conditions(
        project_id=project_id,
        run_ids=run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    total = (
        db.scalar(
            select(func.count()).select_from(Observation).where(*conditions)
        )
        or 0
    )
    order = (
        (Observation.collected_at.desc(), Observation.id.desc())
        if order_desc
        else (Observation.collected_at.asc(), Observation.id.asc())
    )
    rows = list(
        db.execute(
            select(Observation)
            .where(*conditions)
            .order_by(*order)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def _load_prompts_by_ids(db: Session, prompt_ids: set[int]) -> dict[int, Prompt]:
    if not prompt_ids:
        return {}
    rows = (
        db.execute(
            select(Prompt).where(
                Prompt.id.in_(prompt_ids),
                Prompt.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {prompt.id: prompt for prompt in rows}


def serialize_observation_citations(
    observation_id: int, citations: list[ObservationCitation]
) -> list[CitationRead]:
    return [
        CitationRead(
            id=row.id,
            answer_id=observation_id,
            citation_no=row.citation_no,
            title=row.title,
            url=row.url,
            domain=row.domain,
            source_type=row.source_type,
            quoted_text=row.quoted_text,
            site_name=row.site_name,
            icon_url=row.icon_url,
            is_citation=row.is_citation,
        )
        for row in citations
    ]


def _serialize_citations(
    observation_id: int, citations: list[ObservationCitation]
) -> list[CitationRead]:
    return serialize_observation_citations(observation_id, citations)


def _serialize_brand_results(
    observation_id: int,
    brands: list[tuple[ObservationBrand, RunBrandScope]],
) -> list[BrandResultRead]:
    rows: list[BrandResultRead] = []
    for brand, scope in brands:
        configured_id = scope.configured_brand_id_snapshot
        identity_id = None
        if scope.brand_role == "provider_only" or configured_id is None:
            identity_id = scope.brand_identity_id
        rows.append(
            BrandResultRead(
                id=brand.id,
                answer_id=observation_id,
                brand_id=configured_id,
                brand_identity_id=identity_id,
                is_mentioned=brand.is_mentioned,
                mention_count=brand.mention_count,
                first_position=brand.first_position,
                sentiment=brand.sentiment_label,
                context_json={},
                brand_name=scope.display_name_snapshot,
                rank=brand.rank_no,
            )
        )
    return rows


def serialize_observation_answer_detail(
    observation: Observation,
    children: ObservationChildren,
    *,
    prompt: Prompt,
    core_keyword: CoreKeyword | None = None,
) -> AnswerDetailRead:
    metadata = build_answer_metadata_fields(observation.raw_response_json)
    reasoning_content = observation.reasoning_content
    reasoning_summary = observation.reasoning_summary
    reasoning_text = (
        truncate_text(reasoning_content)
        if reasoning_content is not None
        else metadata["reasoning_text"]
    )
    search_keywords = observation.search_keywords
    if isinstance(search_keywords, dict):
        search_keywords = list(search_keywords.values())
    elif not isinstance(search_keywords, list):
        search_keywords = metadata["search_keywords"]

    collected_at = observation.collected_at
    stamp = collected_at
    if stamp is None:
        from app.core.timezone import now_store

        stamp = now_store()
    return AnswerDetailRead(
        id=observation.id,
        answer_id=observation.id,
        task_id=None,
        platform_code=observation.platform_code,
        prompt_id=observation.prompt_id,
        raw_text=observation.raw_text or "",
        normalized_text=observation.normalized_text,
        model_name=observation.model_name,
        prompt_tokens=int(observation.prompt_tokens or 0),
        completion_tokens=int(observation.completion_tokens or 0),
        total_tokens=int(observation.total_tokens or 0),
        latency_ms=observation.latency_ms,
        collected_at=stamp,
        page_screenshot_url=observation.page_screenshot_url,
        provider_sentiment=observation.provider_sentiment,
        citations=_serialize_citations(observation.id, children.citations),
        created_at=stamp,
        updated_at=stamp,
        prompt_text=prompt.prompt_text,
        prompt_type=prompt.prompt_type,
        prompt_type_label=resolve_prompt_type_label(prompt.prompt_type),
        core_keyword_id=core_keyword.id if core_keyword is not None else None,
        core_keyword=core_keyword.keyword if core_keyword is not None else None,
        reasoning_text=reasoning_text,
        reasoning_summary=reasoning_summary,
        reasoning_content=reasoning_content,
        search_keywords=list(search_keywords or []),
        raw_response_safe=metadata["raw_response_safe"],
        brand_results=_serialize_brand_results(observation.id, children.brands),
    )


def serialize_observation_answer_read(
    observation: Observation,
    children: ObservationChildren,
) -> AnswerRead:
    stamp = observation.collected_at
    if stamp is None:
        from app.core.timezone import now_store

        stamp = now_store()
    return AnswerRead(
        id=observation.id,
        answer_id=observation.id,
        task_id=None,
        platform_code=observation.platform_code,
        prompt_id=observation.prompt_id,
        raw_text=observation.raw_text or "",
        normalized_text=observation.normalized_text,
        model_name=observation.model_name,
        prompt_tokens=int(observation.prompt_tokens or 0),
        completion_tokens=int(observation.completion_tokens or 0),
        total_tokens=int(observation.total_tokens or 0),
        latency_ms=observation.latency_ms,
        collected_at=stamp,
        page_screenshot_url=observation.page_screenshot_url,
        provider_sentiment=observation.provider_sentiment,
        citations=_serialize_citations(observation.id, children.citations),
        created_at=stamp,
        updated_at=stamp,
    )


def _require_eligible_observation(db: Session, answer_id: int) -> Observation:
    require_fact_answer_id(answer_id)
    observation = observation_repo.get_by_id(db, answer_id)
    if (
        observation is None
        or observation.status != "success"
        or not observation.is_valid
    ):
        raise BusinessException(message="答案不存在", code=40400)
    # Observation must belong to an eligible run cohort for its project.
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=observation.project_id,
            run_id=observation.run_id,
            latest_snapshot=False,
        ),
    )
    if observation.run_id not in scope.eligible.run_ids:
        raise BusinessException(message="答案不存在", code=40400)
    return observation


def get_answer_detail(db: Session, answer_id: int) -> AnswerDetailRead:
    observation = _require_eligible_observation(db, answer_id)
    children = load_observation_children(db, (observation.id,))
    prompt = _load_prompts_by_ids(db, {observation.prompt_id}).get(observation.prompt_id)
    if prompt is None:
        raise BusinessException(message="监测问题不存在", code=40400)
    keywords_by_id = {
        keyword.id: keyword
        for keyword in core_keyword_repo.list_by_ids(
            db,
            [prompt.core_keyword_id] if prompt.core_keyword_id is not None else [],
        )
    }
    return serialize_observation_answer_detail(
        observation,
        children[observation.id],
        prompt=prompt,
        core_keyword=keywords_by_id.get(prompt.core_keyword_id),
    )


def list_answer_details(db: Session, answer_ids: list[int]) -> list[AnswerDetailRead]:
    ordered_unique: list[int] = []
    seen: set[int] = set()
    for answer_id in answer_ids:
        require_fact_answer_id(answer_id)
        if answer_id in seen:
            continue
        seen.add(answer_id)
        ordered_unique.append(answer_id)
    if not ordered_unique:
        raise BusinessException(message="答案不存在", code=40400)

    observations = list(
        db.execute(
            select(Observation).where(
                Observation.id.in_(ordered_unique),
                Observation.status == "success",
                Observation.is_valid.is_(True),
            )
        )
        .scalars()
        .all()
    )
    by_id = {row.id: row for row in observations}
    # Filter to eligible runs per project.
    eligible_ids: set[int] = set()
    by_project: dict[int, list[Observation]] = defaultdict(list)
    for row in observations:
        by_project[row.project_id].append(row)
    for project_id, rows in by_project.items():
        run_ids = tuple(dict.fromkeys(row.run_id for row in rows))
        for run_id in run_ids:
            try:
                scope = resolve_observation_scope(
                    db,
                    ObservationScopeRequest(
                        project_id=project_id,
                        run_id=run_id,
                        latest_snapshot=False,
                    ),
                )
            except BusinessException:
                continue
            allowed = set(scope.eligible.run_ids)
            for row in rows:
                if row.run_id in allowed:
                    eligible_ids.add(row.id)

    children = load_observation_children(db, tuple(eligible_ids))
    prompts_by_id = _load_prompts_by_ids(
        db, {by_id[oid].prompt_id for oid in eligible_ids if oid in by_id}
    )
    keywords_by_id = {
        keyword.id: keyword
        for keyword in core_keyword_repo.list_by_ids(
            db,
            [
                prompt.core_keyword_id
                for prompt in prompts_by_id.values()
                if prompt.core_keyword_id is not None
            ],
        )
    }

    items: list[AnswerDetailRead] = []
    for answer_id in ordered_unique:
        if answer_id not in eligible_ids:
            continue
        observation = by_id[answer_id]
        prompt = prompts_by_id.get(observation.prompt_id)
        if prompt is None:
            continue
        items.append(
            serialize_observation_answer_detail(
                observation,
                children[observation.id],
                prompt=prompt,
                core_keyword=keywords_by_id.get(prompt.core_keyword_id),
            )
        )
    if not items:
        raise BusinessException(message="答案不存在", code=40400)
    return items


def list_run_answers(
    db: Session,
    *,
    run_id: int,
    page: int,
    page_size: int,
) -> tuple[list[AnswerRead], int]:
    run = run_repo.get_by_id(db, run_id)
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    # Explicit run must be eligible; otherwise RUN_NOT_READY.
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=run.project_id,
            run_id=run_id,
            latest_snapshot=False,
        ),
    )
    observations, total = load_observation_page(
        db,
        project_id=run.project_id,
        run_ids=scope.eligible.run_ids,
        page=page,
        page_size=page_size,
    )
    children = load_observation_children(db, tuple(row.id for row in observations))
    items = [
        serialize_observation_answer_read(row, children[row.id])
        for row in observations
    ]
    return items, total
