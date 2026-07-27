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


# ---------------------------------------------------------------------------
# Task 4: 期间榜单 / trends history scope / data_scope
# ---------------------------------------------------------------------------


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

