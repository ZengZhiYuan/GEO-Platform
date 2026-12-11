"""二期竞争周期报告第 3 章：作品引用追踪（发布窗口 = 本报告周期）。

口径（设计 §5.1 / §6.3）：
- 作品发布窗口：``TrackedWork.published_at`` 落在当前报告周期；
- 引用窗口：``resolve_citation_query_scope``（投影水位）或实时 complete 等价范围，
  事件按 ``business_at`` 左闭右开聚合；
- 发布来源统计与作品明细均基于发布窗口过滤，不复用“全部库存”汇总；
- 有效引用样本按作品聚合：窗口内有引用事件即入样（不要求本周发布）；
- query_scope（complete / partial / unavailable）贯穿总览、来源、明细与样例；
  ``partial`` / ``unavailable`` 不得显示为引用数为零。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    AIPlatform,
    Prompt,
    TrackedWork,
    WorkCitationDaily,
    WorkCitationEvent,
)
from app.geo_monitoring.reports.competitive_periodic_model import (
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_CONFIGURED,
    SECTION_STATUS_PARTIAL,
    SECTION_STATUS_UNAVAILABLE,
    format_local_datetime,
    section_status,
)
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.work_citation_projection_read import (
    ResolvedCitationQueryScope,
    resolve_citation_query_scope,
    resolve_realtime_citation_query_scope,
)
from app.geo_monitoring.services.work_citation_tracking import (
    _projection_read_enabled,
)

_SAMPLE_LIMIT = 5
_UTC = ZoneInfo("UTC")


def _coerce_to_timezone(value: datetime | None, timezone: str) -> datetime | None:
    """naive 输入按项目时区解释（与 ``format_local_datetime`` 口径一致）。

    SQLite 回读 timezone-aware 列为 naive，报告周期边界为带时区 datetime；
    统一归一到项目时区后再比较，避免 offset-naive / offset-aware 混比。
    """
    if value is None:
        return None
    zone = ZoneInfo(timezone)
    if value.tzinfo is None:
        return value.replace(tzinfo=zone)
    return value.astimezone(zone)


def _frozen_citation_scope(
    period_start: datetime, period_end: datetime
) -> ResolvedCitationQueryScope:
    """强制再生冻结模式：引用范围固定为请求周期（不解析实时投影水位）。

    事件统计进一步按冻结 Run 集合过滤（见 ``run_ids`` 透传），周期内新增
    Run / 引用事件 / 补投影都不会改变再生报告的作品引用章节。
    """
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=_UTC)
        return value.astimezone(_UTC)

    start_utc = _utc(period_start)
    end_utc = _utc(period_end)
    return ResolvedCitationQueryScope(
        requested_start=start_utc,
        requested_end=end_utc,
        calculated_start=start_utc,
        calculated_end=end_utc,
        status="complete",
        reason=None,
        calculated_through=None,
    )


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


def _load_sample_facts(
    db: Session,
    work_ids: list[int],
    *,
    scope,
    project_id: int,
    run_ids: tuple[int, ...] | None = None,
) -> dict[int, dict[str, Any]]:
    """样例作品的引用事实聚合：事件数 / 关联 Prompt 数 / 平台名 / 首末引用时间。

    事件口径与样例一致（business_at 计算窗口内）；平台名同样限定
    business_at 计算窗口（采样前 work_ids 一次性查询，转平台名），
    保证「覆盖平台」与 event_count 同口径。
    """
    if not scope.has_calculated_period or not work_ids:
        return {}
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.work_id.in_(work_ids),
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    actual_event = WorkCitationEvent.actual_matched_citation_count > 0
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            func.count(WorkCitationEvent.id),
            func.count(func.distinct(WorkCitationEvent.prompt_id)),
            func.min(WorkCitationEvent.business_at),
            func.max(WorkCitationEvent.business_at),
            func.sum(case((actual_event, 1), else_=0)),
            func.min(
                case((actual_event, WorkCitationEvent.business_at))
            ),
            func.max(
                case((actual_event, WorkCitationEvent.business_at))
            ),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id)
    ).all()
    facts: dict[int, dict[str, Any]] = {}
    for (
        work_id,
        event_count,
        prompt_count,
        first_at,
        last_at,
        actual_event_count,
        actual_first_at,
        actual_last_at,
    ) in rows:
        facts[int(work_id)] = {
            "event_count": int(event_count),
            "prompt_count": int(prompt_count),
            "first_cited_at": first_at.isoformat() if first_at is not None else None,
            "last_cited_at": last_at.isoformat() if last_at is not None else None,
            "actual_event_count": int(actual_event_count or 0),
            "actual_first_cited_at": (
                actual_first_at.isoformat() if actual_first_at is not None else None
            ),
            "actual_last_cited_at": (
                actual_last_at.isoformat() if actual_last_at is not None else None
            ),
        }
    platform_codes = {
        str(code)
        for code in db.execute(
            select(func.distinct(WorkCitationEvent.platform_code)).where(*conditions)
        ).scalars().all()
        if code is not None
    }
    platform_map = _load_platform_names(db, platform_codes)
    for work_id, code in db.execute(
        select(WorkCitationEvent.work_id, WorkCitationEvent.platform_code)
        .where(*conditions)
        .distinct()
    ).all():
        if code is None:
            continue
        work_facts = facts.setdefault(int(work_id), {})
        names = work_facts.setdefault("platform_names", [])
        name = platform_map.get(str(code), str(code))
        if name not in names:
            names.append(name)
    for work_facts in facts.values():
        work_facts["platform_names"] = sorted(work_facts.get("platform_names") or [])
    return facts


def _load_cited_works(
    db: Session,
    *,
    project_id: int,
    scope,
    run_ids: tuple[int, ...] | None = None,
) -> dict[int, TrackedWork]:
    """计算窗口内有引用事件的作品（含上周之前发布的），work_id -> TrackedWork。"""
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    work_ids = [
        int(row[0])
        for row in db.execute(
            select(func.distinct(WorkCitationEvent.work_id)).where(*conditions)
        ).all()
    ]
    if not work_ids:
        return {}
    works = db.execute(
        select(TrackedWork).where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.id.in_(work_ids),
        )
    ).scalars().all()
    return {w.id: w for w in works}


def _load_prompt_texts(
    db: Session,
    *,
    project_id: int,
    scope,
    run_ids: tuple[int, ...] | None = None,
    work_ids: list[int],
) -> dict[int, list[str]]:
    """每作品窗口内涉及问题：去重 prompt_id 的完整 prompt_text（按首次引用时间排序）。"""
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.work_id.in_(work_ids),
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.prompt_id,
            func.min(WorkCitationEvent.business_at),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.prompt_id)
        .order_by(
            WorkCitationEvent.work_id,
            func.min(WorkCitationEvent.business_at),
            WorkCitationEvent.prompt_id,
        )
    ).all()
    prompt_ids = {int(row[1]) for row in rows}
    prompt_map: dict[int, str] = {}
    if prompt_ids:
        prompt_map = {
            int(pid): text
            for pid, text in db.execute(
                select(Prompt.id, Prompt.prompt_text).where(
                    Prompt.id.in_(tuple(prompt_ids))
                )
            ).all()
        }
    result: dict[int, list[str]] = {}
    for work_id, prompt_id, _first_at in rows:
        result.setdefault(int(work_id), []).append(
            prompt_map.get(int(prompt_id)) or f"Prompt #{int(prompt_id)}"
        )
    return result


def _load_citation_samples(
    db: Session,
    *,
    scope,
    project_id: int,
    timezone: str = "Asia/Shanghai",
    period_start: datetime,
    period_end: datetime,
    limit: int = _SAMPLE_LIMIT,
    run_ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    """有效引用样本：计算窗口内有引用事件的作品，按引用次数降序取前 ``limit``。

    作品口径不要求本周发布（含上周之前发布、本周仍被引用的作品）；
    每条样本展示发布平台 / 发布时间（非本周新发标注）/ URL / 引用平台 / 问题清单。
    """
    if not scope.has_calculated_period:
        return []
    cited = _load_cited_works(db, project_id=project_id, scope=scope, run_ids=run_ids)
    if not cited:
        return []
    work_ids = list(cited)
    facts = _load_sample_facts(
        db, work_ids, scope=scope, project_id=project_id, run_ids=run_ids
    )
    questions_by_work = _load_prompt_texts(
        db, project_id=project_id, scope=scope, run_ids=run_ids, work_ids=work_ids
    )
    rows: list[dict[str, Any]] = []
    start_tz = _coerce_to_timezone(period_start, timezone)
    end_tz = _coerce_to_timezone(period_end, timezone)
    for work_id, work in cited.items():
        f = facts.get(work_id) or {}
        published = work.published_at
        published_tz = _coerce_to_timezone(published, timezone)
        questions = questions_by_work.get(work_id) or []
        rows.append(
            {
                "work_id": work.id,
                "work_title": work.title,
                "publish_platform": work.source_name or work.normalized_domain,
                "published_at": format_local_datetime(published, timezone),
                "not_published_this_period": bool(
                    published_tz is not None
                    and not (start_tz <= published_tz < end_tz)
                ),
                "url": work.source_url,
                "citing_platforms": sorted(f.get("platform_names") or []),
                "question_count": len(questions),
                "questions": questions,
                "citation_count": int(f.get("event_count") or 0),
                "actual_citation_count": int(f.get("actual_event_count") or 0),
                "last_cited_at": format_local_datetime(f.get("last_cited_at"), timezone),
                "actual_last_cited_at": format_local_datetime(
                    f.get("actual_last_cited_at"), timezone
                ),
                "query_scope": scope.status,
            }
        )
    rows.sort(
        key=lambda r: (
            -r["citation_count"],
            facts.get(r["work_id"], {}).get("last_cited_at") or "",
            r["work_id"],
        )
    )
    return rows[:limit]


def _load_daily_citation_analytics(
    db: Session,
    works: list[TrackedWork],
    *,
    project_id: int,
    scope,
    timezone: str,
) -> dict[int, dict]:
    """日汇总表引用事实聚合（stat_date 落在计算窗口内，项目本地日期）。

    daily 与 event 由同一投影写入、口径一致；双表查询用于防御单表数据缺失
    （如事件行被重建清理而日桶仍在）。合并时取两者较大值，绝不累加，避免
    同一引用事实被重复计数。
    """
    if not scope.has_calculated_period or not works:
        return {}
    zone = ZoneInfo(timezone)
    start_date = scope.calculated_start.astimezone(zone).date()
    end_date = scope.calculated_end.astimezone(zone).date()
    conditions = [
        WorkCitationDaily.project_id == project_id,
        WorkCitationDaily.work_id.in_([w.id for w in works]),
        WorkCitationDaily.stat_date >= start_date,
        WorkCitationDaily.stat_date < end_date,
    ]
    rows = db.execute(
        select(
            WorkCitationDaily.work_id,
            func.sum(WorkCitationDaily.citation_count),
            func.sum(WorkCitationDaily.actual_citation_count),
        )
        .where(*conditions)
        .group_by(WorkCitationDaily.work_id)
    ).all()
    result: dict[int, dict] = {
        int(work_id): {
            "citation_count": int(count or 0),
            "actual_citation_count": int(actual_count or 0),
            "platform_codes": [],
            "actual_platform_codes": [],
        }
        for work_id, count, actual_count in rows
    }
    platform_rows = db.execute(
        select(WorkCitationDaily.work_id, WorkCitationDaily.platform_code)
        .where(*conditions)
        .distinct()
    ).all()
    for work_id, platform_code in platform_rows:
        if platform_code is None:
            continue
        result.setdefault(
            int(work_id),
            {
                "citation_count": 0,
                "actual_citation_count": 0,
                "platform_codes": [],
                "actual_platform_codes": [],
            },
        )["platform_codes"].append(str(platform_code))
    actual_platform_rows = db.execute(
        select(WorkCitationDaily.work_id, WorkCitationDaily.platform_code)
        .where(*conditions, WorkCitationDaily.actual_citation_count > 0)
        .distinct()
    ).all()
    for work_id, platform_code in actual_platform_rows:
        if platform_code is None:
            continue
        result.setdefault(
            int(work_id),
            {
                "citation_count": 0,
                "actual_citation_count": 0,
                "platform_codes": [],
                "actual_platform_codes": [],
            },
        )["actual_platform_codes"].append(str(platform_code))
    return result


def _merge_daily_into_analytics(
    analytics: dict[int, dict],
    daily_analytics: dict[int, dict],
    *,
    db: Session,
) -> None:
    """把日汇总表事实并入事件分析（原地修改）：计数取较大值、平台并集去重。"""
    all_codes = {
        code
        for daily in daily_analytics.values()
        for code in daily["platform_codes"] + daily["actual_platform_codes"]
    }
    name_map = _load_platform_names(db, all_codes)
    for work_id, daily in daily_analytics.items():
        stat = analytics.setdefault(
            int(work_id),
            {
                "citation_count": 0,
                "actual_citation_count": 0,
                "citing_prompt_count": 0,
                "actual_citing_prompt_count": 0,
                "platforms": [],
            },
        )
        stat["citation_count"] = max(
            int(stat.get("citation_count") or 0), daily["citation_count"]
        )
        stat["actual_citation_count"] = max(
            int(stat.get("actual_citation_count") or 0),
            daily["actual_citation_count"],
        )
        existing = {
            p.get("platform_code"): p for p in (stat.get("platforms") or [])
        }
        for code in daily["platform_codes"]:
            if code not in existing:
                existing[code] = {
                    "platform_code": code,
                    "platform_name": name_map.get(code, code),
                    "actual_citation_count": 0,
                }
                stat.setdefault("platforms", []).append(existing[code])
        for code in daily["actual_platform_codes"]:
            target = existing.get(code)
            if target is None:
                target = {
                    "platform_code": code,
                    "platform_name": name_map.get(code, code),
                    "actual_citation_count": 0,
                }
                stat.setdefault("platforms", []).append(target)
                existing[code] = target
            target["actual_citation_count"] = max(
                int(target.get("actual_citation_count") or 0), 1
            )


def build_work_citation_section(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
    timezone: str = "Asia/Shanghai",
    *,
    run_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """第 3 章 context 构建：发布窗口 + 引用窗口 + query_scope 传播。

    ``run_ids`` 非空（强制再生冻结模式）时引用范围固定为请求周期，且所有
    引用事件按来源 Run 集合过滤；日汇总表无 Run 维度，冻结模式跳过其防御
    合并，避免周期内新增 Run 的引用事实混入再生报告。
    """
    frozen = run_ids is not None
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
    if frozen:
        # 冻结模式：不解析实时投影水位，引用区间固定为请求周期
        scope = _frozen_citation_scope(period_start, period_end)
    else:
        scope = (
            resolve_realtime_citation_query_scope(
                db, project_id, period_start, period_end
            )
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
            f"{format_local_datetime(scope.calculated_through, timezone)}），"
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
            db,
            works,
            project_id=project_id,
            scope=scope,
            platform_codes=None,
            run_ids=run_ids,
        )
        if not frozen:
            # 合并日汇总表引用事实（事件表与日表取较大值，防御单表数据缺失）；
            # 日表无 Run 维度，冻结模式跳过，避免新增 Run 的日汇总混入
            _merge_daily_into_analytics(
                analytics,
                _load_daily_citation_analytics(
                    db, works, project_id=project_id, scope=scope, timezone=timezone
                ),
                db=db,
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
                    format_local_datetime(work.published_at, timezone)
                    if work.published_at
                    else None
                ),
                "citation_count": stat.get("citation_count", 0),
                "actual_citation_count": stat.get("actual_citation_count", 0),
                "platforms": ", ".join(
                    p.get("platform_name", p.get("platform_code", ""))
                    for p in (stat.get("platforms") or [])
                )
                or "—",
                "actual_platforms": ", ".join(
                    p.get("platform_name", p.get("platform_code", ""))
                    for p in (stat.get("platforms") or [])
                    if int(p.get("actual_citation_count") or 0) > 0
                )
                or "—",
                "prompts": (
                    f"{len(stat.get('citing_prompts_preview') or [])} 个"
                    if stat.get("citing_prompt_count")
                    else "—"
                ),
            }
        )
    # 作品明细按引用次数降序：有引用次数的作品排在前面（并列按发布时间降序、id 升序）
    work_rows.sort(
        key=lambda w: (
            -int(w.get("citation_count") or 0),
            w.get("published_at") or "",
            w.get("id") or 0,
        )
    )

    # 发布来源统计：按域名聚合（source_key 固定 = TrackedWork.normalized_domain）。
    # 同域多作品合并；展示名取首个非空 source_name；类型经 resolve_display_source_type
    # 归一为展示 code/label。引用计数只在引用范围 complete 时给出；partial/unavailable
    # 保持 None（不得转换为 0），由第 3 章 LLM 披露范围限制。
    complete_scope = scope.status == "complete"
    source_groups: dict[str, dict[str, Any]] = {}
    for work in works:
        domain = work.normalized_domain or "未知来源"
        group = source_groups.setdefault(
            domain,
            {
                "work_count": 0,
                "cited_work_count": 0,
                "actual_cited_work_count": 0,
                "citation_count": 0,
                "actual_citation_count": 0,
                "citing_prompt_count": 0,
                "actual_citing_prompt_count": 0,
                "source_name": None,
                "source_type": None,
                "source_type_name": None,
                "platform_codes": [],
            },
        )
        group["work_count"] += 1
        if group["source_name"] is None:
            group["source_name"] = work.source_name
        display_type, display_type_label = resolve_display_source_type(work.source_type)
        group["source_type"] = display_type
        group["source_type_name"] = display_type_label
        if complete_scope:
            stat = analytics.get(work.id) or {}
            count = int(stat.get("citation_count") or 0)
            actual_count = int(stat.get("actual_citation_count") or 0)
            group["citation_count"] += count
            group["actual_citation_count"] += actual_count
            if count > 0:
                group["cited_work_count"] += 1
            if actual_count > 0:
                group["actual_cited_work_count"] += 1
            group["citing_prompt_count"] += int(
                stat.get("citing_prompt_count") or 0
            )
            group["actual_citing_prompt_count"] += int(
                stat.get("actual_citing_prompt_count") or 0
            )
            for platform in stat.get("platforms") or []:
                code = platform.get("platform_code")
                if code and code not in group["platform_codes"]:
                    group["platform_codes"].append(code)
    source_stats = [
        {
            "source_key": domain,
            "source_name": group["source_name"] or domain,
            # 向后兼容展示键（模板 3.2 与 3.5 总结仍使用）
            "source": group["source_name"] or domain,
            "source_type": group["source_type"],
            "source_type_name": group["source_type_name"],
            "work_count": group["work_count"],
            "cited_work_count": (
                group["cited_work_count"] if complete_scope else None
            ),
            "actual_cited_work_count": (
                group["actual_cited_work_count"] if complete_scope else None
            ),
            "citation_count": (
                group["citation_count"] if complete_scope else None
            ),
            "actual_citation_count": (
                group["actual_citation_count"] if complete_scope else None
            ),
            "citation_rate": (
                None
                if not complete_scope or group["work_count"] == 0
                else group["cited_work_count"] / group["work_count"]
            ),
            "actual_citation_rate": (
                None
                if not complete_scope or group["work_count"] == 0
                else group["actual_cited_work_count"] / group["work_count"]
            ),
            "platform_codes": sorted(group["platform_codes"]),
            "citing_prompt_count": (
                group["citing_prompt_count"] if complete_scope else None
            ),
            "actual_citing_prompt_count": (
                group["actual_citing_prompt_count"] if complete_scope else None
            ),
            "data_scope": scope.status,
        }
        for domain, group in sorted(
            source_groups.items(),
            key=lambda kv: (
                -(kv[1]["citation_count"] if complete_scope else 0),
                kv[0],
            ),
        )
    ]

    cited_work_count = sum(
        1
        for w in works
        if int((analytics.get(w.id) or {}).get("citation_count") or 0) > 0
    )
    actual_cited_work_count = sum(
        1
        for w in works
        if int((analytics.get(w.id) or {}).get("actual_citation_count") or 0) > 0
    )
    overview = {
        "work_count": len(works),
        "cited_work_count": cited_work_count,
        "actual_cited_work_count": actual_cited_work_count,
        "citation_count": sum(
            int((analytics.get(w.id) or {}).get("citation_count") or 0)
            for w in works
        ),
        "actual_citation_count": sum(
            int((analytics.get(w.id) or {}).get("actual_citation_count") or 0)
            for w in works
        ),
        # 零作品时引用率为 None（无分母不显示为 0%）
        "citation_rate": (
            f"{cited_work_count / len(works):.0%}" if len(works) > 0 else None
        ),
        "actual_citation_rate": (
            f"{actual_cited_work_count / len(works):.0%}"
            if len(works) > 0
            else None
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
            db,
            scope=scope,
            project_id=project_id,
            timezone=timezone,
            period_start=period_start,
            period_end=period_end,
            run_ids=run_ids,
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
    run_ids: tuple[int, ...] | None = None,
) -> list[tuple[Any, int]]:
    """引用事件按日聚合（business_at 计算窗口内），供趋势推导。"""
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.work_id.in_(work_ids),
        WorkCitationEvent.business_at >= calculated_start,
        WorkCitationEvent.business_at < calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    rows = db.execute(
        select(
            WorkCitationEvent.stat_date,
            func.count(WorkCitationEvent.id),
        )
        .where(*conditions)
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
    actual_citation_count = int(overview.get("actual_citation_count") or 0)
    actual_cited_count = sum(
        1 for w in works if int(w.get("actual_citation_count") or 0) > 0
    )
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
        if actual_citation_count < citation_count:
            suggestions.append(
                f"总引用 {citation_count} 次中仅 {actual_citation_count} 次为正文实际引用"
                f"（{actual_cited_count}/{work_count} 篇作品），其余为仅参考来源，"
                f"建议核查参考型提及的内容相关性。"
            )
        if source_stats and source_stats[0].get("citation_count") is not None:
            top = source_stats[0]
            share = int(top["citation_count"]) / citation_count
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
    actual_citation_count = int(overview.get("actual_citation_count") or 0)
    sentences.append(
        f"本报告周期发布作品 {work_count} 篇，共被引用 {citation_count} 次"
        f"（其中正文实际引用 {actual_citation_count} 次；总引用包含仅参考来源）。"
    )
    if source_stats and source_stats[0].get("citation_count") is not None:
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
    timezone: str = "Asia/Shanghai",
    *,
    run_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """3.4 作品引用总结与行动建议：全部来自作品引用追踪计算数据。

    复用 ``build_work_citation_section`` 的 overview / source_stats / works 与
    引用事件日聚合；建议为规则化固定句式，每条可追溯到对应事实。
    LLM 自由文本总结为可选异步扩展（文档记录），不进入本渲染链路。
    """
    section = build_work_citation_section(
        db, project_id, period_start, period_end, timezone, run_ids=run_ids
    )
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

