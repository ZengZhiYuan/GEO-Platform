"""停止监测（stop-monitoring）接口与软删除级联测试。"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.geo_monitoring.models import (
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerReasoning,
    MonitorProject,
    MonitorRun,
    ProviderBatch,
    QueryTask,
)
from app.geo_monitoring.services import runs as run_service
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
    prompt_set = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": "停止监测", "version_no": "v1"},
    ).json()["data"]
    prompt_ids = []
    for index in range(prompt_count):
        prompt = client.post(
            f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
            json={
                "prompt_code": f"sm_{index + 1}",
                "prompt_text": f"问题 {index + 1}",
                "sort_order": index,
            },
        ).json()["data"]
        prompt_ids.append(prompt["id"])
    activated = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/activate"
    ).json()["data"]
    return {"prompt_set": activated, "prompt_ids": prompt_ids}


def _seed_collecting_molizhishu_run(
    client,
    session_factory,
    project_id: int,
    monkeypatch,
    *,
    statuses: list[str],
    provider_task_ids: list[str | None],
) -> dict:
    """创建一个处于采集中的模力指数 run，并手动设置任务状态与 provider taskId。

    注意：MOLIZHISHU_PROVIDER_BATCH_ENABLED 默认开启，run 创建会自动建 ProviderBatch
    并给任务写 provider_batch_id，因此测试中 batch 数量需动态计算、不可硬编码。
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
        tasks = list(
            db.execute(
                select(QueryTask)
                .where(QueryTask.run_id == run["id"], QueryTask.is_deleted.is_(False))
                .order_by(QueryTask.id)
            )
            .scalars()
            .all()
        )
        assert len(tasks) == len(statuses)
        now = datetime.now(timezone.utc)
        for task, status, provider_task_id in zip(
            tasks, statuses, provider_task_ids, strict=True
        ):
            task.status = status
            if provider_task_id:
                task.provider_task_id = provider_task_id
                task.provider_subtask_id = f"sub-{task.id}"
                task.provider_name = "molizhishu"
            if status == "success":
                task.completed_at = now
                task.finished_at = now
            elif status in {"failed", "cancelled"}:
                task.completed_at = now
                task.finished_at = now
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


def _attach_answer(session_factory, *, run_id: int, task_id: int) -> int:
    """为指定任务附加 Answer（含引用/品牌/推理），返回 answer_id。"""
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        brand = Brand(
            project_id=run.project_id,
            brand_name="停止监测目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(brand)
        db.flush()
        task = db.get(QueryTask, task_id)
        answer = Answer(
            task_id=task.id,
            platform_code=task.platform_code,
            prompt_id=task.prompt_id,
            raw_text="采集到的回答",
            normalized_text="采集到的回答",
            collected_at=datetime.now(timezone.utc),
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=1,
                title="引用标题",
                url="https://example.com/source",
                domain="example.com",
            )
        )
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=brand.id,
                is_mentioned=True,
                mention_count=1,
                first_position=1,
                context_json={},
            )
        )
        db.add(
            AnswerReasoning(
                answer_id=answer.id,
                provider_name="molizhishu",
                reasoning_summary="摘要",
                reasoning_content="完整推理内容",
            )
        )
        db.commit()
        return answer.id


