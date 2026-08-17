"""Task 10：skeleton repository 的 URL id 反查与 guide_json / llm_input_url_ids 持久化。

覆盖：
- ``list_url_classification_ids`` 按 run_id + url_hash 查 id；空 hashes 返回 {}；跨 run 隔离。
- ``insert_guides`` 写 guide_json / llm_input_url_ids roundtrip（配合 Task 3 列）；
  缺省时两列保持 NULL。
- finalize_run 与 guide 两字段共存（组合落库不变式）。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sqlalchemy import select

from app.geo_generate.models import SkeletonArticleGuide, SkeletonTask
from app.geo_generate.repositories import skeleton as repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo

WINDOW_START = datetime(2026, 7, 13)
WINDOW_END = datetime(2026, 8, 13)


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
