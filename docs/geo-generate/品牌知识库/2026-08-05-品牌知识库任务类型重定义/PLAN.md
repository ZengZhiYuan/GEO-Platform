# 品牌知识库任务类型重定义 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `geo_brand_kb_task.task_type` 从 `target_kb` / `competitor_kb` 重定义为四种任务种类，并同步文档、ORM、migration 与测试。

**Architecture:** `trigger_type` 确定性推导 `task_type`；品牌侧只看 `brand_id → brand_type`。第一版仍不做执行态互斥。映射函数放在 `geo_generate` 可复用位置，供后续 API 创建任务时调用。

**Tech Stack:** Python 3、SQLAlchemy 2.0、Alembic、pytest、Markdown 文档。

## Global Constraints

- 契约真源：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/SPEC.md`
- 字段与表结构真源：`docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`（本计划同步修订）
- 四值枚举固定为：`material_vectorize`、`kb_rebuild`、`kb_manual`、`competitor_vectorize`
- `VARCHAR(20)` 不变；禁止加长列除非枚举放不下
- 不恢复 `uq_geo_brand_kb_task_running`
- 不删除 `manual_edited` / `kb_manual`
- 所有后端命令使用 `backend/.venv/bin/python`
- 未经用户明确要求不提交、推送或创建 PR
- migration `geo_generate_0001` 仅本地功能分支、未推送，允许直接改文件而不新建 migration

## File Structure

| 路径 | 职责 |
| --- | --- |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/SPEC.md` | 本主题契约（已存在） |
| `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md` | 物理枚举与映射 |
| `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md` | 需求侧 task_type 用语 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | API 契约枚举与示例 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md` | KbTaskType 枚举 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-01-素材库.md` | 创建任务示例 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-02-品牌知识.md` | 重构/人工任务示例 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-05-竞品.md` | 竞品任务示例 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md` / `PLAN.md` | 历史文档对齐 |
| `backend/app/geo_generate/models.py` | CHECK 约束 |
| `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py` | migration CHECK |
| `backend/app/geo_generate/task_types.py` | 映射与校验纯函数 |
| `backend/tests/geo_generate/test_task_types.py` | 映射单测 |
| `backend/tests/geo_generate/test_models.py` | CHECK 相关断言（若有） |
| `backend/tests/geo_generate/test_repositories.py` | 夹具 task_type |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录 |

---

### Task 1: 失败测试锁定新枚举与映射

**Files:**
- Create: `backend/tests/geo_generate/test_task_types.py`
- Create: `backend/app/geo_generate/task_types.py`（本 Task 末步最小实现）
- Modify: `backend/tests/geo_generate/test_models.py`（若需断言 CHECK 文本）
- Modify: `backend/tests/geo_generate/test_repositories.py`

**Interfaces:**
- Produces:
  - `TASK_TYPES: frozenset[str]`
  - `resolve_task_type(trigger_type: str) -> str`
  - `required_brand_type(task_type: str) -> str` 返回 `"target"` 或 `"competitor"`

- [ ] **Step 1: 写映射与枚举失败测试**

```python
import pytest

from app.geo_generate.task_types import (
    TASK_TYPES,
    required_brand_type,
    resolve_task_type,
)


def test_task_types_are_work_kinds_not_brand_sides():
    assert TASK_TYPES == frozenset(
        {
            "material_vectorize",
            "kb_rebuild",
            "kb_manual",
            "competitor_vectorize",
        }
    )
    assert "target_kb" not in TASK_TYPES
    assert "competitor_kb" not in TASK_TYPES


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        ("material_parsed", "material_vectorize"),
        ("ai_summarize", "kb_rebuild"),
        ("material_deleted", "kb_rebuild"),
        ("manual_edited", "kb_manual"),
        ("competitor_created", "competitor_vectorize"),
        ("competitor_updated", "competitor_vectorize"),
        ("competitor_deleted", "competitor_vectorize"),
    ],
)
def test_resolve_task_type(trigger, expected):
    assert resolve_task_type(trigger) == expected


def test_resolve_task_type_rejects_unknown():
    with pytest.raises(ValueError):
        resolve_task_type("material_created")


def test_required_brand_type():
    assert required_brand_type("material_vectorize") == "target"
    assert required_brand_type("kb_rebuild") == "target"
    assert required_brand_type("kb_manual") == "target"
    assert required_brand_type("competitor_vectorize") == "competitor"
