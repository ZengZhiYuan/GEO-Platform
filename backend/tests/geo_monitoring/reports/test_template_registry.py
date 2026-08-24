"""报告模板注册表测试：模板代码与报告类型/格式组合校验。

一期 ``structured`` 保持现有全部行为；二期 ``competitive_periodic_v2``
仅允许 weekly + pdf，拒绝 monthly / quarterly / yearly / single_run 与非 PDF。
"""

from __future__ import annotations

import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.template_registry import (
    COMPETITIVE_PERIODIC_V2,
    STRUCTURED,
    is_chromium_only,
    template_display_name,
    validate_template_for_report,
)

ALL_REPORT_TYPES = ("single_run", "weekly", "monthly", "quarterly", "yearly")
ALL_FORMATS = ("md", "html", "pdf")


def test_structured_allows_all_existing_report_types_and_formats():
    for report_type in ALL_REPORT_TYPES:
        for fmt in ALL_FORMATS:
            validate_template_for_report(STRUCTURED, report_type, fmt)


def test_competitive_v2_allows_weekly_pdf():
    validate_template_for_report(COMPETITIVE_PERIODIC_V2, "weekly", "pdf")


def test_competitive_v2_rejects_monthly_quarterly():
    for report_type in ("monthly", "quarterly"):
        with pytest.raises(BusinessException) as excinfo:
            validate_template_for_report(COMPETITIVE_PERIODIC_V2, report_type, "pdf")
        assert excinfo.value.code == 40060


def test_competitive_v2_rejects_yearly():
    with pytest.raises(BusinessException) as excinfo:
        validate_template_for_report(COMPETITIVE_PERIODIC_V2, "yearly", "pdf")
    assert excinfo.value.code == 40060


def test_competitive_v2_rejects_non_pdf_formats():
    for fmt in ("md", "html"):
        with pytest.raises(BusinessException):
            validate_template_for_report(COMPETITIVE_PERIODIC_V2, "weekly", fmt)


def test_competitive_v2_rejects_single_run():
    with pytest.raises(BusinessException):
        validate_template_for_report(COMPETITIVE_PERIODIC_V2, "single_run", "pdf")


def test_unknown_template_rejected_for_any_combination():
    with pytest.raises(BusinessException):
        validate_template_for_report("structured_v9", "weekly", "pdf")
    with pytest.raises(BusinessException):
        validate_template_for_report("", "weekly", "pdf")


def test_chromium_only_flags():
    assert is_chromium_only(COMPETITIVE_PERIODIC_V2) is True
    assert is_chromium_only(STRUCTURED) is False


def test_template_display_names_are_stable():
    assert template_display_name(STRUCTURED) == "结构化通用报告"
    assert template_display_name(COMPETITIVE_PERIODIC_V2) == "品牌竞争分析报告"
