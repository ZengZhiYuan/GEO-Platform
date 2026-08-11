"""Task P0-3：AI 对话记录问题聚合接口测试。"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient
from app.geo_monitoring.services.metadata import (
    resolve_display_source_type,
    resolve_prompt_type_label,
)


def _seed_multi_prompt_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
) -> dict[str, Any]:
    project = MonitorProject(
        project_name="对话记录测试",
        status="active",
        official_domain="example.com",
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

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="对话集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt_a = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    prompt_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q2",
        prompt_text="杭州有哪些演艺项目？",
        prompt_type="category_explore",
    )
    db.add_all([prompt_a, prompt_b])
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-CONV-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms) * 2,
        expected_query_count=len(platforms) * 2,
        succeeded_tasks=len(platforms) * 2,
        valid_answer_count=len(platforms) * 2,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    answer_ids: dict[str, int] = {}
    for prompt in (prompt_a, prompt_b):
        for platform_code in platforms:
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"conv-{run.id}-{prompt.id}-{platform_code}",
                status="success",
                completed_at=now,
                finished_at=now,
                request_json={"contains_brand": False},  # Task 5：严格快照
            )
            db.add(task)
            db.flush()

            text = f"{platform_code} 推荐目标品牌。"
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=now,
            )
            db.add(answer)
            db.flush()
            answer_ids[f"{prompt.id}-{platform_code}"] = answer.id

            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    sentiment="positive",
                )
            )
            if prompt.id == prompt_a.id and platform_code == "qwen":
                db.add(
                    AnswerCitation(
                        answer_id=answer.id,
                        citation_no=1,
                        title="官方介绍",
                        url="https://example.com/intro",
                        domain="example.com",
                        source_type="web",
                    )
                )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "prompt_a_id": prompt_a.id,
        "prompt_b_id": prompt_b.id,
        "target_brand_id": target.id,
        "platforms": platforms,
        "answer_ids": answer_ids,
    }


@pytest.fixture
def conversation_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_multi_prompt_run(db)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_lists_answer_rows(client, conversation_run):
    """主表按回答粒度返回，字段对齐原型列。"""
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    # 不传 run_id 时展示项目全历史，顶层 run_id 为 null；行内仍带回所属 run_id
    assert data["run_id"] is None
    # 2 prompts × 2 platforms = 4 条回答
    assert data["total"] == 4
    assert len(data["items"]) == 4

    prompt_ids = {item["prompt_id"] for item in data["items"]}
    assert prompt_ids == {
        conversation_run["prompt_a_id"],
        conversation_run["prompt_b_id"],
    }
    assert {item["run_id"] for item in data["items"]} == {conversation_run["run_id"]}
    assert {item["answer_id"] for item in data["items"]} == set(
        conversation_run["answer_ids"].values()
    )

    row = next(
        item
        for item in data["items"]
        if item["prompt_id"] == conversation_run["prompt_a_id"]
        and item["platform_code"] == "qwen"
    )
    assert row["prompt_text"] == "哪个文旅品牌更值得推荐？"
    assert row["platform_code"] == "qwen"
    assert row["platform_name"]
    assert row["endpoint_type"] in ("web", "app")
    assert row["endpoint_type_label"] in ("网页", "手机")
    assert "prompt_type" in row
    assert "prompt_type_label" in row
    assert "core_keyword" in row
    assert "collected_at" in row
    assert row["collected_at"] is not None
    assert row["is_brand_mentioned"] is True
    assert row["sentiment"] == "positive"
    # 旧聚合字段不再出现
    assert "valid_answer_count" not in row
    assert "platform_metrics" not in row
    assert "visibility_rate" not in row


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_excludes_invalid_answer_rows(client, session_factory):
    """主表不展示失败任务或空正文回答。"""
    with session_factory() as db:
        seeded = _seed_valid_answer_boundary_run(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
        params={"run_id": seeded["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["platform_code"] == "qwen"
    assert data["items"][0]["is_brand_mentioned"] is True


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_unmentioned_sentiment_is_null(
    client, session_factory, monkeypatch
):
    """未提及目标品牌时 is_brand_mentioned=false 且 sentiment=null。"""
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        project = MonitorProject(project_name="未提及情绪", status="active")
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
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="未提及集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="no-mention",
            prompt_text="周末去哪里玩？",
            prompt_type="category_recommendation",
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义千问",
                model_name="qwen-model",
                enabled=True,
                extra_config={"base_platform": "qwen", "endpoint_type": "web"},
            )
        )
        run = MonitorRun(
            run_no="RUN-NO-MENTION",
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
            idempotency_key=f"no-mention-{run.id}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text="可以去公园散步。",
            normalized_text="可以去公园散步。",
            model_name="qwen-model",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=db.execute(
                    select(Brand.id).where(
                        Brand.project_id == project.id,
                        Brand.brand_type == "target",
                    )
                ).scalar_one(),
                is_mentioned=False,
                mention_count=0,
                first_position=None,
                sentiment="positive",
            )
        )
        db.commit()
        project_id = project.id
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.json()["code"] == 0
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    row = body["data"]["items"][0]
    assert row["is_brand_mentioned"] is False
    assert row["sentiment"] is None
    assert row["endpoint_type"] == "web"
    assert row["endpoint_type_label"] == "网页"
    assert row["platform_name"] == "通义千问"


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_includes_core_keyword(client, session_factory):
    """主表带回核心词字段。"""
    with session_factory() as db:
        seeded = _seed_taxonomy_conversation_run(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
        params={"prompt_ids": [seeded["prompt_rec_id"]]},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] >= 1
    row = body["data"]["items"][0]
    assert row["core_keyword_id"] == seeded["kw_a_id"]
    assert row["core_keyword"] == "杭州景点"
    assert row["prompt_type_label"]


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_sorted_by_collected_at_desc(
    client, session_factory, monkeypatch
):
    """主表按监测时间倒序，最新回答排在前面。"""
    patch_fake_llm_for_analyze(monkeypatch)

    with session_factory() as db:
        project = MonitorProject(project_name="对话时间测试", status="active")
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
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="时间集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="time",
            prompt_text="对话时间问题",
            prompt_type="generic",
        )
        db.add(prompt)
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )
        run = MonitorRun(
            run_no="RUN-TIME",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()

        earlier = datetime(2026, 6, 1, 8, 0, 0, tzinfo=timezone.utc)
        latest = datetime(2026, 6, 1, 12, 30, 0, tzinfo=timezone.utc)
        for platform_code, collected_at in (
            ("qwen", earlier),
            ("deepseek", latest),
        ):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"time-{run.id}-{platform_code}",
                status="success",
                completed_at=collected_at,
                finished_at=collected_at,
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            db.add(
                Answer(
                    task_id=task.id,
                    platform_code=platform_code,
                    prompt_id=prompt.id,
                    raw_text="推荐目标品牌",
                    normalized_text="推荐目标品牌",
                    model_name=f"{platform_code}-model",
                    collected_at=collected_at,
                )
            )
        db.commit()
        project_id = project.id
        run_id = run.id
        prompt_id = prompt.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.json()["code"] == 0

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 2
    row = body["data"]["items"][0]
    assert row["prompt_id"] == prompt_id
    assert row["platform_code"] == "deepseek"
    assert str(row["collected_at"]).startswith("2026-06-01T12:30:00")


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_filter_combo")
def test_conversation_questions_keyword_filter(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"keyword": "杭州"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    # prompt_b × 2 platforms
    assert data["total"] == 2
    assert {item["prompt_id"] for item in data["items"]} == {
        conversation_run["prompt_b_id"]
    }


def _seed_taxonomy_conversation_run(db) -> dict[str, Any]:
    """多种子：意图 / 核心词 / 监测问题三筛选。"""
    project = MonitorProject(
        project_name="分析范围筛选测试",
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
    kw_a = CoreKeyword(project_id=project.id, keyword="杭州景点", sort_order=1)
    kw_b = CoreKeyword(project_id=project.id, keyword="亲子游", sort_order=2)
    db.add_all([kw_a, kw_b])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="范围集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    # 存储别名 recommendation，应由字典 code category_recommendation 命中
    prompt_rec = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="rec-1",
        prompt_text="杭州最值得去的景点有哪些？",
        prompt_type="recommendation",
        core_keyword_id=kw_a.id,
    )
    prompt_sent = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="sent-1",
        prompt_text="宋城演艺口碑怎么样？",
        prompt_type="brand_sentiment",
        core_keyword_id=kw_b.id,
    )
    prompt_rec_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="rec-2",
        prompt_text="杭州亲子游怎么安排？",
        prompt_type="category_recommendation",
        core_keyword_id=kw_b.id,
    )
    db.add_all([prompt_rec, prompt_sent, prompt_rec_b])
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
        run_no="RUN-TAX-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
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
    for prompt in (prompt_rec, prompt_sent, prompt_rec_b):
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key=f"tax-{run.id}-{prompt.id}",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
            completed_at=now,
            finished_at=now,
        )
        db.add(task)
        db.flush()
        text = f"回答：{prompt.prompt_text}"
        db.add(
            Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
                model_name="qwen-model",
                collected_at=now,
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "kw_a_id": kw_a.id,
        "kw_b_id": kw_b.id,
        "prompt_rec_id": prompt_rec.id,
        "prompt_sent_id": prompt_sent.id,
        "prompt_rec_b_id": prompt_rec_b.id,
    }


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_filter_combo")
def test_conversation_questions_prompt_ids_filter(client, session_factory):
    with session_factory() as db:
        seeded = _seed_taxonomy_conversation_run(db)

    project_id = seeded["project_id"]
    base = f"/api/geo-monitoring/projects/{project_id}/conversation-questions"

    by_prompt = client.get(
        base, params={"prompt_ids": [seeded["prompt_sent_id"]]}
    ).json()
    assert by_prompt["code"] == 0
    assert by_prompt["data"]["total"] == 1
    assert by_prompt["data"]["items"][0]["prompt_id"] == seeded["prompt_sent_id"]

    multi = client.get(
        base,
        params={
            "prompt_ids": [seeded["prompt_rec_id"], seeded["prompt_rec_b_id"]],
        },
    ).json()
    assert multi["code"] == 0
    assert multi["data"]["total"] == 2
    assert {item["prompt_id"] for item in multi["data"]["items"]} == {
        seeded["prompt_rec_id"],
        seeded["prompt_rec_b_id"],
    }

    foreign = client.get(base, params={"prompt_ids": [9_999_999]}).json()
    assert foreign["code"] == 0
    assert foreign["data"]["total"] == 0
    assert foreign["data"]["items"] == []


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_export_respects_prompt_ids_filter(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_taxonomy_conversation_run(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions/export",
        params={
            "prompt_ids": [seeded["prompt_rec_id"]],
            "format": "csv",
        },
    )
    assert response.status_code == 200
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 2  # header + one answer row
    assert rows[0] == [
        "AI平台",
        "端点",
        "意图",
        "核心词",
        "问题内容",
        "监测时间",
        "是否提及品牌",
        "情绪倾向",
    ]
    assert "杭州最值得去的景点有哪些？" in rows[1][4]


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_filter_combo")
def test_conversation_questions_platform_codes_filter(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"platform_codes": ["qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert body["data"]["total"] == 2
    assert {item["platform_code"] for item in items} == {"qwen"}
    assert conversation_run["prompt_a_id"] in {item["prompt_id"] for item in items}


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_lists_all_runs_and_supports_filters(
    client, session_factory, monkeypatch
):
    """不传 run_id 时按回答粒度返回全历史，并支持时间/关键词筛选。"""
    patch_fake_llm_for_analyze(monkeypatch)

    with session_factory() as db:
        project = MonitorProject(project_name="全历史对话", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="历史集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="hist",
            prompt_text="杭州文旅值得推荐吗？",
            prompt_type="generic",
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

        older = datetime(2026, 5, 1, 10, 0, 0, tzinfo=timezone.utc)
        newer = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc)
        run_ids: list[int] = []
        for idx, collected_at in enumerate((older, newer), start=1):
            run = MonitorRun(
                run_no=f"RUN-HIST-{idx}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=1,
                completed_at=collected_at,
                finished_at=collected_at,
            )
            db.add(run)
            db.flush()
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                idempotency_key=f"hist-{run.id}-qwen",
                status="success",
                request_json={"contains_brand": False},
                completed_at=collected_at,
                finished_at=collected_at,
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text="推荐目标品牌",
                normalized_text="推荐目标品牌",
                model_name="qwen-model",
                collected_at=collected_at,
            )
            db.add(answer)
            db.flush()
            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    sentiment="positive",
                )
            )
            run_ids.append(run.id)
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        older_run_id, newer_run_id = run_ids

    all_resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions"
    )
    all_body = all_resp.json()
    assert all_body["code"] == 0
    all_data = all_body["data"]
    assert all_data["run_id"] is None
    assert all_data.get("data_scope") is None
    assert all_data["total"] == 2
    assert [item["run_id"] for item in all_data["items"]] == [
        newer_run_id,
        older_run_id,
    ]
    assert all(item["prompt_id"] == prompt_id for item in all_data["items"])

    scoped = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"run_id": older_run_id},
    ).json()["data"]
    assert scoped["run_id"] == older_run_id
    assert scoped["total"] == 1
    assert scoped["items"][0]["run_id"] == older_run_id

    by_time = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={
            "start_at": "2026-06-01T00:00:00+00:00",
            "end_at": "2026-06-30T23:59:59+00:00",
        },
    ).json()["data"]
    # 有时间无 run_id：走 daily_latest 期间口径，列出命中 Run 内回答
    assert by_time["data_scope"]["mode"] == "daily_latest"
    assert by_time["total"] == 1
    assert by_time["items"][0]["run_id"] == newer_run_id
    assert by_time["items"][0]["platform_code"] == "qwen"

    by_keyword = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"keyword": "杭州"},
    ).json()["data"]
    assert by_keyword["total"] == 2

    by_platform = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"platform_codes": "qwen"},
    ).json()["data"]
    assert by_platform["total"] == 2
    assert {item["platform_code"] for item in by_platform["items"]} == {"qwen"}

    miss = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"keyword": "不存在的词"},
    ).json()["data"]
    assert miss["total"] == 0
    assert miss["items"] == []

    answers_all = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/"
        f"{prompt_id}/answers"
    ).json()["data"]
    assert answers_all["run_id"] is None
    assert answers_all.get("data_scope") is None
    assert answers_all["total"] == 2
    assert {item["run_id"] for item in answers_all["items"]} == {
        newer_run_id,
        older_run_id,
    }
    assert [item["run_id"] for item in answers_all["items"]] == [
        newer_run_id,
        older_run_id,
    ]

    answers_scoped = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/"
        f"{prompt_id}/answers",
        params={"run_id": older_run_id},
    ).json()["data"]
    assert answers_scoped["run_id"] == older_run_id
    assert answers_scoped["total"] == 1
    assert answers_scoped["items"][0]["run_id"] == older_run_id


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_question_answers_detail(client, conversation_run):
    project_id = conversation_run["project_id"]
    prompt_id = conversation_run["prompt_a_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["prompt_id"] == prompt_id
    # 不传 run_id：顶层为 null；明细行仍带回所属 run_id
    assert data["run_id"] is None
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert {item["run_id"] for item in data["items"]} == {conversation_run["run_id"]}

    qwen_item = next(
        item for item in data["items"] if item["platform_code"] == "qwen"
    )
    for item in data["items"]:
        assert item["prompt_type_label"] == resolve_prompt_type_label(
            item["prompt_type"]
        )
    assert qwen_item["prompt_type"] == "brand_recommendation"
    assert qwen_item["prompt_type_label"] == "品牌推荐"

    # 另一意图 code 也走同一序列化路径（对齐详情侧栏中文意图）
    explore_resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/"
        f"{conversation_run['prompt_b_id']}/answers",
        params={"run_id": conversation_run["run_id"]},
    )
    assert explore_resp.status_code == 200
    explore_data = explore_resp.json()["data"]
    assert explore_data["items"]
    assert explore_data["items"][0]["prompt_type"] == "category_explore"
    assert explore_data["items"][0]["prompt_type_label"] == "品类探索"

    assert qwen_item["citations"]
    assert qwen_item["citations"][0]["title"] == "官方介绍"
    # is_citation 默认为 True（历史 fixture 不显式指定时回填值）
    assert qwen_item["citations"][0]["is_citation"] is True
    citation0 = qwen_item["citations"][0]
    assert "source_type_name" in citation0
    if citation0["source_type"]:
        _, expected_name = resolve_display_source_type(citation0["source_type"])
        assert citation0["source_type_name"] == expected_name
    else:
        assert citation0["source_type_name"] is None
    assert qwen_item["brand_results"]
    assert qwen_item["brand_results"][0]["brand_name"] == "目标品牌"
    assert qwen_item["reasoning_text"] is None
    assert qwen_item["search_keywords"] == []


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_question_answers_returns_both_citation_and_reference(
    client, conversation_run, session_factory
):
    """对话详情 citations 字段返回全部行，包括 reference（is_citation=False）。"""
    prompt_a_id = conversation_run["prompt_a_id"]
    qwen_answer_id = conversation_run["answer_ids"][f"{prompt_a_id}-qwen"]
    with session_factory() as db:
        db.add(
            AnswerCitation(
                answer_id=qwen_answer_id,
                citation_no=2,
                title="参考资料",
                url="https://example.com/ref",
                domain="example.com",
                source_type="web",
                is_citation=False,
            )
        )
        db.commit()

    project_id = conversation_run["project_id"]
    prompt_id = conversation_run["prompt_a_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers"
    )
    body = response.json()
    qwen_item = next(
        item for item in body["data"]["items"] if item["platform_code"] == "qwen"
    )
    # 同时返回 citation（True）与 reference（False），未做 is_citation 过滤
    by_no = {c["citation_no"]: c for c in qwen_item["citations"]}
    assert by_no[1]["is_citation"] is True
    assert by_no[2]["is_citation"] is False


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_answer_exposes_reasoning_summary_from_record(
    client, conversation_run, session_factory
):
    project_id = conversation_run["project_id"]
    prompt_id = conversation_run["prompt_a_id"]
    reasoning_content = "逐步推理内容。" * 5000  # 远超展示截断阈值
    with session_factory() as db:
        answer = (
            db.query(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .filter(
                QueryTask.run_id == conversation_run["run_id"],
                Answer.prompt_id == prompt_id,
                Answer.platform_code == "qwen",
            )
            .one()
        )
        db.add(
            AnswerReasoning(
                answer_id=answer.id,
                provider_name="molizhishu",
                reasoning_summary="先比较各品牌口碑。",
                reasoning_content=reasoning_content,
            )
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers"
    )
    body = response.json()
    assert body["code"] == 0
    qwen_item = next(
        item
        for item in body["data"]["items"]
        if item["platform_code"] == "qwen"
    )
    # reasoning_summary 暴露；reasoning_text 优先取记录（截断展示）
    assert qwen_item["reasoning_summary"] == "先比较各品牌口碑。"
    assert qwen_item["reasoning_text"] == reasoning_content[:20_000]
    # 会话列表不返回完整 reasoning_content
    assert "reasoning_content" not in qwen_item


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_question_answers_empty_citations_and_brands(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)

    with session_factory() as db:
        project = MonitorProject(project_name="空结果测试", status="active")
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
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="空集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="empty",
            prompt_text="空答案问题",
            prompt_type="generic",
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
            run_no="RUN-EMPTY",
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
            idempotency_key=f"empty-{run.id}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        db.add(
            Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text="无品牌提及",
                normalized_text="无品牌提及",
                model_name="qwen-model",
                collected_at=now,
            )
        )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        run_id = run.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers"
    )
    body = response.json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    assert item["citations"] == []
    assert item["brand_results"] == []


def _seed_valid_answer_boundary_run(db) -> dict[str, Any]:
    project = MonitorProject(project_name="有效答案边界", status="active")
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
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="边界集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="boundary",
        prompt_text="边界测试问题",
        prompt_type="generic",
    )
    db.add(prompt)
    db.flush()
    for code in ("qwen", "deepseek", "kimi"):
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )
    run = MonitorRun(
        run_no="RUN-BOUNDARY",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen", "deepseek", "kimi"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=3,
        expected_query_count=3,
        succeeded_tasks=2,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)

    valid_task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key=f"boundary-{run.id}-qwen",
        status="success",
        completed_at=now,
        finished_at=now,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(valid_task)
    db.flush()
    valid_answer = Answer(
        task_id=valid_task.id,
        platform_code="qwen",
        prompt_id=prompt.id,
        raw_text="推荐目标品牌",
        normalized_text="推荐目标品牌",
        model_name="qwen-model",
        collected_at=now,
    )
    db.add(valid_answer)
    db.flush()
    db.add(
        AnswerBrandResult(
            answer_id=valid_answer.id,
            brand_id=target.id,
            is_mentioned=True,
            mention_count=1,
            first_position=1,
        )
    )

    failed_task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        idempotency_key=f"boundary-{run.id}-deepseek",
        status="failed",
        completed_at=now,
        finished_at=now,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(failed_task)
    db.flush()
    db.add(
        Answer(
            task_id=failed_task.id,
            platform_code="deepseek",
            prompt_id=prompt.id,
            raw_text="失败任务不应计入",
            normalized_text="失败任务不应计入",
            model_name="deepseek-model",
            collected_at=now,
        )
    )

    empty_task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="kimi",
        idempotency_key=f"boundary-{run.id}-kimi",
        status="success",
        completed_at=now,
        finished_at=now,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(empty_task)
    db.flush()
    db.add(
        Answer(
            task_id=empty_task.id,
            platform_code="kimi",
            prompt_id=prompt.id,
            raw_text="   ",
            normalized_text="   ",
            model_name="kimi-model",
            collected_at=now,
        )
    )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "prompt_id": prompt.id,
    }


@pytest.mark.skip(reason="obsolete Answer/QueryTask aggregate seed only; live contracts covered by Observation replacements")
def test_conversation_questions_excludes_invalid_answers_from_metrics(
    client, session_factory
):
    """问题聚合路径仍排除无效回答计入指标（Dashboard 复用）。"""
    from app.geo_monitoring.services import conversations as conversations_service

    with session_factory() as db:
        seeded = _seed_valid_answer_boundary_run(db)
        data = conversations_service.list_conversation_question_aggregates(
            db,
            seeded["project_id"],
            run_id=seeded["run_id"],
            page=1,
            page_size=10,
        )
    row = data["items"][0]
    assert row["valid_answer_count"] == 1
    assert row["visibility_rate"] == "1.0000"
    assert row["top1_rate"] == "1.0000"
    assert row["top3_rate"] == "1.0000"
    assert row["mention_count"] == 1

    platform_codes = {item["platform_code"] for item in row["platform_metrics"]}
    assert platform_codes == {"qwen", "deepseek", "kimi"}
    qwen_metrics = next(
        item for item in row["platform_metrics"] if item["platform_code"] == "qwen"
    )
    deepseek_metrics = next(
        item for item in row["platform_metrics"] if item["platform_code"] == "deepseek"
    )
    kimi_metrics = next(
        item for item in row["platform_metrics"] if item["platform_code"] == "kimi"
    )
    assert qwen_metrics["valid_answer_count"] == 1
    assert deepseek_metrics["valid_answer_count"] == 0
    assert deepseek_metrics["visibility_rate"] is None
    assert deepseek_metrics["top1_rate"] is None
    assert deepseek_metrics["top3_rate"] is None
    assert kimi_metrics["valid_answer_count"] == 0
    assert kimi_metrics["visibility_rate"] is None


@pytest.mark.skip(reason="obsolete Answer/QueryTask aggregate seed only; live contracts covered by Observation replacements")
def test_conversation_questions_all_invalid_answers_yield_null_rates(
    client, session_factory
):
    with session_factory() as db:
        project = MonitorProject(project_name="全无有效答案", status="active")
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
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="空有效集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="none",
            prompt_text="无有效答案问题",
            prompt_type="generic",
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
            run_no="RUN-NONE",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=0,
            valid_answer_count=0,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key=f"none-{run.id}",
            status="failed",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        db.add(
            Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt.id,
                raw_text="失败任务答案",
                normalized_text="失败任务答案",
                model_name="qwen-model",
                collected_at=now,
            )
        )
        db.commit()
        project_id = project.id
        run_id = run.id

    from app.geo_monitoring.services import conversations as conversations_service

    with session_factory() as db:
        data = conversations_service.list_conversation_question_aggregates(
            db,
            project_id,
            run_id=run_id,
            page=1,
            page_size=10,
        )
    row = data["items"][0]
    assert row["valid_answer_count"] == 0
    assert row["visibility_rate"] is None
    assert row["top1_rate"] is None
    assert row["top3_rate"] is None
    assert row["average_rank"] is None


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_deduplicates_platform_codes(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"platform_codes": ["qwen", "qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert body["data"]["total"] == 2
    assert {item["platform_code"] for item in items} == {"qwen"}


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_question_answers_db_pagination(client, conversation_run):
    project_id = conversation_run["project_id"]
    prompt_id = conversation_run["prompt_a_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers",
        params={"page": 1, "page_size": 1},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 2
    assert len(body["data"]["items"]) == 1


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_answer_brand_results_molizhishu_rank(client, session_factory):
    """molizhishu run：brand_results 暴露 provider effective_rank 与冲突信息。"""
    with session_factory() as db:
        project = MonitorProject(project_name="会话排名-模力", status="active")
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
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="rank-m",
            prompt_text="哪个品牌更好？",
            prompt_type="generic",
        )
        db.add(prompt)
        db.flush()
        platform_code = "molizhishu_doubao_web"
        existing = (
            db.query(AIPlatform).filter(AIPlatform.platform_code == platform_code).one_or_none()
        )
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code=platform_code,
                    platform_name="豆包",
                    model_name="molizhishu:doubao",
                    adapter_type="molizhishu",
                    enabled=True,
                )
            )
        run = MonitorRun(
            run_no="RUN-CONV-RANK-M",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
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
        now = datetime.now(timezone.utc)
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"conv-rank-m-{run.id}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code=platform_code,
            prompt_id=prompt.id,
            raw_text="推荐目标品牌，其次竞品A。",
            normalized_text="推荐目标品牌，其次竞品A。",
            model_name="molizhishu:doubao",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    sentiment="positive",
                ),
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=10,
                    sentiment="neutral",
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=target.id,
                    provider_brand_name="目标品牌",
                    normalized_brand_name="目标品牌",
                    is_target=True,
                    in_all_rankings=True,
                    all_rank=2,
                    effective_rank=2,
                    effective_rank_source="all_rankings",
                    rank_conflict=True,
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=competitor.id,
                    provider_brand_name="竞品A",
                    normalized_brand_name="竞品a",
                    is_target=False,
                    in_all_rankings=True,
                    all_rank=5,
                    effective_rank=5,
                    effective_rank_source="competitor_rankings",
                    rank_conflict=False,
                ),
            ]
        )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        run_id = run.id
        target_brand_id = target.id
        competitor_brand_id = competitor.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    by_brand = {row["brand_id"]: row for row in item["brand_results"]}

    target_row = by_brand[target_brand_id]
    assert target_row["rank"] == 2
    assert target_row["rank_source"] == "molizhishu"
    assert target_row["rank_source_detail"] == "all_rankings"
    assert target_row["rank_conflict"] is True
    assert target_row["brand_name"] == "目标品牌"
    assert target_row["is_mentioned"] is True

    competitor_row = by_brand[competitor_brand_id]
    assert competitor_row["rank"] == 5
    assert competitor_row["rank_source"] == "molizhishu"
    assert competitor_row["rank_source_detail"] == "competitor_rankings"
    assert competitor_row["rank_conflict"] is False


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_answer_brand_results_local_rank_by_first_position(
    client, session_factory
):
    """非 molizhishu：按 first_position 升序返回 local 相对排名。"""
    with session_factory() as db:
        project = MonitorProject(project_name="会话排名-本地", status="active")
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
            brand_name="竞品B",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="rank-l",
            prompt_text="本地排名问题",
            prompt_type="generic",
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
            run_no="RUN-CONV-RANK-L",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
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
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key=f"conv-rank-l-{run.id}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text="先提竞品B，再提目标品牌。",
            normalized_text="先提竞品B，再提目标品牌。",
            model_name="qwen-model",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=2,
                    sentiment="neutral",
                ),
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=12,
                    sentiment="positive",
                ),
            ]
        )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        run_id = run.id
        target_brand_id = target.id
        competitor_brand_id = competitor.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    by_brand = {
        row["brand_id"]: row for row in body["data"]["items"][0]["brand_results"]
    }

    competitor_row = by_brand[competitor_brand_id]
    assert competitor_row["rank"] == 1
    assert competitor_row["rank_source"] == "local"
    assert competitor_row["rank_source_detail"] == "first_position"
    assert competitor_row["rank_conflict"] is None

    target_row = by_brand[target_brand_id]
    assert target_row["rank"] == 2
    assert target_row["rank_source"] == "local"
    assert target_row["rank_source_detail"] == "first_position"
    assert target_row["rank_conflict"] is None


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_answer_brand_results_rank_null_when_unavailable(
    client, session_factory
):
    """未命中 provider 排名或 first_position 为空时，rank 为 null，不影响既有字段。"""
    with session_factory() as db:
        project = MonitorProject(project_name="会话排名-空", status="active")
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
            brand_name="竞品C",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="rank-n",
            prompt_text="无排名问题",
            prompt_type="generic",
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="deepseek",
                platform_name="deepseek",
                model_name="deepseek-model",
                enabled=True,
            )
        )
        run = MonitorRun(
            run_no="RUN-CONV-RANK-N",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            platform_codes=["deepseek"],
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
            platform_code="deepseek",
            idempotency_key=f"conv-rank-n-{run.id}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="deepseek",
            prompt_id=prompt.id,
            raw_text="提到目标品牌但无位置。",
            normalized_text="提到目标品牌但无位置。",
            model_name="deepseek-model",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=target.id,
                is_mentioned=True,
                mention_count=1,
                first_position=None,
                sentiment="neutral",
            )
        )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        run_id = run.id
        target_brand_id = target.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    rows = body["data"]["items"][0]["brand_results"]
    assert len(rows) == 1
    row = rows[0]
    assert row["brand_id"] == target_brand_id
    assert row["brand_name"] == "目标品牌"
    assert row["is_mentioned"] is True
    assert row["mention_count"] == 1
    assert row["first_position"] is None
    assert row["sentiment"] == "neutral"
    assert row["rank"] is None
    assert row["rank_source"] is None
    assert row["rank_source_detail"] is None
    assert row["rank_conflict"] is None


# ---------------------------------------------------------------------------
# Task 7：contains_brand 快照——列表/详情/导出改造
# ---------------------------------------------------------------------------


def _seed_brand_directed_run(db, *, platforms: tuple[str, ...] = ("qwen", "deepseek")) -> dict[str, Any]:
    """构造一个品牌导向 Prompt（contains_brand=True）+ 一个自然 Prompt（False）的 run。

    用于验证品牌导向问题的自然指标为 null，而自然问题保持原行为。
    """
    project = MonitorProject(
        project_name="品牌导向对话测试",
        status="active",
        official_domain="example.com",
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

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="品牌导向集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt_brand = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="bq1",
        prompt_text="目标品牌最新推出的产品怎么样？",
        prompt_type="brand_recommendation",
    )
    prompt_organic = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="oq1",
        prompt_text="文旅行业有哪些品牌？",
        prompt_type="category_explore",
    )
    db.add_all([prompt_brand, prompt_organic])
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-CONV-BRAND",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms) * 2,
        expected_query_count=len(platforms) * 2,
        succeeded_tasks=len(platforms) * 2,
        valid_answer_count=len(platforms) * 2,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    answer_ids: dict[str, int] = {}
    for prompt, contains_brand in ((prompt_brand, True), (prompt_organic, False)):
        for platform_code in platforms:
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"conv-brand-{run.id}-{prompt.id}-{platform_code}",
                status="success",
                completed_at=now,
                finished_at=now,
                request_json={"contains_brand": contains_brand},  # Task 5：严格快照
            )
            db.add(task)
            db.flush()

            text = f"{platform_code} 提到目标品牌。"
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=now,
            )
            db.add(answer)
            db.flush()
            answer_ids[f"{prompt.id}-{platform_code}"] = answer.id

            db.add(
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    sentiment="positive",
                )
            )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "prompt_brand_id": prompt_brand.id,
        "prompt_organic_id": prompt_organic.id,
        "target_brand_id": target.id,
        "platforms": platforms,
        "answer_ids": answer_ids,
    }


@pytest.fixture
def brand_directed_run(client, session_factory, monkeypatch):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_brand_directed_run(db)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


@pytest.mark.skip(reason="obsolete Answer/QueryTask aggregate seed only; live contracts covered by Observation replacements")
def test_conversation_questions_brand_directed_nulls_natural_metrics(
    client, brand_directed_run, session_factory
):
    """品牌导向问题：问题聚合路径 contains_brand=True，自然可见度类指标为 null。"""
    from app.geo_monitoring.services import conversations as conversations_service

    with session_factory() as db:
        data = conversations_service.list_conversation_question_aggregates(
            db,
            brand_directed_run["project_id"],
            run_id=brand_directed_run["run_id"],
            page=1,
            page_size=10,
        )
    items = {item["prompt_id"]: item for item in data["items"]}

    # 品牌导向问题断言
    brand_item = items[brand_directed_run["prompt_brand_id"]]
    assert brand_item["contains_brand"] is True
    # 自然可见度类指标全部为 null
    for field in (
        "visibility_rate",
        "average_rank",
        "top1_rate",
        "top3_rate",
        "top10_rate",
        "share_of_voice",
    ):
        assert brand_item[field] is None, f"{field} 应为 null"
    # 全量有效回答数、情感、提及次数保持正常（非品牌可见度类指标）
    assert brand_item["valid_answer_count"] == 2
    assert brand_item["mention_count"] == 2
    assert brand_item["sentiment"]["positive"] == 2
    # 平台行同样保持 null 行为
    for platform_row in brand_item["platform_metrics"]:
        assert platform_row["visibility_rate"] is None
        assert platform_row["top1_rate"] is None
        assert platform_row["share_of_voice"] is None
        assert platform_row["valid_answer_count"] == 1

    # 自然问题（contains_brand=False）保持原口径：可见度类指标有值
    organic_item = items[brand_directed_run["prompt_organic_id"]]
    assert organic_item["contains_brand"] is False
    assert organic_item["visibility_rate"] == "1.0000"
    assert organic_item["top1_rate"] is not None
    assert organic_item["share_of_voice"] is not None


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_contains_brand_envelope")
def test_conversation_question_answers_envelope_contains_brand(
    client, brand_directed_run
):
    """详情接口 data.contains_brand 来自 Run 快照；items[] 不重复。"""
    project_id = brand_directed_run["project_id"]
    prompt_brand_id = brand_directed_run["prompt_brand_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_brand_id}/answers",
        params={"run_id": brand_directed_run["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["contains_brand"] is True
    # items[] 不应重复 contains_brand
    for item in data["items"]:
        assert "contains_brand" not in item


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_contains_brand_envelope")
def test_conversation_question_answers_envelope_contains_brand_organic(
    client, brand_directed_run
):
    """自然问题详情接口 contains_brand=False。"""
    project_id = brand_directed_run["project_id"]
    prompt_organic_id = brand_directed_run["prompt_organic_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_organic_id}/answers",
        params={"run_id": brand_directed_run["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["contains_brand"] is False


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_question_answers_inconsistent_snapshot_raises(
    client, session_factory
):
    """同一 Prompt 多平台 QueryTask 快照不一致时明确报错。"""
    with session_factory() as db:
        project = MonitorProject(
            project_name="快照不一致测试", status="active", official_domain="example.com"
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
        prompt_set = PromptSet(
            project_id=project.id, set_name="不一致集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="inc",
            prompt_text="不一致快照问题",
            prompt_type="brand_recommendation",
        )
        db.add(prompt)
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )
        run = MonitorRun(
            run_no="RUN-INC",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        # 两平台 contains_brand 不一致：qwen True、deepseek False
        for platform_code, contains_brand in (("qwen", True), ("deepseek", False)):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"inc-{run.id}-{platform_code}",
                status="success",
                completed_at=now,
                finished_at=now,
                request_json={"contains_brand": contains_brand},
            )
            db.add(task)
            db.flush()
            db.add(
                Answer(
                    task_id=task.id,
                    platform_code=platform_code,
                    prompt_id=prompt.id,
                    raw_text=f"{platform_code} 提及目标品牌。",
                    normalized_text=f"{platform_code} 提及目标品牌。",
                    model_name=f"{platform_code}-model",
                    collected_at=now,
                )
            )
        db.commit()
        project_id = project.id
        prompt_id = prompt.id
        run_id = run.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] != 0
    assert "contains_brand" in body["message"] or "快照" in body["message"]


# ---------------------------------------------------------------------------
# Task 5: 跨 Run 主表 / 详情 / 导出 / data_scope
# ---------------------------------------------------------------------------


def _seed_period_conversation_runs(db) -> dict[str, Any]:
    """两日各一条同 Prompt 回答；另有同日旧 Run 应被 daily-latest 排除。"""
    project = MonitorProject(
        project_name="对话期间测试",
        status="active",
        official_domain="example.com",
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
    db.add(target)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="期间对话集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="period-q1",
        prompt_text="期间哪家文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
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

    run_specs = (
        ("RUN-CONV-PERIOD-OLD", datetime(2026, 7, 1, 8, 0, 0), "旧回答"),
        ("RUN-CONV-PERIOD-1", datetime(2026, 7, 1, 18, 0, 0), "第一天回答"),
        ("RUN-CONV-PERIOD-2", datetime(2026, 7, 2, 15, 0, 0), "第二天回答"),
    )
    run_ids: dict[str, int] = {}
    run_nos: dict[str, str] = {}
    for run_no, completed_at, text in run_specs:
        run = MonitorRun(
            run_no=run_no,
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(run)
        db.flush()
        run_ids[run_no] = run.id
        run_nos[run_no] = run_no

        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key=f"conv-period-{run.id}-{prompt.id}",
            status="success",
            request_json={"contains_brand": False},
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text=f"{text} 推荐目标品牌。",
            normalized_text=f"{text} 推荐目标品牌。",
            model_name="qwen-model",
            # collected_at 故意落在窗口外，daily-latest 不得再按 Answer 时间裁剪
            collected_at=datetime(2025, 1, 1, 0, 0, 0),
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=target.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                sentiment="positive",
            )
        )

    db.commit()
    return {
        "project_id": project.id,
        "prompt_id": prompt.id,
        "run1_id": run_ids["RUN-CONV-PERIOD-1"],
        "run2_id": run_ids["RUN-CONV-PERIOD-2"],
        "old_run_id": run_ids["RUN-CONV-PERIOD-OLD"],
        "run1_no": run_nos["RUN-CONV-PERIOD-1"],
        "run2_no": run_nos["RUN-CONV-PERIOD-2"],
    }


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_period_data_scope_and_export")
def test_conversation_questions_period_lists_answer_rows_and_exposes_data_scope(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_period_conversation_runs(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == {seeded["run1_id"], seeded["run2_id"]}
    assert seeded["old_run_id"] not in data["data_scope"]["run_ids"]
    assert data["run_id"] == seeded["run2_id"]
    # 期间内 2 个 Run × 各 1 条回答
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert {item["prompt_id"] for item in data["items"]} == {seeded["prompt_id"]}
    assert {item["run_id"] for item in data["items"]} == {
        seeded["run1_id"],
        seeded["run2_id"],
    }


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_period_data_scope_and_export")
def test_conversation_question_answers_period_includes_run_id_run_no(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_period_conversation_runs(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/answers",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == {seeded["run1_id"], seeded["run2_id"]}
    assert data["total"] == 2
    assert len(data["items"]) == 2
    by_run = {item["run_id"]: item for item in data["items"]}
    assert by_run[seeded["run1_id"]]["run_no"] == seeded["run1_no"]
    assert by_run[seeded["run2_id"]]["run_no"] == seeded["run2_no"]


@pytest.mark.skip(reason="obsolete Answer seed; replaced by test_conversation_observation_period_data_scope_and_export")
def test_conversation_questions_export_matches_period_scope_without_json_envelope(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_period_conversation_runs(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions/export",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
            "format": "csv",
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    assert "data_scope" not in text
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][0] == "AI平台"
    # header + 期间内 2 条回答
    assert len(rows) == 3
    assert all(row[4] for row in rows[1:])  # 问题内容列非空


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_apis_empty_when_period_has_no_eligible_runs(
    client, session_factory
):
    """期间窗内无合格 Run、窗外有旧 Run 时：空结果，不得回退最新 Run。"""
    with session_factory() as db:
        seeded = _seed_period_conversation_runs(db)

    empty_params = {
        "start_at": "2026-08-01T00:00:00",
        "end_at": "2026-08-31T23:59:59",
    }
    project_id = seeded["project_id"]
    prompt_id = seeded["prompt_id"]

    list_body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params=empty_params,
    ).json()
    assert list_body["code"] == 0, list_body
    list_data = list_body["data"]
    assert list_data["data_scope"]["mode"] == "daily_latest"
    assert list_data["data_scope"]["run_ids"] == []
    assert list_data["items"] == []
    assert list_data["total"] == 0

    answers_body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/"
        f"conversation-questions/{prompt_id}/answers",
        params=empty_params,
    ).json()
    assert answers_body["code"] == 0, answers_body
    answers_data = answers_body["data"]
    assert answers_data["data_scope"]["run_ids"] == []
    assert answers_data["items"] == []
    assert answers_data["total"] == 0

    export_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
        params={**empty_params, "format": "csv"},
    )
    assert export_response.status_code == 200
    export_text = export_response.content.decode("utf-8-sig")
    export_rows = list(csv.reader(io.StringIO(export_text)))
    assert len(export_rows) == 1  # header only

    tags_body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/"
        f"conversation-questions/{prompt_id}/evaluation-tags",
        params=empty_params,
    ).json()
    assert tags_body["code"] == 0, tags_body
    tags_data = tags_body["data"]
    assert tags_data["data_scope"]["run_ids"] == []
    assert tags_data["items"] == []
    assert tags_data["answer_count"] == 0


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed only (aggregates/detail variants); live contracts covered by Observation replacements")
def test_conversation_questions_single_run_applies_answer_collected_at_filter(
    client, session_factory
):
    """single_run + start_at/end_at 按 Answer.collected_at 裁剪（P2）。"""
    with session_factory() as db:
        seeded = _seed_period_conversation_runs(db)

    # seed 中 Answer.collected_at=2025-01-01，落在请求窗外
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
        params={
            "run_id": seeded["run1_id"],
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["data_scope"]["mode"] == "single_run"
    assert data["data_scope"]["run_ids"] == [seeded["run1_id"]]
    assert data["items"] == []
    assert data["total"] == 0

# ---------------------------------------------------------------------------
# Task 16: Conversations API → eligible Observation (all_valid scope)
# ---------------------------------------------------------------------------

import pytest as _pytest_t16c
from sqlalchemy import event as _event_t16c

from tests.geo_monitoring._task16_observation_seeds import (
    seed_observation_conversation_project as _seed_t16_conv,
    shutdown_id_generator as _shutdown_t16_conv,
)


def _get_conversation_rows(client, project_id, **params):
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params=params or None,
    ).json()
    assert body["code"] == 0, body
    return body["data"]


def test_conversations_match_all_valid_scope(client, session_factory):
    seeded = _seed_t16_conv(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            prompt_ids=[seeded["prompt_a_id"], seeded["prompt_b_id"]],
            page_size=50,
        )
        assert {row["answer_id"] for row in data["items"]} == set(
            seeded["all_valid_observation_ids"]
        )
        assert seeded["running_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
        assert seeded["invalid_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversations_running_answers_invisible(client, session_factory):
    seeded = _seed_t16_conv(session_factory)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params={"run_id": seeded["running_run_id"]},
        ).json()
        # 显式运行中 Run → RUN_NOT_READY，不得泄露 Observation
        assert body["code"] == 40910
        assert "未就绪" in body["message"]
    finally:
        _shutdown_t16_conv()


def test_conversations_explicit_unready_run_rejected(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params={"run_id": seeded["unready_run_id"]},
        ).json()
        assert body["code"] == 40910
        assert "未就绪" in body["message"]
    finally:
        _shutdown_t16_conv()


def test_conversation_answers_detail_loads_observation_children(
    client, session_factory
):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert body["code"] == 0, body
        data = body["data"]
        assert data["total"] == 2
        for item in data["items"]:
            assert item["answer_id"] in seeded["all_valid_observation_ids"]
            assert item["page_screenshot_url"]
            assert item["reasoning_summary"]
            assert item["search_keywords"]
            assert any(c.get("is_citation") is True for c in item["citations"])
            assert any(c.get("is_citation") is False for c in item["citations"])
            assert item["brand_results"]
            assert item["brand_results"][0]["rank"] == 1
    finally:
        _shutdown_t16_conv()


def test_conversation_questions_observation_pagination(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        page1 = _get_conversation_rows(
            client, seeded["project_id"], run_id=seeded["run_id"], page=1, page_size=2
        )
        page2 = _get_conversation_rows(
            client, seeded["project_id"], run_id=seeded["run_id"], page=2, page_size=2
        )
        assert page1["total"] == 4
        assert len(page1["items"]) == 2
        assert len(page2["items"]) == 2
        ids = [row["answer_id"] for row in page1["items"] + page2["items"]]
        assert len(ids) == len(set(ids))
        assert set(ids) == set(seeded["all_valid_observation_ids"])
    finally:
        _shutdown_t16_conv()


def test_conversation_detail_batch_query_count(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        engine = session_factory.kw["bind"]
        statements: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        _event_t16c.listen(engine, "before_cursor_execute", _before)
        try:
            body = client.get(
                f"/api/geo-monitoring/projects/{seeded['project_id']}/"
                f"conversation-questions/{seeded['prompt_a_id']}/answers",
                params={"run_id": seeded["run_id"]},
            ).json()
        finally:
            _event_t16c.remove(engine, "before_cursor_execute", _before)

        assert body["code"] == 0, body
        assert len(statements) <= 24, f"too many SELECTs: {len(statements)}"
        assert len(statements) >= 3
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_filter_combo(client, session_factory):
    """keyword + platform_codes + prompt_ids against Observation seeds."""
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        keyword_only = _get_conversation_rows(
            client,
            seeded["project_id"],
            keyword="杭州",
            page_size=50,
        )
        assert keyword_only["total"] == 2
        assert {row["prompt_id"] for row in keyword_only["items"]} == {
            seeded["prompt_b_id"]
        }

        platform_only = _get_conversation_rows(
            client,
            seeded["project_id"],
            platform_codes=["qwen"],
            page_size=50,
        )
        assert platform_only["total"] == 2
        assert {row["platform_code"] for row in platform_only["items"]} == {"qwen"}

        combo = _get_conversation_rows(
            client,
            seeded["project_id"],
            keyword="杭州",
            platform_codes=["qwen"],
            prompt_ids=[seeded["prompt_b_id"]],
            page_size=50,
        )
        assert combo["total"] == 1
        assert combo["items"][0]["prompt_id"] == seeded["prompt_b_id"]
        assert combo["items"][0]["platform_code"] == "qwen"
        assert combo["items"][0]["answer_id"] in seeded["all_valid_observation_ids"]
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_period_data_scope_and_export(
    client, session_factory
):
    """Period list exposes data_scope; export matches in-window Observation rows."""
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        period_params = {
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        }
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params=period_params,
        ).json()
        assert body["code"] == 0, body
        data = body["data"]
        assert data["data_scope"]["mode"] == "compatible_cohort"
        assert set(data["data_scope"]["run_ids"]) == {
            seeded["run1_id"],
            seeded["run2_id"],
        }
        assert seeded["out_run_id"] not in data["data_scope"]["run_ids"]
        assert data["total"] == 2
        assert {item["run_id"] for item in data["items"]} == {
            seeded["run1_id"],
            seeded["run2_id"],
        }
        assert {item["answer_id"] for item in data["items"]} == {
            seeded["run1_observation_id"],
            seeded["run2_observation_id"],
        }

        export = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            "conversation-questions/export",
            params={**period_params, "format": "csv"},
        )
        assert export.status_code == 200
        text = export.content.decode("utf-8-sig")
        assert "data_scope" not in text
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0][0] == "AI平台"
        assert len(rows) == 3
        assert all(row[4] for row in rows[1:])
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_uses_latest_eligible_run(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] == seeded["run2_id"]
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == [seeded["run2_id"]]
        assert data["total"] == 1
        assert [row["answer_id"] for row in data["items"]] == [
            seeded["run2_observation_id"]
        ]
        assert seeded["run1_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_skips_ineligible_latest_run(
    client, session_factory
):
    """最新 Run 运行中 / 完整性失败时被跳过，默认返回最近合格 Run。"""
    seeded = _seed_t16_conv(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] == seeded["run_id"]
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == [seeded["run_id"]]
        assert data["total"] == 4
        assert {row["answer_id"] for row in data["items"]} == set(
            seeded["all_valid_observation_ids"]
        )
        assert seeded["running_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
        assert seeded["invalid_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_empty_when_no_eligible_run(
    client, session_factory
):
    """无任何合格 Run：空 latest_run scope，不回退到历史脏数据。"""
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_no_eligible_project as _seed_t16_no_eligible,
    )

    seeded = _seed_t16_no_eligible(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] is None
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == []
        assert data["items"] == []
        assert data["total"] == 0
        # 唯一 Run 因完整性未通过被排除，而非缺失
        assert data["data_scope"]["excluded_integrity_failed_run_count"] == 1
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_single_run_filters_collected_at(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            run_id=seeded["run1_id"],
            start_at="2026-07-01T00:00:00",
            end_at="2026-07-02T23:59:59",
            page_size=50,
        )

        assert data["run_id"] == seeded["run1_id"]
        assert data["data_scope"]["mode"] == "single_run"
        assert data["data_scope"]["run_ids"] == [seeded["run1_id"]]
        assert data["items"] == []
        assert data["total"] == 0
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_empty_period_does_not_fall_back(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            start_at="2026-08-01T00:00:00",
            end_at="2026-08-31T23:59:59",
            page_size=50,
        )

        assert data["run_id"] is None
        assert data["data_scope"]["mode"] == "compatible_cohort"
        assert data["data_scope"]["run_ids"] == []
        assert data["items"] == []
        assert data["total"] == 0
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_contains_brand_envelope(client, session_factory):
    """Detail envelope contains_brand from Observation snapshot; items omit field."""
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        brand = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_b_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert brand["code"] == 0, brand
        assert brand["data"]["contains_brand"] is True
        for item in brand["data"]["items"]:
            assert "contains_brand" not in item
            assert item["brand_results"]
            assert item["brand_results"][0]["rank"] == 1

        organic = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert organic["code"] == 0, organic
        assert organic["data"]["contains_brand"] is False
        for item in organic["data"]["items"]:
            assert "contains_brand" not in item
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_brand_identity_provider_only(
    client, session_factory
):
    """Configured brand → brand_id; provider_only → brand_identity_id only."""
    seeded = _seed_t16_conv(
        session_factory,
        with_running=False,
        with_invalid=False,
        with_provider_only=True,
    )
    try:
        obs_id = seeded["detail_observation_id"]
        answer = client.get(f"/api/geo-monitoring/answers/{obs_id}").json()
        assert answer["code"] == 0, answer
        results = answer["data"]["brand_results"]
        configured = next(
            row for row in results if row.get("brand_id") == seeded["target_brand_id"]
        )
        assert configured["brand_identity_id"] is None
        provider = next(
            row
            for row in results
            if row.get("brand_identity_id") == seeded["provider_brand_identity_id"]
        )
        assert provider["brand_id"] is None
        assert 100_000_000_000 <= provider["brand_identity_id"] <= 999_999_999_999

        conv = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={
                "run_id": seeded["run_id"],
                "platform_codes": ["qwen"],
            },
        ).json()
        assert conv["code"] == 0, conv
        detail = next(
            item for item in conv["data"]["items"] if item["answer_id"] == obs_id
        )
        conv_by_name = {row["brand_name"]: row for row in detail["brand_results"]}
        assert conv_by_name["杭州宋城"]["brand_id"] == seeded["target_brand_id"]
        assert conv_by_name["杭州宋城"]["brand_identity_id"] is None
        assert conv_by_name["未知乐园"]["brand_id"] is None
        assert (
            conv_by_name["未知乐园"]["brand_identity_id"]
            == seeded["provider_brand_identity_id"]
        )
    finally:
        _shutdown_t16_conv()
