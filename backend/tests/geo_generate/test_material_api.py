"""素材 API：创建确认、列表投影与删除联动同步 kb_rebuild。"""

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
        name="victim.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-VICTIM",
        status="ready",
        content_hash="a" * 64,
        parsed_content="待删素材全文",
    )
    remaining = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="remaining.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-REMAIN",
        status="ready",
        content_hash="b" * 64,
        parsed_content="剩余素材全文：保留内容。",
    )
    db.add_all([victim, remaining])
    db.commit()
    db.refresh(victim)
    db.refresh(remaining)
    return victim, remaining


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
    assert row.parsed_content is None
    assert row.brand_id == target_brand.id
    fake_oss.confirm_batch.assert_called_once_with(
        bindings=[(str(row.id), "OSS-M-1")]
    )
    fake_oss.confirm.assert_not_called()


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


def test_material_list_includes_oss_id_omits_content_fields(client, ready_material):
    body = client.get(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/materials"
    ).json()
    item = body["data"]["items"][0]
    assert item["oss_id"] == ready_material.oss_id
    assert "parsed_content" not in item
    assert "content_hash" not in item
    assert "source_url" not in item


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


def test_delete_material_oss_failure_keeps_ready(client, db, ready_material, failing_oss):
    response = client.delete(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/materials/{ready_material.id}"
    )
    db.refresh(ready_material)
    assert response.json()["code"] == 50221
    assert ready_material.status == "ready"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_delete_material_deleted_returns_accepted_false(client, deleted_material, fake_oss):
    body = client.delete(
        f"/api/geo-generate/projects/{deleted_material.project_id}"
        f"/brand-kb/materials/{deleted_material.id}"
    ).json()
    assert body["data"]["accepted"] is False
    assert body["data"]["status"] == "deleted"
    assert body["data"]["task_id"] is None
    fake_oss.delete.assert_not_called()


def test_delete_material_rejects_non_ready(client, pending_material):
    body = client.delete(
        f"/api/geo-generate/projects/{pending_material.project_id}"
        f"/brand-kb/materials/{pending_material.id}"
    ).json()
    assert body["code"] == 40941


def test_delete_material_used_enters_deleting_like_ready(
    client, db, target_brand, fake_oss
):
    """used 删除受理与 ready 同路径：OSS 删除 → deleting → deleted。"""
    material = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="used.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-USED",
        status="used",
        content_hash="u" * 64,
        parsed_content="已使用素材",
    )
    db.add(material)
    db.commit()
    db.refresh(material)

    body = client.delete(
        f"/api/geo-generate/projects/{material.project_id}"
        f"/brand-kb/materials/{material.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleted"
    assert body["data"]["task_id"] is None
    fake_oss.delete.assert_called_once_with(oss_id="OSS-USED")
    db.refresh(material)
    assert material.status == "deleted"
    assert material.is_deleted is True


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


def test_parse_material_stamps_updated_by(db, parse_failed_material, auth_context):
    """解析是更新路径：仅刷新 updated_by，不覆盖 created_by / tenant_id。"""
    from app.geo_generate.services import materials as material_service
    from app.geo_generate.services.knowledge.client import FakeKnowledgeBaseClient

    auth_context(tenant_id=100, actor_id=1001)
    row = material_service.parse_material(
        db,
        project_id=parse_failed_material.project_id,
        material_id=parse_failed_material.id,
        content=b"hello parse content",
        kb_client=FakeKnowledgeBaseClient(),
    )
    assert row.updated_by == 1001


@pytest.fixture
def pending_txt_for_vectorize(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="vectorize.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-VEC-PARSE",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_parse_material_api_vectorizes_on_ready(
    client, db, pending_txt_for_vectorize, fake_kb
):
    """解析成功后同步 material_vectorize 终态，Fake.ingest 落库 vector_raw_id。"""
    material = pending_txt_for_vectorize
    body = client.post(
        f"/api/geo-generate/projects/{material.project_id}"
        f"/brand-kb/materials/{material.id}/parse",
        files={"file": ("vectorize.txt", b"hello parse content", "text/plain")},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"

    db.refresh(material)
    assert material.status == "ready"
    assert material.vector_raw_id is not None
    assert len(fake_kb.ingest_calls) == 1

    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.trigger_type == "material_parsed",
            BrandKbTask.trigger_id == material.id,
        )
    ).one()
    assert task.task_type == "material_vectorize"
    assert task.status == "success"
    assert task.completed_at is not None


def test_parse_material_api_ingest_failure_keeps_ready(
    client, db, pending_txt_for_vectorize, fake_kb
):
    """向量 ingest 失败：素材仍 ready，任务 failed。"""
    from app.geo_generate.services.knowledge.client import KnowledgeBaseError

    material = pending_txt_for_vectorize

    def _boom(doc):  # noqa: ANN001
        raise KnowledgeBaseError("kb ingest failed")

    fake_kb.ingest = _boom  # type: ignore[method-assign]

    body = client.post(
        f"/api/geo-generate/projects/{material.project_id}"
        f"/brand-kb/materials/{material.id}/parse",
        files={"file": ("vectorize.txt", b"hello parse content", "text/plain")},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"

    db.refresh(material)
    assert material.status == "ready"
    assert material.vector_raw_id is None

    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.trigger_type == "material_parsed",
            BrandKbTask.trigger_id == material.id,
        )
    ).one()
    assert task.status == "failed"


