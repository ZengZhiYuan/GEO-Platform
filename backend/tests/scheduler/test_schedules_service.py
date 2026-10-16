"""调度 service 单元测试。"""

from datetime import datetime, timezone

import pytest
from freezegun import freeze_time
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.schemas import ScheduleCreate, ScheduleUpdate
from app.geo_monitoring.services import schedules as schedule_service
from app.models.schedule import GeoSchedule


def _create_schedule(db, project_id: int, **overrides) -> GeoSchedule:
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
        select(GeoSchedule).where(
            GeoSchedule.scope_id == project_id,
            GeoSchedule.is_deleted.is_(False),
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
    phantom = GeoSchedule(
        scope_id=project_id,
        scope_type="project",
        managed_by="project",
        task_class="business",
        task_type="monitor_run",
        trigger_type="cron",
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
        select(GeoSchedule.id).where(GeoSchedule.scope_id == project_id)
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
        select(GeoSchedule).where(
            GeoSchedule.scope_id == project_id,
            GeoSchedule.is_deleted.is_(False),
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


def test_create_schedule_stores_next_run_at_as_utc(
    db, project_id, monkeypatch
):
    monkeypatch.setattr(
        "app.geo_monitoring.services.schedules.now_store",
        lambda: datetime(2026, 6, 17, 8, 0, tzinfo=timezone.utc),
    )

    schedule = _create_schedule(
        db,
        project_id,
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
    )

    # SQLite 会在读回时移除 tzinfo，先归一后断言绝对时间。
    assert schedule_service.as_utc(schedule.next_run_at) == datetime(
        2026, 6, 18, 1, 0, tzinfo=timezone.utc
    )


def test_shanghai_cron_nine_am_idempotency_key_uses_utc_store_time():
    planned_fire_time_utc = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)

    key = schedule_service.build_idempotency_key(1, planned_fire_time_utc)

    # 01:00 UTC == 09:00 上海墙钟；幂等键使用 UTC 存储时刻。
    assert key == "schedule:1:2026-06-17T01:00:00+00:00"


@freeze_time("2026-06-17 01:00:00")
def test_create_schedule_provisional_next_run_uses_schedule_timezone(db, project_id):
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
def test_create_schedule_provisional_next_run_handles_dst_gap(db, project_id):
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


def test_build_idempotency_key_uses_utc_iso(db, project_id):
    planned = datetime(2026, 6, 17, 9, 0, tzinfo=timezone.utc)
    key = schedule_service.build_idempotency_key(42, planned)

    assert key == "schedule:42:2026-06-17T09:00:00+00:00"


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


# ---------- Task 7：通用 GeoSchedule 分类列、平台任务隔离与白名单 ----------


def _platform_schedule(db, **overrides) -> GeoSchedule:
    """构造 global 平台调度行：tenant_id=NULL，不关联任何项目。"""
    row = GeoSchedule(
        code="platform.skeleton_reconcile",
        name="平台骨架协调",
        task_class="system",
        task_type="skeleton_reconciliation",
        scope_type="platform",
        scope_id=None,
        managed_by="platform",
        trigger_type="interval",
        interval_seconds=60,
        timezone=None,
        anchor_at=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        task_payload={},
        enabled=True,
        misfire_policy="fire_once",
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    db.add(row)
    db.commit()
    return row


def test_project_schedule_create_sets_generic_project_scope(db, project_id):
    schedule = _create_schedule(
        db, project_id, name="daily", cron_expr="0 9 * * *"
    )

    assert (schedule.scope_type, schedule.scope_id) == ("project", project_id)
    assert (
        schedule.managed_by,
        schedule.task_class,
        schedule.task_type,
        schedule.trigger_type,
    ) == ("project", "business", "monitor_run", "cron")
    assert schedule.code is None and schedule.task_payload == {}


def test_get_schedule_returns_404_for_platform_row(db, project_id):
    platform = _platform_schedule(db)

    with pytest.raises(BusinessException) as exc:
        schedule_service.get_schedule(db, platform.id)

    assert exc.value.code == 40400
    # 显式守卫消息：不是依赖 project_id=NULL 偶然 fail-closed 的租户/项目缺失路径
    assert exc.value.message == "监测调度不存在"


def test_list_schedules_excludes_platform_rows(db, project_id):
    platform = _platform_schedule(db)

    items, total = schedule_service.list_schedules(
        db, project_id=project_id, page=1, page_size=10
    )

    assert total == 0
    assert all(item.id != platform.id for item in items)


def test_list_project_monitor_frequencies_excludes_platform_rows(db, project_id):
    _platform_schedule(db)

    assert schedule_service.list_project_monitor_frequencies(db, project_id) == []


def test_set_schedule_enabled_invalid_cron_returns_40050(db, project_id):
    # 存量非法行：绕过校验直插（模拟滚动期遗留数据），启用时须返回业务错误而非 500
    row = GeoSchedule(
        scope_id=project_id,
        scope_type="project",
        managed_by="project",
        task_class="business",
        task_type="monitor_run",
        trigger_type="cron",
        name="非法 cron 存量行",
        cron_expr="not-a-cron",
        timezone="Asia/Shanghai",
        enabled=False,
        misfire_policy="fire_once",
        task_payload={},
    )
    db.add(row)
    db.commit()

    with pytest.raises(BusinessException) as exc:
        schedule_service.set_schedule_enabled(db, row.id, True)

    assert exc.value.code == 40050


def test_set_schedule_enabled_invalid_timezone_returns_40051(db, project_id):
    row = GeoSchedule(
        scope_id=project_id,
        scope_type="project",
        managed_by="project",
        task_class="business",
        task_type="monitor_run",
        trigger_type="cron",
        name="非法时区存量行",
        cron_expr="0 9 * * *",
        timezone="Not/AZone",
        enabled=False,
        misfire_policy="fire_once",
        task_payload={},
    )
    db.add(row)
    db.commit()

    with pytest.raises(BusinessException) as exc:
        schedule_service.set_schedule_enabled(db, row.id, True)

    assert exc.value.code == 40051


def test_project_schedule_mutable_fields_whitelist_matches_client_schema():
    assert schedule_service.PROJECT_SCHEDULE_MUTABLE_FIELDS == frozenset(
        {"name", "cron_expr", "timezone", "enabled", "misfire_policy"}
    )
    classification_fields = {
        "code",
        "task_class",
        "task_type",
        "scope_type",
        "scope_id",
        "managed_by",
        "trigger_type",
        "task_payload",
        "anchor_at",
    }
    assert schedule_service.PROJECT_SCHEDULE_MUTABLE_FIELDS.isdisjoint(
        classification_fields
    )


def test_update_schedule_preserves_classification_fields(db, project_id):
    schedule = _create_schedule(db, project_id, name="before")

    updated = schedule_service.update_schedule(
        db, schedule.id, ScheduleUpdate(name="after")
    )

    assert updated.name == "after"
    assert (updated.scope_type, updated.scope_id, updated.managed_by) == (
        "project",
        project_id,
        "project",
    )
    assert (updated.task_class, updated.task_type, updated.trigger_type) == (
        "business",
        "monitor_run",
        "cron",
    )
    assert updated.code is None
    assert updated.task_payload == {}
