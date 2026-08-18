# geo_generate 测试精简治理 · 规格说明书

## 1. 背景与目标

`backend/tests/geo_generate/` 现有 **89 个测试文件、约 3.4 万行、1121 个用例**（2026-08-18 实测 `pytest --collect-only`）。经全量冗余分析（同主题拆分、一次性测试、死测试、fixture 重复、巨型文件五个维度）确认：所有测试 import 的源码符号均存活（无导入级死测试），但存在约 **15-20 个文件、2000-3000 行** 的无损精简空间。主要问题：

- **逐字/近逐字重复**：`test_article_api.py:617` 与 `:1042` 两个 `test_put_*_rejects_oss_ids_in_body` 函数体完全相同；`test_knowledge_api.py:256` 与 `test_ai_summary_api.py:591` 的 `test_ai_summary_rejects_non_ready_material` 同端点同断言（后者多校验中文 message）。
- **死测试**：`test_material_api.py` 有 10 个 `@pytest.mark.skip`（约 380 行），对应"删除素材后自动重建"功能源码已被注释，测试当前不跑。
- **"墓碑"守卫**：一批为已完成重构立的断言（断言已删符号/旧目录不存在、read_text 源码文本断言），重构已合入，守卫使命完成。
- **一次性 migration 测试**：4 个文件（约 760 行）验证已合入并应用的 alembic 迁移 0007/0008/0009/0010；其中 0008 仅为 read_text 字符串匹配，未真正跑 upgrade；单头守卫 `test_migration_extends_single_head` 在 0009/0010 两文件重复，且 **`backend/tests/test_migration_baseline.py:212` 已有全局单头守卫**（`test_alembic_migration_graph_has_one_unique_head`），geo_generate 侧守卫整体冗余。
- **同主题拆分过细**：skeleton 仓储测试 6 个文件实际只测 2 个源文件（`repositories/skeleton.py` 被 4 个文件覆盖）；`test_skeleton_repo_in_progress.py`（91 行）与 `test_optimization_analyses_repo_in_progress.py`（90 行）结构完全平行、各只测一个 repo 函数；`test_skeleton_classify_llm_factory.py`（138 行、3 用例）测的是 `classification_execution` 的私有函数；`test_optimization_analysis_manual_trigger.py`（服务级 3 用例）与 `test_optimization_analysis_api.py`（API 级）对同一 `trigger_manual_run` 逻辑测两遍，存在成对近重复。
- **fixture 重复**：`skeleton/` 无自己的 conftest——`_seed_run` 在 **9 个文件**重复定义（签名略异）、`_create_project` 5 份、`_classification_row` 5 份、`FakeLlm` 类 3 份、窗口常量 9+ 份；全目录 12 处跨测试文件 import fixture。
- **巨型文件可参数化**：`test_optimization_analysis_pipeline.py`（1952 行）中 4 个 `reason_model_mismatch` 用例（约 590 行）与 2 个 `exception_after_persist` 用例 setup 几乎相同，仅 generator 行为与断言不同。
- **错位与失效命名**：`test_skeleton_agent.py` 文件名已失效（`agents/` 包不存在，实测内容为 combo_types + prompts + synthesize）；`test_article_generation_pipeline.py:675` 的 actor 超时用例属 actor 主题；`test_article_api.py:204-315` 头部 3 个用例实测 optimization-issues 端点。

目标：在不损失有效覆盖的前提下，**测试文件从 89 减至约 77、净减约 1500-2500 行**，删除用例全部来自已确认的重复/失效项，有效行为覆盖不降。

## 2. 范围

### 2.1 包含（按优先级）

**P0 零风险删除**

1. 删 `test_article_api.py:1042` 的逐字重复用例（保留 `:617`）。
2. 删 `test_knowledge_api.py:256` 的近重复用例（保留 `test_ai_summary_api.py:591`，其断言更完整）。
3. 处理 `test_material_api.py` 的 10 个 skipped 用例（默认删除，见 §3 D1）。
4. 删墓碑守卫：`test_skeleton_actor.py:14` `test_old_long_actor_removed`、`test_skeleton_config.py:63` `test_removed_skeleton_settings_are_gone`、`test_skeleton_agent.py:103-127` 两个源码文本断言、`test_skeleton_synthesize.py:447` read_text 断言（执行时逐一核实确为"断言已删内容不存在"类守卫）。

**P1 合并与删除**

