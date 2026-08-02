"""Task 2/3：竞品分析按问题与指标查询（精简聚合服务 + 公开 API）契约测试。"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import event, select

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

        other_keyword = CoreKeyword(
            project_id=project.id,
            keyword="其他核心词",
            sort_order=20,
        )
        db.add(other_keyword)
        db.flush()
        prompt3 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q3",
            prompt_text="问题三",
            prompt_type="competitor_comparison",
            core_keyword_id=other_keyword.id,
            sort_order=30,
        )
        db.add(prompt3)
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
            total_tasks=5,
            expected_query_count=5,
            succeeded_tasks=5,
            valid_answer_count=4,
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
        # A5：Q3/qwen，自然回答（属于其他核心词的其他意图，用于分组边界测试）
        _add_answer(
            prompt_id=prompt3.id,
            platform_code="qwen",
            contains_brand=False,
            text="A5 目标品牌",
            brands=[
                (target.id, True, 1),
                (competitor.id, False, 0),
            ],
        )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt1_id": prompt1.id,
            "prompt2_id": prompt2.id,
            "core_keyword_id": core_keyword.id,
            "prompt3_id": prompt3.id,
            "other_core_keyword_id": other_keyword.id,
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


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_metric_service_single_and_multiple_prompts(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)

    with session_factory() as db:
        single = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )
        merged = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )

    assert single["result_level"] == "core_keyword"
    single_item = single["items"][0]
    merged_item = merged["items"][0]
    single_by_id = {row["brand_id"]: row for row in single_item["brands"]}
    merged_by_id = {row["brand_id"]: row for row in merged_item["brands"]}
    assert single_item["valid_answer_count"] == 1
    assert single_by_id[seeded["target_brand_id"]]["value"] == "1.0000"
    assert merged_item["valid_answer_count"] == 3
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
@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_metric_service_top_rates_share_same_denominator(
    session_factory,
    metric,
    target_value,
    competitor_value,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric=metric,
            result_level="core_keyword",
        )
    item = data["items"][0]
    by_id = {row["brand_id"]: row for row in item["brands"]}
    assert item["valid_answer_count"] == 3
    assert by_id[seeded["target_brand_id"]]["value"] == target_value
    assert by_id[seeded["competitor_brand_id"]]["value"] == competitor_value


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_metric_service_platform_filter_changes_denominator(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["qwen"],
            metric="mention_rate",
            result_level="core_keyword",
        )
    assert data["items"][0]["valid_answer_count"] == 2


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_metric_service_zero_answers_returns_all_brands_with_null(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=["not-configured-platform"],
            metric="mention_rate",
            result_level="core_keyword",
        )
    assert data["result_level"] == "core_keyword"
    item = data["items"][0]
    assert item["prompt_type"] == "category_recommendation"
    assert item["prompt_type_label"] == "品类推荐"
    assert item["core_keyword_id"] == seeded["core_keyword_id"]
    assert item["core_keyword"] == "测试核心词"
    assert item["valid_answer_count"] == 0
    assert [row["brand_type"] for row in item["brands"]] == [
        "target",
        "competitor",
    ]
    assert all(row["value"] is None for row in item["brands"])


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
        competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=None,
            run_ids=(),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )

    assert exc_info.value.code == 40400


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_metric_service_excludes_brand_directed_answers(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        data = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt2_id"]),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )
    assert data["items"][0]["valid_answer_count"] == 3


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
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
        competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt1_id"],),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )
    assert exc_info.value.code == 422
    assert "contains_brand" in exc_info.value.message


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_api_returns_multiple_core_keyword_rows(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt2_id"],
                seeded["prompt3_id"],
            ],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()
    assert body["code"] == 0
    assert body["data"]["result_level"] == "core_keyword"
    assert [item["core_keyword_id"] for item in body["data"]["items"]] == [
        seeded["other_core_keyword_id"],
        seeded["core_keyword_id"],
    ]
    assert body["data"]["items"][0]["valid_answer_count"] == 1
    assert body["data"]["items"][1]["valid_answer_count"] == 3

    # 只使用实际传入 Prompt：传 prompt1 单条时该组 valid_answer_count 应为 1
    only_q1 = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]["items"][0]
    assert only_q1["valid_answer_count"] == 1


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_api_returns_prompt_rows_for_one_keyword(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt2_id"], seeded["prompt1_id"]],
            "metric_code": "top3_rate",
            "result_level": "prompt",
        },
    ).json()["data"]
    assert data["result_level"] == "prompt"
    assert data["core_keyword_id"] == seeded["core_keyword_id"]
    assert [item["prompt_id"] for item in data["items"]] == [
        seeded["prompt1_id"],
        seeded["prompt2_id"],
    ]
    assert [item["valid_answer_count"] for item in data["items"]] == [1, 2]


def test_metric_prompt_groups_allow_multiple_intents_for_core_keyword_level(
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        metas = competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(
                seeded["prompt1_id"],
                seeded["prompt2_id"],
                seeded["prompt3_id"],
            ),
        )
        groups = competitor_analysis_service._group_competitor_metric_prompts(
            metas,
            result_level="core_keyword",
        )
    assert [group.core_keyword_id for group in groups] == [
        seeded["other_core_keyword_id"],
        seeded["core_keyword_id"],
    ]


def test_metric_prompt_groups_reject_cross_group_prompt_level(session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        metas = competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(seeded["prompt1_id"], seeded["prompt3_id"]),
        )
        competitor_analysis_service._group_competitor_metric_prompts(
            metas,
            result_level="prompt",
        )
    assert exc_info.value.code == 422


def test_metric_prompt_groups_sort_within_group_by_sort_order_then_prompt_id(
    session_factory,
):
    """prompt 模式同组内按 Prompt.sort_order→prompt_id 确定性排序：

    传 prompt2、prompt1（故意倒序），两者同属 category_recommendation + 同一核心词，
    赋予 prompt1.sort_order=10 < prompt2.sort_order=20，证明组内回正为
    [prompt1, prompt2]。
    """
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        db.get(Prompt, seeded["prompt1_id"]).sort_order = 10
        db.get(Prompt, seeded["prompt2_id"]).sort_order = 20
        db.commit()

    with session_factory() as db:
        metas = competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            # 故意倒序传入，证明分组函数自身会按 sort_order 重排
            prompt_ids=(seeded["prompt2_id"], seeded["prompt1_id"]),
        )
        groups = competitor_analysis_service._group_competitor_metric_prompts(
            metas,
            result_level="prompt",
        )
    assert len(groups) == 1
    assert [meta.prompt_id for meta in groups[0].prompts] == [
        seeded["prompt1_id"],
        seeded["prompt2_id"],
    ]


def test_metric_prompt_groups_reject_soft_deleted_core_keyword_with_422(
    session_factory,
):
    """核心词软删除应报 422（缺少有效核心词），而非误报 40400：

    Prompt 本身归属本项目且未软删，仅其核心词被软删时，_load_competitor_metric_prompt_metas
    须在构造 meta 阶段判定 keyword.is_deleted 并抛 422。
    """
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        db.get(CoreKeyword, seeded["other_core_keyword_id"]).is_deleted = True
        db.commit()

    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(seeded["prompt3_id"],),
        )
    assert exc_info.value.code == 422


def test_metric_prompt_groups_reject_cross_project_core_keyword_with_422(
    session_factory,
):
    """跨项目核心词应报 422（核心词不归属当前项目），而非误报 40400：

    Prompt 归属本项目，但其核心词被指向另一项目的 CoreKeyword 时，
    _load_competitor_metric_prompt_metas 须在 keyword.project_id != project_id 时抛 422。
    """
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        foreign_project = MonitorProject(
            project_name="他项目",
            status="active",
        )
        db.add(foreign_project)
        db.flush()
        foreign_keyword = CoreKeyword(
            project_id=foreign_project.id,
            keyword="他项目核心词",
        )
        db.add(foreign_keyword)
        db.flush()
        db.get(Prompt, seeded["prompt3_id"]).core_keyword_id = foreign_keyword.id
        db.commit()

    with session_factory() as db, pytest.raises(BusinessException) as exc_info:
        competitor_analysis_service._load_competitor_metric_prompt_metas(
            db,
            project_id=seeded["project_id"],
            run=db.get(MonitorRun, seeded["run_id"]),
            prompt_ids=(seeded["prompt3_id"],),
        )
    assert exc_info.value.code == 422


# ---------------------------------------------------------------------------
# Task 3 公开 API 契约测试（-k api_）
# ---------------------------------------------------------------------------


def test_competitor_metric_api_requires_project_prompt_and_metric(client):
    missing_all = client.get("/api/geo-monitoring/competitor-analysis").json()
    assert missing_all["code"] == 422

    missing_prompt = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={"projectId": 1, "metric_code": "mention_rate"},
    ).json()
    assert missing_prompt["code"] == 422

    invalid_metric = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric_code": "top6_rate",
        },
    ).json()
    assert invalid_metric["code"] == 422


def test_competitor_metric_api_rejects_legacy_metric_param_name(client, session_factory):
    """旧参数名 metric 且缺 metric_code → 422（缺必填，非拒绝未知 query）。"""
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric": "mention_rate",  # 旧参数名；框架忽略
            "result_level": "core_keyword",
        },
    ).json()
    assert body["code"] == 422


def test_competitor_metric_api_rejects_share_of_voice(client, session_factory):
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric_code": "share_of_voice",
            "result_level": "core_keyword",
        },
    ).json()
    assert body["code"] == 422


def test_competitor_metric_api_requires_result_level(client):
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric_code": "mention_rate",
        },
    ).json()
    assert body["code"] == 422


def test_competitor_metric_api_rejects_invalid_result_level(client):
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": 1,
            "prompt_ids": [1],
            "metric_code": "mention_rate",
            "result_level": "intent",
        },
    ).json()
    assert body["code"] == 422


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
            "metric_code": "top3_rate",
            "result_level": "core_keyword",
        },
    ).json()

    assert body["code"] == 0
    assert set(body["data"]) == {"result_level", "items"}
    assert body["data"]["result_level"] == "core_keyword"
    assert "scope" not in body["data"]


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
            "metric_code": "mention_rate",
            "result_level": "prompt",
        },
    ).json()

    assert body["code"] == 0
    data = body["data"]
    assert data["result_level"] == "prompt"
    assert data["prompt_type"] == "category_recommendation"
    assert data["prompt_type_label"] == "品类推荐"
    assert data["core_keyword_id"] == seeded["core_keyword_id"]
    assert data["core_keyword"] == "测试核心词"
    assert [item["prompt_id"] for item in data["items"]] == [seeded["prompt1_id"]]
    assert data["items"][0]["prompt_text"] == "问题一"


def test_competitor_metric_api_rejects_cross_group_at_prompt_level_different_keyword(
    client,
    session_factory,
):
    """prompt 模式下 prompt_ids 分属不同核心词（不同组）应被 422 拒绝。

    core_keyword 模式允许多组（返回多行），但 prompt 模式要求唯一组。
    """
    seeded = _seed_competitor_metric_case(session_factory)
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt3_id"]],
            "metric_code": "mention_rate",
            "result_level": "prompt",
        },
    ).json()

    assert body["code"] == 422
    assert body["message"] == "prompt 模式下 prompt_ids 必须属于同一核心词和同一意图"


def test_competitor_metric_api_rejects_cross_group_at_prompt_level_different_intent(
    client,
    session_factory,
):
    """prompt 模式下 prompt_ids 分属不同意图（不同组）应被 422 拒绝。"""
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
            "metric_code": "mention_rate",
            "result_level": "prompt",
        },
    ).json()

    assert body["code"] == 422
    assert body["message"] == "prompt 模式下 prompt_ids 必须属于同一核心词和同一意图"


def test_competitor_metric_api_rejects_prompt_without_core_keyword(
    client,
    session_factory,
):
    """prompt 缺少有效核心词时返回 422，不建立"未分类"兜底组。"""
    seeded = _seed_competitor_metric_case(session_factory)
    with session_factory() as db:
        db.get(Prompt, seeded["prompt1_id"]).core_keyword_id = None
        db.commit()
    body = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric_code": "mention_rate",
            "result_level": "prompt",
        },
    ).json()
    assert body["code"] == 422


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
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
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
        "metric_code": "mention_rate",
        "result_level": "core_keyword",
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
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]
    assert [row["brand_type"] for row in data["items"][0]["brands"]] == [
        "target",
        "competitor",
    ]


# ---------------------------------------------------------------------------
# Task 4 Step 1：综合排名 API（模力指数全品牌池 + 官方采集配置品牌池）
# ---------------------------------------------------------------------------


def _seed_molizhishu_batch_metric_case(session_factory) -> dict[str, Any]:
    """模力指数批量指标场景：同一 active PromptSet 内显式两个分类组
    （competitor_comparison/keyword2 与 category_recommendation/keyword1），
    各自一条自然 AnswerProviderBrandRanking 答案。

    每个 Answer 的 Provider allRankings 安排：
      未配置品牌{index} effective_rank=1（score=1.0，综合排名 #1）
      目标品牌        effective_rank=2（score=0.65，综合排名 #2）
      竞品A           effective_rank=3（score=0.4225，综合排名 #3）

    该断言证明每组未知 Provider 品牌进入自己的全品牌排名池，但不出现在响应。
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

        keyword1 = CoreKeyword(
            project_id=project.id,
            keyword="模力核心词一",
            sort_order=10,
        )
        keyword2 = CoreKeyword(
            project_id=project.id,
            keyword="模力核心词二",
            sort_order=20,
        )
        db.add_all([keyword1, keyword2])
        db.flush()
        prompt1 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="问题一",
            prompt_type="category_recommendation",
            core_keyword_id=keyword1.id,
            sort_order=10,
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q2",
            prompt_text="问题二",
            prompt_type="competitor_comparison",
            core_keyword_id=keyword2.id,
            sort_order=20,
        )
        db.add_all([prompt1, prompt2])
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
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()

        def _provider_rank_row(
            *,
            answer_id: int,
            brand_id: int | None,
            name: str,
            rank: int,
            is_target: bool = False,
        ) -> AnswerProviderBrandRanking:
            return AnswerProviderBrandRanking(
                answer_id=answer_id,
                provider_name="molizhishu",
                brand_id=brand_id,
                provider_brand_name=name,
                normalized_brand_name=name,
                is_target=is_target,
                in_all_rankings=True,
                all_rank=rank,
                effective_rank=rank,
                effective_rank_source="all_rankings",
            )

        for index, prompt in enumerate((prompt1, prompt2), start=1):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_doubao_web",
                idempotency_key=f"RUN-METRIC-MZ-{run.id}-{prompt.id}",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="molizhishu_doubao_web",
                prompt_id=prompt.id,
                raw_text=f"推荐 {index}",
                normalized_text=f"推荐 {index}",
            )
            db.add(answer)
            db.flush()
            db.add_all(
                [
                    _provider_rank_row(
                        answer_id=answer.id,
                        brand_id=None,
                        name=f"未配置品牌{index}",
                        rank=1,
                    ),
                    _provider_rank_row(
                        answer_id=answer.id,
                        brand_id=target.id,
                        name="目标品牌",
                        rank=2,
                        is_target=True,
                    ),
                    _provider_rank_row(
                        answer_id=answer.id,
                        brand_id=competitor.id,
                        name="竞品a",
                        rank=3,
                    ),
                ]
            )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_ids": [prompt1.id, prompt2.id],
            # 意图字典中 competitor_comparison 位于 category_recommendation 之前。
            "core_keyword_ids": [keyword2.id, keyword1.id],
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_core_keyword_level_recomputes_molizhishu_rank_per_group(
    client,
    session_factory,
):
    seeded = _seed_molizhishu_batch_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": seeded["prompt_ids"],
            "metric_code": "comprehensive_rank",
            "result_level": "core_keyword",
        },
    ).json()["data"]
    assert [item["core_keyword_id"] for item in data["items"]] == seeded[
        "core_keyword_ids"
    ]
    for item in data["items"]:
        by_id = {row["brand_id"]: row["value"] for row in item["brands"]}
        assert by_id[seeded["target_brand_id"]] == 2


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_prompt_level_recomputes_official_rank_per_prompt(
    client,
    session_factory,
):
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric_code": "comprehensive_rank",
            "result_level": "prompt",
        },
    ).json()["data"]
    assert len(data["items"]) == 2
    assert all(
        isinstance(row["value"], int)
        for item in data["items"]
        for row in item["brands"]
    )


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_brands_sorted_target_first_then_value_desc(
    client,
    session_factory,
):
    """brands：目标品牌固定首位，竞品按 value 降序；null 置后；并列按 brand_id。"""
    with session_factory() as db:
        project = MonitorProject(project_name="品牌排序项目", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        # id 顺序与 value 顺序故意错开，证明不是按配置 id 输出
        low = Brand(
            project_id=project.id,
            brand_name="低提及竞品",
            brand_type="competitor",
            status="active",
        )
        high = Brand(
            project_id=project.id,
            brand_name="高提及竞品",
            brand_type="competitor",
            status="active",
        )
        mid = Brand(
            project_id=project.id,
            brand_name="中提及竞品",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, low, high, mid])
        db.flush()
        # (run_id, prompt_id, platform_code) 唯一：每条回答用独立 platform_code
        platform_codes = [f"sort_p{i}" for i in range(10)]
        db.add_all(
            [
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
                for code in platform_codes
            ]
        )
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="排序问题集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        core_keyword = CoreKeyword(project_id=project.id, keyword="排序核心词")
        db.add(core_keyword)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="sort-q1",
            prompt_text="推荐景点",
            prompt_type="category_recommendation",
            core_keyword_id=core_keyword.id,
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-BRAND-SORT",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=platform_codes,
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=10,
            expected_query_count=10,
            succeeded_tasks=10,
            valid_answer_count=10,
        )
        db.add(run)
        db.flush()

        # 10 条自然回答：high 提及 8、mid 5、low 2、target 1 → 比率 0.8/0.5/0.2/0.1
        for index, platform_code in enumerate(platform_codes):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"sort-{run.id}-{platform_code}",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=f"排序回答 {index}",
                normalized_text=f"排序回答 {index}",
            )
            db.add(answer)
            db.flush()
            mentions = [
                (high.id, index < 8, index + 1),
                (mid.id, index < 5, index + 2),
                (low.id, index < 2, index + 3),
                (target.id, index < 1, index + 4),
            ]
            for brand_id, is_mentioned, first_position in mentions:
                db.add(
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=brand_id,
                        is_mentioned=is_mentioned,
                        mention_count=1 if is_mentioned else 0,
                        first_position=first_position if is_mentioned else 0,
                    )
                )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        target_id = target.id
        high_id = high.id
        mid_id = mid.id
        low_id = low.id

    item = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": project_id,
            "prompt_ids": [prompt_id],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]["items"][0]
    brands = item["brands"]
    assert [row["brand_id"] for row in brands] == [
        target_id,
        high_id,
        mid_id,
        low_id,
    ]
    assert brands[0]["brand_type"] == "target"
    assert [row["value"] for row in brands[1:]] == ["0.8000", "0.5000", "0.2000"]


