"""Task P0-5：竞品分析页面级接口测试。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.agents.llm import UnconfiguredAgentLLMClient
from app.geo_monitoring.schemas import CompetitorAnalysisOut
from app.geo_monitoring.services.analysis import PlatformAnalysis, run_analysis
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run
from tests.geo_monitoring.agents.test_analysis_llm_degradation import ThrowingLLMClient


def _seed_run_without_analysis(db) -> dict[str, Any]:
    project = MonitorProject(
        project_name="竞品空数据测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="竞品集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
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
        run_no="RUN-COMP-EMPTY",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key=f"comp-empty-{run.id}",
        status="success",
        completed_at=now,
        finished_at=now,
    )
    db.add(task)
    db.flush()

    answer = Answer(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=prompt.id,
        raw_text="qwen 推荐目标品牌。",
        normalized_text="qwen 推荐目标品牌。",
        model_name="qwen-model",
        collected_at=now,
    )
    db.add(answer)
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "collected_at": now}


@pytest.fixture
def analyzed_competitor_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


def test_competitor_analysis_has_boards_when_llm_degraded(session_factory, client):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=ThrowingLLMClient())

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_analysis_data"] is True
    assert data["boards"]["mention_rate"]
    assert data["kpis"]["mention_rate"] is not None


def test_competitor_analysis_has_boards_when_agent_llm_unconfigured(
    session_factory, client
):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    llm = UnconfiguredAgentLLMClient(
        missing_fields=("AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL")
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_analysis_data"] is True
    assert data["boards"]["mention_rate"]


def test_competitor_analysis_empty_when_no_analysis_data(client, session_factory):
    with session_factory() as db:
        seeded = _seed_run_without_analysis(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["has_analysis_data"] is False
    assert data["boards"]["mention_rate"] == []
    assert data["boards"]["average_rank"] == []
    assert data["boards"]["mention_count"] == []
    assert data["kpis"]["mention_rate"] is None
    assert "trends" not in data


def test_competitor_analysis_empty_when_unanalyzed_run_with_time_filter(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_run_without_analysis(db)
        collected_at = seeded["collected_at"]

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis",
        params={
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_analysis_data"] is False
    assert data["boards"]["mention_rate"] == []


def test_competitor_analysis_target_in_kpi_and_boards_when_analyzed(
    client, analyzed_competitor_run
):
    project_id = analyzed_competitor_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_analysis_data"] is True
    assert data["target_brand"]["brand_name"] == "目标品牌"
    assert data["kpis"]["mention_rate"] is not None
    assert data["kpis"]["mention_count"] >= 1

    for board_name in ("mention_rate", "average_rank", "mention_count"):
        board = data["boards"][board_name]
        assert board, f"{board_name} board should not be empty"
        target_rows = [row for row in board if row["is_target"]]
        assert len(target_rows) == 1
        assert target_rows[0]["brand_name"] == "目标品牌"


def test_competitor_analysis_excludes_candidate_brand_from_boards(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        candidate = Brand(
            project_id=seeded["project_id"],
            brand_name="候选品牌",
            brand_type="candidate",
            status="active",
        )
        db.add(candidate)
        db.commit()
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        candidate_id = candidate.id

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    with session_factory() as db:
        row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
        summary = copy.deepcopy(row.summary_json or {})
        metrics = summary.setdefault("metrics", {})
        metrics["brand_metrics"] = list(metrics.get("brand_metrics") or []) + [
            {
                "brand_id": candidate_id,
                "brand_name": "候选品牌",
                "brand_category": "candidate",
                "mention_count": 99,
                "mention_conversation_count": 9,
                "mention_rate": {
                    "numerator": 9,
                    "denominator": 10,
                    "rate": "0.9000",
                },
                "mention_rate_percent": "90.0000",
                "average_mention_rank": "1.0",
                "share_of_voice": "0.9000",
                "positive_neutral_sentiment_percent": "100.0000",
                "brand_score": "100.0000",
                "include_in_avg_rank_display": True,
            }
        ]
        row.summary_json = summary
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    brand_ids = {
        row["brand_id"]
        for board in body["data"]["boards"].values()
        for row in board
    }
    assert candidate_id not in brand_ids


def test_competitor_analysis_mixed_platform_snapshot_fallback(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == seeded["project_id"],
                Brand.brand_type == "competitor",
            )
        ).scalar_one()
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    with session_factory() as db:
        deepseek_row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "deepseek",
            )
        ).scalar_one()
        summary = copy.deepcopy(deepseek_row.summary_json or {})
        metrics = summary.get("metrics") or {}
        metrics = dict(metrics)
        metrics.pop("brand_metrics", None)
        summary["metrics"] = metrics
        deepseek_row.summary_json = summary
        deepseek_row.top_competitors = [
            {
                "brand_id": competitor_id,
                "brand_name": "竞品B",
                "mention_answer_count": 1,
                "visibility_rate": "1.0000",
            }
        ]
        deepseek_row.brand_mention_count = 0
        deepseek_row.valid_answer_count = 1
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_analysis_data"] is True
    competitor_rows = [
        row
        for board in data["boards"].values()
        for row in board
        if row["brand_id"] == competitor_id
    ]
    assert competitor_rows
    assert any(row["mention_count"] >= 1 for row in competitor_rows)


def test_competitor_analysis_brand_scope_validation(client, analyzed_competitor_run):
    project_id = analyzed_competitor_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={"brand_scope": "invalid"},
    )
    body = response.json()
    assert body["code"] == 422


def test_competitor_analysis_top1_rate_follows_time_filter(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    early = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    late = datetime(2026, 6, 2, 10, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id,
                Brand.brand_type == "competitor",
            )
        ).scalar_one()
        answers = list(db.execute(select(Answer)).scalars().all())
        for answer in answers:
            if answer.platform_code == "qwen":
                answer.collected_at = early
                target_result = (
                    db.query(AnswerBrandResult)
                    .filter(
                        AnswerBrandResult.answer_id == answer.id,
                        AnswerBrandResult.brand_id == target_id,
                    )
                    .one()
                )
                target_result.first_position = 10
                competitor_result = (
                    db.query(AnswerBrandResult)
                    .filter(
                        AnswerBrandResult.answer_id == answer.id,
                        AnswerBrandResult.brand_id == competitor_id,
                    )
                    .one()
                )
                competitor_result.first_position = 30
            else:
                answer.collected_at = late
                target_result = (
                    db.query(AnswerBrandResult)
                    .filter(
                        AnswerBrandResult.answer_id == answer.id,
                        AnswerBrandResult.brand_id == target_id,
                    )
                    .one()
                )
                target_result.first_position = 30
                competitor_result = (
                    db.query(AnswerBrandResult)
                    .filter(
                        AnswerBrandResult.answer_id == answer.id,
                        AnswerBrandResult.brand_id == competitor_id,
                    )
                    .one()
                )
                competitor_result.first_position = 10
        db.commit()

    snapshot_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis"
    )
    assert snapshot_response.json()["data"]["kpis"]["top1_rate"] == "1.0000"

    early_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={
            "start_at": early.isoformat(),
            "end_at": early.isoformat(),
        },
    )
    assert early_response.json()["data"]["kpis"]["top1_rate"] == "1.0000"

    late_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={
            "start_at": late.isoformat(),
            "end_at": late.isoformat(),
        },
    )
    assert late_response.json()["data"]["kpis"]["top1_rate"] == "0.0000"

    both_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={
            "start_at": early.isoformat(),
            "end_at": late.isoformat(),
        },
    )
    assert both_response.json()["data"]["kpis"]["top1_rate"] == "0.5000"


def test_competitor_analysis_top1_rate_uses_relative_rank_not_char_position(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == seeded["project_id"],
                Brand.brand_type == "competitor",
            )
        ).scalar_one()
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    collected_at = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        answer = db.execute(select(Answer).limit(1)).scalar_one()
        answer.collected_at = collected_at
        target_result = (
            db.query(AnswerBrandResult)
            .filter(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == target_id,
            )
            .one()
        )
        target_result.first_position = 10
        competitor_result = (
            db.query(AnswerBrandResult)
            .filter(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == competitor_id,
            )
            .one()
        )
        competitor_result.first_position = 30
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={
            "start_at": collected_at.isoformat(),
            "end_at": collected_at.isoformat(),
        },
    )
    assert response.json()["data"]["kpis"]["top1_rate"] == "1.0000"


def test_competitor_analysis_rejects_start_after_end(client, analyzed_competitor_run):
    project_id = analyzed_competitor_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={
            "start_at": "2099-01-02T00:00:00+00:00",
            "end_at": "2099-01-01T00:00:00+00:00",
        },
    )
    body = response.json()
    assert body["code"] == 422


def test_competitor_analysis_brand_scope_top5_and_all(client, analyzed_competitor_run):
    project_id = analyzed_competitor_run["project_id"]
    top5_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={"brand_scope": "top5"},
    )
    all_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={"brand_scope": "all"},
    )
    assert top5_response.json()["code"] == 0
    assert all_response.json()["code"] == 0
    assert top5_response.json()["data"]["brand_scope"] == "top5"
    assert all_response.json()["data"]["brand_scope"] == "all"


def test_competitor_analysis_platform_codes_filter(client, analyzed_competitor_run):
    project_id = analyzed_competitor_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/competitor-analysis",
        params={"platform_codes": ["qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["has_analysis_data"] is True


def test_competitor_analysis_run_id_belongs_to_other_project(client, session_factory):
    with session_factory() as db:
        seeded_a = _seed_run_without_analysis(db)
        project_b = MonitorProject(
            project_name="其他项目",
            status="active",
            official_domain="other.com",
        )
        db.add(project_b)
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_b.id}/competitor-analysis",
        params={"run_id": seeded_a["run_id"]},
    )
    body = response.json()
    assert body["code"] == 40400


def test_competitor_analysis_mention_count_from_brand_results(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        target_id = seeded["target_brand_id"]
        answer = db.execute(select(Answer).limit(1)).scalar_one()
        brand_result = (
            db.query(AnswerBrandResult)
            .filter(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == target_id,
            )
            .one()
        )
        brand_result.mention_count = 5
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["kpis"]["mention_count"] >= 5


# ---------------------------------------------------------------------------
# average_rank 榜单契约：仅目标品牌 + 当前项目竞品，按平均排名升序、空值居后，
# 排除无关/未配置品牌；以及移除 data.trends 字段。
# ---------------------------------------------------------------------------


def _brand_metric(
    brand_id: int,
    name: str,
    *,
    category: str,
    rank: str | None,
    mention_count: int = 1,
    conversation_count: int = 1,
) -> dict[str, Any]:
    return {
        "brand_id": brand_id,
        "brand_name": name,
        "brand_category": category,
        "mention_count": mention_count,
        "mention_conversation_count": conversation_count,
        "mention_rate": {"numerator": 1, "denominator": 1, "rate": "1.0000"},
        "average_mention_rank": rank,
    }


def _seed_board_run(
    session_factory,
    *,
    brands: list[dict[str, Any]],
    collection_source: str = "official",
    platform_code: str = "qwen",
) -> dict[str, Any]:
    """直接落库 PlatformAnalysis.summary_json.brand_metrics，绕开 LLM 分析。"""
    with session_factory() as db:
        project = MonitorProject(
            project_name="竞品榜单测试",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.flush()

        brand_ids: dict[str, int] = {}
        for spec in brands:
            brand = Brand(
                project_id=project.id,
                brand_name=spec["name"],
                brand_type=spec["type"],
                status="active",
            )
            db.add(brand)
            db.flush()
            brand_ids[spec["name"]] = brand.id

        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"{platform_code}-model",
                enabled=True,
            )
        )
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="哪个品牌更好？",
        )
        db.add(prompt)
        db.flush()

        run = MonitorRun(
            run_no="RUN-BOARD",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source=collection_source,
            platform_codes=[platform_code],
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

        brand_metrics = [
            _brand_metric(
                brand_ids[spec["name"]],
                spec["name"],
                category=spec["type"],
                rank=spec.get("rank"),
            )
            for spec in brands
        ]
        db.add(
            PlatformAnalysis(
                run_id=run.id,
                platform_code=platform_code,
                valid_answer_count=1,
                summary_json={"metrics": {"brand_metrics": brand_metrics}},
            )
        )
        db.commit()
        return {"project_id": project.id, "run_id": run.id, "brand_ids": brand_ids}


def _seed_molizhishu_competitor_run(session_factory) -> dict[str, Any]:
    """模力指数运行：目标/竞品已配置，allRankings 含一条未知品牌。"""
    with session_factory() as db:
        project = MonitorProject(project_name="模力指数竞品榜单", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        competitor = Brand(
            project_id=project.id, brand_name="竞品A", brand_type="competitor", status="active"
        )
        db.add_all([target, competitor])
        db.flush()
        db.add(
            AIPlatform(
                platform_code="molizhishu_doubao_web",
                platform_name="豆包",
                model_name="molizhishu:doubao",
                adapter_type="molizhishu",
                extra_config={"molizhishu_platform": "doubao"},
                enabled=True,
            )
        )
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="哪个品牌更好？"
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-BOARD-MZ",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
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
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-BOARD-MZ",
            status="success",
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
        )
        db.add(answer)
        db.flush()
        # allRankings：目标(1)、已配置竞品(2)、未知品牌(3)
        db.add_all(
            [
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=target.id,
                    provider_brand_name="目标品牌",
                    normalized_brand_name="目标品牌",
                    is_target=True,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=1,
                    effective_rank=1,
                    effective_rank_source="all_rankings",
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=competitor.id,
                    provider_brand_name="竞品A",
                    normalized_brand_name="竞品a",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=True,
                    all_rank=2,
                    effective_rank=2,
                    effective_rank_source="all_rankings",
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=None,
                    provider_brand_name="未知品牌",
                    normalized_brand_name="未知品牌",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=3,
                    effective_rank=3,
                    effective_rank_source="all_rankings",
                ),
            ]
        )
        # 快照口径品牌指标：目标 + 竞品均命中，确保进入榜单聚合
        db.add(
            PlatformAnalysis(
                run_id=run.id,
                platform_code="molizhishu_doubao_web",
                valid_answer_count=1,
                summary_json={
                    "metrics": {
                        "brand_metrics": [
                            _brand_metric(
                                target.id, "目标品牌", category="target", rank="1.0"
                            ),
                            _brand_metric(
                                competitor.id, "竞品A", category="competitor", rank="2.0"
                            ),
                        ]
                    }
                },
            )
        )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def test_competitor_analysis_average_rank_excludes_irrelevant_brands(
    client, session_factory
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "5.0"},
            {"name": "竞品A", "type": "competitor", "rank": "2.0"},
            {"name": "竞品B", "type": "competitor", "rank": None},
            {"name": "候选品牌", "type": "candidate", "rank": "1.0"},
        ],
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    assert response.json()["code"] == 0
    board = response.json()["data"]["boards"]["average_rank"]
    names = {row["brand_name"] for row in board}
    assert names == {"目标品牌", "竞品A", "竞品B"}
    assert "候选品牌" not in names


def test_competitor_analysis_average_rank_sorted_ascending_nulls_last(
    client, session_factory
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "5.0"},
            {"name": "竞品A", "type": "competitor", "rank": "2.0"},
            {"name": "竞品B", "type": "competitor", "rank": None},
        ],
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    assert response.json()["code"] == 0
    board = response.json()["data"]["boards"]["average_rank"]
    names_ranks = [(row["brand_name"], row["average_rank"]) for row in board]
    assert names_ranks == [("竞品A", "2.0"), ("目标品牌", "5.0"), ("竞品B", None)]


def test_competitor_analysis_average_rank_excludes_unknown_brands_molizhishu(
    client, session_factory
):
    seeded = _seed_molizhishu_competitor_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    assert response.json()["code"] == 0
    board = response.json()["data"]["boards"]["average_rank"]
    names = {row["brand_name"] for row in board}
    assert "未知品牌" not in names
    assert names == {"目标品牌", "竞品A"}
    ranks = [row["average_rank"] for row in board]
    assert ranks == ["1.0", "2.0"]


def test_competitor_analysis_average_rank_has_no_duplicate_brands(
    client, session_factory
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "3.0"},
            {"name": "竞品A", "type": "competitor", "rank": "1.0"},
            {"name": "竞品B", "type": "competitor", "rank": "2.0"},
        ],
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    assert response.json()["code"] == 0
    board = response.json()["data"]["boards"]["average_rank"]
    brand_ids = [row["brand_id"] for row in board]
    assert len(brand_ids) == len(set(brand_ids))


def test_competitor_analysis_omits_trends_field(client, session_factory):
    seeded = _seed_board_run(
        session_factory,
        brands=[{"name": "目标品牌", "type": "target", "rank": "1.0"}],
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    data = response.json()["data"]
    assert "trends" not in data
    # 其余主要响应字段与统一响应结构保持不变
    assert response.json()["code"] == 0
    assert response.json()["message"] == "success"
    for field in (
        "run_id",
        "brand_scope",
        "target_brand",
        "has_analysis_data",
        "kpis",
        "boards",
    ):
        assert field in data
    for board_name in ("mention_rate", "average_rank", "mention_count"):
        assert board_name in data["boards"]


def test_competitor_analysis_empty_payload_omits_trends_field(client, session_factory):
    with session_factory() as db:
        seeded = _seed_run_without_analysis(db)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    )
    data = response.json()["data"]
    assert "trends" not in data
    assert data["has_analysis_data"] is False


def test_competitor_analysis_schema_has_no_trends_field():
    assert "trends" not in CompetitorAnalysisOut.model_fields


def test_competitor_analysis_v1_prefix_matches_v0(client, session_factory):
    seeded = _seed_molizhishu_competitor_run(session_factory)
    v0 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    ).json()["data"]
    v1 = client.get(
        f"/api/v1/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    ).json()["data"]
    assert "trends" not in v0
    assert "trends" not in v1
    assert v0["boards"]["average_rank"] == v1["boards"]["average_rank"]
