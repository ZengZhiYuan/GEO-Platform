# 生成文章工作台数据库落地 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按说明书落地三张工作台表的 ORM、Alembic 迁移 `geo_generate_0005`，以及分析 / 问题 / 文章的函数式仓储。

**Architecture:** 实体追加到既有 `geo_generate/models.py`；仓储按表拆模块；关联 ID 无数据库外键。最新成功批次查询与租户/项目隔离在仓储层实现；分析执行、文章生成、候选校验等编排不在本计划。

**Tech Stack:** Python 3 / SQLAlchemy 2.0 / Alembic / pytest / 既有 `BaseModel` 与 session fixture。

## Global Constraints

- 字段与约束真源：同目录 `生成文章工作台数据库设计说明书_V1.0.md`
- 行为规格：同目录 `SPEC.md`
- 后端命令必须使用 `backend/.venv` 可执行文件
- 新表禁止 `ForeignKey` / `relationship` / 迁移外键
- Alembic revision id ≤ 32 字符；`down_revision = geo_generate_0004`
- 文章选题列名必须为 `optimization_snapshot`（非 ER 图中的 `optimization`）
- API / service / §18 TODO 本计划不做
- Commit 步骤仅在用户明确要求提交时执行

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/models.py` | 追加三张 ORM |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | 分析批次仓储 |
| `backend/app/geo_generate/repositories/optimization_issues.py` | 问题快照仓储 |
| `backend/app/geo_generate/repositories/articles.py` | 文章仓储 |
| `backend/alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py` | 建三表迁移 |
| `backend/tests/geo_generate/test_models.py` | 扩展三表元数据 / 无 FK / CHECK |
| `backend/tests/geo_generate/test_article_workbench_repositories.py` | 仓储行为 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 同步实现完成记录 |

---

### Task 1: 模型测试扩展（三表注册且无外键）

**Files:**
- Modify: `backend/tests/geo_generate/test_models.py`
- Test: `backend/tests/geo_generate/test_models.py`

**Interfaces:**
- Consumes: 现有 `EXPECTED_TABLES` 与 `test_generate_tables_registered_without_foreign_keys`
- Produces: 覆盖三张新表的失败测试基线

- [ ] **Step 1: 写失败测试——扩展期望表集合与 CHECK 名**

在 `EXPECTED_TABLES` 增加：

```python
EXPECTED_TABLES = {
    "geo_brand_material",
    "geo_brand_kb_item",
    "geo_brand_kb_revision",
    "geo_brand_kb_task",
    "geo_competitor_kb",
    "geo_kb_image_group",
    "geo_kb_image",
    "geo_kb_link",
    "geo_optimization_analysis",
    "geo_optimization_issue",
    "geo_generate_article",
}
```

新增：

```python
def test_article_workbench_checks_and_unique():
    analysis = Base.metadata.tables["geo_optimization_analysis"]
    issue = Base.metadata.tables["geo_optimization_issue"]
    article = Base.metadata.tables["geo_generate_article"]

    analysis_checks = {
        c.name: str(c.sqltext) for c in analysis.constraints if hasattr(c, "sqltext")
    }
    assert "pending" in analysis_checks["ck_geo_optimization_analysis_status"]
    assert "period_end" in analysis_checks["ck_geo_optimization_analysis_period"]

    issue_uniques = {
        c.name for c in issue.constraints if c.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_geo_optimization_issue_analysis_prompt" in issue_uniques
    issue_checks = {
        c.name: str(c.sqltext) for c in issue.constraints if hasattr(c, "sqltext")
    }
    assert "high" in issue_checks["ck_geo_optimization_issue_priority"]

    article_checks = {
        c.name: str(c.sqltext) for c in article.constraints if hasattr(c, "sqltext")
    }
    assert "generating" in article_checks["ck_geo_generate_article_status"]
    assert "optimization_snapshot" in article.c
    assert "optimization" not in article.c


def test_article_workbench_indexes_exist():
    analysis_idx = {i.name for i in Base.metadata.tables["geo_optimization_analysis"].indexes}
    issue_idx = {i.name for i in Base.metadata.tables["geo_optimization_issue"].indexes}
    article_idx = {i.name for i in Base.metadata.tables["geo_generate_article"].indexes}

    assert "ix_geo_optimization_analysis_project_status_period" in analysis_idx
    assert "ix_geo_optimization_issue_analysis" in issue_idx
    assert "ix_geo_generate_article_project_created" in article_idx
```

唯一约束名若说明书未给出显式名，实现时使用 `uq_geo_optimization_issue_analysis_prompt`，并在模型与迁移中保持一致。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py::test_generate_tables_registered_without_foreign_keys backend/tests/geo_generate/test_models.py::test_article_workbench_checks_and_unique backend/tests/geo_generate/test_models.py::test_article_workbench_indexes_exist
```

Expected: FAIL（缺表）

- [ ] **Step 3: Commit**（仅当用户要求时）

```bash
git add backend/tests/geo_generate/test_models.py
git commit -m "$(cat <<'EOF'
test(geo-generate): add failing coverage for article workbench tables

EOF
)"
```

---

### Task 2: 实现三张 ORM

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Test: `backend/tests/geo_generate/test_models.py`

**Interfaces:**
- Consumes: `BaseModel`、`JSON_VALUE`
- Produces: `OptimizationAnalysis`、`OptimizationIssue`、`GenerateArticle`

- [ ] **Step 1: 在 `models.py` 模块 docstring 补充工作台三表说明**

将 docstring 从「八张实体表」扩展为同时覆盖工作台三表，并指向说明书路径：

`docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md`

- [ ] **Step 2: 追加三个模型类**

完整列以说明书为准；下列为实现骨架（禁止外键 / relationship）：

```python
class OptimizationAnalysis(BaseModel):
    __tablename__ = "geo_optimization_analysis"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_optimization_analysis_status",
        ),
        CheckConstraint(
            "period_end > period_start",
            name="ck_geo_optimization_analysis_period",
        ),
        Index(
            "ix_geo_optimization_analysis_project_status_period",
            "project_id",
            "status",
            "period_end",
            "completed_at",
            "id",
        ),
        Index(
            "ix_geo_optimization_analysis_project_period",
            "project_id",
            "period_start",
            "period_end",
        ),
        Index("ix_geo_optimization_analysis_status_created", "status", "created_at"),
        Index("ix_geo_optimization_analysis_tenant_project", "tenant_id", "project_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    monitor_run_ids: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    reason_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class OptimizationIssue(BaseModel):
    __tablename__ = "geo_optimization_issue"
    __table_args__ = (
        UniqueConstraint(
            "analysis_id",
            "prompt_id",
            name="uq_geo_optimization_issue_analysis_prompt",
        ),
        CheckConstraint(
            "priority IN ('high','medium','low')",
            name="ck_geo_optimization_issue_priority",
        ),
        Index("ix_geo_optimization_issue_analysis", "analysis_id", "id"),
        Index(
            "ix_geo_optimization_issue_project_analysis",
            "project_id",
            "analysis_id",
        ),
        Index(
            "ix_geo_optimization_issue_project_prompt_history",
            "project_id",
            "prompt_id",
            "analysis_id",
        ),
        Index("ix_geo_optimization_issue_tenant_project", "tenant_id", "project_id"),
    )

    analysis_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_type: Mapped[str] = mapped_column(String(50), nullable=False)
    prompt_type_label: Mapped[str] = mapped_column(String(100), nullable=False)
    core_keyword_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    core_keyword: Mapped[str | None] = mapped_column(String(100), nullable=True)
    contains_brand: Mapped[bool] = mapped_column(Boolean, nullable=False)
    platform_results: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    reason_prompt: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    optimization_reason: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class GenerateArticle(BaseModel):
    __tablename__ = "geo_generate_article"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','generating','completed','failed')",
            name="ck_geo_generate_article_status",
        ),
        Index(
            "ix_geo_generate_article_project_created",
            "project_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_geo_generate_article_project_status_created",
            "project_id",
            "status",
            "created_at",
            "id",
        ),
        Index("ix_geo_generate_article_analysis", "optimization_analysis_id", "id"),
        Index("ix_geo_generate_article_tenant_project", "tenant_id", "project_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    optimization_analysis_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    optimization_issue_ids: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    optimization_snapshot: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    publication_source: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    adapted_platform: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    article_type: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    image: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    generation_completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
```

`contains_brand` 显式使用 `Boolean`（与 `BaseModel.is_deleted`、迁移 `sa.Boolean()` 一致）；现有 `geo_generate/models.py` 尚无布尔列，需在顶部 `from sqlalchemy import (...)` 导入块补充 `Boolean`。

- [ ] **Step 3: 运行模型测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py
```

Expected: PASS

- [ ] **Step 4: Commit**（仅当用户要求时）

```bash
git add backend/app/geo_generate/models.py backend/tests/geo_generate/test_models.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add article workbench ORM models

EOF
)"
```

---

### Task 3: Alembic `geo_generate_0005`

**Files:**
- Create: `backend/alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py`

**Interfaces:**
- Consumes: 当前 head `geo_generate_0004`（知识库私有竞品隔离）
- Produces: 可生成三表建表 SQL 的线性 migration

- [ ] **Step 1: 确认唯一 head**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
```

