"""分析查询与看板 API 测试。"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from app.geo_monitoring.analysis.metrics import compute_rate

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import Brand, MonitorRun, MonitorProject, AIPlatform, Prompt, PromptSet
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    PlatformInsight,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.analytics_cache import build_analytics_cache_key
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

from tests.geo_monitoring.agents.test_graph import _seed_run
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service


def _get_internal_competitor_analysis_scoped(
    session_factory,
    project_id: int,
) -> dict[str, Any]:
    """按旧公开竞品分析路由同口径（daily-latest / 最近 Run）解析 metric scope 后调用内部 builder。

    公开路由已替换为精简 ``/competitor-analysis``，Dashboard/概览与竞品分析内部口径一致性
    回归改为直接调用 service：先经 ``resolve_metric_scope`` 选 Run，再调
    ``_build_competitor_analysis_from_scope``，与旧公开路由内部路径一致。
    """
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope

    with session_factory() as db:
        scope = resolve_metric_scope(db, project_id, run_id=None, start_at=None, end_at=None)
        return competitor_analysis_service._build_competitor_analysis_from_scope(
            db,
            project_id,
            scope,
            platform_codes=None,
            brand_scope="top5",
            request_start_at=None,
            request_end_at=None,
        )


@pytest.fixture
def analyzed_run(client, session_factory, monkeypatch):
    from app.geo_monitoring.models import MonitorRun

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        # history scope / daily-latest 要求 completed_at；seed 默认未写。
        if run.completed_at is None:
            completed = datetime(2026, 7, 1, 12, 0, 0)
            run.completed_at = completed
            run.finished_at = completed
        db.commit()
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


def test_manual_analyze_trigger(client, analyzed_run):
    response = client.post(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/analyze"
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["queued"] is True
    assert body["data"]["analysis_status"] == "pending"
    assert body["data"]["run_analysis_status"] in {
        "completed",
        "partial_success",
        "skipped",
    }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_get_run_analysis(client, analyzed_run):
    response = client.get(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/analysis"
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["run_id"] == analyzed_run["run_id"]
    assert len(body["data"]["platforms"]) == 1
    platform = body["data"]["platforms"][0]
    assert platform["platform_code"] == "qwen"
    assert platform["valid_answer_count"] == 1
    assert platform["brand_mention_rate"] is not None
    assert platform["brand_top1_mention_rate"] == "1.0000"
    assert platform["brand_top3_mention_rate"] == "1.0000"
    # Task 5：API 暴露品牌指标样本池计数与版本元数据
    assert platform["brand_metric_answer_count"] == 1
    assert platform["excluded_brand_answer_count"] == 0
    metrics_blob = (platform.get("summary_json") or {}).get("metrics") or {}
    assert metrics_blob.get("calculation_version") == 3
    assert metrics_blob.get("metric_scope") == "organic_brand"
    assert metrics_blob.get("valid_answer_count") == 1
    assert metrics_blob.get("brand_metric_answer_count") == 1
    assert metrics_blob.get("excluded_brand_answer_count") == 0


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_analyze_fails_when_contains_brand_snapshot_missing(session_factory):
    """Task 5：QueryTask 缺少 contains_brand 快照时分析必须明确失败。

    错误信息需要提示历史修复（不允许偷偷归零）。"""
    import pytest
    from app.geo_monitoring.services.analysis import run_analysis

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        # 强制把所有任务的 request_json 重置为 None 模拟历史脏数据
        from app.geo_monitoring.models import QueryTask

        rows = (
            db.execute(
                select(QueryTask).where(QueryTask.run_id == seeded["run_id"])
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.request_json = None
        db.commit()

    with session_factory() as db:
        with pytest.raises(ValueError) as exc:
            run_analysis(db, seeded["run_id"], llm_client=None)
        message = str(exc.value)
        assert "contains_brand" in message
        assert "修复" in message or "历史" in message


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_get_run_analysis_reports_mixed_natural_and_brand_directed_counts(
    client, session_factory, monkeypatch
):
    """Task 5：混合自然 + 品牌导向样本池的 Run 暴露两个计数。"""
    from datetime import datetime, timezone

    from app.geo_monitoring.models import (
        AIPlatform,
        Answer,
        Brand,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        QueryTask,
    )

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        project = MonitorProject(
            project_name="混合池测试",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品B",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="分析集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        # 同一 run 同平台必须不同 prompt（run_id+prompt_id+platform_code 唯一）
        natural_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="n1",
            prompt_text="哪个品牌更好？",
        )
        brand_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="b1",
            prompt_text="目标品牌怎么样？",
        )
        db.add_all([natural_prompt, brand_prompt])
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="qwen",
                model_name="qwen-model",
                enabled=True,
            )
        )
        run = MonitorRun(
            run_no="RUN-MIXED-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        # 自然池（contains_brand=False）+ 品牌导向池（contains_brand=True）
        for index, (prompt_obj, contains_brand) in enumerate(
            ((natural_prompt, False), (brand_prompt, True))
        ):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt_obj.id,
                platform_code="qwen",
                idempotency_key=f"mixed-{run.id}-{index}",
                status="success",
                request_json={"contains_brand": contains_brand},
                completed_at=now,
                finished_at=now,
            )
            db.add(task)
            db.flush()
            text = "推荐目标品牌"
            db.add(
                Answer(
                    task_id=task.id,
                    platform_code="qwen",
                    prompt_id=prompt_obj.id,
                    raw_text=text,
                    normalized_text=text,
                    model_name="qwen-model",
                )
            )
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.json()["code"] == 0

    response = client.get(f"/api/geo-monitoring/runs/{run_id}/analysis")
    body = response.json()
    assert body["code"] == 0
    platform = body["data"]["platforms"][0]
    # 全量有效回答 2 条；自然池 1 条；品牌导向被排除 1 条
    assert platform["valid_answer_count"] == 2
    assert platform["brand_metric_answer_count"] == 1
    assert platform["excluded_brand_answer_count"] == 1


def test_get_agent_executions(client, analyzed_run):
    response = client.get(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/agent-executions"
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1
    assert any(
        item["agent_code"] == "analysis_orchestrator"
        for item in body["data"]["items"]
    )


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_latest_summary(client, session_factory, analyzed_run):
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["project_id"] == analyzed_run["project_id"]
    latest_run = data["latest_run"]
    assert latest_run["run_id"] == analyzed_run["run_id"]
    assert latest_run["platform_codes"] == ["qwen"]
    assert len(data["platforms"]) == 1

    platform = data["platforms"][0]
    assert platform["platform_code"] == "qwen"
    assert platform["platform_name"] == "通义千问"
    assert platform["collection"]["succeeded_tasks"] == 1
    assert platform["analysis"]["valid_answer_count"] == 1
    # project dashboard 复用 _platform_analysis_payload 但不注入平台名次，固定为 null。
    assert platform["analysis"]["comprehensive_rank"] is None

    summary = data["summary"]
    assert summary["scope"] == "all"
    assert summary["valid_answer_count"] == 1
    assert summary["brand_mention_rate"] is not None
    assert summary["brand_top1_mention_rate"] == "1.000000"
    assert summary["brand_top3_mention_rate"] == "1.000000"
    assert any(item["metric_code"] == "brand_visibility" for item in summary["metrics"])
    assert any(
        item["metric_code"] == "brand_top1_mention_rate"
        for item in summary["metrics"]
    )
    assert any(
        item["metric_code"] == "brand_top3_mention_rate"
        for item in summary["metrics"]
    )
    assert any(
        item["metric_code"] == "brand_visibility" and item["platform_code"] == "qwen"
        for item in platform["metrics"]
    )
    assert any(
        item["metric_code"] == "brand_top3_mention_rate"
        and item["platform_code"] == "qwen"
        for item in platform["metrics"]
    )


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_analysis_not_null_after_analysis_failure(
    session_factory,
):
    """分析在 LLM 前已落确定性指标；即使随后失败，dashboard overview 的
    platforms[].analysis 不为 null（test #6 用户侧契约）。"""
    from app.geo_monitoring.agents.llm import AgentLLMRequest
    from app.geo_monitoring.services.analysis import run_analysis
    from app.geo_monitoring.services.dashboard import build_dashboard_overview

    class _CrashingLLMClient:
        async def generate_structured(self, request: AgentLLMRequest):  # type: ignore[no-untyped-def]
            raise RuntimeError("LLM exploded mid-analysis")

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        with pytest.raises(RuntimeError):
            run_analysis(db, seeded["run_id"], llm_client=_CrashingLLMClient())

    # 模拟 actor 在异常后把 run 收尾为 failed（确定性指标已落库）
    with session_factory() as db:
        from app.geo_monitoring.models import MonitorRun

        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "failed"
        db.commit()

    with session_factory() as db:
        overview = build_dashboard_overview(
            db, seeded["project_id"], run_id=seeded["run_id"]
        )

    assert overview["run_id"] == seeded["run_id"]
    assert len(overview["platforms"]) == 1
    analysis = overview["platforms"][0]["analysis"]
    assert analysis is not None
    assert analysis["platform_code"] == "qwen"
    assert analysis["valid_answer_count"] == 1


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_analyze_persists_extended_metric_snapshots(client, session_factory, analyzed_run):
    from app.geo_monitoring.services.analysis import MetricSnapshot

    run_id = analyzed_run["run_id"]
    with session_factory() as db:
        snapshots = list(
            db.execute(
                select(MetricSnapshot).where(
                    MetricSnapshot.run_id == run_id,
                    MetricSnapshot.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
    codes = {row.metric_code for row in snapshots}
    assert "average_mention_rank" in codes
    assert "share_of_voice" in codes
    assert "brand_top10_mention_rate" in codes
    assert "brand_mention_total_count" in codes
    assert "positive_rate" in codes
    assert "neutral_rate" in codes
    assert "negative_rate" in codes
    brand_snapshots = [row for row in snapshots if row.brand_id is not None]
    assert brand_snapshots
    assert any(
        row.metric_code == "share_of_voice" and row.brand_id is not None
        for row in brand_snapshots
    )
    rank_rows = [
        row
        for row in snapshots
        if row.metric_code == "brand_rank_score"
    ]
    assert rank_rows
    platform_row = next(row for row in rank_rows if row.brand_id is None)
    assert platform_row.denominator is not None
    assert platform_row.denominator > 0
    assert platform_row.metric_value is not None
    assert platform_row.metric_json["observation_count"] >= 0
    assert platform_row.metric_json["score"] == str(platform_row.metric_value)
    assert any(
        row.brand_id == analyzed_run["target_brand_id"]
        for row in rank_rows
    )

    # Task 5：每条快照的 metric_json 必须包含版本 + 作用域 + 三个计数。
    for row in snapshots:
        payload = row.metric_json or {}
        assert payload.get("calculation_version") == 3, row.metric_code
        assert payload.get("metric_scope") in {"organic_brand", "all_valid"}, row.metric_code
        assert "valid_answer_count" in payload, row.metric_code
        assert "brand_metric_answer_count" in payload, row.metric_code
        assert "excluded_brand_answer_count" in payload, row.metric_code

    # 品牌指标分类校验：自然品牌指标 metric_scope=organic_brand，全量指标 all_valid
    brand_codes = {
        "brand_visibility",
        "brand_top1_mention_rate",
        "brand_top3_mention_rate",
        "brand_top10_mention_rate",
        "brand_mention_total_count",
        "brand_rank_score",
        "share_of_voice",
        "average_mention_rank",
        "brand_mention_rate",
    }
    all_valid_codes = {
        "citation_rate",
        "source_coverage",
        "positive_rate",
        "neutral_rate",
        "negative_rate",
        "recommendation_combined_rate",
    }
    for row in snapshots:
        if row.metric_code in brand_codes:
            assert (row.metric_json or {}).get("metric_scope") == "organic_brand", (
                row.metric_code
            )
        if row.metric_code in all_valid_codes:
            assert (row.metric_json or {}).get("metric_scope") == "all_valid", (
                row.metric_code
            )


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_summary_pools_brand_rank_score_decimal_numerator(
    client, session_factory, analyzed_run
):
    """summary.metrics 对 brand_rank_score 的小数排名价值分子做 Decimal 聚合，
    int() 截断会让小于 1 的分子归零，导致 dashboard 汇总展示错误。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot

    run_id = analyzed_run["run_id"]
    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        row = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_rank_score",
                MetricSnapshot.brand_id.is_(None),
            )
        ).scalar_one()
        # 模拟指数排名价值小数分子 0.65（第 2 名，p=0.65）/ 有效回答 2
        row.numerator = Decimal("0.6500")
        row.denominator = Decimal("2")
        db.commit()

    metrics = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard"
    ).json()["data"]["summary"]["metrics"]
    rank_metric = next(
        metric for metric in metrics if metric["metric_code"] == "brand_rank_score"
    )
    # 未截断：0.65 / 2 = 0.325，而非 int(0.65)=0 -> 0.000000
    assert Decimal(rank_metric["numerator"]) == Decimal("0.65")
    assert Decimal(rank_metric["denominator"]) == Decimal("2")
    assert rank_metric["metric_value"] == "0.325000"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_platform_metrics_exclude_brand_snapshots(
    client, session_factory, analyzed_run
):
    from app.geo_monitoring.services.analysis import MetricSnapshot

    run_id = analyzed_run["run_id"]
    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        brand_snapshots = list(
            db.execute(
                select(MetricSnapshot).where(
                    MetricSnapshot.run_id == run_id,
                    MetricSnapshot.brand_id.is_not(None),
                )
            )
            .scalars()
            .all()
        )
        assert brand_snapshots

    response = client.get(f"/api/geo-monitoring/projects/{project_id}/dashboard")
    body = response.json()
    assert body["code"] == 0
    platform = body["data"]["platforms"][0]
    assert all(item.get("brand_id") is None for item in platform["metrics"])
    metric_codes = {item["metric_code"] for item in platform["metrics"]}
    assert "average_mention_rank" in metric_codes
    assert "brand_mention_rate" not in metric_codes


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_share_of_voice_counts_competitors(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id,
                Brand.brand_type == "competitor",
            )
        ).scalar_one()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    collected_at = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        from app.geo_monitoring.models import Answer, AnswerBrandResult

        answer = db.execute(select(Answer)).scalar_one()
        answer.collected_at = collected_at
        target_result = db.execute(
            select(AnswerBrandResult).where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == target_id,
            )
        ).scalar_one()
        target_result.is_mentioned = True
        competitor_result = db.execute(
            select(AnswerBrandResult).where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == competitor_id,
            )
        ).scalar_one()
        competitor_result.is_mentioned = True
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "run_id": run_id,
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    )
    assert response.json()["data"]["kpis"]["share_of_voice"] == "0.5000"


@pytest.fixture
def multi_platform_analyzed_run(client, session_factory, monkeypatch):
    from app.geo_monitoring.models import MonitorRun

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        if run.completed_at is None:
            completed = datetime(2026, 7, 1, 12, 0, 0)
            run.completed_at = completed
            run.finished_at = completed
        db.commit()
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_multi_platform_summary_and_breakdown(
    client, multi_platform_analyzed_run
):
    project_id = multi_platform_analyzed_run["project_id"]
    response = client.get(f"/api/geo-monitoring/projects/{project_id}/dashboard")
    body = response.json()
    assert body["code"] == 0
    data = body["data"]

    assert set(data["latest_run"]["platform_codes"]) == {"qwen", "deepseek"}
    assert len(data["platforms"]) == 2
    codes = {item["platform_code"] for item in data["platforms"]}
    assert codes == {"qwen", "deepseek"}

    summary = data["summary"]
    assert summary["valid_answer_count"] == 2
    assert summary["brand_mention_count"] == 2
    assert summary["brand_mention_rate"] == "1.000000"
    assert summary["brand_top1_mention_count"] == 2
    assert summary["brand_top1_mention_rate"] == "1.000000"
    assert summary["brand_top3_mention_count"] == 2
    assert summary["brand_top3_mention_rate"] == "1.000000"

    for platform in data["platforms"]:
        assert platform["collection"]["succeeded_tasks"] == 1
        assert platform["analysis"]["valid_answer_count"] == 1
        assert platform["analysis"]["brand_mention_rate"] == "1.0000"
        assert platform["analysis"]["brand_top1_mention_rate"] == "1.0000"
        assert platform["analysis"]["brand_top3_mention_rate"] == "1.0000"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_filter_by_run_id(client, multi_platform_analyzed_run):
    project_id = multi_platform_analyzed_run["project_id"]
    run_id = multi_platform_analyzed_run["run_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["latest_run"]["run_id"] == run_id


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_collection_only_run(client, session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",), with_valid_answers=True)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["latest_run"]["platform_codes"] == ["qwen"]
    assert data["summary"] is None
    platform = data["platforms"][0]
    assert platform["collection"]["succeeded_tasks"] == 1
    assert platform["analysis"] is None
    assert platform["metrics"] == []


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_filter_by_metric_and_platform(client, analyzed_run):
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "mention_rate", "platform_code": "qwen"},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1
    item = body["data"]["items"][0]
    assert item["metric_code"] == "mention_rate"
    assert item["brand_id"] is not None  # 默认全品牌，不再返回 brand_id null 平台行
    assert item["platform_code"] == "qwen"


def test_project_trends_rejects_legacy_long_metric_codes(client, analyzed_run):
    for legacy in (
        "brand_visibility",
        "brand_mention_rate",
        "brand_top1_mention_rate",
        "brand_comprehensive_rank",
        "average_mention_rank",
        "brand_rank_score",
        "brand_mention_total_count",
    ):
        body = client.get(
            f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
            params={"metric_code": legacy, "platform_code": "qwen"},
        ).json()
        assert body["code"] == 422, legacy


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_id_returns_short_metric_code(
    client, session_factory, analyzed_run
):
    from app.geo_monitoring.services.analysis import MetricSnapshot

    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        brand_snapshot = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == analyzed_run["run_id"],
                MetricSnapshot.brand_id.is_not(None),
                MetricSnapshot.metric_code == "brand_mention_rate",
            )
        ).scalars().first()
    assert brand_snapshot is not None
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_snapshot.brand_id,
            "platform_code": "qwen",
        },
    ).json()
    assert body["code"] == 0
    assert body["data"]["items"][0]["metric_code"] == "mention_rate"
    assert body["data"]["items"][0]["brand_id"] == brand_snapshot.brand_id


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_mention_rate_without_brand_returns_all_brands(
    client, session_factory, analyzed_run
):
    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        seed_brand_ids = set(
            db.execute(
                select(Brand.id)
                .where(
                    Brand.project_id == project_id,
                    Brand.is_deleted.is_(False),
                    Brand.brand_type.in_(("target", "competitor")),
                )
            )
            .scalars()
            .all()
        )
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={"metric_code": "mention_rate", "platform_code": "qwen"},
    ).json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1
    brand_ids = {item["brand_id"] for item in body["data"]["items"]}
    assert None not in brand_ids
    assert len(brand_ids) >= 1
    if len(seed_brand_ids) >= 2:
        assert len(brand_ids) >= 2


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_mention_rate_matches_brand_row_not_visibility(
    client, session_factory, analyzed_run
):
    """mention_rate 读 brand_mention_rate 品牌行；与 brand_visibility 平台行对比钉死口径。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot

    project_id = analyzed_run["project_id"]
    run_id = analyzed_run["run_id"]
    with session_factory() as db:
        brand_row = (
            db.execute(
                select(MetricSnapshot).where(
                    MetricSnapshot.run_id == run_id,
                    MetricSnapshot.metric_code == "brand_mention_rate",
                    MetricSnapshot.brand_id.is_not(None),
                    MetricSnapshot.platform_code == "qwen",
                    MetricSnapshot.prompt_id.is_(None),
                )
            )
            .scalars()
            .first()
        )
        visibility_row = (
            db.execute(
                select(MetricSnapshot).where(
                    MetricSnapshot.run_id == run_id,
                    MetricSnapshot.metric_code == "brand_visibility",
                    MetricSnapshot.brand_id.is_(None),
                    MetricSnapshot.platform_code == "qwen",
                    MetricSnapshot.prompt_id.is_(None),
                )
            )
            .scalars()
            .first()
        )
    assert brand_row is not None
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_row.brand_id,
            "platform_code": "qwen",
        },
    ).json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    assert item["metric_code"] == "mention_rate"
    assert item["metric_value"] == (
        str(brand_row.metric_value) if brand_row.metric_value is not None else None
    )
    # change-note (analyzed_run/qwen): brand_mention_rate == brand_visibility == "1.000000";
    # trends returns brand row. Asserts stay on brand_mention_rate only.
    _ = visibility_row


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_top_mention_rates_with_brand_id_queries_brand_snapshots(
    client, session_factory, analyzed_run
):
    """top1/3/10_rate 支持品牌维度：传 brand_id 应返回该品牌的趋势行（响应短码）。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot

    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        brand_snapshot = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == analyzed_run["run_id"],
                MetricSnapshot.brand_id.is_not(None),
                MetricSnapshot.metric_code == "brand_mention_rate",
            )
        ).scalars().first()
    assert brand_snapshot is not None
    brand_id = brand_snapshot.brand_id

    for public_code, snapshot_code in (
        ("top1_rate", "brand_top1_mention_rate"),
        ("top3_rate", "brand_top3_mention_rate"),
        ("top10_rate", "brand_top10_mention_rate"),
    ):
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/trends",
            params={
                "metric_code": public_code,
                "brand_id": brand_id,
                "platform_code": "qwen",
            },
        )
        body = response.json()
        assert body["code"] == 0, public_code
        assert body["data"]["total"] >= 1, public_code
        item = body["data"]["items"][0]
        assert item["metric_code"] == public_code
        assert item["brand_id"] == brand_id


def _add_trend_snapshot(
    db,
    *,
    project_id: int,
    run_id: int,
    metric_code: str,
    platform_code: str | None,
    brand_id: int | None,
    numerator: Decimal,
    denominator: Decimal | None,
    metric_value: Decimal | None,
    prompt_set_version: str = "v1",
    snapshot_at: datetime | None = None,
    metric_json: dict | None = None,
) -> None:
    """直接写入受控 MetricSnapshot，便于精确断言聚合口径。

    Task 6：未传入 metric_json 时默认注入 v3 + organic_brand 元数据，与生产链路
    写入口径一致，便于趋势 v3 过滤自动放行。调用方一旦显式传入 metric_json
    （包括仅含 decay_factor 等部分键的 dict），调用方需自行保证包含 v3 元数据
    才能通过品牌指标趋势过滤；测试 v1 / 缺字段 legacy 行为时显式传不含
    ``calculation_version`` 的 dict 即可被过滤排除。
    """
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.analysis import MetricSnapshot

    if metric_json is None:
        metric_json = {
            "calculation_version": 3,
            "metric_scope": "organic_brand",
        }

    row = MetricSnapshot(
        project_id=project_id,
        run_id=run_id,
        platform_code=platform_code,
        prompt_id=None,
        brand_id=brand_id,
        metric_code=metric_code,
        numerator=numerator,
        denominator=denominator,
        metric_value=metric_value,
        prompt_set_version=prompt_set_version,
        completeness_rate=Decimal("1.0"),
        metric_json=metric_json,
    )
    if snapshot_at is not None:
        row.snapshot_at = snapshot_at
    db.add(row)
    # history scope 按 MonitorRun.completed_at 选日；测试夹具常漏写，这里用 snapshot_at 回填。
    run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one_or_none()
    if run is not None and run.completed_at is None:
        stamp = snapshot_at or datetime(2026, 7, 1, 12, 0, 0)
        if stamp.tzinfo is not None:
            stamp = stamp.replace(tzinfo=None)
        run.completed_at = stamp
        run.finished_at = stamp
        if run.analysis_status not in {"completed", "partial_success"}:
            run.analysis_status = "completed"
        if run.status not in {"completed", "partial_success", "failed", "cancelled"}:
            run.status = "completed"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_default_per_platform_unchanged_and_omits_platform_scope(
    client, analyzed_run
):
    """不传新增参数时，per_platform 默认行为与出参字段保持不变（短码契约）。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "mention_rate", "platform_code": "qwen"},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1
    item = body["data"]["items"][0]
    assert item["metric_code"] == "mention_rate"
    assert item["platform_code"] == "qwen"
    assert item["brand_id"] is not None
    # 默认 per_platform 模式不引入新字段，保持旧客户端出参兼容。
    assert "platform_scope" not in item


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_aggregates_rate_by_weighted_numerator_denominator(
    client, session_factory
):
    """platform_scope=overall 对比率短码按 sum(num)/sum(den) 加权聚合，而非简单平均。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_id = seeded["target_brand_id"]
        # qwen 1/2=0.5, deepseek 9/10=0.9；简单平均=0.7，加权=(1+9)/(2+10)=0.833333
        for platform_code, num, den in (("qwen", 1, 2), ("deepseek", 9, 10)):
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                metric_code="brand_top1_mention_rate",
                platform_code=platform_code,
                brand_id=brand_id,
                numerator=Decimal(num),
                denominator=Decimal(den),
                metric_value=compute_rate(num, den),
            )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "top1_rate",
            "brand_id": brand_id,
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 1
    item = items[0]
    assert item["platform_code"] is None
    assert item["platform_scope"] == "overall"
    assert item["brand_id"] == brand_id
    assert item["metric_code"] == "top1_rate"
    assert Decimal(item["numerator"]) == Decimal(10)
    assert Decimal(item["denominator"]) == Decimal(12)
    # 加权聚合结果 0.833333，区别于简单平均 0.7。
    assert Decimal(item["metric_value"]) == Decimal("0.833333")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_sums_count_metric(client, analyzed_run):
    """brand_mention_total_count 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "brand_mention_total_count", "platform_scope": "overall"},
    )
    assert response.json()["code"] == 422


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_aggregates_decimal_rank_score(client, analyzed_run):
    """brand_rank_score 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "brand_rank_score",
            "platform_scope": "overall",
        },
    )
    assert response.json()["code"] == 422


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_summary_rejects_inconsistent_rank_score_decay_factor(
    client, session_factory, monkeypatch
):
    """不同 decay_factor 的 brand_rank_score 平台快照不得静默相加，dashboard 明确暴露不一致。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    with session_factory() as db:
        deepseek_row = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_rank_score",
                MetricSnapshot.platform_code == "deepseek",
                MetricSnapshot.brand_id.is_(None),
            )
        ).scalar_one()
        metric_json = dict(deepseek_row.metric_json or {})
        metric_json["decay_factor"] = "0.70"  # 与 qwen 的 0.65 不一致
        deepseek_row.metric_json = metric_json
        db.commit()

    response = client.get(f"/api/geo-monitoring/projects/{project_id}/dashboard")
    assert response.json()["code"] == 40064


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_exposes_decay_factor_per_run(client, analyzed_run):
    """brand_rank_score 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "brand_rank_score",
            "platform_scope": "overall",
        },
    )
    assert response.json()["code"] == 422



@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_rejects_inconsistent_decay_factor_within_run(
    client, analyzed_run
):
    """brand_rank_score 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "brand_rank_score",
            "platform_scope": "overall",
        },
    )
    assert response.json()["code"] == 422



