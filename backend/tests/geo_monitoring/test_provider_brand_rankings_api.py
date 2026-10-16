"""模力指数第三方品牌排名聚合接口测试。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)


def test_provider_brand_rankings_reject_inverted_time_range(session_factory, client):
    seeded = _seed_observation_provider_rankings(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-09T00:00:00",
        },
    ).json()
    assert response["code"] == 422


# ---------------------------------------------------------------------------
# Task 4 fix: list → resolve_metric_scope；trends 仍用 history
# ---------------------------------------------------------------------------


def test_provider_brand_rankings_time_window_uses_compatible_cohort_anchored_latest_official(
    session_factory, client
):
    """仅时间窗走 compatible_cohort：锚到窗口内最新 fact 候选 Run（可为 official），
    并按锚点来源收窄 cohort；历史 molizhishu 旧 Run（来源不一致）不进入。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    with session_factory() as db:
        anchor_run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        official = MonitorRun(
            run_no="RUN-PBR-METRIC-OFFICIAL-FACT",
            project_id=seeded["project_id"],
            prompt_set_id=anchor_run.prompt_set_id,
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
            completed_at=datetime(2026, 7, 11, 12, 0, 0),
            finished_at=datetime(2026, 7, 11, 12, 0, 0),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(official)
        db.flush()
        official_id = official.id
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-31T23:59:59",
        },
    ).json()["data"]
    assert response["data_scope"]["mode"] == "compatible_cohort"
    # metric：锚到更新的 official，并按该来源收窄；molizhishu 旧 Run 版本不兼容 → 不进入 cohort
    assert response["data_scope"]["anchor_run_id"] == official_id
    assert response["data_scope"]["run_ids"] == [official_id]
    assert response["data_scope"]["collection_source"] == "official"
    assert seeded["run_id"] not in response["data_scope"]["run_ids"]
    assert response["run_id"] == official_id


def test_provider_brand_ranking_trends_empty_window_with_anchor_returns_empty_series(
    session_factory, client
):
    """history 锚点（fact Run）+ 窗外空 selection：series=[]，不得扫同版本全部 Run。"""
    seeded = _seed_observation_two_runs_for_trends(session_factory)

    trends = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={
            "brand_key": "目标品牌",
            "run_id": seeded["run1_id"],
            "start_at": "2026-08-01T00:00:00",
            "end_at": "2026-08-31T23:59:59",
        },
    ).json()["data"]
    assert trends["series"] == []
    assert trends["data_scope"]["run_ids"] == []
    # 锚点仍是 fact Run：校验通过并作为版本锚；窗口内无 Run → 空 compatible_cohort
    assert trends["data_scope"]["anchor_run_id"] == seeded["run1_id"]
    assert trends["data_scope"]["mode"] == "compatible_cohort"
# --- Task 14 Observation cutover ---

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
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


