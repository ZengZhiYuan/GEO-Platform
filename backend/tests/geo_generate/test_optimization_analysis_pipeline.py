"""优化分析 P2：编排状态机（认领 / 发布 / 失败 / 事务外调用）。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import anyio
import pytest

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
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


async def _async_noop_sleep(seconds: float) -> None:
    """统一 transport retry 的 async sleep 注入：测试中不真正等待。"""


def _reason_context() -> LLMCallContext:
    """测试用 LLM 调用上下文：与生产 factory 同源，仅 operation 标记测试。"""
    return LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_OPTIMIZATION_REASON,
        operation="test_optimization_reason",
        biz_type="optimization_reason",
    )


class FakeReasonGenerator:
    def __init__(self) -> None:
        self.close_count = 0

    async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        return (
            f"reason-for-{issue_context['prompt_id']}",
            {"system": "sys", "user": issue_context["prompt_text"]},
            "fake-reason-model",
        )

    async def aclose(self) -> None:
        self.close_count += 1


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


@pytest.mark.anyio
async def test_pipeline_all_ok_publishes_empty_succeeded_batch(db, session_factory):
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

    await run_analysis_pipeline(session_factory, analysis.id)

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


@pytest.mark.anyio
async def test_pipeline_no_eligible_run_fails_without_issues(db, session_factory):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    await run_analysis_pipeline(session_factory, analysis.id)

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


@pytest.mark.anyio
async def test_pipeline_unconfigured_reason_fails_preserves_prior_succeeded(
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

    await run_analysis_pipeline(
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


@pytest.mark.anyio
async def test_pipeline_fake_reason_publishes_issues(db, session_factory):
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

    await run_analysis_pipeline(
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


@pytest.mark.anyio
async def test_pipeline_second_run_is_idempotent_no_duplicate_issues(db, session_factory):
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

    await run_analysis_pipeline(session_factory, analysis.id)
    await run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


@pytest.mark.anyio
async def test_pipeline_monitoring_and_reason_outside_write_transactions(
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

    async def guarded_generate(issue_context):
        if write_active["on"]:
            violations.append("reason_generator.generate in write")
        return await real_generate(issue_context)

    fake.generate = guarded_generate  # type: ignore[method-assign]

    await run_analysis_pipeline(session_factory, analysis.id, reason_generator=fake)

    assert violations == []
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"


@pytest.mark.anyio
async def test_pipeline_empty_issues_does_not_build_default_reason_generator(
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

    async def boom():
        raise AssertionError("default reason generator must not be built")

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", boom)

    await run_analysis_pipeline(session_factory, analysis.id)

    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []


@pytest.mark.anyio
async def test_pipeline_nonempty_issues_builds_default_generator_after_evaluation(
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
    fake = FakeReasonGenerator()

    async def factory():
        factory_calls.append("built")
        return fake

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", factory)

    await run_analysis_pipeline(session_factory, analysis.id)

    assert factory_calls == ["built"]
    # SPEC §5.2/§13：流水线自建默认生成器必须恰好关闭一次
    assert fake.close_count == 1
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"
    assert row.reason_model == "fake-reason-model"


@pytest.mark.anyio
async def test_pipeline_default_generator_closed_once_on_failure(
    db, session_factory, monkeypatch
):
    """理由生成失败（终态 failed）时，流水线自建的默认生成器仍恰好关闭一次。"""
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

    class FailingFakeReasonGenerator(FakeReasonGenerator):
        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            raise BusinessException(message="理由生成失败", code=50346)

    fake = FailingFakeReasonGenerator()

    async def factory():
        return fake

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", factory)

    outcome = await run_analysis_pipeline(session_factory, analysis.id)

    assert outcome == "failed"
    assert fake.close_count == 1
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"


@pytest.mark.anyio
async def test_pipeline_does_not_close_injected_reason_generator(
    db, session_factory, monkeypatch
):
    """注入的生成器由调用方持有并关闭，流水线不得关闭。"""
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

    fake = FakeReasonGenerator()
    await run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=fake,
    )

    assert fake.close_count == 0
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"


@pytest.mark.anyio
async def test_pipeline_default_generator_closed_when_evidence_load_raises(
    db, session_factory, monkeypatch
):
    """证据加载抛错（构建与生成循环之间）时，自建默认生成器仍恰好关闭一次。"""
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

    def boom(db_session, **kwargs):
        raise RuntimeError("evidence load boom")

    monkeypatch.setattr(opt_mod, "load_optimization_reason_evidence", boom)

    fake = FakeReasonGenerator()

    async def factory():
        return fake

    monkeypatch.setattr(opt_mod, "build_default_optimization_reason_generator", factory)

    outcome = await run_analysis_pipeline(session_factory, analysis.id)

    assert outcome == "failed"
    assert fake.close_count == 1
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "failed"


@pytest.mark.anyio
async def test_pipeline_batch_loads_evidence_once_with_full_context(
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
        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            captured.append(issue_context)
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    await run_analysis_pipeline(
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

    async def generate_parsed(
        self,
        request: Any,
        *,
        failure_context: LLMCallContext,
    ):
        from app.geo_generate.services.llm import GenerateLlmError

        response_model = request.response_model
        self.calls.append(
            {
                "system_prompt": request.system_prompt,
                "user_prompt": request.user_prompt,
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
                "response_format": request.response_format,
                "response_model": response_model,
                "failure_context": failure_context,
            }
        )
        if not self._outputs:
            raise AssertionError("unexpected extra LLM call")
        item = self._outputs.pop(0)
        if isinstance(item, response_model):
            return item
        if isinstance(item, dict):
            return response_model.model_validate(item)
        try:
            return response_model.model_validate(json.loads(str(item)))
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            raise GenerateLlmError(
                "structured output parse failed",
                retryable=False,
                code="parse_error",
            ) from exc


@pytest.mark.anyio
async def test_pipeline_real_reason_success_persists_final_prompt_and_model(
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
        failure_context=_reason_context(),
        sleep=_async_noop_sleep,
    )

    await run_analysis_pipeline(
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


@pytest.mark.anyio
async def test_pipeline_reason_generation_order_follows_prompt_id_asc(
    db, session_factory, monkeypatch
):
    """理由串行按 prompt_id ASC；评价顺序仍可按 sort_order ASC, id ASC。"""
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

    generate_order: list[int] = []

    class OrderCapturingFake:
        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            generate_order.append(int(issue_context["prompt_id"]))
            await anyio.sleep(0)  # 让出事件循环：若实现并行化，顺序断言必然失败
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    await run_analysis_pipeline(
        session_factory,
        analysis.id,
        reason_generator=OrderCapturingFake(),
    )

    assert evaluated_order == [high_id, low_id]
    assert generate_order == [low_id, high_id]


@pytest.mark.anyio
async def test_pipeline_claim_committed_and_issues_unpublished_during_generation(
    db, session_factory
):
    """generator 执行期间：独立 Session 可见 claim 已提交（running），issues 尚未发布。"""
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
    analysis_id = int(analysis.id)
    project_id = graph["project_id"]

    observed: dict[str, Any] = {}

    class ClaimObservingGenerator:
        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            check_db = session_factory()
            try:
                row = optimization_analyses.get_by_id(check_db, analysis_id)
                issues = optimization_issues.list_by_analysis(
                    check_db, project_id=project_id, analysis_id=analysis_id
                )
                observed["status"] = str(row.status) if row is not None else None
                observed["issue_count"] = len(issues)
            finally:
                check_db.close()
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    await run_analysis_pipeline(
        session_factory,
        analysis_id,
        reason_generator=ClaimObservingGenerator(),
    )

    # claim 在独立短事务内已提交；issues 仍要等全批理由成功后单事务发布
    assert observed == {"status": "running", "issue_count": 0}
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis_id)
    assert row is not None
    assert row.status == "succeeded"
    assert len(
        optimization_issues.list_by_analysis(
            db, project_id=project_id, analysis_id=analysis_id
        )
    ) == 1


@pytest.mark.anyio
async def test_pipeline_second_issue_failure_writes_no_partial_issues(db, session_factory):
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

    class FailSecondGenerator:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            self.calls += 1
            if self.calls >= 2:
                raise BusinessException(message="第二问题理由失败", code=50346)
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                "fake-reason-model",
            )

    await run_analysis_pipeline(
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
    assert "已通过 1/2" in summary
    assert f"失败 prompt_id={graph['prompt_ids'][1]}" in summary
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


@pytest.mark.anyio
async def test_pipeline_reason_validation_failure_includes_codes_in_error_summary(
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

    class ValidationFailSecond:
        def __init__(self) -> None:
            self.calls = 0

        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            self.calls += 1
            if self.calls >= 2:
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

    await run_analysis_pipeline(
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
    assert "已通过 1/2" in summary
    assert f"失败 prompt_id={graph['prompt_ids'][1]}" in summary
    assert "reason_too_generic" in summary
    assert row.error_summary["stage"] == "pipeline"
    assert optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    ) == []


@pytest.mark.anyio
async def test_pipeline_mixed_reason_models_fails_batch(db, session_factory):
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

        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            self.calls += 1
            return (
                f"reason-for-{issue_context['prompt_id']}",
                {"system": "sys", "user": issue_context["prompt_text"]},
                f"model-{self.calls}",
            )

    await run_analysis_pipeline(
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


@pytest.mark.anyio
async def test_pipeline_long_diagnostic_truncates_message_keeps_full_prefix_in_detail(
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
        async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
            raise BusinessException(message=long_base, code=50346)

    await run_analysis_pipeline(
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


@pytest.mark.anyio
async def test_pipeline_reason_evidence_and_llm_outside_write_transactions(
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

    async def guarded_generate(issue_context):
        if write_active["on"]:
            violations.append("reason_generator.generate in write")
        return await real_generate(issue_context)

    fake.generate = guarded_generate  # type: ignore[method-assign]

    await run_analysis_pipeline(session_factory, analysis.id, reason_generator=fake)

    assert violations == []
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "succeeded"


def test_finalize_analysis_guarded_hits_and_rejects_stale(db, session_factory):
    """终态守卫（SPEC §8.1）：running 且 started_at 一致命中；世代过期/非 running 拒绝。"""
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()

    started_at = now_store()
    claimed = optimization_analyses.claim_pending_analysis(
        db, analysis.id, started_at=started_at
    )
    assert claimed is not None
    db.commit()

    ok = optimization_analyses.finalize_analysis_guarded(
        db,
        analysis.id,
        expected_started_at=started_at,
        status="succeeded",
        completed_at=started_at,
        reason_model=None,
    )
    db.commit()
    assert ok is True
    db.refresh(claimed)
    assert claimed.status == "succeeded"

    # 世代过期（模拟其他执行者回收后重新认领）→ 拒绝且不改行
    analysis2 = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()
    start2 = now_store()
    claimed2 = optimization_analyses.claim_pending_analysis(
        db, analysis2.id, started_at=start2
    )
    assert claimed2 is not None
    db.commit()
    # 独立 Session 模拟其他执行者改写 started_at（同 Session 会同步 ORM 对象，掩盖语义）
    other = session_factory()
    try:
        from sqlalchemy import update

        from app.geo_generate.models import OptimizationAnalysis

        other.execute(
            update(OptimizationAnalysis)
            .where(OptimizationAnalysis.id == analysis2.id)
            .values(started_at=start2 + timedelta(minutes=5))
        )
        other.commit()
    finally:
        other.close()
    ok = optimization_analyses.finalize_analysis_guarded(
        db,
        analysis2.id,
        expected_started_at=start2,
        status="failed",
        error_summary={"message": "stale"},
        completed_at=start2,
    )
    db.commit()
    assert ok is False
    db.refresh(claimed2)
    assert claimed2.status == "running"
    assert claimed2.completed_at is None


def test_publish_succeeded_loses_claim_writes_no_issues(db, session_factory):
    """失去 claim 时 publish_succeeded 不发布终态、不残留 issue。"""
    from app.geo_generate.services import optimization_analysis as opt_mod

    graph = seed_project_graph(db, platform_codes=("deepseek",))
    analysis = _create_pending_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
    )
    db.commit()
    started_at = now_store()
    claimed = optimization_analyses.claim_pending_analysis(
        db, analysis.id, started_at=started_at
    )
    assert claimed is not None
    db.commit()

    other = session_factory()
    try:
        from sqlalchemy import update

        from app.geo_generate.models import OptimizationAnalysis

        other.execute(
            update(OptimizationAnalysis)
            .where(OptimizationAnalysis.id == analysis.id)
            .values(started_at=started_at + timedelta(minutes=5))
        )
        other.commit()
    finally:
        other.close()

    ok = opt_mod.publish_succeeded(
        db,
        analysis.id,
        expected_started_at=started_at,
        monitor_run_ids=[1],
        issues=[{"analysis_id": analysis.id, "prompt_id": 1}],
        reason_model="fake-reason-model",
    )
    db.commit()
    assert ok is False
    db.expire_all()
    row = optimization_analyses.get_by_id(db, analysis.id)
    assert row is not None
    assert row.status == "running"
    assert row.completed_at is None
    assert row.reason_model is None
    issues = optimization_issues.list_by_analysis(
        db, project_id=graph["project_id"], analysis_id=analysis.id
    )
    assert issues == []
