# 同步关注竞品 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 交付 `POST /api/geo-generate/projects/{project_id}/competitors/sync`：将项目配置中的活动竞品 Brand 同步为 `geo_competitor_kb`（新建或软删复活），不创建向量任务，不改动已有活动 KB，不改 GET 列表语义。

**Architecture:** 在既有 `competitors` Schema/Service/API 上增量增加 sync；配置侧复用 `geo_monitoring` 的 Brand / BrandAlias 查询；KB 侧复用 `competitor_kb` 仓储与派生正文工具（扩展 `url` 可空）。单事务批量处理，响应仅返回计数 + UI 精简项。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（或 Windows 等价路径）。
- Red-Green TDD：先写失败测试，再最小实现。
- 不修改前端；不在 GET 列表中加入空回填。
- 同步路径禁止创建 `geo_brand_kb_task`。
- 敏感信息不入库、不入文档示例。
- GEO 文档变更同步本目录检查与 `FEATURE_CHANGES.md`（实现交付时）。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/schemas/competitors.py` | `CompetitorSyncItem` / `CompetitorSyncResult` |
| `backend/app/geo_generate/services/competitors.py` | `sync_watched_competitors`；`build_competitor_vector_content` 支持 `url=None`；同步用别名规范化（丢弃非法项） |
| `backend/app/geo_generate/api/competitors.py` | `POST .../competitors/sync` |
| `backend/app/geo_monitoring/repositories/brands.py` | 可选：无截断列举项目下活动竞品 Brand（若 service 内 select 更短则不必改） |
| `backend/tests/geo_generate/test_competitor_api.py` | sync 行为测试 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | 移出排除项、登记路由 |
| `docs/geo-generate/API接口文档.md` | 竞品章节补充 sync |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录 |

---

### Task 1: Schema + 失败测试（创建/跳过/复活/无任务）

**Files:**
- Modify: `backend/app/geo_generate/schemas/competitors.py`
- Modify: `backend/tests/geo_generate/test_competitor_api.py`
- Test: `backend/tests/geo_generate/test_competitor_api.py`

**Interfaces:**
- Produces:
  - `CompetitorSyncItem(brand_id, brand_name, aliases, description, url)`
  - `CompetitorSyncResult(created_count, reactivated_count, skipped_count, items)`

- [ ] **Step 1: 增加 Schema**

```python
class CompetitorSyncItem(BaseModel):
    brand_id: int
    brand_name: str
    aliases: list[str]
    description: str | None
    url: str | None


class CompetitorSyncResult(BaseModel):
    created_count: int
    reactivated_count: int
    skipped_count: int
    items: list[CompetitorSyncItem]
```

- [ ] **Step 2: 写失败测试（核心行为）**

复用模块 `project` fixture。先插入配置竞品 Brand（及可选 alias / description / official_domain），再调 sync。

```python
def test_sync_watched_competitors_creates_from_project_brands(client, db, project):
    # 准备：active competitor Brand + alias + description + https official_domain
    # 调用 POST .../competitors/sync
    # 断言 created_count=1, items[0] 含 brand_id/name/aliases/description/url
    # 断言无 BrandKbTask（trigger_type 以 competitor_ 开头的 count 为 0）

def test_sync_watched_competitors_skips_active_kb(client, db, project):
    # 已有活动 KB → skipped_count=1，字段不被覆盖

def test_sync_watched_competitors_reactivates_soft_deleted_and_clears_fields(
    client, db, project
):
    # 软删 KB 原有 url/aliases → sync 后复活且 aliases=[]、description/url=null
    # competitor_kb_id 不变；无新任务

def test_sync_watched_competitors_rejects_cross_tenant(db, auth_context, project):
    # 与现有 list/create 跨租户测试同模式 → 40400
```

- [ ] **Step 3: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  -k sync_watched --timeout=60
```

Expected: FAIL（路由或 service 不存在）

- [ ] **Step 4: Commit（仅当用户要求提交时执行）**

---

### Task 2: Service 同步编排 + API 路由

