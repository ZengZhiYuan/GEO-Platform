"""Task P0-4：信源引用分析页面级接口测试。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import app.geo_monitoring.models as models_module  # noqa: F401 — legacy 符号存在性断言
import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze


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


# ---------------------------------------------------------------------------
# 域名规范站点名：同一 domain 跨 provider siteName 统一为一条站点记录
# ---------------------------------------------------------------------------

from app.geo_monitoring.models import DomainSourceType as _DomainSourceType


def _seed_canonical_site_run(
    db,
    *,
    citations: list[tuple[str, str, str | None]],
    canonical_names: list[tuple[str, str | None, str | None]] | None = None,
) -> dict[str, Any]:
    """种子：同 domain 跨平台的引用事实，site_name 逐条指定。

    ``citations`` 每项为 ``(platform_code, domain, site_name)``；
    ``canonical_names`` 每项为 ``(domain, canonical_site_name, source)``。
    """
    from sqlalchemy.orm import sessionmaker

    from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION

    _ensure_fact_tables(db)
    _init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )
    now = datetime.now(timezone.utc)

    project = MonitorProject(
        project_name="规范站点名测试",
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
        set_name="规范站点名集",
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

    platforms = list(dict.fromkeys(code for code, _domain, _name in citations))
    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )
    db.flush()

    run = MonitorRun(
        run_no="RUN-CANON-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=platforms,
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
        fact_integrity_status="passed",
        completed_at=now,
        finished_at=now,
    )
    db.add(run)
    db.flush()
    _brand_facts_repo.freeze_run_brand_scope(db, run)

    by_platform: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for platform_code, domain, site_name in citations:
        by_platform[platform_code].append((domain, site_name))

    for platform_code, items in by_platform.items():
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
        for index, (domain, site_name) in enumerate(items, start=1):
            url = f"https://{domain}/a{index}"
            db.add(
                _ObsCitation(
                    id=_next_segment_id(),
                    observation_id=observation.id,
                    citation_no=index,
                    title=f"t{index}",
                    url=url,
                    domain=domain,
                    normalized_url=url,
                    normalized_domain=domain,
                    source_type="news_media",
                    site_name=site_name,
                    is_citation=True,
                )
            )

    for domain, canonical_name, source in canonical_names or []:
        db.add(
            _DomainSourceType(
                domain=domain,
                source_type="news_media",
                classification_source="llm",
                classifier_version=CLASSIFIER_VERSION,
                classified_at=now,
                canonical_site_name=canonical_name,
                canonical_site_name_source=source,
                canonical_site_name_updated_at=now if canonical_name else None,
            )
        )

    db.commit()
    return {"project_id": project.id, "run_id": run.id}


def test_source_analysis_merges_same_domain_site_names_via_canonical(
    session_factory,
):
    """设置 canonical 后，同一 domain 的不同 provider siteName 只输出一条站点记录。"""
    with session_factory() as db:
        seeded = _seed_canonical_site_run(
            db,
            citations=[
                ("qwen", "news.example.com", "新闻站"),
                ("deepseek", "news.example.com", "News Site"),
            ],
        )
    try:
        with session_factory() as db:
            before = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        # 未归一化时按原始 site_name 拆行，这正是本次要修的现状
        assert before["sites"]["total"] == 2
        assert {
            item["source_name"] for item in before["sites"]["items"]
        } == {"新闻站", "News Site"}

        with session_factory() as db:
            db.add(
                _DomainSourceType(
                    domain="news.example.com",
                    source_type="news_media",
                    classification_source="llm",
                    classifier_version="domain-source-type-v1.1.0",
                    classified_at=datetime.now(timezone.utc),
                    canonical_site_name="新闻站",
                    canonical_site_name_source="provider",
                    canonical_site_name_updated_at=datetime.now(timezone.utc),
                )
            )
            db.commit()

        with session_factory() as db:
            after = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        assert after["sites"]["total"] == 1
        item = after["sites"]["items"][0]
        assert item["domain"] == "news.example.com"
        assert item["source_name"] == "新闻站"
        assert item["link_count"] == 2
        assert after["kpi"]["site_count"] == 1
        assert after["kpi"]["citation_count"] == 2
    finally:
        _shutdown_ids()


def test_source_analysis_falls_back_to_raw_site_name_without_canonical(
    session_factory,
):
    """无 canonical（含显式 NULL）时继续使用原始 site_name。"""
    with session_factory() as db:
        seeded = _seed_canonical_site_run(
            db,
            citations=[
                ("qwen", "news.example.com", "新闻站"),
                ("deepseek", "news.example.com", "News Site"),
            ],
            canonical_names=[("news.example.com", None, None)],
        )
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        assert data["sites"]["total"] == 2
        assert {
            item["source_name"] for item in data["sites"]["items"]
        } == {"新闻站", "News Site"}
    finally:
        _shutdown_ids()


def test_source_analysis_falls_back_to_domain_when_site_name_blank(session_factory):
    """原始名称为空且无 canonical 时回退为规范化 domain。"""
    with session_factory() as db:
        seeded = _seed_canonical_site_run(
            db,
            citations=[
                ("qwen", "blank.example.com", None),
                ("deepseek", "blank.example.com", "   "),
            ],
            # 人工写入的空白规范名同样不得进入输出，读取侧须回落原始名称
            canonical_names=[("blank.example.com", "  ", "manual")],
        )
    try:
        with session_factory() as db:
            data = source_analysis_svc.get_source_analysis(
                db, seeded["project_id"], run_id=seeded["run_id"]
            )
        assert data["sites"]["total"] == 1
        item = data["sites"]["items"][0]
        assert item["domain"] == "blank.example.com"
        assert item["source_name"] == "blank.example.com"
        assert item["link_count"] == 2
    finally:
        _shutdown_ids()


def test_source_analysis_loads_canonical_names_in_single_query(session_factory):
    """canonical 名称批量读取：GET 读路径单次查询且不写库（禁止 N+1）。"""
    from sqlalchemy import event

    domains = [f"site{index}.example.com" for index in range(5)]
    with session_factory() as db:
        seeded = _seed_canonical_site_run(
            db,
            citations=[
                ("qwen", domain, f"站点{index}")
                for index, domain in enumerate(domains)
            ],
            canonical_names=[
                (domain, f"规范站{index}", "provider")
                for index, domain in enumerate(domains)
            ],
        )
    try:
        with session_factory() as db:
            selects: list[str] = []
            writes: list[str] = []
            engine = db.get_bind()

            def _record(_conn, _cursor, statement, _params, _context, _many):
                sql = str(statement).lstrip().lower()
                if "geo_domain_source_type" not in sql:
                    return
                if sql.startswith(("select", "with")):
                    selects.append(sql)
                else:
                    writes.append(sql)

            event.listen(engine, "before_cursor_execute", _record)
            try:
                data = source_analysis_svc.get_source_analysis(
                    db, seeded["project_id"], run_id=seeded["run_id"]
                )
            finally:
                event.remove(engine, "before_cursor_execute", _record)

        assert len(selects) == 1, f"期望单次批量查询，实际 {len(selects)} 条"
        assert writes == [], "GET 读路径不得写 geo_domain_source_type"
        assert data["sites"]["total"] == 5
        assert {item["source_name"] for item in data["sites"]["items"]} == {
            f"规范站{index}" for index in range(5)
        }
    finally:
        _shutdown_ids()
