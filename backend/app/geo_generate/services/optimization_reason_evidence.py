"""优化理由 LLM 输入：批量加载完整回答证据（无 Prompt / 无 LLM）。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import Brand, BrandAlias, MonitorProject, Prompt
from app.geo_monitoring.observation_models import (
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)


@dataclass(frozen=True)
class ReasonCitationEvidence:
    title: str | None
    domain: str | None
    site_name: str | None
    source_type: str | None
    is_target_official_domain: bool | None


@dataclass(frozen=True)
class ReasonBrandEvidence:
    name: str
    role: str
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    rank_no: int | None
    sentiment_label: str | None


@dataclass(frozen=True)
class ReasonSentimentEvidence:
    sentiment: str
    raw_phrase: str
    evidence_text: str


@dataclass(frozen=True)
class ReasonObservationEvidence:
    observation_id: int
    run_id: int
    platform_code: str
    collected_at: datetime | None
    answer_text: str | None
    target_brand: ReasonBrandEvidence | None
    mentioned_brands: tuple[ReasonBrandEvidence, ...]
    sentiment_evidence: tuple[ReasonSentimentEvidence, ...]
    citations: tuple[ReasonCitationEvidence, ...]


@dataclass(frozen=True)
class ReasonEvidenceBundle:
    target_brand_name: str
    target_brand_aliases: tuple[str, ...]
    project_industry: str
    scene_tag_by_prompt: dict[int, str | None]
    observations_by_prompt: dict[int, tuple[ReasonObservationEvidence, ...]]


def load_optimization_reason_evidence(
    db: Session,
    *,
    project_id: int,
    target_brand_id: int,
    monitor_run_ids: Sequence[int],
    prompt_ids: Sequence[int],
) -> ReasonEvidenceBundle:
    """按精确 Run 范围批量加载全部成功有效 Observation 及其品牌/情绪/引用证据。"""
    project = db.get(MonitorProject, project_id)
    if project is None or project.is_deleted:
        raise ValueError(f"project not found: {project_id}")

    brand = db.get(Brand, target_brand_id)
    if (
        brand is None
        or brand.is_deleted
        or brand.project_id != project_id
        or brand.brand_type != "target"
    ):
        raise ValueError(
            f"target brand {target_brand_id} not found in project {project_id}"
        )

    aliases = db.execute(
        select(BrandAlias)
        .where(
            BrandAlias.brand_id == target_brand_id,
            BrandAlias.is_deleted.is_(False),
            BrandAlias.enabled.is_(True),
        )
        .order_by(BrandAlias.id.asc())
    ).scalars().all()
    target_brand_aliases = tuple(alias.alias_name for alias in aliases)

    prompt_id_list = [int(pid) for pid in prompt_ids]
    scene_tag_by_prompt: dict[int, str | None] = {pid: None for pid in prompt_id_list}
    if prompt_id_list:
        prompts = db.execute(
            select(Prompt).where(Prompt.id.in_(prompt_id_list), Prompt.is_deleted.is_(False))
        ).scalars().all()
        for prompt in prompts:
            if int(prompt.id) in scene_tag_by_prompt:
                scene_tag_by_prompt[int(prompt.id)] = prompt.scene_tag

    observations_by_prompt: dict[int, tuple[ReasonObservationEvidence, ...]] = {
        pid: () for pid in prompt_id_list
    }
    run_id_list = [int(rid) for rid in monitor_run_ids]
    if not prompt_id_list or not run_id_list:
        return ReasonEvidenceBundle(
            target_brand_name=brand.brand_name,
            target_brand_aliases=target_brand_aliases,
            project_industry=project.industry,
            scene_tag_by_prompt=scene_tag_by_prompt,
            observations_by_prompt=observations_by_prompt,
        )

    official_host = _parse_official_hostname(brand.official_domain)

    observations = list(
        db.execute(
            select(Observation).where(
                Observation.project_id == project_id,
                Observation.prompt_id.in_(prompt_id_list),
                Observation.run_id.in_(run_id_list),
                Observation.status == "success",
                Observation.is_valid.is_(True),
            )
        ).scalars().all()
    )
    if not observations:
        return ReasonEvidenceBundle(
            target_brand_name=brand.brand_name,
            target_brand_aliases=target_brand_aliases,
            project_industry=project.industry,
            scene_tag_by_prompt=scene_tag_by_prompt,
            observations_by_prompt=observations_by_prompt,
        )

    observation_ids = [int(obs.id) for obs in observations]

    brand_rows = list(
        db.execute(
            select(ObservationBrand, RunBrandScope)
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(ObservationBrand.observation_id.in_(observation_ids))
            .order_by(ObservationBrand.id.asc())
        ).all()
    )
    brands_by_observation: dict[int, list[tuple[ObservationBrand, RunBrandScope]]] = (
        defaultdict(list)
    )
    target_observation_brand_ids: list[int] = []
    for obs_brand, scope in brand_rows:
        brands_by_observation[int(obs_brand.observation_id)].append((obs_brand, scope))
        if scope.brand_role == "target":
            target_observation_brand_ids.append(int(obs_brand.id))

    phrases_by_observation_brand: dict[int, list[BrandSentimentPhrase]] = defaultdict(
        list
    )
    if target_observation_brand_ids:
        phrases = db.execute(
            select(BrandSentimentPhrase)
            .where(
                BrandSentimentPhrase.observation_brand_id.in_(
                    target_observation_brand_ids
                )
            )
            .order_by(BrandSentimentPhrase.id.asc())
        ).scalars().all()
        for phrase in phrases:
            phrases_by_observation_brand[int(phrase.observation_brand_id)].append(
                phrase
            )

    citations_by_observation: dict[int, list[ObservationCitation]] = defaultdict(list)
    citations = db.execute(
        select(ObservationCitation)
        .where(
            ObservationCitation.observation_id.in_(observation_ids),
            ObservationCitation.is_citation.is_(True),
        )
        .order_by(
            ObservationCitation.observation_id.asc(),
            ObservationCitation.citation_no.asc(),
            ObservationCitation.id.asc(),
        )
    ).scalars().all()
    for citation in citations:
        citations_by_observation[int(citation.observation_id)].append(citation)

    grouped: dict[int, list[ReasonObservationEvidence]] = defaultdict(list)
    for obs in observations:
        obs_id = int(obs.id)
        target_evidence: ReasonBrandEvidence | None = None
        mentioned: list[ReasonBrandEvidence] = []
        sentiment_items: list[ReasonSentimentEvidence] = []

        for obs_brand, scope in brands_by_observation.get(obs_id, []):
            evidence = ReasonBrandEvidence(
                name=scope.display_name_snapshot,
                role=scope.brand_role,
                is_mentioned=bool(obs_brand.is_mentioned),
                mention_count=int(obs_brand.mention_count or 0),
                first_position=obs_brand.first_position,
                rank_no=obs_brand.rank_no,
                sentiment_label=obs_brand.sentiment_label,
            )
            if scope.brand_role == "target":
                target_evidence = evidence
                for phrase in phrases_by_observation_brand.get(int(obs_brand.id), []):
                    sentiment_items.append(
                        ReasonSentimentEvidence(
                            sentiment=phrase.sentiment,
                            raw_phrase=phrase.raw_phrase,
                            evidence_text=phrase.evidence_text,
                        )
                    )
            else:
                mentioned.append(evidence)

        citation_evidence = tuple(
            ReasonCitationEvidence(
                title=citation.title,
                domain=citation.normalized_domain or citation.domain,
                site_name=citation.site_name,
                source_type=citation.source_type,
                is_target_official_domain=_match_official_domain(
                    official_host,
                    citation.normalized_domain or citation.domain,
                ),
            )
            for citation in citations_by_observation.get(obs_id, [])
        )

        grouped[int(obs.prompt_id)].append(
            ReasonObservationEvidence(
                observation_id=obs_id,
                run_id=int(obs.run_id),
                platform_code=obs.platform_code,
                collected_at=obs.collected_at,
                answer_text=_resolve_answer_text(obs),
                target_brand=target_evidence,
                mentioned_brands=tuple(mentioned),
                sentiment_evidence=tuple(sentiment_items),
                citations=citation_evidence,
            )
        )

    for prompt_id, items in grouped.items():
        items.sort(
            key=lambda item: (
                item.platform_code,
                item.collected_at is not None,
                item.collected_at or datetime.min,
                item.observation_id,
            )
        )
        observations_by_prompt[prompt_id] = tuple(items)

    return ReasonEvidenceBundle(
        target_brand_name=brand.brand_name,
        target_brand_aliases=target_brand_aliases,
        project_industry=project.industry,
        scene_tag_by_prompt=scene_tag_by_prompt,
        observations_by_prompt=observations_by_prompt,
    )


def _resolve_answer_text(obs: Observation) -> str | None:
    if obs.normalized_text:
        return obs.normalized_text
    if obs.raw_text:
        return obs.raw_text
    return None


def _parse_official_hostname(official_domain: str | None) -> str | None:
    if official_domain is None:
        return None
    raw = official_domain.strip()
    if not raw:
        return None
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    return normalize_domain(parsed.hostname)


def _match_official_domain(
    official_host: str | None,
    citation_domain: str | None,
) -> bool | None:
    if official_host is None:
        return None
    cite_host = normalize_domain(citation_domain)
    if cite_host is None:
        return False
    return cite_host == official_host
