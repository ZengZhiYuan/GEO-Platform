"""报告模块测试夹具。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

import app.geo_monitoring.reports.storage  # noqa: F401 — register GeoReport ORM
import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    QueryTask,
)
from app.geo_monitoring.reports.storage import GeoReport, ReportStorage, RETAIN_MARKER
from app.geo_monitoring.services.analysis import run_analysis
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


@pytest.fixture
def report_storage(tmp_path) -> ReportStorage:
    return ReportStorage(str(tmp_path))


@pytest.fixture
def analyzed_run(session_factory):
    """Observation-eligible analyzed run for report / periodic context tests."""
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory,
        platform_codes=("qwen",),
        completed_at=datetime(2026, 7, 22, 12, 0, 0),
    )
    try:
        yield seeded
    finally:
        shutdown_id_generator()


@pytest.fixture
def xss_analyzed_run(session_factory):
    from app.geo_monitoring.observation_models import Observation
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory, platform_codes=("qwen",)
    )
    malicious = '<script>alert("xss")</script> 推荐目标品牌'
    with session_factory() as db:
        for obs_id in seeded["observation_ids"]:
            obs = db.get(Observation, obs_id)
            obs.raw_text = malicious
            obs.normalized_text = malicious
        db.commit()
    try:
        yield seeded
    finally:
        shutdown_id_generator()


@pytest.fixture
def brand_directed_only_run(session_factory):
    """单平台、单 prompt、contains_brand=True 的 Observation run。"""
    from app.geo_monitoring.observation_models import Observation
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory, platform_codes=("qwen",)
    )
    with session_factory() as db:
        for obs_id in seeded["observation_ids"]:
            obs = db.get(Observation, obs_id)
            obs.contains_brand = True
        db.commit()
    try:
        yield seeded
    finally:
        shutdown_id_generator()


@pytest.fixture
def mixed_pool_run(session_factory):
    """自然 + 品牌导向 Observation：organic=1 / excluded=1。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.models import MonitorRun, Prompt
    from app.geo_monitoring.observation_models import (
        CURRENT_NORMALIZATION_VERSION,
        Observation,
        ObservationAnalysisState,
        ObservationBrand,
        ObservationCitation,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory, platform_codes=("qwen",)
    )
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        prompt_set_id = run.prompt_set_id
        brand_prompt = Prompt(
            prompt_set_id=prompt_set_id,
            prompt_code="b1",
            prompt_text="目标品牌怎么样",
            contains_brand=True,
            enabled=True,
            sort_order=1,
        )
        db.add(brand_prompt)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        obs = Observation(
            id=next_segment_id(),
            project_id=run.project_id,
            run_id=run.id,
            prompt_id=brand_prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="目标品牌怎么样 回答",
            normalized_text="目标品牌怎么样 回答",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=run.completed_at,
        )
        db.add(obs)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="citation",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=1,
                title="引用",
                url="https://example.com/article",
                domain="example.com",
                normalized_url="https://example.com/article",
                normalized_domain="example.com",
                source_type="web",
                site_name="示例站点",
                is_citation=True,
            )
        )
        # Natural prompt text for heatmap assertions
        natural = db.get(Prompt, seeded["prompt_id"])
        natural.prompt_text = "推荐一款产品"
        run.valid_answer_count = 2
        run.total_tasks = 2
        run.expected_query_count = 2
        run.succeeded_tasks = 2
        db.commit()
        seeded = {
            **seeded,
            "brand_prompt_id": brand_prompt.id,
            "platforms": ("qwen",),
        }
    try:
        yield seeded
    finally:
        shutdown_id_generator()


@pytest.fixture
def rich_analyzed_run(session_factory):
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(
        session_factory,
        platform_codes=("qwen", "deepseek"),
    )
    try:
        yield seeded
    finally:
        shutdown_id_generator()


def _insert_report(
    db,
    *,
    project_id: int,
    run_id: int | None = None,
    report_id: int | None = None,
    fmt: str = "md",
    status: str = "completed",
    relative_storage_path: str | None = None,
    created_at: datetime | None = None,
    retained: bool = False,
    report_type: str = "single_run",
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    oss_id: str | None = None,
) -> GeoReport:
    # single_run 默认提供本地路径（历史风格）；周期报告默认无本地路径
    if relative_storage_path is None and report_type == "single_run":
        relative_storage_path = f"{project_id}/{run_id}/{report_id or 1}.{fmt}"
    report = GeoReport(
        project_id=project_id,
        run_id=run_id,
        status=status,
        format=fmt,
        file_name=f"report-{run_id or report_type}.{fmt}",
        relative_storage_path=relative_storage_path,
        file_size=12,
        checksum="abc123",
        completed_at=datetime.now(timezone.utc) if status == "completed" else None,
        created_by=RETAIN_MARKER if retained else None,
        report_type=report_type,
        period_start=period_start,
        period_end=period_end,
        oss_id=oss_id,
    )
    if report_id is not None:
        report.id = report_id
    db.add(report)
    db.flush()
    if created_at is not None:
        report.created_at = created_at
    db.commit()
    db.refresh(report)
    return report
