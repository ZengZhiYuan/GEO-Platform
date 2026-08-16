"""优化分析 P2：编排状态机（认领 / 发布 / 失败 / 事务外调用）。"""

from __future__ import annotations

import json
import threading
import time
from datetime import timedelta

import pytest

from app.core.config import Settings
from app.core.exceptions import BusinessException
from app.geo_generate.repositories import optimization_analyses, optimization_issues
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.optimization.analysis import run_analysis_pipeline
from app.geo_generate.services.optimization.reason import (
    LlmOptimizationReasonGenerator,
    UnconfiguredOptimizationReasonGenerator,
)
from app.geo_generate.services.optimization.reason_evidence import (
    ReasonObservationEvidence,
    load_optimization_reason_evidence,
)
from app.geo_monitoring.models import BrandAlias
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_PERIOD_END,
    create_organic_mention_cohort,
    seed_project_graph,
)


TENANT_ID = 9


@pytest.fixture(autouse=True)
def _serialize_db_writes(monkeypatch):
    """StaticPool 单连接被多 session 共享：并发 worker 的独立短事务会交织进
    同一 SQLite 事务，任一 rollback 会连带丢弃其他线程已提交写入（flaky 根因）。
    序列化 DB 短事务，对齐 PostgreSQL 独立连接语义；并发生成本身不受影响。"""
    import app.geo_generate.services.optimization.analysis as opt_mod

    db_lock = threading.Lock()

    def _wrap(name: str) -> None:
        real = getattr(opt_mod, name)

        def _synced(*args, **kwargs):
            with db_lock:
                return real(*args, **kwargs)

        monkeypatch.setattr(opt_mod, name, _synced)

    for _name in (
        "persist_issue",
        "_persist_analysis_reason_model",
        "_delete_persisted_issue",
    ):
        _wrap(_name)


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
    wb_analysis, wb_issues, wb_status = article_service.get_workbench_issues(
        db, project_id=graph["project_id"]
    )
    assert wb_status == "succeeded"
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
    assert row.error_summary is not None
    assert row.error_summary["message"] == "窗口内无合格监测 Run"
    assert row.error_summary["stage"] == "pipeline"
    assert row.error_summary["detail"] is None
    assert row.error_summary["exc_type"] is None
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
    assert row.error_summary is not None
    assert "成功 0/1" in row.error_summary["message"]
    assert "未配置" in row.error_summary["message"]
    assert row.error_summary["stage"] == "llm"
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert "未配置" in failed[0]["message"]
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

    import app.geo_generate.services.optimization.analysis as opt_mod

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


def test_pipeline_empty_issues_does_not_build_default_reason_generator(
    db, session_factory, monkeypatch
):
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

    import app.geo_generate.services.optimization.analysis as opt_mod

    def boom():
        raise AssertionError("default reason generator must not be built")

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", boom)

    run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