@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_rejects_missing_decay_factor(client, analyzed_run):
    """brand_rank_score 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "brand_rank_score",
            "platform_scope": "overall",
        },
    )
    assert response.json()["code"] == 422



def test_project_trends_overall_with_platform_code_rejected(client, analyzed_run):
    """platform_scope=overall 与 platform_code 互斥，返回 400 业务错误。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "mention_rate",
            "platform_scope": "overall",
            "platform_code": "qwen",
        },
    )
    assert response.json()["code"] == 40061


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_share_of_voice_recomputes_from_answers(
    client, session_factory
):
    """share_of_voice + overall 不再 40064，从 Answer 合并池实时重算。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        # history scope 需要 completed_at
        run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one()
        stamp = datetime(2026, 7, 30, 12, 0, 0)
        run.completed_at = stamp
        run.finished_at = stamp
        run.analysis_status = "completed"
        run.status = "completed"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "share_of_voice",
            "platform_scope": "overall",
            "platform_codes": ["qwen", "deepseek"],
            "brand_id": target_id,
            "page": 1,
            "page_size": 50,
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["total"] >= 1
    item = body["data"]["items"][0]
    assert item["metric_code"] == "share_of_voice"
    assert item["platform_code"] is None
    assert item["platform_scope"] == "overall"
    assert item["brand_id"] == target_id
    assert "is_comparable" not in item
    # _seed_run 两平台均提及目标品牌与竞品 → SOV 可算
    assert item["metric_value"] is not None
    assert item["numerator"] is not None
    assert item["denominator"] is not None


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_average_mention_rank_recomputes(client, analyzed_run):
    """average_mention_rank 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "average_mention_rank",
            "platform_scope": "overall",
        },
    )
    assert response.json()["code"] == 422


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_share_of_voice_without_brand_returns_all_brands(
    client, session_factory
):
    """share_of_voice + overall 无 brand 过滤时返回全部 seed 品牌（非仅 target）。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        seed_brand_ids = list(
            db.execute(
                select(Brand.id)
                .where(
                    Brand.project_id == project_id,
                    Brand.is_deleted.is_(False),
                    Brand.brand_type.in_(("target", "competitor")),
                )
                .order_by(Brand.id)
            )
            .scalars()
            .all()
        )
        assert len(seed_brand_ids) >= 2
        run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one()
        stamp = datetime(2026, 7, 30, 12, 0, 0)
        run.completed_at = stamp
        run.finished_at = stamp
        run.analysis_status = "completed"
        run.status = "completed"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "share_of_voice",
            "platform_scope": "overall",
            "platform_codes": ["qwen", "deepseek"],
            "page": 1,
            "page_size": 50,
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    items = body["data"]["items"]
    assert items
    assert all(item["brand_id"] is not None for item in items)
    assert all(item["metric_code"] == "share_of_voice" for item in items)
    returned_brand_ids = {item["brand_id"] for item in items}
    assert len(returned_brand_ids) >= 2
    assert returned_brand_ids.issubset(set(seed_brand_ids))


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_share_of_voice_readonly_snapshots(
    client, session_factory
):
    """实时路径不写 MetricSnapshot。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one()
        stamp = datetime(2026, 7, 30, 12, 0, 0)
        run.completed_at = stamp
        run.finished_at = stamp
        run.analysis_status = "completed"
        run.status = "completed"
        before = db.execute(
            select(func.count()).select_from(MetricSnapshot)
        ).scalar_one()
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "share_of_voice",
            "platform_scope": "overall",
            "brand_id": target_id,
        },
    )
    assert response.json()["code"] == 0

    with session_factory() as db:
        after = db.execute(
            select(func.count()).select_from(MetricSnapshot)
        ).scalar_one()
    assert after == before


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_ids_returns_multiple_brands(client, session_factory):
    """brand_ids 一次返回多个品牌的品牌维度趋势，且每条 item 带正确 brand_id。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_ids = list(
            db.execute(
                select(Brand.id)
                .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
                .order_by(Brand.id)
            ).scalars().all()
        )
        assert len(brand_ids) >= 2
        for brand_id in brand_ids:
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                metric_code="brand_mention_rate",
                platform_code="qwen",
                brand_id=brand_id,
                numerator=Decimal(1),
                denominator=Decimal(2),
                metric_value=compute_rate(1, 2),
            )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={"metric_code": "mention_rate", "brand_ids": brand_ids},
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) >= 2
    returned_brand_ids = {item["brand_id"] for item in items}
    assert set(brand_ids) <= returned_brand_ids
    assert all(item["metric_code"] == "mention_rate" for item in items)


def test_project_trends_brand_id_and_brand_ids_mutually_exclusive(client, analyzed_run):
    """brand_id 与 brand_ids 同时传入返回 400 业务错误。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "mention_rate", "brand_id": 1, "brand_ids": [2]},
    )
    assert response.json()["code"] == 40062


