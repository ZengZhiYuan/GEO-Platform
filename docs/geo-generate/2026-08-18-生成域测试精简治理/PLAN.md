# geo_generate 测试精简治理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 按任务逐条执行。步骤用 `- [ ]` 复选框跟踪。

**契约真源:** [`SPEC.md`](./SPEC.md)（文件级变化清单见 SPEC §4.1，用例级变化预算见 SPEC §4.2，决策表见 SPEC §3）

**Goal:** 将 `backend/tests/geo_generate/` 从 89 个测试文件精简至约 77 个、净减约 1500-2500 行：删除逐字重复 / 死测试 / 墓碑守卫 / 一次性 migration 测试，合并同主题过细文件，下沉 skeleton 共享 fixture，参数化巨型文件中的重复场景，错位用例归位。有效行为覆盖不降。

**Architecture:** 纯测试目录治理，不改 `backend/app/` 任何源码。Task 0 记录基线；Task 1-2 为纯删除（P0 + migration）；Task 3-4 为同主题合并（P1）；Task 5-6 为 fixture 下沉与参数化（P2）；Task 7 为改名与归位（P3）；Task 8 收尾回归与文档。

**Tech Stack:** Python 3.14、pytest、`backend/.venv`。

## Global Constraints

- 所有后端命令必须使用 `backend/.venv/bin/python`（禁止系统 Python）。
- **先核实后删除**：每个待删/待并用例执行前必须亲读源码确认其确属 SPEC 分类（重复 / 失效 / 一次性）；凡发现"看似重复实则断言维度不同"，保留差异断言并在汇报中说明。
- **基线对比制**：Task 0 记录的收集数与失败清单是唯一基线；每个 Task 完成后跑相关范围回归；最终减少用例数不得超出 SPEC §4.2 预算、不得新增失败。
- 合并目标以**被测源码模块**为唯一归口；并入时保持用例原样（含注释与 docstring），只做位置移动与 import 调整，不顺手改断言。
- fixture 下沉时统一签名为各本地定义的最小公共参数集；调用点逐一改写，禁止全局 sed 盲替（`_seed_run` 等同名函数签名略异）。
- 改名用 `git mv` 保历史；删除文件用 `git rm`。
- pytest `--timeout=60` 是**单用例**上限；全量套件墙钟不按 60s 截断。
- 未获用户明确要求时不 `git commit` / 不创建分支。
- SPEC §3 D1（10 个 skipped 用例）若用户最终拍板保留，Task 1 Step 4 整步跳过并在 SPEC 记录。
- 遇到任何逻辑性失败（非测试组织问题）立即停下报告，不掩盖、不绕过测试。

## File Structure

| 阶段 | 关键动作 |
| --- | --- |
| Task 0 | 记录基线（收集数、全量通过/失败清单） |
| Task 1 | P0：删 2 处逐字重复、4 处墓碑断言、10 个 skipped（D1 待拍板） |
| Task 2 | P1：删 4 个 migration 测试文件 |
| Task 3 | P1：skeleton 仓储 4→1 并入 `test_skeleton_repository.py`；optimization in_progress 并入 `test_repositories.py` |
| Task 4 | P1：classify_llm_factory 并入 classification_execution；manual_trigger / issues_ensure / article_api issues 归并 optimization 主题 |
| Task 5 | P2：新建 `skeleton/conftest.py` 下沉共享 fixture，9+ 文件改引用 |
| Task 6 | P2：pipeline 参数化；article_generation_logging 并入 pipeline |
| Task 7 | P3：test_skeleton_agent.py 改名；错位用例归位；跨测试文件 import 清零 |
| Task 8 | 收尾：全量回归、计数核对、FEATURE_CHANGES、diff 检查 |

依赖顺序：Task 1-2 互不依赖可任意顺序；Task 3-4 依赖 Task 1（先删重复再合并，避免把已删用例搬来搬去）；Task 5 依赖 Task 3-4（合并完成后文件集合稳定，再统一下沉 fixture）；Task 6 依赖 Task 5（pipeline 参数化复用下沉成果）；Task 7 最后做（改名与归位在所有内容移动完成后）。

---

### Task 0：基线记录

- [ ] **Step 1**：收集基线：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate --collect-only -q | tail -3
  ```
  记录收集用例数（2026-08-18 时点为 1121，执行时以实测为准）。
- [ ] **Step 2**：全量基线：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
  ```
  记录通过 / 失败 / 跳过数与**失败用例完整清单**（已知历史基线失败：优化理由生成器 6 个 + 文章生成 prompt 1 个，以本次实测为准）。此清单是后续每个 Task 的比对基准。

---

### Task 1：P0 零风险删除

