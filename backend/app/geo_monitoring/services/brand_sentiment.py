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

from app.core.id_generator_runtime import next_segment_ids
from app.core.timezone import now_store
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import BrandSentimentPhrasesLLMOutput
from app.geo_monitoring.analysis.metrics import compute_rate
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    Brand,
    BrandSentimentExtraction,
    BrandSentimentPhrase,
    MonitorRun,
    Prompt,
)
from app.geo_monitoring.analysis.scopes import (
    BRAND_METRIC_SCOPE,
    CALCULATION_VERSION,
)
from app.geo_monitoring.observation_models import (
    BrandIdentityAlias,
    Observation,
    ObservationBrand,
    ObservationSentimentPhrase,
    RunBrandScope,
)
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.schemas import SentimentLabel
from app.geo_monitoring.services.analysis import MetricSnapshot
from app.geo_monitoring.services.analysis_scope import (
    resolve_history_scope,
    scope_payload,
)
from app.geo_monitoring.services.metric_engine import aggregate_metrics
from app.geo_monitoring.services.observation_readers import (
    decimal_str,
    resolve_reader_scope,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    observation_scope_payload,
    resolve_observation_scope,
    resolve_scope_mode,
)
from app.geo_monitoring.services.projects import require_active_project

logger = logging.getLogger(__name__)

METRIC_POSITIVE = "brand_sentiment_positive_rate"
METRIC_NEGATIVE = "brand_sentiment_negative_rate"
AGENT_CODE = "extract_brand_sentiment_phrases"
TEMPLATE_KEY = "extract_brand_sentiment_phrases"
SKIP_REASON_CONTAINS_BRAND_FALSE = "query_task_contains_brand_false"
MIN_SENTIMENT_PHRASE_CONFIDENCE = Decimal("0.50")
CURRENT_SENTIMENT_ANALYSIS_VERSION = 1


class LLMClientProtocol(Protocol):
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        ...


def derive_sentiment_label(phrases: Sequence[Any]) -> SentimentLabel:
    """从有效品牌级评价词确定性汇总情感标签。"""
    polarities = {getattr(phrase, "sentiment", None) for phrase in phrases}
    polarities.discard(None)
    if {"positive", "negative"} <= polarities:
        return "mixed"
    if "positive" in polarities:
        return "positive"
    if "negative" in polarities:
        return "negative"
    return "neutral"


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
    for item in items:
        payload = dict(item)
        sentiment = str(payload.get("sentiment") or "").strip()
        if sentiment not in {"positive", "negative", "neutral"}:
            continue
        try:
            confidence = Decimal(str(payload.get("confidence")))
        except Exception:  # noqa: BLE001
            continue
        if confidence < MIN_SENTIMENT_PHRASE_CONFIDENCE:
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
) -> SentimentLabel:
    """成功路径：写短语、汇总标签、品牌级 AnalysisState=success。"""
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
        for item in phrase_payloads:
            sentiment = str(item.get("sentiment") or "")
            if sentiment not in {"positive", "negative", "neutral"}:
                continue
            confidence = Decimal(str(item["confidence"]))
            if confidence < MIN_SENTIMENT_PHRASE_CONFIDENCE:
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

    ids = next_segment_ids(len(filtered)) if filtered else []
    rows = [
        ObservationSentimentPhrase(
            id=fact_id,
            observation_brand_id=observation_brand.id,
            sentiment=item["sentiment"],
            raw_phrase=item["raw_phrase"],
            normalized_phrase=item["normalized_phrase"],
            evidence_text=item["evidence_text"],
            confidence=item["confidence"],
            extraction_model_provider=model_provider,
            extraction_model_name=model_name,
            extraction_version=analysis_version,
        )
        for fact_id, item in zip(ids, filtered, strict=True)
    ]
    observation_repo.replace_sentiment_phrases_for_brand(
        db, observation_brand.id, rows
    )
    label = derive_sentiment_label(rows)
    observation_brand.sentiment_label = label
    observation_brand.analysis_version = analysis_version
    observation_repo.set_observation_analysis_state(
        db,
        observation_id,
        analyzer_code="sentiment",
        status="success",
        analysis_version=analysis_version,
        observation_brand_id=observation_brand.id,
    )
    db.flush()
    return label


