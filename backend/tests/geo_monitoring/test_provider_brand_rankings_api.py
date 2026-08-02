"""模力指数第三方品牌排名聚合接口测试。"""

from __future__ import annotations

import pytest

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services import (
    provider_brand_analysis as provider_brand_service,
)
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service


def _seed_molizhishu_rankings_run(
    session_factory,
    *,
    run_no: str = "RUN-PBR",
    completed_at: datetime | None = None,
) -> dict[str, Any]:
    with session_factory() as db:
        project = MonitorProject(project_name="第三方排名", status="active")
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
        existing_platform = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
        ).scalar_one_or_none()
        if existing_platform is None:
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
        now = completed_at or datetime.now(timezone.utc)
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
            completed_at=now,
            finished_at=now,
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
            idempotency_key=run_no,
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
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        # 三条排名观测：目标(1)、已配置竞品(2)、未知品牌(3)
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
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
            "prompt_id": prompt.id,
            "prompt_set_id": prompt_set.id,
            "answer_id": answer.id,
        }


def _add_second_prompt_answer(session_factory, seeded: dict[str, Any]) -> int:
    """Task 2 Step 1：在已 seed 的项目与 Run 下追加第二个 Prompt / QueryTask / Answer，
    并写入一条仅在 allRankings 中出现、未被第一个 Prompt 观察到的「仅第二题品牌」排名。

    helper 只追加数据，不返回任何断言；返回新 Prompt 的 id，供调用方按 prompt_ids 过滤。
    """
    with session_factory() as db:
        prompt = Prompt(
            prompt_set_id=seeded["prompt_set_id"],
            prompt_code="q2",
            prompt_text="第二个自然问题",
            contains_brand=False,
        )
        db.add(prompt)
        db.flush()
        task = QueryTask(
            run_id=seeded["run_id"],
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key=f"RUN-PBR-Q2-{prompt.id}",
            status="success",
            request_json={"contains_brand": False},
        )
        db.add(task)
        db.flush()
        now = datetime.now(timezone.utc)
        answer = Answer(
            task_id=task.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt.id,
            raw_text="第二个回答。",
            normalized_text="第二个回答。",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=None,
                provider_brand_name="仅第二题品牌",
                normalized_brand_name="仅第二题品牌",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=1,
                effective_rank=1,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()
        return prompt.id


def _add_run_with_target_rank(
    session_factory,
    seeded: dict[str, Any],
    *,
    run_no: str,
    target_rank: int,
    completed_at: datetime | None = None,
) -> int:
    """在同一项目下追加一个 molizhishu run，目标品牌排名为 target_rank。"""
    with session_factory() as db:
        now = completed_at or datetime.now(timezone.utc)
        run = MonitorRun(
            run_no=run_no,
            project_id=seeded["project_id"],
            prompt_set_id=seeded["prompt_set_id"],
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=now,
            finished_at=now,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        task = QueryTask(
            run_id=run.id,
            prompt_id=seeded["prompt_id"],
            platform_code="molizhishu_doubao_web",
            idempotency_key=run_no,
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=seeded["prompt_id"],
            raw_text="回答二",
            normalized_text="回答二",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=seeded["target_brand_id"],
                provider_brand_name="目标品牌",
                normalized_brand_name="目标品牌",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=target_rank,
                effective_rank=target_rank,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()
        return run.id


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_include_unknown_and_configured(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    by_key = {item["brand_key"]: item for item in response["items"]}
    # 未知品牌：brand_id=null，is_configured=false，但仍有 average_rank/TopN/observation_count
    unknown = by_key["未知品牌"]
    assert unknown["brand_id"] is None
    assert unknown["is_configured"] is False
    assert unknown["is_target"] is False
    assert unknown["average_rank"] == "3.0"
    assert unknown["observation_count"] == 1
    # 已配置竞品
    competitor = by_key["竞品a"]
    assert competitor["brand_id"] == seeded["competitor_brand_id"]
    assert competitor["is_configured"] is True
    # 目标品牌
    target = by_key["目标品牌"]
    assert target["is_target"] is True
    assert target["average_rank"] == "1.0"
    assert target["top1_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_supports_brand_key_and_pagination(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    # brand_key 过滤
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "brand_key": "未知品牌"},
    ).json()["data"]
    assert len(response["items"]) == 1
    assert response["items"][0]["brand_key"] == "未知品牌"
    assert response["total"] == 1
    # 分页：page_size=1 → 仅 1 条
    paged = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "page": 1, "page_size": 1},
    ).json()["data"]
    assert len(paged["items"]) == 1
    assert paged["page"] == 1
    assert paged["page_size"] == 1
    assert paged["total"] == 3


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_analysis_exposes_rank_source_for_molizhishu(session_factory):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    # 旧公开概览路由已替换为精简 /competitor-analysis；rank_source 仍由内部
    # get_competitor_analysis 字段保留，验证它反映运行采集来源（即使无 PlatformAnalysis）。
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_analysis(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
        )
    assert data["rank_source"] == "molizhishu"


def test_provider_brand_rankings_reject_inverted_time_range(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-09T00:00:00",
        },
    ).json()
    assert response["code"] == 422


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_default_run_prefers_latest_molizhishu_over_official(session_factory, client):
    """缺省 run 必须取最新模力指数 Run：最新 Run 为 official、次新为 molizhishu 时，
    榜单与趋势都应返回 molizhishu 数据，而非误判 rank_source=local 与空序列。"""
    from datetime import datetime, timezone

    seeded = _seed_molizhishu_rankings_run(session_factory)  # 模力指数 run（较旧，含目标 rank 1）
    # 追加一个更新的官方 run（更高 id、已分析），无 provider 排名
    with session_factory() as db:
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "qwen")
            ).scalar_one_or_none()
            is None
        ):
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="qwen",
                    model_name="qwen",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        official_run = MonitorRun(
            run_no="RUN-OFFICIAL-NEWER",
            project_id=seeded["project_id"],
            prompt_set_id=seeded["prompt_set_id"],
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(official_run)
        db.flush()
        now = datetime.now(timezone.utc)
        off_task = QueryTask(
            run_id=official_run.id,
            prompt_id=seeded["prompt_id"],
            platform_code="qwen",
            idempotency_key="RUN-OFFICIAL-NEWER",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(off_task)
        db.flush()
        db.add(
            Answer(
                task_id=off_task.id,
                platform_code="qwen",
                prompt_id=seeded["prompt_id"],
                raw_text="官方回答",
                normalized_text="官方回答",
                collected_at=now,
            )
        )
        db.commit()

    # 榜单默认（无 run_id）→ 选最新 molizhishu run，返回目标品牌
    items = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings"
    ).json()["data"]
    assert items["rank_source"] == "molizhishu"
    assert any(item["brand_key"] == "目标品牌" for item in items["items"])

    # 趋势默认（无 run_id）→ 锚定最新 molizhishu run，序列含该 run
    trends = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
    ).json()["data"]
    assert trends["rank_source"] == "molizhishu"
    assert any(point["run_id"] == seeded["run_id"] for point in trends["series"])


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_aggregate_from_raw_effective_rank(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(
        session_factory, completed_at=datetime(2026, 6, 1, 12, 0, 0)
    )
    # 同项目下追加第二个 run，目标 effective_rank=3 → 趋势按 run 聚合，
    # 每个 run 的 average_rank 直接取原始 effective_rank，不跨 run 再平均。
    run2_id = _add_run_with_target_rank(
        session_factory,
        seeded,
        run_no="RUN-PBR-2",
        target_rank=3,
        completed_at=datetime(2026, 6, 2, 12, 0, 0),
    )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    by_run = {point["run_id"]: point for point in response["series"]}
    assert by_run[seeded["run_id"]]["average_rank"] == "1.0"
    assert by_run[run2_id]["average_rank"] == "3.0"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_isolate_by_prompt_set_version(
    session_factory, client
):
    """趋势必须限定同一 prompt_set_version，跨版本 run 不混合。"""
    from datetime import datetime, timezone

    seeded = _seed_molizhishu_rankings_run(
        session_factory, completed_at=datetime(2026, 6, 10, 12, 0, 0)
    )  # v1，目标 rank 1

    # 同项目新增 v2 prompt_set + run（目标 rank 5）；v2 用 draft 规避
    # “每项目仅一个 active prompt_set” 的部分唯一索引，trends 只按 run.prompt_set_version 过滤
    with session_factory() as db:
        prompt_set_v2 = PromptSet(
            project_id=seeded["project_id"],
            set_name="集v2",
            version_no="v2",
            status="draft",
        )
        db.add(prompt_set_v2)
        db.flush()
        prompt_v2 = Prompt(
            prompt_set_id=prompt_set_v2.id, prompt_code="qv2", prompt_text="qv2"
        )
        db.add(prompt_v2)
        db.flush()
        now = datetime(2026, 6, 11, 12, 0, 0)
        run_v2 = MonitorRun(
            run_no="RUN-PBR-V2",
            project_id=seeded["project_id"],
            prompt_set_id=prompt_set_v2.id,
            prompt_set_version="v2",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=now,
            finished_at=now,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run_v2)
        db.flush()
        task_v2 = QueryTask(
            run_id=run_v2.id,
            prompt_id=prompt_v2.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-V2",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_v2)
        db.flush()
        answer_v2 = Answer(
            task_id=task_v2.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_v2.id,
            raw_text="回答v2",
            normalized_text="回答v2",
            collected_at=now,
        )
        db.add(answer_v2)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_v2.id,
                provider_name="molizhishu",
                brand_id=seeded["target_brand_id"],
                provider_brand_name="目标品牌",
                normalized_brand_name="目标品牌",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=5,
                effective_rank=5,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()
        run_v2_id = run_v2.id

    # 以 v1 run 锚定 → 趋势只含 v1，不混入 v2
    anchored_v1 = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌", "run_id": seeded["run_id"]},
    ).json()["data"]
    assert anchored_v1["prompt_set_version"] == "v1"
    v1_run_ids = {point["run_id"] for point in anchored_v1["series"]}
    assert seeded["run_id"] in v1_run_ids
    assert run_v2_id not in v1_run_ids

    # 缺省锚点取最新模力指数 run（v2）→ 趋势只含 v2
    latest = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
    ).json()["data"]
    assert latest["prompt_set_version"] == "v2"
    latest_run_ids = {point["run_id"] for point in latest["series"]}
    assert run_v2_id in latest_run_ids
    assert seeded["run_id"] not in latest_run_ids


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_dedup_per_answer_for_configured_brand(
    session_factory, client
):
    """同 Answer 下同 brand_id、不同 normalized_brand_name 仅计一次，取 min(effective_rank)。"""
    seeded = _seed_molizhishu_rankings_run(session_factory)
    # 在同一 answer 下追加一条同 brand_id 不同 normalized_brand_name 的排名（rank 4）
    with session_factory() as db:
        answer = db.get(Answer, seeded["answer_id"])
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=seeded["competitor_brand_id"],
                provider_brand_name="竞品A别名",
                normalized_brand_name="竞品a别名",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=4,
                effective_rank=4,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]

    configured = next(
        item
        for item in response["items"]
        if item["brand_id"] == seeded["competitor_brand_id"]
    )
    assert configured["rank_observation_count"] == 1
    assert configured["average_rank"] == "2.0"
    assert configured["rank_coverage_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_preserve_comprehensive_rank_after_pagination(
    session_factory, client
):
    """分页后 comprehensive_rank 保持全局名次，不因分页重新编号；total 反映完整集合。"""
    seeded = _seed_molizhishu_rankings_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "page": 2, "page_size": 1},
    ).json()["data"]
    assert response["total"] == 3
    assert len(response["items"]) == 1
    item = response["items"][0]
    assert item["comprehensive_rank"] == 2


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_keyword_filter_matches_configured_and_unknown(
    session_factory, client
):
    """keyword 过滤 haystack = brand_name + provider_brand_name（大小写不敏感子串）。

    覆盖两类品牌：配置竞品（Task 1 把 provider_brand_name 置 None，Task 2 富化回观察到的
    归一化名 "竞品a"），以及未知品牌（Task 1 直接以 normalized_brand_name 填 provider_brand_name）。
    """
    seeded = _seed_molizhishu_rankings_run(session_factory)

    # 1) keyword 命中配置竞品：Brand.brand_name="竞品A"，provider_brand_name="竞品a"。
    configured_resp = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "keyword": "竞品"},
    ).json()["data"]
    configured_keys = {item["brand_key"] for item in configured_resp["items"]}
    assert "竞品a" in configured_keys

    # 2) 大小写不敏感：传入大写形式 "竞品A"（与 brand_name 完全一致、与 provider_brand_name
    #    仅大小写差异），仍应命中。
    case_resp = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "keyword": "竞品A"},
    ).json()["data"]
    case_keys = {item["brand_key"] for item in case_resp["items"]}
    assert "竞品a" in case_keys

    # 3) keyword 命中未知品牌：brand_name=provider_brand_name="未知品牌"。
    unknown_resp = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "keyword": "未知"},
    ).json()["data"]
    unknown_keys = {item["brand_key"] for item in unknown_resp["items"]}
    assert "未知品牌" in unknown_keys


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_aggregation_not_truncated_for_many_unknown_brands(
    session_factory, client
):
    """超过 200 个未知品牌时，聚合（与竞品榜补入）不得静默截断。"""
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_provider_brand_rankings,
    )

    seeded = _seed_molizhishu_rankings_run(session_factory)
    unknown_count = 205
    with session_factory() as db:
        answer = db.get(Answer, seeded["answer_id"])
        db.add_all(
            [
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=None,
                    provider_brand_name=f"未知{i}",
                    normalized_brand_name=f"未知{i}",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=i + 10,
                    effective_rank=i + 10,
                    effective_rank_source="all_rankings",
                )
                for i in range(unknown_count)
            ]
        )
        db.commit()

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        items = aggregate_provider_brand_rankings(
            db,
            project_id=run.project_id,
            run_id=run.id,
            platform_codes=None,
            start_at=None,
            end_at=None,
        )
    # 目标 + 已配置竞品 + 初始未知品牌 + 205 新未知品牌，全部返回，不被任何上限截断
    assert len(items) == unknown_count + 3
    unknown_items = [item for item in items if not item["is_configured"]]
    assert len(unknown_items) == unknown_count + 1

    # 公共榜单分页 total 也应反映完整数量
    paged = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "page": 1, "page_size": 50},
    ).json()["data"]
    assert paged["total"] == unknown_count + 3
    assert len(paged["items"]) == 50


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_denominator_uses_is_valid_answer_scope(
    session_factory, client
):
    """P1.1：rank_coverage_rate 分母必须是 ``is_valid_answer`` 口径下的有效回答数
    （task success + 非空文本），在 Answer+QueryTask 范围内独立统计，不能只算
    ``有排名行 (AnswerProviderBrandRanking)`` 的回答。

    场景：项目下 2 个 valid answer，但只有 1 个写入了排名行；另一个 valid answer 没有
    排名表（视为「该品牌在该回答未被排到」）。对目标品牌：
    - observation_count = 1（被排到 1 次）
    - 分母 N = 2（按 valid answer 计）
    - rank_coverage_rate = 1/2 = "0.5000"

    旧实现把分母等同于「有排名行的 answer 数（=1）」，所以会错误返回 "1.0000"。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="分母口径", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="哪个品牌更好？"
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q2", prompt_text="另一个问题？"
        )
        db.add_all([prompt, prompt2])
        db.flush()
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        run = MonitorRun(
            run_no="RUN-PBR-DEN",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        # answer A：有排名行（目标 rank 1）
        task_a = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-DEN-A",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_a)
        db.flush()
        answer_a = Answer(
            task_id=task_a.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            collected_at=now,
        )
        db.add(answer_a)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_a.id,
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
            )
        )
        # answer B：valid answer（task success + 非空文本），但没有写入排名行
        task_b = QueryTask(
            run_id=run.id,
            prompt_id=prompt2.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-DEN-B",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_b)
        db.flush()
        db.add(
            Answer(
                task_id=task_b.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text="另一个 valid 回答，未生成排名。",
                normalized_text="另一个 valid 回答，未生成排名。",
                collected_at=now,
            )
        )
        db.commit()
        run_id = run.id
        project_id = project.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id, "brand_key": "目标品牌"},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    items = response["items"]
    assert len(items) == 1
    target_item = items[0]
    # observation_count：目标品牌只在 answer_a 被排到一次
    assert target_item["rank_observation_count"] == 1
    # 分母按 valid answer 数（answer_a + answer_b = 2），覆盖率 = 1/2
    assert target_item["rank_coverage_rate"] == "0.5000"
    # comprehensive_rank 仍稳定输出（不因分母变化丢字段）
    assert target_item["comprehensive_rank"] == 1


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_excludes_invalid_answers_from_denominator(
    session_factory, client
):
    """P1.1 补充：失败任务 / 空文本回答即便有排名行，也不应进入分母 N 与 observation_count。

    场景：1 个 valid answer（有目标品牌 rank 1 排名行）+ 1 个 failed-task answer（也写入了
    排名行，但 task_status != success）。失败回答的排名行同样不应被计入 observation_count
    （histogram 查询现在也带 task success + 文本非空条件）。
    分母 = 1，observation_count = 1，覆盖率 = "1.0000"。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="无效回答排除", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="哪个品牌更好？"
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q2", prompt_text="另一个问题？"
        )
        db.add_all([prompt, prompt2])
        db.flush()
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        run = MonitorRun(
            run_no="RUN-PBR-INVALID",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        # answer A：valid，有排名行（rank 1）
        task_a = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-INVALID-A",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_a)
        db.flush()
        answer_a = Answer(
            task_id=task_a.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            collected_at=now,
        )
        db.add(answer_a)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_a.id,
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
            )
        )
        # answer F：失败任务（task_status=failed），即便有排名行也不应被计入
        task_f = QueryTask(
            run_id=run.id,
            prompt_id=prompt2.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-INVALID-F",
            status="failed",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_f)
        db.flush()
        answer_f = Answer(
            task_id=task_f.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt.id,
            raw_text="失败回答",
            normalized_text="失败回答",
            collected_at=now,
        )
        db.add(answer_f)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_f.id,
                provider_name="molizhishu",
                brand_id=target.id,
                provider_brand_name="目标品牌",
                normalized_brand_name="目标品牌",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=2,
                effective_rank=2,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()
        run_id = run.id
        project_id = project.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id, "brand_key": "目标品牌"},
    ).json()["data"]
    items = response["items"]
    assert len(items) == 1
    target_item = items[0]
    # 失败任务的排名行不应计入 observation_count（仍为 1）
    assert target_item["rank_observation_count"] == 1
    # 分母同样不含失败任务（=1），覆盖率 = "1.0000"
    assert target_item["rank_coverage_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_brand_key_matches_any_observed_alias(
    session_factory, client
):
    """P1.2：``brand_key`` 过滤命中「配置品牌」时，应匹配该 brand_id 的任意观察别名
    或其 canonical ``brand_name``，而不只是 ``observed_keys`` 中那条 MAX 别名。

    场景：项目下目标品牌 brand_id=T，canonical brand_name="目标品牌"。两条不同回答
    各自观察到该品牌的一个别名——answer_a 观察到 "目标品牌"（与 canonical 一致），
    answer_b 观察到 "目标品牌别名"。两条排名行 brand_id 都为 T。

    断言：用任一别名作为 ``brand_key`` 查询都应返回该品牌行（不丢结果、不丢字段）。
    旧实现只比对 MAX(normalized_brand_name) 单值，因此非 MAX 别名查询会落空。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="别名匹配", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt_a = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="qa", prompt_text="Q A?"
        )
        prompt_b = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="qb", prompt_text="Q B?"
        )
        db.add_all([prompt_a, prompt_b])
        db.flush()
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        run = MonitorRun(
            run_no="RUN-PBR-ALIAS",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)

        task_a = QueryTask(
            run_id=run.id,
            prompt_id=prompt_a.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-ALIAS-A",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_a)
        db.flush()
        answer_a = Answer(
            task_id=task_a.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_a.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            collected_at=now,
        )
        db.add(answer_a)
        db.flush()
        # answer_a：观察到的 normalized_brand_name 与 canonical brand_name 一致
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_a.id,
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
            )
        )

        task_b = QueryTask(
            run_id=run.id,
            prompt_id=prompt_b.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-ALIAS-B",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_b)
        db.flush()
        answer_b = Answer(
            task_id=task_b.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_b.id,
            raw_text="另一个回答。",
            normalized_text="另一个回答。",
            collected_at=now,
        )
        db.add(answer_b)
        db.flush()
        # answer_b：观察到的别名与 canonical 不同（"目标品牌别名"），但 brand_id 仍为 T
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_b.id,
                provider_name="molizhishu",
                brand_id=target.id,
                provider_brand_name="目标品牌别名",
                normalized_brand_name="目标品牌别名",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=2,
                effective_rank=2,
                effective_rank_source="all_rankings",
            )
        )
        db.commit()
        run_id = run.id
        project_id = project.id
        target_brand_id = target.id

    # 用 canonical brand_name 查询：必须返回该品牌行
    resp_canonical = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id, "brand_key": "目标品牌"},
    ).json()["data"]
    assert len(resp_canonical["items"]) == 1
    assert resp_canonical["items"][0]["brand_id"] == target_brand_id

    # 用非 MAX 别名查询：同样必须返回该品牌行（P1.2 修复点）
    resp_alias = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings",
        params={"run_id": run_id, "brand_key": "目标品牌别名"},
    ).json()["data"]
    assert len(resp_alias["items"]) == 1, (
        "brand_key=非-MAX 别名应同样命中配置品牌；got items="
        + str(resp_alias["items"])
    )
    assert resp_alias["items"][0]["brand_id"] == target_brand_id


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_merge_aliases_for_configured_brand(
    session_factory, client
):
    """配置品牌在多 Run 下以不同 alias 出现时，按任一 alias 查询趋势都应返回完整序列，
    且同一 Answer 下同一 brand_id 的多 alias 行需按 (answer_id, brand_id) 去重，
    取 min(effective_rank)。

    场景：项目下目标品牌 brand_id=T，canonical brand_name="目标品牌"。
    - Run1：在 answer 中以 normalized_brand_name="目标品牌" 观察到，effective_rank=2。
    - Run2：在 answer 中以 normalized_brand_name="目标品牌别名" 观察到，effective_rank=4。
    - Run3：同一 answer 下该 brand_id 有两行（"目标品牌" rank 2 + "目标品牌别名" rank 5），
      去重口径下应仅计一次，average_rank = min(2,5) = 2.0。

    旧实现按 ``AnswerProviderBrandRanking.normalized_brand_name == normalized_key`` 精确过滤，
    用 "目标品牌" 查询会漏掉 Run2（Run2 全部使用别名 "目标品牌别名"），且 Run3 会按 alias
    行计 observation_count=2 而非去重后的 1。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="趋势别名合并", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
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
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        def _add_run(
            run_no: str,
            rows: list[tuple[str, int, bool]],
            *,
            completed_at: datetime,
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
                idempotency_key=run_no,
                status="success",
                request_json={"contains_brand": False},  # Task 5：严格快照
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text=f"回答 {run_no}",
                normalized_text=f"回答 {run_no}",
                collected_at=completed_at,
            )
            db.add(answer)
            db.flush()
            for normalized_name, rank, is_target in rows:
                db.add(
                    AnswerProviderBrandRanking(
                        answer_id=answer.id,
                        provider_name="molizhishu",
                        brand_id=target.id,
                        provider_brand_name=normalized_name,
                        normalized_brand_name=normalized_name,
                        is_target=is_target,
                        in_all_rankings=True,
                        in_competitor_rankings=False,
                        all_rank=rank,
                        effective_rank=rank,
                        effective_rank_source="all_rankings",
                    )
                )
            db.flush()
            return run.id

        run1_id = _add_run(
            "RUN-PBR-TREND-A1",
            [("目标品牌", 2, True)],
            completed_at=datetime(2026, 6, 20, 12, 0, 0),
        )
        run2_id = _add_run(
            "RUN-PBR-TREND-A2",
            [("目标品牌别名", 4, True)],
            completed_at=datetime(2026, 6, 21, 12, 0, 0),
        )
        # Run3：同一 answer 下 brand_id=T 的两 alias 行；模型约束每个 answer 仅一行
        # is_target=True，故第二行 is_target=False。趋势去重按 (answer_id, brand_id)，
        # 与 is_target 无关 —— 两行仍需合并为一次观测、取 min(2,5)=2。
        run3_id = _add_run(
            "RUN-PBR-TREND-A3",
            [("目标品牌", 2, True), ("目标品牌别名", 5, False)],
            completed_at=datetime(2026, 6, 22, 12, 0, 0),
        )
        db.commit()
        project_id = project.id

    # 用 canonical / alias A "目标品牌" 查询：应返回 3 个 run 的完整序列
    resp_canonical = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
    ).json()["data"]
    assert resp_canonical["rank_source"] == "molizhishu"
    by_run = {point["run_id"]: point for point in resp_canonical["series"]}
    assert set(by_run.keys()) == {run1_id, run2_id, run3_id}, (
        "brand_key=目标品牌 应覆盖该 brand_id 全部 alias 的所有 run；got="
        + str(resp_canonical["series"])
    )
    assert by_run[run1_id]["average_rank"] == "2.0"
    assert by_run[run1_id]["observation_count"] == 1
    # 旧实现用 normalized_brand_name==normalized_key 精确匹配会漏掉 Run2
    assert by_run[run2_id]["average_rank"] == "4.0"
    assert by_run[run2_id]["observation_count"] == 1
    # Run3：同一 answer 下两 alias 行去重后仅计一次，rank 取 min(2,5)=2
    assert by_run[run3_id]["average_rank"] == "2.0"
    assert by_run[run3_id]["observation_count"] == 1

    # 用 alias B "目标品牌别名" 查询：同样应返回完整 3-run 序列（同一 brand_id 的所有别名都解析）
    resp_alias = client.get(
        f"/api/geo-monitoring/projects/{project_id}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌别名"},
    ).json()["data"]
    by_run_b = {point["run_id"]: point for point in resp_alias["series"]}
    assert set(by_run_b.keys()) == {run1_id, run2_id, run3_id}
    assert by_run_b[run1_id]["average_rank"] == "2.0"
    assert by_run_b[run2_id]["average_rank"] == "4.0"
    assert by_run_b[run3_id]["average_rank"] == "2.0"
    assert by_run_b[run3_id]["observation_count"] == 1


