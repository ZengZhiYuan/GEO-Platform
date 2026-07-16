"""Domain source_type classification cache and run backfill service."""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import DomainSourceTypeLLMOutput
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import (
    Answer,
    AnswerCitation,
    Brand,
    DomainSourceType,
    MonitorRun,
    MonitorProject,
    QueryTask,
)
from app.geo_monitoring.services.analysis import AgentExecution
from app.geo_monitoring.services.metadata import resolve_display_source_type

SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE = "source_domain_classifier"
CLASSIFIER_VERSION = "domain-source-type-v1.1.0"
VALID_SOURCE_TYPES = frozenset(
    {
        "ota_travel",
        "government_official",
        "enterprise_official",
        "news_media",
        "content_social",
        "local_life",
        "encyclopedia_qa",
        "other",
    }
)
_UNTRUSTED_EXISTING_SOURCE_TYPES = frozenset({"web", "other"})
_MAX_SITE_NAME_CHARS = 80
_MAX_TITLE_CHARS = 120
_MAX_TITLES_PER_DOMAIN = 2
_DEFAULT_MAX_BATCH_DOMAINS = 100
_DEFAULT_MAX_BATCH_CHARS = 12_000


@dataclass(frozen=True)
class DomainSourceTypeSummary:
    run_id: int
    unique_domain_count: int
    cache_hit_count: int
    provider_hit_count: int
    rule_hit_count: int
    llm_classified_count: int
    llm_call_count: int
    success_count: int
    degraded_count: int
    classifier_version: str
    model_name: str | None
    degraded_domains: tuple[str, ...] = ()
    affected_platform_codes: tuple[str, ...] = ()

    @property
    def has_degradation(self) -> bool:
        return self.degraded_count > 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _DomainSample:
    domain: str
    platform_codes: set[str]
    site_names: Counter[str]
    sample_titles: list[str]
    provider_source_type: str | None = None

    def add(self, *, platform_code: str, site_name: str | None, title: str | None) -> None:
        self.platform_codes.add(platform_code)
        if site_name and site_name.strip():
            self.site_names[_clip(site_name, _MAX_SITE_NAME_CHARS)] += 1
        clipped = _clip(title, _MAX_TITLE_CHARS)
        if clipped and clipped not in self.sample_titles:
            self.sample_titles.append(clipped)
            del self.sample_titles[_MAX_TITLES_PER_DOMAIN:]

    def llm_payload(self) -> dict[str, Any]:
        site_name = None
        if self.site_names:
            site_name = self.site_names.most_common(1)[0][0]
        return {
            "domain": self.domain,
            "site_name": site_name,
            "sample_titles": list(self.sample_titles[:_MAX_TITLES_PER_DOMAIN]),
        }


class _LLMClientProtocol:
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        ...


