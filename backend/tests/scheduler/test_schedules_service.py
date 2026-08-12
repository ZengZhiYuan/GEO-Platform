"""调度 service 单元测试。"""

from datetime import datetime, timezone

import pytest
from freezegun import freeze_time
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import (
    MonitorRun,
    MonitorSchedule,
    MonitorScheduleExecutionLog,
)
from app.geo_monitoring.schemas import ScheduleCreate, ScheduleUpdate
from app.geo_monitoring.services import schedules as schedule_service


def _create_schedule(db, project_id: int, **overrides) -> MonitorSchedule:
    payload = ScheduleCreate(
        name=overrides.pop("name", "daily-run"),
        cron_expr=overrides.pop("cron_expr", "0 9 * * *"),
        timezone=overrides.pop("timezone", "Asia/Shanghai"),
        misfire_policy=overrides.pop("misfire_policy", "fire_once"),
        enabled=overrides.pop("enabled", True),
    )
    return schedule_service.create_schedule(db, project_id, payload)


def _frequency(name: str, cron_expr: str = "0 9 * * *") -> ScheduleCreate:
    return ScheduleCreate(name=name, cron_expr=cron_expr)


def test_reconcile_same_unordered_collection_does_not_write(db, project_id):
    first = _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")
    second = _create_schedule(db, project_id, name="thu", cron_expr="0 9 * * thu")
    before = [(item.id, item.next_run_at, item.updated_at) for item in (first, second)]

    changed = schedule_service.reconcile_project_schedules(
        db,
        project_id,
        [_frequency("thu", "0 9 * * thu"), _frequency("mon", "0 9 * * mon")],
    )

    db.refresh(first)
    db.refresh(second)
    assert changed is False
    assert [(item.id, item.next_run_at, item.updated_at) for item in (first, second)] == before


def test_reconcile_changed_collection_soft_deletes_old_and_creates_new(db, project_id):
    old = _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")

    changed = schedule_service.reconcile_project_schedules(
        db,
        project_id,
        [_frequency("mon", "0 9 * * thu")],
    )

    db.refresh(old)
    assert changed is True
    assert old.is_deleted is True
    assert old.enabled is False
    assert old.deleted_at is not None
    active = db.execute(
        select(MonitorSchedule).where(
            MonitorSchedule.project_id == project_id,
            MonitorSchedule.is_deleted.is_(False),
        )
    ).scalar_one()
    assert active.id != old.id
    assert active.name == "mon"
    assert active.cron_expr == "0 9 * * thu"
    assert active.enabled is True
    assert active.next_run_at is not None


def test_reconcile_unique_conflict_raises_40904_without_internal_rollback(
    db, project_id
):
    """唯一键竞争：转抛 40904 且不内部 rollback，事务边界归外层统一持有。

    会话 autoflush=False，reconcile 读不到本会话未提交的 phantom 行，插入同名新行
    时撞部分唯一索引触发 IntegrityError；修复点是不在服务内部 rollback，否则
    phantom 代表的"外层无关写入"会在外层捕获异常前被静默清除。
    """
    phantom = MonitorSchedule(
        project_id=project_id,
        name="冲突调度",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        enabled=True,
        misfire_policy="fire_once",
    )
    db.add(phantom)

    with pytest.raises(BusinessException) as exc:
        schedule_service.reconcile_project_schedules(
            db,
            project_id,
            [_frequency("冲突调度", "0 18 * * *")],
        )

    assert exc.value.code == 40904
    # 修复点：内部未回滚——phantom 行仍附着在会话中（内部 rollback 会使属性
    # 访问触发刷新并抛 ObjectDeletedError）
    assert phantom.cron_expr == "0 9 * * *"
    # 外层统一回滚：phantom 与本次协调写入全部撤销，会话可复用
    db.rollback()
    remaining = db.execute(
        select(MonitorSchedule.id).where(MonitorSchedule.project_id == project_id)
    ).scalars().all()
    assert remaining == []


def test_reconcile_validates_all_payloads_before_any_write(db, project_id):
    old = _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")

    with pytest.raises(BusinessException) as exc:
        schedule_service.reconcile_project_schedules(
            db,
            project_id,
            [_frequency("new", "0 9 * * thu"), _frequency("bad", "not-a-cron")],
        )

    assert exc.value.code == 40050
    db.refresh(old)
    assert old.is_deleted is False
    assert old.enabled is True