def _seed_molizhishu_mixed_scope_run(session_factory) -> dict[str, Any]:
    """Task 9 测试公用 fixture：同一 Run 内混合 ``contains_brand`` 快照。

    - answer_organic：自然问题（``contains_brand=False``），目标品牌 rank=1；
    - answer_brand_directed：品牌导向问题（``contains_brand=True``），目标品牌 rank=1。

    两条都是 valid answer 且都写入排名行。用于断言：
    - Provider 原始排名榜（ALL_VALID）：分母=2、observation_count=2；
    - 业务综合排名（ORGANIC_BRAND）：分母=1、observation_count=1（仅自然回答）。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="混合样本池", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt_organic = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q_organic",
            prompt_text="哪个品牌更好？",
        )
        prompt_directed = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q_directed",
            prompt_text="你觉得目标品牌怎么样？",
        )
        db.add_all([prompt_organic, prompt_directed])
        db.flush()
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        run = MonitorRun(
            run_no="RUN-PBR-SCOPE-MIX",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 1, 12, 0, 0),
            finished_at=datetime(2026, 7, 1, 12, 0, 0),
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)

        # 自然回答：contains_brand=False
        task_organic = QueryTask(
            run_id=run.id,
            prompt_id=prompt_organic.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-SCOPE-MIX-ORG",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task_organic)
        db.flush()
        answer_organic = Answer(
            task_id=task_organic.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_organic.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            collected_at=now,
        )
        db.add(answer_organic)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_organic.id,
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
            )
        )

        # 品牌导向回答：contains_brand=True
        task_directed = QueryTask(
            run_id=run.id,
            prompt_id=prompt_directed.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-SCOPE-MIX-DR",
            status="success",
            request_json={"contains_brand": True},  # Task 5：严格快照
        )
        db.add(task_directed)
        db.flush()
        answer_directed = Answer(
            task_id=task_directed.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_directed.id,
            raw_text="目标品牌确实不错。",
            normalized_text="目标品牌确实不错。",
            collected_at=now,
        )
        db.add(answer_directed)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_directed.id,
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
            )
        )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
        }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_raw_path_keeps_both_organic_and_brand_directed(
    session_factory, client
):
    """Task 9：``GET /provider-brand-rankings``（ALL_VALID）必须保留全部有效回答，
    不论 ``contains_brand`` 快照取值。Provider 原始排名榜的语义就是展示 provider
    侧的全部观测，业务过滤只发生在业务综合排名路径上。
    """
    seeded = _seed_molizhishu_mixed_scope_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={"run_id": seeded["run_id"], "brand_key": "目标品牌"},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    items = response["items"]
    assert len(items) == 1
    target_item = items[0]
    # 分母 = 2（自然 + 品牌导向两条 valid answer）
    assert target_item["rank_observation_count"] == 2
    assert target_item["rank_coverage_rate"] == "1.0000"


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_raw_path_keeps_both_scopes(
    session_factory, client
):
    """Task 9：``GET /provider-brand-rankings/trends``（ALL_VALID）必须保留全部
    有效回答，品牌导向回答不应被过滤掉（Provider 原始排名诊断趋势 = ALL_VALID）。
    """
    seeded = _seed_molizhishu_mixed_scope_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌", "run_id": seeded["run_id"]},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    series = response["series"]
    assert len(series) == 1
    point = series[0]
    # 两条 valid answer 均被排到目标品牌，observation_count = 2
    assert point["observation_count"] == 2


def test_aggregate_all_observed_brand_rankings_organic_scope_excludes_brand_directed(
    session_factory,
):
    """Task 9：``aggregate_all_observed_brand_rankings`` 在 ORGANIC_BRAND 作用域下，
    必须把品牌导向回答（``contains_brand=True``）从分母和直方图中一起排除。

    场景：1 自然回答 + 1 品牌导向回答，均排到目标品牌 rank=1。
    ORGANIC_BRAND 断言：
    - 分母（valid_answer_count）= 1（仅自然）；
    - observation_count = 1；
    - rank_coverage_rate = "1.0000"。

    同时验证 denominator 与 histogram 使用同一作用域（同一 ``answer_scope`` 入参）：
    若分母走 ORGANIC_BRAND 但 histogram 走 ALL_VALID，会出现
    ``rank_coverage_rate`` > 1 的非法结果。
    """
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope

    seeded = _seed_molizhishu_mixed_scope_run(session_factory)
    with session_factory() as db:
        rows = aggregate_all_observed_brand_rankings(
            db,
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
            platform_codes=None,
            start_at=None,
            end_at=None,
            answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
        )
    target_rows = [r for r in rows if r.brand_id == seeded["target_brand_id"]]
    assert len(target_rows) == 1
    target_row = target_rows[0]
    # 分母 = 1（仅自然回答）；observation_count = 1
    assert target_row.rank_observation_count == 1
    # rank_denominator 必须与 observation 同作用域，覆盖率 = 1/1
    assert target_row.rank_coverage_rate is not None
    assert str(target_row.rank_coverage_rate) == "1.0000"


def test_aggregate_all_observed_brand_rankings_all_valid_scope_keeps_both(
    session_factory,
):
    """Task 9：``aggregate_all_observed_brand_rankings`` 在 ALL_VALID 作用域下，
    保留自然 + 品牌导向全部回答（与 Provider 原始排名榜口径一致）。
    """
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    seeded = _seed_molizhishu_mixed_scope_run(session_factory)
    with session_factory() as db:
        rows = aggregate_all_observed_brand_rankings(
            db,
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
            platform_codes=None,
            start_at=None,
            end_at=None,
            answer_scope=ProviderAnswerScope.ALL_VALID,
        )
    target_rows = [r for r in rows if r.brand_id == seeded["target_brand_id"]]
    assert len(target_rows) == 1
    target_row = target_rows[0]
    # 分母 = 2（自然 + 品牌导向）；observation_count = 2
    assert target_row.rank_observation_count == 2
    assert target_row.rank_coverage_rate is not None
    assert str(target_row.rank_coverage_rate) == "1.0000"


def test_aggregate_all_observed_brand_rankings_requires_answer_scope(session_factory):
    """Task 9：``answer_scope`` 是必填参数（无默认值），调用方必须显式选择作用域，
    避免业务路径误用全量。直接以关键字缺失方式调用应当抛 TypeError。
    """
    import inspect

    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    sig = inspect.signature(aggregate_all_observed_brand_rankings)
    assert "answer_scope" in sig.parameters
    param = sig.parameters["answer_scope"]
    # 必填：没有默认值
    assert param.default is inspect.Parameter.empty
    assert param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def _seed_molizhishu_partial_missing_snapshot_run(session_factory) -> dict[str, Any]:
    """Task 9 review fix fixture：同一 Run 内 *部分* QueryTask 缺少 contains_brand 快照。

    - task_ok / answer_ok：``request_json={"contains_brand": False}``，目标品牌 rank=1；
    - task_missing_a / answer_missing_a：``request_json=None``（null json），目标品牌 rank=1；
    - task_missing_b / answer_missing_b：``request_json={"other": "x"}``（缺 contains_brand 键），
      目标品牌 rank=1。

    三条都是 valid answer（task success + 非空文本）且都写入排名行。用于断言：
    - ORGANIC_BRAND 路径：缺失快照预检应抛 BusinessException（code=422，提示历史修复），
      而非静默把 2 条缺快照样本排除出分母；
    - ALL_VALID 路径：不预检（Provider 原始诊断榜应容忍缺失快照），三条样本全部保留。
    """
    from datetime import datetime, timezone

    from app.geo_monitoring.models import AIPlatform

    with session_factory() as db:
        project = MonitorProject(project_name="部分缺失快照", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt_ok = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q_ok", prompt_text="自然问题？"
        )
        prompt_miss_a = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q_ma", prompt_text="问题A？"
        )
        prompt_miss_b = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q_mb", prompt_text="问题B？"
        )
        db.add_all([prompt_ok, prompt_miss_a, prompt_miss_b])
        db.flush()
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
            ).scalar_one_or_none()
            is None
        ):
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
        run = MonitorRun(
            run_no="RUN-PBR-MISS-SNAP",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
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
        now = datetime.now(timezone.utc)

        def _add_task_answer(prompt, idem_key, request_json, *, run_id=run.id):
            task = QueryTask(
                run_id=run_id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                idempotency_key=idem_key,
                status="success",
                request_json=request_json,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text=f"回答 {idem_key}",
                normalized_text=f"回答 {idem_key}",
                collected_at=now,
            )
            db.add(answer)
            db.flush()
            db.add(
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
                )
            )

        # 1) 有效快照：contains_brand=False
        _add_task_answer(prompt_ok, "RUN-PBR-MISS-SNAP-OK", {"contains_brand": False})
        # 2) 缺失快照：request_json=None（null json）
        _add_task_answer(prompt_miss_a, "RUN-PBR-MISS-SNAP-MA", None)
        # 3) 缺失快照：request_json 缺 contains_brand 键
        _add_task_answer(prompt_miss_b, "RUN-PBR-MISS-SNAP-MB", {"other": "x"})
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
        }


def test_aggregate_all_observed_brand_rankings_organic_raises_on_partial_missing_snapshot(
    session_factory,
):
    """Task 9 review fix：``ORGANIC_BRAND`` 作用域下，若 Run 内 *部分* QueryTask 缺少
    ``contains_brand`` 快照，``aggregate_all_observed_brand_rankings`` 必须抛
    ``BusinessException``（code=422），而非静默把缺快照样本排除出分母。

    场景：1 条有效快照（contains_brand=False）+ 2 条缺快照（request_json=None / 缺键），
    均为 valid answer 且排到目标品牌 rank=1。

    旧实现：SQL 过滤 ``.as_boolean() == False`` 把 2 条缺快照样本排除，denominator
    从 3 缩到 1 但无信号；调用方无法察觉 2 条样本被静默丢弃。预检后应显式报错，
    错误消息需提示 contains_brand / 历史修复（与 ``scopes.read_contains_brand_snapshot`` 同口径）。
    """
    import pytest

    from app.core.exceptions import BusinessException
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    seeded = _seed_molizhishu_partial_missing_snapshot_run(session_factory)
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            aggregate_all_observed_brand_rankings(
                db,
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                platform_codes=None,
                start_at=None,
                end_at=None,
                answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
            )
    assert exc.value.code == 422
    message = exc.value.message
    # 消息需同时提示缺失字段与修复动作，便于运维定位
    assert "contains_brand" in message
    assert "历史修复" in message
    # 计数应反映缺失快照的任务数（2 条）
    assert "2" in message


def test_aggregate_all_observed_brand_rankings_all_valid_tolerates_missing_snapshot(
    session_factory,
):
    """Task 9 review fix：``ALL_VALID`` 作用域不触发缺失快照预检。

    Provider 原始排名榜 / 诊断趋势的语义就是展示 provider 侧全部有效观测，
    ``contains_brand`` 快照不影响是否计入；预检只在业务自然排名路径（ORGANIC_BRAND）
    触发。同一 fixture（部分缺快照）下，ALL_VALID 必须正常返回，三条样本全部保留。

    该断言锁定 ALL_VALID 路径的宽松语义，防止预检被误加到诊断路径上。
    """
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    seeded = _seed_molizhishu_partial_missing_snapshot_run(session_factory)
    with session_factory() as db:
        rows = aggregate_all_observed_brand_rankings(
            db,
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
            platform_codes=None,
            start_at=None,
            end_at=None,
            answer_scope=ProviderAnswerScope.ALL_VALID,
        )
    # 不抛错；目标品牌仍被排到 3 次（三条 valid answer 全部保留）
    target_rows = [r for r in rows if r.brand_id == seeded["target_brand_id"]]
    assert len(target_rows) == 1
    assert target_rows[0].rank_observation_count == 3


# ---------------------------------------------------------------------------
# Task 2: prompt_ids 作用域 + 严格 allRankings 聚合
# ---------------------------------------------------------------------------


def test_all_rankings_mentions_filter_prompt_ids_and_keep_independent_denominator(
    session_factory,
):
    """Task 2：``aggregate_all_rankings_mentioned_brands`` 按 ``prompt_ids`` 过滤品牌事实，
    且分母（valid_answer_count）在 Answer+QueryTask 上独立统计——不依赖排名行。

    场景：基础 Run 含 prompt q1（目标/竞品A/未知品牌三条排名），追加 prompt q2（仅第二题品牌）。
    按 ``prompt_ids=(q2,)`` 调用：
    - 分母 = 1（仅 q2 的 1 条 valid answer；q1 的 valid answer 因 prompt 过滤被排除）；
    - 品牌事实只含 q2 的「仅第二题品牌」1 次观测，Q1 的目标/竞品A/未知品牌都不应出现。
    """
    seeded = _seed_molizhishu_rankings_run(session_factory)
    prompt2_id = _add_second_prompt_answer(session_factory, seeded)

    with session_factory() as db:
        rows, valid_answer_count = (
            provider_brand_service.aggregate_all_rankings_mentioned_brands(
                db,
                project_id=seeded["project_id"],
                run_ids=(seeded["run_id"],),
                prompt_ids=(prompt2_id,),
                platform_codes=None,
                start_at=None,
                end_at=None,
            )
        )

    assert valid_answer_count == 1
    assert [(row.brand_name, row.rank_observation_count) for row in rows] == [
        ("仅第二题品牌", 1)
    ]


def test_all_rankings_mentions_excludes_non_all_rankings_facts_and_unobserved_configured(
    session_factory,
):
    """Task 2 Step 8：严格 allRankings 提及聚合必须排除非 allRankings 来源的品牌事实，
    且 ``include_unobserved_configured=False`` 使未观察的配置竞品不强制出现。

    场景（基于 ``_seed_molizhishu_rankings_run`` 的 q1 自然 Prompt）：
    - 基础三条均为 in_all_rankings=True（目标/竞品A/未知品牌）；
    - 追加一条仅在 competitorRankings 中的「仅竞品榜品牌」（in_all_rankings=False,
      competitor_rank=1, all_rank=None, effective_rank=1）；
    - 追加一条仅 mentionPosition 的「仅目标位置品牌」（in_all_rankings=False,
      mention_position=1, all_rank=None, effective_rank=1）；
    - 项目下新增一个未观察的配置 competitor「未观察配置竞品」。

    断言：仅竞品榜品牌 / 仅目标位置品牌 / 未观察配置竞品 都不出现在结果中；
    既有的 in_all_rankings 品牌仍正常计入。
    """
    seeded = _seed_molizhishu_rankings_run(session_factory)
    with session_factory() as db:
        answer = db.get(Answer, seeded["answer_id"])
        # 仅在 competitorRankings 的未知品牌：effective_rank 有值但 all_rank 为 None
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=None,
                provider_brand_name="仅竞品榜品牌",
                normalized_brand_name="仅竞品榜品牌",
                is_target=False,
                in_all_rankings=False,
                in_competitor_rankings=True,
                competitor_rank=1,
                all_rank=None,
                effective_rank=1,
                effective_rank_source="competitor_rankings",
            )
        )
        # 仅在 mentionPosition 的目标品牌行：brand_id 指向已配置 target，all_rank=None。
        # is_target=False 规避「每个 answer 仅一行 is_target=True」的部分唯一索引。
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=seeded["target_brand_id"],
                provider_brand_name="仅目标位置品牌",
                normalized_brand_name="仅目标位置品牌",
                is_target=False,
                in_all_rankings=False,
                in_competitor_rankings=False,
                mention_position=1,
                all_rank=None,
                effective_rank=1,
                effective_rank_source="mention_position",
            )
        )
        # 项目下新增一个未观察的配置 competitor
        db.add(
            Brand(
                project_id=seeded["project_id"],
                brand_name="未观察配置竞品",
                brand_type="competitor",
                status="active",
            )
        )
        db.commit()

    with session_factory() as db:
        rows, valid_answer_count = (
            provider_brand_service.aggregate_all_rankings_mentioned_brands(
                db,
                project_id=seeded["project_id"],
                run_ids=(seeded["run_id"],),
                prompt_ids=None,
                platform_codes=None,
                start_at=None,
                end_at=None,
            )
        )

    brand_names = {row.brand_name for row in rows}
    # 仅竞品榜 / 仅目标位置 / 未观察配置竞品 都不应出现
    assert "仅竞品榜品牌" not in brand_names
    assert "仅目标位置品牌" not in brand_names
    assert "未观察配置竞品" not in brand_names
    # 既有的 in_all_rankings 品牌仍正常计入
    assert "目标品牌" in brand_names
    assert "未知品牌" in brand_names
    # 分母为该 Run 内 q1 的 1 条自然有效回答
    assert valid_answer_count == 1


def test_all_rankings_mentions_excludes_brand_directed_prompt_but_keeps_organic_empty_denominator(
    session_factory,
):
    """Task 2 Step 9：自然样本池口径——品牌导向 Prompt 既不计入分子也不计入分母，
    而无排名的自然有效回答仍进入分母。

    场景（基于 ``_seed_molizhishu_mixed_scope_run``：1 自然 + 1 品牌导向，均排到目标 rank 1）：
    - 品牌导向回答（contains_brand=True）：有 allRankings 行，但 ORGANIC_BRAND 作用域
      应将其排除——既不出现在结果中（分子），也不计入分母；
    - 自然回答（contains_brand=False）：进入分母，即便它没有任何 allRankings 行也应被算。
    为验证「无排名仍进分母」，先把自然回答的排名行删除，制造「有效回答但无 allRankings」
    的样本：分母仍为 1，但结果为空。
    """
    seeded = _seed_molizhishu_mixed_scope_run(session_factory)
    # 删除自然回答的排名行，模拟「有效回答但未被排进 allRankings」
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        # 找到自然回答（contains_brand=False 的 task 对应的 answer）
        organic_answer_id = db.execute(
            select(Answer.id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                Answer.task_id == QueryTask.id,
                QueryTask.run_id == run.id,
                QueryTask.request_json["contains_brand"].as_boolean() == False,  # noqa: E712
            )
        ).scalar_one()
        db.execute(
            AnswerProviderBrandRanking.__table__.delete().where(
                AnswerProviderBrandRanking.answer_id == organic_answer_id
            )
        )
        db.commit()

    with session_factory() as db:
        rows, valid_answer_count = (
            provider_brand_service.aggregate_all_rankings_mentioned_brands(
                db,
                project_id=seeded["project_id"],
                run_ids=(seeded["run_id"],),
                prompt_ids=None,
                platform_codes=None,
                start_at=None,
                end_at=None,
            )
        )

    # 分母 = 1（仅自然回答；品牌导向回答被 ORGANIC_BRAND 排除）
    assert valid_answer_count == 1
    # 自然回答无 allRankings 行 → 分子为空；品牌导向回答的 allRankings 行不会泄漏进来
    assert rows == []


def test_all_observed_rankings_filter_prompt_ids_and_rerank(
    session_factory,
):
    """Task 1（competitor-analysis-prompt-metric）：``aggregate_all_observed_brand_rankings``
    必须支持 ``prompt_ids`` 作用域，按选定 Prompt 重算全品牌综合排名。

    场景（基于 ``_seed_molizhishu_rankings_run`` 的 q1 自然 Prompt + 追加 q2）：
    - q1：目标品牌 rank=1、竞品A rank=2、未知品牌 rank=3；
    - q2（_add_second_prompt_answer）：仅写入「仅第二题品牌」rank=1。

    按 ``prompt_ids=(q2,)`` 调用（ORGANIC_BRAND 作用域）：
    - 仅第二题品牌的 observation_count = 1；
    - 目标品牌在 q2 下无观测 → observation_count = 0（零分桶补齐仍出现）；
    - 仅第二题品牌综合排名第一（comprehensive_rank == 1）。
    """
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope

    seeded = _seed_molizhishu_rankings_run(session_factory)
    prompt2_id = _add_second_prompt_answer(session_factory, seeded)

    with session_factory() as db:
        rows = provider_brand_service.aggregate_all_observed_brand_rankings(
            db,
            project_id=seeded["project_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(prompt2_id,),
            platform_codes=None,
            start_at=None,
            end_at=None,
            answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
        )

    by_name = {row.brand_name: row for row in rows}
    assert by_name["仅第二题品牌"].rank_observation_count == 1
    assert by_name["目标品牌"].rank_observation_count == 0
    assert by_name["仅第二题品牌"].comprehensive_rank == 1


# ---------------------------------------------------------------------------
# Task 4: 期间榜单 / trends history scope / data_scope
# ---------------------------------------------------------------------------


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_period_pools_across_run_ids_and_exposes_data_scope(
    session_factory, client
):
    """期间模式合并多个 daily-latest Run 的观测，并返回 data_scope。"""
    seeded = _seed_molizhishu_rankings_run(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.completed_at = datetime(2026, 7, 1, 12, 0, 0)
        run.finished_at = run.completed_at
        db.commit()

    run2_id = _add_run_with_target_rank(
        session_factory,
        seeded,
        run_no="RUN-PBR-PERIOD-2",
        target_rank=1,
        completed_at=datetime(2026, 7, 2, 15, 0, 0),
    )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()["data"]
    assert response["data_scope"]["mode"] == "daily_latest"
    assert set(response["data_scope"]["run_ids"]) == {seeded["run_id"], run2_id}
    assert response["run_id"] == run2_id
    by_key = {item["brand_key"]: item for item in response["items"]}
    target = by_key["目标品牌"]
    # 两日各 1 次观测 → observation_count=2，不是只看锚点
    assert target["observation_count"] == 2
    assert target["rank_observation_count"] == 2


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_anchor_returns_multi_daily_latest_same_version(
    session_factory, client
):
    """显式 run_id 仍是版本锚点：返回同 Prompt 版本的多个 daily-latest 点；
    不同版本与同日旧 Run 不得进入。"""
    seeded = _seed_molizhishu_rankings_run(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.completed_at = datetime(2026, 7, 1, 10, 0, 0)
        run.finished_at = run.completed_at
        # 同日更早的旧 Run（应被 daily-latest 排除）
        early = MonitorRun(
            run_no="RUN-PBR-D1-EARLY",
            project_id=seeded["project_id"],
            prompt_set_id=seeded["prompt_set_id"],
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 1, 8, 0, 0),
            finished_at=datetime(2026, 7, 1, 8, 0, 0),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(early)
        db.flush()
        task = QueryTask(
            run_id=early.id,
            prompt_id=seeded["prompt_id"],
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-D1-EARLY",
            status="success",
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=seeded["prompt_id"],
            raw_text="旧回答",
            normalized_text="旧回答",
            collected_at=datetime(2026, 7, 1, 8, 0, 0),
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=seeded["target_brand_id"],
                provider_brand_name="目标品牌",
                normalized_brand_name="目标品牌",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=9,
                effective_rank=9,
                effective_rank_source="all_rankings",
            )
        )
        # v2 不同版本
        prompt_set_v2 = PromptSet(
            project_id=seeded["project_id"],
            set_name="集v2",
            version_no="v2",
            status="draft",
        )
        db.add(prompt_set_v2)
        db.flush()
        prompt_v2 = Prompt(
            prompt_set_id=prompt_set_v2.id, prompt_code="qv2", prompt_text="qv2"
        )
        db.add(prompt_v2)
        db.flush()
        run_v2 = MonitorRun(
            run_no="RUN-PBR-V2-TREND",
            project_id=seeded["project_id"],
            prompt_set_id=prompt_set_v2.id,
            prompt_set_version="v2",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 3, 12, 0, 0),
            finished_at=datetime(2026, 7, 3, 12, 0, 0),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run_v2)
        db.flush()
        task_v2 = QueryTask(
            run_id=run_v2.id,
            prompt_id=prompt_v2.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-V2-TREND",
            status="success",
        )
        db.add(task_v2)
        db.flush()
        answer_v2 = Answer(
            task_id=task_v2.id,
            platform_code="molizhishu_doubao_web",
            prompt_id=prompt_v2.id,
            raw_text="v2",
            normalized_text="v2",
            collected_at=datetime(2026, 7, 3, 12, 0, 0),
        )
        db.add(answer_v2)
        db.flush()
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_v2.id,
                provider_name="molizhishu",
                brand_id=seeded["target_brand_id"],
                provider_brand_name="目标品牌",
                normalized_brand_name="目标品牌",
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=5,
                effective_rank=5,
                effective_rank_source="all_rankings",
            )
        )
        early_id = early.id
        run_v2_id = run_v2.id
        db.commit()

    run2_id = _add_run_with_target_rank(
        session_factory,
        seeded,
        run_no="RUN-PBR-D2",
        target_rank=3,
        completed_at=datetime(2026, 7, 2, 16, 0, 0),
    )

    # 显式锚到 v1 的 day1 晚 Run → 应返回 day1+day2 两点，不含 early / v2
    trends = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={
            "brand_key": "目标品牌",
            "run_id": seeded["run_id"],
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-03T23:59:59",
        },
    ).json()["data"]
    assert trends["prompt_set_version"] == "v1"
    assert trends["data_scope"]["mode"] == "daily_latest"
    series_ids = {point["run_id"] for point in trends["series"]}
    assert series_ids == {seeded["run_id"], run2_id}
    assert early_id not in series_ids
    assert run_v2_id not in series_ids
    by_run = {point["run_id"]: point for point in trends["series"]}
    assert by_run[seeded["run_id"]]["average_rank"] == "1.0"
    assert by_run[run2_id]["average_rank"] == "3.0"


# ---------------------------------------------------------------------------
# Task 4 fix: list → resolve_metric_scope；trends 仍用 history
# ---------------------------------------------------------------------------


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_rankings_run_id_with_time_stays_single_run_and_filters_answers(
    session_factory, client
):
    """显式 run_id + 时间窗必须是 single_run，并按 Answer.collected_at 过滤。"""
    seeded = _seed_molizhishu_rankings_run(session_factory)
    early = datetime(2026, 7, 5, 10, 0, 0, tzinfo=timezone.utc)
    late = datetime(2026, 7, 6, 10, 0, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        answer = db.get(Answer, seeded["answer_id"])
        answer.collected_at = late
        run = db.get(MonitorRun, seeded["run_id"])
        run.completed_at = late
        run.finished_at = late
        db.commit()

    excluded = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "start_at": early.isoformat(),
            "end_at": early.isoformat(),
        },
    ).json()["data"]
    assert excluded["data_scope"]["mode"] == "single_run"
    assert excluded["data_scope"]["run_ids"] == [seeded["run_id"]]
    excluded_target = next(
        item for item in excluded["items"] if item["brand_key"] == "目标品牌"
    )
    # Answer 落在 late；early 窗不得计入观测（配置品牌仍可零分种子出现）
    assert excluded_target["observation_count"] == 0
    assert excluded_target["average_rank"] is None

    included = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings",
        params={
            "run_id": seeded["run_id"],
            "start_at": late.isoformat(),
            "end_at": late.isoformat(),
        },
    ).json()["data"]
    assert included["data_scope"]["mode"] == "single_run"
    included_target = next(
        item for item in included["items"] if item["brand_key"] == "目标品牌"
    )
    assert included_target["observation_count"] == 1
    assert included_target["average_rank"] == "1.0"


def test_provider_brand_rankings_time_only_uses_metric_daily_latest_not_history(
    session_factory, client
):
    """仅时间窗走 metric daily_latest：锚到窗口内最新 Run（可为 official），
    不得用 history + required_collection_source=molizhishu 绕开。"""
    seeded = _seed_molizhishu_rankings_run(
        session_factory, completed_at=datetime(2026, 7, 1, 12, 0, 0)
    )
    with session_factory() as db:
        if (
            db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "qwen")
            ).scalar_one_or_none()
            is None
        ):
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="qwen",
                    model_name="qwen",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        official = MonitorRun(
            run_no="RUN-PBR-METRIC-OFFICIAL",
            project_id=seeded["project_id"],
            prompt_set_id=seeded["prompt_set_id"],
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 2, 18, 0, 0),
            finished_at=datetime(2026, 7, 2, 18, 0, 0),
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
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()["data"]
    assert response["data_scope"]["mode"] == "daily_latest"
    # metric：锚到更新的 official，并按该来源收窄；history+molizhishu 只会留下旧 molizhishu
    assert response["data_scope"]["run_ids"] == [official_id]
    assert response["data_scope"]["collection_source"] == "official"
    assert seeded["run_id"] not in response["data_scope"]["run_ids"]


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_provider_brand_ranking_trends_run_id_still_multi_run_same_version(
    session_factory, client
):
    """trends 仍用 history：显式 run_id 是 Prompt 版本锚点，返回多日 daily-latest。"""
    seeded = _seed_molizhishu_rankings_run(
        session_factory, completed_at=datetime(2026, 7, 1, 12, 0, 0)
    )
    run2_id = _add_run_with_target_rank(
        session_factory,
        seeded,
        run_no="RUN-PBR-TREND-METRIC-FIX",
        target_rank=2,
        completed_at=datetime(2026, 7, 2, 12, 0, 0),
    )
    trends = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={
            "brand_key": "目标品牌",
            "run_id": seeded["run_id"],
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()["data"]
    assert trends["data_scope"]["mode"] == "daily_latest"
    assert set(trends["data_scope"]["run_ids"]) == {seeded["run_id"], run2_id}
    assert {p["run_id"] for p in trends["series"]} == {seeded["run_id"], run2_id}


def test_provider_brand_ranking_trends_empty_window_with_anchor_returns_empty_series(
    session_factory, client
):
    """history 锚点 + 窗外空 selection：series=[]，不得扫同版本全部 Run。"""
    seeded = _seed_molizhishu_rankings_run(
        session_factory,
        completed_at=datetime(2026, 7, 10, 12, 0, 0),
    )
    _add_run_with_target_rank(
        session_factory,
        seeded,
        run_no="RUN-PBR-OUTSIDE",
        target_rank=2,
        completed_at=datetime(2026, 7, 11, 12, 0, 0),
    )

    trends = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={
            "brand_key": "目标品牌",
            "run_id": seeded["run_id"],
            "start_at": "2026-08-01T00:00:00",
            "end_at": "2026-08-31T23:59:59",
        },
    ).json()["data"]
    assert trends["series"] == []
    assert trends["data_scope"]["run_ids"] == []
# --- Task 14 Observation cutover ---

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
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
            brand_scope_version="bs-v1",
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
            brand_scope_version="bs-v1",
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
                brand_scope_version="bs-v1",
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
