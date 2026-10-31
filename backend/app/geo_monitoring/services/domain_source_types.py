"""Domain source_type classification cache and run backfill service."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import case, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.core.timezone import now_store
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import DomainSourceTypeLLMOutput
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import (
    Brand,
    DomainSourceType,
    MonitorRun,
    MonitorProject,
)
from app.geo_monitoring.observation_models import Observation, ObservationCitation
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    build_run_analysis_failure_context,
)
from app.geo_monitoring.services.metadata import resolve_display_source_type

logger = logging.getLogger(__name__)

SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE = "source_domain_classifier"
CLASSIFIER_VERSION = "domain-source-type-v1.1.0"
# ObservationCitation.classifier_version（整数冻结版本；字符串 CLASSIFIER_VERSION 供执行审计）
CURRENT_CITATION_CLASSIFIER_VERSION = 1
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

# 规范站点名来源：provider 表示分析流程按同域名 site_name 样本自动归一化；
# manual 表示人工配置，自动归一化永不覆盖。
AUTO_CANONICAL_SITE_NAME_SOURCE = "provider"
MANUAL_CANONICAL_SITE_NAME_SOURCE = "manual"

# 父域名 reconcile 的安全约束：已知多段公共后缀（registrable domain 之上）不得作为分类锚点。
# 这是一份防御性子集，并非完整 PSL；组合下方的 generic-SLD-under-ccTLD 启发式共同收紧边界。
_PUBLIC_SUFFIX_PARENTS = frozenset(
    {
        "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn", "mil.cn",
        "com.hk", "net.hk", "org.hk", "edu.hk", "gov.hk",
        "com.tw", "org.tw", "net.tw",
        "com.au", "net.au", "org.au", "edu.au",
        "co.uk", "org.uk", "ac.uk", "gov.uk",
        "co.jp", "or.jp", "ne.jp", "ac.jp", "go.jp",
        "com.br", "net.br", "org.br", "co.kr", "com.kr", "com.ru",
    }
)
_GENERIC_SECOND_LEVEL_LABELS = frozenset({"com", "net", "org", "gov", "edu", "ac", "mil", "co"})


def _is_one_hop_parent(domain: str, parent: str) -> bool:
    """``domain`` 是否为 ``parent`` 的直接子域（仅一跳），如 m.toutiao.com 对 toutiao.com。"""
    prefix, dot, rest = domain.partition(".")
    return bool(dot) and rest == parent


def _is_public_suffix_parent(domain: str) -> bool:
    """``domain`` 是否像公共后缀（registrable domain 之上），不得作为 reconcile 锚点。

    启发式：命中显式公共后缀集合，或形如 generic-SLD + 2 字母 ccTLD（com.cn / co.uk 等）。
    """
    if domain in _PUBLIC_SUFFIX_PARENTS:
        return True
    labels = domain.split(".")
    return (
        len(labels) == 2
        and labels[0] in _GENERIC_SECOND_LEVEL_LABELS
        and len(labels[1]) == 2
    )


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
    # 批次级诊断：仅记录 domain 文本与计数，不含敏感内容；向后兼容新增字段。
    invalid_items_count: int = 0
    repaired_or_reconciled_count: int = 0
    llm_batch_diagnostics: tuple[dict[str, Any], ...] = ()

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
            ObservationCitation.domain,
            ObservationCitation.url,
            ObservationCitation.title,
            ObservationCitation.site_name,
            ObservationCitation.source_type,
            Observation.platform_code,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .where(Observation.run_id == run_id)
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


def load_canonical_site_names(
    db: Session, domains: Collection[str]
) -> dict[str, str]:
    """批量读取 domain -> 规范站点展示名（单次查询，禁止 N+1）。

    只返回未软删除且 trim 后非空的规范名；未归一化（``NULL``）与空白值不出现在
    结果中，调用方据此按「规范名 → 原始 site_name → 规范化 domain」回退。
    """
    wanted = {domain for domain in domains if domain}
    if not wanted:
        return {}
    rows = db.execute(
        select(DomainSourceType.domain, DomainSourceType.canonical_site_name).where(
            DomainSourceType.domain.in_(wanted),
            DomainSourceType.is_deleted.is_(False),
            DomainSourceType.canonical_site_name.is_not(None),
        )
    ).all()
    return {
        domain: name.strip()
        for domain, name in rows
        if isinstance(name, str) and name.strip()
    }


def _load_official_domains_by_project(db: Session, project_id: int) -> set[str]:
    """加载项目与 active 品牌的官网域名（规范化后）。"""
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


def _load_official_domains(db: Session, run_id: int) -> set[str]:
    project_id = db.execute(
        select(MonitorRun.project_id).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if project_id is None:
        return set()
    return _load_official_domains_by_project(db, project_id)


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


def _resolve_source_types_with_unknown(
    db: Session,
    project_id: int,
    domains: set[str],
) -> tuple[dict[str, tuple[str, str | None]], set[str]]:
    """批量解析域名分类，并返回未命中官方/缓存/规则的域名集合。

    解析优先级 官方域名→缓存→规则→other；classifier_version 仅缓存命中时有值。
    缓存查询不按 classifier_version 过滤，仅过滤软删除（与链接检查回填口径一致）。
    只读，不写缓存表。
    """
    if not domains:
        return {}, set()
    official = _load_official_domains_by_project(db, project_id)
    cache_rows = db.execute(
        select(DomainSourceType).where(
            DomainSourceType.domain.in_(domains),
            DomainSourceType.is_deleted.is_(False),
        )
    ).scalars()
    cache_by_domain = {
        row.domain: (row.source_type, row.classifier_version) for row in cache_rows
    }

    result: dict[str, tuple[str, str | None]] = {}
    unknown: set[str] = set()
    for domain in domains:
        if _matches_known_domain(domain, official):
            result[domain] = ("enterprise_official", None)
            continue
        if domain in cache_by_domain:
            result[domain] = cache_by_domain[domain]
            continue
        rule_type = classify_domain_by_rule(domain, official)
        if rule_type:
            result[domain] = (rule_type, None)
            continue
        unknown.add(domain)
        result[domain] = ("other", None)
    return result, unknown


def resolve_source_types_for_domains(
    db: Session,
    project_id: int,
    domains: set[str],
) -> dict[str, tuple[str, str | None]]:
    """批量解析域名分类（官方域名→缓存→规则→other），只读，不写缓存表。"""
    resolved, _ = _resolve_source_types_with_unknown(db, project_id, domains)
    return resolved


@dataclass(frozen=True)
class WorkDomainClassificationResult:
    """作品新增/导入场景域名分类结果与 LLM 审计摘要。

    - ``by_domain``：全量 domain -> (source_type, classifier_version)；LLM 结果为
      (type, CLASSIFIER_VERSION)，官方/规则为 (type, None)，缓存命中为缓存值，
      LLM 失败降级为 ("other", None)。
    - 其余字段为 LLM 调用审计（无 run 上下文，不写 AgentExecution，仅日志）。
    """

    by_domain: dict[str, tuple[str, str | None]]
    llm_classified_count: int
    llm_call_count: int
    model_name: str | None
    degraded_count: int
    degraded_domains: tuple[str, ...]
    llm_batch_diagnostics: tuple[dict[str, Any], ...]


def classify_domains_for_work_creation(
    db: Session,
    project_id: int,
    domains_with_titles: dict[str, list[str]],
    *,
    llm_client: _LLMClientProtocol,
    max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS,
    max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS,
) -> WorkDomainClassificationResult:
    """作品新增/导入场景域名分类：官方域名→缓存→规则→LLM→other。

    仅对未命中官方/缓存/规则的域名调用 LLM（缓存中已有 other 条目视为命中，
    不重复分类）；LLM 分类成功的域名写入 geo_domain_source_type
    （classification_source='llm'）并 commit。调用方保证在创建事务提交后调用
    本函数（LLM 不进长事务）。批量域名一次聚合调用（分批阈值内单次请求）。
    """
    resolved, unknown = _resolve_source_types_with_unknown(
        db, project_id, set(domains_with_titles)
    )
    cache_rows: dict[str, tuple[str, str, str | None]] = {}
    llm_classified: dict[str, str] = {}
    failed_domains: set[str] = set()
    llm_calls = 0
    model_name: str | None = None
    batch_diagnostics: list[dict[str, Any]] = []
    if unknown:
        samples = [
            _DomainSample(
                domain=domain,
                platform_codes=set(),
                site_names=Counter(),
                sample_titles=list(domains_with_titles[domain][:_MAX_TITLES_PER_DOMAIN]),
            )
            for domain in sorted(unknown)
        ]
        context = LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_WORK_SOURCE_CLASSIFY,
            operation=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
            biz_type="tracked_work",
            biz_id=str(project_id),
            project_id=project_id,
        )
        llm_classified, failed_domains, llm_calls, model_name, batch_diagnostics = asyncio.run(
            _classify_unknown_domains_with_llm(
                llm_client,
                samples,
                run_id=0,  # 占位；request_id_prefix 提供时请求 run_id 为 None
                project_id=project_id,
                max_batch_domains=max_batch_domains,
                max_batch_chars=max_batch_chars,
                request_id_prefix=f"project-{project_id}-work-create",
                failure_context=context,
            )
        )
    by_domain: dict[str, tuple[str, str | None]] = dict(resolved)
    for domain, source_type in llm_classified.items():
        by_domain[domain] = (source_type, CLASSIFIER_VERSION)
        cache_rows[domain] = (source_type, "llm", model_name)
    for domain in failed_domains:
        by_domain[domain] = ("other", None)
    if failed_domains:
        # 结构化降级审计（无 run 上下文，不写 AgentExecution）
        logger.warning(
            "work_domain_llm_classifier degraded=%d domains=%s llm_calls=%d classified=%d",
            len(failed_domains),
            ",".join(sorted(failed_domains)),
            llm_calls,
            len(llm_classified),
        )
    if cache_rows:
        _upsert_cache(db, cache_rows, now=now_store())
        db.commit()
    return WorkDomainClassificationResult(
        by_domain=by_domain,
        llm_classified_count=len(llm_classified),
        llm_call_count=llm_calls,
        model_name=model_name,
        degraded_count=len(failed_domains),
        degraded_domains=tuple(sorted(failed_domains)),
        llm_batch_diagnostics=tuple(batch_diagnostics),
    )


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


@dataclass(frozen=True)
class _ReconcileResult:
    """LLM 输出与输入域名的 reconcile 结果。

    - ``classified``：成功映射到 source_type 的输入域名（含精确匹配与父域名 reconcile）。
    - ``failed``：降级为 other 的输入域名（missing + conflict）。
    - ``missing_domains``：LLM 完全未覆盖的输入域名。
    - ``extra_domains``：LLM 返回但无法安全映射到任何输入的域名（hallucinated）。
    - ``conflict_domains``：同一输入域名得到多个互斥 source_type。
    - ``invalid_items_count``：因 schema/枚举校验失败被丢弃的 LLM 条目数。
    - ``repaired_or_reconciled_count``：通过父域名 reconcile 挽救的输入域名数。
    - ``reconciled_mappings``：input_domain -> 父域名 的 reconcile 审计映射；宽父域
      （如 ``example.com``）可能把异构子域名统一标注，保留该映射便于事后审计。
    """

    classified: dict[str, str]
    failed: frozenset[str]
    missing_domains: frozenset[str]
    extra_domains: frozenset[str]
    conflict_domains: frozenset[str]
    invalid_items_count: int
    repaired_or_reconciled_count: int
    reconciled_mappings: dict[str, str]


def _reconcile_llm_items(
    output: DomainSourceTypeLLMOutput,
    input_domains: set[str],
) -> _ReconcileResult:
    """稳健 reconcile：单个 extra / 父域名 / 重复 / 非法枚举不得连累整批。

    策略：
    1. 校验失败的条目（schema 或 source_type 枚举）只计入 ``invalid_items_count``，不拖垮整批。
    2. 精确匹配输入域名的条目直接采纳；同一域名重复返回相同 source_type 去重采纳。
    3. LLM 把子域名改写为父域名时（如 ``m.toutiao.com`` -> ``toutiao.com``），把该 source_type
       应用到所有以该父域名为后缀的输入子域名；这是“明确的一组子域名”的确定性映射。
    4. 无法映射到任何输入的返回域名（hallucinated）只记录到 ``extra_domains``，绝不被采纳。
    5. 同一输入域名出现互斥 source_type（精确或 reconcile 来源）时该域名降级并记录 conflict。
    6. 仍缺失的输入域名降级为 other，但不影响其他有效项。
    """
    # 1. 校验 + 规范化返回条目，按返回域名折叠 source_type 集合。
    returned: dict[str, set[str]] = {}
    invalid_items_count = 0
    for raw_item in output.items:
        try:
            item = _ValidatedDomainSourceTypeLLMItem.model_validate(raw_item.model_dump())
        except ValidationError:
            invalid_items_count += 1
            continue
        normalized = normalize_domain(item.domain)
        if normalized is None:
            invalid_items_count += 1
            continue
        returned.setdefault(normalized, set()).add(item.source_type)

    exact_types: dict[str, set[str]] = {}
    parent_types: dict[str, set[str]] = {}
    parent_origins: dict[str, set[str]] = {}
    extra_domains: set[str] = set()

    # 2. 将每个返回域名归类为精确匹配 / 父域名 reconcile / hallucinated extra。
    for returned_domain, source_types in returned.items():
        matched = False
        if returned_domain in input_domains:
            exact_types.setdefault(returned_domain, set()).update(source_types)
            matched = True
        # 父域名 reconcile 收紧为：仅一跳直接子域，且父域名不得是公共后缀（com.cn / co.uk 等）。
        if not _is_public_suffix_parent(returned_domain):
            subdomains = [
                domain
                for domain in input_domains
                if domain != returned_domain and _is_one_hop_parent(domain, returned_domain)
            ]
            for subdomain in subdomains:
                parent_types.setdefault(subdomain, set()).update(source_types)
                parent_origins.setdefault(subdomain, set()).add(returned_domain)
                matched = True
        if not matched:
            extra_domains.add(returned_domain)

    classified: dict[str, str] = {}
    conflict_domains: set[str] = set()
    reconciled_inputs: set[str] = set()

    # 3. 精确匹配优先于父域名 reconcile；同域名多 source_type 视为冲突并降级。
    for input_domain in input_domains:
        exact = exact_types.get(input_domain)
        if exact:
            if len(exact) == 1:
                classified[input_domain] = next(iter(exact))
            else:
                conflict_domains.add(input_domain)
            continue
        parent = parent_types.get(input_domain)
        if parent:
            reconciled_inputs.add(input_domain)
            if len(parent) == 1:
                classified[input_domain] = next(iter(parent))
            else:
                conflict_domains.add(input_domain)

    for conflict in conflict_domains:
        classified.pop(conflict, None)

    covered = set(classified)
    missing_domains = input_domains - covered - conflict_domains
    failed = frozenset(conflict_domains | missing_domains)
    reconciled_via_parent = [
        domain for domain in reconciled_inputs if domain in classified
    ]
    # 审计映射：记录每个被父域名 reconcile 挽救的输入域名及其来源父域名（多个则按字典序合并）。
    reconciled_mappings = {
        domain: ",".join(sorted(parent_origins.get(domain, set())))
        for domain in reconciled_via_parent
    }

    return _ReconcileResult(
        classified=classified,
        failed=failed,
        missing_domains=frozenset(missing_domains),
        extra_domains=frozenset(extra_domains),
        conflict_domains=frozenset(conflict_domains),
        invalid_items_count=invalid_items_count,
        repaired_or_reconciled_count=len(reconciled_via_parent),
        reconciled_mappings=reconciled_mappings,
    )


def _batch_diagnostics(
    *,
    batch_index: int,
    input_domains: set[str],
    classified: dict[str, str],
    result: _ReconcileResult | None,
) -> dict[str, Any]:
    """构造单批诊断 dict；技术失败批次传入 result=None。"""
    if result is None:
        missing = tuple(sorted(input_domains))
        return {
            "batch_index": batch_index,
            "input_count": len(input_domains),
            "accepted_count": 0,
            "repaired_or_reconciled_count": 0,
            "invalid_items_count": 0,
            "missing_domains": missing,
            "extra_domains": (),
            "conflict_domains": (),
            "reconciled_mappings": {},
            "technical_failure": True,
        }
    return {
        "batch_index": batch_index,
        "input_count": len(input_domains),
        "accepted_count": len(classified),
        "repaired_or_reconciled_count": result.repaired_or_reconciled_count,
        "invalid_items_count": result.invalid_items_count,
        "missing_domains": tuple(sorted(result.missing_domains)),
        "extra_domains": tuple(sorted(result.extra_domains)),
        "conflict_domains": tuple(sorted(result.conflict_domains)),
        "reconciled_mappings": dict(result.reconciled_mappings),
        "technical_failure": False,
    }


async def _classify_unknown_domains_with_llm(
    llm_client: _LLMClientProtocol,
    samples: list[_DomainSample],
    *,
    run_id: int,
    project_id: int | None = None,
    tenant_id: int | None = None,
    max_batch_domains: int,
    max_batch_chars: int,
    request_id_prefix: str | None = None,
    failure_context: LLMCallContext | None = None,
) -> tuple[dict[str, str], set[str], int, str | None, list[dict[str, Any]]]:
    # 作品等无 run 场景必须同时提供 request_id 前缀与 failure_context；
    # 均不提供时保持采集阶段 run 上下文行为。
    assert (request_id_prefix is None) == (failure_context is None)
    classified: dict[str, str] = {}
    failed: set[str] = set()
    model_name: str | None = None
    batch_diagnostics: list[dict[str, Any]] = []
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
            request_id=(
                f"{request_id_prefix if request_id_prefix is not None else f'run-{run_id}'}"
                f"-source-domain-classifier-{batch_index}"
            ),
            failure_context=failure_context
            or build_run_analysis_failure_context(
                operation=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
                run_id=run_id,
                project_id=project_id,
                tenant_id=tenant_id,
            ),
            run_id=None if request_id_prefix is not None else run_id,
            platform_code=None,
            extra_body={"enable_thinking": False},
            enable_json_mode=True,
        )
        recon: _ReconcileResult | None = None
        try:
            result = await llm_client.generate_structured(request)
        except Exception:
            failed.update(input_domains)
            batch_diagnostics.append(
                _batch_diagnostics(
                    batch_index=batch_index,
                    input_domains=input_domains,
                    classified={},
                    result=None,
                )
            )
            continue
        if isinstance(result, AgentLLMFailure):
            failed.update(input_domains)
            batch_diagnostics.append(
                _batch_diagnostics(
                    batch_index=batch_index,
                    input_domains=input_domains,
                    classified={},
                    result=None,
                )
            )
            continue
        if isinstance(result, AgentLLMResult):
            model_name = result.model
            recon = _reconcile_llm_items(result.parsed, input_domains)
            classified.update(recon.classified)
            failed.update(recon.failed)
            batch_diagnostics.append(
                _batch_diagnostics(
                    batch_index=batch_index,
                    input_domains=input_domains,
                    classified=recon.classified,
                    result=recon,
                )
            )
    return classified, failed, len(batches), model_name, batch_diagnostics


def _select_canonical_site_name(counter: Counter[str]) -> str | None:
    """从同域名 site_name 样本中选出规范名：最高频；票数并列取名称字典序最小。

    并列时按名称做确定性 tie-break，避免同一批引用因返回顺序不同（SQL 无 ORDER BY、
    跨方言行序差异）在多次运行间抖动，也让分类结果重试持久化时保持幂等。
    样本在 ``_DomainSample.add`` 已 trim 并截断到 ``_MAX_SITE_NAME_CHARS``。
    """
    if not counter:
        return None
    return min(counter.items(), key=lambda item: (-item[1], item[0]))[0]


def _canonical_site_names_from_samples(
    samples: Mapping[str, _DomainSample],
) -> dict[str, str]:
    """为每个已采集到非空 site_name 的域名生成候选规范名。"""
    names: dict[str, str] = {}
    for domain, sample in samples.items():
        name = _select_canonical_site_name(sample.site_names)
        if name:
            names[domain] = name
    return names


def _update_canonical_site_names(
    db: Session,
    names: Mapping[str, str],
    *,
    now: datetime,
) -> None:
    """按 domain 写入自动归一化的规范站点名。

    单条 UPDATE + CASE（与 ``_backfill_current_run`` 同口径），避免按 domain 多次
    往返。只更新已存在的缓存行：本 Run 新分类的域名由 ``_upsert_cache`` 在同一写
    事务内先插入，因此这里可见。只补写尚未归一化的行或现存来源不是 ``manual``
    的行，人工配置永不被覆盖；没有任何缓存行的域名（例如 LLM 降级域名）不写缓存
    也不写规范名。
    """
    if not names:
        return
    name_by_domain = dict(names)
    db.execute(
        update(DomainSourceType)
        .where(
            DomainSourceType.domain.in_(tuple(name_by_domain)),
            DomainSourceType.is_deleted.is_(False),
            or_(
                DomainSourceType.canonical_site_name_source.is_(None),
                DomainSourceType.canonical_site_name_source
                != MANUAL_CANONICAL_SITE_NAME_SOURCE,
            ),
        )
        .values(
            canonical_site_name=case(
                name_by_domain,
                value=DomainSourceType.domain,
                else_=DomainSourceType.canonical_site_name,
            ),
            canonical_site_name_source=AUTO_CANONICAL_SITE_NAME_SOURCE,
            canonical_site_name_updated_at=now,
        )
    )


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
    """将分类结果回写当前 Run 的 ObservationCitation.source_type（读取回退单一化）。

    全部引用行合并为单条 UPDATE（CASE 表达式），按一致顺序一次性加锁：同一 Run
    被并发分析（stale 自动重入队 / 补录 force 重算）时，分批多条 UPDATE 的加锁
    顺序随分桶变化，两个进程会循环等待同一批引用行触发 PostgreSQL 死锁
    （psycopg2 DeadlockDetected, e3q8）。单条语句只能串行排队，不再死锁。
    """
    if not classifications:
        return
    rows = db.execute(
        select(
            ObservationCitation.id,
            ObservationCitation.domain,
            ObservationCitation.url,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .where(Observation.run_id == run_id)
    ).all()
    id_to_source_type: dict[int, str] = {}
    for citation_id, domain, url in rows:
        resolved = domain_from_citation(domain, url)
        if resolved and resolved in classifications:
            id_to_source_type[citation_id] = classifications[resolved]
    if not id_to_source_type:
        return
    db.execute(
        update(ObservationCitation)
        .where(ObservationCitation.id.in_(id_to_source_type))
        .values(
            source_type=case(
                id_to_source_type,
                value=ObservationCitation.id,
                else_=ObservationCitation.source_type,
            )
        )
    )


def _build_classifier_error_message(summary: DomainSourceTypeSummary) -> str | None:
    """构造可判断价值的降级摘要，而非仅一句 degraded 计数。"""
    if not summary.has_degradation:
        return None
    parts: list[str] = [f"degraded={summary.degraded_count}"]
    if summary.llm_classified_count:
        parts.append(f"accepted={summary.llm_classified_count}")
    missing_total = sum(
        len(batch.get("missing_domains", ())) for batch in summary.llm_batch_diagnostics
    )
    extra_total = sum(
        len(batch.get("extra_domains", ())) for batch in summary.llm_batch_diagnostics
    )
    conflict_total = sum(
        len(batch.get("conflict_domains", ())) for batch in summary.llm_batch_diagnostics
    )
    if missing_total:
        parts.append(f"missing={missing_total}")
    if summary.invalid_items_count:
        parts.append(f"invalid_items={summary.invalid_items_count}")
    if extra_total:
        parts.append(f"extra={extra_total}")
    if conflict_total:
        parts.append(f"conflict={conflict_total}")
    if summary.repaired_or_reconciled_count:
        parts.append(f"repaired={summary.repaired_or_reconciled_count}")
    return "source_domain_classifier " + ", ".join(parts)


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
    error_message = _build_classifier_error_message(summary)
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
    execution_token: str | None = None,
    max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS,
    max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS,
) -> DomainSourceTypeSummary:
    started_at = now_store()
    samples = _load_domain_samples(db, run_id)
    domains = set(samples)
    run = db.get(MonitorRun, run_id)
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
        # LLM 节点入口的前置 token 检查：已被 stale 接管的新执行取代时立即中止，
        # 不消耗本已沉没的 LLM 调用（写阶段另有锁内校验兜底 takeover 后接管的窗口）
        from app.geo_monitoring.services.analysis_guard import (
            require_execution_token,
        )

        require_execution_token(db, run_id, execution_token)
        # 前置检查本身会开启读事务；LLM await 期间不得持有 DB 事务，立即关闭
        db.rollback()
        llm_classified, failed_domains, llm_calls, model_name, batch_diagnostics = asyncio.run(
            _classify_unknown_domains_with_llm(
                llm_client,
                unknown_samples,
                run_id=run_id,
                project_id=run.project_id if run is not None else None,
                tenant_id=run.tenant_id if run is not None else None,
                max_batch_domains=max_batch_domains,
                max_batch_chars=max_batch_chars,
            )
        )
    else:
        llm_classified = {}
        failed_domains = set()
        llm_calls = 0
        model_name = None
        batch_diagnostics = []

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
    invalid_items_count = sum(
        batch.get("invalid_items_count", 0) for batch in batch_diagnostics
    )
    repaired_or_reconciled_count = sum(
        batch.get("repaired_or_reconciled_count", 0) for batch in batch_diagnostics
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
        invalid_items_count=invalid_items_count,
        repaired_or_reconciled_count=repaired_or_reconciled_count,
        llm_batch_diagnostics=tuple(batch_diagnostics),
    )
    persist_classified_run_write(
        db,
        run_id,
        execution_token,
        summary,
        classifications,
        cache_rows,
        canonical_site_names=_canonical_site_names_from_samples(samples),
        started_at=started_at,
        finished_at=finished_at,
    )
    return summary


def persist_classified_run_write(
    db: Session,
    run_id: int,
    execution_token: str | None,
    summary: DomainSourceTypeSummary,
    classifications: dict[str, str],
    cache_rows: dict[str, tuple[str, str, str | None]],
    *,
    canonical_site_names: Mapping[str, str] | None = None,
    started_at: datetime,
    finished_at: datetime,
) -> None:
    """把已完成的 LLM 分类结果做短事务持久化（缓存 upsert + 引用回写 + 执行记录）。

    与计算阶段（含 LLM）拆开：同一份分类结果可安全重试持久化而不重复调用
    LLM。写事务在 PostgreSQL advisory lock（按 run_id 命名空间）内串行化同一
    Run 的并发写，并校验 ``execution_token`` 仍为当前执行；stale 接管后旧
    worker 被 fence（``AnalysisExecutionFenced``），不写引用/缓存/执行记录。
    DeadlockDetected（40P01）仅重试本短事务，指数退避、有限次数。
    ``canonical_site_names`` 为该 Run 同域名 site_name 样本的归一化结果，在
    缓存 upsert 之后、同一短事务内写入（``manual`` 来源永不被覆盖）。
    """
    from app.geo_monitoring.services.analysis_guard import persist_analysis_write

    def _write(db: Session) -> None:
        _upsert_cache(db, cache_rows, now=finished_at)
        _update_canonical_site_names(db, canonical_site_names or {}, now=finished_at)
        _backfill_current_run(db, run_id, classifications)
        _upsert_classifier_execution(
            db,
            summary,
            started_at=started_at,
            finished_at=finished_at,
        )

    persist_analysis_write(db, run_id, execution_token, _write)


def build_classified_observation_citations(
    citations: Sequence[Any],
    *,
    official_domains: set[str] | None = None,
    source_type_by_domain: Mapping[str, str] | None = None,
) -> list[Any]:
    """将已采集的引用骨架转为冻结分类输入（无 LLM；事务外可调用）。

    返回 ``fact_normalization.ClassifiedCitation`` 列表；此处用延迟导入避免循环依赖。
    """
    from app.geo_monitoring.services.collection import (
        extract_domain,
        normalize_citation_url,
    )
    from app.geo_monitoring.services.fact_normalization import ClassifiedCitation

    official = official_domains or set()
    overrides = source_type_by_domain or {}
    classified: list[ClassifiedCitation] = []
    for citation in citations:
        url = getattr(citation, "url", None) or (
            citation.get("url") if isinstance(citation, Mapping) else None
        )
        domain = getattr(citation, "domain", None) or (
            citation.get("domain") if isinstance(citation, Mapping) else None
        )
        title = getattr(citation, "title", None) or (
            citation.get("title") if isinstance(citation, Mapping) else None
        )
        citation_no = getattr(citation, "citation_no", None) or (
            citation.get("citation_no") if isinstance(citation, Mapping) else None
        )
        site_name = getattr(citation, "site_name", None) or (
            citation.get("site_name") if isinstance(citation, Mapping) else None
        )
        icon_url = getattr(citation, "icon_url", None) or (
            citation.get("icon_url") if isinstance(citation, Mapping) else None
        )
        quoted_text = getattr(citation, "quoted_text", None) or (
            citation.get("quoted_text") if isinstance(citation, Mapping) else None
        )
        is_citation = getattr(citation, "is_citation", True)
        if isinstance(citation, Mapping):
            is_citation = citation.get("is_citation", True)
        existing_type = getattr(citation, "source_type", None) or (
            citation.get("source_type") if isinstance(citation, Mapping) else None
        )
        provider_index = getattr(citation, "provider_index", None)
        citation_no_source = getattr(citation, "citation_no_source", None)
        if isinstance(citation, Mapping):
            provider_index = citation.get("provider_index")
            citation_no_source = citation.get("citation_no_source")

        normalized_url = normalize_citation_url(url if isinstance(url, str) else None)
        normalized_domain = domain_from_citation(
            domain if isinstance(domain, str) else None,
            normalized_url,
        ) or extract_domain(normalized_url)

        source_type = None
        if normalized_domain and normalized_domain in overrides:
            source_type = overrides[normalized_domain]
        elif existing_type and str(existing_type).strip().lower() in VALID_SOURCE_TYPES:
            source_type = str(existing_type).strip().lower()
        elif normalized_domain:
            source_type = classify_domain_by_rule(normalized_domain, official) or "other"
        else:
            source_type = "other"

        classified.append(
            ClassifiedCitation(
                citation_no=int(citation_no or len(classified) + 1),
                provider_index=(
                    int(provider_index)
                    if isinstance(provider_index, int)
                    and not isinstance(provider_index, bool)
                    else None
                ),
                citation_no_source=(
                    str(citation_no_source)
                    if isinstance(citation_no_source, str)
                    and citation_no_source.strip()
                    else None
                ),
                title=title if isinstance(title, str) else None,
                url=url if isinstance(url, str) else None,
                domain=domain if isinstance(domain, str) else None,
                normalized_url=normalized_url,
                normalized_domain=normalized_domain,
                source_type=source_type,
                quoted_text=quoted_text if isinstance(quoted_text, str) else None,
                site_name=site_name if isinstance(site_name, str) else None,
                icon_url=icon_url if isinstance(icon_url, str) else None,
                is_citation=bool(is_citation),
            )
        )
    return classified
