"""Task 17 shared Observation seeds for report cutover tests."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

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
    PlatformInsight,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)

__all__ = [
    "seed_observation_report_project",
    "shutdown_id_generator",
]


def seed_observation_report_project(
    session_factory,
    *,
    run_status: str = "completed",
    analysis_status: str = "completed",
    with_competitor: bool = True,
    with_citations: bool = True,
    with_insight: bool = True,
    insight_fake_mention_rate: str | None = "0.99",
    metric_version: int | None = None,
    platform_codes: tuple[str, ...] = ("qwen", "deepseek"),
    completed_at: datetime | None = None,
) -> dict[str, Any]:
    """Eligible Observation run with brand ranks, citations, and PlatformInsight."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    resolved_metric_version = (
        CURRENT_METRIC_VERSION if metric_version is None else metric_version
    )
    completed = completed_at or datetime(2026, 7, 20, 12, 0, 0)
    display_names = {
        "qwen": "通义千问",
        "deepseek": "DeepSeek",
        "doubao": "豆包",
    }
    codes = tuple(platform_codes) or ("qwen",)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task17-report-obs",
            status="active",
            timezone="Asia/Shanghai",
            report_title="Task17 Report",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        brands = [target]
        competitor = None
        if with_competitor:
            competitor = Brand(
                project_id=project.id,
                brand_name="竞品A",
                brand_type="competitor",
                status="active",
            )
            brands.append(competitor)
        db.add_all(brands)
        db.flush()

        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t17-report",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个文旅品牌更值得推荐？",
            prompt_type="brand_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()

        for code in codes:
            name = display_names.get(code, code)
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=name,
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
            else:
                existing.platform_name = name
        db.flush()

        run = MonitorRun(
            run_no="T17-RPT-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=resolved_metric_version,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=list(codes),
            status=run_status,
            collection_status="completed",
            analysis_status=analysis_status,
            completed_at=completed,
            finished_at=completed,
            total_tasks=len(codes),
            expected_query_count=len(codes),
            succeeded_tasks=len(codes),
            valid_answer_count=len(codes),
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        competitor_scope = None
        if competitor is not None:
            competitor_scope = next(
                s for s in scopes if s.configured_brand_id_snapshot == competitor.id
            )

        observations: list[Observation] = []
        for platform_code in codes:
            rank_pair = (1, 2)
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text=f"{target.brand_name} 优于竞品",
                normalized_text=f"{target.brand_name} 优于竞品",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=completed,
            )
            db.add(obs)
            db.flush()
            observations.append(obs)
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
                    rank_no=rank_pair[0],
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            if competitor_scope is not None:
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=competitor_scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=10,
                        rank_no=rank_pair[1],
                        sentiment_label="neutral",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
            if with_citations:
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
                domain = (
                    "news.example.com"
                    if platform_code == "qwen"
                    else "example.com"
                )
                db.add(
                    ObservationCitation(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        citation_no=1,
                        title=f"{platform_code}-src",
                        url=f"https://{domain}/a",
                        domain=domain,
                        normalized_url=f"https://{domain}/a",
                        normalized_domain=domain,
                        source_type="media" if platform_code == "qwen" else "official",
                        site_name="示例站点",
                        is_citation=True,
                    )
                )

        if with_insight:
            fake_rate = insight_fake_mention_rate or "0.99"
            db.add(
                PlatformInsight(
                    id=next_segment_id(),
                    run_id=run.id,
                    platform_code="qwen",
                    insight_code="platform_summary",
                    analysis_version=1,
                    status="success",
                    content_json={
                        "risk": "medium",
                        "insights": {
                            "summary": "洞察文案",
                            # Intentionally wrong numeric — must not become report KPIs
                            "mention_rate": fake_rate,
                            "suggestions": [
                                {
                                    "title": "补齐场景内容",
                                    "detail": "围绕低分场景补充权威问答",
                                }
                            ],
                        },
                    },
                )
            )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_id": prompt.id,
            "target_brand_id": target.id,
            "competitor_brand_id": competitor.id if competitor else None,
            "target_brand_name": target.brand_name,
            "metric_version": resolved_metric_version,
            "observation_ids": [row.id for row in observations],
        }