```

- [ ] **Step 2: 改仓储测试夹具为新枚举（先改断言期望，实现前会因 CHECK/数据失败或语义错误）**

将 `test_repositories.py` 中所有：

```python
task_type="target_kb"
```

改为按 `trigger_type` 对应种类，例如：

```python
# trigger_type="manual_edited"
task_type="kb_manual"
```

```python
# find_running 用例若用 rebuilding，应用 kb_rebuild
task_type="kb_rebuild"
trigger_type="ai_summarize"  # 或 material_deleted，与 status=rebuilding 语义一致
```

```python
kb_task_repo.find_running_task(db, project.id, brand.id, "kb_rebuild")
kb_task_repo.find_running_task(db, project.id, brand.id, "competitor_vectorize")
```

- [ ] **Step 3: 运行测试确认映射模块失败**

Run:

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_task_types.py
```

Expected: FAIL（`task_types` 模块不存在或枚举未实现）。

- [ ] **Step 4: 最小实现 `task_types.py`**

```python
from __future__ import annotations

TASK_TYPES = frozenset(
    {
        "material_vectorize",
        "kb_rebuild",
        "kb_manual",
        "competitor_vectorize",
    }
)

_TRIGGER_TO_TASK_TYPE = {
    "material_parsed": "material_vectorize",
    "ai_summarize": "kb_rebuild",
    "material_deleted": "kb_rebuild",
    "manual_edited": "kb_manual",
    "competitor_created": "competitor_vectorize",
    "competitor_updated": "competitor_vectorize",
    "competitor_deleted": "competitor_vectorize",
}

_TASK_TYPE_BRAND_TYPE = {
    "material_vectorize": "target",
    "kb_rebuild": "target",
    "kb_manual": "target",
    "competitor_vectorize": "competitor",
}


def resolve_task_type(trigger_type: str) -> str:
    try:
        return _TRIGGER_TO_TASK_TYPE[trigger_type]
    except KeyError as exc:
        raise ValueError(f"unknown trigger_type: {trigger_type}") from exc


def required_brand_type(task_type: str) -> str:
    try:
        return _TASK_TYPE_BRAND_TYPE[task_type]
    except KeyError as exc:
        raise ValueError(f"unknown task_type: {task_type}") from exc
```

- [ ] **Step 5: 再跑映射测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_task_types.py
```

Expected: PASS。

- [ ] **Step 6: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/task_types.py backend/tests/geo_generate/test_task_types.py backend/tests/geo_generate/test_repositories.py
git commit -m "feat(geo-generate): add task_type work-kind mapping helpers"
```

---

### Task 2: ORM CHECK 与 migration

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Modify: `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`
- Modify: `backend/tests/geo_generate/test_models.py`（可选：断言 CHECK 字符串包含四值且不含旧值）

**Interfaces:**
- Consumes: Task 1 枚举集合
- Produces: DB/ORM 只接受四值 `task_type`

- [ ] **Step 1: 写 CHECK 约束断言测试**

```python
def test_brand_kb_task_type_check_uses_work_kinds():
    table = Base.metadata.tables["geo_brand_kb_task"]
    checks = {c.name: str(c.sqltext) for c in table.constraints if hasattr(c, "sqltext")}
    sql = checks["ck_geo_brand_kb_task_task_type"]
    for value in (
        "material_vectorize",
        "kb_rebuild",
        "kb_manual",
        "competitor_vectorize",
    ):
        assert value in sql
    assert "target_kb" not in sql
    assert "competitor_kb" not in sql
```

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py::test_brand_kb_task_type_check_uses_work_kinds
```

Expected: FAIL（仍为旧枚举）。

- [ ] **Step 3: 改 ORM CHECK**

```python
CheckConstraint(
    "task_type IN ('material_vectorize','kb_rebuild','kb_manual','competitor_vectorize')",
    name="ck_geo_brand_kb_task_task_type",
),
```

同步改 migration 中同名 CHECK 的 SQL 字符串。

- [ ] **Step 4: 跑模型与仓储测试**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_models.py backend/tests/geo_generate/test_repositories.py backend/tests/geo_generate/test_task_types.py
```

Expected: PASS。

