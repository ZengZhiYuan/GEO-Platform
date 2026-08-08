# 生成文章工作台数据库设计 SPEC

> 日期：2026-08-07  
> 状态：已确认（方案 B：ORM + Alembic + 函数式仓储）  
> 关联文档：
>
> - [生成文章工作台数据库设计说明书_V1.0.md](./生成文章工作台数据库设计说明书_V1.0.md)（字段 / CHECK / 索引 / JSON / 生命周期真源）
> - [生成文章工作台需求说明书.md](../生成文章工作台需求说明书.md)

## 1. 背景与目标

生成文章工作台需要持久化三类事实：

1. 每周优化分析批次（`geo_optimization_analysis`）；
2. 每批次待优化问题快照（`geo_optimization_issue`）；
3. 用户侧文章记录（`geo_generate_article`）。

字段、CHECK、索引、JSON 结构、生命周期与 TODO 边界的**唯一真源**是同目录说明书。本 SPEC 不重述字段语义，只界定**本次交付边界**，并把说明书约束固化为可执行的实现契约与验收基线。

## 2. 交付边界

### 2.1 纳入

| 项 | 说明 |
| --- | --- |
| ORM | 在 `backend/app/geo_generate/models.py` 新增 `OptimizationAnalysis`、`OptimizationIssue`、`GenerateArticle` |
| Migration | 线性 revision `geo_generate_0005`，`down_revision = geo_generate_0004` |
| 仓储 | `repositories/optimization_analyses.py`、`optimization_issues.py`、`articles.py` |
| 测试 | 模型元数据 / 无 FK / CHECK / 唯一约束；仓储 CRUD、隔离过滤、最新成功批次语义 |
| 文档 | 更新 `docs/geo-generate/FEATURE_CHANGES.md`；主题目录含本 `SPEC.md` 与 `PLAN.md` |

### 2.2 明确不做

- HTTP API、Pydantic schema、领域 service 编排
- 说明书 §18 全部 TODO 函数（调度、范围选择、优先级、候选接口、生成分发、删除策略等）
- 业务初始化数据、数据库外键、`relationship`、数据库级联
- PostgreSQL 专有 JSON CHECK、`pg_trgm` 标题搜索索引
- 分析 / 问题业务侧修改与删除接口；文章删除策略实装（仍由后续 `delete_article_todo` 决定）

### 2.3 结构风格

对齐既有生成域：

- 实体：追加到 `backend/app/geo_generate/models.py`
- 仓储：模块级函数，非 Repository 类
- JSON：复用 `app.geo_monitoring.models.JSON_VALUE`
- 继承：`app.models.base.BaseModel`
- 分页：列表返回 `tuple[list[Model], int]`，参数 `page` / `page_size`

## 3. 事实源与依赖

| 项 | 约定 |
| --- | --- |
| 设计真源 | 同目录说明书 V1.0 |
| ORM 习惯 | 现有 `geo_generate/models.py`（无 FK / 无 relationship、显式约束名、`server_default`） |
| 迁移链 | 当前 head `geo_generate_0004`（知识库私有竞品隔离）；本主题为 `geo_generate_0005` |
| 通用字段 | 由 `BaseModel` 提供（说明书 §5），本主题不重复定义 |
| 依赖方向 | `geo_generate → geo_monitoring` 允许；反向禁止 |

## 4. 实体与物理表映射

| 物理表 | ORM 类名 | 仓储模块 |
| --- | --- | --- |
| `geo_optimization_analysis` | `OptimizationAnalysis` | `repositories/optimization_analyses.py` |
| `geo_optimization_issue` | `OptimizationIssue` | `repositories/optimization_issues.py` |
| `geo_generate_article` | `GenerateArticle` | `repositories/articles.py` |

字段、CHECK、唯一约束、默认值、索引名必须以说明书 §6 / §7 / §10 为准。实现时以说明书为唯一列定义真源。

硬约束摘要（不得偏离）：

