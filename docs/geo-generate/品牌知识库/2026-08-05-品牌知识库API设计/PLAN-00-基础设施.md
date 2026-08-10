# 品牌知识库 API · 基础设施 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。

**Goal:** 注册 `/api/geo-generate` 鉴权路由与公共 Schema，落地任务列表查询底座（含列表字段投影），以及租户/品牌作用域、输入哈希和单对象 OSS 确认/删除事务编排。OSS 客户端 delete 的具体调用为 TODO（见 Task 2），本计划只实现服务层编排。

**Architecture:** Router 聚合鉴权；`kb_tasks` 提供真实列表查询并用 Schema 投影出站；`scope` / `task_inputs` / `oss_confirmation` 供后续页面 API 复用。不实现 AI/向量/解析执行器。任务详情与完整业务侧去重演示在 [`PLAN-02-品牌知识.md`](./PLAN-02-品牌知识.md)；本计划提供可复用的非终态查重 helper，供素材删除等路径立即使用。

**Depends on:** `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/PLAN.md` 已完成且测试通过。

**Unblocks:** 素材库、品牌知识、图片库、链接、竞品、契约收口各子计划。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/api/__init__.py` | 生成域鉴权路由聚合 |
| `backend/app/geo_generate/api/kb_tasks.py` | 任务查询 API（列表底座） |
| `backend/app/geo_generate/api/deps.py` | OSS confirmer / deleter 依赖注入点 |
| `backend/app/geo_generate/schemas/__init__.py` | schemas 包 |
| `backend/app/geo_generate/schemas/common.py` | 公共枚举、分页与基础输出 |
| `backend/app/geo_generate/schemas/tasks.py` | 任务列表/详情输出 |
| `backend/app/geo_generate/services/__init__.py` | services 包 |
| `backend/app/geo_generate/services/kb_tasks.py` | 任务查询与非终态查重 helper |
| `backend/app/geo_generate/services/scope.py` | 租户、项目、品牌和资源归属 |
| `backend/app/geo_generate/services/oss_confirmation.py` | 单对象 OSS confirm / delete 与确认后提交 |
| `backend/app/geo_generate/services/task_inputs.py` | 规范化输入与 SHA-256 |
| `backend/app/api/router.py` | include 生成域 router |
| `backend/tests/geo_generate/conftest.py` | 生成域共享 fixture（含鉴权 client、fake OSS） |
| `backend/tests/geo_generate/test_api_contract.py` | 前缀、鉴权、列表投影与 OpenAPI |
| `backend/tests/geo_generate/test_service_scope.py` | 租户和归属校验 |
| `backend/tests/geo_generate/test_oss_confirmation.py` | OSS 成功、失败和提交失败 |

---

### Task 1: 路由、Schema 基础和鉴权契约

**Files:**
- Create: `backend/app/geo_generate/api/__init__.py`
- Create: `backend/app/geo_generate/api/kb_tasks.py`
- Create: `backend/app/geo_generate/api/deps.py`
- Create: `backend/app/geo_generate/schemas/__init__.py`
- Create: `backend/app/geo_generate/schemas/common.py`
- Create: `backend/app/geo_generate/schemas/tasks.py`
- Create: `backend/app/geo_generate/services/__init__.py`
- Create: `backend/app/geo_generate/services/kb_tasks.py`
- Modify: `backend/app/geo_generate/repositories/kb_tasks.py`
- Modify: `backend/app/api/router.py`
- Create: `backend/tests/geo_generate/conftest.py`
- Create: `backend/tests/geo_generate/test_api_contract.py`

**Interfaces:**
- Consumes: `require_api_auth`、`paginate`（`app.core.response`）、`task_types.TASK_TYPES`
- Produces: `geo_generate_router`；`MaterialStatus`、`KbTaskType`、`KbTaskStatus`；`KbTaskListItem`；`get_oss_confirmer` / `get_oss_deleter`；真实任务列表查询（已投影）

- [ ] **Step 1: 准备生成域测试夹具，再写失败测试**

`auth_enabled_client` 目前只定义在 `backend/tests/test_security.py`，**不能**被其他测试模块直接注入。在 `backend/tests/geo_generate/conftest.py` 抽取等价 fixture（可从 `test_security.py` 复用构造逻辑），供本目录测试使用。同时提供可 override 的 `fake_oss`（同时具备 `confirm` / `delete`，默认成功）。

```python
def test_geo_generate_route_requires_auth(auth_enabled_client):
    response = auth_enabled_client.get(
        "/api/geo-generate/projects/1/kb-tasks"
    )
    assert response.status_code == 401
    assert response.json()["code"] == 401