Expected: 仅 `geo_generate_0004`（或实施时仓库实际唯一 head；若 head 已前进，以当时唯一 head 为 `down_revision` 并同步改本计划文件名 / revision）。

- [ ] **Step 2: 手写 migration（禁止 autogenerate 盲信）**

```python
"""geo_generate: article workbench analysis/issue/article tables.

Revision ID: geo_generate_0005
Revises: geo_generate_0004
Create Date: 2026-08-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0005"
down_revision = "geo_generate_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "geo_optimization_analysis",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("monitor_run_ids", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("reason_model", sa.String(length=255), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_optimization_analysis_status",
        ),
        sa.CheckConstraint(
            "period_end > period_start",
            name="ck_geo_optimization_analysis_period",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_status_period",
        "geo_optimization_analysis",
        ["project_id", "status", "period_end", "completed_at", "id"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_period",
        "geo_optimization_analysis",
        ["project_id", "period_start", "period_end"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_status_created",
        "geo_optimization_analysis",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_tenant_project",
        "geo_optimization_analysis",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_optimization_issue",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("analysis_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("prompt_type", sa.String(length=50), nullable=False),
        sa.Column("prompt_type_label", sa.String(length=100), nullable=False),
        sa.Column("core_keyword_id", sa.BigInteger(), nullable=True),
        sa.Column("core_keyword", sa.String(length=100), nullable=True),
        sa.Column("contains_brand", sa.Boolean(), nullable=False),
        sa.Column("platform_results", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("reason_prompt", JSON_VALUE, nullable=False),
        sa.Column("optimization_reason", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "priority IN ('high','medium','low')",
            name="ck_geo_optimization_issue_priority",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "analysis_id",
            "prompt_id",
            name="uq_geo_optimization_issue_analysis_prompt",
        ),
    )
    op.create_index(
        "ix_geo_optimization_issue_analysis",
        "geo_optimization_issue",
        ["analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_analysis",
        "geo_optimization_issue",
        ["project_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_prompt_history",
        "geo_optimization_issue",
        ["project_id", "prompt_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_tenant_project",
        "geo_optimization_issue",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_generate_article",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("optimization_analysis_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "optimization_issue_ids",
            JSON_VALUE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("optimization_snapshot", JSON_VALUE, nullable=False),
        sa.Column("publication_source", JSON_VALUE, nullable=False),
        sa.Column("adapted_platform", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("article_type", JSON_VALUE, nullable=False),
        sa.Column("image", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("content_markdown", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("generation_started_at", sa.DateTime(), nullable=True),
        sa.Column("generation_completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','generating','completed','failed')",
            name="ck_geo_generate_article_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_generate_article_project_created",
        "geo_generate_article",
        ["project_id", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_project_status_created",
        "geo_generate_article",
        ["project_id", "status", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_analysis",
        "geo_generate_article",
        ["optimization_analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_tenant_project",
        "geo_generate_article",
        ["tenant_id", "project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_geo_generate_article_tenant_project", table_name="geo_generate_article")
    op.drop_index("ix_geo_generate_article_analysis", table_name="geo_generate_article")
    op.drop_index(
        "ix_geo_generate_article_project_status_created",
        table_name="geo_generate_article",
    )
    op.drop_index("ix_geo_generate_article_project_created", table_name="geo_generate_article")
    op.drop_table("geo_generate_article")

    op.drop_index("ix_geo_optimization_issue_tenant_project", table_name="geo_optimization_issue")
    op.drop_index(
        "ix_geo_optimization_issue_project_prompt_history",
        table_name="geo_optimization_issue",
    )
    op.drop_index(
        "ix_geo_optimization_issue_project_analysis",
        table_name="geo_optimization_issue",
    )
    op.drop_index("ix_geo_optimization_issue_analysis", table_name="geo_optimization_issue")
    op.drop_table("geo_optimization_issue")

    op.drop_index(
        "ix_geo_optimization_analysis_tenant_project",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_status_created",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_status_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_table("geo_optimization_analysis")
```

