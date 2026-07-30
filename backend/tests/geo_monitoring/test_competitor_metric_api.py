"""Task 2/3：竞品分析按问题与指标查询（精简聚合服务 + 公开 API）契约测试。"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerProviderBrandRanking,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service


def _seed_competitor_metric_case(session_factory) -> dict[str, Any]:
    """构造确定性竞品指标数据（官方采集口径）。

    Brands：目标品牌、竞品A，外加 3 个 candidate 辅助品牌用于让 A3 目标品牌本地相对排名确定为 4。
    candidate 不进入接口返回（_load_competitor_brands 只查 brand_type="competitor"）。

    | Answer | Prompt | Platform   | 目标品牌            | 竞品A               |
    | ------ | ------ | ---------- | ------------------- | ------------------- |
    | A1     | Q1     | qwen       | 提及，rank=1        | 提及，rank=2        |
    | A2     | Q2     | qwen       | 未提及              | 提及，rank=1        |
    | A3     | Q2     | deepseek   | 提及，rank=4        | 未提及              |
    | A4     | Q2     | qwen       | 提及（品牌导向）     | 提及（品牌导向）     |

    A4 对应 QueryTask.request_json={"contains_brand": True}，证明品牌导向回答不进入
    valid_answer_count、提及率或 TopN 分子。
    """
    with session_factory() as db:
        project = MonitorProject(project_name="指标测试项目", status="active")
        db.add(project)
        db.flush()

        target = Brand(
            project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
        )
        competitor = Brand(
            project_id=project.id, brand_name="竞品A", brand_type="competitor", status="active"
        )
        # 3 个 candidate 辅助品牌：仅参与 A3 本地相对名次解析，不进接口返回。
        candidates = [
            Brand(
                project_id=project.id,
                brand_name=f"辅助品牌{i}",
                brand_type="candidate",
                status="active",
            )
            for i in range(1, 4)
        ]
        db.add_all([target, competitor, *candidates])
        db.flush()

        db.add_all(
            [
                AIPlatform(
                    platform_code="qwen",
                    platform_name="qwen",
                    model_name="qwen-model",
                    enabled=True,
                ),
                AIPlatform(
                    platform_code="deepseek",
                    platform_name="deepseek",
                    model_name="deepseek-model",
                    enabled=True,
                ),
                # A4 品牌导向任务使用第三平台：DB 对 (run_id, prompt_id, platform_code)
                # 有联合唯一约束，Q2/qwen 已被 A2 占用，故 A4 改走 doubao；仍属 Q2、仍为
                # contains_brand=True，被 filter_organic_brand_answers 排除，测试意图不变。
                AIPlatform(
                    platform_code="doubao",
                    platform_name="doubao",
                    model_name="doubao-model",
                    enabled=True,
                ),
            ]
        )

        prompt_set = PromptSet(
            project_id=project.id, set_name="指标问题集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        core_keyword = CoreKeyword(
            project_id=project.id,
            keyword="测试核心词",
        )
        db.add(core_keyword)
        db.flush()
        prompt1 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="问题一",
            prompt_type="category_recommendation",
            core_keyword_id=core_keyword.id,
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q2",
            prompt_text="问题二",
            prompt_type="category_recommendation",
            core_keyword_id=core_keyword.id,
        )
        db.add_all([prompt1, prompt2])
        db.flush()

        run = MonitorRun(
            run_no="RUN-METRIC",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen", "deepseek", "doubao"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=4,
            expected_query_count=4,
            succeeded_tasks=4,
            valid_answer_count=3,
        )
        db.add(run)
        db.flush()

        # Q2/qwen 下同时存在自然(A2)与品牌导向(A4)两条任务，idempotency_key 须区分 contains_brand。
        def _add_answer(*, prompt_id, platform_code, contains_brand, text, brands):
            scope_tag = "brand" if contains_brand else "organic"
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                idempotency_key=f"metric-{run.id}-{prompt_id}-{platform_code}-{scope_tag}",
                status="success",
                request_json={"contains_brand": contains_brand},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt_id,
                raw_text=text,
                normalized_text=text,
            )
            db.add(answer)
            db.flush()
            for brand_id, is_mentioned, first_position in brands:
                db.add(
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=brand_id,
                        is_mentioned=is_mentioned,
                        mention_count=1 if is_mentioned else 0,
                        first_position=first_position,
                    )
                )
            return answer

        # A1：Q1/qwen，目标 rank=1，竞品 rank=2（按 first_position 排序）
        _add_answer(
            prompt_id=prompt1.id,
            platform_code="qwen",
            contains_brand=False,
            text="A1 目标品牌 first 竞品A second",
            brands=[
                (target.id, True, 1),
                (competitor.id, True, 2),
            ],
        )
        # A2：Q2/qwen，目标未提及，竞品 rank=1
        _add_answer(
            prompt_id=prompt2.id,
            platform_code="qwen",
            contains_brand=False,
            text="A2 竞品A first",
            brands=[
                (target.id, False, 0),
                (competitor.id, True, 1),
            ],
        )
        # A3：Q2/deepseek，目标 rank=4（3 个 candidate 排在目标之前），竞品未提及
        _add_answer(
            prompt_id=prompt2.id,
            platform_code="deepseek",
            contains_brand=False,
            text="A3 c1 c2 c3 目标品牌 last",
            brands=[
                (candidates[0].id, True, 0),
                (candidates[1].id, True, 1),
                (candidates[2].id, True, 2),
                (target.id, True, 3),
                (competitor.id, False, 0),
            ],
        )
        # A4：Q2/doubao，品牌导向（contains_brand=True），同时提及两个品牌但被排除
        _add_answer(
            prompt_id=prompt2.id,
            platform_code="doubao",
            contains_brand=True,
            text="A4 brand directed 目标品牌 竞品A",
            brands=[
                (target.id, True, 1),
                (competitor.id, True, 2),
            ],
        )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt1_id": prompt1.id,
            "prompt2_id": prompt2.id,
            "core_keyword_id": core_keyword.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def _seed_foreign_prompt(session_factory) -> int:
    """跨项目 Prompt：供 API 归属校验测试使用（不属于指标测试项目）。"""
    with session_factory() as db:
        project = MonitorProject(project_name="其他项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="其他问题集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="foreign-q1",
            prompt_text="跨项目问题",
        )
        db.add(prompt)
        db.commit()
        return prompt.id


# ---------------------------------------------------------------------------
# Task 2 service 单元测试（-k metric_service）
# ---------------------------------------------------------------------------


def test_metric_service_single_and_multiple_prompts(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)

    with session_factory() as db:
        single = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
        )
        merged = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
        )

    single_by_id = {row["brand_id"]: row for row in single["brands"]}
    merged_by_id = {row["brand_id"]: row for row in merged["brands"]}
    assert single["valid_answer_count"] == 1
    assert single_by_id[seeded["target_brand_id"]]["value"] == "1.0000"
    assert merged["valid_answer_count"] == 3
    assert merged_by_id[seeded["target_brand_id"]]["value"] == "0.6667"
    assert merged_by_id[seeded["competitor_brand_id"]]["value"] == "0.6667"


@pytest.mark.parametrize(
    ("metric", "target_value", "competitor_value"),
    [
        ("top1_rate", "0.3333", "0.3333"),
        ("top3_rate", "0.3333", "0.6667"),
        ("top10_rate", "0.6667", "0.6667"),
    ],
)
def test_metric_service_top_rates_share_same_denominator(
    session_factory,
    metric,
    target_value,
    competitor_value,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric=metric,
        )
    by_id = {row["brand_id"]: row for row in data["brands"]}
    assert data["valid_answer_count"] == 3
    assert by_id[seeded["target_brand_id"]]["value"] == target_value
    assert by_id[seeded["competitor_brand_id"]]["value"] == competitor_value


def test_metric_service_platform_filter_changes_denominator(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["qwen"],
            metric="mention_rate",
        )
    assert data["valid_answer_count"] == 2


def test_metric_service_zero_answers_returns_all_brands_with_null(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["not-configured-platform"],
            metric="mention_rate",
        )
    assert data["scope"] == {
        "type": "core_keyword",
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keyword_id": seeded["core_keyword_id"],
        "core_keyword": "测试核心词",
    }
    assert data["valid_answer_count"] == 0
    assert [row["brand_type"] for row in data["brands"]] == [
        "target",
        "competitor",
    ]
    assert all(row["value"] is None for row in data["brands"])


def test_metric_service_without_run_rejects_prompt_from_inactive_set(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        prompt = db.get(Prompt, seeded["prompt1_id"])
        prompt_set = db.get(PromptSet, prompt.prompt_set_id)
        prompt_set.status = "archived"
        db.commit()

    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=None,
            run_ids=(),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
        )

    assert exc_info.value.code == 40400


def test_metric_service_excludes_brand_directed_answers(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
        )
    assert data["valid_answer_count"] == 3


def test_metric_service_rejects_missing_contains_brand_snapshot(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        task = db.scalar(
            select(QueryTask).where(
                QueryTask.run_id == seeded["run_id"],
                QueryTask.prompt_id == seeded["prompt1_id"],
            )
        )
        task.request_json = {}
        db.commit()

    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        competitor_analysis_service.get_competitor_metric_comparison(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
        )
    assert exc_info.value.code == 422
    assert "contains_brand" in exc_info.value.message


# ---------------------------------------------------------------------------
# Task 3 公开 API 契约测试（-k api_）
# ---------------------------------------------------------------------------


def test_competitor_metric_api_requires_project_prompt_and_metric(client):
    missing_all = client.get("/api/geo-monitoring/competitor-analysis").json()
    assert missing_all["code"] == 422

    missing_prompt = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={"projectId": 1, "metric": "mention_rate"},
    ).json()
    assert missing_prompt["code"] == 422

    invalid_metric = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric": "top6_rate",
        },
    ).json()
    assert invalid_metric["code"] == 422


def test_competitor_metric_api_returns_only_requested_metric(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric": "top3_rate",
        },
    ).json()

    assert body["code"] == 0
    assert set(body["data"]) == {"scope", "valid_answer_count", "brands"}
    assert body["data"]["scope"] == {
        "type": "core_keyword",
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keyword_id": seeded["core_keyword_id"],
        "core_keyword": "测试核心词",
    }
    assert set(body["data"]["brands"][0]) == {
        "brand_id",
        "brand_name",
        "brand_type",
        "value",
    }
    assert "metric" not in body["data"]


def test_competitor_metric_api_identifies_single_prompt_scope(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",
        },
    ).json()

    assert body["code"] == 0
    assert body["data"]["scope"] == {
        "type": "prompt",
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keyword_id": seeded["core_keyword_id"],
        "core_keyword": "测试核心词",
        "prompt_id": seeded["prompt1_id"],
        "prompt_text": "问题一",
    }


def test_competitor_metric_api_single_prompt_allows_no_core_keyword(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        prompt = db.get(Prompt, seeded["prompt1_id"])
        prompt.core_keyword_id = None
        db.commit()

    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",
        },
    ).json()

    assert body["code"] == 0
    assert body["data"]["scope"]["type"] == "prompt"
    assert body["data"]["scope"]["core_keyword_id"] is None
    assert body["data"]["scope"]["core_keyword"] is None


def test_competitor_metric_api_rejects_prompts_from_different_core_keywords(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        other_keyword = CoreKeyword(
            project_id=seeded["project_id"],
            keyword="其他核心词",
        )
        db.add(other_keyword)
        db.flush()
        prompt2 = db.get(Prompt, seeded["prompt2_id"])
        prompt2.core_keyword_id = other_keyword.id
        db.commit()

    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric": "mention_rate",
        },
    ).json()

    assert body["code"] == 422
    assert body["message"] == "多个 prompt_ids 必须属于同一核心词和同一意图"


def test_competitor_metric_api_rejects_prompts_from_different_intents(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        prompt2 = db.get(Prompt, seeded["prompt2_id"])
        prompt2.prompt_type = "competitor_comparison"
        db.commit()

    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric": "mention_rate",
        },
    ).json()

    assert body["code"] == 422
    assert body["message"] == "多个 prompt_ids 必须属于同一核心词和同一意图"


def test_competitor_metric_api_rejects_foreign_prompt(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    foreign_prompt_id = _seed_foreign_prompt(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [foreign_prompt_id],
            "metric": "mention_rate",
        },
    ).json()
    assert body["code"] == 40400


def test_competitor_metric_api_deduplicates_prompt_ids(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    base = {
        "projectId": seeded["project_id"],
        "metric": "mention_rate",
    }
    unique = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={**base, "prompt_ids": [seeded["prompt1_id"]]},
    ).json()["data"]
    duplicated = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base,
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt1_id"],
            ],
        },
    ).json()["data"]
    assert duplicated == unique


def test_competitor_metric_api_orders_target_before_competitors(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",
        },
    ).json()["data"]
    assert [row["brand_type"] for row in data["brands"]] == [
        "target",
        "competitor",
    ]


# ---------------------------------------------------------------------------
# Task 4 Step 1：综合排名 API（模力指数全品牌池 + 官方采集配置品牌池）
# ---------------------------------------------------------------------------


def _seed_molizhishu_metric_case(session_factory) -> dict[str, Any]:
    """模力指数指标场景：单 Prompt 单答案，含一个未配置 Provider 品牌。

    Provider allRankings 安排：
      未配置品牌 effective_rank=1（score=1.0，综合排名 #1）
      目标品牌      effective_rank=2（score=0.65，综合排名 #2）
      竞品A         effective_rank=3（score=0.4225，综合排名 #3）

    断言目标=2、竞品=3 即可证明：返回目标/竞品名次没有被配置品牌过滤压缩
    （未配置品牌占据 #1 但不出现在 brands[] 中，仍计入全品牌池分母）。
    """
    with session_factory() as db:
        project = MonitorProject(project_name="模力指数指标项目", status="active")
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

        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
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
        db.add(prompt)
        db.flush()

        run = MonitorRun(
            run_no="RUN-METRIC-MZ",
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
            idempotency_key=f"RUN-METRIC-MZ-{run.id}",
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

        # 未配置品牌(1) -> 目标(2) -> 竞品(3)
        db.add_all(
            [
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=None,
                    provider_brand_name="未配置品牌",
                    normalized_brand_name="未配置品牌",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=1,
                    effective_rank=1,
                    effective_rank_source="all_rankings",
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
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
            "selected_prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def test_competitor_metric_api_molizhishu_comprehensive_rank_uses_all_brand_pool(
    client,
    session_factory,
):
    """模力指数综合排名沿用全部 Provider 品牌池：未配置品牌占据 #1，
    目标=2、竞品=3，未被配置品牌过滤压缩为 {1,2}。"""
    seeded = _seed_molizhishu_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["selected_prompt_id"]],
            "metric": "comprehensive_rank",
        },
    ).json()
    assert body["code"] == 0
    by_id = {row["brand_id"]: row["value"] for row in body["data"]["brands"]}
    assert by_id[seeded["target_brand_id"]] == 2
    assert by_id[seeded["competitor_brand_id"]] == 3


def test_competitor_metric_api_official_rank_uses_configured_pool(
    client,
    session_factory,
):
    """官方采集综合排名走配置品牌池：两 Prompt 合并回答后目标/竞品
    综合排名为 {1, 2}（配置集内 competition ranking）。"""
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt2_id"],
            ],
            "metric": "comprehensive_rank",
        },
    ).json()
    assert body["code"] == 0
    values = {row["value"] for row in body["data"]["brands"]}
    assert values == {1, 2}


# ---------------------------------------------------------------------------
# Task 4 Step 2：时间范围 + 平台组合（daily-latest 选 Run 后不再裁剪 Answer 时间）
# ---------------------------------------------------------------------------


def test_competitor_metric_api_time_range_and_platform_combo(
    client,
    session_factory,
):
    """两个自然日的 Run（同一 PromptSet 版本）：第一天仅目标品牌 rank 1，
    第二天仅竞品 rank 1。分别请求一天和两天范围并带单/多平台，证明
    daily-latest 选 Run 后没有对 Answer 再次按时间裁剪。

    必须使用项目时区（Asia/Shanghai）边界，避免跨日错位。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    shanghai = ZoneInfo("Asia/Shanghai")
    # 两个自然日的本地正午（completed_at 决定 daily-latest 分桶）
    day1_local = datetime(2026, 7, 1, 12, 0, 0, tzinfo=shanghai)
    day2_local = datetime(2026, 7, 2, 12, 0, 0, tzinfo=shanghai)

    with session_factory() as db:
        project = MonitorProject(
            project_name="时间范围指标项目",
            status="active",
            timezone="Asia/Shanghai",
        )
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

        for platform_code in ("qwen", "deepseek"):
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
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="哪个品牌更好？"
        )
        db.add(prompt)
        db.flush()

        def _add_daily_run(
            *,
            run_no: str,
            completed_at: datetime,
            platform_code: str,
            brands: list[tuple[int, bool, int]],
        ) -> int:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="official",
                platform_codes=[platform_code],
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
                platform_code=platform_code,
                idempotency_key=f"{run_no}-{run.id}",
                status="success",
                request_json={"contains_brand": False},
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text="推荐。",
                normalized_text="推荐。",
                collected_at=completed_at,
            )
            db.add(answer)
            db.flush()
            for brand_id, is_mentioned, first_position in brands:
                db.add(
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=brand_id,
                        is_mentioned=is_mentioned,
                        mention_count=1 if is_mentioned else 0,
                        first_position=first_position,
                    )
                )
            return run.id

        # Day1（qwen）：仅目标品牌提及 rank 1，竞品未提及
        run1 = _add_daily_run(
            run_no="RUN-TIME-D1",
            completed_at=day1_local,
            platform_code="qwen",
            brands=[
                (target.id, True, 1),
                (competitor.id, False, 0),
            ],
        )
        # Day2（deepseek）：仅竞品提及 rank 1，目标未提及
        run2 = _add_daily_run(
            run_no="RUN-TIME-D2",
            completed_at=day2_local,
            platform_code="deepseek",
            brands=[
                (target.id, False, 0),
                (competitor.id, True, 1),
            ],
        )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        target_id = target.id
        assert run1 != run2

    base_params = {
        "projectId": project_id,
        "prompt_ids": prompt_id,
        "metric": "mention_rate",
    }

    # 单日范围（仅 Day1）+ 单平台 qwen：仅命中 Day1/qwen 一条答案
    first_day = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base_params,
            "platform_codes": "qwen",
            "start_at": "2026-07-01T00:00:00+08:00",
            "end_at": "2026-07-01T23:59:59+08:00",
        },
    ).json()["data"]
    assert first_day["valid_answer_count"] == 1
    first_day_by_id = {row["brand_id"]: row["value"] for row in first_day["brands"]}
    first_day_target_value = first_day_by_id[target_id]
    assert first_day_target_value == "1.0000"

    # 两天范围 + 多平台：daily-latest 选两个 Run，合并两条答案后不裁剪时间
    two_days = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base_params,
            "platform_codes": ["qwen", "deepseek"],
            "start_at": "2026-07-01T00:00:00+08:00",
            "end_at": "2026-07-02T23:59:59+08:00",
        },
    ).json()["data"]
    assert two_days["valid_answer_count"] == 2
    two_days_by_id = {row["brand_id"]: row["value"] for row in two_days["brands"]}
    two_days_target_value = two_days_by_id[target_id]
    # 合并两日后目标提及率 1/2 = 0.5000，与单日 1.0000 不同
    assert two_days_target_value == "0.5000"
    assert first_day_target_value != two_days_target_value