def persist_observation_brand_sentiment_failure(
    db: Session,
    *,
    observation_id: int,
    observation_brand: ObservationBrand,
    error_code: str | None,
    error_message: str | None,
    status: str = "failed",
    analysis_version: int = CURRENT_SENTIMENT_ANALYSIS_VERSION,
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


def _find_extraction(
    db: Session, *, answer_id: int, brand_id: int
) -> BrandSentimentExtraction | None:
    return db.execute(
        select(BrandSentimentExtraction).where(
            BrandSentimentExtraction.answer_id == answer_id,
            BrandSentimentExtraction.brand_id == brand_id,
            BrandSentimentExtraction.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def _upsert_extraction(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    answer_id: int,
    prompt_id: int,
    platform_code: str,
    brand_id: int,
    status: str,
    matched_alias: str | None,
    positive_phrase_count: int,
    negative_phrase_count: int,
    error_message: str | None,
    started_at: datetime | None,
    finished_at: datetime | None,
) -> BrandSentimentExtraction:
    existing = _find_extraction(db, answer_id=answer_id, brand_id=brand_id)
    if existing is None:
        row = BrandSentimentExtraction(
            project_id=project_id,
            run_id=run_id,
            answer_id=answer_id,
            prompt_id=prompt_id,
            platform_code=platform_code,
            brand_id=brand_id,
            status=status,
            matched_alias=matched_alias,
            positive_phrase_count=positive_phrase_count,
            negative_phrase_count=negative_phrase_count,
            error_message=error_message,
            started_at=started_at,
            finished_at=finished_at,
        )
        db.add(row)
        return row
    existing.project_id = project_id
    existing.run_id = run_id
    existing.prompt_id = prompt_id
    existing.platform_code = platform_code
    existing.status = status
    existing.matched_alias = matched_alias
    existing.positive_phrase_count = positive_phrase_count
    existing.negative_phrase_count = negative_phrase_count
    existing.error_message = error_message
    existing.started_at = started_at
    existing.finished_at = finished_at
    existing.is_deleted = False
    existing.deleted_at = None
    return existing


def _replace_phrases_for_answer(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    answer_id: int,
    prompt_id: int,
    platform_code: str,
    brand_id: int,
    items: list[dict[str, Any]],
    model_provider: str | None,
    model_name: str | None,
) -> tuple[int, int]:
    existing_rows = list(
        db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.answer_id == answer_id,
                BrandSentimentPhrase.brand_id == brand_id,
            )
        )
        .scalars()
        .all()
    )
    for row in existing_rows:
        db.delete(row)
    db.flush()

    seen: set[tuple[str, str]] = set()
    positive = 0
    negative = 0
    for item in items:
        sentiment = str(item["sentiment"])
        normalized = _normalize_phrase(str(item["normalized_phrase"]))
        raw_phrase = _normalize_phrase(str(item["raw_phrase"]))
        if not normalized or not raw_phrase:
            continue
        key = (sentiment, normalized)
        if key in seen:
            continue
        seen.add(key)
        db.add(
            BrandSentimentPhrase(
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                sentiment=sentiment,
                raw_phrase=raw_phrase[:100],
                normalized_phrase=normalized[:100],
                evidence_text=str(item["evidence_text"]),
                confidence=Decimal(str(item["confidence"])),
                extraction_model_provider=model_provider,
                extraction_model_name=model_name,
            )
        )
        if sentiment == "positive":
            positive += 1
        elif sentiment == "negative":
            negative += 1
    return positive, negative


def _find_metric_snapshot(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    metric_code: str,
    platform_code: str,
    brand_id: int,
) -> MetricSnapshot | None:
    return db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.project_id == project_id,
            MetricSnapshot.run_id == run_id,
            MetricSnapshot.metric_code == metric_code,
            MetricSnapshot.platform_code == platform_code,
            MetricSnapshot.brand_id == brand_id,
            MetricSnapshot.prompt_id.is_(None),
        )
    ).scalar_one_or_none()


