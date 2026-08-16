# geo_generate 领域优先分包治理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条执行。步骤用 `- [ ]` 复选框跟踪。

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 将 `geo_generate` 从"按层分包"重构为"领域优先分包"：9 个领域包按域归位 `api/service/repo/models/schemas`，共享基础设施下沉 `core/`，顶层 `api/` / `services/` / `repositories/` / `schemas/` / `agents/` 五层退役，改由 `router.py` 聚合。全程零对外行为变更。本轮不宣称已完成领域隔离。

**Architecture:** 纯结构重构。阶段 A 结构平移（`git mv` 保历史 + models/schemas 拆分 + import 改写）；阶段 B 测试同步（import 与字符串 mock patch 路径）+ 重写守护测试；阶段 C 文档同步；阶段 D 收尾验证。不新增业务逻辑，不建 Alembic migration。

**Tech Stack:** Python 3.14、pytest、`backend/.venv`。

**前置：** 骨架逐任务化（`2026-08-13-骨架分析逐任务化与同步初始化`）已合入或单独提交；本主题在干净工作树上执行。映射含该主题新增文件，禁止与未提交骨架 diff 并行。

## Global Constraints

- 所有后端命令必须使用 `backend/.venv/bin/python`（禁止系统 Python）。
- 纯重构：不新增/修改任何业务行为、API 响应、DB 结构。`models.py` / `schemas/*.py` 拆分时 class 定义逐字复制，不修改字段/约束/默认值。
- 不保留旧模块路径的转发 shim；调用方一次性改为新路径；`__init__.py` 仅保留模块 docstring，不做 re-export。
- 平移文件全程 `git mv` 保历史。**拆分产生的各域 `models.py` / 切开的 `schemas.py` 是新文件，允许 `git add`**；禁止把无关文件加进来。
- pytest `--timeout=60` 是**单用例**上限。全量 `geo_generate` 套件墙钟不按 60s 截断，等到套件结束（可按 10 分钟级等待）。
- 未获用户明确要求时不 `git commit` / 不创建分支。
- 遇到任何逻辑性失败（非路径问题）立即停下报告，不掩盖、不绕过测试。

## File Structure

结构平移按 [`SPEC.md`](./SPEC.md) §4 的映射表执行（约 61 项，含 `api/article_generation.py → articles/api_generation.py`），本节只列"非平移"事项与顺序要求：

| 阶段 | 关键动作 |
| --- | --- |
| A | 建目录骨架 → 按 §4 映射 `git mv` 全部文件 → 拆 `models.py` / `schemas/*.py` → 改包内交叉 import → 改外部 import（router/worker/scripts/alembic）→ 删空壳目录 |
| B | 改 `tests/**` import 与字符串 mock patch 路径 → 重写 `test_layering_boundaries.py` |
| C | `FEATURE_CHANGES.md`、两份 API 文档头部、`AGENTS.md` |
| D | 全量回归 + `rg` 残留扫描 + alembic heads + codegraph sync + diff 检查 |

残留扫描（Task 1/2/3/6 共用）：

```
rg -n "geo_generate\.(api|services|repositories|schemas|agents|models|task_types|article_types|knowledge_template)(\.|$)" backend/
```

文档与历史 PLAN/SPEC 允许命中。

---

### Task 1：结构平移（git mv + models/schemas 拆分）

**Files:**
- Move: `backend/app/geo_generate/{api,services,repositories,schemas,agents}/**` → §4 目标路径（全部 `git mv`）。**必含** `api/article_generation.py` → `articles/api_generation.py`（第 13 条子路由，不可漏）。
- Split: `models.py` → 8 个有表域 `models.py`（映射见 SPEC §4.1）；profile 无 `models.py`
- Split: `schemas/common.py`（见 SPEC §4.1.1：`MaterialStatus`→materials、`KbTaskType/KbTaskStatus`+`TASK_TYPES` 断言→tasks、`ErrorSummaryApi`+`project_error_summary_message`→`core/schemas.py`）、`schemas/articles.py`（`Article*`→articles、`Optimization*`→optimization、`SkeletonAnalysisRunResponse`→skeleton）
- Delete（平移后空壳）: `geo_generate/{api,services,repositories,schemas,agents}/` 目录及 `__init__.py`

