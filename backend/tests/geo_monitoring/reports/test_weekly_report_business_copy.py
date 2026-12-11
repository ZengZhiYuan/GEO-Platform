from copy import deepcopy
from datetime import datetime

import pytest

from app.geo_monitoring.reports.weekly_report_business_copy import (
    executive_weekly_text, format_shanghai_time, localize_weekly_fact_times,
)


@pytest.mark.parametrize("value,expected", [
    ("2026-11-08T16:30:00Z", "2026-11-09 00:30:00（上海时间）"),
    ("2026-11-09T08:00:00+08:00", "2026-11-09 08:00:00（上海时间）"),
    ("2026-11-08T23:30:00-05:00", "2026-11-09 12:30:00（上海时间）"),
    (datetime(2026, 11, 8, 16, 30), "2026-11-09 00:30:00（上海时间）"),
])
def test_structured_times_follow_utc_storage_and_explicit_offsets(value, expected):
    assert format_shanghai_time(value) == expected


def test_embedded_utc_time_and_already_local_text():
    assert executive_weekly_text("截至 2026-11-08 16:30:00 UTC") == "截至 2026-11-09 00:30:00（上海时间）"
    assert executive_weekly_text("截至 2026-11-08 16:30:00 utc") == "截至 2026-11-09 00:30:00（上海时间）"
    local = "截至 2026-11-09 00:30:00（上海时间）"
    assert executive_weekly_text(local) == local


def test_leadership_text_hides_internal_references_and_uses_existing_metric_labels():
    text = executive_weekly_text("关注MENTION_RATE和brand_top3_mention_rate；依据metric:1:qwen:previous。")
    assert "提及率" in text and "Top3 提及率" in text
    assert "监测依据" in text
    assert "metric:1" not in text


def test_plain_json_field_names_are_also_business_descriptions():
    text = executive_weekly_text("denominator、comparable、coverage 和 reason_text 需说明。")
    assert all(field not in text for field in ("denominator", "comparable", "coverage", "reason_text"))
    assert "有效样本数" in text and "可比性" in text and "覆盖范围" in text


def test_model_fact_times_are_localized_without_mutating_frozen_data():
    facts = {"report": {"timezone": "UTC", "period_start": "2026-11-08T16:00:00Z"},
             "baselines": [{"end_at": "2026-11-08T16:00:00Z"}], "count": 0}
    original = deepcopy(facts)
    local = localize_weekly_fact_times(facts)
    assert local["report"]["timezone"] == "Asia/Shanghai"
    assert local["report"]["period_start"] == "2026-11-09 00:00:00（上海时间）"
    assert local["baselines"][0]["end_at"] == "2026-11-09 00:00:00（上海时间）"
    assert local["count"] == 0
    assert facts == original
