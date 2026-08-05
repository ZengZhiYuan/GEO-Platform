"""品牌知识整份 Markdown 读写 API 测试。"""

from sqlalchemy import func, select

from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.models import BrandKbItem, BrandKbRevision, BrandKbTask


def _full_md() -> str:
    """按当前模板构造一份含全部知识项标题的整份 md。"""
    return (
        "# 基本信息\n\n"
        "## 品牌介绍\n\n"
        "杭州宋城位于杭州西湖之南。\n\n"
        "## 成立时间\n\n"
        "1999年\n\n"
        "# 品牌定位\n\n"
        "## 目标受众\n\n"
        "游客与研学团体\n\n"
        "# 产品\n\n"
        "## 核心产品\n\n"
        "《宋城千古情》\n\n"
        "# 服务\n\n"
        "## 服务范围\n\n"
        "演艺与旅游服务"
    )


def test_get_knowledge_items_initializes_template_once(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    first = client.get(path).json()
    second = client.get(path).json()
    assert first["code"] == 0
    assert first["data"] == second["data"]
    count = db.scalar(select(func.count()).select_from(BrandKbItem))
    assert count == len(KNOWLEDGE_TEMPLATE)


def test_get_knowledge_items_returns_full_markdown(client, project_id, target_brand_id):
    response = client.get(
        f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    )
    body = response.json()
    assert body["code"] == 0
    md = body["data"]
    assert isinstance(md, str)
    assert "# 基本信息" in md
    for leaf in KNOWLEDGE_TEMPLATE:
        assert f"## {leaf.title}" in md


def test_put_knowledge_items_saves_edited_items(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    response = client.put(path, json={"content": _full_md()})
    body = response.json()
    assert body["code"] == 0
    result = body["data"]
    assert result["saved_count"] == len(KNOWLEDGE_TEMPLATE)
    assert len(result["task_ids"]) == len(KNOWLEDGE_TEMPLATE)
    assert result["warnings"] == []

    item = db.scalar(select(BrandKbItem).where(BrandKbItem.kb_key == "brand.basic_info.introduction"))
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
    # 提交缺「成立时间」块的 md
    partial = (
        "# 基本信息\n\n"
        "## 品牌介绍\n\n"
        "新的品牌介绍\n\n"
        "# 品牌定位\n\n"
        "## 目标受众\n\n"
        "游客与研学团体\n\n"
        "# 产品\n\n"
        "## 核心产品\n\n"
        "《宋城千古情》\n\n"
        "# 服务\n\n"
        "## 服务范围\n\n"
        "演艺与旅游服务"
    )
    response = client.put(path, json={"content": partial}).json()
    assert response["code"] == 0
    assert any(w["reason"] == "missing_block" for w in response["data"]["warnings"])
    founded = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.basic_info.founded_at")
    )
    assert founded.status == "active"  # 缺块保留原内容
    assert founded.current_revision_id is not None


def test_put_empty_content_clears_item(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    client.put(path, json={"content": _full_md()})
    # 品牌介绍正文置空，其余不变
    cleared = (
        "# 基本信息\n\n"
        "## 品牌介绍\n\n"
        "## 成立时间\n\n"
        "1999年\n\n"
        "# 品牌定位\n\n"
        "## 目标受众\n\n"
        "游客与研学团体\n\n"
        "# 产品\n\n"
        "## 核心产品\n\n"
        "《宋城千古情》\n\n"
        "# 服务\n\n"
        "## 服务范围\n\n"
        "演艺与旅游服务"
    )
    response = client.put(path, json={"content": cleared}).json()
    assert response["code"] == 0
    intro = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.basic_info.introduction")
    )
    assert intro.status == "empty"
    assert intro.update_mode == "auto"
    assert intro.current_revision_id is None
    # 历史版本保留，仅当前指针释放
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) >= 1


def test_put_unknown_block_is_ignored(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    md = _full_md() + "\n\n# 额外分组\n\n## 模板外标题\n\n不应保存"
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
    assert client.put(path, json={"content": "# 基本信息"}).json()["code"] == 40400


def test_put_creates_pending_task_without_ai_revision(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    response = client.put(path, json={"content": _full_md()}).json()
    task_ids = response["data"]["task_ids"]
    assert task_ids
    for task_id in task_ids:
        task = db.get(BrandKbTask, task_id)
        assert task.status == "pending"
        assert task.retry_count == 0
        assert task.trigger_type == "manual_edited"
        assert task.task_type == "kb_manual"
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == 0
