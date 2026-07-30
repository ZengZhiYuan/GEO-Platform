"""周期报告上下文构建测试：scope 一致 / 跨 Run 聚合 / anchor 洞察 / 无数据。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.renderer import (
    PeriodicReportNoData,
    build_periodic_report_context,
)
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope


def _set_run_completed(db, run_id, when):
    run = db.get(MonitorRun, run_id)
    run.completed_at = when
    db.commit()


def test_periodic_context_uses_daily_latest_scope(db, analyzed_run):
    # 把 run 完成时间放进周报周期 [2026-07-20, 2026-07-27)
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 7, 22, 12, 0, 0
        )
    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)
    scope = resolve_metric_scope(
        db, analyzed_run["project_id"], run_id=None,
        start_at=period_start, end_at=period_end,
    )
    assert analyzed_run["run_id"] in scope.run_ids

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    assert ctx["project"]["id"] == analyzed_run["project_id"]
    assert {p["platform_code"] for p in ctx["platforms"]} == {"qwen"}
    # 周期上下文带周期标记
    assert ctx["run"]["report_type"] == "periodic"
    assert ctx["run"]["period_start"] == period_start.isoformat()
    # KPI 已计算
    assert ctx["overall_kpi_items"]


def test_periodic_context_no_data_raises(db, analyzed_run):
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db, analyzed_run["project_id"],
            datetime(2099, 1, 1, 0, 0, 0), datetime(2099, 2, 1, 0, 0, 0),
        )


def test_periodic_context_excludes_out_of_period_runs(db, analyzed_run):
    # run 完成时间落在周期之外
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 6, 1, 12, 0, 0
        )
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db, analyzed_run["project_id"],
            datetime(2026, 7, 20, 0, 0, 0), datetime(2026, 7, 27, 0, 0, 0),
        )


def test_periodic_context_half_open_excludes_run_at_period_end(db, analyzed_run):
    # 周期 [2026-07-20, 2026-07-27) 左闭右开：恰在 period_end 时刻完成的 run 不入本周期
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 7, 27, 0, 0, 0
        )
    with pytest.raises(PeriodicReportNoData):
        build_periodic_report_context(
            db, analyzed_run["project_id"],
            datetime(2026, 7, 20, 0, 0, 0), datetime(2026, 7, 27, 0, 0, 0),
        )


def test_periodic_context_brand_ranking_rows_use_configured_brands(db, analyzed_run):
    """周期报告须注入真实品牌映射；空 dict 会过滤掉全部 brand_metrics。"""
    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 7, 22, 12, 0, 0
        )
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

    with db.begin():
        db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(
            2026, 7, 22, 12, 0, 0
        )
    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    overview = build_dashboard_overview(
        db, analyzed_run["project_id"],
        start_at=period_start, end_at=period_end,
    )

    ctx_rate = ctx["platforms"][0]["brand_mention_rate"]
    ov_rate = overview["platforms"][0]["analysis"]["brand_mention_rate"]
    # 同口径（dashboard 聚合助手同源），字符串化后一致
    assert str(ctx_rate).rstrip("0").rstrip(".") == str(ov_rate).rstrip("0").rstrip(".")
    # valid_answer_count 聚合一致
    assert ctx["platforms"][0]["valid_answer_count"] == overview["platforms"][0][
        "analysis"
    ]["valid_answer_count"]


def test_periodic_context_aggregates_two_runs(db, analyzed_run, session_factory):
    from sqlalchemy import select as _select

    from app.geo_monitoring.models import (
        Answer,
        AnswerBrandResult,
        AnswerCitation,
        Brand,
        MonitorRun,
        Prompt,
        QueryTask,
    )
    from tests.geo_monitoring.agents.test_graph import FakeLLMClient
    from app.geo_monitoring.services.analysis import run_analysis

    # 第一条 run：落在周期内 7-22
    run1 = db.get(MonitorRun, analyzed_run["run_id"])
    run1.completed_at = datetime(2026, 7, 22, 12, 0, 0)
    db.commit()

    # 复用第一条 run 的项目 / prompt 集 / prompt / 平台，构造第二条 run（不同自然日）
    task1 = db.execute(
        _select(QueryTask).where(QueryTask.run_id == run1.id)
    ).scalar_one()
    target = db.execute(
        _select(Brand).where(
            Brand.project_id == run1.project_id, Brand.brand_type == "target"
        )
    ).scalar_one()
    competitor = db.execute(
        _select(Brand).where(
            Brand.project_id == run1.project_id, Brand.brand_type == "competitor"
        )
    ).scalar_one()
    prompt = db.get(Prompt, task1.prompt_id)

    with session_factory() as sdb:
        run2 = MonitorRun(
            run_no="RUN-PERIODIC-2",
            project_id=run1.project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
            platform_codes=list(run1.platform_codes or ()),
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        sdb.add(run2)
        sdb.flush()
        now = datetime(2026, 7, 23, 12, 0, 0, tzinfo=timezone.utc)
        task2 = QueryTask(
            run_id=run2.id,
            prompt_id=prompt.id,
            platform_code=task1.platform_code,
            idempotency_key=f"periodic-{run2.id}",
            status="success",
            request_json={"contains_brand": False},
            completed_at=now,
            finished_at=now,
        )
        sdb.add(task2)
        sdb.flush()
        answer = Answer(
            task_id=task2.id,
            platform_code=task1.platform_code,
            prompt_id=prompt.id,
            raw_text="qwen 推荐目标品牌。",
            normalized_text="qwen 推荐目标品牌。",
            model_name="qwen-model",
        )
        sdb.add(answer)
        sdb.flush()
        sdb.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id, brand_id=target.id,
                    is_mentioned=True, mention_count=1, first_position=0,
                ),
                AnswerBrandResult(
                    answer_id=answer.id, brand_id=competitor.id,
                    is_mentioned=False, mention_count=0, first_position=10,
                ),
            ]
        )
        sdb.add(
            AnswerCitation(
                answer_id=answer.id, citation_no=1, title="引用",
                url="https://example.com/a", domain="example.com", source_type="web",
            )
        )
        sdb.commit()
        run2_id = run2.id

    with session_factory() as sdb:
        run_analysis(sdb, run2_id, llm_client=FakeLLMClient())
    with session_factory() as sdb:
        sdb.get(MonitorRun, run2_id).completed_at = datetime(2026, 7, 23, 12, 0, 0)
        sdb.commit()

    period_start = datetime(2026, 7, 20, 0, 0, 0)
    period_end = datetime(2026, 7, 27, 0, 0, 0)
    scope = resolve_metric_scope(
        db, analyzed_run["project_id"], run_id=None,
        start_at=period_start, end_at=period_end,
    )
    # 两个不同自然日各取最新 → 两条 run
    assert len(scope.run_ids) == 2

    ctx = build_periodic_report_context(
        db, analyzed_run["project_id"], period_start, period_end
    )
    # 跨 Run 聚合：valid_answer_count 为两条之和
    qwen = next(p for p in ctx["platforms"] if p["platform_code"] == "qwen")
    assert qwen["valid_answer_count"] >= 2
