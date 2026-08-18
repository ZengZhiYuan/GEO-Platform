# geo_generate 结构归位治理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条执行。步骤用 `- [ ]` 复选框跟踪。

**契约真源:** [`SPEC.md`](./SPEC.md)（旧 → 新模块路径全量映射见 SPEC §4.1，残留扫描命令见 SPEC §4.3）

**Goal:** 修复 `geo_generate` 的 P0/P1 结构问题：骨架平铺文件并入 `services/skeleton/`、knowledge 族收进 `services/knowledge/`、`agents/` 改名 `clients/`、删除死目录 `geo_generate/skeleton/`。全程纯结构平移，零对外行为变更。

**Architecture:** 纯结构重构。Task 1 抓取栈改名（`agents/` → `clients/`）；Task 2 骨架归位（6 文件入 `services/skeleton/`、`skeleton_agent.py` 残留的 4 个 dataclass 成 `combo_types.py`、`skeleton_body_extract.py` 随唯一消费者入 `clients/`）；Task 3 knowledge 收包（5 文件）；Task 4 死目录清理与守护测试更新；Task 5 文档同步；Task 6 收尾回归。不新增业务逻辑，不建 Alembic migration，不动 `models.py` / `api/` / `repositories/` / `schemas/`。

**Tech Stack:** Python 3.14、pytest、`backend/.venv`。

## Global Constraints

- 所有后端命令必须使用 `backend/.venv/bin/python`（禁止系统 Python）。
- 纯重构：函数、类、常量逐字平移，不新增/修改任何业务行为、API 响应、DB 结构。
- 不保留旧模块路径的转发 shim；调用方一次性改为新路径；新包 `__init__.py` 仅保留模块 docstring，不做 re-export。
- 平移文件全程 `git mv` 保历史；新包 `__init__.py` 是唯一允许 `git add` 的新文件。
- import 改写按 SPEC §4.1 映射逐条核销，禁止全局 sed 盲替（`geo_monitoring.services.prompts` 等同名模块存在）。
- 模块 docstring 中引用自身/互引模块旧路径的文字（如 `skeleton_agent.py` docstring 里的 `services.skeleton_synthesize.synthesize_combo`）随平移一并改为新路径；注释同步不算业务逻辑变更，也属于残留扫描 0 命中的前提。
- pytest `--timeout=60` 是**单用例**上限；全量套件墙钟不按 60s 截断，等到套件结束（可按 10 分钟级等待）。
- 未获用户明确要求时不 `git commit` / 不创建分支。
- 遇到任何逻辑性失败（非路径问题）立即停下报告，不掩盖、不绕过测试。

## File Structure

18 个文件平移映射见 SPEC §4.1，本节只列顺序约束：

| 阶段 | 关键动作 |
| --- | --- |
| Task 1 | `git mv agents clients`（6 文件随目录走）→ 包内外 import 改写 → 3 处字符串 patch 核销 |
| Task 2 | 4 个 `skeleton_*` 平铺文件 + `services/prompts.py` 入 `services/skeleton/`；`clients/skeleton_agent.py` → `services/skeleton/combo_types.py`；`services/skeleton_body_extract.py` → `clients/body_extract.py` |
| Task 3 | 5 文件收进 `services/knowledge/`（`knowledge.py`→`service.py` / `knowledge_md.py`→`markdown.py` / `knowledge_prompt.py`→`prompts.py` / `knowledge_base.py`→`client.py` / 域根 `knowledge_template.py`→`template.py`） |
| Task 4 | 删死目录 `geo_generate/skeleton/`；更新 `test_layering_boundaries.py` 并新增反平铺断言 |
| Task 5 | `FEATURE_CHANGES.md` 追加内部重构条目 |
| Task 6 | 全量回归 + 残留扫描 + alembic heads + codegraph sync + diff 检查 |

依赖顺序：Task 1 必须先于 Task 2（`skeleton_agent.py` / `body_extract.py` 在 Task 1 随目录落到 `clients/`，Task 2 再做二次归位）；Task 2 / Task 3 互不依赖；Task 4 依赖 Task 1–3 全部完成。

---

### Task 1：`agents/` → `clients/` 整目录改名

