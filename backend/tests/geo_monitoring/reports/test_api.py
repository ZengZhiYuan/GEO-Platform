"""报告 API 与生成流程测试。"""

from __future__ import annotations

import pytest

import app.geo_monitoring.reports.storage  # noqa: F401
from app.geo_monitoring.reports.storage import GeoReport, ReportStorage, generate_report_content
from app.geo_monitoring.api import reports as reports_api
from app.worker.actors import report as report_actor


@pytest.fixture(autouse=True)
def configure_report_actor(session_factory):
    report_actor.configure_session_factory(session_factory)
    yield
    report_actor.reset_session_factory()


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
    assert report["relative_storage_path"].endswith(".pdf")
    assert report["file_size"] is None
    assert report["checksum"] is None
    assert sent_report_ids == [report["id"]]
    assert not (tmp_path / report["relative_storage_path"]).exists()


def test_generate_report_content_pdf_reportlab_produces_downloadable_pdf(
    client, session_factory, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("REPORT_PDF_ENGINE", "reportlab")
    from app.core.config import get_settings

    get_settings.cache_clear()
    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="pdf",
            file_name="report.pdf",
            relative_storage_path=(
                f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/8.pdf"
            ),
        )
        db.add(report)
        db.commit()
        report_id = report.id

        generate_report_content(db, report_id, storage=storage)

    download_resp = client.get(f"/api/geo-monitoring/reports/{report_id}/download")
    assert download_resp.status_code == 200
    assert download_resp.headers["content-type"] == "application/pdf"
    assert download_resp.content.startswith(b"%PDF")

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

    with session_factory() as db:
        generate_report_content(db, report_id, storage=storage)

    bad_resp = client.get(
        "/api/geoFrom-monitoring/reports/999999/download",
    )
    assert bad_resp.status_code in {200, 404}
    if bad_resp.status_code == 200:
        assert bad_resp.json()["code"] != 0

    good = client.get(f"/api/geo-monitoring/reports/{report_id}/download")
    assert good.status_code == 200


def test_delete_report_soft_deletes_and_removes_file(session_factory, analyzed_run, tmp_path):
    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="md",
            file_name="report.md",
            relative_storage_path=f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/5.md",
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        generate_report_content(db, report.id, storage=storage)
        relative = report.relative_storage_path
        report_id = report.id

    from app.geo_monitoring.reports.storage import delete_report

    with session_factory() as db:
        delete_report(db, report_id, storage=storage)
        row = db.get(GeoReport, report_id)
        assert row.is_deleted is True
        assert not storage.resolve_path(relative).exists()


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
            relative_storage_path=(
                f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/9.html"
            ),
        )
        db.add(report)
        db.commit()
        report_id = report.id

    report_actor.generate_report_task(report_id)

    with session_factory() as db:
        row = db.get(GeoReport, report_id)
        assert row.status == "completed"
        assert row.file_size and row.file_size > 0
        assert row.checksum
        assert row.completed_at is not None
        assert storage.read_bytes(row.relative_storage_path)
