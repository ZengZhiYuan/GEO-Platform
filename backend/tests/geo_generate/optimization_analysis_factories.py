"""优化分析 P1 测试夹具：eligible Run / Observation / 品牌事实。"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_store
from app.geo_generate.models import OptimizationAnalysis, OptimizationIssue
from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    BrandSentimentPhrase,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from tests.geo_monitoring.observation_factories import ensure_fact_tables

DEFAULT_PERIOD_END = datetime(2026, 8, 8, 6, 0, 0)
DEFAULT_COMPLETED_AT = datetime(2026, 8, 5, 12, 0, 0)
OUT_OF_WINDOW_COMPLETED_AT = datetime(2026, 7, 20, 12, 0, 0)


def create_analysis(
    db: Session,
    *,
    project_id: int,
    target_brand_id: int,
    period_end: datetime,
    monitor_run_ids: list[int],
    status: str = "succeeded",
    completed_at: datetime | None = None,
    tenant_id: int = 100,
) -> OptimizationAnalysis:
    """构造 OptimizationAnalysis 批次行（未 commit，调用方 flush）。

    提炼自 test_article_api 的 issues 用例；工作台 issues 用例复用。
    """
    period_start = period_end - timedelta(days=7)
    row = OptimizationAnalysis(
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=period_start,
        period_end=period_end,
        monitor_run_ids=monitor_run_ids,
        status=status,
        started_at=period_end,
        completed_at=completed_at if completed_at is not None else period_end,
        tenant_id=tenant_id,
    )
    db.add(row)
    db.flush()
    return row


def create_issue(
    db: Session,
    *,
    analysis_id: int,
    project_id: int,
    prompt_id: int,
    platform_results: list[dict],
    tenant_id: int = 100,
) -> OptimizationIssue:
    """构造 OptimizationIssue 行（未 commit，调用方 flush）。

    提炼自 test_article_api 的 issues 用例；工作台 issues 用例复用。
    """
    row = OptimizationIssue(
        analysis_id=analysis_id,
        project_id=project_id,
        prompt_id=prompt_id,
        prompt_text=f"问题 Prompt {prompt_id}",
        prompt_type="category_recommendation",
        prompt_type_label="品类推荐",
        core_keyword_id=21,
        core_keyword="亲子游",
        contains_brand=False,
        platform_results=platform_results,
        reason_prompt={"system": "s", "user": "u"},
        optimization_reason="需要补充权威信源",
        priority="high",
        analyzed_at=now_store(),
        tenant_id=tenant_id,
    )
    db.add(row)
    db.flush()
    return row

# Observation 唯一键为 (run_id, prompt_id, platform_code)，多样本必须跨 Run cohort。


def seed_project_graph(
    db: Session,
    *,
    project_name: str = "opt-analysis",
    platform_codes: Sequence[str] = ("deepseek",),
    platform_names: Sequence[str] | None = None,
    prompts: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """装配 project / target brand / prompt_set / prompts / platforms。"""
    ensure_fact_tables(db)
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
    db.add(target)
    db.flush()

    prompt_specs = list(
        prompts
        or (
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
        )
    )
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="opt-set",
        version_no="v1",
        status="active",
        prompt_count=len(prompt_specs),
    )
    db.add(prompt_set)
    db.flush()

    prompt_rows: list[Prompt] = []
    for index, spec in enumerate(prompt_specs):
        row = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=spec["prompt_code"],
            prompt_text=spec["prompt_text"],
            contains_brand=bool(spec.get("contains_brand", False)),
            prompt_type=spec.get("prompt_type"),
            enabled=True,
            sort_order=index,
        )
        db.add(row)
        prompt_rows.append(row)
    db.flush()

    names = list(platform_names or platform_codes)
    codes = list(platform_codes)
    if len(names) != len(codes):
        raise ValueError("platform_names length must match platform_codes")
    for code, name in zip(codes, names, strict=True):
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
    db.flush()

    return {
        "project_id": project.id,
        "project": project,
        "target_brand_id": target.id,
        "prompt_set_id": prompt_set.id,
        "prompts": prompt_rows,
        "prompt_ids": [p.id for p in prompt_rows],
        "platform_codes": codes,
    }


def create_eligible_run(
    db: Session,
    *,
    project_id: int,
    prompt_set_id: int,
    platform_codes: Sequence[str],
    completed_at: datetime = DEFAULT_COMPLETED_AT,
    run_no: str = "OPT-RUN-1",
    status: str = "completed",
    analysis_status: str = "completed",
) -> MonitorRun:
    """创建版本齐全、integrity=passed 的 eligible MonitorRun，并冻结目标品牌 scope。"""
    run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set_id,
        prompt_set_version="v1",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        platform_codes=list(platform_codes),
        status=status,
        collection_status="completed",
        analysis_status=analysis_status,
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=0,
        expected_query_count=0,
        succeeded_tasks=0,
        valid_answer_count=0,
    )
    db.add(run)
    db.flush()
    brand_facts_repo.freeze_run_brand_scope(db, run)
    return run


def _target_scope_id(db: Session, run_id: int) -> int:
    from app.geo_monitoring.observation_models import RunBrandScope

    scope = db.execute(
        select(RunBrandScope).where(
            RunBrandScope.run_id == run_id,
            RunBrandScope.brand_role == "target",
        )
    ).scalar_one()
    return int(scope.id)


def add_organic_observation(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    is_mentioned: bool,
    collected_at: datetime = DEFAULT_COMPLETED_AT,
    ensure_sentiment_version: bool = False,
    raw_text: str | None = None,
    normalized_text: str | None = None,
) -> int:
    """写入单条 organic（contains_brand=False）Observation。

    默认不写 sentiment state（提及率路径不要求）；情绪兼容用例显式传 True。
    raw_text / normalized_text 为 None 时使用默认占位正文；传空字符串可模拟正文缺失。
    """
    target_scope_id = _target_scope_id(db, run_id)
    default_text = f"organic-{platform_code}-{run_id}"
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=False,
        raw_text=default_text if raw_text is None else raw_text,
        normalized_text=default_text if normalized_text is None else normalized_text,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=collected_at,
    )
    db.add(obs)
    db.flush()
    brand_row = ObservationBrand(
        id=next_segment_id(),
        observation_id=obs.id,
        run_brand_scope_id=target_scope_id,
        is_mentioned=is_mentioned,
        mention_count=1 if is_mentioned else 0,
        first_position=0 if is_mentioned else None,
        rank_no=1 if is_mentioned else None,
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(brand_row)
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
    db.flush()
    if ensure_sentiment_version:
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=brand_row.id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.flush()
    return int(obs.id)


def add_sentiment_observation(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    outcome: str,
    collected_at: datetime = DEFAULT_COMPLETED_AT,
    raw_text: str | None = None,
    normalized_text: str | None = None,
) -> int:
    """写入单条品牌导向情绪 Observation。outcome: positive/neutral/negative/mixed/not_mentioned/unavailable。"""
    target_scope_id = _target_scope_id(db, run_id)
    default_text = f"sent-{outcome}-{run_id}"
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=True,
        raw_text=default_text if raw_text is None else raw_text,
        normalized_text=default_text if normalized_text is None else normalized_text,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=collected_at,
    )
    db.add(obs)
    db.flush()

    if outcome == "unavailable":
        # sentiment 行要求 observation_brand_id NOT NULL；unavailable 仅 brand failed。
        # cohort 情绪版本由同 Run 其他平台的有效 sentiment 样本钉住。
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="failed",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.flush()
        return int(obs.id)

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
    if outcome == "not_mentioned":
        brand_row = ObservationBrand(
            id=next_segment_id(),
            observation_id=obs.id,
            run_brand_scope_id=target_scope_id,
            is_mentioned=False,
            mention_count=0,
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(brand_row)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=brand_row.id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.flush()
        return int(obs.id)

    brand_row = ObservationBrand(
        id=next_segment_id(),
        observation_id=obs.id,
        run_brand_scope_id=target_scope_id,
        is_mentioned=True,
        mention_count=1,
        first_position=0,
        rank_no=1,
        sentiment_label=outcome,
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(brand_row)
    db.flush()
    db.add(
        ObservationAnalysisState(
            id=next_segment_id(),
            observation_id=obs.id,
            observation_brand_id=brand_row.id,
            analyzer_code="sentiment",
            status="success",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.flush()
    return int(obs.id)


def create_organic_mention_cohort(
    db: Session,
    *,
    project_id: int,
    prompt_set_id: int,
    prompt_id: int,
    platform_codes: Sequence[str],
    mention_plan: dict[str, tuple[int, int]],
    base_completed_at: datetime = DEFAULT_COMPLETED_AT,
    run_no_prefix: str = "ORG",
    ensure_sentiment_version: bool = False,
) -> list[int]:
    """按平台 mention_plan[code]=(mentioned, unmentioned) 建多 Run cohort。

    每个 Run 为每个有配额的平台写 1 条 Observation；返回 run_ids。
    默认不写 sentiment state（提及率路径）；需情绪兼容时传 ensure_sentiment_version=True。
    """
    totals = {code: mentioned + unmentioned for code, (mentioned, unmentioned) in mention_plan.items()}
    max_n = max(totals.values(), default=0)
    run_ids: list[int] = []
    remaining = {
        code: {"mentioned": mentioned, "unmentioned": unmentioned}
        for code, (mentioned, unmentioned) in mention_plan.items()
    }
    for index in range(max_n):
        run = create_eligible_run(
            db,
            project_id=project_id,
            prompt_set_id=prompt_set_id,
            platform_codes=platform_codes,
            completed_at=base_completed_at + timedelta(minutes=index),
            run_no=f"{run_no_prefix}-{index + 1}",
        )
        run_ids.append(run.id)
        for code in platform_codes:
            bucket = remaining.get(code)
            if bucket is None:
                continue
            if bucket["mentioned"] > 0:
                is_mentioned = True
                bucket["mentioned"] -= 1
            elif bucket["unmentioned"] > 0:
                is_mentioned = False
                bucket["unmentioned"] -= 1
            else:
                continue
            add_organic_observation(
                db,
                project_id=project_id,
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=code,
                is_mentioned=is_mentioned,
                collected_at=run.completed_at or base_completed_at,
                ensure_sentiment_version=ensure_sentiment_version,
            )
    return run_ids


def create_sentiment_cohort(
    db: Session,
    *,
    project_id: int,
    prompt_set_id: int,
    prompt_id: int,
    platform_codes: Sequence[str],
    outcome_plan: dict[str, Sequence[str]],
    base_completed_at: datetime = DEFAULT_COMPLETED_AT,
) -> list[int]:
    """按平台 outcome_plan[code]=outcomes 建多 Run cohort；每 Run×平台一条。"""
    max_n = max((len(outcomes) for outcomes in outcome_plan.values()), default=0)
    run_ids: list[int] = []
    for index in range(max_n):
        run = create_eligible_run(
            db,
            project_id=project_id,
            prompt_set_id=prompt_set_id,
            platform_codes=platform_codes,
            completed_at=base_completed_at + timedelta(minutes=index),
            run_no=f"SENT-{index + 1}",
        )
        run_ids.append(run.id)
        for code in platform_codes:
            outcomes = outcome_plan.get(code) or ()
            if index >= len(outcomes):
                continue
            add_sentiment_observation(
                db,
                project_id=project_id,
                run_id=run.id,
                prompt_id=prompt_id,
                platform_code=code,
                outcome=outcomes[index],
                collected_at=run.completed_at or base_completed_at,
            )
    return run_ids


def add_observation_citation(
    db: Session,
    *,
    observation_id: int,
    citation_no: int,
    title: str | None,
    domain: str | None,
    normalized_domain: str | None,
    site_name: str | None,
    source_type: str | None,
    quoted_text: str | None,
    url: str | None,
) -> int:
    """写入 is_citation=true 的 ObservationCitation，供理由证据测试使用。"""
    row = ObservationCitation(
        id=next_segment_id(),
        observation_id=observation_id,
        citation_no=citation_no,
        title=title,
        domain=domain,
        normalized_domain=normalized_domain,
        site_name=site_name,
        source_type=source_type,
        quoted_text=quoted_text,
        url=url,
        is_citation=True,
    )
    db.add(row)
    db.flush()
    return int(row.id)


def add_sentiment_phrase(
    db: Session,
    *,
    observation_brand_id: int,
    sentiment: str,
    raw_phrase: str,
    evidence_text: str,
    confidence: Decimal | None = Decimal("1.0000"),
    model_provider: str | None = None,
) -> int:
    """写入目标 ObservationBrand 的 BrandSentimentPhrase（支持 Provider 无置信度事实）。"""
    phrase = raw_phrase.strip()
    row = BrandSentimentPhrase(
        id=next_segment_id(),
        observation_brand_id=observation_brand_id,
        sentiment=sentiment,
        raw_phrase=phrase,
        normalized_phrase=phrase,
        evidence_text=evidence_text,
        confidence=confidence,
        extraction_model_provider=model_provider,
    )
    db.add(row)
    db.flush()
    return int(row.id)


def add_mentioned_competitor_fact(
    db: Session,
    *,
    run_id: int,
    observation_id: int,
    display_name: str,
    mention_count: int,
    rank_no: int | None,
) -> None:
    """为 Observation 补充一条已提及的其他品牌事实（provider_only scope）。"""
    run = db.get(MonitorRun, run_id)
    if run is None:
        raise ValueError(f"MonitorRun not found: {run_id}")
    scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
        db,
        run,
        display_name=display_name,
    )
    existing = db.execute(
        select(ObservationBrand).where(
            ObservationBrand.observation_id == observation_id,
            ObservationBrand.run_brand_scope_id == scope.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.is_mentioned = True
        existing.mention_count = mention_count
        existing.rank_no = rank_no
        existing.first_position = 0 if mention_count > 0 else None
        db.flush()
        return
    db.add(
        ObservationBrand(
            id=next_segment_id(),
            observation_id=observation_id,
            run_brand_scope_id=scope.id,
            is_mentioned=True,
            mention_count=mention_count,
            first_position=0 if mention_count > 0 else None,
            rank_no=rank_no,
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.flush()