- [ ] **Step 5: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate/models.py backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py backend/tests/geo_generate/test_models.py
git commit -m "feat(geo-generate): redefine kb task_type as work kinds"
```

---

### Task 3: 数据库设计说明书

**Files:**
- Modify: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`

**Interfaces:**
- Produces: 物理枚举、映射表、触发-品牌匹配规则与验收清单与 SPEC 一致

- [ ] **Step 1: 更新概念映射表**

删除或改写：

| 需求概念 | 数据库物理名称 |
| `target_knowledge` | `target_kb` |
| `competitor_knowledge` | `competitor_kb` |

改为说明：需求与物理层统一使用四值 `task_type`；`geo_competitor_kb` 仍是竞品信息表。

- [ ] **Step 2: 重写 §6.4.3 `task_type` 枚举与说明**

替换为四值，并增加「`trigger_type` → `task_type`」表（与 SPEC §4.1 相同）。删除「`task_type` 表示目标品牌知识任务或竞品知识库任务」类表述。

- [ ] **Step 3: 重写 §6.4.9 触发-品牌匹配**

旧规则「`material_parsed`…只能用于 `target_kb`」改为：

- `material_vectorize` / `kb_rebuild` / `kb_manual` 只能关联 `brand_type=target`
- `competitor_vectorize` 只能关联 `brand_type=competitor`
- `task_type` 必须等于 `resolve_task_type(trigger_type)`

- [ ] **Step 4: 全文替换任务创建示例**

例如：

- `task_type=target_kb`、`trigger_type=manual_edited` → `task_type=kb_manual`
- `task_type=target_kb`、`trigger_type=material_deleted` → `task_type=kb_rebuild`
- `task_type=competitor_kb` → `task_type=competitor_vectorize`
- AI 版本 / 人工版本「关联 `task_type=target_kb`」→ 分别关联 `kb_rebuild` / `kb_manual`（按版本来源）

- [ ] **Step 5: 更新设计验收清单 §12**

勾选项中凡写「支持 `target_kb` 和 `competitor_kb`」改为四值枚举；保留「不建执行态互斥索引」。

- [ ] **Step 6: 局部检索**

```bash
rg -n "task_type.*target_kb|task_type.*competitor_kb|IN \\('target_kb'|target_knowledge|competitor_knowledge" \
  "docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md"
```

Expected: 无作为任务类型的旧枚举命中（表名 `geo_competitor_kb`、字段 `competitor_kb_id` 除外）。

---

### Task 4: 需求规格说明书

**Files:**
- Modify: `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`

**Interfaces:**
- Produces: 需求文档 `task_type` 与 SPEC 四值一致；废弃 `target_knowledge` / `competitor_knowledge` 作为任务类型

- [ ] **Step 1: 改 §12.2 / §13.x 枚举定义**

```text
task_type:
material_vectorize
kb_rebuild
kb_manual
competitor_vectorize
```

并写明各值职责与 `brand_type` 约束（同 SPEC）。

- [ ] **Step 2: 替换正文中的任务类型用语**

系统替换策略（人工复核）：

| 旧写法 | 新写法 |
| --- | --- |
| `task_type=target_knowledge`、`trigger_type=material_parsed` | `task_type=material_vectorize`、`trigger_type=material_parsed` |
| 创建 `target_knowledge` 任务（AI 归纳/删除） | 创建 `kb_rebuild` 任务 |
| 人工编辑创建 `target_knowledge` 任务 | 创建 `kb_manual` 任务 |
| `competitor_knowledge` 任务 | `competitor_vectorize` 任务 |
| 「同一 `task_type=target_knowledge` 下…」 | 「同属目标品牌任务，按 `task_type`/`trigger_type` 区分路径…」 |

流程图节点文案同步（如「创建 target_knowledge 任务」→「创建 kb_rebuild 任务」）。

- [ ] **Step 3: 改输入哈希 / 验收 / 实施顺序中的类型名**

凡「`material_parsed` 的 `target_knowledge`」改为「`material_vectorize`（`material_parsed`）」类表述。

- [ ] **Step 4: 检索确认**

```bash
rg -n "target_knowledge|competitor_knowledge" \
  "docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md"
```

Expected: 无残留；若需保留历史别名说明，仅允许在「命名变更」脚注中出现一次并指向新枚举。

