"""周期边界计算测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_JOB_SPECS,
    compute_previous_period,
    is_natural_period,
)


def test_weekly_monday_boundary():
    # 上海周一 02:00 触发时，UTC 为周日 18:00；上一周期按上海自然周切分。
    start, end = compute_previous_period(
        "weekly", datetime(2026, 7, 26, 18, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2026, 7, 19, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 26, 16, 0, 0, tzinfo=timezone.utc),
    )


def test_weekly_triggered_mid_week_still_aligns_to_monday():
    # 即便在周三触发，也按本周一切分上一周
    start, end = compute_previous_period(
        "weekly", datetime(2026, 7, 28, 18, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2026, 7, 19, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 26, 16, 0, 0, tzinfo=timezone.utc),
    )


def test_monthly_cross_year():
    start, end = compute_previous_period(
        "monthly", datetime(2025, 12, 31, 19, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2025, 11, 30, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2025, 12, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_monthly_regular():
    start, end = compute_previous_period(
        "monthly", datetime(2026, 2, 28, 19, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2026, 1, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 2, 28, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_quarterly_q2_boundary():
    start, end = compute_previous_period(
        "quarterly", datetime(2026, 3, 31, 20, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2025, 12, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 3, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_quarterly_cross_year():
    start, end = compute_previous_period(
        "quarterly", datetime(2025, 12, 31, 20, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2025, 9, 30, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2025, 12, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_yearly_boundary():
    start, end = compute_previous_period(
        "yearly", datetime(2025, 12, 31, 21, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2024, 12, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2025, 12, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_monthly_leap_year_february():
    # 2024 闰年，3 月触发 → 上月 [2-1, 3-1)
    start, end = compute_previous_period(
        "monthly", datetime(2024, 2, 29, 17, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2024, 1, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2024, 2, 29, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_quarterly_q3_boundary():
    start, end = compute_previous_period(
        "quarterly", datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    )
    assert (start, end) == (
        datetime(2026, 3, 31, 16, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 6, 30, 16, 0, 0, 0, tzinfo=timezone.utc),
    )


def test_is_natural_period_validates_bounds():
    s, e = compute_previous_period(
        "monthly", datetime(2026, 2, 28, 19, 0, 0, tzinfo=timezone.utc)
    )
    assert is_natural_period("monthly", s, e) is True
    # 任意截断的区间不算自然月
    assert (
        is_natural_period(
            "monthly",
            datetime(2026, 2, 14, 16, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 2, 28, 16, 0, 0, tzinfo=timezone.utc),
        )
        is False
    )


def test_invalid_report_type_rejected():
    with pytest.raises(ValueError):
        compute_previous_period("daily", datetime(2026, 7, 27, 2, 0, 0))


def test_job_specs_cover_four_types_with_staggered_hours():
    by_type = {spec.report_type: spec for spec in PERIODIC_REPORT_JOB_SPECS}
    assert set(by_type) == {"weekly", "monthly", "quarterly", "yearly"}
    assert by_type["weekly"].hour == 2 and by_type["weekly"].day_of_week == "mon"
    assert by_type["monthly"].hour == 3 and by_type["monthly"].day == 1
    assert by_type["quarterly"].hour == 4 and by_type["quarterly"].month == "1,4,7,10"
    assert by_type["yearly"].hour == 5 and by_type["yearly"].month == 1
    # job id 唯一
    ids = [spec.job_id for spec in PERIODIC_REPORT_JOB_SPECS]
    assert len(set(ids)) == len(ids)
