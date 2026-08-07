# 品牌知识库 API · 竞品 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 交付竞品信息创建/恢复/编辑/删除，以及列表（`keyword` 搜索 + `vector_task_status` 批量查询防 N+1）与详情接口；跨表原子维护 Brand + CompetitorKb，由品牌名/别名/描述/URL 派生正文哈希（**不含图片**），并创建真实 pending 竞品知识任务。竞品图片不提供独立接口：统一使用 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) 图片 API（按竞品 `brand_id` 归属、`group_id` 恒空、不刷新派生内容、不创建任务）；本计划仅在竞品整体删除时联动删除该竞品全部图片。

**Architecture:** `competitors` Schema/Service/API；复用 OSS 确认与任务去重；竞品整体删除联动图片删除；编辑与删除串行锁定同一 `geo_competitor_kb`（SPEC §13.3）。

**Depends on:** [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md)；任务非终态去重能力见 [`PLAN-02-品牌知识.md`](./PLAN-02-品牌知识.md)；竞品图片归统一图片 API 见 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md)。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/competitors.py` | 竞品信息 API（含列表/详情） |
| `backend/app/geo_generate/schemas/competitors.py` | 竞品输入输出（Create/Update/Item/Detail） |
| `backend/app/geo_generate/services/competitors.py` | 竞品跨表编排 |
| `backend/app/geo_generate/repositories/competitor_kb.py` | 竞品仓储：扩展 `get_by_id_for_update` / `get_by_brand_id_for_update`（串行锁）与含软删行查询（复活） |
| `backend/app/geo_generate/repositories/kb_tasks.py` | 扩展 `latest_task_status_by_brand`（列表 `vector_task_status` 防 N+1） |
| `backend/app/geo_generate/repositories/images.py` | 竞品图片查询（竞品整体删除联动删图） |
| `backend/app/geo_generate/api/__init__.py` | 注册 `competitors` router |
| `backend/tests/geo_generate/test_competitor_api.py` | 竞品 API（含模块级 `project` / `competitor` fixture） |

---

### Task 8: 竞品信息 API

**Files:**
- Create: `backend/app/geo_generate/schemas/competitors.py`
- Create: `backend/app/geo_generate/services/competitors.py`
- Create: `backend/app/geo_generate/api/competitors.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify: `backend/app/geo_generate/repositories/competitor_kb.py`
- Modify: `backend/app/geo_generate/repositories/kb_tasks.py`
- Modify: `backend/app/geo_generate/repositories/images.py`
- Create: `backend/tests/geo_generate/test_competitor_api.py`

**Interfaces:**
- Produces:
  - `build_competitor_vector_content(*, brand_name, aliases, description, url) -> str`
  - `normalize_aliases(values: list[str]) -> tuple[list[str], str | None]`
  - `create_or_reactivate_competitor(db, *, project_id, payload) -> CompetitorMutationResult`
  - `update_competitor(db, *, project_id, brand_id, payload) -> CompetitorMutationResult`
  - `delete_competitor_kb(db, *, project_id, brand_id, oss_deleter) -> CompetitorMutationResult`
  - `list_competitors(db, *, project_id, keyword, page, page_size) -> tuple[list[CompetitorItem], int]`（含 `vector_task_status` 批量查询）
  - `get_competitor(db, *, project_id, brand_id) -> CompetitorDetail`
  - `latest_task_status_by_brand(db, *, project_id, brand_ids) -> dict[int, str]`（竞品仓储/任务仓储扩展）
  - `GET /projects/{project_id}/competitors`
  - `POST /projects/{project_id}/competitors`
  - `GET /projects/{project_id}/competitors/{competitor_brand_id}`
  - `PUT /projects/{project_id}/competitors/{competitor_brand_id}`
  - `DELETE /projects/{project_id}/competitors/{competitor_brand_id}`

