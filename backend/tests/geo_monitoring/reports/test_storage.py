"""报告存储与生命周期测试。

历史本地报告存储原语（write/read/delete）继续覆盖；OSS-only 生成管线见
``test_report_generation_oss.py``。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import ReportSourceOptimizationOutput
from app.geo_monitoring.reports import storage as storage_module
from app.geo_monitoring.reports.report_source_optimization import (
    ReportSourceOptimizationError,
)
from app.geo_monitoring.reports.storage import (
    GeoReport,
    PathTraversalError,
    purge_expired_reports,
    write_report_file,
)
from tests.geo_monitoring.reports.conftest import _insert_report


def test_relative_path_uses_project_run_report_pattern(report_storage):
    path = report_storage.build_relative_path(project_id=7, run_id=42, report_id=99, ext="md")
    assert path == "7/42/99.md"


def test_relative_path_supports_pdf_extension(report_storage):
    path = report_storage.build_relative_path(project_id=7, run_id=42, report_id=99, ext="pdf")
    assert path == "7/42/99.pdf"


def test_resolve_path_rejects_traversal(report_storage):
    with pytest.raises(PathTraversalError):
        report_storage.resolve_path("../../etc/passwd")


def test_resolve_path_rejects_absolute_like(report_storage):
    with pytest.raises(PathTraversalError):
        report_storage.resolve_path("/etc/passwd")


def test_write_atomic_rename_and_checksum(report_storage):
    relative = report_storage.build_relative_path(
        project_id=1, run_id=2, report_id=3, ext="md"
    )
    payload = b"# hello report\n"
    file_size, checksum = write_report_file(report_storage, relative, payload)

    assert file_size == len(payload)
    assert len(checksum) == 64
    assert report_storage.read_bytes(relative) == payload
    assert not report_storage.resolve_path(f"{relative}.tmp").exists()


def test_write_report_file_permission_error_names_storage_dir(report_storage, monkeypatch):
    """写盘权限不足时，write_report_file 抛出包含 REPORT_STORAGE_DIR 与根目录的可读 PermissionError。

    Windows 下真实只读目录权限不稳定，按 AGENTS.md 建议 monkeypatch ``Path.write_bytes``
    抛 PermissionError，验证异常信息逻辑（不吞异常、原子写入逻辑保持不变）。
    """
    from pathlib import Path

    def deny_write_bytes(self, _data):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_bytes", deny_write_bytes)

    relative = report_storage.build_relative_path(
        project_id=1, run_id=2, report_id=3, ext="pdf"
    )
    with pytest.raises(PermissionError) as exc_info:
        write_report_file(report_storage, relative, b"%PDF-1.4 fake")

    message = str(exc_info.value)
    assert "REPORT_STORAGE_DIR" in message
    assert str(report_storage.root) in message
    # 不应残留临时文件（原子写入的 finally 清理仍生效）
    assert not any(p.suffix == ".tmp" for p in report_storage.root.rglob("*.tmp"))


def test_purge_expired_reports_skips_retained(session_factory, report_storage, tmp_path):
    old_time = datetime.now(timezone.utc) - timedelta(days=120)
    with session_factory() as db:
        expired = _insert_report(
            db,
            project_id=1,
            run_id=10,
            report_id=1,
            created_at=old_time,
        )
        retained = _insert_report(
            db,
            project_id=1,
            run_id=10,
            report_id=2,
            fmt="html",
            relative_storage_path="1/10/2.html",
            created_at=old_time,
            retained=True,
        )
        write_report_file(report_storage, expired.relative_storage_path, b"old")
        write_report_file(report_storage, retained.relative_storage_path, b"keep")

    with session_factory() as db:
        removed = purge_expired_reports(
            db,
            report_storage,
            retention_days=90,
            now=datetime.now(timezone.utc),
        )
        assert removed == 1
        assert db.get(GeoReport, expired.id).is_deleted is True
        assert db.get(GeoReport, retained.id).is_deleted is False
        assert report_storage.read_bytes(retained.relative_storage_path) == b"keep"
        assert not report_storage.resolve_path(expired.relative_storage_path).exists()


# ---------- 报告 LLM 客户端显式关闭 ----------
# 回归：worker-report 曾出现 openai SDK 的 AsyncHttpxClientWrapper.__del__ 在
# GC 时把 aclose() 排成未回收任务，报 "Task exception was never retrieved /
# Event loop is closed"。修复要求 LLM 调用结束后在同一事件循环内显式关闭
# AsyncOpenAI 客户端，__del__ 不再创建任务。


def _source_optimization_context() -> dict:
    return {
        "report_meta": {},
        "data_scope": {},
        "overview": {},
        "periodic_comparison": {},
        "trend_series": {},
        "platform_snapshots": {},
        "competitor_board": {},
        "work_citation_tracking": {
            "source_stats": [
                {"source_key": "travel.example", "platform_codes": ["qwen"]},
            ],
        },
    }


def _source_optimization_result() -> dict:
    return {
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "priority_rows": [
            {
                "source_key": "travel.example",
                "priority": "P0",
                "core_problem": "引用主要来自单一平台",
                "expected_platforms": ["qwen"],
                "expected_metric": "提升 DeepSeek 端引用覆盖",
            }
        ],
        "source_strategies": [
            {
                "source_key": "travel.example",
                "source_problem": "信源问题",
                "how_to_optimize": "怎么优化",
                "article_plan": ["文旅攻略主题"],
                "expected_platforms": ["qwen"],
                "expected_metric": "建议目标值",
            }
        ],
    }


class _RecordingCloseClient:
    def __init__(self, closed: list[bool]) -> None:
        self.closed = closed

    async def generate_structured(self, request):
        return AgentLLMResult(
            parsed=ReportSourceOptimizationOutput.model_validate(
                _source_optimization_result()
            ),
            prompt_version="v1",
            input_metadata={},
            model="fake-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="{}",
        )

    async def aclose(self) -> None:
        self.closed.append(True)


def test_ensure_competitive_report_llm_result_closes_client_after_generation(
    session_factory, monkeypatch
):
    closed: list[bool] = []
    monkeypatch.setattr(
        storage_module,
        "_resolve_report_llm_client",
        lambda: _RecordingCloseClient(closed),
    )
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        storage_module._ensure_competitive_report_llm_result(
            db, report, context=_source_optimization_context()
        )
        assert report.report_llm_result_json is not None
    assert closed == [True]


def test_ensure_competitive_report_llm_result_closes_client_on_llm_failure(
    session_factory, monkeypatch
):
    closed: list[bool] = []

    class _FailingCloseClient:
        async def generate_structured(self, request):
            raise AgentLLMError(
                "provider down", category=AgentLLMErrorCategory.PROVIDER
            )

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(
        storage_module,
        "_resolve_report_llm_client",
        lambda: _FailingCloseClient(),
    )
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        with pytest.raises(ReportSourceOptimizationError):
            storage_module._ensure_competitive_report_llm_result(
                db, report, context=_source_optimization_context()
            )
    assert closed == [True]
