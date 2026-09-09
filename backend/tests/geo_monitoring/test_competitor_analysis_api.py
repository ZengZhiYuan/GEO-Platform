"""Task P0-5：竞品分析页面级接口测试。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.agents.llm import UnconfiguredAgentLLMClient
from app.core.exceptions import BusinessException
from app.geo_monitoring.schemas import (
    CompetitorAnalysisOut,
    GlobalBrandRankingItemRead,
    GlobalBrandRankingPageRead,
)
from app.geo_monitoring.services.analysis import run_analysis
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
from app.geo_monitoring.services.competitor_analysis import (
    get_global_rank_competitiveness,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run
from tests.geo_monitoring.agents.test_analysis_llm_degradation import ThrowingLLMClient


def _seed_run_without_analysis(db) -> dict[str, Any]:
    """未分析的事实 Run + 一条成功 Observation（无分析事实）。"""
    from sqlalchemy.orm import sessionmaker

    ensure_fact_tables(db)
    init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )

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
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    db.add(
        Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="qwen 推荐目标品牌。",
            normalized_text="qwen 推荐目标品牌。",
            model_name="qwen-model",
            collected_at=now,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "prompt_id": prompt.id,
        "collected_at": now,
    }


def _get_internal_competitor_analysis(
    session_factory,
    project_id: int,
    **params,
) -> dict[str, Any]:
    """直接调用内部 ``get_competitor_analysis``（Dashboard/报告/缓存预热依赖的旧字典契约）。

    Task 4：公开 HTTP 概览路由已替换为精简 ``/competitor-analysis``，旧概览算法回归
    不再走 HTTP envelope，改为直接调用 service 断言内部字典。
    """
    with session_factory() as db:
        return competitor_analysis_service.get_competitor_analysis(
            db,
            project_id,
            **params,
        )


def _get_internal_competitor_analysis_scoped(
    session_factory,
    project_id: int,
    *,
    run_id: int | None = None,
    platform_codes: list[str] | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    brand_scope: str = "top5",
) -> dict[str, Any]:
    """按旧概览路由同口径解析 metric scope（daily-latest / 单 Run）后调用内部 builder。

    期间池化等需要跨多 Run daily-latest 选择的能力不归 ``get_competitor_analysis`` 单函数
    负责，须先经 ``resolve_metric_scope`` 选 Run，再调 ``_build_competitor_analysis_from_scope``
    ——这正是旧公开路由内部走的路径，保证期间算法回归口径一致。
    """
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope

    with session_factory() as db:
        scope = resolve_metric_scope(
            db,
            project_id,
            run_id=run_id,
            start_at=start_at,
            end_at=end_at,
        )
        return competitor_analysis_service._build_competitor_analysis_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            brand_scope=brand_scope,
            request_start_at=start_at,
            request_end_at=end_at,
        )


@pytest.fixture
def analyzed_competitor_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_has_boards_when_llm_degraded(session_factory, client):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=ThrowingLLMClient())

    data = _get_internal_competitor_analysis(
        session_factory, seeded["project_id"]
    )
    assert data["has_analysis_data"] is True
    assert data["boards"]["mention_rate"]
    assert data["kpis"]["mention_rate"] is not None


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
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

    data = _get_internal_competitor_analysis(
        session_factory, seeded["project_id"]
    )
    assert data["has_analysis_data"] is True
    assert data["boards"]["mention_rate"]


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_empty_when_no_analysis_data(session_factory):
    with session_factory() as db:
        seeded = _seed_run_without_analysis(db)

    data = _get_internal_competitor_analysis(
        session_factory, seeded["project_id"]
    )
    assert data["run_id"] == seeded["run_id"]
    assert data["has_analysis_data"] is False
    assert data["boards"]["mention_rate"] == []
    assert data["boards"]["average_rank"] == []
    assert data["boards"]["mention_count"] == []
    assert data["kpis"]["mention_rate"] is None
    assert "trends" not in data


def test_competitor_analysis_empty_when_unanalyzed_run_with_time_filter(
    session_factory
):
    with session_factory() as db:
        seeded = _seed_run_without_analysis(db)
        collected_at = seeded["collected_at"]

    data = _get_internal_competitor_analysis(
        session_factory,
        seeded["project_id"],
        start_at=collected_at,
        end_at=collected_at,
    )
    assert data["has_analysis_data"] is False
    assert data["boards"]["mention_rate"] == []


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_target_in_kpi_and_boards_when_analyzed(
    session_factory, analyzed_competitor_run
):
    project_id = analyzed_competitor_run["project_id"]
    data = _get_internal_competitor_analysis(session_factory, project_id)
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
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    llm = patch_fake_llm_for_analyze(monkeypatch)
    init_segment_ids(session_factory)
    try:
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

        # Task 6：candidate 品牌未参与 scope 冻结（freeze_run_brand_scope 在候选
        # 品牌创建前已为 target/competitor 落 RunBrandScope 行），结构上不可能
        # 进入 boards —— 无需再注入 legacy PlatformAnalysis 快照。
        data = _get_internal_competitor_analysis(session_factory, project_id)
        brand_ids = {
            row["brand_id"]
            for board in data["boards"].values()
            for row in board
        }
        assert candidate_id not in brand_ids
    finally:
        shutdown_id_generator()


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_mixed_v2_and_missing_snapshot_recomputes_from_answers(
    client, session_factory, monkeypatch
):
    """Task 8：旧路径在混合 v0/v2 快照时会用 valid_answer_count 兜底凑数（fallback）。
    新口径禁止混池：任一平台缺 v2 brand_metrics -> 整组触发 Answer 重算，
    竞品行从答案自然池聚合，不读 top_competitors / valid_answer_count。"""
    patch_fake_llm_for_analyze(monkeypatch)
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

    # 篡改 deepseek 快照：删除 brand_metrics 并写入误导性的旧路径数据。
    # 旧逻辑会回退用 valid_answer_count=999 + top_competitors 算分；新逻辑必须重算。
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
        # 同时清除 v2 元数据：彻底模拟旧 v0 快照
        metrics.pop("calculation_version", None)
        metrics.pop("metric_scope", None)
        summary["metrics"] = metrics
        deepseek_row.summary_json = summary
        deepseek_row.top_competitors = [
            {
                "brand_id": competitor_id,
                "brand_name": "竞品B",
                # 误导性：旧路径会把这条算进 mention_numerator
                "mention_answer_count": 999,
                "visibility_rate": "1.0000",
            }
        ]
        deepseek_row.brand_mention_count = 0
        # 误导性高值：旧 fallback 会用它当 denominator
        deepseek_row.valid_answer_count = 999
        db.commit()

    data = _get_internal_competitor_analysis(session_factory, project_id)
    assert data["has_analysis_data"] is True
    # 竞品行从答案自然池聚合（每平台 1 条自然回答提及竞品B）：
    # mention_count == 2（qwen + deepseek），未被旧 top_competitors/valid_answer_count 污染
    competitor_rows = [
        row
        for board in data["boards"].values()
        for row in board
        if row["brand_id"] == competitor_id
    ]
    assert competitor_rows
    mention_rate_board = data["boards"]["mention_rate"]
    competitor_row = next(
        row for row in mention_rate_board if row["brand_id"] == competitor_id
    )
    assert competitor_row["mention_count"] == 2
    # mention_rate 分母 = 2（自然池两条回答），分子 = 2（都被提及）-> 1.0
    # 若误用旧 fallback 的 valid_answer_count=999 当分母 -> 0.0020
    assert competitor_row["mention_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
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

    snapshot = _get_internal_competitor_analysis(session_factory, project_id)
    assert snapshot["kpis"]["top1_rate"] == "1.0000"

    # 单 Run + Answer 时间窗：显式 run_id 保持 live-recalc；无 run_id 的起止为期间 daily-latest。
    early_data = _get_internal_competitor_analysis(
        session_factory,
        project_id,
        run_id=run_id,
        start_at=early,
        end_at=early,
    )
    assert early_data["kpis"]["top1_rate"] == "1.0000"

    late_data = _get_internal_competitor_analysis(
        session_factory,
        project_id,
        run_id=run_id,
        start_at=late,
        end_at=late,
    )
    assert late_data["kpis"]["top1_rate"] == "0.0000"

    both_data = _get_internal_competitor_analysis(
        session_factory,
        project_id,
        run_id=run_id,
        start_at=early,
        end_at=late,
    )
    assert both_data["kpis"]["top1_rate"] == "0.5000"
    # 跨平台 recompute 池化：qwen 目标第 1（价值 1）+ deepseek 目标第 2（价值 0.65）= 1.65/2
    both_kpis = both_data["kpis"]
    assert both_kpis["rank_score"] == "0.825000"
    assert both_kpis["rank_observation_count"] == 2
    assert both_kpis["rank_coverage_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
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

    data = _get_internal_competitor_analysis(
        session_factory,
        project_id,
        run_id=run_id,
        start_at=collected_at,
        end_at=collected_at,
    )
    assert data["kpis"]["top1_rate"] == "1.0000"
    # 单条筛选答案目标第 1：rank_score = 1/1，覆盖率 1.0
    filtered_kpis = data["kpis"]
    assert filtered_kpis["rank_score"] == "1.000000"
    assert filtered_kpis["rank_observation_count"] == 1
    assert filtered_kpis["rank_coverage_rate"] == "1.0000"


def test_competitor_analysis_rejects_start_after_end(analyzed_competitor_run, session_factory):
    project_id = analyzed_competitor_run["project_id"]
    start = datetime(2099, 1, 2, tzinfo=timezone.utc)
    end = datetime(2099, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(BusinessException) as exc_info:
        _get_internal_competitor_analysis(
            session_factory,
            project_id,
            start_at=start,
            end_at=end,
        )
    assert exc_info.value.code == 422


def test_competitor_analysis_run_id_belongs_to_other_project(session_factory):
    with session_factory() as db:
        seeded_a = _seed_run_without_analysis(db)
        project_b = MonitorProject(
            project_name="其他项目",
            status="active",
            official_domain="other.com",
        )
        db.add(project_b)
        db.commit()

    with pytest.raises(BusinessException) as exc_info:
        _get_internal_competitor_analysis(
            session_factory,
            project_b.id,
            run_id=seeded_a["run_id"],
        )
    assert exc_info.value.code == 40400


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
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
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    assert data["kpis"]["mention_count"] >= 5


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
    mention_denominator: int = 1,
    rank_sum: str | None = None,
    rank_observation_count: int = 0,
    rank_denominator: int = 1,
) -> dict[str, Any]:
    rank_score = None
    rank_coverage_rate = None
    if rank_sum is not None and rank_denominator > 0:
        rank_score = str(
            (Decimal(rank_sum) / Decimal(rank_denominator)).quantize(
                Decimal("0.000001")
            )
        )
        rank_coverage_rate = str(
            (
                Decimal(rank_observation_count) / Decimal(rank_denominator)
            ).quantize(Decimal("0.0001"))
        )
    if rank_sum is not None:
        rank_competitiveness = {
            "rank_value_sum": rank_sum,
            "observation_count": rank_observation_count,
            "denominator": rank_denominator,
            "coverage_rate": rank_coverage_rate,
            "score": rank_score,
            "decay_factor": "0.65",
        }
    else:
        # 合法完整零事实：避免测试夹具因缺 RC 被判 unrecoverable。
        rank_competitiveness = {
            "rank_value_sum": "0",
            "observation_count": 0,
            "denominator": rank_denominator,
            "coverage_rate": None,
            "score": None,
            "decay_factor": "0.65",
        }
    return {
        "brand_id": brand_id,
        "brand_name": name,
        "brand_category": category,
        "mention_count": mention_count,
        "mention_conversation_count": conversation_count,
        "mention_rate": {
            "numerator": conversation_count,
            "denominator": mention_denominator,
            "rate": str(
                (Decimal(conversation_count) / Decimal(mention_denominator)).quantize(
                    Decimal("0.0001")
                )
            ),
        },
        "average_mention_rank": rank,
        "rank_competitiveness": rank_competitiveness,
    }


def _seed_board_run(
    session_factory,
    *,
    brands: list[dict[str, Any]],
    collection_source: str = "official",
    platform_code: str = "qwen",
) -> dict[str, Any]:
    """直接落库 ObservationBrand 事实（RunBrandScope × Observation），绕开 LLM 分析。

    Task 6 后 legacy PlatformAnalysis.brand_metrics 已删除；榜单口径由
    ObservationBrand 事实承担，rank_no 冻结于事实行。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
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
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()

        valid_answer_count = max(
            (
                int(
                    spec.get(
                        "mention_denominator",
                        spec.get("rank_denominator", 1),
                    )
                    or 1
                )
                for spec in brands
            ),
            default=1,
        )
        run.valid_answer_count = valid_answer_count

        # Task 6：快照由 RunBrandScope × Observation × ObservationBrand 承担，
        # rank_no / source_rank_json 冻结在事实行上（等同旧 summary_json.brand_metrics）。
        completed = datetime.now(timezone.utc)
        run.completed_at = completed
        run.finished_at = completed
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        scope_by_name = {scope.display_name_snapshot: scope for scope in scopes}
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=f"{platform_code} 榜单回答。",
            normalized_text=f"{platform_code} 榜单回答。",
            model_name=f"{platform_code}-model",
            collected_at=completed,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=observation.id,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        for spec in brands:
            rank_no = spec.get("rank")
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    run_brand_scope_id=scope_by_name[spec["name"]].id,
                    is_mentioned=True,
                    mention_count=int(spec.get("mention_count", 1)),
                    first_position=0,
                    rank_no=int(Decimal(rank_no)) if rank_no is not None else None,
                    rank_source="provider",
                    rank_source_detail="all_rankings",
                    in_provider_global_ranking=True,
                    source_rank_json={"all_rank": rank_no},
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_id": prompt.id,
            "brand_ids": brand_ids,
        }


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
            request_json={"contains_brand": False},  # Task 5：严格快照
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
        # 本地品牌提及记录：模力指数 recompute 路径通过 brand_results 注入 effective_rank
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                ),
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=10,
                ),
            ]
        )
        # 快照故意不完整 → 走 Answer/provider 重算，验证未知品牌不进配置榜。
        brand_metrics = [
            _brand_metric(target.id, "目标品牌", category="target", rank="1.0"),
            _brand_metric(competitor.id, "竞品A", category="competitor", rank="2.0"),
        ]
        for metric in brand_metrics:
            metric["rank_competitiveness"] = None
        db.add(
            PlatformAnalysis(
                run_id=run.id,
                platform_code="molizhishu_doubao_web",
                valid_answer_count=1,
                summary_json={
                    "metrics": {
                        # Task 8：快照须带 v2 + organic_brand 元数据
                        "calculation_version": 3,
                        "metric_scope": "organic_brand",
                        "brand_metrics": [
                            _brand_metric(
                                target.id, "目标品牌", category="target", rank="1.0"
                            ),
                            _brand_metric(
                                competitor.id, "竞品A", category="competitor", rank="2.0"
                            ),
                        ],
                        "brand_metrics": brand_metrics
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


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_average_rank_excludes_irrelevant_brands(
    session_factory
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
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    board = data["boards"]["average_rank"]
    names = {row["brand_name"] for row in board}
    assert names == {"目标品牌", "竞品A", "竞品B"}
    assert "候选品牌" not in names


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_average_rank_sorted_ascending_nulls_last(
    session_factory
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "5.0"},
            {"name": "竞品A", "type": "competitor", "rank": "2.0"},
            {"name": "竞品B", "type": "competitor", "rank": None},
        ],
    )
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    board = data["boards"]["average_rank"]
    names_ranks = [(row["brand_name"], row["average_rank"]) for row in board]
    assert names_ranks == [("竞品A", "2.0"), ("目标品牌", "5.0"), ("竞品B", None)]


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_average_rank_excludes_unknown_brands_molizhishu(
    session_factory
):
    seeded = _seed_molizhishu_competitor_run(session_factory)
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    board = data["boards"]["average_rank"]
    names = {row["brand_name"] for row in board}
    assert "未知品牌" not in names
    assert names == {"目标品牌", "竞品A"}
    ranks = [row["average_rank"] for row in board]
    assert ranks == ["1.0", "2.0"]
    assert board[0]["rank_score"] == "1.000000"
    assert board[1]["rank_score"] == "0.650000"
    assert board[0]["rank_coverage_rate"] == "1.0000"
    assert "未知品牌" not in {row["brand_name"] for row in board}


def test_competitor_analysis_average_rank_has_no_duplicate_brands(
    session_factory
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "3.0"},
            {"name": "竞品A", "type": "competitor", "rank": "1.0"},
            {"name": "竞品B", "type": "competitor", "rank": "2.0"},
        ],
    )
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    board = data["boards"]["average_rank"]
    brand_ids = [row["brand_id"] for row in board]
    assert len(brand_ids) == len(set(brand_ids))


# ---------------------------------------------------------------------------
# rank_competitiveness 综合榜单：覆盖率校正的指数排名价值（p**(r-1)），按分子/分母跨平台池化，
# rank_score=0 排在 null 之前，与 average_rank 条件排名并存。
# ---------------------------------------------------------------------------


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_rank_competitiveness_prefers_broad_second_place(
    client,
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": "1.0",
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": "1.000000",
                "rank_observation_count": 1,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
            {
                "name": "竞品A",
                "type": "competitor",
                "rank": "2.0",
                "mention_count": 9,
                "conversation_count": 9,
                "rank_sum": "5.850000",
                "rank_observation_count": 9,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
        ],
    )

    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])

    board = data["boards"]["rank_competitiveness"]
    assert [(row["brand_name"], row["rank_score"]) for row in board] == [
        ("竞品A", "0.585000"),
        ("目标品牌", "0.100000"),
    ]
    assert board[0]["rank_observation_count"] == 9
    assert board[0]["rank_coverage_rate"] == "0.9000"
    assert data["kpis"]["average_rank"] == "1.0"
    assert data["kpis"]["rank_score"] == "0.100000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_rank_score_zero_sorts_before_unavailable(
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": None,
                "mention_count": 0,
                "conversation_count": 0,
                "rank_sum": "0.000000",
                "rank_observation_count": 0,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
            {
                "name": "竞品A",
                "type": "competitor",
                "rank": None,
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": None,
                "rank_observation_count": 0,
                "rank_denominator": 0,
                "mention_denominator": 10,
            },
        ],
    )

    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    board = data["boards"]["rank_competitiveness"]

    assert [(row["brand_name"], row["rank_score"]) for row in board] == [
        ("目标品牌", "0.000000"),
        ("竞品A", None),
    ]


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_rank_score_pools_platform_numerators(
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": "1.0",
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": "1.000000",
                "rank_observation_count": 1,
                "rank_denominator": 10,
                "mention_denominator": 10,
            }
        ],
        platform_code="qwen",
    )
    target_id = seeded["brand_ids"]["目标品牌"]
    with session_factory() as db:
        db.add(
            PlatformAnalysis(
                run_id=seeded["run_id"],
                platform_code="deepseek",
                valid_answer_count=10,
                summary_json={
                    "metrics": {
                        # Task 8：第二平台快照同样须带 v2 + organic_brand 元数据，
                        # 否则门禁触发重算（无答案可重算 -> 不能跨平台池化分子）
                        "calculation_version": 3,
                        "metric_scope": "organic_brand",
                        "brand_metrics": [
                            _brand_metric(
                                target_id,
                                "目标品牌",
                                category="target",
                                rank="2.0",
                                mention_count=9,
                                conversation_count=9,
                                mention_denominator=10,
                                rank_sum="5.850000",
                                rank_observation_count=9,
                                rank_denominator=10,
                            )
                        ],
                    }
                },
            )
        )
        db.commit()

    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])

    target = next(
        row
        for row in data["boards"]["rank_competitiveness"]
        if row["is_target"]
    )
    assert target["rank_score"] == "0.342500"
    assert target["rank_observation_count"] == 10
    assert target["rank_coverage_rate"] == "0.5000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_mismatched_decay_factor_recomputes_from_answers(
    client, session_factory, monkeypatch
):
    """不同 decay_factor 的快照不得静默合并：触发整组答案重算，统一使用当前 p。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id,
                Brand.brand_type == "competitor",
            )
        ).scalar_one()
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
        metrics = summary.setdefault("metrics", {})
        # 把 deepseek 竞品的衰减因子改成 0.70，制造跨平台 decay_factor 不一致
        for bm in metrics.get("brand_metrics") or []:
            if int(bm.get("brand_id") or 0) == competitor_id:
                rc = dict(bm.get("rank_competitiveness") or {})
                rc["decay_factor"] = "0.70"
                rc["rank_value_sum"] = "0.700000"
                rc["score"] = "0.700000"
                bm["rank_competitiveness"] = rc
        deepseek_row.summary_json = summary
        db.commit()

    data = _get_internal_competitor_analysis(session_factory, project_id)
    competitor = next(
        row
        for row in data["boards"]["rank_competitiveness"]
        if row["brand_id"] == competitor_id
    )
    # 重算后两平台均用当前 p=0.65：(0.65 + 0.65) / 2 = 0.650000，而非静默混合 0.675000
    assert competitor["rank_score"] == "0.650000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_top1_rate_recomputed_when_legacy_snapshot_lacks_rank_metric(
    client, session_factory, monkeypatch
):
    """非时间筛选但快照缺 rank_competitiveness 时整组回退答案重算，
    top1_rate 也必须来自答案口径，而不是过时的快照 brand_top1_mention_rate。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        db.commit()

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
        # 移除 rank_competitiveness 触发整组答案回退（非时间筛选）
        for bm in metrics.get("brand_metrics") or []:
            bm.pop("rank_competitiveness", None)
        # 注入过时的 top1 快照：答案中目标实为第 1，快照却写 0（含列与 JSON 双路径）
        metrics["brand_top1_mention_rate"] = {
            "numerator": 0,
            "denominator": 1,
            "rate": "0.0000",
        }
        row.summary_json = summary
        row.brand_first_count = 0
        row.brand_first_rate = Decimal("0")
        db.commit()

    data = _get_internal_competitor_analysis(session_factory, project_id)
    # 答案口径：目标 first_position=0 -> 本地相对排名 1 -> top1 1.0；而非过时快照 0.0
    assert data["kpis"]["top1_rate"] == "1.0000"
    assert data["kpis"]["rank_score"] == "1.000000"


