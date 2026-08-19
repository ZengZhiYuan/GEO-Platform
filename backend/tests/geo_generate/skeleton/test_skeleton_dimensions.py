"""四维 combo 清单的纯函数测试。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton.dimensions import build_dimension_task_rows
from app.geo_generate.services.skeleton.manifest import ensure_dimension_combo_manifest
from tests.geo_generate.skeleton.conftest import _seed_run


def _row(domain: str, suffix: str, *, citations: int, type_code: str | None, score: str) -> SimpleNamespace:
    return SimpleNamespace(
        is_deleted=False,
        normalized_domain=domain,
        site_name=f"站点-{domain}",
        url=f"https://{domain}/{suffix}",
        normalized_url=f"https://{domain}/{suffix}",
        title=f"标题-{domain}-{suffix}",
        citation_count=citations,
        prompt_coverage_count=2,
        run_coverage_count=2,
        ai_platform_counts={"deepseek": citations},
        quoted_texts=[],
        article_type_code=type_code,
        source_score=Decimal(score),
        source_score_breakdown={"version": "citation_score_v1"},
    )


def test_builds_four_dimensions_and_keeps_failed_url_for_champion() -> None:
    rows = [
        _row("a.example", "a", citations=10, type_code="form_howto", score="80"),
        _row("a.example", "failed", citations=9, type_code=None, score="70"),
        _row("b.example", "b", citations=8, type_code="form_howto", score="75"),
    ]
    snapshots = {
        domain: {
            "source_metrics": {
                "citation_count": 19 if domain == "a.example" else 8,
                "prompt_coverage_count": 3,
                "platform_coverage_count": 1,
                "run_coverage_count": 2,
            }
        }
        for domain in ("a.example", "b.example")
    }

    tasks = build_dimension_task_rows(
        run_id=1,
        tenant_id=9,
        params={
            "select_k": 2,
            "project_prompt_coverage_count": 4,
            "project_platform_coverage_count": 2,
            "project_run_coverage_count": 3,
        },
        classification_rows=rows,
        classification_snapshots=snapshots,
        now=datetime(2026, 8, 18, 12, 0, 0),
    )

    dimensions = [row["analysis_dimension"] for row in tasks]
    assert dimensions.count("source_type") == 2
    assert dimensions.count("cross_source_type") == 1
    assert dimensions.count("source_champion") == 2
    assert dimensions.count("global_champion") == 1

    source_champion = next(
        row for row in tasks
        if row["analysis_dimension"] == "source_champion"
        and row["normalized_domain"] == "a.example"
    )
    assert any(item["url"].endswith("/failed") for item in source_champion["input_snapshot"]["candidates"])
    global_champion = next(row for row in tasks if row["analysis_dimension"] == "global_champion")
    assert len(global_champion["input_snapshot"]["candidates"]) == 2


def test_completed_manifest_fast_path_does_not_rebuild_candidates(
    db, session_factory, monkeypatch
) -> None:
    run = _seed_run(
        db,
        status="running",
        combo_total=1,
        params={"dimension_manifest_version": "skeleton_dimensions_v1"},
    )
    (task,) = tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": run.tenant_id,
                "kind": "combo",
                "analysis_dimension": "source_champion",
                "normalized_domain": "a.example",
                "article_type_code": None,
                "input_snapshot": {"analysis_dimension": "source_champion"},
                "status": "pending",
                "next_dispatch_at": datetime(2026, 8, 18, 12, 0, 0),
            }
        ],
    )
    db.commit()

    def _unexpected_rebuild(**_kwargs):
        raise AssertionError("completed manifest must not be rebuilt")

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.manifest.build_dimension_task_rows",
        _unexpected_rebuild,
    )

    ids = ensure_dimension_combo_manifest(
        session_factory, run.id, now=datetime(2026, 8, 18, 12, 1, 0)
    )

    assert ids == [task.id]