公共列默认值（`is_deleted` / 时间戳）对齐 `geo_generate_0001` 既有写法；若该文件对 `is_deleted` 使用 `server_default`，本迁移保持一致。

- [ ] **Step 3: 验收 SQL**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql 2>&1 | tee /tmp/geo_generate_0005.sql
rg -n "FOREIGN KEY|geo_optimization_analysis|geo_optimization_issue|geo_generate_article|uq_geo_optimization_issue" /tmp/geo_generate_0005.sql
```

Expected: 单一 head `geo_generate_0005`；SQL 含三表与约束；**无** `FOREIGN KEY`。

- [ ] **Step 4: Commit**（仅当用户要求时）

```bash
git add backend/alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add article workbench tables migration

EOF
)"
```

---

### Task 4: `optimization_analyses` 仓储

**Files:**
- Create: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Create: `backend/tests/geo_generate/test_article_workbench_repositories.py`
- Test: `backend/tests/geo_generate/test_article_workbench_repositories.py`

**Interfaces:**
- Produces: `get_by_id` / `create_analysis` / `update_analysis_fields` / `get_latest_succeeded` / `list_analyses`

- [ ] **Step 1: 写失败测试——最新成功批次语义**

```python
from datetime import datetime, timedelta

from app.core.timezone import now_store
from app.geo_generate.repositories import optimization_analyses


