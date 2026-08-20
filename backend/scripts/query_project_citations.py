#!/usr/bin/env python3
"""项目近一周引用文章查询脚本（只读，不写库）。

按项目 ID 查询近一周（默认 7 个上海自然日，含今天）采集到的全部引用文章，
聚合输出：信源平台 / 标题 / URL / 引用次数 / 出现采集平台 / 首次与最后引用时间，
按引用次数降序。结果同时写 CSV 文件并打印终端表格。

连接串通过环境变量 ``PROJECT_DB_URL`` 传入（阿里云 RDS 生产库 songcheng-new，schema 由 URL
options 的 search_path 指定，即 sc_geo,sc_cloud）；不读取环境变量时可显式传
``--db`` 覆盖（例如连接 schema 在 public 的开发库时，传不带 search_path 的连接串即可）。

用法（必须在 backend/.venv 下运行，需 APP_TIMEZONE=UTC）：
  PROJECT_DB_URL=postgresql://<user>:<password>@<host>:5432/<db> APP_TIMEZONE=UTC \
      .venv/bin/python scripts/query_project_citations.py \
      [--project-id 196] [--days 7] [--out ../.tmp/project_citations.csv] [--limit 20]
  连接其他库（schema 为 public 时无需带 search_path）：
  PROJECT_DB_URL=postgresql+psycopg2://user:pass@host:5432/dbname APP_TIMEZONE=UTC \
      .venv/bin/python scripts/query_project_citations.py \
      --db "postgresql+psycopg2://user:pass@host:5432/dbname" --project-id 1

说明：
  - 近一周口径为「过去 N 个上海自然日（含今天）」，按 observation.collected_at 上海时区过滤。
  - 引用次数 = 同一篇文章（按规范化 URL 分组）在窗口内被多少个成功问答（observation）引用；
    同一问答内重复出现不重复计数。
  - 本项目引用标记现实：模力指数 referenceList 全部入库（is_citation=false），
    仅正文引用的部分才会标 true，因此本脚本不按 is_citation 过滤，展示全部参考文章。
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text

logger = logging.getLogger(__name__)

# 生产库连接串（阿里云 RDS / songcheng-new 库，schema sc_geo）。涉及生产数据，禁止提交密码到仓库日志。
# 密码含特殊字符，已在 URL 中做百分号编码（^ -> %5E，# -> %23，! -> %21）。
# schema 通过 URL 的 options 参数指定（sc_geo,sc_cloud）；若用 --db 覆盖的连接串未带
# search_path，则使用库默认 search_path（通常是 public，例如开发库 geo-platform）。
# 连接串通过环境变量 PROJECT_DB_URL 传入，禁止把真实连接串写入仓库；未设置时
# 回退为占位符（仅用于 --help / 提示，不会建立真实连接）。
PROJECT_DB_URL = os.environ.get("PROJECT_DB_URL") or "postgresql+psycopg2://USER:PASSWORD@HOST:5432/DBNAME"



def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


def _search_path_from_url(db_url: str) -> list[str] | None:
    """从连接串 options 参数解析 search_path；未指定返回 None（使用库默认，通常是 public）。"""
    from sqlalchemy.engine import make_url

    options = make_url(db_url).query.get("options")
    if not options:
        return None
    for part in options.split():
        if part.startswith("search_path="):
            raw = part.partition("=")[2]
            return [s.strip() for s in raw.split(",") if s.strip()]
    return None


def _quoted_ident(name: str) -> str:
    """PostgreSQL 标识符双引号引用，支持含连字符等特殊字符的 schema 名。"""
    return f'"{name.replace(chr(34), chr(34) * 2)}"'


def _apply_search_path(conn, db_url: str) -> None:
    """按连接串 search_path 设置会话 schema；连接串未指定时跳过（用库默认 public）。"""
    search_path = _search_path_from_url(db_url)
    if search_path:
        quoted = ", ".join(_quoted_ident(s) for s in search_path)
        conn.execute(text(f"SET search_path TO {quoted}"))


def _window_start(shanghai_now: datetime, days: int) -> datetime:
    """近一周窗口起点：上海当天 00:00 往前推 (days-1) 天，转 UTC。"""
    day_start_shanghai = shanghai_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_shanghai = day_start_shanghai - timedelta(days=days - 1)
    # datetime 与数据库上海墙上时间对齐：构造 UTC 时刻，使其上海墙上时间等于 start_shanghai
    return start_shanghai - timedelta(hours=8)


def query_citations(db_url: str, *, project_id: int, days: int) -> dict:
    engine = create_engine(
        db_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 8},
    )
    with engine.connect() as conn:
        _apply_search_path(conn, db_url)

        project = conn.execute(
            text(
                "SELECT id, project_name, status FROM geo_monitor_project "
                "WHERE id = :pid"
            ),
            {"pid": project_id},
        ).first()
        if project is None:
            raise SystemExit(f"[错误] 项目 {project_id} 不存在（schema 见连接串 search_path）")

        shanghai_now = conn.execute(
            text("SELECT NOW() AT TIME ZONE 'Asia/Shanghai'")
        ).scalar()
        start_utc = _window_start(shanghai_now, days)

        # 窗口内命中的 run（供用户核对覆盖情况）
        runs = conn.execute(
            text(
                "SELECT DISTINCT o.run_id, r.run_no, r.completed_at "
                "FROM geo_observation o "
                "JOIN geo_monitor_run r ON r.id = o.run_id "
                "WHERE o.project_id = :pid AND o.collected_at >= :start "
                "ORDER BY o.run_id"
            ),
            {"pid": project_id, "start": start_utc},
        ).all()

        # 聚合引用文章：按规范化 URL 分组
        rows = conn.execute(
            text(
                """
                SELECT COALESCE(c.normalized_url, c.url) AS group_url,
                       min(c.url) AS url,
                       min(c.title) AS title,
                       min(c.site_name) AS site_name,
                       min(COALESCE(c.normalized_domain, c.domain)) AS domain,
                       min(c.source_type) AS source_type,
                       count(DISTINCT o.id) AS citation_count,
                       array_agg(DISTINCT o.platform_code) AS platforms,
                       min(o.collected_at) AS first_cited_at,
                       max(o.collected_at) AS last_cited_at
                FROM geo_observation o
                JOIN geo_observation_citation c
                  ON c.observation_id = o.id
                WHERE o.project_id = :pid
                  AND o.status = 'success'
                  AND o.collected_at >= :start
                  AND COALESCE(c.normalized_url, c.url) IS NOT NULL
                GROUP BY COALESCE(c.normalized_url, c.url)
                ORDER BY citation_count DESC
                """
            ),
            {"pid": project_id, "start": start_utc},
        ).all()

        return {
            "project": project,
            "shanghai_now": shanghai_now,
            "start_utc": start_utc,
            "runs": runs,
            "rows": rows,
        }


def _query_latest_collected_at(db_url: str, *, project_id: int) -> datetime | None:
    """查询项目最近一次成功采集时间（上海时区），无记录返回 None。"""
    engine = create_engine(
        db_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 8},
    )
    try:
        with engine.connect() as conn:
            _apply_search_path(conn, db_url)
            latest = conn.execute(
                text(
                    "SELECT max(o.collected_at) AT TIME ZONE 'Asia/Shanghai' "
                    "FROM geo_observation o "
                    "WHERE o.project_id = :pid AND o.status = 'success'"
                ),
                {"pid": project_id},
            ).scalar()
            return latest
    finally:
        engine.dispose()


def write_csv(out_path: Path, rows: list) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["信源平台", "域名", "标题", "URL", "引用次数", "出现采集平台", "首次引用时间", "最后引用时间", "来源类型"]
        )
        for row in rows:
            platforms = ", ".join(row.platforms or [])
            writer.writerow(
                [
                    row.site_name or "",
                    row.domain or "",
                    row.title or "",
                    row.url or "",
                    row.citation_count,
                    platforms,
                    row.first_cited_at,
                    row.last_cited_at,
                    row.source_type or "",
                ]
            )
    print(f"[输出] CSV: {out_path}（{len(rows)} 行）")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="项目近一周引用文章查询（只读，含内置数据库连接串）。"
    )
    parser.add_argument("--project-id", type=int, default=196, help="项目 ID（默认 196）")
    parser.add_argument("--days", type=int, default=7, help="近 N 个上海自然日（默认 7）")
    parser.add_argument(
        "--db", default=PROJECT_DB_URL, help="数据库连接串（默认内置生产库连接）"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("../.tmp/project_citations.csv"),
        help="CSV 输出路径（默认 ../.tmp/project_citations.csv）",
    )
    parser.add_argument(
        "--limit", type=int, default=20, help="终端预览行数（默认 20，0 表示全部）"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    print(f"[信息] db={_redact_db_url(args.db)} project_id={args.project_id} days={args.days}")

    result = query_citations(args.db, project_id=args.project_id, days=args.days)
    project = result["project"]
    runs = result["runs"]
    rows = result["rows"]

    print(
        f"[信息] 项目 {project.id}「{project.project_name}」状态={project.status}，"
        f"当前上海时间 {result['shanghai_now']:%Y-%m-%d %H:%M}"
    )
    print(
        f"[信息] 近 {args.days} 天窗口起点（UTC）: {result['start_utc']}，"
        f"窗口内命中 run: {[r[1] for r in runs] or '无'}"
    )

    if not rows:
        # 提示项目最近一次采集时间，便于判断是否需要放宽窗口
        latest = _query_latest_collected_at(args.db, project_id=args.project_id)
        if latest is not None:
            gap_days = (result["shanghai_now"] - latest).days
            print(
                f"[提示] 窗口内没有引用文章数据；项目最近采集于 {latest:%Y-%m-%d %H:%M}（上海），"
                f"距今 {gap_days} 天，可尝试 --days {gap_days + 1}"
            )
        else:
            print("[提示] 窗口内没有引用文章数据，且项目无任何采集记录")
        return 0

    print(f"\n共 {len(rows)} 篇去重引用文章，按引用次数降序（前 {min(args.limit, len(rows))} 条）：\n")
    print(f"{'信源平台':<16}{'域名':<24}{'引用次数':<8}{'采集平台':<30}{'标题'}")
    for row in rows[: args.limit] if args.limit else rows:
        title = (row.title or "")[:40]
        platforms = ", ".join(row.platforms or [])
        print(f"{(row.site_name or ''):<16}{(row.domain or ''):<24}{row.citation_count:<8}{(platforms or ''):<30}{title}")

    write_csv(args.out, rows)
    print(f"\n[完成] 引用文章明细见 CSV（含完整 URL 与时间）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