**Files:**
- Move: `backend/app/geo_generate/agents/` → `backend/app/geo_generate/clients/`（6 个 `.py`，含 `skeleton_agent.py`，全部随目录 `git mv`）
- Modify（包内互引）: `clients/fetch_tool.py`（对 `fetch_security` / `playwright_runtime` / `chromium_process_runtime` / `doh_resolver` 的 import 改包名段；另有 1 行 `from app.geo_generate.services.skeleton_body_extract import extract_article_body` 属 services 段，本 Task 不动，Task 2 处理）、`clients/playwright_runtime.py`（对 `chromium_process_runtime` 的 import）
- Modify（包外消费者）: `backend/app/geo_generate/services/skeleton_context_budget.py`、`backend/app/geo_generate/services/skeleton_synthesize.py`、`backend/app/geo_generate/services/prompts.py`、`backend/app/geo_generate/services/skeleton/combo_execution.py`
- Test: `backend/tests/geo_generate/skeleton/test_fetch_ledger.py`、`test_tiered_fetch_tool.py`、`test_fetch_security.py`、`test_playwright_runtime.py`、`test_chromium_process_runtime.py`、`test_doh_resolver.py`、`test_skeleton_combo_execution.py`、`test_combo_execution.py`（8 个文件改 import；其中 3 处字符串 patch）

- [ ] **Step 1**：整目录改名
  ```bash
  git mv backend/app/geo_generate/agents backend/app/geo_generate/clients
  ```
  预期：`git status` 显示 6 个 rename（R）；目录下含 `fetch_tool.py / fetch_security.py / playwright_runtime.py / chromium_process_runtime.py / doh_resolver.py / skeleton_agent.py / __init__.py`。

- [ ] **Step 2**：包内互引改写。扫描：
  ```bash
  rg -n "app\.geo_generate\.agents" backend/app/geo_generate/clients/
  ```
  逐条把 `geo_generate.agents.X` 改为 `geo_generate.clients.X`（含 `fetch_tool.py` 内 `from app.geo_generate.services.skeleton_body_extract import extract_article_body`——此行本 Task 不动模块名段，`skeleton_body_extract` 归位在 Task 2 处理）。

- [ ] **Step 3**：包外消费者改写。扫描：
  ```bash
  rg -n "app\.geo_generate\.agents" backend/app/geo_generate/services/
  ```
  预期命中 4 个文件（`skeleton_context_budget.py` / `skeleton_synthesize.py` / `prompts.py` / `skeleton/combo_execution.py`），逐条改为 `geo_generate.clients.*`；对 `agents.skeleton_agent` 的引用本 Task 改为 `clients.skeleton_agent`（Task 2 再改 `skeleton.combo_types`）。

- [ ] **Step 4**：测试 import 与字符串 patch 改写。扫描：
  ```bash
  rg -n "geo_generate\.agents" backend/tests/
  ```
  8 个测试文件的 import 改为 `geo_generate.clients.*`；3 处字符串 patch（`test_chromium_process_runtime.py:36`、`:58`、`test_skeleton_combo_execution.py:731`）的 `"app.geo_generate.agents.chromium_process_runtime._build_runtime"` 改为 `"app.geo_generate.clients.chromium_process_runtime._build_runtime"`。

- [ ] **Step 5**：残留扫描对 `backend/` 0 命中：
  ```bash
  rg -n "app\.geo_generate\.agents\b" backend/
  ```
  （文档目录 `docs/` 不在此命令路径内；历史文档不更新。）

- [ ] **Step 6**：冒烟 + 专项测试：
  ```bash
  backend/.venv/bin/python -c "import app.geo_generate.clients.fetch_tool, app.geo_generate.clients.skeleton_agent"
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py backend/tests/geo_generate/skeleton/test_fetch_security.py backend/tests/geo_generate/skeleton/test_playwright_runtime.py backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py backend/tests/geo_generate/skeleton/test_doh_resolver.py backend/tests/geo_generate/skeleton/test_fetch_ledger.py -q --timeout=60
  ```
  预期：import 无错误；抓取栈测试全绿。

---

### Task 2：骨架平铺文件归位 `services/skeleton/`