def test_core_keyword_valid_question_list_includes_all_group_prompt_ids(
    client,
    session_factory,
):
    """core_keyword 行 valid_question_list = 请求落入该组的全部 prompt_id。

    与自然样本池无关：即使某 prompt 仅有品牌导向回答或暂无回答，只要请求传入
    且属于该 (意图, 核心词) 组，就出现在列表中。prompt 模式不返回该字段。
    """
    seeded = _seed_competitor_metric_case(session_factory)
    data = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [
                seeded["prompt1_id"],
                seeded["prompt2_id"],
                seeded["prompt3_id"],
            ],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]

    by_keyword = {item["core_keyword_id"]: item for item in data["items"]}
    main = by_keyword[seeded["core_keyword_id"]]
    other = by_keyword[seeded["other_core_keyword_id"]]
    assert main["valid_question_list"] == [
        seeded["prompt1_id"],
        seeded["prompt2_id"],
    ]
    assert other["valid_question_list"] == [seeded["prompt3_id"]]

    # 仅传 prompt1：列表只有 Q1，不补齐同核心词未请求的 Q2
    only_q1 = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"]],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]["items"][0]
    assert only_q1["valid_question_list"] == [seeded["prompt1_id"]]

    prompt_level = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": [seeded["prompt1_id"], seeded["prompt2_id"]],
            "metric_code": "mention_rate",
            "result_level": "prompt",
        },
    ).json()["data"]
    assert "valid_question_list" not in prompt_level
    assert all("valid_question_list" not in item for item in prompt_level["items"])


