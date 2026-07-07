"""报告存储与生命周期测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.geo_monitoring.reports.storage import (
    GeoReport,
    PathTraversalError,
    generate_report_content,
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


def test_generate_report_content_marks_report_failed_on_write_permission_error(
    session_factory, analyzed_run, report_storage, monkeypatch
):
    """写盘 PermissionError 时，generate_report_content 标记报告 failed 并写入可读错误信息，不误标 completed。"""
    from pathlib import Path

    def deny_write_bytes(self, _data):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_bytes", deny_write_bytes)

    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="md",
            file_name="report.md",
            relative_storage_path=(
                f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/77.md"
            ),
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        report_id = report.id

    with session_factory() as db:
        with pytest.raises(PermissionError):
            generate_report_content(db, report_id, storage=report_storage)

    with session_factory() as db:
        row = db.get(GeoReport, report_id)
        assert row.status == "failed"
        assert row.error_message is not None
        assert "REPORT_STORAGE_DIR" in row.error_message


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
