# 品牌形象编辑 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 交付 `GET/PUT /api/geo-generate/projects/{project_id}/brand-kb/profile`，读写目标品牌名称、介绍与 `logo_oss_id`，并完成 Logo OSS confirm / 旧对象尽力删除编排。

**Architecture:** 生成域独立 Profile Schema/Service/API；通过 `require_target_brand` 寻址；写路径复用 `confirm_oss_entities`（add → flush → `confirm_batch`，bindings 单元素）/ `commit_after_oss_confirm`；换 Logo 前先独立 `flush` 映射 `40012`；旧 Logo 删除使用 best-effort（失败只打日志，不用 `delete_oss_entity` 的失败回滚路径）。无新表、无 migration。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（macOS/Linux）或 Windows 等价 `backend\.venv\Scripts\python.exe`。
- Red-Green TDD：先写失败测试，再最小实现。
- 不修改前端；不改造监测 `BrandOut`。
- 不返回 Logo URL；不联动知识项；不创建 `geo_brand_kb_task`。
- 旧 OSS 删除失败不得导致 PUT 失败。
- 敏感信息不入库、不入文档示例。
- GEO 文档变更在实现交付时同步 `FEATURE_CHANGES.md` 与主 API 文档。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/schemas/profile.py` | `BrandProfileUpdate` / `BrandProfileOut` |
| `backend/app/geo_generate/services/profile.py` | `get_brand_profile` / `update_brand_profile` |
| `backend/app/geo_generate/api/profile.py` | GET/PUT 路由 |
| `backend/app/geo_generate/api/__init__.py` | 注册 `profile_router` |
| `backend/tests/geo_generate/test_profile_api.py` | 契约与编排测试 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | 移出排除项、登记路由 |
| `docs/geo-generate/API接口文档.md` | 新增 profile 章节、接口计数 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更 |
| 可选 `docs/geo-generate/apifox/geo-generate.openapi.json` | 重导 OpenAPI |

---

### Task 1: Schema + 失败测试骨架

**Files:**
- Create: `backend/app/geo_generate/schemas/profile.py`
- Create: `backend/tests/geo_generate/test_profile_api.py`
- Test: `backend/tests/geo_generate/test_profile_api.py`

**Interfaces:**
- Produces:
  - `BrandProfileUpdate(brand_name: str, description: str, logo_oss_id: str | None)`
  - `BrandProfileOut(brand_id: int, project_id: int, brand_name: str, description: str | None, logo_oss_id: str | None, updated_at: datetime)`

- [ ] **Step 1: 增加 Schema**

```python
class BrandProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_name: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=500)
    logo_oss_id: str | None = Field(max_length=128)  # 键必填，可为 null

    # strip brand_name / description；logo_oss_id 非 null 时 strip，空串拒绝
```

- [ ] **Step 2: 写失败测试（路由尚不存在）**

复用 `geo_generate` 测试 fixture（`client` / `db` / `project` / 目标品牌）。参考 `test_material_api.py` 的 OSS fake confirmer/deleter 注入方式。

```python
def test_get_brand_profile_returns_target_fields(client, db, project):
    # 目标品牌已有 name/description/logo_oss_id
    # GET .../brand-kb/profile → 200/code=0，data 含 brand_id 与字段

def test_put_brand_profile_updates_text_without_oss_when_logo_unchanged(
    client, db, project, oss_confirmer, oss_deleter
):
    # PUT 同 logo_oss_id，改 name/description
    # confirmer/deleter 均未被调用

def test_put_brand_profile_replaces_logo_confirms_then_deletes_old(...):
    # old → new；confirm_batch(bindings 单元素) 一次；commit 后 delete(old)；不得调 confirm

def test_put_brand_profile_clear_logo_deletes_old(...):
    # logo_oss_id=null；库 null；delete(old)

def test_put_brand_profile_confirm_failure_rolls_back(...):
    # confirm_batch 抛错 → 50220，库未变；confirm 未被调用

def test_put_brand_profile_old_delete_failure_still_succeeds(...):
    # deleter 抛错 → code=0，库已是新 logo

def test_put_brand_profile_duplicate_name_40012(...):
def test_put_brand_profile_rejects_empty_or_too_long_description(...):
def test_get_brand_profile_404_without_target_brand(...):
```

- [ ] **Step 3: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_profile_api.py --timeout=60
```

Expected: FAIL（路由/service 不存在）

- [ ] **Step 4: Commit（仅当用户要求提交时执行）**

---

### Task 2: Service 编排 + API 路由