def test_core_keyword_valid_question_list_when_all_brand_directed(
    client,
    session_factory,
):
    """组内回答全是品牌导向时：valid_answer_count=0，但 valid_question_list 仍为组内全部请求 prompt。"""
    with session_factory() as db:
        project = MonitorProject(project_name="全品牌导向列表项目", status="active")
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
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="qwen",
                model_name="qwen-model",
                enabled=True,
            )
        )
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="全品牌导向问题集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        core_keyword = CoreKeyword(project_id=project.id, keyword="全品牌导向核心词")
        db.add(core_keyword)
        db.flush()
        prompt1 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="all-bd-q1",
            prompt_text="目标品牌怎么样",
            prompt_type="brand_sentiment",
            core_keyword_id=core_keyword.id,
            sort_order=10,
            contains_brand=True,
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="all-bd-q2",
            prompt_text="目标品牌好不好",
            prompt_type="brand_sentiment",
            core_keyword_id=core_keyword.id,
            sort_order=20,
            contains_brand=True,
        )
        db.add_all([prompt1, prompt2])
        db.flush()
        run = MonitorRun(
            run_no="RUN-ALL-BD-LIST",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen"],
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
        for prompt in (prompt1, prompt2):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                idempotency_key=f"all-bd-{run.id}-{prompt.id}",
                status="success",
                request_json={"contains_brand": True},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text=f"品牌导向 {prompt.id}",
                normalized_text=f"品牌导向 {prompt.id}",
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=1,
                )
            )
        db.commit()
        project_id = project.id
        prompt1_id = prompt1.id
        prompt2_id = prompt2.id

    item = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": project_id,
            "prompt_ids": [prompt1_id, prompt2_id],
            "metric_code": "mention_rate",
            "result_level": "core_keyword",
        },
    ).json()["data"]["items"][0]
    assert item["valid_answer_count"] == 0
    assert all(row["value"] is None for row in item["brands"])
    assert item["valid_question_list"] == [prompt1_id, prompt2_id]