def _save_metric_snapshot(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    platform_code: str,
    brand_id: int,
    metric_code: str,
    numerator: int,
    denominator: int,
    metric_json: dict[str, Any],
    prompt_set_version: str,
) -> None:
    rate = compute_rate(numerator, denominator)
    payload = {
        "project_id": project_id,
        "run_id": run_id,
        "platform_code": platform_code,
        "brand_id": brand_id,
        "prompt_id": None,
        "metric_code": metric_code,
        "numerator": Decimal(numerator),
        "denominator": Decimal(denominator),
        "metric_value": rate,
        "metric_json": metric_json,
        "prompt_set_version": prompt_set_version,
        "is_comparable": True,
        "completeness_rate": Decimal("1") if denominator > 0 else Decimal("0"),
        "snapshot_at": now_store(),
    }
    existing = _find_metric_snapshot(
        db,
        project_id=project_id,
        run_id=run_id,
        metric_code=metric_code,
        platform_code=platform_code,
        brand_id=brand_id,
    )
    if existing is None:
        db.add(MetricSnapshot(**payload))
        return
    for key, value in payload.items():
        setattr(existing, key, value)
    existing.is_deleted = False
    existing.deleted_at = None


def _write_platform_metrics(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    brand_id: int,
    prompt_set_version: str,
    platform_codes: list[str],
) -> None:
    extractions = list(
        db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.run_id == run_id,
                BrandSentimentExtraction.brand_id == brand_id,
                BrandSentimentExtraction.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    phrases = list(
        db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.run_id == run_id,
                BrandSentimentPhrase.brand_id == brand_id,
                BrandSentimentPhrase.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    phrase_answers = {
        (row.platform_code, row.sentiment, row.answer_id) for row in phrases
    }

    for platform_code in platform_codes:
        platform_extractions = [
            row for row in extractions if row.platform_code == platform_code
        ]
        success_rows = [row for row in platform_extractions if row.status == "success"]
        failed_count = sum(1 for row in platform_extractions if row.status == "failed")
        evaluable = len(success_rows)
        positive_answers = {
            answer_id
            for code, sentiment, answer_id in phrase_answers
            if code == platform_code and sentiment == "positive"
        }
        negative_answers = {
            answer_id
            for code, sentiment, answer_id in phrase_answers
            if code == platform_code and sentiment == "negative"
        }
        prompt_ids = sorted({row.prompt_id for row in success_rows})
        total_attempted = len(platform_extractions)
        # Task 5 平台契约：每条快照 metric_json 必须含版本 + 作用域 + 样本池三计数。
        # 情感指标按品牌作用域（organic_brand）落库；样本池口径以情感提取为准：
        # 成功提取数即自然品牌池，未成功（失败/跳过）计入排除池。
        metric_json = {
            "calculation_version": CALCULATION_VERSION,
            "metric_scope": BRAND_METRIC_SCOPE,
            "valid_answer_count": total_attempted,
            "brand_metric_answer_count": evaluable,
            "excluded_brand_answer_count": total_attempted - evaluable,
            "evaluable_answer_count": evaluable,
            "positive_answer_count": len(positive_answers),
            "negative_answer_count": len(negative_answers),
            "extraction_failed_count": failed_count,
            "prompt_ids": prompt_ids,
            "prompt_type_filter": None,
            "daily_latest_run": True,
        }
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=platform_code,
            brand_id=brand_id,
            metric_code=METRIC_POSITIVE,
            numerator=len(positive_answers),
            denominator=evaluable,
            metric_json=metric_json,
            prompt_set_version=prompt_set_version,
        )
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=platform_code,
            brand_id=brand_id,
            metric_code=METRIC_NEGATIVE,
            numerator=len(negative_answers),
            denominator=evaluable,
            metric_json=metric_json,
            prompt_set_version=prompt_set_version,
        )


def _brand_terms_for_scope(
    db: Session,
    scope: RunBrandScope,
    *,
    brand_names: dict[int, str],
    target_brand_id: int | None,
    target_aliases: tuple[str, ...],
) -> list[str]:
    terms: list[str] = []
    display = (scope.display_name_snapshot or "").strip()
    if display:
        terms.append(display)
    configured_id = scope.configured_brand_id_snapshot
    if configured_id is not None:
        name = (brand_names.get(configured_id) or "").strip()
        if name and name not in terms:
            terms.append(name)
        if target_brand_id is not None and configured_id == target_brand_id:
            for alias in target_aliases:
                token = (alias or "").strip()
                if token and token not in terms:
                    terms.append(token)
    aliases = list(
        db.execute(
            select(BrandIdentityAlias).where(
                BrandIdentityAlias.brand_identity_id == scope.brand_identity_id
            )
        )
        .scalars()
        .all()
    )
    for alias in aliases:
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


