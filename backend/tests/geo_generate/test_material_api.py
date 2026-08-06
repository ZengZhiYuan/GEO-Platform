"""素材 API：创建确认、列表投影、解析重试与删除受理。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.geo_generate.models import BrandKbTask, BrandMaterial


@pytest.fixture
def other_project(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(project_name="其他项目", status="active", tenant_id=100)
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="其他目标品牌",
        brand_type="target",
        status="active",
    )
    db.add(brand)
    db.commit()
    db.refresh(project)
    return project


@pytest.fixture
def ready_materials(db, target_brand):
    victim = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="victim.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-VICTIM",
        status="ready",
        content_hash="a" * 64,
    )
    remaining = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="remaining.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-REMAIN",
        status="ready",
        content_hash="b" * 64,
    )
    db.add_all([victim, remaining])
    db.commit()
    db.refresh(victim)
    db.refresh(remaining)
    return victim, remaining


@pytest.fixture
def deleting_material_with_task(db, target_brand):
    material = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="deleting.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-DEL",
        status="deleting",
        content_hash="c" * 64,
    )
    db.add(material)
    db.flush()
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        trigger_id=material.id,
        source_material_ids=[],
        input_hash="d" * 64,
        status="pending",
        retry_count=0,
    )
    db.add(task)
    db.commit()
    db.refresh(material)
    db.refresh(task)
    return material, task


@pytest.fixture
def deleted_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="deleted.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-GONE",
        status="deleted",
        content_hash="e" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def deletion_failed_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="failed.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-FAIL",
        status="deletion_failed",
        content_hash="f" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def pending_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="pending.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-PEND",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_create_material_confirms_oss(client, db, target_brand, fake_oss):
    response = client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/materials",
        json={
            "name": "brand.pdf",
            "material_type": "pdf",
            "file_size_bytes": 1024,
            "oss_id": "OSS-M-1",
            "source_url": None,
        },
    )
    assert response.json()["code"] == 0
    row = db.scalar(select(BrandMaterial))
    assert row.status == "pending"
    assert row.brand_id == target_brand.id
    fake_oss.confirm.assert_called_once_with(biz_id=str(row.id), oss_id="OSS-M-1")


def test_create_material_strips_name_and_oss_id(client, db, target_brand, fake_oss):
    body = client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/materials",
        json={
            "name": "  brand.pdf  ",
            "material_type": "pdf",
            "file_size_bytes": 1,
            "oss_id": "  OSS-M-2  ",
            "source_url": None,
        },
    ).json()
    assert body["code"] == 0
    row = db.scalar(select(BrandMaterial).where(BrandMaterial.oss_id == "OSS-M-2"))
    assert row.name == "brand.pdf"


def test_material_list_omits_parsed_content(client, ready_material):
    body = client.get(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/materials"
    ).json()
    item = body["data"]["items"][0]
    assert "parsed_content" not in item
    assert "oss_id" not in item
    assert "content_hash" not in item


def test_material_detail_includes_content_fields(client, ready_material):
    body = client.get(
        f"/api/geo-generate/projects/{ready_material.project_id}"
        f"/brand-kb/materials/{ready_material.id}"
    ).json()
    data = body["data"]
    assert "parsed_content" in data
    assert "oss_id" in data
    assert "content_hash" in data
    assert "source_url" in data


def test_material_detail_rejects_cross_project(client, ready_material, other_project):
    body = client.get(
        f"/api/geo-generate/projects/{other_project.id}"
        f"/brand-kb/materials/{ready_material.id}"
    ).json()
    assert body["code"] == 40400


def test_delete_material_excludes_deleted_material(client, db, ready_materials, fake_oss):
    victim, remaining = ready_materials
    body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "deleting"
    assert body["data"]["accepted"] is True
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task.source_material_ids == [remaining.id]
    assert victim.id not in task.source_material_ids
    assert task.status == "pending"
    assert task.task_type == "kb_rebuild"
    assert task.trigger_type == "material_deleted"
    fake_oss.delete.assert_called_once_with(oss_id=victim.oss_id)


def test_delete_material_oss_failure_keeps_ready(client, db, ready_material, failing_oss):
    response = client.delete(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/materials/{ready_material.id}"
    )
    db.refresh(ready_material)
    assert response.json()["code"] == 50221
    assert ready_material.status == "ready"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_delete_material_idempotent_when_deleting(
    client, db, deleting_material_with_task, fake_oss
):
    material, task = deleting_material_with_task
    fake_oss.delete.reset_mock()
    body = client.delete(
        f"/api/geo-generate/projects/{material.project_id}/brand-kb/materials/{material.id}"
    ).json()
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleting"
    assert body["data"]["task_id"] == task.id
    fake_oss.delete.assert_not_called()


def test_delete_material_deleted_returns_accepted_false(client, deleted_material, fake_oss):
    body = client.delete(
        f"/api/geo-generate/projects/{deleted_material.project_id}"
        f"/brand-kb/materials/{deleted_material.id}"
    ).json()
    assert body["data"]["accepted"] is False
    assert body["data"]["status"] == "deleted"
    assert body["data"]["task_id"] is None
    fake_oss.delete.assert_not_called()


def test_delete_material_deletion_failed_rebuilds_task_without_oss(
    client, db, deletion_failed_material, fake_oss
):
    body = client.delete(
        f"/api/geo-generate/projects/{deletion_failed_material.project_id}"
        f"/brand-kb/materials/{deletion_failed_material.id}"
    ).json()
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleting"
    fake_oss.delete.assert_not_called()
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task is not None
    assert task.trigger_type == "material_deleted"


def test_delete_material_rejects_non_ready(client, pending_material):
    body = client.delete(
        f"/api/geo-generate/projects/{pending_material.project_id}"
        f"/brand-kb/materials/{pending_material.id}"
    ).json()
    assert body["code"] == 40941


def test_delete_material_idempotent_when_task_reused_by_hash(
    client, db, ready_materials, fake_oss
):
    """首次删除复用同 input_hash 任务后，deleting 重入仍应返回该 task_id。"""
    first, second = ready_materials
    # 预先创建与「删 first 后剩余 second」相同快照的任务（trigger_id 指向无关 ID）
    from app.geo_generate.services.task_inputs import material_input_hash

    source_ids, input_hash = material_input_hash([second])
    preexisting = BrandKbTask(
        project_id=first.project_id,
        brand_id=first.brand_id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        trigger_id=999999,
        source_material_ids=source_ids,
        input_hash=input_hash,
        status="pending",
        retry_count=0,
    )
    db.add(preexisting)
    db.commit()
    db.refresh(preexisting)

    first_body = client.delete(
        f"/api/geo-generate/projects/{first.project_id}/brand-kb/materials/{first.id}"
    ).json()
    assert first_body["data"]["task_id"] == preexisting.id

    fake_oss.delete.reset_mock()
    retry_body = client.delete(
        f"/api/geo-generate/projects/{first.project_id}/brand-kb/materials/{first.id}"
    ).json()
    assert retry_body["data"]["accepted"] is True
    assert retry_body["data"]["status"] == "deleting"
    assert retry_body["data"]["task_id"] == preexisting.id
    fake_oss.delete.assert_not_called()


@pytest.fixture
def parse_failed_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="failed-parse.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-PARSE-FAIL",
        status="parse_failed",
        error_message="boom",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def fake_download_bytes(client):
    """parse-retry 同步终态路径：注入可返回文本字节的下载函数。"""
    from unittest.mock import Mock

    from app.geo_generate.api.deps import get_material_downloader
    from app.main import app

    downloader = Mock(return_value=b"retry content")
    app.dependency_overrides[get_material_downloader] = lambda: downloader
    return downloader


def test_parse_retry_success(client, db, parse_failed_material, fake_download_bytes):
    body = client.post(
        f"/api/geo-generate/projects/{parse_failed_material.project_id}"
        f"/brand-kb/materials/{parse_failed_material.id}/parse-retry"
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert body["data"]["error_message"] is None
    assert body["data"]["parsed_content"] == "retry content"
    db.refresh(parse_failed_material)
    assert parse_failed_material.status == "ready"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_parse_retry_rejects_non_failed(client, ready_material):
    body = client.post(
        f"/api/geo-generate/projects/{ready_material.project_id}"
        f"/brand-kb/materials/{ready_material.id}/parse-retry"
    ).json()
    assert body["code"] == 40941


def test_parse_retry_rejects_cross_project(client, parse_failed_material, other_project):
    body = client.post(
        f"/api/geo-generate/projects/{other_project.id}"
        f"/brand-kb/materials/{parse_failed_material.id}/parse-retry"
    ).json()
    assert body["code"] == 40400


def test_create_material_stamps_audit_fields(db, target_brand, auth_context):
    """鉴权开启时创建素材写入 tenant_id / created_by / updated_by（SPEC §4.1）。"""
    from unittest.mock import Mock

    from app.geo_generate.schemas.materials import MaterialCreate
    from app.geo_generate.services import materials as material_service

    auth_context(tenant_id=100, actor_id=1001)
    confirmer = Mock()
    row = material_service.create_material(
        db,
        target_brand.project_id,
        MaterialCreate(
            name="audit.pdf",
            material_type="pdf",
            file_size_bytes=1,
            oss_id="OSS-AUDIT-M",
            source_url=None,
        ),
        confirmer=confirmer,
    )
    assert row.tenant_id == 100
    assert row.created_by == 1001
    assert row.updated_by == 1001


def test_retry_parse_stamps_updated_by(db, parse_failed_material, auth_context):
    """解析重试是更新路径：仅刷新 updated_by，不覆盖 created_by / tenant_id。"""
    from app.geo_generate.services import materials as material_service

    auth_context(tenant_id=100, actor_id=1001)
    row = material_service.retry_parse(
        db,
        project_id=parse_failed_material.project_id,
        material_id=parse_failed_material.id,
    )
    assert row.updated_by == 1001
