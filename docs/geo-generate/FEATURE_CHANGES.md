# GEO 生成与分析功能变更

## 2026-08-05 品牌知识库 API 实施计划按页面拆分

### 变更摘要

将 `2026-08-05-品牌知识库API设计/PLAN.md` 从单体实施计划改为总索引 + 按页面/功能拆分的子计划：

- `PLAN.md`：全局约束、文件结构全集、推荐执行顺序与子计划索引。
- `PLAN-00-基础设施.md`：路由鉴权、公共 Schema、任务列表底座、scope / OSS / 哈希（原 Task 1–2）。
- `PLAN-01-素材库.md`：素材 API（原 Task 3）。
- `PLAN-02-品牌知识.md`：固定模板、人工编辑、AI 归纳与任务详情/去重（原 Task 4–5）。
- `PLAN-03-图片库.md`：图片分组与目标品牌图片（原 Task 6）。
- `PLAN-04-链接.md`：链接 API（原 Task 7）。
- `PLAN-05-竞品.md`：竞品信息与竞品图片（原 Task 8）。
- `PLAN-06-契约收口.md`：全量回归与文档收口（原 Task 9）。

`SPEC.md` 契约真源不变；任务正文从单体 PLAN 迁入对应子计划，不改变实施范围。

### 影响范围

- `docs/geo-generate/2026-08-05-品牌知识库API设计/PLAN.md`
- `docs/geo-generate/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md`～`PLAN-06-契约收口.md`

### 验证方式

- 核对子计划覆盖原 Task 1–9，且索引表链接有效。
- 核对目录仍含 `SPEC.md` / `PLAN.md`。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库实体与数据访问层落地

### 变更摘要

按 `2026-08-05-品牌知识库实体与数据访问层` 主题完成实体与数据访问层实现（衔接同日期「规格与计划」条目，该条目描述范围与约定，本条记录代码交付）：

- 新建 `backend/app/geo_generate/` 包（含 `models.py`、函数式仓储）；允许依赖 `geo_monitoring`，禁止反向依赖。
- 八张业务表 ORM：`geo_brand_material`、`geo_brand_kb_item`、`geo_brand_kb_revision`、`geo_brand_kb_task`、`geo_competitor_kb`、`geo_kb_image_group`、`geo_kb_image`、`geo_kb_link`；新表不创建数据库外键，关联由应用层维护。
- 复用 `geo_brand` 新增 `logo_oss_id` 列；设计书哈希列 `CHAR(64)` 调整为 `VARCHAR(64)` 与监测侧一致。
- Alembic migration `geo_generate_0001`；`conftest` / `alembic env` 已注册 `geo_generate` 模型。
- 本阶段不含 API / service / worker / AI 任务执行。

### 影响范围

- `backend/app/geo_generate/`（包、模型、仓储）
- `backend/app/geo_monitoring/models.py`（`Brand.logo_oss_id`）
- `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`
- `backend/tests/geo_generate/`、`backend/tests/conftest.py`
- `docs/geo-generate/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`、`PLAN.md`

### 验证方式

- `backend/.venv/bin/python -m pytest -v backend/tests/geo_generate`
- `backend/.venv/bin/alembic -c backend/alembic.ini heads`（单 head：`geo_generate_0001`）
- 确认 migration 与 ORM 未声明数据库外键约束
- `git diff --check` 通过

## 2026-08-05 品牌知识库实体与数据访问层规格与计划

### 变更摘要

新增实施主题目录，确认后端落地方式：

- 新建 `backend/app/geo_generate/` 包承载 GEO 生成与分析；允许依赖 `geo_monitoring`，禁止反向依赖。
- 后续 API 前缀约定为 `/api/geo-generate`。
- 本阶段范围：八张业务表 ORM、`geo_brand.logo_oss_id`、Alembic migration、函数式仓储；不做 API / service / AI 任务执行。
- 新表不创建数据库外键，关联由应用层维护。

### 影响范围