---

### Task 5: API SPEC 与子 PLAN

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-01-素材库.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-02-品牌知识.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-05-竞品.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN.md`（若索引表提及旧枚举）

**Interfaces:**
- Produces: API 层 `KbTaskType` 与创建任务示例使用新四值；创建时调用 `resolve_task_type`

- [ ] **Step 1: 改 API SPEC 通用约定与任务章节**

- §4.x / 枚举表：`task_type` = 四值
- 删除「API 任务类型直接使用 `target_kb`、`competitor_kb`」
- 素材删除、AI 归纳、人工编辑、竞品创建示例中的 `task_type=...` 全部按映射改写
- JSON 示例 `"task_type": "target_kb"` → 对应新值
- §18「`target_kb` 的品牌知识生成」→「`kb_rebuild` 的品牌知识生成」

- [ ] **Step 2: 改 PLAN-00 `KbTaskType`**

```python
class KbTaskType(StrEnum):
    MATERIAL_VECTORIZE = "material_vectorize"
    KB_REBUILD = "kb_rebuild"
    KB_MANUAL = "kb_manual"
    COMPETITOR_VECTORIZE = "competitor_vectorize"
```

- [ ] **Step 3: 改 PLAN-01 / 02 / 05 中创建任务代码块**

| 文件 | 旧 | 新 |
| --- | --- | --- |
| PLAN-01 | `task_type="target_kb"` + `material_deleted` | `task_type="kb_rebuild"` |
| PLAN-02 | `task_type="target_kb"` + `manual_edited` | `task_type="kb_manual"` |
| PLAN-02 | AI 归纳创建 | `task_type="kb_rebuild"` |
| PLAN-05 | `task_type": "competitor_kb"` | `task_type": "competitor_vectorize"` |

并在服务步骤注明：写入前 `task_type = resolve_task_type(trigger_type)`，勿手写冲突组合。

- [ ] **Step 4: 检索 API 设计目录**

```bash
rg -n "target_kb|competitor_kb|target_knowledge|competitor_knowledge" \
  "docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计"
```

Expected: 仅允许出现在「已废弃旧值」说明或表名 `geo_competitor_kb` / 字段 `competitor_kb_id`。

---

### Task 6: 实体层文档对齐与 FEATURE_CHANGES

**Files:**
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/PLAN.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

**Interfaces:**
- Produces: 历史主题文档不与当前枚举冲突；变更可追溯

- [ ] **Step 1: 实体层 SPEC/PLAN**

凡示例 `task_type="target_kb"` 改为与 trigger 匹配的新值；补充一句：任务种类枚举以「任务类型重定义」主题为准。

- [ ] **Step 2: 写 FEATURE_CHANGES 条目**

标题建议：`2026-08-05 品牌知识库 task_type 重定义为任务种类`

摘要必须包含：

- 旧值 `target_kb` / `competitor_kb` 废弃
- 新四值与 trigger 映射表
- 品牌侧只看 `brand_type`
- 执行态互斥仍暂缓
- 影响文件列表与验证命令

- [ ] **Step 3: 全量验证**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
rg -n "task_type.?=.?['\"]target_kb|task_type.?=.?['\"]competitor_kb|IN \\('target_kb'" \
  backend/app/geo_generate backend/tests/geo_generate backend/alembic/versions
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/SPEC.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/PLAN.md
git diff --check
```

Expected: 测试 PASS；代码侧无旧 `task_type` 字面量；文档局部文件存在；`git diff --check` 干净。

- [ ] **Step 4: 提交检查点（仅获授权时）**

```bash
git add \
  docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义 \
  docs/geo-generate/品牌知识库/目标品牌素材与知识库管理 \
  docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计 \
  docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层 \
  docs/geo-generate/FEATURE_CHANGES.md \
  backend/app/geo_generate backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py \
  backend/tests/geo_generate
git commit -m "refactor(geo-generate): redefine brand kb task_type as work kinds"
```

## Execution Handoff

执行前确认 SPEC 四值枚举无异议。执行方式：

1. Subagent-Driven：每个 Task 独立实现与复核。
2. Inline Execution：本会话按 Task 1→6 顺序执行。

无论哪种方式：不得恢复执行态互斥索引；不得把 `geo_competitor_kb` 表名改成任务类型。
