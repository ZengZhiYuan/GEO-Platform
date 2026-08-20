"""Stage A：监测引用聚合为 Top N 信源与 URL 明细。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.timezone import to_store
from app.geo_monitoring.services.source_analysis import (
    SourceCitationUrlFact,
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

_QUOTED_TEXT_MAX_LEN = 300
_QUOTED_TEXT_MAX_SAMPLES = 5
# 前缀判重长度：去掉首尾空白后，前 N 字相同视为同一片段的截断版本（保留完整文本最长一份）
_QUOTED_TEXT_PREFIX_LEN = 10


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
    """按 source-urls 同口径聚合窗口内引用，并取 Top N 域名。"""
    if top_n <= 0:
        return []

    # 窗口来自 SkeletonAnalysisRun 行（UTC 存储）；SQLite 等驱动读回后丢失 tzinfo，
    # 统一归为 UTC aware，避免下游 _normalize_bound 把 naive 当项目本地时间导致窗口偏移。
    window_start = to_store(window_start)
    window_end = to_store(window_end)

    _project, scope, _data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=None,
        start_at=window_start,
        end_at=window_end,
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
    return _materialize_source_groups(
        iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=selected_domains,
            include_evidence=True,
        ),
        domain_counts=domain_counts,
        selected_domains=selected_domains,
    )


def _materialize_source_groups(
    facts, *, domain_counts: dict[str, int], selected_domains: list[str]
) -> list[SourceGroup]:
    domain_site_name: dict[str, str | None] = {}
    # domain -> url_key -> accumulator
    url_buckets: dict[str, dict[str, _UrlAcc]] = defaultdict(dict)

    for fact in facts:
        domain = fact.normalized_domain
        domain_site_name.setdefault(domain, None)
        site = (fact.site_name or "").strip() or None
        if domain_site_name[domain] is None and site:
            domain_site_name[domain] = site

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
        "_by_prefix",
        "_raw_lens",
    )

    def __init__(self, *, url_key: str) -> None:
        self.url_key = url_key
        self.url: str | None = None
        self.title: str | None = None
        self.citation_count = 0
        self.platform_counts: dict[str, int] = {}
        self.quoted_texts: list[str] = []
        self._by_prefix: dict[str, int] = {}  # 前 N 字前缀 -> quoted_texts 下标
        self._raw_lens: list[int] = []  # 与 quoted_texts 平行的完整文本长度（用于比长）

    def add(self, fact: SourceCitationUrlFact) -> None:
        self.citation_count += 1
        if self.url is None:
            self.url = fact.normalized_url
        title = (fact.title or "").strip() or None
        if self.title is None and title:
            self.title = title
        platform = fact.platform_code or ""
        self.platform_counts[platform] = self.platform_counts.get(platform, 0) + 1
        quote = (fact.quoted_text or "").strip()
        if not quote:
            return
        # 同源判重：前 N 字相同视为同一片段的截断版本，保留完整文本最长的一份。
        # 比长用未截断长度；存储仍截断到 _QUOTED_TEXT_MAX_LEN 以控制下游 prompt 成本。
        key = quote[:_QUOTED_TEXT_PREFIX_LEN]
        idx = self._by_prefix.get(key)
        if idx is None:
            if len(self.quoted_texts) < _QUOTED_TEXT_MAX_SAMPLES:
                self._by_prefix[key] = len(self.quoted_texts)
                self._raw_lens.append(len(quote))
                self.quoted_texts.append(quote[:_QUOTED_TEXT_MAX_LEN])
        elif len(quote) > self._raw_lens[idx]:
            self._raw_lens[idx] = len(quote)
            self.quoted_texts[idx] = quote[:_QUOTED_TEXT_MAX_LEN]

    def to_cited_url(self) -> CitedUrl:
        return CitedUrl(
            url=self.url or self.url_key,
            normalized_url=self.url_key,
            title=self.title,
            citation_count=self.citation_count,
            ai_platform_counts=dict(self.platform_counts),
            quoted_texts=list(self.quoted_texts),
        )
