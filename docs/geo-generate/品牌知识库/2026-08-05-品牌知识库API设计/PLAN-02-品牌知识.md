# 品牌知识库 API · 品牌知识 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付固定知识模板幂等初始化、整份 Markdown 读取与整体人工编辑（PUT 提交整份 md，后端解析回各知识项后逐项保存），以及 AI 归纳受理；任务详情在本计划补齐。列表投影与 `find_non_terminal_task` 已在 [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md) 落地，本计划复用该 helper 做 AI 归纳去重，不得另写第二套查重。

**Architecture:** `knowledge_template` + knowledge Schema/Service/API；人工编辑原子写 revision/task（`kb_manual`）；AI 归纳只创建真实 `pending` 任务，不写伪知识、不跑执行器。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)；素材删除/归纳依赖素材 `ready` 数据（见 [`PLAN-01-素材库.md`](./PLAN-01-素材库.md)）。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/knowledge_template.py` | 固定知识模板 |
| `backend/app/geo_generate/api/knowledge.py` | 知识项整份 md 读写与 AI 归纳 API |
| `backend/app/geo_generate/schemas/knowledge.py` | 知识项读写输入输出 |
| `backend/app/geo_generate/services/knowledge.py` | 模板初始化、整份 md 读取与整体保存 |
| `backend/app/geo_generate/services/knowledge_md.py` | md 渲染/解析纯函数 |
| `backend/app/geo_generate/services/scope.py` | 租户、项目、目标品牌作用域 |
| `backend/app/geo_generate/repositories/kb_items.py` | 知识项仓储（按需扩展） |
| `backend/app/geo_generate/repositories/kb_revisions.py` | 修订仓储（按需扩展） |
| `backend/app/geo_generate/api/kb_tasks.py` | 任务详情等（扩展基础设施底座） |
| `backend/app/geo_generate/services/kb_tasks.py` | 任务详情；复用 PLAN-00 非终态查重 |
| `backend/app/geo_generate/schemas/tasks.py` | 任务 Schema 扩展 |
| `backend/tests/geo_generate/test_knowledge_api.py` | 知识与归纳 API |
| `backend/tests/geo_generate/test_knowledge_md.py` | md 渲染/解析纯函数 |
| `backend/tests/geo_generate/test_kb_task_api.py` | 任务详情与去重 |

---

### Task 4: 固定知识模板与整份 Markdown 读写 API

**Files:**
- Create: `backend/app/geo_generate/knowledge_template.py`
- Create: `backend/app/geo_generate/schemas/knowledge.py`
- Create: `backend/app/geo_generate/services/scope.py`
- Create: `backend/app/geo_generate/services/knowledge_md.py`
- Create: `backend/app/geo_generate/services/knowledge.py`
- Create: `backend/app/geo_generate/api/knowledge.py`
- Create: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/kb_revisions.py`
- Modify: `backend/app/api/router.py`
- Create: `backend/tests/geo_generate/test_knowledge_api.py`
- Create: `backend/tests/geo_generate/test_knowledge_md.py`

**Interfaces:**
- Produces:
  - `KnowledgeTemplateLeaf`、`KNOWLEDGE_TEMPLATE`
  - `require_target_brand(db, project_id) -> Brand`
  - `render_knowledge_markdown(template, content_by_key) -> str`
  - `parse_knowledge_markdown(text) -> list[ParsedKnowledgeBlock]`
  - `ensure_template_items(db, project_id, brand_id) -> list[BrandKbItem]`
  - `get_knowledge_markdown(db, *, project_id) -> str`
  - `save_knowledge_markdown(db, *, project_id, content) -> dict`
  - `GET /projects/{project_id}/brand-kb/knowledge-items`
  - `PUT /projects/{project_id}/brand-kb/knowledge-items`

- [ ] **Step 1: 写首次查询幂等初始化测试**

```python
def test_get_knowledge_items_initializes_template_once(client, db, project_id, target_brand_id):
    path = f"/api/geo-generate/projects/{project_id}/brand-kb/knowledge-items"
    first = client.get(path).json()
    second = client.get(path).json()
    assert first["data"] == second["data"]
    assert db.scalar(select(func.count()).select_from(BrandKbItem)) == len(KNOWLEDGE_TEMPLATE)
```

- [ ] **Step 2: 写整份 md 渲染与解析纯函数测试**

