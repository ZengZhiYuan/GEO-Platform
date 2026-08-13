"""Stage A：监测引用聚合为 Top N 信源与 URL 明细。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import Observation, ObservationCitation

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


@dataclass(frozen=True)
class SourceGroup:
    normalized_domain: str
    site_name: str
    citation_count: int
    urls: list[CitedUrl]


def load_top_source_groups(
    db: Session,
    *,
    project_id: int,
    window_start: datetime,
    window_end: datetime,
    top_n: int,
) -> list[SourceGroup]:
    """按窗口聚合 is_citation 引用，SQL 侧取 Top N 域名后再物化 URL 明细。"""
    if top_n <= 0:
        return []

    domain_expr = func.coalesce(
        func.nullif(func.trim(ObservationCitation.normalized_domain), ""),
        func.nullif(func.trim(ObservationCitation.domain), ""),
    )
    url_expr = func.coalesce(
        func.nullif(func.trim(ObservationCitation.normalized_url), ""),
        func.nullif(func.trim(ObservationCitation.url), ""),
    )

    eligible = (
        select(
            ObservationCitation.id.label("citation_id"),
            domain_expr.label("domain"),
            url_expr.label("url_key"),
            ObservationCitation.url,
            ObservationCitation.normalized_url,
            ObservationCitation.title,
            ObservationCitation.site_name,
            ObservationCitation.quoted_text,
            Observation.platform_code,
        )
        .join(Observation, ObservationCitation.observation_id == Observation.id)
        .join(MonitorRun, Observation.run_id == MonitorRun.id)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.completed_at.is_not(None),
            MonitorRun.completed_at >= window_start,
            MonitorRun.completed_at < window_end,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            ObservationCitation.is_citation.is_(True),
            domain_expr.is_not(None),
        )
    ).cte("eligible_citations")

    top_domains = (
        select(
            eligible.c.domain,
            func.count().label("citation_count"),
        )
        .group_by(eligible.c.domain)
        .order_by(func.count().desc(), eligible.c.domain.asc())
        .limit(top_n)
        .cte("top_domains")
    )

    detail_stmt = (
        select(
            eligible.c.citation_id,
            eligible.c.domain,
            eligible.c.url_key,
            eligible.c.url,
            eligible.c.normalized_url,
            eligible.c.title,
            eligible.c.site_name,
            eligible.c.quoted_text,
            eligible.c.platform_code,
            top_domains.c.citation_count.label("domain_citation_count"),
        )
        .select_from(eligible)
        .join(top_domains, top_domains.c.domain == eligible.c.domain)
        .order_by(
            top_domains.c.citation_count.desc(),
            eligible.c.domain.asc(),
            eligible.c.citation_id.asc(),
        )
    )
    rows = db.execute(detail_stmt).all()
    if not rows:
        return []

    return _materialize_source_groups(rows)


def _materialize_source_groups(rows) -> list[SourceGroup]:
    domain_order: list[str] = []
    domain_counts: dict[str, int] = {}
    domain_site_name: dict[str, str | None] = {}
    # domain -> url_key -> accumulator
    url_buckets: dict[str, dict[str, _UrlAcc]] = defaultdict(dict)

    for row in rows:
        domain = row.domain
        if domain not in domain_counts:
            domain_order.append(domain)
            domain_counts[domain] = int(row.domain_citation_count)
            domain_site_name[domain] = None

        site = (row.site_name or "").strip() or None
        if domain_site_name[domain] is None and site:
            domain_site_name[domain] = site

        url_key = row.url_key
        if not url_key:
            continue
        bucket = url_buckets[domain]
        acc = bucket.get(url_key)
        if acc is None:
            acc = _UrlAcc(url_key=url_key)
            bucket[url_key] = acc
        acc.add(row)

    groups: list[SourceGroup] = []
    for domain in domain_order:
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
        "_seen_quotes",
    )

    def __init__(self, *, url_key: str) -> None:
        self.url_key = url_key
        self.url: str | None = None
        self.title: str | None = None
        self.citation_count = 0
        self.platform_counts: dict[str, int] = {}
        self.quoted_texts: list[str] = []
        self._seen_quotes: set[str] = set()

    def add(self, row) -> None:
        self.citation_count += 1
        if self.url is None:
            raw_url = (row.url or "").strip() or None
            normalized = (row.normalized_url or "").strip() or None
            self.url = raw_url or normalized or self.url_key
        title = (row.title or "").strip() or None
        if self.title is None and title:
            self.title = title
        platform = row.platform_code
        self.platform_counts[platform] = self.platform_counts.get(platform, 0) + 1
        quote = (row.quoted_text or "").strip()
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
        )
