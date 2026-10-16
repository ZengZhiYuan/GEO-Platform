"""PostgreSQL cold-query performance gate for Observation Query Core (Task 12).

Creates a uniquely named benchmark project, seeds eligible Observation facts at
``days × runs_per_day × prompts × platforms`` scale via the production segment
ID service (32 concurrent generators), measures Overview / year-daily Trends /
Competitor / Source / Sentiment cold-query latency, prints EXPLAIN ANALYZE, then
deletes only that project. Claimed IDs are never reclaimed.

Gate C uses dual p95 thresholds: overview / trends_year_daily / source default
to ``--p95-ms`` (500); competitor and sentiment default to ``--p95-ms-competitor``
and ``--p95-ms-sentiment`` (800).

Requires PostgreSQL ``DATABASE_URL``. Redis cache is intentionally unused.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session, sessionmaker

# Ensure ``backend/`` is importable when invoked as a script path.
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.core.id_generator import SegmentIdGenerator  # noqa: E402
from app.core.id_generator_runtime import (  # noqa: E402
    ensure_id_segment_row,
    initialize_id_generator,
    next_segment_ids,
    shutdown_id_generator,
)
from app.geo_monitoring.models import (  # noqa: E402
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (  # noqa: E402
    BrandSentimentPhrase,
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo  # noqa: E402
from app.geo_monitoring.services.brand_ranking_engine import (  # noqa: E402
    build_comprehensive_ranking,
)
from app.geo_monitoring.services.metric_engine import (  # noqa: E402
    aggregate_brand_metrics,
    aggregate_brand_metrics_by_day,
    aggregate_metrics,
)
from app.geo_monitoring.services.observation_scope import (  # noqa: E402
    ObservationScope,
    ObservationScopeRequest,
    resolve_observation_scope,
)

TRENDS_DAY_METRICS = ("mention_rate", "top1_rate")

OVERVIEW_METRICS = (
    "citation_rate",
    "sentiment_positive_only_rate",
    "sentiment_neutral_rate",
    "sentiment_negative_only_rate",
)
BRAND_METRICS = ("mention_rate", "top1_rate", "share_of_voice")
SENTIMENT_METRICS = (
    "sentiment_positive_only_rate",
    "sentiment_neutral_rate",
    "sentiment_negative_only_rate",
    "sentiment_mixed_rate",
    "brand_not_mentioned_rate",
    "sentiment_unavailable_rate",
)
ID_WORKER_COUNT = 32
PROJECT_NAME_PREFIX = "obs-metric-bench-"


@dataclass(frozen=True)
class LatencyReport:
    name: str
    samples_ms: tuple[float, ...]
    p50_ms: float
    p95_ms: float
    max_ms: float
    passed: bool


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _require_postgres(url: str) -> None:
    if not url.startswith("postgresql"):
        raise SystemExit(
            "BLOCKED_ENV: DATABASE_URL must be PostgreSQL for the performance gate; "
            f"got scheme from {url.split(':', 1)[0]!r}"
        )


def _reserve_ids_concurrent(
    *,
    session_factory: sessionmaker[Session],
    namespace: int,
    total: int,
    workers: int = ID_WORKER_COUNT,
) -> list[int]:
    """Claim ``total`` IDs via ``workers`` independent segment generators."""
    if total <= 0:
        return []
    worker_count = max(1, min(workers, total))
    base = total // worker_count
    remainder = total % worker_count
    quotas = [base + (1 if index < remainder else 0) for index in range(worker_count)]

    def _worker(quota: int) -> list[int]:
        generator = SegmentIdGenerator(
            namespace=namespace,
            session_factory=session_factory,
        )
        return generator.next_ids(quota)

    claimed: list[int] = []
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(_worker, quota) for quota in quotas if quota > 0]
        for future in as_completed(futures):
            claimed.extend(future.result())
    if len(claimed) != total:
        raise RuntimeError(f"expected {total} IDs, claimed {len(claimed)}")
    if len(set(claimed)) != total:
        raise RuntimeError("concurrent ID claim produced duplicates")
    return claimed


def _seed_graph(
    db: Session,
    *,
    project_name: str,
    prompt_count: int,
    platform_count: int,
    competitor_count: int,
) -> dict:
    project = MonitorProject(
        project_name=project_name,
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
    competitors = [
        Brand(
            project_id=project.id,
            brand_name=f"竞品乐园{index:02d}",
            brand_type="competitor",
            status="active",
        )
        for index in range(1, competitor_count + 1)
    ]
    db.add_all([target, *competitors])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="bench",
        version_no="v1",
        status="active",
        prompt_count=prompt_count,
    )
    db.add(prompt_set)
    db.flush()

    prompts: list[Prompt] = []
    for index in range(prompt_count):
        contains = index % 5 == 0
        prompts.append(
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"b{index + 1:03d}",
                prompt_text=("杭州宋城怎么样？" if contains else f"文旅推荐 {index + 1}"),
                contains_brand=contains,
                enabled=True,
                sort_order=index,
            )
        )
    db.add_all(prompts)
    db.flush()

    platforms: list[AIPlatform] = []
    for index in range(platform_count):
        code = f"bench_p{index + 1:02d}"
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == code)
        ).scalar_one_or_none()
        if existing is None:
            existing = AIPlatform(
                platform_code=code,
                platform_name=f"Bench {index + 1}",
                adapter_type="openai_compatible",
                enabled=True,
            )
            db.add(existing)
            db.flush()
        platforms.append(existing)

    return {
        "project": project,
        "target": target,
        "competitors": competitors,
        "prompt_set": prompt_set,
        "prompts": prompts,
        "platforms": platforms,
        "platform_codes": [row.platform_code for row in platforms],
    }


def _eligible_run(
    db: Session,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    platform_codes: list[str],
    run_no: str,
    completed_at: datetime,
    expected_query_count: int,
    status: str = "completed",
    analysis_status: str = "completed",
    fact_integrity_status: str = "passed",
    prompt_set_version: str = "v1",
    target_scope_version: str = "tsv-bench-v1",
    collection_source: str = "official",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set_version,
        target_scope_version=target_scope_version,
        collection_source=collection_source,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status=fact_integrity_status,
        platform_codes=platform_codes,
        status=status,
        collection_status="completed",
        analysis_status=analysis_status,
        completed_at=completed_at,
        finished_at=completed_at if status in {"completed", "partial_success"} else None,
        total_tasks=expected_query_count,
        expected_query_count=expected_query_count,
        succeeded_tasks=expected_query_count,
        valid_answer_count=expected_query_count,
    )
    db.add(run)
    db.flush()
    return run


def _take(ids: list[int], cursor: list[int], count: int) -> list[int]:
    start = cursor[0]
    end = start + count
    if end > len(ids):
        raise RuntimeError("preclaimed ID pool exhausted")
    cursor[0] = end
    return ids[start:end]


def _scopes_by_role(scopes) -> dict:
    """target 行 + competitors 列表的多竞品映射。"""
    mapping: dict = {"target": None, "competitors": []}
    for row in scopes:
        if row.brand_role == "target":
            mapping["target"] = row
        elif row.brand_role == "competitor":
            mapping["competitors"].append(row)
    if mapping["target"] is None:
        raise RuntimeError("freeze_run_brand_scope missing target row")
    return mapping


def _seed_observations_for_run(
    db: Session,
    *,
    project_id: int,
    run: MonitorRun,
    prompts: list[Prompt],
    platform_codes: list[str],
    scopes_by_role: dict[str, RunBrandScope],
    id_pool: list[int],
    id_cursor: list[int],
    completed_at: datetime,
) -> int:
    """Insert Observation + Brand/Citation/Sentiment facts; return observation count."""
    target_scope = scopes_by_role["target"]
    competitor_scopes = scopes_by_role["competitors"]
    if not competitor_scopes:
        raise RuntimeError("freeze_run_brand_scope missing competitor rows")
    count = 0
    for prompt in prompts:
        for platform_index, platform_code in enumerate(platform_codes):
            competitor_scope = competitor_scopes[
                platform_index % len(competitor_scopes)
            ]
            obs_id = _take(id_pool, id_cursor, 1)[0]
            target_brand_id, competitor_brand_id = _take(id_pool, id_cursor, 2)
            citation_id = _take(id_pool, id_cursor, 1)[0]
            brand_state_id, sentiment_state_id, citation_state_id = _take(
                id_pool, id_cursor, 3
            )
            phrase_id = _take(id_pool, id_cursor, 1)[0]

            db.add(
                Observation(
                    id=obs_id,
                    project_id=project_id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=platform_code,
                    status="success",
                    is_valid=True,
                    contains_brand=bool(prompt.contains_brand),
                    raw_text="杭州宋城值得去 example.com",
                    normalized_text="杭州宋城值得去 example.com",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=completed_at,
                )
            )
            db.add(
                ObservationBrand(
                    id=target_brand_id,
                    observation_id=obs_id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    rank_no=1,
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationBrand(
                    id=competitor_brand_id,
                    observation_id=obs_id,
                    run_brand_scope_id=competitor_scope.id,
                    is_mentioned=False,
                    mention_count=0,
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationCitation(
                    id=citation_id,
                    observation_id=obs_id,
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
                    id=brand_state_id,
                    observation_id=obs_id,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationAnalysisState(
                    id=sentiment_state_id,
                    observation_id=obs_id,
                    observation_brand_id=target_brand_id,
                    analyzer_code="sentiment",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                ObservationAnalysisState(
                    id=citation_state_id,
                    observation_id=obs_id,
                    analyzer_code="citation",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.add(
                BrandSentimentPhrase(
                    id=phrase_id,
                    observation_brand_id=target_brand_id,
                    sentiment="positive",
                    raw_phrase="值得去",
                    normalized_phrase="值得去",
                    evidence_text="杭州宋城值得去",
                    confidence=Decimal("0.9000"),
                )
            )
            count += 1
    return count


def _estimate_ids_per_observation(competitor_count: int = 1) -> int:
    # obs + (1 target + N competitors) + 1 citation + 3 states + 1 phrase
    return 8 + competitor_count


def _seed_benchmark_data(
    session_factory: sessionmaker[Session],
    *,
    namespace: int,
    days: int,
    runs_per_day: int,
    prompts: int,
    platforms: int,
    competitor_count: int,
) -> dict:
    project_name = f"{PROJECT_NAME_PREFIX}{uuid.uuid4().hex[:12]}"
    obs_per_run = prompts * platforms
    eligible_run_count = days * runs_per_day
    observation_count = eligible_run_count * obs_per_run
    # eligible runs need brand scopes + observations*(8+N competitors); plus extras
    # for running/incompatible scopes/observations budgeted conservatively.
    per_obs = _estimate_ids_per_observation(competitor_count)
    id_budget = (
        eligible_run_count
        * (2 + competitor_count + obs_per_run * per_obs)
        + 2 * (2 + competitor_count + obs_per_run * per_obs)
        + 10_000
    )

    print(
        json.dumps(
            {
                "phase": "reserve_ids",
                "project_name": project_name,
                "eligible_runs": eligible_run_count,
                "observations": observation_count,
                "id_budget": id_budget,
                "workers": ID_WORKER_COUNT,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    id_pool = _reserve_ids_concurrent(
        session_factory=session_factory,
        namespace=namespace,
        total=id_budget,
    )
    id_cursor = [0]

    db = session_factory()
    try:
        graph = _seed_graph(
            db,
            project_name=project_name,
            prompt_count=prompts,
            platform_count=platforms,
            competitor_count=competitor_count,
        )
        competitor_brands = graph["competitors"]
        project = graph["project"]
        prompt_set = graph["prompt_set"]
        prompt_rows: list[Prompt] = graph["prompts"]
        platform_codes: list[str] = graph["platform_codes"]

        start_day = datetime(2025, 8, 1, 10, 0, 0)
        written_obs = 0
        # 代次干扰：前半天数冻结 generation 1，后半冻结当前 generation 2；
        # 旧代次事实保留在库中作为查询干扰数据，不进入当前竞品分母。
        generation_split_day = days // 2
        for day_index in range(days):
            if day_index == generation_split_day:
                db.flush()
                for brand_row in competitor_brands:
                    brand_row.activation_generation = 2
                db.flush()
            day = start_day + timedelta(days=day_index)
            for run_index in range(runs_per_day):
                completed_at = day + timedelta(minutes=run_index)
                run = _eligible_run(
                    db,
                    project=project,
                    prompt_set=prompt_set,
                    platform_codes=platform_codes,
                    run_no=f"BENCH-{day_index:03d}-{run_index}",
                    completed_at=completed_at,
                    expected_query_count=obs_per_run,
                )
                scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
                scopes_by_role = _scopes_by_role(scopes)
                written_obs += _seed_observations_for_run(
                    db,
                    project_id=project.id,
                    run=run,
                    prompts=prompt_rows,
                    platform_codes=platform_codes,
                    scopes_by_role=scopes_by_role,
                    id_pool=id_pool,
                    id_cursor=id_cursor,
                    completed_at=completed_at,
                )
            if (day_index + 1) % 30 == 0:
                db.commit()
                print(
                    json.dumps(
                        {
                            "phase": "seed_progress",
                            "days_done": day_index + 1,
                            "observations": written_obs,
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )

        # Extra running + incompatible runs (excluded from eligible cohort).
        running = _eligible_run(
            db,
            project=project,
            prompt_set=prompt_set,
            platform_codes=platform_codes,
            run_no="BENCH-RUNNING",
            completed_at=start_day + timedelta(days=days),
            expected_query_count=obs_per_run,
            status="analyzing",
            analysis_status="running",
            fact_integrity_status="pending",
        )
        running.finished_at = None
        running.status = "analyzing"
        running.analysis_status = "running"
        running.fact_integrity_status = "pending"

        incompatible = _eligible_run(
            db,
            project=project,
            prompt_set=prompt_set,
            platform_codes=platform_codes,
            run_no="BENCH-INCOMPAT",
            completed_at=start_day + timedelta(days=days, hours=1),
            expected_query_count=obs_per_run,
            prompt_set_version="v-other",
            target_scope_version="tsv-bench-other",
        )

        for extra in (running, incompatible):
            scopes = brand_facts_repo.freeze_run_brand_scope(db, extra)
            scopes_by_role = _scopes_by_role(scopes)
            written_obs += _seed_observations_for_run(
                db,
                project_id=project.id,
                run=extra,
                prompts=prompt_rows[:1],
                platform_codes=platform_codes[:1],
                scopes_by_role=scopes_by_role,
                id_pool=id_pool,
                id_cursor=id_cursor,
                completed_at=extra.completed_at or start_day,
            )

        db.commit()
        end_at = start_day + timedelta(days=days)
        return {
            "project_id": project.id,
            "project_name": project_name,
            "observation_count": written_obs,
            "eligible_run_count": eligible_run_count,
            "start_at": start_day,
            "end_at": end_at,
            "ids_claimed": id_budget,
            "ids_consumed": id_cursor[0],
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _measure(
    session_factory: sessionmaker[Session],
    *,
    name: str,
    iterations: int,
    p95_ms: int,
    fn,
) -> LatencyReport:
    samples: list[float] = []
    for _ in range(iterations):
        db = session_factory()
        try:
            # Best-effort plan discard; not a substitute for OS/page-cache cold start.
            db.execute(text("DISCARD PLANS"))
        except Exception:
            # SQLite / older PG: ignore; freshness still aided by a new Session.
            pass
        try:
            started = time.perf_counter()
            fn(db)
            db.rollback()
            samples.append((time.perf_counter() - started) * 1000.0)
        finally:
            db.close()
    ordered = sorted(samples)
    report = LatencyReport(
        name=name,
        samples_ms=tuple(samples),
        p50_ms=_percentile(ordered, 0.50),
        p95_ms=_percentile(ordered, 0.95),
        max_ms=max(samples) if samples else 0.0,
        passed=_percentile(ordered, 0.95) < p95_ms,
    )
    print(
        json.dumps(
            {
                "phase": "latency",
                "name": report.name,
                "p50_ms": round(report.p50_ms, 3),
                "p95_ms": round(report.p95_ms, 3),
                "max_ms": round(report.max_ms, 3),
                "iterations": iterations,
                "threshold_ms": p95_ms,
                "passed": report.passed,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return report


def _run_overview(db: Session, project_id: int) -> None:
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(project_id=project_id, latest_snapshot=True),
    )
    aggregate_metrics(db, scope, OVERVIEW_METRICS, ("platform_code",))
    aggregate_brand_metrics(db, scope, BRAND_METRICS, ())


def day_partitions_from_scope(
    scope: ObservationScope,
) -> list[tuple[date, tuple[int, ...]]]:
    """Group cohort run_ids by local calendar day (design DailyObservationScope)."""
    by_day: dict[date, list[int]] = {}
    for run_id, day in scope.eligible.run_dates:
        by_day.setdefault(day, []).append(int(run_id))
    return [
        (day, tuple(sorted(run_ids)))
        for day, run_ids in sorted(by_day.items(), key=lambda item: item[0])
    ]


def _day_observation_scope(
    scope: ObservationScope,
    *,
    day: date,
    run_ids: Sequence[int],
) -> ObservationScope:
    day_run_ids = tuple(int(run_id) for run_id in run_ids)
    if not day_run_ids:
        raise ValueError("day partition requires at least one run_id")
    day_eligible = replace(
        scope.eligible,
        anchor_run_id=day_run_ids[-1],
        run_ids=day_run_ids,
        run_dates=tuple((run_id, day) for run_id in day_run_ids),
        data_fingerprint=f"{scope.eligible.data_fingerprint}|day={day.isoformat()}",
    )
    return replace(scope, eligible=day_eligible)


def aggregate_trends_by_day(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str] = TRENDS_DAY_METRICS,
) -> int:
    """Day-grouped SQL brand aggregation for every calendar day. Redis is not used.

    Returns the number of day partitions aggregated. Gate C requires real
    per-day metrics (not year-wide aggregate + ``len(by_day)``), but must not
    issue one Python row-load per day.
    """
    partitions = day_partitions_from_scope(scope)
    if not partitions:
        return 0
    by_day = aggregate_brand_metrics_by_day(db, scope, metric_codes)
    if set(by_day.keys()) != {day for day, _ in partitions}:
        missing = {day for day, _ in partitions} - set(by_day.keys())
        raise RuntimeError(f"trends day-grouped SQL missing days: {sorted(missing)}")
    return len(partitions)


def _run_trends(db: Session, project_id: int, start_at: datetime, end_at: datetime) -> None:
    """Year-daily Trends cold workload: resolve year cohort, aggregate each day."""
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    )
    days_done = aggregate_trends_by_day(db, scope, TRENDS_DAY_METRICS)
    if days_done <= 0:
        raise RuntimeError("trends workload found no eligible day partitions")


def _run_competitor(db: Session, project_id: int, start_at: datetime, end_at: datetime) -> None:
    from app.geo_monitoring.services.observation_scope import (
        resolve_brand_observation_scope,
    )

    scope = resolve_brand_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    )
    build_comprehensive_ranking(db, scope, ranking_scope="configured")
    aggregate_brand_metrics(db, scope, ("mention_rate", "share_of_voice"), ())


def _run_source(db: Session, project_id: int, start_at: datetime, end_at: datetime) -> None:
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    )
    aggregate_metrics(db, scope, ("citation_rate",), ("platform_code",))


def _run_sentiment(db: Session, project_id: int, start_at: datetime, end_at: datetime) -> None:
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
            require_sentiment_compatible=True,
        ),
    )
    aggregate_metrics(db, scope, SENTIMENT_METRICS, ("platform_code",))


def _explain_plans(db: Session, project_id: int) -> list[dict]:
    plans: list[dict] = []
    eligible_sql = """
        EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
        SELECT id, completed_at
        FROM geo_monitor_run
        WHERE project_id = :project_id
          AND is_deleted = false
          AND status IN ('completed', 'partial_success')
          AND analysis_status IN ('completed', 'partial_success')
          AND fact_integrity_status = 'passed'
          AND completed_at IS NOT NULL
        ORDER BY completed_at DESC, id DESC
        LIMIT 50
    """
    obs_sql = """
        EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
        SELECT o.id
        FROM geo_observation o
        WHERE o.project_id = :project_id
          AND o.run_id IN (
            SELECT id FROM geo_monitor_run
            WHERE project_id = :project_id
              AND is_deleted = false
              AND status IN ('completed', 'partial_success')
              AND analysis_status IN ('completed', 'partial_success')
              AND fact_integrity_status = 'passed'
              AND completed_at IS NOT NULL
            ORDER BY completed_at DESC, id DESC
            LIMIT 3
          )
    """
    for name, sql in (
        ("eligible_runs", eligible_sql),
        ("observations_for_recent_runs", obs_sql),
    ):
        rows = db.execute(text(sql), {"project_id": project_id}).scalar()
        plan_text = json.dumps(rows, ensure_ascii=False)
        hit = "ix_geo_monitor_run_fact_eligible" in plan_text
        plans.append({"name": name, "index_hit_eligible": hit, "plan": rows})
        print(
            json.dumps(
                {
                    "phase": "explain",
                    "name": name,
                    "index_hit_eligible": hit,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    return plans


def _cleanup_project(db: Session, project_id: int) -> None:
    """Delete only the precise benchmark project and its fact rows. IDs stay claimed."""
    run_ids = list(
        db.execute(
            select(MonitorRun.id).where(MonitorRun.project_id == project_id)
        )
        .scalars()
        .all()
    )
    obs_ids = list(
        db.execute(
            select(Observation.id).where(Observation.project_id == project_id)
        )
        .scalars()
        .all()
    )
    if obs_ids:
        brand_ids = list(
            db.execute(
                select(ObservationBrand.id).where(
                    ObservationBrand.observation_id.in_(obs_ids)
                )
            )
            .scalars()
            .all()
        )
        if brand_ids:
            db.execute(
                delete(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.observation_brand_id.in_(brand_ids)
                )
            )
            db.execute(
                delete(ObservationBrand).where(ObservationBrand.id.in_(brand_ids))
            )
        db.execute(
            delete(ObservationCitation).where(
                ObservationCitation.observation_id.in_(obs_ids)
            )
        )
        db.execute(
            delete(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id.in_(obs_ids)
            )
        )
        db.execute(delete(Observation).where(Observation.id.in_(obs_ids)))
    if run_ids:
        db.execute(delete(RunBrandScope).where(RunBrandScope.run_id.in_(run_ids)))
        db.execute(delete(MonitorRun).where(MonitorRun.id.in_(run_ids)))

    prompt_set_ids = list(
        db.execute(
            select(PromptSet.id).where(PromptSet.project_id == project_id)
        )
        .scalars()
        .all()
    )
    if prompt_set_ids:
        db.execute(delete(Prompt).where(Prompt.prompt_set_id.in_(prompt_set_ids)))
        db.execute(delete(PromptSet).where(PromptSet.id.in_(prompt_set_ids)))
    db.execute(delete(Brand).where(Brand.project_id == project_id))
    db.execute(delete(MonitorProject).where(MonitorProject.id == project_id))
    db.commit()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PostgreSQL Observation Query Core cold-query performance gate"
    )
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--runs-per-day", type=int, default=3)
    parser.add_argument("--prompts", type=int, default=30)
    parser.add_argument("--platforms", type=int, default=8)
    parser.add_argument("--iterations", type=int, default=50)
    parser.add_argument(
        "--competitors",
        type=int,
        default=10,
        help="number of configured competitor brands (generation interference)",
    )
    parser.add_argument(
        "--p95-ms",
        type=int,
        default=500,
        help="p95 threshold (ms) for overview, trends_year_daily, and source",
    )
    parser.add_argument(
        "--p95-ms-competitor",
        type=int,
        default=800,
        help="p95 threshold (ms) for competitor cold query",
    )
    parser.add_argument(
        "--p95-ms-sentiment",
        type=int,
        default=800,
        help="p95 threshold (ms) for sentiment cold query",
    )
    parser.add_argument(
        "--skip-cleanup",
        action="store_true",
        help="Keep benchmark project for manual EXPLAIN inspection",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    get_settings.cache_clear()
    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 — surface env/config honestly
        print(f"BLOCKED_ENV: failed to load settings: {exc}", file=sys.stderr)
        return 2

    database_url = settings.DATABASE_URL
    if not database_url:
        print("BLOCKED_ENV: DATABASE_URL is unset", file=sys.stderr)
        return 2
    try:
        _require_postgres(database_url)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2

    namespace = settings.ID_SEGMENT_NAMESPACE
    engine = create_engine(database_url, pool_pre_ping=True)
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )

    bootstrap = session_factory()
    try:
        try:
            ensure_id_segment_row(bootstrap, namespace=namespace)
            bootstrap.commit()
        except Exception as exc:  # noqa: BLE001 — unreachable PG must be BLOCKED_ENV
            bootstrap.rollback()
            print(
                "BLOCKED_ENV: PostgreSQL unreachable or not ready for benchmark "
                f"({type(exc).__name__}: {exc})",
                file=sys.stderr,
            )
            return 2
    finally:
        bootstrap.close()

    initialize_id_generator(session_factory, namespace=namespace)
    # Touch process generator so freeze_run_brand_scope can allocate scope IDs.
    _ = next_segment_ids(1)

    meta: dict | None = None
    try:
        meta = _seed_benchmark_data(
            session_factory,
            namespace=namespace,
            days=args.days,
            runs_per_day=args.runs_per_day,
            prompts=args.prompts,
            platforms=args.platforms,
            competitor_count=args.competitors,
        )
        project_id = int(meta["project_id"])
        start_at = meta["start_at"]
        end_at = meta["end_at"]

        explain_db = session_factory()
        try:
            plans = _explain_plans(explain_db, project_id)
        finally:
            explain_db.close()

        reports = [
            _measure(
                session_factory,
                name="overview",
                iterations=args.iterations,
                p95_ms=args.p95_ms,
                fn=lambda db: _run_overview(db, project_id),
            ),
            _measure(
                session_factory,
                name="trends_year_daily",
                iterations=args.iterations,
                p95_ms=args.p95_ms,
                fn=lambda db: _run_trends(db, project_id, start_at, end_at),
            ),
            _measure(
                session_factory,
                name="competitor",
                iterations=args.iterations,
                p95_ms=args.p95_ms_competitor,
                fn=lambda db: _run_competitor(db, project_id, start_at, end_at),
            ),
            _measure(
                session_factory,
                name="source",
                iterations=args.iterations,
                p95_ms=args.p95_ms,
                fn=lambda db: _run_source(db, project_id, start_at, end_at),
            ),
            _measure(
                session_factory,
                name="sentiment",
                iterations=args.iterations,
                p95_ms=args.p95_ms_sentiment,
                fn=lambda db: _run_sentiment(db, project_id, start_at, end_at),
            ),
        ]

        summary = {
            "phase": "summary",
            "project_id": project_id,
            "project_name": meta["project_name"],
            "scale": {
                "days": args.days,
                "runs_per_day": args.runs_per_day,
                "prompts": args.prompts,
                "platforms": args.platforms,
                "observations": meta["observation_count"],
                "eligible_runs": meta["eligible_run_count"],
                "ids_claimed": meta["ids_claimed"],
                "ids_consumed_from_pool": meta["ids_consumed"],
            },
            "latency": [
                {
                    "name": row.name,
                    "p50_ms": round(row.p50_ms, 3),
                    "p95_ms": round(row.p95_ms, 3),
                    "max_ms": round(row.max_ms, 3),
                    "passed": row.passed,
                }
                for row in reports
            ],
            "explain_index_hits": {
                row["name"]: row["index_hit_eligible"] for row in plans
            },
            "mean_sample_ms": {
                row.name: round(statistics.fmean(row.samples_ms), 3) for row in reports
            },
            "all_passed": all(row.passed for row in reports)
            and all(row["index_hit_eligible"] for row in plans),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)

        if not args.skip_cleanup:
            cleanup_db = session_factory()
            try:
                _cleanup_project(cleanup_db, project_id)
                print(
                    json.dumps(
                        {
                            "phase": "cleanup",
                            "project_id": project_id,
                            "deleted": True,
                            "ids_reclaimed": False,
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            finally:
                cleanup_db.close()

        return 0 if summary["all_passed"] else 1
    finally:
        shutdown_id_generator()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
