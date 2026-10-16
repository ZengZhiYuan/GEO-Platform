"""失败采集数据手工补录接口专项测试。

覆盖：候选筛选、API 认领/幂等、Provider 状态门禁、Attempt/Observation/Batch/Run
对账、分析重排队、双向互斥与故障隔离。测试只使用 mock HTTP、Stub broker 与
Fake LLM，不访问真实模力指数或付费 LLM。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.config import Settings
from app.core.id_generator_runtime import next_segment_ids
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
    WorkCitationProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    CollectionAttempt,
    Observation,
)
from app.geo_monitoring.services import collection as collection_service


def _seed_backfill_run(
    db,
    *,
    collection_status="partial_success",
    analysis_status="completed",
    task_suffix="1",
    extra_batch=False,
):
    """构造一个终态、poll-limit 假失败的 molizhishu Run 种子。

    task_suffix 用于同测试内多次 seed 时避免 Attempt 唯一键冲突；
    extra_batch=True 时追加第二个 Batch + Observation + Attempt（独立 task id）。
    """
    task_id = f"task-backfill-{task_suffix}"
    subtask_id = f"sub-backfill-{task_suffix}"
    project = MonitorProject(project_name=f"补录测试-{task_suffix}", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="补录问题集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=f"backfill-p{task_suffix}",
        prompt_text="补录问题",
    )
    db.add(prompt)
    existing_platform = db.execute(
        select(AIPlatform).where(
            AIPlatform.platform_code == "molizhishu_deepseek_web"
        )
    ).scalar_one_or_none()
    if existing_platform is None:
        db.add(
            AIPlatform(
                platform_code="molizhishu_deepseek_web",
                platform_name="DeepSeek 网页端",
                model_name="molizhishu:deepseek",
                adapter_type="molizhishu",
                enabled=True,
                extra_config={"molizhishu_platform": "deepseek"},
            )
        )
    db.flush()
    run = MonitorRun(
        run_no=f"RUN-BACKFILL-{project.id}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        status=collection_status,
        collection_status=collection_status,
        analysis_status=analysis_status,
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["molizhishu_deepseek_web"],
        expected_query_count=1,
        total_tasks=1,
        success_query_count=99,
        failed_query_count=99,
        valid_answer_count=99,
        data_completeness_rate=Decimal("0.9900"),
        succeeded_tasks=99,
        failed_tasks=99,
        error_summary="stale summary",
        completed_at=datetime(2026, 8, 1, 8, 0, 0),
        finished_at=datetime(2026, 8, 1, 8, 0, 0),
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()
    batch = ProviderBatch(
        run_id=run.id,
        provider_name="molizhishu",
        provider_task_id=task_id,
        batch_no=1,
        status="failed",
        total_items=1,
        completed_items=0,
        failed_items=1,
        completed_at=datetime(2026, 8, 1, 8, 0, 0),
    )
    db.add(batch)
    db.flush()
    observation_id, attempt_id = next_segment_ids(2)
    observation = Observation(
        id=observation_id,
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_deepseek_web",
        status="failed",
        is_valid=False,
        invalid_reason="molizhishu batch poll limit exceeded",
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    attempt = CollectionAttempt(
        id=attempt_id,
        observation_id=observation.id,
        attempt_no=1,
        provider_batch_id=batch.id,
        provider_task_id=task_id,
        provider_subtask_id=subtask_id,
        provider_platform_code="molizhishu_deepseek_web",
        provider_mode="reasoning_search",
        request_json={
            "molizhishu_task_id": task_id,
            "molizhishu_subtask_id": subtask_id,
            "molizhishu_platform": "deepseek",
            "molizhishu_mode": "reasoning_search",
        },
        provider_status="failed",
        error_code="pending",
        error_message="molizhishu batch poll limit exceeded",
    )
    db.add_all([observation, attempt])
    seeded = {
        "project_id": project.id,
        "run_id": run.id,
        "batch_id": batch.id,
        "observation_id": observation.id,
        "attempt_id": attempt.id,
    }
    if extra_batch:
        # total_tasks/expected_query_count 是冻结事实版本（补录不得重算），
        # 种子需与真实 Observation 数一致，保证 data_completeness_rate 分母正确。
        run.total_tasks = 2
        run.expected_query_count = 2
        task2 = f"task-backfill-2{task_suffix}"
        sub2 = f"sub-backfill-2{task_suffix}"
        prompt2 = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"backfill-p{task_suffix}-2",
            prompt_text="补录问题二",
        )
        db.add(prompt2)
        db.flush()
        batch2 = ProviderBatch(
            run_id=run.id,
            provider_name="molizhishu",
            provider_task_id=task2,
            batch_no=2,
            status="failed",
            total_items=1,
            completed_items=0,
            failed_items=1,
            completed_at=datetime(2026, 8, 1, 8, 0, 0),
        )
        db.add(batch2)
        db.flush()
        observation2_id, attempt2_id = next_segment_ids(2)
        observation2 = Observation(
            id=observation2_id,
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt2.id,
            platform_code="molizhishu_deepseek_web",
            status="failed",
            is_valid=False,
            invalid_reason="molizhishu batch poll limit exceeded",
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        attempt2 = CollectionAttempt(
            id=attempt2_id,
            observation_id=observation2.id,
            attempt_no=1,
            provider_batch_id=batch2.id,
            provider_task_id=task2,
            provider_subtask_id=sub2,
            provider_platform_code="molizhishu_deepseek_web",
            provider_mode="reasoning_search",
            request_json={
                "molizhishu_task_id": task2,
                "molizhishu_subtask_id": sub2,
                "molizhishu_platform": "deepseek",
                "molizhishu_mode": "reasoning_search",
            },
            provider_status="failed",
            error_code="pending",
            error_message="molizhishu batch poll limit exceeded",
        )
        db.add_all([observation2, attempt2])
        seeded.update(
            {
                "batch2_id": batch2.id,
                "observation2_id": observation2.id,
                "attempt2_id": attempt2.id,
                "task2_id": task2,
                "subtask2_id": sub2,
            }
        )
    db.commit()
    return seeded


def _seed_backfill_run_in_new_session(session_factory, **kwargs):
    with session_factory() as db:
        return _seed_backfill_run(db, **kwargs)


# ---------------------------------------------------------------------------
# Task 1: 候选筛选与终态恢复聚合
# ---------------------------------------------------------------------------


def test_list_backfill_candidates_selects_failed_attempt_with_complete_ids(db):
    seeded = _seed_backfill_run(db)
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    candidates = list_collection_backfill_candidates(db, seeded["run_id"])

    assert [
        (row.attempt_id, row.provider_task_id, row.provider_subtask_id)
        for row in candidates
    ] == [(seeded["attempt_id"], "task-backfill-1", "sub-backfill-1")]


def test_backfill_candidate_accepts_non_poll_limit_failed_attempt(db):
    """error_code/error_message 不再是候选限制：非 poll-limit 失败也可重查。"""
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    attempt.error_code = "invalid_request"
    attempt.error_message = "molizhishu provider batch failed"
    db.commit()
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    candidates = list_collection_backfill_candidates(db, seeded["run_id"])

    assert [candidate.attempt_id for candidate in candidates] == [seeded["attempt_id"]]


def test_backfill_scan_counts_failed_attempt_without_queryable_provider_ids(db):
    """缺失 provider_subtask_id 的失败 Attempt：非候选，但计入不可查询失败数。"""
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    attempt.provider_subtask_id = None
    db.commit()
    from app.geo_monitoring.services.collection_backfill import (
        scan_collection_backfill_candidates,
    )

    scan = scan_collection_backfill_candidates(db, seeded["run_id"])

    assert scan.candidates == []
    assert scan.skipped_unqueryable_attempt_count == 1


@pytest.mark.parametrize(
    ("attempt_change", "observation_status", "expected"),
    [
        # error_code/error_message 不影响候选资格（poll-limit 限制已删除）
        ({"error_code": "invalid_request"}, "failed", 1),
        ({"error_message": "provider timeout"}, "failed", 1),
        ({"provider_status": "error"}, "failed", 0),
        ({"provider_subtask_id": None}, "failed", 0),
        ({}, "success", 0),
    ],
)
def test_backfill_candidate_requires_every_recovery_predicate(
    db, attempt_change, observation_status, expected
):
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    observation = db.get(Observation, seeded["observation_id"])
    for key, value in attempt_change.items():
        setattr(attempt, key, value)
    observation.status = observation_status
    db.commit()
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    assert len(list_collection_backfill_candidates(db, seeded["run_id"])) == expected


def test_refresh_run_after_backfill_recomputes_all_fact_counters(db):
    seeded = _seed_backfill_run(db)
    observation = db.get(Observation, seeded["observation_id"])
    observation.status = "success"
    observation.is_valid = True
    observation.invalid_reason = None
    run = db.get(MonitorRun, seeded["run_id"])
    original_completed_at = run.completed_at
    from app.geo_monitoring.services.runs import refresh_run_aggregation_after_backfill

    refresh_run_aggregation_after_backfill(db, run)
    db.commit()

    assert run.status == "completed"
    assert run.collection_status == "completed"
    assert run.success_query_count == 1
    assert run.failed_query_count == 0
    assert run.valid_answer_count == 1
    assert run.data_completeness_rate == Decimal("1.0000")
    assert run.succeeded_tasks == 1
    assert run.failed_tasks == 0
    assert run.cancelled_tasks == 0
    assert run.error_summary is None
    assert run.completed_at == original_completed_at


# ---------------------------------------------------------------------------
# Task 2: API 认领、队列投递与 job 幂等
# ---------------------------------------------------------------------------


def test_backfill_api_claims_and_enqueues_once(client, session_factory, monkeypatch):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["status"] == "queued"
    assert data["eligible_attempt_count"] == 1
    assert data["queued"] is True
    assert data["deduplicated"] is False
    assert sent == [(seeded["run_id"], data["job_id"])]


def test_backfill_api_deduplicates_active_job(client, session_factory, monkeypatch):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )
    first = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    ).json()["data"]
    second = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    ).json()["data"]

    assert second["job_id"] == first["job_id"]
    assert second["deduplicated"] is True
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("source", "status", "collection_status", "analysis_status", "http_status", "code"),
    [
        ("official", "partial_success", "partial_success", "completed", 409, 40912),
        ("molizhishu", "collecting", "running", "pending", 409, 40913),
        ("molizhishu", "cancelled", "cancelled", "skipped", 409, 40913),
        ("molizhishu", "partial_success", "partial_success", "running", 409, 40911),
        # 已排队未消费的分析消息同样视为分析进行中（P0：旧分析不得在补录后启动）
        ("molizhishu", "partial_success", "partial_success", "pending", 409, 40911),
    ],
)
def test_backfill_api_rejects_ineligible_run(
    client,
    session_factory,
    source,
    status,
    collection_status,
    analysis_status,
    http_status,
    code,
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.collection_source = source
        run.status = status
        run.collection_status = collection_status
        run.analysis_status = analysis_status
        db.commit()
    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )
    assert response.status_code == http_status
    assert response.json()["code"] == code


def test_backfill_api_completed_and_no_candidate_are_noops(
    client, session_factory, monkeypatch
):
    completed = _seed_backfill_run_in_new_session(
        session_factory, collection_status="completed", task_suffix="c"
    )
    no_candidate = _seed_backfill_run_in_new_session(session_factory, task_suffix="n")
    with session_factory() as db:
        # 新语义下 error_code 不再是候选限制；缺失 provider_subtask_id 才不可查询
        attempt = db.get(CollectionAttempt, no_candidate["attempt_id"])
        attempt.provider_subtask_id = None
        db.commit()
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    completed_data = client.post(
        f"/api/geo-monitoring/runs/{completed['run_id']}/backfill-failed-collections"
    ).json()["data"]
    no_candidate_data = client.post(
        f"/api/geo-monitoring/runs/{no_candidate['run_id']}/backfill-failed-collections"
    ).json()["data"]

    assert completed_data == {
        "run_id": completed["run_id"],
        "job_id": None,
        "status": "noop_completed",
        "eligible_attempt_count": 0,
        "queued": False,
        "deduplicated": False,
    }
    assert no_candidate_data["status"] == "no_eligible_attempts"
    assert no_candidate_data["queued"] is False
    assert sent == []


def test_backfill_api_hides_cross_tenant_run(auth_enabled_client, session_factory):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        project = db.get(MonitorProject, seeded["project_id"])
        project.tenant_id = 100
        db.commit()

    response = auth_enabled_client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections",
        headers={"Authorization": "Bearer tenant-b-token"},
    )

    assert response.status_code == 200
    assert response.json()["code"] == 40400


def test_backfill_api_dispatch_failure_closes_queued_runtime(
    client, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)

    def fail_send(run_id: int, job_id: str):
        raise RuntimeError("broker unavailable secret-token")

    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        fail_send,
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 503
    assert response.json()["message"] == "补录任务投递失败"
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "failed"
        assert runtime["error_summary"] == "dispatch_failed:RuntimeError"
        assert "secret-token" not in str(runtime)


def test_backfill_api_records_manual_trigger_source(
    client, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory, task_suffix="manual")
    monkeypatch.setattr(
        "app.geo_monitoring.api.runs.backfill_failed_collections.send",
        lambda run_id, job_id: None,
    )

    response = client.post(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/backfill-failed-collections"
    )

    assert response.status_code == 200
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
    assert runtime["trigger_source"] == "manual"
    assert runtime["trigger_slot"] is None
    assert runtime["schedule_code"] is None


def test_trigger_collection_backfill_dispatches_new_job_once(
    session_factory, db
):
    from app.geo_monitoring.services import collection_backfill

    seeded = _seed_backfill_run_in_new_session(session_factory, task_suffix="shared")
    sent = []
    with session_factory() as db:
        first = collection_backfill.trigger_collection_backfill(
            db,
            seeded["run_id"],
            dispatch=lambda run_id, job_id: sent.append((run_id, job_id)),
            trigger_source="scheduled",
            trigger_slot=datetime.fromisoformat("2026-09-09T00:00:00+08:00"),
            schedule_code="monitoring.failed_collection_backfill",
        )
        second = collection_backfill.trigger_collection_backfill(
            db,
            seeded["run_id"],
            dispatch=lambda run_id, job_id: sent.append((run_id, job_id)),
            trigger_source="scheduled",
            trigger_slot=datetime.fromisoformat("2026-09-09T00:00:00+08:00"),
            schedule_code="monitoring.failed_collection_backfill",
        )

    assert first.queued is True and first.deduplicated is False
    assert second.job_id == first.job_id and second.deduplicated is True
    assert sent == [(seeded["run_id"], first.job_id)]


# ---------------------------------------------------------------------------
# Task 3: Provider 状态/结果扫描与逐项失败隔离
# ---------------------------------------------------------------------------

BACKFILL_BASE_URL = "https://molizhishu.test"


@pytest.fixture
def collection_backfill_env(session_factory, tmp_path):
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="test-token",
        MOLIZHISHU_BASE_URL=BACKFILL_BASE_URL,
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
        COLLECTION_RAW_RESPONSE_ENABLED=True,
    )
    registry = AdapterRegistry()
    registry.register(
        MolizhishuAdapter(
            code="molizhishu_deepseek_web",
            molizhishu_platform="deepseek",
            default_mode="reasoning_search",
            base_url=BACKFILL_BASE_URL,
            timeout_seconds=0.5,
        )
    )
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        "molizhishu_deepseek_web",
        [
            ApiKeyCredential(
                platform_code="molizhishu_deepseek_web",
                api_key="test-token",
            )
        ],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)
    from app.core.id_generator_runtime import (
        initialize_id_generator,
        shutdown_id_generator,
    )

    initialize_id_generator(session_factory)
    try:
        yield runtime
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def _claim_job(session_factory, run_id: int) -> str:
    from app.geo_monitoring.services.collection_backfill import claim_collection_backfill

    with session_factory() as db:
        claimed = claim_collection_backfill(db, run_id)
    assert claimed.job_id is not None
    return claimed.job_id


def _completed_result_payload():
    """第三方 /task/result 的合法 completed 结果（无 taskId/subTaskId，由本地候选补全）。"""
    return {
        "success": True,
        "code": 200,
        "data": {
            "subTaskId": "sub-backfill-1",
            "status": "completed",
            "answerContent": "晚到回答",
            "pageScreenshot": "https://img.example/backfill.png",
            "sentiment": "positive",
            "reasoningProcess": {"summary": "摘要", "content": "补录推理"},
            "referenceList": [
                {
                    "index": 1,
                    "title": "补录引用",
                    "url": "https://example.com/backfill",
                    "site": "示例站点",
                }
            ],
            "citationList": [{"index": 1}],
        },
    }


def _mock_completed_status_and_rich_result():
    """只 mock subtask 结果接口；主任务状态接口不再被调用（无门禁）。"""
    result_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(return_value=httpx.Response(200, json=_completed_result_payload()))
    return result_route


def _mock_subtask_result_status(result_status: str):
    payload = {"status": result_status, "subTaskId": "sub-backfill-1"}
    if result_status in {"failed", "stopped"}:
        payload["errorMessage"] = f"provider {result_status}"
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200, json={"success": True, "code": 200, "data": payload}
        )
    )


def _attempt_failure_snapshot(session_factory, attempt_id: int) -> dict:
    """失败事实快照：Attempt 失败字段 + Observation 失败字段，用于断言未改写。"""
    with session_factory() as db:
        attempt = db.get(CollectionAttempt, attempt_id)
        observation = db.get(Observation, attempt.observation_id)
        return {
            "provider_status": attempt.provider_status,
            "error_code": attempt.error_code,
            "error_message": attempt.error_message,
            "finished_at": attempt.finished_at,
            "observation_status": observation.status,
            "invalid_reason": observation.invalid_reason,
        }


@respx.mock
def test_backfill_does_not_query_task_status_before_subtask_result(
    collection_backfill_env, session_factory
):
    """不再查询主任务状态：subtask 非 completed 时保持原失败事实并计数。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    status_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/status/task-backfill-1"
    ).mock(return_value=httpx.Response(500))
    result_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {"status": "processing", "subTaskId": "sub-backfill-1"},
            },
        )
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    assert result_route.call_count == 1
    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        # 未完成 subtask 不修改本地失败事实
        assert attempt.error_code == "pending"
        assert "batch poll limit exceeded" in attempt.error_message
        assert observation.status == "failed"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["pending_attempt_count"] == 1


