"""信源引用分析页面级聚合服务。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.dto import AnswerInput, CitationInput
from app.geo_monitoring.analysis.metrics import compute_citation_rate, compute_rate
from app.geo_monitoring.analysis.scopes import read_contains_brand_snapshot
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import Answer, AnswerCitation, MonitorRun, QueryTask
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.services.analysis import SourceStat
from app.geo_monitoring.services.dashboard import _select_latest_run
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")


@dataclass(frozen=True)
class _SourceAggRow:
    platform_code: str
    domain: str
    source_name: str | None
    source_type: str | None
    citation_count: int


def _decimal_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(value.quantize(_RATE_QUANT))


def _normalize_platform_codes(platform_codes: list[str] | None) -> list[str] | None:
    if not platform_codes:
        return None
    return list(dict.fromkeys(code.strip() for code in platform_codes if code.strip()))


def _resolve_run(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
) -> MonitorRun | None:
    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
        return run
    return _select_latest_run(db, project_id)


def _resolve_platform_columns(
    run: MonitorRun,
    platform_codes: list[str] | None,
) -> list[str]:
    if platform_codes:
        return platform_codes
    return list(run.platform_codes or [])


def _load_source_stats(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
) -> list[SourceStat]:
    conditions = [
        SourceStat.run_id == run_id,
        SourceStat.is_deleted.is_(False),
    ]
    if platform_codes:
        conditions.append(SourceStat.platform_code.in_(platform_codes))
    return list(
        db.execute(select(SourceStat).where(*conditions).order_by(SourceStat.rank_no))
        .scalars()
        .all()
    )


def _source_stats_to_agg_rows(rows: list[SourceStat]) -> list[_SourceAggRow]:
    return [
        _SourceAggRow(
            platform_code=row.platform_code or "",
            domain=row.domain,
            source_name=row.source_name,
            source_type=row.source_type,
            citation_count=row.citation_count,
        )
        for row in rows
    ]


def _domain_from_citation_row(
    domain: str | None,
    url: str | None,
) -> str | None:
    normalized = normalize_domain(domain)
    if normalized:
        return normalized
    if not url:
        return None
    try:
        host = urlparse(url.strip()).hostname
    except ValueError:
        # 残缺/非法 IPv6 等坏 URL 会让 urlparse 抛 ValueError；按行隔离，跳过该记录。
        return None
    return normalize_domain(host)


def _load_agg_rows_from_citations(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[_SourceAggRow]:
    conditions = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
        AnswerCitation.is_deleted.is_(False),
        AnswerCitation.is_citation.is_(True),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)

    rows = db.execute(
        select(
            Answer.platform_code,
            AnswerCitation.domain,
            AnswerCitation.site_name,
            AnswerCitation.source_type,
            AnswerCitation.url,
        )
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(*conditions)
    ).all()

    grouped: dict[tuple[str, str, str, str | None], int] = defaultdict(int)
    for platform_code, domain, site_name, source_type, url in rows:
        resolved_domain = _domain_from_citation_row(domain, url)
        if not resolved_domain and not (url and url.strip()):
            continue
        if not resolved_domain:
            continue
        source_name = (site_name or "").strip() or resolved_domain
        key = (platform_code, resolved_domain, source_name, source_type)
        grouped[key] += 1

    return [
        _SourceAggRow(
            platform_code=platform_code,
            domain=domain,
            source_name=source_name or None,
            source_type=source_type,
            citation_count=count,
        )
        for (platform_code, domain, source_name, source_type), count in grouped.items()
    ]


def _load_agg_rows(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[_SourceAggRow]:
    if start_at is not None or end_at is not None:
        return _load_agg_rows_from_citations(
            db,
            run_id=run_id,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
        )
    return _source_stats_to_agg_rows(
        _load_source_stats(
            db,
            run_id=run_id,
            platform_codes=platform_codes,
        )
    )


def _text_matches_keyword(*values: str | None, keyword: str | None) -> bool:
    if not keyword:
        return True
    needle = keyword.strip().casefold()
    if not needle:
        return True
    return any(needle in (value or "").casefold() for value in values)


def _matches_source_type(storage_value: str | None, source_type: str | None) -> bool:
    if not source_type:
        return True
    display_code, _ = resolve_display_source_type(storage_value)
    return display_code == source_type.strip()


def _filter_agg_rows(
    rows: list[_SourceAggRow],
    *,
    source_type: str | None,
    keyword: str | None,
) -> list[_SourceAggRow]:
    return [
        row
        for row in rows
        if _matches_source_type(row.source_type, source_type)
        and _text_matches_keyword(row.domain, row.source_name, keyword=keyword)
    ]


def _count_distinct_article_urls(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    keyword: str | None,
    source_type: str | None,
) -> int:
    conditions = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
        AnswerCitation.is_deleted.is_(False),
        AnswerCitation.is_citation.is_(True),
        AnswerCitation.url.is_not(None),
        AnswerCitation.url != "",
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)

    rows = db.execute(
        select(
            AnswerCitation.url,
            AnswerCitation.domain,
            AnswerCitation.source_type,
        )
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(*conditions)
    ).all()

    urls: set[str] = set()
    for url, domain, storage_type in rows:
        if not _text_matches_keyword(domain, keyword=keyword):
            continue
        if not _matches_source_type(storage_type, source_type):
            continue
        normalized = (url or "").strip()
        if normalized:
            urls.add(normalized)
    return len(urls)


def _compute_kpi_citation_rate(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> str | None:
    conditions = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)

    # Task 5：必须取出 QueryTask.request_json 以读取 contains_brand 快照
    answers = db.execute(
        select(Answer, QueryTask.status, QueryTask.request_json)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(*conditions)
    ).all()
    if not answers:
        return None

    answer_ids = [row[0].id for row in answers]
    citations_by_answer: dict[int, list[CitationInput]] = defaultdict(list)
    if answer_ids:
        # 仅正文引用（is_citation=True）参与引用率统计，参考资料不计入。
        citation_rows_by_answer = answer_repo.list_citations_by_answer_ids(db, answer_ids)
        for answer_id, citation_rows in citation_rows_by_answer.items():
            for citation in citation_rows:
                citations_by_answer[answer_id].append(
                    CitationInput(
                        citation_no=citation.citation_no,
                        url=citation.url,
                        domain=citation.domain,
                        title=citation.title,
                        source_type=citation.source_type,
                    )
                )

    answer_inputs = [
        AnswerInput(
            answer_id=answer.id,
            prompt_id=answer.prompt_id,
            platform_code=answer.platform_code,
            task_status=status,
            normalized_text=answer.normalized_text or answer.raw_text or "",
            # Task 5：严格读取 QueryTask.request_json.contains_brand 快照
            contains_brand=read_contains_brand_snapshot(request_json),
            citations=tuple(citations_by_answer.get(answer.id, [])),
        )
        for answer, status, request_json in answers
    ]
    metric = compute_citation_rate(answer_inputs)
    return _decimal_str(metric.rate)


def _display_value(
    *,
    metric: str,
    link_count: int,
    citation_rate: str | None,
) -> str:
    if metric == "rate":
        return citation_rate if citation_rate is not None else "0.0000"
    return str(link_count)


def _build_type_distribution(
    rows: list[_SourceAggRow],
    *,
    metric: str,
    total_links: int,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        display_code, display_label = resolve_display_source_type(row.source_type)
        bucket = grouped.setdefault(
            display_code,
            {
                "source_type": display_code,
                "source_type_label": display_label,
                "link_count": 0,
            },
        )
        bucket["link_count"] += row.citation_count

    distribution: list[dict[str, Any]] = []
    for display_code in sorted(grouped):
        item = grouped[display_code]
        rate = _decimal_str(compute_rate(item["link_count"], total_links))
        item["citation_rate"] = rate
        item["display_value"] = _display_value(
            metric=metric,
            link_count=item["link_count"],
            citation_rate=rate,
        )
        distribution.append(item)
    distribution.sort(key=lambda item: (-item["link_count"], item["source_type"]))
    return distribution


def _build_site_rows(
    rows: list[_SourceAggRow],
    *,
    platform_columns: list[str],
    metric: str,
    total_links: int,
) -> list[dict[str, Any]]:
    by_site: dict[tuple[str, str], dict[str, Any]] = {}
    platform_totals = {
        code: sum(row.citation_count for row in rows if row.platform_code == code)
        for code in platform_columns
    }

    for row in rows:
        display_code, display_label = resolve_display_source_type(row.source_type)
        site_key = (row.domain, row.source_name or "")
        site = by_site.setdefault(
            site_key,
            {
                "domain": row.domain,
                "source_name": row.source_name,
                "source_type": display_code,
                "source_type_label": display_label,
                "link_count": 0,
                "platform_values": {
                    code: {
                        "platform_code": code,
                        "link_count": 0,
                        "has_citation_data": platform_totals.get(code, 0) > 0,
                    }
                    for code in platform_columns
                },
            },
        )
        site["link_count"] += row.citation_count
        if row.platform_code in site["platform_values"]:
            site["platform_values"][row.platform_code]["link_count"] += row.citation_count

    site_rows: list[dict[str, Any]] = []
    for site in by_site.values():
        site_rate = _decimal_str(compute_rate(site["link_count"], total_links))
        site["citation_rate"] = site_rate
        site["display_value"] = _display_value(
            metric=metric,
            link_count=site["link_count"],
            citation_rate=site_rate,
        )
        platform_values = []
        for code in platform_columns:
            bucket = site["platform_values"][code]
            platform_rate = _decimal_str(
                compute_rate(bucket["link_count"], platform_totals.get(code, 0))
            )
            bucket["citation_rate"] = platform_rate
            bucket["display_value"] = _display_value(
                metric=metric,
                link_count=bucket["link_count"],
                citation_rate=platform_rate,
            )
            platform_values.append(bucket)
        site["platform_values"] = platform_values
        site_rows.append(site)

    site_rows.sort(
        key=lambda item: (
            -item["link_count"],
            item["domain"],
            item["source_name"] or "",
        )
    )
    return site_rows


def _empty_payload(
    *,
    run_id: int | None,
    metric: str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "metric": metric,
        "has_citation_data": False,
        "kpi": {
            "citation_count": 0,
            "site_count": 0,
            "article_count": 0,
            "citation_rate": None,
        },
        "type_distribution": [],
        "platform_columns": [],
        "sites": {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
        },
    }


def get_source_analysis(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    metric: str = "links",
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """聚合信源引用分析页 KPI、类型分布、站点矩阵。"""
    require_active_project(db, project_id)
    normalized_metric = metric if metric in {"links", "rate"} else "links"
    platform_codes = _normalize_platform_codes(platform_codes)

    run = _resolve_run(db, project_id, run_id=run_id)
    if run is None:
        return _empty_payload(
            run_id=None,
            metric=normalized_metric,
            page=page,
            page_size=page_size,
        )

    platform_columns = _resolve_platform_columns(run, platform_codes)
    agg_rows = _load_agg_rows(
        db,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    filtered_rows = _filter_agg_rows(
        agg_rows,
        source_type=source_type,
        keyword=keyword,
    )

    if not filtered_rows:
        payload = _empty_payload(
            run_id=run.id,
            metric=normalized_metric,
            page=page,
            page_size=page_size,
        )
        payload["platform_columns"] = [
            {
                "platform_code": code,
                "has_citation_data": any(
                    row.platform_code == code and row.citation_count > 0
                    for row in agg_rows
                ),
            }
            for code in platform_columns
        ]
        if agg_rows:
            payload["kpi"]["article_count"] = _count_distinct_article_urls(
                db,
                run_id=run.id,
                platform_codes=platform_codes,
                start_at=start_at,
                end_at=end_at,
                keyword=keyword,
                source_type=source_type,
            )
            payload["kpi"]["citation_rate"] = _compute_kpi_citation_rate(
                db,
                run_id=run.id,
                platform_codes=platform_codes,
                start_at=start_at,
                end_at=end_at,
            )
        return payload

    total_links = sum(row.citation_count for row in filtered_rows)
    distinct_domains = {row.domain for row in filtered_rows}
    site_rows = _build_site_rows(
        filtered_rows,
        platform_columns=platform_columns,
        metric=normalized_metric,
        total_links=total_links,
    )
    total_sites = len(site_rows)
    start_index = max(page - 1, 0) * page_size
    end_index = start_index + page_size

    return {
        "run_id": run.id,
        "metric": normalized_metric,
        "has_citation_data": True,
        "kpi": {
            "citation_count": total_links,
            "site_count": len(distinct_domains),
            "article_count": _count_distinct_article_urls(
                db,
                run_id=run.id,
                platform_codes=platform_codes,
                start_at=start_at,
                end_at=end_at,
                keyword=keyword,
                source_type=source_type,
            ),
            "citation_rate": _compute_kpi_citation_rate(
                db,
                run_id=run.id,
                platform_codes=platform_codes,
                start_at=start_at,
                end_at=end_at,
            ),
        },
        "type_distribution": _build_type_distribution(
            filtered_rows,
            metric=normalized_metric,
            total_links=total_links,
        ),
        "platform_columns": [
            {
                "platform_code": code,
                "has_citation_data": any(
                    row.platform_code == code and row.citation_count > 0
                    for row in agg_rows
                ),
            }
            for code in platform_columns
        ],
        "sites": {
            "items": site_rows[start_index:end_index],
            "total": total_sites,
            "page": page,
            "page_size": page_size,
        },
    }


_EXPORT_BATCH_SIZE = 1000


def _collect_all_source_analysis_sites(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    metric: str = "links",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """分批拉取全部站点行，避免导出静默截断。"""
    page = 1
    sites: list[dict[str, Any]] = []
    snapshot: dict[str, Any] | None = None
    total: int | None = None
    while True:
        data = get_source_analysis(
            db,
            project_id,
            run_id=run_id,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
            source_type=source_type,
            keyword=keyword,
            metric=metric,
            page=page,
            page_size=_EXPORT_BATCH_SIZE,
        )
        if snapshot is None:
            snapshot = data
            total = int(data.get("sites", {}).get("total") or 0)
        batch = data.get("sites", {}).get("items") or []
        if not batch:
            break
        sites.extend(batch)
        if total is not None and len(sites) >= total:
            break
        page += 1
    return snapshot or {}, sites


def export_source_analysis_rows(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    metric: str = "links",
) -> tuple[list[str], list[list[Any]]]:
    """导出信源分析站点矩阵 CSV 行（Query 与列表接口一致）。"""
    data, site_items = _collect_all_source_analysis_sites(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
        keyword=keyword,
        metric=metric,
    )
    platform_columns = [
        item["platform_code"] for item in data.get("platform_columns", [])
    ]
    headers = [
        "域名",
        "站点名称",
        "信源类型",
        "信源类型名称",
        "链接数",
        "引用率",
        "展示值",
        *[f"{code}_链接数" for code in platform_columns],
        *[f"{code}_引用率" for code in platform_columns],
        *[f"{code}_展示值" for code in platform_columns],
    ]
    rows: list[list[Any]] = []
    for site in site_items:
        platform_map = {
            item["platform_code"]: item for item in site.get("platform_values", [])
        }
        row = [
            site.get("domain"),
            site.get("source_name"),
            site.get("source_type"),
            site.get("source_type_label"),
            site.get("link_count"),
            site.get("citation_rate"),
            site.get("display_value"),
        ]
        for code in platform_columns:
            bucket = platform_map.get(code, {})
            row.append(bucket.get("link_count", 0))
        for code in platform_columns:
            bucket = platform_map.get(code, {})
            row.append(bucket.get("citation_rate"))
        for code in platform_columns:
            bucket = platform_map.get(code, {})
            row.append(bucket.get("display_value"))
        rows.append(row)
    return headers, rows


def _date_key_from_value(value: Any) -> str:
    """将 func.date() 结果统一成 YYYY-MM-DD 字符串。

    SQLite 的 date() 返回 str；PostgreSQL 的 DATE(...) 返回 date 对象。两者都按 ISO 格式归一。
    """
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return value.isoformat()


def _load_citation_date_type_counts(
    db: Session,
    *,
    run_id: int,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[tuple[Any, str | None, int]]:
    """数据库侧按 (date(collected_at), source_type) 聚合计数。

    在 SQL 层完成按天 × 存储类型分组与计数，只返回每个组合一行，避免把全部引用明细
    拉进内存。趋势接口需要 Answer.collected_at 的日期维度，SourceStat 无日期拆分，不适用。
    返回每行：(日期键, 存储层 source_type, 引用数)；展示类型映射交给调用方。
    """
    conditions = [
        QueryTask.run_id == run_id,
        QueryTask.is_deleted.is_(False),
        Answer.is_deleted.is_(False),
        AnswerCitation.is_deleted.is_(False),
        AnswerCitation.is_citation.is_(True),
    ]
    if platform_codes:
        conditions.append(Answer.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Answer.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Answer.collected_at <= end_at)

    date_expr = func.date(Answer.collected_at)
    return list(
        db.execute(
            select(date_expr, AnswerCitation.source_type, func.count(AnswerCitation.id))
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(*conditions)
            .group_by(date_expr, AnswerCitation.source_type)
        ).all()
    )


def get_source_type_trends(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
) -> dict[str, Any]:
    """按天聚合各信源展示类型在当天引用总量中的占比趋势。

    口径：
    - 始终走 AnswerCitation → Answer → QueryTask 实时聚合（日期维度来自 Answer.collected_at）。
    - 三层 is_deleted=false；platform_codes 过滤 Answer.platform_code；start_at/end_at 过滤 Answer.collected_at。
    - 分母 total_link_count 为当天全部有效引用数（受 platform_codes / 时间范围约束，不受 source_type 影响）。
    - source_type 仅收窄输出的类型序列，分母保持当天全量。
    - 缺失点稀疏返回：当天某类型引用数为 0 时不返回该点。

    日期粒度当前固定为 day；API 层的 date_granularity 入参仅作前向兼容占位，不传入本函数。
    """
    require_active_project(db, project_id)
    granularity = "day"
    platform_codes = _normalize_platform_codes(platform_codes)

    run = _resolve_run(db, project_id, run_id=run_id)
    if run is None:
        return {
            "run_id": None,
            "has_citation_data": False,
            "date_granularity": granularity,
            "items": [],
        }

    counts = _load_citation_date_type_counts(
        db,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )

    if not counts:
        return {
            "run_id": run.id,
            "has_citation_data": False,
            "date_granularity": granularity,
            "items": [],
        }

    type_count: dict[tuple[str, str, str], int] = defaultdict(int)
    day_total: dict[str, int] = defaultdict(int)
    for date_value, storage_source_type, count in counts:
        date_key = _date_key_from_value(date_value)
        display_code, display_label = resolve_display_source_type(storage_source_type)
        day_total[date_key] += count
        type_count[(date_key, display_code, display_label)] += count

    wanted_source_type = source_type.strip() if source_type else None
    items: list[dict[str, Any]] = []
    for (date_key, display_code, display_label), link_count in type_count.items():
        if wanted_source_type and display_code != wanted_source_type:
            continue
        total = day_total[date_key]
        rate = _decimal_str(compute_rate(link_count, total))
        items.append(
            {
                "date": date_key,
                "source_type": display_code,
                "source_type_label": display_label,
                "link_count": link_count,
                "total_link_count": total,
                "citation_rate": rate,
                "display_value": rate,
            }
        )

    items.sort(key=lambda item: (item["date"], item["source_type"]))

    return {
        "run_id": run.id,
        "has_citation_data": True,
        "date_granularity": granularity,
        "items": items,
    }


# ---------------------------------------------------------------------------
# 运行级信源 URL 明细：GET /runs/{run_id}/source-urls
# ---------------------------------------------------------------------------


def _normalize_url(raw: str | None) -> str | None:
    """规范化 URL：去首尾空白、scheme/hostname 小写、删除 fragment，保留端口/路径/query 原始语义。

    非 http/https 绝对 URL（无 scheme 或无 hostname）返回 None，调用方据此跳过该行。
    跨 PostgreSQL / SQLite 一致：纯 Python 解析，不依赖数据库函数。
    """
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return None
        if not parsed.hostname:
            return None
    except ValueError:
        # 残缺/非法 IPv6 等坏 URL 在解析阶段即抛 ValueError；跳过该记录。
        return None
    lowered_netloc = _lower_netloc_host(parsed.netloc)
    return parsed._replace(
        scheme=scheme, netloc=lowered_netloc, fragment=""
    ).geturl()


def _lower_netloc_host(netloc: str) -> str:
    """小写 netloc 的 host 部分，保留 userinfo 与端口原样。"""
    if not netloc:
        return netloc
    sep = netloc.rfind("@")
    if sep != -1:
        return netloc[: sep + 1] + netloc[sep + 1 :].lower()
    return netloc.lower()


@dataclass
class _SourceUrlAgg:
    citation_count: int = 0
    platform_counts: dict[str, int] = field(default_factory=dict)
    title_counts: dict[str, int] = field(default_factory=dict)
    title_min_id: dict[str, int] = field(default_factory=dict)


def _select_representative_title(agg: _SourceUrlAgg) -> str | None:
    """选择代表标题：出现次数最多；次数并列取最小 citation id；全空返回 None。"""
    if not agg.title_counts:
        return None
    best_title, _ = min(
        agg.title_counts.items(),
        key=lambda kv: (-kv[1], agg.title_min_id[kv[0]]),
    )
    return best_title


def _load_source_url_rows(
    db: Session,
    *,
    run_id: int,
) -> list[tuple[Any, Any, Any, Any, Any]]:
    """单次联表查询 Run 内有效 citation 的聚合所需标量列，避免 N+1。"""
    return list(
        db.execute(
            select(
                AnswerCitation.id,
                AnswerCitation.domain,
                AnswerCitation.url,
                AnswerCitation.title,
                Answer.platform_code,
            )
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.is_deleted.is_(False),
                Answer.is_deleted.is_(False),
                AnswerCitation.is_deleted.is_(False),
                AnswerCitation.is_citation.is_(True),
                # 无效 URL 在 Python 侧必被跳过，先在数据库侧排除空 URL 以减少回表行数。
                AnswerCitation.url.is_not(None),
                func.trim(AnswerCitation.url) != "",
            )
        ).all()
    )


def get_source_urls(
    db: Session,
    run_id: int,
    *,
    domain: str,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """查询运行内指定信源域名的 URL 明细。

    口径见 docs/superpowers/specs/2026-07-15-source-url-details-design.md：
    - 复用 get_run 的 Run 存在性与租户权限校验。
    - domain 经 normalize_domain 规范化后精确匹配，不含子域名。
    - URL 按 _normalize_url 规则去重，无效 URL 跳过。
    - citation_count 与各平台次数满足求和不变量；未引用平台返回 0。
    - title 选择确定性代表值。
    - 按 citation_count 降序、url 升序排序后分页。
    """
    run = get_run(db, run_id)
    requested_domain = normalize_domain(domain)
    if not requested_domain:
        raise BusinessException(code=422, message="domain 参数非法")

    base_columns = list(dict.fromkeys(run.platform_codes or []))

    rows = _load_source_url_rows(db, run_id=run.id)

    aggregated: dict[str, _SourceUrlAgg] = {}
    seen_platforms: set[str] = set()
    for citation_id, domain_value, url_value, title_value, platform_code in rows:
        normalized_url = _normalize_url(url_value)
        if normalized_url is None:
            continue
        resolved_domain = _domain_from_citation_row(domain_value, url_value)
        if resolved_domain != requested_domain:
            continue
        platform_key = platform_code or ""
        seen_platforms.add(platform_key)
        agg = aggregated.setdefault(normalized_url, _SourceUrlAgg())
        agg.citation_count += 1
        agg.platform_counts[platform_key] = agg.platform_counts.get(platform_key, 0) + 1
        cleaned_title = (title_value or "").strip()
        if cleaned_title:
            agg.title_counts[cleaned_title] = agg.title_counts.get(cleaned_title, 0) + 1
            previous_min = agg.title_min_id.get(cleaned_title)
            if previous_min is None or citation_id < previous_min:
                agg.title_min_id[cleaned_title] = citation_id

    platform_columns = list(base_columns)
    extras = sorted(code for code in seen_platforms if code not in set(base_columns))
    platform_columns.extend(extras)

    items: list[dict[str, Any]] = []
    for url, agg in aggregated.items():
        platform_values = [
            {"platform_code": code, "citation_count": agg.platform_counts.get(code, 0)}
            for code in platform_columns
        ]
        items.append(
            {
                "url": url,
                "title": _select_representative_title(agg),
                "citation_count": agg.citation_count,
                "platform_values": platform_values,
            }
        )
    items.sort(key=lambda item: (-item["citation_count"], item["url"]))

    total = len(items)
    start_index = max(page - 1, 0) * page_size
    end_index = start_index + page_size
    page_items = items[start_index:end_index]

    return {
        "run_id": run.id,
        "domain": requested_domain,
        "has_citation_data": total > 0,
        "platform_columns": [{"platform_code": code} for code in platform_columns],
        "urls": {
            "items": page_items,
            "total": total,
            "page": page,
            "page_size": page_size,
        },
    }
