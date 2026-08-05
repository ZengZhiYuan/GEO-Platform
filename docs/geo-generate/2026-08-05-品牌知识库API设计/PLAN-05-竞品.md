# 品牌知识库 API · 竞品 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付竞品信息创建/恢复/编辑/删除与竞品图片创建/删除（不支持修改）；跨表原子维护 Brand + CompetitorKb，派生正文哈希，并创建真实 pending 竞品知识任务。

**Architecture:** `competitors` Schema/Service/API；复用 OSS 确认与任务去重；竞品图片 `group_id=None`。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)；任务非终态去重能力见 [`PLAN-02-品牌知识.md`](./PLAN-02-品牌知识.md)。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/competitors.py` | 竞品信息与竞品图片 API |
| `backend/app/geo_generate/schemas/competitors.py` | 竞品输入输出 |
| `backend/app/geo_generate/services/competitors.py` | 竞品跨表编排 |
| `backend/app/geo_generate/repositories/competitor_kb.py` | 竞品仓储（按需扩展） |
| `backend/app/geo_generate/repositories/images.py` | 竞品图片查询（按需扩展） |
| `backend/tests/geo_generate/test_competitor_api.py` | 竞品与竞品图片 API |

---

### Task 8: 竞品信息和竞品图片 API

**Files:**
- Create: `backend/app/geo_generate/schemas/competitors.py`
- Create: `backend/app/geo_generate/services/competitors.py`
- Create: `backend/app/geo_generate/api/competitors.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/competitor_kb.py`
- Modify: `backend/app/geo_generate/repositories/images.py`
- Create: `backend/tests/geo_generate/test_competitor_api.py`

**Interfaces:**
- Produces:
  - `build_competitor_vector_content(*, brand_name, aliases, description, url, image_names) -> str`
  - `create_or_reactivate_competitor(db, *, project_id, payload) -> CompetitorMutationResult`
  - `update_competitor(db, *, project_id, brand_id, payload) -> CompetitorMutationResult`
  - `delete_competitor_kb(db, *, project_id, brand_id) -> CompetitorMutationResult`
  - `create_competitor_image(db, *, project_id, brand_id, payload, confirmer) -> CompetitorImageMutationResult`
  - `delete_competitor_image(db, *, project_id, brand_id, image_id) -> CompetitorImageMutationResult`

- [ ] **Step 1: 写竞品跨表原子创建测试**

```python
def test_create_competitor_creates_brand_kb_and_pending_task(client, db, project):
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={
            "brand_name": "乌镇景区",
            "aliases": ["乌镇", "Wuzhen"],
            "description": "描述",
            "url": "https://example.com",
        },
    ).json()["data"]
    brand = db.get(Brand, body["brand_id"])
    kb = db.get(CompetitorKb, body["competitor_kb_id"])
    task = db.scalar(select(BrandKbTask))
    assert brand.brand_type == "competitor"
    assert kb.content_hash
    assert task.status == "pending"
```

- [ ] **Step 2: 写确定性正文测试**

```python
def test_competitor_vector_content_uses_stable_image_order():
    content = build_competitor_vector_content(
        brand_name="A",
        aliases=["A1"],
        description="D",
        url="https://a.test",
        image_names=["z.png", "a.png"],
    )
    assert content == (
        "竞品名称：A\n竞品别名：A1\n竞品描述：D\n"
        "竞品URL：https://a.test\n竞品图片：z.png、a.png"
    )
```

传入 `image_names` 前必须由 SQL 按 `sort_order ASC, id ASC` 排序；builder 不自行按文件名字典序重排。

- [ ] **Step 3: 写竞品图片确认失败不改变派生内容测试**

```python
def test_competitor_image_confirm_failure_rolls_back_content_hash(
    client, db, competitor, failing_oss
):
    old_hash = competitor.content_hash
    response = client.post(
        f"/api/geo-generate/projects/{competitor.project_id}/competitors/{competitor.brand_id}/images",
        json={
            "file_name": "a.jpg",
            "description": None,
            "oss_id": "OSS-C-1",
            "sort_order": 0,
        },
    )
    db.refresh(competitor)
    assert response.json()["code"] == 50220
    assert competitor.content_hash == old_hash
```

- [ ] **Step 4: 实现别名规范化**

```python
def normalize_aliases(values: list[str]) -> tuple[list[str], str | None]:
    normalized: list[str] = []
    for raw in values:
        value = raw.strip()
        if not value or "," in value:
            raise BusinessException("竞品别名格式错误", code=42212)
        if value not in normalized:
            normalized.append(value)
    return normalized, ",".join(normalized) or None
```

- [ ] **Step 5: 实现创建、恢复和更新**

同一事务维护 `Brand` 和 `CompetitorKb`。名称唯一校验复用监测侧 repository，冲突返回监测侧既有码 `40012`；不得调用会提前 commit 的监测侧 `create_brand` 服务。
创建、恢复、编辑及竞品图片变更任务均先写入对应 `trigger_type`，再执行 `task_type = resolve_task_type(trigger_type)`；`competitor_created`、`competitor_updated` 和 `competitor_deleted` 均推导为 `competitor_vectorize`，不得手写任务类型与触发类型组合。

任务输入：

```python
{
    "competitor_kb_id": competitor.id,
    "content_hash": competitor.content_hash,
    "is_deleted": False,
}
```

- [ ] **Step 6: 实现删除**

先用一次 OSS 批量删除调用删除该竞品全部图片的 `oss_id`，失败回滚返回 `50221`；成功后在事务内软删除 `CompetitorKb` 和其图片，保留 `Brand`，创建：

```python
trigger_type = "competitor_deleted"
task_payload = {
    "task_type": resolve_task_type(trigger_type),
    "trigger_type": trigger_type,
    "trigger_id": competitor.id,
    "source_material_ids": [],
    "input_hash": canonical_sha256({
        "competitor_kb_id": competitor.id,
        "is_deleted": True,
    }),
    "status": "pending",
}
```

写入前必须调用 `resolve_task_type(trigger_type)`；本例推导为 `competitor_vectorize`。

- [ ] **Step 7: 实现竞品图片**

图片 `group_id=None`。创建流程在一个短事务中：

1. 锁定竞品信息。
2. add/flush 图片。
3. OSS confirm。
4. 基于包含新图片的稳定列表更新正文和哈希。
5. 创建或复用相同输入 pending 任务。
6. 使用 `commit_after_oss_confirm` 提交。

删除图片先调用 OSS 删除该图片 `oss_id`，失败回滚返回 `50221`；成功后在事务内软删除、更新正文、哈希和任务后一次 commit。

图片不支持修改：删除后重新创建，请求 Schema 不定义 `oss_id` 和 `group_id`。

- [ ] **Step 8: 运行竞品测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_competitor_api.py
```

Expected: PASS。

- [ ] **Step 9: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/competitors.py backend/app/geo_generate/schemas/competitors.py backend/app/geo_generate/services/competitors.py backend/app/geo_generate/repositories/competitor_kb.py backend/app/geo_generate/repositories/images.py backend/tests/geo_generate/test_competitor_api.py
git commit -m "feat(geo-generate): add competitor knowledge APIs"
```
