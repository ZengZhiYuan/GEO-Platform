#!/usr/bin/env python3
"""项目引用文章查询脚本（只读，不写库）。

默认口径与 ``GET /projects/{id}/source-analysis/source-urls`` 一致，输出结构参考骨架 Stage A
（``load_top_source_groups``）：Top 20 信源域名，每域名 Top 5 URL（可用 ``--top-domains`` /
``--top-urls`` 调整）。

``--all-references`` 可切换为旧口径：按 ``collected_at`` 上海自然日窗口、
包含全部参考资料（含 ``is_citation=false``）、按 distinct observation 计数。

连接串通过环境变量 ``DB_URL`` 或 ``DATABASE_URL`` 传入；也可用 ``--db`` 覆盖。

用法（必须在 backend/.venv 下运行）：
  DB_URL=postgresql+psycopg2://user:pass@host:5432/dbname APP_TIMEZONE=UTC \\
      .venv/bin/python scripts/query_project_citations.py \\
      [--project-id 196] [--days 30] [--out <repo>/.tmp/project_citations.csv] [--limit 20]

  # 与接口完全相同的显式时间边界（项目本地时区 naive 墙钟）：
  .venv/bin/python scripts/query_project_citations.py \\
      --project-id 1 --start-at 2026-07-01T00:00:00 --end-at 2026-07-30T23:59:59

  # 旧口径（全部参考资料 + collected_at 窗口）：
  .venv/bin/python scripts/query_project_citations.py --project-id 1 --days 30 --all-references
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

# scripts/query_project_citations.py → backend/ → 仓库根
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = _BACKEND_ROOT.parent
DEFAULT_OUT = REPO_ROOT / ".tmp" / "project_citations.csv"

if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

_DEFAULT_DB_URL = "postgresql+psycopg2://USER:PASSWORD@HOST:5432/DBNAME"
DB_URL = (
    os.environ.get("DB_URL")
    or os.environ.get("DATABASE_URL")
    or _DEFAULT_DB_URL
)

os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", DB_URL)
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.home() / ".cache" / "geo-generate-agent-trace"),
)

from app.core.timezone import from_store, now_store, to_store  # noqa: E402
from app.geo_generate.services.skeleton.citations import (  # noqa: E402
    _materialize_source_groups,
)
from app.geo_monitoring.models import MonitorRun  # noqa: E402
from app.geo_monitoring.observation_models import (  # noqa: E402
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.analysis.sources import normalize_domain  # noqa: E402
from app.geo_monitoring.services.projects import require_active_project  # noqa: E402
from app.geo_monitoring.services.source_analysis import (  # noqa: E402
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)


@dataclass
class CitationRow:
    site_name: str | None
    domain: str | None
    title: str | None
    url: str | None
    citation_count: int
    platforms: list[str]
    first_cited_at: datetime | None
    last_cited_at: datetime | None
    source_type: str | None = None
    domain_citation_count: int | None = None
    domain_rank: int | None = None
    url_rank: int | None = None


@dataclass
class _UrlAcc:
    """按规范化 URL 聚合，口径对齐 source-urls 的 _aggregate_source_url_items。"""

    normalized_url: str
    domain: str
    site_name: str | None = None
    title: str | None = None
    citation_count: int = 0
    platform_codes: set[str] = field(default_factory=set)
    title_counts: dict[str, int] = field(default_factory=dict)
    title_min_id: dict[str, int] = field(default_factory=dict)
    first_cited_at: datetime | None = None
    last_cited_at: datetime | None = None

    def add(
        self,
        *,
        normalized_url: str,
        domain: str,
        title: str | None,
        site_name: str | None,
        platform_code: str | None,
        citation_id: int,
        collected_at: datetime | None,
    ) -> None:
        self.citation_count += 1
        if platform_code:
            self.platform_codes.add(platform_code)
        site = (site_name or "").strip() or None
        if self.site_name is None and site:
            self.site_name = site
        cleaned_title = (title or "").strip()
        if cleaned_title:
            self.title_counts[cleaned_title] = self.title_counts.get(cleaned_title, 0) + 1
            previous_min = self.title_min_id.get(cleaned_title)
            if previous_min is None or citation_id < previous_min:
                self.title_min_id[cleaned_title] = citation_id
        if collected_at is not None:
            if self.first_cited_at is None or collected_at < self.first_cited_at:
                self.first_cited_at = collected_at
            if self.last_cited_at is None or collected_at > self.last_cited_at:
                self.last_cited_at = collected_at

    def representative_title(self) -> str | None:
        if not self.title_counts:
            return None
        best_title, _ = min(
            self.title_counts.items(),
            key=lambda kv: (-kv[1], self.title_min_id[kv[0]]),
        )
        return best_title

    def to_row(self) -> CitationRow:
        return CitationRow(
            site_name=self.site_name,
            domain=self.domain,
            title=self.representative_title(),
            url=self.normalized_url,
            citation_count=self.citation_count,
            platforms=sorted(self.platform_codes),
            first_cited_at=self.first_cited_at,
            last_cited_at=self.last_cited_at,
        )


def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


def _search_path_from_url(db_url: str) -> list[str] | None:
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
    return f'"{name.replace(chr(34), chr(34) * 2)}"'


def _apply_search_path(conn, db_url: str) -> None:
    search_path = _search_path_from_url(db_url)
    if search_path:
        quoted = ", ".join(_quoted_ident(s) for s in search_path)
        conn.execute(text(f"SET search_path TO {quoted}"))


def _project_window_bounds(
    timezone_name: str,
    days: int,
    *,
    now: datetime,
) -> tuple[datetime, datetime]:
    """与 analytics_cache.standard_window_bounds 一致，支持任意 days。"""
    zone = ZoneInfo(timezone_name)
    if now.tzinfo is None:
        local_now = now.replace(tzinfo=zone)
    else:
        local_now = now.astimezone(zone)
    today = local_now.date()
    start_date = today - timedelta(days=days - 1)
    start = datetime(
        start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=zone
    )
    end = datetime(
        today.year, today.month, today.day, 23, 59, 59, 999999, tzinfo=zone
    )
    return start, end


def _parse_local_bound(value: str, timezone_name: str) -> datetime:
    """解析项目本地 naive 墙钟时间，供 start_at / end_at 与接口对齐。"""
    zone = ZoneInfo(timezone_name)
    normalized = value.strip().replace("Z", "+00:00")
    if "T" in normalized:
        parsed = datetime.fromisoformat(normalized)
    else:
        parsed = datetime.fromisoformat(f"{normalized}T00:00:00")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=zone)
    return parsed.astimezone(zone)


def _window_start_collected_at(shanghai_now: datetime, days: int) -> datetime:
    """旧口径：上海自然日窗口起点（UTC naive，对齐 collected_at 列）。"""
    day_start_shanghai = shanghai_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_shanghai = day_start_shanghai - timedelta(days=days - 1)
    return start_shanghai - timedelta(hours=8)


def _load_collected_at_map(db, citation_ids: list[int]) -> dict[int, datetime]:
    if not citation_ids:
        return {}
    rows = db.execute(
        select(ObservationCitation.id, Observation.collected_at)
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .where(ObservationCitation.id.in_(citation_ids))
    ).all()
    return {int(cid): collected_at for cid, collected_at in rows}


def _aggregate_source_url_facts(
    db,
    facts,
) -> list[CitationRow]:
    collected_map = _load_collected_at_map(db, [fact.citation_id for fact in facts])
    buckets: dict[str, _UrlAcc] = {}
    for fact in facts:
        acc = buckets.get(fact.normalized_url)
        if acc is None:
            acc = _UrlAcc(
                normalized_url=fact.normalized_url,
                domain=fact.normalized_domain,
            )
            buckets[fact.normalized_url] = acc
        acc.add(
            normalized_url=fact.normalized_url,
            domain=fact.normalized_domain,
            title=fact.title,
            site_name=fact.site_name,
            platform_code=fact.platform_code,
            citation_id=fact.citation_id,
            collected_at=collected_map.get(fact.citation_id),
        )
    rows = [acc.to_row() for acc in buckets.values()]
    rows.sort(key=lambda row: (-row.citation_count, row.url or ""))
    return rows


def _source_groups_to_rows(
    groups,
    *,
    top_urls_per_domain: int,
) -> list[CitationRow]:
    rows: list[CitationRow] = []
    for domain_rank, group in enumerate(groups, 1):
        for url_rank, cited in enumerate(group.urls[:top_urls_per_domain], 1):
            rows.append(
                CitationRow(
                    site_name=group.site_name,
                    domain=group.normalized_domain,
                    title=cited.title,
                    url=cited.url,
                    citation_count=cited.citation_count,
                    platforms=sorted(cited.ai_platform_counts.keys()),
                    first_cited_at=None,
                    last_cited_at=None,
                    domain_citation_count=group.citation_count,
                    domain_rank=domain_rank,
                    url_rank=url_rank,
                )
            )
    return rows


def _rows_top_domains_urls(
    rows: list[CitationRow],
    *,
    top_domains: int,
    top_urls_per_domain: int,
) -> list[CitationRow]:
    """旧口径 flat 列表按域名/URL 引用次数取 Top N。"""
    domain_totals: dict[str, int] = {}
    for row in rows:
        if not row.domain:
            continue
        domain_totals[row.domain] = domain_totals.get(row.domain, 0) + row.citation_count

    selected_domains = [
        domain
        for domain, _count in sorted(
            domain_totals.items(), key=lambda item: (-item[1], item[0])
        )[:top_domains]
    ]
    by_domain: dict[str, list[CitationRow]] = {domain: [] for domain in selected_domains}
    for row in rows:
        if row.domain in by_domain:
            by_domain[row.domain].append(row)

    result: list[CitationRow] = []
    for domain_rank, domain in enumerate(selected_domains, 1):
        domain_rows = sorted(
            by_domain[domain],
            key=lambda item: (-item.citation_count, item.url or ""),
        )[:top_urls_per_domain]
        domain_total = domain_totals[domain]
        for url_rank, row in enumerate(domain_rows, 1):
            result.append(
                CitationRow(
                    site_name=row.site_name,
                    domain=row.domain,
                    title=row.title,
                    url=row.url,
                    citation_count=row.citation_count,
                    platforms=row.platforms,
                    first_cited_at=row.first_cited_at,
                    last_cited_at=row.last_cited_at,
                    source_type=row.source_type,
                    domain_citation_count=domain_total,
                    domain_rank=domain_rank,
                    url_rank=url_rank,
                )
            )
    return result


def _load_runs(
    db, run_ids: tuple[int, ...]
) -> list[tuple[int, str, datetime | None]]:
    if not run_ids:
        return []
    run_rows = db.execute(
        select(MonitorRun.id, MonitorRun.run_no, MonitorRun.completed_at)
        .where(MonitorRun.id.in_(run_ids))
        .order_by(MonitorRun.id)
    ).all()
    return [(r.id, r.run_no, r.completed_at) for r in run_rows]


def query_citations_api_aligned(
    db,
    *,
    project_id: int,
    start_at: datetime,
    end_at: datetime,
    domain: str | None = None,
    top_domains: int = 20,
    top_urls_per_domain: int = 5,
) -> dict:
    project = require_active_project(db, project_id)
    requested_domain = normalize_domain(domain) if domain else None
    if domain and not requested_domain:
        raise SystemExit(f"[错误] domain 参数非法: {domain}")

    window_start = to_store(start_at)
    window_end = to_store(end_at)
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
    run_ids = tuple(scope.eligible.run_ids)
    runs = _load_runs(db, run_ids)

    if requested_domain:
        facts = list(
            iter_source_citation_url_facts(
                db,
                scope,
                requested_domains=[requested_domain],
                include_evidence=True,
            )
        )
        url_rows = _aggregate_source_url_facts(db, facts)[:top_urls_per_domain]
        domain_total = len(facts)
        rows = [
            CitationRow(
                site_name=row.site_name or requested_domain,
                domain=row.domain or requested_domain,
                title=row.title,
                url=row.url,
                citation_count=row.citation_count,
                platforms=row.platforms,
                first_cited_at=row.first_cited_at,
                last_cited_at=row.last_cited_at,
                domain_citation_count=domain_total,
                domain_rank=1,
                url_rank=rank,
            )
            for rank, row in enumerate(url_rows, 1)
        ]
        return {
            "project": project,
            "start_at": start_at,
            "end_at": end_at,
            "data_scope": data_scope,
            "requested_domain": requested_domain,
            "runs": runs,
            "rows": rows,
            "fact_count": len(facts),
            "domain_count": 1 if rows else 0,
        }

    # 生产 load_top_source_groups 已改为固定白名单 × 非目标导向口径；
    # 本脚本保留「全量引用按域名计数取 Top N」的诊断语义，用同口径构建块自行聚合。
    domain_counts: dict[str, int] = defaultdict(int)
    for fact in iter_source_citation_url_facts(db, scope):
        domain_counts[fact.normalized_domain] += 1
    selected_domains = [
        domain
        for domain, _count in sorted(
            domain_counts.items(), key=lambda item: (-item[1], item[0])
        )[:top_domains]
    ]
    groups = _materialize_source_groups(
        iter_source_citation_url_facts(
            db, scope, requested_domains=selected_domains, include_evidence=True
        ),
        domain_counts=domain_counts,
        selected_domains=selected_domains,
    )
    rows = _source_groups_to_rows(groups, top_urls_per_domain=top_urls_per_domain)
    return {
        "project": project,
        "start_at": start_at,
        "end_at": end_at,
        "data_scope": data_scope,
        "requested_domain": requested_domain,
        "runs": runs,
        "rows": rows,
        "fact_count": sum(group.citation_count for group in groups),
        "domain_count": len(groups),
    }


def query_citations_all_references(
    db_url: str,
    *,
    project_id: int,
    days: int,
    top_domains: int = 20,
    top_urls_per_domain: int = 5,
) -> dict:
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
        start_utc = _window_start_collected_at(shanghai_now, days)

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

        raw_rows = conn.execute(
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

        rows = [
            CitationRow(
                site_name=row.site_name,
                domain=row.domain,
                title=row.title,
                url=row.url,
                citation_count=row.citation_count,
                platforms=list(row.platforms or []),
                first_cited_at=row.first_cited_at,
                last_cited_at=row.last_cited_at,
                source_type=row.source_type,
            )
            for row in raw_rows
        ]

        rows = _rows_top_domains_urls(
            rows,
            top_domains=top_domains,
            top_urls_per_domain=top_urls_per_domain,
        )

        return {
            "project": project,
            "shanghai_now": shanghai_now,
            "start_utc": start_utc,
            "runs": runs,
            "rows": rows,
            "fact_count": None,
            "domain_count": len({row.domain for row in rows if row.domain}),
        }


def _query_latest_collected_at(db_url: str, *, project_id: int) -> datetime | None:
    engine = create_engine(
        db_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 8},
    )
    try:
        with engine.connect() as conn:
            _apply_search_path(conn, db_url)
            return conn.execute(
                text(
                    "SELECT max(o.collected_at) AT TIME ZONE 'Asia/Shanghai' "
                    "FROM geo_observation o "
                    "WHERE o.project_id = :pid AND o.status = 'success'"
                ),
                {"pid": project_id},
            ).scalar()
    finally:
        engine.dispose()


def write_csv(out_path: Path, rows: list[CitationRow]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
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
                "来源类型",
            ]
        )
        for row in rows:
            platforms = ", ".join(row.platforms or [])
            writer.writerow(
                [
                    row.domain_rank or "",
                    row.domain_citation_count if row.domain_citation_count is not None else "",
                    row.url_rank or "",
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
        description=(
            "项目引用文章查询（只读）。默认与 projects/.../source-analysis/source-urls 同口径；"
            "--all-references 为旧 collected_at 全量参考资料口径。"
        )
    )
    parser.add_argument("--project-id", type=int, default=196, help="项目 ID（默认 196）")
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="近 N 个项目本地自然日（默认 7；与接口 7/30 天窗口算法一致）",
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
        "--domain",
        default=None,
        help="仅统计指定信源域名（输出该域名 Top N URL）",
    )
    parser.add_argument(
        "--top-domains",
        type=int,
        default=20,
        help="Top N 信源域名（默认 20，与骨架 Stage A 一致）",
    )
    parser.add_argument(
        "--top-urls",
        type=int,
        default=5,
        dest="top_urls_per_domain",
        help="每个域名 Top N URL（默认 5）",
    )
    parser.add_argument(
        "--all-references",
        action="store_true",
        help="旧口径：collected_at 窗口 + 全部参考资料（含 is_citation=false）",
    )
    parser.add_argument(
        "--db", default=DB_URL, help="数据库连接串（默认取 DB_URL / DATABASE_URL）"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"CSV 输出路径（默认 {DEFAULT_OUT}）",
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
    if args.db == _DEFAULT_DB_URL:
        raise SystemExit(
            "[错误] 未配置数据库连接串，请设置 DB_URL / DATABASE_URL 或传入 --db"
        )

    mode = "all-references" if args.all_references else "source-urls"
    print(
        f"[信息] db={_redact_db_url(args.db)} project_id={args.project_id} "
        f"mode={mode} days={args.days} "
        f"top_domains={args.top_domains} top_urls={args.top_urls_per_domain}"
        + (f" domain={args.domain}" if args.domain else "")
    )

    if args.all_references:
        result = query_citations_all_references(
            args.db,
            project_id=args.project_id,
            days=args.days,
            top_domains=args.top_domains,
            top_urls_per_domain=args.top_urls_per_domain,
        )
        project = result["project"]
        runs = result["runs"]
        rows = result["rows"]
        print(
            f"[信息] 项目 {project.id}「{project.project_name}」状态={project.status}，"
            f"当前上海时间 {result['shanghai_now']:%Y-%m-%d %H:%M}"
        )
        print(
            f"[信息] 旧口径 collected_at 窗口起点（UTC）: {result['start_utc']}，"
            f"窗口内命中 run: {[r[1] for r in runs] or '无'}"
        )
        print(
            f"[信息] Top {args.top_domains} 域名 × 每域名 Top {args.top_urls_per_domain} URL："
            f"输出 {result.get('domain_count', 0)} 个域名、{len(rows)} 条 URL"
        )
    else:
        engine = create_engine(
            args.db, pool_pre_ping=True, connect_args={"connect_timeout": 8}
        )
        Session = sessionmaker(bind=engine, future=True)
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

            result = query_citations_api_aligned(
                db,
                project_id=args.project_id,
                start_at=start_at,
                end_at=end_at,
                domain=args.domain,
                top_domains=args.top_domains,
                top_urls_per_domain=args.top_urls_per_domain,
            )
            project = result["project"]
            runs = result["runs"]
            rows = result["rows"]
            data_scope = result["data_scope"]
            print(
                f"[信息] 项目 {project.id}「{project.project_name}」"
                f"时区={project.timezone}，当前本地 {local_now:%Y-%m-%d %H:%M}"
            )
            print(
                f"[信息] source-urls 口径窗口: "
                f"{start_at.isoformat()} ~ {end_at.isoformat()}（项目本地），"
                f"data_scope.mode={data_scope.get('mode')}，"
                f"eligible runs={len(runs)}"
            )
            if runs:
                print(f"[信息] run_nos: {[r[1] for r in runs]}")
            print(
                f"[信息] Top {args.top_domains} 域名 × 每域名 Top {args.top_urls_per_domain} URL："
                f"输出 {result['domain_count']} 个域名、{len(rows)} 条 URL"
            )
            if result.get("fact_count") is not None:
                print(f"[信息] 选中域名引用事实合计 {result['fact_count']} 条")

    if not rows:
        latest = _query_latest_collected_at(args.db, project_id=args.project_id)
        if latest is not None and args.all_references:
            gap_days = (result["shanghai_now"] - latest).days
            print(
                f"[提示] 窗口内没有引用文章数据；项目最近采集于 {latest:%Y-%m-%d %H:%M}（上海），"
                f"距今 {gap_days} 天，可尝试 --days {gap_days + 1}"
            )
        else:
            print("[提示] 窗口内没有引用文章数据")
        return 0

    preview = min(args.limit, len(rows)) if args.limit else len(rows)
    print(f"\n共 {len(rows)} 条 URL（前 {preview} 条预览）：\n")
    print(
        f"{'域#':<4}{'URL#':<5}{'信源平台':<14}{'域名':<22}"
        f"{'URL引用':<8}{'域总计':<8}{'标题'}"
    )
    shown = 0
    for row in rows:
        if args.limit and shown >= args.limit:
            break
        title = (row.title or "")[:36]
        print(
            f"{(row.domain_rank or ''):<4}{(row.url_rank or ''):<5}"
            f"{(row.site_name or ''):<14}{(row.domain or ''):<22}"
            f"{row.citation_count:<8}"
            f"{(row.domain_citation_count if row.domain_citation_count is not None else ''):<8}"
            f"{title}"
        )
        shown += 1

    write_csv(args.out, rows)
    print("\n[完成] 引用文章明细见 CSV（含完整 URL 与时间）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