```

- [ ] **Step 2: 运行测试并确认失败**

Run:

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_api_contract.py
```

Expected: FAIL，路由返回 404（或 fixture 未就绪时的收集错误；先保证 fixture 可收集）。

- [ ] **Step 3: 定义公共枚举与任务列表 Schema**

`KbTaskType` 取值必须与 `app.geo_generate.task_types.TASK_TYPES` 一致，禁止另维护漂移副本（可用 `StrEnum` 成员对齐该 frozenset，或从单一常量生成）。

```python
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class MaterialStatus(StrEnum):
    PENDING = "pending"
    PARSING = "parsing"
    READY = "ready"
    PARSE_FAILED = "parse_failed"
    DELETING = "deleting"
    DELETED = "deleted"
    DELETION_FAILED = "deletion_failed"


class KbTaskType(StrEnum):
    MATERIAL_VECTORIZE = "material_vectorize"
    KB_REBUILD = "kb_rebuild"
    KB_MANUAL = "kb_manual"
    COMPETITOR_VECTORIZE = "competitor_vectorize"


class KbTaskStatus(StrEnum):
    PENDING = "pending"
    REBUILDING = "rebuilding"
    VECTORIZING = "vectorizing"
    SUCCESS = "success"
    FAILED = "failed"


class KbTaskListItem(BaseModel):
    """列表出站：不得包含 source_material_ids / input_hash（SPEC §12.1）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_id: int
    task_type: KbTaskType
    trigger_type: str
    trigger_id: int | None
    status: KbTaskStatus
    retry_count: int
    error_message: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
```

- [ ] **Step 4: 注册鉴权路由与 OSS 依赖注入点**

```python
from fastapi import APIRouter, Depends

from app.core.security import require_api_auth


router = APIRouter(
    prefix="/geo-generate",
    tags=["GEO 生成与分析"],
    dependencies=[Depends(require_api_auth)],
)
```

在 `backend/app/api/router.py` 中 include：

```python
from app.geo_generate.api import router as geo_generate_router

api_router.include_router(geo_generate_router)
```

在 `api/deps.py` 定义可替换依赖（后续素材/图片 API 统一使用；测试通过 `app.dependency_overrides` 注入 `fake_oss`）：

```python
def get_oss_confirmer():
    """返回具备 confirm(biz_id=..., oss_id=...) 的对象；默认接监测侧 OSSClient。"""
    ...


def get_oss_deleter():
    """返回具备 delete(oss_id=...) 与 delete_many(oss_ids=...) 协议的对象。

    具体 HTTP 调用为本主题 TODO；默认实现可先抛明确的 NotImplementedError，
    测试必须 override，不得连接真实 OSS。
    """
    ...
```

- [ ] **Step 5: 实现真实任务列表服务和路由（含投影与排序）**

仓储 `kb_tasks.list_tasks`：
- `brand_id` 改为可空；为空时不添加品牌条件。
- 排序改为 `updated_at DESC, id DESC`（SPEC §4.4），不得继续使用 `created_at`。

Service 调用 `ensure_project_tenant_access` 后返回真实查询结果，不硬编码空列表。

Router **必须**经 `KbTaskListItem` 投影后再分页，禁止把 ORM 直接丢进 `paginate`：

```python
@router.get("/projects/{project_id}/kb-tasks")
def list_kb_tasks(
    project_id: int = Path(..., ge=1),
    brand_id: int | None = Query(None, ge=1),
    task_type: KbTaskType | None = Query(None),
    status: KbTaskStatus | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = kb_task_service.list_tasks(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type.value if task_type else None,
        status=status.value if status else None,
        page=page,
        page_size=page_size,
    )
    items = [KbTaskListItem.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)
```

契约测试须断言列表项不含大字段：

```python
def test_kb_task_list_omits_input_snapshot_fields(client, db, sample_kb_task):
    body = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}/kb-tasks"
    ).json()
    item = body["data"]["items"][0]
    assert "source_material_ids" not in item
    assert "input_hash" not in item
```

