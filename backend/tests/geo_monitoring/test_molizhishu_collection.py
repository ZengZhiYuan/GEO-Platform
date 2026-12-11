"""模力指数采集集成测试（Task M13）。

使用 respx mock 模力指数 HTTP，经真实 MolizhishuAdapter 与 ProviderBatch 执行路径验证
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
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    ProviderBatch,
)
from app.geo_monitoring.services import collection as collection_service
from app.worker.actors.collection import collect_provider_batch

BASE_URL = "https://molizhishu.test"
PLATFORM_CODE = "molizhishu_qianwen_web"
MOLIZHISHU_PLATFORM = "qianwen"


def _dispatch_batch(batch_id: int) -> None:
    pending: list[int] = []

    def defer_send(next_batch_id: int) -> None:
        pending.append(next_batch_id)

    def defer_send_with_options(*, args=(), kwargs=None, delay=None, **options):
        if args:
            pending.append(args[0])

    original_send = collect_provider_batch.send
    original_send_with_options = collect_provider_batch.send_with_options
    collect_provider_batch.send = defer_send
    collect_provider_batch.send_with_options = defer_send_with_options
    try:
        collect_provider_batch.fn(batch_id)
        while pending:
            collect_provider_batch.fn(pending.pop(0))
    finally:
        collect_provider_batch.send = original_send
        collect_provider_batch.send_with_options = original_send_with_options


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
    """种子事实 Run + Observation + ProviderBatch + CollectionAttempt（molizhishu）。"""
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_id, next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        CollectionAttempt,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import (
        ensure_fact_tables,
        init_segment_ids,
    )

    ensure_fact_tables(db)
    init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )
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
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    observation_ids: list[int] = []
    for prompt in prompts:
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=PLATFORM_CODE,
            status="pending",
            is_valid=False,
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        observation_ids.append(observation.id)
    db.flush()
    batch = ProviderBatch(
        run_id=run.id,
        provider_name="molizhishu",
        batch_no=1,
        status="pending",
        total_items=prompt_count,
        completed_items=0,
        failed_items=0,
    )
    db.add(batch)
    db.flush()
    attempt_ids = next_segment_ids(prompt_count)
    for attempt_id, prompt, observation_id in zip(
        attempt_ids, prompts, observation_ids, strict=True
    ):
        db.add(
            CollectionAttempt(
                id=attempt_id,
                observation_id=observation_id,
                attempt_no=1,
                provider_batch_id=batch.id,
                provider_platform_code=PLATFORM_CODE,
                provider_mode="search",
                provider_status="pending",
                request_json={"prompt_text": prompt.prompt_text},
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "batch_id": batch.id,
        "observation_ids": observation_ids,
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
            "keywordEvaluations": [
                {
                    "keyword": "影像体验出色",
                    "nature": "positive",
                    "context": "影像与鸿蒙生态体验出色",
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
    """mock 提交、batch 状态与单子任务结果三个 HTTP 端点。"""
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id=task_id, subtask_id=subtask_id),
        )
    )
    respx.get(f"{BASE_URL}/task/status/{task_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
        )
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
            ObservationCitation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .all()
        )
        run = db.get(MonitorRun, seeded["run_id"])
        batch = db.get(ProviderBatch, seeded["batch_id"])

        assert observation.status == "success"
        assert observation.raw_text == "推荐目标品牌和竞品B。"
        assert attempt.provider_task_id == "task-mlz-1"
        assert attempt.provider_subtask_id == "sub-1"
        assert attempt.provider_status == "success"
        assert len(citations) == 1
        assert citations[0].title == "引用标题"
        assert citations[0].source_type is None
        assert run.status == "completed"
        assert run.succeeded_tasks == 1
        assert batch.status == "completed"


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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            Observation,
            ObservationCitation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .order_by(ObservationCitation.citation_no)
            .all()
        )
        # referenceList 全部入库；命中 citationList index 的标 is_citation=True 并保留 index。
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            Observation,
            ObservationCitation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .order_by(ObservationCitation.citation_no)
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
def test_provider_index_survives_collision_and_normalization(
    molizhishu_collection_env, session_factory
):
    """避重前的 provider index 与编号来源贯穿采集、分类和事实重建。"""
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
                    {"index": 3, "url": "https://example.com/a", "title": "来源A"}
                ],
                "referenceList": [
                    {"index": 3, "url": "https://example.com/a", "title": "来源A"},
                    {"index": 3, "url": "https://example.com/b", "title": "来源B"},
                ],
            },
        },
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            Observation,
            ObservationCitation,
        )
        from app.geo_monitoring.services.domain_source_types import (
            build_classified_observation_citations,
        )
        from app.geo_monitoring.services.fact_normalization import (
            build_citation_rows,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .order_by(ObservationCitation.citation_no)
            .all()
        )
        assert len(citations) == 2
        assert [row.citation_no for row in citations] == [3, 4]
        # 同号多 URL 仍保留相同 provider_index；落库编号保持唯一。
        assert [row.provider_index for row in citations] == [3, 3]
        assert [row.citation_no_source for row in citations] == [
            "provider_index",
            "generated",
        ]

        classified = build_classified_observation_citations(citations)
        assert [(row.citation_no, row.provider_index, row.citation_no_source) for row in classified] == [
            (3, 3, "provider_index"),
            (4, 3, "generated"),
        ]
        rebuilt = build_citation_rows(
            classified,
            classifier_version=1,
            observation_id=observation.id,
        )
        assert [
            (row.citation_no, row.provider_index, row.citation_no_source)
            for row in rebuilt
        ] == [(3, 3, "provider_index"), (4, 3, "generated")]


@respx.mock
def test_pending_poll_resume_reuses_submitted_task(
    molizhishu_collection_env, session_factory
):
    submit_route = _mock_submit_and_result(first_status="processing")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        batch = db.get(ProviderBatch, seeded["batch_id"])
        assert observation.status == "success"
        assert attempt.request_json["molizhishu_task_id"] == "task-mlz-1"
        assert attempt.request_json["molizhishu_subtask_id"] == "sub-1"
        assert attempt.request_json["molizhishu_status"] == "processing"
        assert attempt.attempt_no == 1
        assert batch.status == "completed"
        # 两次 actor 消费各记录一次 batch 轮询
        assert batch.raw_status_json["poll_count"] == 2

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
    respx.get(f"{BASE_URL}/task/status/task-mlz-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        batch = db.get(ProviderBatch, seeded["batch_id"])
        assert observation.status == "failed"
        assert observation.invalid_reason == "molizhishu batch poll limit exceeded"
        assert attempt.provider_status == "failed"
        assert attempt.error_code == "pending"
        assert attempt.error_message == "molizhishu batch poll limit exceeded"
        assert batch.status == "failed"


@respx.mock
def test_partial_success_when_one_subtask_fails(molizhishu_collection_env, session_factory):
    submit_state = {"n": 0}

    def submit_side_effect(request: httpx.Request) -> httpx.Response:
        submit_state["n"] += 1
        suffix = submit_state["n"]
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": f"task-{suffix}",
                    "subTaskList": [
                        {
                            "subTaskId": "sub-1",
                            "platform": MOLIZHISHU_PLATFORM,
                            "status": "pending",
                        },
                        {
                            "subTaskId": "sub-2",
                            "platform": MOLIZHISHU_PLATFORM,
                            "status": "pending",
                        },
                    ],
                },
            },
        )

    respx.post(f"{BASE_URL}/task/batch/shared").mock(side_effect=submit_side_effect)
    respx.get(f"{BASE_URL}/task/status/task-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
        )
    )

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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observations = [
            db.get(Observation, observation_id)
            for observation_id in seeded["observation_ids"]
        ]
        run = db.get(MonitorRun, seeded["run_id"])
        batch = db.get(ProviderBatch, seeded["batch_id"])
        statuses = {observation.status for observation in observations}
        assert statuses == {"success", "failed"}
        assert run.status == "partial_success"
        assert run.collection_status == "partial_success"
        assert run.succeeded_tasks == 1
        assert run.failed_tasks == 1
        assert batch.status == "partial_completed"


@respx.mock
def test_cancelled_run_does_not_call_provider(
    molizhishu_collection_env, session_factory
):
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1"),
        )
    )
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "cancelled"
        db.commit()

    _dispatch_batch(seeded["batch_id"])

    assert submit_route.call_count == 0
    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        batch = db.get(ProviderBatch, seeded["batch_id"])
        assert observation.status == "cancelled"
        assert batch.status == "cancelled"


@respx.mock
def test_completed_answer_persists_screenshot_sentiment_and_citation_fields(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            Observation,
            ObservationCitation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation is not None
        # geo_observation 结构字段
        assert observation.page_screenshot_url == "https://cdn.example.com/shot.png"
        assert observation.provider_sentiment == "positive"
        assert observation.provider_keyword_evaluations_json == [
            {
                "keyword": "影像体验出色",
                "nature": "positive",
                "context": "影像与鸿蒙生态体验出色",
            }
        ]
        # geo_observation_citation 结构字段
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .order_by(ObservationCitation.citation_no)
            .all()
        )
        assert len(citations) == 1
        assert citations[0].site_name == "Example"
        assert citations[0].icon_url == "https://cdn.example.com/icon.png"


@pytest.mark.parametrize(
    ("evaluations", "expected"),
    [
        (None, None),  # 字段缺失
        ({"keyword": "错误外层"}, None),  # 外层类型非法
        ([], []),  # Provider 明确返回空列表
    ],
)
@respx.mock
def test_completed_answer_persists_provider_keyword_evaluations_tristate(
    molizhishu_collection_env, session_factory, evaluations, expected
):
    payload = _completed_payload()
    if evaluations is None:
        payload["data"].pop("keywordEvaluations", None)
    else:
        payload["data"]["keywordEvaluations"] = evaluations
    _mock_submit_and_result(first_status="completed", terminal_payload=payload)
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation.provider_keyword_evaluations_json == expected


@respx.mock
def test_completed_answer_persists_full_reasoning_to_observation(
    molizhishu_collection_env, session_factory
):
    reasoning_content = "逐步推理内容。" * 5000  # 远超 20000 字符量级
    payload = _completed_payload()
    payload["data"]["reasoningProcess"] = {
        "summary": "先比较各品牌口碑，再给出推荐。",
        "content": reasoning_content,
    }
    _mock_submit_and_result(first_status="completed", terminal_payload=payload)
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation is not None
        assert observation.reasoning_summary == "先比较各品牌口碑，再给出推荐。"
        # reasoning_content 必须完整保存，不截断
        assert observation.reasoning_content == reasoning_content
        assert len(observation.reasoning_content) > 20_000


@respx.mock
def test_completed_answer_without_reasoning_creates_no_reasoning_fields(
    molizhishu_collection_env, session_factory
):
    # _completed_payload 不含 reasoningProcess.content
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation is not None
        assert observation.reasoning_summary is None
        assert observation.reasoning_content is None


@respx.mock
def test_completed_answer_skips_sentiment_when_provider_invalid(
    molizhishu_collection_env, session_factory
):
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200, json=_submit_payload(task_id="task-mlz-1", subtask_id="sub-1")
        )
    )
    respx.get(f"{BASE_URL}/task/status/task-mlz-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation is not None
        # 非法 provider sentiment 不落入 geo_observation.provider_sentiment
        assert observation.provider_sentiment is None


@respx.mock
def test_completed_answer_persists_provider_raw_response(
    molizhishu_collection_env, session_factory
):
    _mock_submit_and_result(first_status="completed")
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_ids"][0])
        assert observation is not None
        raw = observation.raw_response_json
        assert raw is not None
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
    respx.get(f"{BASE_URL}/task/status/task-mlz-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        assert observation.status == "failed"
        assert attempt.provider_task_id == "task-mlz-1"
        assert attempt.provider_subtask_id == "sub-1"
        assert attempt.provider_platform_code == PLATFORM_CODE
        assert attempt.provider_mode == "search"
        assert attempt.request_json["molizhishu_task_id"] == "task-mlz-1"
        assert attempt.request_json["molizhishu_platform"] == MOLIZHISHU_PLATFORM
        assert attempt.request_json["molizhishu_mode"] == "search"
        assert attempt.provider_status == "failed"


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
    respx.get(f"{BASE_URL}/task/status/task-fail-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed"},
            },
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

    _dispatch_batch(seeded["batch_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        assert observation.status == "failed"
        assert "provider timeout" in (observation.invalid_reason or "")
        assert attempt.provider_task_id == "task-fail-1"
        assert attempt.provider_subtask_id == "sub-fail-1"
        assert attempt.provider_status == "failed"
        assert "provider timeout" in (attempt.error_message or "")


def test_context_load_failure_before_commit_keeps_batch_reclaimable(
    molizhishu_collection_env, session_factory, monkeypatch
):
    """P1 回归：batch 提交阶段加载提交上下文失败时，不得把 Attempt 卡在半提交状态。

    上下文加载发生在提交外部 HTTP 之前，异常不会被 execute_provider_batch 的
    (ValueError, AdapterError) 分支吞掉，直接抛出；未提交的 provider id 被丢弃，
    batch 保持 pending 可被 actor 重新消费。
    """
    import app.geo_monitoring.services.molizhishu_submit_context as ctx_module

    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
    batch_id = seeded["batch_id"]

    def _raise_context_load(db: Session, project_id: int):
        raise RuntimeError("context load failed")

    monkeypatch.setattr(
        ctx_module, "load_molizhishu_submit_context", _raise_context_load
    )

    with pytest.raises(RuntimeError, match="context load failed"):
        asyncio.run(collection_service.execute_provider_batch(batch_id))

    with session_factory() as db:
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        batch = db.get(ProviderBatch, batch_id)
        observation = db.get(Observation, seeded["observation_ids"][0])
        attempt = (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == observation.id)
            .one()
        )
        # 未提交的提交状态被丢弃，batch 保持 pending 可重新消费
        assert batch.status == "pending"
        assert batch.provider_task_id is None
        assert attempt.provider_task_id is None
        assert observation.status == "pending"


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