@respx.mock
def test_backfill_queries_completed_subtask_when_parent_task_is_failed(
    collection_backfill_env, session_factory
):
    """Provider 主任务为 failed 时，已完成 subtask 仍被直接查询并恢复。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    status_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/status/task-backfill-1"
    ).mock(return_value=httpx.Response(500))
    result_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(return_value=httpx.Response(200, json=_completed_result_payload()))
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    assert result_route.call_count == 1
    with session_factory() as db:
        assert db.get(Observation, seeded["observation_id"]).status == "success"


@respx.mock
@pytest.mark.parametrize("result_status", ["pending", "processing", "failed", "stopped"])
def test_backfill_keeps_existing_failure_for_non_completed_subtask(
    collection_backfill_env, session_factory, result_status
):
    """subtask 非 completed：不调用主任务状态、原失败事实（含 finished_at/error 字段）不改写。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    # 注册主任务状态路由（返回 completed 放行旧实现）：断言新实现完全不调用它
    status_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/status/task-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "completed"}},
        )
    )
    _mock_subtask_result_status(result_status)
    before = _attempt_failure_snapshot(session_factory, seeded["attempt_id"])
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    assert _attempt_failure_snapshot(session_factory, seeded["attempt_id"]) == before


@respx.mock
def test_backfill_recovers_completed_result_and_writes_facts(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        assert attempt.provider_status == "success"
        assert attempt.error_code is None
        assert attempt.error_message is None
        assert attempt.finished_at is not None
        assert observation.status == "success"
        assert observation.is_valid is True
        assert observation.invalid_reason is None
        assert observation.raw_text == "晚到回答"
        assert observation.page_screenshot_url == "https://img.example/backfill.png"
        assert observation.provider_sentiment == "positive"
        assert observation.reasoning_content == "补录推理"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 1


@respx.mock
def test_backfill_recovery_marks_completed_projection_stale(
    collection_backfill_env, session_factory, monkeypatch
):
    from app.core.config import get_settings

    seeded = _seed_backfill_run_in_new_session(session_factory)
    # 预置一个 completed 投影状态，模拟此前已发布投影的 Run
    with session_factory() as db:
        db.add(
            WorkCitationProjectionState(
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                status="completed",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()

    _mock_completed_status_and_rich_result()
    job_id = _claim_job(session_factory, seeded["run_id"])

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        from app.geo_monitoring.services.collection_backfill import (
            execute_collection_backfill,
        )

        asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))
    finally:
        get_settings.cache_clear()

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        # 补录不得修改原 Run 的 completed_at / finished_at
        assert run.completed_at == datetime(2026, 8, 1, 8, 0, 0)
        assert run.finished_at == datetime(2026, 8, 1, 8, 0, 0)
        # 实际恢复后旧投影标记 stale
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert state.status == "stale"
        assert run.fact_integrity_status == "pending"
        assert run.analysis_status == "pending"


@respx.mock
def test_backfill_no_recovery_keeps_projection_untouched(
    collection_backfill_env, session_factory, monkeypatch
):
    from app.core.config import get_settings

    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        db.add(
            WorkCitationProjectionState(
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                status="completed",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()

    job_id = _claim_job(session_factory, seeded["run_id"])
    # 第三方 subtask 仍 pending，不恢复任何 Observation
    _mock_subtask_result_status("pending")

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        from app.geo_monitoring.services.collection_backfill import (
            execute_collection_backfill,
        )

        asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))
    finally:
        get_settings.cache_clear()

    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert state.status == "completed"


@respx.mock
def test_backfill_first_batch_request_failure_does_not_block_second(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory, extra_batch=True)
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(500, json={"success": False, "message": "boom"})
    )
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-21/sub-backfill-21"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {
                    "subTaskId": "sub-backfill-21",
                    "status": "completed",
                    "answerContent": "第二个批次回答",
                    "referenceList": [],
                    "citationList": [],
                },
            },
        )
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        first = db.get(CollectionAttempt, seeded["attempt_id"])
        second = db.get(CollectionAttempt, seeded["attempt2_id"])
        # 第一个 subtask 结果请求失败：本地失败事实保持不变
        assert first.error_code == "pending"
        assert "batch poll limit exceeded" in first.error_message
        # 第二个 subtask 正常恢复
        assert second.provider_status == "success"
        assert second.error_code is None
        observation2 = db.get(Observation, seeded["observation2_id"])
        assert observation2.status == "success"
        assert observation2.raw_text == "第二个批次回答"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["request_failed_attempt_count"] == 1
        assert runtime["recovered_attempt_count"] == 1


