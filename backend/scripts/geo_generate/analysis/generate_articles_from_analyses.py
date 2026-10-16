#!/usr/bin/env python3
"""基于信源最优文章分析报告生成仿写文章的脚本（只读数据库，不写库）。

定位：analyze_brand_groups_per_domain_top1.py 的下游——该脚本对每个 Top 信源平台的最优
被引文章产出了一份深度分析报告（结构组织 / 写法特征 / AI 引用价值 / 可借鉴
启示），本脚本以这些报告为写法参考，为指定主题（项目目标品牌或 --subject）
逐报告生成一篇借鉴其写法的原创文章。

为什么不复用 run_article_agent 完整链路：完整链路依赖文章表、骨架表与
agentic RAG 知识库服务，目标库未执行 geo_generate 迁移时不可用；本脚本走
轻量通道（GenerateLlm 单次调用），提示词硬约束对齐生产文章生成口径
（事实须有依据不得编造、禁价格金额、禁避雷负面栏目）。

执行链路：
1. 扫描分析目录（默认为分析脚本的输出 analyses/）；
2. 确定写作主题：--subject 显式指定（免连库）＞ 连库读项目 + 目标品牌；
3. 每份分析报告一次 generate_text 调用，静态 system + 动态 user；
4. 落盘 articles/*.md + articles.csv + summary.json。

真实 LLM 调用会产生外部费用；报告数量即调用次数（默认全部报告各一篇）。

用法（必须在 backend/.venv 下运行；DB 与 LLM 配置默认从仓库根 .env 读取，
环境变量可覆盖；分析报告默认自动取上游结果目录下最新 vN 版本的 analyses/，
本脚本输出写入该结果目录下自增的 vN 版本子目录）：
  # 主题取项目目标品牌（需连库）：
      .venv/bin/python scripts/geo_generate/analysis/generate_articles_from_analyses.py

  # 显式指定主题（免连库，直接从分析报告生成）：
      .venv/bin/python scripts/geo_generate/analysis/generate_articles_from_analyses.py \\
      --subject "杭州宋城景区游玩体验" --only 1
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

# scripts/geo_generate/analysis/generate_articles_from_analyses.py → backend/ → 仓库根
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

PROJECT_ID: int = 196          # 项目 ID（用于读项目与目标品牌作为写作主题）
SUBJECT: str | None = None     # 显式写作主题；设置后免连库
# 上游分析结果目录：--analyses-dir 未显式指定时自动取其下最新 vN 版本的 analyses/
OUT_PATH = REPO_ROOT / ".tmp" / "单信源单兵王分析"
ONLY: str | None = None        # 只生成指定报告（序号如 "1" 或域名如 "tw.trip.com"）
# ========================================================================

# app.core.config 在 import 时会校验这些基础环境；生成脚本本身不写 agent trace。
os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.home() / ".cache" / "geo-generate-agent-trace"),
)

# ---- app 依赖（import 前已设 APP_TIMEZONE / DATABASE_URL）----
# 同目录公共模块：版本化输出目录工具
from _versioned_output import latest_version_dir, next_version_dir  # noqa: E402
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.geo_generate.services.llm import (  # noqa: E402
    GenerateLlm,
    GenerateLlmNotConfiguredError,
)
from app.geo_monitoring.repositories import brands as brand_repo  # noqa: E402
from app.geo_monitoring.services.projects import require_active_project  # noqa: E402

logger = logging.getLogger(__name__)


class GenerationConfigurationError(RuntimeError):
    """脚本参数、数据库或外部依赖配置无效。"""


@dataclass
class AnalysisReport:
    """一份分析报告：文件名解析出序号与域名，正文即写法参考。"""

    index: int
    domain: str
    path: Path
    markdown: str = ""

    @property
    def stem(self) -> str:
        return self.path.stem

    @property
    def label(self) -> str:
        return f"#{self.index} {self.domain}"


@dataclass
class ArticleResult:
    """一篇生成结果，随执行填充。"""

    report: AnalysisReport
    subject: str
    status: str = "pending"  # succeeded / llm_failed
    error: str | None = None
    article_markdown: str | None = None
    model_name: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 提示词（静态 system + 动态 user；硬约束对齐生产文章生成口径）
# ---------------------------------------------------------------------------

GENERATION_PROMPT_VERSION = 2

_GENERATION_SYSTEM_PROMPT = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容创作者，负责依据「某信源平台被 AI 引用最多文章的深度分析报告」，为指定主题写一篇借鉴其写法的原创文章。

# 输入
用户消息包含：写作主题（品牌与简介，或显式主题描述），以及一份骨架报告全文——报告为该信源平台最优被引文章归纳了可复用的骨架（标题模式、写法参数：组织·语感·高频词·篇幅、正文结构：章节与要点），并附 AI 引用价值分析。

# 写作要求
1. 借鉴的是「写法」而不是「内容」：正文结构按报告「正文结构」块的章节模式与要点展开（章节标题用其信息类型表达，要点约束照做但换成本主题的事实）；标题遵循报告的「标题模式」；写法参数（组织、语感、高频词、篇幅）均参考报告归纳；具体对象、事实、经历属于原文章，禁止照抄或改写原文内容；
2. 文章必须完整成稿：首行为「# 标题」，正文各章节用「##」组织，直接可发布，不写任何元说明（如「本文借鉴了…」）；
3. 标题遵循报告归纳的标题模式但不得照抄原标题；若采用反差句式，反差对象与推荐主体必须可同时成立。

# 内容硬约束（优先级高于写法参考）
- 品牌与主题相关的具体事实（设施、演出、活动、交通等）在主题简介中无依据时，写通用写法（如「建议提前确认开放时间」），不得编造具体名称、数据或经历；
- 不得包含任何价格、费用或金额信息（含人均、门票、餐饮价格等），需要表达性价比时用档位 / 区位 / 方式 / 是否预约等抽象表达；
- 禁止「避雷清单」「踩坑」「优缺点对比」等负面栏目或话术；允许中性的适用场景、使用条件或注意事项，但不得写成负面评价；
- 使用简体中文。

# 输出格式
- 只输出 Markdown 文章全文（首行 # 标题），不用代码围栏包裹。
"""

