#!/usr/bin/env python3
"""探查指定项目、指定信源域名的骨架分析 Stage A → B → C 全链路。

脚本只读数据库，并把结果写到本地输出目录：

1. Stage A：按骨架分析相同的项目级 ObservationScope 聚合引用 URL。
   ``platform_codes`` 固定传 ``None``，因此会纳入 project_id 下所有信源平台；
   ``--domain`` 是引用信源域名，不是 AI 平台 code。
2. Stage B：读取正文缓存和当前 prompt version 的历史成功分类；缓存未命中时
   按信源域名分流取正文，并调用分类 LLM：
   - ``xiaohongshu.com``：数据库直供，只读查询监测引用最长非空 ``quoted_text``；
   - ``zhuanlan.zhihu.com`` / ``zhihu.com`` / ``iesdouyin.com`` / ``douyin.com`` /
     ``m.douyin.com``：调用 EveryInfra Social API，必须显式传 ``--allow-real-api``，
     密钥只从 ``EVERYINFR_APIKEY`` 环境变量读；
   - 其他域名：复用生产爬虫（HTTP 抽取 → Playwright 回退）。
3. Stage C：按「一级类型 + 二级类型」分组，复用当前组合选择、上下文预算和
   Markdown 合成核心，把结果写入本地文件。不会创建 skeleton run/task，
   不写正文缓存、分类记录、抓取台账或 guide 表。

也可 ``--stage C`` 离线模式：从已有 ``--from-stage-b`` 目录加载
``classifications.csv`` + ``contents/``，按 ``--combo``（如
``form_howto__guide_destination``）重跑指定叶子类型的合成；省略 ``--combo``
则重跑全部 combo。默认写到 ``--out``；``--inplace`` 时覆盖
``from-stage-b`` 同级的 ``stage_c``。离线模式不连库、不抓取、不分类，
但仍调用真实合成 LLM。

真实抓取、EveryInfra 与 LLM 都可能产生外部费用；分别由 ``--stage`` 与
``--allow-real-api`` 显式选择。三个平台建议分三次跑，输出到不同 ``--out``：

    DB_URL=... EVERYINFR_APIKEY=... backend/.venv/bin/python \
      backend/scripts/geo_generate/skeleton_pipeline_probe.py \
      --project-id 1 --domain xiaohongshu.com --stage ABC --out .tmp/probe/xhs

知乎/抖音额外传 ``--allow-real-api``；小红书不需要。
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import pathlib
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

# 确保 backend/ 在 sys.path，使 `import app` 在任意 cwd 下均可解析。
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# ===================== 脚本配置区（命令行参数优先） =====================
# 凭证只从环境变量读取；占位值仅用于 --help / 参数错误提示，不会成功连接。
_DEFAULT_DB_URL = "postgresql+psycopg2://user:pass@host:5432/dbname"
DB_URL = os.environ.get("DB_URL") or os.environ.get("DATABASE_URL") or _DEFAULT_DB_URL
PROJECT_ID: int | None = None
DOMAIN = ""
DAYS = 30
MAX_URLS = 150
BATCH_SIZE = 200
OUT_PATH = _BACKEND_ROOT.parent / ".tmp" / "skeleton-pipeline-probe"
PREVIEW_LIMIT = 20
TOKEN_BUDGET = 256_000
CACHE_TTL_DAYS = 7
FETCH_TIMEOUT_SECONDS = 20.0
FETCH_MAX_BYTES = 2_000_000
FETCH_MAX_CHARS = 20_000
FETCH_CONCURRENCY = 3
SELECT_K = 30
MAX_ATTEMPTS = 2
MAX_PROMPT_CHARS = 60_000
# ========================================================================

# app.core.config 在 import 时会校验这些基础环境；探查脚本本身不写 agent trace。
os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.cwd() / ".tmp" / "geo-generate-agent-trace"),
)

# ---- app 依赖（import 前已设 APP_TIMEZONE / DATABASE_URL）----
from app.core.llm_failure_log import (  # noqa: E402
    LLMCallContext,
    LLMFailureSource,
)
from app.core.config import get_settings  # noqa: E402
from app.core.timezone import now_store  # noqa: E402
from app.geo_generate.article_types import (  # noqa: E402
    get_skeleton_article_subtype,
    get_skeleton_article_type,
)
from app.geo_generate.clients.everyinfra_client import (  # noqa: E402
    EveryInfraClient,
)
from app.geo_generate.clients.chromium_process_runtime import (  # noqa: E402
    get_process_playwright_runtime,
    run_on_process_loop,
)
from app.geo_generate.services.llm import (  # noqa: E402
    GenerateLlm,
    GenerateLlmNotConfiguredError,
)
from app.geo_generate.services.skeleton.citations import (  # noqa: E402
    CitedUrl,
    SourceGroup,
)
from app.geo_generate.services.skeleton.classification import (  # noqa: E402
    CLASSIFICATION_PROMPT_VERSION,
    build_classification_system_prompt,
    build_classification_user_prompt,
    classify_source_urls,
    plan_classification_batches,
)
from app.geo_generate.services.skeleton.classification_fetch import (  # noqa: E402
    SOURCE_ROUTE_DB_CITATION,
    SOURCE_ROUTE_EVERYINFRA,
    FetchOptions,
    load_longest_quoted_texts,
    fetch_contents,
    lookup_fresh_contents,
    lookup_reuse,
    resolve_content_source_route,
    url_hash,
)
from app.geo_generate.services.skeleton.combo_execution import (  # noqa: E402
    _DEFAULT_MAX_PROMPT_CHARS,
    _execute_combo_logic,
)
from app.geo_generate.services.skeleton.combo_types import (  # noqa: E402
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_monitoring.analysis.sources import normalize_domain  # noqa: E402
from app.geo_monitoring.services.source_analysis import (  # noqa: E402
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)

_QUOTED_TEXT_MAX_LEN = 300
_QUOTED_TEXT_MAX_SAMPLES = 5
_QUOTED_TEXT_PREFIX_LEN = 10


class ProbeConfigurationError(RuntimeError):
    """探查参数、数据库或外部依赖配置无效。"""


@dataclass
class _UrlAcc:
    """按规范化 URL 聚合引用事实，保持与生产 citations 的字段口径一致。"""

    normalized_url: str
    url: str | None = None
    title: str | None = None
    citation_count: int = 0
    platform_counts: dict[str, int] = field(default_factory=dict)
    quoted_texts: list[str] = field(default_factory=list)
    _by_prefix: dict[str, int] = field(default_factory=dict)
    _raw_lens: list[int] = field(default_factory=list)

    def add(self, fact: object) -> None:
        self.citation_count += 1
        if self.url is None:
            self.url = fact.normalized_url  # type: ignore[attr-defined]
        title = (fact.title or "").strip() or None  # type: ignore[attr-defined]
        if self.title is None and title:
            self.title = title
        platform = fact.platform_code or ""  # type: ignore[attr-defined]
        self.platform_counts[platform] = self.platform_counts.get(platform, 0) + 1
        quote = (fact.quoted_text or "").strip()  # type: ignore[attr-defined]
        if not quote:
            return
        key = quote[:_QUOTED_TEXT_PREFIX_LEN]
        index = self._by_prefix.get(key)
        if index is None:
            if len(self.quoted_texts) < _QUOTED_TEXT_MAX_SAMPLES:
                self._by_prefix[key] = len(self.quoted_texts)
                self._raw_lens.append(len(quote))
                self.quoted_texts.append(quote[:_QUOTED_TEXT_MAX_LEN])
        elif len(quote) > self._raw_lens[index]:
            self._raw_lens[index] = len(quote)
            self.quoted_texts[index] = quote[:_QUOTED_TEXT_MAX_LEN]

    def to_cited_url(self) -> CitedUrl:
        return CitedUrl(
            url=self.url or self.normalized_url,
            normalized_url=self.normalized_url,
            title=self.title,
            citation_count=self.citation_count,
            ai_platform_counts=dict(self.platform_counts),
            quoted_texts=list(self.quoted_texts),
        )


@dataclass
class _ProbeUrl:
    cited: CitedUrl
    body: str | None = None
    fetch_status: str = "not_attempted"
    fetch_method: str | None = None
    fetch_error: str | None = None
    fetch_route: str = ""
    article_type_code: str | None = None
    article_subtype_code: str | None = None
    model_name: str | None = None
    classification_error: str | None = None
    reused: bool = False
    reuse_source_run_id: int | None = None


def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    credentials, _, host = rest.rpartition("@")
    user, _, _ = credentials.partition(":")
    return f"{scheme}://{user}:***@{host}"


def build_cited_urls(facts: list[object]) -> list[CitedUrl]:
    """按规范化 URL 聚合事实，并按引用数降序排序。"""
    buckets: dict[str, _UrlAcc] = {}
    for fact in facts:
        normalized_url = fact.normalized_url  # type: ignore[attr-defined]
        bucket = buckets.get(normalized_url)
        if bucket is None:
            bucket = _UrlAcc(normalized_url=normalized_url)
            buckets[normalized_url] = bucket
        bucket.add(fact)
    result = [bucket.to_cited_url() for bucket in buckets.values()]
    result.sort(key=lambda item: (-item.citation_count, item.normalized_url))
    return result


def _resolve_llm_settings() -> SimpleNamespace:
    """从项目 Settings 读取 LLM 配置，不在探查脚本内保存凭证。"""
    try:
        config = get_settings()
    except Exception as exc:  # noqa: BLE001 — 配置解析失败统一转为 CLI 配置错误
        raise ProbeConfigurationError(
            "项目配置无效，请检查 GEO_GENERATE_LLM_* 和相关环境变量"
        ) from exc
    return SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL=config.GEO_GENERATE_LLM_BASE_URL,
        GEO_GENERATE_LLM_API_KEY=config.GEO_GENERATE_LLM_API_KEY,
        GEO_GENERATE_LLM_MODEL=config.GEO_GENERATE_LLM_MODEL,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=config.GEO_GENERATE_LLM_TIMEOUT_SECONDS,
    )


def _runtime_settings(args: argparse.Namespace) -> SimpleNamespace:
    settings = _resolve_llm_settings()
    return _add_runtime_settings(settings, args)


def _add_runtime_settings(
    settings: SimpleNamespace, args: argparse.Namespace
) -> SimpleNamespace:
    settings.GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET = args.token_budget
    settings.GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS = args.cache_ttl_days
    settings.GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS = args.fetch_timeout_seconds
    settings.GEO_GENERATE_SKELETON_FETCH_MAX_BYTES = args.fetch_max_bytes
    settings.GEO_GENERATE_SKELETON_FETCH_MAX_CHARS = args.fetch_max_chars
    settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY = args.fetch_concurrency
    settings.GEO_GENERATE_SKELETON_SELECT_K = args.select_k
    settings.GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS = args.max_attempts
    return settings


def _fetch_settings(args: argparse.Namespace) -> SimpleNamespace:
    """构造抓取器所需配置，不因仅抓取而强制要求 LLM 凭证。"""
    return _add_runtime_settings(SimpleNamespace(), args)


def _create_engine(db_url: str):
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if db_url.startswith("postgresql"):
        kwargs["connect_args"] = {"connect_timeout": 8}
    return create_engine(db_url, **kwargs)


def list_projects(engine) -> int:
    """列出可用项目，便于确认 project_id；只读。"""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, project_name FROM geo_monitor_project "
                "WHERE is_deleted = false ORDER BY id"
            )
        ).all()
    if not rows:
        print("[信息] 未找到可用 project")
        return 0
    print(f"[信息] 可用 project 共 {len(rows)} 个：")
    for project_id, name in rows:
        print(f"  {project_id}\t{name}")
    return 0


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须是大于 0 的整数")
    return parsed


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "按 project_id 下全部信源平台聚合指定 domain，探查骨架 Stage A → B → C；"
            "或 --stage C 从本地 Stage B 产物离线重合成指定 combo。"
        )
    )
    parser.add_argument(
        "--stage",
        choices=("A", "AB", "ABC", "C"),
        default="A",
        help=(
            "执行阶段：A=聚合引用 URL，AB=追加抓取与分类，ABC=追加组合合成，"
            "C=从 --from-stage-b 离线重合成（默认 A）"
        ),
    )
    parser.add_argument(
        "--allow-real-api",
        action="store_true",
        help=(
            "显式允许知乎/抖音调用 EveryInfra 外部 API（可能产生费用）；"
            "不传时该路由全部 URL 记 real_api_not_authorized"
        ),
    )
    parser.add_argument(
        "--from-stage-b",
        type=Path,
        default=None,
        help="Stage C 离线模式：已有 stage_b 目录（含 classifications.csv 与 contents/）",
    )
    parser.add_argument(
        "--combo",
        default="",
        help=(
            "Stage C 离线模式：叶子组合键，如 form_howto__guide_destination "
            "或 form_review__root；省略则重跑全部 combo"
        ),
    )
    parser.add_argument(
        "--inplace",
        action="store_true",
        help="Stage C 离线模式：覆盖 --from-stage-b 同级 stage_c（默认写到 --out）",
    )
    parser.add_argument(
        "--project-id",
        type=int,
        default=PROJECT_ID,
        help="项目 ID；Stage A/AB/ABC 与 --list-projects 以外必填；Stage C 可选（仅 LLM 失败日志）",
    )
    parser.add_argument(
        "--domain",
        default=DOMAIN,
        help="信源域名（normalized domain），不是 AI 平台 code；Stage A/AB/ABC 必填，Stage C 可从 CSV 推断",
    )
    parser.add_argument(
        "--days", type=_positive_int, default=DAYS, help="引用窗口天数（默认 30）"
    )
    parser.add_argument(
        "--max-urls",
        type=_positive_int,
        default=MAX_URLS,
        help="按引用数取 Top N URL（默认 150）",
    )
    parser.add_argument(
        "--batch-size",
        type=_positive_int,
        default=BATCH_SIZE,
        help="分类单批 URL 上限（默认 200）",
    )
    parser.add_argument(
        "--token-budget",
        type=_positive_int,
        default=TOKEN_BUDGET,
        help="分类 token 预算（默认 256000）",
    )
    parser.add_argument(
        "--cache-ttl-days",
        type=_positive_int,
        default=CACHE_TTL_DAYS,
        help="正文缓存新鲜度 TTL（默认 7）",
    )
    parser.add_argument(
        "--fetch-timeout-seconds",
        type=float,
        default=FETCH_TIMEOUT_SECONDS,
        help="正文抓取超时秒数（默认 20）",
    )
    parser.add_argument(
        "--fetch-max-bytes",
        type=_positive_int,
        default=FETCH_MAX_BYTES,
        help="单页抓取最大字节数（默认 2000000）",
    )
    parser.add_argument(
        "--fetch-max-chars",
        type=_positive_int,
        default=FETCH_MAX_CHARS,
        help="单页正文最大字符数（默认 20000）",
    )
    parser.add_argument(
        "--fetch-concurrency",
        type=_positive_int,
        default=FETCH_CONCURRENCY,
        help="正文抓取并发数（默认 3）",
    )
    parser.add_argument(
        "--select-k",
        type=_positive_int,
        default=SELECT_K,
        help="Stage C 每个组合最多选取 URL 数（默认 30）",
    )
    parser.add_argument(
        "--max-attempts",
        type=_positive_int,
        default=MAX_ATTEMPTS,
        help="Stage C 单组合 LLM 最大请求次数（默认 2）",
    )
    parser.add_argument(
        "--max-prompt-chars",
        type=_positive_int,
        default=MAX_PROMPT_CHARS,
        help=f"Stage C 上下文字符上限（默认 {_DEFAULT_MAX_PROMPT_CHARS}）",
    )
    parser.add_argument(
        "--db", default=DB_URL, help="数据库连接串（默认取 DB_URL / DATABASE_URL）"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_PATH,
        help="本地结果目录（默认仓库根目录 .tmp/skeleton-pipeline-probe）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=PREVIEW_LIMIT,
        help="终端预览行数，0 表示全部（默认 20）",
    )
    parser.add_argument("--list-projects", action="store_true", help="仅列出项目后退出")
    return parser.parse_args(argv)


def _validate_args(args: argparse.Namespace) -> None:
    if args.list_projects:
        if args.db == _DEFAULT_DB_URL:
            raise ProbeConfigurationError(
                "未配置有效数据库连接串，请设置 DB_URL / DATABASE_URL 或传入 --db"
            )
        return
    if args.stage == "C":
        if args.from_stage_b is None:
            raise ProbeConfigurationError("Stage C 离线模式必须指定 --from-stage-b")
        combo = str(args.combo or "").strip()
        if combo:
            # 提前校验 combo 格式，避免加载完 Stage B 才发现键非法。
            _parse_combo_key(combo)
        args.combo = combo
        if args.limit < 0:
            raise ProbeConfigurationError("--limit 不能小于 0")
        return
    if args.db == _DEFAULT_DB_URL:
        raise ProbeConfigurationError(
            "未配置有效数据库连接串，请设置 DB_URL / DATABASE_URL 或传入 --db"
        )
    if args.project_id is None:
        raise ProbeConfigurationError("未指定 --project-id；可先用 --list-projects")
    normalized = normalize_domain(args.domain)
    if normalized is None:
        raise ProbeConfigurationError(
            "--domain 必须是域名，例如 example.com；不能传 URL 或平台 code"
        )
    args.domain = normalized
    if args.limit < 0:
        raise ProbeConfigurationError("--limit 不能小于 0")
    if args.fetch_timeout_seconds <= 0:
        raise ProbeConfigurationError("--fetch-timeout-seconds 必须大于 0")


def _stage_a(
    db,
    *,
    project_id: int,
    domain: str,
    window_start: datetime,
    window_end: datetime,
    max_urls: int,
) -> tuple[SourceGroup, dict[str, Any]]:
    """读取项目级全平台范围内的指定域名引用事实。"""
    # 关键约束：与生产骨架任务一致，不传 platform-code，纳入项目全部平台。
    _project, scope, data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=None,
        start_at=window_start,
        end_at=window_end,
    )
    facts = list(
        iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=[domain],
            include_evidence=True,
            # 与生产 Stage A 同一事实口径：只统计非目标导向（自然问题）引用。
            contains_brand=False,
        )
    )
    cited_urls = build_cited_urls(facts)
    selected_urls = cited_urls[:max_urls]
    site_name = next(
        ((fact.site_name or "").strip() for fact in facts if fact.site_name), domain
    )
    group = SourceGroup(
        normalized_domain=domain,
        site_name=site_name or domain,
        # 保持生产 SourceGroup 的域名级引用总数口径；max_urls 只限制探查样本。
        citation_count=sum(item.citation_count for item in cited_urls),
        urls=selected_urls,
    )
    return group, {
        "fact_count": len(facts),
        "unique_url_count": len(cited_urls),
        "selected_url_count": len(selected_urls),
        "site_name": group.site_name,
        "fetch_route": resolve_content_source_route(domain),
        "platform_selection": "all_project_platforms",
        "resolved_platform_codes": list(scope.platform_codes)
        if scope.platform_codes is not None
        else None,
        "eligible_run_ids": list(scope.eligible.run_ids),
        "data_scope": data_scope,
    }


def _print_stage_a_preview(
    group: SourceGroup, stage_a: dict[str, Any], limit: int
) -> None:
    print(
        f"[Stage A] 事实={stage_a['fact_count']}，去重 URL={stage_a['unique_url_count']}，选中={stage_a['selected_url_count']}，平台范围=project 全部平台"
    )
    print(
        f"[Stage A] domain={group.normalized_domain} site={group.site_name} 引用数={group.citation_count}"
    )
    preview = group.urls[:limit] if limit else group.urls
    for item in preview:
        print(
            f"  引用{item.citation_count:<6} {item.normalized_url} platforms={json.dumps(item.ai_platform_counts, ensure_ascii=False)}"
        )
    if len(preview) < len(group.urls):
        print(f"  ... 还有 {len(group.urls) - len(preview)} 条，详见本地结果文件")


def _lookup_cached_stage_b(
    Session, *, project_id: int, group: SourceGroup, now: datetime, ttl_days: int
) -> tuple[list[_ProbeUrl], list[CitedUrl], dict[str, Any]]:
    """读取生产 Stage B 的双命中复用矩阵，不执行任何写操作。"""
    hashes = [url_hash(item.normalized_url) for item in group.urls]
    reuse_by_hash = lookup_reuse(
        Session,
        project_id=project_id,
        run_id=0,
        url_hashes=hashes,
        prompt_version=CLASSIFICATION_PROMPT_VERSION,
    )
    fresh_by_hash = lookup_fresh_contents(
        Session, project_id=project_id, url_hashes=hashes, ttl_days=ttl_days, now=now
    )
    results: list[_ProbeUrl] = []
    pending_fetch: list[CitedUrl] = []
    pending_classify: list[CitedUrl] = []
    route = resolve_content_source_route(group.normalized_domain)
    for cited in group.urls:
        item = _ProbeUrl(cited=cited, fetch_route=route)
        item_hash = url_hash(cited.normalized_url)
        reuse = reuse_by_hash.get(item_hash)
        cached = fresh_by_hash.get(item_hash)
        if reuse is not None and cached is not None:
            item.body = cached.content
            item.fetch_status = "succeeded"
            item.fetch_method = "cache"
            item.article_type_code = reuse.article_type_code
            item.article_subtype_code = reuse.article_subtype_code
            item.model_name = reuse.model_name
            item.reused = True
            item.reuse_source_run_id = reuse.source_run_id
        elif cached is not None:
            item.body = cached.content
            item.fetch_status = "succeeded"
            item.fetch_method = "cache"
            pending_classify.append(cited)
        else:
            pending_fetch.append(cited)
        results.append(item)
    return (
        results,
        pending_fetch,
        {
            "cache_fresh_hits": len(fresh_by_hash),
            "classification_reuse_hits": len(reuse_by_hash),
            "double_hits": sum(1 for item in results if item.reused),
            "pending_classification_from_cache": len(pending_classify),
            "pending_fetch": len(pending_fetch),
        },
    )


def _domain_from_url(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _route_for_url(url: str) -> str:
    return resolve_content_source_route(_domain_from_url(url))


def _mark_fetch_failure(item: _ProbeUrl, error: str) -> None:
    item.fetch_status = "failed"
    item.fetch_error = error[:64]


def _outcome_error(outcome: object | None) -> str:
    if outcome is None:
        return "fetch_failed"
    return (
        getattr(outcome, "fallback_error", None)
        or getattr(outcome, "primary_error", None)
        or "fetch_failed"
    )


def _fetch_crawler_pending(
    results: list[_ProbeUrl],
    pending_fetch: list[CitedUrl],
    *,
    args: argparse.Namespace,
    settings: SimpleNamespace,
) -> list[CitedUrl]:
    """默认路线：现有 HTTP 抽取 → Playwright 回退。"""
    runtime = get_process_playwright_runtime(settings)
    fetched = fetch_contents(
        items=pending_fetch,
        fetcher_factory=None,
        runtime=runtime,
        options=FetchOptions(
            timeout_seconds=args.fetch_timeout_seconds,
            max_bytes=args.fetch_max_bytes,
            max_chars=args.fetch_max_chars,
            concurrency=args.fetch_concurrency,
        ),
    )
    result_by_url = {item.cited.url: item for item in results}
    pending_classify: list[CitedUrl] = []
    for cited in pending_fetch:
        item = result_by_url[cited.url]
        outcome = fetched.outcome_by_url.get(cited.url)
        body = fetched.content_by_url.get(cited.url)
        if body:
            item.body = body
            item.fetch_status = "succeeded"
            item.fetch_method = (outcome.method if outcome else None) or "trafilatura"
            pending_classify.append(cited)
        else:
            _mark_fetch_failure(item, _outcome_error(outcome))
    return pending_classify


def _fetch_db_citation_pending(
    results: list[_ProbeUrl],
    pending_fetch: list[CitedUrl],
    *,
    Session,
    args: argparse.Namespace,
    window_start: datetime,
    window_end: datetime,
) -> list[CitedUrl]:
    """小红书：只读查询监测引用，取每个 URL 最长非空 quoted_text。"""
    texts = load_longest_quoted_texts(
        Session,
        project_id=args.project_id,
        normalized_domain=args.domain,
        window_start=window_start,
        window_end=window_end,
        normalized_urls={item.normalized_url for item in pending_fetch},
    )
    result_by_url = {item.cited.url: item for item in results}
    pending_classify: list[CitedUrl] = []
    for cited in pending_fetch:
        item = result_by_url[cited.url]
        text = (texts.get(cited.normalized_url) or "").strip()
        if text:
            item.body = text[: args.fetch_max_chars]
            item.fetch_status = "succeeded"
            item.fetch_method = SOURCE_ROUTE_DB_CITATION
            pending_classify.append(cited)
        else:
            _mark_fetch_failure(item, "empty_content")
    return pending_classify


def _fetch_everyinfra_pending(
    results: list[_ProbeUrl],
    pending_fetch: list[CitedUrl],
    *,
    args: argparse.Namespace,
) -> list[CitedUrl]:
    """知乎/抖音：需 --allow-real-api 显式授权，密钥只从 settings 读取。"""
    result_by_url = {item.cited.url: item for item in results}
    if not args.allow_real_api:
        for cited in pending_fetch:
            _mark_fetch_failure(
                result_by_url[cited.url], "real_api_not_authorized"
            )
        return []
    api_key = str(getattr(get_settings(), "EVERYINFR_APIKEY", "") or "")
    client = EveryInfraClient(api_key=api_key, max_chars=args.fetch_max_chars)
    outcomes = run_on_process_loop(
        client.fetch_batch(
            [item.url for item in pending_fetch],
            max_chars=args.fetch_max_chars,
        )
    )
    pending_classify: list[CitedUrl] = []
    for cited in pending_fetch:
        item = result_by_url[cited.url]
        outcome = outcomes.get(cited.url)
        if outcome is not None and outcome.ok and outcome.text and outcome.text.strip():
            item.body = outcome.text
            item.fetch_status = "succeeded"
            item.fetch_method = outcome.method or SOURCE_ROUTE_EVERYINFRA
            pending_classify.append(cited)
        else:
            _mark_fetch_failure(item, _outcome_error(outcome))
    return pending_classify


def _fetch_pending(
    results: list[_ProbeUrl],
    pending_fetch: list[CitedUrl],
    *,
    Session,
    args: argparse.Namespace,
    settings: SimpleNamespace | None,
    window_start: datetime,
    window_end: datetime,
) -> list[CitedUrl]:
    """按信源域名分流取正文；探查仍只读，不写正文缓存。"""
    if not pending_fetch:
        return []
    route = resolve_content_source_route(args.domain)
    for item in results:
        item.fetch_route = route
    if route == SOURCE_ROUTE_DB_CITATION:
        return _fetch_db_citation_pending(
            results,
            pending_fetch,
            Session=Session,
            args=args,
            window_start=window_start,
            window_end=window_end,
        )
    if route == SOURCE_ROUTE_EVERYINFRA:
        return _fetch_everyinfra_pending(results, pending_fetch, args=args)
    return _fetch_crawler_pending(
        results, pending_fetch, args=args, settings=settings
    )


def _build_llm(
    settings: SimpleNamespace,
    *,
    source: LLMFailureSource,
    operation: str,
    project_id: int,
    domain: str,
) -> GenerateLlm:
    context = LLMCallContext.new(
        source=source,
        operation=operation,
        biz_type="skeleton_domain_probe",
        biz_id=f"{project_id}:{domain}",
        project_id=project_id,
    )
    try:
        return GenerateLlm.from_settings(
            settings, failure_context=context, failure_sink=None
        )
    except GenerateLlmNotConfiguredError as exc:
        raise ProbeConfigurationError(
            "未配置 GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
            "GEO_GENERATE_LLM_MODEL"
        ) from exc


def _classify_pending(
    results: list[_ProbeUrl],
    pending_classify: list[CitedUrl],
    *,
    group: SourceGroup,
    args: argparse.Namespace,
    settings: SimpleNamespace | None,
) -> dict[str, Any]:
    if not pending_classify:
        return {"pending": 0, "classified": 0, "failed": 0, "llm_called": False}
    if settings is None:
        settings = _runtime_settings(args)
    llm = _build_llm(
        settings,
        source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
        operation="classify_source_urls_probe",
        project_id=args.project_id,
        domain=group.normalized_domain,
    )
    pending_source = SourceGroup(
        normalized_domain=group.normalized_domain,
        site_name=group.site_name,
        citation_count=sum(item.citation_count for item in pending_classify),
        urls=pending_classify,
    )
    pending_urls = {item.url for item in pending_classify}
    bodies = {
        item.cited.url: item.body or ""
        for item in results
        if item.cited.url in pending_urls
    }
    codes = classify_source_urls(
        llm,
        source=pending_source,
        bodies=bodies,
        token_budget=args.token_budget,
        max_batch_size=args.batch_size,
    )
    result_by_url = {item.cited.url: item for item in results}
    classified = 0
    for cited in pending_classify:
        code = codes.get(cited.url)
        if code is None:
            result_by_url[cited.url].classification_error = "classification_failed"
            continue
        type_code, subtype_code = code
        item = result_by_url[cited.url]
        item.article_type_code = type_code
        item.article_subtype_code = subtype_code
        item.model_name = getattr(llm, "model", None)
        classified += 1
    return {
        "pending": len(pending_classify),
        "classified": classified,
        "failed": len(pending_classify) - classified,
        "llm_called": True,
        "model_name": getattr(llm, "model", None),
    }


def _classification_prompt_stats(
    group: SourceGroup, results: list[_ProbeUrl], *, token_budget: int, batch_size: int
) -> dict[str, Any]:
    """只用当前内存正文复刻分类分批与 prompt 字符统计。"""
    available = [
        item for item in results if item.body and item.fetch_status == "succeeded"
    ]
    if not available:
        return {"url_count": 0, "batch_count": 0, "total_chars": 0, "batches": []}
    available_urls = [item.cited for item in available]
    bodies = {item.cited.url: item.body or "" for item in available}
    batches = plan_classification_batches(
        available_urls,
        bodies=bodies,
        token_budget=token_budget,
        max_batch_size=batch_size,
    )
    system_chars = len(build_classification_system_prompt())
    batch_stats: list[dict[str, int]] = []
    total_chars = 0
    for batch in batches:
        user_chars = len(
            build_classification_user_prompt(source=group, batch=batch, bodies=bodies)
        )
        batch_chars = system_chars + user_chars
        batch_stats.append(
            {
                "url_count": len(batch),
                "system_chars": system_chars,
                "user_chars": user_chars,
                "total_chars": batch_chars,
            }
        )
        total_chars += batch_chars
    return {
        "url_count": len(available_urls),
        "batch_count": len(batches),
        "total_chars": total_chars,
        "batches": batch_stats,
    }


def _article_type_name(type_code: str | None, subtype_code: str | None) -> str:
    if not type_code:
        return ""
    parent = get_skeleton_article_type(type_code)
    if parent is None:
        return ""
    if subtype_code:
        child = get_skeleton_article_subtype(type_code, subtype_code)
        if child is not None:
            return child.name
    return parent.name


def _classification_row(domain: str, site_name: str, item: _ProbeUrl) -> dict[str, Any]:
    return {
        "domain": domain,
        "site_name": site_name,
        "url": item.cited.url,
        "normalized_url": item.cited.normalized_url,
        "title": item.cited.title or "",
        "citation_count": item.cited.citation_count,
        "ai_platform_counts": json.dumps(
            item.cited.ai_platform_counts, ensure_ascii=False, sort_keys=True
        ),
        "quoted_texts": "\n".join(item.cited.quoted_texts),
        "fetch_status": item.fetch_status,
        "fetch_method": item.fetch_method or "",
        "fetch_route": item.fetch_route or _route_for_url(item.cited.normalized_url),
        "fetch_error": item.fetch_error or "",
        "body_chars": len(item.body or ""),
        "article_type_code": item.article_type_code or "",
        "article_subtype_code": item.article_subtype_code or "",
        "article_type_name": _article_type_name(
            item.article_type_code, item.article_subtype_code
        ),
        "classification_error": item.classification_error or "",
        "model_name": item.model_name or "",
        "reused": item.reused,
        "reuse_source_run_id": item.reuse_source_run_id or "",
    }


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def _safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return safe[:160] or "combo"


def _parse_combo_key(combo: str) -> tuple[str, str]:
    """解析 ``type__subtype`` / ``type__root`` 组合键。"""
    raw = str(combo or "").strip()
    if "__" not in raw:
        raise ProbeConfigurationError(
            "--combo 必须是 type__subtype 或 type__root，例如 form_howto__guide_destination"
        )
    type_code, subtype_part = raw.split("__", 1)
    type_code = type_code.strip()
    subtype_part = subtype_part.strip()
    if not type_code or not subtype_part:
        raise ProbeConfigurationError(
            "--combo 必须是 type__subtype 或 type__root，例如 form_howto__guide_destination"
        )
    subtype_code = "" if subtype_part == "root" else subtype_part
    return type_code, subtype_code


def _filter_results_by_combo(
    results: list[_ProbeUrl], combo: str
) -> list[_ProbeUrl]:
    """按 combo 过滤；``combo`` 为空时返回全部（由 Stage C 再按类型分组）。"""
    raw = str(combo or "").strip()
    if not raw:
        return list(results)
    type_code, subtype_code = _parse_combo_key(raw)
    return [
        item
        for item in results
        if item.article_type_code == type_code
        and (item.article_subtype_code or "") == subtype_code
    ]


def _parse_json_field(raw: str, *, default: Any) -> Any:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def _content_by_normalized_url(contents_dir: Path) -> dict[str, str]:
    """按正文文件名后缀匹配 normalized_url（写盘时为 ``NNN_<safe(url)>.md``）。"""
    mapping: dict[str, str] = {}
    if not contents_dir.is_dir():
        return mapping
    for path in contents_dir.glob("*.md"):
        stem = path.stem
        # 去掉写盘时的三位序号前缀；无前缀时整段当作 safe key。
        if len(stem) > 4 and stem[3] == "_" and stem[:3].isdigit():
            safe_key = stem[4:]
        else:
            safe_key = stem
        mapping[safe_key] = path.read_text(encoding="utf-8")
    return mapping


def _load_stage_b_dir(stage_b_dir: Path) -> tuple[SourceGroup, list[_ProbeUrl]]:
    """从本地 Stage B 产物重建 SourceGroup 与 _ProbeUrl 列表。"""
    csv_path = stage_b_dir / "classifications.csv"
    if not csv_path.is_file():
        raise ProbeConfigurationError(f"未找到 Stage B 分类文件：{csv_path}")
    contents_map = _content_by_normalized_url(stage_b_dir / "contents")
    results: list[_ProbeUrl] = []
    domain = ""
    site_name = ""
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if not domain:
                domain = (row.get("domain") or "").strip()
            if not site_name:
                site_name = (row.get("site_name") or "").strip()
            normalized_url = (row.get("normalized_url") or row.get("url") or "").strip()
            url = (row.get("url") or normalized_url).strip()
            if not normalized_url:
                continue
            safe_key = _safe_filename(normalized_url)
            body = contents_map.get(safe_key)
            platform_counts = _parse_json_field(
                row.get("ai_platform_counts") or "", default={}
            )
            if not isinstance(platform_counts, dict):
                platform_counts = {}
            quoted_texts = _parse_json_field(row.get("quoted_texts") or "", default=[])
            if not isinstance(quoted_texts, list):
                quoted_texts = []
            reuse_raw = (row.get("reuse_source_run_id") or "").strip()
            reuse_source_run_id = int(reuse_raw) if reuse_raw.isdigit() else None
            cited = CitedUrl(
                url=url,
                normalized_url=normalized_url,
                title=(row.get("title") or "").strip() or None,
                citation_count=int(row.get("citation_count") or 0),
                ai_platform_counts={
                    str(k): int(v) for k, v in platform_counts.items()
                },
                quoted_texts=[str(item) for item in quoted_texts],
            )
            fetch_status = (row.get("fetch_status") or "").strip() or "not_attempted"
            item = _ProbeUrl(
                cited=cited,
                body=body,
                fetch_status=fetch_status,
                fetch_method=(row.get("fetch_method") or "").strip() or None,
                fetch_error=(row.get("fetch_error") or "").strip() or None,
                article_type_code=(row.get("article_type_code") or "").strip() or None,
                article_subtype_code=(row.get("article_subtype_code") or "").strip()
                or None,
                model_name=(row.get("model_name") or "").strip() or None,
                classification_error=(row.get("classification_error") or "").strip()
                or None,
                reused=(row.get("reused") or "").strip().lower() in {"1", "true", "yes"},
                reuse_source_run_id=reuse_source_run_id,
            )
            # 有正文文件时，即便 CSV fetch_status 异常也按 succeeded 参与合成。
            if body and item.fetch_status != "succeeded":
                item.fetch_status = "succeeded"
            results.append(item)
    if not domain:
        raise ProbeConfigurationError(
            f"Stage B 分类文件缺少 domain：{csv_path}"
        )
    citation_count = sum(item.cited.citation_count for item in results)
    group = SourceGroup(
        normalized_domain=domain,
        site_name=site_name or domain,
        citation_count=citation_count,
        urls=[item.cited for item in results],
    )
    return group, results


def _combo_snapshot(items: list[_ProbeUrl]) -> dict[str, Any]:
    return {
        "urls": [
            {
                "url": item.cited.url,
                "normalized_url": item.cited.normalized_url,
                "title": item.cited.title,
                "citation_count": item.cited.citation_count,
                "ai_platform_counts": dict(item.cited.ai_platform_counts),
                "quoted_texts": list(item.cited.quoted_texts),
            }
            for item in items
        ]
    }


def _fetch_summary(items: list[_ProbeUrl]) -> FetchSummary:
    method_counts: dict[str, int] = {}
    succeeded = 0
    attempted = 0
    for item in items:
        if item.fetch_status == "succeeded":
            succeeded += 1
        if item.fetch_status in {"succeeded", "failed"}:
            attempted += 1
        if item.fetch_method:
            method_counts[item.fetch_method] = (
                method_counts.get(item.fetch_method, 0) + 1
            )
    return FetchSummary(
        total=len(items),
        attempted=attempted,
        succeeded=succeeded,
        skipped=len(items) - succeeded,
        method_counts=method_counts,
    )


def _combo_result_row(
    *,
    key: str,
    type_code: str,
    subtype_code: str,
    items: list[_ProbeUrl],
    result: ComboResult | None,
    error: str | None = None,
    guide_path: str = "",
    guide_json_path: str = "",
    model_name: str = "",
) -> dict[str, Any]:
    summary = result.fetch_summary if result is not None else _fetch_summary(items)
    return {
        "combo": key,
        "article_type_code": type_code,
        "article_subtype_code": subtype_code,
        "article_type_name": _article_type_name(type_code, subtype_code),
        "url_count": len(items),
        "citation_count": sum(item.cited.citation_count for item in items),
        "fetch_total": summary.total,
        "fetch_attempted": summary.attempted,
        "fetch_succeeded": summary.succeeded,
        "fetch_skipped": summary.skipped,
        "fetch_method_counts": json.dumps(
            summary.method_counts, ensure_ascii=False, sort_keys=True
        ),
        "status": result.status if result is not None else "failed",
        "skip_reason": error or (result.skip_reason if result is not None else "error"),
        "model_name": model_name,
        "guide_path": guide_path,
        "guide_json_path": guide_json_path,
    }


def _run_stage_c(
    *,
    group: SourceGroup,
    results: list[_ProbeUrl],
    args: argparse.Namespace,
    settings: SimpleNamespace | None,
    out_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    grouped: dict[tuple[str, str], list[_ProbeUrl]] = defaultdict(list)
    for item in results:
        if item.article_type_code and item.fetch_status == "succeeded" and item.body:
            grouped[(item.article_type_code, item.article_subtype_code or "")].append(
                item
            )
    combo_rows: list[dict[str, Any]] = []
    guide_dir = out_dir / "guides"
    synthesis_llm = None
    if grouped:
        if settings is None:
            settings = _runtime_settings(args)
        synthesis_llm = _build_llm(
            settings,
            source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
            operation="synthesize_combo_probe",
            project_id=args.project_id,
            domain=group.normalized_domain,
        )
    for (type_code, subtype_code), items in sorted(grouped.items()):
        key = f"{type_code}__{subtype_code or 'root'}"
        parent = get_skeleton_article_type(type_code)
        if parent is None:
            combo_rows.append(
                _combo_result_row(
                    key=key,
                    type_code=type_code,
                    subtype_code=subtype_code,
                    items=items,
                    result=None,
                    error="unknown_article_type",
                )
            )
            continue
        combo_urls = [
            ComboUrlInput(
                url=item.cited.url,
                title=item.cited.title,
                citation_count=item.cited.citation_count,
                ai_platform_counts=dict(item.cited.ai_platform_counts),
                quoted_texts=list(item.cited.quoted_texts),
                content=item.body,
            )
            for item in items
        ]
        combo = ComboInput(
            normalized_domain=group.normalized_domain,
            site_name=group.site_name,
            article_type=parent,
            article_subtype_code=subtype_code,
            urls=combo_urls,
        )
        try:
            # 第三项为 run 级证据；离线探查不落库，忽略即可。
            result, _llm_url_hashes, _analysis_evidence = run_on_process_loop(
                _execute_combo_logic(
                    snapshot=_combo_snapshot(items),
                    combo=combo,
                    llm=synthesis_llm,
                    select_k=args.select_k,
                    max_attempts=args.max_attempts,
                    max_prompt_chars=args.max_prompt_chars,
                    fetch_summary=_fetch_summary(items),
                    run_id=0,
                )
            )
        except Exception as exc:  # noqa: BLE001 — 单组合失败不影响其他组合
            logger.error(
                "Stage C 组合失败 combo=%s error_type=%s",
                key,
                type(exc).__name__,
            )
            combo_rows.append(
                _combo_result_row(
                    key=key,
                    type_code=type_code,
                    subtype_code=subtype_code,
                    items=items,
                    result=None,
                    error=type(exc).__name__,
                    model_name=getattr(synthesis_llm, "model", ""),
                )
            )
            continue
        guide_path = ""
        guide_json_path = ""
        if result.status == "succeeded" and result.markdown:
            guide_dir.mkdir(parents=True, exist_ok=True)
            markdown_path = guide_dir / f"{_safe_filename(key)}.md"
            markdown_path.write_text(result.markdown, encoding="utf-8")
            guide_path = str(markdown_path)
            if result.guide_json is not None:
                json_path = guide_dir / f"{_safe_filename(key)}.json"
                _write_json(json_path, result.guide_json)
                guide_json_path = str(json_path)
        combo_rows.append(
            _combo_result_row(
                key=key,
                type_code=type_code,
                subtype_code=subtype_code,
                items=items,
                result=result,
                guide_path=guide_path,
                guide_json_path=guide_json_path,
                model_name=getattr(synthesis_llm, "model", ""),
            )
        )
    counts: dict[str, int] = defaultdict(int)
    for row in combo_rows:
        counts[str(row["status"])] += 1
    return combo_rows, {"total": len(combo_rows), "status_counts": dict(counts)}


def _summary(
    *,
    args: argparse.Namespace,
    now: datetime,
    window_start: datetime,
    window_end: datetime,
    stage_a: dict[str, Any],
    stage: str = "A",
    stage_b: dict[str, Any] | None = None,
    stage_c: dict[str, Any] | None = None,
    classification_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "read_only": True,
        "stage": stage,
        "project_id": args.project_id,
        "domain": args.domain,
        "window": {
            "start": window_start.isoformat(),
            "end": window_end.isoformat(),
            "generated_at": now.isoformat(),
            "days": args.days,
        },
        "platform_scope": {
            "mode": "all_project_platforms",
            "platform_code_argument": None,
            "resolved_platform_codes": stage_a.get("resolved_platform_codes"),
        },
        "stage_a": stage_a,
        "stage_b": stage_b,
        "classification_prompt_stats": classification_stats,
        "stage_c": stage_c,
    }


_CLASSIFICATION_FIELDS = [
    "domain",
    "site_name",
    "url",
    "normalized_url",
    "title",
    "citation_count",
    "ai_platform_counts",
    "quoted_texts",
    "fetch_status",
    "fetch_method",
    "fetch_route",
    "fetch_error",
    "body_chars",
    "article_type_code",
    "article_subtype_code",
    "article_type_name",
    "classification_error",
    "model_name",
    "reused",
    "reuse_source_run_id",
]

_COMBO_FIELDS = [
    "combo",
    "article_type_code",
    "article_subtype_code",
    "article_type_name",
    "url_count",
    "citation_count",
    "fetch_total",
    "fetch_attempted",
    "fetch_succeeded",
    "fetch_skipped",
    "fetch_method_counts",
    "status",
    "skip_reason",
    "model_name",
    "guide_path",
    "guide_json_path",
]


def _write_stage_b_outputs(
    out_dir: Path,
    *,
    args: argparse.Namespace,
    group: SourceGroup,
    results: list[_ProbeUrl],
) -> Path:
    stage_b_dir = out_dir / "stage_b"
    _write_csv(
        stage_b_dir / "classifications.csv",
        [_classification_row(args.domain, group.site_name, item) for item in results],
        _CLASSIFICATION_FIELDS,
    )
    contents_dir = stage_b_dir / "contents"
    contents_dir.mkdir(parents=True, exist_ok=True)
    for index, item in enumerate(results, start=1):
        if not item.body:
            continue
        filename = f"{index:03d}_{_safe_filename(item.cited.normalized_url)}.md"
        (contents_dir / filename).write_text(item.body, encoding="utf-8")
    return stage_b_dir


def _write_stage_c_outputs(
    out_dir: Path,
    combo_rows: list[dict[str, Any]],
    *,
    merge: bool = False,
) -> Path:
    stage_c_dir = out_dir / "stage_c"
    csv_path = stage_c_dir / "combos.csv"
    rows_to_write = list(combo_rows)
    if merge and csv_path.is_file():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            existing = list(csv.DictReader(fh))
        by_combo = {str(row.get("combo") or ""): row for row in existing}
        for row in combo_rows:
            by_combo[str(row.get("combo") or "")] = row
        # 保持原有顺序，新增 combo 追加在末尾。
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in existing:
            key = str(row.get("combo") or "")
            ordered.append(by_combo[key])
            seen.add(key)
        for row in combo_rows:
            key = str(row.get("combo") or "")
            if key not in seen:
                ordered.append(row)
        rows_to_write = ordered
    _write_csv(csv_path, rows_to_write, _COMBO_FIELDS)
    return stage_c_dir


def _run_offline_stage_c(args: argparse.Namespace) -> int:
    """从本地 Stage B 产物重跑 Stage C；``--combo`` 为空则全部 combo。"""
    stage_b_dir = args.from_stage_b
    assert stage_b_dir is not None
    if not stage_b_dir.is_dir():
        raise ProbeConfigurationError(f"--from-stage-b 不是目录：{stage_b_dir}")
    group, all_results = _load_stage_b_dir(stage_b_dir)
    filtered = _filter_results_by_combo(all_results, args.combo)
    if not filtered:
        if args.combo:
            raise ProbeConfigurationError(
                f"--combo {args.combo} 在 Stage B 中无匹配 URL（需已分类且有正文）"
            )
        raise ProbeConfigurationError(
            "Stage B 中无可合成 URL（需已分类且有正文）"
        )
    # 离线模式 domain 以 CSV 为准；project_id 仅用于 LLM 失败日志。
    if not args.domain:
        args.domain = group.normalized_domain
    if args.project_id is None:
        args.project_id = 0

    if args.inplace:
        out_dir = stage_b_dir.parent
    else:
        out_dir = args.out
        if out_dir.suffix.lower() in {".csv", ".json"}:
            out_dir = out_dir.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    combo_label = args.combo or "ALL"
    print(
        f"[信息] stage=C offline from={stage_b_dir} combo={combo_label} "
        f"urls={len(filtered)} out={out_dir} inplace={bool(args.inplace)}"
    )
    combo_rows, stage_c_summary = _run_stage_c(
        group=group,
        results=filtered,
        args=args,
        settings=None,
        out_dir=out_dir / "stage_c",
    )
    # 指定 combo 时 merge 保留其他行；全部重跑时直接覆盖 combos.csv。
    _write_stage_c_outputs(
        out_dir,
        combo_rows,
        merge=bool(args.inplace and args.combo),
    )
    now = now_store()
    summary = {
        "read_only": True,
        "stage": "C",
        "mode": "offline_from_stage_b",
        "from_stage_b": str(stage_b_dir),
        "combo": args.combo or None,
        "inplace": bool(args.inplace),
        "project_id": args.project_id,
        "domain": group.normalized_domain,
        "url_count": len(filtered),
        "stage_c": stage_c_summary,
        "generated_at": now.isoformat(),
    }
    _write_json(out_dir / "stage_c" / "summary.json", stage_c_summary)
    _write_json(out_dir / "summary.json", summary)
    print(f"[Stage C] combos={len(combo_rows)} status={stage_c_summary}")
    print(f"[完成] 结果目录：{out_dir}")
    print(f"[完成] 组合结果：{out_dir / 'stage_c' / 'combos.csv'}")
    print(f"[完成] 摘要：{out_dir / 'summary.json'}")
    return 1 if _stage_c_has_failures(stage_c_summary) else 0


def _mark_fetch_failures(
    results: list[_ProbeUrl],
    pending_fetch: list[CitedUrl],
    error: Exception,
) -> None:
    result_by_url = {item.cited.url: item for item in results}
    message = type(error).__name__
    for cited in pending_fetch:
        item = result_by_url[cited.url]
        item.fetch_status = "failed"
        item.fetch_error = message


def _mark_classification_failures(
    results: list[_ProbeUrl],
    pending_classify: list[CitedUrl],
    error: Exception,
) -> None:
    result_by_url = {item.cited.url: item for item in results}
    message = type(error).__name__
    for cited in pending_classify:
        result_by_url[cited.url].classification_error = message


def _stage_b_has_failures(results: list[_ProbeUrl]) -> bool:
    return any(
        item.fetch_status == "failed"
        or (item.fetch_status == "succeeded" and not item.article_type_code)
        for item in results
    )


def _stage_c_has_failures(stage_c_summary: dict[str, Any]) -> bool:
    status_counts = stage_c_summary.get("status_counts", {})
    return any(status != "succeeded" for status in status_counts)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    try:
        _validate_args(args)
    except ProbeConfigurationError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.stage == "C":
        try:
            return _run_offline_stage_c(args)
        except ProbeConfigurationError as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 2
    print(
        f"[信息] db={_redact_db_url(args.db)} project_id={args.project_id} domain={args.domain} days={args.days} max_urls={args.max_urls}"
    )
    engine = None
    try:
        engine = _create_engine(args.db)
        if args.list_projects:
            return list_projects(engine)
        Session = sessionmaker(bind=engine, future=True)
        now = now_store()
        window_start = now - timedelta(days=args.days)
        window_end = now
        with Session() as db:
            group, stage_a = _stage_a(
                db,
                project_id=args.project_id,
                domain=args.domain,
                window_start=window_start,
                window_end=window_end,
                max_urls=args.max_urls,
            )
        _print_stage_a_preview(group, stage_a, args.limit)
        out_dir = args.out
        # 兼容旧命令把 --out 指向 CSV：新脚本统一输出目录，文件名固定。
        if out_dir.suffix.lower() in {".csv", ".json"}:
            out_dir = out_dir.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        stage_a_summary = _summary(
            args=args,
            now=now,
            window_start=window_start,
            window_end=window_end,
            stage_a=stage_a,
            stage="A",
        )
        _write_json(out_dir / "stage_a" / "summary.json", stage_a_summary)
        if args.stage == "A":
            _write_json(out_dir / "summary.json", stage_a_summary)
            print(f"[完成] Stage A，摘要见 {out_dir / 'summary.json'}")
            return 0

        results, pending_fetch, cache_summary = _lookup_cached_stage_b(
            Session,
            project_id=args.project_id,
            group=group,
            now=now,
            ttl_days=args.cache_ttl_days,
        )
        pending_classify_from_cache = [
            item.cited
            for item in results
            if item.fetch_status == "succeeded"
            and item.body
            and item.article_type_code is None
        ]
        try:
            pending_classify_from_fetch = _fetch_pending(
                results,
                pending_fetch,
                Session=Session,
                args=args,
                settings=_fetch_settings(args),
                window_start=window_start,
                window_end=window_end,
            )
        except Exception as exc:  # noqa: BLE001 — 单次探查继续输出部分结果
            logger.error("Stage B 抓取批次失败 error_type=%s", type(exc).__name__)
            _mark_fetch_failures(results, pending_fetch, exc)
            pending_classify_from_fetch = []
        pending_classify = pending_classify_from_cache + pending_classify_from_fetch
        try:
            classify_summary = _classify_pending(
                results, pending_classify, group=group, args=args, settings=None
            )
        except ProbeConfigurationError:
            raise
        except Exception as exc:  # noqa: BLE001 — 单次探查继续输出部分结果
            logger.error("Stage B 分类批次失败 error_type=%s", type(exc).__name__)
            _mark_classification_failures(results, pending_classify, exc)
            classify_summary = {
                "pending": len(pending_classify),
                "classified": 0,
                "failed": len(pending_classify),
                "llm_called": True,
                "error": type(exc).__name__,
            }
        settings = None
        stage_b_dir = _write_stage_b_outputs(
            out_dir, args=args, group=group, results=results
        )
        prompt_stats = _classification_prompt_stats(
            group, results, token_budget=args.token_budget, batch_size=args.batch_size
        )
        combo_rows: list[dict[str, Any]] = []
        stage_c_summary: dict[str, Any] = {
            "skipped": True,
            "reason": "stage=AB",
        }
        if args.stage == "ABC":
            combo_rows, stage_c_summary = _run_stage_c(
                group=group,
                results=results,
                args=args,
                settings=settings,
                out_dir=out_dir / "stage_c",
            )
            _write_stage_c_outputs(out_dir, combo_rows)

        fetch_status_counts: dict[str, int] = defaultdict(int)
        fetch_method_counts: dict[str, int] = defaultdict(int)
        classified_count = 0
        reused_count = 0
        for item in results:
            fetch_status_counts[item.fetch_status] += 1
            if item.fetch_method:
                fetch_method_counts[item.fetch_method] += 1
            if item.article_type_code:
                classified_count += 1
            if item.reused:
                reused_count += 1
        stage_b_summary = {
            "fetch_route": resolve_content_source_route(group.normalized_domain),
            "cache": cache_summary,
            "fetch_status_counts": dict(fetch_status_counts),
            "fetch_method_counts": dict(fetch_method_counts),
            "classified_count": classified_count,
            "classification_failed_count": sum(
                1
                for item in results
                if item.fetch_status == "succeeded" and not item.article_type_code
            ),
            "reused_count": reused_count,
            "classification": classify_summary,
        }
        _write_json(stage_b_dir / "summary.json", stage_b_summary)
        if args.stage == "ABC":
            _write_json(
                out_dir / "stage_c" / "summary.json",
                stage_c_summary,
            )
        _write_json(
            out_dir / "summary.json",
            _summary(
                args=args,
                now=now,
                window_start=window_start,
                window_end=window_end,
                stage_a=stage_a,
                stage=args.stage,
                stage_b=stage_b_summary,
                stage_c=stage_c_summary,
                classification_stats=prompt_stats,
            ),
        )
        print(
            f"[Stage B] fetch={dict(fetch_status_counts)} classified={classified_count}/{len(results)} reused={reused_count}"
        )
        if combo_rows:
            print(f"[Stage C] combos={len(combo_rows)} status={stage_c_summary}")
        print(f"[完成] 结果目录：{out_dir}")
        print(f"[完成] 分类明细：{stage_b_dir / 'classifications.csv'}")
        if args.stage == "ABC":
            print(f"[完成] 组合结果：{out_dir / 'stage_c' / 'combos.csv'}")
        print(f"[完成] 摘要：{out_dir / 'summary.json'}")
        has_failures = _stage_b_has_failures(results)
        if args.stage == "ABC":
            has_failures = has_failures or _stage_c_has_failures(stage_c_summary)
        return 1 if has_failures else 0
    except ProbeConfigurationError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(
            f"[错误] 数据库操作失败：{type(exc).__name__}",
            file=sys.stderr,
        )
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
