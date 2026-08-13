# geo_generate 领域优先分包治理 · 规格说明书

## 1. 背景与目标

上一轮 `2026-08-11-分层分包治理` 已把 `article_generation` / `optimization` / `skeleton` 三组文件收敛为 `services/` 子包，并拆分了 Prompt 归属。但 `geo_generate` 整体仍采用"按层分包"（`api/`、`services/`、`repositories/`、`schemas/` 四层平行），继续演进暴露三类结构问题：

1. **services 层顶楼平铺未收敛**：与已子包化的三组同体量的文件仍以扁平命名散落 `services/` 根目录——`knowledge.py`（864 行）、`competitors.py`（776 行）、`articles.py`（660 行）、`vectorize.py`（513 行）、`materials.py`（392 行）等，子包化标准不统一。
2. **基础设施混在业务 service 中**：`llm.py`（LLM 客户端）、`knowledge_base.py`（HTTP 知识库客户端）、`parsers.py`（文件解析器）、`oss_confirmation.py`、`generation_dispatch.py` 等是外部端口/横切能力，与 CRUD/编排用例平级堆放，业务 service 与基础设施没有边界。
3. **跨领域调用需横穿四层目录**：例如 `services/articles.py` 依赖 `services/optimization/analysis.py`、`services/article_generation/context.py` 依赖 `services/knowledge.py`，按层组织下领域边界只能靠约定维护，不反映在物理结构上。

**目标：** 将 `geo_generate` 从"按层分包"重构为"领域优先分包"（feature-first）：顶层按领域包组织，跨域共享基础设施下沉 `core/`，**按域归位文件**，使物理目录与领域包对齐。本轮只做物理归位，**不宣称已完成领域隔离**（跨域 repo/model 访问与个别 API 组合仍保留现状）。**纯结构平移，零对外行为变更**：不移动任何业务逻辑，只改文件位置与 import 路径。

## 2. 范围

### 2.0 前置条件

- 必须在 **骨架逐任务化与同步初始化**（`2026-08-13-骨架分析逐任务化与同步初始化`）合入（或至少单独提交）之后、**干净工作树**上执行。本 SPEC 的 §4 映射包含该主题新增文件（`skeleton/{classification_execution,combo_execution,dispatch,preparation,reconciliation}.py`、`repositories/skeleton_tasks.py`、`agents/chromium_process_runtime.py` 等）；与未提交骨架 diff 并行开工会无法 bisect。

### 2.1 包含

- 按第 4 节目标结构完成全部文件平移（`git mv` 保留历史），覆盖：`api/` 15 个文件（含 `article_generation.py` 与 `__init__.py` / `deps.py`）、`services/` 顶层 21 个 + 3 个子包 15 个内容文件（不含 `__init__.py`）、`repositories/` 13 个文件、`schemas/` 8 个文件、`agents/` 6 个文件、顶层 `models.py` / `task_types.py` / `article_types.py` / `knowledge_template.py`。
- `models.py` 单文件（15 张表）**拆分到各领域** `models.py`。依据：已核实 `models.py` 全文件无 `ForeignKey`、无 `relationship`（第 12-14 行明确"所有业务关联均由应用层维护"），公共依赖仅 `app.models.base.BaseModel` 与 `app.geo_monitoring.models.JSON_VALUE`，按域拆分不产生跨表 import 环。
- `schemas/articles.py`（混入 `Article*` / `Optimization*` / `SkeletonAnalysisRunResponse` 三域 schema）与 `schemas/common.py`（混入 `MaterialStatus` / `KbTaskType` / `KbTaskStatus` / `ErrorSummaryApi`）按域拆分。
- 共享基础设施下沉 `core/`：`deps`（原 `api/deps.py`）、`llm`、`kb_client`、`parsers`、`oss_confirmation`、`error_summary`、`scope`、`hashing`（原 `task_inputs`）、`generation_broker`（原 `generation_dispatch`）、`schemas`（原 `common.py` 的 `ErrorSummaryApi` + `project_error_summary_message`）。
- 同步改写全部受影响 import 路径：`geo_generate` 包内交叉引用、`app/api/router.py`、`worker/actors/` 3 个文件、`scripts/` 4 个文件、`alembic/env.py`、`tests/`（`backend/tests/geo_generate` 当前约 81 个 py，含 import 语句与**字符串形式 mock patch 路径**）。
- 重写 `backend/tests/geo_generate/test_layering_boundaries.py` 分层守护测试，改为守护领域优先结构。
- 文档同步：`docs/geo-generate/FEATURE_CHANGES.md` 追加内部重构说明条目；`docs/geo-generate/API接口文档.md` 与 `docs/geo-generate/生成文章工作台/API接口文档.md` 头部路径表述随结构更新；`AGENTS.md` 中「新 API 在 `geo_generate/api/__init__.py` 注册」改为 `geo_generate/router.py`。

