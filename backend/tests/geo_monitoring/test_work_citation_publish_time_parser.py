from datetime import datetime, timezone

import pytest

from app.geo_monitoring.work_citation_schemas import parse_published_at_text


def test_parse_minute_precision_defaults_to_shanghai() -> None:
    value = parse_published_at_text("2026-08-20 09:30")
    assert value == datetime(2026, 8, 20, 1, 30, tzinfo=timezone.utc)


def test_parse_second_precision() -> None:
    value = parse_published_at_text("2026-08-20 09:30:45")
    assert value == datetime(2026, 8, 20, 1, 30, 45, tzinfo=timezone.utc)


def test_parse_cross_midnight_rolls_to_previous_utc_day() -> None:
    value = parse_published_at_text("2026-08-20 00:05:00")
    assert value == datetime(2026, 8, 19, 16, 5, tzinfo=timezone.utc)


def test_parse_trims_surrounding_whitespace() -> None:
    value = parse_published_at_text("  2026-08-20 09:30  ")
    assert value == datetime(2026, 8, 20, 1, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "2026-08-20", "2026/08/20 09:30", "2026-08-20 9:30", "not-a-date"],
)
def test_parse_rejects_invalid_or_blank(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_published_at_text(raw)
