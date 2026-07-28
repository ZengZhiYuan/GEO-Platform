"""Task P0-4：信源引用分析页面级接口测试。"""

from __future__ import annotations

from collections import defaultdict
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
            request_json={"contains_brand": False},  # Task 5：严格快照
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


def test_source_analysis_excludes_reference_rows(client, session_factory):
    """is_citation=False 的 reference 行不计入 source-analysis 统计。"""
    with session_factory() as db:
        seeded = _seed_source_analysis_run(db, with_source_stats=False)
        # 在已有 citation 之外追加一条 reference 行（is_citation=False）
        run = db.get(MonitorRun, seeded["run_id"])
        qwen_task = (
            db.query(QueryTask)
            .filter(
                QueryTask.run_id == run.id,
                QueryTask.platform_code == "qwen",
            )
            .first()
        )
        answer = (
            db.query(Answer).filter(Answer.task_id == qwen_task.id).first()
        )
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=999,
                title="不应统计的参考资料",
                url="https://reference-only.example.com/ref",
                domain="reference-only.example.com",
                source_type="other",
                is_citation=False,
            )
        )
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis"
    )
    body = response.json()
    assert body["code"] == 0
    sites = body["data"]["sites"]["items"]
    # reference-only 域不应出现在站点矩阵
    assert all(
        item["domain"] != "reference-only.example.com" for item in sites
    )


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
            "start_at": (now - timedelta(days=1)).isoformat(),
            "end_at": (now + timedelta(days=1)).isoformat(),
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["has_citation_data"] is True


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
                request_json={"contains_brand": False},  # Task 5：严格快照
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
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-22", "news_media", 2, 4, "0.5000"),
        ("2026-06-23", "content_social", 3, 4, "0.7500"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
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
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-22", "news_media", 2, 4, "0.5000"),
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
        params={"source_type": "enterprise_official"},
    )
    data = response.json()["data"]
    # source_type 仅收窄输出序列；分母仍是当天全部引用数（4）。
    assert _type_trend_items(data) == [
        ("2026-06-22", "enterprise_official", 2, 4, "0.5000"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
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
        params={"source_type": "content_social"},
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
        ("2026-06-23", "content_social", 3, 4, "0.7500"),
        ("2026-06-23", "enterprise_official", 1, 4, "0.2500"),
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
    """构造运行级信源 URL 明细测试数据。

    run.platform_codes 固定为 platforms；citations 中出现的额外 platform 会额外创建对应
    AIPlatform + QueryTask + Answer，用于模拟历史异常数据（Answer 平台未列在 Run 配置）。
    每条 citation 对应一行 geo_answer_citation；同一 platform 内 citation_no 自增。
    """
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
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    answers_by_platform: dict[str, Answer] = {}
    for platform_code in all_platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"srcurl-{run.id}-{platform_code}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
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
        answers_by_platform[platform_code] = answer

    if citations:
        per_platform_no: dict[str, int] = defaultdict(int)
        for spec in citations:
            platform_code = spec.get("platform") or platforms[0]
            answer = answers_by_platform[platform_code]
            per_platform_no[platform_code] += 1
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=per_platform_no[platform_code],
                    url=spec.get("url"),
                    domain=spec.get("domain"),
                    title=spec.get("title"),
                    source_type=spec.get("source_type"),
                )
            )

    db.commit()
    return {"project_id": project.id, "run_id": run.id, "platforms": platforms}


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
