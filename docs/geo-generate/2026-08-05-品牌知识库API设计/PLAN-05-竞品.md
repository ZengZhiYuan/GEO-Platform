# 品牌知识库 API · 竞品 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付竞品信息创建/恢复/编辑/删除；跨表原子维护 Brand + CompetitorKb，由品牌名/别名/描述/URL 派生正文哈希（**不含图片**），并创建真实 pending 竞品知识任务。竞品图片不提供独立接口：统一使用 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) 图片 API（按竞品 `brand_id` 归属、`group_id` 恒空、不刷新派生内容、不创建任务）；本计划仅在竞品整体删除时联动删除该竞品全部图片。

**Architecture:** `competitors` Schema/Service/API；复用 OSS 确认与任务去重；竞品整体删除联动图片删除。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)；任务非终态去重能力见 [`PLAN-02-品牌知识.md`](./PLAN-02-品牌知识.md)。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/competitors.py` | 竞品信息 API |
| `backend/app/geo_generate/schemas/competitors.py` | 竞品输入输出 |
| `backend/app/geo_generate/services/competitors.py` | 竞品跨表编排 |
| `backend/app/geo_generate/repositories/competitor_kb.py` | 竞品仓储（按需扩展） |
| `backend/app/geo_generate/repositories/images.py` | 竞品图片查询（竞品整体删除联动删图） |
| `backend/tests/geo_generate/test_competitor_api.py` | 竞品 API |

---

### Task 8: 竞品信息 API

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
  - `build_competitor_vector_content(*, brand_name, aliases, description, url) -> str`
  - `create_or_reactivate_competitor(db, *, project_id, payload) -> CompetitorMutationResult`
  - `update_competitor(db, *, project_id, brand_id, payload) -> CompetitorMutationResult`
  - `delete_competitor_kb(db, *, project_id, brand_id) -> CompetitorMutationResult`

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

- [ ] **Step 2: 写确定性正文测试（不含图片）**

```python
def test_competitor_vector_content():
    content = build_competitor_vector_content(
        brand_name="A",
        aliases=["A1"],
        description="D",
        url="https://a.test",
    )
    assert content == (
        "竞品名称：A\n竞品别名：A1\n竞品描述：D\n"
        "竞品URL：https://a.test"
    )
```

竞品 `vector_content` 只由品牌名、别名、描述和 URL 确定性生成，**不包含图片**；竞品图片增删不刷新派生内容（SPEC §11.6）。

- [ ] **Step 3: 实现别名规范化**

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

- [ ] **Step 4: 实现创建、恢复和更新**

同一事务维护 `Brand` 和 `CompetitorKb`。名称唯一校验复用监测侧 repository，冲突返回监测侧既有码 `40012`；不得调用会提前 commit 的监测侧 `create_brand` 服务。
创建、恢复、编辑任务均先写入对应 `trigger_type`，再执行 `task_type = resolve_task_type(trigger_type)`；`competitor_created`、`competitor_updated` 和 `competitor_deleted` 均推导为 `competitor_vectorize`，不得手写任务类型与触发类型组合。

任务输入：

```python
{
    "competitor_kb_id": competitor.id,
    "content_hash": competitor.content_hash,
    "is_deleted": False,
}
```

- [ ] **Step 5: 实现删除（联动删除竞品图片）**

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

- [ ] **Step 6: 竞品图片归统一图片 API（无独立实现）**

竞品图片创建、列表、详情与批量删除由 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) 统一图片 API 提供（按竞品 `brand_id` 归属、`group_id` 恒空、不创建向量任务）。本计划不实现竞品图片接口，不刷新竞品 `vector_content` / `content_hash`；唯一保留的图片联动逻辑为 Step 5 竞品整体删除时的批量删图。相关契约与测试见 PLAN-03 `test_asset_api.py`。

- [ ] **Step 7: 运行竞品测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_competitor_api.py
```

Expected: PASS。

- [ ] **Step 8: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/competitors.py backend/app/geo_generate/schemas/competitors.py backend/app/geo_generate/services/competitors.py backend/app/geo_generate/repositories/competitor_kb.py backend/app/geo_generate/repositories/images.py backend/tests/geo_generate/test_competitor_api.py
git commit -m "feat(geo-generate): add competitor knowledge APIs"
```