**Files:**
- Move: `backend/app/geo_generate/services/skeleton_synthesize.py` → `backend/app/geo_generate/services/skeleton/synthesize.py`
- Move: `backend/app/geo_generate/services/skeleton_selection.py` → `backend/app/geo_generate/services/skeleton/selection.py`
- Move: `backend/app/geo_generate/services/skeleton_guide_schema.py` → `backend/app/geo_generate/services/skeleton/guide_schema.py`
- Move: `backend/app/geo_generate/services/skeleton_context_budget.py` → `backend/app/geo_generate/services/skeleton/context_budget.py`
- Move: `backend/app/geo_generate/services/prompts.py` → `backend/app/geo_generate/services/skeleton/prompts.py`
- Move: `backend/app/geo_generate/clients/skeleton_agent.py` → `backend/app/geo_generate/services/skeleton/combo_types.py`
- Move: `backend/app/geo_generate/services/skeleton_body_extract.py` → `backend/app/geo_generate/clients/body_extract.py`
- Modify: `backend/app/geo_generate/services/skeleton/combo_execution.py`（对 5 个旧平铺模块 + `clients.skeleton_agent` 的 import 改包内路径）；新入包文件自身互引（`synthesize.py` → `guide_schema` / `combo_types`；`context_budget.py` → `selection`；`prompts.py` → `combo_types`）；`clients/fetch_tool.py`（`skeleton_body_extract` → 包内 `clients.body_extract`）
- Test: `backend/tests/geo_generate/skeleton/` 下 `test_skeleton_synthesize.py` / `test_skeleton_selection.py` / `test_skeleton_guide_schema.py` / `test_skeleton_context_budget.py` / `test_combo_execution.py` / `test_skeleton_combo_execution.py` / `test_skeleton_agent.py` / `test_skeleton_body_extract.py` 等引用受影响模块的文件（以 rg 清单为准）

- [ ] **Step 1**：7 个 `git mv`（映射见上，逐个执行）。核销：`ls backend/app/geo_generate/services/ | grep -E "^skeleton_|^prompts.py"` 无输出；`ls backend/app/geo_generate/clients/skeleton_agent.py` 报不存在。

- [ ] **Step 2**：改 `skeleton/combo_execution.py`：对 `skeleton_context_budget` / `skeleton_guide_schema` / `skeleton_selection` / `skeleton_synthesize` / `services.prompts` / `clients.skeleton_agent` 的 import 全部改为包内路径（`from app.geo_generate.services.skeleton.context_budget import ...` 等，`clients.skeleton_agent` → `services.skeleton.combo_types`）。

- [ ] **Step 3**：改新入包文件的互引。扫描：
  ```bash
  rg -n "geo_generate\.services\.(skeleton_synthesize|skeleton_selection|skeleton_guide_schema|skeleton_context_budget|prompts)\b|geo_generate\.clients\.skeleton_agent|geo_generate\.services\.skeleton_body_extract" backend/app/geo_generate/
  ```
  逐条按 SPEC §4.1 核销：`synthesize.py` 内 `skeleton_guide_schema` → `skeleton.guide_schema`、`clients.skeleton_agent` → `skeleton.combo_types`；`context_budget.py` 内 `skeleton_selection` → `skeleton.selection`；`prompts.py` 内 `clients.skeleton_agent` → `skeleton.combo_types`；`clients/fetch_tool.py` 内 `services.skeleton_body_extract` → `clients.body_extract`。

- [ ] **Step 4**：包外残留消费者核销（如 `publication_candidates.py`、`article_generation/` 等对 `skeleton_guide_schema` / `combo_types` 符号的引用，以扫描清单为准）：
  ```bash
  rg -n "geo_generate\.services\.(skeleton_synthesize|skeleton_selection|skeleton_guide_schema|skeleton_context_budget|skeleton_body_extract|prompts)\b|geo_generate\.clients\.skeleton_agent" backend/app/
  ```
  预期 0 命中；凡命中逐条改新路径。

- [ ] **Step 5**：测试改写。扫描：
  ```bash
  rg -n "geo_generate\.services\.(skeleton_synthesize|skeleton_selection|skeleton_guide_schema|skeleton_context_budget|skeleton_body_extract|prompts)\b|geo_generate\.clients\.skeleton_agent" backend/tests/
  ```
  逐条核销（import 与字符串 patch 两种形态都查）。

- [ ] **Step 6**：冒烟 + 骨架专项全量：
  ```bash
  backend/.venv/bin/python -c "import app.geo_generate.services.skeleton.pipeline, app.geo_generate.clients.fetch_tool"
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton -q --timeout=60
  ```
  预期：import 无错误；`tests/geo_generate/skeleton` 全绿（`test_layering_boundaries.py` 中的旧路径断言若在本任务转红属预期，Task 4 修正，其余必须全绿）。

---

### Task 3：knowledge 族收包 `services/knowledge/`

