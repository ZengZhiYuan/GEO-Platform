"""数据表 UTC 存储时区工具测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.timezone import (
    configure_process_timezone,
    from_store,
    get_store_timezone,
    now_store,
    now_utc,
    store_to_utc,
    to_store,
)


@pytest.fixture(autouse=True)
def _reset_store_timezone():
    configure_process_timezone("UTC")
    yield
    configure_process_timezone("UTC")


def test_get_store_timezone_is_fixed_utc():
    configure_process_timezone("UTC")

    assert get_store_timezone() == timezone.utc


def test_get_store_timezone_ignores_process_timezone_override():
    configure_process_timezone("Asia/Shanghai")

    assert get_store_timezone() == timezone.utc


def test_now_store_returns_aware_utc_datetime(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            assert tz is timezone.utc
            return cls(2026, 7, 2, 7, 30, 45, tzinfo=tz)

    monkeypatch.setattr("app.core.timezone.datetime", FixedDatetime)

    assert now_store() == datetime(2026, 7, 2, 7, 30, 45, tzinfo=timezone.utc)


def test_to_store_normalizes_aware_value_to_utc():
    utc_moment = datetime(2026, 7, 2, 0, 0, tzinfo=timezone.utc)

    assert to_store(utc_moment) == utc_moment


def test_to_store_treats_sqlite_naive_value_as_utc_compatibility():
    naive = datetime(2026, 7, 2, 8, 0, 0)

    assert to_store(naive) == naive.replace(tzinfo=timezone.utc)


def test_from_store_treats_sqlite_naive_value_as_utc_compatibility():
    naive = datetime(2026, 7, 2, 8, 0, 0)

    assert from_store(naive) == naive.replace(tzinfo=timezone.utc)


def test_from_store_normalizes_aware_datetime_to_utc():
    shanghai_moment = datetime(
        2026,
        7,
        2,
        8,
        0,
        tzinfo=timezone(timedelta(hours=8)),
    )

    assert from_store(shanghai_moment) == datetime(
        2026, 7, 2, 0, 0, tzinfo=timezone.utc
    )


def test_now_utc_returns_aware_utc_datetime():
    value = now_utc()

    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(0)


def test_store_to_utc_normalizes_aware_value_to_utc():
    shanghai_moment = datetime(2026, 8, 10, 18, 30, tzinfo=timezone(timedelta(hours=8)))

    assert store_to_utc(shanghai_moment) == datetime(
        2026, 8, 10, 10, 30, tzinfo=timezone.utc
    )


def test_store_to_utc_treats_sqlite_naive_value_as_utc_compatibility():
    naive = datetime(2026, 8, 10, 18, 30)

    assert store_to_utc(naive) == datetime(2026, 8, 10, 18, 30, tzinfo=timezone.utc)
