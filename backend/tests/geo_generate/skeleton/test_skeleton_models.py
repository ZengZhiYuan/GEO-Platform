from datetime import datetime

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)


def _seed_run(db, **overrides) -> SkeletonAnalysisRun:
    kwargs = dict(
        project_id=1,
        tenant_id=9,
        window_start=datetime(2026, 7, 9),
        window_end=datetime(2026, 8, 9),
        top_n=30,
    )
    kwargs.update(overrides)
    row = SkeletonAnalysisRun(**kwargs)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def skeleton_run(db):
    return _seed_run(db)


def test_run_has_classification_counters_and_tenant(db):
    row = _seed_run(db)
    assert row.status == "pending"
    assert row.url_total == row.url_classified == row.url_classification_failed == 0
    assert row.combo_failed == 0
    assert row.tenant_id == 9


def test_run_counter_check_rejects_combo_overflow(db):
    row = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=9,
        window_start=datetime(2026, 7, 9),
        window_end=datetime(2026, 8, 9),
        top_n=30,
        combo_total=1,
        combo_succeeded=1,
        combo_skipped=0,
        combo_failed=1,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()


def test_run_counter_check_allows_combo_failed_within_total(db):
    row = _seed_run(
        db,
        combo_total=3,
        combo_succeeded=1,
        combo_skipped=1,
        combo_failed=1,
    )
    assert row.combo_failed == 1
    assert row.combo_succeeded + row.combo_skipped + row.combo_failed == 3


def test_skeleton_task_kind_check_constraint(db):
    run = _seed_run(db, status="running")
    with pytest.raises(IntegrityError):
        db.execute(
            insert(SkeletonTask).values(
                run_id=run.id,
                project_id=run.project_id,
                tenant_id=run.tenant_id,
                kind="classification",
                normalized_domain="example.com",
                article_type_code="how_to",  # 分类 task 必须为 NULL
                input_snapshot={},
                status="pending",
                created_at=datetime(2026, 8, 13),
                updated_at=datetime(2026, 8, 13),
            )
        )
        db.flush()


def test_skeleton_task_combo_requires_article_type(db):
    run = _seed_run(db, status="running")
    row = SkeletonTask(
        run_id=run.id,
        project_id=run.project_id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="example.com",
        article_type_code=None,
        input_snapshot={},
        status="pending",
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.flush()


def test_skeleton_task_defaults_and_tenant(db):
    run = _seed_run(db, status="running")
    row = SkeletonTask(
        run_id=run.id,
        project_id=run.project_id,
        tenant_id=run.tenant_id,
        kind="classification",
        normalized_domain="example.com",
        input_snapshot={"normalized_domain": "example.com", "urls": []},
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    assert row.status == "pending"
    assert row.attempt_count == 0
    assert row.dispatch_attempt_count == 0
    assert row.article_type_code is None
    assert row.tenant_id == run.tenant_id
    assert row.error_summary is None


def test_skeleton_task_classification_partial_unique(db, skeleton_run):
    kwargs = dict(
        run_id=skeleton_run.id,
        project_id=1,
        tenant_id=9,
        kind="classification",
        normalized_domain="example.com",
        input_snapshot={},
        status="pending",
    )
    db.add(SkeletonTask(**kwargs))
    db.commit()
    db.add(SkeletonTask(**kwargs))
    with pytest.raises(IntegrityError):
        db.commit()


def test_skeleton_task_combo_partial_unique(db, skeleton_run):
    kwargs = dict(
        run_id=skeleton_run.id,
        project_id=1,
        tenant_id=9,
        kind="combo",
        normalized_domain="example.com",
        article_type_code="how_to",
        article_type_name="攻略类",
        input_snapshot={},
        status="pending",
    )
    db.add(SkeletonTask(**kwargs))
    db.commit()
    db.add(SkeletonTask(**kwargs))
    with pytest.raises(IntegrityError):
        db.commit()


def test_skeleton_task_indexes_and_kind_status_checks_exist():
    table = SkeletonTask.__table__
    index_names = {idx.name for idx in table.indexes}
    assert "uq_geo_skeleton_task_classification_domain" in index_names
    assert "uq_geo_skeleton_task_combo_domain_type" in index_names
    assert "ix_geo_skeleton_task_run_kind_status" in index_names
    assert "ix_geo_skeleton_task_dispatch_due" in index_names
    assert "ix_geo_skeleton_task_lease_due" in index_names
    assert "ix_geo_skeleton_task_tenant_project" in index_names
    check_names = {c.name for c in table.constraints if hasattr(c, "sqltext")}
    assert "ck_geo_skeleton_task_kind" in check_names
    assert "ck_geo_skeleton_task_article_type_by_kind" in check_names
    assert "ck_geo_skeleton_task_status" in check_names
    run_checks = {
        c.name for c in SkeletonAnalysisRun.__table__.constraints if hasattr(c, "sqltext")
    }
    assert "ck_geo_skeleton_analysis_run_counters" in run_checks


def test_fetch_success_requires_method(db, skeleton_run):
    row = SkeletonUrlClassification(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", url="https://example.com/a",
        normalized_url="https://example.com/a", url_hash="a" * 64,
        citation_count=1, fetch_status="succeeded", fetch_method=None,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()


def test_guide_unique_per_run_domain_type(db, skeleton_run):
    kwargs = dict(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
    )
    db.add(SkeletonArticleGuide(**kwargs)); db.commit()
    db.add(SkeletonArticleGuide(**kwargs))
    with pytest.raises(IntegrityError):
        db.commit()


def test_guide_json_roundtrip(db, skeleton_run):
    guide = SkeletonArticleGuide(
        run_id=skeleton_run.id, project_id=1,
        normalized_domain="example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
        guide_json={
            "schema_version": 1,
            "outline": [{"h1": "核心概念", "fills": [{"slot": "定义"}]}],
        },
        llm_input_url_ids=[11, 22, 33],
    )
    db.add(guide)
    db.commit()
    db.refresh(guide)
    assert guide.guide_json["schema_version"] == 1
    assert guide.guide_json["outline"][0]["h1"] == "核心概念"
    assert guide.llm_input_url_ids == [11, 22, 33]


def test_guide_llm_input_url_ids_roundtrip(db, skeleton_run):
    guide = SkeletonArticleGuide(
        run_id=skeleton_run.id, project_id=1,
        normalized_domain="example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
        guide_json={"schema_version": 1, "outline": []},
        llm_input_url_ids=[],
    )
    db.add(guide)
    db.commit()
    db.refresh(guide)
    assert guide.guide_json == {"schema_version": 1, "outline": []}
    assert guide.llm_input_url_ids == []


def test_guide_json_llm_input_url_ids_nullable_for_historical_rows(db, skeleton_run):
    # 历史行（已有 guide_markdown 但无 guide_json）允许两列保持 NULL，不回填
    guide = SkeletonArticleGuide(
        run_id=skeleton_run.id, project_id=1,
        normalized_domain="legacy.example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
        guide_markdown="# 旧版指南\n无结构化骨架",
    )
    db.add(guide)
    db.commit()
    db.refresh(guide)
    assert guide.guide_markdown == "# 旧版指南\n无结构化骨架"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