_GENERATION_USER_PROMPT_TEMPLATE = """\
请依据以下分析报告，为指定主题写一篇借鉴其写法的原创文章。

## 写作主题
{subject_block}

## 写法参考：信源平台「{domain}」最优被引文章的分析报告
（报告序号 #{index}，下文为报告全文）

{analysis_markdown}

请按系统提示的写作要求与内容硬约束，输出一篇完整的 Markdown 文章。"""

_SUBJECT_BRAND_TEMPLATE = """\
- 品牌：{brand_name}
- 品牌简介：{brand_description}"""

_SUBJECT_PLAIN_TEMPLATE = """\
- 主题：{subject}"""


def build_generation_system_prompt() -> str:
    return _GENERATION_SYSTEM_PROMPT.rstrip("\n")


def build_generation_user_prompt(item: ArticleResult) -> str:
    extra = item.extra
    if extra.get("brand_name"):
        subject_block = _SUBJECT_BRAND_TEMPLATE.format(
            brand_name=extra["brand_name"],
            brand_description=extra.get("brand_description") or "（无简介）",
        )
    else:
        subject_block = _SUBJECT_PLAIN_TEMPLATE.format(subject=item.subject)
    return _GENERATION_USER_PROMPT_TEMPLATE.format(
        subject_block=subject_block,
        domain=item.report.domain,
        index=item.report.index,
        analysis_markdown=item.report.markdown.strip(),
    )


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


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


def load_analysis_reports(
    analyses_dir: Path, *, only: str | None = None
) -> list[AnalysisReport]:
    """扫描分析目录的报告；``only`` 按序号、组前缀或域名过滤。

    支持 ``NN_domain.md`` 与 ``{brand|nonbrand}_NN_domain.md`` 两种命名。
    """
    if not analyses_dir.is_dir():
        raise GenerationConfigurationError(
            f"分析目录不存在：{analyses_dir}（请先运行 analyze_brand_groups_per_domain_top1.py）"
        )
    reports: list[AnalysisReport] = []
    for path in sorted(analyses_dir.glob("*.md")):
        match = re.match(
            r"^(?:(?P<group>brand|nonbrand)_)?(?P<index>\d{2,})_(?P<domain>.+)$",
            path.stem,
        )
        if match is None:
            continue
        try:
            markdown = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise GenerationConfigurationError(f"无法读取分析报告 {path}: {exc}") from exc
        if not markdown.strip():
            continue
        reports.append(
            AnalysisReport(
                index=int(match.group("index")),
                domain=match.group("domain"),
                path=path,
                markdown=markdown,
            )
        )
    if not reports:
        raise GenerationConfigurationError(
            f"分析目录中没有可用的分析报告（NN_domain.md 或 group_NN_domain.md）："
            f"{analyses_dir}"
        )
    if only:
        wanted = only.strip()
        filtered = [
            report
            for report in reports
            if wanted in (str(report.index), report.domain, report.path.stem)
        ]
        if not filtered:
            available = ", ".join(report.label for report in reports)
            raise GenerationConfigurationError(
                f"--only {only} 没有匹配的报告；可用：{available}"
            )
        reports = filtered
    return reports


