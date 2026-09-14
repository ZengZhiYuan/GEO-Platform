"""报告 API 与生成流程测试。"""

from __future__ import annotations

import json

import pytest

import app.geo_monitoring.reports.storage  # noqa: F401
from app.geo_monitoring.reports.storage import GeoReport, ReportStorage, generate_report_content
from app.geo_monitoring.api import reports as reports_api
from app.worker.actors import report as report_actor


class _RecordingOSS:
    """记录上传内容与确认调用的伪 OSS 客户端。"""

    def __init__(self):
        self.uploaded_content: bytes | None = None
        self.upload_name = None
        self.confirms = []

    def upload(self, *, file_name, content, content_type):
        self.uploaded_content = content
        self.upload_name = file_name
        return "OSS-REC-1"

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))


@pytest.fixture(autouse=True)
def configure_report_actor(session_factory):
    report_actor.configure_session_factory(session_factory)
    yield
    report_actor.reset_session_factory()


@pytest.fixture(autouse=True)
def configure_oss_factory():
    from app.geo_monitoring.reports import oss_client

    oss_client.configure_oss_client_factory(lambda: _RecordingOSS())
    yield
    oss_client.reset_oss_client_factory()


def test_create_report_enqueues_generation_without_rendering_in_api(
    client, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    from app.core.config import get_settings

    get_settings.cache_clear()
    sent_report_ids: list[int] = []

    def fake_send(report_id: int) -> None:
        sent_report_ids.append(report_id)

    assert not hasattr(reports_api, "generate_report_content")
    monkeypatch.setattr(report_actor.generate_report_task, "send", fake_send)

    create_resp = client.post(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports",
        json={"formats": ["md", "html"]},
    )
    body = create_resp.json()
    assert body["code"] == 0
    assert len(body["data"]["reports"]) == 2
    assert [item["status"] for item in body["data"]["reports"]] == [
        "pending",
        "pending",
    ]
    assert sent_report_ids == [item["id"] for item in body["data"]["reports"]]

    list_resp = client.get(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports"
    )
    listed = list_resp.json()["data"]["items"]
    assert len(listed) == 2
    report_id = listed[0]["id"]

    status_resp = client.get(f"/api/geo-monitoring/reports/{report_id}")
    assert status_resp.json()["data"]["status"] == "pending"


def test_create_report_marks_unenqueued_reports_failed_when_send_raises(
    client, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    from app.core.config import get_settings

    get_settings.cache_clear()
    sent_report_ids: list[int] = []

    def fake_send(report_id: int) -> None:
        sent_report_ids.append(report_id)
        if len(sent_report_ids) == 2:
            raise RuntimeError("broker unavailable")

    monkeypatch.setattr(report_actor.generate_report_task, "send", fake_send)

    with pytest.raises(RuntimeError, match="broker unavailable"):
        client.post(
            f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports",
            json={"formats": ["md", "html"]},
        )

    list_resp = client.get(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports"
    )
    reports = list_resp.json()["data"]["items"]
    statuses_by_format = {item["format"]: item for item in reports}
    assert statuses_by_format["md"]["status"] == "pending"
    assert statuses_by_format["html"]["status"] == "failed"
    assert "broker unavailable" in statuses_by_format["html"]["error_message"]


def test_create_pdf_report_returns_pending_and_does_not_touch_chromium(
    client, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    from app.core.config import get_settings

    get_settings.cache_clear()
    sent_report_ids: list[int] = []

    def fake_send(report_id: int) -> None:
        sent_report_ids.append(report_id)

    def fail_if_pdf_renders(*args, **kwargs):
        raise AssertionError("PDF rendering must happen in worker-report")

    monkeypatch.setattr(report_actor.generate_report_task, "send", fake_send)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.pdf_renderer.render_pdf_from_html",
        fail_if_pdf_renders,
    )

    create_resp = client.post(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports",
        json={"formats": ["pdf"]},
    )
    body = create_resp.json()
    assert body["code"] == 0
    [report] = body["data"]["reports"]
    assert report["status"] == "pending"
    assert report["format"] == "pdf"
    assert report["file_name"].endswith(".pdf")
    # OSS-only：不保存本地相对路径
    assert report["relative_storage_path"] is None
    assert report["report_type"] == "single_run"
    assert report["file_size"] is None
    assert report["checksum"] is None
    assert sent_report_ids == [report["id"]]


def test_generate_report_content_pdf_reportlab_produces_valid_pdf_bytes(
    client, session_factory, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("REPORT_PDF_ENGINE", "reportlab")
    from app.core.config import get_settings

    get_settings.cache_clear()
    storage = ReportStorage(str(tmp_path))
    fake = _RecordingOSS()
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="pdf",
            file_name="report.pdf",
            relative_storage_path=None,
            report_type="single_run",
        )
        db.add(report)
        db.commit()
        report_id = report.id

        generate_report_content(db, report_id, storage=storage, oss_client=fake)

    # OSS-only：上传内容是合法 PDF，且已确认
    assert fake.uploaded_content is not None
    assert fake.uploaded_content.startswith(b"%PDF")
    assert fake.confirms == [(str(report_id), "OSS-REC-1")]
    # 下载入口对 OSS-only 报告返回业务错误 40922（不返回 500 或伪造文件）
    download_resp = client.get(f"/api/geo-monitoring/reports/{report_id}/download")
    assert download_resp.json()["code"] == 40922

def test_download_only_by_report_id_not_user_path(
    client, session_factory, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda report_id: None)

    create_resp = client.post(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports",
        json={"formats": ["md"]},
    )
    report_id = create_resp.json()["data"]["reports"][0]["id"]
    storage = ReportStorage(str(tmp_path))
    fake = _RecordingOSS()

    with session_factory() as db:
        generate_report_content(db, report_id, storage=storage, oss_client=fake)

    bad_resp = client.get(
        "/api/geoFrom-monitoring/reports/999999/download",
    )
    assert bad_resp.status_code in {200, 404}
    if bad_resp.status_code == 200:
        assert bad_resp.json()["code"] != 0

    # OSS-only 报告下载返回业务错误 40922（仅按 report_id 下载，不信任用户路径）
    good = client.get(f"/api/geo-monitoring/reports/{report_id}/download")
    assert good.json()["code"] == 40922


def test_delete_report_soft_deletes_and_removes_local_file(session_factory, analyzed_run, tmp_path):
    from app.geo_monitoring.reports.storage import delete_report, write_report_file

    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="completed",
            format="md",
            file_name="report.md",
            relative_storage_path=f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/5.md",
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        # 历史本地报告：先写入本地文件，再删除应同时软删除记录并移除本地文件
        write_report_file(storage, report.relative_storage_path, b"LOCAL")
        relative = report.relative_storage_path
        report_id = report.id

    with session_factory() as db:
        delete_report(db, report_id, storage=storage)
        row = db.get(GeoReport, report_id)
        assert row.is_deleted is True
        assert not storage.resolve_path(relative).exists()


def test_delete_oss_report_only_soft_deletes_without_oss_call(session_factory, analyzed_run, tmp_path):
    # OSS-only 报告删除：只软删除数据库记录，不调用 OSS 删除（无 relative_storage_path）
    from app.geo_monitoring.reports.storage import delete_report

    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="completed",
            format="pdf",
            file_name="report.pdf",
            relative_storage_path=None,
            report_type="single_run",
            oss_id="OSS-X",
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        report_id = report.id

    with session_factory() as db:
        delete_report(db, report_id, storage=storage)
        row = db.get(GeoReport, report_id)
        assert row.is_deleted is True
        assert row.oss_id == "OSS-X"  # 元数据保留，未调用 OSS 删除


def test_generate_report_actor(session_factory, analyzed_run, tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    from app.core.config import get_settings

    get_settings.cache_clear()
    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="html",
            file_name="report.html",
            relative_storage_path=None,
            report_type="single_run",
        )
        db.add(report)
        db.commit()
        report_id = report.id

    # autouse configure_oss_factory 注入伪 OSS；Actor 走 OSS-only 管线
    report_actor.generate_report_task(report_id)

    with session_factory() as db:
        row = db.get(GeoReport, report_id)
        assert row.status == "completed"
        assert row.oss_id == "OSS-REC-1"
        assert row.file_size and row.file_size > 0
        assert row.checksum
        assert row.completed_at is not None
        assert row.relative_storage_path is None  # OSS-only 不写本地


def _put_run_in_period(session_factory, run_id, when):
    from app.geo_monitoring.models import MonitorRun

    with session_factory() as db:
        db.get(MonitorRun, run_id).completed_at = when
        db.commit()


def test_periodic_api_create_is_async_and_never_calls_report_llm(
    client, analyzed_run, session_factory, monkeypatch
):
    """正式创建接口异步：HTTP 请求内不调用报告 LLM，仅返回 pending 并投递任务。"""
    from datetime import datetime

    import app.geo_monitoring.agents.llm as llm_module
    import app.geo_monitoring.reports.report_source_optimization as rso_module

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    monkeypatch.setattr(
        rso_module,
        "generate_report_source_optimization_plan",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("API 创建不得调用报告 LLM")
        ),
    )
    monkeypatch.setattr(
        rso_module,
        "generate_report_source_optimization_issue",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("API 创建不得调用报告 LLM")
        ),
    )
    monkeypatch.setattr(
        llm_module,
        "AgentLLMClient",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("API 创建不得创建 LLM 客户端")
        ),
    )

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "template_code": "competitive_periodic_v2",
            "enqueue": True,
        },
    )
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["report"]["status"] == "pending"
    assert sent_report_ids == [body["data"]["report"]["id"]]
    # 普通 API payload 不暴露报告 LLM 审计正文（内部提示词/建议不在响应中）
    for key in (
        "report_llm_input_snapshot",
        "report_llm_input_hash",
        "report_llm_schema_version",
        "report_llm_result_json",
        "report_llm_model",
        "report_llm_generated_at",
    ):
        assert key not in body["data"]["report"]


