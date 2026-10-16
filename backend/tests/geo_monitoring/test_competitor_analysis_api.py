"""Task P0-5：竞品分析页面级接口测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.core.exceptions import BusinessException
from app.geo_monitoring.schemas import (
    CompetitorAnalysisOut,
    GlobalBrandRankingItemRead,
    GlobalBrandRankingPageRead,
)
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import _seed_run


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


@pytest.fixture
def analyzed_competitor_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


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


# ---------------------------------------------------------------------------
# average_rank 榜单契约：仅目标品牌 + 当前项目竞品，按平均排名升序、空值居后，
# 排除无关/未配置品牌；以及移除 data.trends 字段。
# ---------------------------------------------------------------------------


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


def test_competitor_analysis_schema_has_no_trends_field():
    assert "trends" not in CompetitorAnalysisOut.model_fields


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


def test_competitor_analysis_schema_has_no_global_rank_field():
    assert "global_rank_competitiveness" not in CompetitorAnalysisOut.model_fields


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
