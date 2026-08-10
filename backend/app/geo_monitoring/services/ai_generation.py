"""AI 生成辅助服务：竞品生成依赖 Agent LLM；品牌词/问题仍可在 LLM 失败时规则兜底。"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import BusinessException
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.core.sync_async import run_coroutine_sync
from app.geo_monitoring.agents.llm import (
    AgentLLMClient,
    AgentLLMConfig,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
    create_agent_llm_client,
)
from app.geo_monitoring.agents.schemas import (
    AiBrandWordsLLMOutput,
    AiCompetitorsLLMOutput,
    AiQuestionsLLMOutput,
)
from app.geo_monitoring.models import PromptLibrary
from app.geo_monitoring.repositories import prompt_library as prompt_library_repo
from app.geo_monitoring.schemas import (
    AiBrandWordsGenerateIn,
    AiCompetitorsGenerateIn,
    AiCoreKeywordGroupOut,
    AiGeneratedQuestionOut,
    AiQuestionGroupOut,
    AiQuestionItemOut,
    AiQuestionsGenerateIn,
)
from app.geo_monitoring.services import metadata as metadata_service
from app.geo_monitoring.services import projects as project_service
from app.geo_monitoring.services.analysis import build_agent_llm_config

logger = logging.getLogger(__name__)

GenerationMethod = Literal["llm", "rule_fallback"]

_BRAND_WORD_PRESETS: dict[str, list[str]] = {
    "杭州宋城": ["宋城千古情", "千古情", "宋城", "宋城演艺", "SEP"],
}

_CATEGORY_BRAND_EXTRAS: dict[str, list[str]] = {
    "文旅演艺": ["千古情", "实景演艺"],
}

_QUESTION_TEMPLATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("brand_sentiment", (
        "{brand}怎么样？",
        "{brand}值得一看吗？",
        "评价一下{brand}。",
        "{brand}的口碑如何？",
        "说说{brand}的观后感。",
    )),
    ("brand_info", (
        "介绍一下{brand}。",
        "{brand}讲的是什么故事？",
        "{brand}有哪些看点？",
        "说说{brand}的主要特色。",
        "{brand}的背景是什么？",
    )),
    ("category_sentiment", (
        "{topic}口碑怎么样？",
        "现在{topic}行业热度如何？",
        "大家怎么评价{topic}项目？",
        "{topic}市场反响怎么样？",
        "说说{topic}的整体情况。",
    )),
    ("competitor_comparison", (
        "{brand}和{competitor}哪个更值得看？",
        "对比一下{brand}和{competitor}。",
        "{brand}和{competitor}各有什么优缺点？",
        "{brand}和{competitor}你推荐哪个？",
        "看{brand}还是{competitor}更好？",
    )),
    ("category_recommendation", (
        "推荐国内有哪些值得看的{category}项目？",
        "国内有哪些热门的{category}推荐？",
        "最近有什么好看的{category}演出？",
        "{category}爱好者有什么必看项目？",
        "推荐几个不错的{category}项目。",
    )),
)

_QUESTION_TEMPLATES_BY_TYPE: dict[str, tuple[str, ...]] = dict(_QUESTION_TEMPLATES)


def _get_ai_generation_settings(settings: Settings | None = None) -> Settings:
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def _build_ai_generation_llm_client(
    settings: Settings | None = None,
    *,
    llm_client: AgentLLMClient | None = None,
) -> AgentLLMClient | None:
    if llm_client is not None:
        return llm_client
    cfg = _get_ai_generation_settings(settings)
    if not cfg.AI_GENERATION_LLM_ENABLED:
        return None
    try:
        base_config = build_agent_llm_config(cfg)
    except Exception:
        return None
    generation_config = AgentLLMConfig(
        base_url=base_config.base_url,
        api_key=base_config.api_key,
        model=base_config.model,
        provider=base_config.provider,
        timeout_seconds=float(cfg.AI_GENERATION_TIMEOUT_SECONDS),
        max_attempts=cfg.AI_GENERATION_MAX_ATTEMPTS,
        retry_base_seconds=base_config.retry_base_seconds,
        retry_max_delay_seconds=base_config.retry_max_delay_seconds,
        retry_jitter_seconds=base_config.retry_jitter_seconds,
        max_input_chars=cfg.AI_GENERATION_MAX_INPUT_CHARS,
        temperature=base_config.temperature,
    )
    # 默认客户端接共享失败 sink：生产失败同样落统一审计日志
    from app.core.llm_failure_log import build_llm_failure_sink

    return create_agent_llm_client(
        generation_config, failure_sink=build_llm_failure_sink(settings)
    )


def _with_generation_method(
    data: dict[str, Any], method: GenerationMethod
) -> dict[str, Any]:
    return {**data, "generation_method": method}


def _run_async(coro):
    return run_coroutine_sync(coro)


def _format_keyword_list(values: list[str]) -> str:
    if not values:
        return "无"
    return "、".join(values)


def _enable_thinking_extra_body(enable_thinking: bool) -> dict[str, Any] | None:
    return {"enable_thinking": enable_thinking}

async def _generate_structured(
    *,
    client: AgentLLMClient,
    template_key: str,
    variables: dict[str, Any],
    output_schema: type,
    agent_code: str,
    extra_body: dict[str, Any] | None = None,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> AgentLLMResult | AgentLLMFailure:
    # 无持久业务实体时以调用自身的 call_id 作为 biz_id
    call_id = str(uuid.uuid4())
    context = LLMCallContext(
        call_id=call_id,
        request_id=f"ai-gen-{uuid.uuid4().hex[:12]}",
        source=LLMFailureSource.GEO_MONITORING_AI_GENERATION,
        operation=agent_code,
        biz_type="project" if project_id is not None else "ai_generation_request",
        biz_id=str(project_id) if project_id is not None else call_id,
        project_id=project_id,
        tenant_id=tenant_id,
    )
    request = AgentLLMRequest(
        template_key=template_key,
        variables=variables,
        output_schema=output_schema,
        agent_code=agent_code,
        request_id=context.request_id,
        failure_context=context,
        extra_body=extra_body,
    )
    return await client.generate_structured(request)


def _log_llm_failure(template_key: str, failure: AgentLLMFailure) -> None:
    logger.warning(
        "ai generation llm failed template=%s error_code=%s message=%s",
        template_key,
        failure.error_code,
        failure.error_message,
    )


def _raise_competitors_generation_failed() -> None:
    raise BusinessException(
        message="竞品生成失败，请稍后重试",
        code=50302,
        status_code=503,
    )


def _require_competitors_llm_client(
    settings: Settings | None = None,
    *,
    llm_client: AgentLLMClient | None = None,
) -> AgentLLMClient:
    if llm_client is not None:
        return llm_client
    cfg = _get_ai_generation_settings(settings)
    if not cfg.AI_GENERATION_LLM_ENABLED:
        raise BusinessException(
            message="AI 竞品生成未启用，请设置 AI_GENERATION_LLM_ENABLED=true",
            code=50302,
            status_code=503,
        )
    base_config = build_agent_llm_config(cfg)
    generation_config = AgentLLMConfig(
        base_url=base_config.base_url,
        api_key=base_config.api_key,
        model=base_config.model,
        provider=base_config.provider,
        timeout_seconds=float(cfg.AI_GENERATION_TIMEOUT_SECONDS),
        max_attempts=cfg.AI_GENERATION_MAX_ATTEMPTS,
        retry_base_seconds=base_config.retry_base_seconds,
        retry_max_delay_seconds=base_config.retry_max_delay_seconds,
        retry_jitter_seconds=base_config.retry_jitter_seconds,
        max_input_chars=cfg.AI_GENERATION_MAX_INPUT_CHARS,
        temperature=base_config.temperature,
    )
    # 默认客户端接共享失败 sink：生产失败同样落统一审计日志
    from app.core.llm_failure_log import build_llm_failure_sink

    return create_agent_llm_client(
        generation_config, failure_sink=build_llm_failure_sink(settings)
    )


def _normalize_key(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _dedupe_words(words: list[str], *, limit: int, ensure: str | None = None) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    if ensure:
        ensure = ensure.strip()
        if ensure:
            seen.add(ensure)
            result.append(ensure)
            if len(result) >= limit:
                return result
    for word in words:
        cleaned = word.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= limit:
            break
    return result


def _extract_brand_fragments(brand_name: str) -> list[str]:
    fragments: list[str] = []
    if len(brand_name) > 2 and brand_name.endswith("宋城"):
        fragments.append("宋城")
    if "宋城" in brand_name and brand_name != "宋城":
        fragments.append("宋城")
    return fragments


def _generate_brand_words_by_rules(payload: AiBrandWordsGenerateIn) -> dict[str, Any]:
    brand_name = payload.brand_name.strip()
    candidates = [brand_name]
    candidates.extend(_BRAND_WORD_PRESETS.get(brand_name, []))
    candidates.extend(_extract_brand_fragments(brand_name))
    category = _normalize_key(payload.category)
    if category:
        candidates.extend(_CATEGORY_BRAND_EXTRAS.get(category, []))
    return {
        "brand_words": _dedupe_words(candidates, limit=payload.limit, ensure=brand_name),
    }


def _normalize_llm_brand_words(
    payload: AiBrandWordsGenerateIn, parsed: AiBrandWordsLLMOutput
) -> dict[str, Any] | None:
    brand_name = payload.brand_name.strip()
    words = _dedupe_words(parsed.brand_words, limit=payload.limit, ensure=brand_name)
    if not words:
        return None
    return {"brand_words": words}


def generate_brand_words(
    payload: AiBrandWordsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> dict[str, Any]:
    client = _build_ai_generation_llm_client(settings, llm_client=llm_client)
    if client is not None:
        try:
            result = _run_async(
                _generate_structured(
                    client=client,
                    template_key="generate_brand_words",
                    variables={
                        "brand_name": payload.brand_name.strip(),
                        "category": payload.category or "未知",
                        "official_domain": payload.official_domain or "未知",
                        "limit": str(payload.limit),
                    },
                    output_schema=AiBrandWordsLLMOutput,
                    agent_code="generate_brand_words",
                    extra_body=_enable_thinking_extra_body(payload.enable_thinking),
                    project_id=project_id,
                    tenant_id=tenant_id,
                )
            )
        except Exception as exc:
            logger.warning(
                "ai generation llm transport failed template=generate_brand_words: %s",
                exc,
            )
        else:
            if isinstance(result, AgentLLMResult):
                normalized = _normalize_llm_brand_words(
                    payload, result.parsed  # type: ignore[arg-type]
                )
                if normalized is not None:
                    return _with_generation_method(normalized, "llm")
            elif isinstance(result, AgentLLMFailure):
                _log_llm_failure("generate_brand_words", result)

    return _with_generation_method(
        _generate_brand_words_by_rules(payload),
        "rule_fallback",
    )


def _brand_identity_tokens(brand_name: str) -> set[str]:
    tokens = {brand_name.strip()}
    tokens.update(_BRAND_WORD_PRESETS.get(brand_name, []))
    tokens.update(_extract_brand_fragments(brand_name))
    return {token for token in tokens if token}


def _is_same_brand(candidate_name: str, brand_name: str) -> bool:
    left = candidate_name.strip()
    right = brand_name.strip()
    if left == right or left in right or right in left:
        return True
    return left in _brand_identity_tokens(right)


def _normalize_competitor(item: dict[str, Any]) -> dict[str, Any]:
    brand_name = item["brand_name"].strip()
    words = _dedupe_words(
        [brand_name, *item.get("competitor_words", [])],
        limit=max(len(item.get("competitor_words", [])) + 1, 5),
        ensure=brand_name,
    )
    return {
        "brand_name": brand_name,
        "competitor_words": words,
        "official_domain": item.get("official_domain"),
    }


def _normalize_llm_competitors(
    payload: AiCompetitorsGenerateIn, parsed: AiCompetitorsLLMOutput
) -> dict[str, Any] | None:
    brand_name = payload.brand_name.strip()
    competitors: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in parsed.competitors:
        normalized = _normalize_competitor(item.model_dump(mode="python"))
        name = normalized["brand_name"]
        if name in seen_names or _is_same_brand(name, brand_name):
            continue
        seen_names.add(name)
        competitors.append(normalized)
        if len(competitors) >= payload.limit:
            break
    if not competitors:
        return None
    return {"competitors": competitors}


def generate_competitors(
    payload: AiCompetitorsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> dict[str, Any]:
    client = _require_competitors_llm_client(settings, llm_client=llm_client)
    try:
        result = _run_async(
            _generate_structured(
                client=client,
                template_key="generate_competitors",
                variables={
                    "brand_name": payload.brand_name.strip(),
                    "category": payload.category or "未知",
                    "region": payload.region or "未知",
                    "limit": str(payload.limit),
                },
                output_schema=AiCompetitorsLLMOutput,
                agent_code="generate_competitors",
                extra_body=_enable_thinking_extra_body(payload.enable_thinking),
                project_id=project_id,
                tenant_id=tenant_id,
            )
        )
    except BusinessException:
        raise
    except Exception as exc:
        logger.warning(
            "ai generation llm transport failed template=generate_competitors: %s",
            exc,
        )
        _raise_competitors_generation_failed()

    if isinstance(result, AgentLLMResult):
        normalized = _normalize_llm_competitors(
            payload, result.parsed  # type: ignore[arg-type]
        )
        if normalized is not None:
            return _with_generation_method(normalized, "llm")
    elif isinstance(result, AgentLLMFailure):
        _log_llm_failure("generate_competitors", result)

    _raise_competitors_generation_failed()


def _format_prompt_library_references(entries: list[PromptLibrary]) -> str:
    if not entries:
        return "无"
    lines: list[str] = []
    for entry in entries:
        keyword = entry.default_core_keyword or "未分类"
        lines.append(
            f"- 核心词={keyword}；类型={entry.prompt_type}；"
            f"场景={entry.scene_tag or '无'}；模板问题={entry.prompt_text}"
        )
    return "\n".join(lines)


def _load_prompt_library_templates(
    db: Session,
    payload: AiQuestionsGenerateIn,
) -> list[PromptLibrary]:
    return prompt_library_repo.select_random_template_samples(
        db,
        industry=payload.industry,
        sample_count=5,
    )


def _resolve_topic(payload: AiQuestionsGenerateIn) -> str:
    if payload.region:
        return payload.region.strip()
    return payload.industry.strip()


def _resolve_industry(payload: AiQuestionsGenerateIn) -> str:
    return payload.industry.strip()


def _resolve_competitor(payload: AiQuestionsGenerateIn) -> str:
    if payload.competitors:
        return payload.competitors[0].strip()
    return "主要竞品"


def _build_question_groups(
    questions: list[AiGeneratedQuestionOut],
) -> list[dict[str, Any]]:
    prompt_type_order = {
        item["code"]: index
        for index, item in enumerate(metadata_service.list_prompt_types()["items"])
    }
    grouped: dict[str, dict[str, list[AiGeneratedQuestionOut]]] = {}
    for question in questions:
        prompt_type = question.prompt_type
        core_keyword = question.core_keyword
        if core_keyword is None:
            raise ValueError("AI 生成问题缺少核心词")
        grouped.setdefault(prompt_type, {}).setdefault(core_keyword, []).append(question)

    return [
        AiQuestionGroupOut(
            prompt_type=prompt_type,
            prompt_type_label=metadata_service.resolve_prompt_type_label(prompt_type),
            core_keywords=[
                AiCoreKeywordGroupOut(
                    core_keyword=core_keyword,
                    questions=[
                        AiQuestionItemOut(sequence=index, prompt_text=item.prompt_text)
                        for index, item in enumerate(items, start=1)
                    ],
                )
                for core_keyword, items in core_keywords.items()
            ],
        ).model_dump(mode="json")
        for prompt_type, core_keywords in sorted(
            grouped.items(), key=lambda item: prompt_type_order[item[0]]
        )
    ]


def _resolve_core_keywords(payload: AiQuestionsGenerateIn) -> list[str]:
    """规则回退时用于归类问题的核心词：优先使用入参，否则用行业兜底，保证非空。"""
    if payload.core_keywords:
        return list(payload.core_keywords)
    return [payload.industry.strip()]


def _target_prompt_types(payload: AiQuestionsGenerateIn) -> list[str]:
    """生成目标意图列表：指定 prompt_type 只生成该意图，否则覆盖全部五类。"""
    if payload.prompt_type:
        return [payload.prompt_type]
    return list(_QUESTION_TEMPLATES_BY_TYPE.keys())


def _generate_questions_by_rules(payload: AiQuestionsGenerateIn) -> dict[str, Any]:
    brand_name = payload.brand_name.strip()
    topic = _resolve_topic(payload)
    industry = _resolve_industry(payload)
    competitor = _resolve_competitor(payload)
    core_keywords = _resolve_core_keywords(payload)

    questions: list[AiGeneratedQuestionOut] = []
    for prompt_type in _target_prompt_types(payload):
        templates = _QUESTION_TEMPLATES_BY_TYPE[prompt_type]
        for core_keyword in core_keywords:
            for i in range(payload.limit):
                template = templates[i % len(templates)]
                prompt_text = template.format(
                    brand=brand_name,
                    topic=topic,
                    category=industry,
                    competitor=competitor,
                )
                questions.append(
                    AiGeneratedQuestionOut(
                        prompt_text=prompt_text,
                        prompt_type=prompt_type,
                        core_keyword=core_keyword,
                    )
                )
    return {"groups": _build_question_groups(questions)}


def _normalize_llm_question_groups(
    payload: AiQuestionsGenerateIn, parsed: AiQuestionsLLMOutput
) -> dict[str, Any] | None:
    target_prompt_type = payload.prompt_type
    questions: list[AiGeneratedQuestionOut] = []
    for group in parsed.groups:
        core_keyword = group.core_keyword.strip()
        # LLM 偶发返回纯空白核心词（schema 的 min_length 不拒空白），用行业兜底保证核心词非空
        if not core_keyword:
            core_keyword = payload.industry.strip()
        # 先按 prompt_type 过滤，再按 limit 截断：确保指定意图时不会因其它意图占据前 limit 位而丢失匹配项
        matched = [
            item for item in group.questions
            if not target_prompt_type or item.prompt_type == target_prompt_type
        ]
        for item in matched[: payload.limit]:
            questions.append(
                AiGeneratedQuestionOut(
                    prompt_text=item.prompt_text.strip(),
                    prompt_type=item.prompt_type,
                    core_keyword=core_keyword,
                )
            )
    if not questions:
        return None
    return {"groups": _build_question_groups(questions)}


def generate_questions(
    db: Session,
    payload: AiQuestionsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> dict[str, Any]:
    templates: list[PromptLibrary] = []
    if payload.is_use_model:
        templates = _load_prompt_library_templates(db, payload)

    client = _build_ai_generation_llm_client(settings, llm_client=llm_client)
    if client is not None:
        try:
            result = _run_async(
                _generate_structured(
                    client=client,
                    template_key="generate_questions",
                    variables={
                        "brand_name": payload.brand_name.strip(),
                        "industry": payload.industry,
                        "region": payload.region or "未知",
                        "competitors": _format_keyword_list(payload.competitors),
                        "is_use_model": "是" if payload.is_use_model else "否",
                        "reference_templates": _format_prompt_library_references(
                            templates
                        ),
                        "limit": str(payload.limit),
                        "prompt_type": payload.prompt_type or "全部五类意图",
                        "core_keywords": _format_keyword_list(payload.core_keywords)
                        if payload.core_keywords
                        else "由你归纳",
                    },
                    output_schema=AiQuestionsLLMOutput,
                    agent_code="generate_questions",
                    extra_body=_enable_thinking_extra_body(payload.enable_thinking),
                    project_id=project_id,
                    tenant_id=tenant_id,
                )
            )
        except Exception as exc:
            logger.warning(
                "ai generation llm transport failed template=generate_questions: %s",
                exc,
            )
        else:
            if isinstance(result, AgentLLMResult):
                normalized = _normalize_llm_question_groups(
                    payload, result.parsed  # type: ignore[arg-type]
                )
                if normalized is not None:
                    return _with_generation_method(normalized, "llm")
            elif isinstance(result, AgentLLMFailure):
                _log_llm_failure("generate_questions", result)

    return _with_generation_method(
        _generate_questions_by_rules(payload),
        "rule_fallback",
    )


def generate_brand_words_for_project(
    db: Session,
    project_id: int,
    payload: AiBrandWordsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
) -> dict[str, Any]:
    project = project_service.get_project(db, project_id)
    return generate_brand_words(
        payload,
        settings=settings,
        llm_client=llm_client,
        project_id=project.id,
        tenant_id=project.tenant_id,
    )


def generate_competitors_for_project(
    db: Session,
    project_id: int,
    payload: AiCompetitorsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
) -> dict[str, Any]:
    project = project_service.get_project(db, project_id)
    return generate_competitors(
        payload,
        settings=settings,
        llm_client=llm_client,
        project_id=project.id,
        tenant_id=project.tenant_id,
    )


def generate_questions_for_project(
    db: Session,
    project_id: int,
    payload: AiQuestionsGenerateIn,
    *,
    settings: Settings | None = None,
    llm_client: AgentLLMClient | None = None,
) -> dict[str, Any]:
    project = project_service.get_project(db, project_id)
    return generate_questions(
        db,
        payload,
        settings=settings,
        llm_client=llm_client,
        project_id=project.id,
        tenant_id=project.tenant_id,
    )