def test_report_payload_omits_report_llm_audit_fields(
    db, analyzed_run, session_factory, monkeypatch
):
    """报告详情 payload 不包含报告 LLM 审计正文（即使行内已保存完整输入/结果）。"""
    from datetime import datetime

    from app.geo_monitoring.api.reports import _report_payload

    report = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="completed",
        format="pdf",
        file_name="audit.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 7, 19, 16, 0, 0),
        period_end=datetime(2026, 7, 26, 16, 0, 0),
        data_scope_snapshot={"template_code": "competitive_periodic_v2"},
        report_llm_input_snapshot={"schema_version": "1.0", "source_candidates": []},
        report_llm_input_hash="b" * 64,
        report_llm_schema_version="1.0",
        report_llm_result_json={"overall_analysis": "内部建议正文"},
        report_llm_model="fake-report-model",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    payload = _report_payload(report)
    assert payload["data_scope_snapshot"]["template_code"] == "competitive_periodic_v2"
    for key in (
        "report_llm_input_snapshot",
        "report_llm_input_hash",
        "report_llm_schema_version",
        "report_llm_result_json",
        "report_llm_model",
        "report_llm_generated_at",
    ):
        assert key not in payload


def test_manual_periodic_report_api_creates_weekly_report(
    client, analyzed_run, session_factory, monkeypatch
):
    from datetime import datetime

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "enqueue": True,
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["project_id"] == analyzed_run["project_id"]
    assert body["data"]["action"] == "created"
    assert body["data"]["enqueue_failed"] is False
    report = body["data"]["report"]
    assert report["run_id"] is None
    assert report["report_type"] == "weekly"
    assert report["format"] == "pdf"
    assert report["status"] == "pending"
    assert report["period_start"] == "2026-07-19T16:00:00Z"
    assert report["period_end"] == "2026-07-26T16:00:00Z"
    assert report["relative_storage_path"] is None
    assert sent_report_ids == [report["id"]]


