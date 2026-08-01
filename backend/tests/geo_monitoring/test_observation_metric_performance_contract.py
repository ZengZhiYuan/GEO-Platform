"""Task 12：Observation 指标 / 完整性查询数量契约（固定上界，不随 Observation 增长）。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import event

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
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.fact_integrity import validate_run_fact_integrity
from app.geo_monitoring.services.metric_engine import aggregate_metrics
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

# Overview / 冷查询门禁常用指标集合；上界固定，不得随 Observation 数动态放宽。
CANONICAL_METRICS = (
    "citation_rate",
    "sentiment_positive_only_rate",
    "sentiment_neutral_rate",
    "sentiment_negative_only_rate",
    "sentiment_mixed_rate",
    "brand_not_mentioned_rate",
    "sentiment_unavailable_rate",
    "mention_rate",
)

_MAX_METRIC_QUERIES = 8
_MAX_INTEGRITY_QUERIES = 12
_LARGE_OBS_COUNT = 48


@dataclass
class LargeFactRun:
    run_id: int
    scope: object
    observation_count: int


@pytest.fixture
def count_sql(db):
    """统计当前 Session 绑定引擎上 SELECT/WITH 语句次数。"""

    @contextmanager
    def _counter():
        engine = db.get_bind()
        counter = SimpleNamespace(count=0)

        def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
            sql = str(statement).lstrip().lower()
            if sql.startswith(("select", "with")):
                counter.count += 1

        event.listen(engine, "before_cursor_execute", _before)
        try:
            yield counter
        finally:
            event.remove(engine, "before_cursor_execute", _before)

    return _counter


@pytest.fixture
def large_fact_run(db, session_factory) -> LargeFactRun:
    """足量 Observation 的 eligible Run + 已解析 ObservationScope。"""
    ensure_fact_tables(db)
    init_segment_ids(session_factory)

    project = MonitorProject(
        project_name="perf-contract-large",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="杭州宋城",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="perf",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="perf1",
        prompt_text="杭州宋城怎么样？",
        contains_brand=True,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.flush()

    platforms: list[AIPlatform] = []
    for index in range(_LARGE_OBS_COUNT):
        platforms.append(
            AIPlatform(
                platform_code=f"perf_p{index:02d}",
                platform_name=f"Perf {index}",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
    db.add_all(platforms)
    db.flush()
    platform_codes = [row.platform_code for row in platforms]

    completed_at = datetime(2026, 7, 15, 12, 0, 0)
    run = MonitorRun(
        run_no="PERF-LARGE-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        brand_scope_version="bs-v1",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        platform_codes=platform_codes,
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=_LARGE_OBS_COUNT,
        expected_query_count=_LARGE_OBS_COUNT,
        succeeded_tasks=_LARGE_OBS_COUNT,
        valid_answer_count=_LARGE_OBS_COUNT,
    )
    db.add(run)
    db.flush()

    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    scopes_by_role = {row.brand_role: row for row in scopes}
    target_scope = scopes_by_role["target"]
    competitor_scope = scopes_by_role["competitor"]

    for platform in platforms:
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform.platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="杭州宋城值得去",
            normalized_text="杭州宋城值得去",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=completed_at,
        )
        db.add(obs)
        db.flush()
        target_brand = ObservationBrand(
            id=next_segment_id(),
            observation_id=obs.id,
            run_brand_scope_id=target_scope.id,
            is_mentioned=True,
            mention_count=1,
            rank_no=1,
            sentiment_label="positive",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(target_brand)
        db.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=competitor_scope.id,
                is_mentioned=False,
                mention_count=0,
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                analyzer_code="brand",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=target_brand.id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=1,
                title="source",
                url="https://example.com/a",
                domain="example.com",
                normalized_url="https://example.com/a",
                normalized_domain="example.com",
                source_type="web",
                is_citation=True,
            )
        )
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                analyzer_code="citation",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )

    db.commit()

    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project.id,
            run_id=run.id,
        ),
    )
    return LargeFactRun(
        run_id=run.id,
        scope=scope,
        observation_count=_LARGE_OBS_COUNT,
    )

def test_metric_and_integrity_query_count_is_bounded(db, large_fact_run, count_sql):
    try:
        assert large_fact_run.observation_count == _LARGE_OBS_COUNT

        with count_sql() as counter:
            aggregate_metrics(
                db,
                large_fact_run.scope,
                CANONICAL_METRICS,
                ("platform_code",),
            )
        assert counter.count <= _MAX_METRIC_QUERIES

        with count_sql() as counter:
            validate_run_fact_integrity(db, large_fact_run.run_id)
        assert counter.count <= _MAX_INTEGRITY_QUERIES
    finally:
        shutdown_id_generator()
