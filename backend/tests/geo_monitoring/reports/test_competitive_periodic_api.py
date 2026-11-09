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
    # 自动三节在受理时冻结范围，Worker 只消费该版本自己的范围。
    assert report["data_completeness"] == "complete"
    assert report["data_scope_snapshot"]["scope_schema_version"] == 4
    with session_factory() as db:
        row = db.get(GeoReport, report["id"])
        assert row.report_weekly_operations_snapshot["scope"]["input_revision_id"] is None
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


def _seed_v2_works_with_events(
    session_factory,
    project_id: int,
    domains: list[str] | None = None,
    *,
    run_id: int | None = None,
) -> None:
    """为二期项目登记本期发布作品 + 引用事件（默认 travel.example；可多域名多候选）。

    ``run_id`` 必须传报告选中 Run 的真实 ID（作品引用按报告 Run 并集过滤）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent

    sh = ZoneInfo("Asia/Shanghai")
    domains = domains or ["travel.example"]
    with session_factory() as db:
        for index, domain in enumerate(domains):
            name = domain.split(".")[0]
            work = TrackedWork(
                project_id=project_id,
                title=f"{name}站作品",
                source_url=f"https://{domain}/in-period",
                normalized_url=f"https://{domain}/in-period",
                url_match_version=1,
                url_match_hash=f"hash-{domain}",
                normalized_domain=domain,
                source_name=f"{name}站",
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
                    observation_id=work.id * 100 + index + 1,
                    run_id=run_id or 1,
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
    """报告专用 Fake LLM：按 template_key 派发 plan / issue（不访问网络）。

    通过 ``_resolve_report_llm_client`` 注入 storage；可配置返回 failure、抛出异常、
    规划候选外信源，或指定某个 issue 的前若干次返回校验失败输出。
    """

    def __init__(
        self,
        *,
        failure=None,
        raises=None,
        unknown_source=False,
        fail_last_issue=False,
        fail_issue_attempts=1,
        fail_issue_field="problem",
        platform_fail_last_issue=False,
    ):
        self.call_count = 0
        self.last_request = None
        self.requests = []
        self._failure = failure
        self._raises = raises
        self._unknown_source = unknown_source
        self._fail_last_issue = fail_last_issue
        self._fail_issue_left = fail_issue_attempts
        self._fail_issue_field = fail_issue_field
        self._platform_fail_last_issue = platform_fail_last_issue
        self._planned_keys: list[str] = []

    def __call__(self, *args, **kwargs):
        return self

    # 与 AgentLLMClient 关闭契约一致：storage 在调用后于同一事件循环内关闭客户端
    async def aclose(self) -> None:
        return None

    def _issue_output(self, source_key: str, platforms: list[str]) -> dict:
        return {
            "problem": f"{source_key} 当前引用集中且覆盖不足，需要补齐内容",
            "how_to_optimize": f"建议在 {source_key} 发布专题文章并补充问答内容",
            "article_plan": [
                f"在 {source_key} 发布目的地攻略",
                f"在 {source_key} 发布实用问答",
            ],
            "expected_platforms": platforms,
            "recommendation": (
                f"建议优先补齐 {source_key} 高频问题对应内容以提升引用覆盖"
            ),
        }

    async def generate_structured(self, request):
        from app.geo_monitoring.agents.schemas import (
            ReportSourceOptimizationIssueOutput,
            ReportSourceOptimizationPlanOutput,
        )

        self.call_count += 1
        self.requests.append(request)
        self.last_request = request
        if self._raises is not None:
            raise self._raises
        if self._failure is not None:
            return self._failure
        if request.template_key == "report_source_optimization_plan":
            facts = json.loads(request.variables["fact_snapshot_json"])
            candidates = facts["source_candidates"]
            source_keys = [str(c["source_key"]) for c in candidates]
            self._planned_keys = list(source_keys)
            if self._unknown_source:
                # 规划候选外信源 → 规划校验失败，报告 failed
                source_keys = ["unknown.example"]
            parsed = ReportSourceOptimizationPlanOutput.model_validate(
                {
                    "overall_analysis": "基于第 1、2 章事实的总体判断",
                    "issue_plan": [
                        {
                            "source_key": key,
                            "priority": "P0" if index == 0 else "P1",
                        }
                        for index, key in enumerate(source_keys)
                    ],
                }
            )
        else:
            candidate = json.loads(request.variables["source_candidate_json"])
            source_key = str(candidate["source_key"])
            platforms = candidate.get("platform_codes") or []
            if (
                self._platform_fail_last_issue
                and self._planned_keys
                and source_key == self._planned_keys[-1]
            ):
                # 平台字段始终非法（返回 platform_name）→ 定向修正后仍 fail-closed
                platforms = ["通义千问"]
            issue = self._issue_output(source_key, platforms)
            if (
                self._fail_last_issue
                and self._planned_keys
                and source_key == self._planned_keys[-1]
                and self._fail_issue_left > 0
            ):
                self._fail_issue_left -= 1
                # 校验失败：指定字段不点名信源
                issue[self._fail_issue_field] = "建议补齐专题内容结构，提高引用覆盖"
            parsed = ReportSourceOptimizationIssueOutput.model_validate(issue)
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="2.0.0",
            input_metadata={},
            model="fake-report-model",
            prompt_tokens=10,
            completion_tokens=20,
            raw_text=json.dumps({"ok": True}, ensure_ascii=False),
        )


def test_v2_worker_persists_frozen_input_and_validated_llm_result(
    db, session_factory, report_storage, monkeypatch
):
    """Worker：先冻结脱敏输入，再调用规划 + 单问题 LLM，成功后落完整检查点并渲染上传。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.reports.report_source_optimization import (
        REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    result = out.report_llm_result_json
    assert result["schema_version"] == "2.0"
    assert result["status"] == "complete"
    assert result["issues"][0]["source_key"] == "travel.example"
    assert result["overall_analysis"] == "基于第 1、2 章事实的总体判断"
    assert out.report_llm_model == "fake-report-model"
    # 一次规划 + 每问题一次 detail（单候选 → 共 2 次调用）
    assert [r.template_key for r in fake_llm.requests] == [
        "report_source_optimization_plan",
        "report_source_optimization_issue",
    ]
    assert len(fake.uploads) == 1
    # 输入快照不含完整 URL / Prompt 原文
    raw_input = json.dumps(out.report_llm_input_snapshot, ensure_ascii=False)
    for forbidden in ("source_url", "normalized_url", "raw_text", "prompt_text"):
        assert forbidden not in raw_input


def test_v2_worker_calls_planner_once_and_each_issue_once(
    db, session_factory, report_storage, monkeypatch
):
    """两个候选：一次规划 + 每问题一次 detail；单个 detail 请求只含一个候选信源。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(
        session_factory,
        seed["project_id"],
        domains=["travel.example", "news.example"],
        run_id=seed["current_run_ids"][0],
    )
    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    keys = [r.template_key for r in fake_llm.requests]
    assert keys == [
        "report_source_optimization_plan",
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
    result = out.report_llm_result_json
    assert sorted(item["source_key"] for item in result["issues"]) == [
        "news.example",
        "travel.example",
    ]
    for request in fake_llm.requests[1:]:
        candidate = json.loads(request.variables["source_candidate_json"])
        assert candidate["source_key"] in ("travel.example", "news.example")
        assert "source_candidates" not in request.variables["source_candidate_json"]
        assert "travel.example" not in request.request_id
        assert "news.example" not in request.request_id


def test_v2_issue_failure_keeps_first_issue_failed_no_upload(
    db, session_factory, report_storage, monkeypatch
):
    """任一问题校验失败：报告 failed、不上传缺项 PDF，已校验问题保留在检查点。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(
        session_factory,
        seed["project_id"],
        domains=["travel.example", "news.example"],
        run_id=seed["current_run_ids"][0],
    )
    fake_llm = _FakeReportLLM(
        fail_last_issue=True, fail_issue_attempts=2, fail_issue_field="how_to_optimize"
    )
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    result = out.report_llm_result_json
    assert result["status"] == "in_progress"
    plan_keys = [item["source_key"] for item in result["issue_plan"]]
    saved_keys = [item["source_key"] for item in result["issues"]]
    # 已校验问题保留；最后一个规划问题校验失败，不保存
    assert saved_keys == plan_keys[:1]
    assert fake.uploads == []
    assert "how_to_optimize" in out.error_message
    assert len(fake_llm.requests) == 4


def test_v2_issue_source_reference_retry_completes_and_uploads(
    db, session_factory, report_storage, monkeypatch
):
    """优化字段首次漏写信源，经一次修正通过后正常生成并上传完整报告。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(
        session_factory, seed["project_id"],
        domains=["travel.example", "news.example"], run_id=seed["current_run_ids"][0],
    )
    fake_llm = _FakeReportLLM(fail_last_issue=True, fail_issue_field="how_to_optimize")
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2")
    report = _make_v2_report(db, seed)
    fake = _FakeOSS()

    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)

    assert out.status == "completed"
    assert out.report_llm_result_json["status"] == "complete"
    assert len(out.report_llm_result_json["issues"]) == 2
    assert len(fake.uploads) == 1
    assert len(fake_llm.requests) == 4
    assert fake_llm.requests[-1].variables["source_retry_instruction"]


def test_v2_issue_platform_retry_failure_marks_failed_no_upload(
    db, session_factory, report_storage, monkeypatch
):
    """平台字段两次非法：只做一次定向修正即失败；报告 failed、失败 issue 不落检查点、不上传 PDF。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(
        session_factory,
        seed["project_id"],
        domains=["travel.example", "news.example"],
        run_id=seed["current_run_ids"][0],
    )
    fake_llm = _FakeReportLLM(platform_fail_last_issue=True)
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    report = _make_v2_report(db, seed)

    fake = _FakeOSS()
    out = process_report_generation(db, report.id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    # 失败摘要脱敏：只含字段与错误类别，不复述 LLM 返回的平台名
    assert out.error_message and "平台" in out.error_message
    assert "通义千问" not in out.error_message
    result = out.report_llm_result_json
    assert result["status"] == "in_progress"
    plan_keys = [item["source_key"] for item in result["issue_plan"]]
    saved_keys = [item["source_key"] for item in result["issues"]]
    # 已校验问题保留；两次非法的 issue 不进入检查点
    assert saved_keys == plan_keys[:1]
    assert "通义千问" not in json.dumps(result, ensure_ascii=False)
    assert fake.uploads == []
    # 有界：一次规划 + 每问题一次 detail + 失败问题一次定向修正
    assert [r.template_key for r in fake_llm.requests] == [
        "report_source_optimization_plan",
        "report_source_optimization_issue",
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
    # 定向修正请求携带允许 code 列表，且不复述 LLM 原文
    retry_request = fake_llm.requests[-1]
    instruction = retry_request.variables["platform_retry_instruction"]
    assert instruction and "平台" in instruction
    assert "通义千问" not in instruction
    assert json.loads(retry_request.variables["allowed_platform_codes_json"])


def test_v2_retry_resumes_checkpoint_and_only_calls_missing_issue(
    db, session_factory, report_storage, monkeypatch
):
    """报告级重试：复用规划与已完成问题，只补缺失问题，不重跑 planner。"""
    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(
        session_factory,
        seed["project_id"],
        domains=["travel.example", "news.example"],
        run_id=seed["current_run_ids"][0],
    )
    fake_llm = _FakeReportLLM(fail_last_issue=True, fail_issue_attempts=2)
    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_mod, "render_competitive_periodic_pdf", lambda html, ctx: b"%PDF-v2"
    )
    report = _make_v2_report(db, seed)

    first = process_report_generation(
        db, report.id, oss_client=_FakeOSS(), storage=report_storage
    )
    assert first.status == "failed"
    first_plan = [
        item["source_key"] for item in first.report_llm_result_json["issue_plan"]
    ]
    first_saved = [
        item["source_key"] for item in first.report_llm_result_json["issues"]
    ]
    assert first_saved == first_plan[:1]

    second = process_report_generation(
        db, report.id, oss_client=_FakeOSS(), storage=report_storage
    )
    assert second.status == "completed"
    result = second.report_llm_result_json
    assert result["status"] == "complete"
    assert sorted(item["source_key"] for item in result["issues"]) == [
        "news.example",
        "travel.example",
    ]
    # 第二次只调用缺失问题，不重跑 planner、不重复已完成问题
    # （第一次尝试 = plan + 成功 issue + 失败 issue 及一次修正，共 4 个请求）
    second_keys = [r.template_key for r in fake_llm.requests[4:]]
    assert second_keys == ["report_source_optimization_issue"]
    missing = first_plan[1]
    second_candidate = json.loads(
        fake_llm.requests[-1].variables["source_candidate_json"]
    )
    assert second_candidate["source_key"] == missing


def test_v2_retry_after_pdf_failure_reuses_saved_llm_result(
    db, session_factory, report_storage, monkeypatch
):
    """PDF 渲染失败重试：复用已保存的完整 LLM 结果，不重复调用 LLM（不重复付费）。"""
    from app.geo_monitoring.reports.html_to_pdf import HtmlToPdfError

    import app.geo_monitoring.reports.storage as storage_mod

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    assert fake_llm.call_count == 2

    second = process_report_generation(db, report.id, oss_client=_FakeOSS(), storage=report_storage)
    assert second.status == "completed"
    assert second.report_llm_result_json["issues"][0]["source_key"] == "travel.example"
    assert fake_llm.call_count == 2  # 重试未再次调用 LLM


def test_v2_llm_failure_marks_report_failed_and_never_uploads(
    db, session_factory, report_storage, monkeypatch
):
    """LLM 失败（解析失败）：报告 failed，输入已冻结、无结果、不上传缺章 PDF。"""
    import app.geo_monitoring.reports.storage as storage_mod
    from app.geo_monitoring.agents.llm import AgentLLMFailure

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
    _seed_v2_works_with_events(session_factory, seed["project_id"], run_id=seed["current_run_ids"][0])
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
