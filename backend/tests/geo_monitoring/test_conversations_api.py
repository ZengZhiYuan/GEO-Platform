"""Task P0-3：AI 对话记录问题聚合接口测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerProviderBrandRanking,
    AnswerReasoning,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient
from app.geo_monitoring.services.metadata import resolve_display_source_type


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


def test_conversation_questions_aggregate_by_prompt(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == conversation_run["run_id"]
    assert data["total"] == 2
    assert len(data["items"]) == 2

    prompt_ids = {item["prompt_id"] for item in data["items"]}
    assert prompt_ids == {
        conversation_run["prompt_a_id"],
        conversation_run["prompt_b_id"],
    }

    row = next(
        item
        for item in data["items"]
        if item["prompt_id"] == conversation_run["prompt_a_id"]
    )
    assert row["prompt_text"] == "哪个文旅品牌更值得推荐？"
    # Task 7：fixture 全部 contains_brand=False，列表应反映该字段
    assert row["contains_brand"] is False
    assert row["valid_answer_count"] == 2
    assert row["mention_count"] == 2
    assert row["visibility_rate"] == "1.0000"
    assert row["top10_rate"] is not None
    assert row["share_of_voice"] is not None
    assert row["brand_mention_total_count"] == row["mention_count"]
    assert len(row["platform_metrics"]) == 2
    assert "conversation_at" in row
    assert row["conversation_at"] is not None


def test_conversation_questions_conversation_at_is_latest_collected_at(
    client, session_factory, monkeypatch
):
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
                request_json={"contains_brand": False},  # Task 5：严格快照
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
    row = body["data"]["items"][0]
    assert row["prompt_id"] == prompt_id
    assert row["conversation_at"] == latest.isoformat()


def test_conversation_questions_keyword_filter(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"keyword": "杭州"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 1
    assert data["items"][0]["prompt_id"] == conversation_run["prompt_b_id"]


def test_conversation_questions_platform_codes_filter(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"platform_codes": ["qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    row = next(
        item
        for item in body["data"]["items"]
        if item["prompt_id"] == conversation_run["prompt_a_id"]
    )
    assert row["valid_answer_count"] == 1
    assert len(row["platform_metrics"]) == 1
    assert row["platform_metrics"][0]["platform_code"] == "qwen"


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
    assert data["total"] == 2
    assert len(data["items"]) == 2

    qwen_item = next(
        item for item in data["items"] if item["platform_code"] == "qwen"
    )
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


def test_conversation_questions_excludes_invalid_answers_from_metrics(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_valid_answer_boundary_run(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
        params={"run_id": seeded["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    row = body["data"]["items"][0]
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

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"run_id": run_id},
    )
    body = response.json()
    assert body["code"] == 0
    row = body["data"]["items"][0]
    assert row["valid_answer_count"] == 0
    assert row["visibility_rate"] is None
    assert row["top1_rate"] is None
    assert row["top3_rate"] is None
    assert row["average_rank"] is None


def test_conversation_questions_deduplicates_platform_codes(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"platform_codes": ["qwen", "qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    row = next(
        item
        for item in body["data"]["items"]
        if item["prompt_id"] == conversation_run["prompt_a_id"]
    )
    assert len(row["platform_metrics"]) == 1
    assert row["platform_metrics"][0]["platform_code"] == "qwen"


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


def test_conversation_questions_brand_directed_nulls_natural_metrics(
    client, brand_directed_run
):
    """品牌导向问题：contains_brand=True，自然可见度类指标为 null（不是 0/1）。"""
    project_id = brand_directed_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params={"run_id": brand_directed_run["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    items = {item["prompt_id"]: item for item in body["data"]["items"]}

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