**测试前置（fixture）：** 根 conftest 与 `geo_generate/conftest.py` 均未提供 `project` fixture（`project` 只是 `test_asset_api.py` 模块级自定义 fixture，作用域仅限该模块，不得跨模块引用）。本测试模块**必须自行定义**模块级 `project` fixture：仅创建 `MonitorProject(tenant_id=100)`（竞品创建只依赖项目租户，不依赖目标品牌；参照 `test_asset_api.py` 的 `project` 写法，不引入该模块的 fixture）。

```python
@pytest.fixture
def project(db):
    from app.geo_monitoring.models import MonitorProject

    row = MonitorProject(project_name="竞品API项目", status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
```

- [x] **Step 1: 写竞品跨表原子创建测试（含 fixture 与过滤断言）**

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
    assert brand.brand_type == "competitor"
    assert kb.content_hash
    # 按品牌 + 触发类型过滤，禁止全表 count（避免 fixture 间任务互相污染）
    tasks = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == brand.id,
            BrandKbTask.trigger_type == "competitor_created",
        )
    ).all()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.task_type == "competitor_vectorize"
    assert task.status == "pending"
    assert task.retry_count == 0
    assert task.completed_at is None
```

- [x] **Step 2: 写确定性正文测试（含空字段渲染规则）**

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


def test_competitor_vector_content_omits_empty_optional_fields():
    assert build_competitor_vector_content(
        brand_name="A", aliases=[], description=None, url="https://a.test"
    ) == "竞品名称：A\n竞品URL：https://a.test"


def test_competitor_vector_content_joins_multiple_aliases():
    assert build_competitor_vector_content(
        brand_name="A", aliases=["A1", "A2"], description="D", url="https://a.test"
    ) == "竞品名称：A\n竞品别名：A1,A2\n竞品描述：D\n竞品URL：https://a.test"
```

竞品 `vector_content` 只由品牌名、别名、描述和 URL 确定性生成，**不包含图片**；竞品图片增删不刷新派生内容（SPEC §11.6）。渲染规则（SPEC 未逐字定义，本计划约定并固化）：名称与 URL 必填、始终渲染；`aliases` 为空或 None 时省略「竞品别名」行，多别名以英文逗号连接；`description` 为空或 None 时省略「竞品描述」行；行序固定为 名称 → 别名 → 描述 → URL。

- [x] **Step 3: 实现别名规范化**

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

配套测试：

```python
def test_normalize_aliases_dedupes_and_joins():
    aliases, joined = normalize_aliases([" 乌镇 ", "乌镇", "Wuzhen"])
    assert aliases == ["乌镇", "Wuzhen"]
    assert joined == "乌镇,Wuzhen"


def test_normalize_aliases_rejects_comma_or_blank():
    with pytest.raises(BusinessException) as exc:
        normalize_aliases(["乌镇,西塘"])
    assert exc.value.code == 42212
    with pytest.raises(BusinessException) as exc:
        normalize_aliases(["  "])
    assert exc.value.code == 42212
```

- [x] **Step 4: 写创建、恢复、编辑测试（覆盖 SPEC §11.2 四情形与 §11.4 去重语义）**