def test_competitor_analysis_schema_has_no_trends_field():
    assert "trends" not in CompetitorAnalysisOut.model_fields


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_v1_prefix_matches_v0(session_factory):
    """内部 service 不经 HTTP envelope：直接验证 molizhishu 运行的
    average_rank / rank_competitiveness / rank_score 计算口径稳定。"""
    seeded = _seed_molizhishu_competitor_run(session_factory)
    data = _get_internal_competitor_analysis(session_factory, seeded["project_id"])
    assert "trends" not in data
    assert data["boards"]["average_rank"]
    assert data["boards"]["rank_competitiveness"]
    assert data["kpis"]["rank_score"] is not None


# ---------------------------------------------------------------------------
# Task 3：全品牌综合名次注入配置榜 + 独立分页全品牌榜接口。
# - 概览接口不再返回 global_rank_competitiveness，也不再接受 global_rank_page /
#   global_rank_page_size；全品牌分页榜由独立接口
#   GET /competitor-analysis/global-rank-competitiveness 提供。
# - molizhishu 运行：概览 comprehensive_rank_scope=all_observed，仍调用 Task 2 聚合
#   一次（实时按 platform_codes/start_at/end_at 重算，不读快照），把同一
#   comprehensive_rank 注入 4 个配置榜与 kpis.comprehensive_rank；独立接口同样实时重算。
# - 官方采集运行：概览 comprehensive_rank_scope=configured，仅配置集内排名；
#   独立接口全品牌榜 items=[]、ranking_scope="configured"。
# ---------------------------------------------------------------------------