**Files:**
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/app/geo_generate/api/competitors.py`
- Test: `backend/tests/geo_generate/test_competitor_api.py`

**Interfaces:**
- Consumes: Task 1 Schema；`competitor_kb_repo.*`；`brand_repo` / BrandAlias 查询；`ensure_project_tenant_access`；`stamp_tenant_fields`；`stamp_updated_by`；`sha256_text`
- Produces:
  - `build_competitor_vector_content(*, brand_name, aliases, description, url: str | None) -> str`
  - `sync_watched_competitors(db, *, project_id: int) -> CompetitorSyncResult`
  - `POST /projects/{project_id}/competitors/sync`

- [ ] **Step 1: 扩展 `build_competitor_vector_content`**

`url` 改为 `str | None`；仅当 `url` 非空时追加 `竞品URL：...` 行。更新既有单测（若有强制 URL 行断言）保持兼容。

- [ ] **Step 2: 实现映射辅助与 `sync_watched_competitors`**

伪代码（逻辑以 SPEC §5 为准）：

```python
def sync_watched_competitors(db: Session, *, project_id: int) -> CompetitorSyncResult:
    ensure_project_tenant_access(db, project_id)
    brands = _list_all_active_competitor_brands(db, project_id)  # id ASC, 无截断
    created = reactivated = skipped = 0
    items: list[CompetitorSyncItem] = []
    for brand in brands:
        kb = competitor_kb_repo.get_by_brand_id_including_deleted(db, brand.id)
        if kb is not None and not kb.is_deleted:
            skipped += 1
            continue
        if kb is None:
            aliases, aliases_joined, description, url = _map_from_monitoring(db, brand)
            kb = competitor_kb_repo.create_competitor_kb(...)
            stamp_tenant_fields(kb)
            _apply_content_fields(...)  # 需支持 url=None
            created += 1
            items.append(_to_sync_item(brand, kb))
        else:
            kb.is_deleted = False
            kb.deleted_at = None
            _apply_content_fields(
                kb,
                brand_name=brand.brand_name,
                aliases=[],
                aliases_joined=None,
                description=None,
                url=None,  # 或 "" 按实现统一为可空
            )
            stamp_updated_by(kb)
            reactivated += 1
            items.append(_to_sync_item(brand, kb))
    db.commit()
    return CompetitorSyncResult(...)
```

注意：

- `_apply_content_fields` / `build_competitor_vector_content` 全面支持 `url=None`
- 同步别名规范化：**丢弃**含逗号项，不抛 `42212`
- **禁止**调用 `_ensure_competitor_task`
- 列举 Brand 须拉全量（循环分页或一次 `select` where 条件）

- [ ] **Step 3: 注册 API**

```python
@router.post(
    "/projects/{project_id}/competitors/sync",
    summary="同步关注竞品",
)
def sync_watched_competitors(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = competitor_service.sync_watched_competitors(db, project_id=project_id)
    return success(result.model_dump(mode="json"))
```

路由须注册在 `/{competitor_brand_id}` 静态冲突之前（`sync` 为固定路径段，放在动态路径路由之前）。

- [ ] **Step 4: 跑 Task 1 测试至通过**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  -k sync_watched --timeout=60
```

Expected: PASS

- [ ] **Step 5: 补充边界测试并实现**

```python
def test_sync_official_domain_without_scheme_yields_null_url(...)
def test_sync_drops_alias_containing_comma(...)
def test_sync_empty_config_returns_zero_counts(...)
def test_list_competitors_does_not_auto_sync_when_empty(...)  # GET 空列表不写库
```

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py --timeout=60
```

Expected: 全文件 PASS

---

### Task 3: 文档与契约收口

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Optional: 重导 `docs/geo-generate/apifox/geo-generate.openapi.json`

- [ ] **Step 1: 更新品牌知识库 API SPEC**

- §2.2 删除「同步关注竞品」排除项
- §6.5 路由表增加 sync
- §11 增加「同步关注竞品」小节（可摘要并链接本目录 SPEC）

- [ ] **Step 2: 更新 `API接口文档.md` 竞品章**

补充 9.x 节：路径、无 body、出参字段表、行为要点（跳过/复活清空/新建回填/无任务）。

- [ ] **Step 3: 写 `FEATURE_CHANGES.md` 条目**

含变更摘要、影响范围、验证方式（指向本测试）。

- [ ] **Step 4: 局部目录检查**

- 目录名 `YYYY-MM-DD-同步关注竞品`
- `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已同步
- 内部相对链接有效

- [ ] **Step 5:（可选）重导 OpenAPI**

服务运行时执行 `docs/geo-generate/apifox/export_openapi.py`。

---

## 验收清单

- [ ] `POST .../competitors/sync` 行为符合 [`SPEC.md`](./SPEC.md) §4–§5
- [ ] 不创建向量任务；GET 列表无空回填副作用
- [ ] `test_competitor_api.py`（含 sync）通过
- [ ] GEO 文档与 FEATURE_CHANGES 已更新
