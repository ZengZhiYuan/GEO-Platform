"""优化分析 P2：编排状态机（认领 / 发布 / 失败 / 事务外调用）。"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import timedelta

from app.core.config import Settings
from app.core.exceptions import BusinessException
from app.geo_generate.repositories import optimization_analyses, optimization_issues
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.optimization_analysis import run_analysis_pipeline
from app.geo_generate.services.optimization_reason import (
    LlmOptimizationReasonGenerator,
    UnconfiguredOptimizationReasonGenerator,
)
from app.geo_generate.services.optimization_reason_evidence import (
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
    assert "未配置" in row.error_summary["message"]
    assert row.error_summary["stage"] == "llm"
    assert row.error_summary["exc_type"] is not None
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

    import app.geo_generate.services.optimization_analysis as opt_mod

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

    import app.geo_generate.services.optimization_analysis as opt_mod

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

    import app.geo_generate.services.optimization_analysis as opt_mod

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

    # 业务校验失败走修正重试（非法 JSON 的 parse_error 不会进入修正路径）
    invalid_first = _succeeded_reason_json(
        observation_ids=[999999],
        platform_codes=["deepseek"],
        optimization_reason="各待优化平台的回答主要推荐其他品牌。",
    )
    expected_reason = "各待优化平台的回答主要推荐其他品牌。"
    fake_llm = _FakeGenerateLlm(
        [
            invalid_first,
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
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert len(issues) == 1
    assert issues[0].optimization_reason == expected_reason
    assert issues[0].reason_prompt["system"]
    assert "999999" in issues[0].reason_prompt["user"]
    assert "【上一次无效输出】" in issues[0].reason_prompt["user"]
    assert len(fake_llm.calls) == 2


def test_optimization_reason_concurrency_settings_default():
    assert Settings(_env_file=None).GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY == 4


def test_pipeline_reason_generation_parallel_preserves_prompt_id_issue_order(
    db, session_factory, monkeypatch
):
    """理由受控并行；落库 issue 仍按 prompt_id ASC；评价顺序仍可按 sort_order。"""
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

    import app.geo_generate.services.optimization_analysis as opt_mod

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
    assert [int(item.prompt_id) for item in issues] == [low_id, high_id]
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

    import app.geo_generate.services.optimization_analysis as opt_mod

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


def test_pipeline_second_issue_failure_writes_no_partial_issues(db, session_factory):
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

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=FailSecondGenerator(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary is not None
    summary = row.error_summary["message"]
    assert "第二问题理由失败" in summary
    assert re.search(r"已通过 [01]/2", summary)
    assert f"失败 prompt_id={fail_prompt_id}" in summary
    assert row.error_summary["stage"] == "pipeline"
    assert row.error_summary["exc_type"] is not None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []
    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == prior.id


def test_pipeline_reason_validation_failure_includes_codes_in_error_summary(
    db, session_factory
):
    """理由校验失败时 error_summary 带已通过计数、失败 prompt_id 与校验码。"""
    from app.geo_generate.services.optimization_reason_prompt import (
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

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=ValidationFailSecond(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary is not None
    summary = row.error_summary["message"]
    assert re.search(r"已通过 [01]/2", summary)
    assert f"失败 prompt_id={fail_prompt_id}" in summary
    assert "reason_too_generic" in summary
    assert row.error_summary["stage"] == "pipeline"
    assert optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    ) == []


def test_pipeline_mixed_reason_models_fails_batch(db, session_factory):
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

    class MixedModelGenerator:
        def __init__(self) -> None:
            self.calls = 0

        def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            self.calls += 1
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                f"model-{self.calls}",
            )

    run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=MixedModelGenerator(),
    )

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary is not None
    assert "模型不一致" in row.error_summary["message"]
    assert row.error_summary["stage"] == "pipeline"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []
    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=graph["project_id"], tenant_id=TENANT_ID
    )
    assert latest is not None
    assert latest.id == prior.id


def test_pipeline_long_diagnostic_truncates_message_keeps_full_prefix_in_detail(
    db, session_factory
):
    """诊断 >500：message 截断 500，detail 至少保留脱敏全文前缀（≤1000）。"""
    from app.geo_generate.services.error_summary import (
        ERROR_SUMMARY_DETAIL_MAX,
        ERROR_SUMMARY_MESSAGE_MAX,
    )
    from app.geo_generate.services.optimization_analysis import (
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

    # 诊断全文 >500 且 ≤1000：验证 message 截断，detail 保留含进度后缀的全文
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
    message = row.error_summary["message"]
    detail = row.error_summary["detail"]
    assert len(message) == ERROR_SUMMARY_MESSAGE_MAX
    assert message.startswith("诊断前缀")
    assert detail is not None
    assert ERROR_SUMMARY_MESSAGE_MAX < len(detail) <= ERROR_SUMMARY_DETAIL_MAX
    assert detail.startswith(message)
    assert "已通过 0/1" in detail
    assert f"失败 prompt_id={graph['prompt_ids'][0]}" in detail
    assert row.error_summary["stage"] == "pipeline"
    assert row.error_summary["exc_type"] is not None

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
