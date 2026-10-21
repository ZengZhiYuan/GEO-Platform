"""骨架分析仓储：run 抢占与抓取结果持久化。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.timezone import now_store
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
    SkeletonUrlContent,
)
from app.geo_generate.repositories import skeleton as repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from tests.geo_generate.skeleton.conftest import (
    NOW,
    WINDOW_END,
    WINDOW_START,
    _classification_row_by_hash,
    _classification_task_row,
    _seed_run,
    pending_skeleton_run,
)


@pytest.fixture
def classified_rows(db, pending_skeleton_run):
    rows = repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": pending_skeleton_run.id,
                "project_id": 1,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "url": "https://example.com/a",
                "normalized_url": "https://example.com/a",
                "url_hash": "a" * 64,
                "citation_count": 1,
                "article_type_code": "form_howto",
            },
            {
                "run_id": pending_skeleton_run.id,
                "project_id": 1,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "url": "https://example.com/b",
                "normalized_url": "https://example.com/b",
                "url_hash": "b" * 64,
                "citation_count": 2,
                "article_type_code": "form_howto",
            },
        ],
    )
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows


def test_create_run_persists_pending_with_params(db):
    run = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={"model": "x"},
    )
    db.commit()
    db.refresh(run)

    assert isinstance(run, SkeletonAnalysisRun)
    assert run.status == "pending"
    assert run.tenant_id == 9
    assert run.top_n == 30
    assert run.params == {"model": "x"}
    assert run.source_count == 0


def test_claim_pending_run_only_once(db, pending_skeleton_run):
    first = repo.claim_pending_run(
        db, run_id=pending_skeleton_run.id, started_at=NOW
    )
    db.commit()
    second = repo.claim_pending_run(
        db, run_id=pending_skeleton_run.id, started_at=NOW
    )
    assert first is not None
    assert first.status == "running"
    assert first.started_at == NOW
    assert second is None


def test_claim_pending_run_misses_unknown_id(db):
    assert repo.claim_pending_run(db, run_id=999999, started_at=NOW) is None


def test_bulk_update_fetch_outcomes(db, classified_rows):
    repo.bulk_update_fetch_outcomes(
        db,
        run_id=classified_rows[0].run_id,
        outcomes=[
            repo.FetchOutcomeUpdate(
                url_hash=classified_rows[0].url_hash,
                status="succeeded",
                method="playwright",
                error=None,
            )
        ],
    )
    db.commit()
    db.refresh(classified_rows[0])
    assert classified_rows[0].fetch_status == "succeeded"
    assert classified_rows[0].fetch_method == "playwright"


def test_bulk_update_fetch_outcomes_scopes_to_run_and_hash(db, classified_rows):
    other = repo.create_run(
        db,
        project_id=2,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=10,
        params=None,
    )
    twin = repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": other.id,
                "project_id": 2,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "url": "https://example.com/a",
                "normalized_url": "https://example.com/a",
                "url_hash": classified_rows[0].url_hash,
                "citation_count": 1,
            }
        ],
    )[0]
    db.commit()

    repo.bulk_update_fetch_outcomes(
        db,
        run_id=classified_rows[0].run_id,
        outcomes=[
            repo.FetchOutcomeUpdate(
                url_hash=classified_rows[0].url_hash,
                status="skipped",
                method=None,
                error="fetch_failed",
            )
        ],
    )
    db.commit()
    db.refresh(classified_rows[0])
    db.refresh(classified_rows[1])
    db.refresh(twin)

    assert classified_rows[0].fetch_status == "skipped"
    assert classified_rows[0].fetch_error == "fetch_failed"
    assert classified_rows[1].fetch_status == "not_attempted"
    assert twin.fetch_status == "not_attempted"


def test_bulk_update_fetch_outcomes_requires_method_when_succeeded(
    db, classified_rows
):
    with pytest.raises(ValueError, match="method"):
        repo.bulk_update_fetch_outcomes(
            db,
            run_id=classified_rows[0].run_id,
            outcomes=[
                repo.FetchOutcomeUpdate(
                    url_hash=classified_rows[0].url_hash,
                    status="succeeded",
                    method=None,
                    error=None,
                )
            ],
        )


def test_bulk_update_fetch_outcomes_requires_error_when_skipped(
    db, classified_rows
):
    with pytest.raises(ValueError, match="error"):
        repo.bulk_update_fetch_outcomes(
            db,
            run_id=classified_rows[0].run_id,
            outcomes=[
                repo.FetchOutcomeUpdate(
                    url_hash=classified_rows[0].url_hash,
                    status="skipped",
                    method=None,
                    error=None,
                )
            ],
        )


def test_insert_guides_and_finalize_run(db, pending_skeleton_run):
    combo_tasks = tasks_repo.insert_combo_tasks(
        db,
        [_combo_task(pending_skeleton_run, "example.com", "form_howto")],
    )
    guides = repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_tasks[0].id,
                "tenant_id": 9,
                "status": "succeeded",
                "url_count": 2,
                "citation_count": 3,
                "fetch_total": 2,
                "fetch_succeeded": 1,
                "fetch_method_counts": {"trafilatura": 0, "playwright": 1},
                "guide_markdown": "# 骨架\n\n内容",
            }
        ],
    )
    repo.finalize_run(
        db,
        pending_skeleton_run,
        status="succeeded",
        counters={
            "source_count": 1,
            "url_total": 2,
            "url_fetch_succeeded": 2,
            "url_classified": 2,
            "url_classification_failed": 0,
            "combo_total": 1,
            "combo_succeeded": 1,
            "combo_skipped": 0,
        },
        completed_at=NOW,
    )
    db.commit()
    db.refresh(pending_skeleton_run)
    db.refresh(guides[0])

    assert len(guides) == 1
    assert guides[0].status == "succeeded"
    assert pending_skeleton_run.status == "succeeded"
    assert pending_skeleton_run.source_count == 1
    assert pending_skeleton_run.combo_succeeded == 1
    assert pending_skeleton_run.completed_at == NOW
    assert pending_skeleton_run.error_summary is None


def test_finalize_run_stores_error_summary(db, pending_skeleton_run):
    from app.geo_generate.services.error_summary import build_error_summary

    summary = build_error_summary(
        message="all_url_classification_failed",
        stage="pipeline",
    )
    repo.finalize_run(
        db,
        pending_skeleton_run,
        status="failed",
        counters={"url_total": 1, "url_fetch_succeeded": 1, "url_classification_failed": 1},
        completed_at=NOW,
        error_summary=summary,
    )
    db.commit()
    db.refresh(pending_skeleton_run)
    assert pending_skeleton_run.status == "failed"
    assert pending_skeleton_run.error_summary == summary
    assert pending_skeleton_run.error_summary["message"] == (
        "all_url_classification_failed"
    )
    assert pending_skeleton_run.error_summary["stage"] == "pipeline"


def test_fail_pending_run_stores_error_summary_json(db, pending_skeleton_run):
    from app.geo_generate.services.error_summary import build_error_summary

    summary = build_error_summary(message="dispatch_failed", stage="dispatch")
    ok = repo.fail_pending_run(
        db,
        run_id=pending_skeleton_run.id,
        error_summary=summary,
        completed_at=NOW,
    )
    db.commit()
    db.refresh(pending_skeleton_run)
    assert ok is True
    assert pending_skeleton_run.status == "failed"
    assert pending_skeleton_run.error_summary == summary
    assert pending_skeleton_run.error_summary["message"] == "dispatch_failed"
    assert pending_skeleton_run.error_summary["stage"] == "dispatch"
    assert pending_skeleton_run.error_summary["detail"] is None
    assert pending_skeleton_run.error_summary["exc_type"] is None


def test_repository_functions_do_not_commit(db, pending_skeleton_run):
    claimed = repo.claim_pending_run(
        db, run_id=pending_skeleton_run.id, started_at=NOW
    )
    assert claimed is not None
    db.rollback()
    db.refresh(pending_skeleton_run)
    assert pending_skeleton_run.status == "pending"

    rows = repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": pending_skeleton_run.id,
                "project_id": 1,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "url": "https://example.com/c",
                "normalized_url": "https://example.com/c",
                "url_hash": "c" * 64,
                "citation_count": 1,
            }
        ],
    )
    assert isinstance(rows[0], SkeletonUrlClassification)
    db.rollback()
    remaining = db.execute(
        select(SkeletonUrlClassification).where(
            SkeletonUrlClassification.url_hash == "c" * 64
        )
    ).scalars().all()
    assert remaining == []


def test_get_latest_usable_run_prefers_newest_completed(db):
    now = now_store()
    older = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="succeeded",
        window_start=now - timedelta(days=60),
        window_end=now - timedelta(days=30),
        top_n=30,
        completed_at=now - timedelta(days=1),
    )
    newer = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="partial_success",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    failed = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="failed",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now + timedelta(seconds=1),
    )
    db.add_all([older, newer, failed])
    db.flush()

    got = repo.get_latest_usable_run(db, project_id=1)
    assert got is not None
    assert got.id == newer.id


def test_list_succeeded_guides_excludes_skipped(db):
    now = now_store()
    run = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=1,
        status="succeeded",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    db.add(run)
    db.flush()
    combo_tasks = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "a.example", "form_howto", status="succeeded"),
            _combo_task(run, "a.example", "form_news", status="succeeded"),
        ],
    )
    db.add_all(
        [
            SkeletonArticleGuide(
                skeleton_task_id=combo_tasks[0].id,
                run_id=run.id,
                tenant_id=1,
                article_type_code="form_howto",
                status="succeeded",
                citation_count=3,
            ),
            SkeletonArticleGuide(
                skeleton_task_id=combo_tasks[1].id,
                run_id=run.id,
                tenant_id=1,
                article_type_code="form_news",
                status="skipped",
                skip_reason="all_fetch_failed",
                citation_count=9,
            ),
        ]
    )
    db.flush()

    rows = repo.list_succeeded_guides(db, project_id=1, run_id=run.id)
    assert [r.task.article_type_code for r in rows] == ["form_howto"]
    assert all(r.guide.status == "succeeded" for r in rows)


def test_lookup_latest_successful_classifications_picks_max_run_id(db):
    url_hash = "d" * 64
    run1 = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run2 = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run_old = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run_other = repo.create_run(
        db,
        project_id=99,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    db.flush()
    repo.bulk_insert_classifications(
        db,
        [
            _classification_row_by_hash(
                run_id=run1.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_howto",
                model_name="m1",
                url_suffix="reuse-a",
            ),
            _classification_row_by_hash(
                run_id=run2.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_news",
                model_name="m2",
                url_suffix="reuse-a",
            ),
            _classification_row_by_hash(
                run_id=run2.id,
                project_id=1,
                url_hash="e" * 64,
                article_type_code=None,
                model_name="m-null",
                url_suffix="null-code",
            ),
            _classification_row_by_hash(
                run_id=run_old.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_qa",
                model_name="old-ver",
                classification_prompt_version=0,
                url_suffix="reuse-a",
            ),
            _classification_row_by_hash(
                run_id=run_other.id,
                project_id=99,
                url_hash=url_hash,
                article_type_code="form_list",
                model_name="other-project",
                url_suffix="reuse-a",
            ),
        ],
    )
    db.flush()

    hits = repo.lookup_latest_successful_classifications(
        db,
        project_id=1,
        url_hashes=[url_hash],
        prompt_version=1,
        exclude_run_id=None,
    )
    assert hits[url_hash].article_type_code == "form_news"
    assert hits[url_hash].model_name == "m2"
    assert hits[url_hash].source_run_id == run2.id


def test_lookup_skips_null_wrong_version_other_project_and_exclude_run(db):
    url_hash = "f" * 64
    run_ok = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run_null = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run_exclude = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    run_other = repo.create_run(
        db,
        project_id=2,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={},
    )
    db.flush()
    repo.bulk_insert_classifications(
        db,
        [
            _classification_row_by_hash(
                run_id=run_ok.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_howto",
                model_name="keep",
                classification_prompt_version=1,
                url_suffix="keep",
            ),
            _classification_row_by_hash(
                run_id=run_null.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code=None,
                model_name="null",
                url_suffix="null",
            ),
            _classification_row_by_hash(
                run_id=run_exclude.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_news",
                model_name="exclude-me",
                url_suffix="exclude",
            ),
            _classification_row_by_hash(
                run_id=run_other.id,
                project_id=2,
                url_hash=url_hash,
                article_type_code="form_list",
                model_name="other",
                url_suffix="other",
            ),
            _classification_row_by_hash(
                run_id=run_ok.id,
                project_id=1,
                url_hash="g" * 64,
                article_type_code="form_qa",
                model_name="old",
                classification_prompt_version=0,
                url_suffix="old-ver",
            ),
        ],
    )
    db.flush()

    hits_without_ok = repo.lookup_latest_successful_classifications(
        db,
        project_id=1,
        url_hashes=[url_hash],
        prompt_version=1,
        exclude_run_id=run_ok.id,
    )
    assert hits_without_ok[url_hash].source_run_id == run_exclude.id
    assert hits_without_ok[url_hash].article_type_code == "form_news"

    hits_without_latest = repo.lookup_latest_successful_classifications(
        db,
        project_id=1,
        url_hashes=[url_hash],
        prompt_version=1,
        exclude_run_id=run_exclude.id,
    )
    assert hits_without_latest[url_hash].source_run_id == run_ok.id

    assert (
        repo.lookup_latest_successful_classifications(
            db,
            project_id=1,
            url_hashes=["g" * 64],
            prompt_version=1,
        )
        == {}
    )
    assert (
        repo.lookup_latest_successful_classifications(
            db,
            project_id=2,
            url_hashes=[url_hash],
            prompt_version=1,
            exclude_run_id=run_other.id,
        )
        == {}
    )


def test_lookup_empty_hashes_returns_empty_without_error(db):
    assert (
        repo.lookup_latest_successful_classifications(
            db, project_id=1, url_hashes=[], prompt_version=1
        )
        == {}
    )


def test_get_in_progress_run_treats_pending_after_preparation_claim(
    db, pending_skeleton_run
):
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=pending_skeleton_run.id, started_at=NOW
    )
    db.commit()
    found = repo.get_in_progress_run(db, project_id=1, tenant_id=9)
    assert claimed is not None
    assert claimed.status == "pending"
    assert found is not None
    assert found.id == pending_skeleton_run.id
    assert found.status == "pending"


def test_finalize_run_accepts_combo_failed(db, pending_skeleton_run):
    repo.finalize_run(
        db,
        pending_skeleton_run,
        status="partial_success",
        counters={
            "combo_total": 2,
            "combo_succeeded": 1,
            "combo_failed": 1,
        },
        completed_at=NOW,
    )
    db.commit()
    db.refresh(pending_skeleton_run)
    assert pending_skeleton_run.status == "partial_success"
    assert pending_skeleton_run.combo_failed == 1
    assert pending_skeleton_run.combo_succeeded == 1


def _classification_task(run: SkeletonAnalysisRun, domain: str, **overrides) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "input_snapshot": {"urls": []},
        "status": "succeeded",
    }
    row.update(overrides)
    return row


def _combo_task(
    run: SkeletonAnalysisRun, domain: str, article_type_code: str, **overrides
) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_code,
        "input_snapshot": {"urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _finalize_partial_success_via_tasks(db, *, project_id: int = 1, tenant_id: int = 9):
    run = repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={"prompt_version": 1},
    )
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    assert claimed is not None
    repo.commit_preparation_manifest(
        db,
        run,
        source_count=2,
        url_total=2,
        params={"prompt_version": 1},
        status="running",
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(run, "keep.example"),
            _classification_task(run, "fail.example"),
        ],
    )
    combo_tasks = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "keep.example", "form_howto", status="succeeded"),
            _combo_task(run, "fail.example", "form_news", status="failed"),
        ],
    )
    assert repo.atomic_increment_after_classification(
        db,
        fetch_succeeded_delta=2,
        run_id=run.id,
        classified_delta=2,
        failed_delta=0,
        combo_delta=2,
    )
    assert repo.atomic_increment_after_combo(db, run_id=run.id, succeeded_delta=1)
    assert repo.try_finalize_run(db, run_id=run.id, now=NOW) is None
    assert repo.atomic_increment_after_combo(db, run_id=run.id, failed_delta=1)
    repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_tasks[0].id,
                "tenant_id": tenant_id,
                "status": "succeeded",
                "citation_count": 5,
                "guide_markdown": "# 骨架\n\n可用",
                "guide_json": {
                    "schema_version": 1,
                    "sections": [
                        {
                            "order": 1,
                            "role": "hook",
                            "heading_pattern": "为什么选择",
                            "purpose": "开头",
                            "fill": {
                                "information_types": ["适用人群"],
                                "sentence_patterns": ["{人群}最关心的"],
                                "evidence_usage": ["引用样本"],
                            },
                            "citation_hotspot": {"is_hotspot": True, "evidence": "样本"},
                        }
                    ],
                    "overall_fill_guidance": ["按 hook 展开"],
                    "source_observations": ["样本含关键词"],
                },
            }
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.flush()
    db.refresh(run)
    assert terminal == "partial_success"
    return run


def test_partial_success_from_tasks_is_usable_and_excludes_failed_combo(db):
    run = _finalize_partial_success_via_tasks(db)
    db.commit()
    db.refresh(run)

    usable = repo.get_latest_usable_run(db, project_id=1)
    assert usable is not None
    assert usable.id == run.id
    assert usable.status == "partial_success"
    assert usable.combo_failed == 1
    assert usable.combo_succeeded == 1
    assert usable.completed_at == NOW

    guides = repo.list_succeeded_guides(db, project_id=1, run_id=run.id)
    assert [record.task.normalized_domain for record in guides] == ["keep.example"]
    assert all(record.guide.status == "succeeded" for record in guides)

    found = repo.get_current_succeeded_guide(
        db,
        project_id=1,
        source_id="keep.example",
        article_type_code="form_howto",
    )
    assert found is not None
    found_run, found_record = found
    assert found_run.id == run.id
    assert found_record.task.normalized_domain == "keep.example"
    assert found_record.task.article_type_code == "form_howto"
    assert found_record.guide.status == "succeeded"

    assert (
        repo.get_current_succeeded_guide(
            db,
            project_id=1,
            source_id="fail.example",
            article_type_code="form_news",
        )
        is None
    )


def test_zero_source_success_is_usable_with_empty_guides(db):
    run = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={"prompt_version": 1},
    )
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    assert claimed is not None
    run.completed_at = NOW
    repo.commit_preparation_manifest(
        db,
        run,
        source_count=0,
        url_total=0,
        params={"prompt_version": 1},
        status="succeeded",
    )
    db.commit()
    db.refresh(run)

    assert run.status == "succeeded"
    assert run.combo_total == 0
    assert run.url_classification_failed == 0
    assert run.completed_at == NOW

    usable = repo.get_latest_usable_run(db, project_id=1)
    assert usable is not None
    assert usable.id == run.id
    assert repo.list_succeeded_guides(db, project_id=1, run_id=run.id) == []
    assert (
        repo.get_current_succeeded_guide(
            db,
            project_id=1,
            source_id="keep.example",
            article_type_code="form_howto",
        )
        is None
    )


def test_newer_running_run_does_not_replace_latest_usable_run(db):
    previous = _finalize_partial_success_via_tasks(db)
    db.commit()
    db.refresh(previous)

    newer = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={"prompt_version": 1},
    )
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=newer.id, started_at=NOW
    )
    assert claimed is not None
    repo.commit_preparation_manifest(
        db,
        newer,
        source_count=2,
        url_total=4,
        params={"prompt_version": 1},
        status="running",
    )
    db.commit()
    db.refresh(newer)
    assert newer.status == "running"
    assert newer.completed_at is None
    assert newer.id > previous.id

    usable = repo.get_latest_usable_run(db, project_id=1)
    assert usable is not None
    assert usable.id == previous.id
    assert usable.status == "partial_success"

    found = repo.get_current_succeeded_guide(
        db,
        project_id=1,
        source_id="keep.example",
        article_type_code="form_howto",
    )
    assert found is not None
    found_run, found_record = found
    assert found_run.id == previous.id
    assert found_record.guide.status == "succeeded"


# ---------------------------------------------------------------------------
# URL id 反查与 guide_json / llm_input_url_ids 持久化（并入自 test_skeleton_runs_repo）
# ---------------------------------------------------------------------------


def _combo_task_id(db, run, *, article_type_code: str = "form_howto") -> int:
    created = tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": run.tenant_id,
                "kind": "combo",
                "normalized_domain": "example.com",
                "site_name": "Example",
                "article_type_code": article_type_code,
                "article_type_name": article_type_code,
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    return created[0].id


def test_list_url_classification_ids_maps_hash_to_id(db, pending_skeleton_run, classified_rows):
    ids = repo.list_url_classification_ids(
        db,
        run_id=pending_skeleton_run.id,
        url_hashes=[classified_rows[0].url_hash, classified_rows[1].url_hash],
    )
    assert ids == {
        classified_rows[0].url_hash: classified_rows[0].id,
        classified_rows[1].url_hash: classified_rows[1].id,
    }


def test_list_url_classification_ids_returns_partial_matches(db, pending_skeleton_run, classified_rows):
    ids = repo.list_url_classification_ids(
        db,
        run_id=pending_skeleton_run.id,
        url_hashes=[classified_rows[0].url_hash, "x" * 64],
    )
    assert ids == {classified_rows[0].url_hash: classified_rows[0].id}


def test_list_url_classification_ids_empty_hashes_returns_empty(db):
    assert repo.list_url_classification_ids(db, run_id=1, url_hashes=[]) == {}


def test_list_url_classification_ids_scopes_to_run_and_hash(db, pending_skeleton_run, classified_rows):
    """其他 run 的同 hash 行、其他 hash 行都不返回。"""
    other = repo.create_run(
        db,
        project_id=2,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=10,
        params=None,
    )
    other_row = repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": other.id,
                "project_id": 2,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "url": "https://example.com/twin",
                "normalized_url": "https://example.com/twin",
                "url_hash": classified_rows[0].url_hash,
                "citation_count": 1,
            }
        ],
    )[0]
    db.commit()
    db.refresh(other_row)

    ids = repo.list_url_classification_ids(
        db,
        run_id=pending_skeleton_run.id,
        url_hashes=[classified_rows[0].url_hash],
    )
    assert ids == {classified_rows[0].url_hash: classified_rows[0].id}
    assert ids[classified_rows[0].url_hash] != other_row.id


def test_insert_guides_roundtrip_guide_json_and_llm_input_url_ids(db, pending_skeleton_run):
    combo_id = _combo_task_id(db, pending_skeleton_run)
    guides = repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_id,
                "tenant_id": 9,
                "status": "succeeded",
                "url_count": 2,
                "citation_count": 3,
                "guide_markdown": "# 骨架\n\n内容",
                "guide_json": {"schema_version": 1, "sections": [{"order": 1}]},
                "llm_input_url_ids": [11, 22],
            }
        ],
    )
    db.commit()
    db.refresh(guides[0])
    assert guides[0].guide_json == {"schema_version": 1, "sections": [{"order": 1}]}
    assert guides[0].llm_input_url_ids == [11, 22]
    assert guides[0].guide_markdown == "# 骨架\n\n内容"


def test_insert_guides_keeps_new_columns_null_by_default(db, pending_skeleton_run):
    combo_id = _combo_task_id(db, pending_skeleton_run)
    guides = repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_id,
                "tenant_id": 9,
                "status": "skipped",
                "skip_reason": "all_urls_fetch_failed",
                "url_count": 1,
                "citation_count": 0,
            }
        ],
    )
    db.commit()
    db.refresh(guides[0])
    assert guides[0].status == "skipped"
    assert guides[0].guide_json is None
    assert guides[0].llm_input_url_ids is None


def test_insert_guides_with_finalize_run_roundtrip_both_columns(db, pending_skeleton_run):
    combo_id = _combo_task_id(db, pending_skeleton_run)
    guides = repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_id,
                "tenant_id": 9,
                "status": "succeeded",
                "url_count": 1,
                "citation_count": 1,
                "guide_markdown": "# md",
                "guide_json": {"schema_version": 1, "sections": []},
                "llm_input_url_ids": [7],
            }
        ],
    )
    repo.finalize_run(
        db,
        pending_skeleton_run,
        status="succeeded",
        counters={
            "source_count": 1,
            "url_total": 1,
            "url_fetch_succeeded": 1,
            "url_classified": 1,
            "url_classification_failed": 0,
            "combo_total": 1,
            "combo_succeeded": 1,
            "combo_skipped": 0,
        },
        completed_at=WINDOW_END,
    )
    db.commit()
    db.refresh(pending_skeleton_run)
    db.refresh(guides[0])

    assert pending_skeleton_run.status == "succeeded"
    assert guides[0].guide_json == {"schema_version": 1, "sections": []}
    assert guides[0].llm_input_url_ids == [7]
    # guide 行在 finalize 后仍可按 task 关联读取
    rows = list(
        db.execute(
            select(SkeletonArticleGuide)
            .join(SkeletonTask, SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id)
            .where(
                SkeletonTask.run_id == pending_skeleton_run.id,
                SkeletonTask.kind == "combo",
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].guide_json["schema_version"] == 1


def test_insert_guides_derives_run_id_from_skeleton_task(db, pending_skeleton_run):
    """guide.run_id 由仓库按 skeleton_task_id 从 task 推导，调用方不传。"""
    combo_id = _combo_task_id(db, pending_skeleton_run)
    guides = repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": combo_id,
                "tenant_id": 9,
                "status": "skipped",
                "skip_reason": "all_urls_fetch_failed",
                "url_count": 1,
                "citation_count": 0,
            }
        ],
    )
    db.commit()
    db.refresh(guides[0])
    assert guides[0].run_id == pending_skeleton_run.id


def test_insert_guides_rejects_unknown_skeleton_task(db):
    """task 不存在时 fail-fast，不允许写入无归属批次的孤儿 guide。"""
    with pytest.raises(ValueError, match="skeleton_task_id"):
        repo.insert_guides(
            db,
            [
                {
                    "skeleton_task_id": 999999,
                    "tenant_id": 9,
                    "status": "skipped",
                    "skip_reason": "all_urls_fetch_failed",
                    "url_count": 0,
                    "citation_count": 0,
                }
            ],
        )


# ---------------------------------------------------------------------------
# 父 run 原子计数 / CAS 原语（并入自 test_skeleton_run_counters_repository）
# ---------------------------------------------------------------------------

LATER = NOW + timedelta(hours=1)


def test_claim_pending_run_for_preparation_keeps_pending(db):
    run = _seed_run(db)
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    db.commit()
    db.refresh(run)

    assert claimed is not None
    assert claimed.id == run.id
    assert claimed.status == "pending"
    assert claimed.started_at == NOW
    assert run.status == "pending"
    assert run.started_at == NOW


def test_claim_pending_run_for_preparation_requires_null_started_at(db):
    run = _seed_run(db, started_at=NOW)
    assert (
        repo.claim_pending_run_for_preparation(db, run_id=run.id, started_at=LATER)
        is None
    )
    db.refresh(run)
    assert run.started_at == NOW
    assert run.status == "pending"


def test_claim_pending_run_for_preparation_misses_non_pending(db):
    run = _seed_run(db, status="running")
    assert (
        repo.claim_pending_run_for_preparation(db, run_id=run.id, started_at=NOW)
        is None
    )


def test_claim_pending_run_for_preparation_only_once(db):
    run = _seed_run(db)
    first = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    db.flush()
    second = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=LATER
    )
    assert first is not None
    assert first.status == "pending"
    assert second is None


def test_commit_preparation_manifest_zero_source_writes_succeeded(db):
    run = _seed_run(db, started_at=NOW)
    frozen = {"classify_model": "m1", "agent_model": "m2"}
    updated = repo.commit_preparation_manifest(
        db,
        run,
        source_count=0,
        url_total=0,
        params=frozen,
        status="succeeded",
    )
    db.commit()
    db.refresh(run)

    assert updated.status == "succeeded"
    assert run.status == "succeeded"
    assert run.source_count == 0
    assert run.url_total == 0
    assert run.params == frozen


def test_commit_preparation_manifest_nonzero_writes_running(db):
    run = _seed_run(db, started_at=NOW)
    frozen = {"classify_model": "m1"}
    updated = repo.commit_preparation_manifest(
        db,
        run,
        source_count=2,
        url_total=5,
        params=frozen,
        status="running",
    )
    db.commit()
    db.refresh(run)

    assert updated.status == "running"
    assert run.status == "running"
    assert run.source_count == 2
    assert run.url_total == 5
    assert run.params == frozen


def test_atomic_increment_after_classification_rejects_non_running(db):
    run = _seed_run(db, status="pending", url_total=10)
    ok = repo.atomic_increment_after_classification(
        db,
        fetch_succeeded_delta=1,
        run_id=run.id,
        classified_delta=1,
        failed_delta=0,
        combo_delta=2,
    )
    db.refresh(run)
    assert ok is False
    assert run.url_classified == 0
    assert run.combo_total == 0


def test_atomic_increment_after_classification_accumulates(db):
    run = _seed_run(db, status="running", url_total=10)
    first = repo.atomic_increment_after_classification(
        db,
        fetch_succeeded_delta=2,
        run_id=run.id,
        classified_delta=2,
        failed_delta=0,
        combo_delta=3,
    )
    second = repo.atomic_increment_after_classification(
        db,
        fetch_succeeded_delta=2,
        run_id=run.id,
        classified_delta=1,
        failed_delta=1,
        combo_delta=2,
    )
    db.refresh(run)
    assert first is True
    assert second is True
    assert run.url_classified == 3
    assert run.url_classification_failed == 1
    assert run.combo_total == 5


def test_atomic_increment_after_combo_rejects_non_running(db):
    run = _seed_run(db, status="succeeded", combo_total=2)
    ok = repo.atomic_increment_after_combo(
        db, run_id=run.id, succeeded_delta=1
    )
    db.refresh(run)
    assert ok is False
    assert run.combo_succeeded == 0


def test_atomic_increment_after_combo_accumulates_serial_calls(db):
    run = _seed_run(db, status="running", combo_total=3)
    first = repo.atomic_increment_after_combo(
        db, run_id=run.id, succeeded_delta=1
    )
    second = repo.atomic_increment_after_combo(
        db, run_id=run.id, failed_delta=1
    )
    db.refresh(run)
    assert first is True
    assert second is True
    assert run.combo_succeeded == 1
    assert run.combo_skipped == 0
    assert run.combo_failed == 1


def test_try_finalize_run_all_success(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_fetch_succeeded=2, url_classified=2,
        combo_total=2,
        combo_succeeded=2,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task_row(run, "a.example", status="succeeded"),
            _classification_task_row(run, "b.example", status="succeeded"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "succeeded"
    assert run.status == "succeeded"
    assert run.completed_at == NOW
    assert run.error_summary is None


def test_try_finalize_run_partial_success(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_fetch_succeeded=2, url_classified=2,
        combo_total=2,
        combo_succeeded=1,
        combo_failed=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "partial_success"
    assert run.status == "partial_success"
    assert run.completed_at == NOW
    assert run.error_summary == build_error_summary(
        message="partial_success", stage="pipeline"
    )


def test_try_finalize_run_all_classification_failed_zero_combo(db):
    run = _seed_run(
        db,
        status="running",
        url_total=3,
        url_fetch_succeeded=3,
        url_classification_failed=3,
        combo_total=0,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task_row(run, "a.example", status="failed"),
            _classification_task_row(run, "b.example", status="failed"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "failed"
    assert run.status == "failed"
    assert run.completed_at == NOW
    assert run.error_summary == build_error_summary(
        message="no_combo_succeeded", stage="pipeline"
    )


def test_try_finalize_run_skips_when_classification_not_terminal(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_fetch_succeeded=1, url_classified=1,
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task_row(run, "done.example", status="succeeded"),
            _classification_task_row(run, "open.example", status="pending"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.refresh(run)
    assert terminal is None
    assert run.status == "running"
    assert run.completed_at is None


def test_try_finalize_run_skips_when_combo_not_done(db):
    run = _seed_run(
        db,
        status="running",
        combo_total=2,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.refresh(run)
    assert terminal is None
    assert run.status == "running"


def test_try_finalize_run_already_terminal_does_not_rewrite(db):
    run = _seed_run(
        db,
        status="running",
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    first = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert first == "succeeded"
    assert run.completed_at == NOW

    second = repo.try_finalize_run(db, run_id=run.id, now=LATER)
    db.commit()
    db.refresh(run)
    assert second is None
    assert run.status == "succeeded"
    assert run.completed_at == NOW


# ---------------------------------------------------------------------------
# 进行中任务（pending/running）最新一条（并入自 test_skeleton_repo_in_progress）
# ---------------------------------------------------------------------------

BASE_CREATED = datetime(2026, 8, 10, 10, 0, 0)


def _create_run(
    db,
    *,
    project_id: int = 1,
    tenant_id: int | None = 9,
    status: str = "pending",
    created_at: datetime | None = None,
) -> SkeletonAnalysisRun:
    run = repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params=None,
    )
    if status != "pending":
        run.status = status
    if created_at is not None:
        run.created_at = created_at
    db.flush()
    return run


def test_get_in_progress_run_none_when_empty(db):
    assert (
        repo.get_in_progress_run(db, project_id=1, tenant_id=9) is None
    )


def test_get_in_progress_run_prefers_pending_over_succeeded(db):
    _create_run(db, status="succeeded", created_at=BASE_CREATED + timedelta(hours=2))
    pending = _create_run(
        db, status="pending", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == pending.id
    assert found.status == "pending"


def test_get_in_progress_run_returns_latest_of_two_pending(db):
    older = _create_run(db, status="pending", created_at=BASE_CREATED)
    newer = _create_run(
        db, status="pending", created_at=BASE_CREATED + timedelta(minutes=5)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1)
    assert found is not None
    assert found.id == newer.id
    assert found.id != older.id


def test_get_in_progress_run_skips_deleted_and_other_tenant(db):
    deleted = _create_run(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=3)
    )
    deleted.is_deleted = True
    other_tenant = _create_run(
        db,
        status="pending",
        tenant_id=99,
        created_at=BASE_CREATED + timedelta(hours=2),
    )
    mine = _create_run(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == mine.id
    assert found.id not in {deleted.id, other_tenant.id}


def _seed_content(
    db,
    *,
    project_id: int,
    url_hash: str,
    content: str,
    fetched_at: datetime,
    run_id: int,
    fetch_method: str = "trafilatura",
    url_suffix: str = "x",
) -> None:
    db.add(
        SkeletonUrlContent(
            project_id=project_id,
            tenant_id=9,
            url_hash=url_hash,
            url=f"https://example.com/{url_suffix}",
            normalized_url=f"https://example.com/{url_suffix}",
            content=content,
            content_chars=len(content),
            fetch_method=fetch_method,
            source_run_id=run_id,
            fetched_at=fetched_at,
        )
    )
    db.commit()


def test_lookup_fresh_contents_miss_fresh_expired(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    ttl_days = 7
    _seed_content(
        db, project_id=1, url_hash="a" * 64, content="正文a",
        fetched_at=now, run_id=pending_skeleton_run.id, url_suffix="a",
    )
    # 过期：fetched_at + ttl 刚好在 now 之前
    _seed_content(
        db, project_id=1, url_hash="b" * 64, content="正文b",
        fetched_at=now - timedelta(days=ttl_days, seconds=1),
        run_id=pending_skeleton_run.id, url_suffix="b",
    )
    # 未命中：没有任何缓存行
    hits = repo.lookup_fresh_contents(
        db,
        project_id=1,
        url_hashes=["a" * 64, "b" * 64, "c" * 64],
        ttl_days=ttl_days,
        now=now,
    )
    assert set(hits) == {"a" * 64}
    assert hits["a" * 64].content == "正文a"
    assert hits["a" * 64].content_chars == 3


def test_lookup_fresh_contents_ttl_boundary_exclusive(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    # 恰好 = fetched_at + ttl 视为过期（SPEC 口径 fetched_at + ttl > now 才命中）
    _seed_content(
        db, project_id=1, url_hash="a" * 64, content="正文a",
        fetched_at=now - timedelta(days=7), run_id=pending_skeleton_run.id,
        url_suffix="a",
    )
    hits = repo.lookup_fresh_contents(
        db, project_id=1, url_hashes=["a" * 64], ttl_days=7, now=now
    )
    assert set(hits) == set()


def test_lookup_fresh_contents_scopes_to_project(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    _seed_content(
        db, project_id=1, url_hash="a" * 64, content="正文a",
        fetched_at=now, run_id=pending_skeleton_run.id, url_suffix="a",
    )
    _seed_content(
        db, project_id=2, url_hash="a" * 64, content="另一项目",
        fetched_at=now, run_id=pending_skeleton_run.id, url_suffix="a",
    )
    hits = repo.lookup_fresh_contents(
        db, project_id=1, url_hashes=["a" * 64], ttl_days=7, now=now
    )
    assert set(hits) == {"a" * 64}
    assert hits["a" * 64].content == "正文a"


def test_upsert_content_inserts_then_overwrites(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    url_hash = "a" * 64
    repo.upsert_content(
        db,
        project_id=1,
        url_hash=url_hash,
        url="https://example.com/a",
        normalized_url="https://example.com/a",
        content="旧正文",
        fetch_method="trafilatura",
        run_id=1,
        now=now,
    )
    db.commit()
    hits = repo.lookup_fresh_contents(
        db, project_id=1, url_hashes=[url_hash], ttl_days=7, now=now
    )
    assert hits[url_hash].content == "旧正文"
    assert hits[url_hash].source_run_id == 1

    later = now + timedelta(days=1)
    repo.upsert_content(
        db,
        project_id=1,
        url_hash=url_hash,
        url="https://example.com/a",
        normalized_url="https://example.com/a",
        content="新正文",
        fetch_method="playwright",
        run_id=2,
        now=later,
    )
    db.commit()
    hits = repo.lookup_fresh_contents(
        db, project_id=1, url_hashes=[url_hash], ttl_days=7, now=later
    )
    assert hits[url_hash].content == "新正文"
    assert hits[url_hash].fetch_method == "playwright"
    assert hits[url_hash].source_run_id == 2
    assert hits[url_hash].fetched_at == later


def test_upsert_contents_inserts_and_overwrites_as_one_batch(
    db, pending_skeleton_run
):
    now = datetime(2026, 8, 20, 12, 0, 0)
    hash_a = "a" * 64
    hash_b = "b" * 64
    original = repo.upsert_content(
        db,
        project_id=1,
        url_hash=hash_a,
        url="https://example.com/a",
        normalized_url="https://example.com/a",
        content="旧正文",
        fetch_method="trafilatura",
        run_id=1,
        now=now,
    )
    original_id = int(original.id)

    rows = repo.upsert_contents(
        db,
        project_id=1,
        items=[
            repo.ContentUpsert(
                url_hash=hash_a,
                url="https://example.com/a",
                normalized_url="https://example.com/a",
                content="覆盖正文",
                fetch_method="playwright",
            ),
            repo.ContentUpsert(
                url_hash=hash_b,
                url="https://example.com/b",
                normalized_url="https://example.com/b",
                content="新增正文",
                fetch_method="trafilatura",
            ),
        ],
        run_id=pending_skeleton_run.id,
        now=now + timedelta(hours=1),
    )

    assert set(rows) == {hash_a, hash_b}
    assert int(rows[hash_a].id) == original_id
    assert rows[hash_a].content == "覆盖正文"
    assert rows[hash_b].content == "新增正文"


def test_touch_content_renews_fetched_at_and_run(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    url_hash = "a" * 64
    _seed_content(
        db, project_id=1, url_hash=url_hash, content="正文a",
        fetched_at=now, run_id=1, url_suffix="a",
    )
    later = now + timedelta(days=3)
    touched = repo.touch_content(
        db, project_id=1, url_hashes=[url_hash], run_id=2, now=later
    )
    assert url_hash in touched
    db.commit()
    hits = repo.lookup_fresh_contents(
        db, project_id=1, url_hashes=[url_hash], ttl_days=7, now=now
    )
    assert hits[url_hash].fetched_at == later
    assert hits[url_hash].source_run_id == 2


def test_touch_content_missing_hash_is_ignored(db, pending_skeleton_run):
    now = datetime(2026, 8, 20, 12, 0, 0)
    touched = repo.touch_content(
        db, project_id=1, url_hashes=["missing" * 16], run_id=2, now=now
    )
    assert touched == set()


def _list_run_analysis_tasks(db, run_id: int) -> list[SkeletonTask]:
    stmt = select(SkeletonTask).where(
        SkeletonTask.run_id == run_id,
        SkeletonTask.kind == "run_analysis",
        SkeletonTask.is_deleted.is_(False),
    )
    return list(db.execute(stmt).scalars().all())


def test_finalize_creates_one_run_analysis_task(db):
    """新版 run 收尾成功时同事务创建唯一 run_analysis task；重复收尾不新建。"""
    run = _seed_run(
        db,
        status="running",
        params={"run_analysis_version": 1},
        combo_total=2,
        combo_succeeded=2,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "succeeded"

    created = _list_run_analysis_tasks(db, run.id)
    assert len(created) == 1
    task = created[0]
    assert task.status == "pending"
    assert task.normalized_domain == ""
    assert task.article_type_code is None
    assert task.article_subtype_code == ""
    assert task.input_snapshot == {
        "schema_version": 1,
        "run_id": run.id,
        "prompt_version": 1,
    }

    second = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    assert second is None
    assert len(_list_run_analysis_tasks(db, run.id)) == 1


def test_finalize_partial_success_new_version_also_creates_task(db):
    """partial_success 且有成功组合的新版 run 同样生成汇总任务。"""
    run = _seed_run(
        db,
        status="running",
        params={"run_analysis_version": 1},
        combo_total=2,
        combo_succeeded=1,
        combo_failed=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    assert terminal == "partial_success"
    assert len(_list_run_analysis_tasks(db, run.id)) == 1


def test_summary_insert_failure_rolls_back_finalize(db):
    """task 插入失败时整体回滚：父 run 保持 running，未落终态。"""
    run = _seed_run(
        db,
        status="running",
        params={"run_analysis_version": 1},
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    # 预置同 run 的有效 run_analysis task，使收尾插入违反部分唯一索引
    tasks_repo.insert_run_analysis_task(
        db, run_id=run.id, tenant_id=run.tenant_id, now=NOW
    )
    db.commit()

    with pytest.raises(IntegrityError):
        repo.try_finalize_run(db, run_id=run.id, now=NOW)
        db.commit()
    db.rollback()

    db.refresh(run)
    assert run.status == "running"
    assert run.completed_at is None


def test_historical_and_zero_success_runs_create_no_summary_task(db):
    """历史 run 与零成功组合的新版 run 收尾不创建汇总任务。"""
    historical = _seed_run(
        db,
        status="running",
        params={"classification_prompt_version": 3},
        combo_total=1,
        combo_succeeded=1,
    )
    zero_success = _seed_run(
        db,
        project_id=2,
        tenant_id=8,
        status="running",
        params={"run_analysis_version": 1},
        combo_total=1,
        combo_succeeded=0,
        combo_failed=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task_row(historical, "a.example", status="succeeded"),
            _classification_task_row(zero_success, "b.example", status="succeeded"),
        ],
    )
    assert repo.try_finalize_run(db, run_id=historical.id, now=NOW) == "succeeded"
    assert repo.try_finalize_run(db, run_id=zero_success.id, now=NOW) == "failed"
    db.commit()

    assert _list_run_analysis_tasks(db, historical.id) == []
    assert _list_run_analysis_tasks(db, zero_success.id) == []


def test_finalized_run_analysis_task_dispatchable_via_due_scan(db):
    """finalize 创建的汇总 task 自带 next_dispatch_at：due 扫描无需人工赋值即可补投。"""
    run = _seed_run(
        db,
        status="running",
        params={"run_analysis_version": 1},
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    assert terminal == "succeeded"

    created = _list_run_analysis_tasks(db, run.id)[0]
    assert created.next_dispatch_at is not None
    due = tasks_repo.list_due_dispatch(db, now=NOW, limit=10)
    assert created.id in [t.id for t in due]