```python
def test_create_competitor_duplicate_active_name_conflicts(client, project):
    # 情形 1：活动竞品品牌 + 活动竞品信息同时存在 → 40012
    client.post(f"/api/geo-generate/projects/{project.id}/competitors",
                json={"brand_name": "乌镇景区", "url": "https://example.com"})
    response = client.post(f"/api/geo-generate/projects/{project.id}/competitors",
                           json={"brand_name": "乌镇景区", "url": "https://example.com"})
    assert response.json()["code"] == 40012


def test_create_competitor_reactivates_soft_deleted_kb(client, db, project):
    # 情形 2：活动竞品品牌但竞品信息已软删 → 复用并恢复原 competitor_kb_id
    first = client.post(f"/api/geo-generate/projects/{project.id}/competitors",
                        json={"brand_name": "乌镇景区", "url": "https://example.com"}).json()["data"]
    client.delete(f"/api/geo-generate/projects/{project.id}/competitors/{first['brand_id']}",
                  ...)  # 删除需 OSS，见 Step 6；此用例可先直接软删 CompetitorKb 行造数
    kb = db.get(CompetitorKb, first["competitor_kb_id"])
    kb.is_deleted = True
    db.commit()
    second = client.post(f"/api/geo-generate/projects/{project.id}/competitors",
                         json={"brand_name": "乌镇景区", "url": "https://example.com"}).json()["data"]
    assert second["competitor_kb_id"] == first["competitor_kb_id"]
    assert db.get(CompetitorKb, first["competitor_kb_id"]).is_deleted is False


def test_create_competitor_resurrects_soft_deleted_brand(client, db, project):
    # 情形 3：同名品牌整体软删 → 复用原 brand_id 与 competitor_kb_id
    # （uq_geo_brand_project_name / uq_geo_competitor_kb_brand 是含软删行的硬唯一约束，
    #   直接插新行会 IntegrityError，复活复用是必须实现的分支）
    first = client.post(...).json()["data"]
    brand = db.get(Brand, first["brand_id"])
    brand.is_deleted = True
    db.commit()
    db.get(CompetitorKb, first["competitor_kb_id"]).is_deleted = True
    db.commit()
    second = client.post(...).json()["data"]
    assert second["brand_id"] == first["brand_id"]
    assert second["competitor_kb_id"] == first["competitor_kb_id"]


def test_update_competitor_creates_task_when_hash_changes(client, db, project):
    created = client.post(...).json()["data"]
    response = client.put(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}",
        json={"brand_name": "乌镇景区", "aliases": ["乌镇"], "description": "新描述",
              "url": "https://example.com"},
    )
    assert response.json()["code"] == 0
    task = db.scalars(select(BrandKbTask).where(
        BrandKbTask.brand_id == created["brand_id"],
        BrandKbTask.trigger_type == "competitor_updated",
    )).all()
    assert len(task) == 1
    kb = db.get(CompetitorKb, created["competitor_kb_id"])
    assert task[0].input_hash == canonical_sha256({
        "competitor_kb_id": kb.id,
        "content_hash": kb.content_hash,
        "is_deleted": False,
    })


def test_update_competitor_no_change_is_idempotent(client, db, project):
    created = client.post(...).json()["data"]
    payload = {"brand_name": "乌镇景区", "aliases": ["乌镇"], "url": "https://example.com"}
    response = client.put(f".../competitors/{created['brand_id']}", json=payload)
    assert response.json()["code"] == 0
    assert db.scalar(select(func.count()).select_from(BrandKbTask).where(
        BrandKbTask.brand_id == created["brand_id"],
        BrandKbTask.trigger_type == "competitor_updated",
    )) == 0  # 内容无变化零副作用，不创建重复任务


def test_update_competitor_renaming_conflict_returns_40012(client, project):
    client.post(f".../competitors", json={"brand_name": "竞品A", "url": "https://a.test"})
    b = client.post(f".../competitors", json={"brand_name": "竞品B", "url": "https://b.test"}).json()["data"]
    response = client.put(f".../competitors/{b['brand_id']}",
                          json={"brand_name": "竞品A", "url": "https://b.test"})
    assert response.json()["code"] == 40012


def test_update_competitor_rejects_cross_tenant(db, auth_context, project):
    # 服务层跨租户：auth_context(tenant_id=200) 后归属校验抛 40400（同 test_service_scope 模式）
    created = ...  # 先创建竞品
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        update_competitor(db, project_id=project.id, brand_id=created["brand_id"], payload=...)
    assert exc.value.code == 40400
```

`...` 占位仅为示例简写，实现时补全为完整请求；情形 2/3 的软删造数可参照监测侧 `test_monitor_setup.py::_seed_soft_deleted_brand` 直接改 ORM 行。

