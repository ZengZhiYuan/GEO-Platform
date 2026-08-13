"""AI 归纳受理与统一处理任务查询 API 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.geo_generate.knowledge.template import KNOWLEDGE_TEMPLATE
from app.geo_generate.knowledge.models import BrandKbRevision
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.materials.models import BrandMaterial
from app.geo_generate.core.hashing import material_input_hash


@pytest.fixture
def three_ready_materials(db, target_brand):
    rows = []
    for idx, digest in enumerate(("a", "b", "c"), start=1):
        row = BrandMaterial(
            project_id=target_brand.project_id,
            brand_id=target_brand.id,
            name=f"ready-{idx}.pdf",
            material_type="pdf",
            file_size_bytes=10,
            oss_id=f"OSS-READY-{idx}",
            status="ready",
            content_hash=digest * 64,
        )
        db.add(row)
        rows.append(row)
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows


@pytest.fixture
def ready_material_with_hash(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="ready-hash.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-READY-HASH",
        status="ready",
        content_hash="e" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_ai_summary_uses_only_selected_ready_materials(
    client, db, three_ready_materials, fake_llm
):
    selected = three_ready_materials[:2]
    body = client.post(
        f"/api/geo-generate/projects/{selected[0].project_id}/brand-kb/ai-summaries",
        json={"material_ids": [selected[1].id, selected[0].id]},
    ).json()
    assert body["code"] == 0
    data = body["data"]
    assert data["accepted"] is True
    assert data["status"] == "success"
    assert data["source_material_ids"] == sorted(x.id for x in selected)
    task = db.get(BrandKbTask, data["task_id"])
    assert task.source_material_ids == sorted([x.id for x in selected])
    _, expected_hash = material_input_hash(selected)
    assert task.input_hash == expected_hash
    assert three_ready_materials[2].id not in task.source_material_ids
    assert task.trigger_type == "ai_summarize"
    assert task.task_type == "kb_rebuild"
    assert task.status == "success"
    assert task.retry_count == 0
    assert task.completed_at is not None
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == len(
        KNOWLEDGE_TEMPLATE
    )
    fake_llm.generate_text.assert_called_once()


def test_ai_summary_dedupes_same_materials_different_order(
    client, db, three_ready_materials, fake_llm
):
    project_id = three_ready_materials[0].project_id
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/ai-summaries"
    id_a, id_b = three_ready_materials[0].id, three_ready_materials[1].id
    first = client.post(path, json={"material_ids": [id_b, id_a]}).json()
    second = client.post(path, json={"material_ids": [id_a, id_b]}).json()
    assert first["data"]["status"] == "success"
    assert second["data"]["task_id"] == first["data"]["task_id"]
    assert second["data"]["status"] == "success"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 1
    # 第二次命中终态，不再调用 LLM
    assert fake_llm.generate_text.call_count == 1


def test_ai_summary_returns_existing_terminal_task(
    client, db, ready_material_with_hash, fake_llm
):
    path = (
        f"/api/geo-generate/projects/{ready_material_with_hash.project_id}"
        "/brand-kb/ai-summaries"
    )
    first = client.post(
        path, json={"material_ids": [ready_material_with_hash.id]}
    ).json()
    second = client.post(
        path, json={"material_ids": [ready_material_with_hash.id]}
    ).json()
    assert first["data"]["status"] == "success"
    assert second["data"]["task_id"] == first["data"]["task_id"]
    assert second["data"]["status"] == "success"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 1
    assert fake_llm.generate_text.call_count == 1


def test_ai_summary_allows_different_input_tasks(
    client, db, three_ready_materials, fake_llm
):
    project_id = three_ready_materials[0].project_id
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/ai-summaries"
    first = client.post(
        path, json={"material_ids": [three_ready_materials[0].id]}
    ).json()
    second = client.post(
        path, json={"material_ids": [three_ready_materials[1].id]}
    ).json()
    assert first["data"]["task_id"] != second["data"]["task_id"]
    assert first["data"]["status"] == "success"
    assert second["data"]["status"] == "success"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 2
    assert fake_llm.generate_text.call_count == 2


def test_get_kb_task_detail_includes_input_snapshot(client, sample_kb_task):
    body = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}"
        f"/kb-tasks/{sample_kb_task.id}"
    ).json()
    assert body["code"] == 0
    data = body["data"]
    assert data["source_material_ids"] == [1, 2]
    assert data["input_hash"] == "c" * 64
    assert data["id"] == sample_kb_task.id


def test_kb_task_list_still_omits_input_snapshot(client, sample_kb_task):
    body = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}/kb-tasks"
    ).json()
    item = body["data"]["items"][0]
    assert "source_material_ids" not in item
    assert "input_hash" not in item


def test_get_kb_task_rejects_unknown_or_cross_project(
    client, sample_kb_task, project_a
):
    assert project_a.id != sample_kb_task.project_id
    missing = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}/kb-tasks/999999"
    ).json()
    assert missing["code"] == 40400
    cross = client.get(
        f"/api/geo-generate/projects/{project_a.id}/kb-tasks/{sample_kb_task.id}"
    ).json()
    assert cross["code"] == 40400
