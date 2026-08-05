# 品牌知识库 API · 图片库 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付图片分组创建/列表/删除与目标品牌图片创建/查询/删除（含批量删除）；图片与分组均不支持修改，删除前先完成 OSS 删除，成功后再软删记录。创建时单对象 OSS confirm。

**Architecture:** `image_groups` / `images` API + `assets` Schema/Service；分组占用禁止级联删图；列表避免 N+1。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/image_groups.py` | 图片分组 API |
| `backend/app/geo_generate/api/images.py` | 目标品牌图片 API |
| `backend/app/geo_generate/schemas/assets.py` | 分组、图片输入输出（本计划创建） |
| `backend/app/geo_generate/services/assets.py` | 分组与图片服务（本计划创建） |
| `backend/app/geo_generate/repositories/image_groups.py` | 分组仓储（按需扩展） |
| `backend/app/geo_generate/repositories/images.py` | 图片仓储（按需扩展） |
| `backend/tests/geo_generate/test_asset_api.py` | 分组与目标图片测试（本计划创建） |

---

### Task 6: 图片分组和目标品牌图片 API

**Files:**
- Create: `backend/app/geo_generate/schemas/assets.py`
- Create: `backend/app/geo_generate/services/assets.py`
- Create: `backend/app/geo_generate/api/image_groups.py`
- Create: `backend/app/geo_generate/api/images.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/image_groups.py`
- Modify: `backend/app/geo_generate/repositories/images.py`
- Create: `backend/tests/geo_generate/test_asset_api.py`

**Interfaces:**
- Produces: 分组创建/列表/删除、目标图片创建/列表/详情/单删/批量删除；不提供修改接口

- [ ] **Step 1: 写分组占用删除失败与删除接口拒绝编辑字段测试**

```python
def test_delete_occupied_group_is_rejected(client, target_image):
    response = client.delete(
        f"/api/geo-generate/projects/{target_image.project_id}/image-groups/{target_image.group_id}"
    )
    assert response.json()["code"] == 40942


def test_delete_image_rejects_edit_fields(client, target_image):
    response = client.delete(
        f"/api/geo-generate/projects/{target_image.project_id}/brand-kb/images/{target_image.id}",
        json={"file_name": "renamed.png"},
    )
    assert response.status_code == 405
```

图片与分组均不支持修改，不提供 PUT 接口；向 DELETE 接口携带 `file_name` 等编辑字段必须被拒绝（`405`）。

- [ ] **Step 2: 写目标图片必须分组和 OSS 确认测试**

```python
def test_target_image_requires_group_and_confirms_oss(
    client, image_group, fake_oss
):
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "group_id": image_group.id,
            "file_name": "scene.webp",
            "description": None,
            "oss_id": "OSS-I-1",
            "sort_order": 0,
        },
    )
    assert response.json()["code"] == 0
    assert fake_oss.confirm.call_count == 1
```

- [ ] **Step 3: 写批量删除全有或全无测试**

请求包含一个跨项目 ID 时，断言本项目两个合法图片均未删除。OSS 批量删除失败时整批保持未删除并返回 `50221`。

- [ ] **Step 4: 写删除重命名图片被拒绝测试**

```python
def test_target_image_delete_rejects_file_name(client, target_image):
    response = client.delete(
        f"/api/geo-generate/projects/{target_image.project_id}/brand-kb/images/{target_image.id}",
        json={"file_name": "renamed.webp"},
    )
    assert response.status_code == 405
```

图片不支持修改：不提供 PUT 接口；图片归属与展示信息的变更只能删除后重新创建。

- [ ] **Step 5: 定义图片扩展名校验**

```python
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def validate_image_name(value: str) -> str:
    normalized = value.strip()
    if Path(normalized).suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
        raise ValueError("仅支持 JPG、PNG、WebP")
    return normalized
```

- [ ] **Step 6: 实现分组创建、列表和删除**

创建时名称唯一冲突转换为 `40070`；分组不支持修改，不提供 PUT 接口；删除使用占用查询与锁，禁止级联删除图片（占用冲突 `40942`）。

- [ ] **Step 7: 实现目标图片创建和查询**

创建必须调用 `confirm_oss_entity`，写入完成后使用 `commit_after_oss_confirm`；列表用 join 或批量映射返回 `group_name`，不得 N+1 查询。图片与分组均不支持修改，不提供 PUT 接口、不接受 `file_name` 重命名；图片归属与展示信息的变更通过删除后重新创建实现。

- [ ] **Step 8: 实现单删和批量删除**

单删：先调用 OSS 删除该图片 `oss_id`，失败回滚返回 `50221`，成功后在事务内软删除并一次 commit。批量删除一次查询全部 ID并校验数量、项目和目标品牌；使用一次 OSS 批量删除调用删除全部 `oss_id`，失败回滚返回 `50221`，整批不删；统一设置软删除字段，一次 commit。

- [ ] **Step 9: 运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_asset_api.py -k "group or target_image"
```

Expected: PASS。

- [ ] **Step 10: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/image_groups.py backend/app/geo_generate/api/images.py backend/app/geo_generate/schemas/assets.py backend/app/geo_generate/services/assets.py backend/app/geo_generate/repositories/image_groups.py backend/app/geo_generate/repositories/images.py backend/tests/geo_generate/test_asset_api.py
git commit -m "feat(geo-generate): add target image asset APIs"
```