- [ ] **Step 6: 运行契约测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_api_contract.py
```

Expected: PASS。

- [ ] **Step 7: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/api backend/app/geo_generate/schemas backend/app/geo_generate/services backend/app/geo_generate/repositories/kb_tasks.py backend/app/api/router.py backend/tests/geo_generate/conftest.py backend/tests/geo_generate/test_api_contract.py
git commit -m "feat(geo-generate): register authenticated API router"
```

---

### Task 2: 作用域校验、输入哈希和 OSS 确认事务

**Files:**
- Create: `backend/app/geo_generate/services/scope.py`
- Create: `backend/app/geo_generate/services/task_inputs.py`
- Create: `backend/app/geo_generate/services/oss_confirmation.py`
- Modify: `backend/app/geo_generate/services/kb_tasks.py`（非终态查重 helper）
- Modify: `backend/app/geo_generate/repositories/kb_tasks.py`（按需补查重查询）
- Create: `backend/tests/geo_generate/test_service_scope.py`
- Create: `backend/tests/geo_generate/test_oss_confirmation.py`

**Interfaces:**
- Consumes: `ensure_project_tenant_access`、监测侧 `Brand` repository、OSS confirmer 协议
- Produces:
  - `require_target_brand(db, project_id) -> Brand`
  - `require_brand(db, project_id, brand_id, brand_type) -> Brand`
  - `canonical_sha256(payload: object) -> str`
  - `sha256_text(content: str) -> str`
  - `material_input_hash(materials) -> tuple[list[int], str]`
  - `find_non_terminal_task(db, *, project_id, brand_id, task_type, trigger_type, input_hash) -> BrandKbTask | None`
  - `confirm_oss_entity(db, entity, *, oss_id, confirmer) -> None`
  - `commit_after_oss_confirm(db, *, biz_id, oss_id) -> None`
  - `delete_oss_entity(db, *, oss_id, deleter) -> None`
  - `commit_after_oss_delete(db, *, biz_id, oss_id) -> None`

批量 `delete_many(oss_ids=...)` 协议在 `get_oss_deleter` 上预留，具体编排归 [`PLAN-03-图片库.md`](./PLAN-03-图片库.md)，本计划不实现批量事务 helper。

- [ ] **Step 1: 写租户与目标品牌失败测试**

```python
def test_require_target_brand_rejects_cross_tenant(db, auth_context, project_a):
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        require_target_brand(db, project_a.id)
    assert exc.value.code == 40400
```

- [ ] **Step 2: 写规范化哈希测试**

```python
def test_material_input_hash_is_sorted_and_stable():
    materials = [
        SimpleNamespace(id=2, content_hash="b" * 64),
        SimpleNamespace(id=1, content_hash="a" * 64),
    ]
    ids, digest = material_input_hash(materials)
    assert ids == [1, 2]
    assert digest == canonical_sha256([
        {"material_id": 1, "content_hash": "a" * 64},
        {"material_id": 2, "content_hash": "b" * 64},
    ])
```

- [ ] **Step 3: 写 OSS 失败回滚测试**

```python
def test_confirm_failure_rolls_back_row(db, target_brand):
    confirmer = Mock()
    confirmer.confirm.side_effect = RuntimeError("confirm failed")
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="a.png",
        oss_id="OSS-1",
    )

    with pytest.raises(BusinessException) as exc:
        confirm_oss_entity(db, row, oss_id="OSS-1", confirmer=confirmer)

    assert exc.value.code == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0
    confirmer.confirm.assert_called_once()
```

- [ ] **Step 4: 实现统一作用域校验**

```python
def require_target_brand(db: Session, project_id: int) -> Brand:
    ensure_project_tenant_access(db, project_id)
    brand_id = brand_repo.find_target_brand_id(db, project_id)
    brand = brand_repo.get_by_id(db, brand_id) if brand_id is not None else None
    if brand is None or brand.is_deleted or brand.status != "active":
        raise BusinessException("目标品牌不存在", code=40400)
    return brand
```

所有资源级 helper 必须同时比较 `project_id`、`brand_id`、`is_deleted`，不得只按资源 ID 查询后返回。

- [ ] **Step 5: 实现规范化 JSON 哈希与非终态查重 helper**