def test_reconcile_same_name_rebuild_after_soft_delete(db, project_id):
    """软删除旧行后同名新建必须成功：部分唯一索引只约束有效行。"""
    first = _create_schedule(db, project_id, name="nightly", cron_expr="0 9 * * *")

    changed = schedule_service.reconcile_project_schedules(
        db,
        project_id,
        [_frequency("nightly", "0 10 * * *")],
    )

    assert changed is True
    db.refresh(first)
    assert first.is_deleted is True

    second_pass = schedule_service.reconcile_project_schedules(
        db,
        project_id,
        [_frequency("nightly", "0 11 * * *")],
    )
    assert second_pass is True
    active = db.execute(
        select(MonitorSchedule).where(
            MonitorSchedule.project_id == project_id,
            MonitorSchedule.is_deleted.is_(False),
        )
    ).scalar_one()
    assert active.cron_expr == "0 11 * * *"


def test_list_project_monitor_frequencies_returns_static_fields_sorted_by_name(
    db, project_id
):
    _create_schedule(
        db,
        project_id,
        name="thu",
        cron_expr="0 9 * * thu",
        enabled=False,
        misfire_policy="ignore",
    )
    _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")

    items = schedule_service.list_project_monitor_frequencies(db, project_id)

    assert items == [
        {
            "name": "mon",
            "cron_expr": "0 9 * * mon",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "misfire_policy": "fire_once",
        },
        {
            "name": "thu",
            "cron_expr": "0 9 * * thu",
            "timezone": "Asia/Shanghai",
            "enabled": False,
            "misfire_policy": "ignore",
        },
    ]


def test_list_project_monitor_frequencies_excludes_soft_deleted(db, project_id):
    _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")
    _create_schedule(db, project_id, name="thu", cron_expr="0 9 * * thu")
    schedule_service.reconcile_project_schedules(
        db,
        project_id,
        [_frequency("mon", "0 9 * * fri")],
    )

    items = schedule_service.list_project_monitor_frequencies(db, project_id)

    assert [item["name"] for item in items] == ["mon"]


def test_create_schedule_stores_next_run_at_as_shanghai_wall_clock(
    db, project_id, monkeypatch
):
    monkeypatch.setattr(
        "app.geo_monitoring.services.schedules.now_store",
        lambda: datetime(2026, 6, 17, 8, 0, 0),
    )

    schedule = _create_schedule(
        db,
        project_id,
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
    )

    assert schedule.next_run_at == datetime(2026, 6, 17, 9, 0, 0)
    assert schedule.next_run_at.tzinfo is None


def test_shanghai_cron_nine_am_idempotency_key_uses_shanghai_time():
    planned_fire_time_utc = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    key = schedule_service.build_idempotency_key(1, planned_fire_time_utc)

    # 01:00 UTC == 09:00 上海墙钟；幂等键内嵌上海本地时间，与数据表存储时区口径一致
    assert key == "schedule:1:2026-06-17T09:00:00+08:00"
    assert (
        planned_fire_time_utc.astimezone(
            schedule_service.get_zoneinfo("Asia/Shanghai")
        ).isoformat()
        == "2026-06-17T09:00:00+08:00"
    )


@freeze_time("2026-06-17 01:00:00")
def test_compute_next_fire_time_uses_schedule_timezone(db, project_id):
    schedule = _create_schedule(
        db,
        project_id,
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
    )

    assert schedule.next_run_at is not None
    next_at = schedule_service.as_utc(schedule.next_run_at)
    assert next_at is not None
    assert next_at.tzinfo is not None
    assert next_at.astimezone(
        schedule_service.get_zoneinfo("Asia/Shanghai")
    ).hour == 9


@freeze_time("2026-03-08 06:30:00")
def test_compute_next_fire_time_handles_dst_gap(db, project_id):
    schedule = _create_schedule(
        db,
        project_id,
        cron_expr="30 2 * * *",
        timezone="America/New_York",
    )

    assert schedule.next_run_at is not None
    next_at = schedule_service.as_utc(schedule.next_run_at)
    assert next_at is not None
    assert next_at > datetime(2026, 3, 8, 6, 30, tzinfo=timezone.utc)


