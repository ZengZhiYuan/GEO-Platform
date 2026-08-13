"""vectorize 执行器单测（FakeKnowledgeBaseClient，不连真实 KB）。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.materials.models import BrandMaterial
from app.geo_generate.competitors.models import CompetitorKb
from app.geo_generate.tasks import repo as kb_task_repo
from app.geo_generate.core.kb_client import (
    DocumentRef,
    FakeKnowledgeBaseClient,
    KnowledgeBaseError,
)
from app.geo_generate.core.hashing import canonical_sha256, sha256_text
from app.geo_generate.tasks.executor import (
    clear_material_vector,
    execute_competitor_vectorize,
    execute_material_vectorize,
    material_vector_input_hash,
)
from app.geo_monitoring.models import Brand, MonitorProject


class _FailIngestClient(FakeKnowledgeBaseClient):
    """delete 成功，ingest 抛错，用于替换失败规则。"""

    def ingest(self, doc):  # noqa: ANN001
        raise KnowledgeBaseError("kb ingest failed status=500 code=1 message=boom")


def _ready_material(
    db,
    *,
    content: str = "# 素材正文\n\n解析全文",
    vector_raw_id: str | None = None,
    name: str = "brief.md",
) -> BrandMaterial:
    project = MonitorProject(
        project_name="向量化素材项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌-向量",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.flush()
    material = BrandMaterial(
        project_id=project.id,
        brand_id=brand.id,
        name=name,
        material_type="markdown",
        file_size_bytes=64,
        oss_id="OSS-VEC-1",
        parsed_content=content,
        content_hash=sha256_text(content),
        status="ready",
        vector_raw_id=vector_raw_id,
        tenant_id=100,
    )
    db.add(material)
    db.commit()
    db.refresh(material)
    return material


def _competitor_kb(
    db,
    *,
    vector_content: str = "竞品名称：竞品X\n竞品描述：描述",
    vector_raw_id: str | None = None,
    is_deleted: bool = False,
) -> tuple[Brand, CompetitorKb]:
    project = MonitorProject(
        project_name="向量化竞品项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="竞品X",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.flush()
    kb = CompetitorKb(
        project_id=project.id,
        brand_id=brand.id,
        aliases=None,
        description="描述",
        url="https://comp-x.test",
        vector_content=vector_content,
        content_hash=sha256_text(vector_content),
        vector_raw_id=vector_raw_id,
        tenant_id=100,
        is_deleted=is_deleted,
        deleted_at=now_store() if is_deleted else None,
    )
    db.add(kb)
    db.commit()
    db.refresh(brand)
    db.refresh(kb)
    return brand, kb


def test_material_vector_input_hash_matches_spec():
    digest = material_vector_input_hash(12, "abcd" * 16)
    assert digest == canonical_sha256(
        {"material_id": 12, "content_hash": "abcd" * 16}
    )


def test_material_vectorize_ingest_without_old_id(db):
    material = _ready_material(db)
    client = FakeKnowledgeBaseClient()

    task = execute_material_vectorize(
        db,
        project_id=material.project_id,
        material_id=material.id,
        kb_client=client,
    )

    db.refresh(material)
    assert task.status == "success"
    assert task.task_type == "material_vectorize"
    assert task.trigger_type == "material_parsed"
    assert task.trigger_id == material.id
    assert task.source_material_ids == [material.id]
    assert task.retry_count == 0
    assert task.input_hash == material_vector_input_hash(
        material.id, material.content_hash
    )
    assert material.status == "ready"
    assert material.vector_raw_id == "fake-raw-1"
    assert len(client.delete_calls) == 0
    assert len(client.ingest_calls) == 1
    doc = client.ingest_calls[0]["doc"]
    assert doc.resource_type == "brand"
    assert doc.brand_key == str(material.brand_id)
    assert doc.content_markdown == material.parsed_content
    assert doc.tags["content_type"] == "material"
    assert doc.tags["project_id"] == str(material.project_id)
    assert doc.tags["material_id"] == str(material.id)
    assert doc.tags["content_hash"] == material.content_hash
    assert doc.tags["tenant_id"] == "100"
    assert "competitor_kb_id" not in doc.tags


def test_material_vectorize_replace_deletes_old_then_ingests(db):
    material = _ready_material(db, vector_raw_id="old-raw-9")
    client = FakeKnowledgeBaseClient()

    task = execute_material_vectorize(
        db,
        project_id=material.project_id,
        material_id=material.id,
        kb_client=client,
    )

    db.refresh(material)
    assert task.status == "success"
    assert material.vector_raw_id == "fake-raw-1"
    assert client.delete_calls == [
        DocumentRef(raw_id="old-raw-9", resource_type="brand")
    ]
    assert len(client.ingest_calls) == 1


def test_material_vectorize_ingest_fail_clears_old_id_keeps_ready(db):
    material = _ready_material(db, vector_raw_id="old-raw-gone")
    client = _FailIngestClient()

    task = execute_material_vectorize(
        db,
        project_id=material.project_id,
        material_id=material.id,
        kb_client=client,
    )

    db.refresh(material)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert task.error_message
    assert "kb ingest failed" in task.error_message
    assert material.status == "ready"
    assert material.vector_raw_id is None
    assert client.delete_calls == [
        DocumentRef(raw_id="old-raw-gone", resource_type="brand")
    ]
    assert client.ingest_calls == []


def test_competitor_vectorize_update_deletes_then_ingests(db):
    brand, kb = _competitor_kb(db, vector_raw_id="comp-old-1")
    pending = kb_task_repo.create_task(
        db,
        project_id=kb.project_id,
        brand_id=brand.id,
        task_type="competitor_vectorize",
        trigger_type="competitor_updated",
        trigger_id=kb.id,
        source_material_ids=[],
        input_hash=canonical_sha256(
            {
                "competitor_kb_id": kb.id,
                "content_hash": kb.content_hash,
                "is_deleted": False,
            }
        ),
        status="pending",
        retry_count=0,
    )
    db.commit()
    client = FakeKnowledgeBaseClient()

    task = execute_competitor_vectorize(
        db,
        project_id=kb.project_id,
        brand_id=brand.id,
        trigger_type="competitor_updated",
        kb_client=client,
    )

    db.refresh(kb)
    assert task.id == pending.id
    assert task.status == "success"
    assert task.source_material_ids == []
    assert task.retry_count == 0
    assert kb.vector_raw_id == "fake-raw-1"
    assert client.delete_calls == [
        DocumentRef(raw_id="comp-old-1", resource_type="competitor")
    ]
    assert len(client.ingest_calls) == 1
    doc = client.ingest_calls[0]["doc"]
    assert doc.resource_type == "competitor"
    assert doc.brand_key == str(brand.id)
    assert doc.content_markdown == kb.vector_content
    assert doc.tags["content_type"] == "competitor_kb"
    assert doc.tags["competitor_kb_id"] == str(kb.id)
    assert doc.tags["content_hash"] == kb.content_hash
    assert "material_id" not in doc.tags


def test_competitor_vectorize_delete_clears_remote_and_local_id(db):
    brand, kb = _competitor_kb(db, vector_raw_id="comp-del-1", is_deleted=True)
    client = FakeKnowledgeBaseClient()

    task = execute_competitor_vectorize(
        db,
        project_id=kb.project_id,
        brand_id=brand.id,
        trigger_type="competitor_deleted",
        kb_client=client,
    )

    db.refresh(kb)
    assert task.status == "success"
    assert task.trigger_type == "competitor_deleted"
    assert task.source_material_ids == []
    assert kb.vector_raw_id is None
    assert client.delete_calls == [
        DocumentRef(raw_id="comp-del-1", resource_type="competitor")
    ]
    assert client.ingest_calls == []


def test_competitor_vectorize_delete_without_id_skips_remote_delete(db):
    brand, kb = _competitor_kb(db, vector_raw_id=None, is_deleted=True)
    client = FakeKnowledgeBaseClient()

    task = execute_competitor_vectorize(
        db,
        project_id=kb.project_id,
        brand_id=brand.id,
        trigger_type="competitor_deleted",
        kb_client=client,
    )

    db.refresh(kb)
    assert task.status == "success"
    assert kb.vector_raw_id is None
    assert client.delete_calls == []
    assert client.ingest_calls == []


def test_material_vectorize_non_stale_vectorizing_does_not_double_run(db):
    material = _ready_material(db)
    input_hash = material_vector_input_hash(material.id, material.content_hash)
    existing = BrandKbTask(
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
    db.add(existing)
    db.commit()
    db.refresh(existing)
    client = FakeKnowledgeBaseClient()

    with pytest.raises(BusinessException) as exc:
        execute_material_vectorize(
            db,
            project_id=material.project_id,
            material_id=material.id,
            kb_client=client,
        )
    assert exc.value.code == 40943
    assert client.ingest_calls == []
    assert client.delete_calls == []
    db.refresh(existing)
    assert existing.status == "vectorizing"
    assert existing.completed_at is None


def test_material_vectorize_stale_vectorizing_reclaims_and_runs(db, monkeypatch):
    monkeypatch.setenv("GEO_GENERATE_VECTORIZE_STALE_SECONDS", "60")
    get_settings.cache_clear()
    try:
        material = _ready_material(db)
        input_hash = material_vector_input_hash(material.id, material.content_hash)
        stale_seconds = get_settings().GEO_GENERATE_VECTORIZE_STALE_SECONDS
        stale_at = now_store() - timedelta(seconds=stale_seconds + 1)
        existing = BrandKbTask(
            project_id=material.project_id,
            brand_id=material.brand_id,
            task_type="material_vectorize",
            trigger_type="material_parsed",
            trigger_id=material.id,
            source_material_ids=[material.id],
            input_hash=input_hash,
            status="vectorizing",
            retry_count=0,
            updated_at=stale_at,
        )
        db.add(existing)
        db.commit()
        existing.updated_at = stale_at
        db.add(existing)
        db.commit()
        db.refresh(existing)
        client = FakeKnowledgeBaseClient()

        task = execute_material_vectorize(
            db,
            project_id=material.project_id,
            material_id=material.id,
            kb_client=client,
        )

        assert task.id == existing.id
        assert task.status == "success"
        assert task.retry_count == 0
        assert len(client.ingest_calls) == 1
        db.refresh(material)
        assert material.vector_raw_id == "fake-raw-1"
    finally:
        get_settings.cache_clear()


def test_clear_material_vector_noop_without_id(db):
    material = _ready_material(db, vector_raw_id=None)
    client = FakeKnowledgeBaseClient()
    clear_material_vector(db, material=material, kb_client=client)
    assert client.delete_calls == []
    db.refresh(material)
    assert material.vector_raw_id is None


def test_clear_material_vector_deletes_and_clears_id(db):
    material = _ready_material(db, vector_raw_id="mat-clear-1")
    client = FakeKnowledgeBaseClient()
    clear_material_vector(db, material=material, kb_client=client)
    db.refresh(material)
    assert material.vector_raw_id is None
    assert client.delete_calls == [
        DocumentRef(raw_id="mat-clear-1", resource_type="brand")
    ]