async def extract_observation_brand_sentiments_for_run(
    db: Session,
    *,
    run_id: int,
    llm_client: LLMClientProtocol,
    brand_names: dict[int, str],
    target_brand_id: int | None,
    target_aliases: tuple[str, ...],
    competitor_brand_ids: tuple[int, ...],
) -> dict[str, Any]:
    """新 schema：按已提及 ObservationBrand 提取情感事实。

    读阶段物化后立即结束事务；LLM await 期间不持有 DB 事务；
    每个品牌短事务落库并立即 commit。
    """
    del competitor_brand_ids  # 预留；当前仅依赖 is_mentioned
    jobs: list[_ObservationSentimentJob] = []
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

    for observation in observations:
        answer_text = str(observation.normalized_text or "")
        prompt = prompts.get(observation.prompt_id)
        targets = list_sentiment_target_observation_brands(
            db, observation_id=observation.id
        )
        if not targets:
            skipped_count += 1
            continue
        for brand_row in targets:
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
            brand_terms = tuple(
                _brand_terms_for_scope(
                    db,
                    scope,
                    brand_names=brand_names,
                    target_brand_id=target_brand_id,
                    target_aliases=target_aliases,
                )
            )
            brand_name = brand_terms[0] if brand_terms else scope.display_name_snapshot
            jobs.append(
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

    llm_outcomes: list[
        tuple[
            _ObservationSentimentJob,
            AgentLLMResult | AgentLLMFailure | BaseException,
        ]
    ] = []
    for job in jobs:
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
            llm_outcomes.append((job, exc))
            continue
        llm_outcomes.append((job, result))

    extracted_count = 0
    failed_count = 0

    for skip in deferred_skips:
        brand_row = db.get(ObservationBrand, skip.observation_brand_id)
        if brand_row is None:
            skipped_count += 1
            db.rollback()
            continue
        persist_observation_brand_sentiment_failure(
            db,
            observation_id=skip.observation_id,
            observation_brand=brand_row,
            error_code=skip.error_code,
            error_message=skip.error_message,
            status=skip.status,
        )
        db.commit()
        skipped_count += 1

    for job, outcome in llm_outcomes:
        brand_row = db.get(ObservationBrand, job.observation_brand_id)
        if brand_row is None:
            skipped_count += 1
            db.rollback()
            continue

        if isinstance(outcome, BaseException):
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code="exception",
                error_message=str(outcome)[:500],
            )
            db.commit()
            failed_count += 1
            continue

        if isinstance(outcome, AgentLLMFailure):
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code=outcome.error_code,
                error_message=(outcome.error_message or outcome.error_code)[:500],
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
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=job.observation_id,
                observation_brand=brand_row,
                error_code="invalid_evidence",
                error_message="no valid brand-directed sentiment phrases",
            )
            db.commit()
            failed_count += 1
            continue

        persist_observation_brand_sentiment_success(
            db,
            observation_id=job.observation_id,
            observation_brand=brand_row,
            phrase_payloads=filtered,
            model_provider=None,
            model_name=outcome.model,
            brand_terms=None,  # 已过滤
            answer_text=None,
        )
        db.commit()
        extracted_count += 1

    return {
        "extracted_count": extracted_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
    }


