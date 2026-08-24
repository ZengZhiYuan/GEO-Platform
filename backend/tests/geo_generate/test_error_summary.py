"""error_summary helper 单测：四键构造、脱敏截断、API 投影、legacy 兼容。"""

from __future__ import annotations

import pytest

from app.geo_generate.schemas.common import project_error_summary_message
from app.geo_generate.services.error_summary import (
    ERROR_SUMMARY_DETAIL_MAX,
    ERROR_SUMMARY_MESSAGE_MAX,
    ERROR_SUMMARY_STAGES,
    build_error_summary,
    legacy_text_to_error_summary,
)

# 与 backend/tests/test_logging.py 一致的可识别密钥样例
_SECRET = "sk-test-secret-key-abcdef"


def test_constants_and_stage_set_match_spec():
    assert ERROR_SUMMARY_MESSAGE_MAX == 500
    assert ERROR_SUMMARY_DETAIL_MAX == 1000
    assert ERROR_SUMMARY_STAGES == frozenset(
        {"dispatch", "claim", "context", "llm", "persist", "pipeline"}
    )


def test_build_error_summary_includes_four_keys_and_exc_type():
    data = build_error_summary(
        message="文章生成失败",
        stage="llm",
        exc=RuntimeError("boom"),
    )
    assert set(data) == {"message", "detail", "stage", "exc_type"}
    assert data["message"] == "文章生成失败"
    assert data["stage"] == "llm"
    assert data["exc_type"] == "RuntimeError"
    assert "RuntimeError" in (data["detail"] or "")
    assert "boom" in (data["detail"] or "")


def test_build_error_summary_null_fields_without_exc():
    data = build_error_summary(message="dispatch_failed", stage="dispatch")
    assert data == {
        "message": "dispatch_failed",
        "detail": None,
        "stage": "dispatch",
        "exc_type": None,
    }


def test_build_error_summary_uses_explicit_detail_when_provided():
    data = build_error_summary(
        message="文章生成失败",
        detail="broker send failed",
        stage="dispatch",
        exc=RuntimeError("ignored for detail body"),
    )
    assert data["detail"] == "broker send failed"
    assert data["exc_type"] == "RuntimeError"


def test_build_error_summary_truncates_message_and_detail():
    long_message = "m" * (ERROR_SUMMARY_MESSAGE_MAX + 50)
    long_detail = "d" * (ERROR_SUMMARY_DETAIL_MAX + 50)
    data = build_error_summary(message=long_message, detail=long_detail, stage="pipeline")
    assert len(data["message"]) == ERROR_SUMMARY_MESSAGE_MAX
    assert len(data["detail"]) == ERROR_SUMMARY_DETAIL_MAX


def test_build_error_summary_truncates_auto_detail_from_exc():
    long_exc = "x" * (ERROR_SUMMARY_DETAIL_MAX + 200)
    data = build_error_summary(message="失败", exc=RuntimeError(long_exc))
    assert data["detail"] is not None
    assert len(data["detail"]) <= ERROR_SUMMARY_DETAIL_MAX
    assert data["detail"].startswith("RuntimeError:")


def test_redacts_secret_in_detail():
    data = build_error_summary(
        message="模型调用失败",
        detail=f"Authorization failed for {_SECRET}",
        stage="llm",
    )
    assert _SECRET not in (data["detail"] or "")
    assert "[REDACTED]" in (data["detail"] or "")


def test_redacts_secret_in_message_and_auto_detail():
    data = build_error_summary(
        message=f"failed Bearer {_SECRET}",
        exc=RuntimeError(f"upstream sk-test-secret-key-abcdef rejected"),
        stage="llm",
    )
    assert _SECRET not in data["message"]
    assert "sk-test-secret-key-abcdef" not in (data["detail"] or "")
    assert "[REDACTED]" in data["message"]
    assert "[REDACTED]" in (data["detail"] or "")


def test_build_error_summary_rejects_blank_message():
    with pytest.raises(ValueError):
        build_error_summary(message="   ")


def test_project_only_returns_message():
    assert (
        project_error_summary_message(
            {"message": "x", "detail": "SECRET", "stage": "llm", "exc_type": "E"}
        )
        == "x"
    )


def test_project_error_summary_message_compat_and_degrade():
    assert project_error_summary_message(None) is None
    assert project_error_summary_message("legacy text") == "legacy text"
    assert project_error_summary_message({"detail": "only"}) is None
    assert project_error_summary_message({"message": 123}) is None
    assert project_error_summary_message(42) is None
    assert project_error_summary_message(["x"]) is None


def test_legacy_text_to_error_summary():
    assert legacy_text_to_error_summary(None) is None
    assert legacy_text_to_error_summary("") is None
    assert legacy_text_to_error_summary("   ") is None

    data = legacy_text_to_error_summary("dispatch_failed")
    assert data == {
        "message": "dispatch_failed",
        "detail": None,
        "stage": None,
        "exc_type": None,
    }

    long_text = "L" * (ERROR_SUMMARY_MESSAGE_MAX + 20)
    truncated = legacy_text_to_error_summary(long_text)
    assert truncated is not None
    assert len(truncated["message"]) == ERROR_SUMMARY_MESSAGE_MAX
    assert truncated["detail"] is None
    assert truncated["stage"] is None
    assert truncated["exc_type"] is None

    redacted = legacy_text_to_error_summary(f"failed for {_SECRET}")
    assert redacted is not None
    assert _SECRET not in redacted["message"]
    assert "[REDACTED]" in redacted["message"]


def test_error_summary_api_field_projects_message_never_object():
    """API 护栏：响应字段经 ErrorSummaryApi 投影为 str|None，永不落原始 JSON。"""
    from pydantic import BaseModel

    from app.geo_generate.schemas.common import ErrorSummaryApi

    class _Probe(BaseModel):
        error_summary: ErrorSummaryApi

    model = _Probe.model_validate(
        {
            "error_summary": {
                "message": "文章生成失败",
                "detail": "SECRET_DETAIL",
                "stage": "llm",
                "exc_type": "RuntimeError",
            }
        }
    )
    assert model.error_summary == "文章生成失败"
    dumped = model.model_dump()
    assert dumped == {"error_summary": "文章生成失败"}
    assert isinstance(dumped["error_summary"], str)

    assert _Probe(error_summary=None).error_summary is None
    assert _Probe(error_summary="legacy text").error_summary == "legacy text"
    assert _Probe.model_validate({"error_summary": {"detail": "only"}}).error_summary is None