**Files:**
- Modify: `backend/tests/geo_generate/test_article_api.py`（删 `:1042` 逐字重复用例）
- Modify: `backend/tests/geo_generate/test_knowledge_api.py`（删 `:256` 近重复用例）
- Modify: `backend/tests/geo_generate/test_material_api.py`（删 10 个 skipped 用例，D1 拍板后执行）
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_actor.py`（删 `:14` 墓碑）
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_config.py`（删 `:63` 墓碑）
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`（删 `:103-127` 两个源码文本断言）
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py`（删 `:447` read_text 断言，执行时核实性质）

- [ ] **Step 1**：删 `test_article_api.py:1042` `test_put_rejects_oss_ids_in_body`。先 diff 两函数体确认逐字相同（与 `:617`），删除后核销 import 是否因此闲置。
- [ ] **Step 2**：删 `test_knowledge_api.py:256` `test_ai_summary_rejects_non_ready_material`。确认 `test_ai_summary_api.py:591` 断言覆盖其全部检查项（409 / 40941 / `generate_text.assert_not_called()`）且更完整。
- [ ] **Step 3**：跑两文件回归：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_ai_summary_api.py -q --timeout=60
  ```
- [ ] **Step 4**（D1 拍板后执行）：删 `test_material_api.py` 的 10 个 `@pytest.mark.skip` 用例（行 222/255/279/356/392/423/486/528/574/794 附近，以实际为准）。逐一确认每个均为"删除素材后自动重建已注释"的同一原因；删除后核销因此闲置的 import 与 fixture。跑该文件回归。
- [ ] **Step 5**：删 4 处墓碑断言。逐一亲读确认确为"断言已删符号 / 旧路径 / 旧文本不存在"且对应重构已合入：`test_skeleton_actor.py:14`、`test_skeleton_config.py:63`、`test_skeleton_agent.py:103-127`（两个）、`test_skeleton_synthesize.py:447`（若非纯墓碑则保留并说明）。跑 skeleton 目录回归：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton -q --timeout=60
  ```

---

### Task 2：删除 4 个 migration 测试文件

**Files:**
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py`（0007）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_guide_json_migration.py`（0008，纯文本断言）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_task_guide_key_migration.py`（0009）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_guide_run_id_migration.py`（0010）

- [ ] **Step 1**：确认冗余覆盖仍在：`backend/tests/test_migration_baseline.py:212` 的全局单头守卫与 `:244` 的链式断言存在且通过：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/test_migration_baseline.py -q --timeout=60
  ```
- [ ] **Step 2**：确认无其他文件 import 这 4 个模块（`rg -n "test_skeleton_(task_migration|guide_json_migration|task_guide_key_migration|guide_run_id_migration)" backend/tests/ --glob "!*skeleton/test_skeleton_*migration*" ` 0 命中）。
- [ ] **Step 3**：`git rm` 4 个文件；跑 skeleton 目录回归确认收集与通过数符合预期（-15 用例左右）。

---

### Task 3：仓储测试合并

**Files:**
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`（并入目标）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py`、`test_skeleton_run_counters_repository.py`、`test_skeleton_repo_in_progress.py`
- Modify: `backend/tests/geo_generate/test_repositories.py`（并入目标，文件 docstring 泛化为生成域仓储测试）
- Delete: `backend/tests/geo_generate/test_optimization_analyses_repo_in_progress.py`

- [ ] **Step 1**：把 `test_skeleton_runs_repo.py`（`list_url_classification_ids` / `insert_guides`）、`test_skeleton_run_counters_repository.py`（CAS 计数原语）、`test_skeleton_repo_in_progress.py`（4 个 `get_in_progress_run` 用例）的全部用例并入 `test_skeleton_repository.py`，按被测函数分节排列；源文件中的本地 helper 若与目标文件已有 helper 重复，保留目标文件的（本 Task 先不抽象，Task 5 统一下沉）。`git rm` 3 个源文件。
- [ ] **Step 2**：把 `test_optimization_analyses_repo_in_progress.py` 的 4 个 `get_in_progress_analysis` 用例并入 `test_repositories.py`，更新该文件 docstring 说明覆盖范围（KB 仓储 8 模块 + optimization_analyses）。`git rm` 源文件。
- [ ] **Step 3**：逐用例核对：并入后用例数 = 原 5 文件用例数之和（本 Task 不允许任何用例丢失）。跑回归：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_repository.py backend/tests/geo_generate/test_repositories.py -q --timeout=60
  ```

---

### Task 4：classification 与 optimization 归并

**Files:**
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py`（并入目标）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_classify_llm_factory.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_api.py`（并入目标）
- Delete: `backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py`、`test_optimization_issues_ensure.py`
- Modify: `backend/tests/geo_generate/test_article_api.py`（移出 3 个 issues 用例；`_create_analysis`/`_create_issue` 改复用 factories 或删除）

