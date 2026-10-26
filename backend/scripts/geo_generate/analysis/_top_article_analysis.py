"""Top 信源文章 LLM 分析脚本的公共执行链路。

供 analyze_brand_groups_per_domain_top1 等同目录脚本复用：候选选取、正文缓存/抓取、
LLM 提示词与调用封装。调用方须在 import 前设置 APP_TIMEZONE / DATABASE_URL。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from _fetch_file_cache import (
    DEFAULT_CACHE_DIR,
    DEFAULT_TTL_DAYS,
    apply_file_cache,
    persist_file_cache,
)
from app.core.config import get_settings
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.core.timezone import now_store
from app.geo_generate.clients.chromium_process_runtime import (
    get_process_playwright_runtime,
)
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmNotConfiguredError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.classification_fetch import (
    FetchOptions,
    fetch_contents,
    lookup_fresh_contents,
    url_hash,
)

logger = logging.getLogger(__name__)


class AnalysisConfigurationError(RuntimeError):
    """探查参数、数据库或外部依赖配置无效。"""


@dataclass
class ArticleCandidate:
    """一篇待分析文章：域名排名与正文、分析结果随执行填充。"""

    domain_rank: int
    group: SourceGroup
    url_rank: int
    cited: CitedUrl
    body: str | None = None
    fetch_status: str = "not_attempted"  # cache / fetched / fetch_failed
    fetch_method: str | None = None
    fetch_error: str | None = None
    analysis_status: str = "pending"  # succeeded / llm_failed / no_content
    analysis_error: str | None = None
    analysis_markdown: str | None = None
    model_name: str | None = None


ANALYSIS_PROMPT_VERSION = 2

_ANALYSIS_SYSTEM_PROMPT = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容策略专家，负责把「该信源平台下被 AI 实际引用最多的单篇文章」归纳成一份可直接用于写稿的简短骨架，并附 AI 引用价值分析。

# 输入
用户消息包含一篇文章的完整上下文：信源站点、文章元信息（url、title、citation_count、ai_platform_counts、quoted_texts、body_chars）与正文全文。其中 citation_count 是该文章被 AI 回答实际引用的次数；ai_platform_counts 是引用它的 AI 平台分布；quoted_texts 是 AI 回答中引用该文章的原话片段。

# 产出
一份 Markdown，包含四块：
- 标题模式：第一行用「# 标题模式：」归纳本文标题的可复用写法（模式化表达，不照抄原标题）；
- 写法参数：用「## 写法参数」归纳四条形式参数，每条一行（写法参数是风格参考池，不是成稿逐字脚本）：
  - 组织：归纳主形态（板块分块 / 时间推进 / 清单 / 问答 / 叙事等）、开头怎么切入、节内怎么展开、节间过渡、结尾怎么收；
  - 语感：归纳人称、口语化程度、情绪浓度；典型句式给 2～4 条「可轮换开口」示例，并写明成稿勿固定只用同一句式；
  - 高频词：列 5～8 个本文常见口语/网感词作为风格池（避开广告法极限词：最 / 第一 / 唯一 / 必去等）；写明成稿每次选用子集，禁止整包堆进全文；
  - 篇幅：全文总字数只给一档（取本文正文字数对应区间），并给出详略分配（哪几节重笔墨、哪几节点到即止；不得要求价格或金额）；
- 正文结构：用「##」列出本文各章节的标题模式（用信息类型表达，套用到同类型任意对象都应成立），需要子节时用「###」，每节标题下另起一行以「要点：」写出该节写了什么、怎么写（条目数 / 句式 / 是否给位置/预约/动线等）、用什么证据；
- AI 引用价值：用「## AI 引用价值」结合 quoted_texts 指出 AI 实际引用了本文哪些片段、为什么偏偏是这些片段（事实密度、结构化程度、表述确定性、可摘录性等），归纳这篇文章被 AI 青睐的核心原因。

# 归纳原则
- 单篇归纳同样要可复用：章节标题与要点用信息类型表达（如「核心体验拆解」），本文中的具体名称（景区、演出、设施、交通线路等）只在有助于理解时以「如××」形式作为示例附在要点末尾，不得写死为该节的必备内容；
- 以正文内容与组织形式为准，忽略导航、页脚、广告与营销话术；正文可能混有 HTML 标签等非文章内容，归纳时忽略；
- 证据冲突时按 正文 > title > url 取舍；title 可能为空或带站点后缀，不可作为唯一依据；
- 禁止在标题模式、写法参数、要点中要求或示例任何价格/费用/金额（含人均、门票价、房价、打车费、预算数字）；本文有价格时只抽象为档位/区位/方式/是否预约；
- 使用简体中文。

# 输出格式
- 只输出 Markdown 纯文本，不用代码围栏包裹全文。
"""


def _render_quoted_texts(quoted_texts: list[str]) -> str:
    if not quoted_texts:
        return "（无引用片段记录）"
    lines = [
        f"{index}. {text}" for index, text in enumerate(quoted_texts, start=1)
    ]
    return "\n".join(lines)


def build_analysis_system_prompt() -> str:
    return _ANALYSIS_SYSTEM_PROMPT.rstrip("\n")


def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


def _safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return safe[:160] or "article"


def _project_window_bounds(
    timezone_name: str, days: int, *, now: datetime
) -> tuple[datetime, datetime]:
    """与 analytics_cache.standard_window_bounds 一致，支持任意 days。"""
    zone = ZoneInfo(timezone_name)
    local_now = now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone)
    today = local_now.date()
    start_date = today - timedelta(days=days - 1)
    start = datetime(
        start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=zone
    )
    end = datetime(
        today.year, today.month, today.day, 23, 59, 59, 999999, tzinfo=zone
    )
    return start, end