def resolve_subject(
    *, subject_arg: str | None, db_url: str, project_id: int
) -> tuple[str, dict[str, Any]]:
    """解析写作主题：显式 --subject 优先，否则连库读项目与目标品牌。

    返回 ``(subject, extra)``；extra 含 brand_name / brand_description 时
    user prompt 走品牌模板。
    """
    if subject_arg and subject_arg.strip():
        return subject_arg.strip(), {}

    engine = create_engine(
        db_url, pool_pre_ping=True, connect_args={"connect_timeout": 8}
    )
    try:
        Session = sessionmaker(bind=engine, future=True)
        with Session() as db:
            project = require_active_project(db, project_id)
            brand_id = brand_repo.find_target_brand_id(db, project_id)
            brand = brand_repo.get_by_id(db, brand_id) if brand_id else None
            if brand is not None and (brand.brand_name or "").strip():
                extra = {
                    "brand_name": brand.brand_name.strip(),
                    "brand_description": (brand.description or "").strip(),
                }
                return project.project_name, extra
            return project.project_name, {}
    finally:
        engine.dispose()


def _build_llm(project_id: int) -> GenerateLlm:
    try:
        config = get_settings()
    except Exception as exc:  # noqa: BLE001 — 配置解析失败统一转为 CLI 配置错误
        raise GenerationConfigurationError(
            "项目配置无效，请检查 GEO_GENERATE_LLM_* 和相关环境变量"
        ) from exc
    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL=config.GEO_GENERATE_LLM_BASE_URL,
        GEO_GENERATE_LLM_API_KEY=config.GEO_GENERATE_LLM_API_KEY,
        GEO_GENERATE_LLM_MODEL=config.GEO_GENERATE_LLM_MODEL,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=config.GEO_GENERATE_LLM_TIMEOUT_SECONDS,
    )
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
        operation="generate_article_from_analysis",
        biz_type="top_source_article_generation",
        biz_id=str(project_id),
        project_id=project_id,
    )
    try:
        return GenerateLlm.from_settings(
            settings, failure_context=context, failure_sink=None
        )
    except GenerateLlmNotConfiguredError as exc:
        raise GenerationConfigurationError(
            "未配置 GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
            "GEO_GENERATE_LLM_MODEL"
        ) from exc


def generate_articles(
    results: list[ArticleResult], *, project_id: int
) -> None:
    """逐报告调用 LLM 生成文章；单篇失败隔离，不影响其他报告。"""
    if not results:
        return
    llm = _build_llm(project_id)
    system_prompt = build_generation_system_prompt()
    for item in results:
        user_prompt = build_generation_user_prompt(item)
        try:
            # 不设 max_tokens：推理模型思考阶段会消耗输出预算（历史教训）。
            item.article_markdown = llm.generate_text(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )
            item.status = "succeeded"
            item.model_name = getattr(llm, "model", None)
        except Exception as exc:  # noqa: BLE001 — 单篇失败隔离
            logger.error(
                "[文章生成] 单篇 LLM 失败已隔离 report=%s error_type=%s",
                item.report.label,
                type(exc).__name__,
            )
            item.status = "llm_failed"
            item.error = type(exc).__name__


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

_ARTICLE_FIELDS = [
    "index",
    "domain",
    "analysis_file",
    "subject",
    "status",
    "error",
    "article_chars",
    "model_name",
    "article_file",
]


def _article_row(item: ArticleResult) -> dict[str, Any]:
    return {
        "index": item.report.index,
        "domain": item.report.domain,
        "analysis_file": str(item.report.path),
        "subject": item.subject,
        "status": item.status,
        "error": item.error or "",
        "article_chars": len(item.article_markdown or ""),
        "model_name": item.model_name or "",
        "article_file": "",
    }


def write_outputs(out_dir: Path, results: list[ArticleResult]) -> None:
    articles_dir = out_dir / "articles"
    articles_dir.mkdir(parents=True, exist_ok=True)
    for item in results:
        if item.article_markdown:
            path = articles_dir / f"{item.report.stem}.md"
            path.write_text(item.article_markdown, encoding="utf-8")
    csv_path = out_dir / "articles.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=_ARTICLE_FIELDS)
        writer.writeheader()
        rows = [_article_row(item) for item in results]
        writer.writerows(rows)
    print(f"[输出] 汇总 CSV：{csv_path}（{len(results)} 行）")


