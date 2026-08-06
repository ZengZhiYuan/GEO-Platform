"""作用域校验、输入哈希与非终态查重服务测试。"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from app.core.exceptions import BusinessException
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.services.kb_tasks import find_non_terminal_task
from app.geo_generate.services.scope import require_brand, require_target_brand
from app.geo_generate.services.task_inputs import (
    canonical_sha256,
    material_input_hash,
    sha256_text,
)


def test_require_target_brand_rejects_cross_tenant(db, auth_context, project_a):
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        require_target_brand(db, project_a.id)
    assert exc.value.code == 40400


def test_require_target_brand_returns_active_target(db, auth_context, project_a):
    auth_context(tenant_id=100)
    brand = require_target_brand(db, project_a.id)
    assert brand.project_id == project_a.id
    assert brand.brand_type == "target"
    assert brand.status == "active"


def test_require_brand_rejects_type_mismatch(db, auth_context, target_brand):
    auth_context(tenant_id=100)
    with pytest.raises(BusinessException) as exc:
        require_brand(
            db,
            target_brand.project_id,
            target_brand.id,
            brand_type="competitor",
        )
    assert exc.value.code == 40400


def test_require_brand_rejects_wrong_project(db, auth_context, target_brand, project_a):
    auth_context(tenant_id=100)
    with pytest.raises(BusinessException) as exc:
        require_brand(
            db,
            project_a.id,
            target_brand.id,
            brand_type="target",
        )
    assert exc.value.code == 40400


def test_require_brand_returns_matching_brand(db, auth_context, target_brand):
    auth_context(tenant_id=100)
    brand = require_brand(
        db,
        target_brand.project_id,
        target_brand.id,
        brand_type="target",
    )
    assert brand.id == target_brand.id


def test_require_brand_rejects_deleted_brand(db, auth_context, target_brand):
    auth_context(tenant_id=100)
    target_brand.is_deleted = True
    db.add(target_brand)
    db.commit()
    with pytest.raises(BusinessException) as exc:
        require_brand(
            db,
            target_brand.project_id,
            target_brand.id,
            brand_type="target",
        )
    assert exc.value.code == 40400


def test_material_input_hash_is_sorted_and_stable():
    materials = [
        SimpleNamespace(id=2, content_hash="b" * 64),
        SimpleNamespace(id=1, content_hash="a" * 64),
    ]
    ids, digest = material_input_hash(materials)
    assert ids == [1, 2]
    assert digest == canonical_sha256(
        [
            {"material_id": 1, "content_hash": "a" * 64},
            {"material_id": 2, "content_hash": "b" * 64},
        ]
    )


def test_sha256_text_is_utf8_digest():
    assert sha256_text("你好") == hashlib.sha256("你好".encode("utf-8")).hexdigest()


def test_find_non_terminal_task_matches_five_dims(db, target_brand):
    input_hash = "a" * 64
    existing = kb_task_repo.create_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        input_hash=input_hash,
        source_material_ids=[1],
        status="pending",
    )
    kb_task_repo.create_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        input_hash="b" * 64,
        source_material_ids=[2],
        status="pending",
    )
    db.commit()

    found = find_non_terminal_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        input_hash=input_hash,
    )
    assert found is not None
    assert found.id == existing.id


def test_find_non_terminal_task_ignores_terminal_and_deleted(db, target_brand):
    input_hash = "d" * 64
    kb_task_repo.create_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash=input_hash,
        source_material_ids=[],
        status="success",
    )
    deleted = kb_task_repo.create_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash=input_hash,
        source_material_ids=[],
        status="pending",
    )
    deleted.is_deleted = True
    db.add(deleted)
    db.commit()

    found = find_non_terminal_task(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash=input_hash,
    )
    assert found is None
