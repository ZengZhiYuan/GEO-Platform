"""优化分析 P4：Dramatiq actor + 周 Cron 注册。"""

from __future__ import annotations

import logging
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select

from app.geo_generate.optimization.models import OptimizationAnalysis
from app.geo_generate.optimization import repo_analyses as optimization_analyses, repo_issues as optimization_issues
from app.scheduler import jobs as scheduler_jobs
from app.worker.actors import optimization_analysis as opt_actor
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_PERIOD_END,
    create_organic_mention_cohort,
    seed_project_graph,
)

TENANT_ID = 9
PERIOD_END = DEFAULT_PERIOD_END


def test_optimization_analysis_actor_time_limit_settings_default():
    from app.core.config import Settings

    assert (
        Settings(_env_file=None).GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS
        == 1800
    )


def test_analyze_actor_time_limit_defaults_to_30_minutes():
    """单项目优化分析 actor 的 Dramatiq time_limit 默认 30 分钟（秒配置 ×1000）。"""
    assert opt_actor.analyze_optimization_analysis.options["time_limit"] == 1_800_000


def test_optimization_analysis_actor_time_limit_ms_from_settings():
    assert opt_actor.optimization_analysis_actor_time_limit_ms(
        type(
            "S",
            (),
            {"GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS": 900},
        )()
    ) == 900_000


def _seed_active_with_runs(db, *, project_name: str, mention_plan=None):
    graph = seed_project_graph(db, project_name=project_name)
    graph["project"].tenant_id = TENANT_ID
    db.flush()
    prefix = f"P{graph['project_id']}"
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan=mention_plan or {"deepseek": (1, 0)},
        base_completed_at=PERIOD_END - timedelta(days=2),
        run_no_prefix=prefix,
    )
    return graph


def test_analyze_actor_empty_batch_succeeds(db, session_factory, monkeypatch):
    """同步调用 analyze actor：零待优化 → succeeded 空批次，且不构建默认理由生成器。"""
    opt_actor.configure_session_factory(session_factory)
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    graph["project"].tenant_id = TENANT_ID
    db.flush()
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (6, 4)},
    )
    analysis = optimization_analyses.create_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        period_start=PERIOD_END - timedelta(days=7),
        period_end=PERIOD_END,
        monitor_run_ids=[],
        status="pending",
        tenant_id=TENANT_ID,
    )
    db.commit()

    import app.geo_generate.optimization.service as opt_mod

    def boom():
        raise AssertionError("default reason generator must not be built for empty batch")

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", boom)

    opt_actor.analyze_optimization_analysis(analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


def test_analyze_actor_nonempty_builds_default_reason_generator(
    db, session_factory, monkeypatch
):
    """非空批次经 actor 走默认工厂（延迟创建），不在入口写死 Unconfigured。"""
    opt_actor.configure_session_factory(session_factory)
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    graph["project"].tenant_id = TENANT_ID
    db.flush()
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
    )
    analysis = optimization_analyses.create_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        period_start=PERIOD_END - timedelta(days=7),
        period_end=PERIOD_END,
        monitor_run_ids=[],
        status="pending",
        tenant_id=TENANT_ID,
    )
    db.commit()

    import app.geo_generate.optimization.service as opt_mod

    class FakeReasonGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "actor-fake-model",
            )

    factory_calls: list[str] = []

    def factory():
        factory_calls.append("built")
        return FakeReasonGenerator()

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", factory)

    opt_actor.analyze_optimization_analysis(analysis.id)

    assert factory_calls == ["built"]
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "actor-fake-model"


def test_batch_actor_enqueues_pending_for_eligible_project(db, session_factory, monkeypatch):
    """batch actor 对符合条件项目建 pending 并投递 analyze。"""
    opt_actor.configure_session_factory(session_factory)
    graph = _seed_active_with_runs(db, project_name="batch-actor-ok")
    db.commit()

    sent: list[int] = []
    monkeypatch.setattr(
        opt_actor.analyze_optimization_analysis,
        "send",
        lambda analysis_id: sent.append(analysis_id),
    )
    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.now_store",
        lambda: PERIOD_END,
    )

    result = opt_actor.run_optimization_analysis_batch()

    assert result["enqueued"] == 1
    assert len(sent) == 1
    rows = list(
        db.execute(
            select(OptimizationAnalysis).where(
                OptimizationAnalysis.project_id == graph["project_id"],
                OptimizationAnalysis.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].status == "pending"
    assert rows[0].id == sent[0]


def test_register_optimization_analysis_job_monday_06_shanghai():
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.start()
    try:
        scheduler_jobs.register_optimization_analysis_job(scheduler)
        job = scheduler.get_job("optimization_analysis:weekly")
        assert job is not None
        nxt = job.next_run_time
        assert nxt.hour == 6 and nxt.minute == 0
        assert nxt.weekday() == 0  # Monday
        assert str(nxt.tzinfo) in {"Asia/Shanghai", "CST"}
    finally:
        scheduler.shutdown()


def test_optimization_analysis_fire_callback_only_sends_batch(monkeypatch):
    sent: list[tuple] = []
    monkeypatch.setattr(
        scheduler_jobs.run_optimization_analysis_batch,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    scheduler_jobs.optimization_analysis_fire_callback()
    assert len(sent) == 1
    assert sent[0][0] == ()
    assert sent[0][1] == {}


def test_actor_does_not_log_succeeded_when_pipeline_records_business_failure(
    monkeypatch, session_factory, caplog
):
    """流水线已吞掉业务失败并 return failed 时，Actor 不得误报 succeeded。"""

    monkeypatch.setattr(
        opt_actor,
        "run_analysis_pipeline",
        lambda **kwargs: "failed",
    )
    opt_actor.configure_session_factory(session_factory)
    try:
        with caplog.at_level(logging.INFO, logger=opt_actor.logger.name):
            with caplog.at_level(logging.ERROR, logger=opt_actor.logger.name):
                opt_actor.analyze_optimization_analysis.fn(555)
    finally:
        opt_actor.reset_session_factory()

    records = [r for r in caplog.records if r.name == opt_actor.logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    msg = records[0].getMessage()
    assert "[geo-generate] queue=optimization_analysis biz_id=555" in msg
    assert "status=failed" in msg
    assert "status=succeeded" not in msg