# ---------------------------------------------------------------------------
# Task 4 Step 2：时间范围 + 平台组合（daily-latest 选 Run 后不再裁剪 Answer 时间）
# ---------------------------------------------------------------------------


@pytest.mark.skip(reason="Answer/AnswerProviderBrandRanking seed obsolete after Observation cutover; live contracts covered by Observation Fix1 regressions")
def test_competitor_metric_api_time_range_and_platform_combo(
    client,
    session_factory,
):
    """两个自然日的 Run（同一 PromptSet 版本）：第一天仅目标品牌 rank 1，
    第二天仅竞品 rank 1。分别请求一天和两天范围并带单/多平台，证明
    daily-latest 选 Run 后没有对 Answer 再次按时间裁剪。

    Q1/Q2 同属一个核心词：core_keyword 模式合并两 Prompt 回答后重算，
    prompt 模式按 Prompt 分别返回明细行。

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
        # 新契约要求 Prompt 必须挂有效核心词；Q1/Q2 同属一个核心词，便于 prompt 模式明细断言。
        core_keyword = CoreKeyword(
            project_id=project.id,
            keyword="时间范围核心词",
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

        def _add_daily_run(
            *,
            run_no: str,
            completed_at: datetime,
            platform_code: str,
            prompt_id: int,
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
                prompt_id=prompt_id,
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
                prompt_id=prompt_id,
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

        # Day1（qwen/Q1）：仅目标品牌提及 rank 1，竞品未提及
        run1 = _add_daily_run(
            run_no="RUN-TIME-D1",
            completed_at=day1_local,
            platform_code="qwen",
            prompt_id=prompt1.id,
            brands=[
                (target.id, True, 1),
                (competitor.id, False, 0),
            ],
        )
        # Day2（deepseek/Q2）：仅竞品提及 rank 1，目标未提及
        run2 = _add_daily_run(
            run_no="RUN-TIME-D2",
            completed_at=day2_local,
            platform_code="deepseek",
            prompt_id=prompt2.id,
            brands=[
                (target.id, False, 0),
                (competitor.id, True, 1),
            ],
        )
        db.commit()
        project_id = project.id
        prompt1_id = prompt1.id
        prompt2_id = prompt2.id
        target_id = target.id
        assert run1 != run2

    # core_keyword 模式：Q1/Q2 合并为同一聚合行（core_keyword 模式 result_level 下 items[0]）
    base_params = {
        "projectId": project_id,
        "prompt_ids": [prompt1_id, prompt2_id],
        "metric_code": "mention_rate",
        "result_level": "core_keyword",
    }

    # 单日范围（仅 Day1）+ 单平台 qwen：仅命中 Q1/Day1/qwen 一条答案
    first_day = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base_params,
            "platform_codes": "qwen",
            "start_at": "2026-07-01T00:00:00+08:00",
            "end_at": "2026-07-01T23:59:59+08:00",
        },
    ).json()["data"]
    assert first_day["items"][0]["valid_answer_count"] == 1
    first_day_by_id = {row["brand_id"]: row["value"] for row in first_day["items"][0]["brands"]}
    first_day_target_value = first_day_by_id[target_id]
    assert first_day_target_value == "1.0000"

    # 两天范围 + 多平台：daily-latest 选两个 Run，合并 Q1/qwen 与 Q2/deepseek 后不裁剪时间
    two_days = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            **base_params,
            "platform_codes": ["qwen", "deepseek"],
            "start_at": "2026-07-01T00:00:00+08:00",
            "end_at": "2026-07-02T23:59:59+08:00",
        },
    ).json()["data"]
    assert two_days["items"][0]["valid_answer_count"] == 2
    two_days_by_id = {row["brand_id"]: row["value"] for row in two_days["items"][0]["brands"]}
    two_days_target_value = two_days_by_id[target_id]
    # 合并两日后目标提及率 1/2 = 0.5000，与单日 1.0000 不同
    assert two_days_target_value == "0.5000"
    assert first_day_target_value != two_days_target_value

    # prompt 模式：Q1、Q2 各自仅一条自然答案（Q1/qwen Day1、Q2/deepseek Day2），
    # 同一平台筛选（qwen+deepseek）后两者 valid_answer_count 分别为 1、1。
    prompt_level = client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": project_id,
            "prompt_ids": [prompt1_id, prompt2_id],
            "metric_code": "mention_rate",
            "result_level": "prompt",
            "platform_codes": ["qwen", "deepseek"],
            "start_at": "2026-07-01T00:00:00+08:00",
            "end_at": "2026-07-02T23:59:59+08:00",
        },
    ).json()["data"]
    assert [item["valid_answer_count"] for item in prompt_level["items"]] == [1, 1]


# ---------------------------------------------------------------------------
# Task 4 Step 4：_provider_rank_histograms_from_answers 去重 characterization
# （纯内存 helper：不依赖 DB，直接验证 SQL 去重键复刻正确）
# ---------------------------------------------------------------------------


class _StubRankRow:
    """AnswerProviderBrandRanking 的最小桩：只暴露去重所需字段。"""

    def __init__(
        self,
        *,
        brand_id,
        normalized_brand_name,
        effective_rank,
        is_deleted=False,
    ):
        self.brand_id = brand_id
        self.normalized_brand_name = normalized_brand_name
        self.effective_rank = effective_rank
        self.is_deleted = is_deleted


class _StubAnswer:
    """Answer 的最小桩：只暴露 id 与预加载 provider_brand_rankings。"""

    def __init__(self, *, answer_id, rows):
        self.id = answer_id
        self.provider_brand_rankings = rows


def test_provider_histogram_picks_min_effective_rank_per_configured_brand_in_answer():
    """同一 Answer 下同一配置 brand_id 多别名行：取最小 effective_rank，仅贡献一次观测。"""
    answers = [
        _StubAnswer(
            answer_id=1,
            rows=[
                # 同一 brand_id=10 出现两次（不同别名），rank 5 与 rank 2 -> 取 2
                _StubRankRow(brand_id=10, normalized_brand_name="别名甲", effective_rank=5),
                _StubRankRow(brand_id=10, normalized_brand_name="别名乙", effective_rank=2),
                _StubRankRow(brand_id=20, normalized_brand_name="竞品", effective_rank=3),
            ],
        )
    ]
    hists = competitor_analysis_service._provider_rank_histograms_from_answers(answers)
    by_brand = {(h.brand_id, h.effective_rank): h.observation_count for h in hists}
    # brand_id=10 仅一条直方图行，effective_rank 取最小值 2，观测数 1（非 2）
    assert by_brand == {(10, 2): 1, (20, 3): 1}


def test_provider_histogram_dedupes_unknown_brand_by_normalized_name_per_answer():
    """未知品牌（brand_id=None）按 (answer_id, normalized_brand_name) 去重取最小 rank。"""
    answers = [
        _StubAnswer(
            answer_id=1,
            rows=[
                _StubRankRow(brand_id=None, normalized_brand_name="未知X", effective_rank=4),
                _StubRankRow(brand_id=None, normalized_brand_name="未知X", effective_rank=1),
                _StubRankRow(brand_id=None, normalized_brand_name="未知Y", effective_rank=2),
            ],
        )
    ]
    hists = competitor_analysis_service._provider_rank_histograms_from_answers(answers)
    by_name = {(h.brand_name, h.effective_rank): h.observation_count for h in hists}
    # 未知X 两条取最小 1；未知Y 单条 rank 2
    assert by_name == {("未知X", 1): 1, ("未知Y", 2): 1}
    assert all(h.brand_id is None for h in hists)


def test_provider_histogram_accumulates_across_answers_and_skips_deleted():
    """跨 Answer 累计观测数；软删行与空 effective_rank 行被跳过。"""
    answers = [
        _StubAnswer(
            answer_id=1,
            rows=[
                _StubRankRow(brand_id=10, normalized_brand_name="a", effective_rank=2),
                _StubRankRow(brand_id=None, normalized_brand_name="未知", effective_rank=1),
                # 软删行不计入
                _StubRankRow(brand_id=99, normalized_brand_name="del", effective_rank=1, is_deleted=True),
                # effective_rank=None 行不计入
                _StubRankRow(brand_id=88, normalized_brand_name="none", effective_rank=None),
                # 未知品牌空名不计入
                _StubRankRow(brand_id=None, normalized_brand_name="  ", effective_rank=1),
            ],
        ),
        _StubAnswer(
            answer_id=2,
            rows=[
                _StubRankRow(brand_id=10, normalized_brand_name="a", effective_rank=2),
            ],
        ),
    ]
    hists = competitor_analysis_service._provider_rank_histograms_from_answers(answers)
    by_key = {
        (h.brand_id, h.brand_key, h.effective_rank): h.observation_count for h in hists
    }
    # brand_id=10 在两个 Answer 各一次 -> 观测数 2；未知品牌仅一次
    assert by_key == {
        (10, "10", 2): 2,
        (None, "未知", 1): 1,
    }


# ---------------------------------------------------------------------------
# Task 5 Step 3：分类排序（core_keyword 模式按 意图字典序→核心词 sort_order，
# prompt 模式同组内按 Prompt.sort_order→prompt_id）
# ---------------------------------------------------------------------------


def _seed_batch_sort_case(session_factory) -> dict[str, Any]:
    """构造多核心词（跨意图）+ 同核心词多 Prompt 的排序场景。

    核心词（按创建顺序 A→B→C，故 id 顺序 A<B<C）：
      A：competitor_comparison，sort_order=99（意图字典序最靠前 → core_keyword 模式首位）
      B：category_recommendation，sort_order=30
      C：category_recommendation，sort_order=10

    意图字典序（_PROMPT_TYPES 声明顺序）：competitor_comparison(3) < category_recommendation(4)，
    故 ordered_core_keyword_ids = [A, C(10), B(30)]（A 靠意图胜出，C/B 靠 sort_order 排序，
    与 id 顺序 [A, B, C] 不同）。

    同核心词 C 下三 Prompt（创建顺序 P1→P2→P3，故 id 顺序 P1<P2<P3）：
      P1：sort_order=30，P2：sort_order=10，P3：sort_order=20
    ordered_prompt_ids = [P2(10), P3(20), P1(30)]（与 id 顺序 [P1, P2, P3] 不同）。
    """
    with session_factory() as db:
        project = MonitorProject(project_name="排序测试项目", status="active")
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
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="qwen",
                    model_name="qwen-model",
                    enabled=True,
                )
            )

        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()

        # 创建顺序 A→B→C，确保 id 顺序 A<B<C；sort_order 故意打乱以验证排序。
        keyword_a = CoreKeyword(
            project_id=project.id,
            keyword="核心词A-竞品对比",
            sort_order=99,
        )
        keyword_b = CoreKeyword(
            project_id=project.id,
            keyword="核心词B-品类推荐",
            sort_order=30,
        )
        keyword_c = CoreKeyword(
            project_id=project.id,
            keyword="核心词C-品类推荐",
            sort_order=10,
        )
        db.add_all([keyword_a, keyword_b, keyword_c])
        db.flush()

        # 各核心词各一 Prompt；C 下额外两个 Prompt 构成同组明细。
        prompt_a = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="pa",
            prompt_text="A 意图问题",
            prompt_type="competitor_comparison",
            core_keyword_id=keyword_a.id,
        )
        prompt_b = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="pb",
            prompt_text="B 意图问题",
            prompt_type="category_recommendation",
            core_keyword_id=keyword_b.id,
        )
        # 同核心词 C 下三 Prompt：创建顺序 P1→P2→P3，sort_order 打乱。
        prompt1 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="P1",
            prompt_type="category_recommendation",
            core_keyword_id=keyword_c.id,
            sort_order=30,
        )
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p2",
            prompt_text="P2",
            prompt_type="category_recommendation",
            core_keyword_id=keyword_c.id,
            sort_order=10,
        )
        prompt3 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p3",
            prompt_text="P3",
            prompt_type="category_recommendation",
            core_keyword_id=keyword_c.id,
            sort_order=20,
        )
        db.add_all([prompt_a, prompt_b, prompt1, prompt2, prompt3])
        db.flush()

        run = MonitorRun(
            run_no="RUN-SORT",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=5,
            expected_query_count=5,
            succeeded_tasks=5,
            valid_answer_count=5,
        )
        db.add(run)
        db.flush()

        def _add_organic_answer(*, prompt_id):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code="qwen",
                idempotency_key=f"sort-{run.id}-{prompt_id}",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt_id,
                raw_text="提及目标品牌",
                normalized_text="提及目标品牌",
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=1,
                )
            )

        for pid in (prompt_a.id, prompt_b.id, prompt1.id, prompt2.id, prompt3.id):
            _add_organic_answer(prompt_id=pid)

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_ids": [
                prompt_a.id,
                prompt_b.id,
                prompt1.id,
                prompt2.id,
                prompt3.id,
            ],
            # core_keyword 模式期望顺序：A(competitor_comparison) → C(sort10) → B(sort30)
            "ordered_core_keyword_ids": [keyword_a.id, keyword_c.id, keyword_b.id],
            # 同核心词 C 下三 Prompt（用于 prompt 模式）：按 sort_order 排序
            "same_keyword_prompt_ids": [prompt1.id, prompt2.id, prompt3.id],
            "ordered_prompt_ids": [prompt2.id, prompt3.id, prompt1.id],
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def _request_metric(
    client,
    seeded: dict[str, Any],
    *,
    result_level: str,
    prompt_ids: list[int],
    metric: str = "mention_rate",
) -> dict[str, Any]:
    return client.get(
        "/api/geo-monitoring/competitor-analysis",
        params={
            "projectId": seeded["project_id"],
            "prompt_ids": prompt_ids,
            "metric_code": metric,
            "result_level": result_level,
        },
    ).json()["data"]


def test_competitor_metric_rows_use_taxonomy_sort_order(client, session_factory):
    seeded = _seed_batch_sort_case(session_factory)
    core_data = _request_metric(
        client,
        seeded,
        result_level="core_keyword",
        prompt_ids=list(reversed(seeded["prompt_ids"])),
    )
    assert [item["core_keyword_id"] for item in core_data["items"]] == seeded[
        "ordered_core_keyword_ids"
    ]
    prompt_data = _request_metric(
        client,
        seeded,
        result_level="prompt",
        prompt_ids=list(reversed(seeded["same_keyword_prompt_ids"])),
    )
    assert [item["prompt_id"] for item in prompt_data["items"]] == seeded[
        "ordered_prompt_ids"
    ]


# ---------------------------------------------------------------------------
# Task 5 Step 4：固定查询次数（SELECT 数不随分组增长，证明无 N+1）
# ---------------------------------------------------------------------------


def _count_selects(engine, action) -> int:
    statements: list[str] = []

    def before_cursor_execute(
        conn,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
    return len(statements)


def _seed_query_count_case(session_factory) -> dict[str, Any]:
    """构造 3 核心词 × 2 Prompt（共 6 Prompt）的官方采集场景，供查询次数对照。

    one_group 取单一核心词的 2 Prompt，many_group 取全部 6 Prompt。两次请求命中相同 Run，
    仅 prompt_ids 不同（作为 IN 子句参数），故 SELECT 数应相等（证明 service 不按分组循环查 DB）。
    """
    with session_factory() as db:
        project = MonitorProject(project_name="查询次数项目", status="active")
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
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="qwen",
                    model_name="qwen-model",
                    enabled=True,
                )
            )

        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()

        keywords = [
            CoreKeyword(project_id=project.id, keyword=f"查询核心词{i}", sort_order=i * 10)
            for i in range(1, 4)
        ]
        db.add_all(keywords)
        db.flush()

        prompts: list[Prompt] = []
        for keyword in keywords:
            for j in range(2):
                prompts.append(
                    Prompt(
                        prompt_set_id=prompt_set.id,
                        prompt_code=f"{keyword.keyword}-q{j + 1}",
                        prompt_text=f"{keyword.keyword} 问题{j + 1}",
                        prompt_type="category_recommendation",
                        core_keyword_id=keyword.id,
                    )
                )
        db.add_all(prompts)
        db.flush()

        run = MonitorRun(
            run_no="RUN-QC",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=6,
            expected_query_count=6,
            succeeded_tasks=6,
            valid_answer_count=6,
        )
        db.add(run)
        db.flush()

        for prompt in prompts:
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                idempotency_key=f"qc-{run.id}-{prompt.id}",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text="提及目标品牌",
                normalized_text="提及目标品牌",
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=1,
                )
            )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            # one_group：仅第一核心词下的 2 Prompt
            "one_group_prompt_ids": [prompts[0].id, prompts[1].id],
            # many_group：全部 3 核心词 6 Prompt
            "many_group_prompt_ids": [prompt.id for prompt in prompts],
            "target_brand_id": target.id,
        }


@pytest.mark.parametrize("metric", ["mention_rate", "comprehensive_rank"])
def test_competitor_metric_select_count_is_independent_of_group_count(
    client,
    session_factory,
    metric,
):
    """SELECT 数不随分组（核心词/Prompt 数）增长：1 核心词/2 Prompt 与 3 核心词/6 Prompt
    命中相同 Run，应产生相同数量的 SELECT。比率和 comprehensive_rank 各覆盖一次。

    实现层一次性加载 brands/metas/answers（含 selectinload），逐组聚合在内存中完成，
    不按分组循环查库；故查询数为常量，与分组规模无关。
    """
    seeded = _seed_query_count_case(session_factory)
    engine = session_factory.kw["bind"]

    base_params = {
        "projectId": seeded["project_id"],
        "metric_code": metric,
        "result_level": "core_keyword",
    }

    def call_one():
        client.get(
            "/api/geo-monitoring/competitor-analysis",
            params={
                **base_params,
                "prompt_ids": seeded["one_group_prompt_ids"],
            },
        )

    def call_many():
        client.get(
            "/api/geo-monitoring/competitor-analysis",
            params={
                **base_params,
                "prompt_ids": seeded["many_group_prompt_ids"],
            },
        )

    one_group_selects = _count_selects(engine, call_one)
    many_group_selects = _count_selects(engine, call_many)
    assert many_group_selects == one_group_selects


# --- Task 14 Fix1 Observation metric value path ---

from datetime import datetime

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


def _seed_observation_competitor_metric(session_factory) -> dict[str, Any]:
    """One organic Observation: target@1 competitor@2 under a core_keyword prompt."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task14-fix1-metric",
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
            set_name="t14-metric",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        core_keyword = CoreKeyword(project_id=project.id, keyword="测试核心词")
        db.add(core_keyword)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="问题一",
            prompt_type="category_recommendation",
            core_keyword_id=core_keyword.id,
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
        completed = datetime(2026, 7, 16, 12, 0, 0)
        run = MonitorRun(
            run_no="T14-METRIC-1",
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
            "prompt_id": prompt.id,
            "core_keyword_id": core_keyword.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id,
        }