- [ ] **Step 1**：`test_skeleton_classify_llm_factory.py` 的 3 个用例（`_build_default_skeleton_classify_llm` / `_resolve_classify_llm`）并入 `test_skeleton_classification_execution.py`；`git rm` 源文件。
- [ ] **Step 2**：manual_trigger 去重并入：亲读 `test_optimization_analysis_manual_trigger.py` 3 用例与 `test_optimization_analysis_api.py` 6 用例——`rejects_when_in_progress` ≈ `rejects_when_pending_in_progress`、`creates_when_only_succeeded` ≈ `allows_after_terminal_status` 两对确认重复则删服务级版本；`test_trigger_manual_run_bypasses_week_idempotency`（:88）若无 API 层对应则迁入 API 文件。`git rm` manual_trigger 文件。
- [ ] **Step 3**：`test_optimization_issues_ensure.py` 的 5 个 `workbench_issues_*` 用例并入 `test_optimization_analysis_api.py`；`git rm` 源文件。
- [ ] **Step 4**：`test_article_api.py:204-315` 的 3 个 `optimization_issues_*` 用例移入 `test_optimization_analysis_api.py`；其中用到的 `_create_analysis`/`_create_issue` 改为复用 `optimization_analysis_factories.py`；`test_article_api.py` 内该私有 helper 若无剩余消费者则删除。
- [ ] **Step 5**：回归：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py backend/tests/geo_generate/test_optimization_analysis_api.py backend/tests/geo_generate/test_article_api.py -q --timeout=60
  ```
  逐用例核对：净减仅限 Step 2 确认的 2-3 个重复用例，其余全保留。

---

### Task 5：新建 `skeleton/conftest.py` 下沉共享 fixture

**Files:**
- Create: `backend/tests/geo_generate/skeleton/conftest.py`
- Modify: skeleton/ 下 9+ 个含本地重复定义的文件（`test_skeleton_run_counters_repository` 已并入者除外，以实际清单为准：`test_skeleton_repository.py`、`test_skeleton_task_dispatch.py`、`test_skeleton_tasks_repository.py`、`test_skeleton_batch.py`、`test_skeleton_models.py`、`test_skeleton_combo_execution.py`、`test_combo_execution.py`、`test_skeleton_classification_execution.py`、`test_skeleton_reconciliation.py`、`test_skeleton_manual_trigger_api.py`、`test_skeleton_classification.py`、`test_skeleton_synthesize.py`、`test_skeleton_runs_repo` 并入内容等）

- [ ] **Step 1**：盘点 9 处 `_seed_run` 的签名差异，设计最小公共参数集；`FakeLlm` 3 份（`test_skeleton_classification.py:20`、`test_skeleton_synthesize.py:79`、`test_combo_execution.py:94`）合一（保留 `self.model` 行为差异为构造参数）；`_create_project` 5 份、`_classification_row` 5 份、`_combo_row`/`_combo_task_row` 3 份、`pending_skeleton_run` 2 份、`NOW`/`WINDOW_START`/`WINDOW_END` 常量统一下沉。
- [ ] **Step 2**：新建 `skeleton/conftest.py`（pytest fixture 与 plain helper 分层：跨文件共享用 fixture 或 import，避免 conftest 暴露非 fixture 符号时可建 `skeleton/factories.py` 并存，执行时按 pytest 惯例择一）。
- [ ] **Step 3**：逐文件删除本地定义、改引用共享版本；每改 2-3 个文件跑一次该文件回归，防止批量翻车。
- [ ] **Step 4**：核销：
  ```bash
  rg -n "def _seed_run|class FakeLlm|def _create_project|def _classification_row" backend/tests/geo_generate/skeleton/ --glob "test_*.py"
  ```
  预期 0 命中（全部在 conftest/factories）。跑 skeleton 目录全量回归。

---

### Task 6：pipeline 参数化 + logging 并入

**Files:**
- Modify: `backend/tests/geo_generate/test_optimization_analysis_pipeline.py`（参数化）
- Modify: `backend/tests/geo_generate/test_article_generation_pipeline.py`（并入目标）
- Delete: `backend/tests/geo_generate/test_article_generation_logging.py`
- Modify: `backend/tests/geo_generate/conftest.py`（下沉 `FakeToolCallingChatModel`、`_seed_valid_generation_selection` 等被跨文件 import 的 fixture）

- [ ] **Step 1**：pipeline 参数化：亲读 4 个 `reason_model_mismatch` 用例（:1125/:1587/:1648/:1719 附近）与 2 个 `exception_after_persist` 用例（:1812/:1887 附近），提取共享 setup fixture（`seed_project_graph` → cohorts → pending analysis → settings monkeypatch → 断言终态模板），generator 行为差异用参数或注入类表达。约束：**场景覆盖数不降**——参数化后每个原有用例的独特断言必须有对应分支。
- [ ] **Step 2**：logging 并入：把 `test_article_generation_logging.py` 的 caplog 断言用例并入 `test_article_generation_pipeline.py`；其跨文件 import 的 `FakeToolCallingChatModel`（来自 `test_article_generation_agent.py`）与 `_seed_valid_generation_selection`（来自 `test_article_closure_api.py`）下沉 `conftest.py` 并改为公开命名（如下划线前缀改为公开名或保持 fixture 形态），原文件改为从 conftest 获取；若并入后发现与 pipeline 既有用例场景完全重复（仅多 caplog 断言），直接在既有用例上加 caplog 断言并丢弃搬运。`git rm` logging 文件。
- [ ] **Step 3**：回归：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_optimization_analysis_pipeline.py backend/tests/geo_generate/test_article_generation_pipeline.py backend/tests/geo_generate/test_article_generation_agent.py backend/tests/geo_generate/test_article_closure_api.py -q --timeout=60
  ```

