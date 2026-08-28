"""通用字段视图、Trigger 与配置指纹测试（Task 2）。

覆盖：Cron/Interval Trigger 构建与互斥校验、派生配置指纹（payload 递归键排序、
UTC ISO-8601、静态字段变化）、misfire 策略、next_run_at 纯函数（Interval
anchor 网格与相位保留/重置）。
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.scheduler.trigger import (
    InvalidScheduleConfig,
    ScheduleConfigView,
    build_misfire_options,
    build_schedule_trigger,
    compute_config_fingerprint,
    compute_next_run_at,
)


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def cron_view(next_run_at=None, **overrides) -> ScheduleConfigView:
    # next_run_at 是运行态字段，不属于视图（指纹比较的基线参数）
    base = dict(
        id=1,
        code=None,
        name="daily",
        task_class="business",
        task_type="monitor_run",
        scope_type="project",
        scope_id=7,
        managed_by="project",
        trigger_type="cron",
        cron_expr="0 9 * * *",
        interval_seconds=None,
        timezone="Asia/Shanghai",
        anchor_at=None,
        task_payload={},
        enabled=True,
        misfire_policy="fire_once",
    )
    base.update(overrides)
    return ScheduleConfigView(**base)


def interval_view(anchor_at, seconds, **overrides) -> ScheduleConfigView:
    base = dict(
        id=2,
        code="skeleton.reconciliation",
        name="reconcile",
        task_class="system",
        task_type="skeleton_reconciliation",
        scope_type="global",
        scope_id=None,
        managed_by="platform",
        trigger_type="interval",
        cron_expr=None,
        interval_seconds=seconds,
        timezone=None,
        anchor_at=anchor_at,
        task_payload={},
        enabled=True,
        misfire_policy="fire_once",
    )
    base.update(overrides)
    return ScheduleConfigView(**base)


def test_interval_uses_anchor_and_has_no_timezone():
    view = interval_view(anchor_at=datetime(2026, 8, 26, tzinfo=timezone.utc), seconds=60)
    trigger = build_schedule_trigger(view)
    assert trigger.start_date == view.anchor_at
    assert trigger.interval.total_seconds() == 60


def test_runtime_fields_do_not_change_fingerprint():
    before = compute_config_fingerprint(cron_view(next_run_at=None))
    after = compute_config_fingerprint(cron_view(next_run_at=utc(2026, 8, 27)))
    assert before == after


def test_display_name_does_not_change_fingerprint():
    before = compute_config_fingerprint(cron_view())
    after = compute_config_fingerprint(cron_view(name="renamed"))
    assert before == after


def test_payload_recursive_key_sorting_is_stable():
    first = compute_config_fingerprint(
        cron_view(task_payload={"b": 1, "a": {"d": 2, "c": 3}})
    )
    second = compute_config_fingerprint(
        cron_view(task_payload={"a": {"c": 3, "d": 2}, "b": 1})
    )
    assert first == second
    changed = compute_config_fingerprint(
        cron_view(task_payload={"a": {"c": 3, "d": 9}, "b": 1})
    )
    assert first != changed


def test_fingerprint_uses_utc_iso_datetime():
    aware = interval_view(anchor_at=utc(2026, 8, 26), seconds=60)
    naive = interval_view(anchor_at=datetime(2026, 8, 26), seconds=60)
    assert compute_config_fingerprint(aware) == compute_config_fingerprint(naive)
    later = interval_view(anchor_at=utc(2026, 8, 27), seconds=60)
    assert compute_config_fingerprint(aware) != compute_config_fingerprint(later)


@pytest.mark.parametrize(
    "field, value",
    [
        ("cron_expr", "0 10 * * *"),
        ("timezone", "America/New_York"),
        ("enabled", False),
        ("misfire_policy", "ignore"),
        ("task_class", "system"),
        ("task_type", "optimization_analysis"),
        ("scope_type", "global"),
        ("scope_id", 8),
        ("managed_by", "platform"),
        ("anchor_at", utc(2026, 8, 26)),
    ],
)
def test_any_static_field_change_changes_fingerprint(field, value):
    base = compute_config_fingerprint(cron_view())
    changed = compute_config_fingerprint(cron_view(**{field: value}))
    assert base != changed


def test_cron_trigger_rejects_interval_fields():
    with pytest.raises(InvalidScheduleConfig, match="invalid_cron_trigger"):
        build_schedule_trigger(cron_view(interval_seconds=60))
    with pytest.raises(InvalidScheduleConfig, match="invalid_cron_trigger"):
        build_schedule_trigger(cron_view(anchor_at=utc(2026, 8, 26)))
    with pytest.raises(InvalidScheduleConfig, match="invalid_cron_trigger"):
        build_schedule_trigger(cron_view(timezone=None))
    with pytest.raises(InvalidScheduleConfig, match="invalid_cron_trigger"):
        build_schedule_trigger(cron_view(cron_expr=None))


def test_interval_trigger_rejects_cron_fields():
    with pytest.raises(InvalidScheduleConfig, match="invalid_interval_trigger"):
        build_schedule_trigger(
            interval_view(anchor_at=utc(2026, 8, 26), seconds=60, timezone="Asia/Shanghai")
        )
    with pytest.raises(InvalidScheduleConfig, match="invalid_interval_trigger"):
        build_schedule_trigger(
            interval_view(anchor_at=utc(2026, 8, 26), seconds=60, cron_expr="0 9 * * *")
        )
    with pytest.raises(InvalidScheduleConfig, match="invalid_interval_trigger"):
        build_schedule_trigger(interval_view(anchor_at=utc(2026, 8, 26), seconds=0))
    with pytest.raises(InvalidScheduleConfig, match="invalid_interval_trigger"):
        build_schedule_trigger(interval_view(anchor_at=None, seconds=60))


def test_unknown_trigger_type_rejected():
    with pytest.raises(InvalidScheduleConfig, match="invalid_trigger_type"):
        build_schedule_trigger(cron_view(trigger_type="unknown"))


def test_misfire_options_ignore_still_coalesces():
    assert build_misfire_options("ignore") == {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 1,
    }


def test_misfire_options_fire_once_has_one_hour_grace():
    assert build_misfire_options("fire_once") == {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 3600,
    }


def test_misfire_options_reject_unknown_policy():
    with pytest.raises(InvalidScheduleConfig, match="invalid_misfire_policy"):
        build_misfire_options("unknown")


def test_cron_next_run_returns_utc_instant():
    view = cron_view(cron_expr="0 9 * * *", timezone="Asia/Shanghai")
    # 00:30 UTC == 08:30 上海墙钟，下一次 09:00 上海 == 01:00 UTC（当日）
    next_run = compute_next_run_at(view, utc(2026, 8, 26, 0, 30))
    assert next_run.tzinfo is not None
    assert next_run == utc(2026, 8, 26, 1, 0)


def test_never_firing_cron_raises_no_next_fire_time():
    """永不触发的 cron（2 月 30 日）必须抛 InvalidScheduleConfig，不能猜测槽位。"""
    view = cron_view(cron_expr="0 0 30 2 *", timezone="Asia/Shanghai")
    with pytest.raises(InvalidScheduleConfig, match="no_next_fire_time"):
        compute_next_run_at(view, utc(2026, 8, 26, 0, 30))


def test_interval_next_run_aligns_to_anchor_grid():
    view = interval_view(anchor_at=utc(2026, 8, 26, 0, 0), seconds=60)
    assert compute_next_run_at(view, utc(2026, 8, 26, 0, 0, 30)) == utc(
        2026, 8, 26, 0, 1
    )


def test_interval_phase_preserved_when_only_interval_changes():
    """改周期但保留旧 anchor：新网格仍从旧 anchor 起算，相位显式保留。"""
    anchor = utc(2026, 8, 26, 0, 0)
    before = interval_view(anchor_at=anchor, seconds=60)
    after = interval_view(anchor_at=anchor, seconds=120)
    now = utc(2026, 8, 26, 0, 0, 30)
    assert compute_next_run_at(before, now) == utc(2026, 8, 26, 0, 1)
    assert compute_next_run_at(after, now) == utc(2026, 8, 26, 0, 2)


def test_interval_reset_anchor_changes_phase():
    """改周期默认重置 anchor 为生效时刻：新网格从生效时刻起算，与保留旧 anchor 相位不同。"""
    anchor = utc(2026, 8, 26, 0, 0)
    preserved = interval_view(anchor_at=anchor, seconds=120)
    reset = interval_view(anchor_at=utc(2026, 8, 26, 0, 0, 30), seconds=120)
    now = utc(2026, 8, 26, 0, 0, 30)
    assert compute_next_run_at(preserved, now) == utc(2026, 8, 26, 0, 2)
    assert compute_next_run_at(reset, now) == utc(2026, 8, 26, 0, 0, 30)
    assert compute_next_run_at(preserved, now) != compute_next_run_at(reset, now)


def test_view_is_frozen_and_payload_read_only():
    from dataclasses import FrozenInstanceError

    row = SimpleNamespace(
        id=1, code=None, name="daily", task_class="business",
        task_type="monitor_run", scope_type="project", scope_id=7,
        managed_by="project", trigger_type="cron", cron_expr="0 9 * * *",
        interval_seconds=None, timezone="Asia/Shanghai", anchor_at=None,
        task_payload={"a": 1}, enabled=True, misfire_policy="fire_once",
    )
    view = ScheduleConfigView.from_model(row)
    with pytest.raises(FrozenInstanceError):
        view.cron_expr = "0 10 * * *"  # type: ignore[misc]
    with pytest.raises(TypeError):
        view.task_payload["a"] = 2  # type: ignore[index]
