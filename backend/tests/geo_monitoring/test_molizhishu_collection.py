"""模力指数采集集成测试（Task M13）。

使用 respx mock 模力指数 HTTP，经真实 MolizhishuAdapter 与 CollectionService 验证
1 prompt × 1 platform、pending 续跑、轮询上限、部分失败与取消等行为。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import dramatiq
import httpx
import pytest
import respx
from dramatiq.brokers.stub import StubBroker
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerReasoning,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.services import collection as collection_service
from app.worker.actors.collection import collect_query_task

BASE_URL = "https://molizhishu.test"
PLATFORM_CODE = "molizhishu_qianwen_web"
MOLIZHISHU_PLATFORM = "qianwen"


def _dispatch_task(task_id: int) -> None:
    pending: list[int] = []

    def defer_send(next_task_id: int) -> None:
        pending.append(next_task_id)

    def defer_send_with_options(*, args=(), kwargs=None, delay=None, **options):
        pending.append(args[0])

    original_send = collect_query_task.send
    original_send_with_options = collect_query_task.send_with_options
    collect_query_task.send = defer_send
    collect_query_task.send_with_options = defer_send_with_options
    try:
        collect_query_task.fn(task_id)
        while pending:
            collect_query_task.fn(pending.pop(0))
    finally:
        collect_query_task.send = original_send
        collect_query_task.send_with_options = original_send_with_options


def _make_runtime(session_factory, tmp_path, *, max_polls: int = 360) -> collection_service.CollectionRuntime:
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="molizhishu-token",
        MOLIZHISHU_BASE_URL=BASE_URL,
        COLLECTION_MOLIZHISHU_MAX_POLLS=max_polls,
        COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS=1,
        COLLECTION_RAW_RESPONSE_ENABLED=True,
    )
    registry = AdapterRegistry()
    registry.register(
        MolizhishuAdapter(
            code=PLATFORM_CODE,
            molizhishu_platform=MOLIZHISHU_PLATFORM,
            default_mode="search",
            base_url=BASE_URL,
            timeout_seconds=0.5,
        )
    )
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        PLATFORM_CODE,
        [ApiKeyCredential(platform_code=PLATFORM_CODE, api_key="molizhishu-token")],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)
    return runtime


@pytest.fixture
def stub_broker():
    broker = StubBroker()
    broker.emit_after("process_boot")
    dramatiq.set_broker(broker)
    return broker


@pytest.fixture
def molizhishu_collection_env(session_factory, stub_broker, tmp_path):
    runtime = _make_runtime(session_factory, tmp_path)
    try:
        yield runtime
    finally:
        collection_service.reset_runtime()


def _seed_molizhishu_run(
    db: Session,
    *,
    prompt_count: int = 1,
    run_status: str = "collecting",
) -> dict:
    project = MonitorProject(project_name="模力指数采集", status="active")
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
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompts: list[Prompt] = []
    for index in range(prompt_count):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index + 1}",
            prompt_text=f"问题 {index + 1}：哪个品牌更好？",
        )
        db.add(prompt)
        prompts.append(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code=PLATFORM_CODE,
            platform_name="通义千问",
            model_name="molizhishu:qianwen",
            adapter_type="molizhishu",
            enabled=True,
            extra_config={"molizhishu_platform": MOLIZHISHU_PLATFORM},
        )
    )
    run = MonitorRun(
        run_no=f"RUN-MZ-{project.id}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        provider_mode_by_platform={PLATFORM_CODE: "search"},
        provider_screenshot=0,
        platform_codes=[PLATFORM_CODE],
        status=run_status,
        collection_status="running" if run_status == "collecting" else "pending",
        total_tasks=prompt_count,
        expected_query_count=prompt_count,
    )
    db.add(run)
    db.flush()
    task_ids: list[int] = []
    for prompt in prompts:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=PLATFORM_CODE,
            idempotency_key=f"mz-{run.id}-{prompt.id}",
            status="queued",
            max_attempts=3,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        task_ids.append(task.id)
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "task_ids": task_ids,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
    }


def _submit_payload(*, task_id: str, subtask_id: str) -> dict[str, Any]:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "taskId": task_id,
            "subTaskList": [
                {
                    "subTaskId": subtask_id,
                    "platform": MOLIZHISHU_PLATFORM,
                    "status": "pending",
                }
            ],
        },
    }


def _completed_payload(*, answer: str = "推荐目标品牌和竞品B。") -> dict[str, Any]:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "status": "completed",
            "answerContent": answer,
            "pageScreenshot": "https://cdn.example.com/shot.png",
            "sentiment": "positive",
            "citationList": [
                {
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "snippet": "摘要",
                    "siteName": "Example",
                    "icon": "https://cdn.example.com/icon.png",
                }
            ],
            "referenceList": [
                {
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "summary": "摘要",
                    "site": "Example",
                    "icon": "https://cdn.example.com/icon.png",
                }
            ],
        },
    }


def _mock_submit_and_result(
    *,
    task_id: str = "task-mlz-1",
    subtask_id: str = "sub-1",
    first_status: str = "processing",
    terminal_payload: dict[str, Any] | None = None,
) -> respx.Route:
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload(task_id=task_id, subtask_id=subtask_id))
    )
    result_route = respx.get(f"{BASE_URL}/task/result/{task_id}/{subtask_id}")
    call_count = {"n": 0}

    def result_side_effect(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1 and first_status != "completed":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "code": 200,
                    "message": "ok",
                    "data": {"status": first_status},
                },
            )
        payload = terminal_payload or _completed_payload()
        return httpx.Response(200, json=payload)

    result_route.mock(side_effect=result_side_effect)
    return submit_route


@respx.mock
def test_one_prompt_one_platform_collects_answer_with_citations(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        run = db.get(MonitorRun, seeded["run_id"])
        answer = answer_repo.get_by_task_id(db, task.id)
        citations = db.query(AnswerCitation).filter(AnswerCitation.answer_id == answer.id).all()
        brand_results = db.query(AnswerBrandResult).filter(
            AnswerBrandResult.answer_id == answer.id
        ).all()

        assert task.status == "success"
        assert task.provider_task_id == "task-mlz-1"
        assert task.provider_subtask_id == "sub-1"
        assert answer.raw_text == "推荐目标品牌和竞品B。"
        assert len(citations) == 1
        assert citations[0].title == "引用标题"
        assert citations[0].source_type is None
        assert len(brand_results) == 2
        assert run.status == "completed"
        assert run.succeeded_tasks == 1


@respx.mock
def test_completed_answer_persists_provider_citation_index_and_summary(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result(
        first_status="completed",
        terminal_payload={
            "success": True,
            "code": 200,
            "message": "ok",
            "data": {
                "status": "completed",
                "answerContent": "正文[citation:16]",
                "citationList": [
                    {
                        "index": 16,
                        "url": "https://example.com/citation",
                        "title": "正文引用",
                        "summary": "正文引用摘要",
                        "site": "CitationSite",
                    }
                ],
                "referenceList": [
                    {
                        "index": 16,
                        "url": "https://example.com/citation",
                        "title": "正文引用",
                        "summary": "正文引用摘要",
                        "site": "CitationSite",
                    },
                    {
                        "index": 1,
                        "url": "https://example.com/reference",
                        "title": "参考来源",
                        "summary": "参考来源摘要",
                        "site": "ReferenceSite",
                    },
                ],
            },
        },
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_ids"][0])
        citations = (
            db.query(AnswerCitation)
            .filter(AnswerCitation.answer_id == answer.id)
            .order_by(AnswerCitation.citation_no)
            .all()
        )
        # referenceList 全部入库；命中 citationList url 的标 is_citation=True 并保留 index。
        assert len(citations) == 2
        assert citations[0].citation_no == 1
        assert citations[0].is_citation is False
        assert citations[1].citation_no == 16
        assert citations[1].is_citation is True
        assert citations[1].quoted_text == "正文引用摘要"
        assert citations[1].url == "https://example.com/citation"


@respx.mock
def test_completed_answer_persists_citations_despite_colliding_indices(
    molizhishu_collection_env, session_factory
):
    """provider index 与位置回退编号碰撞时不能让整条 Answer 落库失败。"""
    _mock_submit_and_result(
        first_status="completed",
        terminal_payload={
            "success": True,
            "code": 200,
            "message": "ok",
            "data": {
                "status": "completed",
                "answerContent": "正文[citation:3]",
                "citationList": [
                    {
                        "index": 3,
                        "url": "https://example.com/a",
                        "title": "带 provider 编号的来源",
                        "summary": "摘要A",
                        "site": "SiteA",
                    },
                    {
                        "url": "https://example.com/b",
                        "title": "无编号来源B",
                        "summary": "摘要B",
                        "site": "SiteB",
                    },
                    {
                        "url": "https://example.com/c",
                        "title": "无编号来源C",
                        "summary": "摘要C",
                        "site": "SiteC",
                    },
                ],
                "referenceList": [
                    {
                        "index": 3,
                        "url": "https://example.com/a",
                        "title": "带 provider 编号的来源",
                        "summary": "摘要A",
                        "site": "SiteA",
                    },
                    {
                        "url": "https://example.com/b",
                        "title": "无编号来源B",
                        "summary": "摘要B",
                        "site": "SiteB",
                    },
                    {
                        "url": "https://example.com/c",
                        "title": "无编号来源C",
                        "summary": "摘要C",
                        "site": "SiteC",
                    },
                ],
            },
        },
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_ids"][0])
        citations = (
            db.query(AnswerCitation)
            .filter(AnswerCitation.answer_id == answer.id)
            .order_by(AnswerCitation.citation_no)
            .all()
        )
        assert len(citations) == 3
        assert {c.citation_no for c in citations} == {2, 3, 4}
        # provider 编号的来源保留 3，使正文 [citation:3] 仍可对齐结构化引用
        provider_indexed = next(
            c for c in citations if c.title == "带 provider 编号的来源"
        )
        assert provider_indexed.citation_no == 3


@respx.mock
def test_pending_poll_resume_reuses_submitted_task(molizhishu_collection_env, session_factory):
    submit_route = _mock_submit_and_result(first_status="processing")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        assert task.status == "success"
        assert task.request_json["molizhishu_task_id"] == "task-mlz-1"
        assert task.request_json["molizhishu_subtask_id"] == "sub-1"
        assert task.request_json["molizhishu_poll_count"] == 1
        assert task.attempt_count == 1

    assert submit_route.call_count == 1


@respx.mock
def test_max_poll_limit_marks_task_failed(session_factory, stub_broker, tmp_path):
    _make_runtime(session_factory, tmp_path, max_polls=1)
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1"),
        )
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        assert task.status == "failed"
        assert task.error_code == "pending"
        assert task.request_json["molizhishu_poll_count"] == 1
        assert answer_repo.get_by_task_id(db, task.id) is None


@respx.mock
def test_partial_success_when_one_subtask_fails(molizhishu_collection_env, session_factory):
    submit_state = {"n": 0}

    def submit_side_effect(request: httpx.Request) -> httpx.Response:
        submit_state["n"] += 1
        suffix = submit_state["n"]
        return httpx.Response(
            200,
            json=_submit_payload(task_id=f"task-{suffix}", subtask_id=f"sub-{suffix}"),
        )

    respx.post(f"{BASE_URL}/task/batch/shared").mock(side_effect=submit_side_effect)

    def result_side_effect(request: httpx.Request) -> httpx.Response:
        subtask_id = request.url.path.rsplit("/", 1)[-1]
        if subtask_id == "sub-1":
            return httpx.Response(200, json=_completed_payload(answer="任务一成功。"))
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "failed",
                    "errorMessage": "provider failed",
                },
            },
        )

    respx.route(url__regex=rf"{BASE_URL}/task/result/task-\d+/sub-\d+").mock(
        side_effect=result_side_effect
    )

    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, prompt_count=2)

    for task_id in seeded["task_ids"]:
        _dispatch_task(task_id)

    with session_factory() as db:
        tasks = [db.get(QueryTask, task_id) for task_id in seeded["task_ids"]]
        run = db.get(MonitorRun, seeded["run_id"])
        statuses = {task.status for task in tasks}
        assert statuses == {"success", "failed"}
        assert run.status == "partial_success"
        assert run.collection_status == "partial_success"
        assert run.succeeded_tasks == 1
        assert run.failed_tasks == 1


@respx.mock
def test_cancelled_task_does_not_call_provider(molizhishu_collection_env, session_factory):
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1"),
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
        task = db.get(QueryTask, seeded["task_ids"][0])
        task.status = "cancelled"
        db.commit()

    _dispatch_task(seeded["task_ids"][0])

    assert submit_route.call_count == 0
    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        assert task.status == "cancelled"
        assert answer_repo.get_by_task_id(db, task.id) is None


@respx.mock
def test_completed_answer_persists_screenshot_sentiment_and_citation_fields(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        answer = answer_repo.get_by_task_id(db, task.id)
        assert answer is not None
        # geo_answer 新增结构字段
        assert answer.page_screenshot_url == "https://cdn.example.com/shot.png"
        assert answer.provider_sentiment == "positive"
        # geo_answer_citation 新增结构字段
        citations = (
            db.query(AnswerCitation)
            .filter(AnswerCitation.answer_id == answer.id)
            .order_by(AnswerCitation.citation_no)
            .all()
        )
        assert len(citations) == 1
        assert citations[0].site_name == "Example"
        assert citations[0].icon_url == "https://cdn.example.com/icon.png"
        # 目标品牌 brand_result 写入 provider sentiment；竞品不被错误写入
        brand_results = (
            db.query(AnswerBrandResult)
            .filter(AnswerBrandResult.answer_id == answer.id)
            .all()
        )
        sentiment_by_brand = {result.brand_id: result.sentiment for result in brand_results}
        assert sentiment_by_brand[seeded["target_brand_id"]] == "positive"
        assert sentiment_by_brand[seeded["competitor_brand_id"]] is None
        # 仍保留 context_json.provider_sentiment 行为
        for result in brand_results:
            assert result.context_json.get("provider_sentiment") == "positive"


@respx.mock
def test_completed_answer_persists_full_reasoning_to_dedicated_table(
    molizhishu_collection_env, session_factory
):
    reasoning_content = "逐步推理内容。" * 5000  # 远超 raw_response_safe 20000 截断阈值
    payload = _completed_payload()
    payload["data"]["reasoningProcess"] = {
        "summary": "先比较各品牌口碑，再给出推荐。",
        "content": reasoning_content,
    }
    _mock_submit_and_result(first_status="completed", terminal_payload=payload)
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        answer = answer_repo.get_by_task_id(db, task.id)
        assert answer is not None
        reasoning = (
            db.query(AnswerReasoning)
            .filter(AnswerReasoning.answer_id == answer.id)
            .one_or_none()
        )
        assert reasoning is not None
        assert reasoning.answer_id == answer.id
        assert reasoning.provider_name == "molizhishu"
        assert reasoning.reasoning_summary == "先比较各品牌口碑，再给出推荐。"
        # reasoning_content 必须完整保存，不截断
        assert reasoning.reasoning_content == reasoning_content
        assert len(reasoning.reasoning_content) > 20_000


@respx.mock
def test_completed_answer_without_reasoning_creates_no_reasoning_record(
    molizhishu_collection_env, session_factory
):
    # _completed_payload 不含 reasoningProcess.content
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        answer = answer_repo.get_by_task_id(db, task.id)
        assert answer is not None
        reasoning = (
            db.query(AnswerReasoning)
            .filter(AnswerReasoning.answer_id == answer.id)
            .one_or_none()
        )
        assert reasoning is None


@respx.mock
def test_completed_answer_skips_brand_result_sentiment_when_provider_invalid(
    molizhishu_collection_env, session_factory
):
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200, json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1")
        )
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "completed",
                    "answerContent": "推荐目标品牌和竞品B。",
                    "sentiment": "unknown",
                },
            },
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_ids"][0])
        assert answer is not None
        # 非法 provider sentiment 不落入 geo_answer.provider_sentiment
        assert answer.provider_sentiment is None
        brand_results = (
            db.query(AnswerBrandResult)
            .filter(AnswerBrandResult.answer_id == answer.id)
            .all()
        )
        sentiment_by_brand = {result.brand_id: result.sentiment for result in brand_results}
        # 目标品牌 brand_result.sentiment 也不写入
        assert sentiment_by_brand[seeded["target_brand_id"]] is None
        assert sentiment_by_brand[seeded["competitor_brand_id"]] is None


@respx.mock
def test_completed_answer_persists_provider_raw_response(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_ids"][0])
        assert answer is not None
        raw = answer.raw_response_json
        assert raw is not None
        assert raw["submit"]["data"]["taskId"] == "task-mlz-1"
        assert raw["result"]["data"]["status"] == "completed"
        assert "molizhishu-token" not in json.dumps(raw)


def test_smoke_script_exits_without_token_from_repo_root_command():
    """按 README 文档命令从仓库根目录执行，无 token 时 dry-run 应提示并退出非零。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    env = {
        **os.environ,
        "MOLIZHISHU_API_TOKEN": "",
        "PYTHONIOENCODING": "utf-8",
    }
    result = subprocess.run(
        [
            sys.executable,
            "backend/scripts/molizhishu_smoke_test.py",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert result.returncode != 0
    assert "MOLIZHISHU_API_TOKEN" in (result.stdout + result.stderr)


@respx.mock
def test_max_poll_limit_syncs_provider_fields_from_request_json(
    session_factory, stub_broker, tmp_path
):
    _make_runtime(session_factory, tmp_path, max_polls=1)
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1"),
        )
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        assert task.status == "failed"
        assert task.provider_name == "molizhishu"
        assert task.provider_task_id == "task-mlz-1"
        assert task.provider_subtask_id == "sub-1"
        assert task.provider_request_id == "sub-1"
        assert task.provider_platform_code == MOLIZHISHU_PLATFORM
        assert task.provider_mode == "search"
        assert task.provider_status == "processing"


@respx.mock
def test_immediate_failed_result_syncs_provider_fields(
    molizhishu_collection_env, session_factory
):
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id="task-fail-1", subtask_id="sub-fail-1"),
        )
    )
    respx.get(f"{BASE_URL}/task/result/task-fail-1/sub-fail-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "failed",
                    "errorMessage": "provider timeout",
                },
            },
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_task(seeded["task_ids"][0])

    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_ids"][0])
        assert task.status == "failed"
        assert task.provider_name == "molizhishu"
        assert task.provider_task_id == "task-fail-1"
        assert task.provider_subtask_id == "sub-fail-1"
        assert task.provider_status == "failed"
        assert task.provider_error_message == "provider timeout"


