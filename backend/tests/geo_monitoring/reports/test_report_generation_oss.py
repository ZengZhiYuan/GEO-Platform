"""OSS-only 报告生成管线测试：上传/确认/断点/不重复上传/历史兼容/下载边界。"""

from __future__ import annotations

import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import app.geo_monitoring.reports.storage  # noqa: F401
from app.geo_monitoring.reports.oss_client import OSSUnrecoverableError
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    trigger_periodic_report_for_project,
)
from app.geo_monitoring.reports.storage import (
    GeoReport,
    create_run_reports,
    process_report_generation,
    read_report_bytes,
)
from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2
from app.core.exceptions import BusinessException
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
# 已完成历史版本的产物对象（模拟 OSS 上的旧 PDF）：失败隔离测试据此断言旧版本仍可下载
OLD_PDF_BYTES = b"%PDF-1.4 historical weekly artifact"
OLD_PDF_NAME = "目标品牌 2026 年第 33 周品牌竞争分析报告.pdf"


class FakeOSS:
    def __init__(self, *, fail_confirm=0, fail_upload=0):
        self.uploads = []
        self.confirms = []
        self.confirm_attempts = 0
        self.objects = {}
        self._fail_confirm = fail_confirm
        self._fail_upload = fail_upload

    def upload(self, *, file_name, content, content_type):
        if self._fail_upload > 0:
            self._fail_upload -= 1
            raise OSSUnrecoverableError("upload failed")
        self.uploads.append((file_name, content, content_type))
        self.objects["OSS-FAKE-1"] = (file_name, content, content_type)
        return "OSS-FAKE-1"

    def confirm(self, *, biz_id, oss_id):
        self.confirm_attempts += 1
        if self._fail_confirm > 0:
            self._fail_confirm -= 1
            raise OSSUnrecoverableError("confirm failed")
        self.confirms.append((biz_id, oss_id))

    def download(self, oss_id):
        """模拟下载已上传对象（不访问真实 OSS）。"""
        return self.objects[oss_id][1]


def test_single_run_uploads_and_confirms(db, analyzed_run, report_storage):
    reports = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])
    report = reports[0]
    assert report.report_type == "single_run"
    assert report.relative_storage_path is None

    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.oss_id == "OSS-FAKE-1"
    assert out.completed_at is not None
    assert out.file_size and out.file_size > 0
    assert out.checksum
    assert len(fake.uploads) == 1
    assert len(fake.confirms) == 1
    assert fake.confirms[0] == (str(report.id), "OSS-FAKE-1")


def test_existing_oss_id_only_retries_confirm(db, analyzed_run, report_storage):
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    # 第一次：上传成功落库 oss_id，但 confirm 失败 → failed
    fake1 = FakeOSS(fail_confirm=1)
    out = process_report_generation(db, report.id, oss_client=fake1, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id == "OSS-FAKE-1"
    assert len(fake1.uploads) == 1
    assert fake1.confirm_attempts == 1

    # 第二次：已有 oss_id → 不再上传，只 confirm
    fake2 = FakeOSS()
    out2 = process_report_generation(db, report.id, oss_client=fake2, storage=report_storage)
    assert out2.status == "completed"
    assert fake2.uploads == []
    assert len(fake2.confirms) == 1


def test_upload_failure_marks_failed_without_oss_id(db, analyzed_run, report_storage):
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    fake = FakeOSS(fail_upload=1)
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id is None  # 上传未成功，未落库
    # 错误信息脱敏（不含敏感内容）
    assert out.error_message


def test_completed_report_is_idempotent(db, analyzed_run, report_storage):
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    fake = FakeOSS()
    process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    # 再次处理已完成报告 → 不再上传/确认
    fake2 = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake2, storage=report_storage)
    assert out.status == "completed"
    assert fake2.uploads == [] and fake2.confirms == []


def test_periodic_report_generation_uses_period_context(
    db, analyzed_run, report_storage
):
    from datetime import datetime

    from app.geo_monitoring.models import MonitorRun

    db.get(MonitorRun, analyzed_run["run_id"]).completed_at = datetime(2026, 7, 22, 12, 0, 0)
    db.commit()

    report = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="pending",
        format="pdf",
        file_name="report-weekly.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.run_id is None
    assert out.report_type == "weekly"
    assert len(fake.uploads) == 1


def test_periodic_no_data_marks_failed_without_oss_call(db, analyzed_run, report_storage):
    from datetime import datetime

    report = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="pending",
        format="pdf",
        file_name="report-weekly.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=datetime(2099, 1, 1, 0, 0, 0),
        period_end=datetime(2099, 2, 1, 0, 0, 0),
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id is None
    # 无数据不应调用 OSS 上传/确认
    assert fake.uploads == [] and fake.confirms == []