- `docs/geo-generate/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`
- `docs/geo-generate/2026-08-05-品牌知识库实体与数据访问层/PLAN.md`
- 代码交付见同日期「品牌知识库实体与数据访问层落地」条目；字段真源仍为数据库设计说明书。

### 验证方式

- 核对目录命名符合 `YYYY-MM-DD-中文功能名`，且含 `SPEC.md` / `PLAN.md`。
- 核对 SPEC 交付范围与 PLAN Task 1–6 覆盖一致。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 OSS 字段与任务一致性设计调整

### 变更摘要

同步更新目标品牌素材与知识库管理需求规格和数据库设计：

- 复用现有 `geo_brand`，新增 `logo_oss_id` 保存 OSS 上传接口返回的品牌 Logo `data.ossId`；不保存 URL，品牌形象独立 API 与页面维护仍不在第一版范围。
- 素材新增 `file_size_bytes`，素材和图片的 OSS 标识统一由 `storage_key` 改为 `oss_id`。
- 后台解析自动重试期间素材保持 `parsing`，页面继续展示「上传中」且不写 `error_message`；最终失败才进入 `parse_failed` 并记录错误。
- 发布前严格按任务 `source_material_ids` 复算输入哈希，`ai_summarize` 不得扩展为用户未勾选的素材。
- 保留本模块不创建数据库外键、由应用服务维护关联一致性的设计。

### 影响范围

- `docs/geo-generate/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`
- `docs/geo-generate/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 字段与状态规则调整已随同日期「品牌知识库实体与数据访问层落地」条目交付：`geo_brand.logo_oss_id`、素材 `file_size_bytes`、`oss_id` 已随 migration `geo_generate_0001` 落地；接口与页面仍不在第一版交付范围。

### 验证方式

- 核对需求规格与数据库设计中不再存在 `storage_key`。
- 核对 `geo_brand.logo_oss_id`、素材 `file_size_bytes`、后台解析重试状态及任务输入哈希规则前后一致。
- 检查文档内部引用、敏感信息、`git diff --check` 与最终 diff。

## 2026-08-04 品牌知识库资产范围同步到需求规格

### 变更摘要

同步更新《目标品牌素材与知识库管理需求规格说明书_V1.0》，与数据库设计说明书对齐：

- 范围纳入图片库、链接库、竞品信息管理，不再将三者标为“不在本规格范围”。
- 新增业务规则 3.7 / 3.8，以及第 9–11 章功能需求。
- 数据模型补充 `competitor_info`、`image_group`、`image`、`link`，明确竞品不用 JSON 快照、图片用 `file_name`、分组仅 `project_id`。
- 验收、明确不做、实施顺序与交付判定同步覆盖上述资产。

此前数据库设计说明书已完成对应表结构调整。

### 影响范围

- `docs/geo-generate/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`
- `docs/geo-generate/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 实现尚未开始；品牌形象、竞品智能生成、链接向量化仍不在第一版交付硬范围。

### 验证方式

- 核对 SPEC 第 2.4 节页面模块映射与第 9–11、13.5–13.8、19.7–19.8 节。
- 核对设计书八张新增表与 SPEC 核心对象物理表映射一致。
- `git diff --check` 通过。

## 2026-08-04 品牌知识库资产表设计调整

### 变更摘要

更新《目标品牌素材与知识库管理数据库设计说明书_V1.0》：

- `geo_competitor_kb` 取消 `kb_content` JSON 快照，改为 `aliases` / `description` / `url` 普通列，并保留 `vector_content` / `content_hash`。
- 新增 `geo_kb_image_group`（仅 `project_id`）、`geo_kb_image`（`file_name`，目标品牌 `group_id` 必填、竞品可空）、`geo_kb_link`（含 `brand_id`）。

### 影响范围

- 文档：`docs/geo-generate/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`

### 验证方式

- 核对设计书表清单为八张新增表。
- 核对 ER 图、6.5–6.8 节字段与约束、7.6/7.7 一致性规则、迁移顺序与验收清单。
