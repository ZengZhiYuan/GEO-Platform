"""Task M12：模力指数入库数据在分析、Dashboard、竞品、信源与报告链路的回归测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.geo_monitoring.reports.storage  # noqa: F401
from app.core.config import get_settings
from app.core.database import get_db
from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
)
from app.geo_monitoring.reports.pdf_renderer import render_pdf
from app.geo_monitoring.reports.renderer import build_report_context, render_html, render_markdown
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
from app.main import app
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

_MOLIZHISHU_PLATFORM_CODE = "molizhishu_deepseek_web"
_MOLIZHISHU_PLATFORM_META = MOLIZHISHU_PLATFORM_MAPPINGS[_MOLIZHISHU_PLATFORM_CODE]
_SECRET_TOKEN = "secret-molizhishu-token-xyz"


@pytest.fixture
def canonical_fact_runtime(session_factory):
    """将事实表和进程级号段绑定到本测试的 SQLite session factory。"""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    try:
        yield
    finally:
        shutdown_id_generator()


@pytest.fixture
def client(session_factory, monkeypatch, canonical_fact_runtime):
    """让应用 lifespan 与请求依赖共享同一个 SQLite fact store。"""
    monkeypatch.setattr("app.core.database.SessionLocal", session_factory)
    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        get_settings.cache_clear()


def _get_internal_competitor_analysis_scoped(
    session_factory,
    project_id: int,
) -> dict[str, Any]:
    """调用当前 ObservationScope 竞品 builder。"""
    with session_factory() as db:
        return competitor_analysis_service.get_competitor_analysis(
            db,
            project_id,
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


def _seed_canonical_run(
    db,
    *,
    collection_source: str,
    platform_code: str,
    platform_name: str,
    adapter_type: str,
    run_no: str,
) -> dict[str, Any]:
    project = MonitorProject(
        project_name=f"{collection_source}-统一事实回归测试",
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
        set_name=f"{collection_source}-统一事实集",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=f"{collection_source}-p1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
        contains_brand=False,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.flush()

    platform = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == platform_code)
    ).scalar_one_or_none()
    if platform is None:
        extra_config = None
        if collection_source == "molizhishu":
            extra_config = {
                "molizhishu_platform": _MOLIZHISHU_PLATFORM_META[
                    "molizhishu_platform"
                ],
                "base_platform": _MOLIZHISHU_PLATFORM_META["base_platform"],
                "endpoint_type": _MOLIZHISHU_PLATFORM_META["endpoint_type"],
                "default_mode": _MOLIZHISHU_PLATFORM_META["default_mode"],
                "supported_modes": list(
                    _MOLIZHISHU_PLATFORM_META["supported_modes"]
                ),
            }
        platform = AIPlatform(
            platform_code=platform_code,
            platform_name=platform_name,
            model_name=(
                f"molizhishu:{_MOLIZHISHU_PLATFORM_META['molizhishu_platform']}"
                if collection_source == "molizhishu"
                else "test:qwen"
            ),
            adapter_type=adapter_type,
            enabled=True,
            search_enabled=True,
            citation_supported=True,
            extra_config=extra_config,
        )
        db.add(platform)
    else:
        platform.platform_name = platform_name
    db.flush()

    now = datetime.now(timezone.utc)
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        brand_scope_version="bs-v1",
        collection_source=collection_source,
        platform_codes=[platform_code],
        provider_mode_by_platform=(
            {platform_code: _MOLIZHISHU_PLATFORM_META["default_mode"]}
            if collection_source == "molizhishu"
            else None
        ),
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=now,
        finished_at=now,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()

    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    target_scope = next(
        row for row in scopes if row.configured_brand_id_snapshot == target.id
    )
    competitor_scope = next(
        row for row in scopes if row.configured_brand_id_snapshot == competitor.id
    )

    answer_text = "模力指数推荐目标品牌，优于竞品B。"
    observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=False,
        raw_text=answer_text,
        normalized_text=answer_text,
        model_name=(
            f"molizhishu:{_MOLIZHISHU_PLATFORM_META['molizhishu_platform']}"
            if collection_source == "molizhishu"
            else "test:qwen"
        ),
        raw_response_json=(
            _molizhishu_raw_response(answer_text=answer_text)
            if collection_source == "molizhishu"
            else {"model": "test:qwen", "answer": answer_text}
        ),
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=now,
    )
    db.add(observation)
    db.flush()
    rank_source = "molizhishu" if collection_source == "molizhishu" else "local"
    db.add_all(
        [
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=observation.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            ),
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=observation.id,
                observation_brand_id=None,
                analyzer_code="citation",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            ),
            ObservationBrand(
                id=next_segment_id(),
                observation_id=observation.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                rank_source=rank_source,
                rank_source_detail="all_rankings",
                in_provider_global_ranking=collection_source == "molizhishu",
                source_rank_json=(
                    {"provider": "molizhishu", "all_rank": 1}
                    if collection_source == "molizhishu"
                    else None
                ),
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            ),
            ObservationBrand(
                id=next_segment_id(),
                observation_id=observation.id,
                run_brand_scope_id=competitor_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=10,
                rank_no=2,
                rank_source=rank_source,
                rank_source_detail="all_rankings",
                in_provider_global_ranking=collection_source == "molizhishu",
                source_rank_json=(
                    {"provider": "molizhishu", "all_rank": 2}
                    if collection_source == "molizhishu"
                    else None
                ),
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=1,
                title="官方介绍",
                url="https://example.com/intro",
                domain="example.com",
                normalized_url="https://example.com/intro",
                normalized_domain="example.com",
                source_type="official",
                classifier_version=CURRENT_NORMALIZATION_VERSION,
                site_name="Example",
                is_citation=True,
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=2,
                title="行业报道",
                url="https://news.example.com/story",
                domain="news.example.com",
                normalized_url="https://news.example.com/story",
                normalized_domain="news.example.com",
                source_type="media",
                classifier_version=CURRENT_NORMALIZATION_VERSION,
                site_name="News Example",
                is_citation=True,
            ),
        ]
    )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "platform_code": platform_code,
        "observation_id": observation.id,
    }


def _seed_molizhishu_run(db) -> dict[str, Any]:
    return _seed_canonical_run(
        db,
        collection_source="molizhishu",
        platform_code=_MOLIZHISHU_PLATFORM_CODE,
        platform_name=_MOLIZHISHU_PLATFORM_META["platform_name"],
        adapter_type="molizhishu",
        run_no="RUN-MZ-REGRESSION",
    )


def _seed_official_run(db) -> dict[str, Any]:
    return _seed_canonical_run(
        db,
        collection_source="official",
        platform_code="qwen",
        platform_name="通义千问",
        adapter_type="openai_compatible",
        run_no="RUN-OFFICIAL-REGRESSION",
    )


def test_molizhishu_seed_is_eligible_canonical_observation_graph(
    session_factory,
    canonical_fact_runtime,
):
    """旧 Answer-only seed 应失败；canonical seed 必须覆盖完整读取合同。"""
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)

    with session_factory() as db:
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
            ),
        )
        observations = list(
            db.execute(
                select(Observation).where(Observation.run_id == seeded["run_id"])
            )
            .scalars()
            .all()
        )
        brand_rows = list(
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == observations[0].id
                )
            )
            .scalars()
            .all()
        )
        citations = list(
            db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == observations[0].id
                )
            )
            .scalars()
            .all()
        )

    assert scope.eligible.run_ids == (seeded["run_id"],)
    assert len(observations) == 1
    assert sorted(row.rank_no for row in brand_rows) == [1, 2]
    assert {row.rank_source for row in brand_rows} == {"molizhishu"}
    assert {row.normalized_domain for row in citations} == {
        "example.com",
        "news.example.com",
    }


@pytest.fixture
def molizhishu_analyzed_run(client, session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db)
    return seeded


def _analysis_platform_keys(data: dict[str, Any]) -> set[str]:
    platform = data["platforms"][0]
    return set(platform.keys())


def _dashboard_platform_keys(data: dict[str, Any]) -> set[str]:
    platform = data["platforms"][0]
    return set(platform.keys())


def test_molizhishu_canonical_analysis_exposes_platform_metrics(
    client, molizhishu_analyzed_run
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
    assert body["data"]["run_id"] == run_id


def test_molizhishu_source_analysis_counts_domains_and_types(
    client, molizhishu_analyzed_run
):
    project_id = molizhishu_analyzed_run["project_id"]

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
    client, session_factory
):
    with session_factory() as db:
        official = _seed_official_run(db)
        molizhishu = _seed_molizhishu_run(db)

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