def test_pipeline_nonempty_issues_builds_default_generator_after_evaluation(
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

    import app.geo_generate.services.optimization.analysis as opt_mod

    factory_calls: list[str] = []

    def factory():
        factory_calls.append("built")
        return FakeReasonGenerator()

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", factory)

    run_analysis_pipeline(session_factory, analysis.id)

    assert factory_calls == ["built"]
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "fake-reason-model"


def test_pipeline_batch_loads_evidence_once_with_full_context(
    db, session_factory, monkeypatch
):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek", "qwen"),
        platform_names=("DeepSeek", "通义千问"),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    graph["project"].industry = "文旅演艺"
    for prompt, scene in zip(graph["prompts"], ("家庭出游", "周末休闲"), strict=True):
        prompt.scene_tag = scene
    db.add(
        BrandAlias(
            brand_id=graph["target_brand_id"],
            alias_name="宋城演艺",
            enabled=True,
        )
    )
    db.flush()
    run_ids_a = create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5), "qwen": (5, 5)},
        run_no_prefix="A",
    )
    run_ids_b = create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][1],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5), "qwen": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    load_calls: list[dict] = []
    real_load = opt_mod.load_optimization_reason_evidence

    def spy_load(db_session, **kwargs):
        load_calls.append(kwargs)
        return real_load(db_session, **kwargs)

    monkeypatch.setattr(opt_mod, "load_optimization_reason_evidence", spy_load)

    captured: list[dict] = []

    class CapturingFake:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            captured.append(issue_context)
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=CapturingFake(),
    )

    assert len(load_calls) == 1
    evaluated_prompt_ids = set(graph["prompt_ids"])
    assert set(load_calls[0]["prompt_ids"]) == evaluated_prompt_ids
    assert set(load_calls[0]["monitor_run_ids"]) == set(run_ids_a) | set(run_ids_b)
    assert load_calls[0]["project_id"] == graph["project_id"]
    assert load_calls[0]["target_brand_id"] == graph["target_brand_id"]

    assert len(captured) == 2
    for ctx in captured:
        assert ctx["target_brand_name"] == "杭州宋城"
        assert "宋城演艺" in tuple(ctx["target_brand_aliases"])
        assert ctx["project_industry"] == "文旅演艺"
        assert ctx["core_keyword"] is None or isinstance(ctx["core_keyword"], str)
        assert ctx["scene_tag"] in {"家庭出游", "周末休闲"}
        assert ctx["prompt_id"] in evaluated_prompt_ids
        assert ctx["prompt_text"]
        assert ctx["prompt_type"]
        assert ctx["prompt_type_label"]
        assert ctx["platform_results"]
        assert ctx["platform_severities"]
        assert ctx["period_start"] is not None
        assert ctx["period_end"] is not None
        observations = ctx["observations"]
        assert observations
        assert all(isinstance(o, ReasonObservationEvidence) for o in observations)
        assert all(
            o.observation_id > 0 and o.platform_code in {"deepseek", "qwen"}
            for o in observations
        )
        expected_obs = load_optimization_reason_evidence(
            db,
            project_id=graph["project_id"],
            target_brand_id=graph["target_brand_id"],
            monitor_run_ids=load_calls[0]["monitor_run_ids"],
            prompt_ids=[ctx["prompt_id"]],
        ).observations_by_prompt[ctx["prompt_id"]]
        assert {o.observation_id for o in observations} == {
            o.observation_id for o in expected_obs
        }


def _succeeded_reason_json(
    *,
    observation_ids: list[int],
    platform_codes: list[str],
    optimization_reason: str = "各待优化平台的回答主要推荐其他品牌。",
) -> str:
    return json.dumps(
        {
            "analysis_status": "succeeded",
            "candidate_causes": [
                {
                    "cause_type": "competitor_focus",
                    "cause": "回答主要介绍和推荐其他品牌",
                    "platform_codes": platform_codes,
                    "evidence_observation_ids": observation_ids,
                }
            ],
            "selected_cause_index": 0,
            "selection_type": "common",
            "optimization_reason": optimization_reason,
        },
        ensure_ascii=False,
    )


class _FakeGenerateLlm:
    def __init__(self, outputs: list, *, model: str = "pipeline-reason-model") -> None:
        self.model = model
        self.calls: list[dict] = []
        self._outputs = list(outputs)

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ):
        from app.geo_generate.services.llm import GenerateLlmError

        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": response_format,
            }
        )
        if not self._outputs:
            raise AssertionError("unexpected extra LLM call")
        item = self._outputs.pop(0)
        if isinstance(item, response_format):
            return item
        if isinstance(item, dict):
            return response_format.model_validate(item)
        try:
            return response_format.model_validate(json.loads(str(item)))
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            raise GenerateLlmError(
                "structured output parse failed",
                retryable=False,
                code="parse_error",
            ) from exc


