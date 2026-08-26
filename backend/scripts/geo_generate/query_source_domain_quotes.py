#!/usr/bin/env python3
"""按信源域名抓取近 N 天「引用数 Top N」的 URL，展示每个 URL 的 quoted_text 去重明细。

只读、不调用 LLM。流程：
  1. resolve_source_url_observation_scope + iter_source_citation_url_facts
     拉取指定域名近 N 天引用 URL 事实（含 quoted_text 证据）。
  2. 按规范化 URL 聚合，收集每个 URL 的全部非空 quoted_text（raw）与去重后的列表（unique，
     口径与 citations._UrlAcc 一致：strip 后精确去重，但不去重前保留全部条数）。
  3. 取引用数 Top --max-urls 的 URL。
  4. 输出每个 URL：引用数、quoted_text 原始条数 / 去重条数、每条内容（默认截断到
     --quote-len 字符，附完整长度；--full-quote 可显示完整文本）。

用法（在 backend 目录、backend/.venv 下运行）：
  连接串取环境变量 DB_URL（推荐）：
  DB_URL=postgresql+psycopg2://user:pass@host:5432/dbname \
      .venv/bin/python scripts/geo_generate/query_source_domain_quotes.py
  或直接修改脚本顶部「脚本配置区」的 DB_URL 后运行（仅本地使用，禁止提交真实凭证）：
  .venv/bin/python scripts/geo_generate/query_source_domain_quotes.py
  可选参数：
  [--project-id <ID>] [--domain ...] [--days 30] [--max-urls 10] \
  [--db <连接串>] [--quote-len 200] [--full-quote] [--limit 10] [--list-projects]

  --list-projects  仅列出可用 project（id / name）后退出，便于确认 PROJECT_ID。
"""

from __future__ import annotations

import argparse
import logging
import os
import pathlib
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# 确保 backend/ 在 sys.path，使 `import app` 在任何 cwd 下均可解析。
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# ===================== 脚本配置区（修改后直接运行） =====================
# ⚠️ 安全提醒：本区含生产库连接串，禁止提交真实凭证到仓库 / 推送到远端。
#    连接串优先取环境变量 DB_URL（推荐，不落库）；未设置时回退为占位符，
#    仅用于 --help / 提示，不会建立真实连接。
DB_URL = os.environ.get("DB_URL") or "postgresql+psycopg2://USER:PASSWORD@HOST:5432/DBNAME"

# 抓取参数
PROJECT_ID = None        # 必填；可先设 LIST_PROJECTS=True 列出可用 project 后回填
DOMAIN = "tw.trip.com"
DAYS = 30
MAX_URLS = 10
PREVIEW_LIMIT = 10
QUOTE_LEN = 200          # 每条 quoted_text 默认截断展示长度；--full-quote 忽略
FULL_QUOTE = False
LIST_PROJECTS = False    # True=只列出可用 project 后退出
# ========================================================================

# 强制约束 + 满足 app.core.database / app.core.config 在 import 时的基本 env 需求。
# 本脚本只读不写 agent trace，但导入链会触发 get_settings() 校验该目录，故给一个用户可写默认值。
os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(pathlib.Path.home() / ".cache" / "geo-generate-agent-trace"),
)

# ---- app 依赖（import 前已设 APP_TIMEZONE / DATABASE_URL）----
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


# 前缀判重长度：去掉首尾空白后，前 N 个字符相同即判定为重复（保留最长一份）。
_PREFIX_MATCH_LEN = 10


@dataclass
class _UrlQuoteAcc:
    """按规范化 URL 聚合引用事实，收集全部 quoted_text 及两套去重口径。"""

    normalized_url: str
    url: str | None = None
    title: str | None = None
    citation_count: int = 0
    raw_quotes: list[str] = field(default_factory=list)    # 全部非空 quoted_text（strip 后，不去重）
    unique_quotes: list[str] = field(default_factory=list)  # 口径A：strip 后精确去重（与 citations 同口径）
    prefix_quotes: list[str] = field(default_factory=list)  # 口径B：前 N 字判重，同组保留最长一份
    _seen: set[str] = field(default_factory=set)
    _by_prefix: dict[str, int] = field(default_factory=dict)  # 前缀 -> prefix_quotes 中的下标

    def add(self, fact) -> None:
        self.citation_count += 1
        if self.url is None:
            self.url = fact.normalized_url
        title = (fact.title or "").strip() or None
        if self.title is None and title:
            self.title = title
        quote = (fact.quoted_text or "").strip()
        if not quote:
            return
        self.raw_quotes.append(quote)
        # 口径A：精确去重
        if quote not in self._seen:
            self._seen.add(quote)
            self.unique_quotes.append(quote)
        # 口径B：前 N 字判重，同组保留最长（比长用完整文本，不做截断）
        key = quote[:_PREFIX_MATCH_LEN]
        idx = self._by_prefix.get(key)
        if idx is None:
            self._by_prefix[key] = len(self.prefix_quotes)
            self.prefix_quotes.append(quote)
        elif len(quote) > len(self.prefix_quotes[idx]):
            self.prefix_quotes[idx] = quote