def test_historical_local_report_still_downloadable(db, analyzed_run, report_storage):
    from tests.geo_monitoring.reports.conftest import _insert_report
    from app.geo_monitoring.reports.storage import write_report_file

    report = _insert_report(
        db, project_id=analyzed_run["project_id"], run_id=analyzed_run["run_id"],
        fmt="md", status="completed",
    )
    write_report_file(report_storage, report.relative_storage_path, b"LOCAL-OLD")
    content = read_report_bytes(report, storage=report_storage)
    assert content == b"LOCAL-OLD"


def test_oss_only_report_download_returns_40922(db, analyzed_run, report_storage):
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    fake = FakeOSS()
    process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    with pytest.raises(BusinessException) as exc_info:
        read_report_bytes(report, storage=report_storage)
    assert exc_info.value.code == 40922


def test_existing_oss_id_skips_render_and_upload(db, analyzed_run, report_storage, monkeypatch):
    """断点恢复：oss_id 已存在时只重试 confirm，不重新渲染、不重复上传，size/checksum 保持上传时落库值。"""
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    # 模拟此前上传成功、confirm 失败：oss_id + size/checksum 已落库，状态 failed
    report.oss_id = "OSS-PRE"
    report.file_size = 999
    report.checksum = "PRECHECKSUM"
    report.status = "failed"
    db.commit()

    rendered = []
    monkeypatch.setattr(
        "app.geo_monitoring.reports.storage._render_report_content",
        lambda *a, **k: rendered.append(1) or b"SHOULD NOT RENDER",
    )
    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.oss_id == "OSS-PRE"
    assert rendered == []            # 没有重新渲染
    assert fake.uploads == []        # 没有重复上传
    assert fake.confirm_attempts == 1
    assert out.file_size == 999 and out.checksum == "PRECHECKSUM"  # 未被覆盖


def test_generating_report_not_reclaimed_concurrently(db, analyzed_run, report_storage, monkeypatch):
    """原子认领：generating 报告（另一 worker 正在处理）不会被再次进入渲染/上传。"""
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    report.status = "generating"
    db.commit()

    rendered = []
    monkeypatch.setattr(
        "app.geo_monitoring.reports.storage._render_report_content",
        lambda *a, **k: rendered.append(1),
    )
    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "generating"   # 未被抢占
    assert rendered == []
    assert fake.uploads == [] and fake.confirm_attempts == 0


def test_stale_generating_report_is_reclaimed(db, analyzed_run, report_storage):
    """worker 崩溃后卡住的 generating 超过阈值应可被重新认领并完成。"""
    from datetime import timedelta

    from app.core.timezone import now_store
    from app.geo_monitoring.reports.storage import REPORT_GENERATING_STALE_AFTER

    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    report.status = "generating"
    report.updated_at = now_store() - REPORT_GENERATING_STALE_AFTER - timedelta(seconds=1)
    db.commit()

    fake = FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.oss_id == "OSS-FAKE-1"
    assert len(fake.uploads) == 1
    assert len(fake.confirms) == 1


def test_upload_saves_size_and_checksum_at_upload_time(db, analyzed_run, report_storage):
    """上传成功时同步落库 oss_id + size/checksum，confirm 之前崩溃也能保留。"""
    report = create_run_reports(db, analyzed_run["run_id"], formats=["pdf"])[0]
    fake = FakeOSS(fail_confirm=1)  # 上传成功，confirm 失败
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id == "OSS-FAKE-1"
    # size/checksum 在上传时已落库（即使 confirm 失败）
    assert out.file_size and out.file_size > 0
    assert out.checksum and len(out.checksum) == 64


# ---------- 二期 HTML 产物：UTF-8 字节 / 对象键 / 媒体类型 / 失败隔离 ----------


def _weekly_request(*, force_regenerate: bool = False) -> PeriodicReportTriggerRequest:
    return PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=WEEK_START,
        period_end=WEEK_END,
        template_code=COMPETITIVE_PERIODIC_V2,
        force_regenerate=force_regenerate,
    )


def _create_weekly_report(session_factory, project_id: int, *, force: bool) -> int:
    """按生产路径建二期周报（新建报告首选 html）；返回报告 ID。"""
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            project_id,
            _weekly_request(force_regenerate=force),
            dispatch_report=lambda report_id: None,
        )
        assert result.report is not None
        return result.report.id