class _ValidatedDomainSourceTypeLLMItem(BaseModel):
    domain: str = Field(min_length=1, max_length=255)
    source_type: str = Field(min_length=1, max_length=50)

    @field_validator("source_type")
    @classmethod
    def validate_source_type(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in VALID_SOURCE_TYPES:
            raise ValueError(f"unsupported source_type: {value}")
        return normalized


def _clip(value: str | None, max_chars: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:max_chars]


def domain_from_citation(domain: str | None, url: str | None) -> str | None:
    normalized = normalize_domain(domain)
    if normalized:
        return normalized
    if not url:
        return None
    try:
        host = urlparse(url.strip()).hostname
    except ValueError:
        return None
    return normalize_domain(host)


def _trusted_existing_source_type(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if normalized in _UNTRUSTED_EXISTING_SOURCE_TYPES:
        return None
    if normalized in VALID_SOURCE_TYPES:
        return normalized
    display_code, _ = resolve_display_source_type(normalized)
    if display_code != "other":
        return display_code
    return None


def _load_domain_samples(db: Session, run_id: int) -> dict[str, _DomainSample]:
    rows = db.execute(
        select(
            AnswerCitation.domain,
            AnswerCitation.url,
            AnswerCitation.title,
            AnswerCitation.site_name,
            AnswerCitation.source_type,
            Answer.platform_code,
        )
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            QueryTask.is_deleted.is_(False),
            Answer.is_deleted.is_(False),
            AnswerCitation.is_deleted.is_(False),
        )
    ).all()
    samples: dict[str, _DomainSample] = {}
    for domain, url, title, site_name, source_type, platform_code in rows:
        resolved = domain_from_citation(domain, url)
        if not resolved:
            continue
        sample = samples.setdefault(
            resolved,
            _DomainSample(
                domain=resolved,
                platform_codes=set(),
                site_names=Counter(),
                sample_titles=[],
            ),
        )
        sample.add(platform_code=platform_code, site_name=site_name, title=title)
        provider_type = _trusted_existing_source_type(source_type)
        if provider_type and sample.provider_source_type is None:
            sample.provider_source_type = provider_type
    return samples


def _load_valid_cache(db: Session, domains: set[str]) -> dict[str, str]:
    if not domains:
        return {}
    rows = db.execute(
        select(DomainSourceType).where(
            DomainSourceType.domain.in_(domains),
            DomainSourceType.classifier_version == CLASSIFIER_VERSION,
            DomainSourceType.is_deleted.is_(False),
        )
    ).scalars()
    return {row.domain: row.source_type for row in rows}


def _load_official_domains(db: Session, run_id: int) -> set[str]:
    project_id = db.execute(
        select(MonitorRun.project_id).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if project_id is None:
        return set()

    project_domain = db.execute(
        select(MonitorProject.official_domain).where(MonitorProject.id == project_id)
    ).scalar_one_or_none()
    domains = {domain for domain in (normalize_domain(project_domain),) if domain}
    brand_domains = db.execute(
        select(Brand.official_domain).where(
            Brand.project_id == project_id,
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalars()
    for raw in brand_domains:
        if domain := normalize_domain(raw):
            domains.add(domain)
    return domains


def _matches_known_domain(domain: str, known: set[str]) -> bool:
    return any(_domain_matches(domain, suffix) for suffix in known)


_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("encyclopedia_qa", ("baike.baidu.com", "wikipedia.org", "zh.wikipedia.org", "wikiwand.com", "quora.com", "zhihu.com")),
    ("ota_travel", ("ctrip.com", "trip.com", "fliggy.com", "booking.com", "airbnb.com", "klook.com")),
    ("local_life", ("taobao.com", "tmall.com", "jd.com", "meituan.com", "dianping.com")),
    ("content_social", ("bilibili.com", "youtube.com", "douyin.com", "kuaishou.com", "ixigua.com", "youku.com", "iqiyi.com", "v.qq.com", "tieba.baidu.com", "weibo.com", "xiaohongshu.com", "xhslink.com", "douban.com", "reddit.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com")),
    ("news_media", ("people.com.cn", "xinhuanet.com", "cctv.com", "cntv.cn", "china.com.cn", "chinanews.com.cn", "thepaper.cn", "yicai.com", "caixin.com", "sina.com.cn", "163.com", "sohu.com", "qq.com")),
    ("government_official", ("gov.cn",)),
)


def _domain_matches(domain: str, suffix: str) -> bool:
    return domain == suffix or domain.endswith(f".{suffix}")


def classify_domain_by_rule(domain: str, official_domains: set[str]) -> str | None:
    for source_type, suffixes in _RULES:
        if any(_domain_matches(domain, suffix) for suffix in suffixes):
            return source_type
    if _matches_known_domain(domain, official_domains):
        return "enterprise_official"
    return None


def _split_batches(
    samples: list[_DomainSample],
    *,
    max_batch_domains: int,
    max_batch_chars: int,
) -> list[list[_DomainSample]]:
    batches: list[list[_DomainSample]] = []
    current: list[_DomainSample] = []
    current_chars = 0
    for sample in samples:
        payload_chars = len(json.dumps(sample.llm_payload(), ensure_ascii=False))
        if current and (
            len(current) >= max_batch_domains
            or current_chars + payload_chars > max_batch_chars
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(sample)
        current_chars += payload_chars
    if current:
        batches.append(current)
    return batches


def _validate_llm_items(
    output: DomainSourceTypeLLMOutput,
    input_domains: set[str],
) -> tuple[dict[str, str], set[str]]:
    valid: dict[str, str] = {}
    invalid_domains: set[str] = set()
    seen: set[str] = set()
    for raw_item in output.items:
        try:
            item = _ValidatedDomainSourceTypeLLMItem.model_validate(
                raw_item.model_dump()
            )
        except ValidationError:
            continue
        domain = normalize_domain(item.domain)
        if domain is None or domain not in input_domains:
            return {}, set(input_domains)
        if domain in seen:
            invalid_domains.add(domain)
            valid.pop(domain, None)
            continue
        seen.add(domain)
        valid[domain] = item.source_type
    missing = input_domains - set(valid) - invalid_domains
    invalid_domains.update(missing)
    return valid, invalid_domains


async def _classify_unknown_domains_with_llm(
    llm_client: _LLMClientProtocol,
    samples: list[_DomainSample],
    *,
    run_id: int,
    max_batch_domains: int,
    max_batch_chars: int,
) -> tuple[dict[str, str], set[str], int, str | None]:
    classified: dict[str, str] = {}
    failed: set[str] = set()
    model_name: str | None = None
    batches = _split_batches(
        samples,
        max_batch_domains=max_batch_domains,
        max_batch_chars=max_batch_chars,
    )
    for batch_index, batch in enumerate(batches, start=1):
        input_domains = {sample.domain for sample in batch}
        request = AgentLLMRequest(
            template_key="classify_domain_source_types",
            variables={
                "items_json": json.dumps(
                    [sample.llm_payload() for sample in batch],
                    ensure_ascii=False,
                )
            },
            output_schema=DomainSourceTypeLLMOutput,
            agent_code=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
            request_id=f"run-{run_id}-source-domain-classifier-{batch_index}",
            extra_body={"enable_thinking": False},
        )
        try:
            result = await llm_client.generate_structured(request)
        except Exception:
            failed.update(input_domains)
            continue
        if isinstance(result, AgentLLMFailure):
            failed.update(input_domains)
            continue
        if isinstance(result, AgentLLMResult):
            model_name = result.model
            valid, invalid = _validate_llm_items(result.parsed, input_domains)
            classified.update(valid)
            failed.update(invalid)
    return classified, failed, len(batches), model_name


def _upsert_cache(
    db: Session,
    rows: dict[str, tuple[str, str, str | None]],
    *,
    now: datetime,
) -> None:
    if not rows:
        return
    values = [
        {
            "domain": domain,
            "source_type": source_type,
            "classification_source": classification_source,
            "classifier_version": CLASSIFIER_VERSION,
            "model_name": model_name,
            "classified_at": now,
            "created_at": now,
            "updated_at": now,
            "is_deleted": False,
        }
        for domain, (source_type, classification_source, model_name) in rows.items()
    ]
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        stmt = pg_insert(DomainSourceType).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[DomainSourceType.domain],
            set_={
                "source_type": stmt.excluded.source_type,
                "classification_source": stmt.excluded.classification_source,
                "classifier_version": stmt.excluded.classifier_version,
                "model_name": stmt.excluded.model_name,
                "classified_at": stmt.excluded.classified_at,
                "updated_at": stmt.excluded.updated_at,
                "is_deleted": False,
                "deleted_at": None,
            },
        )
    elif dialect_name == "sqlite":
        stmt = sqlite_insert(DomainSourceType).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[DomainSourceType.domain],
            set_={
                "source_type": stmt.excluded.source_type,
                "classification_source": stmt.excluded.classification_source,
                "classifier_version": stmt.excluded.classifier_version,
                "model_name": stmt.excluded.model_name,
                "classified_at": stmt.excluded.classified_at,
                "updated_at": stmt.excluded.updated_at,
                "is_deleted": False,
                "deleted_at": None,
            },
        )
    else:
        for domain, (source_type, classification_source, model_name) in rows.items():
            existing = db.execute(
                select(DomainSourceType).where(DomainSourceType.domain == domain)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    DomainSourceType(
                        domain=domain,
                        source_type=source_type,
                        classification_source=classification_source,
                        classifier_version=CLASSIFIER_VERSION,
                        model_name=model_name,
                        classified_at=now,
                    )
                )
            else:
                existing.source_type = source_type
                existing.classification_source = classification_source
                existing.classifier_version = CLASSIFIER_VERSION
                existing.model_name = model_name
                existing.classified_at = now
                existing.is_deleted = False
                existing.deleted_at = None
        return
    db.execute(stmt)


def _backfill_current_run(
    db: Session,
    run_id: int,
    classifications: dict[str, str],
) -> None:
    if not classifications:
        return
    rows = db.execute(
        select(AnswerCitation.id, AnswerCitation.domain, AnswerCitation.url)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            QueryTask.is_deleted.is_(False),
            Answer.is_deleted.is_(False),
            AnswerCitation.is_deleted.is_(False),
        )
    ).all()
    ids_by_source_type: dict[str, list[int]] = defaultdict(list)
    for citation_id, domain, url in rows:
        resolved = domain_from_citation(domain, url)
        if resolved and resolved in classifications:
            ids_by_source_type[classifications[resolved]].append(citation_id)
    for source_type, citation_ids in ids_by_source_type.items():
        db.execute(
            update(AnswerCitation)
            .where(AnswerCitation.id.in_(citation_ids))
            .values(source_type=source_type)
        )


def _upsert_classifier_execution(
    db: Session,
    summary: DomainSourceTypeSummary,
    *,
    started_at: datetime,
    finished_at: datetime,
) -> None:
    existing = db.execute(
        select(AgentExecution).where(
            AgentExecution.run_id == summary.run_id,
            AgentExecution.agent_code == SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
            AgentExecution.schema_version == "1.0",
            AgentExecution.platform_code.is_(None),
            AgentExecution.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    status = "failed" if summary.has_degradation else "success"
    error_message = (
        f"{summary.degraded_count} domains degraded to other"
        if summary.has_degradation
        else None
    )
    payload = {
        "run_id": summary.run_id,
        "platform_code": None,
        "agent_code": SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
        "status": status,
        "schema_version": "1.0",
        "input_snapshot": {
            "classifier_version": summary.classifier_version,
            "unique_domain_count": summary.unique_domain_count,
        },
        "output_json": summary.to_dict(),
        "model_name": summary.model_name,
        "prompt_version": CLASSIFIER_VERSION,
        "error_message": error_message,
        "started_at": started_at,
        "finished_at": finished_at,
    }
    if existing is None:
        db.add(AgentExecution(**payload))
    else:
        for key, value in payload.items():
            setattr(existing, key, value)


def classify_run_source_types(
    db: Session,
    run_id: int,
    *,
    llm_client: _LLMClientProtocol,
    max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS,
    max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS,
) -> DomainSourceTypeSummary:
    started_at = now_store()
    samples = _load_domain_samples(db, run_id)
    domains = set(samples)
    cache = _load_valid_cache(db, domains)
    official_domains = _load_official_domains(db, run_id)
    db.commit()

    classifications: dict[str, str] = {}
    cache_hits = 0
    provider_hits = 0
    rule_hits = 0
    cache_rows: dict[str, tuple[str, str, str | None]] = {}

    for domain in samples:
        if _matches_known_domain(domain, official_domains):
            classifications[domain] = "enterprise_official"
            cache_rows[domain] = ("enterprise_official", "rule", None)
            rule_hits += 1

    for domain, source_type in cache.items():
        if domain in classifications:
            continue
        classifications[domain] = source_type
        cache_hits += 1

    for domain, sample in samples.items():
        if domain in classifications:
            continue
        if sample.provider_source_type:
            classifications[domain] = sample.provider_source_type
            cache_rows[domain] = (sample.provider_source_type, "provider", None)
            provider_hits += 1
            continue
        rule_type = classify_domain_by_rule(domain, official_domains)
        if rule_type:
            classifications[domain] = rule_type
            cache_rows[domain] = (rule_type, "rule", None)
            rule_hits += 1

    unknown_samples = [
        sample for domain, sample in samples.items() if domain not in classifications
    ]
    if unknown_samples:
        llm_classified, failed_domains, llm_calls, model_name = asyncio.run(
            _classify_unknown_domains_with_llm(
                llm_client,
                unknown_samples,
                run_id=run_id,
                max_batch_domains=max_batch_domains,
                max_batch_chars=max_batch_chars,
            )
        )
    else:
        llm_classified = {}
        failed_domains = set()
        llm_calls = 0
        model_name = None

    for domain, source_type in llm_classified.items():
        classifications[domain] = source_type
        cache_rows[domain] = (source_type, "llm", model_name)
    for domain in failed_domains:
        classifications[domain] = "other"

    finished_at = now_store()
    affected_platforms = sorted(
        {
            platform
            for domain in failed_domains
            for platform in samples.get(domain, _DomainSample(domain, set(), Counter(), [])).platform_codes
        }
    )
    summary = DomainSourceTypeSummary(
        run_id=run_id,
        unique_domain_count=len(domains),
        cache_hit_count=cache_hits,
        provider_hit_count=provider_hits,
        rule_hit_count=rule_hits,
        llm_classified_count=len(llm_classified),
        llm_call_count=llm_calls,
        success_count=len(domains) - len(failed_domains),
        degraded_count=len(failed_domains),
        classifier_version=CLASSIFIER_VERSION,
        model_name=model_name,
        degraded_domains=tuple(sorted(failed_domains)),
        affected_platform_codes=tuple(affected_platforms),
    )
    _upsert_cache(db, cache_rows, now=finished_at)
    _backfill_current_run(db, run_id, classifications)
    _upsert_classifier_execution(
        db,
        summary,
        started_at=started_at,
        finished_at=finished_at,
    )
    db.commit()
    return summary