**Files:**
- Create: `backend/app/geo_generate/services/knowledge/__init__.py`（仅 docstring：`"""品牌知识子包：service / markdown / prompts / client / template。"""`）
- Move: `services/knowledge.py` → `services/knowledge/service.py`
- Move: `services/knowledge_md.py` → `services/knowledge/markdown.py`
- Move: `services/knowledge_prompt.py` → `services/knowledge/prompts.py`
- Move: `services/knowledge_base.py` → `services/knowledge/client.py`
- Move: `geo_generate/knowledge_template.py` → `services/knowledge/template.py`
- Modify: `services/knowledge/service.py`（对 `knowledge_md` / `knowledge_prompt` / `knowledge_template` 改包内路径）、`services/knowledge/markdown.py`（对 `knowledge_template` 改包内路径）
- Modify（消费者）: `backend/app/geo_generate/api/knowledge.py`（:18 经包导入改深路径）、`api/deps.py`、`services/materials.py`、`services/vectorize.py`、`services/competitors.py`、`services/article_generation/{service,agent,context,knowledge_tool}.py`
- Test: `backend/tests/conftest.py`、`backend/tests/geo_generate/conftest.py`、`backend/tests/geo_generate/` 下引用受影响模块的测试（`test_knowledge_api.py` / `test_knowledge_base_client.py` / `test_knowledge_md.py` / `test_knowledge_ops_logging.py` / `test_material_api.py` / `test_competitor_api.py` / `test_vectorize.py` / `test_ai_summary_api.py` / `test_kb_task_api.py` / `test_article_generation_*.py` 等，以 rg 清单为准）

- [ ] **Step 1**：建包并 5 个 `git mv`（映射见上）。`__init__.py` 新建后 `git add`（本计划唯一允许新增的文件）。

- [ ] **Step 2**：包内互引改写：`service.py` 对 `knowledge_md` / `knowledge_prompt` / `knowledge_template` 的 import 改为 `services.knowledge.markdown` / `services.knowledge.prompts` / `services.knowledge.template`；`markdown.py` 对 `knowledge_template` 的 import 改为 `services.knowledge.template`。

- [ ] **Step 3**：消费者改写。**关键陷阱**——`api/knowledge.py:18` 的 `from app.geo_generate.services import knowledge as knowledge_service` 在变包后会拿到包对象，必须改为 `from app.geo_generate.services.knowledge import service as knowledge_service`；其余消费者按扫描清单逐条核销：
  ```bash
  rg -n "geo_generate\.services\.knowledge\b|geo_generate\.services\.(knowledge_md|knowledge_prompt|knowledge_base)\b|geo_generate\.knowledge_template\b|geo_generate\.services import knowledge" backend/app/
  ```
  `knowledge_base` 的消费者（`api/deps.py` / `services/vectorize.py` / `services/competitors.py` / `services/materials.py` / `article_generation/{service,agent,knowledge_tool}.py`）改为 `services.knowledge.client`。

- [ ] **Step 4**：测试与 conftest 改写：
  ```bash
  rg -n "geo_generate\.services\.knowledge\b|geo_generate\.services\.(knowledge_md|knowledge_prompt|knowledge_base)\b|geo_generate\.knowledge_template\b|geo_generate\.services import knowledge" backend/tests/
  ```
  逐条核销（含字符串 patch 形态；`tests/conftest.py` 与 `tests/geo_generate/conftest.py` 中对 `knowledge_base` / `knowledge` / `deps` 的引用一并核查）。

- [ ] **Step 5**：冒烟 + 知识族专项：
  ```bash
  backend/.venv/bin/python -c "import app.geo_generate.services.knowledge.service, app.geo_generate.services.knowledge.client"
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_knowledge_base_client.py backend/tests/geo_generate/test_knowledge_md.py backend/tests/geo_generate/test_knowledge_ops_logging.py backend/tests/geo_generate/test_kb_task_api.py -q --timeout=60
  ```
  预期：import 无错误；专项全绿。

---

### Task 4：死目录清理与守护测试更新

**Files:**
- Delete: `backend/app/geo_generate/skeleton/`（未跟踪残留目录，仅 `__pycache__`，本地删除即可）
- Modify: `backend/tests/geo_generate/test_layering_boundaries.py`

- [ ] **Step 1**：删除死目录：
  ```bash
  rm -rf backend/app/geo_generate/skeleton
  ```
  预期：`find backend/app/geo_generate/skeleton` 报不存在；`git status` 无变化（目录未被跟踪）。

- [ ] **Step 2**：更新 `test_layering_boundaries.py`：
  - `test_skeleton_agent_prompt_single_source`：`services/prompts.py` 路径断言改 `services/skeleton/prompts.py`；`(GEO_GENERATE_ROOT / "agents").glob("*.py")` 循环改扫 `clients/`，并新增 `assert not (GEO_GENERATE_ROOT / "agents").exists()`（`agents/` 不得复活）。
  - `test_prompts_god_module_removed`：读取路径 `services/prompts.py` 改 `services/skeleton/prompts.py`，断言内容不变（骨架 Prompt 段落保留、其余子域 Prompt 符号不存在）。
  - 新增 `test_services_root_no_flat_regrowth`：断言 `services/` 根不存在 `skeleton_*.py` / `knowledge.py` / `knowledge_md.py` / `knowledge_prompt.py` / `knowledge_base.py`，`geo_generate` 根不存在 `knowledge_template.py`；`services/skeleton/` 含 `synthesize.py / selection.py / guide_schema.py / context_budget.py / prompts.py / combo_types.py`；`services/knowledge/` 含 `service.py / markdown.py / prompts.py / client.py / template.py`；`clients/` 含 `body_extract.py`。