1. 关联 ID 均为普通 `BIGINT`，禁止 `ForeignKey` / `relationship` / 迁移外键。
2. `geo_optimization_analysis.status` CHECK：`pending|running|succeeded|failed`；`period_end > period_start`。
3. `geo_optimization_issue`：`UNIQUE(analysis_id, prompt_id)`；`priority IN ('high','medium','low')`。
4. `geo_generate_article.status` CHECK：`pending|generating|completed|failed`。
5. 文章选题列名为 `optimization_snapshot`（说明书 §10.2；ER 图中的 `optimization` 仅为逻辑简称）。
6. JSON 空数组默认列使用 `default=list` + `server_default=text("'[]'")`，与现有生成域一致。
7. 不落说明书 §6.6 列出的任何冗余 / 版本字段；不设分析周期唯一约束；不设文章幂等键。

## 5. 仓储接口约定

**函数式风格**参考 `app.geo_generate.repositories.materials`（模块级函数、首参 `db: Session`、`create_* / list_* / soft_delete_*` 命名与 `flush` 时机）；**租户隔离处理与既有生成域不同**，见下第 3 条：

- 首参 `db: Session`；
- 默认查询过滤 `is_deleted.is_(False)`；
- 租户隔离约定（本主题特有，需显式记录差异）：既有生成域（`services/scope.py` 的 `ensure_project_tenant_access` + 现有 8 个仓储）由 **service 层**校验项目归属，仓储层不接触 `tenant_id`；本主题遵循说明书 §15，在仓储层**额外**提供可选 `tenant_id` 参数作为纵深防御——service 层仍必须先执行 `ensure_project_tenant_access`，`tenant_id` 仅在调用方显式传入时追加过滤，不替代、也不形成替代 service 层校验的平行隔离；未传入时行为与既有 `project_id` 隔离一致；
- 跨租户 / 跨项目查询统一返回 `None` 或空列表，不区分「不存在」与「无权限」；
- 写入函数只做持久化与字段赋值，**不做**范围选择、LLM、候选校验、生成分发等编排；
- 应用层状态一致性（如 `succeeded` 必须与问题行同事务原子写入）由后续 service 保证；本阶段仓储提供可组合的原子写原语。

### 5.1 `optimization_analyses`

| 函数 | 职责 |
| --- | --- |
| `get_by_id(db, analysis_id, *, project_id=None, tenant_id=None) -> OptimizationAnalysis \| None` | 按 id 查未删除行；可选项目 / 租户收窄 |
| `create_analysis(db, **fields) -> OptimizationAnalysis` | 创建批次（默认 `status=pending` 等由模型 / 入参决定） |
| `update_analysis_fields(db, analysis, **fields) -> OptimizationAnalysis` | 短事务状态 / 错误摘要等字段更新 |
| `get_latest_succeeded(db, *, project_id, tenant_id=None) -> OptimizationAnalysis \| None` | 说明书 §6.5：`status=succeeded`，按 `period_end DESC, completed_at DESC, id DESC` 取 1 |
| `list_analyses(db, *, project_id, tenant_id=None, status=None, page=1, page_size=20) -> tuple[list[OptimizationAnalysis], int]` | 项目内历史分页；默认按 `period_end DESC, id DESC` |

本阶段**不提供**分析行业务软删除函数（说明书 §14.1：成功批次不通过业务接口删除）。

### 5.2 `optimization_issues`

| 函数 | 职责 |
| --- | --- |
| `get_by_id(db, issue_id, *, project_id=None, tenant_id=None) -> OptimizationIssue \| None` | 按 id 查未删除行 |
| `list_by_ids(db, *, project_id, issue_ids, tenant_id=None) -> list[OptimizationIssue]` | 批量加载；空 id 列表返回 `[]` |
| `list_by_analysis(db, *, project_id, analysis_id, tenant_id=None) -> list[OptimizationIssue]` | 某批次全部待优化问题，按 `id ASC` |
| `create_issue(db, **fields) -> OptimizationIssue` | 写入单行问题快照 |
| `create_issues(db, rows: list[dict]) -> list[OptimizationIssue]` | 同事务批量写入（供后续「succeeded + 问题」原子发布） |

本阶段**不提供**问题行更新 / 删除函数（成功批次问题不可变，说明书 §7.5）。

### 5.3 `articles`

