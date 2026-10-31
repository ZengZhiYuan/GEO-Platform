"""品牌情绪短语提取、指标落库与查询 API 服务。"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import unquote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.id_generator_runtime import next_segment_ids
from app.core.timezone import format_utc_datetime, to_store
from app.geo_monitoring.agents.concurrency import gather_bounded
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import BrandSentimentPhrasesLLMOutput
from app.geo_monitoring.analysis.metric_registry import METRIC_DEFINITIONS
from app.geo_monitoring.analysis.metrics import compute_rate
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorRun,
    Prompt,
)
from app.geo_monitoring.observation_models import (
    BrandIdentityAlias,
    BrandSentimentPhrase,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.repositories.observations import ANALYSIS_STATE_UNSEEN
from app.geo_monitoring.schemas import SentimentLabel
from app.geo_monitoring.services.analysis import build_run_analysis_failure_context
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    SentimentSampleStats,
    aggregate_metrics,
)
from app.geo_monitoring.services.observation_readers import (
    decimal_str,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    observation_scope_payload,
    resolve_observation_scope,
    resolve_scope_mode,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.sentiment_source_schemas import (
    PhraseSourcePage,
    PhraseSourceQuery,
    PhraseSourceSummary,
)
from app.geo_monitoring.services.sentiment_sources import (
    PhraseSourceScope,
    get_phrase_source_summary,
    list_phrase_source_citations,
    list_phrase_sources,
    rebuild_brand_phrase_sources,
)

logger = logging.getLogger(__name__)

AGENT_CODE = "extract_brand_sentiment_phrases"
TEMPLATE_KEY = "extract_brand_sentiment_phrases"
# 版本 2：模力指数 Provider 评价词权威来源；旧 LLM 口径与新 Provider 口径
# 不得进入同一兼容 cohort（读侧 require_sentiment_compatible=True 隔离）。
CURRENT_SENTIMENT_ANALYSIS_VERSION = 2


class LLMClientProtocol(Protocol):
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        ...


def derive_sentiment_label(phrases: Sequence[Any]) -> SentimentLabel:
    """从有效品牌级评价词确定性汇总情感标签（兼容 ORM 对象与 Mapping）。"""
    polarities = set()
    for phrase in phrases:
        if isinstance(phrase, Mapping):
            polarities.add(phrase.get("sentiment"))
        else:
            polarities.add(getattr(phrase, "sentiment", None))
    polarities.discard(None)
    if {"positive", "negative"} <= polarities:
        return "mixed"
    if "positive" in polarities:
        return "positive"
    if "negative" in polarities:
        return "negative"
    return "neutral"


_VALID_SENTIMENTS = {"positive", "negative", "neutral"}
# 词云/下钻查询入参允许的情感方向（与 Provider 评价词中性契约一致）
_PHRASE_SENTIMENTS = {"positive", "negative", "neutral"}


@dataclass(frozen=True)
class ProviderSentimentOutcome:
    status: str
    phrase_payloads: tuple[dict[str, Any], ...]
    sentiment_label: SentimentLabel | None
    error_code: str | None
    error_message: str | None
    valid_count: int
    invalid_count: int


def _provider_failure(
    error_code: str,
    *,
    invalid_count: int = 0,
) -> ProviderSentimentOutcome:
    messages = {
        "provider_keyword_evaluations_unavailable": "provider keyword evaluations unavailable",
        "provider_keyword_evaluations_invalid": "provider keyword evaluations contain no valid item",
    }
    return ProviderSentimentOutcome(
        status="failed",
        phrase_payloads=(),
        sentiment_label=None,
        error_code=error_code,
        error_message=messages[error_code],
        valid_count=0,
        invalid_count=invalid_count,
    )


def build_provider_sentiment_outcome(
    *,
    keyword_evaluations: Any,
    provider_sentiment: str | None,
    answer_text: str,
) -> ProviderSentimentOutcome:
    """Provider 评价词校验与转换；零 LLM 调用，任何不可用都不回退评价词 LLM。

    - 字段缺失或外层类型非法：unavailable；
    - 明确空数组：合法 provider_sentiment 时无短语成功，否则 unavailable；
    - 非空数组全部非法：invalid；部分非法：丢弃非法项，合法项继续；
    - 不要求 keyword 是 context 的精确子串，context 必须是回答原文子串。
    """
    if not isinstance(keyword_evaluations, list):
        return _provider_failure("provider_keyword_evaluations_unavailable")
    if not keyword_evaluations:
        sentiment = (provider_sentiment or "").strip()
        if sentiment in _VALID_SENTIMENTS:
            return ProviderSentimentOutcome("success", (), sentiment, None, None, 0, 0)
        return _provider_failure("provider_keyword_evaluations_unavailable")

    valid: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    invalid_count = 0
    for item in keyword_evaluations:
        if not isinstance(item, Mapping):
            invalid_count += 1
            continue
        nature = item.get("nature")
        keyword = item.get("keyword")
        context = item.get("context")
        if not isinstance(nature, str) or nature.strip() not in _VALID_SENTIMENTS:
            invalid_count += 1
            continue
        if not isinstance(keyword, str) or not _normalize_phrase(keyword):
            invalid_count += 1
            continue
        if not isinstance(context, str) or not context.strip():
            invalid_count += 1
            continue
        evidence = context.strip()
        if not _evidence_in_answer(evidence, answer_text):
            invalid_count += 1
            continue
        phrase = _normalize_phrase(keyword)
        key = (nature.strip(), phrase[:100])
        if key in seen:
            continue
        seen.add(key)
        valid.append({
            "sentiment": nature.strip(),
            "raw_phrase": phrase[:100],
            "normalized_phrase": phrase[:100],
            "evidence_text": evidence[:500],
            "confidence": None,
        })

    if not valid:
        return _provider_failure(
            "provider_keyword_evaluations_invalid",
            invalid_count=invalid_count,
        )
    return ProviderSentimentOutcome(
        status="success",
        phrase_payloads=tuple(valid),
        sentiment_label=derive_sentiment_label(valid),
        error_code=None,
        error_message=None,
        valid_count=len(valid),
        invalid_count=invalid_count,
    )


def is_brand_directed_phrase(
    *,
    evidence_text: str,
    brand_terms: Sequence[str],
) -> bool:
    """证据片段需明确指向该品牌（标准名或别名子串）。"""
    evidence = (evidence_text or "").strip()
    if not evidence:
        return False
    lowered = evidence.casefold()
    for term in brand_terms:
        token = (term or "").strip()
        if token and token.casefold() in lowered:
            return True
    return False


def filter_valid_sentiment_phrase_payloads(
    items: Sequence[Mapping[str, Any] | dict[str, Any]],
    *,
    brand_terms: Sequence[str],
    answer_text: str | None = None,
) -> list[dict[str, Any]]:
    """过滤低置信度、品牌指向不明、证据不在回答中的短语。"""
    valid: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    minimum_confidence = get_settings().MIN_SENTIMENT_PHRASE_CONFIDENCE
    for item in items:
        payload = dict(item)
        sentiment = str(payload.get("sentiment") or "").strip()
        if sentiment not in {"positive", "negative", "neutral"}:
            continue
        try:
            confidence = Decimal(str(payload.get("confidence")))
        except Exception:  # noqa: BLE001
            continue
        if confidence < minimum_confidence:
            continue
        evidence = str(payload.get("evidence_text") or "")
        if answer_text is not None and not _evidence_in_answer(evidence, answer_text):
            continue
        if not is_brand_directed_phrase(evidence_text=evidence, brand_terms=brand_terms):
            continue
        normalized = _normalize_phrase(str(payload.get("normalized_phrase") or ""))
        raw_phrase = _normalize_phrase(str(payload.get("raw_phrase") or ""))
        if not normalized or not raw_phrase:
            continue
        key = (sentiment, normalized)
        if key in seen:
            continue
        seen.add(key)
        valid.append(
            {
                "sentiment": sentiment,
                "raw_phrase": raw_phrase[:100],
                "normalized_phrase": normalized[:100],
                "evidence_text": evidence,
                "confidence": confidence,
            }
        )
    return valid


def list_sentiment_target_observation_brands(
    db: Session, *, observation_id: int
) -> list[ObservationBrand]:
    """仅已提及品牌成为情感 analyzer 目标。"""
    return [
        row
        for row in observation_repo.list_observation_brands(db, observation_id)
        if row.is_mentioned
    ]


def _persist_validated_observation_brand_sentiment_success(
    db: Session,
    *,
    observation_id: int,
    observation_brand: ObservationBrand,
    phrase_payloads: Sequence[dict[str, Any]],
    sentiment_label: SentimentLabel,
    model_provider: str | None,
    model_name: str | None,
    analysis_version: int = CURRENT_SENTIMENT_ANALYSIS_VERSION,
    analysis_state: ObservationAnalysisState | None = None,
    execution_token: str | None = None,
) -> SentimentLabel:
    """来源中立成功持久化：整体替换短语、写入显式标签与品牌级 success 状态。

    Provider 路径直接调用（confidence 可为 NULL、标签可来自 provider_sentiment）；
    LLM 路径经 ``persist_observation_brand_sentiment_success`` 过滤后调用。
    开关开启时在同一受保护事务内重建评价词引用关联。
    """
    ids = next_segment_ids(len(phrase_payloads)) if phrase_payloads else []
    rows = [
        BrandSentimentPhrase(
            id=fact_id,
            observation_brand_id=observation_brand.id,
            sentiment=item["sentiment"],
            raw_phrase=item["raw_phrase"],
            normalized_phrase=item["normalized_phrase"],
            evidence_text=item["evidence_text"],
            confidence=item.get("confidence"),
            extraction_model_provider=model_provider,
            extraction_model_name=model_name,
            extraction_version=analysis_version,
        )
        for fact_id, item in zip(ids, phrase_payloads, strict=True)
    ]
    observation_repo.replace_sentiment_phrases_for_brand(
        db, observation_brand.id, rows
    )
    observation_brand.sentiment_label = sentiment_label
    observation_brand.analysis_version = analysis_version
    observation_repo.set_observation_analysis_state(
        db,
        observation_id,
        analyzer_code="sentiment",
        status="success",
        analysis_version=analysis_version,
        observation_brand_id=observation_brand.id,
        existing=analysis_state,
    )
    db.flush()
    if get_settings().SENTIMENT_SOURCE_ENABLED:
        rebuild_brand_phrase_sources(
            db,
            observation_brand_id=observation_brand.id,
            execution_token=execution_token,
        )
    return sentiment_label


def persist_observation_brand_sentiment_success(
    db: Session,
    *,
    observation_id: int,
    observation_brand: ObservationBrand,
    phrase_payloads: Sequence[dict[str, Any]],
    model_provider: str | None,
    model_name: str | None,
    brand_terms: Sequence[str] | None = None,
    answer_text: str | None = None,
    analysis_version: int = CURRENT_SENTIMENT_ANALYSIS_VERSION,
    analysis_state: ObservationAnalysisState | None = None,
    execution_token: str | None = None,
) -> SentimentLabel:
    """LLM 路径成功包装器：置信度/证据/品牌指向过滤后写入共享持久化内核。"""
    terms = list(brand_terms or ())
    if terms:
        filtered = filter_valid_sentiment_phrase_payloads(
            phrase_payloads,
            brand_terms=terms,
            answer_text=answer_text,
        )
    else:
        # 调用方已完成品牌指向过滤时直接落库
        filtered = []
        seen: set[tuple[str, str]] = set()
        minimum_confidence = get_settings().MIN_SENTIMENT_PHRASE_CONFIDENCE
        for item in phrase_payloads:
            sentiment = str(item.get("sentiment") or "")
            if sentiment not in {"positive", "negative", "neutral"}:
                continue
            confidence = Decimal(str(item["confidence"]))
            if confidence < minimum_confidence:
                continue
            normalized = _normalize_phrase(str(item.get("normalized_phrase") or ""))
            raw_phrase = _normalize_phrase(str(item.get("raw_phrase") or ""))
            if not normalized or not raw_phrase:
                continue
            key = (sentiment, normalized)
            if key in seen:
                continue
            seen.add(key)
            filtered.append(
                {
                    "sentiment": sentiment,
                    "raw_phrase": raw_phrase[:100],
                    "normalized_phrase": normalized[:100],
                    "evidence_text": str(item.get("evidence_text") or ""),
                    "confidence": confidence,
                }
            )

    label = derive_sentiment_label(filtered)
    return _persist_validated_observation_brand_sentiment_success(
        db,
        observation_id=observation_id,
        observation_brand=observation_brand,
        phrase_payloads=filtered,
        sentiment_label=label,
        model_provider=model_provider,
        model_name=model_name,
        analysis_version=analysis_version,
        analysis_state=analysis_state,
        execution_token=execution_token,
    )


def persist_observation_brand_sentiment_failure(
    db: Session,
    *,
    observation_id: int,
    observation_brand: ObservationBrand,
    error_code: str | None,
    error_message: str | None,
    status: str = "failed",
    analysis_version: int = CURRENT_SENTIMENT_ANALYSIS_VERSION,
    analysis_state: ObservationAnalysisState | None = None,
) -> None:
    """失败/跳过：清空短语，label 保持 NULL，不调用成功汇总。"""
    observation_repo.replace_sentiment_phrases_for_brand(db, observation_brand.id, [])
    observation_brand.sentiment_label = None
    observation_brand.analysis_version = analysis_version
    observation_repo.set_observation_analysis_state(
        db,
        observation_id,
        analyzer_code="sentiment",
        status=status,
        analysis_version=analysis_version,
        error_code=error_code,
        error_message=error_message,
        observation_brand_id=observation_brand.id,
        existing=analysis_state,
    )
    db.flush()


def _normalize_phrase(value: str) -> str:
    return " ".join((value or "").strip().split())


def _evidence_in_answer(evidence_text: str, answer_text: str) -> bool:
    """校验 evidence_text 是否来自回答原文（子串匹配）。"""
    evidence = (evidence_text or "").strip()
    if not evidence:
        return False
    return evidence in (answer_text or "")


def _disable_thinking_extra_body() -> dict[str, bool]:
    return {"enable_thinking": False}


def _brand_terms_for_scope(
    scope: RunBrandScope,
    *,
    snapshot_aliases: tuple[Any, ...] | None = None,
    identity_aliases: Sequence[BrandIdentityAlias] = (),
) -> list[str]:
    """构建品牌术语表。

    配置品牌只读 Run 级 ``match_aliases_snapshot`` 冻结别名（品牌名 + 快照条目），
    不再用累计 BrandIdentityAlias 替代冻结别名；provider-only 身份仍可沿用其
    既有 BrandIdentityAlias 事实。
    """
    terms: list[str] = []
    display = (scope.display_name_snapshot or "").strip()
    if display:
        terms.append(display)
    if scope.is_configured:
        for item in snapshot_aliases or ():
            token = (getattr(item, "raw_name", "") or "").strip()
            if token and token not in terms:
                terms.append(token)
        return terms
    for alias in identity_aliases:
        token = (alias.raw_name or "").strip()
        if token and token not in terms:
            terms.append(token)
    return terms


@dataclass(frozen=True)
class _ObservationSentimentJob:
    observation_id: int
    observation_brand_id: int
    answer_text: str
    brand_terms: tuple[str, ...]
    brand_name: str
    aliases: tuple[str, ...]
    prompt_type: str
    platform_code: str
    prompt_text: str


@dataclass(frozen=True)
class _ObservationSentimentSkip:
    observation_id: int
    observation_brand_id: int
    error_code: str
    error_message: str
    status: str = "skipped"


@dataclass(frozen=True)
class _ProviderSentimentJob:
    observation_id: int
    observation_brand_id: int
    answer_text: str
    keyword_evaluations: Any
    provider_sentiment: str | None


async def extract_observation_brand_sentiments_for_run(
    db: Session,
    *,
    run_id: int,
    llm_client: LLMClientProtocol,
    brand_names: dict[int, str],
    target_brand_id: int | None,
    target_aliases: tuple[str, ...],
    competitor_brand_ids: tuple[int, ...],
    execution_token: str | None = None,
) -> dict[str, Any]:
    """新 schema：按已提及 ObservationBrand 提取情感事实。

    读阶段一次性物化（Observation / Prompt / RunBrandScope / ObservationBrand /
    BrandIdentityAlias 各一次）后立即结束事务；LLM 以
    ANALYSIS_LLM_MAX_CONCURRENCY 为上限受控并行，await 期间不持有 DB 事务；
    完成后串行落库，每个品牌短事务 commit。

    ``execution_token`` 为本次分析认领时生成的执行 token：每个 LLM 后的短写
    事务在 commit 前以 FOR UPDATE 校验仍持有当前 token（与认领行锁互斥，
    原子），stale 接管发生在 LLM await 期间时旧 worker 的短语/标签/状态写入
    被 fence（``AnalysisExecutionFenced``），不会删除或覆盖新执行的
    BrandSentimentPhrase / sentiment_label / AnalysisState。不传则视为
    legacy/测试直调（run 无 token 时放行）。
    """
    del competitor_brand_ids  # 预留；当前仅依赖 is_mentioned
    # 品牌术语已统一改读 Run 冻结快照；调用方传入的 live 上下文参数仅保留签名兼容
    del brand_names, target_brand_id, target_aliases
    # 事务 rollback 前物化 Run 上下文值，供 LLM 失败审计闭包使用
    run = db.get(MonitorRun, run_id)
    run_project_id = run.project_id if run is not None else None
    run_tenant_id = run.tenant_id if run is not None else None
    # Provider 评价词权威来源仅适用于模力指数采集；其他来源保持 LLM 链路
    is_molizhishu = run is not None and run.collection_source == "molizhishu"
    llm_jobs: list[_ObservationSentimentJob] = []
    provider_jobs: list[_ProviderSentimentJob] = []
    deferred_skips: list[_ObservationSentimentSkip] = []
    skipped_count = 0

    observations = [
        row
        for row in observation_repo.list_observations(db, run_id)
        if row.status == "success" and row.is_valid and (row.normalized_text or "").strip()
    ]
    prompt_ids = sorted({row.prompt_id for row in observations})
    prompts = {
        row.id: row
        for row in db.execute(select(Prompt).where(Prompt.id.in_(prompt_ids or [-1])))
        .scalars()
        .all()
    }
    scopes = {
        row.id: row
        for row in db.execute(
            select(RunBrandScope).where(RunBrandScope.run_id == run_id)
        )
        .scalars()
        .all()
    }

    # 批量预加载全部 ObservationBrand（Provider 路径需要非提及品牌写 skipped，
    # LLM 路径在物化时按 is_mentioned 过滤；不随 Observation 数逐条查询）
    observation_ids = [row.id for row in observations]
    brands_by_observation: dict[int, list[ObservationBrand]] = defaultdict(list)
    for brand_row in db.execute(
        select(ObservationBrand)
        .where(ObservationBrand.observation_id.in_(observation_ids or [-1]))
        .order_by(ObservationBrand.observation_id, ObservationBrand.id)
    ).scalars().all():
        brands_by_observation[brand_row.observation_id].append(brand_row)

    # 批量预加载 provider-only 身份的 BrandIdentityAlias（按 brand_identity_id 分组，
    # 不随 scope 数逐条查询）；配置品牌只读 Run 级 match_aliases_snapshot。
    identity_ids = {
        scope.brand_identity_id
        for scope in scopes.values()
        if scope.brand_identity_id is not None and not scope.is_configured
    }
    aliases_by_identity: dict[int, list[BrandIdentityAlias]] = defaultdict(list)
    for alias in db.execute(
        select(BrandIdentityAlias).where(
            BrandIdentityAlias.brand_identity_id.in_(list(identity_ids) or [-1])
        )
    ).scalars().all():
        aliases_by_identity[alias.brand_identity_id].append(alias)
    from app.geo_monitoring.services.brand_scope import parse_match_aliases_snapshot

    snapshot_aliases_by_scope = {
        scope_id: parse_match_aliases_snapshot(scope.match_aliases_snapshot)
        for scope_id, scope in scopes.items()
    }

    for observation in observations:
        answer_text = str(observation.normalized_text or "")
        prompt = prompts.get(observation.prompt_id)
        targets = brands_by_observation.get(observation.id)
        if not targets:
            skipped_count += 1
            continue
        for brand_row in targets:
            if not brand_row.is_mentioned and not is_molizhishu:
                continue
            scope = scopes.get(brand_row.run_brand_scope_id)
            if scope is None:
                deferred_skips.append(
                    _ObservationSentimentSkip(
                        observation_id=observation.id,
                        observation_brand_id=brand_row.id,
                        error_code="scope_missing",
                        error_message="run_brand_scope_missing",
                    )
                )
                continue
            if is_molizhishu:
                if scope.brand_role != "target":
                    deferred_skips.append(
                        _ObservationSentimentSkip(
                            observation_id=observation.id,
                            observation_brand_id=brand_row.id,
                            error_code="provider_target_only",
                            error_message=(
                                "provider keyword evaluations only describe "
                                "target brand"
                            ),
                        )
                    )
                elif not brand_row.is_mentioned:
                    deferred_skips.append(
                        _ObservationSentimentSkip(
                            observation_id=observation.id,
                            observation_brand_id=brand_row.id,
                            error_code="brand_not_mentioned",
                            error_message="target brand not mentioned",
                        )
                    )
                else:
                    provider_jobs.append(
                        _ProviderSentimentJob(
                            observation_id=observation.id,
                            observation_brand_id=brand_row.id,
                            answer_text=answer_text,
                            keyword_evaluations=(
                                observation.provider_keyword_evaluations_json
                            ),
                            provider_sentiment=observation.provider_sentiment,
                        )
                    )
                continue
            brand_terms = tuple(
                _brand_terms_for_scope(
                    scope,
                    snapshot_aliases=snapshot_aliases_by_scope.get(scope.id),
                    identity_aliases=aliases_by_identity.get(
                        scope.brand_identity_id, ()
                    ),
                )
            )
            brand_name = brand_terms[0] if brand_terms else scope.display_name_snapshot
            llm_jobs.append(
                _ObservationSentimentJob(
                    observation_id=observation.id,
                    observation_brand_id=brand_row.id,
                    answer_text=answer_text,
                    brand_terms=brand_terms,
                    brand_name=brand_name,
                    aliases=tuple(brand_terms[1:]),
                    prompt_type=prompt.prompt_type if prompt else "",
                    platform_code=observation.platform_code,
                    prompt_text=prompt.prompt_text if prompt else "",
                )
            )

    # 结束读事务：LLM await 前不得持有打开事务
    db.rollback()

    async def _run_sentiment_job(
        job: _ObservationSentimentJob,
    ) -> tuple[_ObservationSentimentJob, AgentLLMResult | AgentLLMFailure | BaseException]:
        """单个品牌级情感 job：只接收物化后的 job 与 LLM client，不接触 DB。"""
        request = AgentLLMRequest(
            template_key=TEMPLATE_KEY,
            variables={
                "brand_name": job.brand_name,
                "aliases": "、".join(job.aliases) if job.aliases else "无",
                "prompt_type": job.prompt_type,
                "platform_code": job.platform_code,
                "prompt_text": job.prompt_text,
                "answer_text": job.answer_text,
                "answer_id": str(job.observation_id),
            },
            output_schema=BrandSentimentPhrasesLLMOutput,
            agent_code=AGENT_CODE,
            request_id=(
                f"run-{run_id}-obs-{job.observation_id}-brand-"
                f"{job.observation_brand_id}-{AGENT_CODE}"
            ),
            failure_context=build_run_analysis_failure_context(
                operation=AGENT_CODE,
                run_id=run_id,
                project_id=run_project_id,
                tenant_id=run_tenant_id,
                platform_code=job.platform_code,
            ),
            run_id=run_id,
            platform_code=job.platform_code,
            extra_body=_disable_thinking_extra_body(),
        )
        try:
            result = await llm_client.generate_structured(request)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "observation brand sentiment raised run_id=%s obs=%s brand=%s err=%s",
                run_id,
                job.observation_id,
                job.observation_brand_id,
                type(exc).__name__,
            )
            return job, exc
        return job, result

    concurrency = get_settings().ANALYSIS_LLM_MAX_CONCURRENCY
    llm_outcomes: list[
        tuple[
            _ObservationSentimentJob,
            AgentLLMResult | AgentLLMFailure | BaseException,
        ]
    ] = await gather_bounded(llm_jobs, _run_sentiment_job, limit=concurrency)

    # Provider jobs 同步执行纯转换（零 LLM、零外部调用），结果在持久化阶段落库
    provider_outcomes: list[
        tuple[_ProviderSentimentJob, ProviderSentimentOutcome]
    ] = []
    for job in provider_jobs:
        outcome = build_provider_sentiment_outcome(
            keyword_evaluations=job.keyword_evaluations,
            provider_sentiment=job.provider_sentiment,
            answer_text=job.answer_text,
        )
        if outcome.invalid_count:
            logger.warning(
                "molizhishu keyword evaluations partially invalid "
                "run_id=%s obs=%s valid=%s invalid=%s",
                run_id,
                job.observation_id,
                outcome.valid_count,
                outcome.invalid_count,
            )
        if (
            outcome.status == "success"
            and job.provider_sentiment in _VALID_SENTIMENTS
            and outcome.phrase_payloads
            and job.provider_sentiment != outcome.sentiment_label
        ):
            logger.warning(
                "molizhishu keyword/provider sentiment conflict "
                "run_id=%s obs=%s keyword_label=%s provider_label=%s",
                run_id,
                job.observation_id,
                outcome.sentiment_label,
                job.provider_sentiment,
            )
        provider_outcomes.append((job, outcome))

    # 批量预加载落库目标 ObservationBrand 行（避免逐 job db.get）
    brand_id_set = {job.observation_brand_id for job in llm_jobs}
    brand_id_set.update(job.observation_brand_id for job in provider_jobs)
    brand_id_set.update(skip.observation_brand_id for skip in deferred_skips)
    brand_rows_by_id: dict[int, ObservationBrand] = {
        row.id: row
        for row in db.execute(
            select(ObservationBrand).where(
                ObservationBrand.id.in_(list(brand_id_set) or [-1])
            )
        )
        .scalars()
        .all()
    }

    # 批量预加载 sentiment AnalysisState（避免落库逐 job upsert 查询）
    existing_states: dict[tuple[int, int | None], ObservationAnalysisState | None] = {}
    for state_row in db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id.in_(observation_ids or [-1]),
            ObservationAnalysisState.analyzer_code == "sentiment",
        )
    ).scalars().all():
        existing_states[
            (state_row.observation_id, state_row.observation_brand_id)
        ] = state_row
    # 登记全部候选 ObservationBrand 键：无历史状态行即确认不存在（None）
    for brand_row in brand_rows_by_id.values():
        existing_states.setdefault(
            (brand_row.observation_id, brand_row.id), None
        )

    def _existing_state(observation_id: int, brand_id: int | None):
        # 候选键均已预加载：命中返回行对象或 None（确认不存在）；
        # 意外未覆盖的键返回哨兵，由仓储兜底查询。
        return existing_states.get((observation_id, brand_id), ANALYSIS_STATE_UNSEEN)

    # 每个 LLM 后短写事务在 commit 前做锁内 token 校验（FOR UPDATE，与认领互斥）。
    # 注意：此处不复用 persist_analysis_write 的 rollback+expire_all——brand_rows_by_id
    # / existing_states 是批量预加载的 ORM 对象，逐 job 重查会退化回 N+1。
    from app.geo_monitoring.services.analysis_guard import (
        require_execution_token,
    )

    def _require_current_token() -> None:
        require_execution_token(db, run_id, execution_token)

    extracted_count = 0
    failed_count = 0

    for skip in deferred_skips:
        brand_row = brand_rows_by_id.get(skip.observation_brand_id)
        if brand_row is None:
            skipped_count += 1
            db.rollback()
            continue
        _require_current_token()
        persist_observation_brand_sentiment_failure(
            db,
            observation_id=skip.observation_id,
            observation_brand=brand_row,
            error_code=skip.error_code,
            error_message=skip.error_message,
            status=skip.status,
            analysis_state=_existing_state(
                skip.observation_id, skip.observation_brand_id
            ),
        )
        db.commit()
        skipped_count += 1

    for job, outcome in llm_outcomes:
        brand_row = brand_rows_by_id.get(job.observation_brand_id)
        if brand_row is None:
            skipped_count += 1
            db.rollback()
            continue

        if isinstance(outcome, BaseException):
            _require_current_token()
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code="exception",
                error_message=str(outcome)[:500],
                analysis_state=_existing_state(
                    job.observation_id, job.observation_brand_id
                ),
            )
            db.commit()
            failed_count += 1
            continue

        if isinstance(outcome, AgentLLMFailure):
            _require_current_token()
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code=outcome.error_code,
                error_message=(outcome.error_message or outcome.error_code)[:500],
                analysis_state=_existing_state(
                    job.observation_id, job.observation_brand_id
                ),
            )
            db.commit()
            failed_count += 1
            continue

        parsed = outcome.parsed
        assert isinstance(parsed, BrandSentimentPhrasesLLMOutput)
        raw_payloads = [
            {
                "sentiment": phrase.sentiment.value,
                "raw_phrase": phrase.raw_phrase,
                "normalized_phrase": phrase.normalized_phrase,
                "evidence_text": phrase.evidence_text,
                "confidence": phrase.confidence,
            }
            for phrase in parsed.items
            if phrase.sentiment.value in {"positive", "negative", "neutral"}
        ]
        filtered = filter_valid_sentiment_phrase_payloads(
            raw_payloads,
            brand_terms=job.brand_terms,
            answer_text=job.answer_text,
        )
        if parsed.items and not filtered:
            _require_current_token()
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code="invalid_evidence",
                error_message="no valid brand-directed sentiment phrases",
                analysis_state=_existing_state(
                    job.observation_id, job.observation_brand_id
                ),
            )
            db.commit()
            failed_count += 1
            continue

        _require_current_token()
        persist_observation_brand_sentiment_success(
            db,
            observation_id=job.observation_id,
            observation_brand=brand_row,
            phrase_payloads=filtered,
            model_provider=None,
            model_name=outcome.model,
            brand_terms=None,  # 已过滤
            answer_text=None,
            analysis_state=_existing_state(
                job.observation_id, job.observation_brand_id
            ),
            execution_token=execution_token,
        )
        db.commit()
        extracted_count += 1

    for job, outcome in provider_outcomes:
        brand_row = brand_rows_by_id.get(job.observation_brand_id)
        if brand_row is None:
            skipped_count += 1
            db.rollback()
            continue
        _require_current_token()
        if outcome.status == "success":
            _persist_validated_observation_brand_sentiment_success(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                phrase_payloads=outcome.phrase_payloads,
                sentiment_label=outcome.sentiment_label,
                model_provider="molizhishu",
                model_name=None,
                analysis_state=_existing_state(
                    job.observation_id, job.observation_brand_id
                ),
                execution_token=execution_token,
            )
            extracted_count += 1
        else:
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code=outcome.error_code,
                error_message=outcome.error_message,
                analysis_state=_existing_state(
                    job.observation_id, job.observation_brand_id
                ),
            )
            failed_count += 1
        db.commit()

    return {
        "extracted_count": extracted_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        # 真实 sentiment LLM 调用数：Provider 路径为 0，official 等路径等于品牌级 job 数
        "llm_call_count": len(llm_jobs),
    }


def _parse_platform_codes(platform_codes: list[str] | None) -> list[str] | None:
    if not platform_codes:
        return None
    values = [code.strip() for code in platform_codes if code and code.strip()]
    return values or None


def _parse_prompt_ids(prompt_ids: list[int] | None) -> list[int] | None:
    if not prompt_ids:
        return None
    values = [int(value) for value in prompt_ids if int(value) > 0]
    return values or None


def _rate_str(numerator: int, denominator: int) -> str | None:
    rate = compute_rate(numerator, denominator)
    return str(rate) if rate is not None else None


def _get_active_target_brand(db: Session, project_id: int) -> Brand | None:
    return db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.status == "active",
            Brand.is_deleted.is_(False),
        )
    ).scalar_one_or_none()



_SIX_OUTCOME_METRICS: dict[str, str] = {
    "positive": "sentiment_positive_only_rate",
    "neutral": "sentiment_neutral_rate",
    "negative": "sentiment_negative_only_rate",
    "mixed": "sentiment_mixed_rate",
    "not_mentioned": "brand_not_mentioned_rate",
    "unavailable": "sentiment_unavailable_rate",
}
_SENTIMENT_QUERY_METRICS: tuple[str, ...] = (
    *_SIX_OUTCOME_METRICS.values(),
    "sentiment_positive_presence_rate",
    "sentiment_negative_presence_rate",
)
_PRESENCE_SAMPLE_SCOPE = "target_brand_mentioned_valid"


def _presence_sample_payload(
    positive: MetricAggregate | None,
    negative: MetricAggregate | None,
) -> dict[str, Any]:
    """Build the shared presence sample object from positive/negative aggregates.

    Counts come straight from ``SentimentSampleStats``; nothing is inferred from
    the serialized rates or coverage. Both aggregates must describe the same
    sample and availability state.
    """
    aggregates = [item for item in (positive, negative) if item is not None]
    samples = [
        item.sentiment_sample_stats
        for item in aggregates
        if item.sentiment_sample_stats is not None
    ]
    if aggregates and len(samples) != len(aggregates):
        raise ValueError("presence aggregate is missing sentiment sample stats")
    if samples and any(sample != samples[0] for sample in samples):
        raise ValueError("presence aggregates disagree on sentiment sample stats")
    sample = samples[0] if samples else SentimentSampleStats(0, 0, 0)

    if aggregates:
        versions = {item.metric_version for item in aggregates}
        statuses = {item.data_status for item in aggregates}
        if len(versions) != 1 or len(statuses) != 1:
            raise ValueError("presence aggregates disagree on version or status")
        metric_version = next(iter(versions))
        data_status = next(iter(statuses))
        brand_coverage = aggregates[0].quality.analyzer_coverage.get("brand")
    else:
        metric_version = METRIC_DEFINITIONS[
            "sentiment_positive_presence_rate"
        ].metric_version
        data_status = "unavailable"
        brand_coverage = None

    coverage = compute_rate(
        sample.analyzed_answer_count, sample.mentioned_answer_count
    )
    return {
        "sample_scope": _PRESENCE_SAMPLE_SCOPE,
        "metric_version": metric_version,
        "mentioned_answer_count": sample.mentioned_answer_count,
        "analyzed_answer_count": sample.analyzed_answer_count,
        "unavailable_answer_count": sample.unavailable_answer_count,
        "coverage_rate": decimal_str(coverage),
        "brand_analysis_coverage_rate": decimal_str(brand_coverage),
        "data_status": data_status,
    }


def _require_aware_bound(value: datetime | None, *, name: str) -> datetime | None:
    """校验时间入参必须带时区偏移，并归一化为 UTC aware。

    裸时间（无 tzinfo）必须拒绝，防止被静默按项目本地时区解释；
    带偏移时间（如 ``+08:00``）转为同一 UTC 绝对时刻后参与范围解析与回显。
    """
    from app.core.exceptions import BusinessException

    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise BusinessException(
            message=f"{name} 必须包含时区偏移（如 Z 或 +00:00）", code=422
        )
    return to_store(value)


def _resolve_sentiment_observation_scope(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
) -> tuple[Any, ObservationScope, dict[str, Any]]:
    start_at = _require_aware_bound(start_at, name="start_at")
    end_at = _require_aware_bound(end_at, name="end_at")
    platforms = _parse_platform_codes(platform_codes)
    prompts = _parse_prompt_ids(prompt_ids)
    project = require_active_project(db, project_id)
    request = ObservationScopeRequest(
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompts,
        platform_codes=platforms,
        require_sentiment_compatible=True,
        latest_snapshot=run_id is None and start_at is None and end_at is None,
    )
    scope = resolve_observation_scope(db, request)
    mode = resolve_scope_mode(
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        latest_snapshot=request.latest_snapshot,
    )
    data_scope = observation_scope_payload(
        scope,
        mode=mode,
        timezone=project.timezone,
        start_at=format_utc_datetime(start_at) if start_at is not None else None,
        end_at=format_utc_datetime(end_at) if end_at is not None else None,
    )
    return project, scope, data_scope


def get_brand_sentiment_overview(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
) -> dict[str, Any]:
    """六类情感结果率 + presence / coverage；固定 brand_directed 分母。"""
    _project, scope, data_scope = _resolve_sentiment_observation_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    empty_outcome = {"numerator": 0, "denominator": 0, "rate": None}
    if not scope.eligible.run_ids:
        payload = {
            code: dict(empty_outcome) for code in _SIX_OUTCOME_METRICS
        }
        payload.update(
            {
                "brand_directed_answer_count": 0,
                "sentiment_unavailable_rate": None,
                "sentiment_positive_presence_rate": None,
                "sentiment_negative_presence_rate": None,
                "sentiment_coverage_rate": None,
                "data_status": "unavailable",
                "presence_sample": _presence_sample_payload(None, None),
                "data_scope": data_scope,
            }
        )
        return payload

    results = aggregate_metrics(db, scope, list(_SENTIMENT_QUERY_METRICS), ())
    rows = {item.metric_code: item for item in results}
    payload: dict[str, Any] = {}
    brand_directed = 0
    data_status = "unavailable"
    for outcome, metric_code in _SIX_OUTCOME_METRICS.items():
        agg = rows.get(metric_code)
        if agg is None:
            payload[outcome] = dict(empty_outcome)
            continue
        brand_directed = int(agg.quality.brand_directed_answer_count)
        data_status = agg.data_status
        numerator = int(agg.numerator) if agg.numerator is not None else 0
        denominator = int(agg.denominator) if agg.denominator is not None else 0
        payload[outcome] = {
            "numerator": numerator,
            "denominator": denominator,
            "rate": decimal_str(agg.metric_value),
        }

    unavailable = rows.get("sentiment_unavailable_rate")
    positive_presence = rows.get("sentiment_positive_presence_rate")
    negative_presence = rows.get("sentiment_negative_presence_rate")
    coverage = None
    probe = unavailable or positive_presence or next(iter(rows.values()), None)
    if probe is not None:
        coverage = decimal_str(probe.quality.analyzer_coverage.get("sentiment"))

    payload.update(
        {
            "brand_directed_answer_count": brand_directed,
            "sentiment_unavailable_rate": decimal_str(
                unavailable.metric_value if unavailable else None
            ),
            "sentiment_positive_presence_rate": decimal_str(
                positive_presence.metric_value if positive_presence else None
            ),
            "sentiment_negative_presence_rate": decimal_str(
                negative_presence.metric_value if negative_presence else None
            ),
            "sentiment_coverage_rate": coverage,
            "data_status": data_status,
            "presence_sample": _presence_sample_payload(
                positive_presence, negative_presence
            ),
            "data_scope": data_scope,
        }
    )
    return payload


def get_brand_sentiment_filters(db: Session, project_id: int) -> dict[str, Any]:
    require_active_project(db, project_id)
    return {
        "sentiments": [
            {"value": "positive", "label": "正向"},
            {"value": "negative", "label": "负向"},
            {"value": "neutral", "label": "中性"},
        ],
        "note": (
            "项目、平台、Prompt、Prompt 类型请复用现有 projects / platforms / "
            "prompt-sets 接口。"
        ),
    }


def get_brand_sentiment_trend(
    db: Session,
    *,
    project_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    """Daily presence rates from Metric Engine under ObservationScope."""
    _project, scope, data_scope = _resolve_sentiment_observation_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    if not scope.eligible.run_ids:
        return {"items": [], "data_scope": data_scope}

    # Partition eligible runs by local business date.
    by_day: dict[str, list[int]] = defaultdict(list)
    for run_id_value, day in scope.eligible.run_dates:
        by_day[day.isoformat()].append(run_id_value)

    items: list[dict[str, Any]] = []
    from app.geo_monitoring.services.observation_scope import EligibleRunScope

    for date_key in sorted(by_day.keys()):
        day_run_ids = tuple(by_day[date_key])
        day_eligible = EligibleRunScope(
            anchor_run_id=max(day_run_ids),
            run_ids=day_run_ids,
            run_dates=tuple(
                item for item in scope.eligible.run_dates if item[0] in set(day_run_ids)
            ),
            versions=scope.eligible.versions,
            exclusions=scope.eligible.exclusions,
            data_fingerprint=scope.eligible.data_fingerprint,
            scope_meta_fingerprint=scope.eligible.scope_meta_fingerprint,
        )
        day_scope = ObservationScope(
            project_id=scope.project_id,
            eligible=day_eligible,
            prompt_ids=scope.prompt_ids,
            platform_codes=scope.platform_codes,
            configured_brand_ids=scope.configured_brand_ids,
            # 手工构造日期子 scope 必须复制品牌比较范围与指标定义指纹，
            # 防止下游静默丢失口径。
            brand_comparison_scope=scope.brand_comparison_scope,
            metric_definition_fingerprint=scope.metric_definition_fingerprint,
        )
        results = aggregate_metrics(
            db,
            day_scope,
            [
                "sentiment_positive_presence_rate",
                "sentiment_negative_presence_rate",
            ],
            (),
        )
        rows = {item.metric_code: item for item in results}
        pos = rows.get("sentiment_positive_presence_rate")
        neg = rows.get("sentiment_negative_presence_rate")
        items.append(
            {
                "date": date_key,
                "positive_rate": decimal_str(pos.metric_value if pos else None),
                "negative_rate": decimal_str(neg.metric_value if neg else None),
                "presence_sample": _presence_sample_payload(pos, neg),
            }
        )
    return {"items": items, "data_scope": data_scope}


@dataclass(frozen=True)
class _PhraseQueryContext:
    project: Any
    scope: ObservationScope
    data_scope: dict[str, Any]
    target_brand: Any | None
    phrase_value: str
    conditions: tuple[Any, ...]


def _resolve_phrase_query_context(
    db: Session,
    *,
    project_id: int,
    normalized_phrase: str,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    prompt_type: str | None = None,
    sentiment: str | None = None,
    keyword: str | None = None,
    run_id: int | None = None,
) -> _PhraseQueryContext:
    """原下钻与来源接口共用的范围/筛选取数（单一 eligible 规则）。"""
    from app.core.exceptions import BusinessException

    project, scope, data_scope = _resolve_sentiment_observation_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    phrase_value = unquote(normalized_phrase or "").strip()
    target_brand = (
        _get_active_target_brand(db, project_id)
        if phrase_value and scope.eligible.run_ids
        else None
    )
    sentiment_value = (sentiment or "").strip() or None
    if sentiment_value and sentiment_value not in _PHRASE_SENTIMENTS:
        raise BusinessException(
            message="sentiment 仅支持 positive、negative 或 neutral",
            code=40001,
            status_code=400,
        )
    keyword_value = (keyword or "").strip() or None
    prompt_type_value = (prompt_type or "").strip() or None

    conditions: list[Any] = []
    if target_brand is not None:
        conditions = [
            Observation.project_id == project_id,
            Observation.run_id.in_(scope.eligible.run_ids),
            Observation.status == "success",
            Observation.is_valid.is_(True),
            RunBrandScope.configured_brand_id_snapshot == target_brand.id,
            RunBrandScope.brand_role == "target",
            BrandSentimentPhrase.normalized_phrase == phrase_value,
        ]
        if scope.prompt_ids is not None:
            conditions.append(
                Observation.prompt_id.in_(scope.prompt_ids or (-1,))
            )
        if scope.platform_codes is not None:
            conditions.append(
                Observation.platform_code.in_(
                    scope.platform_codes or ("__none__",)
                )
            )
        if sentiment_value:
            conditions.append(BrandSentimentPhrase.sentiment == sentiment_value)
        if keyword_value:
            like = f"%{keyword_value}%"
            conditions.append(
                BrandSentimentPhrase.normalized_phrase.like(like)
                | BrandSentimentPhrase.raw_phrase.like(like)
            )
        if prompt_type_value:
            conditions.append(
                Observation.prompt_id.in_(
                    select(Prompt.id).where(
                        Prompt.prompt_type == prompt_type_value
                    )
                )
            )
    return _PhraseQueryContext(
        project=project,
        scope=scope,
        data_scope=data_scope,
        target_brand=target_brand,
        phrase_value=phrase_value,
        conditions=tuple(conditions),
    )


def _empty_phrase_page(
    *, page: int, page_size: int, data_scope: dict[str, Any]
) -> dict[str, Any]:
    return {
        "items": [],
        "total": 0,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }


def list_brand_sentiment_phrases(
    db: Session,
    *,
    project_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    sentiment: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    run_id: int | None = None,
) -> dict[str, Any]:
    _project, scope, data_scope = _resolve_sentiment_observation_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    if not scope.eligible.run_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
        }

    sentiment_value = (sentiment or "").strip() or None
    if sentiment_value and sentiment_value not in _PHRASE_SENTIMENTS:
        from app.core.exceptions import BusinessException

        raise BusinessException(
            message="sentiment 仅支持 positive、negative 或 neutral",
            code=40001,
            status_code=400,
        )
    keyword_value = (keyword or "").strip() or None

    target_brand = _get_active_target_brand(db, project_id)
    if target_brand is None:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
        }

    conditions = [
        Observation.project_id == project_id,
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        RunBrandScope.configured_brand_id_snapshot == target_brand.id,
        RunBrandScope.brand_role == "target",
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    if sentiment_value:
        conditions.append(BrandSentimentPhrase.sentiment == sentiment_value)
    if keyword_value:
        like = f"%{keyword_value}%"
        conditions.append(
            BrandSentimentPhrase.normalized_phrase.like(like)
            | BrandSentimentPhrase.raw_phrase.like(like)
        )

    phrase_rows = list(
        db.execute(
            select(
                BrandSentimentPhrase,
                Observation.id,
                Observation.platform_code,
                Observation.prompt_id,
                Observation.run_id,
                Observation.collected_at,
            )
            .join(
                ObservationBrand,
                ObservationBrand.id
                == BrandSentimentPhrase.observation_brand_id,
            )
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .where(*conditions)
        ).all()
    )

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for (
        phrase,
        observation_id,
        platform_code,
        prompt_id,
        run_id_value,
        collected_at,
    ) in phrase_rows:
        key = (phrase.sentiment, phrase.normalized_phrase)
        bucket = groups.setdefault(
            key,
            {
                "sentiment": phrase.sentiment,
                "normalized_phrase": phrase.normalized_phrase,
                "answer_ids": set(),
                "raw_phrases": set(),
                "platforms": defaultdict(set),
                "latest_seen_at": None,
            },
        )
        bucket["answer_ids"].add(observation_id)
        bucket["raw_phrases"].add(phrase.raw_phrase)
        bucket["platforms"][platform_code].add(observation_id)
        if collected_at and (
            bucket["latest_seen_at"] is None
            or collected_at > bucket["latest_seen_at"]
        ):
            bucket["latest_seen_at"] = collected_at

    items = []
    for bucket in groups.values():
        answer_ids = sorted(bucket["answer_ids"])
        items.append(
            {
                "sentiment": bucket["sentiment"],
                "normalized_phrase": bucket["normalized_phrase"],
                "answer_count": len(answer_ids),
                "raw_phrase_count": len(bucket["raw_phrases"]),
                "answer_ids": answer_ids,
                "platform_breakdown": [
                    {
                        "platform_code": code,
                        "answer_count": len(ids),
                    }
                    for code, ids in sorted(bucket["platforms"].items())
                ],
                "latest_seen_at": (
                    format_utc_datetime(bucket["latest_seen_at"])
                    if bucket["latest_seen_at"] is not None
                    else None
                ),
            }
        )
    items.sort(
        key=lambda row: (-row["answer_count"], row["sentiment"], row["normalized_phrase"])
    )
    total = len(items)
    start = max(page - 1, 0) * page_size
    page_items = items[start : start + page_size]
    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }


def list_brand_sentiment_phrase_answers(
    db: Session,
    *,
    project_id: int,
    normalized_phrase: str,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    prompt_type: str | None = None,
    sentiment: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    run_id: int | None = None,
) -> dict[str, Any]:
    context = _resolve_phrase_query_context(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
    )
    if (
        not context.phrase_value
        or not context.scope.eligible.run_ids
        or context.target_brand is None
    ):
        return _empty_phrase_page(
            page=page, page_size=page_size, data_scope=context.data_scope
        )

    rows = list(
        db.execute(
            select(
                BrandSentimentPhrase,
                Observation,
            )
            .join(
                ObservationBrand,
                ObservationBrand.id
                == BrandSentimentPhrase.observation_brand_id,
            )
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .where(*context.conditions)
            .order_by(BrandSentimentPhrase.id.desc())
        ).all()
    )

    total = len(rows)
    start = max(page - 1, 0) * page_size
    page_rows = rows[start : start + page_size]
    if not page_rows:
        return {
            "items": [],
            "total": total,
            "page": page,
            "page_size": page_size,
            "data_scope": context.data_scope,
        }

    prompt_ids_needed = {obs.prompt_id for _p, obs in page_rows}
    run_ids_needed = {obs.run_id for _p, obs in page_rows}
    prompts = {
        row.id: row
        for row in db.execute(select(Prompt).where(Prompt.id.in_(prompt_ids_needed)))
        .scalars()
        .all()
    }
    runs = {
        row.id: row
        for row in db.execute(select(MonitorRun).where(MonitorRun.id.in_(run_ids_needed)))
        .scalars()
        .all()
    }
    platform_names = {
        row.platform_code: row.platform_name
        for row in db.execute(select(AIPlatform)).scalars().all()
    }

    items = []
    for phrase, obs in page_rows:
        prompt = prompts.get(obs.prompt_id)
        run = runs.get(obs.run_id)
        items.append(
            {
                "run_id": obs.run_id,
                "run_no": run.run_no if run else None,
                "run_completed_at": (
                    format_utc_datetime(run.completed_at)
                    if run is not None and run.completed_at is not None
                    else None
                ),
                "platform_code": obs.platform_code,
                "platform_name": platform_names.get(obs.platform_code, obs.platform_code),
                "prompt_id": obs.prompt_id,
                "prompt_text": prompt.prompt_text if prompt else None,
                "prompt_type": prompt.prompt_type if prompt else None,
                "answer_id": obs.id,
                "answer_text": obs.normalized_text or obs.raw_text,
                "raw_phrase": phrase.raw_phrase,
                "normalized_phrase": phrase.normalized_phrase,
                "evidence_text": phrase.evidence_text,
                "sentiment": phrase.sentiment,
                "confidence": (
                    str(phrase.confidence)
                    if phrase.confidence is not None
                    else None
                ),
            }
        )

    if get_settings().SENTIMENT_SOURCE_ENABLED:
        page_phrase_ids = [phrase.id for phrase, _obs in page_rows]
        citations_by_phrase = list_phrase_source_citations(
            db, phrase_ids=page_phrase_ids
        )
        for item, (phrase, _obs) in zip(items, page_rows, strict=True):
            item["phrase_id"] = phrase.id
            item["citation_resolution"] = phrase.citation_resolution_json
            item["source_citations"] = [
                citation.model_dump()
                for citation in citations_by_phrase.get(phrase.id, ())
            ]

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": context.data_scope,
    }


def _require_source_tenant(project: Any) -> int:
    if project.tenant_id is None:
        from app.core.exceptions import BusinessException

        raise BusinessException(
            message="项目缺少租户范围，无法提供评价词来源（tenant_scope_missing）",
            code=40970,
            status_code=409,
            data={"reason": "tenant_scope_missing"},
        )
    return int(project.tenant_id)


def _source_query_scope(
    *,
    context: _PhraseQueryContext,
    tenant_id: int,
    page: int,
    page_size: int,
    run_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    prompt_ids: list[int] | None,
    prompt_type: str | None,
    sentiment: str | None,
    keyword: str | None,
) -> tuple[PhraseSourceQuery, PhraseSourceScope]:
    query = PhraseSourceQuery(
        project_id=context.project.id,
        normalized_phrase=context.phrase_value,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    scope = PhraseSourceScope(
        project_id=context.project.id,
        tenant_id=tenant_id,
        phrase_value=context.phrase_value,
        conditions=context.conditions,
        data_scope=context.data_scope,
    )
    return query, scope


def list_brand_sentiment_phrase_sources(
    db: Session,
    *,
    project_id: int,
    normalized_phrase: str,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    prompt_type: str | None = None,
    sentiment: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    run_id: int | None = None,
) -> dict[str, Any]:
    context = _resolve_phrase_query_context(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
    )
    tenant_id = _require_source_tenant(context.project)
    if (
        not context.phrase_value
        or not context.scope.eligible.run_ids
        or context.target_brand is None
    ):
        return PhraseSourcePage(
            items=[],
            total=0,
            page=page,
            page_size=page_size,
            data_scope=context.data_scope,
        ).model_dump()
    query, source_scope = _source_query_scope(
        context=context,
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
    )
    return list_phrase_sources(
        db, query=query, scope=source_scope
    ).model_dump()


def get_brand_sentiment_phrase_source_summary(
    db: Session,
    *,
    project_id: int,
    normalized_phrase: str,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
    prompt_type: str | None = None,
    sentiment: str | None = None,
    keyword: str | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    context = _resolve_phrase_query_context(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
    )
    tenant_id = _require_source_tenant(context.project)
    if (
        not context.phrase_value
        or not context.scope.eligible.run_ids
        or context.target_brand is None
    ):
        return PhraseSourceSummary(
            phrase_count=0,
            resolved_phrase_count=0,
            partial_phrase_count=0,
            not_processed_phrase_count=0,
            no_marker_phrase_count=0,
            unresolved_phrase_count=0,
            ambiguous_phrase_count=0,
            failed_phrase_count=0,
            source_phrase_count=0,
            source_article_count=0,
            answer_count=0,
            coverage_rate=None,
            data_scope=context.data_scope,
        ).model_dump()
    query, source_scope = _source_query_scope(
        context=context,
        tenant_id=tenant_id,
        page=1,
        page_size=1,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
    )
    return get_phrase_source_summary(
        db, query=query, scope=source_scope
    ).model_dump()
