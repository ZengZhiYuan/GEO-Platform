def test_project_crud_and_soft_delete(client):
    created_response = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "景区监测", "industry": "文旅"},
    )
    assert created_response.status_code == 200
    created = created_response.json()["data"]
    assert created["status"] == "active"

    listed = client.get("/api/geo-monitoring/projects").json()["data"]
    assert listed["total"] == 1

    updated = client.put(
        f"/api/geo-monitoring/projects/{created['id']}",
        json={"report_title": "AI 可见度监测报告"},
    ).json()["data"]
    assert updated["report_title"] == "AI 可见度监测报告"

    deleted = client.delete(
        f"/api/geo-monitoring/projects/{created['id']}"
    ).json()
    assert deleted["code"] == 0

    missing = client.get(
        f"/api/geo-monitoring/projects/{created['id']}"
    ).json()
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


from sqlalchemy import select

from app.geo_monitoring.models import MonitorSchedule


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