---

### Task 7：P3 改名与归位

**Files:**
- Rename: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py` → 按实际内容定名（候选 `test_skeleton_combo_types.py`，执行时按覆盖内容最终确认）
- Modify: `backend/tests/geo_generate/test_article_generation_pipeline.py`、`test_article_generation_actor.py`（错位用例搬家）
- Modify: `backend/tests/geo_generate/test_knowledge_ops_logging.py`、`test_competitor_ops_logging.py`、`test_competitor_alias_generate.py` 等含跨文件 import 的测试

- [ ] **Step 1**：`git mv` 改名 test_skeleton_agent.py；更新文件 docstring 使名实相符。
- [ ] **Step 2**：把 `test_article_generation_pipeline.py:675` 的 `test_actor_timeout_closeout_fails_with_controlled_summary` 移入 `test_article_generation_actor.py`。
- [ ] **Step 3**：消除剩余跨测试文件 import：被 import 的 fixture/助手下沉对应 conftest（`tests/geo_generate/conftest.py` 或 `skeleton/conftest.py`），核销：
  ```bash
  rg -n "^from tests\.|^import tests\." backend/tests/geo_generate/ --glob "test_*.py"
  ```
  预期 0 命中。
- [ ] **Step 4**：跑受影响文件回归。

---

### Task 8：收尾 — 全量回归与文档

- [ ] **Step 1**：全量回归并与 Task 0 基线比对：
  ```bash
  backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
  ```
  核对：收集数减少量 ≤ SPEC §4.2 预算；失败清单与基线逐项一致、不得新增；通过数 = 基线 - 批准删除项。
- [ ] **Step 2**：计数核对：`find backend/tests/geo_generate -name "test_*.py" | wc -l` 与 SPEC §4.1 目标（约 77）一致；SPEC §4.1 删除清单文件全部不存在；改名文件 `git log --follow` 可追踪。
- [ ] **Step 3**：`docs/geo-generate/FEATURE_CHANGES.md` 追加"内部重构说明"条目（变更摘要：文件 89→约 77、删除重复/死/migration 测试、fixture 下沉、参数化；影响范围：仅测试目录，`backend/app/` 零改动；验证方式：全量回归基线对比通过）。
- [ ] **Step 4**：局部目录检查：主题目录命名 `2026-08-18-生成域测试精简治理` 符合 `YYYY-MM-DD-中文功能名`；`SPEC.md` / `PLAN.md` 齐全；`FEATURE_CHANGES.md` 已同步；SPEC 内部引用有效。
- [ ] **Step 5**：`git status` / `git diff` 复核：无无关改动、无敏感信息、无乱码；`git diff --check` 通过。本主题不改 `backend/app/` 源码，codegraph sync 可跳过并注明（测试文件不在索引范围）。
- [ ] **Step 6**：向用户汇报：精简完成、文件/用例/行数前后对比、与基线一致性、D1/D2 决策落地情况。

---

## 验收对照

| SPEC §5 | 落实任务 |
| --- | --- |
| 1. 基线对比不新增失败 | Task 0 + 各 Task 回归 + Task 8 Step 1 |
| 2. 覆盖不降（逐用例核对） | Task 3 Step 3、Task 4 Step 5、Task 6 Step 1 |
| 3. fixture 共享 0 残留 | Task 5 Step 4、Task 7 Step 3 |
| 4. 文件数与改名可追踪 | Task 8 Step 2 |
| 5. diff 干净 | Task 8 Step 5 |