async def extract_brand_sentiment_for_run(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    brand_id: int,
    brand_name: str,
    aliases: tuple[str, ...],
    platform_codes: list[str],
    prompt_set_version: str,
    answers: list[dict[str, Any]],
    llm_client: LLMClientProtocol,
) -> dict[str, Any]:
    """按 Run 冻结的 contains_brand 快照提取情绪短语并落库。

    准入只读 item["contains_brand"] 严格 True；失败只写 extraction=failed，
    不抛出、不改主 run 状态。matched_alias 保留列兼容历史，新记录写 null。
    """
    prompt_ids = sorted({int(item["prompt_id"]) for item in answers})
    prompts = {
        row.id: row
        for row in db.execute(select(Prompt).where(Prompt.id.in_(prompt_ids or [-1])))
        .scalars()
        .all()
    }

    extracted_count = 0
    failed_count = 0
    skipped_count = 0

    for item in answers:
        answer_id = int(item["answer_id"])
        prompt_id = int(item["prompt_id"])
        platform_code = str(item["platform_code"])
        answer_text = str(item.get("normalized_text") or "")
        prompt = prompts.get(prompt_id)
        if prompt is None:
            started = now_store()
            _upsert_extraction(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                status="skipped",
                matched_alias=None,
                positive_phrase_count=0,
                negative_phrase_count=0,
                error_message="prompt_missing",
                started_at=started,
                finished_at=now_store(),
            )
            _replace_phrases_for_answer(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                items=[],
                model_provider=None,
                model_name=None,
            )
            skipped_count += 1
            continue
        if item["contains_brand"] is not True:
            started = now_store()
            _upsert_extraction(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                status="skipped",
                matched_alias=None,
                positive_phrase_count=0,
                negative_phrase_count=0,
                error_message=SKIP_REASON_CONTAINS_BRAND_FALSE,
                started_at=started,
                finished_at=now_store(),
            )
            _replace_phrases_for_answer(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                items=[],
                model_provider=None,
                model_name=None,
            )
            skipped_count += 1
            continue

        started = now_store()
        request = AgentLLMRequest(
            template_key=TEMPLATE_KEY,
            variables={
                "brand_name": brand_name,
                "aliases": "、".join(aliases) if aliases else "无",
                "prompt_type": prompt.prompt_type,
                "platform_code": platform_code,
                "prompt_text": prompt.prompt_text,
                "answer_text": answer_text,
                "answer_id": str(answer_id),
            },
            output_schema=BrandSentimentPhrasesLLMOutput,
            agent_code=AGENT_CODE,
            request_id=f"run-{run_id}-answer-{answer_id}-{AGENT_CODE}",
            extra_body=_disable_thinking_extra_body(),
        )
        try:
            result = await llm_client.generate_structured(request)
        except Exception as exc:  # noqa: BLE001 - 隔离增强分析失败
            logger.warning(
                "brand sentiment extract raised run_id=%s answer_id=%s err=%s",
                run_id,
                answer_id,
                type(exc).__name__,
            )
            _upsert_extraction(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                status="failed",
                matched_alias=None,
                positive_phrase_count=0,
                negative_phrase_count=0,
                error_message=str(exc)[:500],
                started_at=started,
                finished_at=now_store(),
            )
            _replace_phrases_for_answer(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                items=[],
                model_provider=None,
                model_name=None,
            )
            failed_count += 1
            continue

        finished = now_store()
        if isinstance(result, AgentLLMFailure):
            _upsert_extraction(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                status="failed",
                matched_alias=None,
                positive_phrase_count=0,
                negative_phrase_count=0,
                error_message=(result.error_message or result.error_code)[:500],
                started_at=started,
                finished_at=finished,
            )
            _replace_phrases_for_answer(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                items=[],
                model_provider=None,
                model_name=None,
            )
            failed_count += 1
            continue

        parsed = result.parsed
        assert isinstance(parsed, BrandSentimentPhrasesLLMOutput)
        item_payloads: list[dict[str, Any]] = []
        invalid_evidence_count = 0
        for phrase in parsed.items:
            if phrase.sentiment.value not in {"positive", "negative"}:
                continue
            evidence = str(phrase.evidence_text or "")
            if not _evidence_in_answer(evidence, answer_text):
                invalid_evidence_count += 1
                continue
            item_payloads.append(
                {
                    "sentiment": phrase.sentiment.value,
                    "raw_phrase": phrase.raw_phrase,
                    "normalized_phrase": phrase.normalized_phrase,
                    "evidence_text": evidence,
                    "confidence": phrase.confidence,
                }
            )

        # LLM 返回了条目但全部证据非法：视为无效输出，记 failed 并清空旧短语
        if parsed.items and not item_payloads and invalid_evidence_count > 0:
            _upsert_extraction(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                status="failed",
                matched_alias=None,
                positive_phrase_count=0,
                negative_phrase_count=0,
                error_message=(
                    f"invalid evidence_text: {invalid_evidence_count} item(s) "
                    "not found in answer"
                )[:500],
                started_at=started,
                finished_at=finished,
            )
            _replace_phrases_for_answer(
                db,
                project_id=project_id,
                run_id=run_id,
                answer_id=answer_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                brand_id=brand_id,
                items=[],
                model_provider=None,
                model_name=None,
            )
            failed_count += 1
            continue

        positive_count, negative_count = _replace_phrases_for_answer(
            db,
            project_id=project_id,
            run_id=run_id,
            answer_id=answer_id,
            prompt_id=prompt_id,
            platform_code=platform_code,
            brand_id=brand_id,
            items=item_payloads,
            model_provider=None,
            model_name=result.model,
        )
        _upsert_extraction(
            db,
            project_id=project_id,
            run_id=run_id,
            answer_id=answer_id,
            prompt_id=prompt_id,
            platform_code=platform_code,
            brand_id=brand_id,
            status="success",
            matched_alias=None,
            positive_phrase_count=positive_count,
            negative_phrase_count=negative_count,
            error_message=None,
            started_at=started,
            finished_at=finished,
        )
        extracted_count += 1

    db.flush()
    _write_platform_metrics(
        db,
        project_id=project_id,
        run_id=run_id,
        brand_id=brand_id,
        prompt_set_version=prompt_set_version,
        platform_codes=platform_codes,
    )
    db.commit()
    return {
        "extracted_count": extracted_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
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
        start_at=start_at,
        end_at=end_at,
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
            }
        )
    return {"items": items, "data_scope": data_scope}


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
    if sentiment_value and sentiment_value not in {"positive", "negative"}:
        from app.core.exceptions import BusinessException

        raise BusinessException(
            message="sentiment 仅支持 positive 或 negative",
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
        conditions.append(ObservationSentimentPhrase.sentiment == sentiment_value)
    if keyword_value:
        like = f"%{keyword_value}%"
        conditions.append(
            ObservationSentimentPhrase.normalized_phrase.like(like)
            | ObservationSentimentPhrase.raw_phrase.like(like)
        )

    phrase_rows = list(
        db.execute(
            select(
                ObservationSentimentPhrase,
                Observation.id,
                Observation.platform_code,
                Observation.prompt_id,
                Observation.run_id,
            )
            .join(
                ObservationBrand,
                ObservationBrand.id
                == ObservationSentimentPhrase.observation_brand_id,
            )
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .where(*conditions)
        ).all()
    )

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for phrase, observation_id, platform_code, prompt_id, run_id_value in phrase_rows:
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
                "latest_seen_at": bucket["latest_seen_at"],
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
    _project, scope, data_scope = _resolve_sentiment_observation_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    phrase_value = unquote(normalized_phrase or "").strip()
    if not phrase_value or not scope.eligible.run_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
        }

    target_brand = _get_active_target_brand(db, project_id)
    if target_brand is None:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
        }

    sentiment_value = (sentiment or "").strip() or None
    if sentiment_value and sentiment_value not in {"positive", "negative"}:
        from app.core.exceptions import BusinessException

        raise BusinessException(
            message="sentiment 仅支持 positive 或 negative",
            code=40001,
            status_code=400,
        )
    keyword_value = (keyword or "").strip() or None
    prompt_type_value = (prompt_type or "").strip() or None

    conditions = [
        Observation.project_id == project_id,
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        RunBrandScope.configured_brand_id_snapshot == target_brand.id,
        RunBrandScope.brand_role == "target",
        ObservationSentimentPhrase.normalized_phrase == phrase_value,
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    if sentiment_value:
        conditions.append(ObservationSentimentPhrase.sentiment == sentiment_value)
    if keyword_value:
        like = f"%{keyword_value}%"
        conditions.append(
            ObservationSentimentPhrase.normalized_phrase.like(like)
            | ObservationSentimentPhrase.raw_phrase.like(like)
        )

    rows = list(
        db.execute(
            select(
                ObservationSentimentPhrase,
                Observation,
            )
            .join(
                ObservationBrand,
                ObservationBrand.id
                == ObservationSentimentPhrase.observation_brand_id,
            )
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .where(*conditions)
            .order_by(ObservationSentimentPhrase.id.desc())
        ).all()
    )

    if prompt_type_value:
        prompt_ids_needed = {obs.prompt_id for _phrase, obs in rows}
        prompt_types = {
            row.id: row.prompt_type
            for row in db.execute(
                select(Prompt).where(Prompt.id.in_(prompt_ids_needed or {-1}))
            )
            .scalars()
            .all()
        }
        rows = [
            (phrase, obs)
            for phrase, obs in rows
            if prompt_types.get(obs.prompt_id) == prompt_type_value
        ]

    total = len(rows)
    start = max(page - 1, 0) * page_size
    page_rows = rows[start : start + page_size]
    if not page_rows:
        return {
            "items": [],
            "total": total,
            "page": page,
            "page_size": page_size,
            "data_scope": data_scope,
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
                "run_completed_at": run.completed_at if run else None,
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
                "confidence": str(phrase.confidence),
            }
        )

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_scope": data_scope,
    }