### 2.2 不包含

- **不移动任何业务逻辑**：函数、类、常量、SQL 均逐字平移，不做能力变更；仅因拆分 `models.py` / `schemas/*.py` 而切分 class 定义（逐字复制）。
- **不做单文件内部函数级重构**：`optimization/service.py`（现 1710 行）、`skeleton/pipeline.py`（现 1319 行）等"上帝文件"的职责级再拆分（编排/校验/持久化/prompt）不在本次范围，留作后续独立主题。
- **不重排 `backend/tests/geo_generate` 目录**：测试只改 import 与 mock patch 路径，文件位置与测试逻辑不变。
- **不改历史文档**：历史 PLAN/SPEC 中的代码路径引用（约 400 行）是历史记录，不更新。
- 任何 API 契约、路由前缀、Pydantic schema 字段、数据库结构、Alembic migration、Worker/Scheduler 业务行为变更。
- `geo_monitoring` 的同类重构（其按层组织是既有约定，本次不波及）；前端不涉及。
- 不设任何旧路径的 `__init__.py` 转发 shim（沿用上一轮 SPEC 第 82 行确立的"显式全路径 import、无转发门面"政策）。
- 不把 `get_workbench_issues` 从 `articles.service` 搬到 `optimization.service`（见 §4.2.3）。

## 3. 决策

| 决策点 | 结论 |
| --- | --- |
| 分包方向 | 领域优先（feature-first）：顶层按领域包组织；约定文件名为 `api.py / service.py / repo.py / models.py / schemas.py`（用户拍板）。例外见 §4 命名例外 |
| `models.py` 处置 | 拆分到各领域 `models.py`（用户拍板）。无 ForeignKey/relationship，拆模型无环；`alembic/env.py` 改为 import **8** 个有表域的 `models` 模块（profile 无表） |
| 领域包内文件命名 | 统一命名 `api.py / service.py / repo.py / models.py / schemas.py`（用户拍板）；多 repo 域用 `repo_<聚合>.py`；多 api 域用 `api_<资源>.py`。例外：skeleton 编排入口保留 `pipeline.py`（不改名为 `service.py`）；tasks 另有 `executor.py`；articles 另有 `api_generation.py` |
| 测试组织 | `backend/tests/geo_generate` 目录结构不变，仅改 import 路径与字符串 mock patch 路径（用户拍板） |
| 共享基础设施归属 | 下沉 `core/`：被 ≥2 个域消费的工具/客户端/注入依赖全部移入 `core/`。包名是 `app.geo_generate.core`，禁止写成 `app.core` 短路径 |
| `error_summary` 反向依赖 | `repositories/skeleton.py:21 → services/error_summary` 是唯一 repo→service 反向依赖，`error_summary` 移入 `core/` 后自然解环 |
| 域间白名单粒度 | **只约束「域业务模块 → 另一域 service 入口」**；跨域 repo/model 访问另列、本轮不拦（用户拍板） |
| `optimization/api_issues.py → articles.service` | **API 层豁免**：本轮不搬家、不因此承认 service 双向（用户拍板，见 §4.2.3） |
| 兼容策略 | 不保留任何旧路径转发 shim；全部调用方直接改新路径，一次性收口（沿用上一轮既定政策） |
| 回归防护 | 重写 `test_layering_boundaries.py`：断言领域优先结构、repo 不反向依赖业务 service、service→service 白名单、API 豁免仅此一条 |
| 验证方式 | 纯结构平移、行为零变更：以现有全量回归测试保持全绿 + import 残留扫描为验收，不新增业务测试 |

## 4. 目标结构