def build_url_quote_accs(facts) -> list[_UrlQuoteAcc]:
    """按规范化 URL 聚合事实，并按引用数降序排序。"""
    buckets: dict[str, _UrlQuoteAcc] = {}
    for fact in facts:
        acc = buckets.get(fact.normalized_url)
        if acc is None:
            acc = _UrlQuoteAcc(normalized_url=fact.normalized_url)
            buckets[fact.normalized_url] = acc
        acc.add(fact)
    accs = list(buckets.values())
    accs.sort(key=lambda a: (-a.citation_count, a.normalized_url))
    return accs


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


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按信源域名抓取近 N 天引用数 Top N 的 URL 并展示 quoted_text 去重明细（只读）。"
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
        "--max-urls", type=int, default=MAX_URLS, help="按引用数取 Top N 条 URL 展示（默认取脚本配置区 MAX_URLS）"
    )
    parser.add_argument(
        "--db", default=DB_URL, help="数据库连接串（默认取脚本配置区 DB_URL）"
    )
    parser.add_argument(
        "--quote-len", type=int, default=QUOTE_LEN, help="每条 quoted_text 默认截断展示长度（默认取脚本配置区 QUOTE_LEN）"
    )
    parser.add_argument(
        "--full-quote", action="store_true", default=FULL_QUOTE, help="显示完整 quoted_text（忽略 --quote-len）"
    )
    parser.add_argument(
        "--limit", type=int, default=PREVIEW_LIMIT, help="最多展示前 N 个 URL 的明细（默认取脚本配置区 PREVIEW_LIMIT，0 表示全部）"
    )
    parser.add_argument(
        "--list-projects", action="store_true", default=LIST_PROJECTS, help="仅列出可用 project 后退出"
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
          f"max_urls={args.max_urls}")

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
            print("[完成] 该窗口内无引用事实")
            return 0

        accs = build_url_quote_accs(facts)
        print(f"[信息] 去重后 URL 共 {len(accs)} 条，取引用数 Top {args.max_urls}")
        top = accs[: args.max_urls]

        shown = top[: args.limit] if args.limit else top
        total_raw = sum(len(a.raw_quotes) for a in top)
        total_unique = sum(len(a.unique_quotes) for a in top)
        total_prefix = sum(len(a.prefix_quotes) for a in top)
        print(
            f"\nTop {len(top)} URL 的 quoted_text 汇总：原始 {total_raw} 条\n"
            f"  口径A 精确去重：{total_unique} 条（去重率 {(1 - total_unique / total_raw) * 100:.1f}%）\n"
            f"  口径B 前{_PREFIX_MATCH_LEN}字判重取最长：{total_prefix} 条"
            f"（去重率 {(1 - total_prefix / total_raw) * 100:.1f}%）"
        )

        for i, acc in enumerate(shown, 1):
            print(f"\n=== #{i} 引用{acc.citation_count} 原始quotes={len(acc.raw_quotes)} "
                  f"精确去重={len(acc.unique_quotes)} 前缀去重={len(acc.prefix_quotes)} ===")
            print(f"  url:   {acc.normalized_url}")
            if acc.title:
                print(f"  title: {acc.title}")
            if not acc.prefix_quotes:
                print("  quoted_text: (none)")
                continue
            for j, quote in enumerate(acc.prefix_quotes, 1):
                display = quote if args.full_quote else quote[: args.quote_len]
                suffix = "" if args.full_quote or len(quote) <= args.quote_len else "…"
                print(f"  [{j}] ({len(quote)}字) {display}{suffix}")

    print("\n[完成]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