def test_pipeline_real_reason_success_persists_final_prompt_and_model(
    db, session_factory
):
    from sqlalchemy import select

    from app.geo_monitoring.models import MonitorRun

    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        platform_names=("DeepSeek",),
    )
    graph["project"].industry = "文旅演艺"
    graph["prompts"][0].scene_tag = "家庭出游"
    db.flush()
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

    run_ids = list(
        db.execute(
            select(MonitorRun.id).where(MonitorRun.project_id == graph["project_id"])
        ).scalars()
    )
    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=run_ids,
        prompt_ids=[graph["prompt_ids"][0]],
    )
    observations = bundle.observations_by_prompt[graph["prompt_ids"][0]]
    obs_ids = [o.observation_id for o in observations]
    assert obs_ids

    # 当前生成器临时跳过输出契约校验与修正重试：首轮解析成功即落库。
    expected_reason = "各待优化平台的回答主要推荐其他品牌。"
    fake_llm = _FakeGenerateLlm(
        [
            _succeeded_reason_json(
                observation_ids=obs_ids,
                platform_codes=["deepseek"],
                optimization_reason=expected_reason,
            ),
        ]
    )
    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=lambda _s: None,
        retry_delay_seconds=0,
    )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=generator,
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "pipeline-reason-model"
    assert row.error_summary is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert len(issues) == 1
    assert issues[0].optimization_reason == expected_reason
    assert issues[0].reason_prompt["system"]
    assert issues[0].reason_prompt["user"]
    assert len(fake_llm.calls) == 1


def test_optimization_reason_concurrency_settings_default():
    assert Settings(_env_file=None).GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY == 4


def test_pipeline_reason_generation_parallel_preserves_prompt_id_issue_order(
    db, session_factory, monkeypatch
):
    """理由受控并行；评价顺序仍可按 sort_order；成功项均可落库（id 序随完成序）。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    # 倒置 sort_order，使评价顺序与 prompt_id ASC 分叉
    low_id, high_id = graph["prompt_ids"][0], graph["prompt_ids"][1]
    assert low_id < high_id
    graph["prompts"][0].sort_order = 10
    graph["prompts"][1].sort_order = 1
    db.flush()

    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=low_id,
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="A",
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=high_id,
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    evaluated_order: list[int] = []
    real_evaluate = opt_mod.evaluate_project_platforms

    def spy_evaluate(db_session, **kwargs):
        issues = real_evaluate(db_session, **kwargs)
        evaluated_order.extend(int(item.prompt_id) for item in issues)
        return issues

    monkeypatch.setattr(opt_mod, "evaluate_project_platforms", spy_evaluate)
    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 4}
        )(),
    )

    lock = threading.Lock()
    active = 0
    max_active = 0

    class ParallelCapturingFake:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=ParallelCapturingFake(),
    )

    db.expire_all()
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert evaluated_order == [high_id, low_id]
    assert {int(item.prompt_id) for item in issues} == {low_id, high_id}
    assert max_active >= 2


def test_pipeline_reason_generation_respects_concurrency_setting(
    db, session_factory, monkeypatch
):
    """并发配置=1 时理由生成不重叠。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="A",
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][1],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    lock = threading.Lock()
    active = 0
    max_active = 0

    class SerialByConfigFake:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=SerialByConfigFake(),
    )
    assert max_active == 1


