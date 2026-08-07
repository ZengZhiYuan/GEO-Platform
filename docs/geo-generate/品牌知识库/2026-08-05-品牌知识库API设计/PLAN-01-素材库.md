# 品牌知识库 API · 素材库 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。

**Goal:** 交付目标品牌素材创建、列表、详情、解析重试与删除受理 API；创建时单对象 OSS confirm，删除时先 OSS 删除成功再创建真实 pending 知识任务；完整覆盖 SPEC §7.5 删除幂等。

**Architecture:** `materials` Schema/Service/API；复用基础设施的 scope、OSS 确认/删除编排、`material_input_hash`、`find_non_terminal_task` 与 `api/deps` OSS 注入。不实现解析执行器；不得在 API 中把素材直接标为 `ready`。删除受理改 `status`（`deleting` 等），**禁止**误用仓储 `soft_delete_material`（那只置 `is_deleted`，语义不同）。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/materials.py` | 素材 API |
| `backend/app/geo_generate/schemas/materials.py` | 素材输入输出 |
| `backend/app/geo_generate/services/materials.py` | 素材状态与删除任务编排 |
| `backend/app/geo_generate/repositories/materials.py` | 素材仓储（按需扩展：锁定、按 scope 取行） |
| `backend/tests/geo_generate/test_material_api.py` | 素材 API 测试 |

---

### Task 3: 素材 API

**Files:**
- Create: `backend/app/geo_generate/schemas/materials.py`
- Create: `backend/app/geo_generate/services/materials.py`
- Create: `backend/app/geo_generate/api/materials.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/materials.py`
- Create: `backend/tests/geo_generate/test_material_api.py`

**Interfaces:**
- Consumes: `BrandMaterial` repository、`require_target_brand`、`confirm_oss_entity`、`commit_after_oss_confirm`、`delete_oss_entity`、`commit_after_oss_delete`、`material_input_hash`、`find_non_terminal_task`、`resolve_task_type`、`get_oss_confirmer` / `get_oss_deleter`
- Produces:
  - `create_material(db, project_id, payload, confirmer) -> BrandMaterial`
  - `list_materials(db, *, project_id, keyword, status, page, page_size) -> tuple[list[BrandMaterial], int]`
  - `get_material_detail(db, *, project_id, material_id) -> BrandMaterial`
  - `retry_parse(db, *, project_id, material_id) -> BrandMaterial`
  - `accept_material_deletion(db, *, project_id, material_id, oss_deleter) -> dict`（响应形如 `{material_id, status, task_id, accepted}`）

- [ ] **Step 1: 写创建素材与 OSS 回滚 API 测试**

通过 `app.dependency_overrides[get_oss_confirmer]` / `get_oss_deleter` 注入 `fake_oss`（见 PLAN-00 conftest），禁止直连真实 OSS。

```python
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
    fake_oss.confirm.assert_called_once_with(
        biz_id=str(row.id), oss_id="OSS-M-1"
    )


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
```

- [ ] **Step 2: 写列表/详情投影与归属测试**

```python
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
```

列表项字段以 SPEC §7.2 为准；详情以 §7.3 为准。查询必须经 `require_target_brand`，并校验资源 `project_id` / `brand_id`。

- [ ] **Step 3: 写删除受理（含幂等与 OSS 失败）测试**

```python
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


def test_delete_material_idempotent_when_deleting(client, db, deleting_material_with_task, fake_oss):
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
```

- [ ] **Step 4: 定义素材 Schema（含去空白）**

```python
from pydantic import BaseModel, Field, AnyHttpUrl, field_validator


class MaterialCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    material_type: Literal["txt", "markdown", "pdf", "doc", "docx"]
    file_size_bytes: int = Field(ge=0)
    oss_id: str = Field(min_length=1, max_length=128)
    source_url: AnyHttpUrl | None = None

    @field_validator("name", "oss_id", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value
```

第一版不做后端文件大小限制，由前端上传前限制；后端仅校验 `file_size_bytes >= 0`。另定义 `MaterialListItem`（含 `oss_id`，无全文/`content_hash`/`source_url`）与 `MaterialDetail`（另含 `source_url`、`parsed_content`、`content_hash`）。

- [ ] **Step 5: 实现创建、查询和解析重试**

创建：`require_target_brand` → 构造 `status=pending` 记录 → `confirm_oss_entity` → `commit_after_oss_confirm`。不得在本接口创建知识任务，不得标 `ready`。

查询：列表经 `MaterialListItem` 投影；详情经 `MaterialDetail`；资源必须属于当前项目目标品牌，否则 `40400`。

解析重试关键状态检查：

```python
if material.status != "parse_failed":
    raise BusinessException(
        "素材当前状态不可重试解析",
        code=40941,
        status_code=409,
    )
material.status = "parsing"
material.error_message = None
db.commit()
```

不得在 API 代码中把素材直接更新为 `ready`；本接口不创建 `geo_brand_kb_task`。

- [ ] **Step 6: 实现删除受理（含 SPEC §7.5 幂等）**

写操作前锁定素材行。按状态分支：

| 当前状态 | 行为 |
| --- | --- |
| `ready` | 首次受理：OSS 删除 → `deleting` → 用剩余全部 `ready` 素材算 `material_input_hash` → `trigger_type=material_deleted`，`task_type=resolve_task_type(...)` → 经 `find_non_terminal_task` 去重后创建或复用 pending 任务 → `commit_after_oss_delete` |
| `deleting` | 返回当前删除任务；**不**再调 OSS |
| `deleted` | `{accepted: false, status: "deleted", task_id: null}`；**不**再调 OSS |
| `deletion_failed` | OSS 已删过：不再调 OSS；将状态置回 `deleting`，按相同规则重建/复用删除任务后提交 |
| 其它 | `40941` |

首次受理伪代码（顺序不可颠倒）：

```python
delete_oss_entity(db, oss_id=material.oss_id, deleter=oss_deleter)
material.status = "deleting"
remaining = list_ready_materials_excluding(db, brand_id=brand.id, exclude_id=material.id)
source_ids, input_hash = material_input_hash(remaining)
trigger_type = "material_deleted"
task_type = resolve_task_type(trigger_type)  # kb_rebuild
existing = find_non_terminal_task(
    db,
    project_id=project_id,
    brand_id=brand.id,
    task_type=task_type,
    trigger_type=trigger_type,
    input_hash=input_hash,
)
task = existing or BrandKbTask(
    project_id=project_id,
    brand_id=brand.id,
    task_type=task_type,
    trigger_type=trigger_type,
    trigger_id=material.id,
    source_material_ids=source_ids,
    input_hash=input_hash,
    status="pending",
    retry_count=0,
)
if existing is None:
    db.add(task)
    db.flush()
commit_after_oss_delete(db, biz_id=material.id, oss_id=material.oss_id)
```

不得手写 `task_type` 与 `trigger_type` 组合；必须调用 `resolve_task_type`。不得使用 `soft_delete_material` 完成删除受理。

- [ ] **Step 7: 注册素材 Router 并运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_material_api.py
```

Expected: PASS。

- [ ] **Step 8: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/materials.py backend/app/geo_generate/schemas/materials.py backend/app/geo_generate/services/materials.py backend/app/geo_generate/repositories/materials.py backend/tests/geo_generate/test_material_api.py
git commit -m "feat(geo-generate): add material APIs"
```
