# 品牌知识库实体与数据访问层 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新建 `app.geo_generate` 包，按数据库设计落地八张业务表实体、`Brand.logo_oss_id`、Alembic migration 与函数式仓储。

**Architecture:** 生成包与监测包并列；生成侧单向依赖监测侧主数据模型。实体单文件 `models.py`，仓储按表拆模块；关联 ID 无数据库外键。测试通过 SQLite `create_all` + 仓储单元测试验收；migration 接当前 head `geo_monitoring_0030_covering`。

**Tech Stack:** Python 3 / SQLAlchemy 2.0 / Alembic / pytest / FastAPI 项目既有 `BaseModel` 与 session fixture。

## Global Constraints

- 字段与约束真源：`docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 行为规格：同目录 `SPEC.md`
- 后端命令必须使用 `backend/.venv` 可执行文件
- 新表禁止 `ForeignKey` / `relationship` / 迁移外键
- Alembic revision id ≤ 32 字符
- API / service / worker 本计划不做
- 依赖方向：`geo_generate → geo_monitoring` 允许；反向禁止
- 后续 API 前缀约定：`/api/geo-generate`
- `BrandKbTask.task_type` 的任务种类枚举与 `trigger_type` 映射，以[品牌知识库任务类型重定义](../2026-08-05-品牌知识库任务类型重定义/SPEC.md)主题为准；不得再使用旧的品牌侧任务类型示例

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/__init__.py` | 包标记 |
| `backend/app/geo_generate/models.py` | 八张新表 ORM |
| `backend/app/geo_generate/repositories/__init__.py` | 导出或留空 |
| `backend/app/geo_generate/repositories/base.py` | 复用分页（可 re-export `paginate`） |
| `backend/app/geo_generate/repositories/materials.py` | 素材仓储 |
| `backend/app/geo_generate/repositories/kb_items.py` | 知识项仓储 |
| `backend/app/geo_generate/repositories/kb_revisions.py` | 知识版本仓储 |
| `backend/app/geo_generate/repositories/kb_tasks.py` | 任务仓储 |
| `backend/app/geo_generate/repositories/competitor_kb.py` | 竞品信息仓储 |
| `backend/app/geo_generate/repositories/image_groups.py` | 图片分组仓储 |
| `backend/app/geo_generate/repositories/images.py` | 图片仓储 |
| `backend/app/geo_generate/repositories/links.py` | 链接仓储 |
| `backend/app/geo_monitoring/models.py` | 新增 `Brand.logo_oss_id` |
| `backend/alembic/env.py` | import 生成模型 |
| `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py` | migration |
| `backend/tests/conftest.py` | import 生成模型以便 `create_all` |
| `backend/tests/geo_generate/test_models.py` | 元数据与无 FK 断言 |
| `backend/tests/geo_generate/test_repositories.py` | 仓储行为 |
| `AGENTS.md` | 包范围与注册约定 |

---

### Task 1: 包骨架、AGENTS 约定与模型可导入冒烟测试

**Files:**
- Create: `backend/app/geo_generate/__init__.py`
- Create: `backend/app/geo_generate/models.py`（先空或仅 docstring + `JSON_VALUE`）
- Create: `backend/tests/geo_generate/__init__.py`（可为空）
- Create: `backend/tests/geo_generate/test_models.py`
- Modify: `AGENTS.md`（仓库范围、任务入口、API 注册约定）
- Modify: `backend/tests/conftest.py`（`session_factory` 增加 `import app.geo_generate.models`）
- Modify: `backend/alembic/env.py`（增加 `import app.geo_generate.models`）

**Interfaces:**
- Consumes: 无
- Produces: 可导入的 `app.geo_generate` 包；测试基础设施能加载生成模型

- [ ] **Step 1: 写失败测试——包可导入**

```python
# backend/tests/geo_generate/test_models.py
def test_geo_generate_package_importable():
    import app.geo_generate  # noqa: F401
    import app.geo_generate.models as generate_models

    assert generate_models is not None
```

- [ ] **Step 2: 运行测试确认当前失败或通过骨架后通过**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py::test_geo_generate_package_importable
```

Expected: 无包时 FAIL `ModuleNotFoundError`；建包后 PASS。

- [ ] **Step 3: 创建包骨架与 AGENTS 更新**

`backend/app/geo_generate/__init__.py`:

```python
"""GEO 生成与分析领域（品牌知识库、生成文章、作品引用追踪等）。"""
```

`models.py` 起步：

```python
"""GEO 生成领域模型。"""

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB

# 与监测侧同名定义保持一致；依赖方向允许时也可直接复用
# app.geo_monitoring.models.JSON_VALUE，避免两份定义漂移
JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")
```

`AGENTS.md` 仓库范围改为同时列出：

- `backend/app/geo_monitoring/`：监测主域
- `backend/app/geo_generate/`：GEO 生成与分析主域；允许依赖 `geo_monitoring`；禁止反向依赖
- 生成侧新增 API 在 `backend/app/geo_generate/api/__init__.py` 注册，并由 `backend/app/api/router.py` include；前缀 `/api/geo-generate`

`tests/conftest.py` 的 `session_factory` 在监测 models import 旁增加：

```python
import app.geo_generate.models  # noqa: F401
```

`alembic/env.py` 同样增加该 import。

- [ ] **Step 4: 再跑冒烟测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py::test_geo_generate_package_importable
```

Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求提交时执行）

```bash
git add backend/app/geo_generate AGENTS.md backend/tests/geo_generate backend/tests/conftest.py backend/alembic/env.py
git commit -m "$(cat <<'EOF'
docs(geo-generate): scaffold package and agent rules for brand KB DAL

EOF
)"
```

---

### Task 2: `Brand.logo_oss_id` 与八张实体模型

**Files:**
- Modify: `backend/app/geo_monitoring/models.py`（`Brand` 增加 `logo_oss_id`）
- Modify: `backend/app/geo_generate/models.py`（完整八表）
- Modify: `backend/tests/geo_generate/test_models.py`

**Interfaces:**
- Consumes: `BaseModel`、`JSON_VALUE` 模式
- Produces: ORM 类 `BrandMaterial`、`BrandKbItem`、`BrandKbRevision`、`BrandKbTask`、`CompetitorKb`、`KbImageGroup`、`KbImage`、`KbLink`；`Brand.logo_oss_id`

- [ ] **Step 1: 写失败测试——表注册且无外键**

```python
from sqlalchemy import ForeignKeyConstraint

from app.core.database import Base
import app.geo_generate.models  # noqa: F401
from app.geo_monitoring.models import Brand


EXPECTED_TABLES = {
    "geo_brand_material",
    "geo_brand_kb_item",
    "geo_brand_kb_revision",
    "geo_brand_kb_task",
    "geo_competitor_kb",
    "geo_kb_image_group",
    "geo_kb_image",
    "geo_kb_link",
}


def test_generate_tables_registered_without_foreign_keys():
    for name in EXPECTED_TABLES:
        assert name in Base.metadata.tables
        table = Base.metadata.tables[name]
        fks = [c for c in table.constraints if isinstance(c, ForeignKeyConstraint)]
        assert fks == [], name


def test_brand_has_logo_oss_id():
    assert "logo_oss_id" in Brand.__table__.c
    assert str(Brand.__table__.c.logo_oss_id.type) in {"VARCHAR(128)", "VARCHAR"}
```

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py
```

Expected: FAIL（缺表或缺列）

- [ ] **Step 3: 实现 `Brand.logo_oss_id`**

在 `Brand` 类 `description` 附近新增：

```python
logo_oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
```

- [ ] **Step 4: 实现八张实体**

在 `geo_generate/models.py` 按设计书第 6 章逐表实现。实现要点（完整列以设计书为准）：

```python
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel

# JSON_VALUE 已在 Task 1 定义