def _period(end: datetime) -> tuple[datetime, datetime]:
    return end - timedelta(days=7), end


def test_get_latest_succeeded_prefers_period_end_then_completed_at(db):
    t0 = now_store()
    older_end = t0 - timedelta(days=14)
    newer_end = t0 - timedelta(days=7)

    a_old, _ = _period(older_end)
    a_new, _ = _period(newer_end)

    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_old,
        period_end=older_end,
        monitor_run_ids=[1],
        status="succeeded",
        started_at=older_end,
        completed_at=older_end,
        tenant_id=9,
    )
    first_new = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end,
        monitor_run_ids=[2],
        status="succeeded",
        started_at=newer_end,
        completed_at=newer_end,
        tenant_id=9,
    )
    second_new = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end,
        monitor_run_ids=[3],
        status="succeeded",
        started_at=newer_end,
        completed_at=newer_end + timedelta(minutes=1),
        tenant_id=9,
    )
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end + timedelta(days=7),
        monitor_run_ids=[],
        status="failed",
        error_summary="boom",
        completed_at=newer_end + timedelta(days=7),
        tenant_id=9,
    )
    db.commit()

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=1, tenant_id=9
    )
    assert latest is not None
    assert latest.id == second_new.id
    assert latest.id != first_new.id
```

测试统一使用生成域现有 `db` fixture（`backend/tests/conftest.py:118` 提供，支持 `commit` / `refresh`）；`datetime` / `timedelta` 与 `app.core.timezone.now_store` 已在本文件顶部导入，后续 Task 沿用。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py::test_get_latest_succeeded_prefers_period_end_then_completed_at
```

Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现仓储**