```python
def test_render_groups_and_items_with_content():
    md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE, {"brand.basic_info.introduction": "杭州宋城……"}
    )
    assert "# 基本信息" in md
    assert "## 品牌介绍" in md
    assert "杭州宋城……" in md


def test_parse_roundtrip_with_render():
    md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE, {"brand.basic_info.introduction": "杭州宋城……"}
    )
    blocks = parse_knowledge_markdown(md)
    assert {b.title: b.content for b in blocks}["品牌介绍"] == "杭州宋城……"
```

- [ ] **Step 3: 取得并固化完整固定模板（实施阻塞门）**

当前需求规格只有以下五个示例键，不是完整生产模板：

```text
brand.basic_info.introduction
brand.basic_info.founded_at
brand.positioning.target_audience
brand.product.core_products
brand.service.service_scope
```

继续编码前，产品必须提供完整的 `kb_key + title + group_key + group_title + sort_order` 表。将确认后的完整表逐行写入 `KNOWLEDGE_TEMPLATE`，并在测试中断言键集合和顺序与确认表完全一致；不得自行补齐或把示例当作全量。md 读写机制与模板键集合解耦：模板调整只需改常量与渲染断言，不涉及解析/保存逻辑。

- [ ] **Step 4: 定义固定模板类型与占位常量**

```python
@dataclass(frozen=True)
class KnowledgeTemplateLeaf:
    kb_key: str
    title: str
    group_key: str
    group_title: str
    sort_order: int

KNOWLEDGE_TEMPLATE: tuple[KnowledgeTemplateLeaf, ...] = (...)
```

按需求规格示例键占位落地（`group_key` 取 kb_key 前缀），常量注释标注完整表仍待产品确认。

- [ ] **Step 5: 实现作用域与 md 渲染/解析纯函数**

`require_target_brand` 复用监测侧 `brands.find_target_brand_id` 与 `tenant_access.ensure_project_tenant_access`，跨租户与不存在统一 `40400`。`render_knowledge_markdown` 按分组 + `sort_order` 渲染，空项只渲染标题占位；`parse_knowledge_markdown` 按 `# ` / `## ` 行切分组/知识项，折叠连续空行，同一标题重复块按块间单个空行拼接。

- [ ] **Step 6: 实现幂等初始化与整份 md 读取**

`ensure_template_items` 按 `(project_id, brand_id, kb_key)` 查询缺失项，只插入缺失叶子；并发唯一冲突时回滚后重新查询，不覆盖现有标题、状态或版本指针。`get_knowledge_markdown` 先校验目标品牌，初始化后按模板渲染当前内容；当前版本经一次批量 `revision IN (...)` 查询加载，避免 N+1。

- [ ] **Step 7: 实现整体保存原子事务**

`save_knowledge_markdown`：内容 strip 后非空校验（空抛 `42210`）→ 解析 → 逐项处理：

```python
if leaf.title not in parsed_by_title:
    # 缺块：保留原内容
    warnings.append({"kb_key": leaf.kb_key, "reason": "missing_block"})
    continue
new_content = parsed_by_title[leaf.title]
if not new_content:
    # 空正文：清空置回 empty 初始态，历史版本保留
    update_item_fields(db, item, status="empty", update_mode="auto", current_revision_id=None)
    continue
if new_content == current_content:
    continue  # 内容未变化，幂等跳过
content_hash = sha256_text(new_content)
trigger_type = "manual_edited"
task = BrandKbTask(
    project_id=item.project_id,
    brand_id=item.brand_id,
    task_type=resolve_task_type(trigger_type),
    trigger_type=trigger_type,
    trigger_id=item.id,
    source_material_ids=[],
    status="pending",
    retry_count=0,
    input_hash=canonical_sha256({
        "kb_item_id": item.id,
        "content_hash": content_hash,
    }),
)
db.add(task)
db.flush()
revision = BrandKbRevision(
    kb_item_id=item.id,
    task_id=task.id,
    origin_type="manual",
    content=new_content,
    content_hash=content_hash,
    status="ready",
)
db.add(revision)
db.flush()
task.input_hash = canonical_sha256({
    "kb_item_id": item.id,
    "revision_id": revision.id,
    "content_hash": content_hash,
})
item.current_revision_id = revision.id
item.status = "active"
item.update_mode = "manual_locked"
```

第一次任务哈希只用于满足非空和长度约束，不得提交或用于查重；必须在同一未提交事务中取得 revision ID 后覆盖为数据库设计规定的最终哈希，再切换指针并一次 commit。
写入前必须调用 `resolve_task_type(trigger_type)`；本例推导为 `kb_manual`，不得手写任务类型与触发类型组合。
多余块（标题不匹配模板）忽略并记录 `{kb_key, reason:"unknown_block"}` warning。响应返回 `saved_count` / `saved_item_ids` / `task_ids` / `warnings`；`task_ids` 对应的任务保持真实 `pending`。

