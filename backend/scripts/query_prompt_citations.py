#!/usr/bin/env python3
"""按 Prompt 维度查询项目引用文章（只读，不写库）。

对项目下每个启用 Prompt，输出 Top N 信源域名 × 每域名 Top N URL（默认 5 × 5）。
口径与 ``GET /projects/{id}/source-analysis/source-urls`` 一致：Prompt 过滤通过
``ObservationScope.prompt_ids`` 注入（``Observation.prompt_id`` 级联过滤），
URL 聚合与域名/URL 两级 Top N 复用 ``query_project_citations`` 既有实现。

Prompt 范围默认取当前 active Prompt Set 的启用 Prompt；``--all-prompts`` 放宽为
项目下全部未删除 Prompt Set 的启用 Prompt（兼容换版本后查历史观测数据）。

连接串通过环境变量 ``DB_URL`` 或 ``DATABASE_URL`` 传入；也可用 ``--db`` 覆盖。
URL 含 ``?options=-csearch_path=...`` 等查询参数时必须整体加引号（zsh 会把 ``?``
当 glob 展开导致 no matches found）。

用法（必须在 backend/.venv 下运行）：
  DB_URL='postgresql+psycopg2://user:pass@host:5432/dbname?options=-csearch_path%3Dmyschema' \\
      APP_TIMEZONE=UTC .venv/bin/python scripts/query_prompt_citations.py \\
      [--project-id 196] [--days 30] [--out <repo>/.tmp/prompt_citations.csv]

  # 只查单个 Prompt：
  .venv/bin/python scripts/query_prompt_citations.py --project-id 196 --prompt-id 12

  # 显式时间边界（项目本地时区 naive 墙钟，与接口一致）：
  .venv/bin/python scripts/query_prompt_citations.py \\
      --project-id 196 --start-at 2026-07-01T00:00:00 --end-at 2026-08-27T23:59:59
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

# scripts/query_prompt_citations.py → backend/ → 仓库根
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = _BACKEND_ROOT.parent
DEFAULT_OUT = REPO_ROOT / ".tmp" / "prompt_citations.csv"

if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# 复用同目录脚本的连接串解析与窗口/聚合口径（其模块级副作用均为幂等 setdefault）
from query_project_citations import (  # noqa: E402
    DB_URL as _ENV_DB_URL,
    _DEFAULT_DB_URL,
    _aggregate_source_url_facts,
    _parse_local_bound,
    _project_window_bounds,
    _query_latest_collected_at,
    _redact_db_url,
    _rows_top_domains_urls,
)
from query_project_citations import CitationRow  # noqa: E402

from app.core.timezone import from_store, now_store, to_store  # noqa: E402
from app.geo_monitoring.models import Prompt, PromptSet  # noqa: E402
from app.geo_monitoring.services.projects import require_active_project  # noqa: E402
from app.geo_monitoring.services.source_analysis import (  # noqa: E402
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PromptMeta:
    id: int
    prompt_code: str
    prompt_text: str
    set_version: str
    set_status: str


@dataclass
class PromptCitationBlock:
    prompt: PromptMeta
    rows: list[CitationRow]


def load_prompt_metas(
    db,
    *,
    project_id: int,
    all_sets: bool,
    prompt_id: int | None = None,
) -> list[PromptMeta]:
    """加载项目下待统计的 Prompt：默认 active Set，可选全部未删除 Set。"""
    conditions = [
        PromptSet.project_id == project_id,
        PromptSet.is_deleted.is_(False),
        Prompt.is_deleted.is_(False),
        Prompt.enabled.is_(True),
    ]
    if not all_sets:
        conditions.append(PromptSet.status == "active")
    if prompt_id is not None:
        conditions.append(Prompt.id == prompt_id)
    rows = db.execute(
        select(
            Prompt.id,
            Prompt.prompt_code,
            Prompt.prompt_text,
            PromptSet.version_no,
            PromptSet.status.label("set_status"),
        )
        .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
        .where(*conditions)
        .order_by(PromptSet.id, Prompt.sort_order, Prompt.id)
    ).all()
    return [
        PromptMeta(
            id=row.id,
            prompt_code=row.prompt_code,
            prompt_text=row.prompt_text,
            set_version=row.version_no,
            set_status=row.set_status,
        )
        for row in rows
    ]


def query_rows_for_prompt(
    db,
    *,
    project_id: int,
    prompt: PromptMeta,
    start_at: datetime,
    end_at: datetime,
    top_domains: int,
    top_urls_per_domain: int,
) -> list[CitationRow]:
    """单个 Prompt 的 Top N 域名 × 每域名 Top N URL（source-urls 同口径）。"""
    _project, scope, _data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=[prompt.id],
        start_at=to_store(start_at),
        end_at=to_store(end_at),
    )
    # 先物化：_aggregate_source_url_facts 会遍历两次（取 citation_ids 后再聚合）
    facts = list(iter_source_citation_url_facts(db, scope))
    url_rows = _aggregate_source_url_facts(db, facts)
    return _rows_top_domains_urls(
        url_rows,
        top_domains=top_domains,
        top_urls_per_domain=top_urls_per_domain,
    )


def write_csv(out_path: Path, blocks: list[PromptCitationBlock]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "Prompt ID",
                "Prompt 编码",
                "Prompt Set 版本",
                "Prompt 内容",
                "域名排名",
                "域名引用总数",
                "URL排名",
                "信源平台",
                "域名",
                "标题",
                "URL",
                "引用次数",
                "出现采集平台",
                "首次引用时间",
                "最后引用时间",
            ]
        )
        for block in blocks:
            for row in block.rows:
                platforms = ", ".join(row.platforms or [])
                writer.writerow(
                    [
                        block.prompt.id,
                        block.prompt.prompt_code,
                        block.prompt.set_version,
                        block.prompt.prompt_text,
                        row.domain_rank or "",
                        row.domain_citation_count
                        if row.domain_citation_count is not None
                        else "",
                        row.url_rank or "",
                        row.site_name or "",
                        row.domain or "",
                        row.title or "",
                        row.url or "",
                        row.citation_count,
                        platforms,
                        row.first_cited_at,
                        row.last_cited_at,
                    ]
                )
    total = sum(len(block.rows) for block in blocks)
    print(f"[输出] CSV: {out_path}（{len(blocks)} 个 Prompt、{total} 行）")


def preview(blocks: list[PromptCitationBlock], *, limit: int) -> None:
    total = sum(len(block.rows) for block in blocks)
    print(f"\n共 {len(blocks)} 个 Prompt、{total} 条 URL：\n")
    shown = 0
    for block in blocks:
        text = block.prompt.prompt_text.replace("\n", " ")
        head = (
            f"[P{block.prompt.id}] ({block.prompt.prompt_code}, "
            f"{block.prompt.set_version}) {text[:60]}"
        )
        if not block.rows:
            print(f"{head} —— 窗口内无引用数据")
            continue
        domains = {
            row.domain: row.domain_citation_count
            for row in block.rows
            if row.domain
        }
        summary = "、".join(
            f"{domain}({count}次)" for domain, count in domains.items()
        )
        print(f"{head}\n      命中 {len(block.rows)} 条 URL：{summary}")
        for row in block.rows:
            if limit and shown >= limit:
                print("      …（预览截断，完整明细见 CSV）")
                return
            title = (row.title or "")[:40]
            print(
                f"      域#{row.domain_rank or ''}-URL#{row.url_rank or ''} "
                f"[{row.citation_count}次] {(row.site_name or '')} | {title}"
            )
            shown += 1


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "按 Prompt 维度查询项目引用文章（只读）：每个 Prompt 下"
            " Top N 信源域名 × 每域名 Top N URL，口径同 source-urls 接口。"
        )
    )
    parser.add_argument("--project-id", type=int, default=196, help="项目 ID（默认 196）")
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="近 N 个项目本地自然日（默认 7；与接口窗口算法一致）",
    )
    parser.add_argument(
        "--start-at",
        dest="start_at",
        default=None,
        help="显式窗口起点（项目本地 naive ISO，与接口 start_at 一致）",
    )
    parser.add_argument(
        "--end-at",
        dest="end_at",
        default=None,
        help="显式窗口终点（项目本地 naive ISO，与接口 end_at 一致）",
    )
    parser.add_argument(
        "--prompt-id",
        dest="prompt_id",
        type=int,
        default=None,
        help="只统计指定 Prompt ID（默认统计全部启用 Prompt）",
    )
    parser.add_argument(
        "--all-prompts",
        action="store_true",
        help="放宽为项目下全部未删除 Prompt Set 的启用 Prompt（默认仅 active Set）",
    )
    parser.add_argument(
        "--top-domains",
        type=int,
        default=5,
        help="每个 Prompt 的 Top N 信源域名（默认 5）",
    )
    parser.add_argument(
        "--top-urls",
        type=int,
        default=5,
        dest="top_urls_per_domain",
        help="每个域名 Top N URL（默认 5）",
    )
    parser.add_argument(
        "--db",
        default=_ENV_DB_URL,
        help="数据库连接串（默认取 DB_URL / DATABASE_URL 环境变量）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"CSV 输出路径（默认 {DEFAULT_OUT}）",
    )
    parser.add_argument(
        "--limit", type=int, default=40, help="终端预览 URL 行数（默认 40，0 表示全部）"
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
        raise SystemExit(
            "[错误] 未配置数据库连接串，请设置 DB_URL / DATABASE_URL 或传入 --db"
        )
    print(
        f"[信息] db={_redact_db_url(args.db)} project_id={args.project_id} "
        f"days={args.days} top_domains={args.top_domains} "
        f"top_urls={args.top_urls_per_domain}"
        + (f" prompt_id={args.prompt_id}" if args.prompt_id else "")
        + (" all_prompts" if args.all_prompts else "")
    )

    engine = create_engine(
        args.db, pool_pre_ping=True, connect_args={"connect_timeout": 8}
    )
    Session = sessionmaker(bind=engine, future=True)
    try:
        with Session() as db:
            project = require_active_project(db, args.project_id)
            zone = ZoneInfo(project.timezone)
            local_now = from_store(now_store()).astimezone(zone)
            if args.start_at is not None and args.end_at is not None:
                start_at = _parse_local_bound(args.start_at, project.timezone)
                end_at = _parse_local_bound(args.end_at, project.timezone)
            elif args.start_at is not None or args.end_at is not None:
                raise SystemExit("[错误] --start-at 与 --end-at 须同时指定")
            else:
                start_at, end_at = _project_window_bounds(
                    project.timezone, args.days, now=local_now
                )

            prompts = load_prompt_metas(
                db,
                project_id=args.project_id,
                all_sets=args.all_prompts,
                prompt_id=args.prompt_id,
            )
            if not prompts:
                print("[提示] 项目下没有符合条件的启用 Prompt")
                return 0

            print(
                f"[信息] 项目 {project.id}「{project.project_name}」"
                f"时区={project.timezone}，当前本地 {local_now:%Y-%m-%d %H:%M}"
            )
            print(
                f"[信息] 窗口: {start_at.isoformat()} ~ {end_at.isoformat()}（项目本地），"
                f"待统计 Prompt {len(prompts)} 个"
            )

            blocks: list[PromptCitationBlock] = []
            for prompt in prompts:
                rows = query_rows_for_prompt(
                    db,
                    project_id=args.project_id,
                    prompt=prompt,
                    start_at=start_at,
                    end_at=end_at,
                    top_domains=args.top_domains,
                    top_urls_per_domain=args.top_urls_per_domain,
                )
                blocks.append(PromptCitationBlock(prompt=prompt, rows=rows))

            if all(len(block.rows) == 0 for block in blocks):
                latest = _query_latest_collected_at(
                    args.db, project_id=args.project_id
                )
                if latest is not None:
                    gap_days = (local_now - latest.astimezone(zone)).days
                    print(
                        f"[提示] 所有 Prompt 窗口内均无引用数据；项目最近采集于 "
                        f"{latest:%Y-%m-%d %H:%M}，距今 {gap_days} 天，可尝试 --days {gap_days + 1}"
                    )
                else:
                    print("[提示] 项目尚无任何采集数据")
                return 0

            preview(blocks, limit=args.limit)
            write_csv(args.out, blocks)
            print("\n[完成] 按 Prompt 分组的引用文章明细见 CSV（含完整 URL 与时间）")
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