```python
"""优化分析批次仓储。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_generate.models import OptimizationAnalysis


def _not_deleted():
    return OptimizationAnalysis.is_deleted.is_(False)


def get_by_id(
    db: Session,
    analysis_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = select(OptimizationAnalysis).where(
        OptimizationAnalysis.id == analysis_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(OptimizationAnalysis.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def create_analysis(db: Session, **fields) -> OptimizationAnalysis:
    row = OptimizationAnalysis(**fields)
    db.add(row)
    db.flush()
    return row


def update_analysis_fields(
    db: Session, analysis: OptimizationAnalysis, **fields
) -> OptimizationAnalysis:
    for key, value in fields.items():
        setattr(analysis, key, value)
    db.add(analysis)
    db.flush()
    return analysis


def get_latest_succeeded(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = (
        select(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.project_id == project_id,
            OptimizationAnalysis.status == "succeeded",
            _not_deleted(),
        )
        .order_by(
            OptimizationAnalysis.period_end.desc(),
            OptimizationAnalysis.completed_at.desc(),
            OptimizationAnalysis.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_analyses(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[OptimizationAnalysis], int]:
    filters = [
        OptimizationAnalysis.project_id == project_id,
        _not_deleted(),
    ]
    if tenant_id is not None:
        filters.append(OptimizationAnalysis.tenant_id == tenant_id)
    if status is not None:
        filters.append(OptimizationAnalysis.status == status)

    total = db.execute(
        select(func.count()).select_from(OptimizationAnalysis).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(OptimizationAnalysis)
            .where(*filters)
            .order_by(
                OptimizationAnalysis.period_end.desc(),
                OptimizationAnalysis.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)
```

- [ ] **Step 4: 补测隔离与空成功**

同文件增加：

- `tenant_id` 不匹配时 `get_latest_succeeded` 返回 `None`
- 仅有 `failed` / `running` 时返回 `None`
- `update_analysis_fields` 可将 `pending` → `running`

- [ ] **Step 5: 运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py -k analysis
```

Expected: PASS

- [ ] **Step 6: Commit**（仅当用户要求时）

```bash
git add backend/app/geo_generate/repositories/optimization_analyses.py backend/tests/geo_generate/test_article_workbench_repositories.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add optimization analysis repository

EOF
)"
```

---

### Task 5: `optimization_issues` 仓储

**Files:**
- Create: `backend/app/geo_generate/repositories/optimization_issues.py`
- Modify: `backend/tests/geo_generate/test_article_workbench_repositories.py`

**Interfaces:**
- Produces: `get_by_id` / `list_by_ids` / `list_by_analysis` / `create_issue` / `create_issues`

- [ ] **Step 1: 写失败测试——批次唯一与列表**

```python
import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_generate.repositories import optimization_analyses, optimization_issues


def _issue_fields(*, analysis_id: int, project_id: int, prompt_id: int, tenant_id: int = 9):
    return dict(
        analysis_id=analysis_id,
        project_id=project_id,
        prompt_id=prompt_id,
        prompt_text="杭州亲子游怎么玩？",
        prompt_type="category_recommendation",
        prompt_type_label="品类推荐",
        contains_brand=False,
        platform_results=[],
        reason_prompt={"system": "s", "user": "u"},
        optimization_reason="需要补充权威信源",
        priority="high",
        analyzed_at=now_store(),
        tenant_id=tenant_id,
    )


def test_issue_unique_per_analysis_prompt(db):
    analysis = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=now_store() - timedelta(days=7),
        period_end=now_store(),
        monitor_run_ids=[1],
        status="succeeded",
        started_at=now_store(),
        completed_at=now_store(),
        tenant_id=9,
    )
    db.flush()
    optimization_issues.create_issue(db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301))
    db.flush()
    with pytest.raises(IntegrityError):
        optimization_issues.create_issue(
            db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301)
        )
        db.flush()
```

另测：`list_by_analysis` 只返回同批次；`list_by_ids` 空列表返回 `[]`；跨 `project_id` 不可见。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py::test_issue_unique_per_analysis_prompt
```

Expected: FAIL

- [ ] **Step 3: 实现仓储**