- [ ] **Step 8: 注册路由并运行知识 API 测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_knowledge_md.py
```

Expected: PASS。

- [ ] **Step 9: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate backend/app/api/router.py backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_knowledge_md.py
git commit -m "feat(geo-generate): add knowledge markdown read/write APIs"
```



---

### Task 5: AI 归纳受理与任务查询 API

**Files:**
- Modify: `backend/app/geo_generate/schemas/tasks.py`
- Modify: `backend/app/geo_generate/services/kb_tasks.py`
- Modify: `backend/app/geo_generate/api/kb_tasks.py`
- Modify: `backend/app/geo_generate/services/knowledge.py`
- Modify: `backend/app/geo_generate/api/knowledge.py`
- Modify: `backend/app/geo_generate/repositories/kb_tasks.py`
- Create: `backend/tests/geo_generate/test_kb_task_api.py`
- Modify: `backend/tests/geo_generate/test_knowledge_api.py`

**Interfaces:**
- Produces:
  - `find_non_terminal_task(db, *, project_id, brand_id, task_type, trigger_type, input_hash) -> BrandKbTask | None`（复用 PLAN-00）
  - `create_ai_summary_task(db, *, project_id, material_ids) -> BrandKbTask`
  - `list_tasks(db, *, project_id, brand_id, task_type, status, page, page_size) -> tuple[list[BrandKbTask], int]`
  - `get_task(db, *, project_id, task_id) -> BrandKbTask`

- [ ] **Step 1: 写只使用勾选素材测试**

```python
def test_ai_summary_uses_only_selected_ready_materials(
    client, db, three_ready_materials
):
    selected = three_ready_materials[:2]
    body = client.post(
        f"/api/geo-generate/projects/{selected[0].project_id}/brand-kb/ai-summaries",
        json={"material_ids": [selected[1].id, selected[0].id]},
    ).json()
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task.source_material_ids == sorted([x.id for x in selected])
    assert three_ready_materials[2].id not in task.source_material_ids
```

- [ ] **Step 2: 写相同输入非终态去重测试**

```python
def test_ai_summary_returns_existing_pending_task(client, db, ready_material):
    path = f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/ai-summaries"
    first = client.post(path, json={"material_ids": [ready_material.id]}).json()
    second = client.post(path, json={"material_ids": [ready_material.id]}).json()
    assert second["data"]["task_id"] == first["data"]["task_id"]
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 1
```

- [ ] **Step 3: 实现素材集合严格校验**

单次 SQL 查询全部请求 ID，随后验证：

```python
if len(set(material_ids)) != len(material_ids):
    raise BusinessException("素材 ID 不得重复", code=42211)
if len(rows) != len(material_ids):
    raise BusinessException("素材不存在或不属于当前品牌", code=40400)
if any(row.status != "ready" for row in rows):
    raise BusinessException(
        "只有待使用素材可以执行 AI 归纳",
        code=40940,
        status_code=409,
    )
```

- [ ] **Step 4: 复用非终态任务查重与创建**

调用 PLAN-00 的 `find_non_terminal_task`（SPEC §12.3 五维度 + 非终态集合）；不得按“同品牌存在任意 pending”阻止不同输入任务创建，也不得平行实现第二套去重。创建 AI 归纳任务时先设定 `trigger_type = "ai_summarize"`，再写入 `task_type = resolve_task_type(trigger_type)`（推导为 `kb_rebuild`），不得手写冲突组合。

- [ ] **Step 5: 实现任务详情（列表投影已在 PLAN-00）**

详情返回 `source_material_ids`、`input_hash`；列表继续使用 PLAN-00 的 `KbTaskListItem`（不得回退为 ORM 直出）。所有查询先校验项目租户。

- [ ] **Step 6: 断言未产生伪知识**

```python
assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == 0
assert db.get(BrandKbTask, task_id).status == "pending"
```

- [ ] **Step 7: 运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_kb_task_api.py
```

Expected: PASS。

- [ ] **Step 8: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/knowledge.py backend/app/geo_generate/api/kb_tasks.py backend/app/geo_generate/schemas/tasks.py backend/app/geo_generate/services/knowledge.py backend/app/geo_generate/services/kb_tasks.py backend/app/geo_generate/repositories/kb_tasks.py backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_kb_task_api.py
git commit -m "feat(geo-generate): add summary acceptance and task APIs"
```