5. 删 4 个 migration 测试文件（`test_skeleton_task_migration.py` / `test_skeleton_guide_json_migration.py` / `test_skeleton_task_guide_key_migration.py` / `test_skeleton_guide_run_id_migration.py`），不新建替代（全局单头守卫已存在于 `tests/test_migration_baseline.py`）。
6. skeleton 仓储合并 6→2：`test_skeleton_runs_repo.py`、`test_skeleton_run_counters_repository.py`、`test_skeleton_repo_in_progress.py` 并入 `test_skeleton_repository.py`；`test_skeleton_tasks_repository.py` 保留独立（对应独立源文件 `repositories/skeleton_tasks.py`）。
7. `test_optimization_analyses_repo_in_progress.py` 并入 `test_repositories.py`（泛化为生成域仓储测试文件）。
8. `test_skeleton_classify_llm_factory.py` 并入 `test_skeleton_classification_execution.py`。
9. optimization 归并：`test_optimization_analysis_manual_trigger.py` 去重并入 `test_optimization_analysis_api.py`（保留 API 层，删服务级重复；仅 manual_trigger 独有的用例迁移过去）；`test_optimization_issues_ensure.py` 并入 `test_optimization_analysis_api.py`；`test_article_api.py:204-315` 的 3 个 optimization-issues 用例移入 `test_optimization_analysis_api.py`（同时把 `test_article_api.py:107-166` 自建的 `_create_analysis`/`_create_issue` 改为复用 `optimization_analysis_factories.py`，无消费者后删除）。

**P2 fixture 下沉与参数化**

10. 新建 `backend/tests/geo_generate/skeleton/conftest.py`：下沉统一 `_seed_run`（兼容 9 处签名差异的最小参数集）、`_create_project`、`_classification_row`、`_combo_row`/`_combo_task_row`、`FakeLlm`（3 份合一）、`NOW`/`WINDOW_START`/`WINDOW_END` 常量、`pending_skeleton_run` fixture；9+ 个文件删除本地定义改为共享。
11. `test_optimization_analysis_pipeline.py` 参数化：4 个 `reason_model_mismatch` 与 2 个 `exception_after_persist` 用例下沉共享 setup fixture 并参数化 generator 行为。
12. `test_article_generation_logging.py` 并入 `test_article_generation_pipeline.py`（流水线场景 + caplog 断言）；被跨文件 import 的 `FakeToolCallingChatModel`、`_seed_valid_generation_selection` 等下沉 `conftest.py`。

**P3 整理**

13. `test_skeleton_agent.py` 改名（按实际内容定名，候选 `test_skeleton_combo_types.py`，执行时按覆盖内容最终确认）。
14. 错位用例归位：`test_article_generation_pipeline.py:675` 的 actor 超时用例移入 `test_article_generation_actor.py`。
15. 消除其余跨测试文件 import（`test_knowledge_ops_logging.py`、`test_competitor_ops_logging.py` 等），被 import 的 fixture/助手下沉对应 conftest。

### 2.2 不包含

- **不删 `test_layering_boundaries.py`**：它是分层结构的前向回归守卫，`2026-08-18-生成域结构归位治理` 主题将继续维护该文件（见 §3 D3）。
- **不改任何 `backend/app/` 源码**：包括被注释的"删除素材自动重建"源码段，其处置不在本主题（见 §3 D1）。
- **不动两个 combo_execution 文件的并存结构**（`test_combo_execution.py` 测私有中层、`test_skeleton_combo_execution.py` 测入口，分层合理）；仅其重复的 Fake/seed 助手随 P2 fixture 下沉自然消除。
- **不重排测试目录结构**、不做测试文件的领域级重组；`geo_monitoring` 测试不波及。
- 不损失有效行为覆盖：任何"看似重复但断言维度不同"的用例保留差异断言后再合并，宁可保留也不误删。
- 任何 API 契约、数据库结构、Alembic migration、Worker/Scheduler 行为变更。

## 3. 决策

| 决策点 | 结论 |
| --- | --- |
| D1 10 个 skipped 用例 | **默认删除**（功能若恢复，从 git 历史找回并同步恢复被注释源码）；如用户确认该功能即将恢复，则整组保留——执行前需用户最终拍板 |
| D2 migration 测试 | **4 个文件全删，不建替代品**：全局单头守卫已有（`tests/test_migration_baseline.py:212`）；0008 的链式断言在 `:244` 亦有同旨覆盖；迁移已应用，upgrade 验证为一次性价值，需要时从 git 历史回溯 |
| D3 `test_layering_boundaries.py` | 保留不删：它是前向结构守卫而非已完成重构的墓碑，且结构归位治理主题会继续维护；本主题仅删其余纯墓碑断言 |
| D4 与结构归位治理的顺序 | 建议**本主题先行合入**：删/并可减少归位治理的 import 改写面（尤其 skeleton 测试与 migration 文件）；若归位治理先动工，本主题在其合入后 rebase 再执行 |
| D5 合并后的文件归属 | 以被测源码模块为唯一归口（同源码模块的测试进同一文件）；`test_repositories.py` 泛化为生成域仓储测试入口（已有单文件覆盖 8 个 KB 仓储模块的先例） |
| 验证方式 | 删除/合并型改动不适用 Red-Green TDD；以**基线对比**为验收：动手前先记录全量收集数与失败清单作为基线，每个 Task 后跑相关范围回归，最终全量回归的减少用例数不得超过本 SPEC 批准清单、不得新增失败 |

