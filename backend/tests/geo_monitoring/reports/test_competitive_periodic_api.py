"""二期竞争周期报告 API 测试：创建 / 预览 / 列表 / 幂等 / 模板隔离。

覆盖：template_code 默认 structured；二期接受自然周/月/季、拒绝年报；
同周期双模板并存与同模板幂等；预览无副作用（不建记录、不投递、不上传 OSS）；
报告中心 template_code 筛选；跨租户不可见沿用既有校验。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.geo_monitoring.reports.storage import GeoReport, process_report_generation
from app.geo_monitoring.services.template_subscription import upsert_template_subscription
from app.worker.actors import report as report_actor
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = "2026-08-09T16:00:00Z"  # 2026-08-10 00:00 Asia/Shanghai
WEEK_END = "2026-08-16T16:00:00Z"  # 2026-08-17 00:00 Asia/Shanghai


def _project(client, session_factory, **kwargs) -> dict:
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly", **kwargs)
    return seed


def test_periodic_api_v2_creates_weekly_report(
    client, session_factory, monkeypatch
):
    seed = _project(client, session_factory)
    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": "competitive_periodic_v2",
            "enqueue": True,
        },
    )
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "created"
    report = body["data"]["report"]
    assert report["template_code"] == "competitive_periodic_v2"
    # 完整度与范围快照在 worker 渲染时落库，创建期为 None
    assert report["data_completeness"] is None
    assert report["data_scope_snapshot"] is None
    assert "品牌竞争分析报告" in report["file_name"]
    assert sent == [report["id"]]


def test_periodic_api_defaults_to_structured_template(
    client, session_factory, monkeypatch
):
    seed = _project(client, session_factory)
    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "enqueue": True,
        },
    )
    body = resp.json()
    assert body["code"] == 0
    report = body["data"]["report"]
    assert report["template_code"] == "structured"
    assert "综合监测分析报告" in report["file_name"]


def test_periodic_api_v2_rejects_yearly(client, session_factory, monkeypatch):
    seed = _project(client, session_factory)
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
        json={
            "report_type": "yearly",
            "period_start": "2025-12-31T16:00:00Z",
            "period_end": "2026-12-31T16:00:00Z",
            "template_code": "competitive_periodic_v2",
        },
    )
    body = resp.json()
    assert body["code"] == 40060
    assert "competitive_periodic_v2" in body["message"]


def test_periodic_api_same_period_two_templates_coexist(
    client, session_factory, monkeypatch
):
    seed = _project(client, session_factory)
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)

    for template_code in ("competitive_periodic_v2", "structured"):
        resp = client.post(
            f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
            json={
                "report_type": "weekly",
                "period_start": WEEK_START,
                "period_end": WEEK_END,
                "template_code": template_code,
            },
        )
        assert resp.json()["data"]["action"] == "created"

    # 同模板重复触发 → reused（幂等键含 template_code）
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": "competitive_periodic_v2",
        },
    )
    assert resp.json()["data"]["action"] == "reused"

    with session_factory() as db:
        rows = db.execute(
            select(GeoReport).where(GeoReport.project_id == seed["project_id"])
        ).scalars().all()
    assert len(rows) == 2
    assert {r.template_code for r in rows} == {
        "competitive_periodic_v2",
        "structured",
    }


def test_periodic_preview_no_side_effects(client, session_factory, monkeypatch):
    """预览：返回 HTML，不创建记录、不投递任务、不上传 OSS、不调用 LLM。"""
    seed = _project(client, session_factory)
    sent: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent.append)
    from app.geo_monitoring.services import analysis as analysis_service
    import app.geo_monitoring.agents.llm as llm_module

    monkeypatch.setattr(analysis_service, "run_analysis", lambda *a, **k: (_ for _ in ()).throw(AssertionError("预览不得调用 Agent")))
    monkeypatch.setattr(llm_module, "AgentLLMClient", lambda *a, **k: (_ for _ in ()).throw(AssertionError("预览不得创建 LLM 客户端")))

    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": "competitive_periodic_v2",
        },
    )
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "GEO 品牌竞争分析周报" in resp.text
    assert sent == []  # 未投递任务
    with session_factory() as db:
        rows = db.execute(
            select(GeoReport).where(GeoReport.project_id == seed["project_id"])
        ).scalars().all()
    assert rows == []  # 未创建记录


def test_periodic_preview_rejects_yearly_and_structured(client, session_factory):
    seed = _project(client, session_factory)
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "yearly",
            "period_start": "2025-12-31T16:00:00Z",
            "period_end": "2026-12-31T16:00:00Z",
            "template_code": "competitive_periodic_v2",
        },
    )
    assert resp.json()["code"] == 40060

    resp2 = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": "structured",
        },
    )
    assert resp2.json()["code"] == 40060


def test_report_center_filters_by_template_code(client, session_factory, monkeypatch):
    seed = _project(client, session_factory)
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)
    for template_code in ("competitive_periodic_v2", "structured"):
        client.post(
            f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic",
            json={
                "report_type": "weekly",
                "period_start": WEEK_START,
                "period_end": WEEK_END,
                "template_code": template_code,
                "enqueue": False,
            },
        )
    # status 默认 completed → 两条 pending 不会出现；用 status 参数放宽查询
    resp = client.get(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports",
        params={"template_code": "competitive_periodic_v2", "status": "pending"},
    )
    data = resp.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["template_code"] == "competitive_periodic_v2"


def test_periodic_preview_respects_preview_disabled(client, session_factory, monkeypatch):
    seed = _project(client, session_factory)
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("REPORT_PREVIEW_ENABLED", "false")
    get_settings.cache_clear()
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": "competitive_periodic_v2",
        },
    )
    assert resp.json()["code"] == 40320
    get_settings.cache_clear()


class _FakeOSS:
    def __init__(self):
        self.uploads = []
        self.confirms = []

    def upload(self, *, file_name, content, content_type):
        self.uploads.append((file_name, content, content_type))
        return "OSS-V2-1"

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))


def test_v2_generation_pipeline_persists_snapshot_and_completeness(
    db, session_factory, report_storage, monkeypatch
):
    """worker 渲染路径：PDF 上传后完整度与范围快照随短事务落库。"""
    from app.geo_monitoring.reports.storage import process_report_generation

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    monkeypatch.setattr(
        "app.geo_monitoring.reports.storage.render_competitive_periodic_pdf",
        lambda html, ctx: b"%PDF-v2",
    )
    report = GeoReport(
        project_id=seed["project_id"],
        run_id=None,
        status="pending",
        format="pdf",
        file_name="测试二期周报.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 9, 16, 0, 0, tzinfo=datetime.now().astimezone().tzinfo).astimezone(datetime.now().astimezone().tzinfo),
        period_end=datetime(2026, 8, 16, 16, 0, 0, tzinfo=datetime.now().astimezone().tzinfo).astimezone(datetime.now().astimezone().tzinfo),
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.data_completeness == "complete"
    assert out.data_scope_snapshot["template_code"] == "competitive_periodic_v2"
    assert out.data_scope_snapshot["run_ids"]
    assert len(fake.uploads) == 1
    assert fake.uploads[0][1] == b"%PDF-v2"


def test_v2_generation_pipeline_chromium_failure_marks_failed(
    db, session_factory, report_storage, monkeypatch
):
    """Chromium 失败：报告标 failed（进入既有失败/重试），不交付缺章 PDF。"""
    from app.geo_monitoring.reports.html_to_pdf import HtmlToPdfError
    from app.geo_monitoring.reports.storage import process_report_generation

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")

    def _boom(html, ctx):
        raise HtmlToPdfError("Chromium 崩溃")

    monkeypatch.setattr(
        "app.geo_monitoring.reports.storage.render_competitive_periodic_pdf", _boom
    )
    report = GeoReport(
        project_id=seed["project_id"],
        run_id=None,
        status="pending",
        format="pdf",
        file_name="测试二期周报.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 9, 16, 0, 0, tzinfo=SHANGHAI).astimezone(datetime.now().astimezone().tzinfo),
        period_end=datetime(2026, 8, 16, 16, 0, 0, tzinfo=SHANGHAI).astimezone(datetime.now().astimezone().tzinfo),
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.error_message and "Chromium" in out.error_message
    assert fake.uploads == []  # 未上传任何缺章 PDF

def test_p15_preview_rejects_non_natural_period(client, session_factory, monkeypatch):
    """预览非法自然边界 → 40060（P1-5 修复验证）。"""
    from app.worker.actors import report as report_actor

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda _id: None)
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": "2026-08-10T00:00:00Z",  # 非周一自然周边界
            "period_end": "2026-08-17T00:00:00Z",
            "template_code": "competitive_periodic_v2",
        },
    )
    assert resp.json()["code"] == 40060
    assert "非法自然周期边界" in resp.json()["message"]

def test_p13_snapshot_freezes_cover_config(db, session_factory, report_storage, monkeypatch):
    """建档后修改订阅配置不影响本报告渲染（快照冻结）。"""
    from app.geo_monitoring.reports.competitive_periodic_renderer import (
        render_competitive_html,
    )
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as sf:
        upsert_template_subscription(
            sf, seed["project_id"], template_code="competitive_periodic_v2",
            report_type="weekly", enabled=True,
            location_label="杭州", display_title="快照标题", display_subtitle="快照副题",
        )
        sf.commit()

    captured = {}
    def fake_pdf(html, ctx):
        captured["title"] = ctx["report_meta"]["title"]
        captured["location"] = ctx["report_meta"]["location_label"]
        return b"%PDF-frozen"

    monkeypatch.setattr(storage_mod, "render_competitive_periodic_pdf", fake_pdf)

    report = GeoReport(
        project_id=seed["project_id"], run_id=None, status="pending", format="pdf",
        file_name="frozen.pdf", relative_storage_path=None,
        report_type="weekly", template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 9, 16, 0, 0, tzinfo=SHANGHAI),
        period_end=datetime(2026, 8, 16, 16, 0, 0, tzinfo=SHANGHAI),
        data_scope_snapshot={
            "prompt_ids": [1],
            "subscription": {
                "location_label": "杭州", "display_title": "快照标题", "display_subtitle": "快照副题",
            },
        },
    )
    db.add(report); db.commit(); db.refresh(report)
    # 建档后修改订阅（模拟排队期间变更）→ 渲染仍用快照
    with session_factory() as sf:
        upsert_template_subscription(
            sf, seed["project_id"], template_code="competitive_periodic_v2",
            report_type="weekly", enabled=True,
            location_label="改后地点", display_title="改后标题", display_subtitle="改后副题",
        )
        sf.commit()
    out = process_report_generation(db, report.id, oss_client=type("O", (), {
        "upload": lambda self, **k: "OSS-1", "confirm": lambda self, **k: None})(),
        storage=report_storage)
    assert out.status == "completed"
    assert captured["title"] == "快照标题"
    assert captured["location"] == "杭州"


def test_p11_cover_snapshot_survives_failed_first_render(
    db, session_factory, report_storage, monkeypatch
):
    """首次 Chromium 失败后重试：封面快照不丢失（P1-1 修复验证）。"""
    from app.geo_monitoring.reports.html_to_pdf import HtmlToPdfError
    from app.geo_monitoring.reports.storage import process_report_generation
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    attempts = {"n": 0}

    def flaky_pdf(html, ctx):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise HtmlToPdfError("Chromium 崩溃")
        return b"%PDF-retry"

    monkeypatch.setattr(storage_mod, "render_competitive_periodic_pdf", flaky_pdf)

    report = GeoReport(
        project_id=seed["project_id"], run_id=None, status="pending", format="pdf",
        file_name="retry.pdf", relative_storage_path=None,
        report_type="weekly", template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 9, 16, 0, 0, tzinfo=SHANGHAI),
        period_end=datetime(2026, 8, 16, 16, 0, 0, tzinfo=SHANGHAI),
        data_scope_snapshot={
            "subscription": {
                "location_label": "杭州", "display_title": "重试标题", "display_subtitle": None,
            }
        },
    )
    db.add(report); db.commit(); db.refresh(report)

    class _O:
        def upload(self, **k):
            return "OSS-1"
        def confirm(self, **k):
            pass

    out1 = process_report_generation(db, report.id, oss_client=_O(), storage=report_storage)
    assert out1.status == "failed"
    # 失败后快照仍保留封面配置
    assert out1.data_scope_snapshot["subscription"]["display_title"] == "重试标题"

    out2 = process_report_generation(db, report.id, oss_client=_O(), storage=report_storage)
    assert out2.status == "completed"
    assert out2.data_scope_snapshot["subscription"]["display_title"] == "重试标题"