- [ ] **Step 1**：创建目标目录骨架（`core/` + 9 个领域包 + `articles/generation/` + `skeleton/agents/`），`touch` 各包 `__init__.py`（仅 docstring）。
- [ ] **Step 2**：按 SPEC §4 映射逐个 `git mv`（api 15 含 `article_generation.py` / `__init__.py` / `deps.py`；services 顶层 21 + 3 子包 15 个内容文件；repositories 13；schemas 8；agents 6；顶层 3：`task_types.py`→tasks、`article_types.py`→skeleton、`knowledge_template.py`→knowledge）。`models.py` 与 `schemas/*.py` 先 `git mv` 到任一域再拆分（或直接 `git mv` 到 `core/` 临时位拆分后删除，保证 diff 可追踪）。**核销：** `api/` 目录在 mv 完后不得再剩 `article_generation.py`。
- [ ] **Step 3**：拆 `models.py`：8 个有表域各一份，class 定义与 `__table_args__` 逐字复制；每域头部保留 `BaseModel` / `JSON_VALUE` import。原 `geo_generate/models.py` 删除。拆出的新文件 `git add`。
- [ ] **Step 4**：拆 `schemas/common.py` 与 `schemas/articles.py`（见 SPEC §4.1.1）。`core/schemas.py` **只**承接 `ErrorSummaryApi` + `project_error_summary_message`，**禁止**带入 `TASK_TYPES` / `KbTaskType`。`tasks/schemas.py` 保留 `from app.geo_generate.tasks.task_types import TASK_TYPES` 与枚举对齐断言。`schemas/articles.py` 对 `ErrorSummaryApi` 的引用改为 `core.schemas`。
- [ ] **Step 5**：包内交叉 import 全量改写。先扫旧五层路径，再扫旧顶层模块：
  ```
  rg -n "geo_generate\.(api|services|repositories|schemas|agents|models|task_types|article_types|knowledge_template)(\.|$)" backend/app/geo_generate
  ```
  按 §4 映射逐个改。重点：
  - 经包命名空间导入（`from app.geo_generate.services import articles as article_service`）→ 深路径（`from app.geo_generate.articles.service import ... as article_service`）。
  - `repositories/skeleton.py:21` 的 `error_summary` → `core.error_summary`（解环）。
  - `repositories/skeleton.py:388` 函数内 `repositories.skeleton_tasks` → `skeleton.repo_tasks`。
  - `agents/skeleton_agent.py` 的 `services.prompts` → `skeleton.prompts`；`agents/` 随包移到 `skeleton/agents/` 后同步改包内引用。
  - `services/skeleton/*` 内对 `article_types` / `prompts` → `skeleton.article_types` / `skeleton.prompts`；`services/knowledge.py` 对 `knowledge_template` / `task_types` → `knowledge.template` / `tasks.task_types`。
  - `optimization/api_issues.py` 改为 `from app.geo_generate.articles.service import ...`（API 豁免，**不要**把 `get_workbench_issues` 搬进 optimization）。
  - `router.py`（原 `api/__init__.py`）继续 include **13** 个子 router，含 `articles.api_generation`。
