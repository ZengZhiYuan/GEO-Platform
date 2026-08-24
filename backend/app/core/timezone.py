"""进程级时区与数据表存储时区工具。"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

STORE_TIMEZONE = "UTC"
DEFAULT_APP_TIMEZONE = STORE_TIMEZONE

_app_zoneinfo: ZoneInfo | None = None


def validate_timezone_name(tz_name: str) -> str:
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"timezone is invalid: {tz_name}") from exc
    return tz_name


def configure_process_timezone(tz_name: str) -> ZoneInfo:
    """声明并应用进程默认时区（Linux 下同步 TZ 环境变量）。"""
    global _app_zoneinfo
    validate_timezone_name(tz_name)
    os.environ["TZ"] = tz_name
    if hasattr(time, "tzset"):
        time.tzset()
    _app_zoneinfo = ZoneInfo(tz_name)
    logger.info("application timezone configured: %s", tz_name)
    return _app_zoneinfo


def get_store_timezone() -> tzinfo:
    """返回固定的数据表存储时区（不可通过配置修改）。"""
    return timezone.utc


def now_store() -> datetime:
    """返回用于写入数据表的 UTC aware 时间。"""
    return datetime.now(timezone.utc)


def to_store(value: datetime) -> datetime:
    """将 aware datetime 归一化为数据表存储用的 UTC 时间。"""
    if value.tzinfo is None:
        # SQLite 测试库不保留 timezone=True 的 tzinfo；兼容其读取结果。
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def from_store(value: datetime) -> datetime:
    """将数据表中的 aware 时间归一化为 UTC。"""
    if value.tzinfo is None:
        # PostgreSQL 生产表完成迁移后不会经过该分支；仅兼容 SQLite 测试库。
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """将存储时区时间统一转为 UTC aware。"""
    return from_store(value)


def now_utc() -> datetime:
    """返回带时区的当前 UTC 时间（供 TIMESTAMPTZ 列默认值使用）。"""
    return datetime.now(timezone.utc)


def store_to_utc(value: datetime) -> datetime:
    """将存储时间统一转为 aware UTC（写 TIMESTAMPTZ）。

    迁移完成后所有列均为 timestamptz：aware 值直接归一化到 UTC；
    SQLite 测试库不保留 tzinfo，naive 值视为已按 UTC 写入。
    """
    return from_store(value).astimezone(timezone.utc)


def require_utc_datetime(value: datetime) -> datetime:
    """校验 API 时间输入为带 UTC 偏移的时间点。"""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include UTC offset Z or +00:00")
    if value.utcoffset() != timedelta(0):
        raise ValueError("datetime must use UTC offset Z or +00:00")
    return value.astimezone(timezone.utc)


def format_utc_datetime(value: datetime) -> str:
    """将数据库时间以 RFC 3339 UTC ``Z`` 格式输出。"""
    return from_store(value).isoformat().replace("+00:00", "Z")
