#!/usr/bin/env python3
"""按信源域名抓取近 N 天「引用数 Top N」的 URL，调用骨架分类逻辑分类并输出。

只读 + 真实 LLM 调用（付费）。流程：
  1. resolve_source_url_observation_scope + iter_source_citation_url_facts
     拉取指定域名近 N 天引用 URL 事实（含 quoted_text 证据，含 is_citation=false 的正文引用）。
  2. 按规范化 URL 聚合为 CitedUrl（与骨架分析一致口径：引用数、平台分布、最多 5 条引用文本）。
  3. 取引用数 Top --max-urls（默认 150）条，封装为 SourceGroup。
  4. 调用 classify_source_urls（骨架分类逻辑本体）对这批 URL 分类。
  5. 输出 CSV 明细 + 终端按文章类型聚合。

依赖真实 LLM：连接串取环境变量 DB_URL，LLM 凭据取环境变量 LLM_BASE_URL / LLM_API_KEY /
LLM_MODEL（可选 LLM_TIMEOUT_SECONDS），推荐不落库；也可直接修改脚本顶部「脚本配置区」
（仅本地使用，禁止提交真实凭证）。
仅读库，不写库、不改 schema。

用法（在 backend 目录、backend/.venv 下运行；APP_TIMEZONE 已强制为 UTC）：
  DB_URL=postgresql+psycopg2://user:pass@host:5432/dbname \
  LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=qwen3.7-plus \
      .venv/bin/python scripts/query_source_domain_urls.py
  或直接修改脚本顶部「脚本配置区」变量后运行：
  .venv/bin/python scripts/query_source_domain_urls.py
  可选命令行参数（会覆盖脚本配置变量）：
  [--project-id <ID>] [--domain ...] [--days 30] [--max-urls 150] \
  [--batch-size 20] [--db <连接串>] [--out <csv>] [--limit 20] \
  [--list-projects] [--dry-run] [--stats-only]

  --list-projects  仅列出可用 project（id / name）后退出，便于确认 PROJECT_ID。
  --dry-run        只抓取 Top URL 并打印，不调用 LLM（用于先验证取数，避免浪费费用）。
  --stats-only     只统计各批输入 LLM 的字符总数，不调用 LLM、不写 CSV。
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import pathlib
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# 确保 backend/ 在 sys.path，使 `import app` 在任何 cwd 下均可解析。
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# ===================== 脚本配置区（修改后直接运行） =====================
# ⚠️ 安全提醒：本区含生产库连接串与 LLM API Key，禁止提交真实凭证到仓库 / 推送到远端。
#    连接串优先取环境变量 DB_URL，LLM 凭据优先取 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
#    环境变量（推荐，不落库）；未设置时回退为占位符，仅用于 --help / 提示，
#    不会建立真实连接、不会发起付费 LLM 调用。
DB_URL = os.environ.get("DB_URL") or "postgresql+psycopg2://user:pass@host:5432/dbname"

# LLM 配置（用于真实分类调用，付费）
LLM_BASE_URL = os.environ.get("LLM_BASE_URL") or "https://api.openai.com/v1"
LLM_API_KEY = os.environ.get("LLM_API_KEY") or ""
LLM_MODEL = os.environ.get("LLM_MODEL") or "qwen3.7-plus"
LLM_TIMEOUT_SECONDS = 300.0


# 抓取与分类参数
PROJECT_ID = None        # 必填；可先设 LIST_PROJECTS=True 列出可用 project 后回填
DOMAIN = "tw.trip.com"
DAYS = 30
MAX_URLS = 150
BATCH_SIZE = 100
OUT_PATH = Path("../.tmp/classified_urls.csv")
PREVIEW_LIMIT = 20
DRY_RUN = False          # True=只取数不调 LLM，先验证取数
STATS_ONLY = False       # True=只统计各批输入 LLM 的字符总数，不调 LLM、不写 CSV
LIST_PROJECTS = False    # True=只列出可用 project 后退出
# ========================================================================

# 强制约束 + 满足 app.core.database / app.core.config 在 import 时的基本 env 需求。
# 本脚本不写 agent trace，但导入链会触发 get_settings() 校验该目录，故给一个用户可写默认值。
os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.home() / ".cache" / "geo-generate-agent-trace"),
)

# 引用文本聚合口径（与 services/skeleton/citations.py 保持一致）：
# 单条截断到 _QUOTED_TEXT_MAX_LEN，最多保留 _QUOTED_TEXT_MAX_SAMPLES 条；
# 这 N 条即参与分类的引用文本，CSV 原样输出。
# 前缀判重长度：去掉首尾空白后，前 N 字相同视为同一片段的截断版本（保留完整文本最长一份）。
_QUOTED_TEXT_MAX_LEN = 300
_QUOTED_TEXT_MAX_SAMPLES = 5
_QUOTED_TEXT_PREFIX_LEN = 10

# ---- app 依赖（import 前已设 APP_TIMEZONE / DATABASE_URL）----
from app.core.llm_failure_log import (  # noqa: E402
    LLMCallContext,
    LLMFailureSource,
)
from app.geo_generate.article_types import get_skeleton_article_type  # noqa: E402
from app.geo_generate.services.llm import GenerateLlm  # noqa: E402
from app.geo_generate.services.skeleton.citations import (  # noqa: E402
    CitedUrl,
    SourceGroup,
)
from app.geo_generate.services.skeleton.classification import (  # noqa: E402
    build_classification_system_prompt,
    build_classification_user_prompt,
    classify_source_urls,
)
from app.geo_monitoring.services.source_analysis import (  # noqa: E402
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)


def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


def _window_start(shanghai_now: datetime, days: int) -> datetime:
    """近 N 天窗口起点：上海当天 00:00 往前推 (days-1) 天，转 UTC（naive）。"""
    day_start_shanghai = shanghai_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_shanghai = day_start_shanghai - timedelta(days=days - 1)
    # datetime 与数据库上海墙上时间对齐：构造 UTC 时刻，使其上海墙上时间等于 start_shanghai
    return start_shanghai - timedelta(hours=8)


@dataclass
class _UrlAcc:
    """按规范化 URL 聚合引用事实，复刻 citations._UrlAcc 的口径（仅用于脚本内取数）。"""

    normalized_url: str
    url: str | None = None
    title: str | None = None
    citation_count: int = 0
    platform_counts: dict[str, int] = field(default_factory=dict)
    quoted_texts: list[str] = field(default_factory=list)
    _by_prefix: dict[str, int] = field(default_factory=dict)  # 前缀 -> quoted_texts 下标
    _raw_lens: list[int] = field(default_factory=list)  # 与 quoted_texts 平行的完整长度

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
        # 同源判重：前 N 字相同视为同一片段的截断版本，保留完整文本最长的一份。
        # 比长用未截断长度；存储仍截断到 _QUOTED_TEXT_MAX_LEN。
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
            url=self.url or self.normalized_url,
            normalized_url=self.normalized_url,
            title=self.title,
            citation_count=self.citation_count,
            ai_platform_counts=dict(self.platform_counts),
            quoted_texts=list(self.quoted_texts),
        )


def build_cited_urls(facts) -> list[CitedUrl]:
    """按规范化 URL 聚合事实为 CitedUrl，并引用数降序排序。"""
    buckets: dict[str, _UrlAcc] = {}
    for fact in facts:
        acc = buckets.get(fact.normalized_url)
        if acc is None:
            acc = _UrlAcc(normalized_url=fact.normalized_url)
            buckets[fact.normalized_url] = acc
        acc.add(fact)
    urls = [acc.to_cited_url() for acc in buckets.values()]
    urls.sort(key=lambda u: (-u.citation_count, u.normalized_url))
    return urls


def _resolve_llm_settings() -> SimpleNamespace:
    """从脚本配置区构造 LLM 配置（绕过整套 app settings，仅取分类所需字段）。"""
    base_url = (LLM_BASE_URL or "").strip()
    api_key = (LLM_API_KEY or "").strip()
    model = (LLM_MODEL or "").strip()
    if not base_url or not api_key or not model:
        raise SystemExit(
            "[错误] 脚本配置区未填写 LLM 凭证：请设置 LLM_BASE_URL / "
            "LLM_API_KEY / LLM_MODEL（位于文件顶部「脚本配置区」）"
        )
    return SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL=base_url,
        GEO_GENERATE_LLM_API_KEY=api_key,
        GEO_GENERATE_LLM_MODEL=model,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=float(LLM_TIMEOUT_SECONDS),
    )


def list_projects(engine) -> int:
    """列出可用 project（id / project_name），供确认 PROJECT_ID。"""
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
    for pid, name in rows:
        print(f"  {pid}\t{name}")
    return 0


def write_csv(out_path: Path, rows: list[dict]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "信源平台",
                "站点名",
                "URL",
                "标题",
                "article_type_code",
                "article_type_name",
                "引用次数",
                "引用文本",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["domain"],
                    row["site_name"],
                    row["url"],
                    row["title"],
                    row["article_type_code"],
                    row["article_type_name"],
                    row["citation_count"],
                    row["quoted_texts"],
                ]
            )
    print(f"[输出] CSV: {out_path}（{len(rows)} 行）")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按信源域名抓取近 N 天引用数 Top N 的 URL 并调用骨架分类（只读 + 真实 LLM）。"
    )
    parser.add_argument(
        "--project-id", type=int, default=PROJECT_ID,
        help="项目 ID（默认取自脚本配置区 PROJECT_ID；可用 --list-projects 查看）",
    )
    parser.add_argument(
        "--domain", default=DOMAIN,
        help="信源域名（匹配 normalized_domain/domain，默认取脚本配置区 DOMAIN）",
    )
    parser.add_argument(
        "--days", type=int, default=DAYS, help="近 N 个上海自然日（默认取脚本配置区 DAYS）"
    )
    parser.add_argument(
        "--max-urls", type=int, default=MAX_URLS, help="按引用数取 Top N 条 URL 参与分类（默认取脚本配置区 MAX_URLS）"
    )
    parser.add_argument(
        "--batch-size", type=int, default=BATCH_SIZE, help="分类每批 URL 数（默认取脚本配置区 BATCH_SIZE）"
    )
    parser.add_argument(
        "--db", default=DB_URL, help="数据库连接串（默认取脚本配置区 DB_URL）"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_PATH,
        help="CSV 输出路径（默认取脚本配置区 OUT_PATH）",
    )
    parser.add_argument(
        "--limit", type=int, default=PREVIEW_LIMIT, help="终端预览行数（默认取脚本配置区 PREVIEW_LIMIT，0 表示全部）"
    )
    parser.add_argument(
        "--list-projects", action="store_true", default=LIST_PROJECTS, help="仅列出可用 project 后退出"
    )
    parser.add_argument(
        "--dry-run", action="store_true", default=DRY_RUN,
        help="只抓取 Top URL 并打印，不调用 LLM（用于先验证取数）",
    )
    parser.add_argument(
        "--stats-only", action="store_true", default=STATS_ONLY,
        help="只统计各批输入 LLM 的字符总数，不调用 LLM、不写 CSV",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    print(f"[信息] db={_redact_db_url(args.db)} domain={args.domain} days={args.days} "
          f"max_urls={args.max_urls} dry_run={args.dry_run} stats_only={args.stats_only}")

    engine = create_engine(
        args.db, pool_pre_ping=True, connect_args={"connect_timeout": 8}
    )

    if args.list_projects:
        return list_projects(engine)

    if args.project_id is None:
        print("[错误] 未指定 --project-id（可先用 --list-projects 查看可用 project）")
        return 2

    Session = sessionmaker(bind=engine, future=True)
    with Session() as db:
        shanghai_now = db.execute(
            text("SELECT NOW() AT TIME ZONE 'Asia/Shanghai'")
        ).scalar()
        window_start = _window_start(shanghai_now, args.days)
        window_end = shanghai_now - timedelta(hours=8)  # 当前 UTC（naive）

        print(
            f"[信息] 当前上海时间 {shanghai_now:%Y-%m-%d %H:%M}，"
            f"窗口 [{window_start} ~ {window_end}] UTC，project_id={args.project_id}"
        )

        # 解析项目级 ObservationScope（复用骨架分析同口径）
        _project, scope, _data_scope = resolve_source_url_observation_scope(
            db,
            args.project_id,
            run_id=None,
            run_ids=None,
            platform_codes=None,
            prompt_ids=None,
            start_at=window_start,
            end_at=window_end,
        )

        # 拉取该域名引用事实（含 quoted_text 证据）
        facts = list(
            iter_source_citation_url_facts(
                db,
                scope,
                requested_domains=[args.domain],
                include_evidence=True,
            )
        )
        print(f"[信息] {args.domain} 近 {args.days} 天引用事实共 {len(facts)} 条")

        if not facts:
            print("[完成] 该窗口内无引用事实，未产出分类")
            return 0

        cited = build_cited_urls(facts)
        print(f"[信息] 去重后 URL 共 {len(cited)} 条，取引用数 Top {args.max_urls}")
        top = cited[: args.max_urls]

        site_name = ""
        for f in facts:
            s = (f.site_name or "").strip()
            if s:
                site_name = s
                break
        site_name = site_name or args.domain

        if args.dry_run:
            print(f"\n[DRY-RUN] Top {len(top)} URL（不调用 LLM）：\n")
            for u in top[: args.limit] if args.limit else top:
                print(f"  引用{u.citation_count:<6} {u.normalized_url}  quotes={len(u.quoted_texts)}")
            print(f"[DRY-RUN] 共 {len(top)} 条，未调用 LLM")
            return 0

        group = SourceGroup(
            normalized_domain=args.domain,
            site_name=site_name,
            citation_count=sum(u.citation_count for u in top),
            urls=top,
        )

        # 统计每批输入 LLM 的字符总数（复用分类 prompt 拼装逻辑，不额外调用 LLM）
        system_prompt = build_classification_system_prompt()
        sys_len = len(system_prompt)
        total_chars = 0
        for start in range(0, len(top), args.batch_size):
            batch = top[start : start + args.batch_size]
            user_prompt = build_classification_user_prompt(source=group, batch=batch)
            batch_chars = sys_len + len(user_prompt)
            total_chars += batch_chars
            print(
                f"[字符统计] 第{start // args.batch_size + 1}批（{len(batch)} 条 URL）："
                f"system={sys_len} + user={len(user_prompt)} = {batch_chars} 字符"
            )
        print(f"[字符统计] 全部 {len(top)} 条 URL 输入 LLM 字符总数：{total_chars} 字符")

        if args.stats_only:
            print("[完成] 仅统计字符，未调用 LLM、未写 CSV")
            return 0

        # 构造 LLM 客户端（实现 generate_parsed；凭证来自脚本配置区的 LLM_* 变量）
        llm_settings = _resolve_llm_settings()
        failure_context = LLMCallContext.new(
            source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
            operation="classify_source_urls_script",
            project_id=args.project_id,
        )
        llm = GenerateLlm.from_settings(
            llm_settings, failure_context=failure_context, failure_sink=None
        )

        print(
            f"[信息] 调用 classify_source_urls：{len(top)} 条 URL，"
            f"batch_size={args.batch_size}"
        )
        codes = classify_source_urls(llm, source=group, batch_size=args.batch_size)

    # 汇总输出（Session 已关闭，纯内存处理）
    succeeded = 0
    rows: list[dict] = []
    for u in top:
        code = codes.get(u.url)
        if code:
            succeeded += 1
        name = ""
        if code:
            atype = get_skeleton_article_type(code)
            name = atype.name if atype is not None else ""
        rows.append(
            {
                "domain": args.domain,
                "site_name": site_name,
                "url": u.normalized_url,
                "title": u.title or "",
                "article_type_code": code or "",
                "article_type_name": name,
                "citation_count": u.citation_count,
                # 参与分类的引用文本（聚合上限 _QUOTED_TEXT_MAX_SAMPLES 条），
                # 换行分隔，便于 CSV 单元格内查看；与分类 prompt 实际使用一致。
                "quoted_texts": "\n".join(u.quoted_texts),
            }
        )

    type_counts: dict[str, int] = defaultdict(int)
    for row in rows:
        key = row["article_type_code"] or "(未分类/失败)"
        type_counts[key] += 1

    print(
        f"\n[信息] 分类完成：{succeeded}/{len(rows)} 条成功获得 article_type_code\n"
    )
    print("按文章类型聚合：")
    for code, cnt in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        label = code
        if code not in ("(未分类/失败)",):
            atype = get_skeleton_article_type(code)
            if atype is not None:
                label = f"{code} | {atype.name}"
        print(f"  {cnt:<6}{label}")

    preview = rows[: args.limit] if args.limit else rows
    print(f"\n明细预览（前 {len(preview)} 条）：\n")
    print(f"{'类型':<22}{'引用':<8}{'URL'}")
    for row in preview:
        print(f"{(row['article_type_code'] or 'N/A'):<22}{row['citation_count']:<8}{row['url']}")

    write_csv(args.out, rows)
    print("[完成] 分类结果见 CSV")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
