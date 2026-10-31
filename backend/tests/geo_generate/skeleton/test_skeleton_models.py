from datetime import datetime

import pytest
from sqlalchemy import UniqueConstraint, insert
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
    SkeletonUrlContent,
)
from tests.geo_generate.skeleton.conftest import _seed_run


@pytest.fixture
def skeleton_run(db):
    return _seed_run(db)


def test_run_has_classification_counters_and_tenant(db):
    row = _seed_run(db)
    assert row.status == "pending"
    assert row.url_total == row.url_classified == row.url_classification_failed == 0
    assert row.url_fetch_succeeded == row.url_fetch_failed == 0
    assert row.combo_failed == 0
    assert row.tenant_id == 9


def test_run_counter_check_rejects_fetch_overflow(db):
    row = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=9,
        window_start=datetime(2026, 7, 9),
        window_end=datetime(2026, 8, 9),
        top_n=30,
        url_total=1,
        url_fetch_succeeded=2,
        url_fetch_failed=0,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()


def test_run_counter_check_rejects_classified_overflow_fetch(db):
    row = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=9,
        window_start=datetime(2026, 7, 9),
        window_end=datetime(2026, 8, 9),
        top_n=30,
        url_total=5,
        url_fetch_succeeded=2,
        url_fetch_failed=1,
        url_classified=3,
        url_classification_failed=0,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()


def test_run_counter_check_allows_classified_within_fetch(db):
    row = _seed_run(
        db,
        url_total=5,
        url_fetch_succeeded=3,
        url_fetch_failed=2,
        url_classified=2,
        url_classification_failed=1,
    )
    assert row.url_fetch_succeeded == 3
    assert row.url_classified + row.url_classification_failed == 3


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
    assert row.article_subtype_code == ""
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


