"""Stage A：监测引用按信源白名单聚合为 SourceGroup 与 URL 明细。

选择口径：固定信源域名白名单全取（不做 Top N 截断），且每个信源的
引用计数与 URL 明细只统计非目标导向问题（Observation.contains_brand=False
冻结列）的引用——品牌导向问题的引用天然偏向品牌自有内容，不作为
骨架归纳素材。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from sqlalchemy.orm import Session

from app.core.timezone import to_store
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.services.source_analysis import (
    SourceCitationUrlFact,
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

_QUOTED_TEXT_MAX_LEN = 300
_QUOTED_TEXT_MAX_SAMPLES = 5
# 前缀判重长度：去掉首尾空白后，前 N 字相同视为同一片段的截断版本（保留完整文本最长一份）
_QUOTED_TEXT_PREFIX_LEN = 10
# 单站 URL 上限（按 (-citation_count, normalized_url) 排序后截断）：小红书单轮试点
# 200 条，契合单批 200 条 / 256k token 的分类预算。
SOURCE_DOMAIN_URL_LIMITS: dict[str, int] = {"xiaohongshu.com": 200}
# 业务明确排除：这些域名不进入骨架分析（配置白名单、run 冻结快照均不再生效）。
# 当前临时约定：小红书暂不生成骨架；恢复时从本集合移除即可，路由与上限实现保留。
EXCLUDED_SOURCE_DOMAINS: frozenset[str] = frozenset({"xiaohongshu.com"})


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


def _normalize_whitelist(entries: Sequence[str] | None) -> list[str]:
    """白名单条目统一 normalize_domain（小写/去 www./去尾点）并按序去重。

    归一化非法条目（无点、带路径等）返回 None，直接丢弃，不阻断流程；
    ``EXCLUDED_SOURCE_DOMAINS`` 中的业务排除域名即使传入也不生效。
    """
    result: list[str] = []
    for entry in entries or []:
        domain = normalize_domain(str(entry))
        if not domain or domain in EXCLUDED_SOURCE_DOMAINS:
            continue
        if domain not in result:
            result.append(domain)
    return result


def _normalize_url_limits(limits: Mapping[str, int] | None) -> dict[str, int]:
    """映射 key 统一 normalize_domain（小写/去 www./去尾点），仅保留正整数上限。"""
    normalized: dict[str, int] = {}
    for domain, limit in (limits or {}).items():
        key = normalize_domain(str(domain))
        if key is None:
            continue
        try:
            value = int(limit)
        except (TypeError, ValueError):
            continue
        if value > 0:
            normalized[key] = value
    return normalized


def load_top_source_groups(
    db: Session,
    *,
    project_id: int,
    window_start: datetime,
    window_end: datetime,
    source_domain_whitelist: Sequence[str] | None,
    url_limit_by_domain: Mapping[str, int] | None = None,
) -> list[SourceGroup]:
    """按 source-urls 同口径聚合窗口内非目标导向引用，取白名单信源全量。

    白名单为空（配置清空）= 本次 run 选不到信源，直接返回空列表；
    窗口内没有引用的白名单域名自然缺席，不产生空组。

    ``url_limit_by_domain`` 为 None 时回退内置 ``SOURCE_DOMAIN_URL_LIMITS``；
    显式传 {} 表示不限制。
    """
    whitelist = _normalize_whitelist(source_domain_whitelist)
    if not whitelist:
        return []

    url_limits = _normalize_url_limits(
        SOURCE_DOMAIN_URL_LIMITS if url_limit_by_domain is None else url_limit_by_domain
    )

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

    def _facts(*, include_evidence: bool):
        # contains_brand=False：只统计非目标导向（自然问题）的引用，行级冻结口径。
        return iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=whitelist,
            include_evidence=include_evidence,
            contains_brand=False,
        )

    # 第一遍不取证据列，仅计数命中域名；与旧全量口径的两遍结构一致，避免
    # 为未入选域名加载 quoted_text 大字段。
    domain_counts: dict[str, int] = defaultdict(int)
    for fact in _facts(include_evidence=False):
        domain_counts[fact.normalized_domain] += 1
    if not domain_counts:
        return []

    # 输出保持白名单顺序（窗口内未命中的域名缺席）
    selected_domains = [domain for domain in whitelist if domain in domain_counts]
    return _materialize_source_groups(
        _facts(include_evidence=True),
        domain_counts=domain_counts,
        selected_domains=selected_domains,
        url_limit_by_domain=url_limits,
    )


def _materialize_source_groups(
    facts,
    *,
    domain_counts: dict[str, int],
    selected_domains: list[str],
    url_limit_by_domain: Mapping[str, int] | None = None,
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
        limit = (url_limit_by_domain or {}).get(domain)
        if limit is not None:
            urls = urls[:limit]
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