def test_manual_periodic_report_api_rejects_non_natural_week(client, analyzed_run):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-20T16:00:00Z",
            "period_end": "2026-07-27T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 40060
    assert "非法自然周期边界" in body["message"]


@pytest.mark.parametrize(
    "period_start, period_end",
    [
        ("2026-07-20T00:00:00", "2026-07-27T00:00:00"),
        ("2026-07-20T00:00:00+08:00", "2026-07-27T00:00:00+08:00"),
    ],
)
def test_manual_periodic_report_api_rejects_non_utc_boundaries(
    client, analyzed_run, period_start, period_end
):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": period_start,
            "period_end": period_end,
        },
    )

    assert resp.json()["code"] == 422


def test_manual_periodic_report_api_can_create_without_enqueue(
    client, analyzed_run, session_factory, monkeypatch
):
    from datetime import datetime

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "enqueue": False,
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "created"
    assert body["data"]["report"]["status"] == "pending"
    assert sent_report_ids == []


def test_manual_periodic_report_api_returns_no_data_without_report(client, analyzed_run):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2098-12-28T16:00:00Z",
            "period_end": "2099-01-04T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "no_data"
    assert body["data"]["report"] is None


def test_manual_periodic_report_api_does_not_render_or_upload_in_request(
    client, analyzed_run, session_factory, monkeypatch
):
    from datetime import datetime

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )
    sent_report_ids: list[int] = []

    def fail_if_rendered(*args, **kwargs):
        raise AssertionError("periodic report API must not render PDF synchronously")

    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.pdf_renderer.render_pdf_from_html",
        fail_if_rendered,
    )

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["report"]["status"] == "pending"
    assert sent_report_ids == [body["data"]["report"]["id"]]