@respx.mock
def test_backfill_result_pending_keeps_candidate(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_subtask_result_status("processing")
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        # 仍 processing：保持原失败事实，供再次补录
        assert attempt.error_code == "pending"
        assert "batch poll limit exceeded" in attempt.error_message
        assert observation.status == "failed"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 0
        assert runtime["pending_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 1


@respx.mock
def test_backfill_result_failed_keeps_existing_failure_facts(
    collection_backfill_env, session_factory
):
    """subtask 终态 failed：保持原失败事实，不覆盖 error 字段、不恢复答案。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_subtask_result_status("failed")
    before = _attempt_failure_snapshot(session_factory, seeded["attempt_id"])
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert _attempt_failure_snapshot(session_factory, seeded["attempt_id"]) == before
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["provider_failed_attempt_count"] == 1
        assert runtime["recovered_attempt_count"] == 0
        # 原失败事实保持候选资格，供后续手工重查
        assert runtime["remaining_eligible_attempt_count"] == 1


@respx.mock
def test_backfill_result_stopped_keeps_existing_failure_facts(
    collection_backfill_env, session_factory
):
    """subtask 终态 stopped：保持原失败事实，不把 Observation 改为 cancelled。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_subtask_result_status("stopped")
    before = _attempt_failure_snapshot(session_factory, seeded["attempt_id"])
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert _attempt_failure_snapshot(session_factory, seeded["attempt_id"]) == before
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["provider_failed_attempt_count"] == 1
        assert runtime["recovered_attempt_count"] == 0


@respx.mock
def test_backfill_result_invalid_envelope_keeps_candidate(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 500, "message": "internal error"},
        )
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        # 请求失败：保持候选资格，允许下次重试
        assert attempt.error_code == "pending"
        assert "batch poll limit exceeded" in attempt.error_message
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["request_failed_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 1


@respx.mock
def test_backfill_completed_invalid_payload_keeps_failure_facts(
    collection_backfill_env, session_factory
):
    """completed 但答案非法：原失败事实不改写，只计 invalid_result_attempt_count。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {
                    "status": "completed",
                    "subTaskId": "sub-backfill-1",
                    "answerContent": "",
                    "referenceList": [],
                    "citationList": [],
                },
            },
        )
    )
    before = _attempt_failure_snapshot(session_factory, seeded["attempt_id"])
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert _attempt_failure_snapshot(session_factory, seeded["attempt_id"]) == before
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["recovered_attempt_count"] == 0
        assert runtime["invalid_result_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 1


@respx.mock
def test_backfill_transaction_boundary_commits_running_before_http(
    collection_backfill_env, session_factory
):
    """HTTP 发出前 job runtime 已提交为 running，且无 Run/Observation 行锁。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)

    def result_side_effect(request: httpx.Request) -> httpx.Response:
        with session_factory() as check_db:
            run = check_db.get(MonitorRun, seeded["run_id"])
            runtime = run.result_json["collection_backfill_runtime"]
            assert runtime["status"] == "running"
            # 无害读：验证未持有行锁（SQLite StaticPool 单连接，不做跨会话写断言）
            assert run.status in {"partial_success", "completed", "failed"}
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {
                    "status": "completed",
                    "subTaskId": "sub-backfill-1",
                    "answerContent": "晚到回答",
                    "referenceList": [],
                    "citationList": [],
                },
            },
        )

    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(side_effect=result_side_effect)
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 1