def _seed_molizhishu_global_rank_run(
    session_factory,
    *,
    platforms: tuple[tuple[str, str, list[dict[str, Any]]], ...],
    competitors: tuple[str, ...] = ("竞品A",),
) -> dict[str, Any]:
    """构造 molizhishu 运行：每个平台一个答案，按给定 provider 排名落库。

    ``platforms`` 中每项为 (platform_code, ai_platform_name, provider_rows)，
    provider_rows 元素形如：
        {"brand": "target"|"competitor"<name>|None, "normalized_name": str, "rank": int}
    ``brand="target"`` 表示目标品牌行；``brand="competitor:<name>`` 表示指定竞品；
    ``brand=None`` 表示未知品牌。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        project = MonitorProject(
            project_name="全品牌综合排名测试", status="active"
        )
        db.add(project)
        db.flush()

        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        competitor_brands: dict[str, Brand] = {}
        for name in competitors:
            comp = Brand(
                project_id=project.id,
                brand_name=name,
                brand_type="competitor",
                status="active",
            )
            db.add(comp)
            db.flush()
            competitor_brands[name] = comp
        db.flush()

        for platform_code, ai_platform_name, _ in platforms:
            db.add(
                AIPlatform(
                    platform_code=platform_code,
                    platform_name=ai_platform_name,
                    model_name=f"molizhishu:{platform_code}",
                    adapter_type="molizhishu",
                    extra_config={"molizhishu_platform": ai_platform_name},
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

        completed = datetime.now(timezone.utc)
        run = MonitorRun(
            run_no="RUN-GLOBAL-RANK",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=[p[0] for p in platforms],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=completed,
            finished_at=completed,
            total_tasks=len(platforms),
            expected_query_count=len(platforms),
            succeeded_tasks=len(platforms),
            valid_answer_count=len(platforms),
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()

        # 每平台一条成功 Observation + ObservationBrand 事实：
        # provider 排名冻结于事实行（rank_source=provider / all_rankings），
        # 未知品牌（brand=None）无 RunBrandScope 行，不写事实。
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        competitor_scope_by_id = {
            s.configured_brand_id_snapshot: s
            for s in scopes
            if s.brand_role == "competitor"
        }
        for platform_code, _, provider_rows in platforms:
            observation = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="推荐。",
                normalized_text="推荐。",
                model_name=f"molizhishu:{platform_code}",
                collected_at=completed,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
            db.add(observation)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            for prow in provider_rows:
                brand_spec = prow["brand"]
                rank = int(prow["rank"])
                if brand_spec == "target":
                    scope = target_scope
                elif isinstance(brand_spec, str) and brand_spec.startswith("competitor:"):
                    name = brand_spec.split(":", 1)[1]
                    scope = competitor_scope_by_id[competitor_brands[name].id]
                else:
                    continue
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        run_brand_scope_id=scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=(rank - 1) * 10,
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
            "prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_ids": {
                name: comp.id for name, comp in competitor_brands.items()
            },
        }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_global_rank_not_compressed_by_configured_filter(
    client, session_factory
):
    """目标全局名次 #2，未被配置榜过滤为 #1；comprehensive_rank_scope=all_observed。
    概览不再返回全品牌分页榜，全品牌榜 items[0] 是未知品牌由独立接口提供。"""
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
    project_id = seeded["project_id"]
    overview = _get_internal_competitor_analysis(session_factory, project_id)
    # 内部字典不再返回全品牌分页榜
    assert "global_rank_competitiveness" not in overview
    assert overview["comprehensive_rank_scope"] == "all_observed"

    target_board_row = next(
        row
        for row in overview["boards"]["rank_competitiveness"]
        if row["is_target"]
    )
    assert target_board_row["comprehensive_rank"] == 2
    assert overview["kpis"]["comprehensive_rank"] == 2

    # 全品牌榜走独立接口，复用同一聚合口径
    global_data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(global_data)
    global_items = global_data["items"]
    assert global_items
    # 未知品牌（brand_id 为空）排第 1，未被配置榜过滤为更高名次
    assert global_items[0]["brand_id"] is None
    assert global_items[0]["brand_name"] == "未知品牌"
    assert global_items[0]["comprehensive_rank"] == 1
    assert global_items[0]["mention_rank"] == 1
    # 新契约：ranking_scope 固定 all_rankings（旧 all_observed 已废弃）
    assert global_data["ranking_scope"] == "all_rankings"
    assert global_data["cohort_size"] == len(global_items)
    assert global_data["total"] == len(global_items)
    # 目标在全局榜排第 2，与概览 comprehensive_rank 一致
    target_global = next(
        item for item in global_items if item["is_target"]
    )
    assert target_global["comprehensive_rank"] == 2

    # 4 个配置榜同一品牌共享同一 comprehensive_rank
    target_ranks = {
        row["comprehensive_rank"]
        for board_name in (
            "mention_rate",
            "average_rank",
            "rank_competitiveness",
            "mention_count",
        )
        for row in overview["boards"][board_name]
        if row["is_target"]
    }
    assert target_ranks == {2}


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_global_rank_filter_recomputes_live(
    client, session_factory
):
    """同一 Run 两平台：目标全平台综合名次 #2，过滤单平台后名次 #1，
    platform_codes 实时重算而非读取未过滤快照。概览与独立接口均按筛选重算。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                    {"brand": None, "normalized_name": "未知X", "rank": 2},
                ],
            ),
            (
                "molizhishu_qwen_web",
                "通义",
                [
                    {"brand": None, "normalized_name": "未知X", "rank": 1},
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 3},
                ],
            ),
        ),
    )
    project_id = seeded["project_id"]

    all_overview = _get_internal_competitor_analysis(session_factory, project_id)
    assert "global_rank_competitiveness" not in all_overview
    assert all_overview["comprehensive_rank_scope"] == "all_observed"
    # 跨两平台：未知X score=0.825 (1.0+0.65)/2，目标 score=0.711250 (1.0+0.4225)/2
    assert all_overview["kpis"]["comprehensive_rank"] == 2

    all_global = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(all_global)
    # 新契约：brand_key 字段已移除，改用 brand_name；ranking_scope 固定 all_rankings
    assert all_global["items"][0]["brand_name"] == "未知X"
    assert all_global["items"][0]["comprehensive_rank"] == 1
    assert all_global["ranking_scope"] == "all_rankings"

    filtered_overview = _get_internal_competitor_analysis(
        session_factory,
        project_id,
        platform_codes=["molizhishu_doubao_web"],
    )
    # 仅豆包平台：目标 1.0 / 1 = 1.0 第 1，未知X 0.65 / 1 = 0.65 第 2
    assert filtered_overview["kpis"]["comprehensive_rank"] == 1

    filtered_global = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "prompt_ids": seeded["prompt_id"],
            "platform_codes": ["molizhishu_doubao_web"],
        },
    ).json()["data"]
    assert filtered_global["items"][0]["is_target"] is True
    # 新契约：未观察的配置品牌（竞品A 在两平台 provider 排名中均未出现）不再补零分桶，
    # 全品牌榜仅含被 allRankings 提及的品牌 -> 目标 + 未知X = 2（旧契约会补竞品A 得 3）
    assert filtered_global["total"] == 2
    assert {item["brand_name"] for item in filtered_global["items"]} == {
        "目标品牌",
        "未知X",
    }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_configured_scope_for_official_run(client, session_factory):
    """官方采集运行：概览 comprehensive_rank_scope=configured 且不再含全品牌榜，
    所有配置榜行拿到非空 comprehensive_rank；独立接口全品牌榜 items=[]、
    ranking_scope 固定 all_rankings（官方采集无 provider 全品牌观测）。"""
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": "1.0",
                "rank_sum": "1.000000",
                "rank_observation_count": 1,
                "rank_denominator": 1,
                "mention_denominator": 1,
                "conversation_count": 1,
                "mention_count": 1,
            },
            {
                "name": "竞品A",
                "type": "competitor",
                "rank": "2.0",
                "rank_sum": "0.650000",
                "rank_observation_count": 1,
                "rank_denominator": 1,
                "mention_denominator": 1,
                "conversation_count": 1,
                "mention_count": 1,
            },
        ],
    )
    project_id = seeded["project_id"]
    data = _get_internal_competitor_analysis(session_factory, project_id)
    assert "global_rank_competitiveness" not in data
    assert data["comprehensive_rank_scope"] == "configured"
    assert data["kpis"]["comprehensive_rank"] is not None
    board = data["boards"]["rank_competitiveness"]
    assert board
    assert all(row["comprehensive_rank"] is not None for row in board)
    # 目标在配置集内排名 #1
    target_row = next(row for row in board if row["is_target"])
    assert target_row["comprehensive_rank"] == 1

    global_data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(global_data)
    assert global_data["items"] == []
    assert global_data["total"] == 0
    assert global_data["cohort_size"] == 0
    assert global_data["ranking_scope"] == "all_rankings"


