"""四维骨架清单：在分类完成屏障后一次性、幂等地构造 combo 输入快照。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from dataclasses import replace
from typing import Any, Mapping, Sequence

from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.skeleton.citations import SourceGroup
from app.geo_generate.services.skeleton.scoring import (
    CitationMetrics,
    ScoredUrl,
    champion_fetch_candidates,
    rank_global_champions,
    score_source_urls,
    select_cross_source_type_urls,
)

_SELECTION_VERSION = "skeleton_dimensions_v1"
_CHAMPION_MAX_GAP = Decimal("5.000")
_CHAMPION_MAX_RANK = 3


def source_scored_urls(source: SourceGroup) -> list[ScoredUrl]:
    """将一次引用快照转换为带单信源评分的 URL 候选。"""
    source_metrics = CitationMetrics(
        citation_count=source.citation_count,
        prompt_coverage_count=source.prompt_coverage_count,
        platform_coverage_count=source.platform_coverage_count,
        run_coverage_count=source.run_coverage_count,
    )
    return score_source_urls(
        [
            ScoredUrl(
                normalized_domain=source.normalized_domain,
                normalized_url=item.normalized_url,
                url=item.url,
                title=item.title,
                metrics=CitationMetrics(
                    citation_count=item.citation_count,
                    prompt_coverage_count=item.prompt_coverage_count,
                    platform_coverage_count=len(item.ai_platform_counts),
                    run_coverage_count=item.run_coverage_count,
                ),
                source_metrics=source_metrics,
                ai_platform_counts=dict(item.ai_platform_counts),
                quoted_texts=list(item.quoted_texts),
            )
            for item in source.urls
        ]
    )


def _url_item(row: Any, *, score: str | Decimal | None = None) -> dict[str, Any]:
    source_score = score if score is not None else getattr(row, "source_score", None)
    return {
        "url": str(row.url),
        "normalized_url": str(row.normalized_url),
        "normalized_domain": getattr(row, "normalized_domain", None),
        "title": row.title,
        "citation_count": int(row.citation_count or 0),
        "prompt_coverage_count": int(row.prompt_coverage_count or 0),
        "run_coverage_count": int(row.run_coverage_count or 0),
        "ai_platform_counts": dict(row.ai_platform_counts or {}),
        "quoted_texts": list(row.quoted_texts or []),
        "article_type_code": row.article_type_code,
        "source_score": str(source_score) if source_score is not None else None,
        "global_score": (
            str(getattr(row, "global_score", None))
            if getattr(row, "global_score", None) is not None
            else None
        ),
    }


def _score_item(item: Any, *, domain: str, source_metrics: CitationMetrics) -> ScoredUrl:
    return ScoredUrl(
        normalized_domain=domain,
        normalized_url=str(item.normalized_url),
        url=str(item.url),
        title=item.title,
        metrics=CitationMetrics(
            citation_count=int(item.citation_count or 0),
            prompt_coverage_count=int(item.prompt_coverage_count or 0),
            platform_coverage_count=len(item.ai_platform_counts or {}),
            run_coverage_count=int(item.run_coverage_count or 0),
        ),
        source_metrics=source_metrics,
        source_score=(
            Decimal(str(item.source_score))
            if item.source_score is not None
            else None
        ),
        score_breakdown=dict(item.source_score_breakdown or {}),
        ai_platform_counts=dict(item.ai_platform_counts or {}),
        quoted_texts=list(item.quoted_texts or []),
    )


def _snapshot(
    *,
    dimension: str,
    urls: Sequence[dict[str, Any]],
    candidates: Sequence[dict[str, Any]] | None = None,
    selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "analysis_dimension": dimension,
        "selection_strategy_version": _SELECTION_VERSION,
        "champion_max_gap": str(_CHAMPION_MAX_GAP),
        "champion_max_rank": _CHAMPION_MAX_RANK,
        "urls": list(urls),
        "candidates": list(candidates if candidates is not None else urls),
        "selection": selection or {},
    }


def build_dimension_task_rows(
    *,
    run_id: int,
    tenant_id: int | None,
    params: Mapping[str, Any],
    classification_rows: Sequence[Any],
    classification_snapshots: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """从已持久化分类行生成四类 combo 行；分类失败行只保留冠军候选。"""
    by_domain: dict[str, list[Any]] = defaultdict(list)
    for row in classification_rows:
        if getattr(row, "is_deleted", False):
            continue
        by_domain[str(row.normalized_domain)].append(row)
    row_by_domain_url = {
        domain: {str(row.normalized_url): row for row in domain_rows}
        for domain, domain_rows in by_domain.items()
    }

    source_metrics_by_domain: dict[str, CitationMetrics] = {}
    project_metrics = CitationMetrics(
        citation_count=0,
        prompt_coverage_count=int(params.get("project_prompt_coverage_count") or 0),
        platform_coverage_count=int(params.get("project_platform_coverage_count") or 0),
        run_coverage_count=int(params.get("project_run_coverage_count") or 0),
    )
    for domain, rows in by_domain.items():
        snapshot = classification_snapshots.get(domain, {})
        raw = dict(snapshot.get("source_metrics") or {})
        source_metrics_by_domain[domain] = CitationMetrics(
            citation_count=int(raw.get("citation_count") or sum(int(r.citation_count or 0) for r in rows)),
            prompt_coverage_count=int(raw.get("prompt_coverage_count") or 0),
            platform_coverage_count=int(raw.get("platform_coverage_count") or 0),
            run_coverage_count=int(raw.get("run_coverage_count") or 0),
        )

    scored_by_domain: dict[str, list[ScoredUrl]] = {}
    for domain, rows in by_domain.items():
        source_metrics = source_metrics_by_domain[domain]
        ranked = sorted(
            (
                _score_item(row, domain=domain, source_metrics=source_metrics)
                for row in rows
                if row.source_score is not None
            ),
            key=lambda item: (
                -Decimal(str(item.source_score or 0)),
                -item.metrics.citation_count,
                -item.metrics.prompt_coverage_count,
                -item.metrics.platform_coverage_count,
                -item.metrics.run_coverage_count,
                item.normalized_url,
            ),
        )
        scored_by_domain[domain] = [
            replace(item, rank=index)
            for index, item in enumerate(ranked, start=1)
        ]

    rows: list[dict[str, Any]] = []
    next_dispatch_at = now
    for domain in sorted(by_domain):
        typed: dict[str, list[Any]] = defaultdict(list)
        for item in by_domain[domain]:
            if item.article_type_code:
                typed[str(item.article_type_code)].append(item)
        for type_code in sorted(typed):
            article_type = get_skeleton_article_type(type_code)
            if article_type is None:
                continue
            items = typed[type_code]
            rows.append(
                _task_row(
                    run_id=run_id,
                    tenant_id=tenant_id,
                    dimension="source_type",
                    normalized_domain=domain,
                    site_name=items[0].site_name or domain,
                    article_type_code=type_code,
                    article_type_name=article_type.name,
                    snapshot=_snapshot(
                        dimension="source_type",
                        urls=[_url_item(item) for item in items],
                    ),
                    next_dispatch_at=next_dispatch_at,
                )
            )

    typed_all: dict[str, list[ScoredUrl]] = defaultdict(list)
    for domain, domain_rows in by_domain.items():
        for item in domain_rows:
            if item.article_type_code and item.source_score is not None:
                typed_all[str(item.article_type_code)].append(
                    _score_item(item, domain=domain, source_metrics=source_metrics_by_domain[domain])
                )
    select_k = max(1, int(params.get("select_k") or 1))
    for type_code in sorted(typed_all):
        candidates = typed_all[type_code]
        if len({item.normalized_domain for item in candidates}) < 2:
            continue
        selection = select_cross_source_type_urls(candidates, select_k=select_k)
        article_type = get_skeleton_article_type(type_code)
        if article_type is None or len({item.normalized_domain for item in selection.selected}) < 2:
            continue
        selected_urls = [
            _scored_snapshot(item, row_by_domain_url[item.normalized_domain])
            for item in selection.selected
        ]
        rows.append(
            _task_row(
                run_id=run_id,
                tenant_id=tenant_id,
                dimension="cross_source_type",
                normalized_domain=None,
                site_name=None,
                article_type_code=type_code,
                article_type_name=article_type.name,
                snapshot=_snapshot(
                    dimension="cross_source_type",
                    urls=selected_urls,
                    candidates=[
                        _scored_snapshot(item, row_by_domain_url[item.normalized_domain])
                        for item in candidates
                    ],
                    selection={
                        "k_requested": select_k,
                        "k_effective": selection.k_effective,
                        "per_source_cap": selection.per_source_cap,
                        "representative_urls": list(selection.representative_urls),
                        "selected_urls": [item.normalized_url for item in selection.selected],
                        "rejected_urls": [item.normalized_url for item in selection.rejected],
                        "rejection_reasons": dict(selection.rejection_reasons),
                    },
                ),
                next_dispatch_at=next_dispatch_at,
            )
        )

    source_winners: list[ScoredUrl] = []
    for domain in sorted(scored_by_domain):
        ranked = scored_by_domain[domain]
        if not ranked:
            continue
        winner = ranked[0]
        source_winners.append(winner)
        candidates = champion_fetch_candidates(
            ranked, _CHAMPION_MAX_GAP, _CHAMPION_MAX_RANK
        )
        rows.append(
            _task_row(
                run_id=run_id,
                tenant_id=tenant_id,
                dimension="source_champion",
                normalized_domain=domain,
                site_name=(by_domain[domain][0].site_name or domain),
                article_type_code=None,
                article_type_name=None,
                snapshot=_snapshot(
                    dimension="source_champion",
                    urls=[_scored_snapshot(item, row_by_domain_url[domain]) for item in candidates],
                    candidates=[_scored_snapshot(item, row_by_domain_url[domain]) for item in ranked],
                    selection={"original_champion": winner.normalized_url},
                ),
                next_dispatch_at=next_dispatch_at,
            )
        )

    if len(source_winners) >= 2:
        global_ranked = rank_global_champions(source_winners, project_metrics=project_metrics)
        winner_by_domain = {item.normalized_domain: item for item in source_winners}
        rows.append(
            _task_row(
                run_id=run_id,
                tenant_id=tenant_id,
                dimension="global_champion",
                normalized_domain=None,
                site_name=None,
                article_type_code=None,
                article_type_name=None,
                snapshot=_snapshot(
                    dimension="global_champion",
                    urls=[
                        _scored_snapshot(item, row_by_domain_url[item.normalized_domain])
                        for item in champion_fetch_candidates(
                            global_ranked, _CHAMPION_MAX_GAP, _CHAMPION_MAX_RANK
                        )
                    ],
                    candidates=[
                        _scored_snapshot(item, row_by_domain_url[item.normalized_domain])
                        for item in global_ranked
                    ],
                    selection={
                        "original_champion": global_ranked[0].normalized_url,
                        "source_winners": {
                            domain: winner.normalized_url
                            for domain, winner in winner_by_domain.items()
                        },
                    },
                ),
                next_dispatch_at=next_dispatch_at,
            )
        )
    return rows


def _scored_snapshot(
    item: ScoredUrl, source_rows: Mapping[str, Any]
) -> dict[str, Any]:
    row = source_rows.get(item.normalized_url)
    if row is not None and hasattr(row, "citation_count"):
        result = _url_item(row, score=item.source_score)
    else:
        result = {
            "url": item.url,
            "normalized_url": item.normalized_url,
            "normalized_domain": item.normalized_domain,
            "title": item.title,
            "citation_count": item.metrics.citation_count,
            "prompt_coverage_count": item.metrics.prompt_coverage_count,
            "run_coverage_count": item.metrics.run_coverage_count,
            "ai_platform_counts": dict(item.ai_platform_counts),
            "quoted_texts": list(item.quoted_texts),
            "article_type_code": None,
            "source_score": str(item.source_score) if item.source_score is not None else None,
        }
    result["global_score"] = str(item.global_score) if item.global_score is not None else None
    result["rank"] = item.rank
    result["score_breakdown"] = item.score_breakdown or {}
    return result


def _task_row(
    *,
    run_id: int,
    tenant_id: int | None,
    dimension: str,
    normalized_domain: str | None,
    site_name: str | None,
    article_type_code: str | None,
    article_type_name: str | None,
    snapshot: dict[str, Any],
    next_dispatch_at: datetime,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "tenant_id": tenant_id,
        "kind": "combo",
        "analysis_dimension": dimension,
        "normalized_domain": normalized_domain,
        "site_name": site_name,
        "article_type_code": article_type_code,
        "article_type_name": article_type_name,
        "input_snapshot": snapshot,
        "status": "pending",
        "next_dispatch_at": next_dispatch_at,
    }


__all__ = ["build_dimension_task_rows", "source_scored_urls"]
