#!/usr/bin/env python3
"""品牌分组·各平台 Top1 逐篇骨架分析（analyze_brand_groups_per_domain_top1，只读数据库）。

原名 analyze_group_top_articles.py。

先把项目 active Set 的启用 Prompt 按 ``--brand-keywords`` 分成「目标导向
（Prompt 文本命中品牌词）」与「非目标导向（其余）」两组，再在每组内按
source-urls 同口径聚合出 Top N 信源域名，每域名取引用数最高的 Top M 篇文章
（默认 5 × 1），复用生产抓取链路取正文后逐篇调用 LLM 归纳（标题模式 /
写法参数 / 正文结构 + AI 引用价值）。

- 域名聚合按组进行（``ObservationScope.prompt_ids`` 注入组内 Prompt 过滤），
  复用 ``_materialize_source_groups`` 保持与 Stage A 完全一致的聚合口径；
- user prompt 附带分组上下文（组标签、组内 Prompt 数、组内引用规模）；
- 产出文件名带组前缀，CSV / summary 带组列。

执行链路全部复用生产实现，不创建 skeleton run/task，不写任何表。真实抓取和
LLM 都可能产生外部费用；运行前请确认 ``--project-id`` 与 ``--top-domains /
--top-urls`` 覆盖范围（默认 5 × 1 × 2 组 = 最多 10 次 LLM 调用）。

用法（必须在 backend/.venv 下运行；DB 与 LLM 配置默认从仓库根 .env 读取，
环境变量可覆盖，数据库连接串 --db 优先级最高）：
      .venv/bin/python scripts/geo_generate/analysis/analyze_brand_groups_per_domain_top1.py \\
      [--project-id 196] [--days 30] [--brand-keywords 宋城,千古情]

  # 只列两组候选样本，不抓正文不调 LLM（核对分组与选取结果）：
      .venv/bin/python scripts/geo_generate/analysis/analyze_brand_groups_per_domain_top1.py --list-only
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from collections import defaultdict

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

# scripts/geo_generate/analysis/analyze_brand_groups_per_domain_top1.py → backend/ → 仓库根
_BACKEND_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = _BACKEND_ROOT.parent
_THIS_DIR = Path(__file__).resolve().parent

if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

# ===================== 脚本配置区（命令行参数可覆盖） =====================
# 凭证从环境变量或仓库根 .env 读取（环境变量优先，.env 仅补缺）；两处皆无时
# 使用占位值，仅用于 --help / 参数错误提示，不会成功连接。
load_dotenv(REPO_ROOT / ".env")

_DEFAULT_DB_URL = "postgresql+psycopg2://USER:PASSWORD@HOST:5432/DBNAME"
DB_URL = os.environ.get("DB_URL") or os.environ.get("DATABASE_URL") or _DEFAULT_DB_URL

PROJECT_ID: int = 196
DAYS: int = 30
BRAND_KEYWORDS: str = "宋城,千古情"  # Prompt 文本命中任一关键词 → 目标导向组
TOP_DOMAINS: int = 5                 # 每组 Top N 信源域名
TOP_URLS_PER_DOMAIN: int = 1         # 每域名取引用数最高的 Top M 篇文章
CACHE_TTL_DAYS: int = 7
OUT_PATH = REPO_ROOT / ".tmp" / "单信源单兵王分析"  # 运行时在目录下按 v1/v2/… 自增版本子目录落盘

FETCH_TIMEOUT_SECONDS = 20.0
FETCH_MAX_BYTES = 2_000_000
FETCH_MAX_CHARS = 20_000
FETCH_CONCURRENCY = 3
# ========================================================================

os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.home() / ".cache" / "geo-generate-agent-trace"),
)

from _top_article_analysis import (  # noqa: E402
    ANALYSIS_PROMPT_VERSION,
    ArticleCandidate,
    AnalysisConfigurationError,
    _build_llm,
    _create_engine,
    _positive_int,
    _project_window_bounds,
    _redact_db_url,
    _render_quoted_texts,
    _safe_filename,
    build_analysis_system_prompt,
    fetch_missing_bodies,
    load_bodies_from_cache,
    select_candidates,
)
from _versioned_output import next_version_dir  # noqa: E402
from app.core.timezone import from_store, now_store, to_store  # noqa: E402
from app.geo_generate.services.skeleton.citations import (  # noqa: E402
    SourceGroup,
    _materialize_source_groups,
)
from app.geo_monitoring.models import Prompt, PromptSet  # noqa: E402
from app.geo_monitoring.services.projects import require_active_project  # noqa: E402
from app.geo_monitoring.services.source_analysis import (  # noqa: E402
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)

GROUP_BRAND = "brand"
GROUP_NONBRAND = "nonbrand"
GROUP_LABELS = {
    GROUP_BRAND: "目标导向（品牌词 Prompt）",
    GROUP_NONBRAND: "非目标导向 Prompt",
}


@dataclass
class GroupedCandidate(ArticleCandidate):
    """带分组标签的候选文章；分组元信息与分析产物路径随执行填充。

    注意：基类 ArticleCandidate 没有 analysis_file 字段（原脚本靠动态赋值，
    仅成功篇存在），这里声明为字段避免写 CSV 时访问未赋值属性。
    """

    group_key: str = ""
    prompt_count: int = 0
    fact_count: int = 0
    analysis_file: str | None = None


# ---------------------------------------------------------------------------
# user prompt：附加分组上下文
# ---------------------------------------------------------------------------

_GROUP_USER_PROMPT_TEMPLATE = """\
请分析以下被 AI 实际引用的信源文章。