def _seed_observation_provider_rankings(session_factory) -> dict[str, Any]:
    """Molizhishu Observation facts: target@1, competitor@2, provider-only@3."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-provider",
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
        unobserved = Brand(
            project_id=project.id,
            brand_name="未观测竞品",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor, unobserved])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t14",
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
        platform = AIPlatform(
            platform_code="molizhishu_doubao_web",
            platform_name="豆包",
            adapter_type="molizhishu",
            enabled=True,
        )
        db.add(platform)
        db.flush()
        completed = datetime(2026, 7, 10, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-PBR-1",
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
            raw_text="目标品牌 竞品A 未知品牌",
            normalized_text="目标品牌 竞品A 未知品牌",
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
        for scope, rank, in_global in (
            (target_scope, 1, True),
            (competitor_scope, 2, True),
            (provider_scope, 3, True),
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
                    in_provider_global_ranking=in_global,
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
            "unobserved_brand_id": unobserved.id,
            "provider_brand_identity_id": provider_scope.brand_identity_id,
            "provider_brand_key": provider_scope.brand_key_snapshot,
        }


def test_provider_only_brand_has_identity_but_no_configured_brand_id(
    session_factory, client
):
    seeded = _seed_observation_provider_rankings(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    provider_items = [
        item for item in response["items"] if item.get("brand_id") is None
    ]
    assert provider_items, "expected at least one provider-only row"
    item = provider_items[0]
    assert item["brand_id"] is None
    assert 100_000_000_000 <= item["brand_identity_id"] <= 999_999_999_999
    assert item["brand_identity_id"] == seeded["provider_brand_identity_id"]
    assert item["is_configured"] is False


def test_comprehensive_rank_is_global_before_pagination(session_factory, client):
    seeded = _seed_observation_provider_rankings(session_factory)
    page_two = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "page": 2, "page_size": 1},
    ).json()["data"]
    assert page_two["total"] >= 2
    assert len(page_two["items"]) == 1
    assert page_two["items"][0]["comprehensive_rank"] == 2


def test_provider_rankings_observation_zero_fills_unmentioned_configured(
    session_factory, client
):
    """Configured ranking boards zero-fill; provider pool may omit unobserved."""
    seeded = _seed_observation_provider_rankings(session_factory)
    with session_factory() as db:
        from app.geo_monitoring.services.observation_scope import (
            ObservationScopeRequest,
            resolve_observation_scope,
        )
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                latest_snapshot=True,
            ),
        )
        configured = build_comprehensive_ranking(
            db, scope, ranking_scope="configured"
        )
        by_id = {row.brand_id: row for row in configured}
        assert seeded["unobserved_brand_id"] in by_id
        assert by_id[seeded["unobserved_brand_id"]].rank_observation_count == 0


def test_provider_rankings_cohort_size_and_ranking_scope(session_factory, client):
    seeded = _seed_observation_provider_rankings(session_factory)
    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_id"]],
            "page": 1,
            "page_size": 20,
        },
    ).json()["data"]
    assert data["ranking_scope"] == "all_rankings"
    assert data["cohort_size"] == data["total"]
    assert data["total"] >= 1
    provider_rows = [row for row in data["items"] if row.get("brand_id") is None]
    for row in provider_rows:
        assert row.get("brand_identity_id") is not None
        assert 100_000_000_000 <= row["brand_identity_id"] <= 999_999_999_999


def _seed_observation_provider_rankings_with_gap(session_factory) -> dict[str, Any]:
    """Molizhishu facts 使未知品牌夹在关注品牌之间：目标@4 次、未知@3 次、竞品@1 次。

    全池 mention 名次：目标=1、未知=2、竞品=3；followed 视图应保留 1 与 3（跳号）。
    geo_observation 有 UNIQUE(run_id, prompt_id, platform_code) 约束，
    故 4 条观察各用不同 prompt（同 run 同平台）。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-gap",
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
            set_name="t14gap",
            version_no="v1",
            status="active",
            prompt_count=4,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{i}",
                prompt_text="推荐景区",
                contains_brand=False,
                enabled=True,
                sort_order=i - 1,
            )
            for i in range(1, 5)
        ]
        db.add_all(prompts)
        db.flush()
        platform = AIPlatform(
            platform_code="molizhishu_doubao_web",
            platform_name="豆包",
            adapter_type="molizhishu",
            enabled=True,
        )
        db.add(platform)
        db.flush()
        completed = datetime(2026, 7, 10, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-GAP-1",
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
            expected_query_count=4,
            succeeded_tasks=1,
            valid_answer_count=4,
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

        def _add_observation(*, prompt: Prompt, brands: list[tuple[Any, int]]) -> None:
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="目标品牌 竞品A 未知品牌",
                normalized_text="目标品牌 竞品A 未知品牌",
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
            for scope, rank in brands:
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

        _add_observation(
            prompt=prompts[0],
            brands=[(target_scope, 1), (provider_scope, 2), (competitor_scope, 3)],
        )
        _add_observation(
            prompt=prompts[1], brands=[(target_scope, 1), (provider_scope, 2)]
        )
        _add_observation(
            prompt=prompts[2], brands=[(target_scope, 1), (provider_scope, 2)]
        )
        _add_observation(prompt=prompts[3], brands=[(target_scope, 1)])
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_ids": [prompt.id for prompt in prompts],
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
            "provider_brand_identity_id": provider_scope.brand_identity_id,
        }