# ---------------------------------------------------------------------------
# Task 4: Attempt/Observation/Batch/Run 对账与分析重排队
# ---------------------------------------------------------------------------


@respx.mock
def test_backfill_reconciles_attempt_observation_batch_and_run_fields(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()
    analysis_calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append((run_id, True)) or True,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        batch = db.get(ProviderBatch, seeded["batch_id"])
        run = db.get(MonitorRun, seeded["run_id"])
        assert attempt.provider_status == "success"
        assert attempt.provider_request_id == "sub-backfill-1"
        assert attempt.provider_result_json is not None
        assert attempt.error_code is None
        assert attempt.error_message is None
        assert attempt.finished_at is not None
        assert observation.status == "success"
        assert observation.is_valid is True
        assert observation.invalid_reason is None
        assert observation.raw_text == "晚到回答"
        assert observation.normalized_text == "晚到回答"
        assert observation.page_screenshot_url == "https://img.example/backfill.png"
        assert observation.provider_sentiment == "positive"
        assert observation.reasoning_content == "补录推理"
        assert (
            observation.raw_response_json["callback"]["_meta"]["source"]
            == "manual_collection_backfill"
        )
        assert batch.status == "completed"
        assert batch.completed_items == 1
        assert batch.failed_items == 0
        assert run.status == "completed"
        assert run.collection_status == "completed"
        assert run.success_query_count == 1
        assert run.failed_query_count == 0
        assert run.valid_answer_count == 1
        assert run.data_completeness_rate == Decimal("1.0000")
        assert run.succeeded_tasks == 1
        assert run.failed_tasks == 0
        assert run.error_summary is None
        assert run.fact_integrity_status == "pending"
        assert run.fact_integrity_checked_at is None
        assert run.fact_integrity_report_json is None
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 0
        assert runtime["analysis_queued"] is True
    assert analysis_calls == [(seeded["run_id"], True)]


@respx.mock
def test_backfill_partial_recovery_reconciles_remaining_failure(
    collection_backfill_env, session_factory, monkeypatch
):
    """一条恢复、一条仍失败：Batch 各自对账，Run 收敛 partial_success。"""
    seeded = _seed_backfill_run_in_new_session(session_factory, extra_batch=True)
    _mock_completed_status_and_rich_result()
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-21/sub-backfill-21"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {"status": "processing", "subTaskId": "sub-backfill-21"},
            },
        )
    )
    analysis_calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append((run_id, True)) or True,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        first_batch = db.get(ProviderBatch, seeded["batch_id"])
        second_batch = db.get(ProviderBatch, seeded["batch2_id"])
        run = db.get(MonitorRun, seeded["run_id"])
        assert first_batch.status == "completed"
        assert first_batch.completed_items == 1
        assert first_batch.failed_items == 0
        assert second_batch.status == "failed"
        assert second_batch.completed_items == 0
        assert second_batch.failed_items == 1
        assert run.status == "partial_success"
        assert run.collection_status == "partial_success"
        assert run.success_query_count == 1
        assert run.failed_query_count == 1
        assert run.valid_answer_count == 1
        assert run.data_completeness_rate == Decimal("0.5000")
        assert run.succeeded_tasks == 1
        assert run.failed_tasks == 1
        assert "batch poll limit exceeded" in run.error_summary
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["status"] == "completed"
        assert runtime["recovered_attempt_count"] == 1
        assert runtime["remaining_eligible_attempt_count"] == 1
        assert runtime["analysis_queued"] is True
    assert analysis_calls == [(seeded["run_id"], True)]