def _seed_completed_pdf_version(session_factory, seed) -> int:
    """建 gen1 并标记为已完成的历史 PDF 产物（已上传 OSS），返回报告 ID。"""
    gen1_id = _create_weekly_report(session_factory, seed["project_id"], force=False)
    with session_factory() as db:
        gen1 = db.get(GeoReport, gen1_id)
        gen1.status = "completed"
        gen1.format = "pdf"
        gen1.file_name = OLD_PDF_NAME
        gen1.oss_id = "OSS-OLD"
        gen1.file_size = len(OLD_PDF_BYTES)
        gen1.checksum = hashlib.sha256(OLD_PDF_BYTES).hexdigest()
        db.commit()
    return gen1_id


def _fake_oss_with_old_artifact(**kwargs) -> FakeOSS:
    """假 OSS，预置已完成历史版本的对象（模拟旧版本仍可下载）。"""
    fake = FakeOSS(**kwargs)
    fake.objects["OSS-OLD"] = (OLD_PDF_NAME, OLD_PDF_BYTES, "application/pdf")
    return fake


def _assert_old_pdf_version_untouched(db, gen1_id: int) -> None:
    """旧完成版本的行标识与产物对象保持不变（仍可按 oss_id 下载）。"""
    gen1 = db.get(GeoReport, gen1_id)
    assert gen1.status == "completed"
    assert gen1.format == "pdf"
    assert gen1.file_name == OLD_PDF_NAME
    assert gen1.oss_id == "OSS-OLD"
    assert gen1.file_size == len(OLD_PDF_BYTES)
    assert gen1.checksum == hashlib.sha256(OLD_PDF_BYTES).hexdigest()
    assert gen1.error_message is None


def test_v2_weekly_html_report_uploads_utf8_html_bytes(session_factory, report_storage):
    """新建二期周报产出 UTF-8 HTML：.html 对象键、text/html; charset=utf-8 与 completed。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    report_id = _create_weekly_report(session_factory, seed["project_id"], force=False)

    fake = FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=fake, storage=report_storage
        )

    assert out.status == "completed"
    assert out.format == "html"
    assert out.file_name.endswith(".html")
    assert out.completed_at is not None
    assert len(fake.uploads) == 1 and len(fake.confirms) == 1
    assert fake.confirms[0] == (str(report_id), "OSS-FAKE-1")

    file_name, content, content_type = fake.uploads[0]
    # 对象键、文件名与媒体类型全部来自报告行自身（不按模板硬编码 PDF）
    assert file_name == out.file_name
    assert content_type == "text/html; charset=utf-8"
    assert out.file_size == len(content)
    assert out.checksum == hashlib.sha256(content).hexdigest()
    # HTML 字节而不是 PDF：未调用任何 Chromium/PDF 渲染
    assert not content.startswith(b"%PDF")
    html = content.decode("utf-8")
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "GEO 品牌竞争分析周报" in html
    # UTF-8：中文按多字节编码落库，可原样解码
    assert "品牌竞争分析".encode("utf-8") in content


def test_v2_html_upload_failure_marks_only_new_version_failed(
    session_factory, report_storage
):
    """HTML 上传失败：只把新版本置 failed，旧完成版本与其实体对象仍可下载。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    gen1_id = _seed_completed_pdf_version(session_factory, seed)
    gen2_id = _create_weekly_report(session_factory, seed["project_id"], force=True)

    fake = _fake_oss_with_old_artifact(fail_upload=1)
    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=fake, storage=report_storage
        )

    assert out.status == "failed"
    assert out.oss_id is None
    assert out.error_message
    assert fake.uploads == []
    with session_factory() as db:
        _assert_old_pdf_version_untouched(db, gen1_id)
    # 旧对象未被覆盖或删除：其字节仍与落库 checksum 一致
    assert fake.download("OSS-OLD") == OLD_PDF_BYTES


def test_v2_html_render_failure_marks_only_new_version_failed(
    session_factory, report_storage, monkeypatch
):
    """HTML 渲染失败：只把新版本置 failed，不上传任何对象；旧版本仍可下载。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    gen1_id = _seed_completed_pdf_version(session_factory, seed)
    gen2_id = _create_weekly_report(session_factory, seed["project_id"], force=True)

    def _boom(_context):
        raise RuntimeError("html render failed")

    monkeypatch.setattr(
        "app.geo_monitoring.reports.storage.render_competitive_html", _boom
    )
    fake = _fake_oss_with_old_artifact()
    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=fake, storage=report_storage
        )

    assert out.status == "failed"
    assert out.oss_id is None
    assert out.error_message and "html render failed" in out.error_message
    assert fake.uploads == [] and fake.confirms == []
    with session_factory() as db:
        _assert_old_pdf_version_untouched(db, gen1_id)
    assert fake.download("OSS-OLD") == OLD_PDF_BYTES
