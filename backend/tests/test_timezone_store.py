"""数据表存储时区工具测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.core.timezone import (
    configure_process_timezone,
    from_store,
    get_store_timezone,
    now_store,
    to_store,
)


@pytest.fixture(autouse=True)
def _reset_store_timezone():
    configure_process_timezone("Asia/Shanghai")
    yield
    configure_process_timezone("Asia/Shanghai")


def test_get_store_timezone_is_fixed_shanghai():
    configure_process_timezone("Asia/Shanghai")

    assert get_store_timezone().key == "Asia/Shanghai"


def test_get_store_timezone_ignores_process_timezone_override():
    configure_process_timezone("UTC")

    assert get_store_timezone().key == "Asia/Shanghai"


def test_now_store_returns_naive_shanghai_wall_clock(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            assert tz.key == "Asia/Shanghai"
            return cls(2026, 7, 2, 15, 30, 45, tzinfo=tz)

    monkeypatch.setattr("app.core.timezone.datetime", FixedDatetime)

    assert now_store() == datetime(2026, 7, 2, 15, 30, 45)


def test_to_store_converts_utc_aware_to_shanghai_naive():
    utc_moment = datetime(2026, 7, 2, 0, 0, tzinfo=timezone.utc)

    assert to_store(utc_moment) == datetime(2026, 7, 2, 8, 0, 0)


def test_to_store_keeps_naive_value_as_store_wall_clock():
    naive = datetime(2026, 7, 2, 8, 0, 0)

    assert to_store(naive) is naive


def test_from_store_attaches_store_timezone_to_naive_value():
    naive = datetime(2026, 7, 2, 8, 0, 0)

    aware = from_store(naive)

    assert aware.tzinfo == ZoneInfo("Asia/Shanghai")
    assert aware.astimezone(timezone.utc) == datetime(
        2026, 7, 2, 0, 0, tzinfo=timezone.utc
    )


def test_from_store_normalizes_aware_datetime_to_store_timezone():
    utc_moment = datetime(2026, 7, 2, 0, 0, tzinfo=timezone.utc)

    assert from_store(utc_moment).tzinfo == ZoneInfo("Asia/Shanghai")