```
backend/app/geo_generate/
├── __init__.py
├── router.py                  # ← api/__init__.py（13 子 router 聚合 + /geo-generate 前缀 + 鉴权）
├── core/                      # 跨域共享基础设施（≠ app.core）
│   ├── deps.py                # ← api/deps.py（OSS/LLM/KB 懒注入工厂）
│   ├── llm.py                 # ← services/llm.py
│   ├── kb_client.py           # ← services/knowledge_base.py
│   ├── parsers.py             # ← services/parsers.py
│   ├── oss_confirmation.py    # ← services/oss_confirmation.py
│   ├── error_summary.py       # ← services/error_summary.py
│   ├── scope.py               # ← services/scope.py
│   ├── hashing.py             # ← services/task_inputs.py
│   ├── generation_broker.py   # ← services/generation_dispatch.py
│   └── schemas.py             # ← schemas/common.py 的 ErrorSummaryApi + project_error_summary_message
├── knowledge/                 # 知识项 / 知识版本 / AI 归纳
│   ├── api.py                 # ← api/knowledge.py
│   ├── service.py             # ← services/knowledge.py
│   ├── prompts.py             # ← services/knowledge_prompt.py
│   ├── markdown.py            # ← services/knowledge_md.py
│   ├── template.py            # ← knowledge_template.py
│   ├── repo_items.py          # ← repositories/kb_items.py
│   ├── repo_revisions.py      # ← repositories/kb_revisions.py
│   ├── models.py              # ← models.py 的 BrandKbItem / BrandKbRevision
│   └── schemas.py             # ← schemas/knowledge.py
├── materials/                 # 素材生命周期
│   ├── api.py                 # ← api/materials.py
│   ├── service.py             # ← services/materials.py
│   ├── repo.py                # ← repositories/materials.py
│   ├── models.py              # ← models.py 的 BrandMaterial
│   └── schemas.py             # ← schemas/materials.py + common.MaterialStatus
├── assets/                    # 图片 / 图片分组 / 链接
│   ├── api_images.py          # ← api/images.py
│   ├── api_image_groups.py    # ← api/image_groups.py
│   ├── api_links.py           # ← api/links.py
│   ├── service.py             # ← services/assets.py
│   ├── repo_images.py         # ← repositories/images.py
│   ├── repo_groups.py         # ← repositories/image_groups.py
│   ├── repo_links.py          # ← repositories/links.py
│   ├── models.py              # ← models.py 的 KbImage / KbImageGroup / KbLink
│   └── schemas.py             # ← schemas/assets.py
├── competitors/               # 竞品库
│   ├── api.py                 # ← api/competitors.py
│   ├── service.py             # ← services/competitors.py
│   ├── prompts.py             # ← services/competitor_prompt.py
│   ├── repo.py                # ← repositories/competitor_kb.py
│   ├── models.py              # ← models.py 的 CompetitorKb
│   └── schemas.py             # ← schemas/competitors.py
├── profile/                   # 品牌形象
│   ├── api.py                 # ← api/profile.py
│   ├── service.py             # ← services/profile.py
│   └── schemas.py             # ← schemas/profile.py（无专属表，Brand 来自 geo_monitoring）
├── tasks/                     # 统一处理任务（BrandKbTask）
│   ├── api.py                 # ← api/kb_tasks.py
│   ├── service.py             # ← services/kb_tasks.py
│   ├── executor.py            # ← services/vectorize.py（素材/竞品向量化任务执行器；tasks 域的 service 入口之一）
│   ├── task_types.py          # ← task_types.py
│   ├── repo.py                # ← repositories/kb_tasks.py
│   ├── models.py              # ← models.py 的 BrandKbTask
│   └── schemas.py             # ← schemas/tasks.py + common.KbTaskType / KbTaskStatus（含 TASK_TYPES 对齐断言）
├── optimization/              # 优化分析作业与问题
│   ├── api.py                 # ← api/optimization_analysis.py
│   ├── api_issues.py          # ← api/optimization_issues.py（API 豁免：调用 articles.service，见 §4.2.3）
│   ├── service.py             # ← services/optimization/analysis.py
│   ├── reason.py              # ← services/optimization/reason.py
│   ├── reason_evidence.py     # ← services/optimization/reason_evidence.py
│   ├── reason_prompt.py       # ← services/optimization/reason_prompt.py
│   ├── repo_analyses.py       # ← repositories/optimization_analyses.py
│   ├── repo_issues.py         # ← repositories/optimization_issues.py
│   ├── models.py              # ← models.py 的 OptimizationAnalysis / OptimizationIssue
│   └── schemas.py             # ← schemas/articles.py 的 Optimization*（Platform/IssueItem/Meta/IssuesResponse/RunResponse）
├── skeleton/                  # 信源骨架分析
│   ├── api.py                 # ← api/skeleton_analysis.py
│   ├── pipeline.py            # ← services/skeleton/pipeline.py（本域编排入口，不改名为 service.py）
│   ├── preparation.py         # ← services/skeleton/preparation.py
│   ├── dispatch.py            # ← services/skeleton/dispatch.py
│   ├── reconciliation.py      # ← services/skeleton/reconciliation.py
│   ├── citations.py           # ← services/skeleton/citations.py
│   ├── classification.py      # ← services/skeleton/classification.py
│   ├── classification_execution.py  # ← services/skeleton/classification_execution.py
│   ├── combo_execution.py     # ← services/skeleton/combo_execution.py
│   ├── prompts.py             # ← services/prompts.py（骨架 Agent Prompt 唯一事实源）
│   ├── article_types.py       # ← article_types.py
│   ├── repo_runs.py           # ← repositories/skeleton.py
│   ├── repo_tasks.py          # ← repositories/skeleton_tasks.py
│   ├── models.py              # ← models.py 的 Skeleton 4 张表
│   ├── schemas.py             # ← schemas/articles.py 的 SkeletonAnalysisRunResponse
│   └── agents/                # ← agents/ 整包（仅被 skeleton 域消费）
│       ├── skeleton_agent.py / fetch_tool.py / playwright_runtime.py /
│       ├── chromium_process_runtime.py / doh_resolver.py / fetch_security.py
├── articles/                  # 文章工作台
│   ├── api.py                 # ← api/articles.py
│   ├── api_generation.py      # ← api/article_generation.py（发布配置候选 + 批量生成，第 13 条子路由）
│   ├── service.py             # ← services/articles.py
│   ├── publication_candidates.py  # ← services/publication_candidates.py
│   ├── repo.py                # ← repositories/articles.py
│   ├── models.py              # ← models.py 的 GenerateArticle
│   ├── schemas.py             # ← schemas/articles.py 的 Article*（Status/ListItem/Detail/Create/...）
│   └── generation/            # ← services/article_generation/（service/context/prompt）
│       ├── service.py / context.py / prompt.py
```