```python
"""优化问题快照仓储。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_generate.models import OptimizationIssue


def _not_deleted():
    return OptimizationIssue.is_deleted.is_(False)


def get_by_id(
    db: Session,
    issue_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> OptimizationIssue | None:
    stmt = select(OptimizationIssue).where(
        OptimizationIssue.id == issue_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(OptimizationIssue.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_by_ids(
    db: Session,
    *,
    project_id: int,
    issue_ids: list[int],
    tenant_id: int | None = None,
) -> list[OptimizationIssue]:
    if not issue_ids:
        return []
    stmt = select(OptimizationIssue).where(
        OptimizationIssue.project_id == project_id,
        OptimizationIssue.id.in_(issue_ids),
        _not_deleted(),
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return list(db.execute(stmt).scalars().all())


def list_by_analysis(
    db: Session,
    *,
    project_id: int,
    analysis_id: int,
    tenant_id: int | None = None,
) -> list[OptimizationIssue]:
    stmt = (
        select(OptimizationIssue)
        .where(
            OptimizationIssue.project_id == project_id,
            OptimizationIssue.analysis_id == analysis_id,
            _not_deleted(),
        )
        .order_by(OptimizationIssue.id.asc())
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return list(db.execute(stmt).scalars().all())


def create_issue(db: Session, **fields) -> OptimizationIssue:
    row = OptimizationIssue(**fields)
    db.add(row)
    db.flush()
    return row


def create_issues(db: Session, rows: list[dict]) -> list[OptimizationIssue]:
    created = [OptimizationIssue(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created
```

- [ ] **Step 4: 运行测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py -k issue
```

Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求时）

```bash
git add backend/app/geo_generate/repositories/optimization_issues.py backend/tests/geo_generate/test_article_workbench_repositories.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add optimization issue repository

EOF
)"
```

---

### Task 6: `articles` 仓储

**Files:**
- Create: `backend/app/geo_generate/repositories/articles.py`
- Modify: `backend/tests/geo_generate/test_article_workbench_repositories.py`

**Interfaces:**
- Produces: `get_by_id` / `list_articles` / `list_by_analysis` / `create_article` / `create_articles` / `update_article_fields` / `soft_delete_article`

- [ ] **Step 1: 写失败测试——创建、筛选、软删**

```python
from app.core.timezone import now_store
from app.geo_generate.repositories import articles


def _article_fields(*, project_id: int = 1, analysis_id: int = 10, title: str | None = None):
    return dict(
        project_id=project_id,
        target_brand_id=2,
        optimization_analysis_id=analysis_id,
        optimization_issue_ids=[101],
        optimization_snapshot={"analysis": {"id": analysis_id}, "issues": []},
        publication_source={"id": "todo"},
        adapted_platform=[],
        article_type={"code": "todo"},
        image=[],
        status="pending",
        title=title,
        tenant_id=9,
    )


def test_list_articles_filters_and_soft_delete(db):
    a1 = articles.create_article(db, **_article_fields(title="亲子游攻略 A"))
    a2 = articles.create_article(
        db, **{**_article_fields(title="美食指南 B"), "status": "completed",
                        "content_markdown": "# hi"}
    )
    db.commit()

    rows, total = articles.list_articles(
        db, project_id=1, tenant_id=9, keyword="亲子", page=1, page_size=20
    )
    assert total == 1
    assert rows[0].id == a1.id

    articles.soft_delete_article(db, a1)
    db.commit()
    assert articles.get_by_id(db, a1.id, project_id=1, tenant_id=9) is None
    rows2, total2 = articles.list_articles(db, project_id=1, tenant_id=9)
    assert total2 == 1
    assert rows2[0].id == a2.id
```

另测：`create_articles` 一次写入多行；`list_by_analysis` 按分析 id 过滤；跨租户不可见。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py::test_list_articles_filters_and_soft_delete
```

Expected: FAIL

- [ ] **Step 3: 实现仓储**