- [ ] **Step 3**：守护测试全绿后做转红验证（一次）：临时把 `services/skeleton/prompts.py` 改回 `services/prompts.py` 或新建一个 `services/knowledge_flat_probe.py`，确认新断言转红后还原（不保留探针文件）。

- [ ] **Step 4**：`geo_generate` 全量：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
  ```
  预期：全绿（套件等到结束，不按 60s 墙钟截断）。

---

### Task 5：文档同步

**Files:**
- `docs/geo-generate/FEATURE_CHANGES.md`（追加条目）

- [ ] **Step 1**：在 `FEATURE_CHANGES.md` 顶部按既有格式追加"内部重构说明"条目，内容含三段——变更摘要（骨架平铺 6 文件入 `services/skeleton/`、knowledge 族 5 文件收进 `services/knowledge/`、`agents/` 改名 `clients/`、`skeleton_agent.py` 残留 dataclass 成 `combo_types.py`、删除死目录 `geo_generate/skeleton/`）；影响范围（纯结构平移，import 路径全部更新，API 契约 / 行为 / 数据库不变；`backend/tests/**` 仅 import 与字符串 patch 路径同步）；验证方式（`geo_generate` 与 `geo_monitoring` 全量回归全绿、守护测试更新并转红验证、SPEC §4.3 残留扫描 0 命中）。
- [ ] **Step 2**：局部目录检查：主题目录命名 `2026-08-18-生成域结构归位治理` 符合 `YYYY-MM-DD-中文功能名`；`SPEC.md` / `PLAN.md` 齐全；`FEATURE_CHANGES.md` 已同步；SPEC §4.1 映射表与平移后真实文件一一核对。
- [ ] **Step 3**：本任务不跑 pytest；历史 PLAN/SPEC 路径引用不更新。

---

### Task 6：收尾 — 全量回归与结构验证

- [ ] **Step 1**：全量回归（单用例 `--timeout=60`，套件等到结束）：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate backend/tests/geo_monitoring backend/tests/worker backend/tests/scheduler -q --timeout=60
  ```
  （`worker` / `scheduler` 测试目录若不存在则跳过并注明。）已知基线失败以未重构前同一基线为准逐一比对，不得新增失败。
- [ ] **Step 2**：SPEC §4.3 三条残留扫描对 `backend/` 0 命中；`find backend/app/geo_generate -maxdepth 1 -type d` 不含 `agents` / `skeleton`；`ls backend/app/geo_generate/services/ | grep -E "^skeleton_|^knowledge"` 仅剩 `skeleton/`（目录）与 `knowledge/`（目录）及未收编的 `kb_tasks.py`；`clients/` 含 6 个 `.py`（5 抓取栈 + `body_extract.py`）。
- [ ] **Step 3**：`backend/.venv/bin/alembic -c backend/alembic.ini heads` 输出与重构前一致（当前单头 `geo_generate_0010`）；未动 `models.py`，表注册无变化。
- [ ] **Step 4**：`git status` / `git diff` 复核：无无关改动、无敏感信息、无乱码；`git diff --check` 通过；平移文件可 `git log --follow` 追踪；`git add` 仅出现 `services/knowledge/__init__.py` 与本主题文档。
- [ ] **Step 5**：`codegraph sync` → `codegraph status`；索引失败单独报告，不推翻已通过测试。
- [ ] **Step 6**：向用户汇报：归位完成、测试全绿（与基线一致）、守护测试已更新、文档已同步、无残留旧路径。

---

## 验收对照

| SPEC §5 | 落实任务 |
| --- | --- |
| 1. 残留扫描 0 命中、死目录与 `agents/` 不存在、反平铺成立 | Task 1–4 + Task 6 Step 2 |
| 2. geo_generate / geo_monitoring 全量测试通过 | Task 4 Step 4 + Task 6 Step 1 |
| 3. 守护测试全绿且可转红 | Task 4 Step 2–3 |
| 4. alembic heads 一致 | Task 6 Step 3 |
| 5. diff 干净、可 `git log --follow` | Task 6 Step 4 |