### 4.1 `models.py` 拆分映射

| 模型类 | 目标文件 |
| --- | --- |
| `BrandMaterial` | `materials/models.py` |
| `BrandKbItem` / `BrandKbRevision` | `knowledge/models.py` |
| `BrandKbTask` | `tasks/models.py` |
| `CompetitorKb` | `competitors/models.py` |
| `KbImageGroup` / `KbImage` / `KbLink` | `assets/models.py` |
| `OptimizationAnalysis` / `OptimizationIssue` | `optimization/models.py` |
| `GenerateArticle` | `articles/models.py` |
| `SkeletonAnalysisRun` / `SkeletonUrlClassification` / `SkeletonArticleGuide` / `SkeletonTask` | `skeleton/models.py` |

各域 `models.py` 保留原有 class 定义、`__table_args__`、docstring 引用，逐字复制不修改；`profile` 域无专属表（`Brand` 来自 `geo_monitoring`）。`alembic/env.py` 与测试 `conftest` 须 **显式 import 上表 8 个模块**（不是 9 个）以保持表注册完整。

### 4.1.1 `schemas/common.py` 拆分归属

| 符号 | 目标 | 说明 |
| --- | --- | --- |
| `MaterialStatus` | `materials/schemas.py` | 随材料域 |
| `KbTaskType` / `KbTaskStatus` | `tasks/schemas.py` | **`TASK_TYPES` 对齐断言留在此处**，从 `tasks.task_types` 导入 |
| `ErrorSummaryApi` | `core/schemas.py` | 跨域 API 投影类型 |
| `project_error_summary_message` | `core/schemas.py` | 与 `ErrorSummaryApi` 同文件；`ErrorSummaryApi` 的 `BeforeValidator` 依赖它 |