- [ ] **Step 6**：列出外部 import 清单（本步可先改 `alembic/env.py`，其余在 Task 2 改）：
  - `backend/app/api/router.py:8` → `from app.geo_generate.router import router as geo_generate_router`
  - `backend/app/worker/actors/article_generation.py:13` → `geo_generate.articles.generation.service`
  - `backend/app/worker/actors/optimization_analysis.py:16` → `geo_generate.optimization.service`
  - `backend/app/worker/actors/skeleton_analysis.py:16-25` → `geo_generate.skeleton.{classification_execution,combo_execution,dispatch,pipeline,preparation,reconciliation}`
  - 4 个 scripts → 对应新路径（域 repo、`core.scope` / `core.llm` / `core.error_summary`）
  - `backend/alembic/env.py:11` `import app.geo_generate.models` → **8 行**（materials / knowledge / tasks / competitors / assets / optimization / articles / skeleton 的 `models`）。不要写 `import app.alembic.env`。
- [ ] **Step 7**：删除空壳目录 `api/` / `services/` / `repositories/` / `schemas/` / `agents/`（含 `__init__.py`）。若 `api/` 非空，先停下来查是否漏了 `article_generation.py`。
- [ ] **Step 8**：验证：残留扫描对 `backend/app` 0 命中；`backend/.venv/bin/python -c "import app.geo_generate.router"` 无 ImportError；OpenAPI 仍含 `/article-config-candidates` 与 `/generate-articles` 对应路由模块可 import。

**风险：** 包内深路径引用数量最多（约 60+ 处），Step 5 必须按 `rg` 清单逐条核销，禁止用全局 sed 盲替（`_prompt` / `_service` 别名可能撞名）。

---

### Task 2：外部引用与脚本同步

**Files:**
- `backend/app/api/router.py`
- `backend/app/worker/actors/article_generation.py` / `optimization_analysis.py` / `skeleton_analysis.py`
- `backend/scripts/run_optimization_analysis_one_prompt.py` / `run_optimization_analysis_project.py` / `run_skeleton_analysis_project.py` / `evaluate_optimization_reason.py`
- `backend/alembic/env.py`（若 Task 1 Step 6 已改则本步核销）

- [ ] **Step 1**：按 Task 1 Step 6 清单改写尚未改动的外部 import（router / worker / scripts / alembic）。不要重复改已经改过的文件。
- [ ] **Step 2**：残留扫描对 `backend/app backend/scripts backend/alembic` 0 命中。
- [ ] **Step 3**：`backend/.venv/bin/python -c "import app.worker.actors.skeleton_analysis; import app.worker.actors.optimization_analysis; import app.worker.actors.article_generation"` 冒烟。若存在 `backend/tests/worker`，再跑 `backend/.venv/bin/python -m pytest backend/tests/worker -q --timeout=60`。

---

### Task 3：测试 import 与字符串 mock patch 同步

**Files:**
- `backend/tests/conftest.py`（:75 改为 8 个域 `models` import、:218-219 `core.deps` / `core.kb_client`）
- `backend/tests/geo_generate/conftest.py`（`core.deps`、`knowledge.markdown`、`core.kb_client`、`tasks.repo`、`knowledge.template`、各域 models）
- `backend/tests/geo_generate/test_models.py`（`import app.geo_generate.models` 改为 import 8 域 models；`schemas.common.MaterialStatus` → `materials.schemas`）
- `backend/tests/geo_monitoring/reports/test_oss_client.py`（:460/:481 `core.deps`）
- `backend/tests/geo_monitoring/test_work_citation_domain_boundary.py`（`from app.geo_generate import models` 改具体域；否定断言从旧 `api/` `services/` `schemas/` 路径改为扫领域包，避免目录删除后断言变弱）
- `backend/tests/geo_generate/**` 全部测试文件（当前约 81 个 py，含 `skeleton/` 子目录）

- [ ] **Step 1**：替换 import。扫描：
  ```
  rg -n "geo_generate\.(api|services|repositories|schemas|agents|models|task_types|article_types|knowledge_template)(\.|$)" backend/tests
  ```
  按 §4 映射改路径；经包命名空间导入改深路径。
