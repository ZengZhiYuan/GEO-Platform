"""调度 API 测试。"""

from datetime import UTC, datetime

import pytest

from app.models.schedule import GeoSchedule


@pytest.fixture
def platform_schedule(session_factory):
    """global 平台调度行：tenant_id=NULL，不关联任何项目，项目接口必须一律 404。"""
    with session_factory() as db:
        row = GeoSchedule(
            code="platform.skeleton_reconcile",
            name="平台骨架协调",
            task_class="system",
            task_type="skeleton_reconciliation",
            scope_type="platform",
            managed_by="platform",
            trigger_type="interval",
            interval_seconds=60,
            timezone=None,
            anchor_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            task_payload={},
            enabled=True,
            misfire_policy="fire_once",
        )
        db.add(row)
        db.commit()
        return row


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/geo-monitoring/schedules/{id}"),
        ("put", "/api/geo-monitoring/schedules/{id}"),
        ("delete", "/api/geo-monitoring/schedules/{id}"),
        ("post", "/api/geo-monitoring/schedules/{id}/enable"),
        ("post", "/api/geo-monitoring/schedules/{id}/disable"),
        ("post", "/api/geo-monitoring/schedules/{id}/trigger"),
    ],
)
def test_project_routes_return_404_for_platform_schedule(
    client, platform_schedule, method, path
):
    kwargs = {"json": {}} if method == "put" else {}
    response = getattr(client, method)(path.format(id=platform_schedule.id), **kwargs)
    body = response.json()
    assert body["code"] == 40400
    # 显式守卫：平台任务 ID 在租户校验前一律 404，
    # 而非依赖 scope_id=NULL 导致项目查询失败的偶然 fail-closed 行为
    assert body["message"] == "监测调度不存在"


def test_schedule_crud_and_list(client, schedule_setup):
    project_id = schedule_setup["project_id"]

    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={
            "name": "morning",
            "cron_expr": "0 9 * * *",
            "timezone": "Asia/Shanghai",
        },
    ).json()
    schedule_id = created["data"]["id"]

    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/schedules"
    ).json()
    detail = client.get(
        f"/api/geo-monitoring/schedules/{schedule_id}"
    ).json()
    updated = client.put(
        f"/api/geo-monitoring/schedules/{schedule_id}",
        json={"name": "morning-updated", "enabled": False},
    ).json()

    assert created["code"] == 0
    assert created["data"]["enabled"] is True
    assert created["data"]["misfire_policy"] == "fire_once"
    assert created["data"]["next_run_at"] is not None
    # 项目不再自动生成默认调度；列表只包含本测试创建的 1 条
    assert listed["data"]["total"] == 1
    assert any(item["id"] == schedule_id for item in listed["data"]["items"])
    assert detail["data"]["name"] == "morning"
    assert updated["data"]["name"] == "morning-updated"
    assert updated["data"]["enabled"] is False


def test_manual_trigger_creates_schedule_run(client, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "manual", "cron_expr": "0 9 * * *"},
    ).json()["data"]

    triggered = client.post(
        f"/api/geo-monitoring/schedules/{schedule['id']}/trigger"
    ).json()

    assert triggered["code"] == 0
    assert triggered["data"]["trigger_type"] == "schedule"
    assert triggered["data"]["triggered_by"] == schedule["id"]
    assert triggered["data"]["status"] == "collecting"


def test_enable_disable_endpoints(client, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "toggle", "cron_expr": "0 9 * * *", "enabled": True},
    ).json()["data"]

    disabled = client.post(
        f"/api/geo-monitoring/schedules/{schedule['id']}/disable"
    ).json()
    enabled = client.post(
        f"/api/geo-monitoring/schedules/{schedule['id']}/enable"
    ).json()

    assert disabled["data"]["enabled"] is False
    assert enabled["data"]["enabled"] is True


def test_delete_schedule(client, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "temp", "cron_expr": "0 9 * * *"},
    ).json()["data"]

    deleted = client.delete(
        f"/api/geo-monitoring/schedules/{schedule['id']}"
    ).json()
    missing = client.get(
        f"/api/geo-monitoring/schedules/{schedule['id']}"
    ).json()

    assert deleted["code"] == 0
    assert missing["code"] != 0


def test_paused_project_blocks_schedule_trigger(client, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "manual-paused", "cron_expr": "0 9 * * *"},
    ).json()["data"]

    pause = client.post(f"/api/geo-monitoring/projects/{project_id}/pause")
    assert pause.json()["code"] == 0

    triggered = client.post(
        f"/api/geo-monitoring/schedules/{schedule['id']}/trigger"
    ).json()

    assert triggered["code"] == 40054
    assert "暂停" in triggered["message"]


def test_list_schedule_execution_logs(client, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "日志计划", "cron_expr": "0 0 * * wed"},
    ).json()["data"]

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/schedule-execution-logs"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["items"] == []


def test_list_schedule_execution_logs_rejects_invalid_status(
    client, schedule_setup
):
    project_id = schedule_setup["project_id"]

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/schedule-execution-logs",
        params={"status": "invalid"},
    )

    # 本项目统一将参数校验失败包成 HTTP 200 + body code=422。
    body = response.json()
    assert body["code"] == 422
