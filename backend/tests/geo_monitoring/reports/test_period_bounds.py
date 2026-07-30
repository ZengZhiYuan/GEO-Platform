"""周期边界计算测试。"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_JOB_SPECS,
    compute_previous_period,
    is_natural_period,
)


def test_weekly_monday_boundary():
    # 2026-07-27 是周一 02:00 触发 → 上一周 [7-20 周一, 7-27 周一)
    start, end = compute_previous_period("weekly", datetime(2026, 7, 27, 2, 0, 0))
    assert (start, end) == (
        datetime(2026, 7, 20, 0, 0, 0),
        datetime(2026, 7, 27, 0, 0, 0),
    )


def test_weekly_triggered_mid_week_still_aligns_to_monday():
    # 即便在周三触发，也按本周一切分上一周
    start, end = compute_previous_period("weekly", datetime(2026, 7, 29, 2, 0, 0))
    assert (start, end) == (
        datetime(2026, 7, 20, 0, 0, 0),
        datetime(2026, 7, 27, 0, 0, 0),
    )


def test_monthly_cross_year():
    start, end = compute_previous_period("monthly", datetime(2026, 1, 1, 3, 0, 0))
    assert (start, end) == (
        datetime(2025, 12, 1, 0, 0, 0),
        datetime(2026, 1, 1, 0, 0, 0),
    )


def test_monthly_regular():
    start, end = compute_previous_period("monthly", datetime(2026, 3, 1, 3, 0, 0))
    assert (start, end) == (
        datetime(2026, 2, 1, 0, 0, 0),
        datetime(2026, 3, 1, 0, 0, 0),
    )


def test_quarterly_q2_boundary():
    start, end = compute_previous_period("quarterly", datetime(2026, 4, 1, 4, 0, 0))
    assert (start, end) == (
        datetime(2026, 1, 1, 0, 0, 0),
        datetime(2026, 4, 1, 0, 0, 0),
    )


def test_quarterly_cross_year():
    start, end = compute_previous_period("quarterly", datetime(2026, 1, 1, 4, 0, 0))
    assert (start, end) == (
        datetime(2025, 10, 1, 0, 0, 0),
        datetime(2026, 1, 1, 0, 0, 0),
    )


def test_yearly_boundary():
    start, end = compute_previous_period("yearly", datetime(2026, 1, 1, 5, 0, 0))
    assert (start, end) == (
        datetime(2025, 1, 1, 0, 0, 0),
        datetime(2026, 1, 1, 0, 0, 0),
    )


def test_monthly_leap_year_february():
    # 2024 闰年，3 月触发 → 上月 [2-1, 3-1)
    start, end = compute_previous_period("monthly", datetime(2024, 3, 1, 3, 0, 0))
    assert (start, end) == (
        datetime(2024, 2, 1, 0, 0, 0),
        datetime(2024, 3, 1, 0, 0, 0),
    )


def test_quarterly_q3_boundary():
    start, end = compute_previous_period("quarterly", datetime(2026, 7, 1, 4, 0, 0))
    assert (start, end) == (
        datetime(2026, 4, 1, 0, 0, 0),
        datetime(2026, 7, 1, 0, 0, 0),
    )


def test_is_natural_period_validates_bounds():
    s, e = compute_previous_period("monthly", datetime(2026, 3, 1, 3, 0, 0))
    assert is_natural_period("monthly", s, e) is True
    # 任意截断的区间不算自然月
    assert (
        is_natural_period(
            "monthly", datetime(2026, 2, 15, 0, 0, 0), datetime(2026, 3, 1, 0, 0, 0)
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