def test_build_idempotency_key_uses_shanghai_iso(db, project_id):
    planned = datetime(2026, 6, 17, 9, 0, tzinfo=timezone.utc)
    key = schedule_service.build_idempotency_key(42, planned)

    # 09:00 UTC == 17:00 上海墙钟
    assert key == "schedule:42:2026-06-17T17:00:00+08:00"


@freeze_time("2026-06-17 09:00:00")
def test_fire_schedule_creates_run_with_schedule_trigger(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    run = schedule_service.fire_schedule(db, schedule.id, planned)

    assert run.trigger_type == "schedule"
    assert run.triggered_by == schedule.id
    assert run.workflow_mode == "full"
    assert run.collection_source == "molizhishu"
    assert run.result_json["schedule_idempotency_key"].startswith(
        f"schedule:{schedule.id}:"
    )
    assert run.status == "collecting"


@freeze_time("2026-06-17 09:00:00")
def test_fire_schedule_creates_fact_run_with_observation_matrix(
    db, schedule_setup
):
    """调度 Run 事实化：冻结版本、观察矩阵 prompts × platforms。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.repositories.observations import list_observations

    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    run = schedule_service.fire_schedule(db, schedule.id, planned)

    assert run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    assert run.workflow_mode == "full"
    assert run.fact_integrity_status == "pending"
    # schedule_setup 装配 1 prompt × 1 平台（molizhishu_doubao_web）
    assert len(list_observations(db, run.id)) == 1


@freeze_time("2026-06-17 09:00:00")
def test_fire_schedule_is_idempotent_for_same_planned_time(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    first = schedule_service.fire_schedule(db, schedule.id, planned)
    second = schedule_service.fire_schedule(db, schedule.id, planned)

    assert first.id == second.id
    from sqlalchemy import func, select

    count = db.scalar(
        select(func.count())
        .select_from(MonitorRun)
        .where(MonitorRun.triggered_by == schedule.id)
    )
    assert count == 1


@freeze_time("2026-06-17 09:00:00")
def test_fire_schedule_updates_last_and_next_run(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    schedule_service.fire_schedule(db, schedule.id, planned)
    db.refresh(schedule)

    assert schedule.last_run_at is not None
    assert schedule.next_run_at is not None
    assert schedule.next_run_at > schedule.last_run_at


@freeze_time("2026-06-17 09:00:00")
def test_resolve_missed_fire_time_fire_once_returns_latest_only(db, schedule_setup):
    schedule = _create_schedule(
        db,
        schedule_setup["project_id"],
        cron_expr="0 * * * *",
        misfire_policy="fire_once",
    )
    now = datetime(2026, 6, 17, 9, 0, tzinfo=timezone.utc)
    last_run = datetime(2026, 6, 17, 6, 0, tzinfo=timezone.utc)

    missed = schedule_service.resolve_missed_fire_time(schedule, last_run, now)

    assert missed == datetime(2026, 6, 17, 8, 0, tzinfo=timezone.utc)


@freeze_time("2026-06-17 09:00:00")
def test_resolve_missed_fire_time_ignore_returns_none(db, schedule_setup):
    schedule = _create_schedule(
        db,
        schedule_setup["project_id"],
        cron_expr="0 * * * *",
        misfire_policy="ignore",
    )
    now = datetime(2026, 6, 17, 9, 0, tzinfo=timezone.utc)
    last_run = datetime(2026, 6, 17, 6, 0, tzinfo=timezone.utc)

    assert schedule_service.resolve_missed_fire_time(schedule, last_run, now) is None


def test_create_schedule_rejects_invalid_cron(db, project_id):
    with pytest.raises(BusinessException) as exc:
        schedule_service.create_schedule(
            db,
            project_id,
            ScheduleCreate(name="bad", cron_expr="not-a-cron"),
        )

    assert exc.value.code == 40050


def test_create_schedule_rejects_duplicate_name(db, project_id):
    _create_schedule(db, project_id, name="nightly")

    with pytest.raises(BusinessException) as exc:
        _create_schedule(db, project_id, name="nightly")

    assert exc.value.code == 40904


def test_update_schedule_recomputes_next_run(db, project_id):
    with freeze_time("2026-06-17 01:00:00"):
        schedule = _create_schedule(db, project_id, cron_expr="0 9 * * *")
        previous_next = schedule.next_run_at

    with freeze_time("2026-06-17 02:00:00"):
        updated = schedule_service.update_schedule(
            db,
            schedule.id,
            ScheduleUpdate(cron_expr="0 10 * * *"),
        )

    assert updated.next_run_at != previous_next
    next_at = schedule_service.as_utc(updated.next_run_at)
    assert next_at is not None
    assert (
        next_at.astimezone(schedule_service.get_zoneinfo("Asia/Shanghai")).hour
        == 10
    )


def test_set_schedule_enabled(db, project_id):
    schedule = _create_schedule(db, project_id, enabled=True)

    disabled = schedule_service.set_schedule_enabled(db, schedule.id, False)
    assert disabled.enabled is False

    enabled = schedule_service.set_schedule_enabled(db, schedule.id, True)
    assert enabled.enabled is True


def test_fire_schedule_skips_when_project_has_running_run(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    running_run = MonitorRun(
        run_no="RUNNING-SCHEDULE-BLOCKER",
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

    planned = schedule_service.as_utc(schedule.next_run_at)
    result = schedule_service.fire_schedule(db, schedule.id, planned)

    assert result is None
    from sqlalchemy import select

    logs = list(
        db.execute(
            select(MonitorScheduleExecutionLog).where(
                MonitorScheduleExecutionLog.schedule_id == schedule.id
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].status == "skipped"
    assert logs[0].skip_reason == "running_run_exists"
    assert logs[0].blocking_run_id == running_run.id
    assert logs[0].run_id is None
    db.refresh(schedule)
    assert schedule.next_run_at is not None
    assert schedule.next_run_at > schedule.last_run_at if schedule.last_run_at else True


def test_fire_schedule_ignores_terminal_run_with_pending_tracking(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    blocker = MonitorRun(
        run_no="TERMINAL-PENDING-TRACKING",
        project_id=schedule_setup["project_id"],
        prompt_set_id=schedule_setup["prompt_set"]["id"],
        prompt_set_version="v1",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        citation_tracking_status="pending",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["deepseek"],
        expected_query_count=1,
        total_tasks=1,
    )
    db.add(blocker)
    db.commit()

    result = schedule_service.fire_schedule(
        db, schedule.id, schedule_service.as_utc(schedule.next_run_at)
    )

    assert result is not None
    assert result.id != blocker.id
    log = db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.schedule_id == schedule.id
        )
    ).scalar_one()
    assert log.status == "success"
    assert log.run_id == result.id
    assert log.blocking_run_id is None


def test_fire_schedule_writes_success_execution_log(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    run = schedule_service.fire_schedule(db, schedule.id, planned)

    from sqlalchemy import select

    log = db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.schedule_id == schedule.id
        )
    ).scalar_one()
    assert log.status == "success"
    assert log.run_id == run.id
    assert log.idempotency_key == run.result_json["schedule_idempotency_key"]
    assert log.finished_at is not None


def test_fire_schedule_reuses_execution_log_for_same_planned_time(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    first = schedule_service.fire_schedule(db, schedule.id, planned)
    second = schedule_service.fire_schedule(db, schedule.id, planned)

    assert second.id == first.id
    from sqlalchemy import select

    logs = list(
        db.execute(
            select(MonitorScheduleExecutionLog).where(
                MonitorScheduleExecutionLog.schedule_id == schedule.id
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].status == "success"


def test_fire_schedule_pre_commit_failure_leaves_no_orphan_run(
    db, schedule_setup, monkeypatch
):
    """Pre-commit failure inside _create_scheduled_run must not persist an orphan
    pending Run; otherwise _find_running_project_run would permanently skip every
    subsequent scheduled fire for the project."""
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated run-creation failure")

    # 在观察矩阵创建阶段注入失败：此时 Run 已 flush 但未提交，事务回滚应清除孤儿 Run。
    # 不能在更晚的 compute_next_fire_time 处注入——矩阵创建会经号段生成器在共享连接上
    # 隐式提交外层事务（SQLite StaticPool 单连接制品），回滚无法再清除 Run。
    monkeypatch.setattr(
        "app.geo_monitoring.repositories.observations.create_observation_matrix", boom
    )

    with pytest.raises(RuntimeError):
        schedule_service.fire_schedule(db, schedule.id, planned)

    from sqlalchemy import select

    # No orphaned Run survives the failure path.
    runs = list(
        db.execute(
            select(MonitorRun).where(MonitorRun.triggered_by == schedule.id)
        )
        .scalars()
        .all()
    )
    assert runs == []
    # A failed execution log is recorded instead.
    log = db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.schedule_id == schedule.id
        )
    ).scalar_one()
    assert log.status == "failed"
    assert log.error_code == "RuntimeError"
    assert log.run_id is None
    # Next fire for the same planned time is NOT blocked by an orphan pending run.
    monkeypatch.undo()
    run2 = schedule_service.fire_schedule(db, schedule.id, planned)
    assert run2 is not None
    assert run2.status in ("pending", "collecting")


def test_fire_schedule_post_commit_enqueue_failure_keeps_run_collecting(
    db, schedule_setup, monkeypatch
):
    """Post-commit enqueue failure must NOT mark the Run 'failed'. By the time
    _start_observation_collection raises, it has already committed the Run as
    'collecting' and some observations may already be in the broker; the worker
    may still consume them and write results. Marking the Run 'failed' would
    create the inconsistent "failed Run keeps producing collection results"
    state. Keep the Run 'collecting' (its true state) and record the enqueue
    failure on the execution log for audit."""
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    def simulated_partial_enqueue_failure(db_arg, run_id):
        # 模拟真实 _start_observation_collection：先把 Run 提交为 collecting，再在入队阶段失败
        # （部分消息可能已进入 broker）。
        from app.geo_monitoring.services.runs import get_run

        run = get_run(db_arg, run_id)
        run.status = "collecting"
        run.collection_status = "running"
        db_arg.commit()
        raise RuntimeError("simulated broker failure mid-enqueue")

    monkeypatch.setattr(
        "app.geo_monitoring.services.runs._start_observation_collection",
        simulated_partial_enqueue_failure,
    )

    with pytest.raises(RuntimeError):
        schedule_service.fire_schedule(db, schedule.id, planned)

    db.rollback()  # 清掉异常路径上残留的 session 状态
    from sqlalchemy import select

    run = db.execute(
        select(MonitorRun).where(MonitorRun.triggered_by == schedule.id)
    ).scalar_one()
    # Codex P1 修复：Run 保持 collecting，不得改成 failed。
    assert run.status == "collecting"
    log = db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.schedule_id == schedule.id
        )
    ).scalar_one()
    # 入队失败仍如实记入执行日志，供运维审计。
    assert log.status == "failed"
    assert log.run_id == run.id
    assert log.error_code == "RuntimeError"


def test_fire_schedule_repeated_pre_commit_failure_reuses_failed_log(
    db, schedule_setup, monkeypatch
):
    """A second pre-commit failure at the same planned slot must not raise
    IntegrityError from re-inserting a failed log with the same idempotency_key;
    the existing failed log is updated in place."""
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated persistent failure")

    monkeypatch.setattr(
        "app.geo_monitoring.repositories.observations.create_observation_matrix", boom
    )

    with pytest.raises(RuntimeError):
        schedule_service.fire_schedule(db, schedule.id, planned)
    with pytest.raises(RuntimeError):
        schedule_service.fire_schedule(db, schedule.id, planned)

    from sqlalchemy import select

    logs = list(
        db.execute(
            select(MonitorScheduleExecutionLog).where(
                MonitorScheduleExecutionLog.schedule_id == schedule.id
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 1  # 复用，不是重复插入
    assert logs[0].status == "failed"
    assert logs[0].error_code == "RuntimeError"


def test_fire_schedule_inherits_project_provider_screenshot(db, schedule_setup):
    from app.geo_monitoring.models import MonitorProject

    schedule = _create_schedule(db, schedule_setup["project_id"])
    project = db.get(MonitorProject, schedule_setup["project_id"])
    project.provider_screenshot = 1
    db.commit()

    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)
    run = schedule_service.fire_schedule(db, schedule.id, planned)

    assert run.provider_screenshot == 1