def _patch_scheduler(monkeypatch) -> list[tuple[int, dict]]:
    """记录后台 stop 调度，避免测试中真正发起第三方 HTTP。"""
    from app.geo_monitoring.services import collection as collection_service

    scheduled: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        lambda run_id, targets: scheduled.append((run_id, dict(targets))) or True,
    )
    monkeypatch.setattr(
        collection_service,
        "stop_molizhishu_provider_tasks_for_run",
        lambda db, run_id: 0,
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
    assert data["affected_query_task_count"] == 2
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


def test_stop_monitoring_soft_deletes_related_data_including_successful_answers(
    client, session_factory, project_id, monkeypatch
):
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
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run["id"])
        ).scalar_one()
        task_id = task.id
    answer_id = _attach_answer(session_factory, run_id=run["id"], task_id=task_id)

    response = client.post(f"/api/geo-monitoring/runs/{run['id']}/stop-monitoring")
    assert response.json()["code"] == 0

    with session_factory() as db:
        task_row = db.get(QueryTask, task_id)
        assert task_row.is_deleted is True
        # 已成功任务保留 success 语义，仅软删除
        assert task_row.status == "success"

        batch = db.execute(
            select(ProviderBatch).where(ProviderBatch.run_id == run["id"])
        ).scalar_one()
        assert batch.is_deleted is True

        answer = db.get(Answer, answer_id)
        assert answer.is_deleted is True

        citation = db.execute(
            select(AnswerCitation).where(AnswerCitation.answer_id == answer_id)
        ).scalar_one()
        assert citation.is_deleted is True

        brand_result = db.execute(
            select(AnswerBrandResult).where(AnswerBrandResult.answer_id == answer_id)
        ).scalar_one()
        assert brand_result.is_deleted is True

        reasoning = db.execute(
            select(AnswerReasoning).where(AnswerReasoning.answer_id == answer_id)
        ).scalar_one()
        assert reasoning.is_deleted is True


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
    """停止监测后，worker / callback / 轮询即使再次拿到结果调用 _write_platform_answer_to_session，
    也不得在已软删除的任务上新建活跃 Answer。

    选用 success 任务 + 已软删除 Answer 的场景可靠复现：success 状态会绕过终态早退分支，
    且 stop-monitoring 把原 Answer 软删除后 answer_repo.get_by_task_id 返回 None，
    若不校验 is_deleted 会新建一条活跃 Answer（核心 P0）。"""
    from app.geo_monitoring.adapters.base import PlatformAnswer
    from app.geo_monitoring.services.collection import (
        TaskSnapshot,
        _write_platform_answer_to_session,
    )

    _patch_scheduler(monkeypatch)
    run = _seed_collecting_molizhishu_run(
        client,
        session_factory,
        project_id,
        monkeypatch,
        statuses=["success"],
        provider_task_ids=["done-task-1"],
    )
    with session_factory() as db:
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run["id"])
        ).scalar_one()
        run_row = db.get(MonitorRun, run["id"])
        snapshot = TaskSnapshot(
            task_id=task.id,
            run_id=run["id"],
            prompt_id=task.prompt_id,
            platform_code=task.platform_code,
            idempotency_key=task.idempotency_key,
            prompt_text="问题 1",
            model_name="molizhishu:doubao",
            project_id=run_row.project_id,
            collection_source="molizhishu",
            provider_mode="search",
            provider_screenshot=0,
            region_code=None,
            aidso_thinking_enabled=False,
            request_json=task.request_json,
            reclaim=False,
        )
    _attach_answer(session_factory, run_id=run["id"], task_id=task.id)

    # 停止监测：软删除 run + task(success) + Answer + batch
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
    # 模拟 worker 恢复后回写
    with session_factory() as db:
        created = _write_platform_answer_to_session(
            db, snapshot, platform_answer, require_running=False
        )
        db.commit()

    assert created is False
    with session_factory() as db:
        active_answer = db.execute(
            select(Answer).where(
                Answer.task_id == snapshot.task_id,
                Answer.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        assert active_answer is None  # 不得新增活跃 Answer
        task_row = db.get(QueryTask, snapshot.task_id)
        assert task_row.is_deleted is True  # 任务仍处于软删除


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
    """已停止 run 收到第三方回调时，不得恢复任务、不得写答案、不得入队分析。"""
    from app.geo_monitoring.services import collection as collection_service
    from app.worker.actors.analysis import maybe_enqueue_run_analysis  # noqa: F401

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
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run["id"])
        ).scalar_one()
        provider_task_id = task.provider_task_id
        subtask_id = task.provider_subtask_id
        task_id = task.id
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
        collection_service.handle_molizhishu_callback(db, payload)
        db.commit()

    with session_factory() as db:
        run_row = db.get(MonitorRun, run["id"])
        assert run_row.is_deleted is True
        assert run_row.status == "cancelled"
        assert run_row.analysis_status == "skipped"
        task_row = db.get(QueryTask, task_id)
        # 任务未被回调恢复或改写（含 provider_status 等业务字段）
        assert task_row.status == "running"
        assert task_row.provider_status is None
        answer = db.execute(
            select(Answer).where(Answer.task_id == task_id)
        ).scalar_one_or_none()
        assert answer is None

    assert scheduled_analysis == []


def test_claim_skips_task_when_run_soft_deleted(
    client, session_factory, project_id, monkeypatch
):
    """worker 认领任务前必须跳过已软删除 run 下的任务。"""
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
        task = db.execute(
            select(QueryTask).where(QueryTask.run_id == run["id"])
        ).scalar_one()
        task_id = task.id
        task.status = "pending"
        task.provider_batch_id = None
        stored = db.get(MonitorRun, run["id"])
        stored.is_deleted = True
        stored.deleted_at = datetime.now(timezone.utc)
        db.commit()

    runtime = collection_service.get_runtime()
    snapshot = collection_service._claim_task_for_execution(runtime, task_id)

    assert snapshot is None


# ---------------------------------------------------------------------------
# 辅助：直接构造已软删除终态 run，供分析入队阻断回归测试使用
# ---------------------------------------------------------------------------


def _seed_soft_deleted_terminal_run(session_factory) -> int:
    from app.geo_monitoring.models import AIPlatform, Prompt, PromptSet

    with session_factory() as db:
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
            is_deleted=True,
            deleted_at=datetime.now(timezone.utc),
        )
        db.add(run)
        db.flush()
        db.add(
            QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=DEFAULT_PLATFORMS[0]["platform_code"],
                idempotency_key=f"block-{run.id}",
                status="cancelled",
                is_deleted=True,
                deleted_at=datetime.now(timezone.utc),
                request_json={"contains_brand": False},  # Task 5：严格快照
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
