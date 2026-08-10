"""监测项目 CRUD、软删除与级联删除测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    MonitorSchedule,
    Prompt,
    PromptSet,
    ProviderBatch,
)
from app.geo_monitoring.services import projects as project_service


def _create_project(client, name: str = "景区监测") -> dict:
    response = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": name, "industry": "文旅"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    return body["data"]


def _seed_prompt_set(db, project_id: int, version_no: str = "v1") -> PromptSet:
    prompt_set = PromptSet(
        project_id=project_id,
        set_name=f"集-{project_id}",
        version_no=version_no,
        status="active",
        prompt_count=0,
    )
    db.add(prompt_set)
    db.flush()
    return prompt_set


def _seed_run(
    db,
    *,
    project_id: int,
    prompt_set_id: int,
    run_no: str,
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set_id,
        prompt_set_version="v1",
        platform_codes=["doubao"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
    )
    db.add(run)
    db.flush()
    return run


def _seed_schedule(db, *, project_id: int, name: str = "每日监测") -> MonitorSchedule:
    schedule = MonitorSchedule(
        project_id=project_id,
        name=name,
        cron_expr="0 9 * * *",
        enabled=True,
    )
    db.add(schedule)
    db.flush()
    return schedule


def test_project_crud_and_soft_delete(client):
    created = _create_project(client)
    assert created["status"] == "active"

    listed = client.get("/api/geo-monitoring/projects").json()["data"]
    assert listed["total"] == 1

    updated = client.put(
        f"/api/geo-monitoring/projects/{created['id']}",
        json={"report_title": "AI 可见度监测报告"},
    ).json()["data"]
    assert updated["report_title"] == "AI 可见度监测报告"

    deleted = client.delete(f"/api/geo-monitoring/projects/{created['id']}").json()
    assert deleted["code"] == 0

    missing = client.get(f"/api/geo-monitoring/projects/{created['id']}").json()
    assert missing["code"] == 40400


def test_project_list_supports_name_and_status_filters(client):
    client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "华东景区", "industry": "文旅"},
    )
    second = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "华南景区", "industry": "文旅"},
    ).json()["data"]
    client.put(
        f"/api/geo-monitoring/projects/{second['id']}",
        json={"status": "disabled"},
    )

    by_name = client.get(
        "/api/geo-monitoring/projects", params={"project_name": "华东"}
    ).json()["data"]
    by_status = client.get(
        "/api/geo-monitoring/projects", params={"status": "disabled"}
    ).json()["data"]

    assert [item["project_name"] for item in by_name["items"]] == ["华东景区"]
    assert [item["id"] for item in by_status["items"]] == [second["id"]]


def test_create_project_creates_default_weekly_schedules(client, session_factory):
    response = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "默认调度项目", "industry": "文旅"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    project_id = body["data"]["id"]

    with session_factory() as db:
        schedules = list(
            db.execute(
                select(MonitorSchedule)
                .where(
                    MonitorSchedule.project_id == project_id,
                    MonitorSchedule.is_deleted.is_(False),
                )
                .order_by(MonitorSchedule.name)
            )
            .scalars()
            .all()
        )

    assert [(item.name, item.cron_expr, item.timezone, item.enabled) for item in schedules] == [
        ("默认周一零点监测", "0 0 * * mon", "Asia/Shanghai", True),
        ("默认周四零点监测", "0 0 * * thu", "Asia/Shanghai", True),
    ]
    assert all(item.next_run_at is not None for item in schedules)


def test_delete_project_with_runs_and_schedules_cascades_soft_delete(
    client, session_factory
):
    target = _create_project(client, "待删项目")
    other = _create_project(client, "保留项目")

    with session_factory() as db:
        target_set = _seed_prompt_set(db, target["id"])
        other_set = _seed_prompt_set(db, other["id"], version_no="v-other")
        target_run = _seed_run(
            db,
            project_id=target["id"],
            prompt_set_id=target_set.id,
            run_no=f"RUN-DEL-{target['id']}",
        )
        other_run = _seed_run(
            db,
            project_id=other["id"],
            prompt_set_id=other_set.id,
            run_no=f"RUN-KEEP-{other['id']}",
        )
        target_schedule = _seed_schedule(db, project_id=target["id"], name="待删调度")
        other_schedule = _seed_schedule(db, project_id=other["id"], name="保留调度")
        db.commit()
        target_run_id = target_run.id
        other_run_id = other_run.id
        target_schedule_id = target_schedule.id
        other_schedule_id = other_schedule.id

    deleted = client.delete(f"/api/geo-monitoring/projects/{target['id']}").json()
    assert deleted["code"] == 0
    assert deleted["data"]["id"] == target["id"]

    assert (
        client.get(f"/api/geo-monitoring/projects/{target['id']}").json()["code"]
        == 40400
    )
    assert (
        client.get(f"/api/geo-monitoring/projects/{other['id']}").json()["code"] == 0
    )

    # 已删除项目上的运行列表按现有约定返回项目不存在
    runs_by_deleted_project = client.get(
        "/api/geo-monitoring/runs", params={"project_id": target["id"]}
    ).json()
    assert runs_by_deleted_project["code"] == 40400

    all_runs = client.get("/api/geo-monitoring/runs").json()["data"]
    assert all(item["id"] != target_run_id for item in all_runs["items"])
    assert any(item["id"] == other_run_id for item in all_runs["items"])

    other_runs = client.get(
        "/api/geo-monitoring/runs", params={"project_id": other["id"]}
    ).json()["data"]
    assert other_runs["total"] == 1
    assert other_runs["items"][0]["id"] == other_run_id

    target_schedules = client.get(
        f"/api/geo-monitoring/projects/{target['id']}/schedules"
    ).json()
    assert target_schedules["code"] == 40400

    other_schedules = client.get(
        f"/api/geo-monitoring/projects/{other['id']}/schedules"
    ).json()["data"]
    # create_project 会生成默认周一/周四调度，外加本用例手工种子调度
    assert other_schedules["total"] == 3
    assert any(item["id"] == other_schedule_id for item in other_schedules["items"])
    assert all(item.get("enabled") is True for item in other_schedules["items"])

    with session_factory() as db:
        deleted_project = db.get(MonitorProject, target["id"])
        assert deleted_project is not None
        assert deleted_project.is_deleted is True
        assert deleted_project.deleted_at is not None

        deleted_run = db.get(MonitorRun, target_run_id)
        assert deleted_run.is_deleted is True
        assert deleted_run.deleted_at is not None

        deleted_schedule = db.get(MonitorSchedule, target_schedule_id)
        assert deleted_schedule.is_deleted is True
        assert deleted_schedule.deleted_at is not None
        assert deleted_schedule.enabled is False

        target_default_schedules = list(
            db.execute(
                select(MonitorSchedule).where(
                    MonitorSchedule.project_id == target["id"]
                )
            )
            .scalars()
            .all()
        )
        assert len(target_default_schedules) >= 3
        assert all(item.is_deleted is True for item in target_default_schedules)
        assert all(item.enabled is False for item in target_default_schedules)

        kept_project = db.get(MonitorProject, other["id"])
        assert kept_project.is_deleted is False
        kept_run = db.get(MonitorRun, other_run_id)
        assert kept_run.is_deleted is False
        kept_schedule = db.get(MonitorSchedule, other_schedule_id)
        assert kept_schedule.is_deleted is False
        assert kept_schedule.enabled is True


def test_delete_project_rolls_back_when_commit_fails(db, monkeypatch):
    project = MonitorProject(project_name="事务回滚项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = _seed_prompt_set(db, project.id)
    run = _seed_run(
        db,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        run_no=f"RUN-ROLLBACK-{project.id}",
    )
    schedule = _seed_schedule(db, project_id=project.id, name="回滚调度")
    db.commit()
    project_id = project.id
    run_id = run.id
    schedule_id = schedule.id

    def fail_commit():
        raise RuntimeError("forced commit failure")

    monkeypatch.setattr(db, "commit", fail_commit)

    with pytest.raises(RuntimeError, match="forced commit failure"):
        project_service.delete_project(db, project_id)

    db.rollback()
    db.expire_all()

    project_row = db.get(MonitorProject, project_id)
    run_row = db.get(MonitorRun, run_id)
    schedule_row = db.get(MonitorSchedule, schedule_id)
    assert project_row.is_deleted is False
    assert project_row.deleted_at is None
    assert run_row.is_deleted is False
    assert run_row.deleted_at is None
    assert schedule_row.is_deleted is False
    assert schedule_row.deleted_at is None
    assert schedule_row.enabled is True


def test_delete_project_cancels_run_and_leaves_observations_untouched(
    client, session_factory
):
    """删除项目：cancel 只置 Run/ProviderBatch 终态，Observation 事实行不改写。"""
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import Observation

    target = _create_project(client, "取消中任务项目")

    with session_factory() as db:
        prompt_set = _seed_prompt_set(db, target["id"])
        prompts = []
        for index in range(3):
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"cancel-q{index + 1}",
                prompt_text=f"取消语义问题{index + 1}",
            )
            db.add(prompt)
            prompts.append(prompt)
        db.flush()
        run = MonitorRun(
            run_no=f"RUN-CANCEL-{target['id']}",
            project_id=target["id"],
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["doubao"],
            status="collecting",
            collection_status="running",
            analysis_status="pending",
            total_tasks=3,
            expected_query_count=3,
            succeeded_tasks=1,
        )
        db.add(run)
        db.flush()
        observation_ids = next_segment_ids(3)
        pending, running, success = [
            Observation(
                id=observation_ids[index],
                project_id=target["id"],
                run_id=run.id,
                prompt_id=prompts[index].id,
                platform_code="doubao",
                status=status,
                is_valid=False,
                contains_brand=False,
            )
            for index, status in enumerate(["pending", "running", "success"])
        ]
        db.add_all([pending, running, success])
        db.commit()
        run_id = run.id
        pending_id = pending.id
        running_id = running.id
        success_id = success.id

    deleted = client.delete(f"/api/geo-monitoring/projects/{target['id']}").json()
    assert deleted["code"] == 0

    with session_factory() as db:
        deleted_run = db.get(MonitorRun, run_id)
        assert deleted_run.is_deleted is True
        assert deleted_run.status == "cancelled"
        assert deleted_run.collection_status == "cancelled"

        # Task 5/6 语义：cancel 只置 Run/ProviderBatch 终态，Observation 事实行不改写
        assert db.get(Observation, pending_id).status == "pending"
        assert db.get(Observation, running_id).status == "running"
        assert db.get(Observation, success_id).status == "success"


def test_delete_project_cancels_provider_batch_and_schedules_batch_stop(
    client, session_factory, monkeypatch
):
    scheduled_stops: list[tuple[int, dict[str, list[str | None]]]] = []

    def _capture_stop(run_id, targets):
        scheduled_stops.append((run_id, targets))
        return True

    monkeypatch.setattr(
        "app.geo_monitoring.services.collection.schedule_molizhishu_provider_stop",
        _capture_stop,
    )

    target = _create_project(client, "取消批任务项目")
    with session_factory() as db:
        prompt_set = _seed_prompt_set(db, target["id"])
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="batch-q1",
            prompt_text="批任务问题",
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no=f"RUN-BATCH-{target['id']}",
            project_id=target["id"],
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["molizhishu_doubao_web"],
            status="collecting",
            collection_status="running",
            analysis_status="pending",
            collection_source="molizhishu",
            total_tasks=1,
            expected_query_count=1,
        )
        db.add(run)
        db.flush()
        # 采集事实归属 Observation + CollectionAttempt；provider 主 taskId 仅 ProviderBatch 持有
        from app.core.id_generator_runtime import next_segment_ids
        from app.geo_monitoring.observation_models import (
            CollectionAttempt,
            Observation,
        )

        observation_id, attempt_id = next_segment_ids(2)
        observation = Observation(
            id=observation_id,
            project_id=target["id"],
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_doubao_web",
            status="running",
            is_valid=False,
            contains_brand=False,
        )
        attempt = CollectionAttempt(
            id=attempt_id,
            observation_id=observation_id,
            attempt_no=1,
            provider_mode="reasoning_search",
            provider_task_id="task-1",
            provider_platform_code="molizhishu_doubao_web",
            provider_status="running",
            request_json={"molizhishu_task_id": "task-1"},
        )
        batch = ProviderBatch(
            run_id=run.id,
            provider_name="molizhishu",
            provider_task_id="batch-only-task-1",
            batch_no=1,
            status="submitted",
            total_items=1,
            completed_items=0,
            failed_items=0,
        )
        db.add_all([observation, attempt, batch])
        db.commit()
        run_id = run.id
        observation_id = observation.id
        attempt_id = attempt.id
        batch_id = batch.id

    deleted = client.delete(f"/api/geo-monitoring/projects/{target['id']}").json()
    assert deleted["code"] == 0

    with session_factory() as db:
        assert db.get(MonitorRun, run_id).status == "cancelled"
        # 事实行（Observation / CollectionAttempt）不随项目删除改写
        assert db.get(Observation, observation_id).status == "running"
        assert db.get(CollectionAttempt, attempt_id).provider_status == "running"
        cancelled_batch = db.get(ProviderBatch, batch_id)
        assert cancelled_batch.status == "cancelled"
        assert cancelled_batch.completed_at is not None

    assert scheduled_stops
    assert scheduled_stops[0][0] == run_id
    assert "batch-only-task-1" in scheduled_stops[0][1]