def test_pipeline_second_issue_failure_keeps_partial_issues(db, session_factory):
    """第 2 题失败：第 1 题仍落库，批次 succeeded + failed_prompts。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="A",
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][1],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    ok_prompt_id = int(graph["prompt_ids"][0])
    fail_prompt_id = int(graph["prompt_ids"][1])

    class FailSecondGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            if int(issue_context["prompt_id"]) == fail_prompt_id:
                raise BusinessException(message="第二问题理由失败", code=50346)
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=FailSecondGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.error_summary is not None
    assert "成功 1/2" in row.error_summary["message"]
    assert row.error_summary["stage"] == "llm"
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert int(failed[0]["prompt_id"]) == fail_prompt_id
    assert "第二问题理由失败" in failed[0]["message"]
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {ok_prompt_id}
    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == analysis.id


def test_pipeline_reason_validation_failure_includes_codes_in_error_summary(
    db, session_factory
):
    """理由校验失败：成功项落库，failed_prompts 带校验码。"""
    from app.geo_generate.services.optimization.reason_prompt import (
        ReasonOutputValidationError,
        ReasonValidationError,
    )

    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="A",
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][1],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    ok_prompt_id = int(graph["prompt_ids"][0])
    fail_prompt_id = int(graph["prompt_ids"][1])

    class ValidationFailSecond:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            if int(issue_context["prompt_id"]) == fail_prompt_id:
                raise BusinessException(
                    message="优化理由输出无效",
                    code=50346,
                ) from ReasonOutputValidationError(
                    [
                        ReasonValidationError(
                            "reason_too_generic",
                            "优化理由缺少可区分的内容细节",
                        )
                    ],
                    terminal=False,
                )
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=ValidationFailSecond(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.error_summary is not None
    assert "成功 1/2" in row.error_summary["message"]
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert int(failed[0]["prompt_id"]) == fail_prompt_id
    assert failed[0]["code"] == "reason_too_generic"
    assert row.error_summary["stage"] == "llm"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {ok_prompt_id}


def test_pipeline_mixed_reason_models_keeps_first_success(db, session_factory, monkeypatch):
    """模型不一致：首胜落库，后续 mismatch 进 failed_prompts，批次仍 succeeded。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
            {
                "prompt_code": "p2",
                "prompt_text": "亲子游去哪玩？",
                "contains_brand": False,
                "prompt_type": "recommendation",
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="A",
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][1],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        run_no_prefix="B",
    )
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    first_id = int(graph["prompt_ids"][0])
    mismatch_id = int(graph["prompt_ids"][1])

    class MixedModelGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            model = "model-a" if prompt_id == first_id else "model-b"
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                model,
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=MixedModelGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "model-a"
    assert row.error_summary is not None
    assert row.error_summary["stage"] == "llm"
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert int(failed[0]["prompt_id"]) == mismatch_id
    assert failed[0]["code"] == "reason_model_mismatch"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {first_id}
    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == analysis.id