def test_project_trends_brand_ids_rejects_brand_not_in_project(client, analyzed_run):
    """brand_ids 中存在不属于当前项目的品牌返回 400 业务错误。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "mention_rate", "brand_ids": [999999]},
    )
    assert response.json()["code"] == 40063


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_paginates_across_runs_desc(client, session_factory):
    """overall 对多 run 分组后按时间倒序分页（锁定 SQL 下推后的分页/排序口径）。"""
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.analysis import MetricSnapshot

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run1_id = seeded["run_id"]
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        run2 = MonitorRun(
            run_no="RUN-TRENDS-2",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id

        early = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        late = datetime(2026, 6, 5, 12, 0, tzinfo=timezone.utc)
        run1.analysis_status = "completed"
        run1.completed_at = early
        run1.finished_at = early
        run2.completed_at = late
        run2.finished_at = late
        brand_id = seeded["target_brand_id"]
        for run_id, num, den, at in (
            (run1_id, 1, 2, early),
            (run2_id, 3, 4, late),
        ):
            db.add(
                MetricSnapshot(
                    project_id=project_id,
                    run_id=run_id,
                    platform_code="qwen",
                    prompt_id=None,
                    brand_id=brand_id,
                    metric_code="brand_top1_mention_rate",
                    numerator=Decimal(num),
                    denominator=Decimal(den),
                    metric_value=compute_rate(num, den),
                    prompt_set_version="v1",
                    completeness_rate=Decimal("1.0"),
                    # Task 6：直接构造的快照补齐 v2 元数据，与生产写入一致
                    metric_json={
                        "calculation_version": 3,
                        "metric_scope": "organic_brand",
                    },
                    snapshot_at=at,
                )
            )
        db.commit()

    first = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "top1_rate",
            "brand_id": brand_id,
            "platform_scope": "overall",
            "page_size": 1,
            "page": 1,
        },
    ).json()
    assert first["code"] == 0
    assert first["data"]["total"] == 2
    assert len(first["data"]["items"]) == 1
    assert first["data"]["items"][0]["run_id"] == run2_id
    assert Decimal(first["data"]["items"][0]["metric_value"]) == Decimal("0.750000")

    second = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "top1_rate",
            "brand_id": brand_id,
            "platform_scope": "overall",
            "page_size": 1,
            "page": 2,
        },
    ).json()
    assert second["data"]["items"][0]["run_id"] == run1_id
    assert Decimal(second["data"]["items"][0]["metric_value"]) == Decimal("0.500000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_aligns_snapshot_at_across_brands_in_same_run(
    client, session_factory
):
    """overall 多品牌：同一 run 内各品牌 snapshot_at 对齐为该 run 最大值。"""
    earlier = datetime(2026, 7, 14, 15, 1, 22, 100000, tzinfo=timezone.utc)
    later = datetime(2026, 7, 14, 15, 1, 22, 900000, tzinfo=timezone.utc)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_ids = list(
            db.execute(
                select(Brand.id)
                .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
                .order_by(Brand.id)
            )
            .scalars()
            .all()
        )
        assert len(brand_ids) >= 2
        brand_a, brand_b = brand_ids[0], brand_ids[1]
        _add_trend_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            metric_code="brand_mention_rate",
            platform_code="qwen",
            brand_id=brand_a,
            numerator=Decimal(2),
            denominator=Decimal(4),
            metric_value=compute_rate(2, 4),
            snapshot_at=earlier,
        )
        _add_trend_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            metric_code="brand_mention_rate",
            platform_code="qwen",
            brand_id=brand_b,
            numerator=Decimal(0),
            denominator=Decimal(4),
            metric_value=compute_rate(0, 4),
            snapshot_at=later,
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_ids": [brand_a, brand_b],
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 2
    ats = {item["snapshot_at"] for item in items}
    assert len(ats) == 1
    aligned = next(iter(ats))
    assert aligned.startswith("2026-07-14T15:01:22.900000")
    by_brand = {item["brand_id"]: item for item in items}
    assert Decimal(by_brand[brand_a]["metric_value"]) == Decimal("0.500000")
    assert Decimal(by_brand[brand_b]["metric_value"]) == Decimal("0.000000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_same_day_multi_run_keeps_only_latest(
    client, session_factory
):
    """overall 同一日历日多次 run 只保留最新一次，旧 run 全部过滤（不同日仍保留）。"""
    from app.geo_monitoring.models import MonitorRun

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run1_id = seeded["run_id"]
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()

        def _make_run(run_no: str) -> int:
            run = MonitorRun(
                run_no=run_no,
                project_id=project_id,
                prompt_set_id=run1.prompt_set_id,
                prompt_set_version="v1",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=1,
            )
            db.add(run)
            db.flush()
            return run.id

        run2_id = _make_run("RUN-SAMEDAY-2")
        run3_id = _make_run("RUN-PREVDAY-3")

        brand_id = db.execute(
            select(Brand.id)
            .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
            .order_by(Brand.id)
        ).scalars().first()

        # 同一天 07-14 两次 run：run1 较早、run2 较晚；另有 07-13 的 run3。
        same_day_early = datetime(2026, 7, 14, 10, 18, 44, tzinfo=timezone.utc)
        same_day_late = datetime(2026, 7, 14, 11, 31, 0, tzinfo=timezone.utc)
        prev_day = datetime(2026, 7, 13, 9, 0, 0, tzinfo=timezone.utc)
        for run_id, num, at in (
            (run1_id, 1, same_day_early),
            (run2_id, 3, same_day_late),
            (run3_id, 2, prev_day),
        ):
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                metric_code="brand_mention_rate",
                platform_code="qwen",
                brand_id=brand_id,
                numerator=Decimal(num),
                denominator=Decimal(4),
                metric_value=compute_rate(num, 4),
                snapshot_at=at,
            )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_ids": [brand_id],
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    # 07-14 只保留最新的 run2，07-13 的 run3 保留：共 2 个点，且不含旧的 run1。
    assert body["data"]["total"] == 2
    returned_run_ids = {item["run_id"] for item in items}
    assert returned_run_ids == {run2_id, run3_id}
    by_run = {item["run_id"]: item for item in items}
    assert Decimal(by_run[run2_id]["metric_value"]) == Decimal("0.750000")
    assert Decimal(by_run[run3_id]["metric_value"]) == Decimal("0.500000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_with_brand_ids_groups_by_brand(client, session_factory):
    """brand_ids + platform_scope=overall：按品牌分组，每品牌跨平台加权聚合。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_ids = list(
            db.execute(
                select(Brand.id)
                .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
                .order_by(Brand.id)
            ).scalars().all()
        )
        assert len(brand_ids) >= 2
        for brand_id in brand_ids:
            for platform_code in ("qwen", "deepseek"):
                _add_trend_snapshot(
                    db,
                    project_id=project_id,
                    run_id=run_id,
                    metric_code="brand_mention_rate",
                    platform_code=platform_code,
                    brand_id=brand_id,
                    numerator=Decimal(1),
                    denominator=Decimal(4),
                    metric_value=compute_rate(1, 4),
                )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_ids": brand_ids,
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    # 两个品牌各聚合为一个点：(1+1)/(4+4) = 2/8 = 0.25
    assert len(items) == 2
    assert {item["brand_id"] for item in items} == set(brand_ids)
    for item in items:
        assert Decimal(item["metric_value"]) == Decimal("0.250000")
        assert Decimal(item["numerator"]) == Decimal(2)
        assert Decimal(item["denominator"]) == Decimal(8)
        assert item["platform_scope"] == "overall"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_returns_null_metric_value_when_denominator_zero(
    client, session_factory
):
    """分母求和为 0 时比率指标 metric_value 返回 null，不抛错。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_id = seeded["target_brand_id"]
        for platform_code in ("qwen", "deepseek"):
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                metric_code="brand_top1_mention_rate",
                platform_code=platform_code,
                brand_id=brand_id,
                numerator=Decimal(0),
                denominator=Decimal(0),
                metric_value=None,
            )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "top1_rate",
            "brand_id": brand_id,
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 1
    assert items[0]["metric_value"] is None
    assert Decimal(items[0]["denominator"]) == Decimal(0)


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_per_platform_brand_dedupes_by_latest_snapshot_at_not_max_id(
    client, session_factory
):
    """同日去重：较大 id 对应较早 snapshot_at 时，仍选时间最新的一条，且 total 与 items 一致。"""
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.analysis import MetricSnapshot

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run1_id = seeded["run_id"]
        brand_id = db.execute(
            select(Brand.id)
            .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
            .order_by(Brand.id)
        ).scalars().first()
        assert brand_id is not None

        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        run2 = MonitorRun(
            run_no="RUN-TREND-DEDUP-2",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id

        later_at = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
        earlier_at = datetime(2026, 6, 10, 11, 0, tzinfo=timezone.utc)
        run1.analysis_status = "completed"
        run1.completed_at = later_at
        run1.finished_at = later_at
        run2.completed_at = earlier_at
        run2.finished_at = earlier_at
        # 先插入较晚时间（较小 id），再插入较早时间（较大 id），制造 max(id) 与 max(snapshot_at) 脱钩。
        db.add(
            MetricSnapshot(
                project_id=project_id,
                run_id=run1_id,
                platform_code="qwen",
                prompt_id=None,
                brand_id=brand_id,
                metric_code="brand_mention_rate",
                numerator=Decimal(3),
                denominator=Decimal(4),
                metric_value=compute_rate(3, 4),
                prompt_set_version="v1",
                completeness_rate=Decimal("1.0"),
                # Task 6：直接构造的快照补齐 v2 元数据，与生产写入一致
                metric_json={
                    "calculation_version": 2,
                    "metric_scope": "organic_brand",
                },
                snapshot_at=later_at,
            )
        )
        db.flush()
        db.add(
            MetricSnapshot(
                project_id=project_id,
                run_id=run2_id,
                platform_code="qwen",
                prompt_id=None,
                brand_id=brand_id,
                metric_code="brand_mention_rate",
                numerator=Decimal(1),
                denominator=Decimal(4),
                metric_value=compute_rate(1, 4),
                prompt_set_version="v1",
                completeness_rate=Decimal("1.0"),
                metric_json={
                    "calculation_version": 3,
                    "metric_scope": "organic_brand",
                },
                snapshot_at=earlier_at,
            )
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_id,
            "platform_code": "qwen",
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["run_id"] == run1_id
    assert Decimal(data["items"][0]["metric_value"]) == Decimal("0.750000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_per_platform_brand_tie_breaks_same_snapshot_at_by_max_id(
    client, session_factory
):
    """同日且 completed_at 相同时，history scope 取 id 更大的 Run。"""
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.analysis import MetricSnapshot

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run1_id = seeded["run_id"]
        brand_id = db.execute(
            select(Brand.id)
            .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
            .order_by(Brand.id)
        ).scalars().first()
        assert brand_id is not None

        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        run2 = MonitorRun(
            run_no="RUN-TREND-TIE-2",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id

        same_at = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
        run1.completed_at = same_at
        run1.finished_at = same_at
        run2.completed_at = same_at
        run2.finished_at = same_at
        db.add(
            MetricSnapshot(
                project_id=project_id,
                run_id=run1_id,
                platform_code="qwen",
                prompt_id=None,
                brand_id=brand_id,
                metric_code="brand_mention_rate",
                numerator=Decimal(1),
                denominator=Decimal(4),
                metric_value=compute_rate(1, 4),
                prompt_set_version="v1",
                completeness_rate=Decimal("1.0"),
                # Task 6：直接构造的快照补齐 v2 元数据，与生产写入一致
                metric_json={
                    "calculation_version": 3,
                    "metric_scope": "organic_brand",
                },
                snapshot_at=same_at,
            )
        )
        db.flush()
        db.add(
            MetricSnapshot(
                project_id=project_id,
                run_id=run2_id,
                platform_code="qwen",
                prompt_id=None,
                brand_id=brand_id,
                metric_code="brand_mention_rate",
                numerator=Decimal(3),
                denominator=Decimal(4),
                metric_value=compute_rate(3, 4),
                prompt_set_version="v1",
                completeness_rate=Decimal("1.0"),
                metric_json={
                    "calculation_version": 2,
                    "metric_scope": "organic_brand",
                },
                snapshot_at=same_at,
            )
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_id,
            "platform_code": "qwen",
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["run_id"] == run2_id
    assert Decimal(data["items"][0]["metric_value"]) == Decimal("0.750000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_per_platform_ignores_platform_codes_when_platform_code_absent(
    client, analyzed_run
):
    """per_platform 仅传 platform_codes（无 platform_code）时按所列平台过滤，不报错。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={
            "metric_code": "mention_rate",
            "platform_scope": "per_platform",
            "platform_codes": ["qwen"],
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1


def test_analyze_rejects_missing_run(client):
    response = client.post("/api/geo-monitoring/runs/999999/analyze")
    assert response.json()["code"] == 40400


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_empty_when_no_runs(client, session_factory):
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = MonitorProject(
            project_name="空大盘项目",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.commit()
        project_id = project.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["project_id"] == project_id
    assert data["run_id"] is None
    assert data["platforms"] == []
    assert data["kpis"]["brand_mention_rate"] is None
    assert data["kpis"]["valid_answer_count"] is None
    assert data["competitor_preview"]["boards"]["mention_rate"] == []
    # 出参精简：竞品预览只保留 mention_rate 榜。
    assert set(data["competitor_preview"]["boards"].keys()) == {"mention_rate"}
    assert data["source_preview"]["items"] == []
    assert data["recent_questions"]["items"] == []


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_returns_kpis_and_previews(client, analyzed_run):
    project_id = analyzed_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == analyzed_run["run_id"]
    assert data["kpis"]["brand_mention_rate"] is not None
    assert data["kpis"]["brand_top1_mention_rate"] == "1.000000"
    assert data["kpis"]["brand_top3_mention_rate"] == "1.000000"
    assert data["kpis"]["valid_answer_count"] == 1
    assert data["kpis"]["brand_mention_count"] == 1
    assert len(data["platforms"]) == 1
    assert data["platforms"][0]["platform_code"] == "qwen"
    assert data["platforms"][0]["analysis"]["valid_answer_count"] == 1

    # 出参精简：竞品预览只保留 mention_rate 榜，信源站点不含平台矩阵，问题行不含平台指标。
    competitor_boards = data["competitor_preview"]["boards"]
    assert set(competitor_boards.keys()) == {"mention_rate"}
    assert len(competitor_boards["mention_rate"]) >= 1

    source_items = data["source_preview"]["items"]
    assert len(source_items) >= 1
    for item in source_items:
        assert "platform_values" not in item

    question_items = data["recent_questions"]["items"]
    assert len(question_items) >= 1
    expected_question_keys = {
        "prompt_id",
        "prompt_text",
        "prompt_type",
        "run_id",
        "conversation_at",
    }
    for item in question_items:
        # 出参精简：最近问题行严格只保留五个基础字段，移除全部问题/平台指标。
        assert set(item.keys()) == expected_question_keys


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_preview_slimmed_across_scopes_and_filters(
    client, analyzed_run, session_factory
):
    """精简形状在 latest_run / single_run / daily_latest 与 platform_codes、prompt_ids 过滤下一致。"""
    project_id = analyzed_run["project_id"]
    run_id = analyzed_run["run_id"]
    from app.geo_monitoring.models import Prompt, PromptSet

    with session_factory() as db:
        prompt_id = db.execute(
            select(Prompt.id)
            .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
            .where(PromptSet.project_id == project_id)
        ).scalar_one()

    base = f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"

    expected_question_keys = {
        "prompt_id",
        "prompt_text",
        "prompt_type",
        "run_id",
        "conversation_at",
    }

    def assert_slim(data):
        assert set(data["competitor_preview"]["boards"].keys()) == {"mention_rate"}
        for item in data["source_preview"]["items"]:
            assert "platform_values" not in item
        for item in data["recent_questions"]["items"]:
            assert set(item.keys()) == expected_question_keys

    # latest_run（无参数）
    assert_slim(client.get(base).json()["data"])
    # single_run（仅 run_id，仍走快照路径）
    assert_slim(client.get(base, params={"run_id": run_id}).json()["data"])
    # platform_codes 过滤
    assert_slim(client.get(base, params={"platform_codes": "qwen"}).json()["data"])
    # daily_latest（仅时间范围，命中已 completed 的 run）
    assert_slim(
        client.get(
            base,
            params={
                "start_at": "2020-01-01T00:00:00",
                "end_at": "2030-01-01T00:00:00",
            },
        ).json()["data"]
    )
    # prompt_ids 过滤（解析到当前 prompt，触发 Answer 重算路径）
    assert_slim(client.get(base, params={"prompt_ids": prompt_id}).json()["data"])


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_preview_skips_platform_computation(
    client, analyzed_run, monkeypatch
):
    """总览最小预览分支：信源跳过平台矩阵，问题行只组装五字段、不执行任何指标计算。"""
    from app.geo_monitoring.services import conversations as conversations_service
    from app.geo_monitoring.services import source_analysis as source_analysis_service

    source_include_flags: list[bool | None] = []
    source_raw_items: list = []
    original_get_source_analysis = source_analysis_service.get_source_analysis

    def spy_get_source_analysis(*args, **kwargs):
        source_include_flags.append(kwargs.get("include_platform_values"))
        data = original_get_source_analysis(*args, **kwargs)
        source_raw_items.extend((data.get("sites") or {}).get("items") or [])
        return data

    monkeypatch.setattr(
        source_analysis_service, "get_source_analysis", spy_get_source_analysis
    )

    conversation_include_flags: list[bool | None] = []
    original_list_aggregates = (
        conversations_service.list_conversation_question_aggregates
    )

    def spy_list_aggregates(*args, **kwargs):
        conversation_include_flags.append(kwargs.get("include_question_metrics"))
        return original_list_aggregates(*args, **kwargs)

    monkeypatch.setattr(
        conversations_service,
        "list_conversation_question_aggregates",
        spy_list_aggregates,
    )

    # 最小预览分支不得执行任何问题/平台指标计算：用抛异常 stub 证明不会被调用。
    def raising_stub(*args, **kwargs):
        raise AssertionError(
            "overview minimal preview must not compute question/platform metrics"
        )

    monkeypatch.setattr(conversations_service, "_compute_metrics", raising_stub)
    monkeypatch.setattr(conversations_service, "_build_platform_metrics", raising_stub)
    monkeypatch.setattr(
        conversations_service,
        "_resolve_contains_brand_from_answers",
        raising_stub,
    )

    project_id = analyzed_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    assert response.json()["code"] == 0

    assert source_include_flags, "总览必须调用信源共享服务"
    assert all(flag is False for flag in source_include_flags)
    # 服务层真正跳过站点平台矩阵构造（而非仅由 dashboard 投影剔除）。
    assert source_raw_items
    assert all("platform_values" not in item for item in source_raw_items)
    assert conversation_include_flags, "总览必须调用对话共享服务"
    assert all(flag is False for flag in conversation_include_flags)


def _seed_dashboard_preview_filter_run(db) -> dict:
    """两平台 × 两 Prompt 的差异化数据：每个 Prompt 共用一个域名，被两个平台同时引用。

    用于校验总览预览的 platform_codes / prompt_ids 筛选真正收窄站点与问题公共聚合，
    而非仅移除 platform_values / platform_metrics 字段。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import (
        AIPlatform,
        Answer,
        AnswerBrandResult,
        AnswerCitation,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        QueryTask,
    )

    project = MonitorProject(
        project_name="大盘筛选项目",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    db.add(Brand(
        project_id=project.id,
        brand_name="竞品X",
        brand_type="competitor",
        status="active",
    ))
    db.add(target)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="筛选集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompts = []
    for code, text in (("p1", "筛选问题一"), ("p2", "筛选问题二")):
        prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code=code, prompt_text=text)
        db.add(prompt)
        db.flush()
        prompts.append(prompt)

    platforms = ("qwen", "deepseek")
    for platform_code in platforms:
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"{platform_code}-model",
                enabled=True,
            )
        )

    completed = datetime(2026, 7, 1, 12, 0, 0)
    run = MonitorRun(
        run_no="RUN-FILTER-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms) * len(prompts),
        expected_query_count=len(platforms) * len(prompts),
        succeeded_tasks=len(platforms) * len(prompts),
        valid_answer_count=len(platforms) * len(prompts),
        completed_at=completed,
        finished_at=completed,
    )
    db.add(run)
    db.flush()

    # 每个 Prompt 共用一个域名，被两个平台同时引用：
    # platform_codes 收窄 link_count；prompt_ids 收窄站点集合。
    domain_by_prompt = {
        prompts[0].id: "p1.example.com",
        prompts[1].id: "p2.example.com",
    }
    collected_at = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)
    for prompt in prompts:
        for platform_code in platforms:
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"filter-{run.id}-{prompt.id}-{platform_code}",
                status="success",
                completed_at=collected_at.replace(tzinfo=None),
                finished_at=collected_at.replace(tzinfo=None),
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            text = f"{platform_code} 推荐目标品牌。"
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=collected_at,
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                )
            )
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=1,
                    title="引用",
                    url=f"https://{domain_by_prompt[prompt.id]}/article",
                    domain=domain_by_prompt[prompt.id],
                    source_type="media",
                )
            )

    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "prompt_ids": [prompts[0].id, prompts[1].id],
    }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_preview_filters_narrow_aggregates(
    client, session_factory, monkeypatch
):
    """platform_codes / prompt_ids 必须真正收窄信源站点与问题公共聚合，而非仅移除字段。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_dashboard_preview_filter_run(db)
        run_id = seeded["run_id"]
    # 触发分析落 PlatformAnalysis / SourceStat，使总览各路径就绪（与真实使用一致）。
    assert client.post(f"/api/geo-monitoring/runs/{run_id}/analyze").json()["code"] == 0

    project_id = seeded["project_id"]
    p1_id, p2_id = seeded["prompt_ids"]
    base = f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"

    expected_question_keys = {
        "prompt_id",
        "prompt_text",
        "prompt_type",
        "run_id",
        "conversation_at",
    }

    # 无筛选基线：两个域名各被两平台引用(link_count=2)；两个问题均在，字段严格为五字段。
    full = client.get(base).json()["data"]
    full_sites = {item["domain"]: item for item in full["source_preview"]["items"]}
    assert set(full_sites) == {"p1.example.com", "p2.example.com"}
    assert all(site["link_count"] == 2 for site in full_sites.values())
    full_questions = full["recent_questions"]["items"]
    assert {item["prompt_id"] for item in full_questions} == {p1_id, p2_id}
    assert all(set(item.keys()) == expected_question_keys for item in full_questions)

    # platform_codes=qwen：站点集合不变，但每站 link_count 减半；问题字段集合仍为五字段。
    qwen = client.get(base, params={"platform_codes": "qwen"}).json()["data"]
    qwen_sites = {item["domain"]: item for item in qwen["source_preview"]["items"]}
    assert set(qwen_sites) == {"p1.example.com", "p2.example.com"}
    assert all(site["link_count"] == 1 for site in qwen_sites.values())
    qwen_questions = qwen["recent_questions"]["items"]
    assert {item["prompt_id"] for item in qwen_questions} == {p1_id, p2_id}
    assert all(set(item.keys()) == expected_question_keys for item in qwen_questions)

    # prompt_ids=[P1]：信源仅保留 P1 域名；recent_questions 仅 P1、total=1，字段集合仍为五字段。
    p1 = client.get(base, params={"prompt_ids": p1_id}).json()["data"]
    p1_sites = {item["domain"]: item for item in p1["source_preview"]["items"]}
    assert set(p1_sites) == {"p1.example.com"}
    p1_questions = p1["recent_questions"]["items"]
    assert {item["prompt_id"] for item in p1_questions} == {p1_id}
    assert p1["recent_questions"]["total"] == 1
    assert all(set(item.keys()) == expected_question_keys for item in p1_questions)


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_platform_comprehensive_rank(client, analyzed_run, session_factory):
    """平台级 analysis.comprehensive_rank 复用目标品牌的单平台 brand_comprehensive_rank 快照。"""
    with session_factory() as db:
        target_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == analyzed_run["project_id"],
                Brand.brand_type == "target",
            )
        ).scalar_one()
        _add_comprehensive_rank_snapshot(
            db,
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            brand_id=target_id,
            comprehensive_rank=3,
            platform_code="qwen",
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview"
    )
    data = response.json()["data"]
    assert data["platforms"][0]["platform_code"] == "qwen"
    assert data["platforms"][0]["analysis"]["comprehensive_rank"] == 3


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_platform_comprehensive_rank_null_without_snapshot(
    client, analyzed_run
):
    """无单平台 brand_comprehensive_rank 快照时 analysis.comprehensive_rank 为 null。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview"
    )
    data = response.json()["data"]
    assert data["platforms"][0]["analysis"]["comprehensive_rank"] is None


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_platform_comprehensive_rank_ignores_prompt_level_snapshot(
    client, analyzed_run, session_factory
):
    """平台级名次仅取 prompt_id=NULL 的 run/平台级快照；同平台 prompt 级行不覆盖。"""
    from app.geo_monitoring.models import Prompt, PromptSet

    with session_factory() as db:
        target_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == analyzed_run["project_id"],
                Brand.brand_type == "target",
            )
        ).scalar_one()
        # run/平台级规范快照（prompt_id=None）：名次 3
        _add_comprehensive_rank_snapshot(
            db,
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            brand_id=target_id,
            comprehensive_rank=3,
            platform_code="qwen",
        )
        # 同平台同品牌的 prompt 级行（prompt_id=<prompt>）：名次 9，必须被忽略
        prompt_id = db.execute(
            select(Prompt.id)
            .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
            .where(PromptSet.project_id == analyzed_run["project_id"])
        ).scalar()
        _add_comprehensive_rank_snapshot(
            db,
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            brand_id=target_id,
            comprehensive_rank=9,
            platform_code="qwen",
            prompt_id=prompt_id,
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview"
    )
    data = response.json()["data"]
    assert data["platforms"][0]["analysis"]["comprehensive_rank"] == 3


@pytest.mark.parametrize(
    "invalid_rank",
    [Decimal("3.9"), Decimal("0"), Decimal("-2")],
    ids=["fractional", "zero", "negative"],
)
@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_platform_comprehensive_rank_rejects_invalid_value(
    client, analyzed_run, session_factory, invalid_rank
):
    """综合名次为正整数序数：小数 / 0 / 负数等损坏快照值返回 null。"""
    with session_factory() as db:
        target_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == analyzed_run["project_id"],
                Brand.brand_type == "target",
            )
        ).scalar_one()
        _add_comprehensive_rank_snapshot(
            db,
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            brand_id=target_id,
            comprehensive_rank=invalid_rank,
            platform_code="qwen",
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview"
    )
    data = response.json()["data"]
    assert data["platforms"][0]["analysis"]["comprehensive_rank"] is None


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_platform_codes_filter(
    client, multi_platform_analyzed_run
):
    project_id = multi_platform_analyzed_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"platform_codes": ["qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert len(data["platforms"]) == 1
    assert data["platforms"][0]["platform_code"] == "qwen"
    assert data["kpis"]["valid_answer_count"] == 1
    for item in data["recent_questions"]["items"]:
        # 出参精简：问题行严格只保留五个基础字段；platform_codes 过滤仍作用于命中集合。
        assert set(item.keys()) == {
            "prompt_id",
            "prompt_text",
            "prompt_type",
            "run_id",
            "conversation_at",
        }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_prompt_ids_filter(client, analyzed_run, session_factory):
    from app.geo_monitoring.models import Answer

    with session_factory() as db:
        prompt_id = db.execute(
            select(Answer.prompt_id).where(Answer.is_deleted.is_(False)).limit(1)
        ).scalar_one()

    project_id = analyzed_run["project_id"]
    matched = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"prompt_ids": [prompt_id]},
    ).json()
    assert matched["code"] == 0
    assert matched["data"]["kpis"]["valid_answer_count"] == 1
    assert len(matched["data"]["recent_questions"]["items"]) >= 1
    # 平台卡与 KPI 同源：过滤后 Answer 重算，不得仍读未过滤的 PlatformAnalysis 快照。
    platform_analyses = [
        row["analysis"]
        for row in matched["data"]["platforms"]
        if row.get("analysis") is not None
    ]
    assert platform_analyses
    assert sum(int(row["valid_answer_count"] or 0) for row in platform_analyses) == 1

    empty = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"prompt_ids": [9_999_999]},
    ).json()
    assert empty["code"] == 0
    assert empty["data"]["kpis"]["valid_answer_count"] in (0, None)
    assert empty["data"]["recent_questions"]["items"] == []
    assert all(row.get("analysis") is None for row in empty["data"]["platforms"])


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_prompt_ids_ignores_unfiltered_competitor_kpi_fill(
    client, analyzed_run, session_factory, monkeypatch
):
    """prompt_ids 过滤后，Answer KPI 不得被未过滤竞品 mention_count 等字段回填。"""
    import app.geo_monitoring.services.competitor_analysis as competitor_module
    from app.geo_monitoring.models import Answer

    with session_factory() as db:
        prompt_id = db.execute(
            select(Answer.prompt_id).where(Answer.is_deleted.is_(False)).limit(1)
        ).scalar_one()

    def _fake_competitor(*_args, **_kwargs):
        return {
            "has_analysis_data": True,
            "kpis": {
                "mention_count": 999,
                "average_rank": "9.9",
                "share_of_voice": "0.9900",
                "rank_score": "0.900000",
                "rank_observation_count": 99,
                "rank_coverage_rate": "0.9900",
                "comprehensive_rank": 2,
                "brand_top10_mention_rate": "0.8800",
                "positive_rate": "0.7000",
                "neutral_rate": "0.2000",
                "negative_rate": "0.1000",
            },
            "boards": {
                "mention_rate": [],
                "average_rank": [],
                "rank_competitiveness": [],
                "mention_count": [],
            },
        }

    monkeypatch.setattr(
        competitor_module, "get_competitor_analysis", _fake_competitor
    )

    body = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview",
        params={"prompt_ids": [prompt_id]},
    ).json()
    assert body["code"] == 0
    kpis = body["data"]["kpis"]
    assert kpis["valid_answer_count"] == 1
    assert kpis["brand_mention_total_count"] != 999
    assert kpis["share_of_voice"] != "0.9900"
    assert kpis["average_rank"] != "9.9"
    # 竞品专属字段仍允许透出（本轮不改竞品服务）
    assert kpis["comprehensive_rank"] == 2


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_ignores_competitor_kpi_fill(
    client, analyzed_run, session_factory, monkeypatch
):
    """时间窗 Answer 重算时，Answer KPI 不得被竞品 extended 回填。"""
    import app.geo_monitoring.services.competitor_analysis as competitor_module
    from app.geo_monitoring.models import Answer

    collected_at = datetime(2026, 6, 5, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        answer = db.execute(
            select(Answer).where(Answer.is_deleted.is_(False)).limit(1)
        ).scalar_one()
        answer.collected_at = collected_at
        db.commit()

    def _fake_competitor(*_args, **_kwargs):
        return {
            "has_analysis_data": True,
            "kpis": {
                "mention_count": 999,
                "average_rank": "9.9",
                "share_of_voice": "0.9900",
                "rank_score": "0.900000",
                "rank_observation_count": 99,
                "rank_coverage_rate": "0.9900",
                "comprehensive_rank": 3,
            },
            "boards": {
                "mention_rate": [],
                "average_rank": [],
                "rank_competitiveness": [],
                "mention_count": [],
            },
        }

    monkeypatch.setattr(
        competitor_module, "get_competitor_analysis", _fake_competitor
    )

    body = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/dashboard/overview",
        params={
            "run_id": analyzed_run["run_id"],
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    ).json()
    assert body["code"] == 0
    kpis = body["data"]["kpis"]
    assert kpis["valid_answer_count"] == 1
    assert kpis["brand_mention_total_count"] != 999
    assert kpis["share_of_voice"] != "0.9900"
    assert kpis["average_rank"] != "9.9"
    assert kpis["comprehensive_rank"] == 3


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_collection_only_run_no_error(client, session_factory):
    """未落库 PlatformAnalysis 时，若 Answer 可恢复则整段原始事实重算，接口不报错。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",), with_valid_answers=True)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["kpis"]["valid_answer_count"] == 1
    assert data["kpis"]["brand_mention_rate"] == str(compute_rate(1, 1))
    assert data["platforms"][0]["analysis"] is not None
    assert data["platforms"][0]["analysis"]["valid_answer_count"] == 1
    assert data["competitor_preview"]["boards"]["mention_rate"] == []


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_extended_kpis_match_competitor_analysis_multi_platform(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        target_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == seeded["project_id"],
                Brand.brand_type == "target",
            )
        ).scalar_one()
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == seeded["project_id"],
                Brand.brand_type == "competitor",
            )
        ).scalar_one()
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    with session_factory() as db:
        qwen_row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
        deepseek_row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "deepseek",
            )
        ).scalar_one()

        qwen_summary = copy.deepcopy(qwen_row.summary_json or {})
        qwen_metrics = dict((qwen_summary.get("metrics") or {}))
        qwen_metrics["brand_metrics"] = [
            {
                "brand_id": target_id,
                "brand_name": "目标品牌",
                "mention_count": 1,
                "mention_conversation_count": 1,
                "mention_rate": {"numerator": 1, "denominator": 11, "rate": "0.0909"},
                "average_mention_rank": "1.0",
                "share_of_voice": "0.0909",
            },
            {
                "brand_id": competitor_id,
                "brand_name": "竞品B",
                "mention_count": 10,
                "mention_conversation_count": 10,
                "mention_rate": {"numerator": 10, "denominator": 11, "rate": "0.9091"},
                "average_mention_rank": "2.0",
                "share_of_voice": "0.9091",
            },
        ]
        qwen_summary["metrics"] = qwen_metrics
        qwen_row.summary_json = qwen_summary

        deepseek_summary = copy.deepcopy(deepseek_row.summary_json or {})
        deepseek_metrics = dict((deepseek_summary.get("metrics") or {}))
        deepseek_metrics["brand_metrics"] = [
            {
                "brand_id": target_id,
                "brand_name": "目标品牌",
                "mention_count": 9,
                "mention_conversation_count": 9,
                "mention_rate": {"numerator": 9, "denominator": 9, "rate": "1.0000"},
                "average_mention_rank": "1.0",
                "share_of_voice": "1.0000",
            },
        ]
        deepseek_summary["metrics"] = deepseek_metrics
        deepseek_row.summary_json = deepseek_summary
        db.commit()

    competitor = _get_internal_competitor_analysis_scoped(session_factory, project_id)
    competitor_kpis = competitor["kpis"]
    assert competitor_kpis["share_of_voice"] == "0.5000"

    overview_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    overview_body = overview_response.json()
    assert overview_body["code"] == 0
    overview_kpis = overview_body["data"]["kpis"]
    assert overview_kpis["share_of_voice"] == competitor_kpis["share_of_voice"]
    assert overview_kpis["average_rank"] == competitor_kpis["average_rank"]
    assert overview_kpis["brand_mention_total_count"] == competitor_kpis["mention_count"]
    assert overview_kpis["rank_score"] == competitor_kpis["rank_score"]
    assert overview_kpis["rank_observation_count"] == competitor_kpis[
        "rank_observation_count"
    ]
    assert overview_kpis["rank_coverage_rate"] == competitor_kpis["rank_coverage_rate"]
    overview_preview = overview_body["data"]["competitor_preview"]["boards"]
    # 出参精简：总览竞品预览只保留 mention_rate 榜，且与竞品分析同榜切片一致。
    assert set(overview_preview.keys()) == {"mention_rate"}
    assert (
        overview_preview["mention_rate"]
        == competitor["boards"]["mention_rate"]
    )


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_comprehensive_rank_matches_competitor_analysis_molizhishu(
    client, session_factory
):
    """molizhishu 运行：Overview 的 kpis.comprehensive_rank 与竞品分析一致，
    4 个配置预览榜每行 comprehensive_rank 与竞品分析对应行一致（仅切片，不重排）。"""
    from tests.geo_monitoring.test_competitor_analysis_api import (
        _seed_molizhishu_global_rank_run,
    )

    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": None, "normalized_name": "未知品牌", "rank": 1},
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 2},
                    {
                        "brand": "competitor:竞品A",
                        "normalized_name": "竞品a",
                        "rank": 3,
                    },
                ],
            ),
        ),
    )

    competitor = _get_internal_competitor_analysis_scoped(
        session_factory, seeded["project_id"]
    )
    assert competitor["kpis"]["comprehensive_rank"] == 2

    overview_response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    )
    overview = overview_response.json()["data"]

    assert overview["kpis"]["comprehensive_rank"] == competitor["kpis"][
        "comprehensive_rank"
    ]
    # 出参精简：总览竞品预览只保留 mention_rate 榜；该榜每行 comprehensive_rank 仍与
    # 竞品分析同榜切片一致（仅切片，不重排）。四类完整榜单只在竞品分析接口返回。
    overview_boards = overview["competitor_preview"]["boards"]
    assert set(overview_boards.keys()) == {"mention_rate"}
    for board_name in ("mention_rate",):
        expected = {
            row["brand_id"]: row["comprehensive_rank"]
            for row in competitor["boards"][board_name][:5]
        }
        actual = {
            row["brand_id"]: row["comprehensive_rank"]
            for row in overview_boards[board_name]
        }
        assert actual == expected


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_comprehensive_rank_none_when_no_runs(
    client, session_factory
):
    """空载 Overview kpis.comprehensive_rank 必须为 None，预览仅 mention_rate 榜且为空。"""
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = MonitorProject(
            project_name="空大盘综合排名项目",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.commit()
        project_id = project.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    data = response.json()["data"]
    assert data["run_id"] is None
    assert data["kpis"]["comprehensive_rank"] is None
    # 出参精简：总览竞品预览只保留 mention_rate 榜。
    assert set(data["competitor_preview"]["boards"].keys()) == {"mention_rate"}
    assert data["competitor_preview"]["boards"]["mention_rate"] == []


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_kpis_follow_time_filter(client, session_factory, monkeypatch):
    """Task 6 Step 3：时间筛选重算路径与无筛选快照路径在样本池计数上口径一致。

    种子：qwen + deepseek 两平台，每平台 1 自然 + 1 品牌导向回答。
    - 全量（无筛选）：valid=4, brand_metric=2, excluded=2
    - 时间筛选只命中 qwen（自然+品牌各 1）：valid=2, brand_metric=1, excluded=1
    - 3 计数不变式在两条路径均成立。
    """
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        from datetime import datetime, timezone

        from app.geo_monitoring.models import (
            AIPlatform,
            Answer,
            AnswerBrandResult,
            Brand,
            MonitorProject,
            MonitorRun,
            Prompt,
            PromptSet,
            QueryTask,
        )

        project = MonitorProject(
            project_name="时间筛选混合池",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品B",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="分析集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        natural_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="n1",
            prompt_text="哪个品牌更好？",
        )
        brand_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="b1",
            prompt_text="目标品牌怎么样？",
        )
        db.add_all([natural_prompt, brand_prompt])
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )
        run = MonitorRun(
            run_no="RUN-TF-MIXED-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=4,
            expected_query_count=4,
            succeeded_tasks=4,
            valid_answer_count=4,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        task_index = 0
        for platform_code in ("qwen", "deepseek"):
            for prompt_obj, contains_brand in (
                (natural_prompt, False),
                (brand_prompt, True),
            ):
                task = QueryTask(
                    run_id=run.id,
                    prompt_id=prompt_obj.id,
                    platform_code=platform_code,
                    idempotency_key=f"tf-mixed-{run.id}-{task_index}",
                    status="success",
                    request_json={"contains_brand": contains_brand},
                    completed_at=now,
                    finished_at=now,
                )
                db.add(task)
                db.flush()
                text = "推荐目标品牌"
                answer = Answer(
                    task_id=task.id,
                    platform_code=platform_code,
                    prompt_id=prompt_obj.id,
                    raw_text=text,
                    normalized_text=text,
                    model_name=f"{platform_code}-model",
                )
                db.add(answer)
                db.flush()
                db.add(
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=target.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                    )
                )
                task_index += 1
        db.commit()
        run_id = run.id
        project_id = project.id

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    early = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    late = datetime(2026, 6, 2, 10, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        answers = list(db.execute(select(Answer)).scalars().all())
        for answer in answers:
            answer.collected_at = early if answer.platform_code == "qwen" else late
        db.commit()

    full_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    full_kpis = full_response.json()["data"]["kpis"]
    # 无时间筛选走快照读取路径：池化各平台 PlatformAnalysis
    assert full_kpis["valid_answer_count"] == 4
    assert full_kpis["brand_metric_answer_count"] == 2
    assert full_kpis["excluded_brand_answer_count"] == 2
    assert (
        full_kpis["valid_answer_count"]
        == full_kpis["brand_metric_answer_count"]
        + full_kpis["excluded_brand_answer_count"]
    )

    filtered_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "run_id": run_id,
            "start_at": early.isoformat(),
            "end_at": early.isoformat(),
        },
    )
    filtered_data = filtered_response.json()["data"]
    filtered_kpis = filtered_data["kpis"]
    # 时间筛选只命中 qwen 平台（自然+品牌各 1 条）
    assert filtered_kpis["valid_answer_count"] == 2
    assert filtered_kpis["brand_metric_answer_count"] == 1
    assert filtered_kpis["excluded_brand_answer_count"] == 1
    # 3 计数不变式在重算路径同样成立
    assert (
        filtered_kpis["valid_answer_count"]
        == filtered_kpis["brand_metric_answer_count"]
        + filtered_kpis["excluded_brand_answer_count"]
    )
    assert filtered_data["recent_questions"]["items"]
    assert all(
        set(row.keys())
        == {
            "prompt_id",
            "prompt_text",
            "prompt_type",
            "run_id",
            "conversation_at",
        }
        for row in filtered_data["recent_questions"]["items"]
    )
    # 时间窗重算时平台卡 valid_answer_count 与 KPI 同源（仅 early/qwen 计入；
    # qwen 在窗口内有 1 自然 + 1 品牌导向 = 2 条有效回答，与 KPI valid_answer_count 一致）。
    filtered_platforms = [
        row["analysis"]
        for row in filtered_data["platforms"]
        if row.get("analysis") is not None
    ]
    assert sum(int(row["valid_answer_count"] or 0) for row in filtered_platforms) == 2


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_recompute_matches_snapshot_value(
    client, session_factory, monkeypatch
):
    """Task 6 Step 3：时间筛选重算路径与持久化快照读取路径对同一回答集合
    必须产出相同的品牌可见度率数值（recompute == snapshot）。

    用覆盖全部回答的时间窗口触发重算路径，验证 kpis.brand_mention_rate
    （= brand_visibility rate）等于该平台持久化
    PlatformAnalysis.summary_json["metrics"]["brand_visibility"]["rate"]。
    """
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_mixed_pool_run(db)
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    # 时间窗口覆盖全部回答（_seed_mixed_pool_run 用 datetime.now(UTC) 写入），
    # 因此重算路径与无筛选快照路径面对完全相同的回答集合。
    window_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    window_end = datetime(2099, 12, 31, tzinfo=timezone.utc)

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "run_id": run_id,
            "start_at": window_start.isoformat(),
            "end_at": window_end.isoformat(),
        },
    )
    assert response.json()["code"] == 0
    recomputed_rate = response.json()["data"]["kpis"]["brand_mention_rate"]
    assert recomputed_rate is not None

    with session_factory() as db:
        snapshot_row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
    metrics_blob = (snapshot_row.summary_json or {}).get("metrics") or {}
    brand_visibility = metrics_blob.get("brand_visibility") or {}
    snapshot_rate = brand_visibility.get("rate")
    assert snapshot_rate is not None

    # 两条路径对同一回答集合应产出完全相同的数值字符串。
    assert Decimal(str(recomputed_rate)) == Decimal(str(snapshot_rate))


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_top_rank_uses_relative_rank(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    collected_at = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        from app.geo_monitoring.models import Answer, AnswerBrandResult

        answer = db.execute(select(Answer)).scalar_one()
        answer.collected_at = collected_at
        target_result = db.execute(
            select(AnswerBrandResult).where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == target_id,
            )
        ).scalar_one()
        target_result.first_position = 20
        target_result.is_mentioned = True
        competitor_result = db.execute(
            select(AnswerBrandResult).where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id != target_id,
            )
        ).scalar_one()
        competitor_result.is_mentioned = False
        competitor_result.first_position = None
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "run_id": run_id,
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    )
    kpis = response.json()["data"]["kpis"]
    assert kpis["brand_top1_mention_rate"] == "1.000000"
    assert kpis["brand_top3_mention_rate"] == "1.000000"
    assert kpis["brand_mention_rate"] == "1.000000"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_brand_mention_count_is_conversation_count(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    collected_at = datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        from app.geo_monitoring.models import Answer, AnswerBrandResult

        answer = db.execute(select(Answer)).scalar_one()
        answer.collected_at = collected_at
        target_result = db.execute(
            select(AnswerBrandResult).where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == target_id,
            )
        ).scalar_one()
        target_result.mention_count = 5
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "run_id": run_id,
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    )
    kpis = response.json()["data"]["kpis"]
    assert kpis["brand_mention_count"] == 1
    assert kpis["brand_mention_total_count"] == 5


