from datetime import datetime

import pytest
from sqlalchemy import UniqueConstraint, insert
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from tests.geo_generate.skeleton.conftest import _seed_run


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
        tenant_id=run.tenant_id,
        kind="combo",
        analysis_dimension="source_type",
        normalized_domain="example.com",
        article_type_code=None,
        input_snapshot={},
        status="pending",
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.flush()


@pytest.mark.parametrize(
    ("dimension", "domain", "article_type"),
    [
        ("source_type", "example.com", "form_howto"),
        ("cross_source_type", None, "form_howto"),
        ("source_champion", "example.com", None),
        ("global_champion", None, None),
    ],
)
def test_skeleton_task_accepts_four_analysis_dimensions(
    db, skeleton_run, dimension, domain, article_type
):
    row = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension=dimension,
        normalized_domain=domain,
        article_type_code=article_type,
        input_snapshot={"dimension": dimension},
        status="pending",
    )
    db.add(row)
    db.commit()
    assert row.analysis_dimension == dimension


def test_skeleton_task_rejects_invalid_dimension_identity(db, skeleton_run):
    row = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension="cross_source_type",
        normalized_domain="example.com",
        article_type_code="form_howto",
        input_snapshot={},
        status="pending",
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.flush()


def test_skeleton_task_rejects_combo_without_analysis_dimension(db, skeleton_run):
    row = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension=None,
        normalized_domain="example.com",
        article_type_code="form_howto",
        input_snapshot={},
        status="pending",
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.flush()


def test_skeleton_task_dimension_indexes_exist():
    index_names = {idx.name for idx in SkeletonTask.__table__.indexes}
    assert "uq_geo_skeleton_task_source_type" in index_names
    assert "uq_geo_skeleton_task_cross_source_type" in index_names
    assert "uq_geo_skeleton_task_source_champion" in index_names
    assert "uq_geo_skeleton_task_global_champion" in index_names
    assert "ix_geo_skeleton_task_run_dimension_status" in index_names


def test_url_classification_and_guide_store_dimension_metadata(db, skeleton_run):
    url_row = SkeletonUrlClassification(
        run_id=skeleton_run.id,
        project_id=skeleton_run.project_id,
        tenant_id=skeleton_run.tenant_id,
        normalized_domain="example.com",
        url="https://example.com/a",
        normalized_url="https://example.com/a",
        url_hash="b" * 64,
        citation_count=3,
        prompt_coverage_count=2,
        run_coverage_count=1,
        source_score="72.500",
        source_score_breakdown={"version": "citation_score_v1"},
    )
    db.add(url_row)
    db.commit()
    assert url_row.prompt_coverage_count == 2
    assert str(url_row.source_score) == "72.500"

    task = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension="source_champion",
        normalized_domain="example.com",
        input_snapshot={},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        status="succeeded",
        selection_summary={"selection_reason": "top_ranked"},
    )
    db.add(guide)
    db.commit()
    assert guide.selection_summary["selection_reason"] == "top_ranked"


def test_skeleton_task_defaults_and_tenant(db):
    run = _seed_run(db, status="running")
    row = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="classification",
        normalized_domain="example.com",
        input_snapshot={"urls": []},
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
        tenant_id=9,
        kind="combo",
        analysis_dimension="source_type",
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
    assert "uq_geo_skeleton_task_source_type" in index_names
    assert "uq_geo_skeleton_task_cross_source_type" in index_names
    assert "uq_geo_skeleton_task_source_champion" in index_names
    assert "uq_geo_skeleton_task_global_champion" in index_names
    assert "ix_geo_skeleton_task_run_kind_status" in index_names
    assert "ix_geo_skeleton_task_dispatch_due" in index_names
    assert "ix_geo_skeleton_task_lease_due" in index_names
    assert "ix_geo_skeleton_task_tenant_project" not in index_names
    check_names = {c.name for c in table.constraints if hasattr(c, "sqltext")}
    assert "ck_geo_skeleton_task_kind" in check_names
    assert "ck_geo_skeleton_task_dimension_identity" in check_names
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


def _seed_combo_task(db, skeleton_run, *, domain: str = "example.com") -> SkeletonTask:
    task = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension="source_type",
        normalized_domain=domain,
        article_type_code="form_howto",
        article_type_name="攻略类",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def test_guide_json_roundtrip(db, skeleton_run):
    task = _seed_combo_task(db, skeleton_run)
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        status="succeeded",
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
    task = _seed_combo_task(db, skeleton_run)
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        status="succeeded",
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
    task = _seed_combo_task(db, skeleton_run, domain="legacy.example.com")
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        status="succeeded",
        guide_markdown="# 旧版指南\n无结构化骨架",
    )
    db.add(guide)
    db.commit()
    db.refresh(guide)
    assert guide.guide_markdown == "# 旧版指南\n无结构化骨架"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None


def test_guide_uses_unique_task_business_key_without_foreign_key():
    table = SkeletonArticleGuide.__table__
    assert "skeleton_task_id" in table.c
    assert table.c.skeleton_task_id.nullable is False
    assert not table.foreign_keys
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("skeleton_task_id",) in unique_columns
    assert ("run_id", "normalized_domain", "article_type_code") not in unique_columns


def test_guide_carries_immutable_run_id_without_foreign_key():
    """run_id 冗余自 task（创建即固定的批次归属），不建外键，配 (run_id, status) 索引。"""
    table = SkeletonArticleGuide.__table__
    assert "run_id" in table.c
    assert table.c.run_id.nullable is False
    assert not table.foreign_keys
    index_columns = {
        tuple(column.name for column in index.columns) for index in table.indexes
    }
    assert ("run_id", "status") in index_columns


def test_task_and_guide_drop_derivable_columns():
    assert "project_id" not in SkeletonTask.__table__.c
    guide_columns = set(SkeletonArticleGuide.__table__.c.keys())
    # run_id 自 0010 起作为不可变批次归属冗余回升，其余可推导列保持删除
    assert {
        "project_id", "normalized_domain", "site_name",
        "article_type_code", "article_type_name",
        "fetch_attempted", "fetch_skipped",
    }.isdisjoint(guide_columns)


def test_guide_second_insert_same_task_rejected_by_unique(db, skeleton_run):
    task = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
        analysis_dimension="source_type",
        normalized_domain="example.com",
        article_type_code="form_howto",
        article_type_name="攻略类",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    guide_kwargs = dict(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        status="succeeded",
        citation_count=3,
    )
    db.add(SkeletonArticleGuide(**guide_kwargs))
    db.commit()
    db.add(SkeletonArticleGuide(**guide_kwargs))
    with pytest.raises(IntegrityError):
        db.commit()
