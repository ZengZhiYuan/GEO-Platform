# 品牌知识库实体与数据访问层 SPEC

> 日期：2026-08-05  
> 状态：已确认（方案 A）  
> 关联文档：
>
> - [目标品牌素材与知识库管理数据库设计说明书_V1.0.md](../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md)
> - [目标品牌素材与知识库管理需求规格说明书_V1.0.md](../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md)
> - [品牌知识库页面功能说明.md](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md)

## 1. 目标

在后端新建 `backend/app/geo_generate/` 包，按数据库设计说明书落地：

1. 八张新增业务表的 SQLAlchemy 实体；
2. `geo_brand.logo_oss_id` 扩展；
3. 对应 Alembic migration；
4. 函数式数据访问层（repositories）。

本阶段**不实现** HTTP API、领域服务编排、AI 归纳、向量化、worker 任务执行。

## 2. 背景与约束

### 2.1 包边界

| 包 | 职责 |
| --- | --- |
| `app.geo_monitoring` | 监测主域；拥有 `geo_monitor_project`、`geo_brand` 等主数据 |
| `app.geo_generate` | GEO 生成与分析；拥有品牌知识库八张新表及后续生成能力 |
| `app.core` / `app.models` | 基础设施与 `BaseModel` |

依赖方向：

```text
geo_generate → geo_monitoring（允许）
geo_monitoring ↛ geo_generate（禁止）
```

生成侧可直接 import 监测侧模型（如 `Brand`、`MonitorProject`）与既有查询辅助，用于校验与联查；不得把知识库新表模型放进 `geo_monitoring`。

### 2.2 API 前缀（本阶段仅约定）

后续接口统一挂载：

```text
/api/geo-generate
```

与监测侧 `/api/geo-monitoring` 对称。本阶段不注册 router，但 `AGENTS.md` 与包注释需写明该约定。

### 2.3 结构风格（方案 A）

对齐监测包：

- 实体：`backend/app/geo_generate/models.py`（单文件）
- 仓储：`backend/app/geo_generate/repositories/*.py`（模块级函数，非 Repository 类）
- 分页：复用或薄包装 `app.geo_monitoring.repositories.base.paginate`
- 继承：`app.models.base.BaseModel`
- JSON：`JSONB().with_variant(JSON(), "sqlite")`，与监测侧 `JSON_VALUE` 同模式

### 2.4 数据库规则（必须遵守）

完整字段、枚举、索引、一致性规则以数据库设计说明书为准。本 SPEC 强调实现硬约束：

1. 新增表关联 ID 均为普通 `BIGINT`，**不得**声明 `ForeignKey`、`relationship`、数据库级联。
2. 不在新增表冗余 `brand_type`。
3. 不新增 `material_revision`、任务-素材中间表、知识来源关系表、`vector_index_record`、竞品 JSON 快照字段。
4. 八张新表均含 `BaseModel` 公共字段（含软删除）。
5. `source_material_ids` 仅出现在 `geo_brand_kb_task`，类型为 JSONB（SQLite 用 JSON）。
6. 生产 PostgreSQL、测试 SQLite；部分唯一索引需同时提供 `postgresql_where` 与 `sqlite_where`。
7. Alembic revision id ≤ 32 字符；`down_revision` 接当前 head `geo_monitoring_0030_covering`。

## 3. 交付范围

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| 包骨架 | `app/geo_generate/`、`repositories/` |
| 实体 | `BrandMaterial`、`BrandKbItem`、`BrandKbRevision`、`BrandKbTask`、`CompetitorKb`、`KbImageGroup`、`KbImage`、`KbLink` |
| 监测扩展 | `Brand.logo_oss_id: VARCHAR(128) | None` |
| Migration | 加列 + 建八表 + 索引/约束（无外键） |
| 仓储 | 每表至少：按 id 查询、按项目/品牌列表（含分页与页面关键筛选）、创建行、软删除更新 |
| 测试注册 | `tests/conftest.py` 与 `alembic/env.py` import `app.geo_generate.models` |
| 规则文档 | 更新 `AGENTS.md` 仓库范围：并列 `geo_generate`；生成侧 API 注册约定 |
| 自动化测试 | 模型可建表、关键约束/索引可在 SQLite 创建、仓储 CRUD/列表行为 |

### 3.2 明确不做

- `/api/geo-generate` 路由、schema、service
- AI 归纳、删除联动编排、向量化、Dramatiq actor
- 品牌形象独立 API / 页面维护逻辑
- 竞品智能生成、同步关注竞品完整规则
- 链接抓取与向量化
- 修改监测侧总文档 `docs/API接口文档.md`

## 4. 实体与物理表映射

| 物理表 | ORM 类名 | 仓储模块 |
| --- | --- | --- |
| `geo_brand`（扩展） | 现有 `Brand` | 监测侧既有；本阶段只加字段 |
| `geo_brand_material` | `BrandMaterial` | `repositories/materials.py` |
| `geo_brand_kb_item` | `BrandKbItem` | `repositories/kb_items.py` |
| `geo_brand_kb_revision` | `BrandKbRevision` | `repositories/kb_revisions.py` |
| `geo_brand_kb_task` | `BrandKbTask` | `repositories/kb_tasks.py` |
| `geo_competitor_kb` | `CompetitorKb` | `repositories/competitor_kb.py` |
| `geo_kb_image_group` | `KbImageGroup` | `repositories/image_groups.py` |
| `geo_kb_image` | `KbImage` | `repositories/images.py` |
| `geo_kb_link` | `KbLink` | `repositories/links.py` |

