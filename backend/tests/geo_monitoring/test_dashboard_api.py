"""分析查询与看板 API 测试。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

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


def test_analyze_rejects_missing_run(client):
    response = client.post("/api/geo-monitoring/runs/999999/analyze")
    assert response.json()["code"] == 40400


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