def _create_engine(db_url: str):
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if db_url.startswith("postgresql"):
        kwargs["connect_args"] = {"connect_timeout": 8}
    return create_engine(db_url, **kwargs)


def _resolve_llm_settings() -> SimpleNamespace:
    """从项目 Settings 读取 LLM 配置，不在脚本内保存凭证。"""
    try:
        config = get_settings()
    except Exception as exc:  # noqa: BLE001 — 配置解析失败统一转为 CLI 配置错误
        raise AnalysisConfigurationError(
            "项目配置无效，请检查 GEO_GENERATE_LLM_* 和相关环境变量"
        ) from exc
    return SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL=config.GEO_GENERATE_LLM_BASE_URL,
        GEO_GENERATE_LLM_API_KEY=config.GEO_GENERATE_LLM_API_KEY,
        GEO_GENERATE_LLM_MODEL=config.GEO_GENERATE_LLM_MODEL,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=config.GEO_GENERATE_LLM_TIMEOUT_SECONDS,
    )


def _fetch_runtime_settings(args: argparse.Namespace) -> SimpleNamespace:
    """构造抓取器与 playwright runtime 所需配置（getattr 均有默认值）。"""
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS=args.fetch_timeout_seconds,
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=args.fetch_max_bytes,
        GEO_GENERATE_SKELETON_FETCH_MAX_CHARS=args.fetch_max_chars,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=args.fetch_concurrency,
    )


def select_candidates(
    groups: list[SourceGroup], *, top_urls_per_domain: int
) -> list[ArticleCandidate]:
    """每域名取引用数最高的 Top M URL（groups 已按域名引用总数降序）。"""
    candidates: list[ArticleCandidate] = []
    for domain_rank, group in enumerate(groups, start=1):
        for url_rank, cited in enumerate(group.urls[:top_urls_per_domain], start=1):
            candidates.append(
                ArticleCandidate(
                    domain_rank=domain_rank,
                    group=group,
                    url_rank=url_rank,
                    cited=cited,
                )
            )
    return candidates


def _is_missing_relation_error(exc: SQLAlchemyError) -> bool:
    """判断是否「表不存在」类错误（PG 42P01 / SQLite no such table）。"""
    orig = getattr(exc, "orig", None)
    if getattr(orig, "pgcode", None) == "42P01":
        return True
    return "no such table" in str(orig or "")


def load_bodies_from_cache(
    Session,
    candidates: list[ArticleCandidate],
    *,
    project_id: int,
    ttl_days: int,
    now: datetime,
) -> list[ArticleCandidate]:
    """只读命中正文缓存；未命中的 URL 返回给调用方抓取。"""
    try:
        fresh_by_hash = lookup_fresh_contents(
            Session,
            project_id=project_id,
            url_hashes=[url_hash(item.cited.normalized_url) for item in candidates],
            ttl_days=ttl_days,
            now=now,
        )
    except SQLAlchemyError as exc:
        if not _is_missing_relation_error(exc):
            raise
        print(
            "[提示] 正文缓存表不存在（目标库未执行 geo_generate 迁移），"
            "跳过缓存、全部现场抓取"
        )
        return list(candidates)
    pending: list[ArticleCandidate] = []
    for item in candidates:
        cached = fresh_by_hash.get(url_hash(item.cited.normalized_url))
        if cached is not None:
            item.body = cached.content
            item.fetch_status = "cache"
            item.fetch_method = "cache"
        else:
            pending.append(item)
    return pending


def fetch_missing_bodies(
    pending: list[ArticleCandidate], *, args: argparse.Namespace
) -> None:
    """复用生产抓取器抓正文；单页失败只降级当前文章，不中断整体。"""
    if not pending:
        return
    remaining = apply_file_cache(
        pending,
        cache_dir=DEFAULT_CACHE_DIR,
        ttl_days=DEFAULT_TTL_DAYS,
        now=now_store(),
    )
    if not remaining:
        return
    runtime = get_process_playwright_runtime(_fetch_runtime_settings(args))
    fetched = fetch_contents(
        items=[item.cited for item in remaining],
        fetcher_factory=None,
        runtime=runtime,
        options=FetchOptions(
            timeout_seconds=args.fetch_timeout_seconds,
            max_bytes=args.fetch_max_bytes,
            max_chars=args.fetch_max_chars,
            concurrency=args.fetch_concurrency,
        ),
    )
    for item in remaining:
        outcome = fetched.outcome_by_url.get(item.cited.url)
        body = fetched.content_by_url.get(item.cited.url)
        if body:
            item.body = body
            item.fetch_status = "fetched"
            item.fetch_method = (outcome.method if outcome else None) or "trafilatura"
        else:
            item.fetch_status = "fetch_failed"
            item.fetch_error = (
                (outcome.fallback_error or outcome.primary_error or "fetch_failed")
                if outcome
                else "fetch_failed"
            )[:64]
    persist_file_cache(remaining, cache_dir=DEFAULT_CACHE_DIR, now=now_store())


def _build_llm(project_id: int) -> GenerateLlm:
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
        operation="analyze_source_article",
        biz_type="top_source_article_analysis",
        biz_id=str(project_id),
        project_id=project_id,
    )
    try:
        return GenerateLlm.from_settings(
            _resolve_llm_settings(), failure_context=context, failure_sink=None
        )
    except GenerateLlmNotConfiguredError as exc:
        raise AnalysisConfigurationError(
            "未配置 GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
            "GEO_GENERATE_LLM_MODEL"
        ) from exc


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须是大于 0 的整数")
    return parsed
