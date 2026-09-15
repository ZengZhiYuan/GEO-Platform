"""Task 2/3：竞品分析按问题与指标查询（精简聚合服务 + 公开 API）契约测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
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

    A4 对应 Observation.contains_brand=True，证明品牌导向回答不进入
    valid_answer_count、提及率或 TopN 分子（metric_engine 按 contains_brand 分流）。

    Task 6 后 legacy QueryTask/Answer/AnswerBrandResult 已删除，改为
    Observation × ObservationBrand 事实行；candidate 品牌无 RunBrandScope，
    不写 ObservationBrand（其影响仅由 skipped 旧值测试依赖，已废弃）。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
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

        completed = datetime.now(timezone.utc)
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
            completed_at=completed,
            finished_at=completed,
            total_tasks=5,
            expected_query_count=5,
            succeeded_tasks=5,
            valid_answer_count=4,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()

        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        scope_by_brand_id = {
            s.configured_brand_id_snapshot: s for s in scopes
        }

        def _add_observation(*, prompt_id, platform_code, contains_brand, text, brands):
            observation = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=contains_brand,
                raw_text=text,
                normalized_text=text,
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
            for brand_id, is_mentioned, first_position in brands:
                scope = scope_by_brand_id.get(brand_id)
                if scope is None:
                    continue  # candidate 品牌无 RunBrandScope 行
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        run_brand_scope_id=scope.id,
                        is_mentioned=is_mentioned,
                        mention_count=1 if is_mentioned else 0,
                        first_position=first_position if is_mentioned else 0,
                        rank_no=None,
                        rank_source="organic",
                        rank_source_detail="first_position",
                        in_provider_global_ranking=False,
                        source_rank_json=None,
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
            return observation

        # A1：Q1/qwen，目标 rank=1，竞品 rank=2（按 first_position 排序）
        _add_observation(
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
        _add_observation(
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
        _add_observation(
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
        _add_observation(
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
        _add_observation(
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
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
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
        completed = datetime.now(timezone.utc)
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
            completed_at=completed,
            finished_at=completed,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        for prompt in (prompt1, prompt2):
            observation = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=f"品牌导向 {prompt.id}",
                normalized_text=f"品牌导向 {prompt.id}",
                model_name="qwen-model",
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
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=1,
                    rank_no=None,
                    rank_source="organic",
                    rank_source_detail="first_position",
                    in_provider_global_ranking=False,
                    source_rank_json=None,
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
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

        completed = datetime.now(timezone.utc)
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
            completed_at=completed,
            finished_at=completed,
            total_tasks=5,
            expected_query_count=5,
            succeeded_tasks=5,
            valid_answer_count=5,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()
        # Task 6：排序用例只断言行序，不依赖回答值；不再种子 legacy 回答行。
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
