"""只读审计：active 项目近 30 天 daily-latest selected Runs 的指标族事实覆盖率。

用法（仓库根目录，使用 backend/.venv）::

    backend\\.venv\\Scripts\\python.exe backend\\scripts\\audit_period_fact_coverage.py
    backend\\.venv\\Scripts\\python.exe backend\\scripts\\audit_period_fact_coverage.py --json

默认只读：不触发分析、不修改数据库、不调用 Provider / LLM。
``--help`` 不加载应用配置（避免 Nacos fail-fast）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

CoverageBucket = Literal[
    "complete",
    "raw_fallback_capable",
    "needs_backfill",
    "unrecoverable",
]

METRIC_FAMILIES: tuple[str, ...] = (
    "dashboard_kpi",
    "competitor_rank",
    "source_stat",
    "provider_brand_ranking",
    "comprehensive_rank",
)

_BUCKETS: tuple[CoverageBucket, ...] = (
    "complete",
    "raw_fallback_capable",
    "needs_backfill",
    "unrecoverable",
)


def _ensure_backend_path() -> None:
    backend_root = str(Path(__file__).resolve().parents[1])
    if backend_root not in sys.path:
        sys.path.insert(0, backend_root)


def _empty_family_report() -> dict[str, Any]:
    return {bucket: {"count": 0, "run_ids": []} for bucket in _BUCKETS}


def list_active_projects(db: Any) -> list[Any]:
    from sqlalchemy import select

    from app.geo_monitoring.models import MonitorProject

    return list(
        db.execute(
            select(MonitorProject)
            .where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
                MonitorProject.tenant_id.is_not(None),
            )
            .order_by(MonitorProject.id.asc())
        ).scalars()
    )


def _allowed_brand_ids(db: Any, project_id: int) -> frozenset[int]:
    from sqlalchemy import select

    from app.geo_monitoring.models import Brand

    rows = db.execute(
        select(Brand.id).where(
            Brand.project_id == project_id,
            Brand.brand_type.in_(("target", "competitor")),
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).all()
    return frozenset(int(row[0]) for row in rows)


def _target_brand_id(db: Any, project_id: int) -> int | None:
    from sqlalchemy import select

    from app.geo_monitoring.models import Brand

    value = db.execute(
        select(Brand.id)
        .where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
        .order_by(Brand.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    return int(value) if value is not None else None


def _run_collection_source(db: Any, run_id: int) -> str | None:
    from sqlalchemy import select

    from app.geo_monitoring.models import MonitorRun

    return db.execute(
        select(MonitorRun.collection_source).where(MonitorRun.id == run_id)
    ).scalar_one_or_none()


def _answers_for_run(db: Any, run_id: int) -> list[Any]:
    from sqlalchemy import select

    from app.geo_monitoring.models import Answer, QueryTask

    return list(
        db.execute(
            select(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.is_deleted.is_(False),
                Answer.is_deleted.is_(False),
            )
            .order_by(Answer.id.asc())
        )
        .scalars()
        .all()
    )


def _answer_ids_with_provider_rankings(
    db: Any, answer_ids: Collection[int]
) -> set[int]:
    from sqlalchemy import select

    from app.geo_monitoring.models import AnswerProviderBrandRanking

    resolved = tuple(int(value) for value in answer_ids)
    if not resolved:
        return set()
    rows = db.execute(
        select(AnswerProviderBrandRanking.answer_id)
        .where(
            AnswerProviderBrandRanking.answer_id.in_(resolved),
            AnswerProviderBrandRanking.is_deleted.is_(False),
        )
        .distinct()
    ).all()
    return {int(answer_id) for (answer_id,) in rows}


def _has_overall_comprehensive_rank(
    db: Any, *, project_id: int, run_id: int, brand_id: int | None
) -> bool:
    from sqlalchemy import select

    from app.geo_monitoring.services.analysis import MetricSnapshot

    if brand_id is None:
        return False
    value = db.execute(
        select(MetricSnapshot.id)
        .where(
            MetricSnapshot.project_id == project_id,
            MetricSnapshot.run_id == run_id,
            MetricSnapshot.brand_id == brand_id,
            MetricSnapshot.metric_code == "brand_comprehensive_rank",
            MetricSnapshot.platform_code.is_(None),
            MetricSnapshot.prompt_id.is_(None),
            MetricSnapshot.is_deleted.is_(False),
        )
        .limit(1)
    ).scalar_one_or_none()
    return value is not None


def _classify_dashboard_kpi(db: Any, run_id: int) -> CoverageBucket:
    from app.geo_monitoring.services.dashboard import (
        _load_platform_analyses_for_runs,
        _platform_analysis_kpi_facts_complete,
        _run_ids_with_answers,
    )

    rows = _load_platform_analyses_for_runs(db, run_ids=[run_id], platform_codes=None)
    if _platform_analysis_kpi_facts_complete([run_id], rows):
        return "complete"
    if run_id in _run_ids_with_answers(db, run_ids=[run_id]):
        return "raw_fallback_capable"
    return "unrecoverable"


def _classify_competitor_rank(
    db: Any, run_id: int, *, allowed_brand_ids: frozenset[int]
) -> CoverageBucket:
    from app.geo_monitoring.services.competitor_analysis import (
        _brand_rank_facts_complete,
    )
    from app.geo_monitoring.services.dashboard import (
        _load_platform_analyses_for_runs,
        _run_ids_with_answers,
    )

    rows = _load_platform_analyses_for_runs(db, run_ids=[run_id], platform_codes=None)
    if _brand_rank_facts_complete(
        [run_id], rows, allowed_brand_ids=allowed_brand_ids
    ):
        return "complete"
    if run_id in _run_ids_with_answers(db, run_ids=[run_id]):
        return "raw_fallback_capable"
    return "unrecoverable"


def _classify_source_stat(db: Any, run_id: int) -> CoverageBucket:
    from app.geo_monitoring.services.dashboard import _run_ids_with_answers
    from app.geo_monitoring.services.source_analysis import (
        _run_ids_with_citation_facts,
        _source_stat_family_complete,
    )

    if _source_stat_family_complete(db, run_ids=[run_id]):
        return "complete"
    if run_id in _run_ids_with_citation_facts(db, run_ids=[run_id]):
        return "raw_fallback_capable"
    if run_id in _run_ids_with_answers(db, run_ids=[run_id]):
        return "needs_backfill"
    return "unrecoverable"


def _classify_provider_brand_ranking(db: Any, run_id: int) -> CoverageBucket:
    from app.geo_monitoring.services.provider_brand_backfill import (
        _extract_ranking_data,
    )

    if _run_collection_source(db, run_id) != "molizhishu":
        return "complete"
    answers = _answers_for_run(db, run_id)
    if not answers:
        return "complete"
    ranked = _answer_ids_with_provider_rankings(db, [answer.id for answer in answers])
    missing = [answer for answer in answers if answer.id not in ranked]
    if not missing:
        return "complete"
    recoverable = any(_extract_ranking_data(answer) is not None for answer in missing)
    if recoverable:
        return "needs_backfill"
    return "complete"


def _classify_comprehensive_rank(
    db: Any, *, project_id: int, run_id: int, target_brand_id: int | None
) -> CoverageBucket:
    from app.geo_monitoring.services.provider_brand_backfill import (
        _extract_ranking_data,
    )

    if _run_collection_source(db, run_id) != "molizhishu":
        return "complete"
    if _has_overall_comprehensive_rank(
        db, project_id=project_id, run_id=run_id, brand_id=target_brand_id
    ):
        return "complete"
    answers = _answers_for_run(db, run_id)
    if not answers:
        return "complete"
    ranked = _answer_ids_with_provider_rankings(db, [answer.id for answer in answers])
    if ranked:
        return "needs_backfill"
    recoverable = any(_extract_ranking_data(answer) is not None for answer in answers)
    if recoverable:
        return "needs_backfill"
    return "complete"


def classify_run_family(
    db: Any,
    *,
    family: str,
    run_id: int,
    project_id: int,
    allowed_brand_ids: frozenset[int],
    target_brand_id: int | None = None,
) -> CoverageBucket:
    if family == "dashboard_kpi":
        return _classify_dashboard_kpi(db, run_id)
    if family == "competitor_rank":
        return _classify_competitor_rank(
            db, run_id, allowed_brand_ids=allowed_brand_ids
        )
    if family == "source_stat":
        return _classify_source_stat(db, run_id)
    if family == "provider_brand_ranking":
        return _classify_provider_brand_ranking(db, run_id)
    if family == "comprehensive_rank":
        brand_id = (
            target_brand_id
            if target_brand_id is not None
            else _target_brand_id(db, project_id)
        )
        return _classify_comprehensive_rank(
            db, project_id=project_id, run_id=run_id, target_brand_id=brand_id
        )
    raise ValueError(f"unknown metric family: {family}")


def audit_project(
    db: Any,
    project: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    from app.core.timezone import now_store
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
    from app.geo_monitoring.services.analytics_cache import standard_window_bounds

    clock = now if now is not None else now_store()
    start_at, end_at = standard_window_bounds(project.timezone, 30, now=clock)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start_at,
        end_at=end_at,
    )
    allowed = _allowed_brand_ids(db, project.id)
    target_id = _target_brand_id(db, project.id)
    families: dict[str, dict[str, Any]] = {
        family: _empty_family_report() for family in METRIC_FAMILIES
    }
    for run_id in scope.run_ids:
        for family in METRIC_FAMILIES:
            bucket = classify_run_family(
                db,
                family=family,
                run_id=int(run_id),
                project_id=project.id,
                allowed_brand_ids=allowed,
                target_brand_id=target_id,
            )
            entry = families[family][bucket]
            entry["run_ids"].append(int(run_id))
            entry["count"] = len(entry["run_ids"])
    return {
        "project_id": project.id,
        "tenant_id": project.tenant_id,
        "timezone": project.timezone,
        "window_days": 30,
        "start_at": start_at.replace(tzinfo=None).isoformat(sep="T", timespec="seconds"),
        "end_at": end_at.replace(tzinfo=None).isoformat(sep="T", timespec="seconds"),
        "selected_run_ids": list(scope.run_ids),
        "selected_run_count": len(scope.run_ids),
        "anchor_run_id": scope.anchor_run_id,
        "families": families,
    }


def audit_period_fact_coverage(
    db: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    projects = list_active_projects(db)
    project_reports = [audit_project(db, project, now=now) for project in projects]
    totals: dict[str, dict[str, int]] = {
        family: {bucket: 0 for bucket in _BUCKETS} for family in METRIC_FAMILIES
    }
    for report in project_reports:
        for family in METRIC_FAMILIES:
            for bucket in _BUCKETS:
                totals[family][bucket] += report["families"][family][bucket]["count"]
    return {
        "read_only": True,
        "window_days": 30,
        "project_count": len(project_reports),
        "totals": totals,
        "projects": project_reports,
    }


def _print_human(report: dict[str, Any]) -> None:
    print(
        f"period fact coverage audit (read-only), "
        f"projects={report['project_count']}, window_days={report['window_days']}"
    )
    for family in METRIC_FAMILIES:
        parts = [
            f"{bucket}={report['totals'][family][bucket]}" for bucket in _BUCKETS
        ]
        print(f"  {family}: " + ", ".join(parts))
    for project in report["projects"]:
        print(
            f"project_id={project['project_id']} tenant_id={project['tenant_id']} "
            f"selected_runs={project['selected_run_count']}"
        )
        for family in METRIC_FAMILIES:
            fam = project["families"][family]
            nonempty = [
                f"{bucket}={fam[bucket]['count']}:{fam[bucket]['run_ids']}"
                for bucket in _BUCKETS
                if fam[bucket]["count"]
            ]
            if nonempty:
                print(f"  {family}: " + "; ".join(nonempty))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only audit of period fact coverage for active projects "
            "(last 30 days daily-latest selected runs). "
            "Never triggers analysis, mutates DB, or calls Provider/LLM."
        )
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出完整审计结果",
    )
    args = parser.parse_args()

    _ensure_backend_path()
    from app.core.database import SessionLocal

    with SessionLocal() as db:
        report = audit_period_fact_coverage(db)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