| 函数 | 职责 |
| --- | --- |
| `get_by_id(db, article_id, *, project_id=None, tenant_id=None) -> GenerateArticle \| None` | 按 id 查未删除行 |
| `list_articles(db, *, project_id, tenant_id=None, status=None, keyword=None, page=1, page_size=20) -> tuple[list[GenerateArticle], int]` | 项目文章分页；`keyword` 对 `title` 做包含匹配（`ilike` / 等价）；默认 `created_at DESC, id DESC` |
| `list_by_analysis(db, *, project_id, optimization_analysis_id, tenant_id=None, page=1, page_size=20) -> tuple[list[GenerateArticle], int]` | 追溯某分析批次创建的文章 |
| `create_article(db, **fields) -> GenerateArticle` | 创建单篇文章及快照 |
| `create_articles(db, rows: list[dict]) -> list[GenerateArticle]` | 同事务创建 1–N 篇（业务 1–5 上限由后续 service 校验） |
| `update_article_fields(db, article, **fields) -> GenerateArticle` | 更新状态、标题、正文、错误信息、生成时间戳等 |
| `soft_delete_article(db, article) -> GenerateArticle` | 置 `is_deleted=true`、`deleted_at`；**仅数据层原语**，业务删除策略仍由后续 `delete_article_todo` 决定，本阶段不得由 API 暴露 |

## 6. Alembic 约定

- 文件建议：`backend/alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py`
- `revision = "geo_generate_0005"`（≤ 32 字符）
- `upgrade()`：分析表 → 问题表 → 文章表
- `downgrade()`：文章表 → 问题表 → 分析表
- 不硬编码 `DATABASE_URL`；不写业务种子；不建外键
- 验收命令：

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

要求：单一 head；增量 SQL 含三表、全部 CHECK / 唯一约束 / 索引；无 `FOREIGN KEY`；无真实凭证或环境地址。

## 7. 验收标准

1. `Base.metadata` 含三张新表；表约束中无 `ForeignKeyConstraint`。
2. 模型 CHECK / 唯一约束 / 索引名与说明书一致；`alembic upgrade head --sql` 与模型对齐且无外键。
3. SQLite 测试 `create_all` 成功；同批次重复 `(analysis_id, prompt_id)` 写入失败。
4. `get_latest_succeeded`：只返回 `succeeded`；按 `period_end` 优先；同周期取最后完成；失败批次不可见；无成功时返回 `None`。
5. 问题默认列表仅见未删除行；`list_by_analysis` 不返回其他批次。
6. 文章分页支持 `status` / `title` keyword；软删除后默认 `get` / `list` 不可见。
7. 仓储在传入 `tenant_id` / `project_id` 时强制隔离。
8. 本主题不实现任何 §18 TODO；不注册新 API。
9. `FEATURE_CHANGES.md` 已同步；主题目录命名符合 `YYYY-MM-DD-中文功能名`，含 `SPEC.md` / `PLAN.md`。

## 8. 风险与后续

| 风险 | 处理 |
| --- | --- |
| 说明书 ER 图字段名与 §10.2 不一致（`optimization` vs `optimization_snapshot`） | 以 §10.2 列名为准 |
| 应用层状态一致性（succeeded 与问题原子写入）未在仓储强制 | 本阶段提供 `create_issues`；编排留给 service |
| 文章软删除原语与未决删除策略并存 | 仓储可软删；业务入口必须后续接 `delete_article_todo` |
| 仓储层可选 `tenant_id` 过滤与既有 service 层隔离并存 | 遵循说明书 §15 作纵深防御；`tenant_id` 仅在调用方显式传入时生效，租户归属仍由 service 层 `ensure_project_tenant_access` 主导，不构成替代性平行隔离（既有生成域仓储不含此参数，属本主题有意差异） |
| SQLite 与 PostgreSQL JSON / CHECK 差异 | 沿用现有 `JSON_VALUE` 与显式 CHECK 名；测试以 SQLite 为主 |

后续独立主题（另开 SPEC / PLAN）：优化分析执行、工作台 API、文章生成分发、候选配置契约、删除与导出策略。