```python
def canonical_sha256(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
```

`find_non_terminal_task` 严格按 SPEC §12.3：

```text
project_id, brand_id, task_type, trigger_type, input_hash
status IN (pending, rebuilding, vectorizing)
is_deleted = false
```

命中则返回已有任务，不抛冲突码。后续素材删除 / AI 归纳必须复用此 helper，禁止平行实现第二套去重。

- [ ] **Step 6: 实现单对象 OSS 确认/删除编排**

```python
def confirm_oss_entity(db, entity, *, oss_id: str, confirmer) -> None:
    db.add(entity)
    try:
        db.flush()
        confirmer.confirm(biz_id=str(entity.id), oss_id=oss_id)
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 业务确认失败",
            code=50220,
            status_code=502,
        ) from exc


def commit_after_oss_confirm(db, *, biz_id: int, oss_id: str) -> None:
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "oss confirmed but database commit failed biz_id=%s oss_id=%s",
            biz_id,
            oss_id,
        )
        raise BusinessException(
            message="OSS 已确认但业务记录保存失败，需要运维对账",
            code=50020,
            status_code=500,
        ) from exc
```

调用服务在 `confirm_oss_entity` 返回后完成该对象必须同步写入的确定性字段和任务，再调用 `commit_after_oss_confirm`。后者通过请求日志上下文自动带出 `request_id`。

删除侧调用顺序（调用方必须遵守，禁止先改业务状态再调 OSS）：

```text
1. 开启事务并锁定业务行
2. delete_oss_entity(...)          # 仅 OSS 删除；失败则 rollback → 50221
3. 更新业务状态（如 deleting / 软删除）并创建必要任务
4. commit_after_oss_delete(...)    # 提交失败 → 50021 对账
```

`delete_oss_entity` 本身不修改业务字段，只负责 OSS 调用与失败回滚：

```python
def delete_oss_entity(db, *, oss_id: str, deleter) -> None:
    try:
        deleter.delete(oss_id=oss_id)
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 对象删除失败",
            code=50221,
            status_code=502,
        ) from exc


def commit_after_oss_delete(db, *, biz_id: int, oss_id: str) -> None:
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "oss deleted but database commit failed biz_id=%s oss_id=%s",
            biz_id,
            oss_id,
        )
        raise BusinessException(
            message="OSS 对象已删除但业务记录保存失败，需要运维对账",
            code=50021,
            status_code=500,
        ) from exc
```

> TODO：`deleter.delete` / `delete_many` 的具体 OSS 调用（HTTP 端点、参数、鉴权）不在本计划实现，需 OSS 平台提供删除接口契约后由 OSS 客户端补齐；现有 `oss_client.py` 仅具备 upload / confirm。服务层只定义 deleter 协议与失败回滚/提交编排。

OSS delete 失败回滚测试须覆盖「事务内已有脏写」场景，而不仅是空操作：

```python
def test_delete_failure_rolls_back_status_change(db, ready_material):
    deleter = Mock()
    deleter.delete.side_effect = RuntimeError("delete failed")
    ready_material.status = "deleting"  # 模拟错误地把状态变更放在 OSS 之前或同事务
    db.flush()
    with pytest.raises(BusinessException) as exc:
        delete_oss_entity(db, oss_id="OSS-1", deleter=deleter)
    assert exc.value.code == 50221
    db.refresh(ready_material)
    assert ready_material.status == "ready"
    deleter.delete.assert_called_once_with(oss_id="OSS-1")
```

正确调用方示例（供素材/图片服务照抄，不在本 Task 实现业务状态机）：

```python
# 伪代码：先 OSS，再改状态
delete_oss_entity(db, oss_id=material.oss_id, deleter=deleter)
material.status = "deleting"
# ... 创建任务 ...
commit_after_oss_delete(db, biz_id=material.id, oss_id=material.oss_id)
```

- [ ] **Step 7: 运行共享服务测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_service_scope.py backend/tests/geo_generate/test_oss_confirmation.py
```

Expected: PASS。

- [ ] **Step 8: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/services backend/app/geo_generate/repositories/kb_tasks.py backend/tests/geo_generate/test_service_scope.py backend/tests/geo_generate/test_oss_confirmation.py
git commit -m "feat(geo-generate): add scope hash and OSS confirmation services"
```
