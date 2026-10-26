"""信源引用分析页面级聚合服务。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.metrics import compute_rate
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import Observation, ObservationCitation
from app.geo_monitoring.services.dashboard import _select_latest_run
from app.geo_monitoring.services.domain_source_types import load_canonical_site_names
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.metric_engine import aggregate_metrics
from app.geo_monitoring.services.observation_readers import (
    decimal_str,
    resolve_reader_scope,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    observation_scope_payload,
    resolve_observation_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.prompt_taxonomy_filter import normalize_string_list
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")


@dataclass(frozen=True)
class _SourceAggRow:
    platform_code: str
    domain: str
    source_name: str | None
    source_type: str | None
    citation_count: int
    urls: frozenset[str]


@dataclass(frozen=True)
class SourceCitationUrlFact:
    """与 source-urls 一致的、已规范化的单条引用 URL 事实。"""

    citation_id: int
    normalized_domain: str
    normalized_url: str
    title: str | None
    site_name: str | None
    quoted_text: str | None
    platform_code: str | None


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
    db: Session,
    *,
    selected_run_ids: tuple[int, ...],
    anchor_run: MonitorRun,
    platform_codes: list[str] | None,
) -> list[str]:
    """矩阵平台列：显式筛选优先；多 Run 时对 selected 的 platform_codes 取并集（按 selected 顺序）。"""
    if platform_codes:
        return list(platform_codes)
    if len(selected_run_ids) <= 1:
        return list(dict.fromkeys(anchor_run.platform_codes or []))

    runs_by_id = {
        selected.id: selected
        for selected in db.execute(
            select(MonitorRun).where(MonitorRun.id.in_(tuple(selected_run_ids)))
        )
        .scalars()
        .all()
    }
    merged: list[str] = []
    for run_id in selected_run_ids:
        selected = runs_by_id.get(run_id)
        if selected is None:
            continue
        for code in selected.platform_codes or []:
            if code and code not in merged:
                merged.append(code)
    return merged or list(dict.fromkeys(anchor_run.platform_codes or []))


def _normalize_run_ids(
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
) -> tuple[int, ...]:
    if run_ids is not None:
        return tuple(dict.fromkeys(int(value) for value in run_ids))
    if run_id is not None:
        return (int(run_id),)
    return ()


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


def _resolve_source_observation_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    prompt_ids: Collection[int] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[Any, ObservationScope, dict[str, Any]]:
    """Build ObservationScope for source queries (API / dashboard / warm actor)."""
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        resolve_filtered_prompt_ids,
    )

    filtered_prompt_ids = resolve_filtered_prompt_ids(
        db, project_id, prompt_ids=prompt_ids
    )
    if run_ids is not None:
        selected = _normalize_run_ids(run_ids=run_ids)
        if not selected:
            project, scope, data_scope = resolve_reader_scope(
                db,
                project_id=project_id,
                run_id=run_id,
                start_at=start_at,
                end_at=end_at,
                prompt_ids=filtered_prompt_ids,
                platform_codes=platform_codes,
                latest_snapshot=True,
            )
            return project, scope, data_scope
        anchor = run_id if run_id is not None else max(selected)
        request = ObservationScopeRequest(
            project_id=project_id,
            anchor_run_id=anchor,
            prompt_ids=filtered_prompt_ids,
            platform_codes=platform_codes,
            latest_snapshot=False,
        )
        scope = resolve_observation_scope(db, request)
        allowed = set(selected)
        from app.geo_monitoring.services.observation_scope import EligibleRunScope

        filtered_ids = tuple(rid for rid in scope.eligible.run_ids if rid in allowed)
        if filtered_ids != scope.eligible.run_ids:
            eligible = EligibleRunScope(
                anchor_run_id=scope.eligible.anchor_run_id,
                run_ids=filtered_ids,
                run_dates=tuple(
                    item for item in scope.eligible.run_dates if item[0] in allowed
                ),
                versions=scope.eligible.versions,
                exclusions=scope.eligible.exclusions,
                data_fingerprint=scope.eligible.data_fingerprint,
                scope_meta_fingerprint=scope.eligible.scope_meta_fingerprint,
            )
            scope = ObservationScope(
                project_id=scope.project_id,
                eligible=eligible,
                prompt_ids=scope.prompt_ids,
                platform_codes=scope.platform_codes,
                configured_brand_ids=scope.configured_brand_ids,
                # 手工构造子 scope 必须复制品牌比较范围与指标定义指纹，防止下游静默丢失口径
                brand_comparison_scope=scope.brand_comparison_scope,
                metric_definition_fingerprint=scope.metric_definition_fingerprint,
            )
        project = require_active_project(db, project_id)
        mode = "compatible_cohort" if len(filtered_ids) > 1 else "single_run"
        return (
            project,
            scope,
            observation_scope_payload(
                scope,
                mode=mode,
                timezone=project.timezone,
                start_at=start_at,
                end_at=end_at,
            ),
        )

    return resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=filtered_prompt_ids,
        platform_codes=platform_codes,
    )


def resolve_source_url_observation_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    run_ids: Collection[int] | None,
    platform_codes: list[str] | None,
    prompt_ids: Collection[int] | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[Any, ObservationScope, dict[str, Any]]:
    """解析项目级 source-urls 使用的 ObservationScope，供只读消费者复用。"""
    return _resolve_source_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )


def _load_agg_rows_from_observation_citations(
    db: Session,
    scope: ObservationScope,
) -> list[_SourceAggRow]:
    """Aggregate ObservationCitation under ObservationScope (is_citation only)."""
    if not scope.eligible.run_ids:
        return []
    conditions = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        ObservationCitation.is_citation.is_(True),
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )

    rows = db.execute(
        select(
            Observation.platform_code,
            ObservationCitation.domain,
            ObservationCitation.normalized_domain,
            ObservationCitation.site_name,
            ObservationCitation.source_type,
            ObservationCitation.url,
            ObservationCitation.normalized_url,
        )
        .select_from(Observation)
        .join(
            ObservationCitation,
            ObservationCitation.observation_id == Observation.id,
        )
        .where(*conditions)
    ).all()

    grouped: dict[tuple[str, str, str, str | None], int] = defaultdict(int)
    grouped_urls: dict[tuple[str, str, str, str | None], set[str]] = defaultdict(set)
    resolved_rows: list[tuple[str, str, str | None, str | None, str | None]] = []
    for (
        platform_code,
        domain,
        normalized_domain,
        site_name,
        source_type,
        url,
        normalized_url,
    ) in rows:
        resolved_domain = _domain_from_citation_row(
            normalized_domain or domain, normalized_url or url
        )
        if not resolved_domain:
            continue
        resolved_rows.append(
            (
                platform_code or "",
                resolved_domain,
                site_name,
                source_type,
                _normalize_url(normalized_url or url),
            )
        )

    # 一次批量加载本结果涉及的全部 domain 规范名（禁止 N+1）；读路径只读不写。
    canonical_names = load_canonical_site_names(
        db, {resolved_domain for _, resolved_domain, _, _, _ in resolved_rows}
    )
    for platform_code, resolved_domain, site_name, source_type, url in resolved_rows:
        # 站点展示名优先级：canonical → provider 原始 site_name（trim）→ 规范化 domain。
        # 同一 domain 的不同 provider siteName 由此归并为同一个聚合键，不再拆行。
        source_name = (
            canonical_names.get(resolved_domain)
            or (site_name or "").strip()
            or resolved_domain
        )
        key = (platform_code, resolved_domain, source_name, source_type)
        grouped[key] += 1
        if url is not None:
            grouped_urls[key].add(url)

    return [
        _SourceAggRow(
            platform_code=platform_code,
            domain=domain,
            source_name=source_name or None,
            source_type=source_type,
            citation_count=count,
            urls=frozenset(grouped_urls[(platform_code, domain, source_name, source_type)]),
        )
        for (platform_code, domain, source_name, source_type), count in grouped.items()
    ]


def _count_distinct_observation_article_urls(
    db: Session,
    scope: ObservationScope,
    *,
    keyword: str | None,
    source_type: str | None,
) -> int:
    if not scope.eligible.run_ids:
        return 0
    conditions = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        ObservationCitation.is_citation.is_(True),
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    rows = db.execute(
        select(
            ObservationCitation.url,
            ObservationCitation.normalized_url,
            ObservationCitation.domain,
            ObservationCitation.normalized_domain,
            ObservationCitation.source_type,
            ObservationCitation.site_name,
        )
        .select_from(Observation)
        .join(
            ObservationCitation,
            ObservationCitation.observation_id == Observation.id,
        )
        .where(*conditions)
    ).all()
    urls: set[str] = set()
    for url, normalized_url, domain, normalized_domain, storage_type, site_name in rows:
        if not _text_matches_keyword(
            normalized_domain or domain, site_name, keyword=keyword
        ):
            continue
        if not _matches_source_type(storage_type, source_type):
            continue
        normalized = (normalized_url or url or "").strip()
        if normalized:
            urls.add(normalized)
    return len(urls)


def _metric_engine_citation_rate(db: Session, scope: ObservationScope) -> str | None:
    if not scope.eligible.run_ids:
        return None
    result = aggregate_metrics(db, scope, ["citation_rate"], ())
    agg = result if not isinstance(result, list) else result[0]
    return decimal_str(agg.metric_value)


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
    include_platform_values: bool = True,
) -> list[dict[str, Any]]:
    by_site: dict[tuple[str, str], dict[str, Any]] = {}
    # include_platform_values=False（总览预览）：跳过每平台分桶、引用率、展示值与列表构造，
    # 站点级 link_count / citation_rate / display_value 仍照常计算。
    platform_totals = (
        {
            code: sum(row.citation_count for row in rows if row.platform_code == code)
            for code in platform_columns
        }
        if include_platform_values
        else {}
    )

    for row in rows:
        display_code, display_label = resolve_display_source_type(row.source_type)
        site_key = (row.domain, row.source_name or "")
        site = by_site.get(site_key)
        if site is None:
            site = {
                "domain": row.domain,
                "source_name": row.source_name,
                "source_type": display_code,
                "source_type_label": display_label,
                "link_count": 0,
                "urls": set(),
            }
            if include_platform_values:
                site["platform_values"] = {
                    code: {
                        "platform_code": code,
                        "link_count": 0,
                        "urls": set(),
                        "has_citation_data": platform_totals.get(code, 0) > 0,
                    }
                    for code in platform_columns
                }
            by_site[site_key] = site
        site["link_count"] += row.citation_count
        site["urls"].update(row.urls)
        if include_platform_values and row.platform_code in site["platform_values"]:
            bucket = site["platform_values"][row.platform_code]
            bucket["link_count"] += row.citation_count
            bucket["urls"].update(row.urls)

    site_rows: list[dict[str, Any]] = []
    # link_count 保留历史被引次数口径，独立 URL 数由新增字段展示。
    for site in by_site.values():
        site["unique_link_count"] = len(site.pop("urls"))
        site_rate = _decimal_str(compute_rate(site["link_count"], total_links))
        site["citation_rate"] = site_rate
        site["display_value"] = _display_value(
            metric=metric,
            link_count=site["link_count"],
            citation_rate=site_rate,
        )
        if include_platform_values:
            platform_values = []
            for code in platform_columns:
                bucket = site["platform_values"][code]
                bucket["unique_link_count"] = len(bucket.pop("urls"))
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


def _build_source_analysis_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
    metric: str = "links",
    page: int = 1,
    page_size: int = 10,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """信源引用分析页唯一 DB builder（API / 预热 Actor 共用）。"""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids) if len(scope.eligible.run_ids) > 1 else None
        )
        data = get_source_analysis(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            source_type=source_type,
            keyword=keyword,
            prompt_ids=prompt_ids,
            metric=metric,
            page=page,
            page_size=page_size,
        )
        return data

    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = None if scope.mode == "single_run" else tuple(scope.run_ids)
    data = get_source_analysis(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        source_type=source_type,
        keyword=keyword,
        prompt_ids=prompt_ids,
        metric=metric,
        page=page,
        page_size=page_size,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return data


def get_source_analysis(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
    metric: str = "links",
    page: int = 1,
    page_size: int = 10,
    include_platform_values: bool = True,
) -> dict[str, Any]:
    """聚合信源引用分析页 KPI、类型分布、站点矩阵。

    Task 15：ObservationCitation 列表聚合 + Metric Engine citation_rate。
    ``include_platform_values=False``（总览预览内部使用）跳过站点平台矩阵构造。
    """
    normalized_metric = metric if metric in {"links", "rate"} else "links"
    platform_codes = _normalize_platform_codes(platform_codes)

    _project, scope, data_scope = _resolve_source_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )

    if not scope.eligible.run_ids:
        payload = _empty_payload(
            run_id=None,
            metric=normalized_metric,
            page=page,
            page_size=page_size,
        )
        payload["data_scope"] = data_scope
        return payload

    selected_run_ids = tuple(scope.eligible.run_ids)
    anchor_id = scope.eligible.anchor_run_id
    run = _resolve_run(db, project_id, run_id=anchor_id) if anchor_id else None
    if run is None:
        payload = _empty_payload(
            run_id=None,
            metric=normalized_metric,
            page=page,
            page_size=page_size,
        )
        payload["data_scope"] = data_scope
        return payload

    platform_columns = _resolve_platform_columns(
        db,
        selected_run_ids=selected_run_ids,
        anchor_run=run,
        platform_codes=list(scope.platform_codes)
        if scope.platform_codes is not None
        else platform_codes,
    )
    agg_rows = _load_agg_rows_from_observation_citations(db, scope)
    filtered_rows = _filter_agg_rows(
        agg_rows,
        source_type=source_type,
        keyword=keyword,
    )
    citation_rate = _metric_engine_citation_rate(db, scope)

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
        payload["kpi"]["citation_rate"] = citation_rate
        if agg_rows:
            payload["kpi"]["article_count"] = _count_distinct_observation_article_urls(
                db, scope, keyword=keyword, source_type=source_type
            )
        payload["data_scope"] = data_scope
        return payload

    total_links = sum(row.citation_count for row in filtered_rows)
    distinct_domains = {row.domain for row in filtered_rows}
    site_rows = _build_site_rows(
        filtered_rows,
        platform_columns=platform_columns,
        metric=normalized_metric,
        total_links=total_links,
        include_platform_values=include_platform_values,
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
            "article_count": _count_distinct_observation_article_urls(
                db, scope, keyword=keyword, source_type=source_type
            ),
            "citation_rate": citation_rate,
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
        "data_scope": data_scope,
    }


_EXPORT_BATCH_SIZE = 1000


def _collect_all_source_analysis_sites(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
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
            run_ids=run_ids,
            platform_codes=platform_codes,
            start_at=start_at,
            end_at=end_at,
            source_type=source_type,
            keyword=keyword,
            prompt_ids=prompt_ids,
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
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    prompt_ids: Collection[int] | None = None,
    metric: str = "links",
) -> tuple[list[str], list[list[Any]]]:
    """导出信源分析站点矩阵 CSV 行（Query 与列表接口一致）。"""
    data, site_items = _collect_all_source_analysis_sites(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
        keyword=keyword,
        prompt_ids=prompt_ids,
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
        "去重链接数",
        *[f"{code}_去重链接数" for code in platform_columns],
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
        row.append(site.get("unique_link_count", 0))
        for code in platform_columns:
            bucket = platform_map.get(code, {})
            row.append(bucket.get("unique_link_count", 0))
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


def _observation_citation_base_conditions(
    scope: ObservationScope,
    *,
    contains_brand: bool | None = None,
) -> list[Any]:
    conditions: list[Any] = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        ObservationCitation.is_citation.is_(True),
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    if contains_brand is not None:
        # 冻结列上按品牌导向/自然问题分池；命中 (run_id, status, is_valid, contains_brand) 部分索引。
        conditions.append(Observation.contains_brand.is_(contains_brand))
    return conditions


def _load_observation_citation_date_type_counts(
    db: Session,
    scope: ObservationScope,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[tuple[Any, str | None, int]]:
    """按 (date(Observation.collected_at), source_type) 聚合 ObservationCitation。"""
    if not scope.eligible.run_ids:
        return []
    conditions = _observation_citation_base_conditions(scope)
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at <= end_at)
    date_expr = func.date(Observation.collected_at)
    return list(
        db.execute(
            select(
                date_expr,
                ObservationCitation.source_type,
                func.count(ObservationCitation.id),
            )
            .select_from(Observation)
            .join(
                ObservationCitation,
                ObservationCitation.observation_id == Observation.id,
            )
            .where(*conditions)
            .group_by(date_expr, ObservationCitation.source_type)
        ).all()
    )


def _load_observation_citation_type_counts_for_runs(
    db: Session,
    scope: ObservationScope,
) -> list[tuple[int, str | None, int]]:
    """按 (run_id, source_type) 聚合 ObservationCitation。"""
    if not scope.eligible.run_ids:
        return []
    conditions = _observation_citation_base_conditions(scope)
    return list(
        db.execute(
            select(
                Observation.run_id,
                ObservationCitation.source_type,
                func.count(ObservationCitation.id),
            )
            .select_from(Observation)
            .join(
                ObservationCitation,
                ObservationCitation.observation_id == Observation.id,
            )
            .where(*conditions)
            .group_by(Observation.run_id, ObservationCitation.source_type)
        ).all()
    )


def _build_type_trend_items(
    *,
    type_count: dict[tuple[str, str, str], int],
    day_total: dict[str, int],
    source_type: str | None,
) -> list[dict[str, Any]]:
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
    return items


def get_source_type_trends(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    run_dates: Collection[tuple[int, date]] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    source_type: str | None = None,
    use_run_business_dates: bool = False,
) -> dict[str, Any]:
    """按天聚合各信源展示类型在当天引用总量中的占比趋势。

    Task 15 Fix1：ObservationCitation under ObservationScope。
    - 显式 run_id：按 Observation.collected_at 分桶。
    - 未传 run_id / history：按 eligible.run_dates（Run 业务日）分桶。
    - 分母 total_link_count 为当天全部有效引用数；source_type 仅收窄输出序列。
    """
    platform_codes = _normalize_platform_codes(platform_codes)
    _project, scope, data_scope = _resolve_source_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=None,
        start_at=start_at,
        end_at=end_at,
    )
    granularity = "day"
    anchor_id = scope.eligible.anchor_run_id
    if not scope.eligible.run_ids:
        return {
            "run_id": anchor_id,
            "has_citation_data": False,
            "date_granularity": granularity,
            "items": [],
            "data_scope": data_scope,
        }

    # Prefer business-date bucketing for multi-run / history scopes.
    use_business_dates = use_run_business_dates or (
        run_id is None and len(scope.eligible.run_ids) >= 1
    )
    if run_id is not None and not use_run_business_dates:
        use_business_dates = False

    if use_business_dates:
        date_by_run = {
            int(run_key): data_date.isoformat()
            for run_key, data_date in scope.eligible.run_dates
        }
        if run_dates:
            date_by_run.update(
                {
                    int(run_key): data_date.isoformat()
                    for run_key, data_date in run_dates
                }
            )
        rows = _load_observation_citation_type_counts_for_runs(db, scope)
        if not rows:
            return {
                "run_id": anchor_id,
                "has_citation_data": False,
                "date_granularity": granularity,
                "items": [],
                "data_scope": data_scope,
            }
        type_count: dict[tuple[str, str, str], int] = defaultdict(int)
        day_total: dict[str, int] = defaultdict(int)
        for selected_run_id, storage_source_type, count in rows:
            date_key = date_by_run.get(int(selected_run_id))
            if not date_key:
                continue
            display_code, display_label = resolve_display_source_type(
                storage_source_type
            )
            day_total[date_key] += count
            type_count[(date_key, display_code, display_label)] += count
        return {
            "run_id": anchor_id,
            "has_citation_data": True,
            "date_granularity": granularity,
            "items": _build_type_trend_items(
                type_count=type_count,
                day_total=day_total,
                source_type=source_type,
            ),
            "data_scope": data_scope,
        }

    counts = _load_observation_citation_date_type_counts(
        db,
        scope,
        start_at=start_at,
        end_at=end_at,
    )
    if not counts:
        return {
            "run_id": anchor_id,
            "has_citation_data": False,
            "date_granularity": granularity,
            "items": [],
            "data_scope": data_scope,
        }

    type_count = defaultdict(int)
    day_total = defaultdict(int)
    for date_value, storage_source_type, count in counts:
        date_key = _date_key_from_value(date_value)
        display_code, display_label = resolve_display_source_type(storage_source_type)
        day_total[date_key] += count
        type_count[(date_key, display_code, display_label)] += count

    return {
        "run_id": anchor_id,
        "has_citation_data": True,
        "date_granularity": granularity,
        "items": _build_type_trend_items(
            type_count=type_count,
            day_total=day_total,
            source_type=source_type,
        ),
        "data_scope": data_scope,
    }


# ---------------------------------------------------------------------------
# 信源媒体分布趋势：GET /projects/{project_id}/source-analysis/media-trends
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _MediaFactRow:
    """单条引用事实行的分桶键与原始域名/站点列。

    域名解析与站点展示名归并必须逐行进行（同 ``_load_agg_rows_from_observation_citations``），
    因此只取原始列、在 Python 侧聚合。
    """

    date_key: str
    run_id: int
    domain: str | None
    normalized_domain: str | None
    site_name: str | None
    url: str | None
    normalized_url: str | None


def _load_observation_citation_date_media_facts(
    db: Session,
    scope: ObservationScope,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> list[_MediaFactRow]:
    """显式 run_id：按 ``date(Observation.collected_at)`` 分桶取引用事实行。"""
    if not scope.eligible.run_ids:
        return []
    conditions = _observation_citation_base_conditions(scope)
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at <= end_at)
    date_expr = func.date(Observation.collected_at)
    rows = db.execute(
        select(
            date_expr,
            Observation.run_id,
            ObservationCitation.domain,
            ObservationCitation.normalized_domain,
            ObservationCitation.site_name,
            ObservationCitation.url,
            ObservationCitation.normalized_url,
        )
        .select_from(Observation)
        .join(
            ObservationCitation,
            ObservationCitation.observation_id == Observation.id,
        )
        .where(*conditions)
    ).all()
    facts: list[_MediaFactRow] = []
    for (
        date_value,
        selected_run_id,
        domain,
        normalized_domain,
        site_name,
        url,
        normalized_url,
    ) in rows:
        facts.append(
            _MediaFactRow(
                date_key=_date_key_from_value(date_value),
                run_id=int(selected_run_id),
                domain=domain,
                normalized_domain=normalized_domain,
                site_name=site_name,
                url=url,
                normalized_url=normalized_url,
            )
        )
    return facts


def _load_observation_citation_run_media_facts(
    db: Session,
    scope: ObservationScope,
    *,
    date_by_run: dict[int, str],
) -> list[_MediaFactRow]:
    """未传 run_id / history：按 Run 业务日分桶取引用事实行，无业务日的行丢弃。"""
    if not scope.eligible.run_ids:
        return []
    conditions = _observation_citation_base_conditions(scope)
    rows = db.execute(
        select(
            Observation.run_id,
            ObservationCitation.domain,
            ObservationCitation.normalized_domain,
            ObservationCitation.site_name,
            ObservationCitation.url,
            ObservationCitation.normalized_url,
        )
        .select_from(Observation)
        .join(
            ObservationCitation,
            ObservationCitation.observation_id == Observation.id,
        )
        .where(*conditions)
    ).all()
    facts: list[_MediaFactRow] = []
    for (
        selected_run_id,
        domain,
        normalized_domain,
        site_name,
        url,
        normalized_url,
    ) in rows:
        date_key = date_by_run.get(int(selected_run_id))
        if not date_key:
            continue
        facts.append(
            _MediaFactRow(
                date_key=date_key,
                run_id=int(selected_run_id),
                domain=domain,
                normalized_domain=normalized_domain,
                site_name=site_name,
                url=url,
                normalized_url=normalized_url,
            )
        )
    return facts


def _aggregate_media_trend_counts(
    db: Session,
    rows: list[_MediaFactRow],
) -> tuple[dict[tuple[str, str, str], int], dict[tuple[str, str, str], int], dict[str, int]]:
    """聚合 (日期, 域名, 站点展示名) 引用数、该点最新 Run 与当天全量分母。

    - 站点展示名优先级与站点矩阵一致：规范站点名 → provider ``site_name`` → 规范化 domain。
    - ``run_id`` 只标注数据归属、不参与分组；同一天同一媒体跨 Run 时取最新 Run（max）。
    """
    resolved_rows: list[tuple[str, int, str, str | None]] = []
    for row in rows:
        resolved_domain = _domain_from_citation_row(
            row.normalized_domain or row.domain, row.normalized_url or row.url
        )
        if not resolved_domain:
            continue
        resolved_rows.append(
            (row.date_key, row.run_id, resolved_domain, row.site_name)
        )

    # 一次批量加载本结果涉及的全部 domain 规范名（禁止 N+1）；读路径只读不写。
    canonical_names = load_canonical_site_names(
        db, {resolved_domain for _, _, resolved_domain, _ in resolved_rows}
    )
    media_count: dict[tuple[str, str, str], int] = defaultdict(int)
    media_run: dict[tuple[str, str, str], int] = {}
    day_total: dict[str, int] = defaultdict(int)
    for date_key, selected_run_id, domain, site_name in resolved_rows:
        source_name = (
            canonical_names.get(domain) or (site_name or "").strip() or domain
        )
        key = (date_key, domain, source_name)
        media_count[key] += 1
        day_total[date_key] += 1
        if media_run.get(key, -1) < selected_run_id:
            media_run[key] = selected_run_id
    return media_count, media_run, day_total


def _build_media_trend_items(
    *,
    media_count: dict[tuple[str, str, str], int],
    media_run: dict[tuple[str, str, str], int],
    day_total: dict[str, int],
    source_names: list[str] | None,
    top_n: int,
) -> list[dict[str, Any]]:
    """按天生成媒体占比点：每天取引用次数前 ``top_n``，同日按次数降序、域名与名称升序。"""
    wanted_names = set(source_names) if source_names is not None else None
    points_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for key, link_count in media_count.items():
        date_key, domain, source_name = key
        if wanted_names is not None and source_name not in wanted_names:
            continue
        points_by_day[date_key].append(
            {
                "date": date_key,
                "run_id": media_run[key],
                "domain": domain,
                "source_name": source_name,
                "link_count": link_count,
                "citation_rate": _decimal_str(
                    compute_rate(link_count, day_total[date_key])
                ),
            }
        )
    items: list[dict[str, Any]] = []
    for date_key in sorted(points_by_day):
        points = sorted(
            points_by_day[date_key],
            key=lambda item: (
                -item["link_count"],
                item["domain"],
                item["source_name"],
            ),
        )
        items.extend(points[:top_n])
    return items


def get_source_media_trends(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    prompt_ids: Collection[int] | None = None,
    source_names: list[str] | None = None,
    top_n: int = 10,
) -> dict[str, Any]:
    """按天聚合各信源媒体在当天引用总量中的占比趋势。

    - 分组键为 (日期, 域名, 站点展示名)；``items[].run_id`` 仅标注该点数据所属 Run。
    - 分母为当天全部有效引用数（受 ``platform_codes`` / ``prompt_ids`` / 时间范围约束）；
      ``source_names`` 只收窄输出序列，不改变分母；``top_n`` 只在每天内部截断。
    - 显式 ``run_id``：按 ``Observation.collected_at`` 分桶；
      未传 ``run_id``：按 eligible 业务日分桶，同一业务日多 Run 合并。
    - 某天某媒体引用数为 0 时不返回该点（稀疏，与 ``type-trends`` 一致）。
    """
    platform_codes = _normalize_platform_codes(platform_codes)
    wanted_names = normalize_string_list(source_names)
    _project, scope, data_scope = _resolve_source_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=None,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )
    if not scope.eligible.run_ids:
        return {"items": [], "data_scope": data_scope}

    if run_id is None:
        date_by_run = {
            int(run_key): data_date.isoformat()
            for run_key, data_date in scope.eligible.run_dates
        }
        rows = _load_observation_citation_run_media_facts(
            db, scope, date_by_run=date_by_run
        )
    else:
        rows = _load_observation_citation_date_media_facts(
            db, scope, start_at=start_at, end_at=end_at
        )

    media_count, media_run, day_total = _aggregate_media_trend_counts(db, rows)
    return {
        "items": _build_media_trend_items(
            media_count=media_count,
            media_run=media_run,
            day_total=day_total,
            source_names=wanted_names,
            top_n=top_n,
        ),
        "data_scope": data_scope,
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
    return parsed._replace(scheme=scheme, netloc=lowered_netloc, fragment="").geturl()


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


def _empty_domain_url_host_hint(domain: str):
    """SQL 侧收窄：空 domain 行仅当 URL host 疑似匹配时拉回。"""
    # host 后的合法边界可为 path、port、query、fragment 或 URL 结束。
    hosts = (domain, f"www.{domain}")
    boundaries = ("/", ":", "?", "#")
    patterns = [
        *(f"%://{host}{boundary}%" for host in hosts for boundary in boundaries),
        *(f"%://{host}" for host in hosts),
    ]
    return or_(
        *(ObservationCitation.url.ilike(pattern) for pattern in patterns),
        *(ObservationCitation.normalized_url.ilike(pattern) for pattern in patterns),
    )


def _load_observation_source_url_rows(
    db: Session,
    scope: ObservationScope,
    *,
    requested_domain: str | None = None,
    requested_domains: Collection[str] | None = None,
    include_evidence: bool = False,
    contains_brand: bool | None = None,
):
    """Load ObservationCitation URL rows under ObservationScope."""
    if not scope.eligible.run_ids:
        return []
    conditions = _observation_citation_base_conditions(
        scope, contains_brand=contains_brand
    )
    conditions.extend(
        [
            ObservationCitation.url.is_not(None),
            func.trim(ObservationCitation.url) != "",
        ]
    )
    requested = (
        tuple(dict.fromkeys(requested_domains))
        if requested_domains is not None
        else ((requested_domain,) if requested_domain else ())
    )
    if requested:
        empty_domain = and_(
            or_(
                ObservationCitation.normalized_domain.is_(None),
                func.trim(ObservationCitation.normalized_domain) == "",
            ),
            or_(
                ObservationCitation.domain.is_(None),
                func.trim(ObservationCitation.domain) == "",
            ),
        )
        conditions.append(
            or_(
                *(
                    or_(
                        ObservationCitation.normalized_domain == domain,
                        ObservationCitation.normalized_domain == f"www.{domain}",
                        ObservationCitation.domain == domain,
                        ObservationCitation.domain == f"www.{domain}",
                        and_(empty_domain, _empty_domain_url_host_hint(domain)),
                    )
                    for domain in requested
                )
            )
        )
    columns = [
        ObservationCitation.id,
        ObservationCitation.normalized_domain,
        ObservationCitation.domain,
        ObservationCitation.normalized_url,
        ObservationCitation.url,
        ObservationCitation.title,
    ]
    if include_evidence:
        columns.extend([ObservationCitation.site_name, ObservationCitation.quoted_text])
    columns.append(Observation.platform_code)
    stmt = (
        select(*columns)
        .select_from(Observation)
        .join(
            ObservationCitation,
            ObservationCitation.observation_id == Observation.id,
        )
        .where(*conditions)
        .order_by(ObservationCitation.id.asc())
        .execution_options(yield_per=500)
    )
    return db.execute(stmt)


def iter_source_citation_url_facts(
    db: Session,
    scope: ObservationScope,
    *,
    requested_domain: str | None = None,
    requested_domains: Collection[str] | None = None,
    include_evidence: bool = False,
    contains_brand: bool | None = None,
) -> Iterator[SourceCitationUrlFact]:
    """读取与 source-urls 完全同口径的有效引用 URL 事实。

    统一 URL 规范化、域名字段回退和 URL host 回退，供生成域等只读消费者
    复用，避免再次实现相近但不一致的统计口径。
    contains_brand 非 None 时按 Observation 冻结列过滤品牌导向（True）/
    自然问题（False）的引用，行级口径与指标引擎分池一致。
    """
    rows = _load_observation_source_url_rows(
        db,
        scope,
        requested_domain=requested_domain,
        requested_domains=requested_domains,
        include_evidence=include_evidence,
        contains_brand=contains_brand,
    )
    for row in rows:
        citation_id, normalized_domain_value, domain_value, normalized_url_value, url_value, title_value, *tail = row
        if include_evidence:
            site_name, quoted_text, platform_code = tail
        else:
            site_name = quoted_text = None
            (platform_code,) = tail
        source_url = normalized_url_value or url_value
        normalized_url = _normalize_url(source_url)
        if normalized_url is None:
            continue
        normalized_domain = _domain_from_citation_row(
            normalized_domain_value or domain_value, source_url
        )
        if normalized_domain is None:
            continue
        allowed_domains = requested_domains or ((requested_domain,) if requested_domain else ())
        if allowed_domains and normalized_domain not in allowed_domains:
            continue
        yield SourceCitationUrlFact(
            citation_id=int(citation_id),
            normalized_domain=normalized_domain,
            normalized_url=normalized_url,
            title=title_value,
            site_name=site_name,
            quoted_text=quoted_text,
            platform_code=platform_code,
        )


def load_source_citation_url_facts(
    db: Session,
    scope: ObservationScope,
    *,
    requested_domain: str | None = None,
) -> list[SourceCitationUrlFact]:
    """物化 source-urls API 所需的规范化 URL 事实。"""
    return list(
        iter_source_citation_url_facts(
            db, scope, requested_domain=requested_domain
        )
    )


def _aggregate_source_url_items(
    facts: Collection[SourceCitationUrlFact],
    *,
    base_platform_columns: list[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    aggregated: dict[str, _SourceUrlAgg] = {}
    seen_platforms: set[str] = set()
    for fact in facts:
        platform_key = fact.platform_code or ""
        seen_platforms.add(platform_key)
        agg = aggregated.setdefault(fact.normalized_url, _SourceUrlAgg())
        agg.citation_count += 1
        agg.platform_counts[platform_key] = agg.platform_counts.get(platform_key, 0) + 1
        cleaned_title = (fact.title or "").strip()
        if cleaned_title:
            agg.title_counts[cleaned_title] = agg.title_counts.get(cleaned_title, 0) + 1
            previous_min = agg.title_min_id.get(cleaned_title)
            if previous_min is None or fact.citation_id < previous_min:
                agg.title_min_id[cleaned_title] = fact.citation_id

    platform_columns = list(base_platform_columns)
    extras = sorted(
        code for code in seen_platforms if code not in set(base_platform_columns)
    )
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
    return platform_columns, items


def get_source_urls(
    db: Session,
    run_id: int,
    *,
    domain: str,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """查询运行内指定信源域名的 URL 明细（ObservationCitation）。"""
    run = get_run(db, run_id)
    requested_domain = normalize_domain(domain)
    if not requested_domain:
        raise BusinessException(code=422, message="domain 参数非法")

    _project, scope, data_scope = _resolve_source_observation_scope(
        db,
        run.project_id,
        run_id=run.id,
        run_ids=None,
        platform_codes=None,
        prompt_ids=None,
        start_at=None,
        end_at=None,
    )
    base_columns = list(dict.fromkeys(run.platform_codes or []))
    facts = load_source_citation_url_facts(db, scope, requested_domain=requested_domain)
    platform_columns, items = _aggregate_source_url_items(
        facts,
        base_platform_columns=base_columns,
    )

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
        "data_scope": data_scope,
    }


def get_project_source_urls(
    db: Session,
    project_id: int,
    *,
    domain: str,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    prompt_ids: Collection[int] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """项目级期间 URL 下钻：ObservationScope 内规范化 URL 去重并累加引用次数。

    ``prompt_ids`` 与 source-analysis 同口径：按 ``Observation.prompt_id``
    过滤引用并参与 scope 解析，保证下钻明细与主接口数据一致。
    """
    requested_domain = normalize_domain(domain)
    if not requested_domain:
        raise BusinessException(code=422, message="domain 参数非法")
    platform_codes = _normalize_platform_codes(platform_codes)

    _project, scope, data_scope = _resolve_source_observation_scope(
        db,
        project_id,
        run_id=run_id,
        run_ids=run_ids,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        start_at=start_at,
        end_at=end_at,
    )
    if not scope.eligible.run_ids:
        return {
            "run_id": None,
            "domain": requested_domain,
            "has_citation_data": False,
            "platform_columns": [],
            "urls": {
                "items": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            },
            "data_scope": data_scope,
        }

    selected_run_ids = tuple(scope.eligible.run_ids)
    anchor_id = scope.eligible.anchor_run_id
    run = _resolve_run(db, project_id, run_id=anchor_id) if anchor_id else None
    if run is None:
        return {
            "run_id": None,
            "domain": requested_domain,
            "has_citation_data": False,
            "platform_columns": [],
            "urls": {
                "items": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            },
            "data_scope": data_scope,
        }

    base_columns = _resolve_platform_columns(
        db,
        selected_run_ids=selected_run_ids,
        anchor_run=run,
        platform_codes=list(scope.platform_codes)
        if scope.platform_codes is not None
        else platform_codes,
    )
    facts = load_source_citation_url_facts(
        db,
        scope,
        requested_domain=requested_domain,
    )
    platform_columns, items = _aggregate_source_url_items(
        facts,
        base_platform_columns=base_columns,
    )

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
        "data_scope": data_scope,
    }


def get_source_facts_by_prompt(
    db: Session,
    project_id: int,
    *,
    prompt_ids: Collection[int],
    start_at: datetime | None,
    end_at: datetime | None,
) -> dict[int, dict[str, Any]] | None:
    """周期内各 Prompt 的信源事实：引用数 / 域名数 / 主要来源类型。

    一次 scope 解析 + 一次聚合查询（按 Prompt 分组），供二期报告信源章节批量
    读取，避免逐 Prompt 重复执行完整信源分析（N+1）。
    引用数 / 域名数与信源分析接口同口径：normalized_domain 缺失时回退原始
    domain / URL 主机名归一化，域名无法解析的引用不计入。
    ``scope.prompt_ids`` 只保留项目内有效 Prompt；查询成功时请求范围内的每个
    有效 Prompt 都有条目，无引用以引用数 0 返回（调用方展示为已知零），
    无效 Prompt 不出现在结果。聚合失败返回 None（调用方传播为 unavailable，
    不伪装为零）。
    """
    try:
        _project, scope, _data_scope = _resolve_source_observation_scope(
            db,
            project_id,
            run_id=None,
            run_ids=None,
            platform_codes=None,
            prompt_ids=prompt_ids,
            start_at=start_at,
            end_at=end_at,
        )
        if not scope.eligible.run_ids:
            # 查询成功但周期内无运行：请求范围内有效 Prompt 均为已知零
            if scope.prompt_ids is None:
                return {}
            return {
                int(pid): {"citation_count": 0, "site_count": 0, "source_type_label": "—"}
                for pid in scope.prompt_ids
            }
        conditions = [
            Observation.project_id == project_id,
            Observation.run_id.in_(scope.eligible.run_ids),
            Observation.status == "success",
            Observation.is_valid.is_(True),
            ObservationCitation.is_citation.is_(True),
        ]
        if scope.prompt_ids is not None:
            conditions.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
        rows = db.execute(
            select(
                Observation.prompt_id,
                ObservationCitation.domain,
                ObservationCitation.normalized_domain,
                ObservationCitation.url,
                ObservationCitation.normalized_url,
                ObservationCitation.source_type,
            )
            .select_from(Observation)
            .join(
                ObservationCitation,
                ObservationCitation.observation_id == Observation.id,
            )
            .where(*conditions)
        ).all()

        total: dict[int, int] = {}
        domains: dict[int, set[str]] = {}
        type_counts: dict[int, dict[str, int]] = {}
        for (
            prompt_id,
            domain,
            normalized_domain,
            url,
            normalized_url,
            source_type,
        ) in rows:
            # 与信源分析接口同口径：normalized_domain 缺失时回退原始 domain/URL
            # 主机名归一化；域名无法解析的引用不计入引用数与域名数
            resolved_domain = _domain_from_citation_row(
                normalized_domain or domain, normalized_url or url
            )
            if not resolved_domain:
                continue
            pid = int(prompt_id)
            total[pid] = total.get(pid, 0) + 1
            domains.setdefault(pid, set()).add(resolved_domain)
            bucket = type_counts.setdefault(pid, {})
            bucket[str(source_type or "")] = bucket.get(str(source_type or ""), 0) + 1

        facts: dict[int, dict[str, Any]] = {}
        for pid, count in total.items():
            top_type = (
                max(
                    type_counts[pid],
                    # 并列时以来源类型代码为次级排序键，避免随数据库返回顺序变化
                    key=lambda t: (type_counts[pid][t], t),
                )
                if type_counts.get(pid)
                else None
            )
            _, label = (
                resolve_display_source_type(top_type)
                if top_type
                else ("", "—")
            )
            facts[pid] = {
                "citation_count": count,
                "site_count": len(domains[pid]),
                "source_type_label": label,
            }
        if scope.prompt_ids is not None:
            # 查询成功但个别 Prompt 无引用：补齐零事实，避免调用方显示为未知
            for pid in scope.prompt_ids:
                facts.setdefault(
                    int(pid),
                    {"citation_count": 0, "site_count": 0, "source_type_label": "—"},
                )
        return facts
    except Exception:  # noqa: BLE001 - 聚合失败传播 unavailable，不伪装为零
        return None