def test_context_load_failure_before_commit_keeps_task_reclaimable(
    molizhishu_collection_env, session_factory, monkeypatch
):
    """P1 回归：单任务认领阶段加载提交上下文失败时，不得把任务卡在 running。

    上下文加载在标记 running 并 commit 之前进行；认领阶段异常不会被 execute_query_task
    的 try 捕获，若在 commit 之后加载失败会把任务留在 running 只能等 stale reclaim。
    放在 commit 之前失败则丢弃未提交的 running 状态，任务保持 queued 可被正常重新认领。
    """
    import app.geo_monitoring.services.molizhishu_submit_context as ctx_module

    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
    task_id = seeded["task_ids"][0]

    def _raise_context_load(db: Session, project_id: int):
        raise RuntimeError("context load failed")

    monkeypatch.setattr(
        ctx_module, "load_molizhishu_submit_context", _raise_context_load
    )

    with pytest.raises(RuntimeError, match="context load failed"):
        asyncio.run(collection_service.execute_query_task(task_id))

    with session_factory() as db:
        task = db.get(QueryTask, task_id)
        # 未提交的 running 状态被丢弃，任务保持可重新认领
        assert task.status == "queued"
        assert task.started_at is None


def test_enqueue_run_observations_routes_molizhishu_to_provider_batches(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """新 schema molizhishu Run 入队 ProviderBatch，而不是官方 collect_observation。"""
    from app.core.config import Settings, get_settings
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter
    from app.geo_monitoring.adapters.registry import AdapterRegistry
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        ProviderBatch,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
    from app.worker.actors import collection as collection_actors
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    platform_code = "molizhishu_deepseek_web"
    mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
    with session_factory() as db:
        ensure_fact_tables(db)
    init_segment_ids(session_factory)
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="token",
        MOLIZHISHU_BASE_URL="https://molizhishu.test",
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
        GEO_FACT_WRITE_ENABLED=True,
    )
    get_settings.cache_clear()
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "token")
    registry = AdapterRegistry()
    key_pool = CredentialKeyPool(None)
    registry.register(
        MolizhishuAdapter(
            code=platform_code,
            molizhishu_platform=str(mapping["molizhishu_platform"]),
            default_mode=str(mapping["default_mode"]),
            base_url="https://molizhishu.test",
            timeout_seconds=0.5,
        )
    )
    key_pool.register_platform_credentials(
        platform_code,
        [ApiKeyCredential(platform_code=platform_code, api_key="token")],
    )
    collection_service.configure_runtime(
        collection_service.CollectionRuntime(
            session_factory=session_factory,
            settings=settings,
            adapter_registry=registry,
            key_pool=key_pool,
        )
    )

    sent_batches: list[int] = []
    sent_observations: list[tuple[int, int]] = []
    monkeypatch.setattr(
        collection_actors.collect_provider_batch,
        "send",
        lambda batch_id: sent_batches.append(batch_id),
    )
    monkeypatch.setattr(
        collection_actors.collect_observation,
        "send",
        lambda observation_id, fact_schema_version: sent_observations.append(
            (observation_id, fact_schema_version)
        ),
    )

    with session_factory() as db:
        project = MonitorProject(project_name="ObsEnqueue", status="active")
        db.add(project)
        db.flush()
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
            prompt_code="p1",
            prompt_text="入队观测",
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name="molizhishu:deepseek",
                adapter_type="molizhishu",
                enabled=True,
                extra_config={"molizhishu_platform": mapping["molizhishu_platform"]},
            )
        )
        run = MonitorRun(
            run_no="RUN-OBS-ENQ",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=[platform_code],
            status="collecting",
            collection_status="running",
            total_tasks=1,
            expected_query_count=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="pending",
            provider_mode_by_platform={platform_code: "search"},
        )
        db.add(run)
        db.flush()
        db.add(
            Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="pending",
                is_valid=False,
                contains_brand=False,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.commit()
        run_id = run.id

    enqueued = collection_service.enqueue_run_observations(run_id)
    assert enqueued >= 1
    assert sent_batches
    assert sent_observations == []

    with session_factory() as db:
        batches = (
            db.query(ProviderBatch).filter(ProviderBatch.run_id == run_id).all()
        )
        assert len(batches) == 1
        assert batches[0].id in sent_batches


def test_enqueue_run_observations_fails_when_provider_batch_create_fails(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """建批失败时 Observation/Run 必须进入 failed，不得永久 pending。"""
    from app.core.config import Settings, get_settings
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter
    from app.geo_monitoring.adapters.registry import AdapterRegistry
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
    from app.worker.actors import collection as collection_actors
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    platform_code = "molizhishu_deepseek_web"
    mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
    with session_factory() as db:
        ensure_fact_tables(db)
    init_segment_ids(session_factory)
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="token",
        MOLIZHISHU_BASE_URL="https://molizhishu.test",
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
        GEO_FACT_WRITE_ENABLED=True,
    )
    get_settings.cache_clear()
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "token")
    registry = AdapterRegistry()
    key_pool = CredentialKeyPool(None)
    registry.register(
        MolizhishuAdapter(
            code=platform_code,
            molizhishu_platform=str(mapping["molizhishu_platform"]),
            default_mode=str(mapping["default_mode"]),
            base_url="https://molizhishu.test",
            timeout_seconds=0.5,
        )
    )
    key_pool.register_platform_credentials(
        platform_code,
        [ApiKeyCredential(platform_code=platform_code, api_key="token")],
    )
    collection_service.configure_runtime(
        collection_service.CollectionRuntime(
            session_factory=session_factory,
            settings=settings,
            adapter_registry=registry,
            key_pool=key_pool,
        )
    )

    sent_batches: list[int] = []
    sent_observations: list[tuple[int, int]] = []
    monkeypatch.setattr(
        collection_actors.collect_provider_batch,
        "send",
        lambda batch_id: sent_batches.append(batch_id),
    )
    monkeypatch.setattr(
        collection_actors.collect_observation,
        "send",
        lambda observation_id, fact_schema_version: sent_observations.append(
            (observation_id, fact_schema_version)
        ),
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.provider_batches.create_provider_batches_for_run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ValueError("molizhishu provider batch missing")
        ),
    )

    with session_factory() as db:
        project = MonitorProject(project_name="ObsEnqueueFail", status="active")
        db.add(project)
        db.flush()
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
            prompt_code="p1",
            prompt_text="建批失败",
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name="molizhishu:deepseek",
                adapter_type="molizhishu",
                enabled=True,
                extra_config={"molizhishu_platform": mapping["molizhishu_platform"]},
            )
        )
        run = MonitorRun(
            run_no="RUN-OBS-ENQ-FAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="molizhishu",
            platform_codes=[platform_code],
            status="collecting",
            collection_status="running",
            total_tasks=1,
            expected_query_count=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="pending",
            provider_mode_by_platform={platform_code: "search"},
        )
        db.add(run)
        db.flush()
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="pending",
            is_valid=False,
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        db.commit()
        run_id = run.id
        observation_id = observation.id

    enqueued = collection_service.enqueue_run_observations(run_id)
    assert enqueued == 0
    assert sent_batches == []
    assert sent_observations == []

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        observation = db.get(Observation, observation_id)
        assert run.status == "failed"
        assert run.collection_status == "failed"
        assert "molizhishu provider batch missing" in (run.error_summary or "")
        assert observation.status == "failed"
        assert "molizhishu provider batch missing" in (observation.invalid_reason or "")