```python
"""生成文章仓储。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.models import GenerateArticle


def _not_deleted():
    return GenerateArticle.is_deleted.is_(False)


def get_by_id(
    db: Session,
    article_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> GenerateArticle | None:
    stmt = select(GenerateArticle).where(
        GenerateArticle.id == article_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(GenerateArticle.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(GenerateArticle.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_articles(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GenerateArticle], int]:
    filters = [GenerateArticle.project_id == project_id, _not_deleted()]
    if tenant_id is not None:
        filters.append(GenerateArticle.tenant_id == tenant_id)
    if status is not None:
        filters.append(GenerateArticle.status == status)
    if keyword:
        filters.append(GenerateArticle.title.ilike(f"%{keyword}%"))

    total = db.execute(
        select(func.count()).select_from(GenerateArticle).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(GenerateArticle)
            .where(*filters)
            .order_by(GenerateArticle.created_at.desc(), GenerateArticle.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def list_by_analysis(
    db: Session,
    *,
    project_id: int,
    optimization_analysis_id: int,
    tenant_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GenerateArticle], int]:
    filters = [
        GenerateArticle.project_id == project_id,
        GenerateArticle.optimization_analysis_id == optimization_analysis_id,
        _not_deleted(),
    ]
    if tenant_id is not None:
        filters.append(GenerateArticle.tenant_id == tenant_id)
    total = db.execute(
        select(func.count()).select_from(GenerateArticle).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(GenerateArticle)
            .where(*filters)
            .order_by(GenerateArticle.created_at.desc(), GenerateArticle.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def create_article(db: Session, **fields) -> GenerateArticle:
    row = GenerateArticle(**fields)
    db.add(row)
    db.flush()
    return row


def create_articles(db: Session, rows: list[dict]) -> list[GenerateArticle]:
    created = [GenerateArticle(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def update_article_fields(
    db: Session, article: GenerateArticle, **fields
) -> GenerateArticle:
    for key, value in fields.items():
        setattr(article, key, value)
    db.add(article)
    db.flush()
    return article


def soft_delete_article(db: Session, article: GenerateArticle) -> GenerateArticle:
    article.is_deleted = True
    article.deleted_at = now_store()
    db.add(article)
    db.flush()
    return article
```

- [ ] **Step 4: 运行本文件全部仓储测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_article_workbench_repositories.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求时）

```bash
git add backend/app/geo_generate/repositories/articles.py backend/tests/geo_generate/test_article_workbench_repositories.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add generate article repository

EOF
)"
```

---

### Task 7: 文档同步与局部检查

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Verify: 主题目录 `SPEC.md` / `PLAN.md` / 说明书

**Interfaces:**
- Consumes: 本主题已实现代码与测试
- Produces: 面向用户的变更记录与目录完整性

- [ ] **Step 1: 更新 `FEATURE_CHANGES.md` 顶部条目**

将「2026-08-07 生成文章工作台数据库设计」从「仅形成设计」改为实现完成摘要，至少包含：

- 变更摘要：三表 ORM + `geo_generate_0005` + 三仓储
- 影响范围：`models.py`、三个 repositories、migration、测试、本主题 SPEC/PLAN
- 验证方式：`pytest` 模型与仓储测试 + `alembic heads` / `upgrade head --sql`

- [ ] **Step 2: 局部目录检查**

确认：

```text
docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/
  SPEC.md
  PLAN.md
  生成文章工作台数据库设计说明书_V1.0.md
```

说明书「对应规格」链接指向 `./SPEC.md`；无根目录误放 `SPEC.md`。

- [ ] **Step 3: 最终验证命令**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_models.py backend/tests/geo_generate/test_article_workbench_repositories.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql >/tmp/geo_generate_0005_final.sql
rg -n "FOREIGN KEY" /tmp/geo_generate_0005_final.sql && echo "UNEXPECTED FK" || echo "OK no FK"
git diff --check
```

Expected: 测试 PASS；单一 head；SQL 无 `FOREIGN KEY`；diff check 无错误。

- [ ] **Step 4: Commit**（仅当用户要求时）

```bash
git add docs/geo-generate/FEATURE_CHANGES.md docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计
git commit -m "$(cat <<'EOF'
docs(geo-generate): record article workbench DAL delivery

EOF
)"
```

---

## Spec Coverage Self-Review

| SPEC 要求 | 对应任务 |
| --- | --- |
| 三 ORM | Task 2 |
| `geo_generate_0005` | Task 3 |
| 分析仓储含最新成功批次 | Task 4 |
| 问题仓储含唯一约束行为 | Task 5 |
| 文章仓储含分页 / keyword / 软删原语 | Task 6 |
| 无 FK / 无 API / 无 TODO 实装 | Global Constraints + 各 Task 边界 |
| `FEATURE_CHANGES` + 目录检查 | Task 7 |

无 TBD / TODO 占位实现步骤；列名统一 `optimization_snapshot`；revision 链自 `geo_generate_0004`。