- [x] **Step 5: 实现创建、恢复和更新**

同一事务维护 `Brand` 和 `CompetitorKb`。名称唯一校验复用监测侧 repository，冲突返回监测侧既有码 `40012`；不得调用会提前 commit 的监测侧 `create_brand` 服务（复活逻辑按监测侧 `_resurrect_or_create_brand` 模式自行实现，复用 `brand_repo.find_duplicate_name` / `find_soft_deleted_by_name`）。

创建（SPEC §11.2 四情形）：

1. 活动同名品牌存在（含 target/competitor）→ `40012`；
2. 活动竞品品牌但 `CompetitorKb` 软删 → 复用并恢复原信息行（需仓储支持查含软删行）；
3. 同名品牌整体软删 → 复活原 `Brand` 并复用原 `CompetitorKb` ID（硬唯一约束要求，不得插新行）；
4. 不存在 → 新建 `brand_type=competitor` 品牌 + 竞品信息。

创建、恢复、编辑任务均先写入对应 `trigger_type`，再执行 `task_type = resolve_task_type(trigger_type)`；`competitor_created`、`competitor_updated` 和 `competitor_deleted` 均推导为 `competitor_vectorize`，不得手写任务类型与触发类型组合。**去重口径（SPEC §12.3）：** 创建/编辑任务统一先调 `find_non_terminal_task`（五维 + 非终态，复用 PLAN-00 helper，禁止第二套去重；`trigger_type` 参与五维查重，竞品场景实际少命中，命中则返回已有任务）；`input_hash` 一律 `canonical_sha256(...)`。

创建/编辑任务输入与哈希：

```python
trigger_type = "competitor_created"  # 或 "competitor_updated"
task_payload = {
    "task_type": resolve_task_type(trigger_type),   # → competitor_vectorize
    "trigger_type": trigger_type,
    "trigger_id": competitor.id,
    "source_material_ids": [],
    "input_hash": canonical_sha256({
        "competitor_kb_id": competitor.id,
        "content_hash": competitor.content_hash,
        "is_deleted": False,
    }),
    "status": "pending",
}
```

**编辑（SPEC §11.4）：** 修改前必须 `get_by_brand_id_for_update` 锁定 `geo_competitor_kb`（串行锁，SPEC §13.3），校验项目/品牌/租户归属后更新 `geo_brand.brand_name` 与普通字段 → 重算 `vector_content` / `content_hash`（图片不参与）→ 哈希有变化才创建 `competitor_updated` 任务；无变化零副作用。更新 `brand_name` 前先 `find_duplicate_name` 校验（排除自身），冲突 `40012`，避免撞 `uq_geo_brand_project_name` 硬约束产生 500。

- [x] **Step 6: 写列表、详情与删除测试**