禁止把 `TASK_TYPES` / `KbTaskType` 断言带进 `core/schemas.py`（否则 `core → tasks`，违反 §4.2.4）。

### 4.2 依赖方向规则

本轮**不按包级全量 import 做域隔离**。守卫分三层，避免把尚未收口的跨域 repo 访问写成假验收。

#### 4.2.1 域间 service → service 白名单（本轮约束）

**扫描范围：** 各域除 `api*.py`、`repo*.py`、`models.py`、`schemas.py`、`agents/` 之外的 `.py`（含 `service.py`、`executor.py`、`pipeline.py`、`generation/service.py`、`generation/context.py`、`publication_candidates.py`、`reason*.py` 等业务模块）。

**命中条件：** 上述文件 import 另一域的 **service 入口**——`<domain>.service`、`tasks.executor`、`skeleton.pipeline`、`articles.generation.service`。

**仅允许：**

| 边 | 现有调用 |
| --- | --- |
| `articles → optimization` | `articles/service.py` → `optimization.service.ensure_initial_optimization_analysis` |
| `articles → knowledge` | `articles/generation/context.py` → `knowledge.service.get_current_knowledge_markdown_readonly` |
| `competitors → tasks` | `competitors/service.py` → `tasks.executor.execute_competitor_vectorize` |
| `materials → tasks` | `materials/service.py` → `tasks.executor.execute_material_vectorize` / `clear_material_vector` |

其余 service→service 视为违规。**不**因此允许 `optimization.service → articles.service`。

#### 4.2.2 跨域 repo / model 访问（本轮不纳入白名单）

下列边在平移后仍然存在，守护测试可做清单断言（「这些边仍在」），**不得因它们存在而失败**。本轮不收口。`tasks.executor` 对其为读写，其余现有边以只读为主。

| 边 | 现有位置 |
| --- | --- |
| `articles → optimization`（repo/model） | `articles/service.py`、`publication_candidates.py` |
| `articles → assets`（images repo） | `articles/service.py` |
| `articles → skeleton`（repo） | `publication_candidates.py`、`generation/context.py` |
| `articles.generation → competitors / assets / materials / skeleton`（repo） | `generation/context.py` |
| `knowledge → tasks`（`BrandKbTask` / `kb_tasks` repo） | `knowledge/service.py` |
| `knowledge → materials`（repo） | `knowledge/service.py` |
| `competitors → assets`（images repo） | `competitors/service.py` |
| `competitors → tasks`（repo/model） | `competitors/service.py` |
| `tasks.executor → materials`（repo/model，读写） | `tasks/executor.py`（原 `vectorize.py`） |
| `tasks.executor → competitors`（repo/model，读写） | 同上 |

`tasks.executor ↔ materials/competitors` 在包级成环：service 白名单允许 `materials/competitors → tasks.executor`，repo 回指不拦。隔离留后续主题。

#### 4.2.3 API 组合豁免（仅一条）

`optimization/api_issues.py` 调用 `articles.service.get_workbench_issues` / `_derive_optimization_platforms`：待优化问题**路由**挂在 optimization 资源下，**实现**历史落在 articles 工作台服务。

- **本轮选择豁免**：允许且仅允许这一条 `api*.py → 另一域 service`。
- **不搬家**：把 `get_workbench_issues` 挪到 `optimization.service` 属于业务逻辑移动，违反 §2.2。
- **不承认 service 双向**：豁免只覆盖 `optimization/api_issues.py`，不授权 `optimization/service.py`（或 `reason*.py`）import `articles.service`。

守护测试：`api*.py` 中 import 外域 service 入口的，白名单只有 `optimization/api_issues.py → articles.service`。

#### 4.2.4 其余方向

- **repo 不得反向依赖业务 service**：`repositories/skeleton.py:21` 的 `build_error_summary` 因 `error_summary` 移入 `core/` 解环；守护测试断言各域 `repo*.py` 不得 import 任何领域 `service` / `executor` / `pipeline`（`core.error_summary` 允许）。
- **schemas 不得依赖服务层**（沿用上一轮守卫）；改扫各域 `schemas.py` 与 `core/schemas.py`。
- **各域可依赖 `core/`**；**`core/` 不得依赖任何领域包**。
- **任何域都不得依赖 `router.py`**（避免路由聚合模块被业务 import）。

