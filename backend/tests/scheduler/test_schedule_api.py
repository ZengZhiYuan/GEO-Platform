"""调度 API 测试。"""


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
    # 项目创建后自动生成 2 个默认调度（周一/周四零点），加上本测试创建的 1 个，共 3 条
    assert listed["data"]["total"] == 3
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