```python
def test_list_competitors_filters_by_keyword(client, project):
    client.post(..., json={"brand_name": "乌镇景区", "url": "https://wuzhen.test"})
    client.post(..., json={"brand_name": "西湖", "url": "https://xihu.test"})
    body = client.get(f"/api/geo-generate/projects/{project.id}/competitors",
                      params={"keyword": "乌镇"}).json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["brand_name"] == "乌镇景区"
    # keyword 同时匹配名称或 URL（SPEC §11.3）


def test_list_competitors_vector_task_status_no_n_plus_one(client, db, project):
    # 两个竞品各挂不同状态任务，断言列表 vector_task_status 一次批量查询取到
    a = client.post(...).json()["data"]
    b = client.post(...).json()["data"]
    # 直接改任务状态造数：a → success，b → pending
    ...  # update BrandKbTask status
    body = client.get(f"/api/geo-generate/projects/{project.id}/competitors").json()["data"]
    by_id = {item["brand_id"]: item for item in body["items"]}
    assert by_id[a["brand_id"]]["vector_task_status"] == "success"
    assert by_id[b["brand_id"]]["vector_task_status"] == "pending"


def test_get_competitor_detail_omits_vector_content(client, project):
    created = client.post(...).json()["data"]
    body = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}"
    ).json()["data"]
    assert body["brand_id"] == created["brand_id"]
    assert body["competitor_kb_id"] == created["competitor_kb_id"]
    assert "vector_content" not in body          # 服务端派生缓存，不对外返回（SPEC §11.3）
    assert "images" not in body                  # 详情不返回图片列表


def test_get_competitor_detail_rejects_unknown_brand(client, project):
    response = client.get(f"/api/geo-generate/projects/{project.id}/competitors/999999")
    assert response.json()["code"] == 40400


def test_list_competitors_rejects_cross_tenant(db, auth_context, project):
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        list_competitors(db, project_id=project.id, keyword=None, page=1, page_size=10)
    assert exc.value.code == 40400


def test_delete_competitor_oss_failure_keeps_everything(client, db, project, fake_oss):
    created = client.post(...).json()["data"]
    brand_id = created["brand_id"]
    # 预置 2 张竞品图片（直接走图片 API 或 ORM 造数）
    ...  # KbImage(project_id, brand_id, oss_id="OSS-1"/"OSS-2", group_id=None)
    fake_oss.delete_many.side_effect = RuntimeError("delete failed")
    response = client.delete(f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}")
    assert response.status_code == 502
    assert response.json()["code"] == 50221
    # 竞品与图片均未软删、无 competitor_deleted 任务
    kb = db.scalars(select(CompetitorKb).where(
        CompetitorKb.brand_id == brand_id, CompetitorKb.is_deleted.is_(False))).all()
    assert len(kb) == 1
    images = db.scalars(select(KbImage).where(
        KbImage.brand_id == brand_id, KbImage.is_deleted.is_(False))).all()
    assert len(images) == 2
    assert db.scalar(select(func.count()).select_from(BrandKbTask).where(
        BrandKbTask.brand_id == brand_id,
        BrandKbTask.trigger_type == "competitor_deleted",
    )) == 0


def test_delete_competitor_soft_deletes_kb_images_keeps_brand(client, db, project, fake_oss):
    created = client.post(...).json()["data"]
    brand_id = created["brand_id"]
    ...  # 预置 1 张图片
    response = client.delete(f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}")
    assert response.json()["code"] == 0
    kb = db.scalars(select(CompetitorKb).where(
        CompetitorKb.brand_id == brand_id, CompetitorKb.is_deleted.is_(False))).all()
    assert len(kb) == 0
    assert db.scalar(select(func.count()).select_from(KbImage).where(
        KbImage.brand_id == brand_id, KbImage.is_deleted.is_(False))) == 0
    brand = db.get(Brand, brand_id)
    assert brand is not None and brand.is_deleted is False   # 保留监测侧品牌
    task = db.scalars(select(BrandKbTask).where(
        BrandKbTask.brand_id == brand_id,
        BrandKbTask.trigger_type == "competitor_deleted",
    )).one()
    assert task.task_type == "competitor_vectorize"
    assert task.status == "pending"
    assert task.input_hash == canonical_sha256({
        "competitor_kb_id": created["competitor_kb_id"],
        "is_deleted": True,
    })
```

`fake_oss` 来自 `geo_generate/conftest.py`（override `get_oss_confirmer` / `get_oss_deleter`）；OSS 删除失败断言模式参照 `test_asset_api.py::test_delete_images_rolls_back_when_oss_delete_fails`（HTTP 502 + `50221` + DB 未删）。跨租户 40400 参照 `test_service_scope.py::test_require_target_brand_rejects_cross_tenant` 的 `auth_context(tenant_id=200)` 模式。

- [x] **Step 7: 实现列表与详情**

`GET /projects/{project_id}/competitors`（参数 `keyword`、`page`、`page_size`）与 `GET /projects/{project_id}/competitors/{competitor_brand_id}`，对齐 SPEC §11.3：

