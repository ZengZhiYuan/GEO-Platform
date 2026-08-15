"""素材 API：创建确认、列表投影与删除联动同步 kb_rebuild。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.models import BrandKbItem, BrandKbRevision, BrandKbTask, BrandMaterial
from app.geo_generate.services.knowledge_md import render_knowledge_markdown
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.task_inputs import material_input_hash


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
def deleting_material_with_task(db, target_brand):
    material = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="deleting.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-DEL",
        status="deleting",
        content_hash="c" * 64,
        parsed_content="删除中素材",
    )
    db.add(material)
    db.flush()
    source_ids, input_hash = material_input_hash([])
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        trigger_id=material.id,
        source_material_ids=source_ids,
        input_hash=input_hash,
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


@pytest.mark.skip(
    reason="临时停用：删除素材后不再自动触发品牌知识重建（material_deleted），恢复后移除"
)
def test_delete_material_sync_rebuild_success(
    client, db, ready_materials, fake_oss, fake_llm
):
    victim, remaining = ready_materials
    body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleted"
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task is not None
    assert task.source_material_ids == [remaining.id]
    assert victim.id not in task.source_material_ids
    assert task.status == "success"
    assert task.task_type == "kb_rebuild"
    assert task.trigger_type == "material_deleted"
    assert task.completed_at is not None
    db.refresh(victim)
    assert victim.status == "deleted"
    assert victim.is_deleted is True
    assert victim.deleted_at is not None
    fake_oss.delete.assert_called_once_with(oss_id=victim.oss_id)
    fake_llm.generate_text.assert_called_once()
    assert "剩余素材全文：保留内容。" in fake_llm.generate_text.call_args.args[0].user_prompt
    items = db.scalars(select(BrandKbItem)).all()
    assert len(items) == len(KNOWLEDGE_TEMPLATE)
    assert all(item.status == "active" for item in items)


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已注释，恢复后移除"
)
def test_delete_last_material_skips_llm_and_clears_knowledge(
    client, db, ready_material, fake_oss, fake_llm
):
    body = client.delete(
        f"/api/geo-generate/projects/{ready_material.project_id}"
        f"/brand-kb/materials/{ready_material.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "deleted"
    assert body["data"]["accepted"] is True
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task.status == "success"
    assert task.source_material_ids == []
    fake_llm.generate_text.assert_not_called()
    fake_oss.delete.assert_called_once()
    items = db.scalars(select(BrandKbItem)).all()
    assert len(items) == len(KNOWLEDGE_TEMPLATE)
    assert all(item.status == "empty" for item in items)
    assert all(item.current_revision_id is None for item in items)


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已注释，恢复后移除"
)
def test_delete_last_material_cross_generation_same_empty_hash_clears_again(
    client, db, target_brand, fake_oss, fake_llm
):
    """删光后再建素材并归纳，再次删光不得复用历史 empty-hash success 而跳过清空。"""
    first = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="gen1.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-GEN1",
        status="ready",
        content_hash="a" * 64,
        parsed_content="第一代素材",
    )
    db.add(first)
    db.commit()
    db.refresh(first)

    first_body = client.delete(
        f"/api/geo-generate/projects/{first.project_id}/brand-kb/materials/{first.id}"
    ).json()
    assert first_body["data"]["status"] == "deleted"
    first_task_id = first_body["data"]["task_id"]
    assert all(item.status == "empty" for item in db.scalars(select(BrandKbItem)).all())

    second = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="gen2.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-GEN2",
        status="ready",
        content_hash="b" * 64,
        parsed_content="第二代素材全文",
    )
    db.add(second)
    db.commit()
    db.refresh(second)

    fake_llm.generate_text.reset_mock()
    fake_llm.generate_text.return_value = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {leaf.kb_key: f"AI-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE},
    )
    ai_body = client.post(
        f"/api/geo-generate/projects/{second.project_id}/brand-kb/ai-summaries",
        json={"material_ids": [second.id]},
    ).json()
    assert ai_body["code"] == 0
    assert ai_body["data"]["status"] == "success"
    assert all(item.status == "active" for item in db.scalars(select(BrandKbItem)).all())

    fake_llm.generate_text.reset_mock()
    fake_oss.delete.reset_mock()
    second_body = client.delete(
        f"/api/geo-generate/projects/{second.project_id}/brand-kb/materials/{second.id}"
    ).json()
    assert second_body["code"] == 0
    assert second_body["data"]["status"] == "deleted"
    assert second_body["data"]["task_id"] != first_task_id
    second_task = db.get(BrandKbTask, second_body["data"]["task_id"])
    assert second_task is not None
    assert second_task.status == "success"
    assert second_task.trigger_id == second.id
    assert second_task.source_material_ids == []
    fake_llm.generate_text.assert_not_called()
    fake_oss.delete.assert_called_once_with(oss_id=second.oss_id)
    items = db.scalars(select(BrandKbItem)).all()
    assert all(item.status == "empty" for item in items)
    assert all(item.current_revision_id is None for item in items)


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_llm_failure_sets_deletion_failed(
    client, db, ready_materials, fake_oss, fake_llm
):
    victim, _remaining = ready_materials
    before_revisions = db.scalar(select(func.count()).select_from(BrandKbRevision)) or 0
    fake_llm.generate_text.side_effect = GenerateLlmError("llm down")
    body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deletion_failed"
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task.status == "failed"
    assert task.error_message
    db.refresh(victim)
    assert victim.status == "deletion_failed"
    assert victim.is_deleted is False
    # ensure_template 可能补齐空项，但不得产生 ai 版本
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == before_revisions
    fake_oss.delete.assert_called_once()


def test_delete_material_oss_failure_keeps_ready(client, db, ready_material, failing_oss):
    response = client.delete(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/materials/{ready_material.id}"
    )
    db.refresh(ready_material)
    assert response.json()["code"] == 50221
    assert ready_material.status == "ready"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_deleting_pending_runs_to_deleted(
    client, db, deleting_material_with_task, fake_oss, fake_llm
):
    material, task = deleting_material_with_task
    fake_oss.delete.reset_mock()
    body = client.delete(
        f"/api/geo-generate/projects/{material.project_id}/brand-kb/materials/{material.id}"
    ).json()
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleted"
    assert body["data"]["task_id"] == task.id
    fake_oss.delete.assert_not_called()
    db.refresh(task)
    assert task.status == "success"
    fake_llm.generate_text.assert_not_called()


def test_delete_material_deleted_returns_accepted_false(client, deleted_material, fake_oss):
    body = client.delete(
        f"/api/geo-generate/projects/{deleted_material.project_id}"
        f"/brand-kb/materials/{deleted_material.id}"
    ).json()
    assert body["data"]["accepted"] is False
    assert body["data"]["status"] == "deleted"
    assert body["data"]["task_id"] is None
    fake_oss.delete.assert_not_called()


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_deletion_failed_retries_without_oss(
    client, db, deletion_failed_material, fake_oss, fake_llm
):
    body = client.delete(
        f"/api/geo-generate/projects/{deletion_failed_material.project_id}"
        f"/brand-kb/materials/{deletion_failed_material.id}"
    ).json()
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "deleted"
    fake_oss.delete.assert_not_called()
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task is not None
    assert task.trigger_type == "material_deleted"
    assert task.status == "success"
    db.refresh(deletion_failed_material)
    assert deletion_failed_material.status == "deleted"
    assert deletion_failed_material.is_deleted is True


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


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_reuses_pending_task_by_hash_and_runs(
    client, db, ready_materials, fake_oss, fake_llm
):
    first, second = ready_materials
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
    assert first_body["data"]["status"] == "deleted"
    db.refresh(preexisting)
    assert preexisting.status == "success"

    fake_oss.delete.reset_mock()
    fake_llm.generate_text.reset_mock()
    retry_body = client.delete(
        f"/api/geo-generate/projects/{first.project_id}/brand-kb/materials/{first.id}"
    ).json()
    assert retry_body["data"]["accepted"] is False
    assert retry_body["data"]["status"] == "deleted"
    fake_oss.delete.assert_not_called()
    fake_llm.generate_text.assert_not_called()


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_non_stale_rebuilding_returns_40943(
    client, db, target_brand, fake_oss, fake_llm
):
    material = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="busy.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-BUSY",
        status="deleting",
        content_hash="c" * 64,
        parsed_content="busy",
    )
    db.add(material)
    db.flush()
    source_ids, input_hash = material_input_hash([])
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="material_deleted",
        trigger_id=material.id,
        source_material_ids=source_ids,
        input_hash=input_hash,
        status="rebuilding",
        retry_count=0,
        updated_at=now_store(),
    )
    db.add(task)
    db.commit()

    response = client.delete(
        f"/api/geo-generate/projects/{material.project_id}/brand-kb/materials/{material.id}"
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40943
    fake_llm.generate_text.assert_not_called()
    fake_oss.delete.assert_not_called()
    db.refresh(material)
    assert material.status == "deleting"


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_llm_failure_then_retry_succeeds(
    client, db, ready_materials, fake_oss, fake_llm
):
    victim, _remaining = ready_materials
    fake_llm.generate_text.side_effect = GenerateLlmError("first fail")
    fail_body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert fail_body["data"]["status"] == "deletion_failed"
    failed_task_id = fail_body["data"]["task_id"]

    fake_llm.generate_text.side_effect = None
    fake_llm.generate_text.return_value = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {leaf.kb_key: f"AI-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE},
    )
    fake_oss.delete.reset_mock()
    ok_body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert ok_body["data"]["status"] == "deleted"
    assert ok_body["data"]["accepted"] is True
    assert ok_body["data"]["task_id"] != failed_task_id
    fake_oss.delete.assert_not_called()
    retry_task = db.get(BrandKbTask, ok_body["data"]["task_id"])
    assert retry_task.status == "success"
    assert retry_task.trigger_type == "material_deleted"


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
    from app.geo_generate.services.knowledge_base import FakeKnowledgeBaseClient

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
    from app.geo_generate.services.knowledge_base import KnowledgeBaseError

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


@pytest.mark.skip(
    reason="临时停用：删除素材后自动重建已暂停，恢复后移除"
)
def test_delete_material_clears_vector_before_kb_rebuild(
    client, db, ready_materials, fake_oss, fake_llm, fake_kb
):
    """有 vector_raw_id 时删除先 Fake.delete，再跑 kb_rebuild。"""
    victim, _remaining = ready_materials
    victim.vector_raw_id = "raw-to-clear"
    db.commit()

    body = client.delete(
        f"/api/geo-generate/projects/{victim.project_id}/brand-kb/materials/{victim.id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "deleted"
    assert len(fake_kb.delete_calls) == 1
    assert fake_kb.delete_calls[0].raw_id == "raw-to-clear"
    fake_llm.generate_text.assert_called_once()
    db.refresh(victim)
    assert victim.vector_raw_id is None


def test_delete_material_vector_delete_failure_skips_rebuild(
    client, db, ready_materials, fake_oss, fake_llm, fake_kb
):
    """向量 delete 失败 → deletion_failed，不调用 LLM / 不成功重构。"""
    from app.geo_generate.services.knowledge_base import KnowledgeBaseError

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


@pytest.mark.anyio
async def test_material_deleted_rebuild_failure_records_task_context(db, ready_material):
    from unittest.mock import AsyncMock

    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services.knowledge import execute_material_deleted_rebuild
    from app.geo_generate.services.llm import GenerateLlmError

    captured_contexts = []

    async def _failing_factory(context):
        captured_contexts.append(context)
        llm = AsyncMock()
        llm.generate_text.side_effect = GenerateLlmError("boom")
        return llm

    task = await execute_material_deleted_rebuild(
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


@pytest.mark.anyio
async def test_material_deleted_rebuild_llm_runs_outside_db_transaction(
    db, ready_material
):
    """删除重建路径同样走异步工厂：LLM 执行期间不得持有数据库事务。"""
    from unittest.mock import AsyncMock

    from app.geo_generate.services.knowledge import execute_material_deleted_rebuild
    from app.geo_generate.services.prompts import AI_SUMMARIZE_SYSTEM_PROMPT

    saw_open_txn = {"value": False}
    seen_prompts = []

    async def _generate_text(request, *, failure_context):
        if db.in_transaction():
            saw_open_txn["value"] = True
        seen_prompts.append(request.system_prompt)
        return render_knowledge_markdown(
            KNOWLEDGE_TEMPLATE,
            {leaf.kb_key: f"AI-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE},
        )

    llm = AsyncMock()
    llm.generate_text.side_effect = _generate_text
    llm.report_business_failure = AsyncMock()
    llm.aclose = AsyncMock()

    async def _factory(context):
        return llm

    task = await execute_material_deleted_rebuild(
        db,
        project_id=ready_material.project_id,
        brand_id=ready_material.brand_id,
        trigger_id=ready_material.id,
        source_material_ids=[ready_material.id],
        input_hash="e" * 64,
        llm_factory=_factory,
    )

    assert task.status == "success"
    llm.generate_text.assert_awaited_once()
    assert seen_prompts == [AI_SUMMARIZE_SYSTEM_PROMPT]
    assert saw_open_txn["value"] is False
