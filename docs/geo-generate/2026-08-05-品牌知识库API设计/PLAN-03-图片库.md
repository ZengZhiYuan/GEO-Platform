# 品牌知识库 API · 图片库 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付图片分组创建/列表/删除，以及统一图片 API（目标品牌与竞品共用，按 `brand_id` 归属）：`fileList` 批量创建（逐张独立短事务 + OSS confirm，部分成功）、列表/详情、唯一批量删除（先 OSS 批量删除成功后再软删）。图片与分组均不支持修改；图片 `description` / `sort_order` 不入参，数据库留空；两类图片均不创建向量任务。

**Architecture:** `image_groups` / `images` API + `assets` Schema/Service；图片归属按 `brand_id` 解析（`brand_type ∈ {target, competitor}`，见 SPEC §4.2.1）；分组占用禁止级联删图；列表避免 N+1。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)（scope 归属解析、OSS confirm/delete 编排）

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/image_groups.py` | 图片分组 API |
| `backend/app/geo_generate/api/images.py` | 统一图片 API（目标品牌与竞品） |
| `backend/app/geo_generate/schemas/assets.py` | 分组、图片输入输出（本计划创建） |
| `backend/app/geo_generate/services/assets.py` | 分组与图片服务（本计划创建） |
| `backend/app/geo_generate/repositories/image_groups.py` | 分组仓储（按需扩展） |
| `backend/app/geo_generate/repositories/images.py` | 图片仓储（按需扩展） |
| `backend/tests/geo_generate/test_asset_api.py` | 分组与图片测试（本计划创建） |

---

### Task 6: 图片分组和统一图片 API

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
- Produces: 分组创建/列表/删除；图片创建（`fileList` 批量、部分成功）/列表/详情/批量删除；不提供修改接口

- [ ] **Step 1: 写图片归属与分组规则测试**

```python
def test_create_image_requires_valid_brand(client, project):
    response = client.post(
        f"/api/geo-generate/projects/{project.id}/brand-kb/images",
        json={"brand_id": 999999, "group_id": None, "fileList": [{"oss_id": "OSS-1", "file_name": "a.webp"}]},
    )
    assert response.json()["code"] == 40400


def test_competitor_image_rejects_group_id(client, competitor):
    response = client.post(
        f"/api/geo-generate/projects/{competitor.project_id}/brand-kb/images",
        json={"brand_id": competitor.brand_id, "group_id": 1, "fileList": [{"oss_id": "OSS-C-1", "file_name": "a.jpg"}]},
    )
    assert response.status_code == 422
```

`brand_id` 必传且属于当前项目内有效品牌（`target` 或 `competitor`）；无效品牌 `40400`。竞品图片 `group_id` 固定为空，传非空 `group_id` 返回全局 `422`。`competitor` fixture（`brand_type=competitor` 品牌）在 `test_asset_api.py` 模块级定义，不与 PLAN-05 `test_competitor_api.py` 耦合。

- [ ] **Step 2: 写 fileList 批量创建部分成功测试**

```python
def test_create_images_partial_success(client, image_group, fake_oss):
    def confirm_side_effect(biz_id, oss_id):
        if oss_id == "OSS-FAIL":
            raise OssConfirmError("boom")
        return None

    fake_oss.confirm.side_effect = confirm_side_effect
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-OK-1", "file_name": "a.webp"},
                {"oss_id": "OSS-FAIL", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["items"]) == 1
    assert len(response["data"]["failed"]) == 1
    assert response["data"]["failed"][0]["oss_id"] == "OSS-FAIL"
```

每张图片独立短事务：创建 + flush → 一次 OSS confirm → 成功提交、失败回滚该张。单张失败不影响其它图片；失败图片不产生数据库记录。

- [ ] **Step 3: 写 fileList 输入校验测试**

空数组、`oss_id` 同请求重复、`file_name` 非法扩展名均返回 `422`；`oss_id` / `file_name` 必填。`description` / `sort_order` 不入参，请求携带则被 Schema 忽略或拒绝（按实现选择，文档契约以 SPEC §9.2 为准）。

- [ ] **Step 4: 写图片创建不创建向量任务测试**

创建目标品牌图片与竞品图片后，`geo_brand_kb_task` 均无新增记录（竞品不产生 `competitor_updated` 任务）。

- [ ] **Step 5: 写批量删除全有或全无测试**

请求 `image_ids` 包含一个不属于该 `brand_id` 的 ID 时，断言该品牌全部合法图片均未删除。OSS 批量删除失败时整批保持未删除并返回 `50221`。

- [ ] **Step 6: 写删除接口拒绝编辑字段测试**

`POST /brand-kb/images/delete` 携带 `file_name` 等编辑字段必须被 Schema 拒绝（`422`）；图片与分组均不支持修改，不提供 PUT 接口。

- [ ] **Step 7: 定义图片扩展名校验**

```python
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def validate_image_name(value: str) -> str:
    normalized = value.strip()
    if Path(normalized).suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
        raise ValueError("仅支持 JPG、PNG、WebP")
    return normalized
```

- [ ] **Step 8: 实现图片归属解析**

按 SPEC §4.2.1 解析 `brand_id`：属于当前项目内有效品牌（`brand_type ∈ {target, competitor}`）且未删除；无效、跨项目、跨租户一律 `40400`。竞品品牌强制 `group_id` 为空（非空 `422`）；目标品牌 `group_id` 可选（省略表示不分组，分组存在性校验复用 `image_groups.get_by_id`）。

- [ ] **Step 9: 实现分组创建、列表和删除**

创建时名称唯一冲突转换为 `40070`；分组不支持修改，不提供 PUT 接口；删除使用占用查询与锁，禁止级联删除图片（占用冲突 `40942`）。

- [ ] **Step 10: 实现图片批量创建**

请求 `fileList` 非空（长度 `1..50`）、项内 `oss_id` 同项目不重复、`file_name` 扩展名白名单。逐张处理：创建记录并 flush（`description=NULL`、`sort_order=0`）→ 一次 OSS confirm（复用 PLAN-00 `commit_after_oss_confirm`）→ 成功提交、失败回滚并记入 `failed`。响应 `data` 返回 `items`（`oss_id`、`image_id`、`file_name`）与 `failed`（`oss_id`、`code`、`message`）。两类图片均不创建向量任务。

- [ ] **Step 11: 实现列表、详情和批量删除**

列表 `brand_id` 必传、`group_id` 可选；按 `sort_order ASC, id ASC` 排序，分页结构复用公共 Schema；不得 N+1 查询，列表项不含 `group_name`（SPEC §9.3）。详情校验 `image_id` 属于该 `brand_id` 与项目，否则 `40400`。批量删除：一次查询全部 ID 并校验数量、项目与 `brand_id`；一次 OSS 批量删除调用删除全部 `oss_id`，失败回滚返回 `50221`、整批不删；成功后在事务内统一软删除并一次 commit；不创建向量任务。

- [ ] **Step 12: 运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_asset_api.py -k "group or image"
```

Expected: PASS。

- [ ] **Step 13: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/image_groups.py backend/app/geo_generate/api/images.py backend/app/geo_generate/schemas/assets.py backend/app/geo_generate/services/assets.py backend/app/geo_generate/repositories/image_groups.py backend/app/geo_generate/repositories/images.py backend/tests/geo_generate/test_asset_api.py
git commit -m "feat(geo-generate): add unified image asset APIs"
```