def test_manual_periodic_report_api_rejects_invalid_report_type(client, analyzed_run):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "daily",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 40060
    assert "非法周期类型" in body["message"]


def test_manual_periodic_report_api_hides_enqueue_exception_details(
    client, analyzed_run, session_factory, monkeypatch
):
    from datetime import datetime

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )

    def boom(_report_id):
        raise RuntimeError("redis://internal-host:6379 connection refused secret=abc")

    monkeypatch.setattr(report_actor.generate_report_task, "send", boom)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "created"
    assert body["data"]["enqueue_failed"] is True
    assert body["data"]["error_message"] == "周期报告入队失败"
    assert "redis://" not in (body["data"]["error_message"] or "")
    assert "secret=" not in (body["data"]["error_message"] or "")
    assert body["data"]["report"]["status"] == "failed"
    assert body["data"]["report"]["error_message"] == "周期报告入队失败"


def test_manual_periodic_report_api_returns_completed_without_redispatch(
    client, analyzed_run, session_factory, monkeypatch
):
    from datetime import datetime

    _put_run_in_period(
        session_factory, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0)
    )
    with session_factory() as db:
        db.add(
            GeoReport(
                project_id=analyzed_run["project_id"],
                run_id=None,
                status="completed",
                format="pdf",
                file_name="done.pdf",
                relative_storage_path=None,
                report_type="weekly",
                period_start=datetime(2026, 7, 19, 16, 0, 0, 0),
                period_end=datetime(2026, 7, 26, 16, 0, 0, 0),
                oss_id="OSS-DONE",
            )
        )
        db.commit()

    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "completed"
    assert body["data"]["enqueue_failed"] is False
    assert body["data"]["report"]["status"] == "completed"
    assert sent_report_ids == []


# ---------- 周期报告强制再生（force_regenerate） ----------


