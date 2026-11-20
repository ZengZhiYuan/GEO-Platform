"""Task 8：schedule_tasks Actor 的 MonitorRun 创建/复用与竞态语义测试。

覆盖设计 §8/§15：Executor 终态 success=Broker 接受、Actor 回填 subject（Release A
同时写 run_id）、Actor 与 Executor 提交顺序互换不覆盖列、预检后新增运行冲突时
Actor no-op、同 schedule_idempotency_key 重复消息只创建一条 Run、项目不存在由
Executor 写 failed(scope_not_found)、Actor 包装层透传解析后的计划时刻。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from queue import Empty

import pytest
from dramatiq import Message
from sqlalchemy import select

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.executor import execute_schedule
from app.scheduler.execution_store import finish_execution
from app.scheduler.handlers.monitoring import handle_monitor_run
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.submitted_run_times import SubmittedRunTimeRegistry
from app.scheduler.task_registry import EmptyPayload, TaskDefinition, TaskRegistry
from app.scheduler.trigger import ScheduleConfigView, compute_config_fingerprint
from app.worker.actors.schedule_tasks import run_scheduled_monitor


def _job_id_for(schedule_id: int) -> str:
    return f"geo_schedule:{schedule_id}"


def _monitor_registry() -> TaskRegistry:
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="monitor_run",
            allowed_scopes={"project"},
            allowed_trigger_types={"cron"},
            payload_model=EmptyPayload,
            execute=handle_monitor_run,
            retry_failed_slot=True,
            failed_slot_retry_window_seconds=3600,
            retryable_error_codes={
                "broker_dispatch_failed",
                "handler_pre_dispatch_failed",
            },
        )
    )
    return registry


def fire_monitor_schedule(schedule, session_factory) -> datetime:
    """Executor 全流程触发：认领计划时刻 → acquire → 真实 Handler 投递。"""
    planned = datetime.now(timezone.utc) - timedelta(seconds=30)
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        _job_id_for(schedule.id), planned, planned + timedelta(hours=1)
    )
    execute_schedule(
        schedule.id,
        compute_config_fingerprint(ScheduleConfigView.from_model(schedule)),
        session_factory=session_factory,
        submitted_run_times=registry,
        task_registry=_monitor_registry(),
        lease_seconds=60,
        telemetry=ScheduleTelemetry(),
    )
    return planned


def _started_log(
    session_factory, schedule_id: int, project_id: int, planned: datetime
) -> int:
    log = GeoScheduleExecutionLog(
        schedule_id=schedule_id,
        planned_fire_time=planned,
        actual_fire_time=planned,
        status="started",
        idempotency_key=schedule_service.build_idempotency_key(schedule_id, planned),
        attempt_count=1,
        scope_type="project",
        scope_id=project_id,
    )
    with session_factory() as db:
        db.add(log)
        db.commit()
        return log.id


def load_only_execution_log(session_factory) -> GeoScheduleExecutionLog:
    with session_factory() as db:
        logs = db.scalars(select(GeoScheduleExecutionLog)).all()
        assert len(logs) == 1, f"expected exactly one execution log, got {len(logs)}"
        return logs[0]


def load_only_scheduled_run(session_factory, schedule_id: int) -> MonitorRun:
    with session_factory() as db:
        runs = db.scalars(
            select(MonitorRun).where(MonitorRun.triggered_by == schedule_id)
        ).all()
        assert len(runs) == 1, f"expected exactly one scheduled run, got {len(runs)}"
        return runs[0]


def _running_run(project_id: int, prompt_set_id: int) -> MonitorRun:
    return MonitorRun(
        run_no="RUN-NEW-CONFLICT",
        project_id=project_id,
        prompt_set_id=prompt_set_id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["deepseek"],
        expected_query_count=1,
        total_tasks=1,
    )


def _seed_schedule_platforms(session_factory) -> None:
    """只启用 molizhishu_doubao_web 的平台种子（同 scheduler 测试夹具口径）。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(
            AIPlatform(
                **platform,
                enabled=platform["platform_code"] == "molizhishu_doubao_web",
            )
            for platform in DEFAULT_PLATFORMS
        )
        db.commit()


