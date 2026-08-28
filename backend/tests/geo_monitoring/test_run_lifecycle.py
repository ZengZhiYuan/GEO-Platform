"""运行聚合、取消、重试与采集查询 API 生命周期测试。"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS


def _enable_molizhishu_runtime(session_factory, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.geo_monitoring.services import collection as collection_service

    # monkeypatch 负责在测试结束后还原 MOLIZHISHU 环境变量，避免污染后续测试。
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "test-molizhishu-token")
    get_settings.cache_clear()
    runtime_settings = get_settings()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=runtime_settings,
        )
    )


def _seed_platforms(session_factory, disabled: set[str] | None = None) -> None:
    disabled = disabled or set()
    with session_factory() as db:
        db.add_all(
            AIPlatform(
                **platform,
                enabled=platform["platform_code"] not in disabled,
            )
            for platform in DEFAULT_PLATFORMS
        )
        db.commit()


def _active_prompt_setup(client, project_id: int, prompt_count: int = 2) -> dict:
    """通过 monitor-setup 直接建立 active PromptSet（Prompt 写 API 已删除）。"""
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
            "ai_questions": [
                {
                    "prompt_code": f"prompt_{index + 1}",
                    "prompt_text": f"监测问题 {index + 1}",
                }
                for index in range(prompt_count)
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{active_id}/prompts",
        params={"page": 1, "page_size": 500},
    ).json()["data"]
    prompt_ids = [item["id"] for item in listed["items"]]
    prompt_set = dict(saved["data"])
    prompt_set["id"] = active_id
    return {"prompt_set": prompt_set, "prompt_ids": prompt_ids}


def _create_run(client, project_id: int, *, platform_codes: list[str] | None = None) -> dict:
    payload: dict = {"project_id": project_id, "collection_source": "official"}
    if platform_codes is not None:
        payload["platform_codes"] = platform_codes
    return client.post("/api/geo-monitoring/runs", json=payload).json()["data"]


def _set_observation_statuses(
    session_factory, run_id: int, statuses: list[str]
) -> list[int]:
    """按 Observation 矩阵行序写入采集状态（fact run 聚合口径）。"""
    from app.geo_monitoring.observation_models import Observation

    with session_factory() as db:
        observations = list(
            db.execute(
                select(Observation)
                .where(Observation.run_id == run_id)
                .order_by(Observation.id.asc())
            )
            .scalars()
            .all()
        )
        assert len(observations) == len(statuses)
        now = datetime.now(timezone.utc)
        for observation, status in zip(observations, statuses, strict=True):
            observation.status = status
            if status == "success":
                observation.is_valid = True
                observation.raw_text = "有效回答"
                observation.collected_at = now
            elif status in {"failed", "cancelled"}:
                observation.invalid_reason = f"{status} observation"
                if status == "failed":
                    observation.collected_at = now
        db.commit()
        return [observation.id for observation in observations]


def test_create_run_auto_enqueues_and_enters_collecting(
    client, session_factory, project_id
):
    from sqlalchemy import func

    from app.geo_monitoring.observation_models import Observation

    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})

    run = _create_run(client, project_id, platform_codes=["qwen"])
    with session_factory() as db:
        obs_count = db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(Observation.run_id == run["id"])
        )
        obs_status = db.scalar(
            select(Observation.status).where(Observation.run_id == run["id"])
        )

    assert run["status"] == "collecting"
    assert run["collection_status"] == "running"
    assert run["started_at"] is not None
    assert obs_count == 1
    assert obs_status == "pending"


def test_aggregate_run_completed_when_all_tasks_succeed(client, session_factory, project_id):
    _active_prompt_setup(client, project_id, prompt_count=2)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success", "success"])

    detail = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]
    listed = client.get(
        "/api/geo-monitoring/runs",
        params={"project_id": project_id},
    ).json()["data"]

    assert detail["status"] == "completed"
    assert detail["collection_status"] == "completed"
    assert detail["succeeded_tasks"] == 2
    assert detail["failed_tasks"] == 0
    assert detail["cancelled_tasks"] == 0
    assert detail["progress_rate"] == "1.0000"
    assert detail["finished_at"] is not None
    assert listed["items"][0]["succeeded_tasks"] == 2


def test_aggregate_run_partial_success_when_mixed_outcomes(
    client, session_factory, project_id
):
    _active_prompt_setup(client, project_id, prompt_count=2)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success", "failed"])

    detail = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]

    assert detail["status"] == "partial_success"
    assert detail["collection_status"] == "partial_success"
    assert detail["succeeded_tasks"] == 1
    assert detail["failed_tasks"] == 1
    assert detail["error_summary"] is not None


def test_aggregate_run_failed_when_all_tasks_failed(client, session_factory, project_id):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["failed"])

    detail = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]

    assert detail["status"] == "failed"
    assert detail["collection_status"] == "failed"
    assert detail["succeeded_tasks"] == 0
    assert detail["failed_tasks"] == 1


def test_terminal_run_status_does_not_regress(client, session_factory, project_id, db):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    from app.geo_monitoring.observation_models import Observation

    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success"])
    first = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]
    assert first["status"] == "completed"

    observation = db.execute(
        select(Observation).where(Observation.run_id == run["id"])
    ).scalar_one()
    observation.status = "failed"
    db.commit()

    second = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]
    assert second["status"] == "completed"


def test_cancel_run_cancels_incomplete_tasks(client, session_factory, project_id):
    from app.geo_monitoring.observation_models import Observation

    _active_prompt_setup(client, project_id, prompt_count=2)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success", "pending"])

    cancelled = client.post(
        f"/api/geo-monitoring/runs/{run['id']}/cancel"
    ).json()["data"]
    with session_factory() as db:
        statuses = set(
            db.scalars(
                select(Observation.status).where(Observation.run_id == run["id"])
            ).all()
        )

    # fact run：cancel 只置 Run 终态，不取消 Observation 行
    assert cancelled["status"] == "cancelled"
    assert cancelled["collection_status"] == "cancelled"
    assert cancelled["cancelled_tasks"] == 0
    assert cancelled["succeeded_tasks"] == 1
    assert statuses == {"success", "pending"}


def test_cancel_run_is_idempotent(client, session_factory, project_id):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])

    first = client.post(f"/api/geo-monitoring/runs/{run['id']}/cancel").json()
    second = client.post(f"/api/geo-monitoring/runs/{run['id']}/cancel").json()

    assert first["code"] == 0
    assert second["code"] == 0
    assert first["data"]["status"] == "cancelled"
    assert second["data"]["status"] == "cancelled"


def test_retry_failed_is_idempotent_when_no_failed_tasks(
    client, session_factory, project_id
):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success"])
    client.get(f"/api/geo-monitoring/runs/{run['id']}")

    first = client.post(
        f"/api/geo-monitoring/runs/{run['id']}/retry-failed"
    ).json()["data"]
    second = client.post(
        f"/api/geo-monitoring/runs/{run['id']}/retry-failed"
    ).json()["data"]

    assert first["retried_count"] == 0
    assert second["retried_count"] == 0


def test_retry_failed_rejects_cancelled_run(client, session_factory, project_id):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    client.post(f"/api/geo-monitoring/runs/{run['id']}/cancel")

    response = client.post(
        f"/api/geo-monitoring/runs/{run['id']}/retry-failed"
    ).json()

    assert response["code"] == 40040


def test_list_runs_filters_by_status_and_created_range(
    client, session_factory, project_id, db
):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    _set_observation_statuses(session_factory, run["id"], ["success"])
    client.get(f"/api/geo-monitoring/runs/{run['id']}")

    now = datetime.now(timezone.utc)
    with session_factory() as session:
        stored = session.get(MonitorRun, run["id"])
        stored.created_at = now - timedelta(days=2)
        session.commit()

    in_range = client.get(
        "/api/geo-monitoring/runs",
        params={
            "project_id": project_id,
            "status": "completed",
            "created_after": (now - timedelta(days=3)).isoformat(),
            "created_before": (now - timedelta(days=1)).isoformat(),
        },
    ).json()["data"]
    out_of_range = client.get(
        "/api/geo-monitoring/runs",
        params={
            "project_id": project_id,
            "created_after": now.isoformat(),
        },
    ).json()["data"]

    assert in_range["total"] == 1
    assert in_range["items"][0]["id"] == run["id"]
    assert out_of_range["total"] == 0


def _seed_molizhishu_run_with_observations(
    client,
    session_factory,
    project_id: int,
    monkeypatch,
    *,
    statuses: list[str],
) -> dict:
    from app.geo_monitoring.models import MonitorProject

    _enable_molizhishu_runtime(session_factory, monkeypatch)
    _active_prompt_setup(client, project_id, prompt_count=len(statuses))
    _seed_platforms(session_factory)
    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        project.default_platform_codes = ["molizhishu_doubao_web"]
        db.commit()

    run = client.post(
        "/api/geo-monitoring/runs",
        json={
            "project_id": project_id,
            "collection_source": "molizhishu",
            "platform_codes": ["molizhishu_doubao_web"],
        },
    ).json()["data"]
    _set_observation_statuses(session_factory, run["id"], statuses)
    return run


def test_cancel_molizhishu_fact_run_does_not_schedule_provider_stop(
    client, session_factory, project_id, monkeypatch
):
    """fact run 无 CollectionAttempt 行：cancel 的 provider-stop 目标收集为空，
    不调度第三方 stop；cancelled_tasks 为 0（cancel 不取消 Observation）。"""
    from app.geo_monitoring.services import collection as collection_service

    run = _seed_molizhishu_run_with_observations(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["success", "running"],
    )

    scheduled: list[tuple[int, dict[str, list[str | None]]]] = []

    def _record_schedule(run_id: int, targets: dict[str, list[str | None]]) -> bool:
        scheduled.append((run_id, dict(targets)))
        return True

    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        _record_schedule,
    )

    cancelled = client.post(
        f"/api/geo-monitoring/runs/{run['id']}/cancel"
    ).json()["data"]

    assert scheduled == []
    assert cancelled["status"] == "cancelled"
    assert cancelled["succeeded_tasks"] == 1
    assert cancelled["cancelled_tasks"] == 0


def test_cancel_molizhishu_fact_run_preserves_successful_observations(
    client, session_factory, project_id, monkeypatch
):
    from app.geo_monitoring.observation_models import Observation
    from app.geo_monitoring.services import collection as collection_service

    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        lambda run_id, targets: False,
    )
    run = _seed_molizhishu_run_with_observations(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["success", "pending"],
    )

    client.post(f"/api/geo-monitoring/runs/{run['id']}/cancel")
    with session_factory() as db:
        statuses = set(
            db.scalars(
                select(Observation.status).where(Observation.run_id == run["id"])
            ).all()
        )
    assert statuses == {"success", "pending"}


def _seed_molizhishu_run_graph(db, *, task_specs: list[tuple[str, str | None, str | None]]) -> int:
    """task_specs: (observation_status, provider_task_id, provider_subtask_id)。

    新 schema：每个 spec 生成一条 Observation + 一个 CollectionAttempt；
    queued 状态在 Observation 中不存在，调用方一律按 running 传入。
    """
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CollectionAttempt,
        Observation,
    )

    project = MonitorProject(project_name="molizhishu-stop", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="stop",
        version_no="v1",
        status="active",
        prompt_count=len(task_specs),
    )
    db.add(prompt_set)
    db.flush()
    prompt_ids: list[int] = []
    for index, _ in enumerate(task_specs):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"q{index}",
            content_hash=f"{index:064d}",
        )
        db.add(prompt)
        db.flush()
        prompt_ids.append(prompt.id)
    run = MonitorRun(
        run_no="RUN-STOP-TEST",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
        expected_query_count=len(task_specs),
        total_tasks=len(task_specs),
    )
    db.add(run)
    db.flush()
    ids = next_segment_ids(len(task_specs) * 2)
    for index, (status, provider_task_id, provider_subtask_id) in enumerate(task_specs):
        observation = Observation(
            id=ids[index * 2],
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt_ids[index],
            platform_code="molizhishu_doubao_web",
            status=status,
            is_valid=False,
            contains_brand=False,
        )
        db.add(observation)
        db.flush()
        db.add(
            CollectionAttempt(
                id=ids[index * 2 + 1],
                observation_id=observation.id,
                attempt_no=1,
                provider_mode="search",
                provider_task_id=provider_task_id,
                provider_subtask_id=provider_subtask_id,
                provider_platform_code="molizhishu_doubao_web",
                provider_status="running",
            )
        )
    db.commit()
    return run.id


def test_collect_molizhishu_provider_stop_targets_filters_dedupes_and_skips_blank(
    db,
):
    from app.geo_monitoring.services import collection as collection_service

    run_id = _seed_molizhishu_run_graph(
        db,
        task_specs=[
            ("success", "task-done", "sub-done"),
            ("failed", "task-failed", "sub-failed"),
            ("cancelled", "task-cancelled", "sub-cancelled"),
            ("running", "task-shared", "sub-a"),
            ("running", "task-shared", "sub-b"),
            ("running", "  ", "sub-blank"),
            ("pending", "task-pending", "sub-pending"),
        ],
    )

    targets = collection_service.collect_molizhishu_run_stop_targets(db, run_id)

    assert set(targets) == {"task-shared", "task-pending"}
    assert set(targets["task-shared"]) == {"sub-a", "sub-b"}
    assert targets["task-pending"] == ["sub-pending"]


def test_stop_molizhishu_provider_tasks_continues_after_adapter_error(
    session_factory, tmp_path, monkeypatch
):
    import asyncio

    from app.core.config import Settings
    from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
    from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter
    from app.geo_monitoring.adapters.registry import AdapterRegistry
    from app.geo_monitoring.services import collection as collection_service
    from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_BASE_URL="https://molizhishu.test",
        MOLIZHISHU_API_TOKEN="token",
    )
    registry = AdapterRegistry()
    platform_code = next(iter(MOLIZHISHU_PLATFORM_MAPPINGS))
    mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
    registry.register(
        MolizhishuAdapter(
            code=platform_code,
            molizhishu_platform=mapping["molizhishu_platform"],
            default_mode=mapping["default_mode"],
            base_url="https://molizhishu.test",
            timeout_seconds=0.2,
            raw_response_enabled=False,
        )
    )
    key_pool = CredentialKeyPool(None)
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

    stop_calls: list[str] = []

    async def fake_stop_task(self, task_id, *, credential):
        stop_calls.append(task_id)
        if task_id == "task-bad":
            raise AdapterError("stop failed", category=ErrorCategory.INVALID_REQUEST)

    monkeypatch.setattr(MolizhishuAdapter, "stop_task", fake_stop_task)
    try:
        stopped = asyncio.run(
            collection_service._stop_molizhishu_provider_tasks_async(
                99,
                {
                    "task-bad": ["sub-bad"],
                    "task-good": ["sub-good"],
                },
            )
        )
    finally:
        collection_service.reset_runtime()

    assert set(stop_calls) == {"task-bad", "task-good"}
    assert stopped == 1


@pytest.mark.skip(
    reason="obsolete legacy Answer/QueryTask seed after Task 16 cutover; live contracts covered by "
    "test_collection_contract tests (test_answer_id_round_trips_as_json_integer / "
    "test_answers_list_by_run_hides_running_and_invalid / test_answers_explicit_unready_run_rejected)"
)
def test_run_answers_and_answer_detail(client, session_factory, project_id, db):
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"})
    run = _create_run(client, project_id, platform_codes=["qwen"])
    task_ids = _set_observation_statuses(session_factory, run["id"], ["success"])

    with session_factory() as session:
        task = session.get(QueryTask, task_ids[0])
        answer = Answer(
            task_id=task.id,
            platform_code=task.platform_code,
            prompt_id=task.prompt_id,
            raw_text="  有效回答  ",
            normalized_text="有效回答",
        )
        session.add(answer)
        session.flush()
        session.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=1,
                title="引用来源",
                url="https://example.com/source",
                domain="example.com",
                source_type="web",
                quoted_text="片段",
            )
        )
        session.commit()

    listed = client.get(
        f"/api/geo-monitoring/runs/{run['id']}/answers"
    ).json()["data"]
    detail = client.get(
        f"/api/geo-monitoring/answers/{listed['items'][0]['id']}"
    ).json()["data"]

    assert listed["total"] == 1
    listed_citations = listed["items"][0]["citations"]
    assert len(listed_citations) == 1
    assert listed_citations[0]["url"] == "https://example.com/source"
    assert listed_citations[0]["domain"] == "example.com"
    assert detail["normalized_text"] == "有效回答"
    assert [c["url"] for c in detail["citations"]] == ["https://example.com/source"]
    assert detail["brand_results"] == []

# ---------------------------------------------------------------------------
# Task 5：Run 聚合按 fact_schema_version 选择 Observation（legacy QueryTask 已删除）
# ---------------------------------------------------------------------------


def test_refresh_run_aggregation_uses_observations_for_current_schema(
    session_factory, tmp_path, monkeypatch
):
    from app.core.config import get_settings
    from app.core.id_generator_runtime import (
        initialize_id_generator,
        next_segment_id,
        shutdown_id_generator,
    )
    from app.core.timezone import now_store
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service
    from app.geo_monitoring.services import runs as run_service
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(session_factory=session_factory)
    )
    try:
        with session_factory() as db:
            ensure_fact_tables(db)
            shutdown_id_generator()
            initialize_id_generator(session_factory, namespace=12)

            project = MonitorProject(project_name="聚合Observation", status="active")
            db.add(project)
            db.flush()
            prompt_set = PromptSet(
                project_id=project.id,
                set_name="agg",
                version_no="v1",
                status="active",
            )
            db.add(prompt_set)
            db.flush()
            prompts = []
            for index in range(2):
                prompt = Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=f"a{index}",
                    prompt_text=f"问题{index}",
                    enabled=True,
                    sort_order=index,
                )
                db.add(prompt)
                prompts.append(prompt)
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义千问",
                    model_name="qwen-test",
                    enabled=True,
                )
            )
            db.flush()
            run = MonitorRun(
                run_no="RUN-OBS-AGG",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                platform_codes=["qwen"],
                total_tasks=2,
                expected_query_count=2,
                status="collecting",
                collection_status="running",
                collection_source="official",
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="pending",
            )
            db.add(run)
            db.flush()
            now = now_store()
            for prompt, status, is_valid in (
                (prompts[0], "success", True),
                (prompts[1], "failed", False),
            ):
                db.add(
                    Observation(
                        id=next_segment_id(),
                        project_id=project.id,
                        run_id=run.id,
                        prompt_id=prompt.id,
                        platform_code="qwen",
                        status=status,
                        is_valid=is_valid,
                        contains_brand=False,
                        raw_text="ok" if is_valid else None,
                        collected_at=now if status == "success" else None,
                    )
                )
            db.commit()
            run_id = run.id

        with session_factory() as db:
            run = db.get(MonitorRun, run_id)
            run_service.refresh_run_aggregation(db, run)
            db.commit()
            db.refresh(run)
            assert run.status == "partial_success"
            assert run.collection_status == "partial_success"
            assert run.succeeded_tasks == 1
            assert run.failed_tasks == 1
            assert run.completed_at is not None
            assert run.finished_at is not None
            # 采集终态不依赖完整性门禁（Task 9）
            assert run.fact_integrity_status == "pending"
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()
        get_settings.cache_clear()


def test_publish_integrity_does_not_rewrite_completed_at_or_stage_status(
    session_factory,
):
    """完整性失败只写 integrity 字段，不得改写采集终态或 completed_at。"""
    from datetime import datetime, timezone

    from app.core.id_generator_runtime import (
        initialize_id_generator,
        next_segment_id,
        shutdown_id_generator,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services.fact_integrity import (
        publish_run_after_integrity_check,
        validate_run_fact_integrity,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    initialize_id_generator(session_factory, namespace=12)
    try:
        with session_factory() as db:
            ensure_fact_tables(db)
            project = MonitorProject(project_name="生命周期完整性", status="active")
            db.add(project)
            db.flush()
            prompt_set = PromptSet(
                project_id=project.id,
                set_name="lc-integrity",
                version_no="v1",
                status="active",
                prompt_count=1,
            )
            db.add(prompt_set)
            db.flush()
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="lc_i1",
                prompt_text="问题",
                enabled=True,
                sort_order=0,
            )
            db.add(prompt)
            db.flush()
            completed_at = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)
            run = MonitorRun(
                run_no="RUN-LC-INTEGRITY",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                platform_codes=["qwen"],
                total_tasks=2,
                expected_query_count=2,
                status="partial_success",
                collection_status="partial_success",
                analysis_status="completed",
                collection_source="official",
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="pending",
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            # 故意少一条 Observation → EXPECTED_OBSERVATION_COUNT_MISMATCH
            db.add(
                Observation(
                    id=next_segment_id(),
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code="qwen",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                )
            )
            db.commit()
            run_id = run.id
            original_completed = run.completed_at

            report = validate_run_fact_integrity(db, run_id)
            publish_run_after_integrity_check(db, run_id)
            db.refresh(run)
            assert report.issue_counts.get("EXPECTED_OBSERVATION_COUNT_MISMATCH", 0) > 0
            assert run.fact_integrity_status == "failed"
            assert run.status == "partial_success"
            assert run.analysis_status == "completed"
            assert run.completed_at.replace(tzinfo=None) == original_completed.replace(
                tzinfo=None
            )
    finally:
        shutdown_id_generator()
