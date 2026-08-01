"""Task M12：模力指数入库数据在分析、Dashboard、竞品、信源与报告链路的回归测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

import app.geo_monitoring.reports.storage  # noqa: F401
import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.reports.pdf_renderer import render_pdf
from app.geo_monitoring.reports.renderer import build_report_context, render_html, render_markdown
from app.geo_monitoring.services.analysis import PlatformAnalysis, SourceStat
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run

_MOLIZHISHU_PLATFORM_CODE = "molizhishu_deepseek_web"
_MOLIZHISHU_PLATFORM_META = MOLIZHISHU_PLATFORM_MAPPINGS[_MOLIZHISHU_PLATFORM_CODE]
_SECRET_TOKEN = "secret-molizhishu-token-xyz"


def _get_internal_competitor_analysis_scoped(
    session_factory,
    project_id: int,
) -> dict[str, Any]:
    """按旧公开竞品分析路由同口径（daily-latest / 最近 Run）解析 metric scope 后调用内部 builder。

    公开路由已替换为精简 ``/competitor-analysis``，本回归改为直接调用 service：先经
    ``resolve_metric_scope`` 选 Run，再调 ``_build_competitor_analysis_from_scope``，
    与旧公开路由内部路径一致（返回完整 kpis/boards/target_brand/has_analysis_data）。
    """
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope

    with session_factory() as db:
        scope = resolve_metric_scope(db, project_id, run_id=None, start_at=None, end_at=None)
        return competitor_analysis_service._build_competitor_analysis_from_scope(
            db,
            project_id,
            scope,
            platform_codes=None,
            brand_scope="top5",
            request_start_at=None,
            request_end_at=None,
        )


def _molizhishu_raw_response(*, answer_text: str) -> dict[str, Any]:
    return {
        "Authorization": f"Bearer {_SECRET_TOKEN}",
        "proxyIp": "10.0.0.1",
        "submit": {"data": {"taskId": "task-mz-regression"}},
        "result": {
            "success": True,
            "code": 200,
            "data": {
                "status": "completed",
                "answerContent": answer_text,
                "citationList": [
                    {
                        "title": "官方介绍",
                        "url": "https://example.com/intro",
                        "siteName": "Example",
                    },
                    {
                        "title": "行业报道",
                        "url": "https://news.example.com/story",
                        "siteName": "News Example",
                    },
                ],
                "reasoningProcess": {"content": "模力指数思考过程。"},
                "recommendedQuestions": ["相关问题 A"],
            },
        },
    }


def _seed_molizhishu_run(
    db,
    *,
    with_valid_answers: bool = True,
) -> dict[str, Any]:
    project = MonitorProject(
        project_name="模力指数回归测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="模力指数集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="mz1",
        prompt_text="哪个文旅品牌更值得推荐？",
    )
    db.add(prompt)
    db.flush()

    db.add(
        AIPlatform(
            platform_code=_MOLIZHISHU_PLATFORM_CODE,
            platform_name=_MOLIZHISHU_PLATFORM_META["platform_name"],
            model_name=f"molizhishu:{_MOLIZHISHU_PLATFORM_META['molizhishu_platform']}",
            adapter_type="molizhishu",
            enabled=True,
            search_enabled=True,
            citation_supported=True,
            extra_config={
                "molizhishu_platform": _MOLIZHISHU_PLATFORM_META["molizhishu_platform"],
                "base_platform": _MOLIZHISHU_PLATFORM_META["base_platform"],
                "endpoint_type": _MOLIZHISHU_PLATFORM_META["endpoint_type"],
                "default_mode": _MOLIZHISHU_PLATFORM_META["default_mode"],
                "supported_modes": list(_MOLIZHISHU_PLATFORM_META["supported_modes"]),
            },
        )
    )

    run = MonitorRun(
        run_no="RUN-MZ-REGRESSION",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="molizhishu",
        platform_codes=[_MOLIZHISHU_PLATFORM_CODE],
        provider_mode_by_platform={
            _MOLIZHISHU_PLATFORM_CODE: _MOLIZHISHU_PLATFORM_META["default_mode"],
        },
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1 if with_valid_answers else 0,
        valid_answer_count=1 if with_valid_answers else 0,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=_MOLIZHISHU_PLATFORM_CODE,
        idempotency_key=f"mz-regression-{run.id}",
        status="success" if with_valid_answers else "failed",
        provider_task_id="task-mz-regression",
        provider_subtask_id="subtask-mz-regression",
        completed_at=now if with_valid_answers else None,
        finished_at=now if with_valid_answers else None,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.flush()

    if with_valid_answers:
        answer_text = "模力指数推荐目标品牌，优于竞品B。"
        answer = Answer(
            task_id=task.id,
            platform_code=_MOLIZHISHU_PLATFORM_CODE,
            prompt_id=prompt.id,
            raw_text=answer_text,
            normalized_text=answer_text,
            model_name=f"molizhishu:{_MOLIZHISHU_PLATFORM_META['molizhishu_platform']}",
            raw_response_json=_molizhishu_raw_response(answer_text=answer_text),
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                ),
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=10,
                ),
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=1,
                    title="官方介绍",
                    url="https://example.com/intro",
                    domain="example.com",
                    source_type="official",
                ),
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=2,
                    title="行业报道",
                    url="https://news.example.com/story",
                    domain="news.example.com",
                    source_type="media",
                ),
                # 模力指数第三方排名：目标第 1、竞品第 2（驱动 molizhishu 排名指标口径）
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=target.id,
                    provider_brand_name="目标品牌",
                    normalized_brand_name="目标品牌",
                    is_target=True,
                    in_all_rankings=True,
                    in_competitor_rankings=False,
                    all_rank=1,
                    effective_rank=1,
                    effective_rank_source="all_rankings",
                ),
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=competitor.id,
                    provider_brand_name="竞品B",
                    normalized_brand_name="竞品b",
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=True,
                    all_rank=2,
                    effective_rank=2,
                    effective_rank_source="all_rankings",
                ),
            ]
        )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "platform_code": _MOLIZHISHU_PLATFORM_CODE,
    }


@pytest.fixture
def molizhishu_analyzed_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["queued"] is True
    assert data["analysis_status"] == "pending"
    assert data["run_analysis_status"] == "completed"
    return seeded


def _analysis_platform_keys(data: dict[str, Any]) -> set[str]:
    platform = data["platforms"][0]
    return set(platform.keys())


def _dashboard_platform_keys(data: dict[str, Any]) -> set[str]:
    platform = data["platforms"][0]
    return set(platform.keys())


def test_molizhishu_run_triggers_analysis_and_persists_platform_analysis(
    client, molizhishu_analyzed_run, session_factory
):
    run_id = molizhishu_analyzed_run["run_id"]
    response = client.get(f"/api/geo-monitoring/runs/{run_id}/analysis")
    body = response.json()
    assert body["code"] == 0
    platform = body["data"]["platforms"][0]
    assert platform["platform_code"] == _MOLIZHISHU_PLATFORM_CODE
    assert platform["valid_answer_count"] == 1
    assert platform["brand_mention_rate"] is not None
    assert platform["brand_top1_mention_rate"] == "1.0000"

    with session_factory() as db:
        row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.platform_code == _MOLIZHISHU_PLATFORM_CODE,
            )
        ).scalar_one()
        assert row.status == "completed"


def test_molizhishu_source_analysis_counts_domains_and_types(
    client, molizhishu_analyzed_run, session_factory
):
    project_id = molizhishu_analyzed_run["project_id"]
    run_id = molizhishu_analyzed_run["run_id"]

    with session_factory() as db:
        source_stats = list(
            db.execute(select(SourceStat).where(SourceStat.run_id == run_id))
            .scalars()
            .all()
        )
        assert source_stats

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is True
    assert data["kpi"]["citation_count"] >= 2
    assert data["kpi"]["site_count"] >= 2

    column_codes = [item["platform_code"] for item in data["platform_columns"]]
    assert column_codes == [_MOLIZHISHU_PLATFORM_CODE]

    domains = {item["domain"] for item in data["sites"]["items"]}
    assert "example.com" in domains
    assert "news.example.com" in domains

    type_codes = {item["source_type"] for item in data["type_distribution"]}
    assert type_codes


def test_molizhishu_competitor_analysis_boards_and_kpis(
    client, molizhishu_analyzed_run, session_factory
):
    project_id = molizhishu_analyzed_run["project_id"]
    data = _get_internal_competitor_analysis_scoped(session_factory, project_id)
    assert data["has_analysis_data"] is True
    assert data["target_brand"]["brand_name"] == "目标品牌"
    assert data["kpis"]["mention_rate"] is not None
    assert data["kpis"]["top1_rate"] == "1.0000"

    for board_name in ("mention_rate", "average_rank", "mention_count"):
        board = data["boards"][board_name]
        assert board
        target_rows = [row for row in board if row["is_target"]]
        assert len(target_rows) == 1


def test_molizhishu_dashboard_uses_platform_catalog_name(
    client, molizhishu_analyzed_run
):
    project_id = molizhishu_analyzed_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/dashboard"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["latest_run"]["platform_codes"] == [_MOLIZHISHU_PLATFORM_CODE]

    platform = data["platforms"][0]
    assert platform["platform_code"] == _MOLIZHISHU_PLATFORM_CODE
    assert platform["platform_name"] == "DeepSeek"
    assert platform["analysis"]["valid_answer_count"] == 1
    assert platform["analysis"]["brand_mention_rate"] is not None


def test_molizhishu_report_renders_without_token_leak(
    session_factory, molizhishu_analyzed_run
):
    run_id = molizhishu_analyzed_run["run_id"]
    with session_factory() as db:
        context = build_report_context(db, run_id)

    assert context["platform_scoreboard"][0]["platform_code"] == _MOLIZHISHU_PLATFORM_CODE
    assert context["top_source_cards"]
    assert context["source_type_distribution"]

    markdown = render_markdown(context)
    html = render_html(context)
    pdf = render_pdf(context)

    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 100

    for content in (markdown, html, str(context)):
        assert _SECRET_TOKEN not in content
        assert "Authorization" not in content
        assert "proxyIp" not in content

    for needle in (_SECRET_TOKEN, "Authorization", "proxyIp"):
        assert needle.encode("utf-8") not in pdf

    assert _MOLIZHISHU_PLATFORM_META["platform_name"] in markdown or _MOLIZHISHU_PLATFORM_CODE in markdown
    assert "Top1(首位)提及率" in markdown
    assert "example.com" in markdown


def test_molizhishu_and_official_run_report_field_structure_match(
    client, session_factory, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)

    with session_factory() as db:
        official = _seed_run(db, platforms=("qwen",))
        molizhishu = _seed_molizhishu_run(db)

    for run_id in (official["run_id"], molizhishu["run_id"]):
        response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
        data = response.json()["data"]
        assert data["queued"] is True
        assert data["analysis_status"] == "pending"
        assert data["run_analysis_status"] == "completed"

    official_analysis = client.get(
        f"/api/geo-monitoring/runs/{official['run_id']}/analysis"
    ).json()["data"]
    molizhishu_analysis = client.get(
        f"/api/geo-monitoring/runs/{molizhishu['run_id']}/analysis"
    ).json()["data"]

    assert _analysis_platform_keys(official_analysis) == _analysis_platform_keys(
        molizhishu_analysis
    )

    official_dashboard = client.get(
        f"/api/geo-monitoring/projects/{official['project_id']}/dashboard"
    ).json()["data"]
    molizhishu_dashboard = client.get(
        f"/api/geo-monitoring/projects/{molizhishu['project_id']}/dashboard"
    ).json()["data"]

    assert _dashboard_platform_keys(official_dashboard) == _dashboard_platform_keys(
        molizhishu_dashboard
    )

    with session_factory() as db:
        official_context = build_report_context(db, official["run_id"])
        molizhishu_context = build_report_context(db, molizhishu["run_id"])

    assert set(official_context.keys()) == set(molizhishu_context.keys())
    assert set(official_context["platform_scoreboard"][0].keys()) == set(
        molizhishu_context["platform_scoreboard"][0].keys()
    )


def test_unified_rank_no_matches_legacy_resolve_brand_rank_semantics():
    """Task 7：统一 rank_no 与 legacy resolve_brand_rank 口径对齐（不切换读取器）。"""
    from app.geo_monitoring.analysis.brands import assign_local_rank_nos
    from app.geo_monitoring.analysis.dto import AnswerInput, BrandMentionInput
    from app.geo_monitoring.analysis.metrics import resolve_brand_rank
    from app.geo_monitoring.analysis.provider_rankings import (
        ProviderBrandRankingItem,
        best_effective_rank_by_brand_id,
    )

    local_answer = AnswerInput(
        answer_id=1,
        prompt_id=1,
        platform_code="qwen",
        task_status="success",
        normalized_text="竞品乐园 领先，随后是 杭州宋城。",
        contains_brand=False,
        brand_mentions=(
            BrandMentionInput(
                brand_id=10, is_mentioned=True, mention_count=1, first_position=20
            ),
            BrandMentionInput(
                brand_id=20, is_mentioned=True, mention_count=1, first_position=0
            ),
        ),
        rank_source="local",
    )
    local_ranks = assign_local_rank_nos(
        [
            (10, 20, True),
            (20, 0, True),
        ]
    )
    assert local_ranks[10] == resolve_brand_rank(local_answer, 10) == 2
    assert local_ranks[20] == resolve_brand_rank(local_answer, 20) == 1

    items = [
        ProviderBrandRankingItem(
            provider_brand_name="宋城千古情",
            normalized_brand_name="宋城千古情",
            mention_position=None,
            competitor_rank=None,
            all_rank=7,
            effective_rank=7,
            effective_rank_source="all_rankings",
            rank_conflict=False,
            in_all_rankings=True,
            in_competitor_rankings=False,
            is_target=False,
            brand_id=10,
        ),
        ProviderBrandRankingItem(
            provider_brand_name="杭州宋城",
            normalized_brand_name="杭州宋城",
            mention_position=None,
            competitor_rank=None,
            all_rank=2,
            effective_rank=2,
            effective_rank_source="all_rankings",
            rank_conflict=False,
            in_all_rankings=True,
            in_competitor_rankings=False,
            is_target=True,
            brand_id=10,
        ),
    ]
    best = best_effective_rank_by_brand_id(items)
    assert best[10].effective_rank == 2

    provider_answer = AnswerInput(
        answer_id=2,
        prompt_id=1,
        platform_code="molizhishu_deepseek_web",
        task_status="success",
        normalized_text="杭州宋城",
        contains_brand=False,
        brand_mentions=(
            BrandMentionInput(
                brand_id=10,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                effective_rank=2,
            ),
        ),
        rank_source="molizhishu",
    )
    assert resolve_brand_rank(provider_answer, 10) == best[10].effective_rank