- [ ] **Step 2**：**字符串形式 mock patch 路径**逐个核销（`rg -n '"app\.geo_generate\.' backend/tests` 全量清单），已知易漏点：
  - `test_material_parse_api.py:433/478`（`"app.geo_generate.services.materials.default_parse_material_content"` → `articles` 不对，是 `materials.service`）
  - `test_optimization_reason_prompt.py:403/419/437`
  - `test_optimization_analysis_actors.py:93/141`
  - `skeleton/test_skeleton_manual_trigger_api.py:126-230`（约 7 处，含 `generation_dispatch` → `core.generation_broker`）
  - 其余 `services.optimization.*` / `services.skeleton.*` patch 路径（按 rg 清单逐条）。
- [ ] **Step 3**：conftest 两处 + `test_models.py` + geo_monitoring 两个测试文件（见 Files）改路径。
- [ ] **Step 4**：残留扫描对 `backend/tests` 0 命中（`test_layering_boundaries.py` 重写前若仍含旧路径作断言，Task 4 覆盖；不得把旧路径留在正向 import 里）。
- [ ] **Step 5**：`backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60`（单用例 60s；套件等到结束）。若 Task 4 未完成，允许守护测试失败，其余须绿。

---

### Task 4：重写分层守护测试

**Files:**
- Rewrite: `backend/tests/geo_generate/test_layering_boundaries.py`

- [ ] **Step 1**：删除旧断言（`test_services_subpackages_exist`、`test_skeleton_agent_prompt_single_source` 的 `services/prompts.py` 路径等），替换为：
  - 顶层 `api/` / `services/` / `repositories/` / `schemas/` / `agents/` 不存在；`router.py` 存在；`articles/api_generation.py` 存在。
  - 每域存在编排入口：profile / 其余域有 `api.py`（assets 为三个 `api_*.py`）；`service.py`（**skeleton 除外，改为断言 `pipeline.py`**）；`models.py`（**profile 除外**）；tasks 另有 `executor.py`。
  - `core/` 含 `deps.py` / `llm.py` / `kb_client.py` / `error_summary.py` / `scope.py` / `schemas.py`；`core/schemas.py` 不得 import 任何领域包。
  - **repo 不得反向依赖业务 service**：各域 `repo*.py` 不得 import `*.service` / `tasks.executor` / `skeleton.pipeline`（`core.error_summary` 允许）。
  - **schemas 不得依赖服务层**：各域 `schemas.py` 与 `core/schemas.py`。
  - **service→service 白名单**（SPEC §4.2.1）：扫描范围排除 `api*.py` / `repo*.py` / `models.py` / `schemas.py` / `agents/`；仅允许 `articles→optimization`、`articles→knowledge`、`competitors→tasks.executor`、`materials→tasks.executor`。
  - **API 豁免仅一条**（SPEC §4.2.3）：`api*.py` 中 import 外域 service 入口的，只允许 `optimization/api_issues.py → articles.service`。
  - **跨域 repo/model**：不作为失败条件（可选：清单注释对照 SPEC §4.2.2）。
- [ ] **Step 2**：守护测试全绿；人工还原任一断言（如临时把某域 `service.py` 改名，或给 `optimization/service.py` 加一行 `articles.service` import）能转红后还原（一次即可，不保留脚本）。
- [ ] **Step 3**：全量 `backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60` 全绿（套件等到结束）。

---

### Task 5：文档同步

**Files:**
- `docs/geo-generate/FEATURE_CHANGES.md`（追加条目）
- `docs/geo-generate/API接口文档.md`（仅头部路径表述）
- `docs/geo-generate/生成文章工作台/API接口文档.md`（头部旧 api/schemas/services 路径）
- `AGENTS.md`（新 API 注册路径）