def _active_prompt_setup(client, project_id: int) -> dict:
    """通过 monitor-setup 直接建立 active PromptSet（Prompt 写 API 已删除）。"""
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
            "ai_questions": [
                {
                    "prompt_code": "schedule_prompt_1",
                    "prompt_text": "调度问题 1",
                }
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


@pytest.fixture
def monitor_env(db, molizhishu_client, session_factory, project_id):
    _seed_schedule_platforms(session_factory)
    prompts = _active_prompt_setup(molizhishu_client, project_id)
    schedule = schedule_service.create_schedule(
        db,
        project_id,
        ScheduleCreate(
            name="hourly",
            cron_expr="0 * * * *",
            timezone="UTC",
            enabled=True,
            misfire_policy="fire_once",
        ),
    )
    return {
        "schedule": schedule,
        "project_id": project_id,
        "prompt_set": prompts["prompt_set"],
    }


def _drain_collection_queue() -> None:
    """清空 stub broker collection 队列（进程内共享，避免跨测试残留消息）。"""
    queue = run_scheduled_monitor.broker.queues["collection"]
    while True:
        try:
            queue.get_nowait()
        except Empty:
            return


@pytest.fixture
def execute_one_message(session_factory):
    """从 stub broker 消费下一条 run_scheduled_monitor 消息并以内联方式执行。

    队列为进程内共享，采集 Actor 的 observation 消息会与 monitor_run 消息
    混在同一条队列；只消费 actor_name 匹配的消息，其余原样保留。
    """

    def _execute_one() -> None:
        queue = run_scheduled_monitor.broker.queues["collection"]
        while True:
            raw = queue.get_nowait()
            message = Message.decode(raw)
            if message.actor_name == "run_scheduled_monitor":
                break
        schedule_id, execution_log_id, planned_fire_time_iso = message.args
        schedule_service.execute_dispatched_monitor_run(
            session_factory,
            schedule_id=schedule_id,
            execution_log_id=execution_log_id,
            planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
        )

    return _execute_one


def test_success_means_broker_acceptance_then_actor_backfills_subject(
    monitor_env, session_factory, execute_one_message
):
    schedule = monitor_env["schedule"]
    fire_monitor_schedule(schedule, session_factory)

    log = load_only_execution_log(session_factory)
    assert (log.status, log.subject_id) == ("success", None)

    execute_one_message()

    log = load_only_execution_log(session_factory)
    run = load_only_scheduled_run(session_factory, schedule.id)
    assert log.subject_type == "monitor_run"
    assert log.subject_id == str(run.id)
    assert run.status == "collecting"
    assert run.result_json["schedule_idempotency_key"].startswith(
        f"schedule:{schedule.id}:"
    )


def test_actor_backfill_then_executor_terminal_keeps_both_columns(
    monitor_env, session_factory
):
    """两种提交顺序互不覆盖：Actor 先回填 subject，Executor 后写终态。"""
    schedule = monitor_env["schedule"]
    planned = datetime.now(timezone.utc) - timedelta(seconds=30)
    log_id = _started_log(session_factory, schedule.id, monitor_env["project_id"], planned)

    # 顺序 1：Actor 回填（只动 subject_*，状态列不动）
    schedule_service.execute_dispatched_monitor_run(
        session_factory,
        schedule_id=schedule.id,
        execution_log_id=log_id,
        planned_fire_time=planned,
    )
    with session_factory() as db:
        log = db.get(GeoScheduleExecutionLog, log_id)
        assert log.status == "started"
        assert log.subject_type == "monitor_run"
        assert log.subject_id == str(
            load_only_scheduled_run(session_factory, schedule.id).id
        )

    # 顺序 2：Executor 终态写（只动状态/结束列，subject 列不动）
    with session_factory() as db:
        assert finish_execution(
            db,
            log_id,
            owned_attempt=1,
            status="success",
            now=datetime.now(timezone.utc),
        )
        db.commit()
        log = db.get(GeoScheduleExecutionLog, log_id)
        assert log.status == "success"
        assert log.subject_type == "monitor_run"
        assert log.subject_id == str(
            load_only_scheduled_run(session_factory, schedule.id).id
        )


def test_post_preflight_conflict_leaves_log_success_and_actor_noop(
    monitor_env, session_factory, execute_one_message
):
    schedule = monitor_env["schedule"]
    fire_monitor_schedule(schedule, session_factory)
    # 预检后、Actor 执行前，同项目出现一条新运行中 Run（如并发手动触发）
    with session_factory() as db:
        db.add(_running_run(monitor_env["project_id"], monitor_env["prompt_set"]["id"]))
        db.commit()

    execute_one_message()

    log = load_only_execution_log(session_factory)
    assert log.status == "success"
    assert log.subject_type is None
    assert log.subject_id is None
    # 冲突 no-op：未创建新的调度 Run
    with session_factory() as db:
        runs = db.scalars(
            select(MonitorRun).where(MonitorRun.triggered_by == schedule.id)
        ).all()
        assert runs == []


def test_duplicate_messages_with_same_key_create_only_one_run(
    monitor_env, session_factory
):
    schedule = monitor_env["schedule"]
    planned = datetime.now(timezone.utc) - timedelta(seconds=30)
    log_id = _started_log(session_factory, schedule.id, monitor_env["project_id"], planned)

    # 两条重复消息（如 Broker 重投）：领域 service 幂等，只创建一条 Run 并复用
    schedule_service.execute_dispatched_monitor_run(
        session_factory,
        schedule_id=schedule.id,
        execution_log_id=log_id,
        planned_fire_time=planned,
    )
    schedule_service.execute_dispatched_monitor_run(
        session_factory,
        schedule_id=schedule.id,
        execution_log_id=log_id,
        planned_fire_time=planned,
    )

    with session_factory() as db:
        runs = db.scalars(
            select(MonitorRun).where(MonitorRun.triggered_by == schedule.id)
        ).all()
        assert len(runs) == 1
        log = db.get(GeoScheduleExecutionLog, log_id)
        assert log.subject_type == "monitor_run"
        assert log.subject_id == str(runs[0].id)


def test_missing_project_scope_writes_failed_scope_not_found_without_dispatch(
    db, session_factory
):
    schedule = GeoSchedule(
        name="missing-project",
        code=None,
        task_class="business",
        task_type="monitor_run",
        scope_type="project",
        scope_id=999999,
        managed_by="project",
        trigger_type="cron",
        cron_expr="0 * * * *",
        interval_seconds=None,
        timezone="UTC",
        anchor_at=None,
        task_payload={},
        enabled=True,
    )
    db.add(schedule)
    db.commit()

    _drain_collection_queue()
    fire_monitor_schedule(schedule, session_factory)

    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == ("failed", "scope_not_found")
    # 未投递任何消息
    assert run_scheduled_monitor.broker.queues["collection"].empty()


def test_actor_wraps_service_with_parsed_planned_time(monitor_env, monkeypatch):
    called: dict[str, object] = {}

    def fake_execute(factory, *, schedule_id, execution_log_id, planned_fire_time):
        called["factory"] = factory
        called["args"] = (schedule_id, execution_log_id, planned_fire_time)

    monkeypatch.setattr(schedule_service, "execute_dispatched_monitor_run", fake_execute)

    run_scheduled_monitor.fn(7, 8, "2026-08-26T12:00:00+00:00")

    assert called["args"] == (
        7,
        8,
        datetime(2026, 8, 26, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert called["factory"] is not None


# ---------------------------------------------------------------------------
# Task 10：五个系统维护重任务 Actor 只包装领域 service，并显式透传时区
# ---------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402

from app.core import llm_failure_log as llm_failure_log_service  # noqa: E402
from app.geo_monitoring.services import (  # noqa: E402
    fact_integrity as fact_integrity_service,
)
from app.geo_monitoring.services import (  # noqa: E402
    work_citation_projection as work_citation_projection_service,
)
from app.geo_monitoring.services import (  # noqa: E402
    work_citation_projection_maintenance as maintenance_service,
)
from app.scheduler import execution_store as execution_store_service  # noqa: E402
from app.worker.actors import schedule_tasks as schedule_tasks_module  # noqa: E402


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


@pytest.fixture
def settings(monkeypatch) -> SimpleNamespace:
    """可变 Settings 命名空间：复制真实配置并替换 schedule_tasks 的 get_settings。"""
    from app.core.config import get_settings

    values = SimpleNamespace(**get_settings().model_dump())
    monkeypatch.setattr(schedule_tasks_module, "get_settings", lambda: values)
    return values


def test_fact_audit_actor_calls_service_with_default_window(monkeypatch):
    called = {}

    def fake_audit(db, *, within_hours):
        called["within_hours"] = within_hours
        called["db"] = db
        return SimpleNamespace(failed_run_count=0, failed_run_ids=[])

    monkeypatch.setattr(
        fact_integrity_service, "audit_recent_eligible_run_integrity", fake_audit
    )
    schedule_tasks_module.run_fact_integrity_audit.fn()
    assert called["within_hours"] == 24
    assert called["db"] is not None


def test_llm_purge_actor_passes_retention_from_settings(monkeypatch, settings):
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 90
    called = {}

    def fake_purge(db, *, retention_days, now=None, batch_size=500):
        called["retention_days"] = retention_days
        return 3

    monkeypatch.setattr(
        llm_failure_log_service, "purge_expired_llm_failure_logs", fake_purge
    )
    schedule_tasks_module.run_llm_failure_log_purge.fn()
    assert called["retention_days"] == 90


def test_execution_log_purge_actor_computes_cutoff_and_batch(monkeypatch, settings):
    settings.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS = 30
    settings.SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE = 500
    called = {}

    def fake_purge(db, *, cutoff, batch_size):
        called["cutoff"] = cutoff
        called["batch_size"] = batch_size
        return 1

    monkeypatch.setattr(
        execution_store_service,
        "purge_finished_schedule_execution_logs",
        fake_purge,
    )
    schedule_tasks_module.run_schedule_execution_log_purge.fn()
    # 容差断言：Actor 内 now_utc 与断言重取时钟存在微秒/秒边界差异，
    # 精确相等偶发 flake（Task 10 主 Agent 验收记录）
    expected_cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    assert abs((called["cutoff"] - expected_cutoff).total_seconds()) <= 2
    assert called["batch_size"] == 500


def test_projection_recovery_actor_delegates_branches_with_timezone(
    monkeypatch, settings
):
    settings.WORK_CITATION_PROJECTION_ENABLED = True
    called = {}

    def fake_branches(session_factory, settings_arg, *, maintenance_timezone):
        called["maintenance_timezone"] = maintenance_timezone
        called["settings"] = settings_arg
        return SimpleNamespace(projection_dispatched=0, link_checks_dispatched=0)

    monkeypatch.setattr(
        work_citation_projection_service,
        "execute_projection_recovery_branches",
        fake_branches,
    )
    schedule_tasks_module.run_work_citation_projection_recovery.fn("Asia/Shanghai")
    assert called["maintenance_timezone"] == "Asia/Shanghai"
    assert called["settings"] is settings


def test_daily_maintenance_task_actor_parses_planned_fire_time(monkeypatch):
    called = {}

    def fake_maintenance(
        session_factory, *, planned_fire_time, schedule_timezone, now=None
    ):
        called["planned_fire_time"] = planned_fire_time
        called["schedule_timezone"] = schedule_timezone
        return SimpleNamespace(maintenance_date=None, maintenance_boundary=None)

    monkeypatch.setattr(
        maintenance_service,
        "run_work_citation_daily_maintenance",
        fake_maintenance,
    )
    schedule_tasks_module.run_work_citation_daily_maintenance_task.fn(
        "2026-08-25T20:00:00+00:00", "Asia/Shanghai"
    )
    assert called["planned_fire_time"] == utc(2026, 8, 25, 20, 0)
    assert called["schedule_timezone"] == "Asia/Shanghai"


def test_failed_collection_backfill_actor_parses_planned_time_and_delegates(
    monkeypatch
):
    called = {}
    sent = []

    monkeypatch.setattr(
        schedule_tasks_module.backfill_failed_collections,
        "send",
        lambda run_id, job_id: sent.append((run_id, job_id)),
    )

    def fake_scan(session_factory, *, planned_fire_time, schedule_timezone, dispatch):
        called["planned_fire_time"] = planned_fire_time
        called["schedule_timezone"] = schedule_timezone
        dispatch(42, "job-42")
        return SimpleNamespace(queued_run_count=0)

    monkeypatch.setattr(
        schedule_tasks_module.scheduled_collection_backfill_service,
        "execute_scheduled_collection_backfill_scan",
        fake_scan,
    )
    schedule_tasks_module.run_failed_collection_backfill_scan.fn(
        "2026-09-09T00:00:00+00:00", "Asia/Shanghai"
    )

    assert called["planned_fire_time"] == utc(2026, 9, 9)
    assert called["schedule_timezone"] == "Asia/Shanghai"
    assert sent == [(42, "job-42")]


def test_daily_maintenance_uses_planned_time_and_schedule_timezone(
    monkeypatch, session_factory
):
    """真实计划边界（Step 2）：维护日期与边界来自计划时刻 + 调度行时区。"""
    monkeypatch.setattr(
        maintenance_service, "now_store", lambda: utc(2099, 1, 1)
    )
    result = maintenance_service.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=utc(2026, 8, 25, 20, 0),
        schedule_timezone="Asia/Shanghai",
    )
    assert result.maintenance_date.isoformat() == "2026-08-26"
    assert result.maintenance_boundary.isoformat() == "2026-08-26T04:00:00+08:00"


def test_dispatched_maintenance_ignores_legacy_schedule_enabled_setting(
    monkeypatch, session_factory
):
    """已投递维护不被旧时刻开关二次拦截（设计 §13.1 第二门禁删除）。

    Task 16（0054）已物理删除 ``WORK_CITATION_MAINTENANCE_ENABLED`` 键：
    维护入口不再读取任何旧时刻开关，仍正常推进。
    """
    result = maintenance_service.run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=utc(2026, 8, 25, 20, 0),
        schedule_timezone="Asia/Shanghai",
    )
    assert result.lease_acquired is True


def test_schedule_execution_log_purge_records_completed_business_outcome(
    db, session_factory, monkeypatch
):
    """维护 Actor 完成后写 business_status=completed，调度 status 不被改写。"""
    from app.worker.actors import schedule_tasks as schedule_tasks_actor

    planned = datetime(2026, 8, 26, 12, 0, tzinfo=timezone.utc)
    schedule = GeoSchedule(
        name="purge",
        task_type="schedule_execution_log_purge",
        scope_type="global",
        managed_by="platform",
        trigger_type="cron",
        cron_expr="30 3 * * *",
        timezone="UTC",
        enabled=True,
        misfire_policy="fire_once",
    )
    db.add(schedule)
    db.commit()
    log = GeoScheduleExecutionLog(
        schedule_id=schedule.id,
        planned_fire_time=planned,
        actual_fire_time=planned,
        status="success",
        business_status="pending",
        idempotency_key=f"schedule:{schedule.id}:{planned.isoformat()}",
        attempt_count=1,
    )
    db.add(log)
    db.commit()

    monkeypatch.setattr(schedule_tasks_actor, "SessionLocal", session_factory)
    schedule_tasks_actor.run_schedule_execution_log_purge.fn(log.id)

    with session_factory() as inner:
        stored = inner.get(GeoScheduleExecutionLog, log.id)
        assert stored.status == "success"
        assert stored.business_status == "completed"
        assert stored.business_finished_at is not None
        assert stored.business_expected_count == 1