**Files:**
- Create: `backend/app/geo_generate/services/profile.py`
- Create: `backend/app/geo_generate/api/profile.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Test: `backend/tests/geo_generate/test_profile_api.py`

**Interfaces:**
- Consumes:
  - `require_target_brand`、`ensure_project_tenant_access`（若尚未被 require 覆盖）
  - `brand_repo.find_duplicate_name`（或等价）
  - `confirm_oss_entities`、`commit_after_oss_confirm`
  - `get_oss_confirmer` / `get_oss_deleter`（API Depends）
  - `stamp_updated_by`
- Produces:
  - `get_brand_profile(db, *, project_id: int) -> BrandProfileOut`
  - `update_brand_profile(db, *, project_id: int, payload: BrandProfileUpdate, confirmer, deleter) -> BrandProfileOut`
  - `GET/PUT /projects/{project_id}/brand-kb/profile`

- [ ] **Step 1: 实现 `get_brand_profile`**

```python
def get_brand_profile(db: Session, *, project_id: int) -> BrandProfileOut:
    brand = require_target_brand(db, project_id)
    return BrandProfileOut(
        brand_id=brand.id,
        project_id=brand.project_id,
        brand_name=brand.brand_name,
        description=brand.description,
        logo_oss_id=brand.logo_oss_id,
        updated_at=brand.updated_at,
    )
```

- [ ] **Step 2: 实现 `update_brand_profile`（逻辑以 SPEC §5 为准）**

伪代码：

```python
def update_brand_profile(db, *, project_id, payload, confirmer, deleter):
    brand = require_target_brand(db, project_id)
    old_logo = brand.logo_oss_id
    new_logo = payload.logo_oss_id  # 已校验

    if payload.brand_name != brand.brand_name:
        dup_id = brand_repo.find_duplicate_name(db, project_id, payload.brand_name)
        if dup_id is not None and dup_id != brand.id:
            raise BusinessException(..., code=40012)

    brand.brand_name = payload.brand_name
    brand.description = payload.description
    brand.logo_oss_id = new_logo
    stamp_updated_by(brand)

    if new_logo is not None and new_logo != old_logo:
        try:
            db.flush()  # 先暴露唯一约束 → 40012，避免 confirm_oss_entities 误标 50220
        except IntegrityError:
            db.rollback()
            raise BusinessException(..., code=40012)
        confirm_oss_entities(db, items=[(brand, new_logo)], confirmer=confirmer)
        commit_after_oss_confirm(db, biz_id=brand.id, oss_id=new_logo)
    else:
        db.add(brand)
        db.commit()

    if old_logo and old_logo != new_logo:
        try:
            deleter.delete(oss_id=old_logo)  # 或项目既有单删 API
        except Exception:
            logger.exception(
                "brand logo old oss delete failed brand_id=%s oss_id=%s",
                brand.id,
                old_logo,
            )

    db.refresh(brand)
    return BrandProfileOut(...)
```

注意：

- 禁止在旧删失败路径调用 `delete_oss_entity`（其会 rollback + `50221`）。
- `new_logo == old_logo` 时零 OSS 调用。
- 不创建任务、不碰 knowledge。

- [ ] **Step 3: 注册 API**

```python
@router.get("/projects/{project_id}/brand-kb/profile")
def get_profile(...): ...

@router.put("/projects/{project_id}/brand-kb/profile")
def put_profile(..., confirmer=Depends(get_oss_confirmer), deleter=Depends(get_oss_deleter)): ...
```

在 `api/__init__.py` 的 `_SUB_ROUTERS` 中加入 `profile_router`。

- [ ] **Step 4: 跑 Task 1 测试至通过**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_profile_api.py --timeout=60
```

Expected: PASS

- [ ] **Step 5: 补充跨租户 / 缺键 body 等边界并保持全绿**

---

### Task 3: 文档与契约收口

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Optional: `docs/geo-generate/apifox/geo-generate.openapi.json`

- [ ] **Step 1: 更新品牌知识库 API SPEC**

- [x] §2.2 删除「品牌形象独立维护 API」排除项
- [x] 路由表增加 GET/PUT profile
- [x] 可增加一小节摘要并链接本目录 SPEC

- [x] **Step 2: 更新 `API接口文档.md`**

新增「品牌形象」章节：路径、入参、出参、OSS 编排要点、错误码；接口规模 +2。

- [x] **Step 3: 写 `FEATURE_CHANGES.md` 条目**

含变更摘要、影响范围、验证方式（指向 `test_profile_api.py`）。

- [x] **Step 4: 局部目录检查**

- 目录名 `2026-08-06-品牌形象编辑`
- `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已同步
- 内部相对链接有效
- `git diff --check`

- [x] **Step 5:（可选）重导 OpenAPI**

服务运行时执行 `docs/geo-generate/apifox/export_openapi.py`。

---

## 验收清单

- [ ] GET/PUT 行为符合 [`SPEC.md`](./SPEC.md) §4–§6
- [ ] 旧 Logo 删除失败不影响保存成功
- [ ] `test_profile_api.py` 通过；相关回归未破坏
- [ ] 主 SPEC / API 文档 / FEATURE_CHANGES 已更新
