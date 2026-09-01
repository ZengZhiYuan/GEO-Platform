"""停止监测（stop-monitoring）接口与软删除级联测试。"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    ProviderBatch,
)
from app.geo_monitoring.observation_models import (
    CollectionAttempt,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS


def _enable_molizhishu_runtime(session_factory, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.geo_monitoring.services import collection as collection_service

    # monkeypatch 负责在测试结束后还原 MOLIZHISHU 环境变量，避免污染后续测试。
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "test-molizhishu-token")
    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )


def _seed_platforms(session_factory, disabled: set[str] | None = None) -> None:
    from app.geo_monitoring.models import AIPlatform

    disabled = disabled or set()
    with session_factory() as db:
        db.add_all(
            AIPlatform(enabled=platform["platform_code"] not in disabled, **platform)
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


def _seed_collecting_molizhishu_run(
    client,
    session_factory,
    project_id: int,
    monkeypatch,
    *,
    statuses: list[str],
    provider_task_ids: list[str | None],
) -> dict:
    """创建一个处于采集中的模力指数 run，并手动设置 Observation 状态与 Attempt provider taskId。

    注意：MOLIZHISHU_PROVIDER_BATCH_ENABLED 默认开启，run 创建会自动建 ProviderBatch
    并给每个 Observation 预创建 CollectionAttempt，因此测试中 batch 数量需动态计算、
    不可硬编码；Observation 与 Attempt 一一对应（同 id 升序）。
    """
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

    with session_factory() as db:
        observations = list(
            db.execute(
                select(Observation)
                .where(Observation.run_id == run["id"])
                .order_by(Observation.id)
            )
            .scalars()
            .all()
        )
        assert len(observations) == len(statuses)
        attempts = list(
            db.execute(
                select(CollectionAttempt)
                .join(
                    Observation,
                    Observation.id == CollectionAttempt.observation_id,
                )
                .where(Observation.run_id == run["id"])
                .order_by(CollectionAttempt.observation_id, CollectionAttempt.id)
            )
            .scalars()
            .all()
        )
        assert len(attempts) == len(statuses)
        now = datetime.now(timezone.utc)
        for observation, status, provider_task_id, attempt in zip(
            observations, statuses, provider_task_ids, attempts, strict=True
        ):
            observation.status = status
            if provider_task_id:
                attempt.provider_task_id = provider_task_id
                attempt.provider_subtask_id = f"sub-{observation.id}"
                attempt.provider_status = "running"
            if status == "success":
                observation.collected_at = now
                observation.is_valid = True
                observation.raw_text = "已采集回答"
                attempt.provider_status = "success"
            elif status in {"failed", "cancelled"}:
                observation.collected_at = now
        # 强制回到采集中进行停止监测测试
        stored = db.get(MonitorRun, run["id"])
        stored.status = "collecting"
        stored.collection_status = "running"
        db.commit()
    return run


def _count_batches(session_factory, run_id: int) -> int:
    with session_factory() as db:
        return (
            db.execute(
                select(ProviderBatch).where(
                    ProviderBatch.run_id == run_id,
                    ProviderBatch.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
            .__len__()
        )


def _attach_observation_facts(
    session_factory, *, run_id: int, observation_id: int
) -> int:
    """为指定 Observation 附加成功事实（含引用），返回 observation_id。"""
    from app.core.id_generator_runtime import next_segment_ids

    with session_factory() as db:
        observation = db.get(Observation, observation_id)
        observation.raw_text = "采集到的回答"
        observation.normalized_text = "采集到的回答"
        observation.model_name = "molizhishu:doubao"
        observation.status = "success"
        observation.is_valid = True
        observation.collected_at = datetime.now(timezone.utc)
        db.flush()
        db.add(
            ObservationCitation(
                id=next_segment_ids(1)[0],
                observation_id=observation.id,
                citation_no=1,
                title="引用标题",
                url="https://example.com/source",
                domain="example.com",
                normalized_url="https://example.com/source",
                normalized_domain="example.com",
            )
        )
        db.commit()
        return observation.id


def _patch_scheduler(monkeypatch) -> list[tuple[int, dict]]:
    """记录后台 stop 调度，避免测试中真正发起第三方 HTTP。"""
    from app.geo_monitoring.services import collection as collection_service

    scheduled: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        lambda run_id, targets: scheduled.append((run_id, dict(targets))) or True,
    )
    return scheduled


def test_stop_monitoring_soft_deletes_run_and_blocks_downstream(
    client, session_factory, project_id, monkeypatch
):
    scheduled = _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["success", "running"],
        provider_task_ids=[None, "provider-task-1"],
    )
    expected_batches = _count_batches(session_factory, run["id"])

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == run["id"]
    assert data["stopped"] is True
    assert data["soft_deleted"] is True
    assert data["provider_stop_scheduled"] is True
    assert data["provider_task_ids"] == ["provider-task-1"]
    assert data["affected_observation_count"] == 2
    assert data["affected_provider_batch_count"] == expected_batches

    with session_factory() as db:
        stored = db.get(MonitorRun, run["id"])
        assert stored.is_deleted is True
        assert stored.deleted_at is not None
        assert stored.status == "cancelled"
        assert stored.collection_status == "cancelled"
        assert stored.analysis_status == "skipped"
        assert stored.report_status == "skipped"

    # 后台调度只对唯一 taskId 调用一次
    assert len(scheduled) == 1
    assert scheduled[0][0] == run["id"]
    assert set(scheduled[0][1]) == {"provider-task-1"}


def test_stop_monitoring_soft_deletes_related_data_preserves_observation_facts(
    client, session_factory, project_id, monkeypatch
):
    """停止监测软删除 ProviderBatch 等关联数据，但保留 Observation 成功事实。

    Observation/CollectionAttempt/ObservationCitation 无 is_deleted 列，不参与级联
    软删除；run 软删除即停止门禁（事实矩阵在停止后原样保留，不再改写状态）。
    """
    _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["success"],
        provider_task_ids=["provider-task-done"],
    )
    with session_factory() as db:
        observation = db.execute(
            select(Observation).where(Observation.run_id == run["id"])
        ).scalar_one()
        observation_id = observation.id
    _attach_observation_facts(
        session_factory, run_id=run["id"], observation_id=observation_id
    )

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert response.json()["code"] == 0

    with session_factory() as db:
        observation = db.get(Observation, observation_id)
        # 已成功 Observation 保留 success 语义与事实数据，不做软删除/改写
        assert observation.status == "success"
        assert observation.raw_text == "采集到的回答"
        assert observation.is_valid is True
        assert observation.collected_at is not None

        batch = db.execute(
            select(ProviderBatch).where(ProviderBatch.run_id == run["id"])
        ).scalar_one()
        assert batch.is_deleted is True

        citation = db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == observation_id
            )
        ).scalar_one()
        assert citation.citation_no == 1
        assert citation.title == "引用标题"
        assert citation.url == "https://example.com/source"


def test_stop_monitoring_rejects_non_collecting_phase(
    client, session_factory, project_id, monkeypatch
):
    _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["running"],
        provider_task_ids=["provider-task-1"],
    )
    with session_factory() as db:
        stored = db.get(MonitorRun, run["id"])
        stored.status = "completed"
        stored.collection_status = "completed"
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40903


def test_stop_monitoring_rejects_non_molizhishu_and_does_not_call_provider_stop(
    client, session_factory, project_id, monkeypatch
):
    scheduled = _patch_scheduler(monkeypatch)
    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(
        session_factory,
        disabled={
            p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"
        },
    )
    run = client.post(
        "/api/geo-monitoring/runs",
        json={
            "project_id": project_id,
            "collection_source": "official",
            "platform_codes": ["qwen"],
        },
    ).json()["data"]

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40904
    assert scheduled == []  # 绝不调用第三方 stop


def test_stop_monitoring_dedupes_shared_provider_task_id_across_tasks_and_batches(
    client, session_factory, project_id, monkeypatch
):
    scheduled = _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["running", "running"],
        provider_task_ids=["shared-task-1", "shared-task-1"],
    )
    # 自动建出的 batch 也共享同一 provider_task_id，验证去重
    with session_factory() as db:
        batch = db.execute(
            select(ProviderBatch).where(ProviderBatch.run_id == run["id"])
        ).scalar_one()
        batch.provider_task_id = "shared-task-1"
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert response.json()["code"] == 0

    # 同一 taskId 只调度一次（dict 单 key）
    assert len(scheduled) == 1
    assert scheduled[0][0] == run["id"]
    assert set(scheduled[0][1]) == {"shared-task-1"}


def test_stop_monitoring_collects_provider_task_id_from_batch(
    client, session_factory, project_id, monkeypatch
):
    """任务没有 provider_task_id 时，仅靠 ProviderBatch.provider_task_id 也能收集到 stop 目标。"""
    scheduled = _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["running"],
        provider_task_ids=[None],
    )
    with session_factory() as db:
        batch = db.execute(
            select(ProviderBatch).where(ProviderBatch.run_id == run["id"])
        ).scalar_one()
        batch.provider_task_id = "batch-only-task-1"
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert response.json()["code"] == 0

    assert len(scheduled) == 1
    assert set(scheduled[0][1]) == {"batch-only-task-1"}


def test_provider_batch_write_blocked_after_stop_monitoring(
    client, session_factory, project_id, monkeypatch
):
    """停止监测后，worker / 轮询即使再次拿到结果调用 persist_observation_success /
    persist_observation_failure，也不得在已软删除 run 下改写 Observation。

    Observation/CollectionAttempt 无 is_deleted 列，停止后状态保持 running 不变；
    以 run 软删除为唯一停止门禁，persist_* 写入路径必须再次校验 run 未软删除
    （核心 P0：停止后不得再落盘任何新写入 / 新建活跃事实）。"""
    from app.geo_monitoring.adapters.base import PlatformAnswer
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.collection import (
        ObservationSnapshot,
        normalize_collection_error,
        persist_observation_failure,
        persist_observation_success,
    )

    _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["running"],
        provider_task_ids=["done-task-1"],
    )
    with session_factory() as db:
        observation = db.execute(
            select(Observation).where(Observation.run_id == run["id"])
        ).scalar_one()
        attempt = db.execute(
            select(CollectionAttempt).where(
                CollectionAttempt.observation_id == observation.id
            )
        ).scalar_one()
        run_row = db.get(MonitorRun, run["id"])
        snapshot = ObservationSnapshot(
            observation_id=observation.id,
            run_id=run["id"],
            prompt_id=observation.prompt_id,
            platform_code=observation.platform_code,
            prompt_text="问题 1",
            model_name="molizhishu:doubao",
            project_id=run_row.project_id,
            collection_source="molizhishu",
            provider_mode="search",
            provider_screenshot=0,
            region_code=None,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            request_id=f"observation-{observation.id}",
            reclaim=False,
            attempt_id=attempt.id,
        )
        observation_id = observation.id
        attempt_id = attempt.id

    # 停止监测：软删除 run + batch；Observation 保持 running
    stop_response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert stop_response.json()["code"] == 0

    platform_answer = PlatformAnswer(
        text="worker / callback 再次回写的答案",
        citations=[],
        model="molizhishu:doubao",
        usage={},
        latency_ms=10,
        provider_request_id="done-sub-1",
        raw_response=None,
    )
    # 模拟 worker 恢复后成功回写：必须被 run 软删除守卫拦截
    with session_factory() as db:
        persist_observation_success(snapshot, platform_answer)
        db.commit()
    with session_factory() as db:
        observation = db.get(Observation, observation_id)
        assert observation.status == "running"  # 未被改写成 success
        assert observation.raw_text is None  # 不得落盘答案
        attempt = db.get(CollectionAttempt, attempt_id)
        assert attempt.provider_status == "running"  # 不得改写 Attempt
        assert attempt.finished_at is None

    # 失败回写同样被拦截
    with session_factory() as db:
        persist_observation_failure(
            snapshot, normalize_collection_error(Exception("late failure"))
        )
        db.commit()
    with session_factory() as db:
        observation = db.get(Observation, observation_id)
        assert observation.status == "running"  # 未被改写成 failed
        assert observation.invalid_reason is None


def test_refresh_run_compensates_provider_stop_when_soft_deleted(
    session_factory, monkeypatch
):
    """submit 已拿到 provider_task_id 但尚未提交时 run 被 stop-monitoring 软删除：
    worker 重新校验 run 应返回 None，并用内存中的 taskId 调度一次 provider stop 兜底，
    避免第三方任务无人停止 / 继续计费。"""
    from app.geo_monitoring.services import collection as collection_service

    scheduled: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        lambda run_id, targets: scheduled.append((run_id, dict(targets))) or True,
    )

    run_id, batch_id = _seed_run_with_submitted_batch(
        session_factory, provider_task_id="tz-comp-1"
    )

    # run 仍活跃：返回 run，不补偿
    with session_factory() as db:
        batch = db.get(ProviderBatch, batch_id)
        result = collection_service._refresh_run_or_compensate_provider_stop(db, batch)
    assert result is not None
    assert scheduled == []

    # 模拟 stop-monitoring 软删除 run（provider_task_id 此前未提交，stop 收集不到）
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.is_deleted = True
        run.deleted_at = datetime.now(timezone.utc)
        db.commit()

    # 重新校验：返回 None 并用内存 taskId 补偿调度 stop
    with session_factory() as db:
        batch = db.get(ProviderBatch, batch_id)
        result = collection_service._refresh_run_or_compensate_provider_stop(db, batch)
    assert result is None
    assert scheduled == [(run_id, {"tz-comp-1": []})]


def _seed_run_with_submitted_batch(
    session_factory, *, provider_task_id: str
) -> tuple[int, int]:
    """构造采集中 molizhishu run + 一个已提交（含 provider_task_id）的 ProviderBatch。"""
    from app.geo_monitoring.models import Prompt, PromptSet

    with session_factory() as db:
        project = MonitorProject(project_name="compensate-stop", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="comp",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="q1",
            content_hash="0" * 64,
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-COMP-STOP",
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
            expected_query_count=1,
            total_tasks=1,
        )
        db.add(run)
        db.flush()
        batch = ProviderBatch(
            run_id=run.id,
            provider_name="molizhishu",
            provider_task_id=provider_task_id,
            batch_no=1,
            status="submitted",
            total_items=1,
            completed_items=0,
            failed_items=0,
        )
        db.add(batch)
        db.commit()
        return run.id, batch.id


def test_soft_deleted_run_is_not_enqueued_for_analysis(session_factory, monkeypatch):
    """stop-monitoring 后 run 软删除，maybe_enqueue_run_analysis 必须返回 False。"""
    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    scheduled_analysis: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda run_id: scheduled_analysis.append(run_id),
    )

    run_id = _seed_soft_deleted_terminal_run(session_factory)

    with session_factory() as db:
        enqueued = maybe_enqueue_run_analysis(run_id, db=db)

    assert enqueued is False
    assert scheduled_analysis == []


def test_late_callback_does_not_recover_stopped_run(
    client, session_factory, project_id, monkeypatch
):
    """已停止 run 收到第三方回调时，不得恢复 Observation、不得写答案、不得入队分析。"""
    from app.geo_monitoring.services import collection as collection_service

    scheduled_analysis: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda run_id: scheduled_analysis.append(run_id),
    )

    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["running"],
        provider_task_ids=["cb-task-1"],
    )
    # 仅软删除 run（模拟停止监测后 late callback 命中 run 软删除守卫）
    with session_factory() as db:
        stored = db.get(MonitorRun, run["id"])
        stored.is_deleted = True
        stored.deleted_at = datetime.now(timezone.utc)
        stored.status = "cancelled"
        stored.collection_status = "cancelled"
        stored.analysis_status = "skipped"
        stored.report_status = "skipped"
        attempt = db.execute(
            select(CollectionAttempt)
            .join(Observation, Observation.id == CollectionAttempt.observation_id)
            .where(Observation.run_id == run["id"])
        ).scalar_one()
        provider_task_id = attempt.provider_task_id
        subtask_id = attempt.provider_subtask_id
        observation_id = attempt.observation_id
        db.commit()

    payload = {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "taskId": provider_task_id,
            "subTaskId": subtask_id,
            "status": "assigned",
            "answerContent": "",
        },
    }
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(db, payload)
        db.commit()

    assert result.outcome == "ignored"
    with session_factory() as db:
        run_row = db.get(MonitorRun, run["id"])
        assert run_row.is_deleted is True
        assert run_row.status == "cancelled"
        assert run_row.analysis_status == "skipped"
        observation = db.get(Observation, observation_id)
        # Observation 未被回调恢复或改写（含 raw_text 等业务字段）
        assert observation.status == "running"
        assert observation.raw_text is None
        assert observation.invalid_reason is None

    assert scheduled_analysis == []


def test_claim_skips_observation_when_run_soft_deleted(
    client, session_factory, project_id, monkeypatch
):
    """worker 认领 Observation 前必须跳过已软删除 run 下的观察。"""
    from app.geo_monitoring.services import collection as collection_service

    _active_prompt_setup(client, project_id, prompt_count=1)
    _seed_platforms(
        session_factory,
        disabled={
            p["platform_code"] for p in DEFAULT_PLATFORMS if p["platform_code"] != "qwen"
        },
    )
    run = client.post(
        "/api/geo-monitoring/runs",
        json={
            "project_id": project_id,
            "collection_source": "official",
            "platform_codes": ["qwen"],
        },
    ).json()["data"]

    with session_factory() as db:
        observation = db.execute(
            select(Observation).where(Observation.run_id == run["id"])
        ).scalar_one()
        observation_id = observation.id
        stored = db.get(MonitorRun, run["id"])
        stored.is_deleted = True
        stored.deleted_at = datetime.now(timezone.utc)
        db.commit()

    snapshot = collection_service.claim_observation(observation_id)

    assert snapshot is None


# ---------------------------------------------------------------------------
# 辅助：直接构造已软删除终态 run，供分析入队阻断回归测试使用
# ---------------------------------------------------------------------------


def _seed_soft_deleted_terminal_run(session_factory) -> int:
    from app.geo_monitoring.models import AIPlatform, Prompt, PromptSet
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
    )
    from tests.geo_monitoring.observation_factories import (
        ensure_fact_tables,
        init_segment_ids,
    )

    with session_factory() as db:
        ensure_fact_tables(db)
        init_segment_ids(session_factory)
        project = MonitorProject(project_name="stop-monitoring-block", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="block",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="q1",
            content_hash="0" * 64,
        )
        db.add(prompt)
        db.flush()
        platform = AIPlatform(**DEFAULT_PLATFORMS[0], enabled=True)
        db.add(platform)
        db.flush()
        run = MonitorRun(
            run_no="RUN-STOP-BLOCK",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="cancelled",
            collection_status="cancelled",
            analysis_status="skipped",
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            expected_query_count=1,
            total_tasks=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="pending",
            is_deleted=True,
            deleted_at=datetime.now(timezone.utc),
        )
        db.add(run)
        db.flush()
        from app.core.id_generator_runtime import next_segment_ids

        db.add(
            Observation(
                id=next_segment_ids(1)[0],
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=DEFAULT_PLATFORMS[0]["platform_code"],
                status="cancelled",
                is_valid=False,
                contains_brand=False,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.commit()
        return run.id


def test_stop_monitoring_collects_observation_attempt_provider_task_ids(
    client, session_factory, project_id, monkeypatch
):
    """停止监测应从 Observation Attempt / ProviderBatch 收集 provider taskId。"""
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.models import Prompt, PromptSet
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        CollectionAttempt,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    scheduled = _patch_scheduler(monkeypatch)
    _enable_molizhishu_runtime(session_factory, monkeypatch)
    _seed_platforms(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        init_segment_ids(session_factory)
        project = db.get(MonitorProject, project_id)
        project.default_platform_codes = ["molizhishu_doubao_web"]
        prompt_set = PromptSet(
            project_id=project_id,
            set_name="ObsStop",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="停止观测",
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-OBS-STOP",
            project_id=project_id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="collecting",
            collection_status="running",
            collection_source="molizhishu",
            platform_codes=["molizhishu_doubao_web"],
            expected_query_count=1,
            total_tasks=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="pending",
        )
        db.add(run)
        db.flush()
        obs_id, attempt_id = next_segment_ids(2)
        observation = Observation(
            id=obs_id,
            project_id=project_id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            status="running",
            is_valid=False,
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        batch = ProviderBatch(
            run_id=run.id,
            provider_name="molizhishu",
            batch_no=1,
            status="processing",
            total_items=1,
            provider_task_id="task-obs-stop-1",
        )
        db.add(batch)
        db.flush()
        db.add(
            CollectionAttempt(
                id=attempt_id,
                observation_id=observation.id,
                attempt_no=1,
                provider_batch_id=batch.id,
                provider_mode="search",
                provider_task_id="task-obs-stop-1",
                provider_subtask_id="sub-obs-stop-1",
                provider_status="running",
            )
        )
        db.commit()
        run_id = run.id
        observation_id = observation.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/stop-monitoring")
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["stopped"] is True
    assert body["soft_deleted"] is True
    assert "task-obs-stop-1" in body["provider_task_ids"]
    assert scheduled
    assert "task-obs-stop-1" in scheduled[0][1]

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.is_deleted is True
        observation = db.get(Observation, observation_id)
        assert observation is not None
        # soft-deleted run 下 late callback / poll 不得再写 Observation
        from app.geo_monitoring.services import collection as collection_service

        result = collection_service.handle_molizhishu_callback(
            db,
            {
                "taskId": "task-obs-stop-1",
                "subTaskId": "sub-obs-stop-1",
                "status": "completed",
                "answerContent": "晚到结果",
                "citationList": [],
                "referenceList": [],
            },
        )
        assert result.outcome == "ignored"
        db.refresh(observation)
        assert observation.status == "running"
        assert observation.raw_text is None