def _add_comprehensive_rank_snapshot(
    db,
    *,
    project_id: int,
    run_id: int,
    brand_id: int,
    comprehensive_rank: int | Decimal,
    rank_score: str = "0.327500",
    cohort_size: int = 238,
    ranking_scope: str = "all_observed",
    decay_factor: str = "0.65",
    calculation_version: int = 1,
    prompt_set_version: str = "v1",
    snapshot_at: datetime | None = None,
    rank_value_sum: str = "13.100000",
    rank_observation_count: int = 18,
    rank_denominator: int = 40,
    platform_code: str | None = None,
    prompt_id: int | None = None,
) -> None:
    """写入 brand_comprehensive_rank 快照，对齐 Task 4 molizhishu 收尾写入结构。

    ``rank_value_sum`` / ``rank_observation_count`` / ``rank_denominator`` 用语义
    合理的独立默认值（而非历史回填的 ``rank_score`` / ``cohort_size``），避免误导读者
    把分母当成 cohort_size 或把分子当成 rank_score。``rank_score`` 字段保持独立。
    ``platform_code`` 默认 None=整体快照；单平台快照传具体平台编码。
    ``prompt_id`` 默认 None=run/平台级规范快照；传具体 prompt id 写 prompt 级行（唯一维度区分）。
    ``comprehensive_rank`` 支持 int 或 Decimal，便于构造非法名次（如 ``Decimal("3.9")``）。
    """
    from app.geo_monitoring.services.analysis import MetricSnapshot

    metric_json = {
        "brand_name": "目标品牌",
        "brand_type": "target",
        "ranking_scope": ranking_scope,
        "rank_score": rank_score,
        "rank_value_sum": rank_value_sum,
        "rank_observation_count": rank_observation_count,
        "rank_denominator": rank_denominator,
        "rank_coverage_rate": "1.0000",
        "average_rank": "1.5",
        "cohort_size": cohort_size,
        "decay_factor": decay_factor,
        "calculation_version": calculation_version,
        "collection_source": "molizhishu",
    }
    row = MetricSnapshot(
        project_id=project_id,
        run_id=run_id,
        platform_code=platform_code,
        prompt_id=prompt_id,
        brand_id=brand_id,
        metric_code="brand_comprehensive_rank",
        numerator=None,
        denominator=None,
        metric_value=Decimal(comprehensive_rank),
        prompt_set_version=prompt_set_version,
        completeness_rate=Decimal("1.0"),
        metric_json=metric_json,
        is_comparable=True,
    )
    if snapshot_at is not None:
        row.snapshot_at = snapshot_at
    db.add(row)
    from app.geo_monitoring.models import MonitorRun

    run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one_or_none()
    if run is not None and run.completed_at is None:
        stamp = snapshot_at or datetime(2026, 7, 1, 10, 0, 0)
        if stamp.tzinfo is not None:
            stamp = stamp.replace(tzinfo=None)
        run.completed_at = stamp
        run.finished_at = stamp
        if run.analysis_status not in {"completed", "partial_success"}:
            run.analysis_status = "completed"
        if run.status not in {"completed", "partial_success", "failed", "cancelled"}:
            run.status = "completed"


def _add_ranked_answer(
    db,
    *,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    rankings: list[tuple[int, int]],
    valid: bool = True,
    now: datetime | None = None,
) -> None:
    """在一个平台下创建一条 QueryTask + Answer + 若干 provider 排名行。

    ``valid=False`` 时 task 置 failed、正文置空，用于构造该平台无有效 Anser 的场景。
    """
    from app.geo_monitoring.models import (
        AIPlatform,
        Answer,
        AnswerProviderBrandRanking,
        QueryTask,
    )

    existing = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == platform_code)
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"{platform_code}-model",
                enabled=True,
            )
        )
    now = now or datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        idempotency_key=f"trend-{run_id}-{platform_code}",
        status="success" if valid else "failed",
        completed_at=now,
        finished_at=now,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.flush()
    text = f"{platform_code} 推荐目标品牌" if valid else ""
    answer = Answer(
        task_id=task.id,
        platform_code=platform_code,
        prompt_id=prompt_id,
        raw_text=text,
        normalized_text=text,
        model_name=f"{platform_code}-model",
    )
    db.add(answer)
    db.flush()
    for brand_id, effective_rank in rankings:
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=brand_id,
                provider_brand_name=f"brand-{brand_id}",
                normalized_brand_name=f"brand-{brand_id}",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=True,
                all_rank=effective_rank,
                effective_rank=effective_rank,
                effective_rank_source="all_rankings",
            )
        )


def _seed_comprehensive_rank_multi_platform_run(
    db,
    *,
    run_no: str = "RUN-COMPR-MULTI",
    snapshot_at: datetime | None = None,
    valid_platforms: tuple[str, ...] = ("qwen", "deepseek"),
    deepseek_valid: bool = True,
) -> dict[str, Any]:
    """构造 a/b 双平台 molizhishu Run：qwen 上 target@1/compA@2，deepseek 上 compB@1/target@2。

    单平台 qwen target 名次=1，单平台 deepseek target 名次=2，平均=1.5；
    [qwen, deepseek] 全集聚合后 target 综合名次=1（不等于平均 1.5）。
    同时写入 target 的整体(NULL)、qwen、deepseek 三条快照，名次分别 1/1/2。
    ``deepseek_valid=False`` 时 deepseek 的 Anser 失效（task failed/正文空），用于测试部分平台缺有效 Anser 的可比性口径。
    """
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )

    project = MonitorProject(
        project_name="综合排名趋势测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
    )
    comp_a = Brand(
        project_id=project.id, brand_name="竞品A", brand_type="competitor", status="active"
    )
    comp_b = Brand(
        project_id=project.id, brand_name="竞品B", brand_type="competitor", status="active"
    )
    db.add_all([target, comp_a, comp_b])
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="趋势集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="a1", prompt_text="哪个品牌更好？"
    )
    db.add(prompt)
    db.flush()

    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(valid_platforms),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=len(valid_platforms),
        expected_query_count=len(valid_platforms),
        succeeded_tasks=len(valid_platforms),
        valid_answer_count=len(valid_platforms),
        collection_source="molizhishu",
    )
    db.add(run)
    db.flush()

    _add_ranked_answer(
        db,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        rankings=[(target.id, 1), (comp_a.id, 2)],
    )
    _add_ranked_answer(
        db,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        rankings=[(comp_b.id, 1), (target.id, 2)],
        valid=deepseek_valid,
    )

    snap_at = snapshot_at or datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    for scope, rank in ((None, 1), ("qwen", 1), ("deepseek", 2)):
        _add_comprehensive_rank_snapshot(
            db,
            project_id=project.id,
            run_id=run.id,
            brand_id=target.id,
            comprehensive_rank=rank,
            platform_code=scope,
            snapshot_at=snap_at,
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "target_brand_id": target.id,
        "competitor_a_id": comp_a.id,
        "competitor_b_id": comp_b.id,
    }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_default_scope(
    client, session_factory
):
    """comprehensive_rank 默认 per_platform 不再拒绝，返回空数据。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 0


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_per_platform(
    client, session_factory
):
    """显式 platform_scope=per_platform 不再拒绝，返回空数据。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "per_platform",
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 0


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_comprehensive_rank_allows_all_brands(
    client, session_factory, analyzed_run
):
    """不再 40067；无品牌过滤时按全品牌读 brand_comprehensive_rank 快照。"""
    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        seed_brand_ids = set(
            db.execute(
                select(Brand.id)
                .where(
                    Brand.project_id == project_id,
                    Brand.is_deleted.is_(False),
                    Brand.brand_type.in_(("target", "competitor")),
                )
            )
            .scalars()
            .all()
        )
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "platform_scope": "overall",
        },
    ).json()
    assert body["code"] != 40067
    assert body["code"] == 0
    if body["data"]["total"] > 0:
        assert all(item["brand_id"] is not None for item in body["data"]["items"])
        assert all(
            item["metric_code"] == "comprehensive_rank"
            for item in body["data"]["items"]
        )
        returned = {item["brand_id"] for item in body["data"]["items"]}
        if len(seed_brand_ids) >= 2 and returned:
            # Soft multi-brand: when seed has multiple brands and snapshots exist,
            # prefer more than target-only if data allows.
            assert returned.issubset(seed_brand_ids)


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_rejects_both_platform_filters(
    client, session_factory
):
    """brand_comprehensive_rank 同时传 platform_code 与 platform_codes 返回 40065。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
            "platform_code": "qwen",
            "platform_codes": ["qwen"],
        },
    )
    assert response.json()["code"] == 40065


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_single_platform_isolated(
    client, session_factory
):
    """platform_code=a 只读取 a 的单平台快照，不混入整体或 b 的快照，且不再返回 40068。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        _add_comprehensive_rank_snapshot(
            db, project_id=project_id, run_id=run_id, brand_id=target_id,
            comprehensive_rank=3, platform_code=None,
        )
        _add_comprehensive_rank_snapshot(
            db, project_id=project_id, run_id=run_id, brand_id=target_id,
            comprehensive_rank=1, platform_code="qwen",
        )
        _add_comprehensive_rank_snapshot(
            db, project_id=project_id, run_id=run_id, brand_id=target_id,
            comprehensive_rank=2, platform_code="deepseek",
        )
        db.commit()

    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_code": "qwen",
        },
    ).json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 1
    item = items[0]
    assert item["platform_code"] == "qwen"
    assert item["metric_value"] == "1.000000"
    assert item["platform_scope"] == "per_platform"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_platform_codes_single_equivalent(
    client, session_factory
):
    """platform_codes=[a] 归一化后等价于 platform_code=a，复用单平台快照而非实时聚合。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        _add_comprehensive_rank_snapshot(
            db, project_id=project_id, run_id=run_id, brand_id=target_id,
            comprehensive_rank=1, platform_code="qwen",
        )
        db.commit()

    single = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_code": "qwen",
        },
    ).json()["data"]["items"]
    codes = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_codes": ["qwen"],
        },
    ).json()["data"]["items"]
    assert single == codes
    assert codes[0]["platform_code"] == "qwen"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_reads_ordinal_directly(
    client, session_factory
):
    """brand_comprehensive_rank 趋势直接读取预计算整体序数，不执行比率聚合。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        _add_comprehensive_rank_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            brand_id=target_id,
            comprehensive_rank=2,
            rank_score="0.327500",
            cohort_size=238,
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    # 整数排名 2 序列化为 6 位小数，对齐 metric_value 列精度。
    assert item["metric_value"] == "2.000000"
    assert item["rank_score"] == "0.327500"
    assert item["cohort_size"] == 238
    assert item["ranking_scope"] == "all_observed"
    assert item["platform_code"] is None
    assert item["platform_scope"] == "overall"
    assert item["brand_id"] == target_id
    assert item["metric_code"] == "comprehensive_rank"
    assert item["numerator"] is None
    assert item["denominator"] is None
    # 携带排名解释字段。
    assert item["decay_factor"] == "0.65"
    assert item["calculation_version"] == 1
    assert item["is_comparable"] is True


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_cross_run_comparability(
    client, session_factory
):
    """相同元数据跨运行可比；较早运行的元数据偏离基线后该点 is_comparable=false 但保留原值。"""
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.analysis import MetricSnapshot

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run1_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        run2 = MonitorRun(
            run_no="RUN-COMPR-CMP-2",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id
        # 两个 run 元数据完全一致：跨运行可比。
        _add_comprehensive_rank_snapshot(
            db,
            project_id=project_id,
            run_id=run1_id,
            brand_id=target_id,
            comprehensive_rank=2,
            rank_score="0.327500",
            snapshot_at=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc),
        )
        _add_comprehensive_rank_snapshot(
            db,
            project_id=project_id,
            run_id=run2_id,
            brand_id=target_id,
            comprehensive_rank=1,
            rank_score="0.512500",
            snapshot_at=datetime(2026, 6, 2, 10, 0, tzinfo=timezone.utc),
        )
        db.commit()

    # 场景 1：两个 run 元数据一致 → 全部 is_comparable=true。
    items = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
        },
    ).json()["data"]["items"]
    assert len(items) == 2
    assert all(item["is_comparable"] is True for item in items)

    # 场景 2：把较早 run 的 decay_factor 改成与基线不一致 → 该点 is_comparable=false。
    with session_factory() as db:
        row = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run1_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
            )
        ).scalar_one()
        metric_json = dict(row.metric_json or {})
        metric_json["decay_factor"] = "0.70"
        row.metric_json = metric_json
        db.commit()

    items = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
        },
    ).json()["data"]["items"]
    by_run = {item["run_id"]: item for item in items}
    # 基线为最新 run（run2），其 is_comparable=true；较早 run1 元数据偏离 → false。
    assert by_run[run2_id]["is_comparable"] is True
    assert by_run[run1_id]["is_comparable"] is False
    # 仍保留原始 metric_value / rank_score，未被清空。
    assert by_run[run1_id]["metric_value"] == "2.000000"
    assert by_run[run1_id]["rank_score"] == "0.327500"


