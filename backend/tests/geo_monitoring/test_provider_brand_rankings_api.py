"""模力指数第三方品牌排名聚合接口测试。"""

from __future__ import annotations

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


def _seed_molizhishu_rankings_run(session_factory, *, run_no: str = "RUN-PBR") -> dict[str, Any]:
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
            platform_code="molizhishu_doubao_web",
            idempotency_key=run_no,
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


def _add_run_with_target_rank(session_factory, seeded: dict[str, Any], *, run_no: str, target_rank: int) -> int:
    """在同一项目下追加一个 molizhishu run，目标品牌排名为 target_rank。"""
    with session_factory() as db:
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
            prompt_id=seeded["prompt_id"],
            platform_code="molizhishu_doubao_web",
            idempotency_key=run_no,
            status="success",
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


def test_competitor_analysis_exposes_rank_source_for_molizhishu(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis",
        params={"run_id": seeded["run_id"]},
    ).json()["data"]
    # 即使尚无 PlatformAnalysis（空榜单），rank_source 也应反映运行采集来源
    assert response["rank_source"] == "molizhishu"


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


def test_provider_brand_ranking_trends_aggregate_from_raw_effective_rank(session_factory, client):
    seeded = _seed_molizhishu_rankings_run(session_factory)
    # 同项目下追加第二个 run，目标 effective_rank=3 → 趋势按 run 聚合，
    # 每个 run 的 average_rank 直接取原始 effective_rank，不跨 run 再平均。
    run2_id = _add_run_with_target_rank(
        session_factory, seeded, run_no="RUN-PBR-2", target_rank=3
    )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/provider-brand-rankings/trends",
        params={"brand_key": "目标品牌"},
    ).json()["data"]
    assert response["rank_source"] == "molizhishu"
    by_run = {point["run_id"]: point for point in response["series"]}
    assert by_run[seeded["run_id"]]["average_rank"] == "1.0"
    assert by_run[run2_id]["average_rank"] == "3.0"


def test_provider_brand_ranking_trends_isolate_by_prompt_set_version(
    session_factory, client
):
    """趋势必须限定同一 prompt_set_version，跨版本 run 不混合。"""
    from datetime import datetime, timezone

    seeded = _seed_molizhishu_rankings_run(session_factory)  # v1，目标 rank 1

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
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run_v2)
        db.flush()
        now = datetime.now(timezone.utc)
        task_v2 = QueryTask(
            run_id=run_v2.id,
            prompt_id=prompt_v2.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="RUN-PBR-V2",
            status="success",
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

