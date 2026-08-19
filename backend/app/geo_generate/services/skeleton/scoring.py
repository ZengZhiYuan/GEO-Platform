"""多维度骨架分析的确定性引用评分与选样。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from typing import Sequence

from app.geo_generate.services.skeleton.selection import (
    is_near_duplicate_title,
    normalize_title,
)

_HUNDRED = Decimal("100")
_SIX_PLACES = Decimal("0.000001")
_THREE_PLACES = Decimal("0.001")


@dataclass(frozen=True, slots=True)
class CitationMetrics:
    citation_count: int
    prompt_coverage_count: int
    platform_coverage_count: int
    run_coverage_count: int


@dataclass(frozen=True, slots=True)
class ScoredUrl:
    normalized_domain: str
    normalized_url: str
    url: str
    title: str | None
    metrics: CitationMetrics
    source_metrics: CitationMetrics
    source_score: Decimal | None = None
    global_score: Decimal | None = None
    rank: int | None = None
    score_breakdown: dict | None = None
    ai_platform_counts: dict[str, int] = field(default_factory=dict)
    quoted_texts: list[str] = field(default_factory=list)

    def with_global_score(self, score: Decimal, *, rank: int) -> ScoredUrl:
        return replace(self, global_score=score, rank=rank)


@dataclass(frozen=True, slots=True)
class CrossSourceSelection:
    selected: tuple[ScoredUrl, ...]
    rejected: tuple[ScoredUrl, ...]
    k_effective: int
    per_source_cap: int
    representative_urls: tuple[str, ...] = ()
    rejection_reasons: dict[str, str] = field(default_factory=dict)


def _ratio(numerator: int, denominator: int) -> Decimal:
    if denominator <= 0:
        return Decimal("0")
    return (Decimal(numerator) / Decimal(denominator)).quantize(
        _SIX_PLACES, rounding=ROUND_HALF_UP
    )


def _score(components: dict[str, Decimal], weights: dict[str, Decimal]) -> Decimal:
    return (sum(components[key] * weights[key] for key in components) * _HUNDRED).quantize(
        _THREE_PLACES, rounding=ROUND_HALF_UP
    )


def _sort_key(item: ScoredUrl, *, score: Decimal) -> tuple:
    metrics = item.metrics
    return (
        -score,
        -metrics.citation_count,
        -metrics.prompt_coverage_count,
        -metrics.platform_coverage_count,
        -metrics.run_coverage_count,
        item.normalized_url,
    )


def score_source_urls(urls: Sequence[ScoredUrl]) -> list[ScoredUrl]:
    """按信源内分母计算评分，并返回稳定排序后的新对象。"""
    weights = {
        "citation_share": Decimal("0.40"),
        "prompt_coverage": Decimal("0.25"),
        "platform_coverage": Decimal("0.20"),
        "run_stability": Decimal("0.15"),
    }
    scored: list[ScoredUrl] = []
    for item in urls:
        components = {
            "citation_share": _ratio(
                item.metrics.citation_count, item.source_metrics.citation_count
            ),
            "prompt_coverage": _ratio(
                item.metrics.prompt_coverage_count,
                item.source_metrics.prompt_coverage_count,
            ),
            "platform_coverage": _ratio(
                item.metrics.platform_coverage_count,
                item.source_metrics.platform_coverage_count,
            ),
            "run_stability": _ratio(
                item.metrics.run_coverage_count,
                item.source_metrics.run_coverage_count,
            ),
        }
        score = _score(components, weights)
        scored.append(
            replace(
                item,
                source_score=score,
                score_breakdown={
                    "version": "citation_score_v1",
                    "weights": {key: str(value) for key, value in weights.items()},
                    "components": {
                        key: str(value.quantize(_SIX_PLACES))
                        for key, value in components.items()
                    },
                    "metrics": {
                        "numerators": {
                            "citation_count": item.metrics.citation_count,
                            "prompt_coverage_count": item.metrics.prompt_coverage_count,
                            "platform_coverage_count": item.metrics.platform_coverage_count,
                            "run_coverage_count": item.metrics.run_coverage_count,
                        },
                        "denominators": {
                            "citation_count": item.source_metrics.citation_count,
                            "prompt_coverage_count": item.source_metrics.prompt_coverage_count,
                            "platform_coverage_count": item.source_metrics.platform_coverage_count,
                            "run_coverage_count": item.source_metrics.run_coverage_count,
                        },
                    },
                    "score": str(score),
                },
            )
        )
    return sorted(scored, key=lambda item: _sort_key(item, score=item.source_score or Decimal("0")))


def rank_global_champions(
    source_winners: Sequence[ScoredUrl], *, project_metrics: CitationMetrics
) -> list[ScoredUrl]:
    """在每个信源的原始冠军之间计算全局评分。"""
    if not source_winners:
        return []
    max_citations = max(item.metrics.citation_count for item in source_winners)
    max_source_citations = max(
        item.source_metrics.citation_count for item in source_winners
    )
    weights = {
        "citation_strength": Decimal("0.35"),
        "prompt_coverage": Decimal("0.25"),
        "platform_coverage": Decimal("0.20"),
        "run_stability": Decimal("0.10"),
        "source_authority": Decimal("0.10"),
    }
    provisional: list[ScoredUrl] = []
    for item in source_winners:
        components = {
            "citation_strength": _ratio(item.metrics.citation_count, max_citations),
            "prompt_coverage": _ratio(
                item.metrics.prompt_coverage_count,
                project_metrics.prompt_coverage_count,
            ),
            "platform_coverage": _ratio(
                item.metrics.platform_coverage_count,
                project_metrics.platform_coverage_count,
            ),
            "run_stability": _ratio(
                item.metrics.run_coverage_count,
                project_metrics.run_coverage_count,
            ),
            "source_authority": _ratio(
                item.source_metrics.citation_count, max_source_citations
            ),
        }
        provisional.append(
            replace(
                item,
                global_score=_score(components, weights),
                score_breakdown={
                    "version": "citation_score_v1",
                    "weights": {key: str(value) for key, value in weights.items()},
                    "components": {
                        key: str(value.quantize(_SIX_PLACES))
                        for key, value in components.items()
                    },
                    "metrics": {
                        "numerators": {
                            "citation_count": item.metrics.citation_count,
                            "prompt_coverage_count": item.metrics.prompt_coverage_count,
                            "platform_coverage_count": item.metrics.platform_coverage_count,
                            "run_coverage_count": item.metrics.run_coverage_count,
                        },
                        "denominators": {
                            "citation_count_max": max_citations,
                            "prompt_coverage_count": project_metrics.prompt_coverage_count,
                            "platform_coverage_count": project_metrics.platform_coverage_count,
                            "run_coverage_count": project_metrics.run_coverage_count,
                            "source_citation_count_max": max_source_citations,
                        },
                    },
                    "score": str(_score(components, weights)),
                },
            )
        )
    ordered = sorted(
        provisional,
        key=lambda item: _sort_key(item, score=item.global_score or Decimal("0")),
    )
    return [replace(item, rank=index) for index, item in enumerate(ordered, start=1)]


def champion_fetch_candidates(
    ranked: Sequence[ScoredUrl], max_gap: Decimal, max_rank: int
) -> tuple[ScoredUrl, ...]:
    """返回原始冠军及可用于抓取兜底的近似并列候选。"""
    if not ranked:
        return ()
    leader = ranked[0]
    leader_score = leader.global_score if leader.global_score is not None else leader.source_score
    if leader_score is None:
        raise ValueError("champion candidates require a score")
    accepted: list[ScoredUrl] = []
    for item in ranked:
        score = item.global_score if item.global_score is not None else item.source_score
        if score is None:
            continue
        rank = item.rank or len(accepted) + 1
        if rank > max_rank or leader_score - score > max_gap:
            continue
        accepted.append(item)
    return tuple(accepted)


def _title_key(item: ScoredUrl) -> str:
    return normalize_title(item.title) or item.normalized_url.casefold()


def select_cross_source_type_urls(
    urls: Sequence[ScoredUrl], *, select_k: int
) -> CrossSourceSelection:
    """多信源类型样本：先保底，再按评分竞争并限制单信源占比。"""
    by_domain: dict[str, list[ScoredUrl]] = defaultdict(list)
    for item in urls:
        if item.source_score is None:
            raise ValueError("cross-source selection requires source scores")
        by_domain[item.normalized_domain].append(item)
    source_count = len(by_domain)
    if source_count == 0:
        return CrossSourceSelection((), (), max(0, select_k), 0)
    k_effective = max(select_k, source_count)
    per_source_cap = min(
        k_effective,
        max(ceil(k_effective / source_count), ceil(k_effective * 0.30)),
    )
    ordered_by_domain = {
        domain: sorted(
            items,
            key=lambda item: _sort_key(item, score=item.source_score or Decimal("0")),
        )
        for domain, items in by_domain.items()
    }
    selected: list[ScoredUrl] = []
    selected_titles: set[str] = set()
    used_by_domain: dict[str, int] = defaultdict(int)
    selected_urls: set[str] = set()
    representative_urls: list[str] = []
    rejection_reasons: dict[str, str] = {}

    for domain in sorted(ordered_by_domain):
        representative = next(
            (
                item
                for item in ordered_by_domain[domain]
                if not is_near_duplicate_title(_title_key(item), selected_titles)
            ),
            ordered_by_domain[domain][0],
        )
        selected.append(representative)
        selected_titles.add(_title_key(representative))
        selected_urls.add(representative.normalized_url)
        representative_urls.append(representative.normalized_url)
        used_by_domain[domain] += 1

    remaining = [
        item
        for domain, items in ordered_by_domain.items()
        for item in items
        if item.normalized_url not in selected_urls
    ]
    remaining.sort(key=lambda item: _sort_key(item, score=item.source_score or Decimal("0")))
    for item in remaining:
        if len(selected) >= k_effective:
            rejection_reasons[item.normalized_url] = "selection_limit"
            continue
        if used_by_domain[item.normalized_domain] >= per_source_cap:
            rejection_reasons[item.normalized_url] = "source_cap"
            continue
        title_key = _title_key(item)
        if is_near_duplicate_title(title_key, selected_titles):
            rejection_reasons[item.normalized_url] = "duplicate_title"
            continue
        selected.append(item)
        selected_titles.add(title_key)
        selected_urls.add(item.normalized_url)
        used_by_domain[item.normalized_domain] += 1
    return CrossSourceSelection(
        selected=tuple(selected),
        rejected=tuple(
            item
            for domain in sorted(ordered_by_domain)
            for item in ordered_by_domain[domain]
            if item.normalized_url in rejection_reasons
        ),
        k_effective=k_effective,
        per_source_cap=per_source_cap,
        representative_urls=tuple(representative_urls),
        rejection_reasons=rejection_reasons,
    )


__all__ = [
    "CitationMetrics",
    "CrossSourceSelection",
    "ScoredUrl",
    "champion_fetch_candidates",
    "rank_global_champions",
    "score_source_urls",
    "select_cross_source_type_urls",
]