def _trends(client, project_id, target_id, **extra):
    params = {
        "metric_code": "comprehensive_rank",
        "brand_id": target_id,
    }
    params.update(extra)
    return client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends", params=params
    ).json()["data"]["items"]


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_not_average(
    client, session_factory
):
    """[a,b] 在所选平台 Anser 全集上实时重排，结果不等于 a、b 单平台名次的算术平均。"""
    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    single_qwen = _trends(client, project_id, target_id, platform_code="qwen")
    single_deepseek = _trends(client, project_id, target_id, platform_code="deepseek")
    combo = _trends(
        client, project_id, target_id, platform_codes=["qwen", "deepseek"]
    )

    assert len(single_qwen) == 1 and len(single_deepseek) == 1 and len(combo) == 1
    qwen_rank = float(single_qwen[0]["metric_value"])
    deepseek_rank = float(single_deepseek[0]["metric_value"])
    combo_rank = float(combo[0]["metric_value"])
    # 单平台名次 1 与 2，平均 1.5；组合重排为整数 1，二者不等。
    assert qwen_rank == 1.0
    assert deepseek_rank == 2.0
    assert combo_rank != (qwen_rank + deepseek_rank) / 2
    assert combo_rank == 1.0
    # 组合结果不属于任一单平台，platform_code 为 null
    assert combo[0]["platform_code"] is None
    assert combo[0]["platform_scope"] == "per_platform"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_order_invariant(
    client, session_factory
):
    """[a,b] 与 [b,a,a] 去重归一化后返回相同结果。"""
    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    ab = _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    baa = _trends(client, project_id, target_id, platform_codes=["deepseek", "qwen", "qwen"])
    assert ab == baa


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_readonly(
    client, session_factory
):
    """多平台组合实时查询只读：请求前后快照表行数与内容不变。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot
    from sqlalchemy import func

    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    def _snapshot_fingerprint(s):
        rows = s.execute(
            select(
                MetricSnapshot.id,
                MetricSnapshot.platform_code,
                MetricSnapshot.brand_id,
                MetricSnapshot.metric_value,
                MetricSnapshot.is_deleted,
                MetricSnapshot.metric_json,
            ).where(
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.run_id == seeded["run_id"],
            ).order_by(MetricSnapshot.id)
        ).all()
        return tuple(
            (r.id, r.platform_code, r.brand_id, str(r.metric_value), r.is_deleted)
            for r in rows
        )

    with session_factory() as db:
        before = _snapshot_fingerprint(db)

    # 触发多次实时组合查询
    _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    _trends(
        client, project_id, target_id, platform_codes=["qwen", "deepseek", "qwen"]
    )

    with session_factory() as db:
        after = _snapshot_fingerprint(db)
    assert before == after


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_uses_historical_decay_factor(
    client, session_factory, monkeypatch
):
    """历史组合重算使用 Run 整体快照的 decay_factor；修改当前 settings 不改变历史组合结果。"""
    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    base = _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    assert len(base) == 1
    base_rank_score = base[0]["rank_score"]

    # 把当前 settings 衰减因子改成与快照(0.65)不同的 0.9；正确实现应仍读快照 decay，rank_score 不变。
    from app.core.config import settings

    monkeypatch.setattr(settings, "RANK_COMPETITIVENESS_DECAY_FACTOR", Decimal("0.9"))
    after = _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    assert after[0]["rank_score"] == base_rank_score
    # rank_value_sum=1+decay；若误用 settings 0.9，rank_score 会从 0.825000 变 0.950000。
    assert after[0]["rank_score"] != "0.950000"


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_null_when_no_valid_answer(
    client, session_factory
):
    """所选组合无有效 Anser 时返回 null 指标点，不回退整体名次。"""
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )

    with session_factory() as db:
        project = MonitorProject(
            project_name="组合空值测试", status="active", official_domain="example.com"
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="空值集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="a1", prompt_text="哪个品牌更好？"
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-COMPR-NULL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=0,
            valid_answer_count=0,
            collection_source="molizhishu",
        )
        db.add(run)
        db.flush()
        # 两个平台都没有有效 Anser（task failed）
        _add_ranked_answer(
            db, run_id=run.id, prompt_id=prompt.id, platform_code="qwen", rankings=[], valid=False
        )
        _add_ranked_answer(
            db, run_id=run.id, prompt_id=prompt.id, platform_code="deepseek", rankings=[], valid=False
        )
        # 整体快照存在（候选点），但组合内无有效 Anser
        _add_comprehensive_rank_snapshot(
            db,
            project_id=project.id,
            run_id=run.id,
            brand_id=target.id,
            comprehensive_rank=1,
            platform_code=None,
        )
        db.commit()
        project_id = project.id
        target_id = target.id

    items = _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    assert len(items) == 1
    item = items[0]
    assert item["metric_value"] is None
    assert item["rank_score"] is None
    assert item["cohort_size"] == 0
    assert item["is_comparable"] is False


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_partial_coverage_not_comparable(
    client, session_factory
):
    """只有部分所选平台有有效 Anser 时按实际数据计算，但该点 is_comparable=false。"""
    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db, deepseek_valid=False)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]

    # qwen 有效、deepseek 无效：组合仍按 qwen 实际数据重算出 rank，但未覆盖全部请求平台
    items = _trends(client, project_id, target_id, platform_codes=["qwen", "deepseek"])
    assert len(items) == 1
    item = items[0]
    assert item["metric_value"] is not None  # 按 qwen 实际数据计算
    assert item["rank_score"] is not None
    assert item["is_comparable"] is False  # 仅覆盖 qwen，未覆盖 deepseek

    # 对照：仅 qwen 单平台快照查询不受影响（走快照路径，不在本测试的可比性口径内）
    qwen_only = _trends(client, project_id, target_id, platform_code="qwen")
    assert len(qwen_only) == 1


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_comprehensive_rank_multi_platform_invalid_decay_factor_returns_null(client, session_factory):
    """历史整体快照 decay_factor 为 NaN/Infinity 等非法值时，组合点返回 null 且 is_comparable=false，不 500。"""
    from app.geo_monitoring.services.analysis import MetricSnapshot

    with session_factory() as db:
        seeded = _seed_comprehensive_rank_multi_platform_run(db)
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        # 把整体快照的 decay_factor 改成非法的 "NaN"
        row = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
                MetricSnapshot.platform_code.is_(None),
            )
        ).scalar_one()
        metric_json = dict(row.metric_json or {})
        metric_json["decay_factor"] = "NaN"
        row.metric_json = metric_json
        db.commit()

    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_codes": ["qwen", "deepseek"],
        },
    )
    assert body.status_code == 200
    data = body.json()["data"]
    item = data["items"][0]
    assert item["metric_value"] is None
    assert item["is_comparable"] is False


# ---------------------------------------------------------------------------
# Task 6：统一 Dashboard / Overview / 趋势可比性
# ---------------------------------------------------------------------------


def _seed_mixed_pool_run(db):
    """种子：单平台 qwen 下含 1 自然 prompt + 1 品牌导向 prompt 的混合池 run。

    - 自然池（contains_brand=False）：2 条有效回答，目标品牌均被提及。
    - 品牌导向池（contains_brand=True）：1 条有效回答，应被排除出品牌可见度分母。

    平台级最终：valid=3, brand_metric_answer_count=2, excluded_brand_answer_count=1。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import (
        AIPlatform,
        Answer,
        AnswerBrandResult,
        Brand,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        QueryTask,
    )

    project = MonitorProject(
        project_name="混合池 Dashboard 测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="分析集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    natural_prompt_a = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="na1",
        prompt_text="哪个品牌更好？",
    )
    natural_prompt_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="nb1",
        prompt_text="推荐一个品牌？",
    )
    brand_prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="b1",
        prompt_text="目标品牌怎么样？",
    )
    db.add_all([natural_prompt_a, natural_prompt_b, brand_prompt])
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-MIXED-DASH-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=3,
        expected_query_count=3,
        succeeded_tasks=3,
        valid_answer_count=3,
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)
    # 每条 (prompt, contains_brand, mentioned_target)
    for index, (prompt_obj, contains_brand, mentioned) in enumerate(
        (
            (natural_prompt_a, False, True),
            (natural_prompt_b, False, True),
            (brand_prompt, True, True),
        )
    ):
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt_obj.id,
            platform_code="qwen",
            idempotency_key=f"mixed-dash-{run.id}-{index}",
            status="success",
            request_json={"contains_brand": contains_brand},
            completed_at=now,
            finished_at=now,
        )
        db.add(task)
        db.flush()
        text = "推荐目标品牌" if mentioned else "不知道"
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt_obj.id,
            raw_text=text,
            normalized_text=text,
            model_name="qwen-model",
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=target.id,
                is_mentioned=mentioned,
                mention_count=1 if mentioned else 0,
                first_position=0 if mentioned else None,
            )
        )
    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
    }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_kpi_read_schema_includes_brand_pool_counts():
    """Task 6 Step 1：DashboardOverviewKpiRead 必须暴露两个可空整数样本池计数字段。"""
    from app.geo_monitoring.schemas import DashboardOverviewKpiRead

    fields = set(DashboardOverviewKpiRead.model_fields.keys())
    assert "brand_metric_answer_count" in fields
    assert "excluded_brand_answer_count" in fields
    # 默认可空
    instance = DashboardOverviewKpiRead()
    assert instance.brand_metric_answer_count is None
    assert instance.excluded_brand_answer_count is None


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_no_filter_pools_brand_pool_counts(
    client, session_factory, monkeypatch
):
    """Task 6 Step 1：无时间筛选时 kpis / 平台级 / 持久化快照三个样本池计数正确池化。

    overview 端点不直接返回 summary（summary 在 dashboard 端点），故这里校验：
    - kpis 暴露两个计数并满足 3 计数不变式 valid = brand_metric + excluded；
    - 平台级 analysis.summary_json["metrics"] 暴露同样两个计数，且提及率分母
      = 自然样本池大小（不能用 valid 顶替）；
    - 直接读取持久化 PlatformAnalysis.summary_json["metrics"] 并按平台求和，
      验证快照读取路径池化结果与 kpis 一致（单平台下和即等于 kpis 值）。
    """
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_mixed_pool_run(db)
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]

    # summary 三计数：overview 端点不直接返回 summary（只在 dashboard 端点），
    # 改校验 kpis + 平台级 + 持久化快照读取。
    kpis = data["kpis"]
    assert kpis["valid_answer_count"] == 3
    assert kpis["brand_metric_answer_count"] == 2
    assert kpis["excluded_brand_answer_count"] == 1
    # 3 计数不变式
    assert (
        kpis["valid_answer_count"]
        == kpis["brand_metric_answer_count"] + kpis["excluded_brand_answer_count"]
    )

    # 平台级：每平台都暴露两个计数
    platforms = data["platforms"]
    assert len(platforms) == 1
    analysis = platforms[0]["analysis"]
    assert analysis is not None
    assert analysis["valid_answer_count"] == 3
    assert analysis["brand_metric_answer_count"] == 2
    assert analysis["excluded_brand_answer_count"] == 1
    # 提及率分母 = 自然样本池大小（不能用 valid 顶替）
    metrics_blob = (analysis.get("summary_json") or {}).get("metrics") or {}
    assert metrics_blob.get("calculation_version") == 3
    assert metrics_blob.get("metric_scope") == "organic_brand"
    assert metrics_blob.get("brand_metric_answer_count") == 2
    assert metrics_blob.get("excluded_brand_answer_count") == 1

    # 直接读取持久化 PlatformAnalysis.summary_json["metrics"]，按平台求和，
    # 验证快照读取路径池化结果与 overview kpis 数值一致。
    with session_factory() as db:
        rows = list(
            db.execute(
                select(PlatformAnalysis).where(
                    PlatformAnalysis.run_id == run_id,
                )
            ).scalars()
        )
    assert rows, "expected persisted PlatformAnalysis for the seeded run"
    snapshot_brand_metric = sum(
        int(((row.summary_json or {}).get("metrics") or {}).get(
            "brand_metric_answer_count"
        ) or 0)
        for row in rows
    )
    snapshot_excluded = sum(
        int(((row.summary_json or {}).get("metrics") or {}).get(
            "excluded_brand_answer_count"
        ) or 0)
        for row in rows
    )
    assert snapshot_brand_metric == kpis["brand_metric_answer_count"]
    assert snapshot_excluded == kpis["excluded_brand_answer_count"]


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_dashboard_no_filter_pools_brand_pool_counts_in_summary(
    client, session_factory, monkeypatch
):
    """Task 6 Step 1：/projects/{id}/dashboard（无时间筛选）的 summary 与平台级
    analysis 均暴露两个样本池计数，且 3 计数不变式成立。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_mixed_pool_run(db)
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    response = client.get(f"/api/geo-monitoring/projects/{project_id}/dashboard")
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    summary = data["summary"]
    assert summary is not None
    assert summary["valid_answer_count"] == 3
    assert summary["brand_metric_answer_count"] == 2
    assert summary["excluded_brand_answer_count"] == 1
    # 不变式
    assert (
        summary["valid_answer_count"]
        == summary["brand_metric_answer_count"]
        + summary["excluded_brand_answer_count"]
    )

    platform = data["platforms"][0]
    analysis = platform["analysis"]
    assert analysis["brand_metric_answer_count"] == 2
    assert analysis["excluded_brand_answer_count"] == 1


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_time_filter_fails_clearly_when_contains_brand_snapshot_missing(
    client, session_factory, monkeypatch
):
    """Task 6 Step 3：时间筛选路径下若 QueryTask 缺失 contains_brand 快照，
    overview 必须明确失败，不允许偷偷归零伪造自然分母。"""
    import pytest

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    collected_at = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        from app.geo_monitoring.models import Answer, QueryTask

        answers = list(db.execute(select(Answer)).scalars().all())
        for answer in answers:
            answer.collected_at = collected_at
        # 把所有 task 的 contains_brand 快照抹掉，模拟历史脏数据
        tasks = list(
            db.execute(select(QueryTask).where(QueryTask.run_id == run_id)).scalars()
        )
        for task in tasks:
            task.request_json = None
        db.commit()

    # FastAPI TestClient 默认 raise_server_exceptions=True，未捕获 ValueError 会冒泡；
    # 这正是“明确失败”的契约：错误必须显式抛出，绝不静默归零。
    with pytest.raises(ValueError) as exc:
        client.get(
            f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
            params={
                "run_id": run_id,
                "start_at": collected_at.isoformat(),
                "end_at": collected_at.isoformat(),
            },
        )
    assert "contains_brand" in str(exc.value)


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_brand_metric_returns_all_snapshots_without_version_filter(
    client, session_factory
):
    """逐条路径（per_platform）不按 calculation_version 过滤，v2 / v1 / legacy 快照全部返回。

    calculation_version 字段仅服务于综合排名跨 run 可比性，不作为品牌自然池指标的
    趋势准入门槛。混入的 v1 / 缺字段 legacy 快照样常返回，出参不含 is_comparable 字段。
    """
    from app.geo_monitoring.models import MonitorRun

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        brand_id = seeded["target_brand_id"]
        run1_id = seeded["run_id"]
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        # 同 prompt_set_version 的第二个 run，承载 v1 历史快照
        run2 = MonitorRun(
            run_no="RUN-V1-LEGACY",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id

        # v2 快照：自然样本池 1/2=0.5
        _add_trend_snapshot(
            db,
            project_id=project_id,
            run_id=run1_id,
            metric_code="brand_mention_rate",
            platform_code="qwen",
            brand_id=brand_id,
            numerator=Decimal(1),
            denominator=Decimal(2),
            metric_value=compute_rate(1, 2),
            snapshot_at=datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc),
            metric_json={
                "calculation_version": 2,
                "metric_scope": "organic_brand",
            },
        )
        # v1 历史快照：旧全量池口径 3/4=0.75，不再被过滤
        _add_trend_snapshot(
            db,
            project_id=project_id,
            run_id=run2_id,
            metric_code="brand_mention_rate",
            platform_code="qwen",
            brand_id=brand_id,
            numerator=Decimal(3),
            denominator=Decimal(4),
            metric_value=compute_rate(3, 4),
            snapshot_at=datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
            metric_json={
                "calculation_version": 1,
                "metric_scope": "all_valid",
            },
        )
        # 缺字段的历史快照（更早期的 legacy v1）：不再被过滤
        run3 = MonitorRun(
            run_no="RUN-V1-LEGACY-MISSING",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run3)
        db.flush()
        _add_trend_snapshot(
            db,
            project_id=project_id,
            run_id=run3.id,
            metric_code="brand_mention_rate",
            platform_code="qwen",
            brand_id=brand_id,
            numerator=Decimal(5),
            denominator=Decimal(6),
            metric_value=compute_rate(5, 6),
            snapshot_at=datetime(2026, 5, 30, 12, 0, tzinfo=timezone.utc),
            # 显式 legacy dict 不含 calculation_version，不再被过滤
            metric_json={"legacy": True},
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_id,
            "platform_code": "qwen",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    # 不挑口径：v2 + v1 + legacy 三条全部返回
    assert len(items) == 3
    # 出参不含 is_comparable 字段（该字段仅综合排名路径输出）
    for item in items:
        assert "is_comparable" not in item
        assert item["metric_code"] == "mention_rate"
    # 按时间倒序：v2(6/2) -> v1(6/1) -> legacy(5/30)，数值各自正确
    assert Decimal(items[0]["metric_value"]) == Decimal("0.500000")
    assert Decimal(items[1]["metric_value"]) == Decimal("0.750000")
    assert Decimal(items[2]["metric_value"]) == Decimal("0.833333")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_overall_brand_metric_aggregates_all_versions(
    client, session_factory
):
    """overall 聚合不再按 calculation_version 过滤，v1 / v2 快照各自按 run 聚合返回。

    场景：run1（v2）两平台 1/2 各一条；run2（v1）两平台 3/4 各一条。
    两 run 分别聚合为两条趋势点，互不混合：run1 得 (1+1)/(2+2)=0.5，run2 得 (3+3)/(4+4)=0.75。
    """
    from app.geo_monitoring.models import MonitorRun

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        brand_id = seeded["target_brand_id"]
        run1_id = seeded["run_id"]
        run1 = db.execute(
            select(MonitorRun).where(MonitorRun.id == run1_id)
        ).scalar_one()
        run2 = MonitorRun(
            run_no="RUN-V1-LEGACY-OVR",
            project_id=project_id,
            prompt_set_id=run1.prompt_set_id,
            prompt_set_version=run1.prompt_set_version,
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run2)
        db.flush()
        run2_id = run2.id

        for platform_code in ("qwen", "deepseek"):
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run1_id,
                metric_code="brand_mention_rate",
                platform_code=platform_code,
                brand_id=brand_id,
                numerator=Decimal(1),
                denominator=Decimal(2),
                metric_value=compute_rate(1, 2),
                snapshot_at=datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc),
                metric_json={
                    "calculation_version": 2,
                    "metric_scope": "organic_brand",
                },
            )
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run2_id,
                metric_code="brand_mention_rate",
                platform_code=platform_code,
                brand_id=brand_id,
                numerator=Decimal(3),
                denominator=Decimal(4),
                metric_value=compute_rate(3, 4),
                snapshot_at=datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
                metric_json={
                    "calculation_version": 1,
                    "metric_scope": "all_valid",
                },
            )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": brand_id,
            "platform_scope": "overall",
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    # 两 run 各自聚合为独立趋势点，不再按口径过滤
    assert len(items) == 2
    by_run = {item["run_id"]: item for item in items}
    # run1（v2）：(1+1)/(2+2) = 0.5
    assert Decimal(by_run[run1_id]["numerator"]) == Decimal(2)
    assert Decimal(by_run[run1_id]["denominator"]) == Decimal(4)
    assert Decimal(by_run[run1_id]["metric_value"]) == Decimal("0.500000")
    # run2（v1）：(3+3)/(4+4) = 0.75，不再被过滤
    assert Decimal(by_run[run2_id]["numerator"]) == Decimal(6)
    assert Decimal(by_run[run2_id]["denominator"]) == Decimal(8)
    assert Decimal(by_run[run2_id]["metric_value"]) == Decimal("0.750000")


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_citation_metric_unaffected_by_v2_filter(client, analyzed_run):
    """citation_rate 已从 trends 公开契约移除，返回 422。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/trends",
        params={"metric_code": "citation_rate", "platform_code": "qwen"},
    )
    assert response.json()["code"] == 422


# ===== Task 3: daily-latest period overview & history-scoped trends =====

from decimal import Decimal as _D

from app.geo_monitoring.models import MonitorRun as _MonitorRun


def _rate_blob(numerator: int, denominator: int) -> dict:
    rate = compute_rate(numerator, denominator)
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": str(rate) if rate is not None else None,
    }


def _modern_summary_metrics(
    *,
    valid: int,
    mentions: int,
    top1: int | None = None,
    top3: int | None = None,
    top10: int | None = None,
) -> dict:
    top1 = mentions if top1 is None else top1
    top3 = mentions if top3 is None else top3
    top10 = mentions if top10 is None else top10
    return {
        "calculation_version": 3,
        "metric_scope": "organic_brand",
        "valid_answer_count": valid,
        "brand_metric_answer_count": valid,
        "excluded_brand_answer_count": 0,
        "brand_visibility": _rate_blob(mentions, valid),
        "brand_top1_mention_rate": _rate_blob(top1, valid),
        "brand_top3_mention_rate": _rate_blob(top3, valid),
        "brand_top10_mention_rate": _rate_blob(top10, valid),
    }


