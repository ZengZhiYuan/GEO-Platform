# 品牌知识库 API · 链接 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付目标品牌链接创建、列表与软删除；仅接受绝对 HTTP(S) URL；不创建知识任务、不调用 OSS。

**Architecture:** `links` API，扩展 `assets` Schema/Service（由图片库计划创建）。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)；若 `schemas/assets.py` / `services/assets.py` / `test_asset_api.py` 尚未存在，先完成 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) 中对应文件创建，或在本计划最小创建后再由图片库扩展。

**Fixture 约定（本计划与 PLAN-03 共用 `test_asset_api.py`）：**
- `target_brand`：返回目标品牌 ORM 对象（含 `id`、`project_id`），由本计划在 `test_asset_api.py` 模块级定义，PLAN-03 不得重复定义同名 fixture。
- `link`：返回 `target_brand` 下已创建且未删除的 `KbLink` 对象，由本计划定义，供删除归属校验测试复用。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/links.py` | 链接 API |
| `backend/app/geo_generate/schemas/assets.py` | 链接 Schema（扩展） |
| `backend/app/geo_generate/services/assets.py` | 链接服务（扩展） |
| `backend/app/geo_generate/repositories/links.py` | 链接仓储（按需扩展） |
| `backend/tests/geo_generate/test_asset_api.py` | 链接测试（扩展） |

---

### Task 7: 链接 API

**Files:**
- Create: `backend/app/geo_generate/api/links.py`
- Modify: `backend/app/geo_generate/schemas/assets.py`
- Modify: `backend/app/geo_generate/services/assets.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/links.py`
- Modify: `backend/tests/geo_generate/test_asset_api.py`

**Interfaces:**
- Produces: `create_link`、`list_links`、`delete_link`

- [ ] **Step 1: 写绝对 HTTP(S) URL 校验测试**

```python
@pytest.mark.parametrize("url", ["javascript:alert(1)", "/relative", "ftp://x.test"])
def test_link_rejects_non_http_url(client, project_id, url):
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": "bad", "url": url},
    )
    # 非法 URL 由请求层 Pydantic 校验，全局返回 HTTP 200 + code=422（见 SPEC §14）
    assert response.status_code == 200
    assert response.json()["code"] == 422
```

- [ ] **Step 2: 写归属校验测试**

URL 校验由请求层 Pydantic 完成，返回全局 `422`；**业务层只负责归属校验，越权/不存在一律返回 `40400`，不泄露资源真实存在性**（SPEC §4.1）。

```python
def test_link_create_without_target_brand_is_404(client, project_id):
    # project_id 未创建目标品牌：scope 解析失败返回 40400
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": "官网", "url": "https://example.com"},
    )
    assert response.json()["code"] == 40400


def test_delete_link_of_other_project_is_404(client, link):
    # 其他项目存在目标品牌，但链接不属于该项目：归属校验必须拒绝且不软删
    other_project_id = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "其他项目", "industry": "文旅"},
    ).json()["data"]["id"]
    client.post(
        f"/api/geo-monitoring/projects/{other_project_id}/brands",
        json={"brand_name": "其他目标品牌", "brand_type": "target"},
    )
    response = client.delete(
        f"/api/geo-generate/projects/{other_project_id}/brand-kb/links/{link.id}"
    )
    assert response.json()["code"] == 40400
```

- [ ] **Step 3: 写链接不创建任务测试**

统计范围限定当前项目，避免与其他 fixture 在同一 session 创建的 `BrandKbTask` 干扰：

```python
def test_link_create_does_not_create_kb_task(client, db, target_brand):
    client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        json={"name": "官网", "url": "https://example.com"},
    )
    task_count = db.scalar(
        select(func.count())
        .select_from(BrandKbTask)
        .where(BrandKbTask.project_id == target_brand.project_id)
    )
    assert task_count == 0
```

- [ ] **Step 4: 实现 Schema、Service 和 Router**

Schema（`schemas/assets.py`）：

- `LinkCreate`：`name` 去除首尾空白后长度 `1..255`；`url` 使用 `AnyHttpUrl`。非法 URL 由请求层返回全局 `422`，不进入业务层，也不映射到 `4221x` 业务错误码。
- `LinkItem` / `LinkDetail`：`id`、`project_id`、`brand_id`、`name`、`url`（字符串）、`created_at`、`updated_at`。

Service（`services/assets.py`）：

- 创建与删除前复用 `scope` 解析当前项目有效目标品牌（`brand_type=target` 且未删除），解析不到返回 `40400`。
- 创建：`str(url)` 归一化后入库（AnyHttpUrl 小写 scheme/host、去默认端口）；允许重复 URL；不创建 `geo_brand_kb_task`、不调用 OSS。
- 删除：按 `link_id` 查未删除链接，校验 `link.project_id` 等于当前项目且 `link.brand_id` 等于解析出的目标品牌，不一致（含跨项目/跨租户）一律返回 `40400`；软删除后返回 `{"link_id": 123, "deleted": true}`。
- 列表：复用 `repositories/links.list_links` 返回标准分页，不提供搜索。

Router（`api/links.py`）注册 `create_link`、`list_links`、`delete_link`，响应：

- 创建：`data` 返回 `LinkDetail`。
- 列表：`data.items` 为 `LinkItem` 列表，含标准分页字段。
- 删除：`data` 返回 `{"link_id": 123, "deleted": true}`。

- [ ] **Step 5: 写名称边界与列表排序分页测试**

```python
@pytest.mark.parametrize("name", ["   ", "x" * 256])
def test_link_rejects_bad_name(client, project_id, name):
    # 请求层校验：空白名或超长名返回全局 code=422（HTTP 200，见 SPEC §14）
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": name, "url": "https://example.com"},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_link_list_order_and_pagination(client, target_brand):
    created_ids = []
    for i in range(3):
        resp = client.post(
            f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
            json={"name": f"链接{i}", "url": f"https://example.com/{i}"},
        )
        created_ids.append(resp.json()["data"]["id"])
    response = client.get(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        params={"page": 1, "page_size": 2},
    )
    data = response.json()["data"]
    assert data["total"] == 3
    assert len(data["items"]) == 2
    # 同批次 updated_at 相同，按 id DESC 校验稳定顺序
    assert [item["id"] for item in data["items"]] == created_ids[-2:][::-1]
```

- [ ] **Step 6: 运行链接测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_asset_api.py -k "link"
```

Expected: PASS。

- [ ] **Step 7: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/links.py backend/app/geo_generate/schemas/assets.py backend/app/geo_generate/services/assets.py backend/app/geo_generate/repositories/links.py backend/tests/geo_generate/test_asset_api.py
git commit -m "feat(geo-generate): add link APIs"
```