_HISTORY_LEAK_URL = "https://secret.example/path"
_HISTORY_LEAK_QUESTION = "完整历史问题"


def _work_citation_history_payload(project_id: int) -> dict:
    """含完整 URL 与完整问题文本的合法 2.6 内部快照（用于 API 泄露断言）。"""
    return {
        "schema_version": "1.0",
        "project_id": project_id,
        "period_end": "2026-07-26T16:00:00Z",
        "captured_at": "2026-07-27T02:00:00Z",
        "section": {
            "status": {
                "status": "complete",
                "reason_code": "complete",
                "reason": "历史引用数据已计算",
            },
            "as_of": "2026-07-26 23:59:59",
            "active_tracked_work_count": 1,
            "historically_cited_work_count": 1,
            "works": [
                {
                    "work_id": 1,
                    "work_title": "内部历史文章",
                    "tracking_started_at": "2026-06-01T00:00:00Z",
                    "publish_platform": "示例来源",
                    "published_at": "2026-07-01 10:00:00",
                    "url": _HISTORY_LEAK_URL,
                    "citing_platforms": ["通义千问"],
                    "question_count": 1,
                    "questions": [_HISTORY_LEAK_QUESTION],
                    "citation_count": 2,
                    "last_cited_at": "2026-07-25 09:00:00",
                }
            ],
        },
    }


def _insert_completed_v2_periodic_report(db, *, project_id, generation_no=1, snapshot=None):
    """插入一条 completed 的 V2 周报（默认带完整 v2 冻结快照与 2.6 历史快照）。"""
    from datetime import datetime

    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    if snapshot is None:
        snapshot = {
            "scope_schema_version": 2,
            "template_code": "competitive_periodic_v2",
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00+00:00",
            "period_end": "2026-07-26T16:00:00+00:00",
            "current": {"run_ids": [11], "data_completeness": "complete"},
            "previous": {"run_ids": [9], "data_completeness": "complete"},
            "prompt_ids": None,
            "platform_codes": ["qwen"],
            "comparison": {"comparable": True, "reason_code": None, "reason_text": None},
        }
    history_payload = _work_citation_history_payload(project_id)
    report = GeoReport(
        project_id=project_id,
        run_id=None,
        status="completed",
        format="pdf",
        file_name=f"gen{generation_no}.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 7, 19, 16, 0, 0),
        period_end=datetime(2026, 7, 26, 16, 0, 0),
        generation_no=generation_no,
        data_scope_snapshot=snapshot,
        data_completeness="complete",
        oss_id="OSS-G1",
        completed_at=datetime(2026, 7, 27, 2, 0, 0),
        report_work_citation_history_snapshot=history_payload,
        report_work_citation_history_hash=canonical_json_hash(history_payload),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def test_periodic_create_response_includes_version_fields(
    client, analyzed_run, session_factory, monkeypatch
):
    """默认请求响应兼容既有键，report 含 generation_no / supersedes_report_id / is_latest。"""
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "template_code": "competitive_periodic_v2",
        },
    )
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["action"] == "created"
    assert data["source_report_id"] is None
    report = data["report"]
    assert report["generation_no"] == 1
    assert report["supersedes_report_id"] is None
    assert report["is_latest"] is True
    # 既有键保持
    for key in ("project_id", "enqueue_failed", "error_message", "report"):
        assert key in data


def test_periodic_force_regenerate_returns_regenerated_action(
    client, analyzed_run, session_factory, monkeypatch
):
    """合格来源 force=true：action=regenerated、source_report_id=旧 ID、gen2 指向旧版。"""
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    with session_factory() as db:
        gen1 = _insert_completed_v2_periodic_report(
            db, project_id=analyzed_run["project_id"]
        )
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "template_code": "competitive_periodic_v2",
            "force_regenerate": True,
        },
    )
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["action"] == "regenerated"
    assert data["source_report_id"] == gen1.id
    report = data["report"]
    assert report["generation_no"] == 2
    assert report["supersedes_report_id"] == gen1.id
    assert report["is_latest"] is True
    assert sent_report_ids == [report["id"]]  # 只投递新版本