def _set_run_completed(db, run_id: int, completed_at: datetime) -> None:
    run = db.execute(select(_MonitorRun).where(_MonitorRun.id == run_id)).scalar_one()
    run.completed_at = completed_at
    run.finished_at = completed_at
    run.status = "completed"
    run.analysis_status = "completed"
    run.collection_status = "completed"

def _clone_run_with_answer(
    db,
    *,
    base_run: _MonitorRun,
    run_no: str,
    completed_at: datetime,
    platform_code: str = "qwen",
    mention: bool = True,
) -> tuple[int, int]:
    """Create a sibling run + one valid answer; returns (run_id, answer_id)."""
    from app.geo_monitoring.models import Answer, AnswerBrandResult, Brand, Prompt, QueryTask

    run = _MonitorRun(
        run_no=run_no,
        project_id=base_run.project_id,
        prompt_set_id=base_run.prompt_set_id,
        prompt_set_version=base_run.prompt_set_version,
        platform_codes=[platform_code],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        collection_source=base_run.collection_source or "official",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    prompt_id = db.execute(
        select(Prompt.id).where(Prompt.prompt_set_id == base_run.prompt_set_id)
    ).scalars().first()
    target_id = db.execute(
        select(Brand.id).where(
            Brand.project_id == base_run.project_id,
            Brand.brand_type == "target",
        )
    ).scalar_one()
    competitor_id = db.execute(
        select(Brand.id).where(
            Brand.project_id == base_run.project_id,
            Brand.brand_type == "competitor",
        )
    ).scalars().first()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        idempotency_key=f"t3-{run.id}-{platform_code}",
        status="success",
        request_json={"contains_brand": False},
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(task)
    db.flush()
    text = f"{platform_code} 推荐目标品牌" if mention else f"{platform_code} 无品牌"
    answer = Answer(
        task_id=task.id,
        platform_code=platform_code,
        prompt_id=prompt_id,
        raw_text=text,
        normalized_text=text,
        model_name=f"{platform_code}-model",
        collected_at=completed_at,
    )
    db.add(answer)
    db.flush()
    db.add(
        AnswerBrandResult(
            answer_id=answer.id,
            brand_id=target_id,
            is_mentioned=mention,
            mention_count=1 if mention else 0,
            first_position=0 if mention else None,
        )
    )
    if competitor_id is not None:
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=competitor_id,
                is_mentioned=False,
                mention_count=0,
                first_position=None,
            )
        )
    db.flush()
    return run.id, answer.id


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_period_pools_kpis_excludes_same_day_old_and_uses_anchor_insights(
    client, session_factory, monkeypatch
):
    """期间 KPI 分子分母池化；同日旧 Run 不参与；平台卡聚合；LLM 字段取锚点并返回 insight_run_id。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_day1_early_id = seeded["run_id"]
        base = db.execute(
            select(_MonitorRun).where(_MonitorRun.id == run_day1_early_id)
        ).scalar_one()

        day1_early = datetime(2026, 7, 1, 9, 0, 0)
        day1_late = datetime(2026, 7, 1, 18, 0, 0)
        day2 = datetime(2026, 7, 2, 15, 0, 0)
        _set_run_completed(db, run_day1_early_id, day1_early)

        run_day1_late_id, _ = _clone_run_with_answer(
            db, base_run=base, run_no="T3-D1-LATE", completed_at=day1_late
        )
        run_day2_id, _ = _clone_run_with_answer(
            db, base_run=base, run_no="T3-D2", completed_at=day2
        )

        # early same-day: would pollute if included (huge counts)
        _upsert_platform_analysis_row(
            db,
            run_id=run_day1_early_id,
            platform_code="qwen",
            valid=50,
            mentions=50,
            improvement_json={"title": "from-early"},
            risk={"level": "high", "summary": "early-risk"},
            prompt_competitiveness_summary=[{"prompt_id": 1, "source": "early"}],
        )
        # late same-day winner: valid=2 mentions=1
        _upsert_platform_analysis_row(
            db,
            run_id=run_day1_late_id,
            platform_code="qwen",
            valid=2,
            mentions=1,
            improvement_json={"title": "from-late-d1"},
            risk={"level": "low", "summary": "late-d1"},
            prompt_competitiveness_summary=[{"prompt_id": 2, "source": "late-d1"}],
        )
        # day2 anchor: valid=3 mentions=3
        _upsert_platform_analysis_row(
            db,
            run_id=run_day2_id,
            platform_code="qwen",
            valid=3,
            mentions=3,
            improvement_json={"title": "from-anchor"},
            risk={"level": "medium", "summary": "anchor-risk"},
            prompt_competitiveness_summary=[{"prompt_id": 3, "source": "anchor"}],
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == run_day2_id
    assert data["data_scope"]["mode"] == "daily_latest"
    assert data["data_scope"]["anchor_run_id"] == run_day2_id
    assert set(data["data_scope"]["run_ids"]) == {run_day1_late_id, run_day2_id}
    assert run_day1_early_id not in data["data_scope"]["run_ids"]

    # pooled 2+3 / 1+3 — never average rates, never include early 50/50
    assert data["kpis"]["valid_answer_count"] == 5
    assert data["kpis"]["brand_mention_count"] == 4
    assert data["kpis"]["brand_mention_rate"] == str(compute_rate(4, 5))

    platforms = {row["platform_code"]: row for row in data["platforms"]}
    analysis = platforms["qwen"]["analysis"]
    assert analysis is not None
    assert analysis["valid_answer_count"] == 5
    assert analysis["brand_mention_count"] == 4
    assert analysis["improvement_json"]["title"] == "from-anchor"
    assert analysis["summary_json"]["risk"]["summary"] == "anchor-risk"
    assert analysis["prompt_competitiveness_summary"][0]["source"] == "anchor"
    assert analysis["insight_run_id"] == run_day2_id


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_incomplete_metrics_triggers_whole_scope_raw_rebuild(
    client, session_factory, monkeypatch
):
    """任一 selected Run 缺 summary_json.metrics 时，整个 scope KPI 走 Answer 重算，禁止混用。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        modern_run_id = seeded["run_id"]
        base = db.execute(
            select(_MonitorRun).where(_MonitorRun.id == modern_run_id)
        ).scalar_one()
        day1 = datetime(2026, 7, 10, 12, 0, 0)
        day2 = datetime(2026, 7, 11, 12, 0, 0)
        _set_run_completed(db, modern_run_id, day1)
        legacy_run_id, _ = _clone_run_with_answer(
            db, base_run=base, run_no="T3-LEGACY", completed_at=day2, mention=True
        )

        # Modern persisted facts intentionally inflated vs real answers (1 answer).
        _upsert_platform_analysis_row(
            db,
            run_id=modern_run_id,
            platform_code="qwen",
            valid=100,
            mentions=100,
        )
        # Legacy: columns look complete but metrics key missing → incomplete family.
        legacy = _upsert_platform_analysis_row(
            db,
            run_id=legacy_run_id,
            platform_code="qwen",
            valid=1,
            mentions=1,
        )
        legacy.summary_json = {"risk": None}  # no metrics
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-11T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] == 0
    kpis = body["data"]["kpis"]
    # Raw rebuild: modern seed answer + legacy cloned answer = 2, not 100+1 mixed.
    assert kpis["valid_answer_count"] == 2
    assert kpis["brand_mention_count"] == 2
    assert kpis["brand_mention_rate"] == str(compute_rate(2, 2))
    assert body["data"]["data_scope"]["run_count"] == 2


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_unrecoverable_history_returns_business_error_with_run_id(
    client, session_factory, monkeypatch
):
    """持久化不完整且原始 Answer 也不可恢复时，返回业务错误并点名缺失 run_id。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        good_run_id = seeded["run_id"]
        base = db.execute(
            select(_MonitorRun).where(_MonitorRun.id == good_run_id)
        ).scalar_one()
        day1 = datetime(2026, 7, 20, 10, 0, 0)
        day2 = datetime(2026, 7, 21, 10, 0, 0)
        _set_run_completed(db, good_run_id, day1)
        _upsert_platform_analysis_row(
            db, run_id=good_run_id, platform_code="qwen", valid=1, mentions=1
        )

        broken = _MonitorRun(
            run_no="T3-BROKEN",
            project_id=project_id,
            prompt_set_id=base.prompt_set_id,
            prompt_set_version=base.prompt_set_version,
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            collection_source=base.collection_source or "official",
            completed_at=day2,
            finished_at=day2,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=0,
            valid_answer_count=0,
        )
        db.add(broken)
        db.flush()
        broken_id = broken.id
        # Incomplete analysis and zero answers → unrecoverable.
        incomplete = _upsert_platform_analysis_row(
            db, run_id=broken_id, platform_code="qwen", valid=0, mentions=0
        )
        incomplete.summary_json = {"metrics": {}}  # missing required keys
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "start_at": "2026-07-20T00:00:00",
            "end_at": "2026-07-21T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] != 0
    assert str(broken_id) in body["message"]


def _rank_comp_blob(
    *,
    rank_value_sum: str,
    observation_count: int,
    denominator: int,
    decay_factor: str = "0.5",
) -> dict:
    return {
        "rank_value_sum": rank_value_sum,
        "observation_count": observation_count,
        "denominator": denominator,
        "decay_factor": decay_factor,
        "coverage_rate": None,
        "score": None,
    }


def _brand_metric_row(
    *,
    brand_id: int,
    brand_name: str,
    mention_count: int,
    mention_conversation_count: int,
    valid: int,
    average_mention_rank: str,
    rank_value_sum: str,
    observation_count: int,
) -> dict:
    return {
        "brand_id": brand_id,
        "brand_name": brand_name,
        "mention_count": mention_count,
        "mention_conversation_count": mention_conversation_count,
        "mention_rate": _rate_blob(mention_conversation_count, valid),
        "average_mention_rank": average_mention_rank,
        "share_of_voice": None,
        "rank_competitiveness": _rank_comp_blob(
            rank_value_sum=rank_value_sum,
            observation_count=observation_count,
            denominator=valid,
        ),
    }


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_dashboard_overview_period_previews_and_comprehensive_rank_differ_from_anchor(
    client, session_factory, monkeypatch
):
    """期间预览 / comprehensive_rank / 平台卡竞品信源与平均排名必须纳入非锚点 Run。"""
    from app.geo_monitoring.models import Prompt, QueryTask, Answer
    from app.geo_monitoring.services.analysis import SourceStat

    patch_fake_llm_for_analyze(monkeypatch)
    decay = "0.5"

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        project_id = seeded["project_id"]
        run_day1_id = seeded["run_id"]
        base = db.execute(
            select(_MonitorRun).where(_MonitorRun.id == run_day1_id)
        ).scalar_one()
        target_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id, Brand.brand_type == "target"
            )
        ).scalar_one()
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id, Brand.brand_type == "competitor"
            )
        ).scalar_one()

        day1 = datetime(2026, 7, 5, 12, 0, 0)
        day2 = datetime(2026, 7, 6, 15, 0, 0)
        _set_run_completed(db, run_day1_id, day1)
        run_day2_id, _ = _clone_run_with_answer(
            db, base_run=base, run_no="T3-PREV-D2", completed_at=day2
        )

        # Extra prompt answered only on day1 → period recent_questions total > anchor-only.
        extra_prompt = Prompt(
            prompt_set_id=base.prompt_set_id,
            prompt_code="a2-period-only",
            prompt_text="仅非锚点 Run 出现的问题？",
        )
        db.add(extra_prompt)
        db.flush()
        extra_task = QueryTask(
            run_id=run_day1_id,
            prompt_id=extra_prompt.id,
            platform_code="qwen",
            idempotency_key=f"t3-prev-extra-{run_day1_id}",
            status="success",
            request_json={"contains_brand": False},
            completed_at=day1,
            finished_at=day1,
        )
        db.add(extra_task)
        db.flush()
        db.add(
            Answer(
                task_id=extra_task.id,
                platform_code="qwen",
                prompt_id=extra_prompt.id,
                raw_text="period-only answer",
                normalized_text="period-only answer",
                model_name="qwen-model",
                collected_at=day1,
            )
        )

        # Day1 (non-anchor): target strong on rank metrics; competitor high mentions;
        # avg rank 3.0 with weight 2; exclusive source domain.
        day1_metrics = _modern_summary_metrics(valid=10, mentions=8)
        day1_metrics["average_mention_rank"] = "3.0"
        day1_metrics["brand_metrics"] = [
            _brand_metric_row(
                brand_id=target_id,
                brand_name="目标品牌",
                mention_count=8,
                mention_conversation_count=2,
                valid=10,
                average_mention_rank="3.0",
                rank_value_sum="20",
                observation_count=10,
            ),
            _brand_metric_row(
                brand_id=competitor_id,
                brand_name="竞品B",
                mention_count=5,
                mention_conversation_count=5,
                valid=10,
                average_mention_rank="2.0",
                rank_value_sum="1",
                observation_count=1,
            ),
        ]
        for row in day1_metrics["brand_metrics"]:
            row["rank_competitiveness"]["decay_factor"] = decay
        day1_row = _upsert_platform_analysis_row(
            db,
            run_id=run_day1_id,
            platform_code="qwen",
            valid=10,
            mentions=8,
            metrics=day1_metrics,
            improvement_json={"title": "from-day1"},
        )
        day1_row.top_competitors = [
            {
                "brand_id": competitor_id,
                "brand_name": "竞品B",
                "mention_answer_count": 5,
                "visibility_rate": "0.5000",
            }
        ]
        day1_row.top_sources = [
            {
                "platform_code": "qwen",
                "domain": "period-only.example.com",
                "citation_count": 10,
                "answer_coverage_count": 5,
                "share_rate": "1.0000",
                "rank_no": 1,
            }
        ]
        db.add(
            SourceStat(
                run_id=run_day1_id,
                platform_code="qwen",
                domain="period-only.example.com",
                source_name="Period Only",
                source_type="media",
                citation_count=10,
                brand_related_count=1,
                share_rate=_D("1.0000"),
                rank_no=1,
            )
        )

        # Day2 (anchor): target weak alone → comprehensive_rank=2; avg rank 1.0 weight 1;
        # competitor mentions=1; exclusive anchor source.
        day2_metrics = _modern_summary_metrics(valid=10, mentions=1)
        day2_metrics["average_mention_rank"] = "1.0"
        day2_metrics["brand_metrics"] = [
            _brand_metric_row(
                brand_id=target_id,
                brand_name="目标品牌",
                mention_count=1,
                mention_conversation_count=1,
                valid=10,
                average_mention_rank="1.0",
                rank_value_sum="1",
                observation_count=1,
            ),
            _brand_metric_row(
                brand_id=competitor_id,
                brand_name="竞品B",
                mention_count=1,
                mention_conversation_count=1,
                valid=10,
                average_mention_rank="1.0",
                rank_value_sum="9",
                observation_count=9,
            ),
        ]
        for row in day2_metrics["brand_metrics"]:
            row["rank_competitiveness"]["decay_factor"] = decay
        day2_row = _upsert_platform_analysis_row(
            db,
            run_id=run_day2_id,
            platform_code="qwen",
            valid=10,
            mentions=1,
            metrics=day2_metrics,
            improvement_json={"title": "from-anchor"},
            risk={"level": "medium", "summary": "anchor-risk"},
        )
        day2_row.top_competitors = [
            {
                "brand_id": competitor_id,
                "brand_name": "竞品B",
                "mention_answer_count": 1,
                "visibility_rate": "0.1000",
            }
        ]
        day2_row.top_sources = [
            {
                "platform_code": "qwen",
                "domain": "anchor-only.example.com",
                "citation_count": 1,
                "answer_coverage_count": 1,
                "share_rate": "1.0000",
                "rank_no": 1,
            }
        ]
        db.add(
            SourceStat(
                run_id=run_day2_id,
                platform_code="qwen",
                domain="anchor-only.example.com",
                source_name="Anchor Only",
                source_type="official",
                citation_count=1,
                brand_related_count=1,
                share_rate=_D("1.0000"),
                rank_no=1,
            )
        )
        db.commit()

    period_params = {
        "start_at": "2026-07-05T00:00:00",
        "end_at": "2026-07-06T23:59:59",
    }
    period = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params=period_params,
    ).json()
    assert period["code"] == 0
    period_data = period["data"]
    assert period_data["run_id"] == run_day2_id
    assert set(period_data["data_scope"]["run_ids"]) == {run_day1_id, run_day2_id}

    anchor_only = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"run_id": run_day2_id},
    ).json()
    assert anchor_only["code"] == 0
    anchor_data = anchor_only["data"]

    # CRITICAL: comprehensive_rank period-reranked (anchor alone = 2, pooled target wins = 1)
    assert anchor_data["kpis"]["comprehensive_rank"] == 2
    assert period_data["kpis"]["comprehensive_rank"] == 1
    assert (
        period_data["kpis"]["comprehensive_rank"]
        != anchor_data["kpis"]["comprehensive_rank"]
    )

    # IMPORTANT: extended KPIs from period competitor aggregation (SOV / average_rank)
    assert period_data["kpis"]["average_rank"] != anchor_data["kpis"]["average_rank"]
    assert period_data["kpis"]["share_of_voice"] != anchor_data["kpis"]["share_of_voice"]

    # CRITICAL: competitor preview includes non-anchor mentions (5+1=6 vs anchor 1)
    # 出参精简：总览竞品预览只保留 mention_rate 榜；该榜每行仍带 mention_count，可校验跨 Run 提及聚合。
    period_mention_board = period_data["competitor_preview"]["boards"]["mention_rate"]
    anchor_mention_board = anchor_data["competitor_preview"]["boards"]["mention_rate"]
    period_comp = next(
        row for row in period_mention_board if row["brand_id"] == competitor_id
    )
    anchor_comp = next(
        row for row in anchor_mention_board if row["brand_id"] == competitor_id
    )
    assert period_comp["mention_count"] == 6
    assert anchor_comp["mention_count"] == 1

    # CRITICAL: source preview includes non-anchor domain
    period_domains = {item["domain"] for item in period_data["source_preview"]["items"]}
    anchor_domains = {item["domain"] for item in anchor_data["source_preview"]["items"]}
    assert "period-only.example.com" in period_domains
    assert "period-only.example.com" not in anchor_domains
    assert "anchor-only.example.com" in period_domains

    # CRITICAL: conversation preview includes period-only prompt
    period_texts = {
        item["prompt_text"] for item in period_data["recent_questions"]["items"]
    }
    anchor_texts = {
        item["prompt_text"] for item in anchor_data["recent_questions"]["items"]
    }
    assert "仅非锚点 Run 出现的问题？" in period_texts
    assert "仅非锚点 Run 出现的问题？" not in anchor_texts
    assert period_data["recent_questions"]["total"] > anchor_data["recent_questions"][
        "total"
    ]

    # IMPORTANT: platform-card top_competitors / top_sources / average_mention_rank period-derived
    period_platform = next(
        row for row in period_data["platforms"] if row["platform_code"] == "qwen"
    )["analysis"]
    anchor_platform = next(
        row for row in anchor_data["platforms"] if row["platform_code"] == "qwen"
    )["analysis"]
    assert period_platform["insight_run_id"] == run_day2_id
    assert period_platform["improvement_json"]["title"] == "from-anchor"

    period_top_comp = period_platform["top_competitors"] or []
    assert period_top_comp
    assert period_top_comp[0]["mention_answer_count"] == 6
    assert (anchor_platform["top_competitors"] or [])[0]["mention_answer_count"] == 1

    period_top_src_domains = {
        item["domain"] for item in (period_platform["top_sources"] or [])
    }
    assert "period-only.example.com" in period_top_src_domains
    assert "period-only.example.com" not in {
        item["domain"] for item in (anchor_platform["top_sources"] or [])
    }

    # pooled avg rank: (3.0*2 + 1.0*1) / 3 ≠ anchor 1.0
    assert period_platform["average_mention_rank"] != anchor_platform[
        "average_mention_rank"
    ]
    # platform comprehensive_rank also period-reranked when multi-run scope
    assert period_platform["comprehensive_rank"] == 1


@pytest.mark.skip(reason="obsolete Answer/PlatformAnalysis path after Task 13 Observation cutover")
def test_project_trends_history_scope_branches_share_run_and_expose_data_date(
    client, session_factory
):
    """趋势各分支共用 history scope；同日只来自一个 Run；返回 data_date 并保留 snapshot_at。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_early_id = seeded["run_id"]
        base = db.execute(
            select(_MonitorRun).where(_MonitorRun.id == run_early_id)
        ).scalar_one()
        brand_ids = list(
            db.execute(
                select(Brand.id)
                .where(Brand.project_id == project_id, Brand.is_deleted.is_(False))
                .order_by(Brand.id)
            ).scalars().all()
        )
        target_id, competitor_id = brand_ids[0], brand_ids[1]

        same_day_early = datetime(2026, 7, 14, 9, 0, 0)
        same_day_late = datetime(2026, 7, 14, 18, 0, 0)
        prev_day = datetime(2026, 7, 13, 12, 0, 0)
        _set_run_completed(db, run_early_id, same_day_early)

        run_late = _MonitorRun(
            run_no="T3-TREND-LATE",
            project_id=project_id,
            prompt_set_id=base.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            collection_source="official",
            completed_at=same_day_late,
            finished_at=same_day_late,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        run_prev = _MonitorRun(
            run_no="T3-TREND-PREV",
            project_id=project_id,
            prompt_set_id=base.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            collection_source="official",
            completed_at=prev_day,
            finished_at=prev_day,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add_all([run_late, run_prev])
        db.flush()
        run_late_id, run_prev_id = run_late.id, run_prev.id

        snap_early = datetime(2026, 7, 14, 9, 30, 0)
        snap_late = datetime(2026, 7, 14, 18, 30, 0)
        snap_prev = datetime(2026, 7, 13, 12, 30, 0)
        for run_id, num, at, platforms in (
            (run_early_id, 1, snap_early, ("qwen", "deepseek")),
            (run_late_id, 3, snap_late, ("qwen", "deepseek")),
            (run_prev_id, 2, snap_prev, ("qwen", "deepseek")),
        ):
            for platform_code in platforms:
                _add_trend_snapshot(
                    db,
                    project_id=project_id,
                    run_id=run_id,
                    metric_code="brand_visibility",
                    platform_code=platform_code,
                    brand_id=None,
                    numerator=_D(num),
                    denominator=_D(4),
                    metric_value=compute_rate(num, 4),
                    snapshot_at=at,
                )
                for brand_id in (target_id, competitor_id):
                    _add_trend_snapshot(
                        db,
                        project_id=project_id,
                        run_id=run_id,
                        metric_code="brand_mention_rate",
                        platform_code=platform_code,
                        brand_id=brand_id,
                        numerator=_D(num),
                        denominator=_D(4),
                        metric_value=compute_rate(num, 4),
                        snapshot_at=at,
                    )
            _add_comprehensive_rank_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                brand_id=target_id,
                comprehensive_rank=num,
                platform_code=None,
                snapshot_at=at,
            )
            _add_comprehensive_rank_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                brand_id=target_id,
                comprehensive_rank=num,
                platform_code="qwen",
                snapshot_at=at,
            )
        # multi-platform live path needs answers on late/prev runs
        from app.geo_monitoring.models import Prompt

        prompt_id = db.execute(
            select(Prompt.id).where(Prompt.prompt_set_id == base.prompt_set_id)
        ).scalars().first()
        for run_id, at in ((run_late_id, same_day_late), (run_prev_id, prev_day)):
            for platform_code, rankings in (
                ("qwen", [(target_id, 1), (competitor_id, 2)]),
                ("deepseek", [(competitor_id, 1), (target_id, 2)]),
            ):
                _add_ranked_answer(
                    db,
                    run_id=run_id,
                    prompt_id=prompt_id,
                    platform_code=platform_code,
                    rankings=rankings,
                    now=at,
                )
        db.commit()

    def _assert_common(data, *, expected_runs: set[int]):
        assert data["data_scope"]["mode"] == "daily_latest"
        assert set(data["data_scope"]["run_ids"]) == expected_runs
        assert "items" in data and "total" in data and "page" in data and "page_size" in data
        for item in data["items"]:
            assert "data_date" in item
            assert "snapshot_at" in item
            assert item["run_id"] in expected_runs
            assert run_early_id not in {item["run_id"]}
        # same calendar day → single run
        by_date: dict[str, set[int]] = {}
        for item in data["items"]:
            by_date.setdefault(item["data_date"], set()).add(item["run_id"])
        for day, runs in by_date.items():
            assert len(runs) == 1, f"day {day} mixed runs {runs}"

    expected = {run_late_id, run_prev_id}

    # no-time history
    no_time = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": target_id,
            "platform_code": "qwen",
        },
    ).json()
    assert no_time["code"] == 0
    _assert_common(no_time["data"], expected_runs=expected)

    # one-sided time (end_at only keeps both days before/on bound)
    one_sided = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": target_id,
            "platform_code": "qwen",
            "end_at": "2026-07-14T23:59:59",
        },
    ).json()
    assert one_sided["code"] == 0
    _assert_common(one_sided["data"], expected_runs=expected)
    assert one_sided["data"]["items"][0]["brand_id"] == target_id

    # overall
    overall = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_ids": [target_id],
            "platform_scope": "overall",
            "start_at": "2026-07-13T00:00:00",
            "end_at": "2026-07-14T23:59:59",
        },
    ).json()
    assert overall["code"] == 0
    _assert_common(overall["data"], expected_runs=expected)
    assert overall["data"]["total"] == 2

    # brand_ids multi
    multi_brand = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_ids": [target_id, competitor_id],
            "platform_code": "qwen",
            "start_at": "2026-07-13T00:00:00",
            "end_at": "2026-07-14T23:59:59",
        },
    ).json()
    assert multi_brand["code"] == 0
    _assert_common(multi_brand["data"], expected_runs=expected)
    assert {item["brand_id"] for item in multi_brand["data"]["items"]} == {
        target_id,
        competitor_id,
    }

    # brand_comprehensive_rank overall snapshot path
    rank = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
            "start_at": "2026-07-13T00:00:00",
            "end_at": "2026-07-14T23:59:59",
        },
    ).json()
    assert rank["code"] == 0
    _assert_common(rank["data"], expected_runs=expected)

    # multi-platform live rank
    live = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "comprehensive_rank",
            "brand_id": target_id,
            "platform_scope": "overall",
            "platform_codes": ["qwen", "deepseek"],
            "start_at": "2026-07-13T00:00:00",
            "end_at": "2026-07-14T23:59:59",
        },
    ).json()
    assert live["code"] == 0
    _assert_common(live["data"], expected_runs=expected)
    assert live["data"]["items"]
    assert "data_date" in live["data"]["items"][0]


