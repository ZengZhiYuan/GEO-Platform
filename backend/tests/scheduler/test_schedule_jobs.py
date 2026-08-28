"""表控 Job 执行与作品引用扫描服务测试（jobs.py 静态注册已删除，Task 11）。"""

from datetime import datetime, timedelta, timezone
from queue import Empty

from dramatiq import Message
import pytest
from sqlalchemy import func, select

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.models.schedule import GeoScheduleExecutionLog
from app.scheduler.executor import execute_schedule, job_id_for
from app.scheduler.handlers.monitoring import handle_monitor_run
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.submitted_run_times import SubmittedRunTimeRegistry
from app.scheduler.task_registry import EmptyPayload, TaskDefinition, TaskRegistry
from app.scheduler.trigger import ScheduleConfigView, compute_config_fingerprint
from app.worker.actors.schedule_tasks import run_scheduled_monitor


def _create_schedule(db, project_id: int, *, enabled: bool = True, **kwargs):
    payload = ScheduleCreate(
        name=kwargs.pop("name", "hourly"),
        cron_expr=kwargs.pop("cron_expr", "0 * * * *"),
        timezone=kwargs.pop("timezone", "UTC"),
        enabled=enabled,
        misfire_policy=kwargs.pop("misfire_policy", "fire_once"),
    )
    return schedule_service.create_schedule(db, project_id, payload)
def _monitor_registry() -> TaskRegistry:
    """monitor_run 生产定义（Task 8 验收口径）。"""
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


def _drain_collection_queue() -> None:
    """清空 stub broker collection 队列（进程内共享，避免跨测试残留消息）。"""
    queue = run_scheduled_monitor.broker.queues["collection"]
    while True:
        try:
            queue.get_nowait()
        except Empty:
            return