## 4. 精简清单与目标规模

### 4.1 文件级变化

| 动作 | 文件 | 净文件数 |
| --- | --- | --- |
| 删除（migration） | `skeleton/test_skeleton_task_migration.py`、`skeleton/test_skeleton_guide_json_migration.py`、`skeleton/test_skeleton_task_guide_key_migration.py`、`skeleton/test_skeleton_guide_run_id_migration.py` | -4 |
| 并入 `test_skeleton_repository.py` | `skeleton/test_skeleton_runs_repo.py`、`skeleton/test_skeleton_run_counters_repository.py`、`skeleton/test_skeleton_repo_in_progress.py` | -3 |
| 并入 `test_repositories.py` | `test_optimization_analyses_repo_in_progress.py` | -1 |
| 并入 `test_skeleton_classification_execution.py` | `skeleton/test_skeleton_classify_llm_factory.py` | -1 |
| 并入 `test_optimization_analysis_api.py` | `test_optimization_analysis_manual_trigger.py`、`test_optimization_issues_ensure.py` | -2 |
| 并入 `test_article_generation_pipeline.py` | `test_article_generation_logging.py` | -1 |
| 新建 | `skeleton/conftest.py` | +1 |
| 改名 | `skeleton/test_skeleton_agent.py` → 按内容定名 | 0 |

**净效果：89 → 约 77 个测试文件。**

### 4.2 用例级变化（预计净减 ≤ 35 个，以执行时逐一核实为准）

| 来源 | 预计减少 |
| --- | --- |
| 逐字/近逐字重复（P0-1/2） | 2 |
| 10 个 skipped（P0-3） | 10（当前本就不执行，收集数 -10） |
| 墓碑断言（P0-4） | 约 5 |
| migration 测试（P1-5） | 15 |
| manual_trigger 服务级重复（P1-9） | 2-3 |

参数化合并不改变有效覆盖场景数（`pytest.mark.parametrize` 展开后用例数可能不变或减少，视去重结果）。

## 5. 验收

1. **基线对比**：动手前记录 `pytest backend/tests/geo_generate --collect-only -q` 收集数与全量通过/失败清单为基线；完成后全量回归通过数与基线一致（减去本 SPEC §4.2 批准删除项），**不得新增失败**；已知基线失败逐项比对不扩大。
2. **覆盖不降**：合并类改动（P1-6/7/8/9、P2）执行时逐用例核对——目标文件必须包含源文件的全部有效断言场景；凡发现"看似重复实则断言维度不同"的用例，保留差异断言。
3. **fixture 共享**：`skeleton/conftest.py` 建立后，`rg "def _seed_run|class FakeLlm" backend/tests/geo_generate/skeleton/` 对本地重复定义 0 命中（conftest 自身除外）；全目录无跨测试文件 import（`rg "^from tests\.|import tests\." backend/tests/geo_generate/ --glob "test_*.py"` 0 命中，conftest/factories 除外）。
4. **文件数与残留**：`find backend/tests/geo_generate -name "test_*.py" | wc -l` 结果与 §4.1 目标一致；§4.1 删除清单文件不存在；改名文件可 `git log --follow` 追踪。
5. **整洁**：`git status` / `git diff` 不含无关改动、无敏感信息、无乱码；`git diff --check` 通过。

## 6. 文档同步

- 本目录 `SPEC.md`（本文件）；确认后创建 `PLAN.md`。
- 本主题无功能或行为变化，实施完成后在 `docs/geo-generate/FEATURE_CHANGES.md` 追加一条"内部重构说明"条目（变更摘要、影响范围、验证方式），不写成面向用户的功能条目。
- 不改历史 PLAN/SPEC 中的测试文件路径引用（历史记录）。
- 若 D1 最终改为"保留 skipped 用例"，在 PLAN 对应任务标注跳过并在此 SPEC 记录最终决定。
