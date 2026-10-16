#!/usr/bin/env python3
"""品牌分组·组内高引类型归纳（analyze_brand_groups_top_cited_types，只读数据库）。

原名 analyze_group_cited_articles.py。

定位：先把项目 active Set 的启用 Prompt 按 ``--brand-keywords`` 分成「目标导向
（品牌词）」与「非目标导向」两组，每组聚合窗口内全部引用（source-urls 同口
径），组内去重 URL 按引用数降序取 Top N 篇（默认 20），抓取正文后**每组一次
LLM 调用**：N 篇全文一次性送入，直接产出该组的「类型分布 + 各类型写作特点 +
写法建议」。总调用次数固定为 2 次（每组一次），不做逐篇分析。

上下文长度说明：默认 20 篇 × 单篇正文上限 2 万字符一次性送入，按项目当前
模型（长上下文）约定不做超限处理（调用方确认不会超限）。

与既有脚本的差异：
- analyze_brand_groups_per_domain_top1.py：每信源平台 Top1（平台视角，逐篇分析）；
- analyze_project_global_top_cited.py：项目整体引用数 Top N（全局视角，逐篇+汇总）；
- 本脚本：两组各取组内引用数 Top N，组级单次调用归纳类型（分组视角）。

执行链路全部复用生产实现，不创建 skeleton run/task，不写任何表。真实抓取和
LLM 都可能产生外部费用；默认 2 次 LLM 调用。

用法（必须在 backend/.venv 下运行；DB 与 LLM 配置默认从仓库根 .env 读取，
环境变量可覆盖，数据库连接串 --db 优先级最高）：
      .venv/bin/python scripts/geo_generate/analysis/analyze_brand_groups_top_cited_types.py \\
      [--project-id 196] [--days 30] [--brand-keywords 宋城,千古情] [--top-articles 20]

  # 只列两组候选样本，不抓正文不调 LLM（核对分组与选取结果）：
      .venv/bin/python scripts/geo_generate/analysis/analyze_brand_groups_top_cited_types.py --list-only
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

from dotenv import load_dotenv
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

# scripts/geo_generate/analysis/analyze_brand_groups_top_cited_types.py → backend/ → 仓库根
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
DOMAIN_POOL: int = 10                # 每组物化 Top N 信源域名的池子（组内 Top K 通常落在头部少数域名）
TOP_ARTICLES: int = 20               # 每组组内按引用数取 Top K 篇（即分析对象）
CACHE_TTL_DAYS: int = 7
OUT_PATH = REPO_ROOT / ".tmp" / "多信源综合分析"  # 运行时在目录下按 v1/v2/… 自增版本子目录落盘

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

# ---- 复用同目录脚本的执行链路 ----
# 版本化输出目录工具
from _versioned_output import next_version_dir  # noqa: E402
# 分组基建：analyze_brand_groups_per_domain_top1（Prompt 分组、组内 Stage A 聚合）
from analyze_brand_groups_per_domain_top1 import (  # noqa: E402
    GROUP_BRAND,
    GROUP_LABELS,
    GROUP_NONBRAND,
    load_group_source_groups,
    split_prompt_groups,
)
# 抓取/LLM 基建：analyze_project_global_top_cited（正文缓存、生产抓取器、LLM 客户端）
from analyze_project_global_top_cited import (  # noqa: E402
    AnalysisConfigurationError,
    CitedUrl,
    _build_llm,
    _create_engine,
    _positive_int,
    _project_window_bounds,
    _redact_db_url,
    _render_quoted_texts,
    _safe_filename,
    fetch_missing_bodies,
    load_bodies_from_cache,
)
from app.core.timezone import from_store, now_store, to_store  # noqa: E402
from app.geo_monitoring.services.projects import require_active_project  # noqa: E402

logger = logging.getLogger(__name__)


@dataclass
class GroupCitedCandidate:
    """一篇入选文章：组内引用数排名与正文随执行填充。

    持有 ``cited``（CitedUrl）以兼容复用的缓存/抓取链路（其内部访问
    ``item.cited.normalized_url`` 等）；url/title/引用数等经 property 委托。
    """

    group_key: str
    cited: CitedUrl
    group_rank: int = 0  # 组内引用数排名（选定 Top K 后回填）
    prompt_count: int = 0
    fact_count: int = 0
    domain_rank: int = 0
    domain: str = ""
    site_name: str = ""
    body: str | None = None
    fetch_status: str = "not_attempted"  # cache / fetched / fetch_failed
    fetch_method: str | None = None
    fetch_error: str | None = None

    @property
    def group_label(self) -> str:
        return GROUP_LABELS[self.group_key]

    @property
    def url(self) -> str:
        return self.cited.url

    @property
    def title(self) -> str | None:
        return self.cited.title

    @property
    def citation_count(self) -> int:
        return self.cited.citation_count

    @property
    def ai_platform_counts(self) -> dict:
        return self.cited.ai_platform_counts

    @property
    def quoted_texts(self) -> list:
        return self.cited.quoted_texts


# ---------------------------------------------------------------------------
# 提示词：组级单次调用（N 篇全文 → 类型分布 + 各类型特点 + 写法建议）
# ---------------------------------------------------------------------------

GROUP_ANALYSIS_PROMPT_VERSION = 1

_GROUP_ANALYSIS_SYSTEM_PROMPT = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容策略专家，负责分析「某一分组场景下被 AI 回答实际引用最多的 N 篇文章」，产出该分组的文章类型归纳报告。

# 输入
用户消息包含分组上下文（分组含义、Prompt 数、全量引用规模）与 N 篇文章；每篇含元信息（域名、标题、citation_count、ai_platform_counts、quoted_texts、body_chars）与正文全文。citation_count 是该文章被 AI 回答实际引用的次数；quoted_texts 是 AI 回答中引用该文章的原话片段。

# 产出
一份 Markdown，包含三块：
- 类型分布：用「## 类型分布」开头。归纳这批文章可分为哪些文章类型（如目的地攻略 / 清单盘点 / 测评对比 / 问答科普 / 行程规划 / 游记叙事等，可自拟更贴切的类型名）；每类型列出篇数与占比、一句话类型定义、代表文章（该类型中引用次数最高的 1～2 篇的标题与引用次数）；
- 各类型特点：用「## 各类型特点」开头。按类型逐节（「###」），从四个维度归纳该类型文章的写法特点：
  - 结构组织：章节如何划分、开头如何切入、节内如何展开、结尾怎么收；
  - 语言风格：人称、口吻、情绪浓度，给 2～3 条「可轮换开口」句式示例；
  - 信息要素：该类型必备的信息要素（位置 / 交通 / 预约 / 时长 / 注意事项等）与呈现方式（列表 / 步骤 / 表格等）；
  - 可摘录性：结合 quoted_texts 说明该类型哪些写法让 AI 更容易摘录引用（事实密度、结构化程度、表述确定性等）；
  并指出该类型中高引文章的共同点；
- 写法建议：用「## 写法建议」开头。给内容团队 2～4 条建议：在该分组场景下应优先创作哪些类型、各类型最关键的技巧是什么。

# 归纳原则
- 类型判断与特点归纳以正文内容与组织形式为准，忽略导航、页脚、广告与营销话术；正文可能混有 HTML 标签等非文章内容，归纳时忽略；
- 证据冲突时按 正文 > title > url 取舍；title 可能为空或带站点后缀，不可作为唯一依据；
- 特点归纳必须可复用：用信息类型表达（如「核心体验拆解」），文章中的具体名称（景区、演出、设施、交通线路等）只在有助于理解时以「如××」形式作为示例附在要点末尾，不得写死；
- 禁止在类型定义、特点、建议中要求或示例任何价格/费用/金额（含人均、门票价、打车费、预算数字）；文章有价格时只抽象为档位/区位/方式/是否预约；
- 使用简体中文。

# 输出格式
- 只输出 Markdown 纯文本，不用代码围栏包裹全文。
"""

