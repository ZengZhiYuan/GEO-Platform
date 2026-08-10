# 知识库私有竞品隔离 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 知识库「添加竞品」新建/复活 Brand 使用 `brand_type=kb_competitor`，使其不出现在项目配置与监测竞品范围；sync 与监测侧对 `competitor` 的既有行为保持不变。

**Architecture:** 扩展 `ck_geo_brand_type`；生成域写路径区分「新建私有」与「复用监测 competitor」；读改删/向量化/图片归属接受 `{competitor, kb_competitor}`；监测侧默认不改代码，用测试锁隔离不变量。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、Alembic、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（macOS/Linux）或 `backend\.venv\Scripts\python.exe`（Windows）。
- Red-Green TDD：先写失败测试，再最小实现。
- 不修改 `frontend/`。
- 不做存量 Brand 数据迁移。
- 不新增竞品 API 路由；不强制响应体增加 `brand_type`。
- migration `down_revision` 以实现时 `alembic heads` 为准（编写时 head=`geo_generate_0003`；若他题已占 0004，本主题用下一序号）。
- 敏感信息不入库、不入文档示例。
- GEO 文档变更同步本目录检查与 `FEATURE_CHANGES.md`。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/models.py` | `ck_geo_brand_type` 含 `kb_competitor` |
| `backend/alembic/versions/*-brand_type_kb_competitor.py` | DB check 扩展 |
| `backend/app/geo_generate/services/scope.py` | 双类型竞品归属；图片品牌含 `kb_competitor` |
| `backend/app/geo_generate/services/competitors.py` | 新建/复活写 `kb_competitor`；list/get/update/delete |
| `backend/app/geo_generate/services/vectorize.py` | `execute_competitor_vectorize` 双类型 |
| `backend/app/geo_generate/services/assets.py` | 竞品分组禁则覆盖 `kb_competitor` |
| `backend/app/geo_generate/task_types.py` | `allowed_brand_types`（或等价）避免单值误导 |
| `backend/tests/geo_generate/test_competitor_api.py` | 创建类型与复用/复活 |
| `backend/tests/geo_monitoring/test_monitor_setup.py` | 隔离：GET/保存不触及私有竞品 |
| `backend/tests/geo_generate/test_task_types.py` | 类型允许集合 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户记录 |
| 交叉引用 SPEC | 同步关注竞品 / 品牌知识库 API 设计 |

---

### Task 1: 失败测试 — 新建为 `kb_competitor` + 监测隔离

**Files:**
- Modify: `backend/tests/geo_generate/test_competitor_api.py`
- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py`
- Test: 同上

**Interfaces:**
- Consumes: 现有 competitor create API、`GET/PUT` monitor-setup（以仓库实际路径为准，见 `test_monitor_setup.py`）
- Produces: 锁定 SPEC §4.1 / §7 行为的失败测试

- [ ] **Step 1: 改写/新增生成域断言**

将 `test_create_competitor_creates_brand_kb_and_vectorize_success` 中：

```python
assert brand.brand_type == "competitor"
```

改为：

```python
assert brand.brand_type == "kb_competitor"
```

并新增（可放在同文件，复用 `_create_payload` / fixtures）：

```python
def test_create_competitor_reuses_existing_monitoring_competitor_brand(
    client, db, project, fake_kb
):
    # 先插入 active Brand(brand_type="competitor", brand_name=与 payload 同名)
    # POST /competitors
    # assert 复用同一 brand_id，且 brand.brand_type 仍为 "competitor"
    # assert CompetitorKb 已创建且向量任务 success


def test_create_competitor_resurrects_soft_deleted_brand_as_kb_competitor(
    client, db, project, fake_kb
):
    # 软删 Brand 同名（原类型可为 competitor）
    # POST /competitors
    # assert brand.is_deleted is False
    # assert brand.brand_type == "kb_competitor"
```

若已有 `test_create_competitor_resurrects_soft_deleted_brand`，直接改其 `brand_type` 断言为 `kb_competitor`，避免重复用例。

- [ ] **Step 2: 监测隔离测试**

在 `test_monitor_setup.py` 增加（session 直接插 Brand，不必先走 generate API）：

```python
def test_monitor_setup_excludes_kb_competitor_brands(
    client, project_id, session_factory
):
    # 插入 Brand: brand_type="kb_competitor", status=active, 未删除
    # GET monitor-setup → competitors 中无该 brand_name / id


def test_monitor_setup_save_does_not_soft_delete_kb_competitor(
    client, project_id, session_factory
):
    # 插入 kb_competitor Brand
    # PUT/POST 保存 setup，competitors=[] 或仅含其他 competitor
    # 再查库：该 Brand is_deleted is False，brand_type 仍为 kb_competitor
```

注意：当前 DB check 尚未允许 `kb_competitor` 时，Step 2 可能在 insert 阶段失败——允许先只提交 Step 1 的断言改写，Step 2 与 Task 2 migration 同批落地；或 Step 2 在 Task 2 之后再写。推荐顺序：**本 Task 只改 Step 1 生成域断言并确认失败 → Task 2 migration → 再补 Step 2 监测测试**。

- [ ] **Step 3: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py::test_create_competitor_creates_brand_kb_and_vectorize_success \
  --timeout=60
```

Expected: FAIL（仍得到 `competitor`）

- [ ] **Step 4: Commit（仅测试改动时可暂缓到 Task 3 后一次提交；若分提则 message 如下）**

```bash
git add backend/tests/geo_generate/test_competitor_api.py
git commit -m "$(cat <<'EOF'
test(geo-generate): expect kb_competitor for knowledge-base creates

EOF
)"
```

---

### Task 2: Migration + ORM 约束

**Files:**
- Create: `backend/alembic/versions/<date>-geo_generate_XXXX_brand_type_kb_competitor.py`
- Modify: `backend/app/geo_monitoring/models.py`（`ck_geo_brand_type`）

**Interfaces:**
- Produces: DB/ORM 允许 `brand_type='kb_competitor'`

- [ ] **Step 1: 确认 head**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
```

记下当前 head revision id，作为 `down_revision`。

- [ ] **Step 2: 写 migration**

升级：

- drop constraint `ck_geo_brand_type`
- create check：`brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor')`

降级：恢复原三值 check（**不**把已有 `kb_competitor` 行改回；downgrade 前若存在该类型行应失败或文档注明需先清理——实现时与邻近 migration 风格对齐，优先显式失败而非静默改数据）。

参考基线建表：`backend/alembic/versions/20260615_0001-ai_monitoring_baseline.py` 中 `ck_geo_brand_type`。

- [ ] **Step 3: 更新 ORM**

```python
CheckConstraint(
    "brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor')",
    name="ck_geo_brand_type",
),
```

- [ ] **Step 4: 校验 migration SQL 可生成**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql | head -n 80
```

Expected: 新 head 含本 revision；SQL 含 drop/create `ck_geo_brand_type`。

- [ ] **Step 5: Commit**

```bash
git add backend/alembic/versions/*brand_type_kb_competitor*.py \
  backend/app/geo_monitoring/models.py
git commit -m "$(cat <<'EOF'
db: allow geo_brand.brand_type kb_competitor

EOF
)"
```

---

### Task 3: scope 双类型校验 + competitors / vectorize / assets 写读路径

**Files:**
- Modify: `backend/app/geo_generate/services/scope.py`
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/app/geo_generate/services/vectorize.py`
- Modify: `backend/app/geo_generate/services/assets.py`
- Modify: `backend/app/geo_generate/task_types.py`（可选但推荐）
- Modify: `backend/tests/geo_generate/test_task_types.py`
- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py`（补 Task 1 Step 2）
- Test: competitor_api + monitor_setup + task_types

**Interfaces:**
- Produces:
  - `COMPETITOR_KB_BRAND_TYPES = frozenset({"competitor", "kb_competitor"})`（建议放 `scope.py`）
  - `require_competitor_kb_brand(db, project_id, brand_id) -> Brand`
  - 或扩展 `require_brand(..., brand_type: str | Collection[str])`
  - `require_kb_image_brand` 允许 `kb_competitor`
  - `create_or_reactivate_competitor` / `_resurrect_or_create_competitor_brand` 按 SPEC §4.1 写类型
  - `list_competitors` 接受两种 `brand_type`
  - `execute_competitor_vectorize` 用双类型 require
  - `assets` 中 `brand.brand_type == "competitor"` 改为 `in COMPETITOR_KB_BRAND_TYPES`（或等价）

- [ ] **Step 1: 实现 scope helper（示例）**

```python
COMPETITOR_KB_BRAND_TYPES = frozenset({"competitor", "kb_competitor"})


def require_competitor_kb_brand(
    db: Session, project_id: int, brand_id: int
) -> Brand:
    ensure_project_tenant_access(db, project_id)
    brand = brand_repo.get_by_id(db, brand_id)
    if (
        brand is None
        or brand.is_deleted
        or brand.project_id != project_id
        or brand.brand_type not in COMPETITOR_KB_BRAND_TYPES
        or brand.status != "active"
    ):
        raise BusinessException(message="品牌不存在", code=40400)
    return brand
```

`require_kb_image_brand`：

```python
or brand.brand_type not in ("target", "competitor", "kb_competitor")
```

- [ ] **Step 2: 改 competitors 写路径**

`_resurrect_or_create_competitor_brand`：新建与复活均 `brand_type="kb_competitor"`。

`create_or_reactivate_competitor` 活动同名分支：

```python
if brand is None or brand.brand_type not in COMPETITOR_KB_BRAND_TYPES:
    raise BusinessException(message="项目内品牌名称不能重复", code=40012)
# 已有活动 KB → 40012（保持）
# 复用时不修改 brand.brand_type（competitor 保持 competitor）
```

`update_competitor` / `get_competitor` / `delete_competitor_kb`：改用 `require_competitor_kb_brand`。

`list_competitors` 过滤：

```python
or brand.brand_type not in COMPETITOR_KB_BRAND_TYPES
```

- [ ] **Step 3: vectorize / assets**

`execute_competitor_vectorize`：`require_competitor_kb_brand` 替代 `require_brand(..., "competitor")`。

`assets.py`：凡 `brand.brand_type == "competitor"` 的分组禁则改为 `in COMPETITOR_KB_BRAND_TYPES`。

- [ ] **Step 4: task_types（推荐）**

```python
_TASK_TYPE_ALLOWED_BRAND_TYPES = {
    "material_vectorize": frozenset({"target"}),
    "kb_rebuild": frozenset({"target"}),
    "kb_manual": frozenset({"target"}),
    "competitor_vectorize": frozenset({"competitor", "kb_competitor"}),
}


def allowed_brand_types(task_type: str) -> frozenset[str]:
    ...


def required_brand_type(task_type: str) -> str:
    # 兼容：target 任务仍返回 "target"；
    # competitor_vectorize 若保留单值返回，测试改为使用 allowed_brand_types
    ...
```

优先让 `test_task_types.py` 断言 `allowed_brand_types("competitor_vectorize") == frozenset({"competitor", "kb_competitor"})`。若保留 `required_brand_type` 且无生产调用方，可标为仅 target 使用或删除对 competitor_vectorize 的单值断言。

- [ ] **Step 5: 补监测隔离测试并跑绿**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_generate/test_task_types.py \
  backend/tests/geo_monitoring/test_monitor_setup.py \
  -k "competitor or monitor_setup or kb_competitor or task_type" \
  --timeout=60
```

Expected: 与本主题相关用例 PASS。再跑：

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_monitoring/test_monitor_setup.py \
  --timeout=60
```

Expected: 全绿。

- [ ] **Step 6: Commit**

```bash
git add backend/app/geo_generate/services/scope.py \
  backend/app/geo_generate/services/competitors.py \
  backend/app/geo_generate/services/vectorize.py \
  backend/app/geo_generate/services/assets.py \
  backend/app/geo_generate/task_types.py \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_generate/test_task_types.py \
  backend/tests/geo_monitoring/test_monitor_setup.py
git commit -m "$(cat <<'EOF'
fix(geo-generate): isolate KB-created competitors as kb_competitor

EOF
)"
```

---

### Task 4: 文档收口

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（若文档交付条目已存在则改为「已实现」并补验证命令）
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-同步关注竞品/SPEC.md`（§5.1 注明仅 `competitor`；交叉引用本主题）
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（竞品章节一小节：添加→`kb_competitor`）
- Modify: `docs/geo-generate/API接口文档.md`（竞品行为说明，无新路由时可只加段落）

- [ ] **Step 1: 更新交叉引用与 FEATURE_CHANGES**

FEATURE_CHANGES 实现条目须含：变更摘要、影响范围、验证方式（pytest 命令）、本主题目录路径。

- [ ] **Step 2: 局部目录检查**

```bash
test -f "docs/geo-generate/品牌知识库/2026-08-07-知识库私有竞品隔离/SPEC.md"
test -f "docs/geo-generate/品牌知识库/2026-08-07-知识库私有竞品隔离/PLAN.md"
rg -n "kb_competitor|知识库私有竞品" docs/geo-generate/FEATURE_CHANGES.md
git diff --check
```

- [ ] **Step 3: Commit**

```bash
git add docs/geo-generate
git commit -m "$(cat <<'EOF'
docs(geo-generate): record kb_competitor isolation behavior

EOF
)"
```

---

## Spec Coverage Checklist

| SPEC 要求 | Task |
| --- | --- |
| `kb_competitor` 类型 + check 扩展 | Task 2 |
| 添加竞品新建/复活写私有类型 | Task 3 |
| 同名复用监测 `competitor` 保持类型 | Task 1+3 |
| sync 仅 `competitor` | 不改代码；Task 1/3 回归 |
| monitor-setup 不含/不软删私有 | Task 1 Step2 + Task 3 |
| get/update/delete/vectorize/图片双类型 | Task 3 |
| 无存量迁移 | Task 2 禁止 data UPDATE |
| 文档 / FEATURE_CHANGES | Task 4（文档交付可先落摘要） |

## Plan Self-Review

1. **Spec coverage:** 已映射 §4–§8；监测分析全量改代码标为非目标，用 setup 测试锁核心泄漏面。
2. **Placeholders:** 无 TBD；migration 文件名因 head 可变而用通配，实现时解析 heads。
3. **Type consistency:** 统一 `COMPETITOR_KB_BRAND_TYPES` / `require_competitor_kb_brand` 命名贯穿 Task 3。