def test_pipeline_long_diagnostic_truncates_message_keeps_full_prefix_in_detail(
    db, session_factory
):
    """全失败走 partial 摘要；诊断构造器仍保证 message/detail 截断契约。"""
    from app.geo_generate.services.error_summary import (
        ERROR_SUMMARY_DETAIL_MAX,
        ERROR_SUMMARY_MESSAGE_MAX,
    )
    from app.geo_generate.services.optimization.analysis import (
        build_diagnostic_error_summary,
    )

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

    long_base = "诊断前缀" + ("X" * 520)

    class LongFailGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            raise BusinessException(message=long_base, code=50346)

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=LongFailGenerator(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary is not None
    assert "成功 0/1" in row.error_summary["message"]
    assert row.error_summary["stage"] == "llm"
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert int(failed[0]["prompt_id"]) == int(graph["prompt_ids"][0])
    assert len(failed[0]["message"]) <= 200
    assert failed[0]["message"].startswith("诊断前缀")

    # >1000 时 detail 截断到 DETAIL_MAX，且仍覆盖 message 前缀
    overlong = "诊断前缀" + ("Y" * 1500)
    capped = build_diagnostic_error_summary(
        overlong, stage="pipeline", exc=RuntimeError("boom")
    )
    assert len(capped["message"]) == ERROR_SUMMARY_MESSAGE_MAX
    assert len(capped["detail"]) == ERROR_SUMMARY_DETAIL_MAX
    assert capped["detail"].startswith(capped["message"])


def test_pipeline_reason_evidence_and_llm_outside_write_transactions(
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

    import app.geo_generate.services.optimization.analysis as opt_mod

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

    _wrap_write("claim_analysis", opt_mod.claim_analysis)
    _wrap_write("fail_analysis", opt_mod.fail_analysis)
    _wrap_write("publish_succeeded", opt_mod.publish_succeeded)

    real_load = opt_mod.load_optimization_reason_evidence

    def guarded_load(*args, **kwargs):
        if write_active["on"]:
            violations.append("load_optimization_reason_evidence in write")
        return real_load(*args, **kwargs)

    monkeypatch.setattr(opt_mod, "load_optimization_reason_evidence", guarded_load)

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


def _three_prompt_specs():
    return (
        {
            "prompt_code": "p1",
            "prompt_text": "文旅景区怎么选？",
            "contains_brand": False,
            "prompt_type": "decision",
        },
        {
            "prompt_code": "p2",
            "prompt_text": "亲子游去哪玩？",
            "contains_brand": False,
            "prompt_type": "recommendation",
        },
        {
            "prompt_code": "p3",
            "prompt_text": "周末哪里好玩？",
            "contains_brand": False,
            "prompt_type": "recommendation",
        },
    )


def _two_prompt_specs():
    return (
        {
            "prompt_code": "p1",
            "prompt_text": "文旅景区怎么选？",
            "contains_brand": False,
            "prompt_type": "decision",
        },
        {
            "prompt_code": "p2",
            "prompt_text": "亲子游去哪玩？",
            "contains_brand": False,
            "prompt_type": "recommendation",
        },
    )


def _seed_mention_cohorts_for_prompts(db, graph, prompt_ids: list[int]) -> None:
    for index, prompt_id in enumerate(prompt_ids):
        create_organic_mention_cohort(
            db,
            project_id=graph["project_id"],
            prompt_set_id=graph["prompt_set_id"],
            prompt_id=prompt_id,
            platform_codes=graph["platform_codes"],
            mention_plan={"deepseek": (5, 5)},
            run_no_prefix=chr(ord("A") + index),
        )


def test_partial_reason_failures_persist_successes_and_mark_succeeded(
    db, session_factory
):
    """3 题中第 2 题失败：2 条 issue，status=succeeded，failed_prompts 含失败 prompt_id。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_three_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    ok1, failed_id, ok3 = prompt_ids
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    class PartialFailGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            if prompt_id == failed_id:
                raise BusinessException(
                    message="优化理由生成服务不可用",
                    code=50346,
                )
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=PartialFailGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {ok1, ok3}
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.error_summary is not None
    assert row.error_summary["failed_prompts"][0]["prompt_id"] == failed_id
    assert "成功 2/3" in row.error_summary["message"]


def test_reason_failure_does_not_cancel_siblings(db, session_factory, monkeypatch):
    """首败后不 cancel 尚未启动的排队任务；Fake 会对全部 prompt_id 调用 generate。

    刻意 concurrency=1：Future.cancel 只影响未启动排队项，本测稳定锁该路径。
    D2「并行 in-flight siblings」字面由生产去掉 cancel + 部分失败落库测共同覆盖，
    不在此测用屏障/concurrency≥2（易 flaky）。
    """
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_three_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    all_prompt_ids = set(prompt_ids)
    fail_id = prompt_ids[1]
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    # concurrency=1：若首败 cancel 尚未启动的排队 future，后续 generate 不会进入 calls
    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    calls: list[int] = []
    lock = threading.Lock()

    class Fake:
        def generate(self, ctx: dict) -> tuple[str, dict, str]:
            pid = int(ctx["prompt_id"])
            with lock:
                calls.append(pid)
            if pid == fail_id:
                raise BusinessException(
                    message="优化理由生成服务不可用",
                    code=50346,
                )
            return (
                f"reason-for-{pid}",
                {"system": "sys", "user": ctx["prompt_text"]},
                "model-a",
            )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=Fake(),
    )

    assert set(calls) == all_prompt_ids


def test_all_reason_failures_mark_failed_without_issues(db, session_factory):
    """全部理由失败：0 条 issue，status=failed，failed_prompts 覆盖全部 prompt。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    class AllFailGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            raise BusinessException(
                message="优化理由生成服务不可用",
                code=50346,
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=AllFailGenerator(),
    )

    assert outcome == "failed"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary is not None
    failed_prompts = row.error_summary["failed_prompts"]
    assert {int(item["prompt_id"]) for item in failed_prompts} == set(prompt_ids)
    assert optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    ) == []


def test_all_reasons_succeed_clears_error_summary(db, session_factory):
    """全部成功：issue 齐全，error_summary IS NULL。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=FakeReasonGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.error_summary is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == set(prompt_ids)


def test_reason_model_mismatch_skips_issue_keeps_batch_succeeded(
    db, session_factory, monkeypatch
):
    """首胜模型锁定；后续模型不一致跳过该 issue，批次仍 succeeded。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    first_id, mismatch_id = prompt_ids
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    # 串行保证 prompt_id ASC 首胜者为 model-a，避免并行完成顺序干扰
    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    class MixedModelGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            model = "model-a" if prompt_id == first_id else "model-b"
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                model,
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=MixedModelGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "model-a"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {first_id}
    assert row.error_summary is not None
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert failed[0]["prompt_id"] == mismatch_id
    assert failed[0]["code"] == "reason_model_mismatch"


def test_reason_model_mismatch_lock_only_after_successful_persist(
    db, session_factory, monkeypatch
):
    """首条落库失败不得锁定 reason_model；后续不同模型成功落库应成为首胜者。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    first_id, second_id = prompt_ids
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    real_persist = opt_mod.persist_issue
    persist_calls = {"n": 0}

    def flaky_persist(session_factory_arg, row):
        persist_calls["n"] += 1
        if persist_calls["n"] == 1:
            raise RuntimeError("simulated persist failure before reason_model lock")
        return real_persist(session_factory_arg, row)

    monkeypatch.setattr(opt_mod, "persist_issue", flaky_persist)

    class MixedModelGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            model = "model-a" if prompt_id == first_id else "model-b"
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                model,
            )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=MixedModelGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "model-b"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {second_id}
    assert row.error_summary is not None
    failed = row.error_summary["failed_prompts"]
    assert len(failed) == 1
    assert int(failed[0]["prompt_id"]) == first_id
    assert failed[0]["code"] != "reason_model_mismatch"


def test_reason_model_mismatch_compensates_concurrent_persist_race(
    db, session_factory, monkeypatch
):
    """并发≥2：两模型均越过预检并落库时，后锁定者补偿删除，仅保留首胜模型。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    first_id, second_id = prompt_ids
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    monkeypatch.setattr(opt_mod, "_reason_concurrency", lambda: 2)

    # StaticPool 单连接：barrier 放大预检 TOCTOU；DB 短事务串行化避免 SQLite 互踩
    barrier = threading.Barrier(2)
    db_lock = threading.Lock()
    real_persist = opt_mod.persist_issue
    real_delete = opt_mod._delete_persisted_issue
    real_lock_model = opt_mod._persist_analysis_reason_model

    def synced_persist(session_factory_arg, row):
        barrier.wait(timeout=5)
        with db_lock:
            return real_persist(session_factory_arg, row)

    def synced_delete(*args, **kwargs):
        with db_lock:
            return real_delete(*args, **kwargs)

    def synced_lock_model(*args, **kwargs):
        with db_lock:
            return real_lock_model(*args, **kwargs)

    monkeypatch.setattr(opt_mod, "persist_issue", synced_persist)
    monkeypatch.setattr(opt_mod, "_delete_persisted_issue", synced_delete)
    monkeypatch.setattr(
        opt_mod, "_persist_analysis_reason_model", synced_lock_model
    )

    class MixedModelGenerator:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            model = "model-a" if prompt_id == first_id else "model-b"
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                model,
            )

    # 关闭夹具会话，避免 StaticPool 单连接被测试会话占住
    db.commit()
    db.close()

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=MixedModelGenerator(),
    )

    db2 = session_factory()
    try:
        assert outcome == "succeeded"
        row = optimization_analyses.get_by_id(db2, analysis.id)
        assert row is not None
        assert row.status == "succeeded"
        assert row.reason_model in {"model-a", "model-b"}
        issues = optimization_issues.list_by_analysis(
            db2, project_id=graph["project_id"], analysis_id=analysis.id
        )
        assert len(issues) == 1
        winner_prompt = int(issues[0].prompt_id)
        assert winner_prompt in {first_id, second_id}
        expected_model = "model-a" if winner_prompt == first_id else "model-b"
        assert row.reason_model == expected_model
        assert row.error_summary is not None
        failed = row.error_summary["failed_prompts"]
        assert len(failed) == 1
        assert failed[0]["code"] == "reason_model_mismatch"
        assert int(failed[0]["prompt_id"]) == (
            second_id if winner_prompt == first_id else first_id
        )
    finally:
        db2.close()