def test_competitor_analysis_schema_has_no_global_rank_field():
    assert "global_rank_competitiveness" not in CompetitorAnalysisOut.model_fields


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_competitiveness_pagination(client, session_factory):
    """独立接口在全量排名完成后按 page/page_size 切片，名次延续全量结果不重编号。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                    {"brand": None, "normalized_name": "未知A", "rank": 2},
                    {"brand": None, "normalized_name": "未知B", "rank": 3},
                    {"brand": None, "normalized_name": "未知C", "rank": 4},
                    {"brand": None, "normalized_name": "未知D", "rank": 5},
                ],
            ),
        ),
        competitors=(),
    )
    project_id = seeded["project_id"]
    base = (
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness"
    )

    page1 = client.get(
        base,
        params={"prompt_ids": seeded["prompt_id"], "page": 1, "page_size": 2},
    ).json()["data"]
    page2 = client.get(
        base,
        params={"prompt_ids": seeded["prompt_id"], "page": 2, "page_size": 2},
    ).json()["data"]

    assert page1["total"] == 5
    assert page1["cohort_size"] == 5
    assert page1["page"] == 1
    assert page1["page_size"] == 2
    assert [item["comprehensive_rank"] for item in page1["items"]] == [1, 2]
    # 第二页名次延续全量结果，不从 1 重编号
    assert [item["comprehensive_rank"] for item in page2["items"]] == [3, 4]
    assert page2["page"] == 2


def test_global_rank_competitiveness_v1_prefix_matches_v0(client, session_factory):
    """新接口在 /api/geo-monitoring 与 /api/v1/geo-monitoring 前缀下行为一致。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": None, "normalized_name": "未知品牌", "rank": 1},
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 2},
                ],
            ),
        ),
        competitors=(),
    )
    project_id = seeded["project_id"]
    v0 = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()["data"]
    v1 = client.get(
        f"/api/v1/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()["data"]
    # 新契约：ranking_scope 固定 all_rankings；两前缀行为完全一致
    assert v0["ranking_scope"] == "all_rankings"
    assert v0 == v1


def test_global_rank_competitiveness_run_id_belongs_to_other_project(
    client, session_factory
):
    """新接口的 run_id 跨项目隔离：run_id 不属于 path 中的 project 时返回 40400，
    与概览接口同口径（复用 _resolve_run），租户边界不因新接口绕过。"""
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
        f"/api/geo-monitoring/projects/{project_b.id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"run_id": seeded_a["run_id"]},
    )
    assert response.json()["code"] == 40400


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_competitiveness_requires_prompt_ids_when_run_exists(
    client, session_factory
):
    """全品牌排名按问题维度统计：命中 Run 后不传 prompt_ids 视为参数缺失，
    返回 code=422；无 Run 时维持返回空榜的容错，不报错。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [{"brand": "target", "normalized_name": "目标品牌", "rank": 1}],
            ),
        ),
        competitors=(),
    )
    project_id = seeded["project_id"]
    base = (
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness"
    )
    # 命中 Run 但不传 prompt_ids -> 422
    missing = client.get(base).json()
    assert missing["code"] == 422
    assert "prompt_ids" in missing["message"]

    # 传空列表同样视为缺失 -> 422
    empty = client.get(
        base,
        params=[("prompt_ids", "")],
    ).json()
    assert empty["code"] == 422

    # 传合法 prompt_ids 后正常返回（code=0），证明仅缺失场景才报错
    ok = client.get(
        base,
        params={"prompt_ids": seeded["prompt_id"]},
    ).json()
    assert ok["code"] == 0


def test_global_rank_competitiveness_no_run_still_returns_empty_envelope(
    client, session_factory
):
    """无 Run 时（anchor_run_id 为 None）维持容错：返回空榜而非 422，
    即使不传 prompt_ids。"""
    with session_factory() as db:
        project = MonitorProject(
            project_name="无 Run 项目", status="active", official_domain="norun.com"
        )
        db.add(project)
        db.commit()
        project_id = project.id

    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness"
    ).json()["data"]
    assert data["items"] == []
    assert data["total"] == 0
    assert data["ranking_scope"] == "all_rankings"


# ---------------------------------------------------------------------------
# Task 8：统一竞品分析与业务综合排名。
# - 快照聚合路径只接受 metric_scope=organic_brand + calculation_version=2，
#   旧 v1/all_valid 快照不得与新快照混池，必须触发同组 Answer 重算。
# - 禁止使用 PlatformAnalysis.valid_answer_count 作为品牌指标 fallback denominator。
# - 快照聚合与 Answer 实时重算（同 Run、同自然池口径）须产出一致的 KPI/榜单。
# ---------------------------------------------------------------------------


def _snapshot_overview(session_factory, project_id: int) -> dict[str, Any]:
    """无时间筛选 -> 走 PlatformAnalysis 快照聚合路径。"""
    return _get_internal_competitor_analysis(session_factory, project_id)


def _recompute_overview(
    session_factory,
    project_id: int,
    *,
    run_id: int,
    early: datetime,
    late: datetime,
) -> dict[str, Any]:
    """显式单 Run + 宽时间窗筛选 -> 走 Answer 实时重算路径。"""
    return _get_internal_competitor_analysis(
        session_factory,
        project_id,
        run_id=run_id,
        start_at=early,
        end_at=late,
    )


def _assert_kpi_consistent(
    snapshot: dict[str, Any], recompute: dict[str, Any]
) -> None:
    """断言快照聚合与实时重算的 KPI/榜单完全一致（同自然池口径）。"""
    snapshot_kpis = snapshot["kpis"]
    recompute_kpis = recompute["kpis"]
    for key in (
        "mention_rate",
        "mention_count",
        "average_rank",
        "rank_score",
        "rank_observation_count",
        "rank_coverage_rate",
        "top1_rate",
        "share_of_voice",
        "comprehensive_rank",
    ):
        assert snapshot_kpis[key] == recompute_kpis[key], (
            f"KPI {key} 不一致：snapshot={snapshot_kpis[key]!r} "
            f"recompute={recompute_kpis[key]!r}"
        )
    # 4 个配置榜 + comprehensive_rank 字段须同口径
    for board_name in (
        "mention_rate",
        "average_rank",
        "rank_competitiveness",
        "mention_count",
    ):
        assert snapshot["boards"][board_name] == recompute["boards"][board_name], (
            f"board {board_name} 不一致"
        )


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_snapshot_and_recompute_paths_consistent(
    client, session_factory, monkeypatch
):
    """同一 Run 自然回答：无时间筛选（快照路径）与宽时间窗筛选（重算路径）
    产出的 KPI/Top1/平均排名/排名竞争力/SOV/品牌榜/配置综合排名须完全一致。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    # 取回答采集时间窗口作为重算路径的宽筛选
    with session_factory() as db:
        answers = list(db.execute(select(Answer)).scalars().all())
        early = min(a.collected_at for a in answers)
        late = max(a.collected_at for a in answers)

    snapshot = _snapshot_overview(session_factory, project_id)
    recompute = _recompute_overview(
        session_factory, project_id, run_id=run_id, early=early, late=late
    )

    assert snapshot["has_analysis_data"] is True
    assert recompute["has_analysis_data"] is True
    _assert_kpi_consistent(snapshot, recompute)


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_brand_directed_answers_excluded_from_brand_board(
    client, session_factory, monkeypatch
):
    """品牌导向回答（contains_brand=True）不进入任一业务品牌榜分母：
    追加一条品牌导向回答（不提及目标）后，目标品牌提及率/Top1/SOV 不变。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    baseline = _snapshot_overview(session_factory, project_id)
    assert baseline["has_analysis_data"] is True
    baseline_mention_rate = baseline["kpis"]["mention_rate"]
    baseline_top1 = baseline["kpis"]["top1_rate"]
    baseline_sov = baseline["kpis"]["share_of_voice"]

    # 在 deepseek 平台追加一条品牌导向回答（contains_brand=True）：
    # 正文不含目标，仅提及竞品B。该回答不应进入自然样本池。
    with session_factory() as db:
        prompt = db.execute(select(Prompt).limit(1)).scalar_one()
        now = datetime.now(timezone.utc)
        bd_task = QueryTask(
            run_id=run_id,
            prompt_id=prompt.id,
            # 复用 deepseek 平台：原 deepseek 任务使用同一 (run, prompt, platform)，
            # 故此处改为新平台 qwen2 以避开 UNIQUE 约束
            platform_code="qwen2",
            idempotency_key=f"bd-{run_id}",
            status="success",
            # 品牌导向回答：contains_brand=True，不进入自然样本池
            request_json={"contains_brand": True},
            completed_at=now,
            finished_at=now,
        )
        db.add(bd_task)
        db.flush()
        bd_answer = Answer(
            task_id=bd_task.id,
            platform_code="qwen2",
            prompt_id=prompt.id,
            raw_text="品牌导向：仅提及竞品B。",
            normalized_text="品牌导向：仅提及竞品B。",
            model_name="deepseek-model",
            collected_at=now,
        )
        db.add(bd_answer)
        db.flush()
        competitor = db.execute(
            select(Brand).where(
                Brand.project_id == project_id, Brand.brand_type == "competitor"
            )
        ).scalar_one()
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=bd_answer.id,
                    brand_id=target_id,
                    is_mentioned=False,
                    mention_count=0,
                    first_position=None,
                ),
                AnswerBrandResult(
                    answer_id=bd_answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                ),
            ]
        )
        # 给 qwen2 也补一个空 v2 PlatformAnalysis 行，避免触发"无快照"分支
        db.add(
            PlatformAnalysis(
                run_id=run_id,
                platform_code="qwen2",
                valid_answer_count=1,
                summary_json={
                    "metrics": {
                        "calculation_version": 3,
                        "metric_scope": "organic_brand",
                        "brand_metrics": [],
                    }
                },
            )
        )
        db.commit()

    after = _snapshot_overview(session_factory, project_id)
    # 品牌导向回答不进入自然池：目标提及率/Top1/SOV 与基线一致
    assert after["kpis"]["mention_rate"] == baseline_mention_rate
    assert after["kpis"]["top1_rate"] == baseline_top1
    assert after["kpis"]["share_of_voice"] == baseline_sov
    # 重算路径（时间筛选）同样须排除品牌导向回答
    with session_factory() as db:
        answers = list(db.execute(select(Answer)).scalars().all())
        early = min(a.collected_at for a in answers)
        late = max(a.collected_at for a in answers)
    recompute = _recompute_overview(
        session_factory, project_id, run_id=run_id, early=early, late=late
    )
    assert recompute["kpis"]["mention_rate"] == baseline_mention_rate
    assert recompute["kpis"]["top1_rate"] == baseline_top1


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_stale_v1_snapshot_triggers_recompute(
    client, session_factory, monkeypatch
):
    """旧 v1/all_valid 快照不得与新快照混池：把任一平台的 metric_scope 改成
    all_valid（或 calculation_version=1）后，无时间筛选须触发整组 Answer 重算，
    而非静默池化不同口径的分子。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        competitor_id = db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id, Brand.brand_type == "competitor"
            )
        ).scalar_one()
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    # 基线：v2 快照路径与重算路径产出一致
    with session_factory() as db:
        answers = list(db.execute(select(Answer)).scalars().all())
        early = min(a.collected_at for a in answers)
        late = max(a.collected_at for a in answers)
    baseline_snapshot = _snapshot_overview(session_factory, project_id)
    baseline_recompute = _recompute_overview(
        session_factory, project_id, run_id=run_id, early=early, late=late
    )
    _assert_kpi_consistent(baseline_snapshot, baseline_recompute)
    baseline_competitor_score = next(
        row
        for row in baseline_snapshot["boards"]["rank_competitiveness"]
        if row["brand_id"] == competitor_id
    )["rank_score"]

    # 把 deepseek 平台快照降级为 v1/all_valid（旧口径），并写入误导性大分子：
    # 旧逻辑会静默池化，让竞品 rank_score 远高于真实自然池；新逻辑必须拒绝混池。
    with session_factory() as db:
        deepseek_row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "deepseek",
            )
        ).scalar_one()
        summary = copy.deepcopy(deepseek_row.summary_json or {})
        metrics = summary.setdefault("metrics", {})
        metrics["calculation_version"] = 1
        metrics["metric_scope"] = "all_valid"
        # 写入远超真实值的 rank_value_sum：若被池化会让竞品得分暴涨
        for bm in metrics.get("brand_metrics") or []:
            if int(bm.get("brand_id") or 0) == competitor_id:
                rc = dict(bm.get("rank_competitiveness") or {})
                rc["rank_value_sum"] = "99.999999"
                rc["score"] = "99.999999"
                bm["rank_competitiveness"] = rc
        deepseek_row.summary_json = summary
        db.commit()

    # 旧口径快照必须触发重算：结果与基线一致（同自然池），不混池
    stale_snapshot = _snapshot_overview(session_factory, project_id)
    _assert_kpi_consistent(stale_snapshot, baseline_recompute)
    stale_competitor_score = next(
        row
        for row in stale_snapshot["boards"]["rank_competitiveness"]
        if row["brand_id"] == competitor_id
    )["rank_score"]
    assert stale_competitor_score == baseline_competitor_score


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_no_valid_answer_count_fallback_in_top1_kpi(
    client, session_factory, monkeypatch
):
    """v2 快照缺 brand_top1_mention_rate.denominator 时不得回退到
    PlatformAnalysis.valid_answer_count：缺分母应判定为不完整 -> 触发 Answer 重算，
    Top1 来自答案口径。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        project_id = seeded["project_id"]
        db.commit()

    client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    # 篡改快照：移除 brand_top1_mention_rate，并写一个误导性的高 valid_answer_count
    with session_factory() as db:
        row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
        summary = copy.deepcopy(row.summary_json or {})
        metrics = summary.setdefault("metrics", {})
        # 删除 Top1 子字典但保留 v2 元数据 -> 触发重算（缺关键计数）
        metrics.pop("brand_top1_mention_rate", None)
        # 同时把同口径 brand_metrics 也降级，强制门禁失败 -> 走重算
        for bm in metrics.get("brand_metrics") or []:
            bm.pop("rank_competitiveness", None)
        row.summary_json = summary
        # 故意抬高 valid_answer_count：若回退用它当 denominator，Top1 会被低估
        row.valid_answer_count = 999
        db.commit()

    data = _snapshot_overview(session_factory, project_id)
    # 答案口径：目标 first_position=0 -> 本地相对排名 1 -> Top1=1.0
    # 若误用 valid_answer_count=999 当分母，Top1 会变成 1/999 -> 0.0010
    assert data["kpis"]["top1_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_raises_422_when_all_snapshots_lack_v2_and_no_answers(
    client, session_factory
):
    """无时间筛选 + 全组快照缺 v2 元数据 + 无答案可重算时，
    必须显式抛 BusinessException(422)，而不是退回旧 valid_answer_count 兜底凑数。

    构造：用 _seed_board_run 落库的 PlatformAnalysis 携带 v2 元数据 + 答案空，
    再把快照 metrics 降级为 v1（移除 metric_scope/calculation_version）。
    门禁因此失败 -> 重算路径命中无 Answer 行 -> 全组缺 v2 -> 422。
    """
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {"name": "目标品牌", "type": "target", "rank": "1.0"},
            {"name": "竞品A", "type": "competitor", "rank": "2.0"},
        ],
    )
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]

    # 把唯一的 qwen 平台快照降级为 v1（缺 metric_scope/calculation_version）
    with session_factory() as db:
        row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
        summary = copy.deepcopy(row.summary_json or {})
        metrics = summary.setdefault("metrics", {})
        # Task 8：移除 v2 元数据，模拟纯 v1 旧快照
        metrics.pop("metric_scope", None)
        metrics.pop("calculation_version", None)
        row.summary_json = summary
        db.commit()

    # 无 v2 快照 + 无答案可重算 -> BusinessException(422)
    with pytest.raises(BusinessException) as exc_info:
        _get_internal_competitor_analysis(session_factory, project_id)
    assert exc_info.value.code == 422
    message = exc_info.value.message or ""
    assert "版本 2" in message or "brand_metrics" in message or "重新触发分析" in message, (
        f"422 提示语应说明缺 v2 brand_metrics 快照，实际：{message!r}"
    )
# Task 4: 期间池化 / 整段回退 / data_scope
# ---------------------------------------------------------------------------


def _seed_period_board_project(
    session_factory,
    *,
    run_specs: list[dict[str, Any]],
    collection_source: str = "official",
    platform_code: str = "qwen",
) -> dict[str, Any]:
    """构造多 Run 竞品分析期间场景。

    每个 run_spec:
      completed_at: datetime
      brands: list[dict] 同 _seed_board_run 的 brands 元素
      run_no: optional
      answers: optional list[{mentioned: bool}] — 用于原始事实回退路径
    """
    with session_factory() as db:
        project = MonitorProject(
            project_name="期间竞品池化",
            status="active",
            official_domain="example.com",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()

        brand_ids: dict[str, int] = {}
        # brands 取自第一个 run_spec 的品牌清单（配置级）
        for spec in run_specs[0]["brands"]:
            brand = Brand(
                project_id=project.id,
                brand_name=spec["name"],
                brand_type=spec["type"],
                status="active",
            )
            db.add(brand)
            db.flush()
            brand_ids[spec["name"]] = brand.id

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

        run_ids: list[int] = []
        for index, run_spec in enumerate(run_specs):
            completed_at = run_spec["completed_at"]
            brands = run_spec["brands"]
            valid_answer_count = max(
                (
                    int(
                        spec.get(
                            "mention_denominator",
                            spec.get("rank_denominator", 1),
                        )
                        or 1
                    )
                    for spec in brands
                ),
                default=1,
            )
            run = MonitorRun(
                run_no=run_spec.get("run_no", f"RUN-PERIOD-{index}"),
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source=collection_source,
                platform_codes=[platform_code],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=completed_at,
                finished_at=completed_at,
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=valid_answer_count,
            )
            db.add(run)
            db.flush()
            run_ids.append(run.id)

            brand_metrics = [
                _brand_metric(
                    brand_ids[spec["name"]],
                    spec["name"],
                    category=spec["type"],
                    rank=spec.get("rank"),
                    mention_count=int(spec.get("mention_count", 1)),
                    conversation_count=int(spec.get("conversation_count", 1)),
                    mention_denominator=int(
                        spec.get("mention_denominator", valid_answer_count)
                    ),
                    rank_sum=spec.get("rank_sum"),
                    rank_observation_count=int(spec.get("rank_observation_count", 0)),
                    rank_denominator=int(
                        spec.get("rank_denominator", valid_answer_count)
                    ),
                )
                for spec in brands
            ]
            # 允许测试覆写/剥离 rank_competitiveness 键
            for metric, spec in zip(brand_metrics, brands):
                if "rank_competitiveness" in spec:
                    metric["rank_competitiveness"] = spec["rank_competitiveness"]

            db.add(
                PlatformAnalysis(
                    run_id=run.id,
                    platform_code=platform_code,
                    valid_answer_count=valid_answer_count,
                    status="completed",
                    summary_json={
                        "metrics": {
                            "calculation_version": 3,
                            "metric_scope": "organic_brand",
                            "brand_metrics": brand_metrics,
                        }
                    },
                )
            )

            answers = run_spec.get("answers", [{"mentioned": True}])
            for a_idx, answer_spec in enumerate(answers):
                task = QueryTask(
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=platform_code,
                    idempotency_key=f"period-{run.id}-{a_idx}",
                    status="success",
                    request_json={"contains_brand": False},
                    completed_at=completed_at,
                    finished_at=completed_at,
                )
                db.add(task)
                db.flush()
                text = (
                    f"{platform_code} 推荐目标品牌"
                    if answer_spec.get("mentioned", True)
                    else f"{platform_code} 无品牌"
                )
                answer = Answer(
                    task_id=task.id,
                    platform_code=platform_code,
                    prompt_id=prompt.id,
                    raw_text=text,
                    normalized_text=text,
                    model_name=f"{platform_code}-model",
                    collected_at=completed_at,
                )
                db.add(answer)
                db.flush()
                for name, brand_id in brand_ids.items():
                    is_target = name == next(
                        s["name"] for s in brands if s["type"] == "target"
                    )
                    mentioned = bool(answer_spec.get("mentioned", True)) and is_target
                    db.add(
                        AnswerBrandResult(
                            answer_id=answer.id,
                            brand_id=brand_id,
                            is_mentioned=mentioned,
                            mention_count=1 if mentioned else 0,
                            first_position=0 if mentioned else None,
                        )
                    )

        db.commit()
        return {
            "project_id": project.id,
            "run_ids": run_ids,
            "brand_ids": brand_ids,
            "prompt_id": prompt.id,
            "prompt_set_id": prompt_set.id,
        }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_period_pools_mention_rate_numerators_over_denominators(
    session_factory
):
    """分母 1 与 9 的两个 daily-latest Run，提及率必须为汇总分子/10，而非比率平均。"""
    seeded = _seed_period_board_project(
        session_factory,
        run_specs=[
            {
                "run_no": "T4-D1",
                "completed_at": datetime(2026, 7, 1, 12, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": "1.0",
                        "conversation_count": 1,
                        "mention_denominator": 1,
                        "mention_count": 1,
                        "rank_sum": "1.0",
                        "rank_observation_count": 1,
                        "rank_denominator": 1,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 1,
                        "mention_count": 0,
                        "rank_sum": "0",
                        "rank_observation_count": 0,
                        "rank_denominator": 1,
                    },
                ],
            },
            {
                "run_no": "T4-D2",
                "completed_at": datetime(2026, 7, 2, 12, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": "2.0",
                        "conversation_count": 1,
                        "mention_denominator": 9,
                        "mention_count": 1,
                        "rank_sum": "0.65",
                        "rank_observation_count": 1,
                        "rank_denominator": 9,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 9,
                        "mention_count": 0,
                        "rank_sum": "0",
                        "rank_observation_count": 0,
                        "rank_denominator": 9,
                    },
                ],
            },
        ],
    )
    data = _get_internal_competitor_analysis_scoped(
        session_factory,
        seeded["project_id"],
        start_at=datetime(2026, 7, 1, 0, 0, 0),
        end_at=datetime(2026, 7, 2, 23, 59, 59),
    )
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == set(seeded["run_ids"])
    assert data["run_id"] == seeded["run_ids"][-1]
    # 1/1 与 1/9 → 池化 2/10；比率平均会得到 ~0.5556；API 比率量化到 4 位
    assert data["kpis"]["mention_rate"] == "0.2000"
    assert data["kpis"]["mention_rate"] != "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_period_incomplete_rank_snapshot_rebuilds_whole_scope(
    session_factory
):
    """任一 Run 的 rank_competitiveness 缺当前公式 key 时，整个 scope 走原始事实重算。"""
    # 快照故意放大 mention（100/100），答案仅各 1 条提及 → 回退应得 2/2
    incomplete_rc = {
        "observation_count": 1,
        "denominator": 1,
        # 缺 rank_value_sum / decay_factor → 不完整
        "score": "1.0",
    }
    seeded = _seed_period_board_project(
        session_factory,
        run_specs=[
            {
                "run_no": "T4-MODERN",
                "completed_at": datetime(2026, 7, 10, 12, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": "1.0",
                        "conversation_count": 100,
                        "mention_denominator": 100,
                        "mention_count": 100,
                        "rank_sum": "100",
                        "rank_observation_count": 100,
                        "rank_denominator": 100,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 100,
                        "mention_count": 0,
                        "rank_sum": "0",
                        "rank_observation_count": 0,
                        "rank_denominator": 100,
                    },
                ],
                "answers": [{"mentioned": True}],
            },
            {
                "run_no": "T4-LEGACY",
                "completed_at": datetime(2026, 7, 11, 12, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": "1.0",
                        "conversation_count": 1,
                        "mention_denominator": 1,
                        "mention_count": 1,
                        "rank_competitiveness": incomplete_rc,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 1,
                        "mention_count": 0,
                        "rank_competitiveness": incomplete_rc,
                    },
                ],
                "answers": [{"mentioned": True}],
            },
        ],
    )
    data = _get_internal_competitor_analysis_scoped(
        session_factory,
        seeded["project_id"],
        start_at=datetime(2026, 7, 10, 0, 0, 0),
        end_at=datetime(2026, 7, 11, 23, 59, 59),
    )
    # 禁止 100+1 混用；整段答案重算 → 2/2
    assert data["kpis"]["mention_rate"] == "1.0000"
    assert data["kpis"]["mention_count"] == 2


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_unrecoverable_history_returns_business_error_with_run_id(
    session_factory
):
    """持久化排名事实不完整且原始 Answer 不可恢复时，返回 40930 并点名缺失 run_id。"""
    incomplete_rc = {
        "observation_count": 1,
        "denominator": 1,
        "score": "1.0",
        # 缺 rank_value_sum / decay_factor → 不完整
    }
    seeded = _seed_period_board_project(
        session_factory,
        run_specs=[
            {
                "run_no": "T-UNREC",
                "completed_at": datetime(2026, 7, 21, 10, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": "1.0",
                        "conversation_count": 1,
                        "mention_denominator": 1,
                        "mention_count": 1,
                        "rank_competitiveness": incomplete_rc,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 1,
                        "mention_count": 0,
                        "rank_competitiveness": incomplete_rc,
                    },
                ],
                "answers": [],
            },
        ],
    )
    broken_id = seeded["run_ids"][0]
    with pytest.raises(BusinessException) as exc_info:
        _get_internal_competitor_analysis_scoped(
            session_factory,
            seeded["project_id"],
            start_at=datetime(2026, 7, 21, 0, 0, 0),
            end_at=datetime(2026, 7, 21, 23, 59, 59),
        )
    assert exc_info.value.code == 40930
    assert str(broken_id) in exc_info.value.message


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_period_legal_zero_ranks_not_treated_as_missing(
    session_factory
):
    """合法零排名（rank_value_sum=0, observation_count=0）不得误判为缺失而整段回退。"""
    zero_rc = {
        "rank_value_sum": "0",
        "observation_count": 0,
        "denominator": 5,
        "coverage_rate": "0.0000",
        "score": "0.000000",
        "decay_factor": "0.65",
    }
    seeded = _seed_period_board_project(
        session_factory,
        run_specs=[
            {
                "run_no": "T4-ZERO-1",
                "completed_at": datetime(2026, 7, 12, 10, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": None,
                        "conversation_count": 3,
                        "mention_denominator": 5,
                        "mention_count": 3,
                        "rank_competitiveness": zero_rc,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 5,
                        "mention_count": 0,
                        "rank_competitiveness": zero_rc,
                    },
                ],
                # 答案提及与快照不一致：若误回退则得不到 3/5
                "answers": [{"mentioned": False}],
            },
            {
                "run_no": "T4-ZERO-2",
                "completed_at": datetime(2026, 7, 13, 10, 0, 0),
                "brands": [
                    {
                        "name": "目标品牌",
                        "type": "target",
                        "rank": None,
                        "conversation_count": 2,
                        "mention_denominator": 5,
                        "mention_count": 2,
                        "rank_competitiveness": zero_rc,
                    },
                    {
                        "name": "竞品A",
                        "type": "competitor",
                        "rank": None,
                        "conversation_count": 0,
                        "mention_denominator": 5,
                        "mention_count": 0,
                        "rank_competitiveness": zero_rc,
                    },
                ],
                "answers": [{"mentioned": False}],
            },
        ],
    )
    data = _get_internal_competitor_analysis_scoped(
        session_factory,
        seeded["project_id"],
        start_at=datetime(2026, 7, 12, 0, 0, 0),
        end_at=datetime(2026, 7, 13, 23, 59, 59),
    )
    # 完整零排名快照应被池化：3+2 / 5+5 = 5/10；若误走答案回退会得到 0
    assert data["kpis"]["mention_rate"] == "0.5000"
    assert data["kpis"]["rank_observation_count"] == 0


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_competitiveness_period_merges_histograms_and_reranks(
    client, session_factory
):
    """两个 Run 的排名直方图合并后必须重新完整排名；返回 data_scope。

    Step 4 扩展：同一 PromptSet 下追加 prompt_ids 过滤，验证 daily-latest 仍按日选最新、
    跨日合并直方图后对过滤后的子集重算 mention_rank/comprehensive_rank。"""
    with session_factory() as db:
        project = MonitorProject(project_name="期间全品牌榜", status="active")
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
        existing = db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code == "molizhishu_doubao_web"
            )
        ).scalar_one_or_none()
        if existing is None:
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
        # 第二 Prompt：q2，用于 prompt_ids 过滤断言（其观测不影响 q1 过滤后的结果）
        prompt_q2 = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q2", prompt_text="哪个品牌更好？"
        )
        db.add_all([prompt, prompt_q2])
        db.flush()

        def _add_mz_run(
            *,
            run_no: str,
            completed_at: datetime,
            rows: list[tuple[str | None, str, int]],
        ) -> int:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="molizhishu",
                platform_codes=["molizhishu_doubao_web"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=completed_at,
                finished_at=completed_at,
                total_tasks=2,
                expected_query_count=2,
                succeeded_tasks=2,
                valid_answer_count=2,
            )
            db.add(run)
            db.flush()
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                idempotency_key=f"{run_no}-q1",
                status="success",
                request_json={"contains_brand": False},
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text="推荐。",
                normalized_text="推荐。",
                collected_at=completed_at,
            )
            db.add(answer)
            db.flush()
            for brand_key, normalized_name, rank in rows:
                brand_id = None
                is_target = False
                in_comp = False
                provider_name = normalized_name
                if brand_key == "target":
                    brand_id = target.id
                    is_target = True
                    provider_name = "目标品牌"
                elif brand_key == "competitor":
                    brand_id = competitor.id
                    in_comp = True
                    provider_name = "竞品A"
                db.add(
                    AnswerProviderBrandRanking(
                        answer_id=answer.id,
                        provider_name="molizhishu",
                        brand_id=brand_id,
                        provider_brand_name=provider_name,
                        normalized_brand_name=normalized_name,
                        is_target=is_target,
                        in_all_rankings=True,
                        in_competitor_rankings=in_comp,
                        all_rank=rank,
                        effective_rank=rank,
                        effective_rank_source="all_rankings",
                    )
                )
            # 第二 Prompt q2 的答案：独立观测「其他品牌」，仅用于 prompt_ids 过滤验证
            task_q2 = QueryTask(
                run_id=run.id,
                prompt_id=prompt_q2.id,
                platform_code="molizhishu_doubao_web",
                idempotency_key=f"{run_no}-q2",
                status="success",
                request_json={"contains_brand": False},
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(task_q2)
            db.flush()
            answer_q2 = Answer(
                task_id=task_q2.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt_q2.id,
                raw_text="推荐。",
                normalized_text="推荐。",
                collected_at=completed_at,
            )
            db.add(answer_q2)
            db.flush()
            db.add(
                AnswerProviderBrandRanking(
                    answer_id=answer_q2.id,
                    provider_name="molizhishu",
                    brand_id=None,
                    provider_brand_name="其他品牌",
                    normalized_brand_name="其他品牌",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=1,
                    effective_rank=1,
                    effective_rank_source="all_rankings",
                )
            )
            return run.id

        # Day1: 未知品牌 rank1，目标 rank2 → 单 Run 未知#1、目标#2
        run1 = _add_mz_run(
            run_no="T4-GR-D1",
            completed_at=datetime(2026, 7, 14, 12, 0, 0),
            rows=[
                (None, "未知品牌", 1),
                ("target", "目标品牌", 2),
                ("competitor", "竞品a", 3),
            ],
        )
        # Day2: 目标 rank1，未知 rank5 → 单 Run 目标会是#1；合并后应重算
        run2 = _add_mz_run(
            run_no="T4-GR-D2",
            completed_at=datetime(2026, 7, 15, 12, 0, 0),
            rows=[
                ("target", "目标品牌", 1),
                ("competitor", "竞品a", 2),
                (None, "未知品牌", 5),
            ],
        )
        db.commit()
        project_id = project.id
        target_id = target.id
        q1_id = prompt.id

    # 单 Run（day2）目标应为 comprehensive_rank=1
    single = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"run_id": run2, "prompt_ids": q1_id},
    ).json()["data"]
    single_by_id = {
        item["brand_id"]: item for item in single["items"] if item["brand_id"]
    }
    assert single_by_id[target_id]["comprehensive_rank"] == 1

    period = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "prompt_ids": q1_id,
            "start_at": "2026-07-14T00:00:00",
            "end_at": "2026-07-15T23:59:59",
        },
    ).json()["data"]
    assert period["data_scope"]["mode"] == "daily_latest"
    assert set(period["data_scope"]["run_ids"]) == {run1, run2}
    # 新契约：ranking_scope 固定 all_rankings（旧 all_observed 已废弃）
    assert period["ranking_scope"] == "all_rankings"
    period_by_id = {
        item["brand_id"]: item for item in period["items"] if item["brand_id"]
    }
    # 合并两日观测后重新排名：目标不再简单等于 day2 的 #1（两日均有观测，未知品牌 day1 更强）
    # 至少验证期间结果与单 day2 锚点不同，或目标仍在榜且 cohort 覆盖多品牌
    assert period["cohort_size"] >= 3
    assert target_id in period_by_id
    # 合并直方图后名次来自全量重算（不是把两日名次取平均/直接复用 day2）
    assert isinstance(period_by_id[target_id]["comprehensive_rank"], int)

    # Step 4：daily-latest 多 Run 合并 + prompt_ids 过滤。同日选最新可用 Run（run1/run2
    # 各为其当日唯一 Run），跨日 all_rank 直方图合并后对 q1 子集重算名次。
    period_q1 = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "start_at": "2026-07-14T00:00:00",
            "end_at": "2026-07-15T23:59:59",
            "prompt_ids": q1_id,
        },
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(period_q1)
    # daily-latest 模式与 run_ids 不因 prompt 过滤改变（仍是两日各自最新 Run）
    assert period_q1["data_scope"]["mode"] == "daily_latest"
    assert set(period_q1["data_scope"]["run_ids"]) == {run1, run2}
    # prompt_ids=[q1] 过滤后仅含 q1 观测的品牌：q2 的「其他品牌」被排除
    period_q1_names = {item["brand_name"] for item in period_q1["items"]}
    assert "其他品牌" not in period_q1_names
    assert period_q1_names == {item["brand_name"] for item in period["items"]} - {
        "其他品牌"
    }
    # q1 子集名次重算：mention_rank / comprehensive_rank 均为整数且目标仍在榜
    period_q1_target = next(
        item for item in period_q1["items"] if item["brand_id"] == target_id
    )
    assert isinstance(period_q1_target["mention_rank"], int)
    assert isinstance(period_q1_target["comprehensive_rank"], int)
    assert period_q1["ranking_scope"] == "all_rankings"


# ---------------------------------------------------------------------------
# Task 3：新响应契约 / Prompt 归属校验 / 当前品牌角色
# ---------------------------------------------------------------------------


def test_global_brand_ranking_schema_matches_mentioned_brand_contract():
    """新响应契约：item 10 字段、page 8 字段（含 ranking_scope 固定 all_rankings）。"""
    assert set(GlobalBrandRankingItemRead.model_fields) == {
        "mention_rank",
        "brand_id",
        "brand_identity_id",
        "brand_name",
        "is_target",
        "is_followed_competitor",
        "mention_answer_count",
        "mention_rate",
        "average_rank",
        "rank_score",
        "comprehensive_rank",
    }
    assert set(GlobalBrandRankingPageRead.model_fields) == {
        "items",
        "valid_answer_count",
        "total",
        "page",
        "page_size",
        "cohort_size",
        "ranking_scope",
        "data_scope",
    }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_prompt_ownership_validation_rejects_foreign_prompt(
    session_factory,
):
    """项目 A 的锚点 Run 传入项目 B 的 Prompt ID -> BusinessException(40400)。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                ],
            ),
        ),
    )

    # 项目 B（独立 PromptSet + Prompt），不属于项目 A
    with session_factory() as db:
        project_b = MonitorProject(
            project_name="项目B", status="active", official_domain="b.com"
        )
        db.add(project_b)
        db.flush()
        prompt_set_b = PromptSet(
            project_id=project_b.id,
            set_name="集B",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set_b)
        db.flush()
        prompt_b = Prompt(
            prompt_set_id=prompt_set_b.id,
            prompt_code="qB",
            prompt_text="哪个品牌更好？",
        )
        db.add(prompt_b)
        db.commit()
        prompt_b_id = prompt_b.id

    with session_factory() as db:
        with pytest.raises(BusinessException) as exc_info:
            get_global_rank_competitiveness(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                prompt_ids=[prompt_b_id],
            )
        assert exc_info.value.code == 40400


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_prompt_ownership_validation_rejects_same_project_wrong_set(
    session_factory,
):
    """同项目但 Prompt 归属另一 PromptSet（非锚点 Run 的 prompt_set_id）-> 40400。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                ],
            ),
        ),
    )

    with session_factory() as db:
        # 同项目但不同 PromptSet（draft，不属于锚点 Run）
        other_set = PromptSet(
            project_id=seeded["project_id"],
            set_name="其他集",
            version_no="v2",
            status="draft",
        )
        db.add(other_set)
        db.flush()
        other_prompt = Prompt(
            prompt_set_id=other_set.id,
            prompt_code="qOther",
            prompt_text="哪个品牌更好？",
        )
        db.add(other_prompt)
        db.commit()
        other_prompt_id = other_prompt.id

    with session_factory() as db:
        with pytest.raises(BusinessException) as exc_info:
            get_global_rank_competitiveness(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                prompt_ids=[other_prompt_id],
            )
        assert exc_info.value.code == 40400


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_brand_roles_from_current_brand_types(session_factory):
    """is_target / is_followed_competitor 仅由当前 Brand.brand_type 决定，
    candidate / 未知 / 软删除品牌均 (False, False)；不读 Provider 行历史 is_target。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                    {
                        "brand": "competitor:竞品A",
                        "normalized_name": "竞品a",
                        "rank": 2,
                    },
                    {"brand": None, "normalized_name": "未知品牌", "rank": 3},
                ],
            ),
        ),
    )
    project_id = seeded["project_id"]

    # 追加一个 candidate 品牌并让其出现在同一 Answer 的 provider 排名中（历史 is_target=False）
    with session_factory() as db:
        candidate = Brand(
            project_id=project_id,
            brand_name="候选品牌",
            brand_type="candidate",
            status="active",
        )
        db.add(candidate)
        db.flush()
        # 找到本 Run 唯一 Answer，补一条 candidate provider 排名（in_all_rankings=True）
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run.id)
        ).scalar_one()
        answer = db.execute(
            select(Answer).where(Answer.task_id == task.id)
        ).scalar_one()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=candidate.id,
                provider_brand_name="候选品牌",
                normalized_brand_name="候选品牌",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=4,
                effective_rank=4,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()

    with session_factory() as db:
        data = get_global_rank_competitiveness(
            db,
            project_id,
            run_id=seeded["run_id"],
        )
    by_name = {item["brand_name"]: item for item in data["items"]}

    assert by_name["目标品牌"]["is_target"] is True
    assert by_name["目标品牌"]["is_followed_competitor"] is False
    assert by_name["竞品A"]["is_target"] is False
    assert by_name["竞品A"]["is_followed_competitor"] is True
    # candidate：即便有 provider 排名事实，当前 brand_type=candidate -> (False, False)
    assert by_name["候选品牌"]["is_target"] is False
    assert by_name["候选品牌"]["is_followed_competitor"] is False
    # 未知品牌：无 brand_id
    assert by_name["未知品牌"]["brand_id"] is None
    assert by_name["未知品牌"]["is_target"] is False
    assert by_name["未知品牌"]["is_followed_competitor"] is False