字段、CHECK、唯一约束、部分唯一索引、默认值必须与数据库设计说明书第 6 章一致。实现时以设计书为唯一字段真源，本 SPEC 不重复抄录全部列定义。

`BrandKbTask.task_type` 的任务种类枚举及其与 `trigger_type` 的确定性映射，以[品牌知识库任务类型重定义](../2026-08-05-品牌知识库任务类型重定义/SPEC.md)主题为准；本历史主题不再单独定义或示例化旧的品牌侧任务类型。

## 5. 仓储接口约定

风格对齐 `app.geo_monitoring.repositories.brands`：

- 函数接收 `db: Session` 作为首参；
- 默认查询过滤 `is_deleted.is_(False)`，除非函数名明确包含软删查找；
- 列表返回 `tuple[list[Model], int]`，分页参数 `page` / `page_size`；
- 写入函数只做持久化与简单字段赋值，**不做**跨表业务编排（如删素材触发重构）；
- 跨包读取目标品牌/竞品时，可调用 `geo_monitoring.repositories.brands` 既有函数，或在生成仓储内用 `select(Brand)` 做只读校验辅助（校验逻辑可留待 service，本阶段仓储以本表操作为主）。

### 5.1 最低函数清单

**materials**

- `get_by_id(db, material_id) -> BrandMaterial | None`
- `list_materials(db, *, project_id, brand_id, page, page_size, keyword=None, status=None) -> tuple[list[BrandMaterial], int]`
- `create_material(db, **fields) -> BrandMaterial`
- `soft_delete_material(db, material) -> BrandMaterial`（置 `is_deleted=true`、`deleted_at`；置后默认查询与「待使用」勾选集合不再可见。不强制改 `status`——删除流程中的 `deleting` / `deleted` 状态由后续 service 在同一事务内维护，仓储不得自行读写中间态）

**kb_items**

- `get_by_id` / `get_by_key(db, project_id, brand_id, kb_key)`
- `list_items(db, *, project_id, brand_id)`（知识项通常全量模板，可不分页或可选分页）
- `create_item` / `update_item_fields`

**kb_revisions**

- `get_by_id` / `list_by_item(db, kb_item_id)` / `create_revision`

**kb_tasks**

- `get_by_id`
- `list_tasks(db, *, project_id, brand_id, task_type=None, status=None, page, page_size)`
- `create_task`
- `find_running_task(db, project_id, brand_id, task_type)`（`status in ('rebuilding','vectorizing')`；第一版无执行态唯一约束，可能存在多条，实现用 `.first()` 返回其中一条，避免 `MultipleResultsFound`）

**competitor_kb**

- `get_by_id` / `get_by_brand_id`
- `list_competitors(db, *, project_id, page, page_size, keyword=None)`（keyword 匹配本表 `url`；名称匹配需 join `Brand.brand_name`，本阶段实现名称或 URL 模糊搜索）
- `create_competitor_kb` / `soft_delete_competitor_kb`

**image_groups**

- `get_by_id` / `list_groups(db, *, project_id)` / `create_group` / `soft_delete_group`
- `find_by_name(db, project_id, name)`

**images**

- `get_by_id`
- `list_images(db, *, project_id, brand_id, page, page_size, group_id=None, group_id_is_null=False)`（`group_id` 传入具体 id 时按分组过滤；`None` 表示不过滤，「全部」；`group_id_is_null=True` 显式查询 `group_id IS NULL` 的无分组图片，用于竞品图片读取与数据校验，避免「全部」与「无分组」在接口上无法区分）
- `create_image` / `soft_delete_image`

**links**

- `get_by_id`
- `list_links(db, *, project_id, brand_id, page, page_size)`
- `create_link` / `soft_delete_link`

## 6. 验收标准

1. `import app.geo_generate.models` 后，`Base.metadata` 包含八张新表；`Brand` 含 `logo_oss_id`。
2. 模型 `__table_args__` 无任何 `ForeignKey`；迁移 SQL 无 `FOREIGN KEY` / `REFERENCES` / `ON DELETE`。
3. `alembic heads` 单一 head；`upgrade head --sql` 可生成包含八表与 `logo_oss_id` 的脚本。
4. SQLite 测试中 `create_all` 成功；仓储测试覆盖各表创建、按 id 查询、列表分页、软删除后默认列表不可见。
5. 竞品列表 keyword 可按名称或 URL 命中；素材列表 keyword 按 `name` 模糊命中。
6. `AGENTS.md` 标明 `geo_generate` 包位置、允许依赖监测包、API 前缀 `/api/geo-generate`、生成侧 router 注册点。
7. 更新 `docs/geo-generate/FEATURE_CHANGES.md`。
8. 本目录局部检查：命名符合 `YYYY-MM-DD-中文功能名`，含 `SPEC.md` / `PLAN.md`。

## 7. 风险与后续

| 风险 | 处理 |
| --- | --- |
| 监测 `Brand` 仍含历史 ForeignKey，与生成侧无 FK 策略并存 | 接受：仅新表遵守无 FK；不在本阶段改造监测表 FK |
| 部分唯一索引在 SQLite 与 PG 条件差异（boolean `false` vs `0`） | 模型与迁移均提供双方言 where |
| 仓储过薄导致后续 service 重复查询 | 允许后续按用例增补仓储函数，禁止本阶段预造服务层 |

后续独立主题：API / service / AI 归纳任务执行、向量化 worker，另开 `SPEC` / `PLAN`。