def test_global_rank_scope_followed_returns_only_followed_brands(session_factory, client):
    """scope=followed 仅返回目标品牌与竞品：未知品牌行被过滤，total 为关注品牌数，
    名次与 all 视图同品牌行一致（保留全池名次）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": [seeded["prompt_id"]]}
    all_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params=base_params,
    ).json()["data"]
    followed = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "followed"},
    ).json()["data"]
    assert all_data["total"] == 3
    assert any(item.get("brand_id") is None for item in all_data["items"])
    assert followed["total"] == 2
    assert followed["cohort_size"] == 2
    by_id = {item["brand_id"]: item for item in followed["items"]}
    assert set(by_id) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}
    assert by_id[seeded["target_brand_id"]]["is_target"] is True
    assert by_id[seeded["competitor_brand_id"]]["is_followed_competitor"] is True
    all_by_id = {
        item["brand_id"]: item
        for item in all_data["items"]
        if item.get("brand_id") is not None
    }
    for brand_id in (seeded["target_brand_id"], seeded["competitor_brand_id"]):
        assert by_id[brand_id]["mention_rank"] == all_by_id[brand_id]["mention_rank"]
        assert (
            by_id[brand_id]["comprehensive_rank"]
            == all_by_id[brand_id]["comprehensive_rank"]
        )


def test_global_rank_scope_followed_keeps_global_ranks_with_gaps(session_factory, client):
    """followed 视图保留全池 mention_rank：未知品牌占中间名次，关注品牌名次跳号。"""
    seeded = _seed_observation_provider_rankings_with_gap(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": seeded["prompt_ids"]}
    followed = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "followed"},
    ).json()["data"]
    by_id = {item["brand_id"]: item for item in followed["items"]}
    assert set(by_id) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}
    # 全池名次：目标=1、未知=2、竞品=3；过滤未知后目标=1、竞品=3（跳号保留）
    assert by_id[seeded["target_brand_id"]]["mention_rank"] == 1
    assert by_id[seeded["competitor_brand_id"]]["mention_rank"] == 3
    assert by_id[seeded["target_brand_id"]]["comprehensive_rank"] == 1


def test_global_rank_scope_all_equals_default(session_factory, client):
    """scope=all 显式传入与不传 scope 响应完全一致（默认值回归）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {"run_id": seeded["run_id"], "prompt_ids": [seeded["prompt_id"]]}
    default_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params=base_params,
    ).json()["data"]
    all_data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "scope": "all"},
    ).json()["data"]
    assert default_data == all_data


def test_global_rank_scope_followed_pagination(session_factory, client):
    """followed 视图在过滤后再分页：total 为关注品牌数，两页各 1 行。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    base_params = {
        "run_id": seeded["run_id"],
        "prompt_ids": [seeded["prompt_id"]],
        "scope": "followed",
    }
    page1 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "page": 1, "page_size": 1},
    ).json()["data"]
    page2 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={**base_params, "page": 2, "page_size": 1},
    ).json()["data"]
    assert page1["total"] == 2
    assert len(page1["items"]) == 1
    assert len(page2["items"]) == 1
    page_ids = [page1["items"][0]["brand_id"], page2["items"][0]["brand_id"]]
    assert set(page_ids) == {seeded["target_brand_id"], seeded["competitor_brand_id"]}


def test_global_rank_scope_invalid_value_rejected(session_factory, client):
    """scope 枚举外值（如 abc）由 FastAPI 校验，统一响应体 code=422。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_id"]],
            "scope": "abc",
        },
    )
    # 项目约定：参数校验错误以 HTTP 200 + 响应体 code=422 表达
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_global_rank_scope_followed_excludes_deleted_followed_brand(
    session_factory, client
):
    """关注品牌被软删后不进入 followed 视图（与 is_target/is_followed_competitor 标签同源）。"""
    seeded = _seed_observation_provider_rankings(session_factory)
    with session_factory() as db:
        competitor = db.get(Brand, seeded["competitor_brand_id"])
        competitor.is_deleted = True
        db.commit()
    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}"
        "/competitor-analysis/global-rank-competitiveness",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_id"]],
            "scope": "followed",
        },
    ).json()["data"]
    assert data["total"] == 1
    assert [item["brand_id"] for item in data["items"]] == [
        seeded["target_brand_id"]
    ]