### 4.3 import 改写规则

全仓绝对 import、无相对 import（已核实）；`from app.geo_generate.services import articles as article_service` 这类经包命名空间导入改为深路径（如 `from app.geo_generate.articles.service import ... as article_service`）。

`services/` / `repositories/` / `schemas/` / `agents/` / `api/` 目录整体删除后，下列旧顶层路径不得再出现在 `backend/` 代码与测试中：

- `geo_generate.api` / `geo_generate.services` / `geo_generate.repositories` / `geo_generate.schemas` / `geo_generate.agents`
- `geo_generate.models` / `geo_generate.task_types` / `geo_generate.article_types` / `geo_generate.knowledge_template`

（`geo_generate.articles.api` 等新路径不含 `geo_generate.api` 这一段，残留扫描不会误伤。）

拆分 `models.py` 产生的各域 `models.py` 是新文件，允许 `git add`（`git mv` 只能带走其中一个文件的历史）。

## 5. 验收

1. 残留扫描（`backend/` 代码与测试）**0 命中**，仅文档（含历史 PLAN/SPEC）允许旧路径：
   ```
   rg -n "geo_generate\.(api|services|repositories|schemas|agents|models|task_types|article_types|knowledge_template)(\.|$)" backend/
   ```
2. 领域优先结构成立：顶层存在 `router.py`；`core/` 与 9 个领域包齐全；顶层 `services/`、`repositories/`、`schemas/`、`agents/`、`api/` 目录不存在。每域存在 `api.py`（assets 为 `api_images.py` / `api_image_groups.py` / `api_links.py`；articles 另有 `api_generation.py`）。编排入口：多数域为 `service.py`；skeleton 为 `pipeline.py`（无 `service.py`）；tasks 另有 `executor.py`。`models.py`：profile 除外。
3. 重写后的 `test_layering_boundaries.py` 全绿：结构断言、repo→service 反向依赖断言、§4.2.1 service 白名单、§4.2.3 API 豁免仅一条、schemas 不依赖服务层、`core/` 不依赖领域包；且能对任一问题转红（人工验证一次）。跨域 repo/model 边不作为失败条件。
4. `backend/tests/geo_generate` 全量、`backend/tests/geo_monitoring/reports/test_oss_client.py`、`backend/tests/geo_monitoring/test_work_citation_domain_boundary.py` 全部通过，无 `ImportError` / `ModuleNotFoundError`。pytest `--timeout=60` 为**单用例**上限；全量套件墙钟不按 60s 截断。
5. `backend/.venv/bin/alembic -c backend/alembic.ini heads` 输出与重构前一致（表结构未动，无新迁移）；`alembic/env.py` 显式 import 8 个有表域 `models` 后，`Base.metadata` 含原 `geo_generate` 全部表（含骨架 4 张）。
6. 路由前缀 `/geo-generate`、**13** 个子路由（含 `article_generation`）、鉴权依赖均不变（`router.py` 逻辑平移自 `api/__init__.py`）。
7. `git status` / `git diff` 不含无关改动、无敏感信息、无乱码；`git diff --check` 通过；无孤立旧文件（除 `__pycache__`）。

## 6. 文档同步

- 本目录 `SPEC.md`（本文件）；确认后创建 `PLAN.md`。
- `docs/geo-generate/FEATURE_CHANGES.md`：追加一条"内部重构说明"条目（结构变更摘要、影响范围、验证方式）。
- `docs/geo-generate/API接口文档.md`：仅更新头部「依据 `backend/app/geo_generate/api/`、`schemas/` 整理」的路径表述；正文接口契约不变。
- `docs/geo-generate/生成文章工作台/API接口文档.md`：同步更新头部旧 `api/` / `schemas/` / `services/` 路径（与总文档双份维护约定）。
- `AGENTS.md`：GEO 生成侧新 API 注册路径由 `backend/app/geo_generate/api/__init__.py` 改为 `backend/app/geo_generate/router.py`。
- 历史 PLAN/SPEC 中的路径引用不更新（历史记录）；README、`.env.example`、Docker 无契约/配置变化，不修改。