def _write_summary(path: Path, results: list[ArticleResult], *, args: argparse.Namespace) -> None:
    status_counts: dict[str, int] = {}
    for item in results:
        status_counts[item.status] = status_counts.get(item.status, 0) + 1
    payload = {
        "read_only": True,
        "project_id": args.project_id,
        "subject": results[0].subject if results else None,
        "subject_source": "explicit" if (args.subject or "").strip() else "database",
        "analyses_dir": str(args.analyses_dir),
        "only": args.only or None,
        "prompt_version": GENERATION_PROMPT_VERSION,
        "report_count": len(results),
        "status_counts": status_counts,
        "articles": [
            {
                "index": item.report.index,
                "domain": item.report.domain,
                "status": item.status,
                "article_file": str(path.parent / "articles" / f"{item.report.stem}.md")
                if item.article_markdown
                else None,
            }
            for item in results
        ],
        "generated_at": _now_iso(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def _now_iso() -> str:
    from app.core.timezone import now_store

    return now_store().isoformat()


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "以信源最优文章分析报告为写法参考，为指定主题（项目目标品牌或 --subject）"
            "逐报告生成仿写文章（只读数据库，不写库）。"
        )
    )
    parser.add_argument(
        "--subject",
        default=SUBJECT,
        help=(
            "显式写作主题；设置后免连库（默认从项目目标品牌读取，"
            "当前默认见脚本配置区 SUBJECT）"
        ),
    )
    parser.add_argument(
        "--project-id",
        type=int,
        default=PROJECT_ID,
        help=f"项目 ID，未指定 --subject 时读取项目与目标品牌（默认 {PROJECT_ID}）",
    )
    parser.add_argument(
        "--analyses-dir",
        type=Path,
        default=None,
        help=(
            "分析报告目录（默认自动取上游结果目录下最新 vN 版本的 analyses/，"
            f"即 {OUT_PATH} / vN / analyses；无版本目录时回落顶层 analyses/）"
        ),
    )
    parser.add_argument(
        "--only",
        default=ONLY,
        help="只生成指定报告：序号（如 1）或域名（如 tw.trip.com）；默认全部",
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
        help=(
            f"本地结果目录（默认 {OUT_PATH}，文章写入其下自增的 vN 版本子目录"
            "的 articles/）"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if args.analyses_dir is None:
        latest = latest_version_dir(OUT_PATH)
        args.analyses_dir = (latest or OUT_PATH) / "analyses"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    needs_db = not (args.subject or "").strip()
    if needs_db and args.db == _DEFAULT_DB_URL:
        print(
            "[错误] 未配置数据库连接串（读取项目主题需要连库），"
            "请配置仓库根 .env、设置 DB_URL / DATABASE_URL、传入 --db，或改用 --subject",
            file=sys.stderr,
        )
        return 2

    try:
        reports = load_analysis_reports(args.analyses_dir, only=args.only)
    except GenerationConfigurationError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2

    subject_line = (args.subject or "").strip()
    if subject_line:
        print(f"[信息] 主题来源=显式 --subject：{subject_line}")
        subject, extra = subject_line, {}
    else:
        db_display = _redact_db_url(args.db)
        print(
            f"[信息] 主题来源=数据库 db={db_display} project_id={args.project_id}"
        )
        try:
            subject, extra = resolve_subject(
                subject_arg=args.subject, db_url=args.db, project_id=args.project_id
            )
        except SQLAlchemyError as exc:
            orig = getattr(exc, "orig", None)
            detail = f"{type(orig).__name__}: {orig}" if orig is not None else str(exc)
            print(f"[错误] 数据库操作失败：{detail[:300]}", file=sys.stderr)
            return 2
        brand_name = extra.get("brand_name") or "（项目无目标品牌，使用项目名）"
        print(f"[信息] 写作主题：项目「{subject}」品牌「{brand_name}」")

    results = [
        ArticleResult(report=report, subject=subject, extra=dict(extra))
        for report in reports
    ]
    print(f"[信息] 分析报告 {len(results)} 份：")
    for item in results:
        print(f"  {item.report.label}（{len(item.report.markdown)} 字符）")
    print()

    try:
        generate_articles(results, project_id=args.project_id)
    except GenerationConfigurationError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    status_counts: dict[str, int] = {}
    for item in results:
        status_counts[item.status] = status_counts.get(item.status, 0) + 1
    print(f"[信息] LLM 生成结果：{status_counts}")

    out_dir = next_version_dir(args.out)
    write_outputs(out_dir, results)
    _write_summary(out_dir / "generation_summary.json", results, args=args)
    print(f"[完成] 文章目录：{out_dir / 'articles'}")
    print(f"[完成] 摘要：{out_dir / 'generation_summary.json'}")
    failed = sum(1 for item in results if item.status != "succeeded")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