class BrandMaterial(BaseModel):
    __tablename__ = "geo_brand_material"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','parsing','ready','parse_failed',"
            "'deleting','deleted','deletion_failed')",
            name="ck_geo_brand_material_status",
        ),
        CheckConstraint("file_size_bytes >= 0", name="ck_geo_brand_material_file_size"),
        CheckConstraint(
            "(source_url IS NOT NULL) OR (oss_id IS NOT NULL)",
            name="ck_geo_brand_material_source",
        ),
        Index("ix_geo_brand_material_scope_status", "project_id", "brand_id", "status"),
        Index("ix_geo_brand_material_brand_updated", "brand_id", "updated_at"),
        Index("ix_geo_brand_material_content_hash", "content_hash"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    material_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    parsed_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", server_default="pending", nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
```

其余七表按同样模式补齐，注意：

- `BrandKbTask.source_material_ids: Mapped[list] = mapped_column(JSON_VALUE, ...)`
- `BrandKbItem`：`UNIQUE(project_id, brand_id, kb_key)`；`update_mode` / `status` CHECK
- `BrandKbRevision`：部分唯一 `(task_id, kb_item_id) WHERE status='ready' AND is_deleted=false`（sqlite 用 `is_deleted=0`）
- `BrandKbTask`：第一版不做执行态部分唯一索引（互斥暂缓）
- `CompetitorKb`：`UNIQUE(brand_id)`；`description` `String(500)`
- `KbImageGroup`：部分唯一 `(project_id, name) WHERE is_deleted=false`
- `KbImage` / `KbLink`：无 FK；索引名与设计书一致
- **禁止** `ForeignKey(...)` 与 `relationship(...)`

部分唯一索引示例：

```python
Index(
    "uq_geo_brand_kb_revision_task_item_ready",
    "task_id",
    "kb_item_id",
    unique=True,
    postgresql_where=text("status = 'ready' AND is_deleted = false"),
    sqlite_where=text("status = 'ready' AND is_deleted = 0"),
)
```

- [ ] **Step 5: 运行模型测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_models.py
```

Expected: PASS

- [ ] **Step 6: Commit**（仅当用户要求提交时执行）

```bash
git add backend/app/geo_generate/models.py backend/app/geo_monitoring/models.py backend/tests/geo_generate/test_models.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add brand knowledge base ORM models

EOF
)"
```

---

### Task 3: Alembic migration

**Files:**
- Create: `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`
- Test: 命令行校验（及可选 integration，若环境有 PG）

**Interfaces:**
- Consumes: Task 2 表结构
- Produces: revision `geo_generate_0001`，`down_revision = "geo_monitoring_0030_covering"`

- [ ] **Step 1: 确认当前 head**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
```

Expected: `geo_monitoring_0030_covering (head)`

- [ ] **Step 2: 手写 migration（不要 autogenerate 引入监测侧噪声 FK）**

文件头：

```python
"""geo_generate: brand KB tables + geo_brand.logo_oss_id.

Revision ID: geo_generate_0001
Revises: geo_monitoring_0030_covering
Create Date: 2026-08-05
"""

revision = "geo_generate_0001"
down_revision = "geo_monitoring_0030_covering"
```

`upgrade()` 顺序（与设计书第 11 章一致）：

1. `op.add_column("geo_brand", sa.Column("logo_oss_id", sa.String(128), nullable=True))`
2. 创建 `geo_brand_material`
3. 创建 `geo_brand_kb_task`
4. 创建 `geo_brand_kb_item`
5. 创建 `geo_brand_kb_revision`
6. 创建 `geo_competitor_kb`
7. 创建 `geo_kb_image_group`
8. 创建 `geo_kb_image`
9. 创建 `geo_kb_link`
10. 创建全部普通索引、唯一索引、部分唯一索引、CHECK

硬性禁止：任何 `sa.ForeignKey`、`op.create_foreign_key`。

`downgrade()`：按逆序 drop 表与索引，再 drop `logo_oss_id`。

- [ ] **Step 3: 校验 head 与 SQL 预览**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade geo_monitoring_0030_covering:geo_generate_0001 --sql 2>&1 | tee /tmp/geo_generate_0001.sql
rg -n "FOREIGN KEY|REFERENCES|ON DELETE" /tmp/geo_generate_0001.sql && exit 1 || true
rg -n "geo_brand_material|logo_oss_id|geo_kb_link" /tmp/geo_generate_0001.sql
```

Expected: 单一 head；增量 SQL 含新表与 `logo_oss_id`；无外键关键字。

注意：必须渲染**两点区间增量** `geo_monitoring_0030_covering:geo_generate_0001`，不要用 `upgrade head --sql`——后者是空库到 head 的全量 SQL，既有监测 migration（如 `ai_monitoring_baseline`）含外键，会让外键 grep 必然命中而假失败。

- [ ] **Step 4: Commit**（仅当用户要求提交时执行）

```bash
git add backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add alembic migration for brand KB tables

EOF
)"
```

---

### Task 4: 仓储 —— 素材 / 知识项 / 版本 / 任务

**Files:**
- Create: `backend/app/geo_generate/repositories/__init__.py`
- Create: `backend/app/geo_generate/repositories/base.py`
- Create: `backend/app/geo_generate/repositories/materials.py`
- Create: `backend/app/geo_generate/repositories/kb_items.py`
- Create: `backend/app/geo_generate/repositories/kb_revisions.py`
- Create: `backend/app/geo_generate/repositories/kb_tasks.py`
- Create: `backend/tests/geo_generate/test_repositories.py`

**Interfaces:**
- Consumes: Task 2 模型；`paginate` 可从监测 base re-export
- Produces: SPEC §5.1 中 materials / kb_* 函数

- [ ] **Step 1: 写失败测试（素材创建与列表）**

```python
from app.geo_generate.models import BrandMaterial
from app.geo_generate.repositories import materials as material_repo


def _seed_project_and_target(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(project_name="KB测试项目")
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
    )
    db.add(brand)
    db.flush()
    return project, brand


def test_material_create_list_and_soft_delete(db):
    project, brand = _seed_project_and_target(db)
    row = material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="简介.docx",
        material_type="word",
        file_size_bytes=1024,
        oss_id="oss-demo-1",
        status="ready",
    )
    db.commit()

    got = material_repo.get_by_id(db, row.id)
    assert got is not None
    assert got.name == "简介.docx"

    items, total = material_repo.list_materials(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        keyword="简介",
    )
    assert total == 1
    assert items[0].id == row.id

    material_repo.soft_delete_material(db, got)
    db.commit()
    assert material_repo.get_by_id(db, row.id) is None
```

对 `kb_items` / `kb_revisions` / `kb_tasks` 各写至少一条 create + get 测试（可同文件）。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_repositories.py
```

Expected: FAIL import 或缺函数

- [ ] **Step 3: 实现仓储**

`repositories/base.py`:

```python
from app.geo_monitoring.repositories.base import paginate

__all__ = ["paginate"]
```

`materials.py` 关键实现（其余函数按 SPEC）：

```python
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_generate.models import BrandMaterial
from app.core.timezone import now_store


def get_by_id(db: Session, material_id: int) -> BrandMaterial | None:
    return db.execute(
        select(BrandMaterial).where(
            BrandMaterial.id == material_id,
            BrandMaterial.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def list_materials(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    page: int,
    page_size: int,
    keyword: str | None = None,
    status: str | None = None,
) -> tuple[list[BrandMaterial], int]:
    conditions = [
        BrandMaterial.project_id == project_id,
        BrandMaterial.brand_id == brand_id,
        BrandMaterial.is_deleted.is_(False),
    ]
    if keyword:
        conditions.append(BrandMaterial.name.ilike(f"%{keyword.strip()}%"))
    if status:
        conditions.append(BrandMaterial.status == status)
    total = db.execute(
        select(func.count()).select_from(BrandMaterial).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(BrandMaterial)
            .where(*conditions)
            .order_by(BrandMaterial.updated_at.desc(), BrandMaterial.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


def create_material(db: Session, **fields) -> BrandMaterial:
    row = BrandMaterial(**fields)
    db.add(row)
    db.flush()
    return row


def soft_delete_material(db: Session, material: BrandMaterial) -> BrandMaterial:
    material.is_deleted = True
    material.deleted_at = now_store()
    db.add(material)
    db.flush()
    return material
```

`kb_items.py` / `kb_revisions.py` / `kb_tasks.py` 按 SPEC §5.1 补齐；`find_running_task`：

```python
def find_running_task(
    db: Session, project_id: int, brand_id: int, task_type: str
) -> BrandKbTask | None:
    # 第一版无执行态唯一约束；用 first() 在多条时返回其中一条
    return db.execute(
        select(BrandKbTask).where(
            BrandKbTask.project_id == project_id,
            BrandKbTask.brand_id == brand_id,
            BrandKbTask.task_type == task_type,
            BrandKbTask.status.in_(("rebuilding", "vectorizing")),
            BrandKbTask.is_deleted.is_(False),
        )
    ).scalars().first()
```

- [ ] **Step 4: 运行仓储测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_repositories.py
```

Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求提交时执行）

```bash
git add backend/app/geo_generate/repositories backend/tests/geo_generate/test_repositories.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add repositories for materials and knowledge tables

EOF
)"
```

---

### Task 5: 仓储 —— 竞品 / 图片分组 / 图片 / 链接

**Files:**
- Create: `backend/app/geo_generate/repositories/competitor_kb.py`
- Create: `backend/app/geo_generate/repositories/image_groups.py`
- Create: `backend/app/geo_generate/repositories/images.py`
- Create: `backend/app/geo_generate/repositories/links.py`
- Modify: `backend/tests/geo_generate/test_repositories.py`

**Interfaces:**
- Consumes: Task 2 模型；可 join `app.geo_monitoring.models.Brand`
- Produces: SPEC §5.1 剩余仓储函数

- [ ] **Step 1: 写失败测试**

覆盖：

1. 竞品 `create` + `keyword` 命中 `Brand.brand_name` 与 `CompetitorKb.url`
2. 图片分组同项目创建与按名查找
3. 目标品牌图片按 `group_id` 过滤；`group_id=None` 返回全部
4. 链接创建、列表、软删

示例（竞品搜索）：

```python
from app.geo_generate.repositories import competitor_kb as competitor_repo
from app.geo_monitoring.models import Brand


def test_competitor_list_keyword_matches_name_or_url(db):
    project, _target = _seed_project_and_target(db)
    competitor = Brand(
        project_id=project.id,
        brand_name="乌镇景区",
        brand_type="competitor",
    )
    db.add(competitor)
    db.flush()
    competitor_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=competitor.id,
        aliases=None,
        description=None,
        url="https://wuzhen.example",
        vector_content="乌镇景区",
        content_hash="a" * 64,
    )
    db.commit()

    by_name, total_name = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="乌镇"
    )
    by_url, total_url = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="wuzhen.example"
    )
    assert total_name == 1 and by_name[0].brand_id == competitor.id
    assert total_url == 1 and by_url[0].brand_id == competitor.id
```

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_repositories.py
```

Expected: FAIL 缺模块/函数

- [ ] **Step 3: 实现四个仓储模块**

竞品列表 join 示例：

```python
from sqlalchemy import or_, select
from app.geo_monitoring.models import Brand
from app.geo_generate.models import CompetitorKb


def list_competitors(...):
    conditions = [
        CompetitorKb.project_id == project_id,
        CompetitorKb.is_deleted.is_(False),
        Brand.is_deleted.is_(False),
    ]
    stmt = (
        select(CompetitorKb)
        .join(Brand, Brand.id == CompetitorKb.brand_id)
        .where(*conditions)
    )
    if keyword:
        q = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Brand.brand_name.ilike(q), CompetitorKb.url.ilike(q)))
    # count + paginate...
```

图片 `list_images`：`group_id` 传入具体 id 时过滤；`None` 时不加 group 条件（「全部」）；新增 `group_id_is_null` 参数，为 `True` 时查询 `group_id IS NULL`（竞品图片），避免「全部」与「无分组」在接口上无法区分（与 SPEC §5.1 一致）。

- [ ] **Step 4: 全量 geo_generate 测试**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate
```

Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求提交时执行）

```bash
git add backend/app/geo_generate/repositories backend/tests/geo_generate
git commit -m "$(cat <<'EOF'
feat(geo-generate): add competitor image and link repositories

EOF
)"
```

---

### Task 6: 文档收尾与局部检查

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Verify: 本目录 `SPEC.md` / `PLAN.md` 存在且交叉引用有效

**Interfaces:**
- Consumes: 已完成实现或与实现同步的文档状态
- Produces: FEATURE_CHANGES 条目

- [ ] **Step 1: 在 FEATURE_CHANGES 顶部新增条目**

标题建议：`2026-08-05 品牌知识库实体与数据访问层落地`

至少包含：变更摘要（新建 `geo_generate` 包、八表实体、仓储、`logo_oss_id`、migration）、影响范围、验证方式（`pytest backend/tests/geo_generate`、`alembic heads`、无外键检查）。

衔接注意：目录已存在 `2026-08-05 品牌知识库实体与数据访问层规格与计划` 条目并声明「实现尚未开始」；新条目需同步刷新该旧条目状态，或在新条目中说明两者关系，避免同一主题两条矛盾记录。

- [ ] **Step 2: 局部目录检查**

```bash
test -f "docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md"
test -f "docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/PLAN.md"
rg -n "geo_generate|logo_oss_id|无外键" docs/geo-generate/FEATURE_CHANGES.md
git diff --check
```

- [ ] **Step 3: 若有 CodeGraph 索引则 sync**（源码验收通过后）

```bash
test -d .codegraph && codegraph sync || true
```

- [ ] **Step 4: Commit**（仅当用户要求提交时执行）

```bash
git add docs/geo-generate/FEATURE_CHANGES.md docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层
git commit -m "$(cat <<'EOF'
docs(geo-generate): record brand KB entity and DAL delivery

EOF
)"
```

---

## Spec Coverage Self-Review

| SPEC 项 | 对应 Task |
| --- | --- |
| 包骨架与依赖方向 / API 前缀约定 | Task 1 |
| 八张实体 + 无 FK | Task 2 |
| `Brand.logo_oss_id` | Task 2 / 3 |
| Alembic migration | Task 3 |
| 仓储最低函数清单 | Task 4 / 5 |
| conftest / alembic import | Task 1 |
| AGENTS.md | Task 1 |
| FEATURE_CHANGES + 目录检查 | Task 6 |
| 不做 API/service/worker | 全计划未安排对应文件 |

## Placeholder Scan

无 TBD / “类似 Task N” / 空测试步骤。字段细节以数据库设计说明书为准，计划中用代表性代码锁定模式。
