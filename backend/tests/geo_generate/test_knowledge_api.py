"""品牌知识整份 Markdown 读写与 AI 归纳受理 API 测试。"""

import pytest
from sqlalchemy import func, select

from app.geo_generate.knowledge.template import KNOWLEDGE_TEMPLATE, KnowledgeTemplateLeaf
from app.geo_generate.knowledge.models import BrandKbItem, BrandKbRevision
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.materials.models import BrandMaterial
from app.geo_generate.knowledge.markdown import render_knowledge_markdown

_FULL_CONTENT_BY_KEY = {
    "brand.perspective": "杭州宋城位于杭州西湖之南。",
    "brand.sales": "面向游客与渠道的销售话术要点。",
    "brand.reviews": "游客好评摘要。",
    "brand.official_materials": "官方宣传物料摘要。",
    "brand.redlines": "需规避的红线事件说明。",
}


def _full_md() -> str:
    """按当前模板构造一份含全部知识项标题与正文的整份 md。"""
    assert set(_FULL_CONTENT_BY_KEY) == {leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE}
    return render_knowledge_markdown(KNOWLEDGE_TEMPLATE, _FULL_CONTENT_BY_KEY)


def test_get_knowledge_items_initializes_template_once(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    first = client.get(path).json()
    second = client.get(path).json()
    assert first["code"] == 0
    assert first["data"] == second["data"]
    count = db.scalar(select(func.count()).select_from(BrandKbItem))
    assert count == len(KNOWLEDGE_TEMPLATE)
    assert count == 5


def test_get_knowledge_items_returns_full_markdown(client, project_id, target_brand_id):
    response = client.get(
        f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    )
    body = response.json()
    assert body["code"] == 0
    md = body["data"]
    assert isinstance(md, str)
    assert "# 品牌视角" in md
    assert "# 红线事件" in md
    assert "## " not in md
    for leaf in KNOWLEDGE_TEMPLATE:
        assert f"# {leaf.title}" in md


def test_put_knowledge_items_saves_edited_items(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    response = client.put(path, json={"content": _full_md()})
    body = response.json()
    assert body["code"] == 0
    result = body["data"]
    assert result["saved_count"] == len(KNOWLEDGE_TEMPLATE)
    assert len(result["task_ids"]) == len(KNOWLEDGE_TEMPLATE)
    assert result["warnings"] == []

    item = db.scalar(select(BrandKbItem).where(BrandKbItem.kb_key == "brand.perspective"))
    assert item.status == "active"
    assert item.update_mode == "manual_locked"
    assert item.current_revision_id is not None
    revision = db.get(BrandKbRevision, item.current_revision_id)
    assert revision.origin_type == "manual"
    assert revision.status == "ready"
    assert "杭州宋城" in revision.content


def test_put_knowledge_items_is_idempotent(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    first = client.put(path, json={"content": _full_md()}).json()
    before_tasks = db.scalar(select(func.count()).select_from(BrandKbTask))
    before_revisions = db.scalar(select(func.count()).select_from(BrandKbRevision))
    second = client.put(path, json={"content": _full_md()}).json()
    assert second["data"]["saved_count"] == 0
    assert second["data"]["task_ids"] == []
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == before_tasks
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == before_revisions


def test_put_missing_block_keeps_existing_content(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    client.put(path, json={"content": _full_md()})
    # 提交缺「红线事件」块的 md（其余模板项仍在）
    content = dict(_FULL_CONTENT_BY_KEY)
    del content["brand.redlines"]
    partial_leaves = [
        leaf for leaf in KNOWLEDGE_TEMPLATE if leaf.kb_key != "brand.redlines"
    ]
    partial_template = tuple(
        KnowledgeTemplateLeaf(
            kb_key=leaf.kb_key,
            title=leaf.title,
            group_key=leaf.group_key,
            group_title=leaf.group_title,
            sort_order=leaf.sort_order,
        )
        for leaf in partial_leaves
    )
    partial = render_knowledge_markdown(partial_template, content)
    response = client.put(path, json={"content": partial}).json()
    assert response["code"] == 0
    assert any(w["reason"] == "missing_block" for w in response["data"]["warnings"])
    redlines = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.redlines")
    )
    assert redlines.status == "active"  # 缺块保留原内容
    assert redlines.current_revision_id is not None


def test_put_empty_content_clears_item(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    client.put(path, json={"content": _full_md()})
    # 品牌视角正文置空，其余不变
    content = dict(_FULL_CONTENT_BY_KEY)
    content["brand.perspective"] = ""
    cleared = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content)
    response = client.put(path, json={"content": cleared}).json()
    assert response["code"] == 0
    intro = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.perspective")
    )
    assert intro.status == "empty"
    assert intro.update_mode == "auto"
    assert intro.current_revision_id is None
    # 历史版本保留，仅当前指针释放
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) >= 1


def test_put_unknown_block_is_ignored(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    md = _full_md() + "\n\n# 模板外标题\n\n不应保存"
    response = client.put(path, json={"content": md}).json()
    assert response["code"] == 0
    assert any(w["reason"] == "unknown_block" for w in response["data"]["warnings"])
    assert db.scalar(select(func.count()).select_from(BrandKbItem)) == len(KNOWLEDGE_TEMPLATE)


def test_put_blank_content_rejected(client, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    response = client.put(path, json={"content": "   \n\n  "})
    assert response.json()["code"] == 42210


def test_knowledge_items_rejects_unknown_project(client):
    path = "/api/geo-generate/projects/999999/brand-kb/knowledge-items"
    assert client.get(path).json()["code"] == 40400
    assert client.put(path, json={"content": "# 品牌视角"}).json()["code"] == 40400


def test_put_creates_pending_task_without_ai_revision(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    response = client.put(path, json={"content": _full_md()}).json()
    task_ids = response["data"]["task_ids"]
    assert task_ids
    for task_id in task_ids:
        task = db.get(BrandKbTask, task_id)
        assert task.status == "pending"
        assert task.retry_count == 0
        assert task.completed_at is None
        assert task.trigger_type == "manual_edited"
        assert task.task_type == "kb_manual"
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == 0


@pytest.fixture
def ai_ready_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="ai-ready.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-AI-READY",
        status="ready",
        content_hash="f" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def ai_pending_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="ai-pending.pdf",
        material_type="pdf",
        file_size_bytes=10,
        oss_id="OSS-AI-PENDING",
        status="pending",
        content_hash="1" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_ai_summary_sync_success_writes_ai_revisions(
    client, db, ai_ready_material, fake_llm
):
    path = (
        f"/api/geo-generate/projects/{ai_ready_material.project_id}/brand-kb/ai-summaries"
    )
    body = client.post(path, json={"material_ids": [ai_ready_material.id]}).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "success"
    task_id = body["data"]["task_id"]
    task = db.get(BrandKbTask, task_id)
    assert task.status == "success"
    assert task.retry_count == 0
    assert task.completed_at is not None
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == len(
        KNOWLEDGE_TEMPLATE
    )
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == len(KNOWLEDGE_TEMPLATE)
    fake_llm.generate_text.assert_called_once()


def test_ai_summary_rejects_duplicate_material_ids(client, ai_ready_material, fake_llm):
    path = (
        f"/api/geo-generate/projects/{ai_ready_material.project_id}/brand-kb/ai-summaries"
    )
    body = client.post(
        path,
        json={"material_ids": [ai_ready_material.id, ai_ready_material.id]},
    ).json()
    assert body["code"] == 42211
    fake_llm.generate_text.assert_not_called()


def test_ai_summary_rejects_missing_material(client, ai_ready_material, fake_llm):
    path = (
        f"/api/geo-generate/projects/{ai_ready_material.project_id}/brand-kb/ai-summaries"
    )
    body = client.post(path, json={"material_ids": [ai_ready_material.id, 999999]}).json()
    assert body["code"] == 40400
    fake_llm.generate_text.assert_not_called()


def test_ai_summary_rejects_non_ready_material(client, ai_pending_material, fake_llm):
    path = (
        f"/api/geo-generate/projects/{ai_pending_material.project_id}"
        "/brand-kb/ai-summaries"
    )
    response = client.post(
        path, json={"material_ids": [ai_pending_material.id]}
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40941
    fake_llm.generate_text.assert_not_called()


def test_ai_summary_requires_at_least_one_material_id(client, ai_ready_material, fake_llm):
    path = (
        f"/api/geo-generate/projects/{ai_ready_material.project_id}/brand-kb/ai-summaries"
    )
    body = client.post(path, json={"material_ids": []}).json()
    assert body["code"] == 422
    fake_llm.generate_text.assert_not_called()


def test_manual_edit_stamps_audit_fields(db, target_brand, auth_context):
    """鉴权开启时人工编辑的知识项/任务/版本写入审计字段（SPEC §4.1）。"""
    from app.geo_generate.knowledge.template import KNOWLEDGE_TEMPLATE
    from app.geo_generate.knowledge.models import BrandKbItem, BrandKbRevision
    from app.geo_generate.tasks.models import BrandKbTask
    from app.geo_generate.knowledge import service as knowledge_service

    auth_context(tenant_id=100, actor_id=1001)
    result = knowledge_service.save_knowledge_markdown(
        db, project_id=target_brand.project_id, content=_full_md()
    )
    assert result["saved_count"] == len(KNOWLEDGE_TEMPLATE)

    items = db.scalars(select(BrandKbItem)).all()
    assert items
    assert all(item.tenant_id == 100 for item in items)
    assert all(item.created_by == 1001 for item in items)
    tasks = db.scalars(select(BrandKbTask)).all()
    assert tasks
    assert all(task.tenant_id == 100 for task in tasks)
    assert all(task.created_by == 1001 for task in tasks)
    revisions = db.scalars(select(BrandKbRevision)).all()
    assert revisions
    assert all(rev.tenant_id == 100 for rev in revisions)
    assert all(rev.created_by == 1001 for rev in revisions)