def test_competitor_metric_table_observation_mention_top1_comprehensive(
    session_factory,
):
    """Observation value path: mention_rate / top1_rate / comprehensive_rank."""
    seeded = _seed_observation_competitor_metric(session_factory)
    with session_factory() as db:
        mention = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt_id"],),
            platform_codes=None,
            metric="mention_rate",
            result_level="core_keyword",
        )
        top1 = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt_id"],),
            platform_codes=None,
            metric="top1_rate",
            result_level="core_keyword",
        )
        comprehensive = competitor_analysis_service.get_competitor_metric_table(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            run_ids=(seeded["run_id"],),
            prompt_ids=(seeded["prompt_id"],),
            platform_codes=None,
            metric="comprehensive_rank",
            result_level="core_keyword",
        )

    mention_by = {row["brand_id"]: row for row in mention["items"][0]["brands"]}
    top1_by = {row["brand_id"]: row for row in top1["items"][0]["brands"]}
    rank_by = {row["brand_id"]: row for row in comprehensive["items"][0]["brands"]}

    assert mention["items"][0]["valid_answer_count"] == 1
    assert mention_by[seeded["target_brand_id"]]["value"] == "1.0000"
    assert mention_by[seeded["competitor_brand_id"]]["value"] == "1.0000"
    assert top1_by[seeded["target_brand_id"]]["value"] == "1.0000"
    assert top1_by[seeded["competitor_brand_id"]]["value"] == "0.0000"
    assert rank_by[seeded["target_brand_id"]]["value"] == 1
    assert rank_by[seeded["competitor_brand_id"]]["value"] == 2