## 分析分组
- 分组：{group_label}（该组含 {prompt_count} 个 Prompt，窗口内全量引用 {fact_count} 条）

## 信源站点
- 站点名：{site_name}
- 域名：{domain}（域名引用总数 {domain_citation_count}，在该组 Top {top_domains} 信源中排第 {domain_rank}）

## 文章元信息
- url: {url}
- title: {title}
- citation_count: {citation_count}（在该域名全部被引 URL 中排第 {url_rank}）
- ai_platform_counts: {ai_platform_counts}
- body_chars: {body_chars}

## AI 引用片段（quoted_texts，AI 回答中引用本文的原话）
{quoted_texts}

## 正文
{body}

请按系统提示产出该文章的骨架 Markdown（标题模式 / 写法参数 / 正文结构）与 AI 引用价值分析。"""


def build_group_user_prompt(item: GroupedCandidate, *, top_domains: int) -> str:
    body = (item.body or "").strip()
    return _GROUP_USER_PROMPT_TEMPLATE.format(
        group_label=GROUP_LABELS[item.group_key],
        prompt_count=item.prompt_count,
        fact_count=item.fact_count,
        site_name=item.group.site_name,
        domain=item.group.normalized_domain,
        domain_citation_count=item.group.citation_count,
        top_domains=top_domains,
        domain_rank=item.domain_rank,
        url=item.cited.url,
        title=item.cited.title or "（无标题）",
        citation_count=item.cited.citation_count,
        url_rank=item.url_rank,
        ai_platform_counts=json.dumps(
            item.cited.ai_platform_counts, ensure_ascii=False, sort_keys=True
        ),
        body_chars=len(body),
        quoted_texts=_render_quoted_texts(item.cited.quoted_texts),
        body=body if body else "（无正文）",
    )


def analyze_grouped_articles(
    candidates: list[GroupedCandidate],
    *,
    project_id: int,
    top_domains: int,
) -> None:
    """逐篇 LLM 分析（带分组上下文的 user prompt）；单篇失败隔离。"""
    if not any(item.body and item.body.strip() for item in candidates):
        return
    llm = _build_llm(project_id)
    system_prompt = build_analysis_system_prompt()
    for item in candidates:
        if not (item.body and item.body.strip()):
            item.analysis_status = "no_content"
            continue
        try:
            # 不设 max_tokens：推理模型思考阶段会消耗输出预算（历史教训）。
            item.analysis_markdown = llm.generate_text(
                system_prompt=system_prompt,
                user_prompt=build_group_user_prompt(item, top_domains=top_domains),
                temperature=0,
            )
            item.analysis_status = "succeeded"
            item.model_name = getattr(llm, "model", None)
        except Exception as exc:  # noqa: BLE001 — 单篇失败隔离
            # GenerateLlmError 携带 code（empty_content / timeout / rate_limited /
            # network / provider 等）与 message；failure_sink=None 时服务层不落盘，
            # 这里必须打全，否则只剩异常类名无法定位根因。
            logger.error(
                "[分组文章分析] 单篇 LLM 失败已隔离 group=%s domain=%s url=%s "
                "error_type=%s code=%s message=%s",
                item.group_key,
                item.group.normalized_domain,
                item.cited.url,
                type(exc).__name__,
                getattr(exc, "code", None) or "",
                str(exc)[:200],
            )
            item.analysis_status = "llm_failed"
            item.analysis_error = type(exc).__name__


# ---------------------------------------------------------------------------
# 分组与组内聚合
# ---------------------------------------------------------------------------


def split_prompt_groups(
    db,
    *,
    project_id: int,
    brand_keywords: list[str],
) -> dict[str, list[tuple[int, str]]]:
    """active Set 启用 Prompt 按品牌词命中拆两组，返回 {group_key: [(id, text)]}。"""
    rows = db.execute(
        select(Prompt.id, Prompt.prompt_text)
        .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
        .where(
            PromptSet.project_id == project_id,
            PromptSet.status == "active",
            PromptSet.is_deleted.is_(False),
            Prompt.enabled.is_(True),
            Prompt.is_deleted.is_(False),
        )
        .order_by(Prompt.sort_order, Prompt.id)
    ).all()
    groups: dict[str, list[tuple[int, str]]] = {
        GROUP_BRAND: [],
        GROUP_NONBRAND: [],
    }
    for prompt_id, text in rows:
        hit = any(keyword and keyword in (text or "") for keyword in brand_keywords)
        groups[GROUP_BRAND if hit else GROUP_NONBRAND].append((prompt_id, text or ""))
    return groups


def load_group_source_groups(
    db,
    *,
    project_id: int,
    prompt_ids: list[int],
    window_start: datetime,
    window_end: datetime,
    top_n: int,
) -> tuple[list[SourceGroup], int]:
    """组内按 Stage A 同口径聚合 Top N 信源域名；返回 (groups, 组内引用事实数)。

    两遍口径与 load_top_source_groups 一致：第一遍全量 facts 数域名，第二遍
    只对入选域名带 evidence 物化 URL 明细。
    """
    if not prompt_ids or top_n <= 0:
        return [], 0
    _project, scope, _data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=prompt_ids,
        start_at=window_start,
        end_at=window_end,
    )
    domain_counts: dict[str, int] = defaultdict(int)
    fact_total = 0
    for fact in iter_source_citation_url_facts(db, scope):
        domain_counts[fact.normalized_domain] += 1
        fact_total += 1
    if not domain_counts:
        return [], 0
    selected = [
        domain
        for domain, _count in sorted(
            domain_counts.items(), key=lambda item: (-item[1], item[0])
        )[:top_n]
    ]
    groups = _materialize_source_groups(
        iter_source_citation_url_facts(
            db, scope, requested_domains=selected, include_evidence=True
        ),
        domain_counts=domain_counts,
        selected_domains=selected,
    )
    return groups, fact_total


def build_grouped_candidates(
    groups_by_key: dict[str, list[SourceGroup]],
    *,
    prompt_groups: dict[str, list[tuple[int, str]]],
    fact_counts: dict[str, int],
    top_urls_per_domain: int,
) -> list[GroupedCandidate]:
    """每组每域名取 Top M URL，组装带分组元信息的候选列表。"""
    candidates: list[GroupedCandidate] = []
    for group_key in (GROUP_BRAND, GROUP_NONBRAND):
        for base in select_candidates(
            groups_by_key.get(group_key, []),
            top_urls_per_domain=top_urls_per_domain,
        ):
            item = GroupedCandidate(
                domain_rank=base.domain_rank,
                group=base.group,
                url_rank=base.url_rank,
                cited=base.cited,
                group_key=group_key,
                prompt_count=len(prompt_groups.get(group_key, [])),
                fact_count=fact_counts.get(group_key, 0),
            )
            candidates.append(item)
    return candidates


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

_GROUP_ANALYSIS_FIELDS = [
    "group",
    "prompt_count",
    "group_fact_count",
    "domain_rank",
    "domain",
    "site_name",
    "domain_citation_count",
    "url_rank",
    "url",
    "title",
    "citation_count",
    "ai_platform_counts",
    "fetch_status",
    "fetch_method",
    "fetch_error",
    "body_chars",
    "analysis_status",
    "analysis_error",
    "model_name",
    "analysis_file",
]


def write_group_outputs(
    out_dir: Path, candidates: list[GroupedCandidate]
) -> None:
    analyses_dir = out_dir / "analyses"
    contents_dir = out_dir / "contents"
    analyses_dir.mkdir(parents=True, exist_ok=True)
    contents_dir.mkdir(parents=True, exist_ok=True)

    for item in candidates:
        stem = (
            f"{item.group_key}_{item.domain_rank:02d}_"
            f"{_safe_filename(item.group.normalized_domain)}"
        )
        if item.body:
            (contents_dir / f"{stem}.md").write_text(item.body, encoding="utf-8")
        if item.analysis_markdown:
            path = analyses_dir / f"{stem}.md"
            path.write_text(item.analysis_markdown, encoding="utf-8")
            item.analysis_file = str(path)

    csv_path = out_dir / "analyses.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=_GROUP_ANALYSIS_FIELDS)
        writer.writeheader()
        for item in candidates:
            writer.writerow(
                {
                    "group": GROUP_LABELS[item.group_key],
                    "prompt_count": item.prompt_count,
                    "group_fact_count": item.fact_count,
                    "domain_rank": item.domain_rank,
                    "domain": item.group.normalized_domain,
                    "site_name": item.group.site_name,
                    "domain_citation_count": item.group.citation_count,
                    "url_rank": item.url_rank,
                    "url": item.cited.url,
                    "title": item.cited.title or "",
                    "citation_count": item.cited.citation_count,
                    "ai_platform_counts": json.dumps(
                        item.cited.ai_platform_counts,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    "fetch_status": item.fetch_status,
                    "fetch_method": item.fetch_method or "",
                    "fetch_error": item.fetch_error or "",
                    "body_chars": len(item.body or ""),
                    "analysis_status": item.analysis_status,
                    "analysis_error": item.analysis_error or "",
                    "model_name": item.model_name or "",
                    "analysis_file": item.analysis_file or "",
                }
            )
    print(f"[输出] 汇总 CSV：{csv_path}（{len(candidates)} 行）")


def _print_grouped_preview(candidates: list[GroupedCandidate]) -> None:
    print(f"\n共 {len(candidates)} 篇待分析文章：\n")
    for group_key in (GROUP_BRAND, GROUP_NONBRAND):
        items = [c for c in candidates if c.group_key == group_key]
        if not items:
            continue
        first = items[0]
        print(
            f"—— {GROUP_LABELS[group_key]}（Prompt {first.prompt_count} 个，"
            f"全量引用 {first.fact_count} 条）——"
        )
        for item in items:
            title = (item.cited.title or "")[:40]
            print(
                f"  域名#{item.domain_rank} URL#{item.url_rank} "
                f"{item.group.normalized_domain:<24}{item.cited.citation_count:<6}{title}"
            )
        print()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "按目标导向 / 非目标导向 Prompt 分组，每组 Top N 信源域名 × 每域名"
            "引用最高的 Top M 篇文章，逐篇调用 LLM 深度分析（只读数据库，不写库）。"
        )
    )
    parser.add_argument(
        "--project-id", type=int, default=PROJECT_ID, help=f"项目 ID（默认 {PROJECT_ID}）"
    )
    parser.add_argument(
        "--days",
        type=_positive_int,
        default=DAYS,
        help=f"近 N 个项目本地自然日窗口（默认 {DAYS}，与 source-urls 口径一致）",
    )
    parser.add_argument(
        "--brand-keywords",
        default=BRAND_KEYWORDS,
        help=(
            "品牌关键词（逗号分隔，Prompt 文本命中任一即目标导向组；"
            f"默认 {BRAND_KEYWORDS!r}）"
        ),
    )
    parser.add_argument(
        "--top-domains",
        type=_positive_int,
        default=TOP_DOMAINS,
        help=f"每组 Top N 信源域名（默认 {TOP_DOMAINS}）",
    )
    parser.add_argument(
        "--top-urls",
        type=_positive_int,
        dest="top_urls_per_domain",
        default=TOP_URLS_PER_DOMAIN,
        help=f"每域名取引用数最高的 Top M 篇文章（默认 {TOP_URLS_PER_DOMAIN}）",
    )
    parser.add_argument(
        "--cache-ttl-days",
        type=_positive_int,
        default=CACHE_TTL_DAYS,
        help=f"正文缓存新鲜度 TTL 天数（默认 {CACHE_TTL_DAYS}，只读命中）",
    )
    parser.add_argument(
        "--fetch-timeout-seconds",
        type=float,
        default=FETCH_TIMEOUT_SECONDS,
        help=f"正文抓取超时秒数（默认 {FETCH_TIMEOUT_SECONDS}）",
    )
    parser.add_argument(
        "--fetch-max-bytes",
        type=_positive_int,
        default=FETCH_MAX_BYTES,
        help=f"单页抓取最大字节数（默认 {FETCH_MAX_BYTES}）",
    )
    parser.add_argument(
        "--fetch-max-chars",
        type=_positive_int,
        default=FETCH_MAX_CHARS,
        help=f"单页正文最大字符数（默认 {FETCH_MAX_CHARS}）",
    )
    parser.add_argument(
        "--fetch-concurrency",
        type=_positive_int,
        default=FETCH_CONCURRENCY,
        help=f"正文抓取并发数（默认 {FETCH_CONCURRENCY}）",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="只列两组候选样本，不抓正文、不调用 LLM（核对分组与选取结果）",
    )
    parser.add_argument(
        "--db",
        default=DB_URL,
        help="数据库连接串（默认取环境变量 DB_URL / DATABASE_URL 或仓库根 .env）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_PATH,
        help=f"本地结果目录（默认 {OUT_PATH}，输出写入其下自增的 vN 版本子目录）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.db == _DEFAULT_DB_URL:
        print(
            "[错误] 未配置数据库连接串，请配置仓库根 .env、设置 DB_URL / DATABASE_URL 或传入 --db",
            file=sys.stderr,
        )
        return 2

    brand_keywords = [k.strip() for k in args.brand_keywords.split(",") if k.strip()]
    print(
        f"[信息] db={_redact_db_url(args.db)} project_id={args.project_id} "
        f"days={args.days} brand_keywords={brand_keywords} "
        f"top_domains={args.top_domains} top_urls={args.top_urls_per_domain}"
        + (" list_only" if args.list_only else "")
    )

    engine = None
    try:
        engine = _create_engine(args.db)
        Session = sessionmaker(bind=engine, future=True)
        with Session() as db:
            project = require_active_project(db, args.project_id)
            local_now = from_store(now_store()).astimezone(ZoneInfo(project.timezone))
            start_at, end_at = _project_window_bounds(
                project.timezone, args.days, now=local_now
            )
            window_start, window_end = to_store(start_at), to_store(end_at)

            prompt_groups = split_prompt_groups(
                db, project_id=args.project_id, brand_keywords=brand_keywords
            )
            if not any(prompt_groups.values()):
                print("[提示] 项目下没有符合条件的启用 Prompt")
                return 0
            print(
                f"[信息] 项目 {project.id}「{project.project_name}」，窗口 "
                f"{start_at.isoformat()} ~ {end_at.isoformat()}（项目本地）"
            )
            print(
                f"[信息] 目标导向 {len(prompt_groups[GROUP_BRAND])} 个 Prompt，"
                f"非目标导向 {len(prompt_groups[GROUP_NONBRAND])} 个 Prompt"
            )

            groups_by_key: dict[str, list[SourceGroup]] = {}
            fact_counts: dict[str, int] = {}
            for group_key, prompts in prompt_groups.items():
                if not prompts:
                    groups_by_key[group_key] = []
                    fact_counts[group_key] = 0
                    continue
                groups, fact_total = load_group_source_groups(
                    db,
                    project_id=args.project_id,
                    prompt_ids=[pid for pid, _text in prompts],
                    window_start=window_start,
                    window_end=window_end,
                    top_n=args.top_domains,
                )
                groups_by_key[group_key] = groups
                fact_counts[group_key] = fact_total
                print(
                    f"[信息] {GROUP_LABELS[group_key]}：Top {args.top_domains} 域名"
                    f"实际返回 {len(groups)} 个，组内引用 {fact_total} 条"
                )

        candidates = build_grouped_candidates(
            groups_by_key,
            prompt_groups=prompt_groups,
            fact_counts=fact_counts,
            top_urls_per_domain=args.top_urls_per_domain,
        )
        if not candidates:
            print("[提示] 两组窗口内均没有引用文章数据，可尝试增大 --days")
            return 0
        _print_grouped_preview(candidates)

        if args.list_only:
            print("[完成] --list-only：仅列出候选样本，未抓取正文、未调用 LLM")
            return 0

        pending = load_bodies_from_cache(
            Session,
            candidates,
            project_id=args.project_id,
            ttl_days=args.cache_ttl_days,
            now=now_store(),
        )
        cache_hits = len(candidates) - len(pending)
        print(f"[信息] 正文缓存命中 {cache_hits}/{len(candidates)}，待抓取 {len(pending)}")
        try:
            fetch_missing_bodies(pending, args=args)
        except Exception as exc:  # noqa: BLE001 — 抓取批次失败降级为逐篇 failed
            logger.error("[分组文章分析] 抓取批次失败 error_type=%s", type(exc).__name__)
            for item in pending:
                item.fetch_status = "fetch_failed"
                item.fetch_error = type(exc).__name__
        fetch_counts: dict[str, int] = {}
        for item in candidates:
            fetch_counts[item.fetch_status] = fetch_counts.get(item.fetch_status, 0) + 1
        print(f"[信息] 正文获取结果：{fetch_counts}")

        analyze_grouped_articles(
            candidates, project_id=args.project_id, top_domains=args.top_domains
        )
        analysis_counts: dict[str, int] = {}
        for item in candidates:
            analysis_counts[item.analysis_status] = (
                analysis_counts.get(item.analysis_status, 0) + 1
            )
        print(f"[信息] LLM 分析结果：{analysis_counts}")

        out_dir = args.out
        if out_dir.suffix.lower() in {".csv", ".json"}:
            out_dir = out_dir.parent
        out_dir = next_version_dir(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        write_group_outputs(out_dir, candidates)
        _write_group_summary(
            out_dir / "summary.json",
            args=args,
            brand_keywords=brand_keywords,
            candidates=candidates,
            prompt_groups=prompt_groups,
            fact_counts=fact_counts,
            start_at=start_at,
            end_at=end_at,
            fetch_counts=fetch_counts,
            analysis_counts=analysis_counts,
        )
        print(f"[完成] 结果目录：{out_dir}")
        print(f"[完成] 摘要：{out_dir / 'summary.json'}")
        failed = sum(1 for item in candidates if item.analysis_status != "succeeded")
        return 1 if failed else 0
    except AnalysisConfigurationError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        orig = getattr(exc, "orig", None)
        detail = f"{type(orig).__name__}: {orig}" if orig is not None else str(exc)
        print(f"[错误] 数据库操作失败：{detail[:300]}", file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            engine.dispose()


def _write_group_summary(
    path: Path,
    *,
    args: argparse.Namespace,
    brand_keywords: list[str],
    candidates: list[GroupedCandidate],
    prompt_groups: dict[str, list[tuple[int, str]]],
    fact_counts: dict[str, int],
    start_at: datetime,
    end_at: datetime,
    fetch_counts: dict[str, int],
    analysis_counts: dict[str, int],
) -> None:
    payload = {
        "read_only": True,
        "project_id": args.project_id,
        "window": {"start": start_at.isoformat(), "end": end_at.isoformat(),
                   "days": args.days},
        "brand_keywords": brand_keywords,
        "top_domains": args.top_domains,
        "top_urls_per_domain": args.top_urls_per_domain,
        "prompt_version": ANALYSIS_PROMPT_VERSION,
        "groups": {
            GROUP_LABELS[key]: {
                "prompt_count": len(prompts),
                "fact_count": fact_counts.get(key, 0),
            }
            for key, prompts in prompt_groups.items()
        },
        "article_count": len(candidates),
        "fetch_status_counts": fetch_counts,
        "analysis_status_counts": analysis_counts,
        "articles": [
            {
                "group": GROUP_LABELS[item.group_key],
                "domain_rank": item.domain_rank,
                "domain": item.group.normalized_domain,
                "url_rank": item.url_rank,
                "url": item.cited.url,
                "citation_count": item.cited.citation_count,
                "analysis_status": item.analysis_status,
                "analysis_file": item.analysis_file or None,
            }
            for item in candidates
        ],
        "generated_at": now_store().isoformat(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    raise SystemExit(main())