# --- Task 13 Observation cutover tests ---

def _metric_triplet_from_platform(platform: dict[str, Any]) -> tuple[Any, Any, Any]:
    """Extract mention_rate triplet from overview platform analysis or analysis API."""
    analysis = platform.get("analysis") or platform
    # Prefer explicit numerator/denominator when present; else derive from counts/rate.
    rate = analysis.get("brand_mention_rate")
    mention_count = analysis.get("brand_mention_count")
    organic = analysis.get("brand_metric_answer_count")
    if mention_count is not None and organic is not None:
        return (str(mention_count), str(organic), rate)
    return (None, None, rate)


def _metric_triplet_from_trend(item: dict[str, Any]) -> tuple[Any, Any, Any]:
    return (item.get("numerator"), item.get("denominator"), item.get("metric_value"))


@pytest.fixture
def observation_golden_project(client, session_factory):
    """Two prompts x qwen, three same-day eligible runs + one running; target mention facts."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task13-golden",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="杭州宋城",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品乐园",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t13",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = []
        for index in range(2):
            prompts.append(
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=f"t{index+1}",
                    prompt_text="文旅推荐问题",
                    contains_brand=False,
                    enabled=True,
                    sort_order=index,
                )
            )
        db.add_all(prompts)
        db.flush()
        platform = AIPlatform(
            platform_code="qwen",
            platform_name="通义",
            adapter_type="openai_compatible",
            enabled=True,
        )
        db.add(platform)
        db.flush()

        day = datetime(2026, 7, 10, 10, 0, 0)
        runs = []
        for index in range(3):
            run = MonitorRun(
                run_no=f"T13-{index+1}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=day.replace(minute=index + 1),
                finished_at=day.replace(minute=index + 1),
                total_tasks=2,
                expected_query_count=2,
                succeeded_tasks=2,
                valid_answer_count=2,
            )
            db.add(run)
            db.flush()
            runs.append(run)
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
            target_scope = next(s for s in scopes if s.brand_role == "target")
            for prompt in prompts:
                obs = Observation(
                    id=next_segment_id(),
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code="qwen",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text="宋城很好",
                    normalized_text="宋城很好",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=day,
                )
                db.add(obs)
                db.flush()
                db.add(
                    ObservationAnalysisState(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        observation_brand_id=None,
                        analyzer_code="brand",
                        status="success",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=target_scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=1,
                        sentiment_label="positive",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
            db.add(
                PlatformInsight(
                    id=next_segment_id(),
                    run_id=run.id,
                    platform_code="qwen",
                    insight_code="platform_summary",
                    analysis_version=1,
                    status="success",
                    content_json={"risk": "low", "insights": {"summary": "ok"}},
                )
            )

        running = MonitorRun(
            run_no="T13-RUNNING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="pending",
            platform_codes=["qwen"],
            status="analyzing",
            collection_status="completed",
            analysis_status="running",
            completed_at=day.replace(hour=12),
            finished_at=None,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(running)
        db.flush()
        running_obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=running.id,
            prompt_id=prompts[0].id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="running v1",
            normalized_text="running v1",
        )
        db.add(running_obs)
        db.commit()
        payload = {
            "project_id": project.id,
            "prompt_ids": [p.id for p in prompts],
            "run_ids": [r.id for r in runs],
            "running_run_id": running.id,
            "running_observation_id": running_obs.id,
            "day": "2026-07-10",
            "target_brand_id": target.id,
        }
    yield payload
    shutdown_id_generator()


def _add_competitor_preview_observation(
    db,
    *,
    run,
    prompt,
    collected_at,
    mentioned_scopes,
    platform_code: str = "qwen",
) -> None:
    """写入一条成功有效 Observation 及其品牌提及事实与成功分析状态。"""
    obs = Observation(
        id=next_segment_id(),
        project_id=run.project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=False,
        raw_text="竞品预览回答",
        normalized_text="竞品预览回答",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=collected_at,
    )
    db.add(obs)
    db.flush()
    db.add(
        ObservationAnalysisState(
            id=next_segment_id(),
            observation_id=obs.id,
            observation_brand_id=None,
            analyzer_code="brand",
            status="success",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    for scope in mentioned_scopes:
        db.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                sentiment_label="positive",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )


def _seed_dashboard_competitor_preview_prompt_filter_scope(
    session_factory, *, run_day: datetime | None = None
) -> dict[str, Any]:
    """目标 + 六个 active 竞品、两问题 A/B、单个 official Run 的竞品预览筛选夹具。

    事实分布：Prompt A 一条成功 Observation（提及目标 + 竞品 A），Prompt B 一条成功
    Observation（提及目标 + 竞品 B）；其余竞品不写提及事实，验证有样本时返回零提及行。
    run_day 用于缓存契约测试构造标准时间窗内的 Run，默认固定 2026-07-20。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="cp-prompt-filter",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌CP",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        competitors = [
            Brand(
                project_id=project.id,
                brand_name=f"竞品CP{index}",
                brand_type="competitor",
                status="active",
            )
            for index in range(1, 7)
        ]
        db.add_all(competitors)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="cp-filter",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"cpf{index}",
                prompt_text="竞品预览问题",
                contains_brand=False,
                enabled=True,
                sort_order=index,
            )
            for index in range(2)
        ]
        db.add_all(prompts)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
        db.flush()
        day = run_day or datetime(2026, 7, 20, 10, 0, 0)
        run = MonitorRun(
            run_no="CPF-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        scope_by_brand_id = {
            scope.configured_brand_id_snapshot: scope for scope in scopes
        }
        _add_competitor_preview_observation(
            db,
            run=run,
            prompt=prompts[0],
            collected_at=day,
            mentioned_scopes=[
                scope_by_brand_id[target.id],
                scope_by_brand_id[competitors[0].id],
            ],
        )
        _add_competitor_preview_observation(
            db,
            run=run,
            prompt=prompts[1],
            collected_at=day,
            mentioned_scopes=[
                scope_by_brand_id[target.id],
                scope_by_brand_id[competitors[1].id],
            ],
        )
        db.add(
            PlatformInsight(
                id=next_segment_id(),
                run_id=run.id,
                platform_code="qwen",
                insight_code="platform_summary",
                analysis_version=1,
                status="success",
                content_json={"risk": "low", "insights": {"summary": "ok"}},
            )
        )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_a_id": prompts[0].id,
            "prompt_b_id": prompts[1].id,
            "target_brand_id": target.id,
            "competitor_a_id": competitors[0].id,
            "competitor_b_id": competitors[1].id,
            "configured_brand_ids": [target.id, *(c.id for c in competitors)],
        }


def _mention_rate_by_brand(overview: dict[str, Any]) -> dict[int, tuple[str | None, int | None]]:
    rows = overview["competitor_preview"]["boards"]["mention_rate"]
    return {
        row["brand_id"]: (row["mention_rate"], row["mention_count"])
        for row in rows
    }


@dataclass
class CompatibleVersionedRuns:
    project_id: int
    start_at: str
    end_at: str
    all_run_ids: list[int]
    current_prompt_id: int


@pytest.fixture
def compatible_versioned_runs(session_factory) -> CompatibleVersionedRuns:
    """两 Run 五轴版本一致、但 Observations 关联旧 Prompt ID 的兼容场景。

    当前 active PromptSet 使用新的 Prompt 行（无任何观测）；两条历史 Run 的
    prompt_set_version 快照一致，观测均引用已归档 PromptSet 的旧 Prompt 行。
    省略 prompt_ids 时大盘必须覆盖两条 Run；显式传当前 Prompt ID 时观测被
    严格过滤为空（不得自动把新 Prompt ID 映射到历史 Prompt ID）。
    """
    from datetime import datetime, timezone

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="compat-versioned",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌CV",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        old_set = PromptSet(
            project_id=project.id,
            set_name="历史集",
            version_no="v0",
            status="archived",
            prompt_count=2,
        )
        db.add(old_set)
        db.flush()
        old_prompts = [
            Prompt(
                prompt_set_id=old_set.id,
                prompt_code=f"cvh{index}",
                prompt_text=f"历史问题{index}",
                contains_brand=False,
                enabled=True,
                sort_order=index,
            )
            for index in range(2)
        ]
        db.add_all(old_prompts)
        current_set = PromptSet(
            project_id=project.id,
            set_name="当前集",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(current_set)
        db.flush()
        current_prompts = [
            Prompt(
                prompt_set_id=current_set.id,
                prompt_code=f"cvc{index}",
                prompt_text=f"当前问题{index}",
                contains_brand=False,
                enabled=True,
                sort_order=index,
            )
            for index in range(2)
        ]
        db.add_all(current_prompts)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
        db.flush()

        def add_run(run_no: str, day: datetime) -> MonitorRun:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=old_set.id,
                prompt_set_version="v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                target_scope_version="tsv_compat_1",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=day,
                finished_at=day,
                total_tasks=2,
                expected_query_count=2,
                succeeded_tasks=2,
                valid_answer_count=2,
            )
            db.add(run)
            db.flush()
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
            scope_by_brand_id = {
                scope.configured_brand_id_snapshot: scope for scope in scopes
            }
            for prompt in old_prompts:
                obs = Observation(
                    id=next_segment_id(),
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code="qwen",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text=f"{run_no} 兼容历史回答",
                    normalized_text=f"{run_no} 兼容历史回答",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=day,
                )
                db.add(obs)
                db.flush()
                db.add(
                    ObservationAnalysisState(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        observation_brand_id=None,
                        analyzer_code="brand",
                        status="success",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=scope_by_brand_id[target.id].id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=1,
                        sentiment_label="positive",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
            db.flush()
            return run

        run1 = add_run("CV-1", datetime(2026, 7, 1, 12, 0, 0))
        run2 = add_run("CV-2", datetime(2026, 7, 2, 12, 0, 0))
        db.commit()
        return CompatibleVersionedRuns(
            project_id=project.id,
            start_at="2026-07-01T00:00:00",
            end_at="2026-07-02T23:59:59",
            all_run_ids=[run1.id, run2.id],
            current_prompt_id=current_prompts[0].id,
        )


def test_dashboard_overview_without_prompt_ids_reads_compatible_historical_prompts(
    client, compatible_versioned_runs
):
    """未传 prompt_ids：不按当前 active PromptSet 的 Prompt 主键过滤历史 Observation。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{compatible_versioned_runs.project_id}/dashboard/overview",
        params={
            "start_at": compatible_versioned_runs.start_at,
            "end_at": compatible_versioned_runs.end_at,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    scope = body["data"]["data_scope"]
    assert scope["run_ids"] == compatible_versioned_runs.all_run_ids
    assert body["data"]["kpis"]["valid_answer_count"] > 0


def test_dashboard_overview_explicit_prompt_ids_stays_strict(
    client, compatible_versioned_runs
):
    """显式传当前 active Prompt ID：严格过滤，历史旧 Prompt 观测全部排除。"""
    response = client.get(
        f"/api/geo-monitoring/projects/{compatible_versioned_runs.project_id}/dashboard/overview",
        params=[("prompt_ids", compatible_versioned_runs.current_prompt_id)],
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["kpis"]["valid_answer_count"] == 0


def test_dashboard_overview_competitor_preview_filters_prompt_ids_and_returns_all_configured_brands(
    client, session_factory
):
    """竞品预览随 prompt_ids 并集重聚合，并返回目标 + 全部 active 竞品（不截断 Top 5）。"""
    seeded = _seed_dashboard_competitor_preview_prompt_filter_scope(session_factory)
    base = f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    a = client.get(
        base,
        params=[("run_id", seeded["run_id"]), ("prompt_ids", seeded["prompt_a_id"])],
    ).json()["data"]
    b = client.get(
        base,
        params=[("run_id", seeded["run_id"]), ("prompt_ids", seeded["prompt_b_id"])],
    ).json()["data"]
    both = client.get(
        base,
        params=[
            ("run_id", seeded["run_id"]),
            ("prompt_ids", seeded["prompt_a_id"]),
            ("prompt_ids", seeded["prompt_b_id"]),
        ],
    ).json()["data"]

    a_rates = _mention_rate_by_brand(a)
    b_rates = _mention_rate_by_brand(b)
    both_rates = _mention_rate_by_brand(both)
    assert a_rates[seeded["competitor_a_id"]] == ("1.0000", 1)
    assert a_rates[seeded["competitor_b_id"]] == ("0.0000", 0)
    assert b_rates[seeded["competitor_a_id"]] == ("0.0000", 0)
    assert b_rates[seeded["competitor_b_id"]] == ("1.0000", 1)
    assert both_rates[seeded["competitor_a_id"]] == ("0.5000", 1)
    assert both_rates[seeded["competitor_b_id"]] == ("0.5000", 1)
    assert set(both_rates) == set(seeded["configured_brand_ids"])
    assert len(both_rates) == 7

    # 未传 prompt_ids：保持全问题聚合基线（与 A+B 并集同值，但走无筛选路径）。
    no_filter = client.get(
        base, params=[("run_id", seeded["run_id"])]
    ).json()["data"]
    no_filter_rates = _mention_rate_by_brand(no_filter)
    assert no_filter_rates[seeded["competitor_a_id"]] == ("0.5000", 1)
    assert no_filter_rates[seeded["competitor_b_id"]] == ("0.5000", 1)

    # B+A 与 A+B 共享规范化缓存键，返回字典一致。
    both_reversed = client.get(
        base,
        params=[
            ("run_id", seeded["run_id"]),
            ("prompt_ids", seeded["prompt_b_id"]),
            ("prompt_ids", seeded["prompt_a_id"]),
        ],
    ).json()["data"]
    assert _mention_rate_by_brand(both_reversed) == both_rates

    # 无效 Prompt 归一为空问题范围，不回退全量：配置品牌行保留且提及率为 None。
    invalid = client.get(
        base,
        params=[("run_id", seeded["run_id"]), ("prompt_ids", 999999)],
    ).json()["data"]
    invalid_rates = _mention_rate_by_brand(invalid)
    assert set(invalid_rates) == set(seeded["configured_brand_ids"])
    assert all(rate is None for rate, _ in invalid_rates.values())

    # is_target 只标记目标品牌。
    rows = both["competitor_preview"]["boards"]["mention_rate"]
    by_brand_id = {row["brand_id"]: row for row in rows}
    assert by_brand_id[seeded["target_brand_id"]]["is_target"] is True
    assert all(
        row["is_target"] is False
        for row in rows
        if row["brand_id"] != seeded["target_brand_id"]
    )

    # 三层稳定排序：mention_rate 降序 → mention_count 降序 → brand_id 升序。
    sort_keys = [
        (
            -(Decimal(row["mention_rate"] or "0")),
            -int(row["mention_count"]),
            int(row["brand_id"]),
        )
        for row in rows
    ]
    assert sort_keys == sorted(sort_keys)


def _seed_dashboard_competitor_preview_daily_latest_scope(session_factory) -> dict[str, Any]:
    """daily_latest 组合夹具：qwen + deepseek 两平台、问题 A/B、两日两 Run。

    - Run1（07-20）：qwen × Prompt A（提及目标 + 竞品 A）、deepseek × Prompt B（提及目标 + 竞品 B）
    - Run2（07-21）：qwen × Prompt B（提及目标 + 竞品 B）
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="cp-daily-latest",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌DL",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        competitors = [
            Brand(
                project_id=project.id,
                brand_name=f"竞品DL{index}",
                brand_type="competitor",
                status="active",
            )
            for index in range(1, 3)
        ]
        db.add_all(competitors)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="cp-dl-set",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"cpdl{index}",
                prompt_text="竞品预览问题",
                contains_brand=False,
                enabled=True,
                sort_order=index,
            )
            for index in range(2)
        ]
        db.add_all(prompts)
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        db.flush()
        day1 = datetime(2026, 7, 20, 10, 0, 0)
        day2 = datetime(2026, 7, 21, 10, 0, 0)

        def _make_run(run_no, day, total_tasks, valid_count):
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                platform_codes=["qwen", "deepseek"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=day,
                finished_at=day,
                total_tasks=total_tasks,
                expected_query_count=total_tasks,
                succeeded_tasks=total_tasks,
                valid_answer_count=valid_count,
            )
            db.add(run)
            db.flush()
            return run

        run1 = _make_run("CPDL-1", day1, total_tasks=2, valid_count=2)
        run2 = _make_run("CPDL-2", day2, total_tasks=1, valid_count=1)
        for run in (run1, run2):
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
            scope_by_brand_id = {
                scope.configured_brand_id_snapshot: scope for scope in scopes
            }
            db.add(
                PlatformInsight(
                    id=next_segment_id(),
                    run_id=run.id,
                    platform_code="qwen",
                    insight_code="platform_summary",
                    analysis_version=1,
                    status="success",
                    content_json={"risk": "low", "insights": {"summary": "ok"}},
                )
            )
            if run.id == run1.id:
                _add_competitor_preview_observation(
                    db,
                    run=run,
                    prompt=prompts[0],
                    collected_at=day1,
                    platform_code="qwen",
                    mentioned_scopes=[
                        scope_by_brand_id[target.id],
                        scope_by_brand_id[competitors[0].id],
                    ],
                )
                _add_competitor_preview_observation(
                    db,
                    run=run,
                    prompt=prompts[1],
                    collected_at=day1,
                    platform_code="deepseek",
                    mentioned_scopes=[
                        scope_by_brand_id[target.id],
                        scope_by_brand_id[competitors[1].id],
                    ],
                )
            else:
                _add_competitor_preview_observation(
                    db,
                    run=run,
                    prompt=prompts[1],
                    collected_at=day2,
                    platform_code="qwen",
                    mentioned_scopes=[
                        scope_by_brand_id[target.id],
                        scope_by_brand_id[competitors[1].id],
                    ],
                )
        db.commit()
        return {
            "project_id": project.id,
            "prompt_a_id": prompts[0].id,
            "prompt_b_id": prompts[1].id,
            "competitor_a_id": competitors[0].id,
            "competitor_b_id": competitors[1].id,
        }