@respx.mock
def test_no_recovery_reconciles_run_but_does_not_enqueue_analysis(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_subtask_result_status("processing")
    analysis_calls: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append(run_id) or True,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.success_query_count == 0
        assert run.failed_query_count == 1
        assert run.valid_answer_count == 0
        assert run.data_completeness_rate == Decimal("0.0000")
        assert run.succeeded_tasks == 0
        assert run.failed_tasks == 1
        assert "batch poll limit exceeded" in run.error_summary
        runtime = run.result_json["collection_backfill_runtime"]
        assert runtime["pending_attempt_count"] == 1
        assert runtime["recovered_attempt_count"] == 0
        assert runtime["analysis_queued"] is False
    assert analysis_calls == []


@respx.mock
def test_analysis_enqueue_observes_committed_batch_and_run_aggregates(
    collection_backfill_env, session_factory, monkeypatch
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()

    def retrigger_spy(db, run_id):
        check_run = db.get(MonitorRun, run_id)
        check_batch = db.get(ProviderBatch, seeded["batch_id"])
        assert check_run.succeeded_tasks == 1
        assert check_batch.completed_items == 1
        return True

    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        retrigger_spy,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["analysis_queued"] is True


# ---------------------------------------------------------------------------
# Task 5: 双向互斥、重复/旧消息、软删除安全
# ---------------------------------------------------------------------------


@respx.mock
def test_duplicate_actor_message_does_not_query_provider(
    collection_backfill_env, session_factory
):
    """runtime 已收敛为 completed 的重复 Actor 消息：不调 provider、不写事实。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    job_id = _claim_job(session_factory, seeded["run_id"])
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        runtime = dict(run.result_json["collection_backfill_runtime"])
        runtime.update(
            {
                "status": "completed",
                "started_at": "2026-08-12T10:00:00",
                "finished_at": "2026-08-12T10:00:01",
            }
        )
        run.result_json = {**run.result_json, "collection_backfill_runtime": runtime}
        db.commit()
    status_route = respx.get(f"{BACKFILL_BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))
    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["finished_at"] == "2026-08-12T10:00:01"


@respx.mock
def test_old_job_id_cannot_overwrite_new_runtime(
    collection_backfill_env, session_factory
):
    """旧 job_id 消息不得覆盖新 job 的 runtime，也不得触碰 provider。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        new_runtime = {
            "job_id": "new-job",
            "status": "queued",
            "eligible_attempt_count": 1,
            "queued_at": "2026-08-12T10:01:00",
        }
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": new_runtime,
        }
        db.commit()
    status_route = respx.get(f"{BACKFILL_BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], "old-job"))

    assert status_route.call_count == 0
    with session_factory() as db:
        stored = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert stored == new_runtime


@respx.mock
def test_soft_deleted_run_stops_backfill_without_fact_write(
    collection_backfill_env, session_factory, monkeypatch
):
    """软删除 Run：不调 provider、不触发分析、不写 Attempt/Observation 事实。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    job_id = _claim_job(session_factory, seeded["run_id"])
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.is_deleted = True
        db.commit()
    analysis_calls: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        lambda db, run_id: analysis_calls.append(run_id) or True,
    )
    status_route = respx.get(f"{BACKFILL_BASE_URL}/task/status/task-backfill-1").mock(
        return_value=httpx.Response(500)
    )

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert status_route.call_count == 0
    assert analysis_calls == []
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert observation.status == "failed"
        assert attempt.provider_result_json is None


# ---------------------------------------------------------------------------
# Codex 审核修复：P0 分析互斥、P1 错误隔离/脱敏/非法结果重验、P2 精确查询
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runtime_status", ["queued", "running"])
def test_stale_analysis_actor_skips_active_backfill(
    collection_backfill_env, session_factory, runtime_status
):
    """补录活动期间，旧分析消息被 actor 消费时不得启动（begin_run_analysis 门禁）。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": {"job_id": "job-x", "status": runtime_status},
        }
        db.commit()

    from app.core.exceptions import BusinessException
    from app.geo_monitoring.services.analysis import begin_run_analysis

    with session_factory() as db:
        with pytest.raises(BusinessException) as exc_info:
            begin_run_analysis(db, seeded["run_id"])
        assert exc_info.value.code == 40911
        assert "补录" in str(exc_info.value.message)


def test_stale_analysis_actor_allows_after_backfill_completed(
    collection_backfill_env, session_factory
):
    """补录结束后（runtime completed）旧消息可正常启动分析。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": {"job_id": "job-x", "status": "completed"},
        }
        db.commit()

    from app.geo_monitoring.services.analysis import begin_run_analysis

    with session_factory() as db:
        run = begin_run_analysis(db, seeded["run_id"])
        assert run.analysis_status == "running"


@respx.mock
def test_analysis_requeue_observes_completed_backfill_runtime(
    collection_backfill_env, session_factory, monkeypatch
):
    """P0 时序：force 分析入队必须在补录 runtime 收敛为 completed 之后（原子提交）。

    否则 analysis worker 快速消费消息时，begin_run_analysis 的补录门禁（40911）
    会把消息静默丢弃，而 runtime 仍标记 analysis_queued=true。
    """
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()
    seen_statuses: list[str] = []

    def requeue_spy(db, run_id):
        run = db.get(MonitorRun, run_id)
        runtime = run.result_json["collection_backfill_runtime"]
        seen_statuses.append(runtime["status"])
        run.analysis_status = "pending"
        db.commit()
        return True

    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        requeue_spy,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert seen_statuses == ["completed"]
    with session_factory() as db:
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["status"] == "completed"
        assert runtime["analysis_queued"] is True


@respx.mock
def test_force_requeue_skips_analysis_started_in_finalize_window(
    collection_backfill_env, session_factory, monkeypatch
):
    """P1 并发窗口：补录 completed 提交后、force 入队前手工 /analyze 抢先启动分析时，
    force 不得对非 stale 的 running 再次入队。

    手工分析启动于补录 completed 提交之后，已包含补录数据；force 若仍重置 pending
    并再投递消息，消费时可能整轮重跑并重复消耗 LLM。
    """
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_completed_status_and_rich_result()

    from app.geo_monitoring.services import runs as runs_service
    from app.geo_monitoring.services.analysis import begin_run_analysis

    original_retrigger = runs_service.retrigger_run_analysis_after_recovery
    force_results: list[bool] = []

    def interleaved_retrigger(db, run_id):
        # 模拟窗口期：手工 /analyze 的消息被 analysis worker 抢先消费并启动分析
        # （begin_run_analysis 与 actor 消费同路径，写入 running + started_at）
        with session_factory() as window_db:
            begin_run_analysis(window_db, run_id)
        result = original_retrigger(db, run_id)
        force_results.append(result)
        return result

    monkeypatch.setattr(
        "app.geo_monitoring.services.runs.retrigger_run_analysis_after_recovery",
        interleaved_retrigger,
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        runtime = run.result_json["collection_backfill_runtime"]
        # force 跳过：分析保持手工启动的 running（未被重置为 pending，无重复消息）
        assert run.analysis_status == "running"
        assert runtime["status"] == "completed"
        assert runtime["analysis_queued"] is False
    assert force_results == [False]


def test_scan_errors_isolated_between_jobs():
    """扫描错误摘要绑定单次补录执行，互不串扰（P1：原模块级全局列表）。"""
    from app.geo_monitoring.services.collection_backfill import (
        CollectionBackfillCounters,
        _append_sanitized_error,
        _merged_scan_error_summary,
    )

    first = CollectionBackfillCounters()
    second = CollectionBackfillCounters()
    _append_sanitized_error(first, "error-from-run-a")
    _append_sanitized_error(second, "error-from-run-b")
    assert _merged_scan_error_summary(first) == "error-from-run-a"
    assert _merged_scan_error_summary(second) == "error-from-run-b"
    assert first.scan_errors == ["error-from-run-a"]
    assert second.scan_errors == ["error-from-run-b"]


def _mark_attempt_as_provider_failure(session_factory, attempt_id: int) -> None:
    """把失败 Attempt 标记为非 poll-limit 历史失败（error 字段无批次轮询特征）。"""
    with session_factory() as db:
        attempt = db.get(CollectionAttempt, attempt_id)
        attempt.error_code = "invalid_request"
        attempt.error_message = "molizhishu provider batch failed"
        db.commit()


@respx.mock
def test_manual_recheck_recovers_non_poll_limit_failed_attempt(
    collection_backfill_env, session_factory
):
    """内部手工重查可恢复非 poll-limit 失败 Attempt（error_code/error_message 不再是边界）。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mark_attempt_as_provider_failure(session_factory, seeded["attempt_id"])
    _mock_completed_status_and_rich_result()
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        assert db.get(Observation, seeded["observation_id"]).status == "success"
        assert db.get(CollectionAttempt, seeded["attempt_id"]).error_code is None


@respx.mock
def test_backfill_concurrent_callback_recovery_counts_as_duplicate(
    collection_backfill_env, session_factory
):
    """结果写入窗口内 callback 抢先恢复：补录按 duplicate 收敛，不回写失败事实。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    job_id = _claim_job(session_factory, seeded["run_id"])

    def recovered_before_write(request: httpx.Request) -> httpx.Response:
        # 模拟并发公网 callback 在 Actor 结果写入前已恢复同一 Observation
        with session_factory() as db:
            observation = db.get(Observation, seeded["observation_id"])
            observation.status = "success"
            observation.is_valid = True
            observation.raw_text = "callback 抢先恢复"
            db.commit()
        return httpx.Response(200, json=_completed_result_payload())

    result_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(side_effect=recovered_before_write)

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert result_route.call_count == 1
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert observation.status == "success"
        assert observation.raw_text == "callback 抢先恢复"
        # 不回写失败事实：Attempt 仍保留原失败标记
        assert attempt.provider_status == "failed"
        runtime = db.get(MonitorRun, seeded["run_id"]).result_json[
            "collection_backfill_runtime"
        ]
        assert runtime["duplicate_attempt_count"] == 1
        assert runtime["recovered_attempt_count"] == 0


@respx.mock
def test_backfill_terminal_failure_never_persists_provider_error(
    collection_backfill_env, session_factory
):
    """subtask 终态失败：payload 一律不落库（含 errorMessage 中的密钥）。"""
    seeded = _seed_backfill_run_in_new_session(session_factory)
    respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "data": {
                    "status": "failed",
                    "subTaskId": "sub-backfill-1",
                    "errorMessage": "Authorization: Bearer sk-provider-secret-123 余额不足",
                },
            },
        )
    )
    job_id = _claim_job(session_factory, seeded["run_id"])

    from app.geo_monitoring.services.collection_backfill import (
        execute_collection_backfill,
    )

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        observation = db.get(Observation, seeded["observation_id"])
        run = db.get(MonitorRun, seeded["run_id"])
        # 上游失败 payload 不写回本地：原失败事实保持不变，密钥无处落库
        assert attempt.error_message == "molizhishu batch poll limit exceeded"
        assert observation.invalid_reason == "molizhishu batch poll limit exceeded"
        assert "sk-provider-secret-123" not in str(run.result_json)
        assert "sk-provider-secret-123" not in str(attempt.provider_result_json or {})


def test_backfill_candidate_query_filters_by_attempt_id(db):
    """候选查询支持按 attempt_id 精确过滤（P2：避免每次全量重查）。"""
    from app.geo_monitoring.services.collection_backfill import (
        list_collection_backfill_candidates,
    )

    seeded = _seed_backfill_run(db)
    candidates = list_collection_backfill_candidates(
        db, seeded["run_id"], attempt_id=seeded["attempt_id"]
    )
    assert [row.attempt_id for row in candidates] == [seeded["attempt_id"]]
    other = list_collection_backfill_candidates(
        db, seeded["run_id"], attempt_id=seeded["attempt_id"] + 1
    )
    assert other == []


@respx.mock
def test_backfill_watermark_cleanup_bumps_source_generation_without_recomputing_events(
    collection_backfill_env, session_factory, monkeypatch
):
    """补录事实水位清理同事务递增 source_generation，且不直接重算 Event/Daily。"""
    from datetime import date

    from app.core.config import get_settings
    from app.geo_monitoring.models import (
        TrackedWork,
        WorkCitationDaily,
        WorkCitationEvent,
        WorkCitationProjectProjectionState,
        WorkCitationProjectionState,
    )

    seeded = _seed_backfill_run_in_new_session(session_factory)
    prompt_id = None
    with session_factory() as db:
        prompt_id = db.execute(select(Prompt.id).limit(1)).scalar_one()
        work = TrackedWork(
            project_id=seeded["project_id"],
            title="补录存量作品",
            source_url="https://example.com/backfill-existing",
            normalized_url="https://example.com/backfill-existing",
            url_match_version=1,
            url_match_hash="backfill-existing-hash",
            normalized_domain="example.com",
            source_name="example.com",
            source_type="other",
            link_status="unknown",
        )
        db.add(work)
        db.flush()
        # 既有完成投影 RunState 与项目级代数（模拟已完成过投影的项目）
        db.add(
            WorkCitationProjectionState(
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                status="completed",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.add(
            WorkCitationProjectProjectionState(
                project_id=seeded["project_id"],
                source_generation=7,
            )
        )
        # 已存在的投影读模型行：补录不得直接重算或触碰
        business_at = datetime(2026, 8, 1, 8, 0, 0)
        db.add(
            WorkCitationEvent(
                project_id=seeded["project_id"],
                work_id=work.id,
                observation_id=seeded["observation_id"],
                run_id=seeded["run_id"],
                prompt_id=prompt_id,
                platform_code="molizhishu_deepseek_web",
                business_at=business_at,
                stat_date=date(2026, 8, 1),
                source_collected_at=business_at,
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            )
        )
        db.add(
            WorkCitationDaily(
                project_id=seeded["project_id"],
                work_id=work.id,
                stat_date=date(2026, 8, 1),
                platform_code="molizhishu_deepseek_web",
                citation_count=1,
                matched_citation_count=1,
                daily_citing_prompt_count=1,
                first_cited_at=business_at,
                last_cited_at=business_at,
                projection_version=1,
                rebuilt_at=business_at,
            )
        )
        db.commit()

    _mock_completed_status_and_rich_result()
    job_id = _claim_job(session_factory, seeded["run_id"])

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        from app.geo_monitoring.services.collection_backfill import (
            execute_collection_backfill,
        )

        asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))
    finally:
        get_settings.cache_clear()

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        # stale→pending 链路保持：投影 stale、完整性 pending、分析重新排队
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert state.status == "stale"
        assert run.fact_integrity_status == "pending"
        assert run.analysis_status == "pending"
        # 事实水位清理同事务递增项目来源代数
        generation = db.execute(
            select(WorkCitationProjectProjectionState.source_generation).where(
                WorkCitationProjectProjectionState.project_id == seeded["project_id"]
            )
        ).scalar_one()
        assert generation == 8
        # 补录服务不得直接重算 Event/Daily：既有投影行必须原样保留
        events = list(db.execute(select(WorkCitationEvent)).scalars())
        assert len(events) == 1
        assert events[0].business_at == datetime(2026, 8, 1, 8, 0, 0)
        assert events[0].matched_citation_count == 1
        dailies = list(db.execute(select(WorkCitationDaily)).scalars())
        assert len(dailies) == 1
        assert dailies[0].citation_count == 1
        assert dailies[0].stat_date == date(2026, 8, 1)
