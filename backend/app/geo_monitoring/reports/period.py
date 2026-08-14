"""周期报告类型、固定 Cron 规范与自然周期边界计算。

DB 时间点统一存储为 UTC aware 时间；周期报表仍按固定业务时区
``Asia/Shanghai`` 划分自然周期。
所有边界均为左闭右开：``[period_start, period_end)``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.timezone import from_store, to_store

PERIODIC_REPORT_TYPES = ("weekly", "monthly", "quarterly", "yearly")
PERIODIC_REPORT_TIMEZONE = "Asia/Shanghai"


@dataclass(frozen=True)
class PeriodicJobSpec:
    """单个固定周期 Cron 任务规范。"""

    report_type: str
    job_id: str
    hour: int
    minute: int
    # None 表示 APScheduler 的「每」（不限）
    day_of_week: str | None = None
    day: str | int | None = None
    month: str | int | None = None


# 四个固定系统 Cron：错峰触发（02/03/04/05），时区 Asia/Shanghai。
PERIODIC_REPORT_JOB_SPECS: tuple[PeriodicJobSpec, ...] = (
    PeriodicJobSpec(
        "weekly", "periodic_report:weekly", hour=2, minute=0, day_of_week="mon"
    ),
    PeriodicJobSpec(
        "monthly", "periodic_report:monthly", hour=3, minute=0, day=1
    ),
    PeriodicJobSpec(
        "quarterly",
        "periodic_report:quarterly",
        hour=4,
        minute=0,
        day=1,
        month="1,4,7,10",
    ),
    PeriodicJobSpec(
        "yearly", "periodic_report:yearly", hour=5, minute=0, day=1, month=1
    ),
)


def _quarter_start_month(month: int) -> int:
    """季度首月（1/4/7/10）。"""
    return ((month - 1) // 3) * 3 + 1


def compute_previous_period(
    report_type: str, moment: datetime
) -> tuple[datetime, datetime]:
    """计算 ``report_type`` 在 ``moment`` 之前的上一个自然周期左闭右开边界。

    ``moment`` 为 UTC aware store 时间。返回的 ``(period_start, period_end)`` 是 UTC
    aware 时间，但周期边界按 ``PERIODIC_REPORT_TIMEZONE`` 的自然日计算。
    """
    if report_type not in PERIODIC_REPORT_TYPES:
        raise ValueError(f"unsupported periodic report_type: {report_type}")
    aware = _as_period_timezone(moment)

    if report_type == "weekly":
        # 本周一 00:00 → 上周一 00:00
        end = (aware - timedelta(days=aware.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = end - timedelta(weeks=1)
    elif report_type == "monthly":
        # 本月 1 日 00:00 → 上月 1 日 00:00
        end = aware.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start = (end - timedelta(days=1)).replace(day=1)
    elif report_type == "quarterly":
        # 本季度首月 1 日 00:00 → 上季度首月 1 日 00:00
        qsm = _quarter_start_month(aware.month)
        end = aware.replace(
            month=qsm, day=1, hour=0, minute=0, second=0, microsecond=0
        )
        prev_qsm = qsm - 3
        if prev_qsm <= 0:
            start = aware.replace(
                year=aware.year - 1,
                month=prev_qsm + 12,
                day=1,
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
        else:
            start = aware.replace(
                month=prev_qsm, day=1, hour=0, minute=0, second=0, microsecond=0
            )
    else:  # yearly
        end = aware.replace(
            month=1, day=1, hour=0, minute=0, second=0, microsecond=0
        )
        start = end.replace(year=aware.year - 1)

    return to_store(start), to_store(end)


def is_natural_period(
    report_type: str, period_start: datetime, period_end: datetime
) -> bool:
    """校验 ``(period_start, period_end)`` 是否为 ``report_type`` 的合法自然周期。

    判定方式：以 ``period_end`` 为基准重算期望起点，与传入 ``period_start`` 比较。
    """
    expected_start, expected_end = compute_previous_period(report_type, period_end)
    return (
        expected_start == _to_store_period_boundary(period_start)
        and expected_end == _to_store_period_boundary(period_end)
    )


def _as_period_timezone(value: datetime) -> datetime:
    zone = ZoneInfo(PERIODIC_REPORT_TIMEZONE)
    if value.tzinfo is None:
        # 仅用于历史服务调用和 SQLite 测试：旧周期边界按业务时区解释。
        return value.replace(tzinfo=zone)
    return value.astimezone(zone)


def _to_store_period_boundary(value: datetime) -> datetime:
    return to_store(_as_period_timezone(value))
