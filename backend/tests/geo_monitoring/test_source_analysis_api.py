"""Task P0-4：信源引用分析页面级接口测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerCitation,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.analysis import SourceStat
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient


def _seed_source_analysis_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
    with_answer_citations: bool = True,
    with_source_stats: bool = True,
) -> dict[str, Any]:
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
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"src-{run.id}-{platform_code}",
            status="success",
            completed_at=now,
            finished_at=now,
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
            collected_at=now,
        )
        db.add(answer)
        db.flush()

        if with_answer_citations and platform_code == "qwen":
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=1,
                    title="官方介绍",
                    url="https://example.com/intro",
                    domain="example.com",
                    source_type="official",
                )
            )
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=2,
                    title="行业报道",
                    url="https://news.example.com/story",
                    domain="news.example.com",
                    source_type="media",
                )
            )

    if with_source_stats and with_answer_citations:
        db.add_all(
            [
                SourceStat(
                    run_id=run.id,
                    platform_code="qwen",
                    domain="example.com",
                    source_name="Example",
                    source_type="official",
                    citation_count=2,
                    brand_related_count=1,
                    share_rate="0.6667",
                    rank_no=1,
                ),
                SourceStat(
                    run_id=run.id,
                    platform_code="qwen",
                    domain="news.example.com",
                    source_name="News Example",
                    source_type="media",
                    citation_count=1,
                    brand_related_count=1,
                    share_rate="0.3333",
                    rank_no=2,
                ),
                SourceStat(
                    run_id=run.id,
                    platform_code="deepseek",
                    domain="blog.example.com",
                    source_name="Blog Example",
                    source_type="social",
                    citation_count=4,
                    brand_related_count=1,
                    share_rate="1.0000",
                    rank_no=1,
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


def test_source_analysis_source_type_filter(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"source_type": "official_site"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["kpi"]["citation_count"] == 2
    assert data["kpi"]["site_count"] == 1
    assert data["sites"]["total"] == 1
    assert data["sites"]["items"][0]["domain"] == "example.com"
    assert data["type_distribution"][0]["source_type"] == "official_site"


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


def test_source_analysis_time_range_excludes_all_citations(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    future_start = datetime(2099, 1, 1, tzinfo=timezone.utc).isoformat()
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis",
        params={"start_at": future_start},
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


def test_analyze_writes_source_stat_source_name_from_site_name(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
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
        by_domain["news.example.com"].site_name = None
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.json()["code"] == 0

    with session_factory() as db:
        stats = {
            row.domain: row.source_name
            for row in db.query(SourceStat)
            .filter(SourceStat.run_id == run_id, SourceStat.is_deleted.is_(False))
            .all()
        }
    assert stats["example.com"] == "示例官网"
    assert stats["news.example.com"] == "news.example.com"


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
    """构造跨天引用数据。

    day_specs 每项形如：
        {"platform": "qwen",
         "date": datetime(2026, 6, 22, 12, 0, tzinfo=timezone.utc),
         "citations": [("official", 2), ("media", 2)]}
    每个 (platform, date) 建一个 QueryTask + Answer，并按 storage source_type 写多条引用。

    注意：geo_query_task 上有 UNIQUE(run_id, prompt_id, platform_code) 约束，同一 platform
    在一个 run 内只能出现一次；跨天需用不同 platform（同一 run 内不同 platform 的 Answer.collected_at
    可能落在不同日期）。
    """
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
    )
    db.add(run)
    db.flush()

    if with_citations:
        for spec in day_specs:
            platform_code = spec["platform"]
            collected_at = spec["date"]
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"tr-{run.id}-{platform_code}-{collected_at.date().isoformat()}",
                status="success",
                completed_at=collected_at,
                finished_at=collected_at,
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
                collected_at=collected_at,
            )
            db.add(answer)
            db.flush()

            citation_no = 1
            for storage_source_type, count in spec.get("citations", []):
                for _ in range(count):
                    db.add(
                        AnswerCitation(
                            answer_id=answer.id,
                            citation_no=citation_no,
                            title=f"{storage_source_type} 引用",
                            url=f"https://{storage_source_type}.example.com/{citation_no}",
                            domain=f"{storage_source_type}.example.com",
                            source_type=storage_source_type,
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
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends"
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["has_citation_data"] is True
    assert data["date_granularity"] == "day"

    # 按 date 升序、同日 source_type 升序；分母为当天全部引用数。
    assert _type_trend_items(data) == [
        ("2026-06-22", "authority_media", 2, 4, "0.5000"),
        ("2026-06-22", "official_site", 2, 4, "0.5000"),
        ("2026-06-23", "official_site", 1, 4, "0.2500"),
        ("2026-06-23", "social_forum", 3, 4, "0.7500"),
    ]
    # 每个点回显占比展示值。
    for item in data["items"]:
        assert item["display_value"] == item["citation_rate"]
        assert item["source_type_label"]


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
        params={"platform_codes": ["qwen"]},
    )
    data = response.json()["data"]
    # platform_codes 同时收窄分子与分母：仅 qwen 当天 4 条引用。
    assert _type_trend_items(data) == [
        ("2026-06-22", "authority_media", 2, 4, "0.5000"),
        ("2026-06-22", "official_site", 2, 4, "0.5000"),
    ]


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
        params={"source_type": "official_site"},
    )
    data = response.json()["data"]
    # source_type 仅收窄输出序列；分母仍是当天全部引用数（4）。
    assert _type_trend_items(data) == [
        ("2026-06-22", "official_site", 2, 4, "0.5000"),
        ("2026-06-23", "official_site", 1, 4, "0.2500"),
    ]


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
        params={"source_type": "social_forum"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["has_citation_data"] is True
    assert data["items"] == []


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
            "start_at": datetime(2026, 6, 23, 0, 0, tzinfo=timezone.utc).isoformat(),
            "end_at": datetime(2026, 6, 23, 23, 59, tzinfo=timezone.utc).isoformat(),
        },
    )
    data = response.json()["data"]
    assert _type_trend_items(data) == [
        ("2026-06-23", "official_site", 1, 4, "0.2500"),
        ("2026-06-23", "social_forum", 3, 4, "0.7500"),
    ]


def test_source_type_trends_empty_when_no_citation_data(client, session_factory):
    with session_factory() as db:
        seeded = _seed_source_type_trends_run(db, day_specs=[], with_citations=False)

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis/type-trends"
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
