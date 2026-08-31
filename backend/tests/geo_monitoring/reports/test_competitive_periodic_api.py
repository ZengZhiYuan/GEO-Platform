"""二期竞争周期报告 API 测试：创建 / 预览 / 列表 / 幂等 / 模板隔离。

覆盖：template_code 默认 structured；二期接受自然周/月/季、拒绝年报；
同周期双模板并存与同模板幂等；预览无副作用（不建记录、不投递、不上传 OSS）；
报告中心 template_code 筛选；跨租户不可见沿用既有校验。
"""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.geo_monitoring.agents.llm import AgentLLMResult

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
        self.confirm_attempts = 0

    def upload(self, *, file_name, content, content_type):
        self.uploads.append((file_name, content, content_type))
        return "OSS-V2-1"

    def confirm(self, *, biz_id, oss_id):
        self.confirm_attempts += 1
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

# ---------- 报告 LLM 信源优化：Worker 冻结、调用、复用与失败处理 ----------


def _seed_v2_works_with_events(session_factory, project_id: int) -> None:
    """为二期项目登记一篇本期发布作品 + 一条引用事件（travel.example）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent

    sh = ZoneInfo("Asia/Shanghai")
    with session_factory() as db:
        work = TrackedWork(
            project_id=project_id,
            title="旅行站作品",
            source_url="https://travel.example/in-period",
            normalized_url="https://travel.example/in-period",
            url_match_version=1,
            url_match_hash="hash-work",
            normalized_domain="travel.example",
            source_name="旅行站",
            source_type="ota_travel",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=sh),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=project_id,
                work_id=work.id,
                observation_id=work.id * 100 + 1,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh),
                stat_date=datetime(2026, 8, 13).date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()


def _make_v2_report(db, seed: dict) -> GeoReport:
    report = GeoReport(
        project_id=seed["project_id"],
        run_id=None,
        status="pending",
        format="pdf",
        file_name="二期LLM周报.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 9, 16, 0, 0, tzinfo=SHANGHAI),
        period_end=datetime(2026, 8, 16, 16, 0, 0, tzinfo=SHANGHAI),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


class _FakeReportLLM:
    """报告专用 Fake LLM：从请求事实包派生合法结构化输出（不访问网络）。

    通过 ``resolve_agent_llm_client`` 注入 storage；可配置返回 failure、抛出异常
    或输出候选外信源。
    """

    def __init__(self, *, failure=None, raises=None, unknown_source=False):
        self.call_count = 0
        self.last_request = None
        self._failure = failure
        self._raises = raises
        self._unknown_source = unknown_source

    def __call__(self, *args, **kwargs):
        return self

    # 与 AgentLLMClient 关闭契约一致：storage 在调用后于同一事件循环内关闭客户端
    async def aclose(self) -> None:
        return None

    async def generate_structured(self, request):
        self.call_count += 1
        self.last_request = request
        if self._raises is not None:
            raise self._raises
        if self._failure is not None:
            return self._failure
        from app.geo_monitoring.agents.schemas import ReportSourceOptimizationOutput

        facts = json.loads(request.variables["fact_snapshot_json"])
        candidates = facts["source_candidates"]
        first = candidates[0]
        source_key = "unknown.example" if self._unknown_source else first["source_key"]
        platforms = first.get("platform_codes") or []
        parsed = ReportSourceOptimizationOutput.model_validate(
            {
                "overall_analysis": "基于第 1、2 章事实的总体判断",
                "priority_rows": [
                    {
                        "source_key": source_key,
                        "priority": "P0",
                        "core_problem": "引用集中",
                        "expected_platforms": platforms,
                        "expected_metric": "建议目标",
                    }
                ],
                "source_strategies": [
                    {
                        "source_key": source_key,
                        "source_problem": "信源问题",
                        "how_to_optimize": "怎么优化",
                        "article_plan": ["文旅攻略主题"],
                        "expected_platforms": platforms,
                        "expected_metric": "目标值",
                    }
                ],
            }
        )
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="1.0.0",
            input_metadata={},
            model="fake-report-model",
            prompt_tokens=10,
            completion_tokens=20,
            raw_text=json.dumps({"ok": True}, ensure_ascii=False),
        )


def test_v2_worker_persists_frozen_input_and_validated_llm_result(
    db, session_factory, report_storage, monkeypatch
):
    """Worker：先冻结脱敏输入，再调用报告 LLM，成功后落结构化结果并渲染上传。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.reports.report_source_optimization import (
        REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.report_llm_input_hash and len(out.report_llm_input_hash) == 64
    assert out.report_llm_schema_version == REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION
    assert out.report_llm_result_json["priority_rows"][0]["source_key"] == "travel.example"
    assert out.report_llm_result_json["overall_analysis"] == "基于第 1、2 章事实的总体判断"
    assert out.report_llm_model == "fake-report-model"
    assert fake_llm.call_count == 1
    assert len(fake.uploads) == 1
    # 输入快照不含完整 URL / Prompt 原文
    raw_input = json.dumps(out.report_llm_input_snapshot, ensure_ascii=False)
    for forbidden in ("source_url", "normalized_url", "raw_text", "prompt_text"):
        assert forbidden not in raw_input


def test_v2_retry_after_pdf_failure_reuses_saved_llm_result(
    db, session_factory, report_storage, monkeypatch
):
    """PDF 渲染失败重试：复用已保存的 LLM 结果，不重复调用 LLM（不重复付费）。"""
    from app.geo_monitoring.reports.html_to_pdf import HtmlToPdfError

    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    attempts = {"n": 0}

    def flaky_pdf(html, ctx):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise HtmlToPdfError("Chromium 崩溃")
        return b"%PDF-retry"

    monkeypatch.setattr(storage_mod, "render_competitive_periodic_pdf", flaky_pdf)
    report = _make_v2_report(db, seed)

    first = process_report_generation(db, report.id, oss_client=_FakeOSS(), storage=report_storage)
    assert first.status == "failed"
    assert first.report_llm_input_snapshot is not None
    assert first.report_llm_result_json is not None
    assert fake_llm.call_count == 1

    second = process_report_generation(db, report.id, oss_client=_FakeOSS(), storage=report_storage)
    assert second.status == "completed"
    assert second.report_llm_result_json["priority_rows"][0]["source_key"] == "travel.example"
    assert fake_llm.call_count == 1  # 重试未再次调用 LLM


def test_v2_llm_failure_marks_report_failed_and_never_uploads(
    db, session_factory, report_storage, monkeypatch
):
    """LLM 失败（解析失败）：报告 failed，输入已冻结、无结果、不上传缺章 PDF。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.agents.llm import AgentLLMFailure

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    failure = AgentLLMFailure(
        error_code="parse_failed",
        error_message="无法解析",
        prompt_version="1.0.0",
        input_metadata={},
        raw_text="{bad json",
        repair_attempted=False,
    )
    fake_llm = _FakeReportLLM(failure=failure)
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF"
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.report_llm_input_snapshot is not None
    assert out.report_llm_result_json is None
    assert fake.uploads == []


def test_v2_llm_transport_error_marks_report_failed(
    db, session_factory, report_storage, monkeypatch
):
    """LLM 传输失败：报告 failed，失败日志由既有 LLMCallLog 机制保存。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.agents.llm import AgentLLMError, AgentLLMErrorCategory

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    error = AgentLLMError(
        "transport timeout", category=AgentLLMErrorCategory.TIMEOUT, attempts=2
    )
    fake_llm = _FakeReportLLM(raises=error)
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert "timeout" in out.error_message
    assert fake.uploads == []


def test_v2_unconfigured_agent_llm_marks_report_failed(
    db, session_factory, report_storage, monkeypatch
):
    """Agent LLM 未配置：报告 failed，不静默交付空第 3 章。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.agents.llm import UnconfiguredAgentLLMClient

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    monkeypatch.setattr(
        storage_mod,
        "resolve_agent_llm_client",
        lambda: UnconfiguredAgentLLMClient(missing_fields=("AGENT_LLM_BASE_URL",)),
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.report_llm_result_json is None
    assert fake.uploads == []


def test_v2_llm_switch_disabled_with_candidates_marks_report_failed(
    db, session_factory, report_storage, monkeypatch
):
    """有候选信源但报告 LLM 开关关闭：报告失败，不能静默交付空第 3 章。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.core.config import get_settings

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    get_settings.cache_clear()
    monkeypatch.setenv("REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED", "false")
    get_settings.cache_clear()
    try:
        report = _make_v2_report(db, seed)
        fake = _FakeOSS()
        out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
        assert out.status == "failed"
        assert "开关" in out.error_message
        assert fake_llm.call_count == 0
        assert fake.uploads == []
    finally:
        get_settings.cache_clear()


def test_v2_unknown_candidate_output_marks_report_failed(
    db, session_factory, report_storage, monkeypatch
):
    """LLM 输出候选外信源：业务校验失败 → 报告 failed。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    fake_llm = _FakeReportLLM(unknown_source=True)
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert "候选" in out.error_message or "校验" in out.error_message
    assert fake.uploads == []


def test_v2_no_published_sources_skips_llm_and_completes(
    db, session_factory, report_storage, monkeypatch
):
    """无已发布作品引用事实：不调用 LLM，报告完成，第 3 章显示固定提示文案。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.reports.report_source_optimization import (
        NO_PUBLISHED_SOURCE_MESSAGE,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    captured = {}

    def fake_pdf(html, ctx):
        captured["html"] = html
        return b"%PDF-no-candidates"

    monkeypatch.setattr(storage_mod, "render_competitive_periodic_pdf", fake_pdf)
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert fake_llm.call_count == 0
    assert out.report_llm_input_snapshot is not None
    assert out.report_llm_result_json is None
    assert len(fake.uploads) == 1
    assert NO_PUBLISHED_SOURCE_MESSAGE in captured["html"]


def test_v2_first_generation_builds_context_once(
    db, session_factory, report_storage, monkeypatch
):
    """首次生成只构建一次第 1/2 章 context（修复前 _ensure 与渲染各构建一次）。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    calls = {"n": 0}
    original_build = storage_mod.build_competitive_periodic_context

    def counting(*args, **kwargs):
        calls["n"] += 1
        return original_build(*args, **kwargs)

    monkeypatch.setattr(storage_mod, "build_competitive_periodic_context", counting)
    report = _make_v2_report(db, seed)
    out = process_report_generation(db, report.id, oss_client=_FakeOSS(), storage=report_storage)
    assert out.status == "completed"
    assert calls["n"] == 1


def test_v2_existing_oss_id_skips_llm_and_only_confirms(
    db, session_factory, report_storage, monkeypatch
):
    """已有 oss_id：只重试 confirm，不渲染、不调用 LLM、不重复上传。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"])
    rendered = []

    def forbid_llm(*_args, **_kwargs):
        raise AssertionError("已有 oss_id 时不得解析 LLM 客户端")

    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", forbid_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda *a, **k: rendered.append(1) or b"X"
    )
    report = _make_v2_report(db, seed)
    report.oss_id = "OSS-PRE"
    report.file_size = 999
    report.checksum = "PRECHECKSUM"
    report.status = "failed"
    db.commit()

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert rendered == []
    assert fake.uploads == []
    assert fake.confirm_attempts == 1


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
