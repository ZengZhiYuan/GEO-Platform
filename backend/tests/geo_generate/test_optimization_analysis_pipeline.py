"""优化分析 P2：编排状态机（认领 / 发布 / 失败 / 事务外调用）。"""

from __future__ import annotations

from datetime import timedelta

from app.geo_generate.repositories import optimization_analyses, optimization_issues
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.optimization_analysis import run_analysis_pipeline
from app.geo_generate.services.optimization_reason import (
    UnconfiguredOptimizationReasonGenerator,
)
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_PERIOD_END,
    create_organic_mention_cohort,
    seed_project_graph,
)


TENANT_ID = 9


class FakeReasonGenerator:
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        return (
            f"reason-for-{issue_context['prompt_id']}",
            {"system": "sys", "user": issue_context["prompt_text"]},
            "fake-reason-model",
        )


def _create_pending_analysis(db, *, project_id: int, target_brand_id: int):
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=DEFAULT_PERIOD_END - timedelta(days=7),
        period_end=DEFAULT_PERIOD_END,
        monitor_run_ids=[],
        status="pending",
        tenant_id=TENANT_ID,
    )


def _create_prior_succeeded(db, *, project_id: int, target_brand_id: int):
    end = DEFAULT_PERIOD_END - timedelta(days=7)
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=end - timedelta(days=7),
        period_end=end,
        monitor_run_ids=[999],
        status="succeeded",
        started_at=end,
        completed_at=end,
        reason_model=None,
        tenant_id=TENANT_ID,
    )


def test_pipeline_all_ok_publishes_empty_succeeded_batch(db, session_factory):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (6, 4)},
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model is None
    assert row.completed_at is not None
    assert row.monitor_run_ids
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == analysis.id
    wb_analysis, wb_issues = article_service.get_workbench_issues(
        db, project_id=graph["project_id"]
    )
    assert wb_analysis is not None
    assert wb_analysis.id == analysis.id
    assert wb_issues == []


def test_pipeline_no_eligible_run_fails_without_issues(db, session_factory):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary
    assert row.completed_at is not None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


def test_pipeline_unconfigured_reason_fails_preserves_prior_succeeded(
    db, session_factory
):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
    )
    prior = _create_prior_succeeded(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=UnconfiguredOptimizationReasonGenerator(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary
    assert "未配置" in row.error_summary
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == prior.id


def test_pipeline_fake_reason_publishes_issues(db, session_factory):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        platform_names=("DeepSeek",),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=FakeReasonGenerator(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "fake-reason-model"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert len(issues) == 1
    issue = issues[0]
    assert issue.optimization_reason == f"reason-for-{graph['prompt_ids'][0]}"
    assert issue.reason_prompt == {
        "system": "sys",
        "user": "文旅景区怎么选？",
    }
    assert issue.priority == "low"
    assert issue.contains_brand is False
    assert len(issue.platform_results) == 1
    pr = issue.platform_results[0]
    assert pr["platform_code"] == "deepseek"
    assert pr["platform_name"] == "DeepSeek"
    assert pr["evaluation_type"] == "mention_rate"
    assert pr["evaluation_status"] == "evaluated"
    assert pr["needs_optimization"] is True
    assert pr["metrics"]["mention_rate"] == "0.5000"
    assert issue.analyzed_at is not None


def test_pipeline_second_run_is_idempotent_no_duplicate_issues(db, session_factory):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (6, 4)},
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    run_analysis_pipeline(session_factory, analysis.id)
    run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


def test_pipeline_monitoring_and_reason_outside_write_transactions(
    db, session_factory, monkeypatch
):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization_analysis as opt_mod

    write_active = {"on": False}
    violations: list[str] = []

    def _wrap_write(name, fn):
        def wrapped(*args, **kwargs):
            write_active["on"] = True
            try:
                return fn(*args, **kwargs)
            finally:
                write_active["on"] = False

        monkeypatch.setattr(opt_mod, name, wrapped)
        return wrapped

    _wrap_write("claim_analysis", opt_mod.claim_analysis)
    _wrap_write("fail_analysis", opt_mod.fail_analysis)
    _wrap_write("publish_succeeded", opt_mod.publish_succeeded)

    real_agg_brand = opt_mod.aggregate_brand_metrics
    real_agg = opt_mod.aggregate_metrics

    def guarded_brand(*args, **kwargs):
        if write_active["on"]:
            violations.append("aggregate_brand_metrics in write")
        return real_agg_brand(*args, **kwargs)

    def guarded_metrics(*args, **kwargs):
        if write_active["on"]:
            violations.append("aggregate_metrics in write")
        return real_agg(*args, **kwargs)

    monkeypatch.setattr(opt_mod, "aggregate_brand_metrics", guarded_brand)
    monkeypatch.setattr(opt_mod, "aggregate_metrics", guarded_metrics)

    fake = FakeReasonGenerator()
    real_generate = fake.generate

    def guarded_generate(issue_context):
        if write_active["on"]:
            violations.append("reason_generator.generate in write")
        return real_generate(issue_context)

    fake.generate = guarded_generate  # type: ignore[method-assign]

    run_analysis_pipeline(session_factory, analysis.id, reason_generator=fake)

    assert violations == []
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
