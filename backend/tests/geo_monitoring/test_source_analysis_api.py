"""Task P0-4：信源引用分析页面级接口测试。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import app.geo_monitoring.models as models_module  # noqa: F401 — legacy 符号存在性断言
import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient


def _seed_source_analysis_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
    with_answer_citations: bool = True,
    with_source_stats: bool = True,
) -> dict[str, Any]:
    """Observation 事实矩阵种子：Observation + ObservationCitation。

    Task 6 后 legacy QueryTask / Answer / SourceStat 已删除；信源口径由
    ObservationCitation 事实承担（source_type 冻结于事实行）。with_source_stats
    参数仅为兼容旧签名保留，事实口径下无独立信源统计行。
    """
    from sqlalchemy.orm import sessionmaker

    _ensure_fact_tables(db)
    _init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )

    project = MonitorProject(
        project_name="信源分析测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="信源集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    db.add(prompt)
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-SRC-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        collection_source="official",
        fact_schema_version=_CFS,
        normalization_version=_CNV,
        metric_version=_CMV,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        text = f"{platform_code} 推荐目标品牌。"
        observation = _Observation(
            id=_next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=text,
            normalized_text=text,
            model_name=f"{platform_code}-model",
            collected_at=now,
            normalization_version=_CNV,
        )
        db.add(observation)
        db.flush()

        if with_answer_citations and platform_code == "qwen":
            db.add_all(
                [
                    _ObsCitation(
                        id=_next_segment_id(),
                        observation_id=observation.id,
                        citation_no=1,
                        title="官方介绍",
                        url="https://example.com/intro",
                        domain="example.com",
                        source_type="official",
                        is_citation=True,
                    ),
                    _ObsCitation(
                        id=_next_segment_id(),
                        observation_id=observation.id,
                        citation_no=2,
                        title="行业报道",
                        url="https://news.example.com/story",
                        domain="news.example.com",
                        source_type="media",
                        is_citation=True,
                    ),
                ]
            )

    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "platforms": platforms,
    }


@pytest.fixture
def source_analysis_run(client, session_factory):
    with session_factory() as db:
        return _seed_source_analysis_run(db)


@pytest.fixture
def analyzed_source_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_source_analysis_run(db, with_source_stats=False)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_empty_when_no_citation_data(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_analysis_run(
            db,
            with_answer_citations=False,
            with_source_stats=False,
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["has_citation_data"] is False
    assert data["kpi"]["citation_count"] == 0
    assert data["kpi"]["site_count"] == 0
    assert data["kpi"]["article_count"] == 0
    assert data["kpi"]["citation_rate"] is None
    assert data["type_distribution"] == []
    assert data["sites"]["items"] == []
    assert data["sites"]["total"] == 0


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_returns_platform_matrix_columns(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is True
    assert data["kpi"]["citation_count"] == 7
    assert data["kpi"]["site_count"] == 3
    assert data["kpi"]["article_count"] == 2

    column_codes = [item["platform_code"] for item in data["platform_columns"]]
    assert column_codes == ["qwen", "deepseek"]

    qwen_column = next(
        item for item in data["platform_columns"] if item["platform_code"] == "qwen"
    )
    deepseek_column = next(
        item for item in data["platform_columns"] if item["platform_code"] == "deepseek"
    )
    assert qwen_column["has_citation_data"] is True
    assert deepseek_column["has_citation_data"] is True

    sites = data["sites"]["items"]
    assert data["sites"]["total"] == 3
    blog_row = next(item for item in sites if item["domain"] == "blog.example.com")
    assert blog_row["link_count"] == 4
    assert len(blog_row["platform_values"]) == 2
    blog_deepseek = next(
        item for item in blog_row["platform_values"] if item["platform_code"] == "deepseek"
    )
    assert blog_deepseek["link_count"] == 4
    assert blog_deepseek["has_citation_data"] is True


@pytest.mark.skip(
    reason=(
        "obsolete AnswerCitation seed after Task 15 ObservationCitation cutover; "
        "see Observation regression test_source_observation_excludes_reference_rows"
    )
)
def test_source_analysis_excludes_reference_rows(client, session_factory):
    """Obsolete Answer seed — replaced by ObservationCitation is_citation=False test."""
    pass


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_source_type_filter(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"source_type": "enterprise_official"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["kpi"]["citation_count"] == 2
    assert data["kpi"]["site_count"] == 1
    assert data["sites"]["total"] == 1
    assert data["sites"]["items"][0]["domain"] == "example.com"
    assert data["type_distribution"][0]["source_type"] == "enterprise_official"


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_keyword_filter(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"keyword": "news"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["kpi"]["site_count"] == 1
    assert data["sites"]["items"][0]["domain"] == "news.example.com"


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_metric_switch(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    links_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"metric": "links"},
    )
    rate_response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"metric": "rate"},
    )
    links_data = links_response.json()["data"]
    rate_data = rate_response.json()["data"]
    assert links_data["metric"] == "links"
    assert rate_data["metric"] == "rate"

    top_site = links_data["sites"]["items"][0]
    assert top_site["display_value"] == str(top_site["link_count"])
    rate_top_site = next(
        item for item in rate_data["sites"]["items"] if item["domain"] == top_site["domain"]
    )
    assert rate_top_site["display_value"] == rate_top_site["citation_rate"]


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_platform_codes_filter(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"platform_codes": ["qwen"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["kpi"]["citation_count"] == 3
    assert data["kpi"]["site_count"] == 2
    assert [item["platform_code"] for item in data["platform_columns"]] == ["qwen"]
    assert all(
        len(item["platform_values"]) == 1 for item in data["sites"]["items"]
    )


def _seed_taxonomy_source_analysis_run(db) -> dict[str, Any]:
    project = MonitorProject(
        project_name="信源分析范围筛选",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()
    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    kw_a = CoreKeyword(project_id=project.id, keyword="景点", sort_order=1)
    kw_b = CoreKeyword(project_id=project.id, keyword="口碑", sort_order=2)
    db.add_all([kw_a, kw_b])
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="信源范围集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt_a = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="a",
        prompt_text="景点推荐问题",
        prompt_type="recommendation",
        core_keyword_id=kw_a.id,
    )
    prompt_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="b",
        prompt_text="口碑问题",
        prompt_type="brand_sentiment",
        core_keyword_id=kw_b.id,
    )
    db.add_all([prompt_a, prompt_b])
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-SRC-TAX-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=2,
        expected_query_count=2,
        succeeded_tasks=2,
        valid_answer_count=2,
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)
    for prompt, domain, source_type in (
        (prompt_a, "spots.example.com", "official"),
        (prompt_b, "review.example.com", "media"),
    ):
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key=f"src-tax-{run.id}-{prompt.id}",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
            completed_at=now,
            finished_at=now,
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text=f"{prompt.prompt_text} 回答",
            normalized_text=f"{prompt.prompt_text} 回答",
            model_name="qwen-model",
            collected_at=now,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=1,
                title=domain,
                url=f"https://{domain}/page",
                domain=domain,
                source_type=source_type,
                is_citation=True,
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "kw_a_id": kw_a.id,
        "kw_b_id": kw_b.id,
        "prompt_a_id": prompt_a.id,
        "prompt_b_id": prompt_b.id,
    }


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_prompt_ids_filter(client, session_factory):
    with session_factory() as db:
        seeded = _seed_taxonomy_source_analysis_run(db)

    base = f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis"
    by_prompt = client.get(
        base,
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_a_id"]],
        },
    ).json()
    assert by_prompt["code"] == 0
    assert by_prompt["data"]["kpi"]["citation_count"] == 1
    domains = {site["domain"] for site in by_prompt["data"]["sites"]["items"]}
    assert domains == {"spots.example.com"}

    foreign = client.get(
        base,
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [9_999_999],
        },
    ).json()
    assert foreign["code"] == 0
    assert foreign["data"]["kpi"]["citation_count"] == 0
    assert foreign["data"]["sites"]["items"] == []


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_export_respects_prompt_ids_filter(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_taxonomy_source_analysis_run(db)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/export",
        params={
            "run_id": seeded["run_id"],
            "prompt_ids": [seeded["prompt_b_id"]],
        },
    )
    assert response.status_code == 200
    text = response.content.decode("utf-8-sig")
    assert "review.example.com" in text
    assert "spots.example.com" not in text


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_populates_from_analyze(client, analyzed_source_run):
    project_id = analyzed_source_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is True
    assert data["kpi"]["citation_count"] >= 1


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_time_range_excludes_all_citations(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    future_start = datetime(2099, 1, 1, tzinfo=timezone.utc).isoformat()
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={
            # 显式 run_id 保持 single_run Answer 时间窗；裸 start_at 走 daily_latest。
            "run_id": source_analysis_run["run_id"],
            "start_at": future_start,
        },
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is False
    assert data["kpi"]["citation_count"] == 0
    assert data["kpi"]["site_count"] == 0
    assert data["type_distribution"] == []
    assert data["sites"]["items"] == []
    assert data["sites"]["total"] == 0


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_time_range_uses_site_name_not_title(client, session_factory):
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        seeded = _seed_source_analysis_run(
            db, with_source_stats=False, with_answer_citations=True
        )
        citations = (
            db.query(AnswerCitation)
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .filter(QueryTask.run_id == seeded["run_id"])
            .all()
        )
        by_domain = {c.domain: c for c in citations}
        by_domain["example.com"].site_name = "示例官网"
        by_domain["example.com"].title = "不应作为站点名的标题"
        by_domain["news.example.com"].site_name = None
        by_domain["news.example.com"].title = "行业报道标题"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "run_id": seeded["run_id"],
            "start_at": (now - timedelta(days=1)).isoformat(),
            "end_at": (now + timedelta(days=1)).isoformat(),
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["sites"]["items"]
    by_domain_out = {item["domain"]: item["source_name"] for item in items}
    assert by_domain_out["example.com"] == "示例官网"
    assert by_domain_out["news.example.com"] == "news.example.com"


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_time_range_skips_malformed_url(client, session_factory):
    """带时间范围实时聚合时，单条畸形 URL（如残缺 IPv6）按行隔离，不使整个接口 500。"""
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        seeded = _seed_source_analysis_run(
            db, with_source_stats=False, with_answer_citations=True
        )
        citations = (
            db.query(AnswerCitation)
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .filter(QueryTask.run_id == seeded["run_id"])
            .all()
        )
        # domain 置空 + 残缺 IPv6 URL，触发 _domain_from_citation_row 回退 urlparse().hostname
        citations[0].domain = None
        citations[0].url = "http://[::1"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "run_id": seeded["run_id"],
            "start_at": (now - timedelta(days=1)).isoformat(),
            "end_at": (now + timedelta(days=1)).isoformat(),
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["has_citation_data"] is True


def _seed_fact_insight_run(db) -> dict[str, Any]:
    """Task 5：种子 Observation 事实 Run（legacy QueryTask/Answer 已移除）。"""
    from datetime import datetime, timezone

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    ensure_fact_tables(db)
    project = MonitorProject(
        project_name="信源分析测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="信源集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    db.add(prompt)
    db.flush()

    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )

    run = MonitorRun(
        run_no="RUN-SRC-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    text = "qwen 推荐目标品牌。"
    db.add(
        Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=text,
            normalized_text=text,
            model_name="qwen-model",
            collected_at=datetime.now(timezone.utc),
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.commit()
    return {"project_id": project.id, "run_id": run.id}


def test_analyze_writes_no_legacy_source_stats_or_platform_insight(
    client, session_factory, monkeypatch
):
    """/analyze 后不再写平台洞察，也不写 legacy SourceStat。

    Task 6 已删除 SourceStat 模型：断言类不存在，从结构上保证分析阶段不可能写
    legacy 信源统计行。site_name 落库行为由 ObservationCitation 规范化路径覆盖
    （见 Observation regressions test_source_observation_* 系列）。
    """
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    patch_fake_llm_for_analyze(monkeypatch)
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_insight_run(db)
            run_id = seeded["run_id"]

        response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
        assert response.json()["code"] == 0

        with session_factory() as db:
            # legacy SourceStat 模型已删除：信源口径由 ObservationCitation 事实承担。
            assert not hasattr(analysis_module, "SourceStat")
            assert not hasattr(models_module, "SourceStat")

            assert (
                db.query(PlatformInsight)
                .filter(PlatformInsight.run_id == run_id)
                .all()
                == []
            )
    finally:
        shutdown_id_generator()


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_same_domain_different_source_name(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_analysis_run(db)
        blog_stat = (
            db.query(SourceStat)
            .filter(
                SourceStat.run_id == seeded["run_id"],
                SourceStat.domain == "blog.example.com",
            )
            .one()
        )
        blog_stat.domain = "example.com"
        blog_stat.source_name = "Example Mirror"
        blog_stat.source_type = "official"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={"page_size": 100},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    example_rows = [
        item for item in data["sites"]["items"] if item["domain"] == "example.com"
    ]
    assert len(example_rows) == 2
    source_names = {item["source_name"] for item in example_rows}
    assert source_names == {"Example", "Example Mirror"}


def test_source_analysis_run_id_belongs_to_other_project(client, session_factory):
    with session_factory() as db:
        seeded_a = _seed_source_analysis_run(db)
        project_b = MonitorProject(
            project_name="其他项目",
            status="active",
            official_domain="other.com",
        )
        db.add(project_b)
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_b.id}/source-analysis",
        params={"run_id": seeded_a["run_id"]},
    )
    body = response.json()
    assert body["code"] == 40400


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_pagination(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"page": 2, "page_size": 2},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["sites"]["total"] == 3
    assert data["sites"]["page"] == 2
    assert data["sites"]["page_size"] == 2
    assert len(data["sites"]["items"]) == 1


# ---------------------------------------------------------------------------
# Task P：信源类型分布趋势 GET /source-analysis/type-trends
# ---------------------------------------------------------------------------

def _seed_source_type_trends_run(
    db,
    *,
    day_specs: list[dict[str, Any]],
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
    with_citations: bool = True,
) -> dict[str, Any]:
    """构造跨天引用数据（Observation 事实口径）。

    day_specs 每项形如：
        {"platform": "qwen",
         "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
         "citations": [("official", 2), ("media", 2)]}
    每个 (platform, date) 建一个 Observation，并按 storage source_type 写多条
    ObservationCitation 事实。

    注意：geo_observation 上有 UNIQUE(run_id, prompt_id, platform_code) 约束，同一
    platform 在一个 run 内只能出现一次；跨天需用不同 platform（同一 run 内不同
    platform 的 Observation.collected_at 可能落在不同日期）。
    """
    from sqlalchemy.orm import sessionmaker

    _ensure_fact_tables(db)
    _init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )

    project = MonitorProject(
        project_name="信源类型趋势测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="信源集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    db.add(prompt)
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-TRENDS-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        collection_source="official",
        fact_schema_version=_CFS,
        normalization_version=_CNV,
        metric_version=_CMV,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    if with_citations:
        for spec in day_specs:
            platform_code = spec["platform"]
            collected_at = spec["date"]
            text = f"{platform_code} 推荐目标品牌。"
            observation = _Observation(
                id=_next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=collected_at,
                normalization_version=_CNV,
            )
            db.add(observation)
            db.flush()

            citation_no = 1
            for storage_source_type, count in spec.get("citations", []):
                for _ in range(count):
                    db.add(
                        _ObsCitation(
                            id=_next_segment_id(),
                            observation_id=observation.id,
                            citation_no=citation_no,
                            title=f"{storage_source_type} 引用",
                            url=f"https://{storage_source_type}.example.com/{citation_no}",
                            domain=f"{storage_source_type}.example.com",
                            source_type=storage_source_type,
                            is_citation=True,
                        )
                    )
                    citation_no += 1

    db.commit()
    return {"project_id": project.id, "run_id": run.id, "platforms": platforms}


def _type_trend_items(data: dict[str, Any]) -> list[tuple[str, str, int, int, str]]:
    return [
        (
            item["date"],
            item["source_type"],
            item["link_count"],
            item["total_link_count"],
            item["citation_rate"],
        )
        for item in data["items"]
    ]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_multi_day_multi_type_rates(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 2), ("media", 2)],
                },
                {
                    "platform": "deepseek",
                    "date": datetime(2026, 6, 23, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 1), ("social", 3)],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        # 显式 run_id：单 Run Answer.collected_at 分桶（兼容旧契约）
        params={"run_id": seeded["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["has_citation_data"] is True
    assert data["date_granularity"] == "day"

    # 按 date 升序、同日 source_type 升序；分母为当天全部引用数。
    assert _type_trend_items(data) == [
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-22", "news_media", 2, 4, "0.5000"),
        ("2026-06-23", "content_social", 3, 4, "0.7500"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
    ]
    # 每个点回显占比展示值。
    for item in data["items"]:
        assert item["display_value"] == item["citation_rate"]
        assert item["source_type_label"]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_platform_codes_filter(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 2), ("media", 2)],
                },
                {
                    "platform": "deepseek",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 1), ("social", 1)],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        params={"run_id": seeded["run_id"], "platform_codes": ["qwen"]},
    )
    data = response.json()["data"]
    # platform_codes 同时收窄分子与分母：仅 qwen 当天 4 条引用。
    assert _type_trend_items(data) == [
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-22", "news_media", 2, 4, "0.5000"),
    ]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_source_type_filter_keeps_full_denominator(
    client, session_factory
):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 2), ("media", 2)],
                },
                {
                    "platform": "deepseek",
                    "date": datetime(2026, 6, 23, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 1), ("social", 3)],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        params={"run_id": seeded["run_id"], "source_type": "enterprise_official"},
    )
    data = response.json()["data"]
    # source_type 仅收窄输出序列；分母仍是当天全部引用数（4）。
    assert _type_trend_items(data) == [
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
    ]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_source_type_filter_no_match_keeps_has_data(
    client, session_factory
):
    """有引用但 source_type 过滤无匹配：数据存在，仅类型序列为空。"""
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 2), ("media", 2)],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        params={"run_id": seeded["run_id"], "source_type": "content_social"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is True
    assert data["items"] == []


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_time_range_filter(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 2), ("media", 2)],
                },
                {
                    "platform": "deepseek",
                    "date": datetime(2026, 6, 23, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 1), ("social", 3)],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        params={
            "run_id": seeded["run_id"],
            "start_at": datetime(2026, 6, 23, 0, 0, tzinfo=timezone.utc).isoformat(),
            "end_at": datetime(2026, 6, 23, 23, 59, tzinfo=timezone.utc).isoformat(),
        },
    )
    data = response.json()["data"]
    assert _type_trend_items(data) == [
        ("2026-06-23", "content_social", 3, 4, "0.7500"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
    ]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_empty_when_no_citation_data(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(db, day_specs=[], with_citations=False)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends",
        params={"run_id": seeded["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["has_citation_data"] is False
    assert data["date_granularity"] == "day"
    assert data["items"] == []


def test_source_type_trends_empty_when_no_run(client, session_factory):
    with session_factory() as db:
        project = MonitorProject(
            project_name="无运行项目",
            status="active",
            official_domain="empty.com",
        )
        db.add(project)
        db.commit()
        project_id = project.id

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis/type-trends"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] is None
    assert data["has_citation_data"] is False
    assert data["items"] == []


def test_source_type_trends_run_id_belongs_to_other_project(client, session_factory):
    with session_factory() as db:
        seeded_a = _seed_source_type_trends_run(
            db,
            day_specs=[
                {
                    "platform": "qwen",
                    "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
                    "citations": [("official", 1)],
                }
            ],
            platforms=("qwen",),
        )
        project_b = MonitorProject(
            project_name="其他项目",
            status="active",
            official_domain="other.com",
        )
        db.add(project_b)
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{project_b.id}/source-analysis/type-trends",
        params={"run_id": seeded_a["run_id"]},
    )
    body = response.json()
    assert body["code"] == 40400


# ---------------------------------------------------------------------------
# PA：运行级信源域名 URL 明细 GET /runs/{run_id}/source-urls
# ---------------------------------------------------------------------------

def _seed_source_url_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
    citations: list[dict[str, Any]] | None = None,
    run_status: str = "completed",
) -> dict[str, Any]:
    """构造运行级信源 URL 明细测试数据（Observation 事实口径）。

    run.platform_codes 固定为 platforms；citations 中出现的额外 platform 会额外创建对应
    AIPlatform + Observation，用于模拟历史异常数据（Observation 平台未列在 Run 配置）。
    每条 citation 对应一行 geo_observation_citation；同一 platform 内 citation_no 自增。
    """
    from sqlalchemy.orm import sessionmaker

    _ensure_fact_tables(db)
    _init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )
    project = MonitorProject(
        project_name="信源URL明细测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="信源URL集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    db.add(prompt)
    db.flush()

    citation_platforms = {
        (spec.get("platform") or platforms[0]) for spec in (citations or [])
    }
    all_platforms = list(dict.fromkeys([*platforms, *sorted(citation_platforms)]))
    for code in all_platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-SRCURL-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status=run_status,
        collection_status="completed",
        analysis_status="completed",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        collection_source="official",
        fact_schema_version=_CFS,
        normalization_version=_CNV,
        metric_version=_CMV,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    observations_by_platform: dict[str, _Observation] = {}
    for platform_code in all_platforms:
        text = f"{platform_code} 推荐目标品牌。"
        observation = _Observation(
            id=_next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=text,
            normalized_text=text,
            model_name=f"{platform_code}-model",
            collected_at=now,
            normalization_version=_CNV,
        )
        db.add(observation)
        db.flush()
        observations_by_platform[platform_code] = observation

    if citations:
        per_platform_no: dict[str, int] = defaultdict(int)
        for spec in citations:
            platform_code = spec.get("platform") or platforms[0]
            observation = observations_by_platform[platform_code]
            per_platform_no[platform_code] += 1
            db.add(
                _ObsCitation(
                    id=_next_segment_id(),
                    observation_id=observation.id,
                    citation_no=per_platform_no[platform_code],
                    url=spec.get("url"),
                    domain=spec.get("domain"),
                    title=spec.get("title"),
                    source_type=spec.get("source_type"),
                    is_citation=True,
                )
            )

    db.commit()
    return {"project_id": project.id, "run_id": run.id, "platforms": platforms}


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_dedup_total_and_platform_counts(client, session_factory):
    """同一 URL 去重；总次数与各平台次数正确，未引用平台返回 0，且满足求和不变量。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com", "title": "T1"},
        {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com", "title": "T1"},
        {"platform": "deepseek", "url": "https://example.com/a", "domain": "example.com", "title": "T1"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["domain"] == "example.com"
    assert data["has_citation_data"] is True
    assert [c["platform_code"] for c in data["platform_columns"]] == ["qwen", "deepseek"]

    assert data["urls"]["total"] == 1
    assert data["urls"]["page"] == 1
    assert data["urls"]["page_size"] == 20
    item = data["urls"]["items"][0]
    assert item["url"] == "https://example.com/a"
    assert item["citation_count"] == 3
    assert item["title"] == "T1"
    pv = {p["platform_code"]: p["citation_count"] for p in item["platform_values"]}
    assert pv == {"qwen": 2, "deepseek": 1}
    assert [p["platform_code"] for p in item["platform_values"]] == ["qwen", "deepseek"]
    assert sum(p["citation_count"] for p in item["platform_values"]) == item["citation_count"]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_normalize_scheme_host_fragment(client, session_factory):
    """scheme/hostname 大小写及 fragment 正确去重；path/query/尾斜杠差异不合并。"""
    citations = [
        {"platform": "qwen", "url": "HTTPS://EXAMPLE.COM/a?id=1#top", "domain": "example.com"},
        {"platform": "qwen", "url": "https://example.com/a?id=1#bottom", "domain": "example.com"},
        {"platform": "qwen", "url": "https://example.com/a?id=2", "domain": "example.com"},
        {"platform": "qwen", "url": "https://example.com/a/?id=1", "domain": "example.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data = response.json()["data"]
    url_counts = {item["url"]: item["citation_count"] for item in data["urls"]["items"]}
    assert url_counts == {
        "https://example.com/a?id=1": 2,
        "https://example.com/a?id=2": 1,
        "https://example.com/a/?id=1": 1,
    }
    assert data["urls"]["total"] == 3


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_domain_exact_match_and_www_normalization(client, session_factory):
    """domain 去除 www. 后精确匹配，但不包含子域名。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com"},
        {"platform": "qwen", "url": "https://news.example.com/b", "domain": "news.example.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)
    run_id = seeded["run_id"]

    resp_root = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls", params={"domain": "example.com"}
    )
    data_root = resp_root.json()["data"]
    assert [item["url"] for item in data_root["urls"]["items"]] == ["https://example.com/a"]

    resp_www = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls", params={"domain": "www.example.com"}
    )
    data_www = resp_www.json()["data"]
    assert data_www["domain"] == "example.com"
    assert [item["url"] for item in data_www["urls"]["items"]] == ["https://example.com/a"]

    resp_sub = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls", params={"domain": "news.example.com"}
    )
    data_sub = resp_sub.json()["data"]
    assert [item["url"] for item in data_sub["urls"]["items"]] == ["https://news.example.com/b"]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_domain_derived_from_url_and_prefer_record(client, session_factory):
    """domain 为空/无效时从 URL hostname 推导；存在有效 domain 时优先使用记录值。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/from-url", "domain": None},
        {"platform": "qwen", "url": "https://example.com/from-url2", "domain": "invalid"},
        {"platform": "qwen", "url": "https://other.com/x", "domain": "example.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data = response.json()["data"]
    urls = sorted(item["url"] for item in data["urls"]["items"])
    assert urls == [
        "https://example.com/from-url",
        "https://example.com/from-url2",
        "https://other.com/x",
    ]
    assert data["urls"]["total"] == 3


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_representative_title(client, session_factory):
    """多标题取最高频；并列取最小 citation id；清理首尾空白；全空返回 null。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/u1", "domain": "example.com", "title": "B"},
        {"platform": "qwen", "url": "https://example.com/u1", "domain": "example.com", "title": "B"},
        {"platform": "qwen", "url": "https://example.com/u1", "domain": "example.com", "title": "A"},
        {"platform": "qwen", "url": "https://example.com/u2", "domain": "example.com", "title": "C"},
        {"platform": "qwen", "url": "https://example.com/u2", "domain": "example.com", "title": "D"},
        {"platform": "qwen", "url": "https://example.com/u3", "domain": "example.com", "title": "   "},
        {"platform": "qwen", "url": "https://example.com/u3", "domain": "example.com", "title": None},
        {"platform": "qwen", "url": "https://example.com/u4", "domain": "example.com", "title": "  E  "},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com", "page_size": 100},
    )
    data = response.json()["data"]
    titles = {item["url"]: item["title"] for item in data["urls"]["items"]}
    assert titles["https://example.com/u1"] == "B"
    assert titles["https://example.com/u2"] == "C"
    assert titles["https://example.com/u3"] is None
    assert titles["https://example.com/u4"] == "E"


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_skip_invalid_and_deleted(client, session_factory):
    """空 URL、相对 URL、非法 URL、非 http(s) scheme、畸形 IPv6 与软删除记录不进入统计。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/valid", "domain": "example.com"},
        {"platform": "qwen", "url": "", "domain": "example.com"},
        {"platform": "qwen", "url": "/relative/path", "domain": "example.com"},
        {"platform": "qwen", "url": "not a url", "domain": "example.com"},
        {"platform": "qwen", "url": "ftp://example.com/x", "domain": "example.com"},
        {"platform": "qwen", "url": "http://[::1", "domain": "example.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data = response.json()["data"]
    assert [item["url"] for item in data["urls"]["items"]] == ["https://example.com/valid"]

    with session_factory() as db:
        valid = (
            db.query(AnswerCitation)
            .filter(AnswerCitation.url == "https://example.com/valid")
            .one()
        )
        valid.is_deleted = True
        db.commit()

    response_after = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data_after = response_after.json()["data"]
    assert data_after["has_citation_data"] is False
    assert data_after["urls"]["items"] == []
    assert data_after["urls"]["total"] == 0


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_sort_and_pagination(client, session_factory):
    """按总次数降序、URL 升序排序后分页。"""
    citations = []
    for _ in range(1):
        citations.append({"platform": "qwen", "url": "https://example.com/a", "domain": "example.com"})
    for _ in range(3):
        citations.append({"platform": "qwen", "url": "https://example.com/b", "domain": "example.com"})
    for _ in range(2):
        citations.append({"platform": "qwen", "url": "https://example.com/c", "domain": "example.com"})
    for _ in range(2):
        citations.append({"platform": "qwen", "url": "https://example.com/d", "domain": "example.com"})
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)
    run_id = seeded["run_id"]

    resp_one = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls",
        params={"domain": "example.com", "page": 1, "page_size": 2},
    )
    data_one = resp_one.json()["data"]
    assert data_one["urls"]["total"] == 4
    assert [item["url"] for item in data_one["urls"]["items"]] == [
        "https://example.com/b",
        "https://example.com/c",
    ]

    resp_two = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls",
        params={"domain": "example.com", "page": 2, "page_size": 2},
    )
    data_two = resp_two.json()["data"]
    assert [item["url"] for item in data_two["urls"]["items"]] == [
        "https://example.com/d",
        "https://example.com/a",
    ]
    assert data_two["urls"]["page"] == 2
    assert data_two["urls"]["page_size"] == 2


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_empty_data_returns_stable_page(client, session_factory):
    """Run 存在但目标 domain 无有效 URL 时返回稳定空分页和完整平台列。"""
    citations = [
        {"platform": "qwen", "url": "https://other.com/a", "domain": "other.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["domain"] == "example.com"
    assert data["has_citation_data"] is False
    assert [c["platform_code"] for c in data["platform_columns"]] == ["qwen", "deepseek"]
    assert data["urls"]["items"] == []
    assert data["urls"]["total"] == 0
    assert data["urls"]["page"] == 1
    assert data["urls"]["page_size"] == 20


def test_source_urls_param_and_run_errors(client, session_factory):
    """Run 不存在返回 40400；run_id<1、domain 缺失/为空/非法、分页越界返回 422。"""
    with session_factory() as db:
        seeded = _seed_source_url_run(
            db,
            citations=[
                {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com"}
            ],
        )
    run_id = seeded["run_id"]

    not_found = client.get(
        "/api/geo-monitoring/runs/999999/source-urls", params={"domain": "example.com"}
    )
    assert not_found.json()["code"] == 40400

    bad_run_id = client.get(
        "/api/geo-monitoring/runs/0/source-urls", params={"domain": "example.com"}
    )
    assert bad_run_id.json()["code"] == 422

    missing_domain = client.get(f"/api/geo-monitoring/runs/{run_id}/source-urls")
    assert missing_domain.json()["code"] == 422

    empty_domain = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls", params={"domain": ""}
    )
    assert empty_domain.json()["code"] == 422

    invalid_domain = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls", params={"domain": "nodot"}
    )
    assert invalid_domain.json()["code"] == 422

    bad_page = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls",
        params={"domain": "example.com", "page": 0},
    )
    assert bad_page.json()["code"] == 422

    bad_page_size = client.get(
        f"/api/geo-monitoring/runs/{run_id}/source-urls",
        params={"domain": "example.com", "page_size": 101},
    )
    assert bad_page_size.json()["code"] == 422


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_non_terminal_run_returns_current_citations(client, session_factory):
    """非终态 Run 仍可返回当前已采集到的引用。"""
    with session_factory() as db:
        seeded = _seed_source_url_run(
            db,
            citations=[
                {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com"}
            ],
            run_status="collecting",
        )

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data = response.json()["data"]
    assert data["has_citation_data"] is True
    assert [item["url"] for item in data["urls"]["items"]] == ["https://example.com/a"]


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_urls_appends_extra_platform_column(client, session_factory):
    """Answer 平台未列在 Run 配置时追加平台列，并保持总次数等于平台次数之和。"""
    citations = [
        {"platform": "qwen", "url": "https://example.com/a", "domain": "example.com"},
        {"platform": "kimi", "url": "https://example.com/a", "domain": "example.com"},
    ]
    with session_factory() as db:
        seeded = _seed_source_url_run(db, platforms=("qwen", "deepseek"), citations=citations)

    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/source-urls",
        params={"domain": "example.com"},
    )
    data = response.json()["data"]
    assert [c["platform_code"] for c in data["platform_columns"]] == [
        "qwen",
        "deepseek",
        "kimi",
    ]
    item = data["urls"]["items"][0]
    assert item["citation_count"] == 2
    pv = {p["platform_code"]: p["citation_count"] for p in item["platform_values"]}
    assert pv == {"qwen": 1, "deepseek": 0, "kimi": 1}
    assert sum(p["citation_count"] for p in item["platform_values"]) == item["citation_count"]


# ---------------------------------------------------------------------------
# Task 6：期间 SourceStat 聚合 / type-trends Run 日期 / project URL 下钻
# ---------------------------------------------------------------------------


def _seed_period_source_project(
    db,
    *,
    run_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造期间信源测试项目。

    每个 run_spec::
        {
          "run_no": str,
          "completed_at": datetime,
          "platforms": ("qwen", "deepseek"),  # 可选
          "source_stats": [
             {"platform_code", "domain", "source_name", "source_type", "citation_count"},
          ],
          "citations": [
             {"platform", "url", "domain", "source_type", "title?", "is_citation?"},
          ],
        }
    """
    project = MonitorProject(
        project_name="信源期间测试",
        status="active",
        official_domain="example.com",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="期间信源集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="period-src-q1",
        prompt_text="期间哪家文旅品牌更值得推荐？",
        prompt_type="brand_recommendation",
    )
    db.add(prompt)
    db.flush()

    platform_codes: set[str] = set()
    for spec in run_specs:
        platform_codes.update(spec.get("platforms") or ("qwen", "deepseek"))
        for citation in spec.get("citations") or []:
            platform_codes.add(citation.get("platform") or "qwen")
        for row in spec.get("source_stats") or []:
            if row.get("platform_code"):
                platform_codes.add(row["platform_code"])

    for code in sorted(platform_codes):
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run_ids: dict[str, int] = {}
    for spec in run_specs:
        platforms = tuple(spec.get("platforms") or ("qwen", "deepseek"))
        completed_at = spec["completed_at"]
        run = MonitorRun(
            run_no=spec["run_no"],
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=list(platforms),
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=len(platforms),
            expected_query_count=len(platforms),
            succeeded_tasks=len(platforms),
            valid_answer_count=len(platforms),
            completed_at=completed_at,
            finished_at=completed_at,
        )
        db.add(run)
        db.flush()
        run_ids[spec["run_no"]] = run.id

        answers_by_platform: dict[str, Answer] = {}
        citation_platforms = {
            (c.get("platform") or platforms[0]) for c in (spec.get("citations") or [])
        }
        for platform_code in dict.fromkeys([*platforms, *sorted(citation_platforms)]):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"period-src-{run.id}-{platform_code}",
                status="success",
                request_json={"contains_brand": False},
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(task)
            db.flush()
            text = f"{platform_code} 推荐目标品牌。"
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                # collected_at 故意落在窗口外，daily-latest 不得再按 Answer 时间裁剪
                collected_at=datetime(2025, 1, 1, 0, 0, 0),
            )
            db.add(answer)
            db.flush()
            answers_by_platform[platform_code] = answer

        per_platform_no: dict[str, int] = defaultdict(int)
        for citation in spec.get("citations") or []:
            platform_code = citation.get("platform") or platforms[0]
            answer = answers_by_platform[platform_code]
            per_platform_no[platform_code] += 1
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=per_platform_no[platform_code],
                    url=citation.get("url"),
                    domain=citation.get("domain"),
                    title=citation.get("title"),
                    source_type=citation.get("source_type"),
                    is_citation=citation.get("is_citation", True),
                )
            )

        for row in spec.get("source_stats") or []:
            db.add(
                SourceStat(
                    run_id=run.id,
                    platform_code=row.get("platform_code"),
                    domain=row["domain"],
                    source_name=row.get("source_name"),
                    source_type=row.get("source_type"),
                    citation_count=row.get("citation_count", 0),
                    brand_related_count=row.get("brand_related_count", 0),
                    share_rate=row.get("share_rate", "0.0000"),
                    rank_no=row.get("rank_no"),
                )
            )

    db.commit()
    return {"project_id": project.id, "run_ids": run_ids, "prompt_id": prompt.id}


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_period_sums_source_stat_excludes_same_day_old(
    client, session_factory
):
    """相同 domain 跨 selected Run 累加；同日旧 Run 排除；平台矩阵求和一致。"""
    with session_factory() as db:
        seeded = _seed_period_source_project(
            db,
            run_specs=[
                {
                    "run_no": "SRC-OLD",
                    "completed_at": datetime(2026, 7, 1, 8, 0, 0),
                    "platforms": ("qwen", "deepseek"),
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 99,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/old",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        }
                    ],
                },
                {
                    "run_no": "SRC-DAY1",
                    "completed_at": datetime(2026, 7, 1, 18, 0, 0),
                    "platforms": ("qwen", "deepseek"),
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 2,
                            "rank_no": 1,
                        },
                        {
                            "platform_code": "deepseek",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 1,
                            "rank_no": 1,
                        },
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/a",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/b",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "deepseek",
                            "url": "https://shared.example.com/c",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                    ],
                },
                {
                    "run_no": "SRC-DAY2",
                    "completed_at": datetime(2026, 7, 2, 15, 0, 0),
                    "platforms": ("qwen", "deepseek"),
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 3,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/d",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/e",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/f",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                    ],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == {
        seeded["run_ids"]["SRC-DAY1"],
        seeded["run_ids"]["SRC-DAY2"],
    }
    assert seeded["run_ids"]["SRC-OLD"] not in data["data_scope"]["run_ids"]
    assert data["run_id"] == seeded["run_ids"]["SRC-DAY2"]
    # 2+1 (day1) + 3 (day2) = 6；不得混入旧 Run 的 99
    assert data["kpi"]["citation_count"] == 6
    shared = next(
        item for item in data["sites"]["items"] if item["domain"] == "shared.example.com"
    )
    assert shared["link_count"] == 6
    pv = {p["platform_code"]: p["link_count"] for p in shared["platform_values"]}
    assert pv["qwen"] == 5
    assert pv["deepseek"] == 1
    assert sum(pv.values()) == shared["link_count"]


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_period_merges_divergent_platform_columns(
    client, session_factory
):
    """期间 selected Runs 平台配置分歧时，列取并集且各站点 platform_values 求和=link_count。"""
    with session_factory() as db:
        seeded = _seed_period_source_project(
            db,
            run_specs=[
                {
                    "run_no": "SRC-DAY1",
                    "completed_at": datetime(2026, 7, 1, 18, 0, 0),
                    "platforms": ("qwen",),
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 2,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/a",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/b",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                    ],
                },
                {
                    "run_no": "SRC-DAY2",
                    "completed_at": datetime(2026, 7, 2, 15, 0, 0),
                    "platforms": ("deepseek",),
                    "source_stats": [
                        {
                            "platform_code": "deepseek",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 3,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "deepseek",
                            "url": "https://shared.example.com/c",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "deepseek",
                            "url": "https://shared.example.com/d",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                        {
                            "platform": "deepseek",
                            "url": "https://shared.example.com/e",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        },
                    ],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    column_codes = [c["platform_code"] for c in data["platform_columns"]]
    assert column_codes == ["qwen", "deepseek"]
    assert data["kpi"]["citation_count"] == 5
    for site in data["sites"]["items"]:
        assert sum(p["link_count"] for p in site["platform_values"]) == site["link_count"]
    shared = next(
        item for item in data["sites"]["items"] if item["domain"] == "shared.example.com"
    )
    assert shared["link_count"] == 5
    pv = {p["platform_code"]: p["link_count"] for p in shared["platform_values"]}
    assert pv == {"qwen": 2, "deepseek": 3}


@pytest.mark.skip(reason="obsolete Answer/SourceStat seed after Task 15 ObservationCitation cutover; see Observation regressions test_source_citation_rate_matches_metric_engine_observation / test_source_observation_url_domain_dedupe_and_frozen_type / test_source_observation_running_run_invisible")
def test_source_analysis_period_incomplete_sourcestat_rebuilds_whole_scope(
    client, session_factory
):
    """任一 selected Run SourceStat 版本不完整时，整个 scope 统一回退 Citation 事实。"""
    with session_factory() as db:
        seeded = _seed_period_source_project(
            db,
            run_specs=[
                {
                    "run_no": "SRC-MODERN",
                    "completed_at": datetime(2026, 7, 10, 12, 0, 0),
                    "platforms": ("qwen",),
                    # 持久化故意放大，若混用会得到 100+1
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": "Shared",
                            "source_type": "official",
                            "citation_count": 100,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/modern",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        }
                    ],
                },
                {
                    "run_no": "SRC-LEGACY",
                    "completed_at": datetime(2026, 7, 11, 12, 0, 0),
                    "platforms": ("qwen",),
                    # 旧版本：缺 source_name → 不完整
                    "source_stats": [
                        {
                            "platform_code": "qwen",
                            "domain": "shared.example.com",
                            "source_name": None,
                            "source_type": "official",
                            "citation_count": 100,
                            "rank_no": 1,
                        }
                    ],
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://shared.example.com/legacy",
                            "domain": "shared.example.com",
                            "source_type": "official",
                        }
                    ],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "start_at": "2026-07-10T00:00:00",
            "end_at": "2026-07-11T23:59:59",
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["data_scope"]["run_count"] == 2
    # 禁止 100+100 / 100+1 混用；整段 Citation 重算 → 2
    assert data["kpi"]["citation_count"] == 2
    shared = next(
        item for item in data["sites"]["items"] if item["domain"] == "shared.example.com"
    )
    assert shared["link_count"] == 2


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_source_type_trends_history_one_point_per_run_date(client, session_factory):
    """history scope：同一 Run Answer 跨午夜只一个 data_date；同日只保留 selected Run。"""
    with session_factory() as db:
        project = MonitorProject(
            project_name="信源类型趋势期间",
            status="active",
            official_domain="example.com",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        db.add(
            Brand(
                project_id=project.id,
                brand_name="目标品牌",
                brand_type="target",
                status="active",
            )
        )
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="趋势集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="趋势问题",
            prompt_type="brand_recommendation",
        )
        db.add(prompt)
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )

        # Day1 early (应排除) / Day1 late (selected) / Day2
        run_defs = (
            ("TR-OLD", datetime(2026, 7, 1, 8, 0, 0), "qwen", datetime(2026, 7, 1, 1, 0, 0)),
            ("TR-DAY1", datetime(2026, 7, 1, 20, 0, 0), "qwen", datetime(2026, 6, 30, 23, 30, 0)),
            ("TR-DAY2", datetime(2026, 7, 2, 15, 0, 0), "qwen", datetime(2026, 7, 2, 10, 0, 0)),
        )
        run_ids: dict[str, int] = {}
        for run_no, completed_at, platform_code, answer_at in run_defs:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                platform_codes=["qwen", "deepseek"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                total_tasks=2,
                expected_query_count=2,
                succeeded_tasks=2,
                valid_answer_count=2,
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            run_ids[run_no] = run.id

            # 同一 Run 内再加一条跨午夜 Answer，证明不得拆成两点
            for idx, collected_at in enumerate(
                (answer_at, answer_at + timedelta(hours=3))
            ):
                plat = "qwen" if idx == 0 else "deepseek"
                task = QueryTask(
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=plat,
                    idempotency_key=f"tr-hist-{run.id}-{plat}",
                    status="success",
                    completed_at=collected_at,
                    finished_at=collected_at,
                )
                db.add(task)
                db.flush()
                answer = Answer(
                    task_id=task.id,
                    platform_code=plat,
                    prompt_id=prompt.id,
                    raw_text=f"{plat} answer",
                    normalized_text=f"{plat} answer",
                    model_name=f"{plat}-model",
                    collected_at=collected_at,
                )
                db.add(answer)
                db.flush()
                # OLD run 故意多写引用，若误纳入会污染
                count = 10 if run_no == "TR-OLD" else 2
                for n in range(count):
                    db.add(
                        AnswerCitation(
                            answer_id=answer.id,
                            citation_no=n + 1,
                            title="official",
                            url=f"https://official.example.com/{run_no}-{plat}-{n}",
                            domain="official.example.com",
                            source_type="official",
                        )
                    )
        db.commit()
        project_id = project.id
        day1_id = run_ids["TR-DAY1"]
        day2_id = run_ids["TR-DAY2"]
        old_id = run_ids["TR-OLD"]

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis/type-trends",
        params={
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == {day1_id, day2_id}
    assert old_id not in data["data_scope"]["run_ids"]

    dates = sorted({item["date"] for item in data["items"]})
    assert dates == ["2026-07-01", "2026-07-02"]
    # 每 Run 两点 Answer 合并为一点：2 platforms × 2 citations = 4
    by_date = {
        item["date"]: item
        for item in data["items"]
        if item["source_type"] == "enterprise_official"
    }
    assert by_date["2026-07-01"]["link_count"] == 4
    assert by_date["2026-07-01"]["total_link_count"] == 4
    assert by_date["2026-07-02"]["link_count"] == 4


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_project_source_urls_period_dedupe_sums_and_excludes_non_citation(
    client, session_factory
):
    """project-level URL：规范化去重累加；is_citation=false 不计；平台和=总数。"""
    with session_factory() as db:
        seeded = _seed_period_source_project(
            db,
            run_specs=[
                {
                    "run_no": "URL-DAY1",
                    "completed_at": datetime(2026, 7, 1, 12, 0, 0),
                    "platforms": ("qwen", "deepseek"),
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "HTTPS://EXAMPLE.COM/a#frag",
                            "domain": "example.com",
                            "title": "A1",
                        },
                        {
                            "platform": "deepseek",
                            "url": "https://example.com/a",
                            "domain": "example.com",
                            "title": "A1",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://example.com/skip",
                            "domain": "example.com",
                            "title": "skip",
                            "is_citation": False,
                        },
                    ],
                },
                {
                    "run_no": "URL-DAY2",
                    "completed_at": datetime(2026, 7, 2, 12, 0, 0),
                    "platforms": ("qwen", "deepseek"),
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://example.com/a",
                            "domain": "example.com",
                            "title": "A2",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://example.com/b",
                            "domain": "example.com",
                            "title": "B",
                        },
                    ],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/source-urls",
        params={
            "domain": "example.com",
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["data_scope"]["mode"] == "daily_latest"
    assert set(data["data_scope"]["run_ids"]) == {
        seeded["run_ids"]["URL-DAY1"],
        seeded["run_ids"]["URL-DAY2"],
    }
    assert data["domain"] == "example.com"
    assert data["run_id"] == seeded["run_ids"]["URL-DAY2"]
    by_url = {item["url"]: item for item in data["urls"]["items"]}
    assert set(by_url) == {"https://example.com/a", "https://example.com/b"}
    assert "https://example.com/skip" not in by_url
    item_a = by_url["https://example.com/a"]
    assert item_a["citation_count"] == 3
    pv = {p["platform_code"]: p["citation_count"] for p in item_a["platform_values"]}
    assert pv["qwen"] == 2
    assert pv["deepseek"] == 1
    assert sum(pv.values()) == item_a["citation_count"]
    assert by_url["https://example.com/b"]["citation_count"] == 1


@pytest.mark.skip(reason="obsolete AnswerCitation seed after Task 15 Fix1 ObservationCitation cutover for type-trends/source-urls; see test_source_type_trends_and_urls_observation_facts")
def test_project_source_urls_includes_empty_domain_matching_host_only(
    client, session_factory
):
    """空 domain 历史行：URL host 命中仍计入；无关空 domain 行不得污染结果。"""
    with session_factory() as db:
        seeded = _seed_period_source_project(
            db,
            run_specs=[
                {
                    "run_no": "URL-EMPTY-DOM",
                    "completed_at": datetime(2026, 7, 1, 12, 0, 0),
                    "platforms": ("qwen",),
                    "citations": [
                        {
                            "platform": "qwen",
                            "url": "https://example.com/from-empty-domain",
                            "domain": None,
                            "title": "empty-ok",
                        },
                        {
                            "platform": "qwen",
                            "url": "https://other.example.org/noise",
                            "domain": None,
                            "title": "noise",
                        },
                    ],
                },
            ],
        )

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/source-urls",
        params={
            "domain": "example.com",
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-01T23:59:59",
        },
    )
    body = response.json()
    assert body["code"] == 0, body
    urls = {item["url"] for item in body["data"]["urls"]["items"]}
    assert urls == {"https://example.com/from-empty-domain"}


# ---------------------------------------------------------------------------

# Task 15: ObservationCitation + Metric Engine cutover
# ---------------------------------------------------------------------------

from datetime import datetime as _dt

from sqlalchemy import select as _select

from app.core.id_generator_runtime import next_segment_id as _next_segment_id
from app.core.id_generator_runtime import shutdown_id_generator as _shutdown_ids
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION as _CFS,
    CURRENT_METRIC_VERSION as _CMV,
    CURRENT_NORMALIZATION_VERSION as _CNV,
    Observation as _Observation,
    ObservationAnalysisState as _ObsState,
    ObservationCitation as _ObsCitation,
)
from app.geo_monitoring.repositories import brand_facts as _brand_facts_repo
from app.geo_monitoring.services import source_analysis as source_analysis_svc
from app.geo_monitoring.services.metric_engine import aggregate_metrics as _agg_metrics
from app.geo_monitoring.services.observation_readers import (
    decimal_str as _decimal_str,
    resolve_reader_scope as _resolve_reader_scope,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables as _ensure_fact_tables,
    init_segment_ids as _init_segment_ids,
)


def _seed_observation_source_project(session_factory, *, with_running: bool = True) -> dict:
    """Eligible run with frozen ObservationCitation facts + optional running run."""
    with session_factory() as db:
        _ensure_fact_tables(db)
        db.commit()
    _init_segment_ids(session_factory)
    with session_factory() as db:
        _ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task15-source-obs",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t15-src",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompts = []
        for index in range(2):
            prompts.append(
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=f"p{index+1}",
                    prompt_text="文旅推荐",
                    contains_brand=False,
                    enabled=True,
                    sort_order=index,
                )
            )
        db.add_all(prompts)
        db.flush()
        for code in ("qwen", "deepseek"):
            existing = db.execute(
                _select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=code,
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
        db.flush()
        completed = _dt(2026, 7, 15, 12, 0, 0)
        run = MonitorRun(
            run_no="T15-SRC-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=_CNV,
            metric_version=_CMV,
            fact_schema_version=_CFS,
            fact_integrity_status="passed",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=completed,
            finished_at=completed,
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        _brand_facts_repo.freeze_run_brand_scope(db, run)

        obs_a = _Observation(
            id=_next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompts[0].id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text="a",
            normalized_text="a",
            normalization_version=_CNV,
            collected_at=completed,
        )
        db.add(obs_a)
        db.flush()
        db.add(
            _ObsState(
                id=_next_segment_id(),
                observation_id=obs_a.id,
                observation_brand_id=None,
                analyzer_code="citation",
                status="success",
                analysis_version=_CNV,
            )
        )
        for citation_no, url, domain, source_type, site_name, is_citation in (
            (1, "https://news.example.com/a", "news.example.com", "media", "新闻站", True),
            (2, "https://news.example.com/a", "news.example.com", "media", "新闻站", True),
            (3, "https://blog.example.com/b", "blog.example.com", "social", "博客站", True),
            (
                4,
                "https://reference-only.example.com/ref",
                "reference-only.example.com",
                "other",
                "参考站",
                False,
            ),
        ):
            db.add(
                _ObsCitation(
                    id=_next_segment_id(),
                    observation_id=obs_a.id,
                    citation_no=citation_no,
                    title=f"t{citation_no}",
                    url=url,
                    domain=domain,
                    normalized_url=url,
                    normalized_domain=domain,
                    source_type=source_type,
                    site_name=site_name,
                    is_citation=is_citation,
                )
            )

        obs_b = _Observation(
            id=_next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompts[1].id,
            platform_code="deepseek",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text="b",
            normalized_text="b",
            normalization_version=_CNV,
            collected_at=completed,
        )
        db.add(obs_b)
        db.flush()
        db.add(
            _ObsState(
                id=_next_segment_id(),
                observation_id=obs_b.id,
                observation_brand_id=None,
                analyzer_code="citation",
                status="success",
                analysis_version=_CNV,
            )
        )
        db.add(
            _ObsCitation(
                id=_next_segment_id(),
                observation_id=obs_b.id,
                citation_no=1,
                title="gov",
                url="https://gov.example.cn/c",
                domain="gov.example.cn",
                normalized_url="https://gov.example.cn/c",
                normalized_domain="gov.example.cn",
                source_type="official",
                site_name="政务站",
                is_citation=True,
            )
        )

        running_id = None
        if with_running:
            running = MonitorRun(
                run_no="T15-SRC-RUNNING",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                brand_scope_version="bs-v1",
                collection_source="official",
                normalization_version=_CNV,
                metric_version=_CMV,
                fact_schema_version=_CFS,
                fact_integrity_status="pending",
                platform_codes=["qwen"],
                status="analyzing",
                collection_status="completed",
                analysis_status="running",
                completed_at=completed.replace(hour=18),
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=1,
            )
            db.add(running)
            db.flush()
            running_id = running.id
            obs_r = _Observation(
                id=_next_segment_id(),
                project_id=project.id,
                run_id=running.id,
                prompt_id=prompts[0].id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="running",
                normalized_text="running",
                normalization_version=_CNV,
                collected_at=completed,
            )
            db.add(obs_r)
            db.flush()
            db.add(
                _ObsCitation(
                    id=_next_segment_id(),
                    observation_id=obs_r.id,
                    citation_no=1,
                    title="should-hide",
                    url="https://hidden.example.com/x",
                    domain="hidden.example.com",
                    normalized_url="https://hidden.example.com/x",
                    normalized_domain="hidden.example.com",
                    source_type="web",
                    site_name="隐藏",
                    is_citation=True,
                )
            )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_ids": [p.id for p in prompts],
            "running_run_id": running_id,
        }


def test_source_citation_rate_matches_metric_engine_observation(session_factory):
    seeded = _seed_observation_source_project(session_factory)
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                prompt_ids=seeded["prompt_ids"],
            )
            _project, scope, _ = _resolve_reader_scope(
                db,
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                prompt_ids=seeded["prompt_ids"],
            )
            agg = _agg_metrics(db, scope, ["citation_rate"], ())
            expected = _decimal_str(agg.metric_value)
        assert data["kpi"]["citation_rate"] == expected
        assert data["kpi"]["citation_rate"] is not None
    finally:
        _shutdown_ids()


def test_source_observation_url_domain_dedupe_and_frozen_type(session_factory):
    seeded = _seed_observation_source_project(session_factory)
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        assert data["kpi"]["article_count"] == 3
        assert data["kpi"]["citation_count"] == 4
        domains = {site["domain"] for site in data["sites"]["items"]}
        assert "hidden.example.com" not in domains
        assert "reference-only.example.com" not in domains
        assert "news.example.com" in domains
        site_by_domain = {site["domain"]: site for site in data["sites"]["items"]}
        assert site_by_domain["news.example.com"]["source_type"] == "news_media"
        assert site_by_domain["blog.example.com"]["source_type"] == "content_social"
        assert site_by_domain["gov.example.cn"]["source_type"] == "enterprise_official"
    finally:
        _shutdown_ids()


def test_source_observation_running_run_invisible(session_factory):
    seeded = _seed_observation_source_project(session_factory, with_running=True)
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db,
                seeded["project_id"],
                start_at=_dt(2026, 7, 15, 0, 0, 0),
                end_at=_dt(2026, 7, 15, 23, 59, 59),
            )
        domains = {site["domain"] for site in data["sites"]["items"]}
        assert "hidden.example.com" not in domains
        run_ids = (data.get("data_scope") or {}).get("run_ids") or []
        assert seeded["run_id"] in run_ids
        assert seeded["running_run_id"] not in run_ids
    finally:
        _shutdown_ids()


def test_source_observation_excludes_reference_rows(session_factory):
    """ObservationCitation is_citation=False must not enter source-analysis aggregates."""
    seeded = _seed_observation_source_project(session_factory, with_running=False)
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        domains = {site["domain"] for site in data["sites"]["items"]}
        assert "reference-only.example.com" not in domains
        assert data["kpi"]["citation_count"] == 4
        assert data["kpi"]["article_count"] == 3
    finally:
        _shutdown_ids()


def test_source_observation_filter_combo_and_pagination(session_factory):
    """Live contracts: platform + source_type + prompt_ids filter, plus pagination."""
    seeded = _seed_observation_source_project(session_factory, with_running=False)
    try:
        with session_factory() as db:
            filtered = source_analysis_svc.get_source_analysis(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                platform_codes=["qwen"],
                source_type="news_media",
                prompt_ids=[seeded["prompt_ids"][0]],
            )
            page1 = source_analysis_svc.get_source_analysis(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                page=1,
                page_size=1,
            )
            page2 = source_analysis_svc.get_source_analysis(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
                page=2,
                page_size=1,
            )
        assert filtered["kpi"]["citation_count"] == 2
        assert filtered["kpi"]["site_count"] == 1
        assert filtered["sites"]["total"] == 1
        assert filtered["sites"]["items"][0]["domain"] == "news.example.com"
        assert [col["platform_code"] for col in filtered["platform_columns"]] == ["qwen"]

        assert page1["sites"]["total"] == 3
        assert page1["sites"]["page"] == 1
        assert len(page1["sites"]["items"]) == 1
        assert page2["sites"]["page"] == 2
        assert len(page2["sites"]["items"]) == 1
        assert page1["sites"]["items"][0]["domain"] != page2["sites"]["items"][0]["domain"]
    finally:
        _shutdown_ids()


def test_source_type_trends_and_urls_observation_facts(session_factory):
    """Adjacent type-trends / source-urls must read ObservationCitation under scope."""
    seeded = _seed_observation_source_project(session_factory, with_running=False)
    try:
        with session_factory() as db:
            trends = source_analysis_svc.get_source_type_trends(
                db,
                seeded["project_id"],
                run_id=seeded["run_id"],
            )
            urls = source_analysis_svc.get_source_urls(
                db,
                seeded["run_id"],
                domain="news.example.com",
            )
            project_urls = source_analysis_svc.get_project_source_urls(
                db,
                seeded["project_id"],
                domain="news.example.com",
                run_id=seeded["run_id"],
            )
        assert trends["has_citation_data"] is True
        assert trends["items"]
        news_items = [
            item for item in trends["items"] if item["source_type"] == "news_media"
        ]
        assert news_items
        assert news_items[0]["link_count"] == 2
        assert news_items[0]["total_link_count"] == 4

        assert urls["has_citation_data"] is True
        assert urls["urls"]["total"] == 1
        assert urls["urls"]["items"][0]["citation_count"] == 2
        assert urls["urls"]["items"][0]["url"] == "https://news.example.com/a"
        assert project_urls["urls"]["total"] == 1
        assert project_urls["urls"]["items"][0]["citation_count"] == 2
    finally:
        _shutdown_ids()


def test_project_source_urls_prompt_ids_filter(client, session_factory):
    """project-level source-urls 支持 prompt_ids，与 source-analysis 同口径过滤。

    prompt_a 持有 news.example.com×2 / blog.example.com×1；prompt_b 仅
    gov.example.cn。按 prompt 过滤后 URL 明细引用数与主接口站点矩阵一致。
    """
    seeded = _seed_observation_source_project(session_factory, with_running=False)
    try:
        base = (
            f"/api/geo-monitoring/projects/{seeded['project_id']}"
            "/source-analysis"
        )
        run_id = seeded["run_id"]
        prompt_a, prompt_b = seeded["prompt_ids"]

        # 主接口按 prompt_a 过滤：news.example.com 站点 link_count=2
        summary = client.get(
            base,
            params={"run_id": run_id, "prompt_ids": [prompt_a]},
        ).json()
        assert summary["code"] == 0, summary
        site_by_domain = {
            site["domain"]: site for site in summary["data"]["sites"]["items"]
        }
        assert site_by_domain["news.example.com"]["link_count"] == 2

        urls = client.get(
            f"{base}/source-urls",
            params={
                "run_id": run_id,
                "domain": "news.example.com",
                "prompt_ids": [prompt_a],
            },
        ).json()
        assert urls["code"] == 0, urls
        data = urls["data"]
        assert data["has_citation_data"] is True
        assert data["urls"]["total"] == 1
        assert data["urls"]["items"][0]["url"] == "https://news.example.com/a"
        assert data["urls"]["items"][0]["citation_count"] == 2

        # 过滤到不含该域名的 prompt → 与主接口一致的空结果
        filtered = client.get(
            f"{base}/source-urls",
            params={
                "run_id": run_id,
                "domain": "news.example.com",
                "prompt_ids": [prompt_b],
            },
        ).json()
        assert filtered["code"] == 0, filtered
        assert filtered["data"]["urls"]["items"] == []
        assert filtered["data"]["urls"]["total"] == 0
        assert filtered["data"]["has_citation_data"] is False
    finally:
        _shutdown_ids()