def test_parse_skips_vectorize_when_non_stale_vectorizing(
    client, db, pending_txt_for_vectorize, fake_kb
):
    """已有未超时 vectorizing 时解析仍返回 ready，不二次 ingest（SPEC §3.5）。"""
    from app.core.timezone import now_store
    from app.geo_generate.services.task_inputs import sha256_text
    from app.geo_generate.services.vectorize import material_vector_input_hash

    material = pending_txt_for_vectorize
    content = b"hello parse content"
    content_hash = sha256_text(content.decode("utf-8"))
    input_hash = material_vector_input_hash(material.id, content_hash)
    db.add(
        BrandKbTask(
            project_id=material.project_id,
            brand_id=material.brand_id,
            task_type="material_vectorize",
            trigger_type="material_parsed",
            trigger_id=material.id,
            source_material_ids=[material.id],
            input_hash=input_hash,
            status="vectorizing",
            retry_count=0,
            updated_at=now_store(),
        )
    )
    db.commit()
    ingest_before = len(fake_kb.ingest_calls)

    body = client.post(
        f"/api/geo-generate/projects/{material.project_id}"
        f"/brand-kb/materials/{material.id}/parse",
        files={"file": ("vectorize.txt", content, "text/plain")},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    db.refresh(material)
    assert material.status == "ready"
    assert len(fake_kb.ingest_calls) == ingest_before
    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.trigger_type == "material_parsed",
            BrandKbTask.input_hash == input_hash,
        )
    ).one()
    assert task.status == "vectorizing"


def test_delete_material_vector_delete_failure_skips_rebuild(
    client, db, ready_materials, fake_oss, fake_llm, fake_kb
):
    """向量 delete 失败 → deletion_failed，不调用 LLM / 不成功重构。"""
    from app.geo_generate.services.knowledge.client import KnowledgeBaseError

    victim, _remaining = ready_materials
    victim.vector_raw_id = "raw-fail-delete"
    db.commit()

    def _boom(ref):  # noqa: ANN001
        raise KnowledgeBaseError("kb delete failed")

    fake_kb.delete = _boom  # type: ignore[method-assign]

    body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deletion_failed"
    fake_llm.generate_text.assert_not_called()
    db.refresh(victim)
    assert victim.status == "deletion_failed"
    assert victim.vector_raw_id == "raw-fail-delete"
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(
                BrandKbTask.trigger_type == "material_deleted",
                BrandKbTask.trigger_id == victim.id,
            )
        )
        == 0
    )


def test_material_deleted_rebuild_failure_records_task_context(db, ready_material):
    from unittest.mock import Mock

    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services.knowledge.service import execute_material_deleted_rebuild
    from app.geo_generate.services.llm import GenerateLlmError

    captured_contexts = []

    def _failing_factory(context):
        captured_contexts.append(context)
        llm = Mock()
        llm.generate_text.side_effect = GenerateLlmError("boom")
        return llm

    task = execute_material_deleted_rebuild(
        db,
        project_id=ready_material.project_id,
        brand_id=ready_material.brand_id,
        trigger_id=ready_material.id,
        source_material_ids=[ready_material.id],
        input_hash="d" * 64,
        llm_factory=_failing_factory,
    )

    assert task.status == "failed"
    assert len(captured_contexts) == 1
    context = captured_contexts[0]
    assert context.source is LLMFailureSource.GEO_GENERATE_MATERIAL_DELETE_REBUILD
    assert context.biz_type == "brand_kb_task"
    assert context.biz_id == str(task.id)
    assert context.project_id == ready_material.project_id
    assert context.tenant_id == task.tenant_id