- [ ] **Step 1**：`FEATURE_CHANGES.md` 追加"内部重构说明"：摘要（按层→领域优先，9 域 + core，按域归位而非隔离完成）、影响范围（代码路径/import 全部更新，API 契约与行为不变）、验证方式（geo_generate 全量测试 + 守护测试 + 扩大后的 rg 残留为 0）。
- [ ] **Step 2**：总 API 文档头部改为依据 `backend/app/geo_generate/` 各领域包 api/schemas 与 `router.py` 整理。工作台 API 文档头部同步（双份维护）。
- [ ] **Step 3**：`AGENTS.md` 中「GEO 生成与分析侧新增 API 在 `backend/app/geo_generate/api/__init__.py` 注册」改为 `backend/app/geo_generate/router.py`。
- [ ] **Step 4**：局部目录检查：目录命名 `2026-08-13-领域优先分包治理`、`SPEC.md`/`PLAN.md` 齐全、`FEATURE_CHANGES.md` 已同步、SPEC §4 映射表与当前真实文件一一核对（含 `articles/api_generation.py`）。
- [ ] **Step 5**：不修改历史 PLAN/SPEC 的路径引用；本任务不跑 pytest。

---

### Task 6：收尾 — 全量回归与结构验证

- [ ] **Step 1**：全量回归（单用例 `--timeout=60`，套件等到结束）：
  ```
  backend/.venv/bin/python -m pytest backend/tests/geo_generate backend/tests/worker backend/tests/scheduler -q --timeout=60
  backend/.venv/bin/python -m pytest backend/tests/geo_monitoring/reports/test_oss_client.py backend/tests/geo_monitoring/test_work_citation_domain_boundary.py -q --timeout=60
  ```
  （worker/scheduler 测试目录若不存在则跳过并注明。）
- [ ] **Step 2**：残留扫描对 `backend/` 0 命中（正则见文首）。`find backend/app/geo_generate -maxdepth 1 -type d` 只含 9 个领域包 + `core/`（+ `__pycache__`）。确认 `articles/api_generation.py` 与 `skeleton/pipeline.py` 存在、skeleton 无 `service.py`。
- [ ] **Step 3**：`backend/.venv/bin/alembic -c backend/alembic.ini heads` 与重构前一致。用
  ```
  backend/.venv/bin/python -c "from app.models import Base; import app.geo_generate.materials.models, app.geo_generate.knowledge.models, app.geo_generate.tasks.models, app.geo_generate.competitors.models, app.geo_generate.assets.models, app.geo_generate.optimization.models, app.geo_generate.articles.models, app.geo_generate.skeleton.models; print(sorted(t for t in Base.metadata.tables if t.startswith('geo_')))"
  ```
  确认表注册完整。不要 `import app.alembic.env`。
- [ ] **Step 4**：`git status` / `git diff` 复核：无无关改动、无敏感信息、无乱码；`git diff --check` 通过；`git mv` 文件可用 `git log --follow` 追踪；拆分新文件允许出现在 `git add` 中。
- [ ] **Step 5**：`codegraph sync` → `codegraph status`；索引失败单独报告，不推翻已通过测试。
- [ ] **Step 6**：向用户汇报：结构平移完成、13 子路由仍在、测试全绿、文档已同步、无残留旧路径。

---

## 验收对照

| SPEC §5 | 落实任务 |
| --- | --- |
| 1. 扩大后的 import 残留 0 | Task 1/2/3 + Task 6 Step 2 |
| 2. 领域优先结构成立（含 api_generation / skeleton pipeline） | Task 1 + Task 4 守护断言 |
| 3. 守护测试全绿且可转红（service 白名单 + API 豁免） | Task 4 Step 2 |
| 4. geo_generate + 相关 geo_monitoring 测试通过 | Task 6 Step 1 |
| 5. alembic heads 一致、8 域 models 表注册完整 | Task 6 Step 3 |
| 6. 路由前缀 / 13 子路由 / 鉴权不变 | Task 1 Step 5–8 + Task 2 |
| 7. diff 干净、无敏感信息 | Task 6 Step 4 |
