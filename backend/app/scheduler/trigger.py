"""Cron/Interval Trigger 校验、构建、配置指纹与 next_run_at 纯函数。

本模块是调度触发配置计算的单一事实来源：写 Service 的 provisional ``next_run_at``、
同步器的权威校正都通过这里同一个纯函数计算，绝不读 APScheduler Job 的
``next_run_time``。``ScheduleConfigView`` 是调度行在进程内的只读投影：只复制
通用列，不提供旧监测列 fallback（0054 后旧列已物理删除）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.timezone import as_utc
from app.models.schedule import GeoSchedule


class InvalidScheduleConfig(Exception):
    """调度配置非法（Trigger 组合、misfire 策略校验失败）。"""


@dataclass(frozen=True, slots=True)
class ScheduleConfigView:
    """调度行通用字段只读投影（无旧监测列 fallback；0052 后分类列均 NOT NULL）。"""

    id: int
    code: str | None
    name: str
    task_class: str
    task_type: str
    scope_type: str
    scope_id: int | None
    managed_by: str
    trigger_type: str
    cron_expr: str | None
    interval_seconds: int | None
    timezone: str | None
    anchor_at: datetime | None
    task_payload: Mapping[str, object]
    enabled: bool
    misfire_policy: str

    @classmethod
    def from_model(cls, row: GeoSchedule) -> "ScheduleConfigView":
        return cls(
            id=row.id,
            code=row.code,
            name=row.name,
            task_class=row.task_class,
            task_type=row.task_type,
            scope_type=row.scope_type,
            scope_id=row.scope_id,
            managed_by=row.managed_by,
            trigger_type=row.trigger_type,
            cron_expr=row.cron_expr,
            interval_seconds=row.interval_seconds,
            timezone=row.timezone,
            anchor_at=row.anchor_at,
            task_payload=MappingProxyType(dict(row.task_payload or {})),
            enabled=bool(row.enabled),
            misfire_policy=row.misfire_policy,
        )


FINGERPRINT_FIELDS = (
    "task_class", "task_type", "scope_type", "scope_id", "managed_by",
    "trigger_type", "cron_expr", "interval_seconds", "timezone", "anchor_at",
    "task_payload", "enabled", "misfire_policy",
)


def build_misfire_options(policy: str) -> dict[str, int | bool]:
    if policy == "ignore":
        return {"coalesce": True, "max_instances": 1, "misfire_grace_time": 1}
    if policy == "fire_once":
        return {"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600}
    raise InvalidScheduleConfig("invalid_misfire_policy")


def build_schedule_trigger(view: ScheduleConfigView):
    if view.trigger_type == "cron":
        if not view.cron_expr or not view.timezone or view.interval_seconds is not None or view.anchor_at is not None:
            raise InvalidScheduleConfig("invalid_cron_trigger")
        return CronTrigger.from_crontab(view.cron_expr, timezone=ZoneInfo(view.timezone))
    if view.trigger_type == "interval":
        if not view.interval_seconds or view.interval_seconds <= 0 or view.anchor_at is None or view.cron_expr is not None or view.timezone is not None:
            raise InvalidScheduleConfig("invalid_interval_trigger")
        return IntervalTrigger(seconds=view.interval_seconds, start_date=as_utc(view.anchor_at), timezone=timezone.utc)
    raise InvalidScheduleConfig("invalid_trigger_type")


def compute_next_run_at(view: ScheduleConfigView, now: datetime) -> datetime:
    trigger = build_schedule_trigger(view)
    next_fire = trigger.get_next_fire_time(None, as_utc(now))
    if next_fire is None:
        raise InvalidScheduleConfig("no_next_fire_time")
    return as_utc(next_fire)


def _canonical_jsonable(value: object) -> object:
    """将配置值递归归一化：Mapping 递归排序、datetime 统一 UTC ISO-8601。"""
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_jsonable(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return as_utc(value).isoformat()
    return value


def compute_config_fingerprint(view: ScheduleConfigView) -> str:
    values = {
        field: _canonical_jsonable(getattr(view, field))
        for field in FINGERPRINT_FIELDS
    }
    encoded = json.dumps(
        values, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
