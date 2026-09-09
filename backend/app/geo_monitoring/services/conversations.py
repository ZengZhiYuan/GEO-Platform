"""AI 对话记录服务：主表按回答粒度，问题聚合供 Dashboard 复用。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.dto import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
)
from app.geo_monitoring.analysis.provider_rankings import (
    rank_source_for,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.repositories import core_keywords as core_keyword_repo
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
                # 手工构造子 scope 必须复制品牌比较范围与指标定义指纹，防止下游静默丢失口径
                brand_comparison_scope=scope.brand_comparison_scope,
                metric_definition_fingerprint=scope.metric_definition_fingerprint,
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
    core_keyword: CoreKeyword | None,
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
        "core_keyword_id": core_keyword.id if core_keyword is not None else None,
        "core_keyword": core_keyword.keyword if core_keyword is not None else None,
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
    keywords = core_keyword_repo.list_by_ids(db, keyword_ids)
    return {keyword.id: keyword for keyword in keywords}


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
    keywords_by_id = _load_core_keywords_by_ids(
        db,
        [prompt.core_keyword_id] if prompt.core_keyword_id is not None else [],
    )
    core_keyword = keywords_by_id.get(prompt.core_keyword_id)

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
            core_keyword=core_keyword,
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