- 复用现有 `repositories/competitor_kb.list_competitors`（join Brand 按名称/URL 模糊搜索，`updated_at DESC, id DESC` 排序，SPEC §4.4）；service 先 `ensure_project_tenant_access`，再校验每项 `Brand` 归属。
- **防 N+1：** 列表 `vector_task_status` 必须一次批量查询（SPEC §11.3）。扩展任务仓储：

```python
def latest_task_status_by_brand(
    db: Session, *, project_id: int, brand_ids: list[int], task_type: str
) -> dict[int, str]:
    """按品牌批量取最新任务状态，一次 SQL 防 N+1。

    「最新」语义约定：同一品牌按任务 id DESC 取第一条（created_at 同事务内可能相同，
    id 单调递增更可靠）；无任务返回 None（不在返回 dict 中）。task_type 固定传
    "competitor_vectorize"，避免其他任务类型干扰竞品状态。
    """
    ...
```

service 层一次调用取回 `{brand_id: status}`，逐项回填 `CompetitorItem.vector_task_status`，禁止逐品牌查询。
- 详情：校验 `brand_type=competitor` + 项目/租户归属（复用 `scope.require_brand(..., brand_type="competitor")`），无效/跨租户/已删一律 `40400`；返回 `CompetitorDetail`（字段同列表项，不含 `vector_content`、不含图片列表），`vector_task_status` 用同一 helper 单品牌查询。
- `aliases` 出参按英文逗号拆回 list；空串视为 `[]`。
- Router 注册进 `api/__init__.py` 的 `_SUB_ROUTERS`。

- [x] **Step 8: 实现删除（联动删除竞品图片，串行锁 + OSS 编排）**

删除操作（SPEC §11.5，顺序固定为「先 OSS 再改状态再提交」，禁止先改业务状态再调 OSS）：

1. `require_brand(..., brand_type="competitor")` 校验归属；`get_by_brand_id_for_update` 串行锁定 `geo_competitor_kb`（与编辑锁同一行，SPEC §13.3）；
2. 查询该竞品全部未删图片 `oss_id`；
3. **一次** OSS 批量删除调用（`oss_deleter.delete_many`）删除全部 `oss_id`；失败回滚返回 `50221`，竞品与图片均保持未删；
4. 成功后在事务内软删 `CompetitorKb` 和其全部图片，**保留 `Brand`**（不影响监测关注关系），创建任务：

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

5. 提交必须走 `commit_after_oss_delete`（PLAN-00 编排，参照 `services/assets.py::delete_images`）：提交失败 → `50021` 对账，OSS 对象已删但业务记录未删的脏状态可被运维定位。

响应只表示删除已受理，不表示向量清理完成。

- [x] **Step 9: 竞品图片归统一图片 API（无独立实现）**

竞品图片创建、列表、详情与批量删除由 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) 统一图片 API 提供（按竞品 `brand_id` 归属、`group_id` 恒空、不创建向量任务）。本计划不实现竞品图片接口，不刷新竞品 `vector_content` / `content_hash`；唯一保留的图片联动逻辑为 Step 8 竞品整体删除时的批量删图。相关契约与测试见 PLAN-03 `test_asset_api.py`。

- [x] **Step 10: 运行竞品测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_competitor_api.py
```

Expected: PASS，且单次执行在 60 秒内完成（含 Red-Green 过程）。

- [ ] **Step 11: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api/competitors.py backend/app/geo_generate/schemas/competitors.py backend/app/geo_generate/services/competitors.py backend/app/geo_generate/repositories/competitor_kb.py backend/app/geo_generate/repositories/kb_tasks.py backend/app/geo_generate/repositories/images.py backend/app/geo_generate/api/__init__.py backend/tests/geo_generate/test_competitor_api.py
git commit -m "feat(geo-generate): add competitor knowledge APIs"
```