def test_skeleton_task_combo_unique_includes_subtype(db, skeleton_run):
    """combo 唯一键含二级：同域名同一级、不同二级各自成组不撞；'' 与二级共存。"""
    base = dict(
        run_id=skeleton_run.id,
        tenant_id=9,
        kind="combo",
        normalized_domain="example.com",
        article_type_code="form_howto",
        article_type_name="攻略类",
        input_snapshot={},
        status="pending",
    )
    db.add(SkeletonTask(**base, article_subtype_code="guide_single_day"))
    db.add(SkeletonTask(**base, article_subtype_code="guide_multi_day"))
    db.add(SkeletonTask(**base, article_subtype_code=""))
    db.commit()
    # 同键再插必须唯一冲突
    db.add(SkeletonTask(**base, article_subtype_code="guide_single_day"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_skeleton_task_classification_requires_empty_subtype(db, skeleton_run):
    run = _seed_run(db, status="running")
    with pytest.raises(IntegrityError):
        db.execute(
            insert(SkeletonTask).values(
                run_id=run.id,
                tenant_id=run.tenant_id,
                kind="classification",
                normalized_domain="example.com",
                article_type_code=None,
                article_subtype_code="guide_single_day",  # 分类 task 必须 ''
                input_snapshot={},
                status="pending",
                created_at=datetime(2026, 8, 13),
                updated_at=datetime(2026, 8, 13),
            )
        )
        db.flush()


def test_skeleton_task_indexes_and_kind_status_checks_exist():
    table = SkeletonTask.__table__
    index_names = {idx.name for idx in table.indexes}
    assert "uq_geo_skeleton_task_classification_domain" in index_names
    assert "uq_geo_skeleton_task_combo_domain_type" in index_names
    assert "ix_geo_skeleton_task_run_kind_status" in index_names
    assert "ix_geo_skeleton_task_dispatch_due" in index_names
    assert "ix_geo_skeleton_task_lease_due" in index_names
    assert "ix_geo_skeleton_task_tenant_project" not in index_names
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


def _seed_combo_task(db, skeleton_run, *, domain: str = "example.com") -> SkeletonTask:
    task = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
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
        article_type_code="form_howto",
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
        article_type_code="form_howto",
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
        article_type_code="form_howto",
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
    # run_id / article_type_code 自 0010 / 0011 起作为不可变批次与叶子类型归属
    # 冗余回升（写入时从 task 推导），其余可推导列保持删除
    assert {
        "project_id", "normalized_domain", "site_name",
        "article_type_name",
        "fetch_attempted", "fetch_skipped",
    }.isdisjoint(guide_columns)


def test_guide_carries_leaf_type_columns(db, skeleton_run):
    """guide 冗余叶子类型（一级/二级），写入时从 task 推导，配叶子类型索引。"""
    table = SkeletonArticleGuide.__table__
    assert table.c.article_type_code.nullable is False
    assert table.c.article_subtype_code.nullable is False
    assert table.c.article_subtype_code.server_default is not None
    index_columns = {
        tuple(column.name for column in index.columns) for index in table.indexes
    }
    assert ("run_id", "article_type_code", "article_subtype_code") in index_columns


def test_skeleton_url_content_unique_per_project_url(db):
    table = SkeletonUrlContent.__table__
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("project_id", "url_hash") in unique_columns
    assert "fetch_method" in table.c
    assert "content_chars" in table.c
    assert "source_run_id" in table.c
    assert "fetched_at" in table.c


def test_skeleton_url_content_upsert_semantics(db):
    """同 (project_id, url_hash) 第二行插入冲突：缓存行按 URL 唯一。"""
    row = SkeletonUrlContent(
        project_id=1,
        tenant_id=9,
        url_hash="h" * 64,
        url="https://example.com/a",
        normalized_url="https://example.com/a",
        content="正文一",
        content_chars=3,
        fetch_method="trafilatura",
        source_run_id=1,
        fetched_at=datetime(2026, 8, 20, 12, 0, 0),
    )
    db.add(row)
    db.commit()
    db.add(
        SkeletonUrlContent(
            project_id=1,
            tenant_id=9,
            url_hash="h" * 64,
            url="https://example.com/a",
            normalized_url="https://example.com/a",
            content="正文二",
            content_chars=3,
            fetch_method="cache",
            source_run_id=2,
            fetched_at=datetime(2026, 8, 21, 12, 0, 0),
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()


def test_run_and_guide_carry_analysis_columns_default_null(db, skeleton_run):
    """run.analysis_reason 与 guide.analysis_evidence 可空、默认 NULL（历史行不回填）。"""
    from sqlalchemy import Text as SAText

    assert "analysis_reason" in SkeletonAnalysisRun.__table__.c
    assert SkeletonAnalysisRun.__table__.c.analysis_reason.nullable is True
    assert isinstance(SkeletonAnalysisRun.__table__.c.analysis_reason.type, SAText)

    assert "analysis_evidence" in SkeletonArticleGuide.__table__.c
    assert SkeletonArticleGuide.__table__.c.analysis_evidence.nullable is True

    task = _seed_combo_task(db, skeleton_run)
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        article_type_code="form_howto",
        status="succeeded",
    )
    db.add(guide)
    db.commit()
    db.refresh(guide)
    assert guide.analysis_evidence is None
    assert skeleton_run.analysis_reason is None


def test_skeleton_task_kind_allows_run_analysis(db, skeleton_run):
    """run_analysis task：domain 空串、一级 NULL、二级空串，可正常插入。"""
    row = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="run_analysis",
        normalized_domain="",
        article_type_code=None,
        article_subtype_code="",
        input_snapshot={"schema_version": 1},
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    assert row.kind == "run_analysis"
    assert row.normalized_domain == ""
    assert row.article_type_code is None
    assert row.article_subtype_code == ""


def test_run_analysis_task_requires_empty_domain_and_null_type(db, skeleton_run):
    """run_analysis 违反 domain 空串 / 一级 NULL / 二级空串约束时拒绝。"""
    bad_domain = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="run_analysis",
        normalized_domain="example.com",
        article_type_code=None,
        article_subtype_code="",
        input_snapshot={},
        status="pending",
    )
    db.add(bad_domain)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    bad_type = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="run_analysis",
        normalized_domain="",
        article_type_code="form_howto",
        article_subtype_code="",
        input_snapshot={},
        status="pending",
    )
    db.add(bad_type)
    with pytest.raises(IntegrityError):
        db.flush()


def _seed_run_analysis_task(db, skeleton_run) -> SkeletonTask:
    row = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="run_analysis",
        normalized_domain="",
        article_type_code=None,
        article_subtype_code="",
        input_snapshot={"schema_version": 1},
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_run_analysis_task_unique_per_run(db, skeleton_run):
    """同 run 只允许一条未软删 run_analysis task；软删后可再插。"""
    _seed_run_analysis_task(db, skeleton_run)
    db.add(
        SkeletonTask(
            run_id=skeleton_run.id,
            tenant_id=skeleton_run.tenant_id,
            kind="run_analysis",
            normalized_domain="",
            article_type_code=None,
            article_subtype_code="",
            input_snapshot={},
            status="pending",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()
    existing = (
        db.query(SkeletonTask)
        .filter(
            SkeletonTask.run_id == skeleton_run.id,
            SkeletonTask.kind == "run_analysis",
        )
        .one()
    )
    existing.is_deleted = True
    db.commit()

    replacement = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="run_analysis",
        normalized_domain="",
        article_type_code=None,
        article_subtype_code="",
        input_snapshot={},
        status="pending",
    )
    db.add(replacement)
    db.commit()
    db.refresh(replacement)
    assert replacement.id != existing.id


def test_run_analysis_task_partial_unique_index_exists():
    index_names = {idx.name for idx in SkeletonTask.__table__.indexes}
    assert "uq_geo_skeleton_task_run_analysis" in index_names


def test_guide_second_insert_same_task_rejected_by_unique(db, skeleton_run):
    task = SkeletonTask(
        run_id=skeleton_run.id,
        tenant_id=skeleton_run.tenant_id,
        kind="combo",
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
        article_type_code="form_howto",
        status="succeeded",
        citation_count=3,
    )
    db.add(SkeletonArticleGuide(**guide_kwargs))
    db.commit()
    db.add(SkeletonArticleGuide(**guide_kwargs))
    with pytest.raises(IntegrityError):
        db.commit()