_GROUP_ANALYSIS_USER_HEADER = """\
请分析以下{group_label}（{prompt_count} 个 Prompt，窗口内全量引用 {fact_count} 条）下按引用数排名 Top {article_count} 的文章。

"""

_GROUP_ANALYSIS_ARTICLE_TEMPLATE = """\
## 第 {group_rank} 篇（引用 {citation_count} 次，{domain}）
- title: {title}
- url: {url}
- ai_platform_counts: {ai_platform_counts}
- body_chars: {body_chars}
- AI 引用片段（quoted_texts）:
{quoted_texts}

### 正文
{body}

"""


def build_group_analysis_system_prompt() -> str:
    return _GROUP_ANALYSIS_SYSTEM_PROMPT.rstrip("\n")


def build_group_analysis_user_prompt(
    candidates: list[GroupCitedCandidate],
) -> str:
    usable = [item for item in candidates if item.body and item.body.strip()]
    first = usable[0]
    parts = [
        _GROUP_ANALYSIS_USER_HEADER.format(
            group_label=first.group_label,
            prompt_count=first.prompt_count,
            fact_count=first.fact_count,
            article_count=len(usable),
        )
    ]
    for item in usable:
        body = (item.body or "").strip()
        parts.append(
            _GROUP_ANALYSIS_ARTICLE_TEMPLATE.format(
                group_rank=item.group_rank,
                citation_count=item.citation_count,
                domain=item.domain,
                title=item.title or "（无标题）",
                url=item.url,
                ai_platform_counts=json.dumps(
                    item.ai_platform_counts or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                body_chars=len(body),
                quoted_texts=_render_quoted_texts(item.quoted_texts or []),
                body=body,
            )
        )
    parts.append("请按系统提示产出该分组的类型归纳报告。")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 选取：组内全量 URL 按引用数取 Top K（无每域名名额截断）
# ---------------------------------------------------------------------------


def select_group_top_cited(
    groups,
    *,
    group_key: str,
    prompt_count: int,
    fact_count: int,
    top_articles: int,
) -> list[GroupCitedCandidate]:
    """摊平组内物化域名的全部 URL，按引用数降序取 Top K。

    groups 来自 load_group_source_groups（域名池 DOMAIN_POOL 内已物化全部
    URL 明细），此处不做每域名 Top M 截断，保证组内排名为准确口径。
    """
    flat: list[GroupCitedCandidate] = []
    for domain_rank, group in enumerate(groups, start=1):
        for cited in group.urls:
            flat.append(
                GroupCitedCandidate(
                    group_key=group_key,
                    cited=cited,
                    prompt_count=prompt_count,
                    fact_count=fact_count,
                    domain_rank=domain_rank,
                    domain=group.normalized_domain,
                    site_name=group.site_name,
                )
            )
    flat.sort(key=lambda item: (-item.citation_count, item.url))
    selected = flat[:top_articles]
    for rank, item in enumerate(selected, start=1):
        item.group_rank = rank
    return selected


def analyze_group(
    candidates: list[GroupCitedCandidate], *, project_id: int
) -> str | None:
    """每组一次 LLM 调用：N 篇全文一次性送入产出组级类型归纳；失败返回 None。"""
    usable = [item for item in candidates if item.body and item.body.strip()]
    if not usable:
        return None
    llm = _build_llm(project_id, operation="analyze_brand_groups_top_cited_types")
    try:
        # 不设 max_tokens：推理模型思考阶段会消耗输出预算（历史教训）。
        return llm.generate_text(
            system_prompt=build_group_analysis_system_prompt(),
            user_prompt=build_group_analysis_user_prompt(candidates),
            temperature=0,
        )
    except Exception as exc:  # noqa: BLE001 — 组级失败隔离，不影响另一组
        logger.error(
            "[分组类型分析] 组级 LLM 失败已隔离 group=%s articles=%s "
            "error_type=%s code=%s message=%s",
            usable[0].group_key,
            len(usable),
            type(exc).__name__,
            getattr(exc, "code", None) or "",
            str(exc)[:200],
        )
        return None


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

_GROUP_ANALYSIS_FIELDS = [
    "group",
    "group_rank",
    "prompt_count",
    "group_fact_count",
    "domain_rank",
    "domain",
    "site_name",
    "url",
    "title",
    "citation_count",
    "fetch_status",
    "fetch_method",
    "fetch_error",
    "body_chars",
    "included_in_analysis",
]


def write_group_outputs(
    out_dir: Path,
    candidates: list[GroupCitedCandidate],
    summaries: dict[str, str],
) -> None:
    contents_dir = out_dir / "contents"
    contents_dir.mkdir(parents=True, exist_ok=True)

    for item in candidates:
        stem = f"{item.group_key}_{item.group_rank:02d}_{_safe_filename(item.domain)}"
        if item.body:
            (contents_dir / f"{stem}.md").write_text(item.body, encoding="utf-8")

    for group_key, markdown in summaries.items():
        path = out_dir / f"{group_key}_summary.md"
        path.write_text(markdown, encoding="utf-8")
        print(f"[输出] 组分析报告：{path}")

    csv_path = out_dir / "analyses.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=_GROUP_ANALYSIS_FIELDS)
        writer.writeheader()
        for item in candidates:
            writer.writerow(
                {
                    "group": item.group_label,
                    "group_rank": item.group_rank,
                    "prompt_count": item.prompt_count,
                    "group_fact_count": item.fact_count,
                    "domain_rank": item.domain_rank,
                    "domain": item.domain,
                    "site_name": item.site_name,
                    "url": item.url,
                    "title": item.title or "",
                    "citation_count": item.citation_count,
                    "fetch_status": item.fetch_status,
                    "fetch_method": item.fetch_method or "",
                    "fetch_error": item.fetch_error or "",
                    "body_chars": len(item.body or ""),
                    "included_in_analysis": bool(
                        item.body and item.body.strip() and group_in_summary(item, summaries)
                    ),
                }
            )
    print(f"[输出] 汇总 CSV：{csv_path}（{len(candidates)} 行）")


def group_in_summary(
    item: GroupCitedCandidate, summaries: dict[str, str]
) -> bool:
    return item.group_key in summaries


def _print_grouped_preview(candidates: list[GroupCitedCandidate]) -> None:
    print(f"\n共 {len(candidates)} 篇入选文章：\n")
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
            title = (item.title or "")[:40]
            print(
                f"  #{item.group_rank:<3}{item.domain:<24}"
                f"{item.citation_count:<6}{title}"
            )
        print()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "按目标导向 / 非目标导向 Prompt 分组，每组组内按引用数取 Top K 篇文章，"
            "每组一次 LLM 调用（N 篇全文一次性送入）归纳文章类型与写作特点"
            "（只读数据库，不写库，固定 2 次 LLM 调用）。"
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
        "--domain-pool",
        type=_positive_int,
        dest="domain_pool",
        default=DOMAIN_POOL,
        help=f"每组物化 Top N 信源域名的池子（默认 {DOMAIN_POOL}）",
    )
    parser.add_argument(
        "--top-articles",
        type=_positive_int,
        dest="top_articles",
        default=TOP_ARTICLES,
        help=f"每组组内按引用数取 Top K 篇分析（默认 {TOP_ARTICLES}）",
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
        f"domain_pool={args.domain_pool} top_articles={args.top_articles}"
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

            candidates: list[GroupCitedCandidate] = []
            for group_key, prompts in prompt_groups.items():
                if not prompts:
                    continue
                groups, fact_total = load_group_source_groups(
                    db,
                    project_id=args.project_id,
                    prompt_ids=[pid for pid, _text in prompts],
                    window_start=window_start,
                    window_end=window_end,
                    top_n=args.domain_pool,
                )
                selected = select_group_top_cited(
                    groups,
                    group_key=group_key,
                    prompt_count=len(prompts),
                    fact_count=fact_total,
                    top_articles=args.top_articles,
                )
                candidates.extend(selected)
                print(
                    f"[信息] {GROUP_LABELS[group_key]}：组内引用 {fact_total} 条，"
                    f"按引用数取 Top {len(selected)} 篇"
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
            logger.error("[分组类型分析] 抓取批次失败 error_type=%s", type(exc).__name__)
            for item in pending:
                item.fetch_status = "fetch_failed"
                item.fetch_error = type(exc).__name__
        fetch_counts: dict[str, int] = {}
        for item in candidates:
            fetch_counts[item.fetch_status] = fetch_counts.get(item.fetch_status, 0) + 1
        print(f"[信息] 正文获取结果：{fetch_counts}")

        summaries: dict[str, str] = {}
        for group_key in (GROUP_BRAND, GROUP_NONBRAND):
            items = [c for c in candidates if c.group_key == group_key]
            usable = sum(1 for c in items if c.body and c.body.strip())
            if not usable:
                print(f"[提示] {GROUP_LABELS[group_key]} 无可用正文，跳过组级分析")
                continue
            total_chars = sum(len(c.body or "") for c in items)
            print(
                f"[信息] {GROUP_LABELS[group_key]}：送入 {usable}/{len(items)} 篇全文"
                f"（合计约 {total_chars} 字符），一次 LLM 调用…"
            )
            markdown = analyze_group(items, project_id=args.project_id)
            if markdown:
                summaries[group_key] = markdown
                print(f"[信息] {GROUP_LABELS[group_key]} 组级分析完成")
            else:
                print(f"[提示] {GROUP_LABELS[group_key]} 组级分析未产出（LLM 调用失败）")

        out_dir = args.out
        if out_dir.suffix.lower() in {".csv", ".json"}:
            out_dir = out_dir.parent
        out_dir = next_version_dir(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        write_group_outputs(out_dir, candidates, summaries)
        _write_summary_json(
            out_dir / "summary.json",
            args=args,
            brand_keywords=brand_keywords,
            candidates=candidates,
            prompt_groups=prompt_groups,
            start_at=start_at,
            end_at=end_at,
            fetch_counts=fetch_counts,
            summaries=summaries,
        )
        print(f"[完成] 结果目录：{out_dir}")
        print(f"[完成] 摘要：{out_dir / 'summary.json'}")
        return 0 if len(summaries) == len(prompt_groups) else 1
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


def _write_summary_json(
    path: Path,
    *,
    args: argparse.Namespace,
    brand_keywords: list[str],
    candidates: list[GroupCitedCandidate],
    prompt_groups: dict,
    start_at: datetime,
    end_at: datetime,
    fetch_counts: dict[str, int],
    summaries: dict[str, str],
) -> None:
    payload = {
        "read_only": True,
        "project_id": args.project_id,
        "window": {"start": start_at.isoformat(), "end": end_at.isoformat(),
                   "days": args.days},
        "brand_keywords": brand_keywords,
        "domain_pool": args.domain_pool,
        "top_articles": args.top_articles,
        "group_analysis_prompt_version": GROUP_ANALYSIS_PROMPT_VERSION,
        "llm_call_mode": "per_group_single_call",
        "groups": {
            GROUP_LABELS[key]: {
                "prompt_count": len(prompts),
                "summary_generated": key in summaries,
                "summary_file": str(path.parent / f"{key}_summary.md")
                if key in summaries
                else None,
            }
            for key, prompts in prompt_groups.items()
        },
        "article_count": len(candidates),
        "fetch_status_counts": fetch_counts,
        "articles": [
            {
                "group": item.group_label,
                "group_rank": item.group_rank,
                "domain": item.domain,
                "url": item.url,
                "citation_count": item.citation_count,
                "body_chars": len(item.body or ""),
                "included_in_analysis": bool(
                    item.body and item.body.strip() and item.group_key in summaries
                ),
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