def test_periodic_force_regenerate_invalid_source_returns_40923(
    client, analyzed_run, session_factory, monkeypatch
):
    """schema v1 来源 force=true：HTTP 409 + code 40923 + 安全 details。"""
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    with session_factory() as db:
        _insert_completed_v2_periodic_report(
            db,
            project_id=analyzed_run["project_id"],
            snapshot={
                "scope_schema_version": 1,
                "run_ids": [11],
                "data_completeness": "complete",
            },
        )
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "template_code": "competitive_periodic_v2",
            "force_regenerate": True,
        },
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == 40923
    assert "冻结数据范围" in body["message"]
    details = body.get("data") or {}
    assert "report_id" in details
    assert "scope_schema_version" in details
    assert sent_report_ids == []


# ---------- 2.6 内部历史引用快照：普通 API 响应必须完全隔离 ----------

_INTERNAL_HISTORY_FIELDS = (
    "report_work_citation_history_snapshot",
    "report_work_citation_history_hash",
)


def _assert_no_history_leak(payload, *, label: str) -> None:
    serialized = json.dumps(payload, ensure_ascii=False)
    for field in _INTERNAL_HISTORY_FIELDS:
        assert field not in serialized, f"{label} 泄露内部字段 {field}"
    assert _HISTORY_LEAK_URL not in serialized, f"{label} 泄露完整文章 URL"
    assert _HISTORY_LEAK_QUESTION not in serialized, f"{label} 泄露完整问题文本"


def test_report_payload_omits_work_citation_history_snapshot(
    db, analyzed_run, session_factory
):
    """报告详情 payload 不含 2.6 内部快照与其 hash（行内已保存完整 URL 与问题）。"""
    from app.geo_monitoring.api.reports import _report_payload

    report = _insert_completed_v2_periodic_report(
        db, project_id=analyzed_run["project_id"]
    )
    assert report.report_work_citation_history_snapshot  # 行内确有内容
    payload = _report_payload(report)
    _assert_no_history_leak(payload, label="详情 payload")
    for field in _INTERNAL_HISTORY_FIELDS:
        assert field not in payload
    assert payload["data_scope_snapshot"]["template_code"] == "competitive_periodic_v2"
    assert "work_citation_history" not in payload["data_scope_snapshot"]


def test_periodic_api_create_and_list_and_detail_hide_history_snapshot(
    client, analyzed_run, session_factory, monkeypatch
):
    """创建（强制再生）响应、列表与详情均不返回两个内部字段与完整正文。"""
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    project_id = analyzed_run["project_id"]
    with session_factory() as db:
        _insert_completed_v2_periodic_report(db, project_id=project_id)

    resp = client.post(
        f"/api/geo-monitoring/projects/{project_id}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-19T16:00:00Z",
            "period_end": "2026-07-26T16:00:00Z",
            "template_code": "competitive_periodic_v2",
            "force_regenerate": True,
        },
    )
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "regenerated"
    _assert_no_history_leak(body["data"], label="创建响应")
    for field in _INTERNAL_HISTORY_FIELDS:
        assert field not in body["data"]["report"]

    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"status": "completed", "template_code": "competitive_periodic_v2"},
    ).json()
    assert listed["code"] == 0
    assert listed["data"]["items"], "应有 completed 报告"
    _assert_no_history_leak(listed["data"], label="列表响应")

    report_id = body["data"]["report"]["id"]
    detail = client.get(f"/api/geo-monitoring/reports/{report_id}").json()
    assert detail["code"] == 0
    _assert_no_history_leak(detail["data"], label="详情响应")
    for field in _INTERNAL_HISTORY_FIELDS:
        assert field not in detail["data"]
