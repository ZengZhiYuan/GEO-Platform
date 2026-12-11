"""二期模板订阅与订阅批次测试。

覆盖：订阅唯一键与幂等 upsert、二期仅周报、订阅 API（启用/停用/租户）、
订阅批次只处理显式启用项目（不碰未订阅项目、不影响一期 structured 批次）、
停用订阅不删除历史 PDF、调度 Handler 按计划时刻计算上一自然周投递。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from sqlalchemy import select

from app.geo_monitoring.models import GeoReportTemplateSubscription
from app.geo_monitoring.reports.storage import GeoReport
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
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


def test_subscription_batch_links_new_reports_to_execution_log(
    db, session_factory, monkeypatch
):
    """计划批次新建报告写 schedule_execution_log_id，并记录预期数。"""
    seed_competitive_periodic_project(session_factory, report_type="weekly")
    schedule = GeoSchedule(
        name="weekly subscription",
        task_type="competitive_subscription",
        scope_type="global",
        managed_by="platform",
        trigger_type="cron",
        cron_expr="0 7 * * mon",
        timezone="Asia/Shanghai",
        enabled=True,
        misfire_policy="fire_once",
        task_payload={"report_type": "weekly"},
    )
    db.add(schedule)
    db.commit()
    log = GeoScheduleExecutionLog(
        schedule_id=schedule.id,
        planned_fire_time=WEEK_END,
        actual_fire_time=WEEK_END,
        status="success",
        business_status="pending",
        idempotency_key=f"schedule:{schedule.id}:{WEEK_END.isoformat()}",
        attempt_count=1,
    )
    db.add(log)
    db.commit()

    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)
    result = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat(), log.id
    )

    with session_factory() as sf:
        reports = sf.execute(
            select(GeoReport).where(
                GeoReport.period_start == WEEK_START,
                GeoReport.template_code == "competitive_periodic_v2",
            )
        ).scalars().all()
        stored = sf.get(GeoScheduleExecutionLog, log.id)
    assert result["created"] == 1
    assert len(reports) == 1
    assert reports[0].schedule_execution_log_id == log.id
    assert stored.status == "success"
    assert stored.business_status == "dispatched"
    assert stored.business_expected_count == 1


def test_subscription_batch_retry_does_not_clear_expected_count(
    db, session_factory, monkeypatch
):
    """幂等重试看到 0 个新建报告时，不得把首次预期数覆盖为 0。"""
    seed_competitive_periodic_project(session_factory, report_type="weekly")
    schedule = GeoSchedule(
        name="weekly subscription retry",
        task_type="competitive_subscription",
        scope_type="global",
        managed_by="platform",
        trigger_type="cron",
        cron_expr="0 7 * * mon",
        timezone="Asia/Shanghai",
        enabled=True,
        misfire_policy="fire_once",
        task_payload={"report_type": "weekly"},
    )
    db.add(schedule)
    db.commit()
    log = GeoScheduleExecutionLog(
        schedule_id=schedule.id,
        planned_fire_time=WEEK_END,
        actual_fire_time=WEEK_END,
        status="success",
        business_status="pending",
        idempotency_key=f"schedule:{schedule.id}:{WEEK_END.isoformat()}",
        attempt_count=1,
    )
    db.add(log)
    db.commit()

    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)
    first = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat(), log.id
    )
    second = report_actor.run_competitive_subscription_batch.fn(
        "weekly", WEEK_START.isoformat(), WEEK_END.isoformat(), log.id
    )

    with session_factory() as sf:
        stored = sf.get(GeoScheduleExecutionLog, log.id)
        reports = sf.execute(
            select(GeoReport).where(GeoReport.schedule_execution_log_id == log.id)
        ).scalars().all()
    assert first["created"] == 1
    assert second["created"] == 0
    assert len(reports) == 1
    assert stored.business_expected_count == 1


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
    # 未配置 prompt_ids 的订阅 → 默认全量（v4 快照 prompt_ids=null）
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
    assert row2.data_scope_snapshot.get("prompt_ids") is None
    assert row2.report_weekly_operations_snapshot is not None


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


def test_subscription_handler_dispatches_batch_with_planned_period(
    monkeypatch, session_factory
):
    """调度 Handler 按计划触发时刻（非实际开始时间）计算上一自然周并投递。"""
    from app.scheduler.handlers.reports import handle_competitive_subscription
    from tests.scheduler.test_schedule_handlers import global_context, utc

    sent: list[tuple] = []
    monkeypatch.setattr(
        report_actor.run_competitive_subscription_batch,
        "send",
        lambda *args, **kwargs: sent.append(args),
    )
    context = global_context(
        "competitive_subscription", planned=utc(2026, 8, 31, 23, 0)
    )
    handle_competitive_subscription(context, session_factory=session_factory)
    assert sent == [
        (
            "weekly",
            "2026-08-24T00:00:00+08:00",
            "2026-08-31T00:00:00+08:00",
            1,
        )
    ]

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
