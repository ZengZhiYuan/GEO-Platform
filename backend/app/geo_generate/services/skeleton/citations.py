"""Stage A：监测引用聚合为 Top N 信源与 URL 明细。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import from_store
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.services.source_analysis import (
    SourceCitationUrlFact,
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

_QUOTED_TEXT_MAX_LEN = 300
_QUOTED_TEXT_MAX_SAMPLES = 3


@dataclass(frozen=True)
class CitedUrl:
    url: str
    normalized_url: str
    title: str | None
    citation_count: int
    ai_platform_counts: dict[str, int]
    quoted_texts: list[str]
    prompt_coverage_count: int = 0
    run_coverage_count: int = 0


@dataclass(frozen=True)
class SourceGroup:
    normalized_domain: str
    site_name: str
    citation_count: int
    urls: list[CitedUrl]
    prompt_coverage_count: int = 0
    platform_coverage_count: int = 0
    run_coverage_count: int = 0
    project_prompt_coverage_count: int = 0
    project_platform_coverage_count: int = 0
    project_run_coverage_count: int = 0


def load_top_source_groups(
    db: Session,
    *,
    project_id: int,
    window_start: datetime,
    window_end: datetime,
    top_n: int,
) -> list[SourceGroup]:
    """按 source-urls 同口径聚合窗口内引用，并取 Top N 域名。"""
    if top_n <= 0:
        return []

    _project, scope, _data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=None,
        start_at=from_store(window_start),
        end_at=from_store(window_end),
        end_exclusive=True,
    )
    domain_counts: dict[str, int] = defaultdict(int)
    for fact in iter_source_citation_url_facts(db, scope):
        domain_counts[fact.normalized_domain] += 1
    if not domain_counts:
        return []

    selected_domains = [
        domain
        for domain, _count in sorted(
            domain_counts.items(), key=lambda item: (-item[1], item[0])
        )[:top_n]
    ]
    project_conditions = [
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
    ]
    if scope.prompt_ids is not None:
        project_conditions.append(Observation.prompt_id.in_(scope.prompt_ids))
    if scope.platform_codes is not None:
        project_conditions.append(
            Observation.platform_code.in_(scope.platform_codes)
        )
    project_metrics = db.execute(
        select(
            func.count(func.distinct(Observation.prompt_id)),
            func.count(func.distinct(Observation.platform_code)),
            func.count(func.distinct(Observation.run_id)),
        ).where(*project_conditions)
    ).one()
    return _materialize_source_groups(
        iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=selected_domains,
            include_evidence=True,
        ),
        domain_counts=domain_counts,
        selected_domains=selected_domains,
        project_metrics=tuple(int(value or 0) for value in project_metrics),
    )


def _materialize_source_groups(
    facts,
    *,
    domain_counts: dict[str, int],
    selected_domains: list[str],
    project_metrics: tuple[int, int, int] = (0, 0, 0),
) -> list[SourceGroup]:
    domain_site_name: dict[str, str | None] = {}
    domain_prompts: dict[str, set[int]] = defaultdict(set)
    domain_platforms: dict[str, set[str]] = defaultdict(set)
    domain_runs: dict[str, set[int]] = defaultdict(set)
    # domain -> url_key -> accumulator
    url_buckets: dict[str, dict[str, _UrlAcc]] = defaultdict(dict)

    for fact in facts:
        domain = fact.normalized_domain
        domain_site_name.setdefault(domain, None)
        site = (fact.site_name or "").strip() or None
        if domain_site_name[domain] is None and site:
            domain_site_name[domain] = site
        if fact.prompt_id is not None:
            domain_prompts[domain].add(int(fact.prompt_id))
        if fact.platform_code:
            domain_platforms[domain].add(str(fact.platform_code))
        if fact.run_id is not None:
            domain_runs[domain].add(int(fact.run_id))

        url_key = fact.normalized_url
        bucket = url_buckets[domain]
        acc = bucket.get(url_key)
        if acc is None:
            acc = _UrlAcc(url_key=url_key)
            bucket[url_key] = acc
        acc.add(fact)

    groups: list[SourceGroup] = []
    for domain in selected_domains:
        urls = sorted(
            (acc.to_cited_url() for acc in url_buckets[domain].values()),
            key=lambda u: (-u.citation_count, u.normalized_url),
        )
        groups.append(
            SourceGroup(
                normalized_domain=domain,
                site_name=domain_site_name[domain] or domain,
                citation_count=domain_counts[domain],
                urls=urls,
                prompt_coverage_count=len(domain_prompts[domain]),
                platform_coverage_count=len(domain_platforms[domain]),
                run_coverage_count=len(domain_runs[domain]),
                project_prompt_coverage_count=project_metrics[0],
                project_platform_coverage_count=project_metrics[1],
                project_run_coverage_count=project_metrics[2],
            )
        )
    return groups


class _UrlAcc:
    __slots__ = (
        "url_key",
        "url",
        "title",
        "citation_count",
        "platform_counts",
        "quoted_texts",
        "prompt_ids",
        "run_ids",
        "_seen_quotes",
    )

    def __init__(self, *, url_key: str) -> None:
        self.url_key = url_key
        self.url: str | None = None
        self.title: str | None = None
        self.citation_count = 0
        self.platform_counts: dict[str, int] = {}
        self.quoted_texts: list[str] = []
        self.prompt_ids: set[int] = set()
        self.run_ids: set[int] = set()
        self._seen_quotes: set[str] = set()

    def add(self, fact: SourceCitationUrlFact) -> None:
        self.citation_count += 1
        if self.url is None:
            self.url = fact.normalized_url
        title = (fact.title or "").strip() or None
        if self.title is None and title:
            self.title = title
        platform = fact.platform_code or ""
        self.platform_counts[platform] = self.platform_counts.get(platform, 0) + 1
        if fact.prompt_id is not None:
            self.prompt_ids.add(int(fact.prompt_id))
        if fact.run_id is not None:
            self.run_ids.add(int(fact.run_id))
        quote = (fact.quoted_text or "").strip()
        if (
            quote
            and quote not in self._seen_quotes
            and len(self.quoted_texts) < _QUOTED_TEXT_MAX_SAMPLES
        ):
            self._seen_quotes.add(quote)
            self.quoted_texts.append(quote[:_QUOTED_TEXT_MAX_LEN])

    def to_cited_url(self) -> CitedUrl:
        return CitedUrl(
            url=self.url or self.url_key,
            normalized_url=self.url_key,
            title=self.title,
            citation_count=self.citation_count,
            ai_platform_counts=dict(self.platform_counts),
            quoted_texts=list(self.quoted_texts),
            prompt_coverage_count=len(self.prompt_ids),
            run_coverage_count=len(self.run_ids),
        )
