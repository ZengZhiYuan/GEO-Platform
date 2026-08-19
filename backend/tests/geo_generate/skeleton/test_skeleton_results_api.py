"""Multi-dimension skeleton run and result query API contracts."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import event

from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton import query as skeleton_query
from app.geo_monitoring.models import MonitorProject


NOW = datetime(2026, 8, 18, 12, 0, 0)


def _create_project(db, *, name: str, tenant_id: int = 100) -> MonitorProject:
    project = MonitorProject(project_name=name, status="active", tenant_id=tenant_id)
    db.add(project)
    db.flush()
    return project


def _create_run(db, project: MonitorProject) -> SkeletonAnalysisRun:
    run = SkeletonAnalysisRun(
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="running",
        window_start=NOW - timedelta(days=30),
        window_end=NOW,
        top_n=30,
        params={"select_k": 20},
        source_count=2,
        url_total=3,
        url_classified=3,
        combo_total=3,
    )
    db.add(run)
    db.flush()
    return run


def _task_row(run, *, dimension: str, status: str = "pending") -> dict:
    identities = {
        "source_type": ("a.example", "form_howto", "How-to"),
        "source_champion": ("a.example", None, None),
        "global_champion": (None, None, None),
    }
    domain, type_code, type_name = identities[dimension]
    urls = [
        {
            "url": f"https://{domain or 'global.example'}/article",
            "normalized_url": f"https://{domain or 'global.example'}/article",
            "citation_count": 7,
        }
    ]
    if dimension == "source_champion":
        urls = [
            {
                "url": "https://a.example/original",
                "normalized_url": "https://a.example/original",
                "citation_count": 8,
                "rank": 1,
                "source_score": "90.000",
            },
            {
                "url": "https://a.example/fallback",
                "normalized_url": "https://a.example/fallback",
                "citation_count": 7,
                "rank": 2,
                "source_score": "87.000",
            },
        ]
    return {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "analysis_dimension": dimension,
        "normalized_domain": domain,
        "site_name": domain,
        "article_type_code": type_code,
        "article_type_name": type_name,
        "status": status,
        "started_at": NOW if status != "pending" else None,
        "completed_at": NOW + timedelta(minutes=1) if status == "succeeded" else None,
        "input_snapshot": {
            "analysis_dimension": dimension,
            "urls": urls,
            "candidates": urls,
            "selection": {"original_champion": "https://a.example/original"},
        },
    }


def _seed_query_graph(db):
    project = _create_project(db, name="skeleton-results")
    run = _create_run(db, project)
    pending, champion, missing = tasks_repo.insert_combo_tasks(
        db,
        [
            _task_row(run, dimension="source_type"),
            _task_row(run, dimension="source_champion", status="succeeded"),
            _task_row(run, dimension="global_champion", status="succeeded"),
        ],
    )
    (guide,) = skeleton_repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": champion.id,
                "tenant_id": run.tenant_id,
                "status": "succeeded",
                "url_count": 1,
                "citation_count": 7,
                "fetch_total": 2,
                "fetch_succeeded": 1,
                "fetch_method_counts": {"trafilatura": 1},
                "llm_input_url_ids": [11],
                "selection_summary": {
                    "original_champion": "https://a.example/original",
                    "selected_article": "https://a.example/fallback",
                    "selection_reason": "near_top_fallback",
                    "attempts": [
                        {
                            "url": "https://a.example/original",
                            "ok": False,
                            "method": None,
                            "error": "http_error",
                        },
                        {
                            "url": "https://a.example/fallback",
                            "ok": True,
                            "method": "trafilatura",
                            "error": None,
                        },
                    ],
                },
                "guide_json": {"schema_version": 2, "title_pattern": "Pattern", "sections": []},
                "guide_markdown": "# Full guide\n\nLong body",
                "model_name": "fake-model",
                "prompt_version": 4,
            }
        ],
    )
    db.commit()
    return project, run, pending, champion, missing, guide


def _runs_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/skeleton-analysis-runs"


def _results_url(project_id: int, run_id: int) -> str:
    return f"{_runs_url(project_id)}/{run_id}/results"


def test_run_list_and_detail_aggregate_dimensions(client, db):
    project, run, *_ = _seed_query_graph(db)

    listed = client.get(_runs_url(project.id)).json()["data"]
    assert listed["total"] == 1
    assert listed["items"][0]["dimension_counts"] == {
        "source_type": 1,
        "cross_source_type": 0,
        "source_champion": 1,
        "global_champion": 1,
    }

    detail = client.get(f"{_runs_url(project.id)}/{run.id}").json()["data"]
    assert detail["dimension_status"]["source_type"]["pending"] == 1
    assert detail["dimension_status"]["source_champion"]["succeeded"] == 1
    assert detail["dimension_status"]["global_champion"]["failed"] == 1
    assert detail["dimension_status"]["cross_source_type"] == {
        "pending": 0,
        "running": 0,
        "failed": 0,
        "skipped": 0,
        "succeeded": 0,
    }


def test_list_runs_uses_constant_query_count(db):
    project = _create_project(db, name="skeleton-results-query-count")
    _create_run(db, project)
    _create_run(db, project)
    db.commit()
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(db.bind, "before_cursor_execute", _capture)
    try:
        rows, total = skeleton_query.list_runs(
            db, project_id=project.id, status=None, page=1, page_size=20
        )
    finally:
        event.remove(db.bind, "before_cursor_execute", _capture)

    assert total == 2
    assert len(rows) == 2
    assert len(statements) <= 4


def test_result_list_filters_and_excludes_large_fields(client, db):
    project, run, _pending, champion, *_ = _seed_query_graph(db)

    response = client.get(
        _results_url(project.id, run.id),
        params={"analysis_dimension": "source_champion", "status": "succeeded"},
    )
    data = response.json()["data"]
    assert data["total"] == 1
    item = data["items"][0]
    assert item["task_id"] == champion.id
    assert item["fallback_used"] is True
    assert item["has_guide_json"] is True
    assert item["has_guide_markdown"] is True
    assert "guide_markdown" not in item
    assert "input_snapshot" not in item


def test_result_list_rejects_unknown_dimension_and_status(client, db):
    project, run, *_ = _seed_query_graph(db)

    bad_dimension = client.get(
        _results_url(project.id, run.id),
        params={"analysis_dimension": "typo"},
    )
    bad_status = client.get(
        _results_url(project.id, run.id),
        params={"status": "done"},
    )

    assert bad_dimension.json()["code"] == 422
    assert bad_status.json()["code"] == 422


def test_result_detail_returns_guide_and_selection(client, db):
    project, run, _pending, champion, *_ = _seed_query_graph(db)

    data = client.get(
        f"{_results_url(project.id, run.id)}/{champion.id}"
    ).json()["data"]
    assert data["status"] == "succeeded"
    assert data["selection_summary"]["selection_reason"] == "near_top_fallback"
    assert data["fetch_total"] == 2
    assert data["fetch_method_counts"] == {"trafilatura": 1}
    assert data["started_at"] is not None
    assert data["completed_at"] is not None
    assert data["candidates"][0]["fetch_status"] == "skipped"
    assert data["candidates"][0]["fetch_error"] == "http_error"
    assert data["llm_input_url_ids"] == [11]
    assert data["guide_json"]["schema_version"] == 2
    assert data["guide_markdown"].startswith("# Full guide")


def test_succeeded_task_with_deleted_guide_reports_integrity_failure(client, db):
    project, run, _pending, champion, _missing, guide = _seed_query_graph(db)
    guide.is_deleted = True
    db.commit()

    data = client.get(
        f"{_results_url(project.id, run.id)}/{champion.id}"
    ).json()["data"]
    assert data["status"] == "failed"
    assert data["error_summary"] == {
        "message": "guide_missing",
        "stage": "integrity",
    }
    assert data["guide_json"] is None
    assert data["guide_markdown"] is None


def test_result_queries_reject_cross_project_and_cross_tenant(
    auth_enabled_client, tenant_b_client, db
):
    project, run, pending, *_ = _seed_query_graph(db)
    other = _create_project(db, name="skeleton-results-other")
    db.commit()

    cross_project = auth_enabled_client.get(
        f"{_results_url(other.id, run.id)}/{pending.id}",
        headers={"Authorization": "Bearer tenant-a-token"},
    ).json()
    assert cross_project["code"] == 40400

    cross_tenant = tenant_b_client.get(
        f"{_results_url(project.id, run.id)}/{pending.id}"
    ).json()
    assert cross_tenant["code"] == 40400
