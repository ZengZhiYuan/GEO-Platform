"""二期竞争周期报告第 3 章：作品引用追踪（发布窗口 = 本报告周期）。

口径（设计 §5.1 / §6.3）：
- 作品发布窗口：``TrackedWork.published_at`` 落在当前报告周期；
- 引用窗口：``resolve_citation_query_scope``（投影水位）或实时 complete 等价范围，
  事件按 ``business_at`` 左闭右开聚合；
- 发布来源统计与作品明细均基于发布窗口过滤，不复用“全部库存”汇总；
- query_scope（complete / partial / unavailable）贯穿总览、来源、明细与样例；
  ``partial`` / ``unavailable`` 不得显示为引用数为零。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    AIPlatform,
    TrackedWork,
    WorkCitationEvent,
)
from app.geo_monitoring.reports.competitive_periodic_model import (
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_CONFIGURED,
    SECTION_STATUS_PARTIAL,
    SECTION_STATUS_UNAVAILABLE,
    section_status,
)
from app.geo_monitoring.services.work_citation_projection_read import (
    realtime_complete_scope,
    resolve_citation_query_scope,
)
from app.geo_monitoring.services.work_citation_tracking import (
    _projection_read_enabled,
)

_SAMPLE_LIMIT = 5


def _project_has_any_work(db: Session, project_id: int) -> bool:
    return (
        db.execute(
            select(func.count())
            .select_from(TrackedWork)
            .where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
            )
        ).scalar()
        or 0
    ) > 0


def _load_published_works(
    db: Session, project_id: int, period_start: datetime, period_end: datetime
) -> list[TrackedWork]:
    rows = db.execute(
        select(TrackedWork).where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.published_at.is_not(None),
            TrackedWork.published_at >= period_start,
            TrackedWork.published_at < period_end,
        )
    ).scalars().all()
    return list(rows)


def _load_platform_names(db: Session, codes: set[str]) -> dict[str, str]:
    if not codes:
        return {}
    rows = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code.in_(codes))
    ).scalars().all()
    return {row.platform_code: row.platform_name for row in rows}


def _load_citation_samples(
    db: Session,
    works: list[TrackedWork],
    *,
    scope,
    project_id: int,
    limit: int = _SAMPLE_LIMIT,
) -> list[dict[str, Any]]:
    """有效引用样例：作品/来源/引用时间/URL/平台/Prompt 均来自作品与事件事实。"""
    if not scope.has_calculated_period or not works:
        return []
    work_ids = [w.id for w in works]
    rows = db.execute(
        select(WorkCitationEvent)
        .where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.work_id.in_(work_ids),
            WorkCitationEvent.business_at >= scope.calculated_start,
            WorkCitationEvent.business_at < scope.calculated_end,
        )
        .order_by(WorkCitationEvent.business_at.desc())
        .limit(limit)
    ).scalars().all()
    work_by_id = {w.id: w for w in works}
    prompt_ids = {int(r.prompt_id) for r in rows}
    platform_map = _load_platform_names(db, {str(r.platform_code) for r in rows})
    prompt_rows = db.execute(
        select(func.distinct(WorkCitationEvent.prompt_id)).where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.work_id.in_(work_ids),
        )
    ).scalars().all()
    # Prompt 显示为 ID（不落完整提示词），引用范围提示由 query_scope 覆盖
    _ = prompt_rows
    samples: list[dict[str, Any]] = []
    for row in rows:
        work = work_by_id.get(int(row.work_id))
        if work is None:
            continue
        samples.append(
            {
                "work_title": work.title,
                "source": work.source_name or work.normalized_domain,
                "cited_at": row.business_at.isoformat(),
                "url": work.source_url,
                "platforms": platform_map.get(str(row.platform_code), row.platform_code),
                "prompts": f"Prompt #{int(row.prompt_id)}",
                "query_scope": scope.status,
                "operational_note": None,  # 运营备注由台账章节维护
            }
        )
    _ = prompt_ids
    return samples


def build_work_citation_section(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
) -> dict[str, Any]:
    """第 3 章 context 构建：发布窗口 + 引用窗口 + query_scope 传播。"""
    if not _project_has_any_work(db, project_id):
        return {
            "status": section_status(
                SECTION_STATUS_NOT_CONFIGURED,
                "no_works_configured",
                "尚未登记作品，作品引用追踪暂无可展示内容",
            ).to_dict(),
            "overview": None,
            "source_stats": [],
            "works": [],
            "samples": [],
            "query_scope": None,
        }

    works = _load_published_works(db, project_id, period_start, period_end)
    scope = (
        realtime_complete_scope(period_start, period_end)
        if not _projection_read_enabled()
        else resolve_citation_query_scope(db, project_id, period_start, period_end)
    )

    if scope.status == "unavailable":
        return {
            "status": section_status(
                SECTION_STATUS_UNAVAILABLE,
                "projection_unavailable",
                "作品引用数据尚未计算，无法统计引用事实",
            ).to_dict(),
            "overview": None,
            "source_stats": [],
            "works": [],
            "samples": [],
            "query_scope": scope.to_payload(),
        }
    if scope.status == "partial":
        status = section_status(
            SECTION_STATUS_PARTIAL,
            "projection_range_incomplete",
            f"引用查询范围部分可用（截至 "
            f"{scope.calculated_through.isoformat() if scope.calculated_through else '—'}），"
            f"统计仅覆盖已计算前缀",
        )
    else:
        status = section_status(
            SECTION_STATUS_COMPLETE, "complete", "引用窗口数据完整"
        )

    work_ids = [w.id for w in works]
    analytics: dict[int, dict] = {}
    if scope.has_calculated_period and work_ids:
        from app.geo_monitoring.services.work_citation_projection_read import (
            load_projected_work_analytics,
        )

        analytics = load_projected_work_analytics(
            db, works, project_id=project_id, scope=scope, platform_codes=None
        )

    work_rows: list[dict[str, Any]] = []
    for work in works:
        stat = analytics.get(work.id) or {}
        work_rows.append(
            {
                "id": work.id,
                "title": work.title,
                "source": work.source_name or work.normalized_domain,
                "published_at": (
                    work.published_at.isoformat() if work.published_at else None
                ),
                "citation_count": stat.get("citation_count", 0),
                "platforms": ", ".join(
                    p.get("platform_name", p.get("platform_code", ""))
                    for p in (stat.get("platforms") or [])
                )
                or "—",
                "prompts": (
                    f"{len(stat.get('citing_prompts_preview') or [])} 个"
                    if stat.get("citing_prompt_count")
                    else "—"
                ),
            }
        )

    # 发布来源统计：按作品来源分组（发布窗口内）
    source_groups: dict[str, dict[str, int]] = {}
    for work in works:
        source = work.source_name or work.normalized_domain or "未知来源"
        group = source_groups.setdefault(
            source, {"work_count": 0, "cited_work_count": 0, "citation_count": 0}
        )
        group["work_count"] += 1
        stat = analytics.get(work.id) or {}
        count = int(stat.get("citation_count") or 0)
        group["citation_count"] += count
        if count > 0:
            group["cited_work_count"] += 1
    source_stats = [
        {
            "source": source,
            "work_count": group["work_count"],
            "cited_work_count": group["cited_work_count"],
            "citation_count": group["citation_count"],
            "data_scope": scope.status,
        }
        for source, group in sorted(
            source_groups.items(), key=lambda kv: -kv[1]["citation_count"]
        )
    ]

    overview = {
        "work_count": len(works),
        "citation_count": sum(
            int((analytics.get(w.id) or {}).get("citation_count") or 0)
            for w in works
        ),
        "query_scope": scope.to_payload(),
        "related_prompt_count": None,  # Prompt 级事实由作品明细覆盖
        # 返稿事实统一来自作品表：发布窗口即返稿窗口（决策：不另建返稿台账表）
        "delivery_basis": "tracked_work.published_at",
        "delivery_count": len(works),
    }

    return {
        "status": status.to_dict(),
        "overview": overview,
        "source_stats": source_stats,
        "works": work_rows,
        "samples": _load_citation_samples(
            db, works, scope=scope, project_id=project_id
        ),
        "query_scope": scope.to_payload(),
    }


# ---------- 3.4 作品引用总结与行动建议（自动计算，非人工录入） ----------


def _citation_day_counts(
    db: Session,
    *,
    project_id: int,
    work_ids: list[int],
    calculated_start: datetime,
    calculated_end: datetime,
) -> list[tuple[Any, int]]:
    """引用事件按日聚合（business_at 计算窗口内），供趋势推导。"""
    rows = db.execute(
        select(
            WorkCitationEvent.stat_date,
            func.count(WorkCitationEvent.id),
        )
        .where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.work_id.in_(work_ids),
            WorkCitationEvent.business_at >= calculated_start,
            WorkCitationEvent.business_at < calculated_end,
        )
        .group_by(WorkCitationEvent.stat_date)
        .order_by(WorkCitationEvent.stat_date)
    ).all()
    return [(row[0], int(row[1])) for row in rows]


def _trend_from_day_counts(
    day_counts: list[tuple[Any, int]],
    *,
    window_start: datetime,
    window_end: datetime,
) -> dict[str, Any]:
    """趋势方向：按完整窗口日序列（含零引用日）切半比较。

    零引用日保留在窗口内，避免“前半均为零”被误判为持平。
    """
    window_days = (window_end.date() - window_start.date()).days
    by_day = {day: count for day, count in day_counts}
    counts: list[int] = []
    day = window_start.date()
    for _ in range(max(window_days, 0)):
        counts.append(by_day.get(day, 0))
        day += timedelta(days=1)
    total = sum(counts)
    if len(counts) < 2 or total == 0:
        return {
            "direction": "flat",
            "label": "引用数据不足或无引用，暂无趋势",
            "first_half": 0,
            "second_half": 0,
            "days_with_citations": len(day_counts),
            "window_days": len(counts),
        }
    mid = len(counts) // 2
    first = sum(counts[:mid])
    second = sum(counts[mid:])
    if second > first:
        direction, label = "up", "上升"
    elif second < first:
        direction, label = "down", "下降"
    else:
        direction, label = "flat", "持平"
    return {
        "direction": direction,
        "label": label,
        "first_half": first,
        "second_half": second,
        "days_with_citations": len(day_counts),
        "window_days": len(counts),
    }


def _rule_suggestions(
    *,
    overview: dict[str, Any],
    works: list[dict[str, Any]],
    source_stats: list[dict[str, Any]],
    trend: dict[str, Any],
    scope_status: str,
) -> list[str]:
    """规则化行动建议：每条可追溯到作品引用事实（固定句式，不调用 LLM）。"""
    suggestions: list[str] = []
    work_count = int(overview.get("work_count") or 0)
    citation_count = int(overview.get("citation_count") or 0)
    if work_count == 0:
        suggestions.append("本报告周期内无已发布作品，暂无引用事实可总结。")
        return suggestions
    cited_count = sum(1 for w in works if int(w.get("citation_count") or 0) > 0)
    if citation_count == 0:
        suggestions.append(
            f"本报告周期发布的 {work_count} 篇作品均未被引用，建议核查作品收录状态与内容相关性。"
        )
    else:
        rate = cited_count / work_count
        if rate < 0.5:
            suggestions.append(
                f"仅 {cited_count}/{work_count} 篇作品被引用（引用率 {rate:.0%}），"
                f"建议聚焦高引用来源与内容方向。"
            )
        if source_stats:
            top = source_stats[0]
            share = int(top.get("citation_count") or 0) / citation_count
            if share >= 0.5:
                suggestions.append(
                    f"引用主要来自「{top['source']}」（占比 {share:.0%}），"
                    f"建议评估扩展其他发布渠道。"
                )
        if trend["direction"] == "up":
            suggestions.append(
                f"引用呈上升趋势（前半 {trend['first_half']} 次 → 后半 {trend['second_half']} 次），"
                f"建议维持当前投放节奏。"
            )
        elif trend["direction"] == "down":
            suggestions.append(
                f"引用呈下降趋势（前半 {trend['first_half']} 次 → 后半 {trend['second_half']} 次），"
                f"建议复盘投放渠道与内容质量。"
            )
    if scope_status == "partial":
        suggestions.append(
            "引用查询范围仅覆盖部分周期，建议等待引用投影完成后复核本节结论。"
        )
    return suggestions


def _summary_sentences(
    *,
    overview: dict[str, Any],
    source_stats: list[dict[str, Any]],
    trend: dict[str, Any],
) -> list[str]:
    """固定叙述总结（可审计句式，不调用 LLM）。"""
    sentences: list[str] = []
    work_count = int(overview.get("work_count") or 0)
    citation_count = int(overview.get("citation_count") or 0)
    sentences.append(f"本报告周期发布作品 {work_count} 篇，共被引用 {citation_count} 次。")
    if source_stats:
        top = source_stats[0]
        sentences.append(
            f"引用主要来自「{top['source']}」（作品 {top['work_count']} 篇、引用 {top['citation_count']} 次）。"
        )
    if citation_count > 0 and trend["direction"] != "flat":
        sentences.append(
            f"引用趋势{trend['label']}（前半 {trend['first_half']} 次 → 后半 {trend['second_half']} 次）。"
        )
    return sentences


def build_work_citation_summary_section(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
) -> dict[str, Any]:
    """3.4 作品引用总结与行动建议：全部来自作品引用追踪计算数据。

    复用 ``build_work_citation_section`` 的 overview / source_stats / works 与
    引用事件日聚合；建议为规则化固定句式，每条可追溯到对应事实。
    LLM 自由文本总结为可选异步扩展（文档记录），不进入本渲染链路。
    """
    section = build_work_citation_section(db, project_id, period_start, period_end)
    section_status_obj = section["status"]
    if section_status_obj["status"] == SECTION_STATUS_NOT_CONFIGURED:
        return {
            "status": section_status_obj,
            "summary": [],
            "suggestions": [],
            "trend": None,
            "basis": "作品引用追踪计算数据（summary / 趋势），非人工录入",
        }
    if section_status_obj["status"] == SECTION_STATUS_UNAVAILABLE:
        return {
            "status": section_status_obj,
            "summary": [],
            "suggestions": [],
            "trend": None,
            "basis": "作品引用追踪计算数据（summary / 趋势），非人工录入",
        }
    overview = section["overview"] or {}
    works = section["works"] or []
    source_stats = section["source_stats"] or []
    query_scope = section["query_scope"] or {}
    scope_status = str(query_scope.get("status") or "complete")
    calculated_period = query_scope.get("calculated_period") or {}

    trend: dict[str, Any] | None = None
    if works and calculated_period:
        calc_start = datetime.fromisoformat(calculated_period["start_at"])
        calc_end = datetime.fromisoformat(calculated_period["end_at"])
        day_counts = _citation_day_counts(
            db,
            project_id=project_id,
            work_ids=[int(w["id"]) for w in works if w.get("id")],
            calculated_start=calc_start,
            calculated_end=calc_end,
        )
        trend = _trend_from_day_counts(
            day_counts, window_start=calc_start, window_end=calc_end
        )

    suggestions = _rule_suggestions(
        overview=overview,
        works=works,
        source_stats=source_stats,
        trend=trend or {"direction": "flat", "first_half": 0, "second_half": 0},
        scope_status=scope_status,
    )
    summary = _summary_sentences(
        overview=overview, source_stats=source_stats, trend=trend or {}
    )
    return {
        "status": section_status_obj,
        "summary": summary,
        "suggestions": suggestions,
        "trend": trend,
        "basis": "作品引用追踪计算数据（summary / 趋势），非人工录入",
    }

