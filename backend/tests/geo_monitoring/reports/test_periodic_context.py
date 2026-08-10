"""周期报告上下文构建测试：ObservationScope cohort / 跨 Run 聚合 / 无数据。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import Brand, MonitorRun, Prompt
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
)
from app.geo_monitoring.reports.renderer import (
    PeriodicReportNoData,
    build_periodic_report_context,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)


def test_periodic_context_uses_daily_latest_scope(db, analyzed_run):
    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=analyzed_run["project_id"],
            start_at=period_start,
            end_at=period_end,
            end_exclusive=True,
        ),
    )
    assert analyzed_run["run_id"] in scope.eligible.run_ids

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    assert ctx["project"]["id"] == analyzed_run["project_id"]
    assert {p["platform_code"] for p in ctx["platforms"]} == {"qwen"}
    assert ctx["run"]["report_type"] == "periodic"
    assert ctx["run"]["period_start"] == period_start.isoformat()
    assert ctx["overall_kpi_items"]


def test_periodic_context_no_data_raises(db, analyzed_run):
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db,
            analyzed_run["project_id"],
            datetime(2099, 1, 1, 0, 0, 0),
            datetime(2099, 2, 1, 0, 0, 0),
        )


def test_periodic_context_excludes_out_of_period_runs(db, analyzed_run):
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 6, 1, 12, 0, 0
        )
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db,
            analyzed_run["project_id"],
            datetime(2026, 7, 20, 0, 0, 0),
            datetime(2026, 7, 27, 0, 0, 0),
        )


def test_periodic_context_half_open_excludes_run_at_period_end(db, analyzed_run):
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 7, 27, 0, 0, 0
        )
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db,
            analyzed_run["project_id"],
            datetime(2026, 7, 20, 0, 0, 0),
            datetime(2026, 7, 27, 0, 0, 0),
        )


def test_periodic_context_brand_ranking_rows_use_configured_brands(db, analyzed_run):
    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    has_brand_metrics = any(
        ((p.get("summary_json") or {}).get("metrics") or {}).get("brand_metrics")
        for p in ctx["platforms"]
    )
    assert has_brand_metrics, "fixture platforms must expose brand_metrics"
    assert ctx["brand_id_by_brand_name"], "configured brand map must be non-empty"
    assert ctx["brand_ranking_rows"], "brand ranking must not be filtered empty"
    names = {row["brand_name"] for row in ctx["brand_ranking_rows"]}
    assert ctx["target_brand_name"] in names


def test_periodic_context_metrics_match_dashboard(db, analyzed_run):
    from app.geo_monitoring.services.dashboard import build_dashboard_overview

    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    overview = build_dashboard_overview(
        db,
        analyzed_run["project_id"],
        start_at=period_start,
        end_at=period_end,
    )

    ctx_rate = ctx["platforms"][0]["brand_mention_rate"]
    ov_rate = overview["platforms"][0]["analysis"]["brand_mention_rate"]
    assert str(ctx_rate).rstrip("0").rstrip(".") == str(ov_rate).rstrip("0").rstrip(".")
    assert ctx["platforms"][0]["valid_answer_count"] == overview["platforms"][0][
        "analysis"
    ]["valid_answer_count"]


def test_periodic_context_aggregates_two_runs(db, analyzed_run, session_factory):
    run1 = db.get(MonitorRun, analyzed_run["run_id"])
    prompt = db.get(Prompt, analyzed_run["prompt_id"])
    target = db.execute(
        select(Brand).where(
            Brand.project_id == run1.project_id, Brand.brand_type == "target"
        )
    ).scalar_one()

    day2 = datetime(2026, 7, 23, 12, 0, 0)
    with session_factory() as sdb:
        run2 = MonitorRun(
            run_no="T17-PERIODIC-2",
            project_id=run1.project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
            brand_scope_version=run1.brand_scope_version,
            collection_source=run1.collection_source,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=list(run1.platform_codes or ()),
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day2,
            finished_at=day2,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        sdb.add(run2)
        sdb.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(sdb, run2)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        obs = Observation(
            id=next_segment_id(),
            project_id=run1.project_id,
            run_id=run2.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text=f"{target.brand_name} 周期第二条",
            normalized_text=f"{target.brand_name} 周期第二条",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=day2,
        )
        sdb.add(obs)
        sdb.flush()
        sdb.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        sdb.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        sdb.commit()
        run2_id = run2.id

    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=analyzed_run["project_id"],
            start_at=period_start,
            end_at=period_end,
            end_exclusive=True,
        ),
    )
    assert analyzed_run["run_id"] in scope.eligible.run_ids
    assert run2_id in scope.eligible.run_ids
    assert len(scope.eligible.run_ids) == 2

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    qwen = next(p for p in ctx["platforms"] if p["platform_code"] == "qwen")
    assert qwen["valid_answer_count"] >= 2
