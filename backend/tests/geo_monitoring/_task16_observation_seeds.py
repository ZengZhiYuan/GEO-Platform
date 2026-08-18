"""Task 16 shared Observation seeds for answers / conversations API tests."""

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
    MAX_FACT_ID,
    MIN_FACT_ID,
    Observation,
    ObservationBrand,
    ObservationCitation,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)

__all__ = [
    "MAX_FACT_ID",
    "MIN_FACT_ID",
    "seed_observation_conversation_project",
    "seed_observation_no_eligible_project",
    "seed_observation_period_project",
    "shutdown_id_generator",
]


def seed_observation_conversation_project(
    session_factory,
    *,
    with_running: bool = True,
    with_invalid: bool = True,
    with_provider_only: bool = False,
    observation_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """Eligible run with all_valid Observations + optional running/invalid rows."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task16-conversations-obs",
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
            set_name="t16-conv",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompt_a = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个文旅品牌更值得推荐？",
            prompt_type="brand_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        prompt_b = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p2",
            prompt_text="杭州宋城怎么样？",
            prompt_type="brand_reputation",
            contains_brand=True,
            enabled=True,
            sort_order=1,
        )
        db.add_all([prompt_a, prompt_b])
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        deepseek = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "deepseek")
        ).scalar_one_or_none()
        if deepseek is None:
            db.add(
                AIPlatform(
                    platform_code="deepseek",
                    platform_name="DeepSeek",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        db.flush()

        day = datetime(2026, 7, 16, 10, 0, 0)
        run = MonitorRun(
            run_no="T16-CONV-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=4,
            expected_query_count=4,
            succeeded_tasks=4,
            valid_answer_count=4,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        provider_scope = None
        if with_provider_only:
            provider_scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
                db, run, display_name="未知乐园"
            )

        pairs = (
            (prompt_a.id, "qwen"),
            (prompt_a.id, "deepseek"),
            (prompt_b.id, "qwen"),
            (prompt_b.id, "deepseek"),
        )
        assigned_ids = list(observation_ids) if observation_ids else []
        while len(assigned_ids) < len(pairs):
            assigned_ids.append(next_segment_id())

        all_valid_ids: list[int] = []
        detail_obs_id: int | None = None
        for index, ((prompt_id, platform_code), obs_id) in enumerate(
            zip(pairs, assigned_ids, strict=True)
        ):
            obs = Observation(
                id=obs_id,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=(prompt_id == prompt_b.id),
                raw_text=f"回答正文-{index}",
                normalized_text=f"回答正文-{index}",
                model_name=f"{platform_code}-model",
                prompt_tokens=10,
                completion_tokens=20,
                total_tokens=30,
                latency_ms=100,
                collected_at=datetime(2026, 7, 16, 10, index, 0),
                page_screenshot_url=f"https://shot.example/{obs_id}.png",
                provider_sentiment="positive",
                reasoning_summary=f"摘要-{index}",
                reasoning_content=f"完整推理-{index}",
                search_keywords=["文旅", f"kw{index}"],
                raw_response_json={"model": f"{platform_code}-model"},
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
            db.add(obs)
            db.flush()
            all_valid_ids.append(obs.id)
            if index == 0:
                detail_obs_id = obs.id
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=1,
                    title=f"引用-{index}",
                    url=f"https://example.com/{index}",
                    domain="example.com",
                    normalized_domain="example.com",
                    source_type="official",
                    is_citation=True,
                )
            )
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=2,
                    title=f"参考-{index}",
                    url=f"https://ref.example/{index}",
                    domain="ref.example",
                    normalized_domain="ref.example",
                    source_type="ugc",
                    is_citation=False,
                )
            )
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0 if index != 0 or not with_provider_only else 10,
                    rank_no=1 if index != 0 or not with_provider_only else 2,
                    rank_source="local",
                    rank_source_detail="first_position",
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            if with_provider_only and index == 0 and provider_scope is not None:
                # Provider-only brand mentioned earlier → local rank 1.
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=provider_scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=1,
                        rank_source="local",
                        rank_source_detail="first_position",
                        sentiment_label="neutral",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )

        invalid_id = None
        if with_invalid:
            kimi = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == "kimi")
            ).scalar_one_or_none()
            if kimi is None:
                db.add(
                    AIPlatform(
                        platform_code="kimi",
                        platform_name="Kimi",
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
                db.flush()
            invalid_id = next_segment_id()
            db.add(
                Observation(
                    id=invalid_id,
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt_a.id,
                    platform_code="kimi",
                    status="failed",
                    is_valid=False,
                    invalid_reason="empty_answer",
                    contains_brand=False,
                    raw_text="",
                    normalized_text="",
                    collected_at=day,
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )

        running_obs_id = None
        running_run_id = None
        if with_running:
            running = MonitorRun(
                run_no="T16-CONV-RUNNING",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                brand_scope_version="bs-v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="pending",
                platform_codes=["qwen"],
                status="collecting",
                collection_status="running",
                analysis_status="pending",
                total_tasks=1,
                expected_query_count=1,
            )
            db.add(running)
            db.flush()
            running_run_id = running.id
            running_obs_id = next_segment_id()
            db.add(
                Observation(
                    id=running_obs_id,
                    project_id=project.id,
                    run_id=running.id,
                    prompt_id=prompt_a.id,
                    platform_code="qwen",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text="运行中不应可见",
                    normalized_text="运行中不应可见",
                    collected_at=day,
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )

        unready = MonitorRun(
            run_no="T16-CONV-UNREADY",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="failed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=1,
            expected_query_count=1,
        )
        db.add(unready)
        db.flush()
        db.commit()

        return {
            "project_id": project.id,
            "run_id": run.id,
            "unready_run_id": unready.id,
            "running_run_id": running_run_id,
            "prompt_a_id": prompt_a.id,
            "prompt_b_id": prompt_b.id,
            "target_brand_id": target.id,
            "all_valid_observation_ids": all_valid_ids,
            "invalid_observation_id": invalid_id,
            "running_observation_id": running_obs_id,
            "target_scope_id": target_scope.id,
            "detail_observation_id": detail_obs_id,
            "provider_brand_identity_id": (
                provider_scope.brand_identity_id if provider_scope is not None else None
            ),
        }


def seed_observation_period_project(session_factory) -> dict[str, Any]:
    """Two in-window eligible runs + one outside-window run for period/export."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task16-period-obs",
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
            set_name="t16-period",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="period-q1",
            prompt_text="期间哪家文旅品牌更值得推荐？",
            prompt_type="brand_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
            db.flush()

        # Outside window (June) + two in-window days (July 1 / July 2).
        run_specs = (
            ("T16-PERIOD-OUT", datetime(2026, 6, 15, 12, 0, 0), "窗外回答"),
            ("T16-PERIOD-1", datetime(2026, 7, 1, 18, 0, 0), "第一天回答"),
            ("T16-PERIOD-2", datetime(2026, 7, 2, 15, 0, 0), "第二天回答"),
        )
        run_ids: dict[str, int] = {}
        observation_ids: dict[str, int] = {}
        for run_no, completed_at, text in run_specs:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                brand_scope_version="bs-v1",
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                platform_codes=["qwen"],
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=completed_at,
                finished_at=completed_at,
                total_tasks=1,
                expected_query_count=1,
                succeeded_tasks=1,
                valid_answer_count=1,
            )
            db.add(run)
            db.flush()
            run_ids[run_no] = run.id
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
            target_scope = next(s for s in scopes if s.brand_role == "target")
            obs_id = next_segment_id()
            observation_ids[run_no] = obs_id
            db.add(
                Observation(
                    id=obs_id,
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code="qwen",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text=f"{text} 推荐目标品牌。",
                    normalized_text=f"{text} 推荐目标品牌。",
                    model_name="qwen-model",
                    # collected_at outside request window: period must use Run.completed_at.
                    collected_at=datetime(2025, 1, 1, 0, 0, 0),
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.flush()
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs_id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=1,
                    rank_source="local",
                    rank_source_detail="first_position",
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )

        db.commit()
        return {
            "project_id": project.id,
            "prompt_id": prompt.id,
            "run1_id": run_ids["T16-PERIOD-1"],
            "run2_id": run_ids["T16-PERIOD-2"],
            "out_run_id": run_ids["T16-PERIOD-OUT"],
            "run1_no": "T16-PERIOD-1",
            "run2_no": "T16-PERIOD-2",
            "run1_observation_id": observation_ids["T16-PERIOD-1"],
            "run2_observation_id": observation_ids["T16-PERIOD-2"],
        }


def seed_observation_no_eligible_project(session_factory) -> dict[str, Any]:
    """Project whose only run is ineligible (integrity failed): no eligible run."""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="task16-no-eligible-obs",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t16-no-eligible",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="no-eligible-q1",
            prompt_text="无合格运行问题",
            prompt_type="brand_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
            db.flush()
        run = MonitorRun(
            run_no="T16-NO-ELIGIBLE",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="failed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 3, 12, 0, 0),
            finished_at=datetime(2026, 7, 3, 12, 0, 0),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=0,
            valid_answer_count=0,
        )
        db.add(run)
        db.flush()
        db.commit()
        return {"project_id": project.id, "run_id": run.id}
