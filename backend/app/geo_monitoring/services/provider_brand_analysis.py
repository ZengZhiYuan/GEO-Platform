"""模力指数第三方品牌排名页面级聚合服务。

直接基于 geo_answer_provider_brand_ranking 聚合，覆盖 allRankings 中的未知品牌
（brand_id 可空），average_rank / TopN 均从原始 effective_rank 计算。仅
collection_source=molizhishu 的运行存在结构化排名；其它来源返回 rank_source=local
与空列表。

两个服务入口均先调用 ``require_active_project`` 做租户归属校验，避免跨租户读取。
榜单聚合采用两层去重直方图：先按 (answer_id, brand_id 或 normalized_brand_name) 取
``MIN(effective_rank)`` 去重，再按 (brand_id 或 normalized_brand_name, effective_rank)
统计频次；查询仅 SELECT 标量列，不加载 ORM 对象、不调用 DB 指数函数。综合排名与指数
排名价值复用 Task 1 的 ``compute_comprehensive_brand_ranks`` 纯 Python Decimal 计算。
趋势按 Run 一次 GROUP BY 查询避免 N+1，并按同一 ``prompt_set_version`` 锚定，避免跨
版本混合比较。
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ComprehensiveBrandRank,
)
from app.geo_monitoring.analysis.provider_rankings import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
    normalize_provider_brand_name,
)
from app.geo_monitoring.models import (
    Brand,
    MonitorRun,
)
from app.geo_monitoring.services.dashboard import _ANALYZED, _RUN_TERMINAL
from app.geo_monitoring.observation_models import ObservationBrand, RunBrandScope
from app.geo_monitoring.services.brand_ranking_engine import build_comprehensive_ranking
from app.geo_monitoring.services.observation_readers import resolve_reader_scope
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    observation_scope_payload,
    resolve_observation_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

_RATE_QUANT = Decimal("0.0001")
_RANK_QUANT = Decimal("0.1")
_SCORE_QUANT = Decimal("0.000001")


def _decimal_str(value: Decimal | None, *, quant: Decimal = _RATE_QUANT) -> str | None:
    if value is None:
        return None
    return str(value.quantize(quant, rounding=ROUND_HALF_UP))


def _rate_str(numerator: int, denominator: int) -> str | None:
    if denominator == 0:
        return None
    return _decimal_str(Decimal(numerator) / Decimal(denominator))


def _validate_time_range(start_at: datetime | None, end_at: datetime | None) -> None:
    if start_at is not None and end_at is not None and start_at > end_at:
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")


def _resolve_run(db: Session, project_id: int, *, run_id: int | None) -> MonitorRun | None:
    """解析目标 run：显式 run_id 校验归属；缺省取最新 molizhishu 运行。

    本服务面向模力指数第三方排名，缺省 run 必须限定 collection_source=molizhishu，
    否则项目最新 Run 为官方采集时会错误返回 rank_source=local 与空序列。
    """
    if run_id is not None:
        run = get_run(db, run_id)
        if run.project_id != project_id:
            raise BusinessException(code=40400, message="监测运行不存在")
        return run
    return _select_latest_molizhishu_run(db, project_id)


def _select_latest_molizhishu_run(db: Session, project_id: int) -> MonitorRun | None:
    """最新模力指数运行（优先已分析，其次终态），与 _select_latest_run 口径一致但限定 molizhishu。"""
    analyzed = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.collection_source == RANK_SOURCE_MOLIZHISHU,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.analysis_status.in_(_ANALYZED),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if analyzed is not None:
        return analyzed
    return db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.collection_source == RANK_SOURCE_MOLIZHISHU,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(_RUN_TERMINAL),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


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


def _load_configured_brand_profiles(
    db: Session, *, project_id: int
) -> tuple[BrandProfile, ...]:
    """加载项目下 active 配置品牌（target + competitor），转换为 BrandProfile。

    与 competitor_analysis 服务保持同一来源（project brand config），用于
    compute_comprehensive_brand_ranks 的零分桶补齐与 target 标记。
    """
    rows = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.brand_type.in_(("target", "competitor")),
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
        )
        .scalars()
        .all()
    )
    return tuple(
        BrandProfile(
            brand_id=brand.id,
            brand_name=brand.brand_name,
            category=brand.brand_type,
        )
        for brand in rows
    )


def _serialize_ranking_row(
    row: ComprehensiveBrandRank,
    *,
    brand_identity_id: int | None = None,
) -> dict[str, Any]:
    """ComprehensiveBrandRank -> API item dict（字段映射见 plan §Task 2 Step 5）。"""
    return {
        "brand_id": row.brand_id,
        "brand_identity_id": None if row.brand_id is not None else brand_identity_id,
        "provider_brand_name": row.provider_brand_name,
        "brand_name": row.brand_name,
        "brand_key": row.brand_key,
        "is_configured": row.is_configured,
        "is_target": row.is_target,
        "average_rank": _decimal_str(row.average_rank, quant=_RANK_QUANT),
        "rank_score": _decimal_str(row.rank_score, quant=_SCORE_QUANT),
        "rank_observation_count": row.rank_observation_count,
        "rank_coverage_rate": _decimal_str(row.rank_coverage_rate, quant=_RATE_QUANT),
        "comprehensive_rank": row.comprehensive_rank,
        # 历史字段（additive）：保留 top1/top3/top10 比率与 observation_count，避免破坏调用方
        "observation_count": row.rank_observation_count,
        "top1_rate": _rate_str(row.top1_count, row.rank_denominator),
        "top3_rate": _rate_str(row.top3_count, row.rank_denominator),
        "top10_rate": _rate_str(row.top10_count, row.rank_denominator),
    }


def _provider_identity_ids(db: Session, scope: ObservationScope) -> dict[str, int]:
    if not scope.eligible.run_ids:
        return {}
    rows = (
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(list(scope.eligible.run_ids)),
                RunBrandScope.is_configured.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {row.brand_key_snapshot: int(row.brand_identity_id) for row in rows}



def aggregate_provider_brand_rankings(
    db: Session,
    *,
    project_id: int,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None,
    start_at: datetime | None,
    end_at: datetime | None,
    brand_key: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """Aggregate provider full-brand pool from ObservationScope + ranking engine."""
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)

    if run_ids is not None:
        selected = tuple(sorted({int(v) for v in run_ids})) if run_ids else ()
        if not selected:
            return []
        anchor = run_id if run_id is not None else max(selected)
        request = ObservationScopeRequest(
            project_id=project_id,
            anchor_run_id=anchor,
            platform_codes=platform_codes,
            required_collection_source="molizhishu",
            latest_snapshot=False,
        )
        scope = resolve_observation_scope(db, request)
        allowed = set(selected)
        filtered = tuple(rid for rid in scope.eligible.run_ids if rid in allowed)
        from app.geo_monitoring.services.observation_scope import EligibleRunScope

        if filtered != scope.eligible.run_ids:
            eligible = EligibleRunScope(
                anchor_run_id=scope.eligible.anchor_run_id,
                run_ids=filtered,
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
    else:
        _project, scope, _ds = resolve_reader_scope(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
        )

    if not scope.eligible.run_ids:
        return []
    anchor = get_run(db, scope.eligible.anchor_run_id) if scope.eligible.anchor_run_id else None
    if anchor is None or anchor.collection_source != "molizhishu":
        return []

    ranked_rows = build_comprehensive_ranking(db, scope, ranking_scope="all")
    identity_ids = _provider_identity_ids(db, scope)
    normalized_key = normalize_provider_brand_name(brand_key) if brand_key else None
    # Match configured brands by canonical name, observed brand_key, or any
    # RunBrandScope / BrandIdentityAlias key (same resolver as trends).
    matching_configured_ids: set[int] = set()
    if normalized_key:
        matching_configured_ids = _resolve_configured_brand_ids_for_key(
            db, project_id=project_id, normalized_key=normalized_key
        )
    keyword_text = (keyword or "").strip().lower()

    items: list[dict[str, Any]] = []
    for row in ranked_rows:
        if normalized_key:
            if row.is_configured:
                if row.brand_id not in matching_configured_ids:
                    continue
            elif row.brand_key != normalized_key:
                continue
        if keyword_text:
            haystack_parts = [row.brand_name or ""]
            if row.provider_brand_name:
                haystack_parts.append(row.provider_brand_name)
            haystack = " ".join(haystack_parts).lower()
            if keyword_text not in haystack:
                continue
        items.append(
            _serialize_ranking_row(
                row,
                brand_identity_id=identity_ids.get(row.brand_key),
            )
        )
    return items



def _build_provider_brand_rankings_from_scope(
    db: Session,
    project_id: int,
    scope,
    *,
    platform_codes: list[str] | None = None,
    brand_key: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """模力指数第三方品牌排名页唯一 DB builder（API / 预热 Actor 共用）。"""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) > 1
            else None
        )
        data = get_provider_brand_rankings(
            db,
            project_id,
            run_id=scope.eligible.anchor_run_id,
            run_ids=period_run_ids,
            platform_codes=platform_codes,
            start_at=request_start_at,
            end_at=request_end_at,
            brand_key=brand_key,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
        project = require_active_project(db, project_id)
        mode = "daily_latest" if period_run_ids else "single_run"
        data["data_scope"] = observation_scope_payload(
            scope,
            mode=mode,
            timezone=project.timezone,
            start_at=request_start_at,
            end_at=request_end_at,
        )
        if scope.eligible.anchor_run_id is not None:
            data["run_id"] = scope.eligible.anchor_run_id
        return data

    from app.geo_monitoring.services.analysis_scope import scope_payload

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = None if scope.mode == "single_run" else tuple(scope.run_ids)
    data = get_provider_brand_rankings(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=period_run_ids,
        platform_codes=platform_codes,
        start_at=request_start_at if use_answer_time_filter else None,
        end_at=request_end_at if use_answer_time_filter else None,
        brand_key=brand_key,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return data


def get_provider_brand_rankings(
    db: Session,
    project_id: int,
    *,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    brand_key: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)

    if run_ids is not None:
        selected_run_ids = _normalize_run_ids(run_ids=run_ids)
        if selected_run_ids:
            anchor_id = run_id if run_id is not None else max(selected_run_ids)
            run = _resolve_run(db, project_id, run_id=anchor_id)
        else:
            run = None
    else:
        run = _resolve_run(db, project_id, run_id=run_id)
        selected_run_ids = (run.id,) if run is not None else ()

    rank_source = (
        RANK_SOURCE_MOLIZHISHU
        if run is not None and run.collection_source == "molizhishu"
        else RANK_SOURCE_LOCAL
    )
    empty = {
        "run_id": run.id if run is not None else None,
        "rank_source": rank_source,
        "items": [],
        "total": 0,
        "page": page,
        "page_size": page_size,
    }
    if run is None or run.collection_source != "molizhishu" or not selected_run_ids:
        return empty

    items = aggregate_provider_brand_rankings(
        db,
        project_id=project_id,
        run_ids=selected_run_ids,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        brand_key=brand_key,
        keyword=keyword,
    )
    total = len(items)
    start_index = (page - 1) * page_size
    paged = items[start_index : start_index + page_size]
    return {
        "run_id": run.id,
        "rank_source": rank_source,
        "items": paged,
        "total": total,
        "page": page,
        "page_size": page_size,
    }



def _resolve_configured_brand_ids_for_key(
    db: Session, *, project_id: int, normalized_key: str
) -> set[int]:
    """解析 ``brand_key`` 对应的项目级配置 brand_id 集合（target + competitor）。

    匹配口径：canonical ``Brand.brand_name`` 归一化后等于 ``normalized_key``，或
    RunBrandScope / BrandIdentityAlias 快照键等于 ``normalized_key``。
    返回空集合表示该 brand_key 不解析到任何配置品牌（走未知品牌分支）。
    """
    from app.geo_monitoring.observation_models import BrandIdentityAlias

    configured = _load_configured_brand_profiles(db, project_id=project_id)
    configured_ids = {profile.brand_id for profile in configured}
    if not configured_ids:
        return set()

    resolved: set[int] = set()
    for profile in configured:
        if normalize_provider_brand_name(profile.brand_name) == normalized_key:
            resolved.add(profile.brand_id)

    scope_ids = db.execute(
        select(RunBrandScope.configured_brand_id_snapshot)
        .where(
            RunBrandScope.configured_brand_id_snapshot.in_(configured_ids),
            RunBrandScope.is_configured.is_(True),
            or_(
                RunBrandScope.brand_key_snapshot == normalized_key,
                RunBrandScope.display_name_snapshot == normalized_key,
            ),
        )
        .distinct()
    ).scalars().all()
    resolved.update(int(v) for v in scope_ids if v is not None)

    alias_ids = db.execute(
        select(RunBrandScope.configured_brand_id_snapshot)
        .select_from(BrandIdentityAlias)
        .join(
            RunBrandScope,
            RunBrandScope.brand_identity_id == BrandIdentityAlias.brand_identity_id,
        )
        .where(
            BrandIdentityAlias.project_id == project_id,
            BrandIdentityAlias.normalized_alias_key == normalized_key,
            RunBrandScope.configured_brand_id_snapshot.in_(configured_ids),
            RunBrandScope.is_configured.is_(True),
        )
        .distinct()
    ).scalars().all()
    resolved.update(int(v) for v in alias_ids if v is not None)
    return resolved


def get_provider_brand_ranking_trends(
    db: Session,
    project_id: int,
    *,
    brand_key: str,
    run_id: int | None = None,
    run_ids: Collection[int] | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    """Provider raw-rank diagnostics from ObservationBrand.rank_no.

    Business average uses canonical ``rank_no``. ``source_rank_json`` remains on
    ObservationBrand for diagnostics but is not mixed into metric values.
    """

    from app.geo_monitoring.observation_models import Observation

    require_active_project(db, project_id)
    _validate_time_range(start_at, end_at)
    normalized_key = normalize_provider_brand_name(brand_key)

    if run_ids is not None:
        scoped_run_ids = _normalize_run_ids(run_ids=run_ids)
        if not scoped_run_ids:
            prompt_set_version = None
            rank_source = RANK_SOURCE_LOCAL
            if run_id is not None:
                anchor_run = _resolve_run(db, project_id, run_id=run_id)
                if anchor_run is not None:
                    prompt_set_version = anchor_run.prompt_set_version
                    if anchor_run.collection_source == "molizhishu":
                        rank_source = RANK_SOURCE_MOLIZHISHU
            return {
                "brand_key": normalized_key,
                "rank_source": rank_source,
                "prompt_set_version": prompt_set_version,
                "series": [],
            }
    else:
        scoped_run_ids = _normalize_run_ids(run_id=run_id)

    anchor_run = _resolve_run(db, project_id, run_id=run_id)
    if anchor_run is None or anchor_run.collection_source != "molizhishu":
        return {
            "brand_key": normalized_key,
            "rank_source": RANK_SOURCE_LOCAL,
            "prompt_set_version": (
                anchor_run.prompt_set_version if anchor_run is not None else None
            ),
            "series": [],
        }
    anchor_version = anchor_run.prompt_set_version

    conditions = [
        MonitorRun.project_id == project_id,
        MonitorRun.collection_source == "molizhishu",
        MonitorRun.is_deleted.is_(False),
        MonitorRun.prompt_set_version == anchor_version,
        Observation.is_valid.is_(True),
        ObservationBrand.is_mentioned.is_(True),
        ObservationBrand.rank_no.is_not(None),
    ]
    if scoped_run_ids:
        conditions.append(MonitorRun.id.in_(scoped_run_ids))
    if platform_codes:
        conditions.append(Observation.platform_code.in_(platform_codes))
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at <= end_at)

    configured_brand_ids = _resolve_configured_brand_ids_for_key(
        db, project_id=project_id, normalized_key=normalized_key
    )
    if configured_brand_ids:
        dedup = (
            select(
                MonitorRun.id.label("run_id"),
                MonitorRun.run_no.label("run_no"),
                Observation.id.label("observation_id"),
                RunBrandScope.configured_brand_id_snapshot.label("brand_id"),
                func.min(ObservationBrand.rank_no).label("effective_rank"),
            )
            .select_from(ObservationBrand)
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(
                *conditions,
                RunBrandScope.configured_brand_id_snapshot.in_(configured_brand_ids),
            )
            .group_by(
                MonitorRun.id,
                MonitorRun.run_no,
                Observation.id,
                RunBrandScope.configured_brand_id_snapshot,
            )
        ).subquery()
        rows = db.execute(
            select(
                dedup.c.run_id.label("run_id"),
                dedup.c.run_no.label("run_no"),
                func.count().label("observation_count"),
                func.count(dedup.c.effective_rank).label("ranked_count"),
                func.sum(dedup.c.effective_rank).label("rank_sum"),
            )
            .select_from(dedup)
            .group_by(dedup.c.run_id, dedup.c.run_no)
            .order_by(dedup.c.run_id)
        ).all()
    else:
        rows = db.execute(
            select(
                MonitorRun.id.label("run_id"),
                MonitorRun.run_no.label("run_no"),
                func.count(ObservationBrand.id).label("observation_count"),
                func.count(ObservationBrand.rank_no).label("ranked_count"),
                func.sum(ObservationBrand.rank_no).label("rank_sum"),
            )
            .select_from(ObservationBrand)
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(
                *conditions,
                RunBrandScope.is_configured.is_(False),
                RunBrandScope.brand_key_snapshot == normalized_key,
            )
            .group_by(MonitorRun.id, MonitorRun.run_no)
            .order_by(MonitorRun.id)
        ).all()

    series = []
    for row in rows:
        avg = None
        if row.ranked_count:
            avg = _decimal_str(
                Decimal(row.rank_sum) / Decimal(row.ranked_count),
                quant=_RANK_QUANT,
            )
        series.append(
            {
                "run_id": row.run_id,
                "run_no": row.run_no,
                "average_rank": avg,
                "observation_count": int(row.observation_count),
            }
        )
    return {
        "brand_key": normalized_key,
        "rank_source": RANK_SOURCE_MOLIZHISHU,
        "prompt_set_version": anchor_version,
        "series": series,
    }