def test_dashboard_overview_competitor_preview_daily_latest_with_platform_and_prompt_filters(
    client, session_factory
):
    """竞品榜同时服从 daily_latest 时间范围、platform_codes 与 prompt_ids 的交集。"""
    seeded = _seed_dashboard_competitor_preview_daily_latest_scope(session_factory)
    base = f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    period = {"start_at": "2026-07-20T00:00:00", "end_at": "2026-07-21T23:59:59"}

    # 两日两 Run、全平台、无问题筛选：分母为 3 条自然样本。
    full = client.get(base, params=period).json()["data"]
    full_rates = _mention_rate_by_brand(full)
    assert full_rates[seeded["competitor_a_id"]] == ("0.3333", 1)
    assert full_rates[seeded["competitor_b_id"]] == ("0.6667", 2)

    # 平台交集：仅 qwen 两日样本（分母 2）。
    qwen = client.get(
        base, params={**period, "platform_codes": "qwen"}
    ).json()["data"]
    qwen_rates = _mention_rate_by_brand(qwen)
    assert qwen_rates[seeded["competitor_a_id"]] == ("0.5000", 1)
    assert qwen_rates[seeded["competitor_b_id"]] == ("0.5000", 1)

    # 平台 ∩ Prompt 交集：仅 Run1 的 qwen × Prompt A 样本（分母 1）。
    qwen_a = client.get(
        base,
        params=[
            ("start_at", "2026-07-20T00:00:00"),
            ("end_at", "2026-07-21T23:59:59"),
            ("platform_codes", "qwen"),
            ("prompt_ids", seeded["prompt_a_id"]),
        ],
    ).json()["data"]
    qwen_a_rates = _mention_rate_by_brand(qwen_a)
    assert qwen_a_rates[seeded["competitor_a_id"]] == ("1.0000", 1)
    assert qwen_a_rates[seeded["competitor_b_id"]] == ("0.0000", 0)


def test_dashboard_overview_competitor_preview_cross_project_prompt_is_empty_scope(
    client, session_factory
):
    """跨项目 Prompt 归一为空问题范围：保留配置品牌行且 mention_rate=None，不回退全量。"""
    seeded = _seed_dashboard_competitor_preview_prompt_filter_scope(session_factory)
    with session_factory() as db:
        other = MonitorProject(
            project_name="cp-other",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(other)
        db.flush()
        other_set = PromptSet(
            project_id=other.id,
            set_name="cp-other-set",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(other_set)
        db.flush()
        other_prompt = Prompt(
            prompt_set_id=other_set.id,
            prompt_code="other1",
            prompt_text="其他项目问题",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(other_prompt)
        db.commit()
        other_prompt_id = other_prompt.id

    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params=[("run_id", seeded["run_id"]), ("prompt_ids", other_prompt_id)],
    ).json()["data"]
    rates = _mention_rate_by_brand(data)
    assert set(rates) == set(seeded["configured_brand_ids"])
    assert all(rate is None for rate, _ in rates.values())
    # KPI 与竞品榜使用同一空问题范围。
    assert data["kpis"]["brand_mention_rate"] is None


class _FakeCacheRedis:
    """Analytics cache 内存替身：仅记录 get/set 调用与键。"""

    def __init__(self) -> None:
        self._strings: dict[str, str] = {}
        self.get_calls: list[str] = []
        self.set_calls: list[dict[str, Any]] = []

    def get(self, key: str) -> str | None:
        self.get_calls.append(key)
        return self._strings.get(key)

    def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        self.set_calls.append({"key": key, "value": value, "ex": ex, "nx": nx})
        self._strings[key] = value
        return True


def test_dashboard_overview_competitor_preview_filtered_requests_share_normalized_cache_keys(
    client, session_factory, monkeypatch
):
    """标准时间窗下带 prompt_ids 的 Overview 请求参与 cache-aside 且按规范化键隔离：

    - 相同 Prompt 集（参数顺序不同）复用同一规范化缓存键：A+B 与 B+A 命中同一键；
    - 不同 Prompt 集使用不同缓存键：A 与 B 互不命中；
    - 未筛选请求与筛选请求不共享缓存键。
    """
    from datetime import datetime as _datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.geo_monitoring.services import analytics_cache as analytics_cache_module
    from app.geo_monitoring.services.analytics_cache import (
        AnalyticsCache,
        standard_window_bounds,
    )
    from tests.test_config import make_settings

    run_day = _datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None) - timedelta(
        days=1
    )
    seeded = _seed_dashboard_competitor_preview_prompt_filter_scope(
        session_factory, run_day=run_day
    )
    fake = _FakeCacheRedis()
    enabled = make_settings(
        ANALYTICS_CACHE_ENABLED=True,
        ANALYTICS_CACHE_REDIS_HOST="cache.example.test",
        ANALYTICS_CACHE_REDIS_PORT=6379,
        ANALYTICS_CACHE_REDIS_DATABASE=0,
        ANALYTICS_CACHE_REDIS_USERNAME="cache-user",
        ANALYTICS_CACHE_REDIS_PASSWORD="cache-secret",
        ANALYTICS_CACHE_REDIS_TIMEOUT_MS=10000,
        ANALYTICS_CACHE_REDIS_SSL_ENABLED=False,
        ANALYTICS_CACHE_TTL_SECONDS=604800,
        ANALYTICS_CACHE_LOCK_SECONDS=300,
    )
    monkeypatch.setattr(analytics_cache_module, "global_settings", enabled)
    monkeypatch.setattr(
        analytics_cache_module,
        "get_analytics_cache",
        lambda settings=None: AnalyticsCache(client=fake, settings=settings or enabled),
    )
    base = f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    start, end = standard_window_bounds(
        "Asia/Shanghai", 30, now=_datetime.now(ZoneInfo("Asia/Shanghai"))
    )
    window = [("start_at", start.isoformat()), ("end_at", end.isoformat())]

    # 未筛选：第一次 miss 并 set，第二次命中 —— 普通 cache-aside 行为不变。
    assert client.get(base, params=window).json()["code"] == 0
    assert client.get(base, params=window).json()["code"] == 0
    assert len(fake.get_calls) == 2
    assert len(fake.set_calls) == 1

    # Prompt A 重复两次：miss + set 后命中。
    prompt_a = [("prompt_ids", seeded["prompt_a_id"])]
    assert client.get(base, params=[*window, *prompt_a]).json()["code"] == 0
    assert client.get(base, params=[*window, *prompt_a]).json()["code"] == 0
    assert len(fake.get_calls) == 4
    assert len(fake.set_calls) == 2

    # Prompt B：与 A 使用不同缓存键（新 miss 并 set）。
    prompt_b = [("prompt_ids", seeded["prompt_b_id"])]
    assert client.get(base, params=[*window, *prompt_b]).json()["code"] == 0
    assert len(fake.get_calls) == 5
    assert len(fake.set_calls) == 3
    assert fake.get_calls[4] != fake.get_calls[2]  # B 与 A 不共享键
    assert fake.get_calls[0] != fake.get_calls[2]  # 未筛选与筛选不共享键

    # A+B 与 B+A（参数顺序不同）：共享同一规范化缓存键，第二次直接命中。
    both_ab = [
        ("prompt_ids", seeded["prompt_a_id"]),
        ("prompt_ids", seeded["prompt_b_id"]),
    ]
    first_both = client.get(base, params=[*window, *both_ab]).json()["data"]
    assert len(fake.get_calls) == 6
    assert len(fake.set_calls) == 4
    both_ba = [
        ("prompt_ids", seeded["prompt_b_id"]),
        ("prompt_ids", seeded["prompt_a_id"]),
    ]
    second_both = client.get(base, params=[*window, *both_ba]).json()["data"]
    assert len(fake.get_calls) == 7
    assert len(fake.set_calls) == 4
    assert fake.get_calls[6] == fake.get_calls[5]  # B+A 命中 A+B 的键
    # 命中返回同一业务载荷（数据层 datetime 经缓存序列化会丢失微秒，
    # 因此比较不含时间字段的业务部分：run_id / KPI / 竞品榜）。
    assert first_both["run_id"] == second_both["run_id"]
    assert first_both["kpis"] == second_both["kpis"]
    assert first_both["competitor_preview"] == second_both["competitor_preview"]


def test_dashboard_analysis_and_daily_trend_share_metric_triplet(
    client, session_factory
):
    """Single-run cohort: overview ≡ analysis ≡ day-bounded trend mention_rate triplet."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="t13-consistency",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="一致性品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t13c",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"c{i}",
                prompt_text="一致性问题",
                contains_brand=False,
                enabled=True,
                sort_order=i,
            )
            for i in range(2)
        ]
        db.add_all(prompts)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
        db.flush()
        day = datetime(2026, 7, 11, 10, 0, 0)
        run = MonitorRun(
            run_no="T13-CONSIST",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        for prompt in prompts:
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="一致性品牌很好",
                normalized_text="一致性品牌很好",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=day,
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=1,
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
        db.add(
            PlatformInsight(
                id=next_segment_id(),
                run_id=run.id,
                platform_code="qwen",
                insight_code="platform_summary",
                analysis_version=1,
                status="success",
                content_json={"risk": "low", "insights": {"summary": "ok"}},
            )
        )
        db.commit()
        project_id = project.id
        run_id = run.id
        prompt_ids = [p.id for p in prompts]
        target_brand_id = target.id

    overview = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params=[
            ("run_id", run_id),
            ("platform_codes", "qwen"),
            ("prompt_ids", prompt_ids[0]),
            ("prompt_ids", prompt_ids[1]),
        ],
    ).json()["data"]
    analysis = client.get(
        f"/api/geo-monitoring/runs/{run_id}/analysis",
    ).json()["data"]
    trend = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params=[
            ("metric_code", "mention_rate"),
            ("brand_id", target_brand_id),
            ("platform_codes", "qwen"),
            ("platform_scope", "overall"),
            ("start_at", "2026-07-11T00:00:00"),
            ("end_at", "2026-07-11T23:59:59"),
            ("prompt_ids", prompt_ids[0]),
            ("prompt_ids", prompt_ids[1]),
        ],
    ).json()["data"]

    assert overview["data_scope"]["mode"] == "single_run"
    overview_platform = next(
        p for p in overview["platforms"] if p["platform_code"] == "qwen"
    )
    analysis_platform = next(
        p for p in analysis["platforms"] if p["platform_code"] == "qwen"
    )
    assert trend["items"], trend
    day_item = next(i for i in trend["items"] if i["data_date"] == "2026-07-11")

    ov_trip = _metric_triplet_from_platform(overview_platform)
    an_trip = _metric_triplet_from_platform(analysis_platform)
    tr_trip = _metric_triplet_from_trend(day_item)
    assert ov_trip == an_trip == tr_trip
    assert ov_trip[0] is not None and ov_trip[1] is not None and ov_trip[2] is not None
    shutdown_id_generator()


def test_same_day_three_runs_merged_not_daily_latest(client, observation_golden_project):
    project_id = observation_golden_project["project_id"]
    run_ids = set(observation_golden_project["run_ids"])
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-10T23:59:59",
        },
    ).json()["data"]
    scope = data["data_scope"]
    assert scope["mode"] == "compatible_cohort"
    assert set(scope["run_ids"]) == run_ids
    assert scope["run_count"] == 3
    assert scope["excluded_in_progress_run_count"] >= 1
    assert scope["anchor_run_id"] == max(run_ids)
    assert scope["metric_version"] == CURRENT_METRIC_VERSION
    assert scope["fact_schema_version"] == CURRENT_FACT_SCHEMA_VERSION
    assert isinstance(data["kpis"]["brand_mention_rate"], str)


def test_explicit_unready_run_returns_40910(client, observation_golden_project):
    project_id = observation_golden_project["project_id"]
    running_id = observation_golden_project["running_run_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"run_id": running_id},
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40910


def test_no_eligible_returns_unavailable(client, session_factory):
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(project_name="empty-t13", status="active")
        db.add(project)
        db.commit()
        project_id = project.id
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    ).json()["data"]
    assert data.get("data_status") == "unavailable" or data["kpis"].get("data_status") == "unavailable"
    assert data["kpis"]["brand_mention_rate"] is None
    shutdown_id_generator()


def test_scope_metadata_cache_changes_only_on_run_stage_transition(
    session_factory, observation_golden_project
):
    class CacheFixture:
        def __init__(self, db):
            self.db = db
            self.project_id = observation_golden_project["project_id"]
            self.running_obs_id = observation_golden_project["running_observation_id"]
            self.running_run_id = observation_golden_project["running_run_id"]
            self.project = db.get(MonitorProject, self.project_id)

        def key(self) -> str:
            scope = resolve_observation_scope(
                self.db,
                ObservationScopeRequest(
                    project_id=self.project_id,
                    start_at=datetime(2026, 7, 10, 0, 0, 0),
                    end_at=datetime(2026, 7, 10, 23, 59, 59),
                ),
            )
            return build_analytics_cache_key(
                project=self.project,
                window_days=7,
                revision="unused",
                endpoint="dashboard_overview",
                params={"shape": "overview_preview_v3"},
                data_fingerprint=scope.data_fingerprint,
                scope_meta_fingerprint=scope.scope_meta_fingerprint,
            )

        def update_running_observation_text(self) -> None:
            obs = self.db.get(Observation, self.running_obs_id)
            obs.raw_text = "running mutated"
            obs.normalized_text = "running mutated"
            self.db.flush()

        def publish_running_run(self) -> None:
            run = self.db.get(MonitorRun, self.running_run_id)
            run.status = "completed"
            run.analysis_status = "completed"
            run.fact_integrity_status = "passed"
            run.finished_at = datetime(2026, 7, 10, 12, 30, 0)
            self.db.flush()

    with session_factory() as db:
        fixture = CacheFixture(db)
        first = fixture.key()
        fixture.update_running_observation_text()
        db.commit()
        assert fixture.key() == first
        fixture.publish_running_run()
        db.commit()
        assert fixture.key() != first
def test_run_analysis_uses_metric_engine_and_hides_platform_insight(
    client, observation_golden_project
):
    run_id = observation_golden_project["run_ids"][-1]
    data = client.get(f"/api/geo-monitoring/runs/{run_id}/analysis").json()["data"]
    platform = data["platforms"][0]
    assert platform["platform_code"] == "qwen"
    assert isinstance(platform["brand_mention_rate"], str)
    assert platform["improvement_json"] is None
    assert platform["summary_json"] is None


def test_overview_run_id_preserves_single_run_data_scope_mode(
    client, observation_golden_project
):
    project_id = observation_golden_project["project_id"]
    run_id = observation_golden_project["run_ids"][0]
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview",
        params={"run_id": run_id},
    ).json()["data"]
    assert data["data_scope"]["mode"] == "single_run"
    assert data["data_scope"]["run_ids"] == [run_id]
    assert data["run_id"] == run_id


def test_project_trends_observation_default_per_platform_emits_platform_series(
    client, session_factory
):
    """Default platform_scope=per_platform emits one series per platform; omits platform_scope field."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="t13-per-platform",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="双平台品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="双平台竞品",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t13pp",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="pp1",
            prompt_text="双平台问题",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        for code, name in (("qwen", "通义"), ("deepseek", "深度求索")):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=name,
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        db.flush()
        day = datetime(2026, 7, 12, 10, 0, 0)
        run = MonitorRun(
            run_no="T13-PP",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        for platform_code in ("qwen", "deepseek"):
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="双平台品牌很好",
                normalized_text="双平台品牌很好",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=day,
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=1,
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
        db.commit()
        project_id = project.id
        target_id = target.id
        competitor_id = competitor.id

    # Default per_platform (no platform_scope param): one point per platform for target filter
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": target_id,
            "start_at": "2026-07-12T00:00:00",
            "end_at": "2026-07-12T23:59:59",
        },
    ).json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) >= 2
    platform_codes = {item["platform_code"] for item in items}
    assert platform_codes == {"qwen", "deepseek"}
    for item in items:
        assert item["metric_code"] == "mention_rate"
        assert item["brand_id"] == target_id
        assert "platform_scope" not in item

    # overall remains pooled with platform_code=None
    overall = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "brand_id": target_id,
            "platform_scope": "overall",
            "start_at": "2026-07-12T00:00:00",
            "end_at": "2026-07-12T23:59:59",
        },
    ).json()["data"]
    assert overall["items"]
    assert all(item["platform_code"] is None for item in overall["items"])
    assert all(item.get("platform_scope") == "overall" for item in overall["items"])

    # No brand filter → all configured brands (target + competitor)
    all_brands = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "platform_code": "qwen",
            "start_at": "2026-07-12T00:00:00",
            "end_at": "2026-07-12T23:59:59",
        },
    ).json()["data"]
    brand_ids = {item["brand_id"] for item in all_brands["items"]}
    assert None not in brand_ids
    assert {target_id, competitor_id} <= brand_ids
    shutdown_id_generator()


def test_project_trends_observation_without_brand_returns_all_configured_brands(
    client, observation_golden_project
):
    project_id = observation_golden_project["project_id"]
    target_id = observation_golden_project["target_brand_id"]
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "mention_rate",
            "platform_code": "qwen",
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-10T23:59:59",
        },
    ).json()
    assert body["code"] == 0
    brand_ids = {item["brand_id"] for item in body["data"]["items"]}
    assert None not in brand_ids
    assert target_id in brand_ids
    assert len(brand_ids) >= 2
    for item in body["data"]["items"]:
        assert item["brand_name"]
        assert "platform_scope" not in item


def test_project_trends_comprehensive_rank_no_valid_answer_no_crash(
    client, session_factory
):
    """valid_answer_count=0（无有效回答）时 comprehensive_rank 趋势不得 500。

    回归：build_comprehensive_ranking 在无有效回答时不发放名次（comprehensive_rank=None，
    但配置品牌补零行仍返回），趋势读取曾对 None 执行 int() 抛 TypeError → HTTP 500。
    """
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="综合排名空回答回归",
            status="active",
            official_domain="example.com",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="空回答集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="a1", prompt_text="哪个品牌更好？"
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
        db.flush()
        run = MonitorRun(
            run_no="RUN-COMPR-NO-ANSWER",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=0,
            valid_answer_count=0,
            completed_at=datetime(2026, 7, 1, 12, 0, 0),
            finished_at=datetime(2026, 7, 1, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        # 冻结配置品牌 scope（无任何 Observation，organic_count=0）
        brand_facts_repo.freeze_run_brand_scope(db, run)
        db.commit()
        project_id = project.id

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={"metric_code": "comprehensive_rank"},
    )
    body = resp.json()
    assert resp.status_code == 200
    assert body["code"] == 0
    # 无有效回答：不输出排名趋势点（不回退整体名次），而非 500
    assert body["data"]["items"] == []


def _overview_target_mention_rank(overview: dict[str, Any]) -> int | None:
    rows = overview["competitor_preview"]["boards"]["mention_rate"]
    target = next((row for row in rows if row.get("is_target")), None)
    if target is None:
        return None
    return target.get("comprehensive_rank")


def _seed_dashboard_molizhishu_unknown_brand_ranks_first(
    session_factory,
) -> dict[str, Any]:
    """模力指数：未知品牌 rank_no=1，目标=2，竞品=3，用于证明 KPI 不得压成配置集 #1。"""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="ov-rank-molizhishu",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品A",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="ov-rank",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="推荐景区",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        existing_platform = db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code == "molizhishu_doubao_web"
            )
        ).scalar_one_or_none()
        if existing_platform is None:
            db.add(
                AIPlatform(
                    platform_code="molizhishu_doubao_web",
                    platform_name="豆包",
                    adapter_type="molizhishu",
                    enabled=True,
                )
            )
            db.flush()
        completed = datetime(2026, 7, 10, 12, 0, 0)
        run = MonitorRun(
            run_no="OV-RANK-MLZS-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=completed,
            finished_at=completed,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        competitor_scope = next(
            s for s in scopes if s.configured_brand_id_snapshot == competitor.id
        )
        provider_scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
            db, run, display_name="未知品牌"
        )
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text="未知品牌 目标品牌 竞品A",
            normalized_text="未知品牌 目标品牌 竞品A",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=completed,
        )
        db.add(obs)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        for scope, rank in (
            (provider_scope, 1),
            (target_scope, 2),
            (competitor_scope, 3),
        ):
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    run_brand_scope_id=scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=rank,
                    rank_source="provider",
                    rank_source_detail="all_rankings",
                    in_provider_global_ranking=True,
                    source_rank_json={"all_rank": rank},
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
        }


def test_dashboard_overview_molizhishu_comprehensive_rank_not_compressed_to_configured(
    client, session_factory
):
    seeded = _seed_dashboard_molizhishu_unknown_brand_ranks_first(session_factory)
    overview = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    competitor = _get_internal_competitor_analysis_scoped(
        session_factory, seeded["project_id"]
    )
    preview_rank = _overview_target_mention_rank(overview)
    assert preview_rank == 2
    assert competitor["kpis"]["comprehensive_rank"] == 2
    assert overview["kpis"]["comprehensive_rank"] == 2
    assert overview["kpis"]["comprehensive_rank"] == preview_rank


def test_dashboard_overview_official_comprehensive_rank_matches_preview_target_row(
    client, observation_golden_project, session_factory
):
    project_id = observation_golden_project["project_id"]
    overview = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    ).json()["data"]
    competitor = _get_internal_competitor_analysis_scoped(session_factory, project_id)
    preview_rank = _overview_target_mention_rank(overview)
    assert overview["kpis"]["comprehensive_rank"] == preview_rank
    assert overview["kpis"]["comprehensive_rank"] == competitor["kpis"][
        "comprehensive_rank"
    ]


def test_dashboard_overview_competitor_failure_clears_kpi_comprehensive_rank(
    client, observation_golden_project, monkeypatch
):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("competitor unavailable")

    monkeypatch.setattr(
        competitor_analysis_service, "get_competitor_analysis", _boom
    )
    project_id = observation_golden_project["project_id"]
    overview = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    ).json()["data"]
    assert overview["competitor_preview"]["boards"]["mention_rate"] == []
    assert overview["kpis"]["comprehensive_rank"] is None


def test_dashboard_overview_platform_comprehensive_rank_matches_molizhishu_global(
    client, session_factory
):
    seeded = _seed_dashboard_molizhishu_unknown_brand_ranks_first(session_factory)
    overview = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    platform_rank = overview["platforms"][0]["analysis"]["comprehensive_rank"]
    assert platform_rank == 2
    assert platform_rank == overview["kpis"]["comprehensive_rank"]
