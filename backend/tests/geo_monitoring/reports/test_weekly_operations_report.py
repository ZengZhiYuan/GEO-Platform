"""周报运营复盘接入 Worker、版本链、HTML 与实时预览。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update

import app.geo_monitoring.reports.storage as storage_mod
from app.geo_monitoring.agents.llm import AgentLLMResult
from app.geo_monitoring.agents.schemas import (
    WeeklyOperationsNarrativeOutput,
)
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    trigger_periodic_report_for_project,
)
from app.geo_monitoring.reports.storage import (
    GeoReport,
    process_report_generation,
)
from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2
from app.geo_monitoring.reports.weekly_operations_narrative import (
    build_weekly_operations_sections,
    WEEKLY_OPERATIONS_MODULE_KEYS,
)
from app.geo_monitoring.services.weekly_report_inputs import (
    append_weekly_report_input,
)
from app.geo_monitoring.weekly_report_input_models import WeeklyReportInput
from app.geo_monitoring.weekly_report_input_schemas import WeeklyReportInputSubmit
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
    shutdown_id_generator,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
UTC_START = WEEK_START.astimezone(timezone.utc)
UTC_END = WEEK_END.astimezone(timezone.utc)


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
            raise RuntimeError("upload failed")
        self.uploads.append((file_name, content, content_type))
        oss_id = f"OSS-{len(self.uploads)}"
        self.objects[oss_id] = (file_name, content, content_type)
        return oss_id

    def confirm(self, *, biz_id, oss_id):
        self.confirm_attempts += 1
        if self._fail_confirm > 0:
            self._fail_confirm -= 1
            raise RuntimeError("confirm failed")
        self.confirms.append((biz_id, oss_id))



class FakeWeeklyLLM:
    """同时服务运营复盘归纳与第 3 章信源优化（后者仅在存在候选时触发）。"""

    def __init__(self, *, narrative=None, unexpected=False):
        self.narrative = narrative or WeeklyOperationsNarrativeOutput()
        self.unexpected = unexpected
        self.requests = []
        self.call_count = 0
        self._planned = []

    async def aclose(self):
        return None

    async def generate_structured(self, request):
        from app.geo_monitoring.agents.schemas import (
            ReportSourceOptimizationIssueOutput,
            ReportSourceOptimizationPlanOutput,
        )

        self.call_count += 1
        self.requests.append(request)
        if request.template_key in WEEKLY_OPERATIONS_MODULE_KEYS:
            parsed = request.output_schema.model_validate({
                key: value for key, value in self.narrative.model_dump(mode="json").items()
                if key in request.output_schema.model_fields
            })
        elif request.template_key == "report_source_optimization_plan":
            facts = json.loads(request.variables["fact_snapshot_json"])
            keys = [str(item["source_key"]) for item in facts["source_candidates"]]
            self._planned = list(keys)
            parsed = ReportSourceOptimizationPlanOutput.model_validate(
                {
                    "overall_analysis": "基于事实的总体分析",
                    "issue_plan": [
                        {"source_key": key, "priority": "P1"} for key in keys
                    ],
                }
            )
        elif request.template_key == "report_source_optimization_issue":
            candidate = json.loads(request.variables["source_candidate_json"])
            parsed = ReportSourceOptimizationIssueOutput.model_validate(
                {
                    "problem": f"{candidate['source_key']} 引用覆盖不足",
                    "how_to_optimize": f"建议补齐 {candidate['source_key']} 内容",
                    "article_plan": [f"{candidate['source_key']} 攻略"],
                    "expected_platforms": candidate.get("platform_codes") or ["qwen"],
                    "recommendation": f"建议优先补齐 {candidate['source_key']} 内容",
                }
            )
        else:
            raise AssertionError(f"unexpected template {request.template_key}")
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="1.0.0",
            input_metadata={},
            model="fake-weekly-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="",
        )


@pytest.fixture
def ops_seed(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["夜游"],
        prompt_specs=[
            {"code": "p1", "text": "杭州夜游怎么安排？", "core_keyword": "夜游"}
        ],
    )
    try:
        yield seed
    finally:
        shutdown_id_generator()


def _payload(**overrides):
    payload = {
        "baseline_refs": [],
        "publication_coverage": "complete",
        "publications": [],
        "campaigns": [],
        "legacy_promoted_work_ids": [],
        "observations": [],
        "confirmed_actions": [
            {
                "action_key": "a1",
                "finding_key": "f1",
                "owner_role": "optimization_team",
                "owner_name": "张三",
                "deliverable": "补齐西湖夜游路线资料",
                "due_at": (UTC_START + timedelta(days=10)).isoformat(),
                "retest_metric": "夜游问题路线提及率",
                "confirmation_status": "confirmed",
            }
        ],
        "previous_action_updates": [],
    }
    payload.update(overrides)
    return payload


def _create_input(session_factory, seed, *, payload=None, key="k1", base_revision=0):
    request = WeeklyReportInputSubmit.model_validate(
        {
            "period_start": UTC_START.isoformat(),
            "period_end": UTC_END.isoformat(),
            "base_revision": base_revision,
            "submission_key": key,
            "schema_version": 1,
            "payload": payload or _payload(),
        }
    )
    with session_factory() as db:
        return append_weekly_report_input(db, seed["project_id"], request)


def _trigger(session_factory, seed, *, force=False):
    dispatched: list[int] = []
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            PeriodicReportTriggerRequest(
                report_type="weekly",
                period_start=UTC_START,
                period_end=UTC_END,
                enqueue=False,
                template_code=COMPETITIVE_PERIODIC_V2,
                force_regenerate=force,
            ),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        return result.report.id if result.report is not None else None, result.action


def _process(session_factory, report_id, oss, llm=None, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(
            storage_mod,
            "_resolve_report_llm_client",
            lambda: llm or FakeWeeklyLLM(),
        )
    with session_factory() as db:
        return process_report_generation(db, report_id, oss_client=oss)


def test_input_freezes_revision_and_renders_chapters(
    session_factory, ops_seed, monkeypatch
):
    input_row = _create_input(session_factory, ops_seed)
    report_id, action = _trigger(session_factory, ops_seed)
    assert action == "created"
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        snapshot = report.report_weekly_operations_snapshot
        assert snapshot["phase"] == "accepted"
        assert snapshot["scope"]["input_revision_id"] == input_row.id
        assert snapshot["scope"]["input_hash"] == input_row.payload_hash

    oss = FakeOSS()
    out = _process(
        session_factory, report_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert out.status == "completed", out.error_message
    snapshot = out.report_weekly_operations_snapshot
    assert snapshot["phase"] == "sections_ready"
    assert snapshot["facts"]["input"]["revision_id"] == input_row.id
    assert snapshot["sections"]["chapter6"]["actions"][0]["status"] == "confirmed"
    html = oss.uploads[0][1].decode("utf-8")
    assert '<h4 class="weekly-summary-title">工作说明</h4>' in html
    assert '<h4 class="weekly-summary-title">大模型变化情况</h4>' in html
    assert '<h4 class="weekly-summary-title">下周工作重点</h4>' in html
    assert "本周发布 0 篇" in html
    assert "补齐西湖夜游路线资料" in html


def test_weekly_summary_renders_top3_sources_focus_and_platform_actions(
    session_factory, ops_seed, monkeypatch
):
    from app.geo_monitoring.models import TrackedWork

    with session_factory() as db:
        url = "https://example.com/weekly-article"
        db.add(
            TrackedWork(
                project_id=ops_seed["project_id"],
                title="杭州夜游路线与票务攻略",
                source_url=url,
                normalized_url=url,
                normalized_domain="example.com",
                url_match_hash="b" * 64,
                url_match_version=1,
                source_type="news_media",
                link_status="normal",
                published_at=UTC_START,
            )
        )
        db.commit()
    report_id, _ = _trigger(session_factory, ops_seed)
    narrative = WeeklyOperationsNarrativeOutput.model_validate(
        {
            "publication_significance": "本周内容旨在补强夜游路线与票务信息。",
            "source_analysis": "回答来源结构变化需要结合内容可引用性继续观察。",
            "content_focus_changes": [
                {
                    "core_keyword": "夜游",
                    "focus_change": "引用标题从通用推荐转向路线与票务细节。",
                }
            ],
            "publication_reinforcement": "发布内容主要用于补强夜间路线信息缺口。",
            "platform_actions": [
                {
                    "platform_code": "qwen",
                    "problems": ["夜游内容缺少路线细节"],
                    "strategies": ["补充可引用的路线攻略"],
                }
            ],
        }
    )
    oss = FakeOSS()
    out = _process(
        session_factory, report_id, oss, FakeWeeklyLLM(narrative=narrative), monkeypatch
    )
    assert out.status == "completed", out.error_message
    html = oss.uploads[0][1].decode("utf-8")
    work = html.split('<h4 class="weekly-summary-title">工作说明</h4>')[1].split(
        '<h4 class="weekly-summary-title">大模型变化情况</h4>'
    )[0]
    assert "Top3率（以上周数据为基准）" in work
    assert "本周内容旨在补强夜游路线与票务信息。" in work
    model = html.split('<h4 class="weekly-summary-title">大模型变化情况</h4>')[1].split(
        '<h4 class="weekly-summary-title">下周工作重点</h4>'
    )[0]
    assert "各平台引用来源占比变化" in model
    assert "核心词引用内容侧重变化" in model
    assert "发布内容补强方向" in model
    assert "引用标题从通用推荐转向路线与票务细节。" in model
    assert "提及率" not in model and "Top3" not in model
    actions = html.split('<h4 class="weekly-summary-title">下周工作重点</h4>')[1].split(
        "</section>"
    )[0]
    assert "问题——夜游内容缺少路线细节" in actions
    assert "策略——补充可引用的路线攻略" in actions
    assert "优化团队" not in actions and "负责人" not in actions


def test_weekly_summary_is_bullets_between_toc_and_first_chapter(
    session_factory, ops_seed, monkeypatch
):
    report_id, _ = _trigger(session_factory, ops_seed)
    oss = FakeOSS()
    llm = FakeWeeklyLLM(narrative=WeeklyOperationsNarrativeOutput(
        chapter4_summary="本周根据现有监测结果归纳内容覆盖。",
    ))
    out = _process(session_factory, report_id, oss, llm, monkeypatch)
    assert out.status == "completed", out.error_message
    html = oss.uploads[0][1].decode("utf-8")
    toc_end = html.index("</nav>")
    summary_start = html.index('<section class="weekly-operations-summary"')
    summary_end = html.index("</section>", summary_start)
    assert toc_end < summary_start < summary_end < html.index('id="s1"')
    summary = html[summary_start:summary_end]
    assert "<table" not in summary
    assert "<h2" not in summary
    assert summary.count("<li>") >= 6
    assert "工作说明" in summary and "大模型变化情况" in summary and "下周工作重点" in summary
    toc = html[html.index('<nav class="toc">'):toc_end]
    assert toc.count("<li>") == 3
    for chapter in (4, 5, 6):
        assert f'id="s{chapter}"' not in html
        assert f'href="#s{chapter}"' not in html


def test_work_summary_automatically_mentions_new_poi_from_answer_evidence(
    session_factory, ops_seed, monkeypatch
):
    from app.geo_monitoring.observation_models import Observation

    with session_factory() as db:
        for row in db.scalars(select(Observation).where(
            Observation.run_id.in_(ops_seed["current_run_ids"]), Observation.platform_code == "qwen",
        )).all():
            row.normalized_text = "普通文旅回答。" * 80 + "补充百度地图 POI 地点信息。"
        db.commit()
    report_id, _ = _trigger(session_factory, ops_seed)
    llm, oss = FakeWeeklyLLM(), FakeOSS()
    out = _process(session_factory, report_id, oss, llm, monkeypatch)
    assert out.status == "completed", out.error_message
    html = oss.uploads[0][1].decode("utf-8")
    work = html.split('<h4 class="weekly-summary-title">工作说明</h4>')[1].split('<h4 class="weekly-summary-title">大模型变化情况</h4>')[0]
    assert "新观察到「百度地图 POI/地点信息表述」" in work
    assert "上期可比回答未检出" in work
    request = next(r for r in llm.requests if r.template_key == "weekly_operations_work")
    fact_pack = json.loads(request.variables["fact_pack_json"])
    assert any(hint["key"] == "baidu_poi_text" for hint in fact_pack["chapter4"]["answer_elements"])


def test_parallel_modules_release_transactions_close_client_and_audit_each_part(
    session_factory, ops_seed, monkeypatch
):
    import asyncio

    report_id, _ = _trigger(session_factory, ops_seed)
    with session_factory() as db:
        class LifecycleLLM(FakeWeeklyLLM):
            active = 0
            closed = 0

            async def generate_structured(self, request):
                assert not db.in_transaction()
                self.active += 1
                await asyncio.sleep(0)
                try:
                    return await super().generate_structured(request)
                finally:
                    self.active -= 1

            async def aclose(self):
                assert self.active == 0
                self.closed += 1

        llm = LifecycleLLM()
        monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", lambda: llm)
        result = process_report_generation(db, report_id, oss_client=FakeOSS())
    assert result.status == "completed", result.error_message
    assert llm.closed == 1
    audit = result.report_weekly_operations_snapshot["narrative"]
    assert audit["schema_version"] == "3.0"
    assert set(audit["modules"]) == set(WEEKLY_OPERATIONS_MODULE_KEYS)
    assert all(item["status"] == "ready" and item["model"] == "fake-weekly-model" for item in audit["modules"].values())


def test_revision_after_acceptance_is_not_used_until_fresh(
    session_factory, ops_seed, monkeypatch
):
    first = _create_input(session_factory, ops_seed, key="v1")
    report_id, _ = _trigger(session_factory, ops_seed)
    second = _create_input(
        session_factory,
        ops_seed,
        key="v2",
        base_revision=1,
        payload=_payload(
            confirmed_actions=[
                {
                    "action_key": "a2",
                    "finding_key": "f2",
                    "owner_role": "brand_side",
                    "owner_name": "李四",
                    "deliverable": "补充夜间接驳信息",
                    "retest_metric": "接驳路线提及率",
                    "confirmation_status": "confirmed",
                }
            ]
        ),
    )
    out = _process(
        session_factory, report_id, FakeOSS(), FakeWeeklyLLM(), monkeypatch
    )
    assert out.report_weekly_operations_snapshot["facts"]["input"]["revision_id"] == first.id

    fresh_id, action = _trigger(session_factory, ops_seed, force=True)
    assert action == "regenerated"
    with session_factory() as db:
        fresh = db.get(GeoReport, fresh_id)
        assert (
            fresh.report_weekly_operations_snapshot["scope"]["input_revision_id"]
            == second.id
        )


def test_retry_reuses_frozen_facts_and_sections(
    session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed)
    report_id, _ = _trigger(session_factory, ops_seed)
    first_llm = FakeWeeklyLLM()
    first = _process(
        session_factory, report_id, FakeOSS(fail_upload=1), first_llm, monkeypatch
    )
    assert first.status == "failed"
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        frozen_hash = report.report_weekly_operations_hash
        facts_hash = report.report_weekly_operations_snapshot["facts"]["input"][
            "input_hash"
        ]
        assert report.report_weekly_operations_snapshot["phase"] == "sections_ready"

    second_llm = FakeWeeklyLLM()
    second = _process(
        session_factory, report_id, FakeOSS(), second_llm, monkeypatch
    )
    assert second.status == "completed"
    assert second_llm.call_count == 0
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        assert report.report_weekly_operations_hash == frozen_hash
        assert (
            report.report_weekly_operations_snapshot["facts"]["input"]["input_hash"]
            == facts_hash
        )


def test_legacy_ready_sections_render_summary_without_new_llm_call(
    session_factory, ops_seed, monkeypatch
):
    from copy import deepcopy
    from app.geo_monitoring.reports.report_source_optimization import canonical_json_hash

    report_id, _ = _trigger(session_factory, ops_seed)
    first = _process(session_factory, report_id, FakeOSS(fail_upload=1), FakeWeeklyLLM(), monkeypatch)
    assert first.status == "failed"
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        snapshot = deepcopy(report.report_weekly_operations_snapshot)
        snapshot["sections"]["chapter4"].pop("points", None)
        snapshot["sections"]["chapter5"].pop("points", None)
        report.report_weekly_operations_snapshot = snapshot
        report.report_weekly_operations_hash = canonical_json_hash(snapshot)
        db.commit()
        frozen_hash = report.report_weekly_operations_hash
    llm, oss = FakeWeeklyLLM(), FakeOSS()
    out = _process(session_factory, report_id, oss, llm, monkeypatch)
    assert out.status == "completed"
    assert llm.requests == []
    assert out.report_weekly_operations_hash == frozen_hash
    assert '<section class="weekly-operations-summary"' in oss.uploads[0][1].decode("utf-8")


def test_stale_worker_cannot_overwrite_snapshot(
    session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed)
    report_id, _ = _trigger(session_factory, ops_seed)
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    from app.geo_monitoring.reports import weekly_operations_facts as facts_mod

    real_build = facts_mod.build_weekly_operations_facts

    def build_then_lose_claim(db, report, frozen_scope, context):
        facts = real_build(db, report, frozen_scope, context)
        # 模拟另一 Worker 已把快照推进到 sections_ready：旧 hash CAS 必须失败
        current = report.report_weekly_operations_snapshot
        advanced = {
            **current,
            "phase": "sections_ready",
            "sections": {"winner": True},
        }
        db.execute(
            update(GeoReport)
            .where(GeoReport.id == report.id)
            .values(
                report_weekly_operations_snapshot=advanced,
                report_weekly_operations_hash=canonical_json_hash(advanced),
            )
        )
        db.commit()
        return facts

    monkeypatch.setattr(
        facts_mod, "build_weekly_operations_facts", build_then_lose_claim
    )
    oss = FakeOSS()
    out = _process(
        session_factory, report_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert out.status == "generating"
    assert oss.uploads == []
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        assert report.report_weekly_operations_snapshot["phase"] == "sections_ready"
        assert report.report_weekly_operations_snapshot["sections"] == {"winner": True}


def test_snapshot_hash_mismatch_fails_without_upload(
    session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed)
    report_id, _ = _trigger(session_factory, ops_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        report.report_weekly_operations_hash = "0" * 64
        db.commit()
    oss = FakeOSS()
    out = _process(
        session_factory, report_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert out.status == "failed"
    assert "快照" in (out.error_message or "")
    assert oss.uploads == []


def test_existing_oss_id_only_retries_confirm(
    session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed)
    report_id, _ = _trigger(session_factory, ops_seed)
    first = _process(
        session_factory,
        report_id,
        FakeOSS(fail_confirm=1),
        FakeWeeklyLLM(),
        monkeypatch,
    )
    assert first.status == "failed"
    assert first.oss_id

    second_llm = FakeWeeklyLLM()
    second = _process(
        session_factory, report_id, FakeOSS(), second_llm, monkeypatch
    )
    assert second.status == "completed"
    assert second_llm.call_count == 0


def test_preview_reads_input_without_writes_or_llm(
    client, session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed)
    with session_factory() as db:
        report_count = db.scalar(select(func.count()).select_from(GeoReport))
        input_count = db.scalar(
            select(func.count()).select_from(WeeklyReportInput)
        )

    def _fail():
        raise AssertionError("preview must not resolve an LLM client")

    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", _fail)
    resp = client.post(
        f"/api/geo-monitoring/projects/{ops_seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": UTC_START.isoformat(),
            "period_end": UTC_END.isoformat(),
            "template_code": COMPETITIVE_PERIODIC_V2,
        },
    )
    assert resp.status_code == 200
    html = resp.text
    assert '<h4 class="weekly-summary-title">工作说明</h4>' in html
    assert "实时预览" in html
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(GeoReport)) == report_count
        assert (
            db.scalar(select(func.count()).select_from(WeeklyReportInput))
            == input_count
        )


def test_report_without_input_automatically_calls_llm_and_renders_chapters(
    session_factory, ops_seed, monkeypatch
):
    from app.core.config import get_settings

    monkeypatch.setenv("WEEKLY_OPERATIONS_CONFIRM_ENABLED", "false")
    get_settings.cache_clear()
    assert get_settings().WEEKLY_OPERATIONS_CONFIRM_ENABLED is False
    report_id, _ = _trigger(session_factory, ops_seed)
    with session_factory() as db:
        assert db.get(GeoReport, report_id).report_weekly_operations_snapshot is not None
        assert db.scalar(select(func.count()).select_from(WeeklyReportInput)) == 0
    oss = FakeOSS()
    llm = FakeWeeklyLLM(narrative=WeeklyOperationsNarrativeOutput(
        chapter4_summary="基于本周监测结果自动归纳工作重点。"
    ))
    out = _process(
        session_factory, report_id, oss, llm, monkeypatch
    )
    assert out.status == "completed"
    html = oss.uploads[0][1].decode("utf-8")
    assert '<h4 class="weekly-summary-title">工作说明</h4>' in html
    assert '<h4 class="weekly-summary-title">大模型变化情况</h4>' in html
    assert '<h4 class="weekly-summary-title">下周工作重点</h4>' in html
    assert "基于本周监测结果自动归纳工作重点。" in html
    assert out.report_weekly_operations_snapshot["sections"]["status"] == "ready"
    assert sum(r.template_key in WEEKLY_OPERATIONS_MODULE_KEYS for r in llm.requests) == 3


def test_automatic_fresh_reads_new_works_and_old_generation_stays_frozen(
    session_factory, ops_seed, monkeypatch
):
    from app.geo_monitoring.models import TrackedWork

    first_id, _ = _trigger(session_factory, ops_seed)
    with session_factory() as db:
        url = "https://example.com/late-weekly-work"
        db.add(TrackedWork(
            project_id=ops_seed["project_id"], title="晚登记作品", source_url=url,
            normalized_url=url, normalized_domain="example.com",
            url_match_hash="a" * 64, url_match_version=1,
            source_type="news_media", link_status="normal", published_at=UTC_START,
        ))
        db.commit()
    llm = FakeWeeklyLLM()
    old = _process(session_factory, first_id, FakeOSS(), llm, monkeypatch)
    assert old.status == "completed"
    assert old.report_weekly_operations_snapshot["facts"]["chapter4"]["publications"]["published_total"] == 0
    fresh_id, action = _trigger(session_factory, ops_seed, force=True)
    assert action == "regenerated"
    fresh = _process(session_factory, fresh_id, FakeOSS(), llm, monkeypatch)
    assert fresh.status == "completed"
    assert fresh.report_weekly_operations_snapshot["facts"]["chapter4"]["publications"]["published_total"] == 1
    assert sum(r.template_key in WEEKLY_OPERATIONS_MODULE_KEYS for r in llm.requests) == 6
    retry_llm = FakeWeeklyLLM()
    _process(session_factory, fresh_id, FakeOSS(), retry_llm, monkeypatch)
    assert retry_llm.requests == []


def test_legacy_report_without_operations_snapshot_keeps_original_chapters(
    session_factory, ops_seed, monkeypatch
):
    report_id, _ = _trigger(session_factory, ops_seed)
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        report.report_weekly_operations_snapshot = None
        report.report_weekly_operations_hash = None
        db.commit()
    oss = FakeOSS()
    llm = FakeWeeklyLLM()
    out = _process(session_factory, report_id, oss, llm, monkeypatch)
    assert out.status == "completed"
    assert '<h4 class="weekly-summary-title">工作说明</h4>' not in oss.uploads[0][1].decode("utf-8")
    assert not any(r.template_key in WEEKLY_OPERATIONS_MODULE_KEYS for r in llm.requests)


def test_preview_without_input_is_automatic_without_writes_or_llm(
    client, session_factory, ops_seed, monkeypatch
):
    def fail():
        raise AssertionError("preview must not resolve an LLM client")

    monkeypatch.setattr(storage_mod, "_resolve_report_llm_client", fail)
    resp = client.post(
        f"/api/geo-monitoring/projects/{ops_seed['project_id']}/reports/periodic/preview",
        json={
            "report_type": "weekly", "period_start": UTC_START.isoformat(),
            "period_end": UTC_END.isoformat(), "template_code": COMPETITIVE_PERIODIC_V2,
        },
    )
    assert resp.status_code == 200
    assert '<h4 class="weekly-summary-title">工作说明</h4>' in resp.text
    assert "实时预览" in resp.text
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(WeeklyReportInput)) == 0
        assert db.scalar(select(func.count()).select_from(GeoReport)) == 0


def test_html_escapes_operations_free_text(
    session_factory, ops_seed, monkeypatch
):
    malicious = '<script>alert("ops")</script>'
    _create_input(
        session_factory,
        ops_seed,
        payload=_payload(
            observations=[
                {
                    "observation_key": "o1",
                    "platform_code": "deepseek",
                    "observation_kind": "platform_notice",
                    "observed_at": (UTC_START + timedelta(days=1)).isoformat(),
                    "description": malicious,
                    "claim_status": "observed",
                }
            ]
        ),
    )
    report_id, _ = _trigger(session_factory, ops_seed)
    oss = FakeOSS()
    out = _process(
        session_factory, report_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert out.status == "completed"
    html = oss.uploads[0][1].decode("utf-8")
    assert malicious not in html
    assert "&lt;script&gt;" in html


@pytest.mark.parametrize("with_insights", [False, True])
def test_songcheng_synthetic_numbers_render_in_template(
    session_factory, ops_seed, with_insights
):
    """宋城合成样例：固定数字由服务端事实渲染，不依赖模型。"""
    from app.geo_monitoring.reports.competitive_periodic_context import (
        build_competitive_periodic_context,
    )
    from app.geo_monitoring.reports.competitive_periodic_renderer import (
        render_competitive_html,
    )

    facts_payload = {
        "schema_version": 1,
        "report": {
            "report_id": 1,
            "project_id": ops_seed["project_id"],
            "generation_no": 1,
            "report_type": "weekly",
            "period_start": UTC_START.isoformat(),
            "period_end": UTC_END.isoformat(),
            "timezone": "Asia/Shanghai",
        },
        "input": {
            "revision_id": 1,
            "revision_no": 1,
            "input_hash": "a" * 64,
            "cutoff_at": UTC_END.isoformat(),
            "publication_coverage": "complete",
        },
        "baselines": [],
        "chapter4": {
            "baseline_metrics": [
                {
                    "fact_key": "metric:1:deepseek:month_end",
                    "core_keyword_id": 1,
                    "core_keyword": "夜游",
                    "platform_code": "deepseek",
                    "platform_name": "DeepSeek",
                    "baseline_key": "month_end",
                    "baseline_label": "月底",
                    "current": {"mention_rate": "0.8807", "top3_rate": "0.5000"},
                    "baseline": {"mention_rate": "0.7312", "top3_rate": "0.4000"},
                    "mention_rate": "0.7312",
                    "top3_rate": "0.4000",
                    "denominator": 82,
                    "delta_mention_pp": "+14.95",
                    "delta_top3_pp": "+10.00",
                    "comparable": True,
                    "reason_code": None,
                    "reason_text": None,
                },
                {
                    "fact_key": "metric:1:doubao:milestone",
                    "core_keyword_id": 1,
                    "core_keyword": "亲子",
                    "platform_code": "doubao",
                    "platform_name": "豆包",
                    "baseline_key": "milestone",
                    "baseline_label": "里程碑",
                    "current": {"mention_rate": "0.3974", "top3_rate": "0.3000"},
                    "baseline": {"mention_rate": "0.6848", "top3_rate": "0.2000"},
                    "mention_rate": "0.6848",
                    "top3_rate": "0.2000",
                    "denominator": 90,
                    "delta_mention_pp": "-28.74",
                    "delta_top3_pp": "+10.00",
                    "comparable": True,
                    "reason_code": None,
                    "reason_text": None,
                },
            ],
            "publications": {
                "coverage": "complete",
                "headline": "本周发布 230 篇",
                "published_total": 230,
                "channel_distribution": [
                    {"channel_code": "wechat", "count": 133},
                    {"channel_code": "douyin", "count": 36},
                    {"channel_code": "weibo", "count": 58},
                    {"channel_code": "xiaohongshu", "count": 3},
                ],
                "campaign_distribution": [
                    {
                        "campaign_key": "summer",
                        "name": "夏日专项",
                        "count": 21,
                        "cross_week_count": 31,
                        "range_complete": True,
                    }
                ],
                "trackable_publication_count": 230,
                "promoted_work_count": 105,
                "cited_work_count": 105,
                "matched_answer_count": 105,
            },
            "cross_stats": {
                "denominator": 105,
                "top3_numerator": 96,
                "matched_top3": 96,
                "matched_not_top3": 9,
                "unmatched_top3": 0,
                "unmatched_not_top3": 0,
                "matched_rate": "1.0000",
                "matched_top3_rate": "0.9143",
                "top3_rate": "0.9143",
                "projection_status": "complete",
                "coverage": "complete",
                "calculated_through": None,
            },
            "observations": [],
            "fact_keys": [],
        },
        "chapter5": {"groups": [], "allowed_tags": [], "tag_labels": {}},
        "chapter6": {
            "confirmed_actions": [
                {
                    "action_key": "a1",
                    "finding_key": "f1",
                    "owner_role": "optimization_team",
                    "owner_role_label": "优化团队",
                    "owner_name": "张三",
                    "deliverable": "补齐路线资料",
                    "due_at": (UTC_START + timedelta(days=10)).isoformat(),
                    "dependencies": [],
                    "retest_metric": "夜游路线提及率",
                    "status": "confirmed",
                }
            ],
            "suggested_actions": [],
            "previous_action_updates": [],
        },
        "actions": {"confirmed": [], "suggested": []},
    }
    narrative = WeeklyOperationsNarrativeOutput.model_validate({
        "chapter4_insights": [
            {"fact_keys": ["metric:1:deepseek:month_end"], "metric": "mention_rate",
             "explanation": "夜游场景的品牌覆盖形成支撑，仍需结合回答内容复测。"},
            {"fact_keys": ["metric:1:doubao:milestone"], "metric": "mention_rate",
             "explanation": "亲子场景仍是后续内容补充的重点。"},
        ],
    }) if with_insights else None
    sections = build_weekly_operations_sections(facts_payload, narrative)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            ops_seed["project_id"],
            "weekly",
            UTC_START,
            UTC_END,
        )
    context["weekly_operations_sections"] = sections
    html = render_competitive_html(context)
    work = html.split('<h4 class="weekly-summary-title">工作说明</h4>')[1].split('<h4 class="weekly-summary-title">大模型变化情况</h4>')[0]
    for text in (
        "133",
        "58",
        "230",
        "品牌提及覆盖扩大",
        "上升 14.95 个百分点",
        "品牌提及覆盖收窄",
        "下降 28.74 个百分点",
        "105 条回答匹配到已登记作品，其中 96 条进入 Top3",
    ):
        assert text in work, text
    assert "补齐路线资料" in html
    assert "基准提及率" not in work and "91.43%" not in work
    assert work.count("<li>") == 4
    if with_insights:
        assert "夜游场景的品牌覆盖形成支撑" in work
        assert "亲子场景仍是后续内容补充的重点" in work


def test_old_and_fresh_versions_keep_separate_oss_artifacts(
    session_factory, ops_seed, monkeypatch
):
    _create_input(session_factory, ops_seed, key="v1")
    gen1_id, _ = _trigger(session_factory, ops_seed)
    oss = FakeOSS()
    gen1 = _process(
        session_factory, gen1_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert gen1.status == "completed"
    assert gen1.oss_id in oss.objects
    gen1_bytes = oss.objects[gen1.oss_id][1]

    _create_input(session_factory, ops_seed, key="v2", base_revision=1)
    gen2_id, action = _trigger(session_factory, ops_seed, force=True)
    assert action == "regenerated"
    gen2 = _process(
        session_factory, gen2_id, oss, FakeWeeklyLLM(), monkeypatch
    )
    assert gen2.status == "completed"
    assert gen2.oss_id != gen1.oss_id
    assert len(oss.objects) == 2
    # 旧版本产物仍保留且可独立读取；新版本不覆盖旧文件
    assert oss.objects[gen1.oss_id][1] == gen1_bytes
    # 新版本文件名带版本序号，旧对象不被覆盖（内容允许因生成时间相同而相同）
    assert oss.objects[gen1.oss_id][0] != oss.objects[gen2.oss_id][0]
    assert "(2)" in oss.objects[gen2.oss_id][0]
    with session_factory() as db:
        old = db.get(GeoReport, gen1_id)
        assert old.oss_id == gen1.oss_id
        assert old.status == "completed"