def _fire_schedule(schedule, session_factory, planned: datetime) -> None:
    """Executor 全流程触发指定计划时刻：认领 → acquire → 真实 Handler 投递。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        job_id_for(schedule.id), planned, planned + timedelta(hours=1)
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
def test_execute_schedule_fire_is_idempotent(db, session_factory, schedule_setup):
    """同计划槽位重复触发：执行日志幂等键唯一，只投递一次、只创建一个 Run。"""
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime.now(timezone.utc) - timedelta(seconds=30)

    _drain_collection_queue()
    _fire_schedule(schedule, session_factory, planned)
    _fire_schedule(schedule, session_factory, planned)

    # 幂等键唯一（uq_geo_schedule_execution_log_idempotency_key）：重复触发
    # 只产生一条执行日志；第二次 acquire 命中终态去重，不再投递
    with session_factory() as session:
        logs = session.scalars(select(GeoScheduleExecutionLog)).all()
        assert len(logs) == 1
        assert (logs[0].status, logs[0].idempotency_key) == (
            "success",
            schedule_service.build_idempotency_key(schedule.id, planned),
        )
    raw = run_scheduled_monitor.broker.queues["collection"].get_nowait()
    assert run_scheduled_monitor.broker.queues["collection"].empty()

    # Actor 消费后只创建一个 MonitorRun
    schedule_id, execution_log_id, planned_fire_time_iso = Message.decode(raw).args
    schedule_service.execute_dispatched_monitor_run(
        session_factory,
        schedule_id=schedule_id,
        execution_log_id=execution_log_id,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
    )
    with session_factory() as session:
        count = session.scalar(
            select(func.count())
            .select_from(MonitorRun)
            .where(MonitorRun.triggered_by == schedule.id)
        )
    assert count == 1


def test_execute_schedule_fire_skips_when_project_has_running_run(
    db,
    session_factory,
    schedule_setup,
):
    """项目已有运行中 Run：Handler 只读预检跳过，不投递、不创建 Run。"""
    schedule = _create_schedule(db, schedule_setup["project_id"])
    running_run = MonitorRun(
        run_no="RUNNING-SCHEDULER-JOB-BLOCKER",
        project_id=schedule_setup["project_id"],
        prompt_set_id=schedule_setup["prompt_set"]["id"],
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
    db.add(running_run)
    db.commit()

    _drain_collection_queue()
    _fire_schedule(
        schedule,
        session_factory,
        datetime.now(timezone.utc) - timedelta(seconds=30),
    )

    with session_factory() as session:
        log = session.scalars(select(GeoScheduleExecutionLog)).one()
        assert (log.status, log.skip_reason) == ("skipped", "running_run_exists")
        assert log.subject_type is None
    # 跳过路径不投递任何消息
    assert run_scheduled_monitor.broker.queues["collection"].empty()
    with session_factory() as session:
        runs = session.scalars(
            select(MonitorRun).where(MonitorRun.triggered_by == schedule.id)
        ).all()
        assert runs == []


def test_work_citation_projection_scan_returns_zero_when_disabled(monkeypatch, session_factory):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(WORK_CITATION_PROJECTION_ENABLED=False),
    )
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    assert work_citation_projection_scan_callback(session_factory=session_factory) == 0


def test_work_citation_projection_scan_dispatches_pending_run(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="扫描项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-SCAN",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="pending",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        run_id = run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    assert dispatched == 1
    assert sent[0][0] == run_id
    assert sent[0][1]


def test_work_citation_projection_scan_releases_lease_on_send_failure(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="发送失败项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-SENDFAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="pending",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        run_id = run.id

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("broker down")),
    )

    with pytest.raises(RuntimeError, match="broker down"):
        work_citation_projection_scan_callback(session_factory=session_factory)

    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one()
        assert state.status == "pending"
        assert state.dispatch_token is None
        assert state.lease_until is None


def test_work_citation_projection_scan_leaves_outdated_completed_untouched(
    monkeypatch, session_factory
):
    """统一 Dispatcher：60 秒扫描不再 requeue 版本失配的 completed 状态。

    requeue/补建语义已按设计 §10.3 移交每日 04:00 维护任务；扫描只派发
    pending/过期租约/到期可重试候选，completed 状态保持原样。
    """
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="过期投影项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-STALE-RESCAN",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        # completed 但投影算法版本过期（99）
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="completed",
                projection_version=99,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot="Asia/Shanghai",
                processed_at=datetime(2026, 8, 10, 12, 5, 0),
            )
        )
        db.commit()
        run_id = run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # 版本失配 completed 不属于派发候选：不得投递、不得改状态
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one()
        assert state.status == "completed"
        assert state.dispatch_token is None


def test_work_citation_projection_scan_does_not_requeue_trailing_stale(
    monkeypatch, session_factory
):
    """统一 Dispatcher：60 秒扫描不再重建 stale 状态（移交每日维护）。"""
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="饥饿项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()

        # 前 3 个「当前」completed 状态（BATCH_SIZE 用 3 模拟），末尾 1 个 stale
        for index in range(3):
            run = MonitorRun(
                run_no=f"RUN-CURRENT-{index}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            db.add(run)
            db.flush()
            db.add(
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=run.id,
                    status="completed",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                )
            )
            db.flush()

        stale_run = MonitorRun(
            run_no="RUN-STALE-TRAILING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(stale_run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=stale_run.id,
                status="stale",
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        stale_run_id = stale_run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=3,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # stale 状态不属于派发候选：不得投递、不得改状态（requeue 移交每日维护）
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == stale_run_id
            )
        ).scalar_one()
        assert state.status == "stale"


def test_work_citation_projection_scan_leaves_requeue_candidates_untouched(
    monkeypatch, session_factory
):
    """统一 Dispatcher：大量「当前」completed 状态存在时，扫描不执行 requeue 补偿。

    requeue（stale/版本失配 → pending）已按设计 §10.3 移交每日 04:00 维护任务；
    60 秒扫描的候选 SQL 只命中 pending/过期租约/到期可重试，尾部 stale 与失配
    completed 即使存在也必须保持原样，不允许越界扫描与状态改写。
    """
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="预算边界项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()

        # 前 1003 个均为「当前」completed 状态（BATCH_SIZE=3 → scan_budget=1000，
        # 批次间预算检查最远可越界扫到 id≈1002，尾部候选 id 均在其后）
        current_runs = [
            MonitorRun(
                run_no=f"RUN-BUDGET-CURRENT-{index}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            for index in range(1003)
        ]
        db.add_all(current_runs)
        db.flush()
        db.add_all(
            [
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=run.id,
                    status="completed",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                )
                for run in current_runs
            ]
        )

        # 尾部：1 个可发布 stale + 1 个版本失配 completed（id 均在前 1000 之后）
        trailing_runs = [
            MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            for run_no in ("RUN-BUDGET-STALE", "RUN-BUDGET-OUTDATED")
        ]
        db.add_all(trailing_runs)
        db.flush()
        db.add_all(
            [
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=trailing_runs[0].id,
                    status="stale",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                ),
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=trailing_runs[1].id,
                    status="completed",
                    projection_version=99,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                ),
            ]
        )
        db.commit()
        trailing_run_ids = {run.id for run in trailing_runs}

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=3,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # 尾部 stale 与版本失配 completed 均不属于派发候选：不投递、不改状态
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        statuses = db.execute(
            select(WorkCitationProjectionState.status).where(
                WorkCitationProjectionState.run_id.in_(trailing_run_ids)
            )
        ).scalars().all()
        assert sorted(statuses) == ["completed", "stale"]
