"""Build report render context from ObservationScope + Metric Engine services."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
)
from app.geo_monitoring.observation_models import (
    Observation,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.reports.template_builder import (
    TIER_SCORES,
    build_appendix_rows,
    build_platform_source_top_tables,
    compute_overall_kpis,
    tier_explanation,
)
from app.geo_monitoring.reports.template_builder import _extract_brand_metrics
from app.geo_monitoring.reports.template_builder import _pooled_brand_metric_counts
from app.geo_monitoring.services.answers import (
    load_observation_children,
    load_observation_page,
)
from app.geo_monitoring.services.brand_ranking_engine import build_comprehensive_ranking
from app.geo_monitoring.services.metric_engine import MetricAggregate, aggregate_brand_metrics
from app.geo_monitoring.services.observation_readers import (
    build_overview_metrics_payload,
    decimal_str,
    resolve_reader_scope,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    resolve_observation_scope,
)
from app.geo_monitoring.services.source_analysis import get_source_analysis


class ReportIneligibleRun(Exception):
    """Failed/cancelled (or otherwise non-reportable) Run rejected for report build."""


_TERMINAL_BAD = frozenset({"failed", "cancelled"})

_BRAND_METRIC_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "average_rank",
    "share_of_voice",
    "rank_score",
)


def _decimal(value: Any) -> str:
    if value is None:
        return "0"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _rate_pair(agg: MetricAggregate | None) -> dict[str, Any] | None:
    if agg is None or agg.denominator is None:
        return None
    return {
        "numerator": int(agg.numerator or 0) if agg.numerator is not None else 0,
        "denominator": int(agg.denominator),
        "rate": decimal_str(agg.metric_value),
    }


def _assert_run_reportable(run: MonitorRun) -> None:
    if run.status in _TERMINAL_BAD or run.analysis_status in _TERMINAL_BAD:
        raise ReportIneligibleRun(
            f"run_id={run.id} status={run.status} analysis_status={run.analysis_status}"
        )


def _load_platform_name_map(db: Session) -> dict[str, str]:
    rows = db.execute(
        select(AIPlatform).where(AIPlatform.is_deleted.is_(False))
    ).scalars().all()
    return {row.platform_code: row.platform_name for row in rows}


def _load_prompt_maps_for_observations(
    db: Session,
    *,
    project_id: int,
    observation_ids: Sequence[int],
) -> tuple[dict[int, str], dict[int, int | None], dict[int, str]]:
    if not observation_ids:
        return {}, {}, {}
    prompt_ids = list(
        db.execute(
            select(Observation.prompt_id)
            .where(Observation.id.in_(list(observation_ids)))
            .distinct()
        )
        .scalars()
        .all()
    )
    prompts = list(
        db.execute(
            select(Prompt).where(
                Prompt.id.in_(prompt_ids or (-1,)),
                Prompt.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    prompt_map = {row.id: row.prompt_text for row in prompts}
    prompt_core_keyword_map = {row.id: row.core_keyword_id for row in prompts}
    core_keyword_text_map = {
        row.id: row.keyword
        for row in db.execute(
            select(CoreKeyword).where(
                CoreKeyword.project_id == project_id,
                CoreKeyword.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    }
    return prompt_map, prompt_core_keyword_map, core_keyword_text_map


def _comprehensive_rank_map(
    db: Session,
    scope: ObservationScope,
    *,
    target_brand_id: int,
    competitor_brand_ids: Sequence[int],
) -> dict[int, int]:
    configured = {int(target_brand_id), *[int(x) for x in competitor_brand_ids]}
    ranks = build_comprehensive_ranking(db, scope, ranking_scope="configured")
    out: dict[int, int] = {}
    for row in ranks:
        if row.brand_id is None or row.comprehensive_rank is None:
            continue
        if int(row.brand_id) not in configured:
            continue
        out[int(row.brand_id)] = int(row.comprehensive_rank)
    return out


def _brand_metrics_summary(
    db: Session,
    scope: ObservationScope,
    *,
    brand_names: dict[int, str],
    target_brand_id: int,
    target_brand_name: str,
) -> list[dict[str, Any]]:
    from app.geo_monitoring.services.observation_readers import _with_target_alias

    rows = _with_target_alias(
        aggregate_brand_metrics(db, scope, list(_BRAND_METRIC_CODES), ()), scope
    )
    by_brand: dict[str, dict[str, MetricAggregate]] = {}
    for key, agg in rows.items():
        if ":" not in key:
            continue
        code, brand_key = key.split(":", 1)
        by_brand.setdefault(brand_key, {})[code] = agg
    if not by_brand:
        mention_map = aggregate_brand_metrics(db, scope, ["mention_rate"], ())
        for brand_key, agg in mention_map.items():
            by_brand[brand_key] = {"mention_rate": agg}

    scope_rows = list(
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(list(scope.eligible.run_ids) or (-1,))
            )
        )
        .scalars()
        .all()
    )
    key_to_id: dict[str, int] = {"target": target_brand_id}
    key_to_name: dict[str, str] = {"target": target_brand_name}
    # 附加品牌范围的引擎键为 configured:{brand_id}；直接建立映射
    from app.geo_monitoring.services.brand_scope import configured_metric_key

    key_to_id.setdefault(configured_metric_key(target_brand_id), target_brand_id)
    key_to_name.setdefault(configured_metric_key(target_brand_id), target_brand_name)
    for brand_id, name in brand_names.items():
        key_to_id.setdefault(configured_metric_key(int(brand_id)), int(brand_id))
        key_to_name.setdefault(configured_metric_key(int(brand_id)), name)
    for row in scope_rows:
        key = "target" if row.brand_role == "target" else str(row.brand_key_snapshot)
        if row.configured_brand_id_snapshot is not None:
            key_to_id[key] = int(row.configured_brand_id_snapshot)
            key_to_name[key] = brand_names.get(
                int(row.configured_brand_id_snapshot),
                row.display_name_snapshot or key,
            )
        else:
            key_to_name[key] = row.display_name_snapshot or key

    out: list[dict[str, Any]] = []
    for brand_key, aggs in by_brand.items():
        mention = aggs.get("mention_rate")
        if mention is None:
            continue
        brand_id = key_to_id.get(brand_key)
        brand_name = key_to_name.get(brand_key) or brand_names.get(
            brand_id or -1, brand_key
        )
        avg = aggs.get("average_rank")
        sov = aggs.get("share_of_voice")
        score = aggs.get("rank_score")
        out.append(
            {
                "brand_name": brand_name,
                "brand_id": brand_id,
                "mention_rate": _rate_pair(mention)
                or {"numerator": 0, "denominator": 0, "rate": None},
                "mention_count": int(mention.numerator or 0)
                if mention.numerator is not None
                else 0,
                "average_mention_rank": (
                    float(avg.metric_value)
                    if avg is not None and avg.metric_value is not None
                    else None
                ),
                "share_of_voice": decimal_str(sov.metric_value) if sov else None,
                "brand_score": (
                    int(
                        (
                            Decimal(str(score.metric_value)) * Decimal("100")
                        ).to_integral_value()
                    )
                    if score is not None and score.metric_value is not None
                    else None
                ),
            }
        )
    return out


def _metrics_blob_from_analysis(
    analysis: dict[str, Any],
    *,
    brand_metrics: list[dict[str, Any]],
    brand_visibility: dict[str, Any] | None,
) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "brand_metric_answer_count": int(analysis.get("brand_metric_answer_count") or 0),
        "excluded_brand_answer_count": int(
            analysis.get("excluded_brand_answer_count") or 0
        ),
        "valid_answer_count": int(analysis.get("valid_answer_count") or 0),
        "brand_metrics": brand_metrics,
    }
    if brand_visibility is not None:
        metrics["brand_visibility"] = brand_visibility
    for code in ("positive_rate", "neutral_rate", "negative_rate"):
        value = analysis.get(code)
        if value is None:
            continue
        # Overview KPIs expose decimal strings; rebuild num/den from brand_directed quality
        # when available via mention aggregate quality.
        metrics[code] = {"numerator": None, "denominator": None, "rate": value}
    return metrics


def _prompt_competitiveness_from_observations(
    db: Session,
    scope: ObservationScope,
) -> list[dict[str, Any]]:
    """Derive prompt scene cards from ObservationBrand target ranks (no legacy table)."""
    if not scope.eligible.run_ids:
        return []
    conditions = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(list(scope.eligible.run_ids)),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.contains_brand.is_(False),
        RunBrandScope.brand_role == "target",
        ObservationBrand.is_mentioned.is_(True),
        ObservationBrand.rank_no.is_not(None),
    ]
    if scope.prompt_ids is not None:
        conditions.append(Observation.prompt_id.in_(list(scope.prompt_ids) or (-1,)))
    if scope.platform_codes is not None:
        conditions.append(
            Observation.platform_code.in_(list(scope.platform_codes) or ("__none__",))
        )
    rows = db.execute(
        select(
            Observation.prompt_id,
            ObservationBrand.rank_no,
        )
        .select_from(Observation)
        .join(
            ObservationBrand,
            ObservationBrand.observation_id == Observation.id,
        )
        .join(
            RunBrandScope,
            RunBrandScope.id == ObservationBrand.run_brand_scope_id,
        )
        .where(*conditions)
        .order_by(Observation.prompt_id, ObservationBrand.rank_no)
    ).all()
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for prompt_id, rank_no in rows:
        if prompt_id in seen:
            continue
        seen.add(prompt_id)
        rank = int(rank_no)
        out.append(
            {
                "prompt_id": int(prompt_id),
                "target_rank": rank,
                "competitiveness_score": int(TIER_SCORES.get(rank, 30)),
            }
        )
    return out


def _platform_rows_from_observation(
    db: Session,
    scope: ObservationScope,
    *,
    platform_name_map: dict[str, str],
    brand_names: dict[int, str],
    target_brand_id: int,
    target_brand_name: str,
) -> list[dict[str, Any]]:
    _kpis, overview_platforms = build_overview_metrics_payload(db, scope)
    platforms: list[dict[str, Any]] = []
    for item in overview_platforms:
        code = item["platform_code"]
        analysis = dict(item.get("analysis") or {})
        platform_scope = ObservationScope(
            project_id=scope.project_id,
            eligible=scope.eligible,
            prompt_ids=scope.prompt_ids,
            platform_codes=(code,),
            configured_brand_ids=scope.configured_brand_ids,
            # 子 scope 复制品牌比较范围与指标定义指纹
            brand_comparison_scope=scope.brand_comparison_scope,
            metric_definition_fingerprint=scope.metric_definition_fingerprint,
        )
        from app.geo_monitoring.services.observation_readers import (
            _with_target_alias,
        )

        mention_map = _with_target_alias(
            aggregate_brand_metrics(db, platform_scope, ["mention_rate"], ()),
            platform_scope,
        )
        from app.geo_monitoring.services.brand_scope import configured_metric_key

        target_mention = (
            mention_map.get(configured_metric_key(target_brand_id))
            if target_brand_id
            else None
        ) or mention_map.get("target") or next(iter(mention_map.values()), None)
        # Fill sentiment num/den from metric engine outcomes when present
        quality = (
            target_mention.quality if target_mention is not None else None
        )
        directed = int(quality.brand_directed_answer_count) if quality else 0
        organic = int(analysis.get("brand_metric_answer_count") or 0)
        if quality is not None:
            organic = int(quality.organic_answer_count or organic)
        # Empty organic pool → omit brand_metrics (no invented brand ranking KPIs)
        if organic > 0:
            brand_visibility = _rate_pair(target_mention)
            brand_metrics = _brand_metrics_summary(
                db,
                platform_scope,
                brand_names=brand_names,
                target_brand_id=target_brand_id,
                target_brand_name=target_brand_name,
            )
        else:
            brand_visibility = None
            brand_metrics = []
        metrics_blob = _metrics_blob_from_analysis(
            analysis,
            brand_metrics=brand_metrics,
            brand_visibility=brand_visibility,
        )
        for field, public in (
            ("positive_rate", "sentiment_positive_only_rate"),
            ("neutral_rate", "sentiment_neutral_rate"),
            ("negative_rate", "sentiment_negative_only_rate"),
        ):
            rate = analysis.get(field)
            if rate is None or directed <= 0:
                continue
            try:
                rate_dec = Decimal(str(rate))
            except Exception:
                continue
            num = int((rate_dec * Decimal(directed)).quantize(Decimal("1")))
            metrics_blob[field] = {
                "numerator": num,
                "denominator": directed,
                "rate": rate,
            }

        platforms.append(
            {
                "platform_code": code,
                "platform_name": platform_name_map.get(code)
                or item.get("platform_name")
                or code,
                "status": analysis.get("status") or "completed",
                "valid_answer_count": int(analysis.get("valid_answer_count") or 0),
                "data_completeness_rate": _decimal(
                    analysis.get("data_completeness_rate") or "0"
                ),
                "brand_mention_rate": _decimal(
                    analysis.get("brand_mention_rate") or "0"
                ),
                "brand_first_rate": _decimal(
                    analysis.get("brand_top1_mention_rate")
                    or analysis.get("brand_first_rate")
                    or "0"
                ),
                "brand_first_among_mentions_rate": _decimal(
                    analysis.get("brand_first_among_mentions_rate") or "0"
                ),
                "brand_top1_mention_rate": _decimal(
                    analysis.get("brand_top1_mention_rate") or "0"
                ),
                "brand_top3_mention_rate": _decimal(
                    analysis.get("brand_top3_mention_rate") or "0"
                ),
                "top_competitors": [],
                "top_sources": [],
                "prompt_competitiveness_summary": _prompt_competitiveness_from_observations(
                    db, platform_scope
                ),
                "improvement_json": {},
                "summary_json": {
                    "metrics": metrics_blob,
                },
            }
        )
    return platforms


def _sources_from_observation(
    db: Session,
    *,
    project_id: int,
    run_id: int | None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    platform_name_map: dict[str, str],
) -> list[dict[str, Any]]:
    payload = get_source_analysis(
        db,
        project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        page=1,
        page_size=1000,
        include_platform_values=True,
    )
    items = (payload.get("sites") or {}).get("items") or []
    sources: list[dict[str, Any]] = []
    rank_no = 0
    for site in items:
        domain = str(site.get("domain") or "")
        site_name = site.get("site_name") or site.get("source_name") or domain
        source_type = site.get("source_type")
        share_rate = _decimal(site.get("share_rate") or site.get("citation_rate") or "0")
        platform_values = site.get("platform_values") or []
        expanded = False
        if isinstance(platform_values, list):
            for pv in platform_values:
                count = int(pv.get("link_count") or 0)
                if count <= 0:
                    continue
                code = pv.get("platform_code")
                rank_no += 1
                sources.append(
                    {
                        "platform_code": code,
                        "platform_name": platform_name_map.get(code or "", code),
                        "domain": domain,
                        "source_name": site_name,
                        "site_name": site_name,
                        "source_type": source_type,
                        "citation_count": count,
                        "brand_related_count": 0,
                        "share_rate": _decimal(
                            pv.get("citation_rate") or share_rate
                        ),
                        "rank_no": rank_no,
                    }
                )
                expanded = True
        if not expanded:
            rank_no += 1
            code = site.get("platform_code")
            sources.append(
                {
                    "platform_code": code,
                    "platform_name": platform_name_map.get(code or "", code),
                    "domain": domain,
                    "source_name": site_name,
                    "site_name": site_name,
                    "source_type": source_type,
                    "citation_count": int(
                        site.get("link_count") or site.get("citation_count") or 0
                    ),
                    "brand_related_count": int(site.get("brand_related_count") or 0),
                    "share_rate": share_rate,
                    "rank_no": rank_no,
                }
            )
    return sources


def _answers_from_observations(
    db: Session,
    scope: ObservationScope,
    *,
    platform_name_map: dict[str, str],
) -> list[dict[str, Any]]:
    observations, _total = load_observation_page(
        db,
        project_id=scope.project_id,
        run_ids=tuple(scope.eligible.run_ids),
        prompt_ids=scope.prompt_ids,
        platform_codes=scope.platform_codes,
        page=1,
        page_size=500,
    )
    if not observations:
        return []
    children = load_observation_children(
        db, tuple(int(row.id) for row in observations)
    )
    prompt_map, prompt_core_keyword_map, core_keyword_text_map = (
        _load_prompt_maps_for_observations(
            db,
            project_id=scope.project_id,
            observation_ids=[int(row.id) for row in observations],
        )
    )
    payload: list[dict[str, Any]] = []
    for obs in observations:
        core_keyword_id = prompt_core_keyword_map.get(obs.prompt_id)
        child = children.get(obs.id)
        citations = []
        if child is not None:
            for citation in child.citations:
                if not citation.is_citation:
                    continue
                citations.append(
                    {
                        "url": citation.url,
                        "title": citation.title,
                        "domain": citation.normalized_domain or citation.domain,
                        "site_name": citation.site_name or "",
                        "source_type": citation.source_type,
                    }
                )
        payload.append(
            {
                "answer_id": obs.id,
                "platform_code": obs.platform_code,
                "platform_name": platform_name_map.get(
                    obs.platform_code, obs.platform_code
                ),
                "prompt_id": obs.prompt_id,
                "prompt_text": prompt_map.get(obs.prompt_id, ""),
                "core_keyword_id": core_keyword_id,
                "core_keyword": core_keyword_text_map.get(core_keyword_id or -1, ""),
                "raw_text": obs.raw_text or "",
                "normalized_text": obs.normalized_text or "",
                "citations": citations,
                "collected_at": obs.collected_at.isoformat()
                if obs.collected_at
                else None,
            }
        )
    return payload


def build_observation_report_context(db: Session, run_id: int) -> dict[str, Any]:
    """Single-run report context from Observation facts."""
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one()
    _assert_run_reportable(run)
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == run.project_id)
    ).scalar_one()

    _project, scope, _data_scope = resolve_reader_scope(
        db, project_id=project.id, run_id=run_id
    )
    if not scope.eligible.run_ids:
        raise ReportIneligibleRun(f"run_id={run_id} has no eligible observation cohort")

    brands = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project.id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
        )
        .scalars()
        .all()
    )
    target = next((b for b in brands if b.brand_type == "target"), None)
    if target is None:
        raise ReportIneligibleRun(f"project_id={project.id} missing target brand")
    competitors = [b for b in brands if b.brand_type == "competitor"]
    brand_names = {b.id: b.brand_name for b in brands}
    platform_name_map = _load_platform_name_map(db)

    platforms = _platform_rows_from_observation(
        db,
        scope,
        platform_name_map=platform_name_map,
        brand_names=brand_names,
        target_brand_id=target.id,
        target_brand_name=target.brand_name,
    )
    sources = _sources_from_observation(
        db,
        project_id=project.id,
        run_id=run_id,
        platform_name_map=platform_name_map,
    )
    answers = _answers_from_observations(
        db, scope, platform_name_map=platform_name_map
    )
    # Lightweight derived sections reused by Markdown templates
    from app.geo_monitoring.reports.renderer import (
        _build_diagnosis,
        _build_platform_scoreboard,
        _build_prompt_scene_cards,
        _build_recommendations,
        _build_source_type_distribution,
        _build_top_source_cards,
    )

    prompt_map, _, _ = _load_prompt_maps_for_observations(
        db,
        project_id=project.id,
        observation_ids=[int(a["answer_id"]) for a in answers],
    )
    platform_scoreboard = _build_platform_scoreboard(platforms)
    prompt_scene_cards = _build_prompt_scene_cards(platforms, prompt_map)
    source_type_distribution = _build_source_type_distribution(sources)
    top_source_cards = _build_top_source_cards(sources, answers)
    action_recommendations = _build_recommendations(
        platforms, prompt_scene_cards, top_source_cards
    )
    diagnosis = _build_diagnosis(
        target_brand_name=target.brand_name,
        platforms=platforms,
        scoreboard=platform_scoreboard,
        prompt_cards=prompt_scene_cards,
        source_cards=top_source_cards,
        recommendations=action_recommendations,
    )
    pooled = _pooled_brand_metric_counts(platforms)

    context: dict[str, Any] = {
        "project": {
            "id": project.id,
            "name": project.project_name,
            "industry": project.industry,
            "report_title": project.report_title or project.project_name,
            "report_subtitle": project.report_subtitle or "",
            "official_domain": project.official_domain or "",
        },
        "run": {
            "id": run.id,
            "run_no": run.run_no,
            "status": run.status,
            "analysis_status": run.analysis_status,
            "prompt_set_version": run.prompt_set_version,
            "valid_answer_count": int(
                pooled["valid_answer_count"] or run.valid_answer_count or 0
            ),
            "brand_metric_answer_count": pooled["brand_metric_answer_count"],
            "excluded_brand_answer_count": pooled["excluded_brand_answer_count"],
            "data_completeness_rate": _decimal(
                platforms[0]["data_completeness_rate"] if platforms else "0"
            ),
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "cohort_run_ids": list(scope.eligible.run_ids),
        },
        "target_brand_name": target.brand_name,
        "platforms": platforms,
        "sources": sources,
        "answers": answers,
        "diagnosis": diagnosis,
        "platform_scoreboard": platform_scoreboard,
        "prompt_scene_cards": prompt_scene_cards,
        "source_type_distribution": source_type_distribution,
        "top_source_cards": top_source_cards,
        "action_recommendations": action_recommendations,
    }
    context["overall_kpi_items"] = compute_overall_kpis(context)
    context["tier_note"] = tier_explanation()
    context["appendix_rows"] = build_appendix_rows(answers)
    context["platform_source_top5_tables"] = build_platform_source_top_tables(sources)

    competitor_ids = [b.id for b in competitors]
    brand_id_by_brand_name = {
        name: bid
        for bid, name in brand_names.items()
        if bid in {target.id, *competitor_ids}
    }
    # Prefer target brand name key for target id
    brand_id_by_brand_name[target.brand_name] = target.id
    for brand in competitors:
        brand_id_by_brand_name[brand.brand_name] = brand.id

    comprehensive_rank_by_brand_id = _comprehensive_rank_map(
        db,
        scope,
        target_brand_id=target.id,
        competitor_brand_ids=competitor_ids,
    )
    # Ensure brand_metrics rows carry configured brand names for ranking extract
    for platform in platforms:
        for row in ((platform.get("summary_json") or {}).get("metrics") or {}).get(
            "brand_metrics"
        ) or []:
            bid = row.get("brand_id")
            if bid is not None and bid in brand_names:
                row["brand_name"] = brand_names[bid]
            elif row.get("brand_name") in {"target", "competitor"}:
                if row["brand_name"] == "target":
                    row["brand_name"] = target.brand_name
                    row["brand_id"] = target.id

    context["brand_id_by_brand_name"] = brand_id_by_brand_name
    context["comprehensive_rank_by_brand_id"] = comprehensive_rank_by_brand_id
    context["brand_ranking_rows"] = _extract_brand_metrics(
        platforms,
        target.brand_name,
        comprehensive_rank_by_brand_id=comprehensive_rank_by_brand_id,
        brand_id_by_brand_name=brand_id_by_brand_name,
    )
    return context


def build_observation_periodic_report_context(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
) -> dict[str, Any]:
    """Period report context from ObservationScope (daily-compatible eligible cohort)."""
    from app.geo_monitoring.reports.renderer import PeriodicReportNoData

    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            end_exclusive=True,
        ),
    )
    if not scope.eligible.run_ids or scope.eligible.anchor_run_id is None:
        raise PeriodicReportNoData(
            f"project_id={project_id} no eligible runs in period"
        )

    # Build from anchor run path then overlay period cohort metrics / sources / answers.
    context = build_observation_report_context(db, scope.eligible.anchor_run_id)
    from app.geo_monitoring.reports.renderer import (
        _build_diagnosis,
        _build_platform_scoreboard,
        _build_prompt_scene_cards,
        _build_recommendations,
        _build_source_type_distribution,
        _build_top_source_cards,
    )

    platform_name_map = _load_platform_name_map(db)
    brands = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
        )
        .scalars()
        .all()
    )
    brand_names = {b.id: b.brand_name for b in brands}
    target = next(b for b in brands if b.brand_type == "target")
    platforms = _platform_rows_from_observation(
        db,
        scope,
        platform_name_map=platform_name_map,
        brand_names=brand_names,
        target_brand_id=target.id,
        target_brand_name=target.brand_name,
    )
    sources = _sources_from_observation(
        db,
        project_id=project_id,
        run_id=None,
        start_at=period_start,
        end_at=period_end,
        platform_name_map=platform_name_map,
    )
    answers = _answers_from_observations(
        db, scope, platform_name_map=platform_name_map
    )
    prompt_map, _, _ = _load_prompt_maps_for_observations(
        db,
        project_id=project_id,
        observation_ids=[int(a["answer_id"]) for a in answers],
    )
    platform_scoreboard = _build_platform_scoreboard(platforms)
    prompt_scene_cards = _build_prompt_scene_cards(platforms, prompt_map)
    source_type_distribution = _build_source_type_distribution(sources)
    top_source_cards = _build_top_source_cards(sources, answers)
    action_recommendations = _build_recommendations(
        platforms, prompt_scene_cards, top_source_cards
    )
    diagnosis = _build_diagnosis(
        target_brand_name=target.brand_name,
        platforms=platforms,
        scoreboard=platform_scoreboard,
        prompt_cards=prompt_scene_cards,
        source_cards=top_source_cards,
        recommendations=action_recommendations,
    )
    pooled = _pooled_brand_metric_counts(platforms)
    context["platforms"] = platforms
    context["sources"] = sources
    context["answers"] = answers
    context["diagnosis"] = diagnosis
    context["platform_scoreboard"] = platform_scoreboard
    context["prompt_scene_cards"] = prompt_scene_cards
    context["source_type_distribution"] = source_type_distribution
    context["top_source_cards"] = top_source_cards
    context["action_recommendations"] = action_recommendations
    context["run"]["period_start"] = period_start.isoformat()
    context["run"]["period_end"] = period_end.isoformat()
    context["run"]["report_type"] = "periodic"
    context["run"]["cohort_run_ids"] = list(scope.eligible.run_ids)
    context["run"]["valid_answer_count"] = pooled["valid_answer_count"]
    context["run"]["brand_metric_answer_count"] = pooled["brand_metric_answer_count"]
    context["run"]["excluded_brand_answer_count"] = pooled[
        "excluded_brand_answer_count"
    ]
    context["overall_kpi_items"] = compute_overall_kpis(context)
    context["appendix_rows"] = build_appendix_rows(answers)
    context["platform_source_top5_tables"] = build_platform_source_top_tables(sources)
    competitors = [b for b in brands if b.brand_type == "competitor"]
    brand_id_by_brand_name = {target.brand_name: target.id}
    for brand in competitors:
        brand_id_by_brand_name[brand.brand_name] = brand.id
    context["brand_id_by_brand_name"] = brand_id_by_brand_name
    context["comprehensive_rank_by_brand_id"] = _comprehensive_rank_map(
        db,
        scope,
        target_brand_id=target.id,
        competitor_brand_ids=[b.id for b in competitors],
    )
    context["brand_ranking_rows"] = _extract_brand_metrics(
        platforms,
        target.brand_name,
        comprehensive_rank_by_brand_id=context["comprehensive_rank_by_brand_id"],
        brand_id_by_brand_name=brand_id_by_brand_name,
    )
    return context