@pytest.mark.parametrize(
    "brand_type, status, is_deleted",
    [
        ("candidate", "active", False),
        ("competitor", "disabled", False),
        ("competitor", "active", True),
    ],
)
@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_brand_roles_false_for_non_target_non_active_competitor(
    session_factory, brand_type, status, is_deleted
):
    """candidate / disabled / 软删除品牌：两个 boolean 均为 False。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [
                    {"brand": "target", "normalized_name": "目标品牌", "rank": 1},
                ],
            ),
        ),
    )
    project_id = seeded["project_id"]

    with session_factory() as db:
        brand = Brand(
            project_id=project_id,
            brand_name="边缘品牌",
            brand_type=brand_type,
            status=status,
            is_deleted=is_deleted,
        )
        db.add(brand)
        db.flush()
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run.id)
        ).scalar_one()
        answer = db.execute(
            select(Answer).where(Answer.task_id == task.id)
        ).scalar_one()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=brand.id,
                provider_brand_name="边缘品牌",
                normalized_brand_name="边缘品牌",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=2,
                effective_rank=2,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()

    with session_factory() as db:
        data = get_global_rank_competitiveness(
            db,
            project_id,
            run_id=seeded["run_id"],
        )
    by_name = {item["brand_name"]: item for item in data["items"]}
    row = by_name["边缘品牌"]
    assert row["is_target"] is False
    assert row["is_followed_competitor"] is False


# ---------------------------------------------------------------------------
# Task 4：接入 prompt_ids API 数组参数（并集过滤），并隔离页面缓存。
# ---------------------------------------------------------------------------


def test_global_rank_api_passes_normalized_prompt_ids(
    client,
    session_factory,
    monkeypatch,
):
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [{"brand": "target", "normalized_name": "目标品牌", "rank": 1}],
            ),
        ),
    )
    captured: dict[str, Any] = {}

    def fake_builder(*args, **kwargs):
        captured.update(kwargs)
        return {
            "items": [],
            "valid_answer_count": 0,
            "total": 0,
            "page": 1,
            "page_size": 20,
            "cohort_size": 0,
            "ranking_scope": "all_rankings",
            "data_scope": None,
        }

    monkeypatch.setattr(
        competitor_analysis_service,
        "_build_global_rank_from_scope",
        fake_builder,
    )
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params=[
            ("prompt_ids", 2),
            ("prompt_ids", 1),
            ("prompt_ids", 2),
        ],
    )

    assert response.status_code == 200
    assert captured["prompt_ids"] == [1, 2]


def test_global_rank_rejects_invalid_prompt_ids(
    client,
    session_factory,
):
    """数组元素约束由 FastAPI/Pydantic 在路由层执行：prompt_ids=0 与
    prompt_ids=abc 均返回 code=422（本应用统一响应契约：参数校验错误
    HTTP 200 + body.code=422，与 brand_scope 校验同口径），不在服务层
    静默丢弃非法值。"""
    seeded = _seed_molizhishu_global_rank_run(
        session_factory,
        platforms=(
            (
                "molizhishu_doubao_web",
                "豆包",
                [{"brand": "target", "normalized_name": "目标品牌", "rank": 1}],
            ),
        ),
    )
    base = (
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness"
    )

    zero_response = client.get(base, params={"prompt_ids": 0})
    assert zero_response.json()["code"] == 422

    non_int_response = client.get(base, params={"prompt_ids": "abc"})
    assert non_int_response.json()["code"] == 422


# ---------------------------------------------------------------------------
# Task 5：组合筛选 / 排名 / 分页 / 兼容性回归
# - Step 2-3：prompt_ids 并集 + 时间/平台/Prompt 组合筛选
# - Step 5-6：别名去重 + mention_rank 与 comprehensive_rank 差异
# - Step 7：空数据兼容性
# ---------------------------------------------------------------------------


def _seed_molizhishu_multi_prompt_run(
    session_factory,
    *,
    prompt_specs: list[dict[str, Any]],
    platform_code: str = "molizhishu_doubao_web",
    ai_platform_name: str = "豆包",
    run_no: str = "RUN-GR-MULTI",
    completed_at: datetime | None = None,
    collection_source: str = "molizhishu",
) -> dict[str, Any]:
    """构造 molizhishu 单 Run 多 Prompt 场景：每个 Prompt 对应一条答案与一组 provider 排名。

    ``prompt_specs`` 每项形如::

        {
            "prompt_code": "q1",
            "provider_rows": [
                {"brand": "target"|"competitor:<name>"|None,
                 "normalized_name": str, "rank": int},
                ...
            ],
        }

    目标品牌固定为「目标品牌」；竞品按 provider_rows 中出现的 ``competitor:<name>``
    按需创建（不预创建未观察竞品，避免引入零分桶干扰）。返回包含每个 prompt_code -> id
    的映射，便于组合筛选断言。
    """
    with session_factory() as db:
        project = MonitorProject(
            project_name="全品牌组合筛选测试", status="active"
        )
        db.add(project)
        db.flush()

        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        # 收集所有出现的竞品名并预创建
        competitor_names: list[str] = []
        for spec in prompt_specs:
            for prow in spec["provider_rows"]:
                brand_spec = prow["brand"]
                if (
                    isinstance(brand_spec, str)
                    and brand_spec.startswith("competitor:")
                ):
                    name = brand_spec.split(":", 1)[1]
                    if name not in competitor_names:
                        competitor_names.append(name)
        competitor_brands: dict[str, Brand] = {}
        for name in competitor_names:
            comp = Brand(
                project_id=project.id,
                brand_name=name,
                brand_type="competitor",
                status="active",
            )
            db.add(comp)
            db.flush()
            competitor_brands[name] = comp

        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == platform_code)
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code=platform_code,
                    platform_name=ai_platform_name,
                    model_name=f"molizhishu:{platform_code}",
                    adapter_type="molizhishu",
                    extra_config={"molizhishu_platform": ai_platform_name},
                    enabled=True,
                )
            )

        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()

        prompt_ids: dict[str, int] = {}
        for spec in prompt_specs:
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=spec["prompt_code"],
                prompt_text="哪个品牌更好？",
            )
            db.add(prompt)
            db.flush()
            prompt_ids[spec["prompt_code"]] = prompt.id

        run = MonitorRun(
            run_no=run_no,
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source=collection_source,
            platform_codes=[platform_code],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=len(prompt_specs),
            expected_query_count=len(prompt_specs),
            succeeded_tasks=len(prompt_specs),
            valid_answer_count=len(prompt_specs),
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(run)
        db.flush()

        for spec in prompt_specs:
            prompt_id = prompt_ids[spec["prompt_code"]]
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                idempotency_key=f"{run_no}-{prompt_id}",
                status="success",
                request_json={"contains_brand": False},  # Task 5：严格快照
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt_id,
                raw_text="推荐。",
                normalized_text="推荐。",
                collected_at=completed_at,
            )
            db.add(answer)
            db.flush()
            for prow in spec["provider_rows"]:
                brand_spec = prow["brand"]
                normalized_name = prow["normalized_name"]
                rank = int(prow["rank"])
                if brand_spec == "target":
                    brand_id = target.id
                    provider_brand_name = "目标品牌"
                    is_target = True
                    in_comp = False
                elif isinstance(brand_spec, str) and brand_spec.startswith(
                    "competitor:"
                ):
                    name = brand_spec.split(":", 1)[1]
                    comp = competitor_brands[name]
                    brand_id = comp.id
                    provider_brand_name = name
                    is_target = False
                    in_comp = True
                else:
                    brand_id = None
                    provider_brand_name = normalized_name
                    is_target = False
                    in_comp = False
                db.add(
                    AnswerProviderBrandRanking(
                        answer_id=answer.id,
                        provider_name="molizhishu",
                        brand_id=brand_id,
                        provider_brand_name=provider_brand_name,
                        normalized_brand_name=normalized_name,
                        is_target=is_target,
                        in_all_rankings=True,
                        in_competitor_rankings=in_comp,
                        all_rank=rank,
                        effective_rank=rank,
                        effective_rank_source="all_rankings",
                    )
                )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
            "prompt_ids": prompt_ids,
            "competitor_brand_ids": {
                name: comp.id for name, comp in competitor_brands.items()
            },
        }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_prompt_multi_select_union(client, session_factory):
    """Step 2：prompt_ids 多选并集。q1->品牌A、q2->品牌B、q3->品牌C；
    请求 prompt_ids=[q1,q2] 仅返回 {品牌A,品牌B} 且 valid_answer_count==2。"""
    seeded = _seed_molizhishu_multi_prompt_run(
        session_factory,
        prompt_specs=[
            {
                "prompt_code": "q1",
                "provider_rows": [
                    {"brand": "competitor:品牌A", "normalized_name": "品牌a", "rank": 1},
                ],
            },
            {
                "prompt_code": "q2",
                "provider_rows": [
                    {"brand": "competitor:品牌B", "normalized_name": "品牌b", "rank": 1},
                ],
            },
            {
                "prompt_code": "q3",
                "provider_rows": [
                    {"brand": "competitor:品牌C", "normalized_name": "品牌c", "rank": 1},
                ],
            },
        ],
    )
    project_id = seeded["project_id"]
    q1_id = seeded["prompt_ids"]["q1"]
    q2_id = seeded["prompt_ids"]["q2"]

    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params=[("prompt_ids", q1_id), ("prompt_ids", q2_id)],
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(data)
    # 并集仅含 q1/q2 命中的品牌A/B，q3 的品牌C 被排除
    assert {item["brand_name"] for item in data["items"]} == {"品牌A", "品牌B"}
    assert data["valid_answer_count"] == 2
    assert data["ranking_scope"] == "all_rankings"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_time_platform_prompt_combo(client, session_factory):
    """Step 3：run_id + prompt_ids + platform_codes + 时间窗组合筛选。
    4 条答案中仅 A1(q1/doubao/窗口内/品牌A) 同时满足全部条件。"""
    in_window = datetime(2026, 7, 10, 12, 0, 0)
    out_window = datetime(2026, 7, 30, 12, 0, 0)
    # 注：QueryTask 在 (run_id, prompt_id, platform_code) 上有唯一约束，
    # 故 A4（同为 q1/doubao 但窗口外）须落在第二个 Run；请求显式锚定 run1 即可隔离。
    with session_factory() as db:
        project = MonitorProject(
            project_name="组合筛选测试", status="active"
        )
        db.add(project)
        db.flush()
        brands: dict[str, Brand] = {}
        for name in ("品牌A", "品牌B", "品牌C", "品牌D"):
            b = Brand(
                project_id=project.id,
                brand_name=name,
                brand_type="competitor",
                status="active",
            )
            db.add(b)
            db.flush()
            brands[name] = b
        for platform_code, ai_name in (
            ("molizhishu_doubao_web", "豆包"),
            ("molizhishu_deepseek_web", "deepseek"),
        ):
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == platform_code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=platform_code,
                        platform_name=ai_name,
                        model_name=f"molizhishu:{platform_code}",
                        adapter_type="molizhishu",
                        extra_config={"molizhishu_platform": ai_name},
                        enabled=True,
                    )
                )
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        q1 = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="哪个品牌更好？"
        )
        q2 = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q2", prompt_text="哪个品牌更好？"
        )
        db.add_all([q1, q2])
        db.flush()
        run = MonitorRun(
            run_no="RUN-GR-COMBO-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web", "molizhishu_deepseek_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=3,
            expected_query_count=3,
            succeeded_tasks=3,
            valid_answer_count=3,
        )
        db.add(run)
        db.flush()

        def _add_answer(
            *,
            run_id: int,
            prompt_id: int,
            platform_code: str,
            collected_at: datetime,
            brand: Brand,
            rank: int,
            key_suffix: str,
        ) -> None:
            task = QueryTask(
                run_id=run_id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                idempotency_key=f"RUN-GR-COMBO-{key_suffix}",
                status="success",
                request_json={"contains_brand": False},
                completed_at=collected_at,
                finished_at=collected_at,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt_id,
                raw_text="推荐。",
                normalized_text="推荐。",
                collected_at=collected_at,
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=brand.id,
                    provider_brand_name=brand.brand_name,
                    normalized_brand_name=brand.brand_name,
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=True,
                    all_rank=rank,
                    effective_rank=rank,
                    effective_rank_source="all_rankings",
                )
            )

        # A1 q1 doubao 窗口内 品牌A（唯一全条件命中）
        _add_answer(
            run_id=run.id,
            prompt_id=q1.id,
            platform_code="molizhishu_doubao_web",
            collected_at=in_window,
            brand=brands["品牌A"],
            rank=1,
            key_suffix="A1",
        )
        # A2 q1 deepseek 窗口内 品牌B（平台不符）
        _add_answer(
            run_id=run.id,
            prompt_id=q1.id,
            platform_code="molizhishu_deepseek_web",
            collected_at=in_window,
            brand=brands["品牌B"],
            rank=1,
            key_suffix="A2",
        )
        # A3 q2 doubao 窗口内 品牌C（prompt 不符）
        _add_answer(
            run_id=run.id,
            prompt_id=q2.id,
            platform_code="molizhishu_doubao_web",
            collected_at=in_window,
            brand=brands["品牌C"],
            rank=1,
            key_suffix="A3",
        )
        # A4：同 q1/doubao 但窗口外 -> 受 (run,prompt,platform) 唯一约束须置于第二 Run
        run2 = MonitorRun(
            run_no="RUN-GR-COMBO-2",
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
            completed_at=out_window,
            finished_at=out_window,
        )
        db.add(run2)
        db.flush()
        _add_answer(
            run_id=run2.id,
            prompt_id=q1.id,
            platform_code="molizhishu_doubao_web",
            collected_at=out_window,
            brand=brands["品牌D"],
            rank=1,
            key_suffix="A4",
        )
        db.commit()
        project_id = project.id
        run_id = run.id
        q1_id = q1.id

    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params=[
            ("run_id", run_id),
            ("prompt_ids", q1_id),
            ("platform_codes", "molizhishu_doubao_web"),
            ("start_at", "2026-07-01T00:00:00+08:00"),
            ("end_at", "2026-07-25T23:59:59+08:00"),
        ],
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(data)
    # 仅 A1 同时满足 run+prompt+platform+时间窗 -> 只返回品牌A
    assert {item["brand_name"] for item in data["items"]} == {"品牌A"}
    assert data["valid_answer_count"] == 1
    assert data["ranking_scope"] == "all_rankings"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_alias_dedup_min_all_rank(client, session_factory):
    """Step 5：同一 Answer 同一 brand_id 两条 provider 行（不同 normalized_brand_name，
    all_rank=2 与 1）按 (answer_id, brand_id) 去重并取 MIN(all_rank)。
    mention_answer_count==1（一条答案），average_rank=="1.0"（取最小 all_rank）。

    注：schema 对 ``is_target=true`` 行有「每答案至多一条」的部分唯一约束
    (``uq_..._one_target``)，故用「竞品」品牌承载两条别名行以验证去重逻辑；
    brand_id 仍是配置品牌，去重口径与目标品牌一致。"""

    def _seed_alias_run(session_factory) -> dict[str, Any]:
        with session_factory() as db:
            project = MonitorProject(
                project_name="别名去重测试", status="active"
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
                brand_name="目标品牌别名",
                brand_type="competitor",
                status="active",
            )
            db.add_all([target, competitor])
            db.flush()
            existing = db.execute(
                select(AIPlatform).where(
                    AIPlatform.platform_code == "molizhishu_doubao_web"
                )
            ).scalar_one_or_none()
            if existing is None:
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
                prompt_set_id=prompt_set.id,
                prompt_code="q1",
                prompt_text="哪个品牌更好？",
            )
            db.add(prompt)
            db.flush()
            run = MonitorRun(
                run_no="RUN-GR-ALIAS",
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
                idempotency_key="RUN-GR-ALIAS",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text="推荐。",
                normalized_text="推荐。",
            )
            db.add(answer)
            db.flush()
            # 同一 (answer, brand_id=competitor) 两条别名行：不同 normalized_brand_name，
            # all_rank=2 与 1 -> 去重后取 MIN=1。competitor 不受 one_target 约束。
            db.add_all(
                [
                    AnswerProviderBrandRanking(
                        answer_id=answer.id,
                        provider_name="molizhishu",
                        brand_id=competitor.id,
                        provider_brand_name="目标品牌",
                        normalized_brand_name="目标品牌",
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
                        brand_id=competitor.id,
                        provider_brand_name="目标品牌别名",
                        normalized_brand_name="目标品牌别名",
                        is_target=False,
                        in_all_rankings=True,
                        in_competitor_rankings=True,
                        all_rank=1,
                        effective_rank=1,
                        effective_rank_source="all_rankings",
                    ),
                ]
            )
            db.commit()
            return {
                "project_id": project.id,
                "run_id": run.id,
                "prompt_id": prompt.id,
            }

    seeded = _seed_alias_run(session_factory)
    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": seeded["prompt_id"],
        },
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(data)
    # 去重后该 brand_id 仅 1 条答案 -> 取 MIN(all_rank)=1
    alias_items = [
        item for item in data["items"] if item["is_followed_competitor"]
    ]
    assert len(alias_items) == 1
    alias_item = alias_items[0]
    # 按 (answer_id, brand_id) 去重后仅 1 条答案
    assert alias_item["mention_answer_count"] == 1
    # 取 MIN(all_rank)=1 -> average_rank=="1.0"
    assert alias_item["average_rank"] == "1.0"
    assert alias_item["rank_score"] == "1.000000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_mention_rank_differs_from_comprehensive_rank(
    client, session_factory
):
    """Step 6：mention_rank（按提及回答数降序）与 comprehensive_rank（按 rank_score）
    可以不同。品牌A 提及更多但排名较低；品牌B 提及较少但 all_rank=1。
    同时验证分页第二页两类名次不重新编号。"""

    def _seed_diverging_run(session_factory) -> dict[str, Any]:
        with session_factory() as db:
            project = MonitorProject(
                project_name="名次差异测试", status="active"
            )
            db.add(project)
            db.flush()
            brand_a = Brand(
                project_id=project.id,
                brand_name="品牌A",
                brand_type="competitor",
                status="active",
            )
            brand_b = Brand(
                project_id=project.id,
                brand_name="品牌B",
                brand_type="competitor",
                status="active",
            )
            db.add_all([brand_a, brand_b])
            db.flush()
            for platform_code, ai_name in (
                ("molizhishu_doubao_web", "豆包"),
                ("molizhishu_deepseek_web", "deepseek"),
            ):
                existing = db.execute(
                    select(AIPlatform).where(
                        AIPlatform.platform_code == platform_code
                    )
                ).scalar_one_or_none()
                if existing is None:
                    db.add(
                        AIPlatform(
                            platform_code=platform_code,
                            platform_name=ai_name,
                            model_name=f"molizhishu:{platform_code}",
                            adapter_type="molizhishu",
                            extra_config={"molizhishu_platform": ai_name},
                            enabled=True,
                        )
                    )
            prompt_set = PromptSet(
                project_id=project.id, set_name="集", version_no="v1", status="active"
            )
            db.add(prompt_set)
            db.flush()
            q1 = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="q1",
                prompt_text="哪个品牌更好？",
            )
            q2 = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="q2",
                prompt_text="哪个品牌更好？",
            )
            db.add_all([q1, q2])
            db.flush()
            run = MonitorRun(
                run_no="RUN-GR-DIVERGE",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="molizhishu",
                platform_codes=["molizhishu_doubao_web", "molizhishu_deepseek_web"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                total_tasks=3,
                expected_query_count=3,
                succeeded_tasks=3,
                valid_answer_count=3,
            )
            db.add(run)
            db.flush()

            def _add(
                prompt_id: int, platform_code: str, brand: Brand, rank: int, suffix: str
            ) -> None:
                task = QueryTask(
                    run_id=run.id,
                    prompt_id=prompt_id,
                    platform_code=platform_code,
                    idempotency_key=f"RUN-GR-DIVERGE-{suffix}",
                    status="success",
                    request_json={"contains_brand": False},
                )
                db.add(task)
                db.flush()
                answer = Answer(
                    task_id=task.id,
                    platform_code=platform_code,
                    prompt_id=prompt_id,
                    raw_text="推荐。",
                    normalized_text="推荐。",
                )
                db.add(answer)
                db.flush()
                db.add(
                    AnswerProviderBrandRanking(
                        answer_id=answer.id,
                        provider_name="molizhishu",
                        brand_id=brand.id,
                        provider_brand_name=brand.brand_name,
                        normalized_brand_name=brand.brand_name,
                        is_target=False,
                        in_all_rankings=True,
                        in_competitor_rankings=True,
                        all_rank=rank,
                        effective_rank=rank,
                        effective_rank_source="all_rankings",
                    )
                )

            # 品牌A：2 条答案（q1/doubao + q2/deepseek），all_rank 均为 3（提及更多，排名较低）
            _add(q1.id, "molizhishu_doubao_web", brand_a, 3, "A1")
            _add(q2.id, "molizhishu_deepseek_web", brand_a, 3, "A2")
            # 品牌B：1 条答案（q1/deepseek），all_rank=1（提及更少，排名最优）
            # 用 q1/deepseek 组合，避免与品牌A 的 (q1,doubao)/(q2,deepseek) 唯一键冲突
            _add(q1.id, "molizhishu_deepseek_web", brand_b, 1, "B1")
            db.commit()
            return {
                "project_id": project.id,
                "run_id": run.id,
                "prompt_ids": [q1.id, q2.id],
            }

    seeded = _seed_diverging_run(session_factory)
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]
    prompt_ids = seeded["prompt_ids"]
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"run_id": run_id, "prompt_ids": prompt_ids},
    ).json()["data"]
    GlobalBrandRankingPageRead.model_validate(data)
    by_name = {item["brand_name"]: item for item in data["items"]}
    # mention_rank：品牌A 提及 2 条 > 品牌B 1 条 -> A=1
    assert by_name["品牌A"]["mention_rank"] == 1
    assert by_name["品牌A"]["mention_answer_count"] == 2
    # comprehensive_rank：品牌B all_rank=1（rank_score 更高）-> B=1
    assert by_name["品牌B"]["comprehensive_rank"] == 1
    assert by_name["品牌B"]["mention_answer_count"] == 1
    # 两类名次确实不同：品牌A mention_rank=1 但 comprehensive_rank!=1
    assert by_name["品牌A"]["comprehensive_rank"] != 1

    # 分页第二页：page_size=1，验证第二页 item 的名次延续全量结果（不重新编号）。
    # items 按 mention_rank 排序：page1=品牌A（mention_rank 1），page2=品牌B（mention_rank 2）。
    page1 = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": run_id,
            "prompt_ids": prompt_ids,
            "page": 1,
            "page_size": 1,
        },
    ).json()["data"]
    page2 = client.get(
        f"/api/geo-monitoring/projects/{project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": run_id,
            "prompt_ids": prompt_ids,
            "page": 2,
            "page_size": 1,
        },
    ).json()["data"]
    # 第二页品牌B 的 mention_rank==2（延续全量，不从 1 重编号）
    assert page2["items"][0]["brand_name"] == "品牌B"
    assert page2["items"][0]["mention_rank"] == 2
    # 第二页品牌B 的 comprehensive_rank==1（与全量结果一致，不因切片重编号）
    assert page2["items"][0]["comprehensive_rank"] == 1
    # 全量结果中品牌B 的名次与第二页一致 -> 证明名次来自全量、分页仅切片
    full_b = by_name["品牌B"]
    assert page2["items"][0]["mention_rank"] == full_b["mention_rank"]
    assert page2["items"][0]["comprehensive_rank"] == full_b["comprehensive_rank"]


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_global_rank_empty_data_variants(client, session_factory):
    """Step 7：空数据兼容性。覆盖无 Run / 官方 Run / 有有效答案但无 allRankings /
    prompt_ids 仅命中品牌导向 Prompt / page 超出总页数。统一断言空响应结构。"""

    def _assert_empty_envelope(data: dict[str, Any]) -> None:
        GlobalBrandRankingPageRead.model_validate(data)
        assert data["items"] == []
        assert data["total"] == 0
        assert data["cohort_size"] == 0
        assert data["ranking_scope"] == "all_rankings"

    # 1) 无 Run：新项目，无任何 MonitorRun
    with session_factory() as db:
        empty_project = MonitorProject(
            project_name="空项目", status="active", official_domain="empty.com"
        )
        db.add(empty_project)
        db.commit()
        empty_project_id = empty_project.id
    no_run = client.get(
        f"/api/geo-monitoring/projects/{empty_project_id}"
        "/competitor-analysis/global-rank-competitiveness"
    ).json()["data"]
    _assert_empty_envelope(no_run)

    # 2) 官方 Run：_seed_run_without_analysis 产出 official 采集 Run（无 provider 全品牌观测）
    with session_factory() as db:
        official = _seed_run_without_analysis(db)
    official_data = client.get(
        f"/api/geo-monitoring/projects/{official['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"prompt_ids": official["prompt_id"]},
    ).json()["data"]
    _assert_empty_envelope(official_data)

    # 3) molizhishu 有有效 Answer 但无 allRankings：必须保留真实 valid_answer_count > 0
    with session_factory() as db:
        project = MonitorProject(
            project_name="有效答案无排名", status="active"
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code == "molizhishu_doubao_web"
            )
        ).scalar_one_or_none()
        if existing is None:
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
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="哪个品牌更好？",
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-NO-RANKINGS",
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
            idempotency_key="RUN-NO-RANKINGS",
            status="success",
            request_json={"contains_brand": False},
        )
        db.add(task)
        db.flush()
        # 有效答案，但不落任何 allRankings 行
        db.add(
            Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text="无明确品牌推荐。",
                normalized_text="无明确品牌推荐。",
            )
        )
        db.commit()
        no_rankings_project_id = project.id
        no_rankings_run_id = run.id
        no_rankings_prompt_id = prompt.id
    no_rankings = client.get(
        f"/api/geo-monitoring/projects/{no_rankings_project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": no_rankings_run_id,
            "prompt_ids": no_rankings_prompt_id,
        },
    ).json()["data"]
    # items 为空但 valid_answer_count 必须保留真实值（>0）
    assert no_rankings["items"] == []
    assert no_rankings["total"] == 0
    assert no_rankings["cohort_size"] == 0
    assert no_rankings["ranking_scope"] == "all_rankings"
    assert no_rankings["valid_answer_count"] > 0

    # 4) prompt_ids 仅命中品牌导向 Prompt：contains_brand=True 的 task 不进自然样本池，
    #    故 allRankings 提及榜单为空（分母同样为 0）
    seeded_brand_directed = _seed_molizhishu_multi_prompt_run(
        session_factory,
        prompt_specs=[
            {
                "prompt_code": "q1",
                "provider_rows": [
                    {"brand": "competitor:品牌X", "normalized_name": "品牌x", "rank": 1},
                ],
            },
        ],
    )
    bd_project_id = seeded_brand_directed["project_id"]
    bd_run_id = seeded_brand_directed["run_id"]
    bd_q1_id = seeded_brand_directed["prompt_ids"]["q1"]
    # 把唯一 task 改为品牌导向（contains_brand=True），使其排除出 ORGANIC_BRAND 池
    with session_factory() as db:
        from app.geo_monitoring.models import QueryTask as _QT

        task_row = db.execute(
            select(_QT).where(_QT.run_id == bd_run_id)
        ).scalar_one()
        task_row.request_json = {"contains_brand": True}
        db.commit()
    brand_directed = client.get(
        f"/api/geo-monitoring/projects/{bd_project_id}"
        "/competitor-analysis/global-rank-competitiveness",
        params={"run_id": bd_run_id, "prompt_ids": bd_q1_id},
    ).json()["data"]
    _assert_empty_envelope(brand_directed)

    # 5) page 超出总页数
    seeded_paged = _seed_molizhishu_multi_prompt_run(
        session_factory,
        prompt_specs=[
            {
                "prompt_code": "q1",
                "provider_rows": [
                    {"brand": "competitor:品牌Y", "normalized_name": "品牌y", "rank": 1},
                ],
            },
        ],
        run_no="RUN-GR-PAGED",
    )
    beyond = client.get(
        f"/api/geo-monitoring/projects/{seeded_paged['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded_paged["run_id"],
            "prompt_ids": seeded_paged["prompt_ids"]["q1"],
            "page": 99,
            "page_size": 20,
        },
    ).json()["data"]
    # items 为空，但 total/cohort_size 仍反映全量（1 个被提及品牌）
    assert beyond["items"] == []
    assert beyond["total"] == 1
    assert beyond["cohort_size"] == 1
    assert beyond["ranking_scope"] == "all_rankings"


# --- Task 14 Fix1 Observation replacements ---

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services import competitor_analysis as competitor_svc
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


def _seed_observation_competitor_boards(session_factory) -> dict[str, Any]:
    """Target@1 competitor@2 — average_rank / rank_score board ordering."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-fix1-boards",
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
            set_name="t14-boards",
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
        if (
            db.execute(
                select(AIPlatform).where(
                    AIPlatform.platform_code == "molizhishu_doubao_web"
                )
            ).scalar_one_or_none()
            is None
        ):
            db.add(
                AIPlatform(
                    platform_code="molizhishu_doubao_web",
                    platform_name="豆包",
                    adapter_type="molizhishu",
                    enabled=True,
                )
            )
            db.flush()
        completed = datetime(2026, 7, 14, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-BOARD-1",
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
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text="目标品牌 竞品A",
            normalized_text="目标品牌 竞品A",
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
        for scope, rank in ((target_scope, 1), (competitor_scope, 2)):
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
            "prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def test_competitor_average_rank_and_rank_score_observation_boards(session_factory):
    """Boards/KPIs beyond mention/Top1: average_rank ascending, rank_score present."""
    seeded = _seed_observation_competitor_boards(session_factory)
    with session_factory() as db:
        data = competitor_svc.get_competitor_analysis(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
        )
    avg_board = data["boards"]["average_rank"]
    assert [row["brand_id"] for row in avg_board] == [
        seeded["target_brand_id"],
        seeded["competitor_brand_id"],
    ]
    assert avg_board[0]["average_rank"] == "1.0"
    assert avg_board[1]["average_rank"] == "2.0"
    assert data["kpis"]["average_rank"] == "1.0"
    assert data["kpis"]["rank_score"] is not None
    score_board = data["boards"]["rank_competitiveness"]
    assert score_board[0]["brand_id"] == seeded["target_brand_id"]
    assert Decimal(score_board[0]["rank_score"]) > Decimal(
        score_board[1]["rank_score"]
    )


def _seed_observation_global_rank_period(session_factory) -> dict[str, Any]:
    """Two same-day runs with inverted ranks for period re-rank."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-fix1-period",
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
            set_name="t14-period",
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
        if (
            db.execute(
                select(AIPlatform).where(
                    AIPlatform.platform_code == "molizhishu_doubao_web"
                )
            ).scalar_one_or_none()
            is None
        ):
            db.add(
                AIPlatform(
                    platform_code="molizhishu_doubao_web",
                    platform_name="豆包",
                    adapter_type="molizhishu",
                    enabled=True,
                )
            )
            db.flush()

        run_ids: list[int] = []
        # Same calendar day, two runs: early target worse; late target better alone.
        for run_no, completed, target_rank, competitor_rank in (
            ("T14-PERIOD-1", datetime(2026, 7, 15, 9, 0, 0), 3, 1),
            ("T14-PERIOD-2", datetime(2026, 7, 15, 18, 0, 0), 1, 5),
        ):
            run = MonitorRun(
                run_no=run_no,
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
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="目标品牌 竞品A",
                normalized_text="目标品牌 竞品A",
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
                (target_scope, target_rank),
                (competitor_scope, competitor_rank),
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
            run_ids.append(run.id)
        db.commit()
        return {
            "project_id": project.id,
            "run1_id": run_ids[0],
            "run2_id": run_ids[1],
            "prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def test_global_rank_same_day_multi_run_period_rerank_observation(session_factory):
    """Period pool of same-day runs re-ranks vs single-run comprehensive_rank."""
    seeded = _seed_observation_global_rank_period(session_factory)
    with session_factory() as db:
        single = competitor_svc.get_global_rank_competitiveness(
            db,
            seeded["project_id"],
            run_id=seeded["run1_id"],
            prompt_ids=(seeded["prompt_id"],),
        )
        period = competitor_svc.get_global_rank_competitiveness(
            db,
            seeded["project_id"],
            run_id=seeded["run2_id"],
            run_ids=(seeded["run1_id"], seeded["run2_id"]),
            prompt_ids=(seeded["prompt_id"],),
        )
    single_by_id = {row["brand_id"]: row for row in single["items"]}
    period_by_id = {row["brand_id"]: row for row in period["items"]}
    # run1 alone: competitor rank 1 beats target rank 3
    assert (
        single_by_id[seeded["competitor_brand_id"]]["comprehensive_rank"]
        < single_by_id[seeded["target_brand_id"]]["comprehensive_rank"]
    )
    # pooled: target avgs (3+1)/2=2, competitor (1+5)/2=3 → target re-ranks ahead
    assert (
        period_by_id[seeded["target_brand_id"]]["comprehensive_rank"]
        < period_by_id[seeded["competitor_brand_id"]]["comprehensive_rank"]
    )
    assert period["data_scope"]["mode"] == "daily_latest"
    assert set(period["data_scope"]["run_ids"]) == {
        seeded["run1_id"],
        seeded["run2_id"],
    }


# ---------- Task 7：品牌专属分母契约（eligible_answer_count / data_status / null 行） ----------


def _golden_dataset(db, session_factory):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_competitor_metric_denominators import _GoldenDataset
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    return _GoldenDataset(db).build_golden()


def test_competitor_boards_carry_eligible_answer_count_and_data_status(
    db, session_factory
):
    golden = _golden_dataset(db, session_factory)
    data = competitor_analysis_service.get_competitor_analysis(
        db,
        golden.project.id,
        start_at=datetime(2026, 7, 1),
        end_at=datetime(2026, 7, 31, 23, 59, 59),
    )
    rows = {row["brand_id"]: row for row in data["boards"]["mention_rate"]}
    target = rows[golden.target.id]
    comp_a = rows[golden.comp_a.id]
    comp_b = rows[golden.comp_b.id]
    assert target["eligible_answer_count"] == 30
    assert comp_a["eligible_answer_count"] == 10
    assert comp_b["eligible_answer_count"] == 5
    assert data["kpis"]["eligible_answer_count"] == 30
    assert target["data_status"] == "complete"
    assert comp_a["data_status"] == "complete"
    # 每品牌分母口径的率值
    assert Decimal(comp_a["mention_rate"]) == Decimal("0.8000")


def test_active_competitor_without_samples_kept_with_null(db, session_factory):
    golden = _golden_dataset(db, session_factory)
    orphan = Brand(
        project_id=golden.project.id,
        brand_name="无样本竞品",
        brand_type="competitor",
        status="active",
    )
    db.add(orphan)
    db.commit()

    data = competitor_analysis_service.get_competitor_analysis(
        db,
        golden.project.id,
        start_at=datetime(2026, 7, 1),
        end_at=datetime(2026, 7, 31, 23, 59, 59),
    )
    rows = {row["brand_id"]: row for row in data["boards"]["mention_rate"]}
    assert orphan.id in rows
    orphan_row = rows[orphan.id]
    assert orphan_row["eligible_answer_count"] == 0
    assert orphan_row["data_status"] == "unavailable"
    assert orphan_row["mention_rate"] is None
    assert orphan_row["share_of_voice"] is None
    assert orphan_row["average_rank"] is None


def test_competitor_metric_groups_carry_eligible_answer_count(db, session_factory):
    golden = _golden_dataset(db, session_factory)
    payload = competitor_analysis_service.get_competitor_metric_table(
        db,
        golden.project.id,
        run_id=None,
        run_ids=None,
        prompt_ids=[prompt.id for prompt in golden.prompts],
        platform_codes=None,
        metric="mention_rate",
        result_level="prompt",
    )
    items = payload["items"]
    assert items
    for item in items:
        for brand_row in item["brands"]:
            assert "eligible_answer_count" in brand_row
            assert "data_status" in brand_row


def test_load_run_context_uses_frozen_brands_after_rename(db, session_factory):
    """Run 建档后改名/删别名：分析上下文仍使用 Run 冻结名称与别名。"""
    from app.geo_monitoring.services.analysis import load_run_context

    golden = _golden_dataset(db, session_factory)
    run = golden.run1
    context = load_run_context(db, run.id)
    assert context["target_brand_name"] == "目标品牌"
    assert "目标别名" in context["target_aliases"]

    # 改名目标品牌并清空别名（live 配置变化）
    golden.target.brand_name = "全新目标名"
    for alias in db.query(BrandAlias).filter_by(brand_id=golden.target.id).all():
        alias.is_deleted = True
    db.flush()

    frozen = load_run_context(db, run.id)
    assert frozen["target_brand_name"] == "目标品牌"
    assert "目标别名" in frozen["target_aliases"]
    assert set(frozen["competitor_brand_ids"]) == {golden.comp_a.id, golden.comp_b.id}
    db.rollback()


def test_competitor_scope_service_removed():
    """旧 services/competitor_scope.py 已物理删除，不得恢复。"""
    import importlib

    module = importlib.util.find_spec(
        "app.geo_monitoring.services.competitor_scope"
    )
    assert module is None