def test_competitor_mention_topn_matches_dashboard_overview(session_factory, client):
    seeded = _seed_observation_provider_rankings(session_factory)
    overview = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    with session_factory() as db:
        from app.geo_monitoring.services import competitor_analysis as svc

        competitor = svc.get_competitor_analysis(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
        )
    assert overview["kpis"]["brand_mention_rate"] == competitor["kpis"]["mention_rate"]
    assert overview["kpis"]["brand_top1_mention_rate"] == competitor["kpis"]["top1_rate"]


def _seed_observation_provider_rankings_with_alias(session_factory) -> dict[str, Any]:
    """Configured target with BrandAlias frozen into BrandIdentityAlias."""
    from app.geo_monitoring.models import BrandAlias

    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-fix1-alias",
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
        db.add(
            BrandAlias(
                brand_id=target.id,
                alias_name="目标品牌别名",
                match_mode="contains",
                enabled=True,
            )
        )
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t14-alias",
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
        platform = AIPlatform(
            platform_code="molizhishu_doubao_web",
            platform_name="豆包",
            adapter_type="molizhishu",
            enabled=True,
        )
        db.add(platform)
        db.flush()
        completed = datetime(2026, 7, 11, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-ALIAS-1",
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
            "target_brand_id": target.id,
            "alias_brand_key": "目标品牌别名",
            "canonical_brand_key": "目标品牌",
        }


def test_provider_brand_rankings_brand_key_matches_configured_alias_observation(
    session_factory, client
):
    """brand_key must hit BrandIdentityAlias / RunBrandScope aliases of configured brands."""
    seeded = _seed_observation_provider_rankings_with_alias(session_factory)
    by_alias = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "brand_key": seeded["alias_brand_key"],
        },
    ).json()["data"]
    assert by_alias["total"] == 1
    assert by_alias["items"][0]["brand_id"] == seeded["target_brand_id"]
    assert by_alias["items"][0]["is_configured"] is True

    by_canonical = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "brand_key": seeded["canonical_brand_key"],
        },
    ).json()["data"]
    assert by_canonical["total"] == 1
    assert by_canonical["items"][0]["brand_id"] == seeded["target_brand_id"]


def _seed_observation_two_runs_for_trends(session_factory) -> dict[str, Any]:
    """Two molizhishu runs: target average ranks 1 then 3."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-fix1-trends",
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
            set_name="t14-trends",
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
        platform = AIPlatform(
            platform_code="molizhishu_doubao_web",
            platform_name="豆包",
            adapter_type="molizhishu",
            enabled=True,
        )
        db.add(platform)
        db.flush()

        run_ids: list[int] = []
        for run_no, completed, target_rank, competitor_rank in (
            ("T14-TREND-1", datetime(2026, 7, 12, 10, 0, 0), 1, 2),
            ("T14-TREND-2", datetime(2026, 7, 13, 10, 0, 0), 3, 1),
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


def test_provider_brand_ranking_trends_observation_series(session_factory, client):
    """ObservationBrand.rank_no trends: one series point per run."""
    seeded = _seed_observation_two_runs_for_trends(session_factory)
    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌", "run_id": seeded["run2_id"]},
    ).json()["data"]
    by_run = {point["run_id"]: point for point in data["series"]}
    assert by_run[seeded["run1_id"]]["average_rank"] == "1.0"
    assert by_run[seeded["run2_id"]]["average_rank"] == "3.0"
    assert by_run[seeded["run1_id"]]["observation_count"] == 1
    assert by_run[seeded["run2_id"]]["observation_count"] == 1
