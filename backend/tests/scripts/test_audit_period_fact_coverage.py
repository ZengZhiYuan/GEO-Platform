"""Task 10：只读历史覆盖率审计脚本测试。"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from app.core.timezone import now_store
from app.geo_monitoring.analysis.scopes import CALCULATION_VERSION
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
from app.geo_monitoring.services.analysis import PlatformAnalysis, SourceStat
from audit_period_fact_coverage import (
    METRIC_FAMILIES,
    audit_period_fact_coverage,
    classify_run_family,
)


def _ensure_platform(db, platform_code: str = "qwen") -> None:
    existing = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == platform_code)
    ).scalar_one_or_none()
    if existing is not None:
        return
    db.add(
        AIPlatform(
            platform_code=platform_code,
            platform_name=platform_code,
            model_name=f"{platform_code}-model",
            enabled=True,
        )
    )
    db.flush()


def _seed_project(
    db,
    *,
    name: str,
    tenant_id: int,
    status: str = "active",
) -> tuple[MonitorProject, PromptSet, Brand, Brand]:
    project = MonitorProject(
        project_name=name,
        status=status,
        timezone="Asia/Shanghai",
        tenant_id=tenant_id,
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name=f"{name}-target",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name=f"{name}-comp",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    return project, prompt_set, target, competitor


def _add_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    run_no: str,
    completed_at: datetime,
    collection_source: str = "official",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source=collection_source,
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
        tenant_id=project.tenant_id,
    )
    db.add(run)
    db.flush()
    return run


def _zero_rate_metric() -> dict:
    return {"numerator": 0, "denominator": 1, "rate": "0.0000"}


def _complete_kpi_metrics(*, brand_id: int, brand_name: str) -> dict:
    zero_rank = {
        "rank_value_sum": "0",
        "observation_count": 0,
        "denominator": 1,
        "coverage_rate": None,
        "score": None,
        "decay_factor": "0.85",
    }
    # 与真实写入（nodes.py）一致：summary_json["metrics"] 顶层携带 Task 8 契约字段
    # metric_scope=organic_brand + calculation_version=CALCULATION_VERSION，且合法零排名视为完整。
    return {
        "metric_scope": "organic_brand",
        "calculation_version": CALCULATION_VERSION,
        "brand_visibility": _zero_rate_metric(),
        "brand_top1_mention_rate": _zero_rate_metric(),
        "brand_top3_mention_rate": _zero_rate_metric(),
        "brand_top10_mention_rate": _zero_rate_metric(),
        "brand_metrics": [
            {
                "brand_id": brand_id,
                "brand_name": brand_name,
                "rank_competitiveness": zero_rank,
            }
        ],
    }


def _add_platform_analysis(
    db,
    *,
    run: MonitorRun,
    metrics: dict | None,
    status: str = "completed",
) -> PlatformAnalysis:
    row = PlatformAnalysis(
        run_id=run.id,
        platform_code="qwen",
        valid_answer_count=1,
        status=status,
        summary_json={"metrics": metrics} if metrics is not None else None,
        tenant_id=run.tenant_id,
    )
    db.add(row)
    db.flush()
    return row


def _add_answer(
    db,
    *,
    run: MonitorRun,
    prompt_set: PromptSet,
    with_citation: bool = False,
) -> Answer:
    _ensure_platform(db)
    prompt = db.execute(
        select(Prompt).where(Prompt.prompt_set_id == prompt_set.id).limit(1)
    ).scalar_one_or_none()
    if prompt is None:
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="推荐哪个品牌？",
            prompt_type="brand_recommendation",
        )
        db.add(prompt)
        db.flush()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key=f"audit-{run.id}-qwen",
        status="success",
        completed_at=run.completed_at,
        finished_at=run.completed_at,
        tenant_id=run.tenant_id,
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=prompt.id,
        raw_text="无品牌提及。",
        normalized_text="无品牌提及。",
        collected_at=run.completed_at or now_store(),
        tenant_id=run.tenant_id,
    )
    db.add(answer)
    db.flush()
    if with_citation:
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=1,
                title="t",
                url="https://example.com/a",
                domain="example.com",
                source_type="official",
                is_citation=True,
                tenant_id=run.tenant_id,
            )
        )
        db.flush()
    return answer


def test_audit_isolates_tenant_and_project(db):
    """租户 A 的 selected Runs 不得混入租户 B；inactive 项目跳过。"""
    frozen_now = datetime(2026, 7, 20, 12, 0, 0)
    project_a, set_a, target_a, _ = _seed_project(db, name="A", tenant_id=101)
    project_b, set_b, target_b, _ = _seed_project(db, name="B", tenant_id=202)
    inactive, set_i, target_i, _ = _seed_project(
        db, name="Inactive", tenant_id=101, status="disabled"
    )

    run_a = _add_run(
        db,
        project=project_a,
        prompt_set=set_a,
        run_no="A-1",
        completed_at=datetime(2026, 7, 18, 10, 0, 0),
    )
    run_b = _add_run(
        db,
        project=project_b,
        prompt_set=set_b,
        run_no="B-1",
        completed_at=datetime(2026, 7, 18, 11, 0, 0),
    )
    run_i = _add_run(
        db,
        project=inactive,
        prompt_set=set_i,
        run_no="I-1",
        completed_at=datetime(2026, 7, 18, 12, 0, 0),
    )
    for run, target in ((run_a, target_a), (run_b, target_b), (run_i, target_i)):
        _add_platform_analysis(
            db,
            run=run,
            metrics=_complete_kpi_metrics(
                brand_id=target.id, brand_name=target.brand_name
            ),
        )

    db.commit()

    report = audit_period_fact_coverage(db, now=frozen_now)
    project_ids = {item["project_id"] for item in report["projects"]}
    assert project_a.id in project_ids
    assert project_b.id in project_ids
    assert inactive.id not in project_ids

    by_project = {item["project_id"]: item for item in report["projects"]}
    a_run_ids = set(by_project[project_a.id]["selected_run_ids"])
    b_run_ids = set(by_project[project_b.id]["selected_run_ids"])
    assert run_a.id in a_run_ids
    assert run_b.id not in a_run_ids
    assert run_b.id in b_run_ids
    assert run_a.id not in b_run_ids
    assert run_i.id not in a_run_ids
    assert run_i.id not in b_run_ids


def test_legal_zero_results_are_complete_not_missing(db):
    """零提及 / 零引用 / 零排名是合法完整，不得计入缺口。"""
    frozen_now = datetime(2026, 7, 20, 12, 0, 0)
    project, prompt_set, target, competitor = _seed_project(
        db, name="Zero", tenant_id=1
    )
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="Z-1",
        completed_at=datetime(2026, 7, 19, 9, 0, 0),
    )
    metrics = _complete_kpi_metrics(brand_id=target.id, brand_name=target.brand_name)
    metrics["brand_metrics"].append(
        {
            "brand_id": competitor.id,
            "brand_name": competitor.brand_name,
            "rank_competitiveness": {
                "rank_value_sum": "0",
                "observation_count": 0,
                "denominator": 1,
                "coverage_rate": None,
                "score": None,
                "decay_factor": "0.85",
            },
        }
    )
    _add_platform_analysis(db, run=run, metrics=metrics)
    # 无正文引用、无 SourceStat → 合法零引用
    _add_answer(db, run=run, prompt_set=prompt_set, with_citation=False)
    db.commit()

    report = audit_period_fact_coverage(db, now=frozen_now)
    project_report = next(
        item for item in report["projects"] if item["project_id"] == project.id
    )
    for family in ("dashboard_kpi", "competitor_rank", "source_stat"):
        family_report = project_report["families"][family]
        assert run.id in family_report["complete"]["run_ids"]
        assert family_report["raw_fallback_capable"]["count"] == 0
        assert family_report["needs_backfill"]["count"] == 0
        assert family_report["unrecoverable"]["count"] == 0


def test_incomplete_with_answers_is_raw_fallback_capable(db):
    project, prompt_set, target, _ = _seed_project(db, name="Fallback", tenant_id=3)
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="F-1",
        completed_at=datetime(2026, 7, 19, 10, 0, 0),
    )
    # 旧格式：缺必需 KPI key
    _add_platform_analysis(
        db,
        run=run,
        metrics={"brand_visibility": _zero_rate_metric()},
    )
    _add_answer(db, run=run, prompt_set=prompt_set)
    db.commit()

    bucket = classify_run_family(
        db,
        family="dashboard_kpi",
        run_id=run.id,
        project_id=project.id,
        allowed_brand_ids=frozenset({target.id}),
    )
    assert bucket == "raw_fallback_capable"


def test_incomplete_without_raw_is_unrecoverable(db):
    project, prompt_set, target, _ = _seed_project(db, name="Gone", tenant_id=4)
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="G-1",
        completed_at=datetime(2026, 7, 19, 11, 0, 0),
    )
    _add_platform_analysis(db, run=run, metrics=None)
    db.commit()

    bucket = classify_run_family(
        db,
        family="dashboard_kpi",
        run_id=run.id,
        project_id=project.id,
        allowed_brand_ids=frozenset({target.id}),
    )
    assert bucket == "unrecoverable"


def test_metric_families_cover_expected_set():
    assert set(METRIC_FAMILIES) == {
        "dashboard_kpi",
        "competitor_rank",
        "source_stat",
        "provider_brand_ranking",
        "comprehensive_rank",
    }


def test_source_stat_with_citations_but_empty_name_needs_reanalyze_path(db):
    """有引用但 SourceStat.source_name 为空 → 不完整；有 Citation 则可原始回退。"""
    project, prompt_set, target, _ = _seed_project(db, name="Src", tenant_id=5)
    run = _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        run_no="S-1",
        completed_at=datetime(2026, 7, 19, 8, 0, 0),
    )
    _add_answer(db, run=run, prompt_set=prompt_set, with_citation=True)
    db.add(
        SourceStat(
            run_id=run.id,
            platform_code="qwen",
            domain="example.com",
            source_name="",
            citation_count=1,
            tenant_id=project.tenant_id,
        )
    )
    db.flush()

    bucket = classify_run_family(
        db,
        family="source_stat",
        run_id=run.id,
        project_id=project.id,
        allowed_brand_ids=frozenset({target.id}),
    )
    assert bucket == "raw_fallback_capable"
