"""骨架分析仓储：run 抢占与抓取结果持久化。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from sqlalchemy import select

from app.core.timezone import now_store
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo

NOW = datetime(2026, 8, 9, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)


@pytest.fixture
def pending_skeleton_run(db):
    run = repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params={"prompt_version": 1},
    )
    db.commit()
    db.refresh(run)
    return run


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
    guides = repo.insert_guides(
        db,
        [
            {
                "run_id": pending_skeleton_run.id,
                "project_id": 1,
                "tenant_id": 9,
                "normalized_domain": "example.com",
                "article_type_code": "form_howto",
                "article_type_name": "攻略类",
                "status": "succeeded",
                "url_count": 2,
                "citation_count": 3,
                "fetch_total": 2,
                "fetch_attempted": 2,
                "fetch_succeeded": 1,
                "fetch_skipped": 1,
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
        counters={"url_total": 1, "url_classification_failed": 1},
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
    db.add_all(
        [
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=1,
                tenant_id=1,
                normalized_domain="a.example",
                site_name="A",
                article_type_code="form_howto",
                article_type_name="攻略类",
                status="succeeded",
                citation_count=3,
            ),
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=1,
                tenant_id=1,
                normalized_domain="a.example",
                site_name="A",
                article_type_code="form_news",
                article_type_name="资讯报道类",
                status="skipped",
                skip_reason="all_fetch_failed",
                citation_count=9,
            ),
        ]
    )
    db.flush()

    rows = repo.list_succeeded_guides(db, project_id=1, run_id=run.id)
    assert [r.article_type_code for r in rows] == ["form_howto"]


def _classification_row(
    *,
    run_id: int,
    project_id: int,
    url_hash: str,
    article_type_code: str | None,
    model_name: str | None = None,
    classification_prompt_version: int = 1,
    url_suffix: str = "x",
) -> dict:
    return {
        "run_id": run_id,
        "project_id": project_id,
        "tenant_id": 9,
        "normalized_domain": "example.com",
        "url": f"https://example.com/{url_suffix}",
        "normalized_url": f"https://example.com/{url_suffix}",
        "url_hash": url_hash,
        "citation_count": 1,
        "article_type_code": article_type_code,
        "model_name": model_name,
        "classification_prompt_version": classification_prompt_version,
    }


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
            _classification_row(
                run_id=run1.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_howto",
                model_name="m1",
                url_suffix="reuse-a",
            ),
            _classification_row(
                run_id=run2.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_news",
                model_name="m2",
                url_suffix="reuse-a",
            ),
            _classification_row(
                run_id=run2.id,
                project_id=1,
                url_hash="e" * 64,
                article_type_code=None,
                model_name="m-null",
                url_suffix="null-code",
            ),
            _classification_row(
                run_id=run_old.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_qa",
                model_name="old-ver",
                classification_prompt_version=0,
                url_suffix="reuse-a",
            ),
            _classification_row(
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
            _classification_row(
                run_id=run_ok.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_howto",
                model_name="keep",
                classification_prompt_version=1,
                url_suffix="keep",
            ),
            _classification_row(
                run_id=run_null.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code=None,
                model_name="null",
                url_suffix="null",
            ),
            _classification_row(
                run_id=run_exclude.id,
                project_id=1,
                url_hash=url_hash,
                article_type_code="form_news",
                model_name="exclude-me",
                url_suffix="exclude",
            ),
            _classification_row(
                run_id=run_other.id,
                project_id=2,
                url_hash=url_hash,
                article_type_code="form_list",
                model_name="other",
                url_suffix="other",
            ),
            _classification_row(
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
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "input_snapshot": {"normalized_domain": domain},
        "status": "succeeded",
    }
    row.update(overrides)
    return row


def _combo_task(
    run: SkeletonAnalysisRun, domain: str, article_type_code: str, **overrides
) -> dict:
    row = {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_code,
        "input_snapshot": {
            "normalized_domain": domain,
            "article_type_code": article_type_code,
        },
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
    tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "keep.example", "form_howto", status="succeeded"),
            _combo_task(run, "fail.example", "form_news", status="failed"),
        ],
    )
    assert repo.atomic_increment_after_classification(
        db,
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
                "run_id": run.id,
                "project_id": project_id,
                "tenant_id": tenant_id,
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_howto",
                "article_type_name": "攻略类",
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
    assert [g.normalized_domain for g in guides] == ["keep.example"]
    assert all(g.status == "succeeded" for g in guides)

    found = repo.get_current_succeeded_guide(
        db,
        project_id=1,
        source_id="keep.example",
        article_type_code="form_howto",
    )
    assert found is not None
    found_run, found_guide = found
    assert found_run.id == run.id
    assert found_guide.normalized_domain == "keep.example"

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
    found_run, found_guide = found
    assert found_run.id == previous.id
    assert found_guide.status == "succeeded"
