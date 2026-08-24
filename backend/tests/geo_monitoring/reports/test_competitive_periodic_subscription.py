"""二期模板订阅与订阅批次测试。

覆盖：订阅唯一键与幂等 upsert、二期仅周报、订阅 API（启用/停用/租户）、
订阅批次只处理显式启用项目（不碰未订阅项目、不影响一期 structured 批次）、
停用订阅不删除历史 PDF、调度 Cron 注册与触发。
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from sqlalchemy import select

from app.geo_monitoring.models import GeoReportTemplateSubscription
from app.geo_monitoring.reports.storage import GeoReport
from app.geo_monitoring.services.template_subscription import (
    get_template_subscription,
    upsert_template_subscription,
)
from app.worker.actors import report as report_actor
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

WEEK_START = datetime(2026, 8, 9, 16, 0, 0, tzinfo=timezone.utc)
WEEK_END = datetime(2026, 8, 16, 16, 0, 0, tzinfo=timezone.utc)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _seed_projects(session_factory, count: int) -> list[int]:
    ids = []
    for _ in range(count):
        ids.append(seed_competitive_periodic_project(session_factory, report_type="weekly")["project_id"])
    return ids


def test_subscription_unique_key_and_idempotent_upsert(session_factory, db):
    pid = _seed_projects(session_factory, 1)[0]
    upsert_template_subscription(
        db, pid, template_code="competitive_periodic_v2", report_type="weekly", enabled=True
    )
    db.commit()
    upsert_template_subscription(
        db, pid, template_code="competitive_periodic_v2", report_type="weekly",
        enabled=False, location_label="杭州",
    )
    db.commit()
    rows = db.execute(select(GeoReportTemplateSubscription)).scalars().all()
    assert len(rows) == 1
    assert rows[0].enabled is False
    assert rows[0].location_label == "杭州"
    # 二期已下线月报：monthly 订阅被模板校验拒绝
    from app.core.exceptions import BusinessException

    with pytest.raises(BusinessException) as excinfo:
        upsert_template_subscription(
            db, pid, template_code="competitive_periodic_v2", report_type="monthly", enabled=True
        )
    assert excinfo.value.code == 40060
    assert len(db.execute(select(GeoReportTemplateSubscription)).scalars().all()) == 1


def test_subscription_rejects_yearly_and_unknown_template(session_factory, db):
    from app.core.exceptions import BusinessException

    import pytest

    pid = _seed_projects(session_factory, 1)[0]
    with pytest.raises(BusinessException) as excinfo:
        upsert_template_subscription(
            db, pid, template_code="competitive_periodic_v2", report_type="yearly", enabled=True
        )
    assert excinfo.value.code == 40060
    with pytest.raises(BusinessException):
        upsert_template_subscription(
            db, pid, template_code="structured", report_type="weekly", enabled=True
        )


def test_subscription_api_enable_and_disable(client, session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    pid = seed["project_id"]
    resp = client.put(
        f"/api/geo-monitoring/projects/{pid}/report-template-subscriptions/competitive_periodic_v2",
        params={"report_type": "weekly"},
        json={"enabled": True, "prompt_ids": [1, 2], "location_label": "杭州", "display_title": "宋城竞争周报"},
    )
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["enabled"] is True
    assert body["data"]["prompt_ids"] == [1, 2]
    assert body["data"]["location_label"] == "杭州"

    resp = client.get(
        f"/api/geo-monitoring/projects/{pid}/report-template-subscriptions/competitive_periodic_v2",
        params={"report_type": "weekly"},
    )
    assert resp.json()["data"]["enabled"] is True

    # 停用后 GET 返回 enabled=false（历史报告不受影响）
    client.put(
        f"/api/geo-monitoring/projects/{pid}/report-template-subscriptions/competitive_periodic_v2",
        params={"report_type": "weekly"},
        json={"enabled": False},
    )
    resp = client.get(
        f"/api/geo-monitoring/projects/{pid}/report-template-subscriptions/competitive_periodic_v2",
        params={"report_type": "weekly"},
    )
    assert resp.json()["data"]["enabled"] is False


@pytest.mark.parametrize("report_type", ["yearly", "monthly", "quarterly"])
def test_subscription_api_rejects_non_weekly(client, session_factory, report_type):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    resp = client.put(
        f"/api/geo-monitoring/projects/{seed['project_id']}/report-template-subscriptions/competitive_periodic_v2",
        params={"report_type": report_type},
        json={"enabled": True},
    )
    # Query pattern 层拒绝：非 weekly 一律 422
    assert resp.json()["code"] == 422


def test_subscription_batch_defaults_to_all_projects_and_disabled_skipped(
    db, session_factory, monkeypatch
):
    """决策：默认全部项目生成；订阅 enabled=false 作为停用开关（不删除历史 PDF）。"""
    subscribed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    unsubscribed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    disabled = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as sf:
        upsert_template_subscription(
            sf, subscribed["project_id"],
            template_code="competitive_periodic_v2", report_type="weekly", enabled=True,
        )
        upsert_template_subscription(
            sf, disabled["project_id"],
            template_code="competitive_periodic_v2", report_type="weekly", enabled=False,
        )
        sf.commit()

    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)
    result = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat()
    )
    assert result["scanned"] == 3
    assert result["created"] == 2  # 订阅项目 + 未订阅项目都生成
    assert result["disabled"] == 1  # enabled=false 跳过
    assert len(sent) == 2

    with session_factory() as sf:
        rows = sf.execute(
            select(GeoReport).where(
                GeoReport.period_start == WEEK_START,
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().all()
    assert len(rows) == 2
    assert {r.project_id for r in rows} == {subscribed["project_id"], unsubscribed["project_id"]}
    # 停用项目没有任何二期报告
    with session_factory() as sf:
        count = sf.execute(
            select(GeoReport).where(
                GeoReport.project_id == disabled["project_id"],
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().all()
        assert count == []


def test_subscription_prompt_ids_flow_into_report_snapshot(
    db, session_factory, monkeypatch
):
    """订阅勾选的 Prompt 随报告行快照保存（决策：默认全量，可勾选）。"""
    subscribed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as sf:
        upsert_template_subscription(
            sf, subscribed["project_id"],
            template_code="competitive_periodic_v2", report_type="weekly", enabled=True,
            prompt_ids=[1, 2],
        )
        sf.commit()
    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)
    report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat()
    )
    with session_factory() as sf:
        row = sf.execute(
            select(GeoReport).where(
                GeoReport.project_id == subscribed["project_id"],
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().first()
    assert row is not None
    assert row.data_scope_snapshot["prompt_ids"] == [1, 2]
    # 未配置 prompt_ids 的订阅 → 默认全量（快照无 prompt_ids）
    plain = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as sf:
        upsert_template_subscription(
            sf, plain["project_id"],
            template_code="competitive_periodic_v2", report_type="weekly", enabled=True,
        )
        sf.commit()
    report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat()
    )
    with session_factory() as sf:
        row2 = sf.execute(
            select(GeoReport).where(
                GeoReport.project_id == plain["project_id"],
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().first()
    assert row2.data_scope_snapshot is None or "prompt_ids" not in (row2.data_scope_snapshot or {})


def test_subscription_batch_no_data_skipped(db, session_factory, monkeypatch):
    """订阅项目但当前周期无数据：no_data 跳过，不创建空 PDF。"""
    subscribed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", current_runs=[]
    )
    with session_factory() as sf:
        upsert_template_subscription(
            sf, subscribed["project_id"],
            template_code="competitive_periodic_v2", report_type="weekly", enabled=True,
        )
        sf.commit()
    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)
    result = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat()
    )
    assert result["no_data"] == 1
    assert sent == []


def test_subscription_scheduler_jobs_registered():
    from apscheduler.schedulers.background import BackgroundScheduler

    from app.scheduler import jobs as scheduler_jobs

    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.start()
    try:
        scheduler_jobs.register_competitive_subscription_jobs(scheduler)
        ids = {j.id for j in scheduler.get_jobs()}
        assert {
            "competitive_subscription:weekly",
            "competitive_subscription:monthly",
            "competitive_subscription:quarterly",
        } <= ids

        weekly = scheduler.get_job("competitive_subscription:weekly")
        nxt = weekly.next_run_time
        assert nxt.hour == 7 and nxt.minute == 0 and nxt.weekday() == 0

        monthly = scheduler.get_job("competitive_subscription:monthly")
        nxt = monthly.next_run_time
        assert nxt.day == 1 and nxt.hour == 7 and nxt.minute == 15

        quarterly = scheduler.get_job("competitive_subscription:quarterly")
        nxt = quarterly.next_run_time
        assert nxt.day == 1 and nxt.hour == 7 and nxt.minute == 30
        assert nxt.month in {1, 4, 7, 10}
    finally:
        scheduler.shutdown()


def test_subscription_fire_callback_dispatches_batch(monkeypatch):
    from app.scheduler import jobs as scheduler_jobs

    sent = []

    def _fake_send(*args, **kwargs):
        sent.append((args, kwargs))

    monkeypatch.setattr(
        "app.worker.actors.report.run_competitive_subscription_batch.send", _fake_send
    )
    scheduler_jobs.competitive_subscription_fire_callback(
        "weekly", now_func=lambda: datetime(2026, 8, 17, 0, 30, tzinfo=SHANGHAI)
    )
    assert len(sent) == 1
    args = sent[0][0]
    assert args[0] == "weekly"
    assert args[1] == WEEK_START.isoformat()
    assert args[2] == WEEK_END.isoformat()

def test_p12_prompt_ids_precheck_skips_no_data(session_factory, monkeypatch):
    """选中 Prompt 无数据 → no_data 跳过，不建档投递（预检与渲染同口径）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as sf:
        upsert_template_subscription(
            sf, seed["project_id"], template_code="competitive_periodic_v2",
            report_type="weekly", enabled=True, prompt_ids=[999999],
        )
        sf.commit()
    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)
    result = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat()
    )
    assert result["no_data"] >= 1
    assert sent == []
    with session_factory() as sf:
        rows = sf.execute(
            __import__("sqlalchemy").select(GeoReport).where(
                GeoReport.project_id == seed["project_id"],
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().all()
    assert rows == []
