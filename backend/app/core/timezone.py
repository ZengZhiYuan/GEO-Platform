"""进程级时区与数据表存储时区工具。"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

STORE_TIMEZONE = "Asia/Shanghai"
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


def get_store_timezone() -> ZoneInfo:
    """返回固定的数据表存储时区（不可通过配置修改）。"""
    return ZoneInfo(STORE_TIMEZONE)


def now_store() -> datetime:
    """返回用于写入数据表的 naive 本地墙钟时间。"""
    return datetime.now(get_store_timezone()).replace(tzinfo=None)


def to_store(value: datetime) -> datetime:
    """将任意 datetime 转为数据表存储用的 naive 墙钟时间。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(get_store_timezone()).replace(tzinfo=None)


def from_store(value: datetime) -> datetime:
    """将数据表中的 naive 时间解释为存储时区的 aware datetime。"""
    store_tz = get_store_timezone()
    if value.tzinfo is None:
        return value.replace(tzinfo=store_tz)
    return value.astimezone(store_tz)


def as_utc(value: datetime) -> datetime:
    """将存储时区时间统一转为 UTC aware。"""
    return from_store(value).astimezone(timezone.utc)