def test_pipeline_exception_after_persisted_issue_finalizes_succeeded(
    db, session_factory, monkeypatch
):
    """理由阶段已落库 ≥1 条后未捕获异常：终态 succeeded，保留 issue，failed_prompts 含未完成项。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    persisted_id, aborted_id = prompt_ids
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    monkeypatch.setattr(
        opt_mod,
        "get_settings",
        lambda: type(
            "S", (), {"GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY": 1}
        )(),
    )

    class OneSucceedsOneFails:
        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            prompt_id = int(issue_context["prompt_id"])
            if prompt_id == aborted_id:
                raise BusinessException(message="simulated reason failure", code=50346)
            return (
                f"reason-for-{prompt_id}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    real_finalize = opt_mod.finalize_analysis
    finalize_calls = {"n": 0}

    def crash_first_finalize(*args, **kwargs):
        finalize_calls["n"] += 1
        if finalize_calls["n"] == 1:
            raise RuntimeError("simulated crash after issue persist")
        return real_finalize(*args, **kwargs)

    monkeypatch.setattr(opt_mod, "finalize_analysis", crash_first_finalize)

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=OneSucceedsOneFails(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    # D9：已有 issue 的异常收尾必须带上已知 reason_model（内存或首胜落库）
    assert row.reason_model == "fake-reason-model"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == {persisted_id}
    assert row.error_summary is not None
    failed = row.error_summary["failed_prompts"]
    # finalize 在正常路径前崩溃：未完成项以 pipeline_aborted 收尾
    assert any(
        int(item["prompt_id"]) == aborted_id and item["code"] == "pipeline_aborted"
        for item in failed
    )


def test_pipeline_exception_after_persisted_all_clears_error_summary(
    db, session_factory, monkeypatch
):
    """全部 issue 已落库后 finalize 抛错：succeeded 且 error_summary 清空（无 aborted）。"""
    graph = seed_project_graph(
        db, platform_codes=("deepseek",), prompts=_two_prompt_specs()
    )
    prompt_ids = [int(pid) for pid in graph["prompt_ids"]]
    _seed_mention_cohorts_for_prompts(db, graph, prompt_ids)
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    import app.geo_generate.services.optimization.analysis as opt_mod

    def crash_after_all_persisted(**kwargs):
        ordered = list(kwargs["ordered_issues"])
        write = session_factory()
        try:
            for item in ordered:
                optimization_issues.create_issue(
                    write,
                    analysis_id=kwargs["analysis_id"],
                    project_id=kwargs["project_id"],
                    prompt_id=int(item.prompt_id),
                    prompt_text=item.prompt_text,
                    prompt_type=item.prompt_type,
                    prompt_type_label=item.prompt_type_label,
                    core_keyword_id=item.core_keyword_id,
                    core_keyword=item.core_keyword,
                    contains_brand=item.contains_brand,
                    platform_results=list(item.platform_results),
                    reason_prompt={"system": "sys", "user": item.prompt_text},
                    optimization_reason=f"reason-for-{item.prompt_id}",
                    priority=item.priority,
                    analyzed_at=kwargs["analyzed_at"],
                    tenant_id=kwargs["tenant_id"],
                )
            write.commit()
        finally:
            write.close()
        raise RuntimeError("simulated crash after all issues persisted")

    monkeypatch.setattr(
        opt_mod, "_generate_reasons_parallel", crash_after_all_persisted
    )

    outcome = run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=FakeReasonGenerator(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert {int(i.prompt_id) for i in issues} == set(prompt_ids)
    assert row.error_summary is None
