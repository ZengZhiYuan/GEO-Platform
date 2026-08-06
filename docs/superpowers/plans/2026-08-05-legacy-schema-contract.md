# 旧 Schema Contract 物理清理实施计划

> **供智能代理执行：** 必须使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans`，按任务逐项实施。本计划使用复选框（`- [ ]`）跟踪进度。
> **关联设计：** `docs/superpowers/specs/2026-08-05-legacy-schema-contract-design.md`（本文唯一事实来源；实现与设计冲突时先停止并修订设计）。
> **前置清单：** `docs/plans/2026-08-04-dead-code-cleanup-list.md`（Task 1 执行）。

**目标：** 稳定期结束后，基于当前 head `geo_monitoring_0030_covering` 物理删除 12 张旧事实/聚合表、把 `geo_observation_sentiment_phrase` 重命名为最终名称 `geo_brand_sentiment_phrase`，并删除全部旧 schema 写入、读取回退与兼容代码，使 Observation 新事实模型成为唯一事实来源。

**架构：** 先做代码权威化（写路径→读路径→模型）再破坏性迁移。阶段 A 删除旧写入（含 `GEO_FACT_WRITE_ENABLED` 开关）；阶段 B 删除旧读取回退（唯一行为迁移是 evaluation-tags 数据源切换）；阶段 C 删除旧 ORM 模型并收敛测试（此时代码已可部署，旧表仍在）；阶段 D 创建并演练破坏性迁移 `geo_monitoring_0031`（单迁移内按 FK 依赖 L1→L5 drop 12 表 + 情感表重命名 + ORM 同步），授权后在目标环境执行；阶段 E 文档与最终交付。执行全程在 SQLite + Stub broker + Fake LLM 测试环境完成，迁移演练与生产执行需要 PostgreSQL 与用户授权。

**技术栈：** Python 3.11、FastAPI、同步 SQLAlchemy 2.0 Session、Alembic、PostgreSQL、SQLite 测试、Pydantic、Dramatiq、Redis analytics cache、pytest。

## Global Constraints（全局约束）

- 必读设计：`docs/superpowers/specs/2026-08-05-legacy-schema-contract-design.md`。实现与设计冲突时先停止并修订设计，不在代码里暗自选择另一种语义。
- 当前 Alembic 唯一 head 为 `geo_monitoring_0030_covering`；实施前重新运行 `alembic heads`。若已变化，先基于最新 head 调整 revision/down_revision，不制造分叉 head。
- 删除的 12 张旧表见设计 §3.1；**存活表（含 `geo_provider_batch`、`geo_agent_execution`、`geo_domain_source_type`）不做任何结构改动**；Contract 迁移禁止删除/重命名存活表或列、禁止新增外键、禁止回填。
- `geo_observation_sentiment_phrase` 重命名与 ORM `__tablename__` 同步必须在同一发布（Task 7 迁移 + ORM 改名一起完成）；重命名前后只允许一个模型写目标表名。
- 首次计划旧版固定 `0031` 删除步骤已被本次独立计划取代；本次 Contract 使用 `geo_monitoring_0031` 作为删除迁移 revision id（≤32 字符，合法）。
- **设计修订记录：** 设计 §4.1「调度器 `execute_schedule_fire` 无需改动——开关删除后天然全部走新路径」与当前代码事实不符：`_create_scheduled_run`（schedules.py:427-537）**无条件**调用 `build_query_tasks` + `_start_collection`（legacy 路径），且从不冻结 `fact_schema_version`（schedules.py 全文件无 observation/fact 引用）。按现状执行会导致 §6.1 门槛 3/4 永不可达（调度周期内旧表无法读写归零、调度 Run 的 `fact_schema_version` 恒 NULL），且 Task 6 删除 QueryTask 模型后定时 Run 直接崩溃。本计划按代码事实执行：Task 2 增加调度器 Observation 单一化改造；设计文档 §4.1 已同步修订。执行中若再发现设计与代码冲突，先停止并修订设计。
- 旧表数据随迁移物理删除，不回填、不镜像；删除前必须满足设计 §6.1 全部门槛（含备份与归档方式确认）。
- 应用回滚不默认 downgrade 数据库；生产异常优先前向修复（设计 §7）。
- 本计划不修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`docs/change-notes/_integration-log.md`（当前非集成分支）；接口变化写入新 change-note，生命周期/README/.env 按实际影响更新。
- 所有后端 Python、pytest、Alembic 命令使用 `backend\.venv\Scripts\*.exe`；自动化测试不连接真实平台、不产生付费调用。
- 未经用户明确授权不得创建/切换分支、提交、推送或创建 PR。提交命令只可在授权后执行，并且必须精确暂存文件（本项目约定：**git commit 由用户本人执行**）。
- 生产执行（Task 8）是破坏性操作，必须在 §6.1 门槛证据齐备且用户逐项授权后执行。

## 阶段门禁

| 阶段 | 包含任务 | 进入下一阶段的必要证据 |
| --- | --- | --- |
| 0. 准入 | Task 0 | 完整回归零失败基线、Alembic 唯一 head、生产旧表读写归零与在途归零证据 |
| A. 代码权威化（写路径） | Task 1–4 | 全仓无旧表写点（grep 门禁）、专项回归通过、旧表仍在 |
| B. 读取单一化 | Task 5 | 全仓无旧表读点（含 evaluation-tags 切换）、专项回归通过 |
| C. 模型/测试/脚本收敛 | Task 6 | 全仓 legacy import 门禁通过、完整回归零失败、可部署态 |
| D. 破坏性迁移 | Task 7–8 | 0031 迁移测试通过、生产副本演练证据（FK 顺序/执行时间/锁影响）、设计 §6.1 门槛、授权执行 |
| E. 文档与交付 | Task 9 | change-note、生命周期/README/.env、完整回归、CodeGraph 同步 |

## 文件职责

- `backend/app/core/config.py`：删除 `GEO_FACT_WRITE_ENABLED`。
- `backend/app/geo_monitoring/services/runs.py`：`create_run` 单一事实路径；`list_query_tasks`/`retry_failed_tasks` 存根；`_soft_delete_run_cascade` 收敛。
- `backend/app/geo_monitoring/services/schedules.py`：`_create_scheduled_run`（:427-537）Observation 单一化（设计 §4.1 修订项，见 Global Constraints）。
- `backend/app/geo_monitoring/services/collection.py`：删除 legacy 写/回调/轮询分支，只留 Observation/Attempt 路径。
- `backend/app/geo_monitoring/services/provider_batches.py` / `repositories/provider_batches.py`：删除 QueryTask 分支（batch 只走 Observation/Attempt）。
- `backend/app/worker/actors/collection.py`：删除 `collect_query_task` actor。
- `backend/app/worker/actors/analysis.py`：`maybe_enqueue_run_analysis` 的 QueryTask in-progress 检查改 CollectionAttempt。
- `backend/app/geo_monitoring/agents/nodes.py`：删除 legacy 分析写入与旧表 join。
- `backend/app/geo_monitoring/services/brand_sentiment.py`：删除 legacy 写；保留 Observation 情感事实。
- `backend/app/geo_monitoring/services/analysis_scope.py`：删除 legacy 回退解析。
- `backend/app/geo_monitoring/services/provider_brand_analysis.py`：删除 legacy Answer 读链，只留 Observation 路径（Task 4 删除 nodes.py 调用后 `aggregate_all_observed_brand_rankings` 无存活调用方；legacy 链删除归 Task 5）。
- `backend/app/geo_monitoring/services/evaluation_tags.py`：唯一数据源迁移（Answer→Observation）。
- `backend/app/geo_monitoring/services/prompts.py` / `brands.py`：删除守卫 `has_query_tasks` / `has_answer_results`（改 Observation 判定）。
- `backend/app/geo_monitoring/repositories/answers.py`：整模块删除（legacy 查询无存活调用方）。
- `backend/app/geo_monitoring/repositories/runs.py` / `prompts.py` / `brands.py`：删除 QueryTask/AnswerBrandResult 残留函数（`build_query_tasks`/`list_query_tasks`/`has_query_tasks`/`has_answer_results`）。
- `backend/app/geo_monitoring/services/prompt_taxonomy_filter.py`：级联删除 `answer_prompt_ids_condition`（Task 1）。
- `backend/app/geo_monitoring/models.py` / `services/analysis.py`：删除 legacy ORM 类。
- `backend/app/geo_monitoring/observation_models.py`：`ObservationSentimentPhrase`→`BrandSentimentPhrase` 改名（Task 7 与迁移同发）。
- `backend/alembic/versions/20260805_0031-geo_monitoring_0031_legacy_schema_contract.py`：Contract 删除迁移。
- `backend/scripts/`：删除 legacy 回填/审计脚本；保留 ProviderBatch 相关审计。
- `Jenkinsfile` / `Jenkinsfile.prod`：`check_no_running_geo_tasks` 部署守卫的 QueryTask 计数 SQL（Jenkinsfile:277、Jenkinsfile.prod:348）改 Observation/Run 状态判定或删除该检查项（Task 7 与迁移同发；`test_deployment_contract.py:43` 断言同步）。
- `scripts/init_geo_monitoring.sql`：空库全量建表 SQL 删除 12 张旧表 CREATE 定义与旧情感表名，保持新装环境与 head 迁移结果一致（Task 7 与迁移同发）。
- 测试：按任务逐一适配；`backend/tests/geo_monitoring/observation_factories.py` 是事实种子唯一来源。

---

### Task 0：Contract 准入门槛与基线验证

**文件：**（只读，不修改代码）

- Read: `docs/superpowers/specs/2026-08-05-legacy-schema-contract-design.md`
- Read: `docs/plans/2026-08-04-dead-code-cleanup-list.md`
- Verify: `docs/change-notes/prompt-filter-unified-fact-model.md`

**接口：**

- Consumes: 当前 `geo_monitoring_0030_covering` schema、2026-08-03 回归基线、回填状态。
- Produces: 可重复的基线命令输出与生产门槛证据清单；不修改代码和文档。

- [ ] **Step 1：确认工作树、分支和迁移 head**

```powershell
git branch --show-current
git status --short
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
```

Expected: 明确记录当前分支和已有改动（`docs/plans/` 与 API 测试报告为未跟踪草稿，不得覆盖）；Alembic 只有一个 head `geo_monitoring_0030_covering`。

- [ ] **Step 2：运行完整后端回归基线**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
```

Expected: 与 2026-08-03 基线（1870 passed / 249 skipped / 0 failed）量级一致且零失败。若失败，先按 `superpowers:systematic-debugging` 定位，不在本计划中掩盖。

- [ ] **Step 3：收集生产 Contract 准入门槛证据（设计 §6.1）**

逐项记录（只读查询，写入执行记录，不写入仓库）：

```sql
-- 3a. 旧 schema 非终态 Run / 未回填 Run 归零（在目标环境执行）
SELECT count(*) FROM geo_monitor_run
WHERE is_deleted = false
  AND (fact_schema_version IS NULL OR fact_integrity_status <> 'passed');

-- 3b. 12 张旧表的读写监控（pg_stat_statements 或等价），覆盖连续一个完整调度周期
SELECT calls, total_exec_time, query FROM pg_stat_statements
WHERE query ILIKE ANY (ARRAY['%geo_query_task%', '%geo_answer%', '%geo_metric_snapshot%',
  '%geo_source_stat%', '%geo_platform_analysis%', '%geo_prompt_competitiveness%',
  '%geo_brand_sentiment%'])
ORDER BY total_exec_time DESC LIMIT 50;
```

同时核对：队列/ProviderBatch/轮询/回调窗口计数归零；数据库与报告目录备份完成且归档方式已确认；代码搜索确认旧表不再被任何生产可达路径调用（Task 1–6 完成后复验）。任一门槛未满足立即停止，不得进入后续任务。

- [ ] **Step 4：记录检查点，不提交**

```powershell
git status --short
git diff --check
```

Expected: Task 0 不产生文件改动或提交；门槛证据以执行记录形式留存（gitignored 目录或本地笔记）。

---

### Task 1：执行死代码清理清单（2026-08-04）

**文件：**

- Delete: `backend/app/geo_monitoring/reports/oss_login_crypto.py`、`backend/app/geo_monitoring/repositories/base.py`、`backend/app/geo_monitoring/services/trend_realtime.py`
- Delete: `backend/tests/geo_monitoring/test_trend_realtime.py`
- Modify: `backend/app/geo_monitoring/services/dashboard.py`（§2 遗留块与 §3 零引用函数）
- Modify: `backend/app/core/logging.py`、`backend/app/core/response.py`、`backend/app/core/timestamp_migration.py`、`backend/app/geo_monitoring/adapters/key_pool.py`、`backend/app/geo_monitoring/analysis/public_metrics.py`、`backend/app/geo_monitoring/api/analysis.py`、`backend/app/geo_monitoring/reports/renderer.py`、`backend/app/geo_monitoring/reports/storage.py`、`backend/app/geo_monitoring/repositories/answers.py`、`backend/app/geo_monitoring/repositories/observations.py`、`backend/app/geo_monitoring/repositories/runs.py`、`backend/app/geo_monitoring/schemas.py`、`backend/app/geo_monitoring/services/answers.py`（`create_answer`）、`backend/app/geo_monitoring/services/collection.py`（`_increment_provider_batch_poll_count`、`_persist_success`、`stop_molizhishu_provider_tasks_for_run`）、`backend/app/geo_monitoring/services/competitor_analysis.py`、`backend/app/geo_monitoring/services/competitor_scope.py`、`backend/app/geo_monitoring/services/conversations.py`、`backend/app/geo_monitoring/services/prompt_taxonomy_filter.py`（级联死代码 `answer_prompt_ids_condition` :57，唯一调用方在 `dashboard.py:_load_overview_answers` :1879-1888 内，随 §2 删除后一并删除）、`backend/app/geo_monitoring/services/metric_engine.py`、`backend/app/geo_monitoring/services/provider_batches.py`、`backend/app/geo_monitoring/services/provider_brand_analysis.py`、`backend/app/geo_monitoring/services/source_analysis.py`、`backend/scripts/validate_observation_fact_import.py`
- Modify（测试耦合项）: `backend/tests/geo_monitoring/observation_factories.py`、`backend/tests/geo_monitoring/test_run_lifecycle.py`、`backend/tests/geo_monitoring/test_stop_monitoring.py`、`backend/tests/geo_monitoring/adapters/conftest.py`、`backend/tests/geo_monitoring/test_brand_directed_prompt_scope_audit.py`、`backend/tests/geo_monitoring/test_competitor_analysis_api.py`

**接口：**

- Consumes: 清单 §1–§6 的逐项证据（全部候选已人工确认）。
- Produces: 清单全部条目删除；`dashboard.py` 等模块清理后无级联死代码；F401 清零。

- [ ] **Step 1：按清单顺序执行删除（§1 → §2 → §3 → §4）**

严格按 `docs/plans/2026-08-04-dead-code-cleanup-list.md` §6.1 顺序：先删 §1 三个整模块，再删 §2 `dashboard.py` 遗留块（`_run_dates_map`、`_load_run_completed_at`、`_load_brand_name_map`、`_normalize_trend_platform_codes`、`_build_per_platform_brand_trend_page`、`_build_overall_trend_page`、`_build_precomputed_overall_trend_page`、`_build_multi_platform_combo_trend_page`、`_trend_page_with_scope`、`_platform_analysis_payload`、`_aggregated_platform_analysis_payload`、`_platform_payload_from_answer_summary`、`_metric_snapshot_payload`、`_aggregate_metric_snapshots`、`_unrecoverable_history_run_ids`、`_raise_unrecoverable_history`、`_resolve_platform_codes`、`_load_platform_comprehensive_ranks`、`_extract_extended_kpis_from_competitor_data`、`_load_overview_answers`、`_summary_from_filtered_answers`、`_summary_to_kpis_payload`、`_snapshot_trend_payload`、`_resolve_overall_rank_score_decay_factors`、`_resolve_precomputed_baseline_metadata`、`_precomputed_trend_conditions`、`_select_precomputed_trend_candidates`），随后 §3 各函数（含上表 `prompt_taxonomy_filter.py` 的级联死代码 `answer_prompt_ids_condition`），最后 §4 F401：

```powershell
backend\.venv\Scripts\ruff.exe check --select F401 --exclude backend/tests --fix backend/app
```

清单 §3 中与后续任务重叠的删除点（`create_answer`、`count_query_tasks`、`_load_answers` 等）在本任务一并完成，后续任务不再重复处理。

- [ ] **Step 2：同步测试耦合项（清单 §6.3）**

删除 `test_trend_realtime.py`；移除 `test_run_lifecycle.py:425`、`test_stop_monitoring.py:219` 对 `stop_molizhishu_provider_tasks_for_run` 的 monkeypatch（改用 `schedule_molizhishu_provider_stop` 语义）；移除 `adapters/conftest.py`、`test_brand_directed_prompt_scope_audit.py` 对 `RedisClient.expire` 的引用；移除 `observation_factories.py` 中 `count_query_tasks` 的引用；移除 `test_competitor_analysis_api.py` 对 `_aggregate_platform_analyses`/`_load_answers` 的引用。

- [ ] **Step 3：级联验证与回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
backend\.venv\Scripts\ruff.exe check backend/app
git diff --check
codegraph status && codegraph sync && codegraph status   # 清单 §6.5 验证项；根目录存在 .codegraph/ 时执行
```

Expected: 专项回归零失败；ruff 无输出；`git diff --check` 干净；codegraph sync 成功（索引失败单独报告，不推翻已通过测试）。若 AST 扫描器（`C:\Users\PC\AppData\Local\Temp\find_dead_code.py`）重新运行出现新的级联死代码，一并删除后复跑。

- [ ] **Step 4：授权后精确提交（由用户执行）**

```powershell
git add backend/app backend/tests backend/scripts
git commit -m "refactor(geo): remove dead code per cleanup list"
```

Expected: 提交仅包含清理清单范围内文件；不触碰 `docs/`、alembic 迁移与 ORM 表结构。

---

### Task 2：新建 Run 权威化（删除开关与 legacy 创建分支）

**文件：**

- Modify: `backend/app/core/config.py`（删除 `GEO_FACT_WRITE_ENABLED`，config.py:227）
- Modify: `.env.example`（删除 `GEO_FACT_WRITE_ENABLED=false`，:24）
- Modify: `backend/app/geo_monitoring/services/runs.py`（`create_run` legacy 分支 :551-557/:568 删除；`list_query_tasks` 改存根；`retry_failed_tasks` :1002-1053 删除 legacy 更新）
- Modify: `backend/app/geo_monitoring/services/schedules.py`（`_create_scheduled_run` :427-537 Observation 单一化：删除 `build_query_tasks`（:504-510）与 `create_provider_batches_for_run`（:511-519，避免与 `enqueue_run_observations` 内建 batch 创建重复，collection.py:757-841），run 构造后冻结 `fact_schema_version`/`normalization_version`/`metric_version` + `freeze_run_brand_scope` + `create_observation_matrix`，`_start_collection`（:533）改 `_start_observation_collection`。设计 §4.1 已同步修订）
- Modify: `backend/app/geo_monitoring/api/runs.py`（:23 `_list_query_tasks`、:103 `retry-failed`、:112 `query-tasks` 改存根）
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py`
- Modify: `backend/tests/geo_monitoring/test_run_lifecycle.py`
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`
- Modify: `backend/tests/scheduler/test_schedules_service.py`、`backend/tests/scheduler/test_schedule_jobs.py`、`backend/tests/e2e/test_monitoring_mvp.py`（调度 Run 事实化用例）

**接口：**

- Consumes: `CURRENT_FACT_SCHEMA_VERSION`（既有常量，保留）。
- Produces: `create_run()` 无开关单一路径（恒建 Observation 矩阵并冻结 `fact_schema_version`）；`list_query_tasks(db, ...) -> ([], 0)` 恒空存根；`retry_failed_tasks(...)` 恒 no-op 存根；配置无 `GEO_FACT_WRITE_ENABLED`。

- [ ] **Step 1：写 RED 测试**

```python
def test_create_run_always_uses_fact_schema(db, run_payload):
    run = create_run(db, run_payload)
    assert run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    assert len(list_observations(db, run.id)) == 30 * 8  # MATRIX_PROMPT_COUNT=30，口径同 test_runs.py:1041
    legacy_tasks = db.execute(
        select(QueryTask).where(QueryTask.run_id == run.id)
    ).scalars().all()
    assert legacy_tasks == []


def test_query_tasks_endpoint_returns_empty_stub(client):
    run = create_run(db, run_payload)  # 现场新建事实 Run（当前不存在 fact_run fixture）
    resp = client.get(f"/api/geo-monitoring/runs/{run.id}/query-tasks")
    assert resp.status_code == 200
    assert resp.json()["data"]["items"] == []
    assert resp.json()["data"]["total"] == 0


def test_retry_failed_is_noop_for_fact_run(client):
    run = create_run(db, run_payload)
    resp = client.post(f"/api/geo-monitoring/runs/{run.id}/retry-failed")
    assert resp.status_code == 200
    assert resp.json()["code"] == 0
```

补调度器 RED 用例：`_create_scheduled_run` 产出的 Run `fact_schema_version` 非空、`query_task` 表无该 run 行、观察矩阵行数符合 `prompts × platforms`（用 scheduler 测试既有 fixture）。

同时写配置测试：`Settings` 不存在 `GEO_FACT_WRITE_ENABLED` 字段（import 即 AttributeError 或模型字段集断言）；删除 `test_config.py` 中所有针对该开关的用例（先删除用例再写断言缺失测试）。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_runs.py -k "fact_schema or query_tasks or retry_failed"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py
```

Expected: 因 `create_run` 仍按开关分支、开关仍存在而失败。

- [ ] **Step 3：实现单一路径与存根**

`create_run`（runs.py:469-584）以现有 fact 分支（:516-547 + :578-580）为基准去掉 `if fact_write_enabled` 包装，**基础字段构造保持现状（:496-515 内联 `MonitorRun(...)`，不存在 `_build_run_base`）**：

```python
def create_run(db: Session, payload: RunCreate) -> MonitorRun:
    # 前置解析与 run 基础字段构造保持现状（runs.py:487-515）
    run = MonitorRun(...)                # 原样保留
    db.add(run)
    db.flush()
    # 原 fact 分支内容，去掉 if fact_write_enabled 包装，恒执行：
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION   # 现状 :518，勿漏
    run.metric_version = CURRENT_METRIC_VERSION                 # 现状 :519，勿漏
    run.fact_integrity_status = "pending"
    brand_fact_repo.freeze_run_brand_scope(db, run)
    matches = {prompt.id: freeze_prompt_target_brand_match(...) for prompt in prompts}  # 参数参照现状 :530-540
    observation_repo.create_observation_matrix(db, run, prompts, platforms, matches)
    db.commit()
    _start_observation_collection(db, run.id)   # 原 _start_collection 分支删除；不是 _start_collection
    db.refresh(run)
    return run
```

**注意：create_run 中不再调用 `create_provider_batches_for_run`**——ProviderBatch 由 `enqueue_run_observations`（collection.py:757-841，含 :787 建批逻辑）在入队阶段创建，现状 fact 分支即如此，勿在 create_run 内重复建批（会造成双建）。

`_create_scheduled_run`（schedules.py:427-537）按同一语义改造：删除 `build_query_tasks`（:504-510）与 `create_provider_batches_for_run`（:511-519），补冻结版本 + `freeze_run_brand_scope` + `create_observation_matrix`（参数参照 create_run 改造后），`_start_collection`（:533）改 `_start_observation_collection`。

```python
def list_query_tasks(db, *, run_id, page, page_size, status=None, platform_code=None):
    get_run(db, run_id)  # 保持 run 存在性校验
    return [], 0
```

`retry_failed_tasks` 保留签名与成功返回，删除内部 `QueryTask` 查询/更新逻辑，恒返回空重试清单。`config.py` 删除字段与相关校验；`.env.example` 删除对应行。

- [ ] **Step 4：运行 GREEN 与精确检查**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_runs.py backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\geo_monitoring\test_collection_contract.py backend\tests\test_config.py
grep -rn "GEO_FACT_WRITE_ENABLED" backend/app backend/tests .env.example
git diff --check
```

Expected: 全仓（含测试与 .env.example）无 `GEO_FACT_WRITE_ENABLED` 残留；专项测试零失败。

- [ ] **Step 5：授权后精确提交（由用户执行）**

```powershell
git add backend/app/core/config.py .env.example backend/app/geo_monitoring/services/runs.py backend/app/geo_monitoring/services/schedules.py backend/app/geo_monitoring/api/runs.py backend/tests/test_config.py backend/tests/geo_monitoring/test_runs.py backend/tests/geo_monitoring/test_run_lifecycle.py backend/tests/geo_monitoring/test_collection_contract.py backend/tests/scheduler backend/tests/e2e/test_monitoring_mvp.py
git commit -m "refactor(runs): make observation fact path the only run path"
```

---

### Task 3：采集与回调权威化（删除 legacy actor/写/回调）

**文件：**

- Modify: `backend/app/worker/actors/collection.py`（删除 `collect_query_task` :16-27；保留 `collect_observation` :31、`collect_provider_batch` :43）
- Modify: `backend/app/geo_monitoring/services/collection.py`（删除 `_enqueue_individual_query_tasks` :650-683、`execute_query_task` :736、`_write_platform_answer_to_session` :2689、`resolve_provider_target` :3244 的 legacy fallback（`find_query_task_by_molizhishu_ids` :3266-3277）、`apply_legacy_query_task_result` :3291、`find_query_task_by_molizhishu_ids` :3476、`_handle_molizhishu_legacy_query_task_callback` :3747-3978；`route_provider_result` :3281 与 `execute_provider_batch` :1235 删除 legacy 分支）
- Modify: `backend/app/geo_monitoring/services/provider_batches.py`（`build_batch_items_for_query_tasks` :367-402 删除、`create_provider_batches_for_run` legacy else :515-523 删除、`refresh_batch_counters` legacy else :562-566 删除、`prepare_provider_batch_retry` legacy :584-599 删除、`run_eligible_for_provider_batch_creation` legacy :339-356 删除；删除 `QueryTask` 导入 :13）
- Modify: `backend/app/geo_monitoring/repositories/provider_batches.py`（`list_tasks_for_batch` :37-45 删除，内部 QueryTask 查询）
- Modify: `backend/app/geo_monitoring/api/provider_callbacks.py`（薄封装，无解析逻辑，只调用 `collection_service.handle_molizhishu_callback` :54——无需改动，删除该行或保留均不影响）
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`、`test_run_lifecycle.py`、`test_molizhishu_collection.py`、`test_molizhishu_callback.py`、`test_molizhishu_provider_batch.py`、`test_stop_monitoring.py`
- Modify: `backend/tests/worker/test_collection_actor.py`、`backend/tests/e2e/conftest.py`（:127-149 改用 observation 种子）、`backend/tests/e2e/test_monitoring_mvp.py`

**接口：**

- Consumes: Task 2 单一路径、`collect_observation`/`collect_provider_batch` actor、Attempt 唯一键解析。
- Produces: 旧 actor 不存在；回调/轮询只解析 `CollectionAttempt`；legacy 消息入队不可达。

- [ ] **Step 1：写 RED 测试**

```python
def test_legacy_query_task_actor_is_unregistered():
    with pytest.raises(ImportError):
        from app.worker.actors.collection import collect_query_task  # noqa: F401


def test_callback_without_attempt_is_rejected(client):
    payload = {"provider_task_id": "no-such-task", ...}  # 构造无对应 Attempt 的 legacy 形状 payload
    resp = client.post("/api/geo-monitoring/provider-callbacks/molizhishu", json=payload)
    assert resp.json()["outcome"] == "task_not_found"  # 现状 `_handle_molizhishu_single_subtask_callback` :3743 即返回该值，无 "unmatched" 枚举


def test_observation_callback_still_resolves(client):
    run, attempt = make_observation_attempt(db)  # observation_factories.py 种子（当前不存在 observation_with_attempt fixture）
    resp = client.post("/api/geo-monitoring/provider-callbacks/molizhishu", json=attempt_payload(attempt))
    assert resp.json()["outcome"] == "success"
```

补测：轮询 `execute_provider_batch` 对不存在的 Attempt 返回 `ignored`；`route_provider_result` 不再引用 legacy 目标类型。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_collection_contract.py -k "actor or callback or task_not_found or attempt"
```

- [ ] **Step 3：实现删除与单一解析**

删除上述函数与 actor；`route_provider_result` 签名收敛为只处理 Observation 目标：

```python
def route_provider_result(db: Session, resolved: ResolvedProviderTarget, payload: dict) -> str:
    assert resolved.observation_id is not None
    return apply_observation_provider_result(db, resolved, payload)
```

目标解析在 `collection.py` 内完成：`resolve_provider_target`（:3244）删除 legacy fallback（`find_query_task_by_molizhishu_ids` :3266-3277），只按 `(provider_mode, provider_task_id, provider_subtask_id)` 查 `CollectionAttempt`；`apply_legacy_query_task_result`（:3291）整体删除。停止监测链路保持 `collect_molizhishu_run_stop_targets` + `schedule_molizhishu_provider_stop`（不再有 legacy QueryTask 停止）。

- [ ] **Step 4：适配既有测试**

`test_molizhishu_collection.py`/`test_molizhishu_provider_batch.py`/`test_stop_monitoring.py` 中 legacy QueryTask 种子改为 observation+attempt 种子（`observation_factories.py`）；`e2e/conftest.py` 直接调用 `execute_query_task` 的路径改为 enqueue `collect_observation`；`test_run_lifecycle.py` 中 legacy 生命周期用例改为事实 Run 生命周期或删除。

- [ ] **Step 5：运行 GREEN 与 grep 门禁**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_collection.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_stop_monitoring.py backend\tests\geo_monitoring\test_collection_contract.py backend\tests\worker\test_collection_actor.py
grep -rn "collect_query_task\|execute_query_task\|_write_platform_answer_to_session\|_handle_molizhishu_legacy_query_task_callback\|apply_legacy_query_task_result\|find_query_task_by_molizhishu_ids" backend/app backend/tests
grep -rn "QueryTask" backend/app/geo_monitoring/services/collection.py backend/app/geo_monitoring/services/provider_batches.py backend/app/geo_monitoring/repositories/provider_batches.py backend/app/geo_monitoring/worker/actors/collection.py
git diff --check
```

Expected: 第一个 grep 无残留；第二个 grep 无命中（collection.py / provider_batches.py / repositories/provider_batches.py / worker collection actor 中 QueryTask 引用归零）；专项测试零失败。

- [ ] **Step 6：授权后精确提交（由用户执行）**

```powershell
git add backend/app/worker/actors/collection.py backend/app/geo_monitoring/services/collection.py backend/app/geo_monitoring/services/provider_batches.py backend/app/geo_monitoring/repositories/provider_batches.py backend/app/geo_monitoring/api/provider_callbacks.py backend/tests/geo_monitoring backend/tests/worker/test_collection_actor.py backend/tests/e2e
git commit -m "refactor(collection): remove legacy query task collection path"
```

---

### Task 4：分析写入权威化（删除 legacy 分析写点）

**文件：**

- Modify: `backend/app/geo_monitoring/agents/nodes.py`（`persist_deterministic_metrics` :349-396 legacy 分支、`extract_brand_sentiment` :572-627 legacy 分支、`persist_results` :643-734 legacy 写入、`_upsert_run_comprehensive_rank_snapshots` :1644 整体删除，随删 :72-73 的 `aggregate_all_observed_brand_rankings` 导入——其唯一剩余活调用方在此函数内，删除后该聚合函数在 provider_brand_analysis.py 变死代码，由 Task 5 连同类删）
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py`（`_upsert_extraction` :309、`_replace_phrases_for_answer` :361、`_save_metric_snapshot` :446、`_write_platform_metrics` :493 删除）
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py`（legacy Answer 读链删除归 Task 5——`aggregate_all_observed_brand_rankings` 的 nodes.py 活调用点随本任务 `_upsert_run_comprehensive_rank_snapshots` 删除后即无存活调用方；本任务**无需改动**此模块）
- Delete: `backend/app/geo_monitoring/services/provider_brand_backfill.py`、`backend/scripts/backfill_provider_brand_rankings.py`、`backend/scripts/backfill_brand_comprehensive_rank.py`
- Modify: `backend/tests/geo_monitoring/agents/test_graph.py`、`test_brand_sentiment_analysis.py`、`test_molizhishu_analysis_regression.py`、`test_provider_brand_rankings_api.py`
- Delete: `backend/tests/geo_monitoring/test_provider_brand_backfill.py`、`test_brand_comprehensive_rank_backfill.py`

**接口：**

- Consumes: Observation 分析事实路径（`replace_brand_facts`/`replace_citation_facts`/`set_observation_analysis_state`/PlatformInsight）。
- Produces: legacy 分析写点全删；新 schema 分析路径不变；MetricSnapshot/PlatformAnalysis/SourceStat/PromptCompetitiveness/AnswerProviderBrandRanking 无任何写点。

- [ ] **Step 1：写 RED 测试**

```python
def test_new_schema_analysis_never_writes_legacy_snapshots(monkeypatch):
    # 现状 test_cutover_fact_authority.py 已有 forbid_legacy_fact_access monkeypatch（import 即抛）模式，此处复用其思路新建 forbid_snapshot_model_access
    run = create_fact_run(db)  # observation_factories.py 种子（当前不存在 new_fact_run fixture）
    forbid_snapshot_model_access(monkeypatch)  # MetricSnapshot/PlatformAnalysis/SourceStat/PromptCompetitiveness import 即抛
    run_analysis(db, run.id)  # services/analysis.py:682 既有入口


def test_sentiment_analysis_writes_only_observation_facts(db):
    run = create_fact_run(db, with_sentiment=True)  # observation_factories.py 种子（当前不存在 fact_run_analyzed fixture）
    assert count_legacy_table_rows(db, "geo_brand_sentiment_extraction") == 0  # 新建辅助
    assert count_legacy_table_rows(db, "geo_brand_sentiment_phrase") == 0      # 新建辅助
```

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "legacy or snapshot or extraction"
```

- [ ] **Step 3：删除 legacy 分析分支**

`nodes.py` 中删除逻辑：`persist_deterministic_metrics` 只保留 Observation 事实写入（若整个函数仅剩 legacy 语义则连同调用点删除）；`extract_brand_sentiment` 删除 legacy 分支（只保留 Observation 情感事实）；`persist_results` 删除 legacy 分支；删除 `_upsert_run_comprehensive_rank_snapshots` 及其调用。`brand_sentiment.py` 删除 4 个 legacy 写函数及调用点。删除 `provider_brand_backfill.py` 与两个 legacy 回填脚本。

- [ ] **Step 4：运行 GREEN 与 grep 门禁**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
grep -rn "MetricSnapshot\|PlatformAnalysis\|SourceStat\|PromptCompetitiveness\|AnswerProviderBrandRanking\|_upsert_run_comprehensive_rank_snapshots" backend/app --include="*.py" | grep -v "services/analysis.py\|models.py\|provider_brand_analysis.py"
git diff --check
```

Expected: `backend/app` 中上述符号只剩 ORM 定义文件（`services/analysis.py`、`models.py`）与 `provider_brand_analysis.py` 的 legacy 读链（该链含 `AnswerProviderBrandRanking` 查询，由 Task 5 删除——本任务不要求其归零）；专项测试零失败。

- [ ] **Step 5：授权后精确提交（由用户执行）**

```powershell
git add backend/app/geo_monitoring/agents/nodes.py backend/app/geo_monitoring/services/brand_sentiment.py backend/app/geo_monitoring/services/provider_brand_analysis.py backend/app/geo_monitoring/services/provider_brand_backfill.py backend/scripts/backfill_provider_brand_rankings.py backend/scripts/backfill_brand_comprehensive_rank.py backend/tests/geo_monitoring
git commit -m "refactor(analysis): write only observation facts"
```

阶段 A gate：重新执行 Task 1–4 全部测试与 grep 门禁；任一失败不得开始读取单一化。

---

### Task 5：读取回退单一化（含 evaluation-tags 数据源迁移）

**文件：**

- Modify: `backend/app/geo_monitoring/services/analysis_scope.py`（删除 `_window_has_legacy_analyzed` :282-306、`_daily_latest_scope` :659-730、`resolve_metric_scope`/`resolve_history_scope` legacy 分支 :80-205）
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py`（删除 legacy Answer 读链，**行号以 Task 1–4 删除后为准**：`_valid_answer_scope_conditions` :139-207、`_base_conditions` :210-240、`_ranking_joins` :242-246、`_count_query_tasks_missing_brand_snapshot` :256-326、`_count_valid_answers` :329-364、`_query_configured_brand_histogram` :397-491、`_query_unknown_brand_histogram` :493-559、`aggregate_all_observed_brand_rankings` :562-660（Task 4 删 nodes.py 调用后无存活调用方）、`aggregate_all_rankings_mentioned_brands` :662-764（清单 §3 已列，Task 1 删，此处仅确认）、`_enrich_observed_provider_names` :766-797、`_build_provider_brand_rankings_from_scope` :979-1047 内的 legacy AnalysisScope 分支 :1025-1047（ObservationScope 分支保留）；删除 `QueryTask`/`Answer`/`AnswerProviderBrandRanking` 导入 :43-47。**保留 Observation 路径**：`aggregate_provider_brand_rankings` :874、`get_provider_brand_rankings` :1050、`get_provider_brand_ranking_trends` :1172、`_build_provider_brand_rankings_from_scope` ObservationScope 分支、`_serialize_ranking_row` :798、`_provider_identity_ids` :825、`_resolve_configured_brand_ids_for_key` :1118、`_load_configured_brand_profiles` :367、`_select_latest_molizhishu_run` :99、`_resolve_run` :85、`_normalize_run_ids` :127）
- Modify: `backend/app/geo_monitoring/services/conversations.py`（清单 §3 的 9 个死函数已由 Task 1 删除，本行只处理仍存活的 legacy Answer 读分支——原 :179-465/:804-900/:1551-1632 范围，**行号以 Task 1 删除后为准**；`_answer_filter_conditions` :153 与 `_answers_base_query` :204 删除——仅被 evaluation_tags.py 导入，无内部调用，删除后 evaluation_tags.py :36-37 导入一并移除）
- Modify: `backend/app/geo_monitoring/services/answers.py`（legacy 回退读删除；`create_answer` 已在 Task 1 删除）
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`（清单 §3 的 6 个死函数 `_load_platform_analyses` :390、`_aggregate_platform_analyses`、`_load_answers` :659、`_aggregate_top1_kpi`、`_compute_top1_rate_from_answers`、`_build_metric_item` :1707 已由 Task 1 删除（含 test_competitor_analysis_api.py 耦合项同步），此处**不重复列**；仅兜底确认 Task 1 后无遗留 legacy 读调用点，已彻底删除则本行跳过）
- Modify: `backend/app/geo_monitoring/services/source_analysis.py`（`_load_source_stats` :126 删除；`_source_stats_to_agg_rows` :261、`_load_agg_rows` :576、`_count_distinct_article_urls` :656、`_compute_kpi_citation_rate` :712 已在 Task 1 按清单 §3 删除，不重复列；删除对 `repositories/answers.py` 的导入 :23）
- Modify: `backend/app/geo_monitoring/services/dashboard.py`（legacy AnalysisScope 重新解析 :2246 删除）
- Modify: `backend/app/worker/actors/analysis.py`（`maybe_enqueue_run_analysis` :55-143 中 in-progress QueryTask 查询 :85-98 删除，改按 CollectionAttempt 判定运行中；删除 `QueryTask` 导入 :17）
- Modify: `backend/app/worker/actors/analytics_cache.py`（`_scope_has_molizhishu` :66-76 + `_build_endpoint_payload` :79-172 的 AnalysisScope legacy 分支删除）
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py`（`_load_domain_samples` :212-250 legacy 采样删除）
- Modify: `backend/app/geo_monitoring/agents/nodes.py`（legacy join :1142-1187、`_resolve_run_platform_codes` legacy 回退 :1749-1757 删除）
- Modify: `backend/app/geo_monitoring/services/evaluation_tags.py`（`_load_prompt_answers` :96-121 切换 Observation；删除 `_answer_filter_conditions`/`_answers_base_query` 导入 :36-37——定义在 conversations.py:153/204，随 conversations.py 行删除）
- Modify: `backend/app/geo_monitoring/services/prompts.py`（`delete_prompt` :344-357 删除 `has_query_tasks` 守卫 :348——repositories/prompts.py :195-204 随之删除）
- Modify: `backend/app/geo_monitoring/services/brands.py`（`delete_brand` :191-198 删除 `has_answer_results` 守卫 :193——repositories/brands.py :147-156 随之删除）
- Modify: `backend/app/geo_monitoring/services/analysis.py`（`load_run_context` :477-573 中 Answer+QueryTask join 读取 :530-550 切换为 Observation/Citation 事实读取——该函数被 nodes.py `load_run_data` :271 调用，属新 schema 分析路径的输入加载，不可删只可换源；删除 `QueryTask` 导入 :46）
- Delete: `backend/app/geo_monitoring/repositories/answers.py`（整模块只服务 legacy 模型：Answer/AnswerBrandResult/AnswerCitation/AnswerReasoning/QueryTask；删除前先 grep 确认 services/answers.py、collection.py、source_analysis.py 中导入与调用均已随本任务与 Task 3 清除）
- Modify: `backend/app/geo_monitoring/repositories/runs.py`（`build_query_tasks` :58-88、`list_query_tasks` :92-120 删除——`count_query_tasks` 已在 Task 1 删除）
- Modify: `backend/app/geo_monitoring/api/conversations.py`（:245 注释更新）
- Modify: `backend/tests/geo_monitoring/test_analysis_scope.py`、`test_conversations_api.py`、`test_competitor_analysis_api.py`、`test_competitor_metric_api.py`、`test_source_analysis_api.py`、`test_dashboard_api.py`、`test_analytics_cache.py`、`test_domain_source_type_classifier.py`、`test_evaluation_tags_api.py`、`test_analysis_api.py`、`test_observation_metric_performance_contract.py`、`test_timezone_orm_writes.py`
- Modify: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`（legacy Answer 读链删除后，legacy 种子用例改为 observation 种子；`aggregate_all_observed_brand_rankings`/`aggregate_all_rankings_mentioned_brands` 的 monkeypatch 引用同步移除）
- Modify: `backend/tests/worker/test_analysis_actor.py`（`maybe_enqueue_run_analysis` QueryTask 种子改为 observation+attempt 种子）

**接口：**

- Consumes: `resolve_observation_scope()`、Metric Engine、Observation/Citation/Brand 事实。
- Produces: 全仓无旧表读点；legacy-only 窗口返回 `unavailable`；evaluation-tags 输出契约不变、数据源为 Observation。

- [ ] **Step 1：写 evaluation-tags 数据源迁移 RED 测试**

```python
def test_evaluation_tags_read_observations_not_answers(client):
    # 种子：observation_factories.py 建立 run + 2 个 qwen Observation（1 个 is_valid=True 命中）
    project_id, prompt_id, obs_count, tagged_count = seed_evaluation_observation_run(db)
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/evaluation-tags",
        params={"platform_codes": "qwen"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["answer_count"] == obs_count
    assert sum(item["count"] for item in data["items"]) == tagged_count


def test_legacy_only_window_returns_unavailable(client):
    # 种子：仅含未回填旧 Run（无 Observation 事实）的项目
    project_id = seed_legacy_only_project(db)
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/analysis", ...)
    assert resp.json()["data"]["data_status"] == "unavailable"
```

> 现有测试集不存在 `golden_project` / `legacy_window_project` fixture（总结核验发现），上例改为 conftest 内按 `observation_factories.py` 新建种子并内联断言计数；若沿用 fixture 风格，须在 conftest 中新增这两个 fixture 并同步 `backend/tests/conftest.py`。

补测：`resolve_metric_scope`/`resolve_history_scope` 不再接受 legacy AnalysisScope；warm actor 只预热 ObservationScope 缓存。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_evaluation_tags_api.py backend\tests\geo_monitoring\test_analysis_scope.py -k "observation or unavailable or legacy"
```

- [ ] **Step 3：实现 Observation 数据源与回退删除**

```python
def _load_observation_texts(db, *, prompt_id, platform_codes, scope: ObservationScope) -> list[str]:
    observations = db.execute(
        select(Observation)
        .where(
            Observation.run_id.in_(scope.eligible.run_ids),
            Observation.prompt_id == prompt_id,
            Observation.platform_code.in_(platform_codes) if platform_codes else true(),
            Observation.is_valid.is_(True),
        )
    ).scalars()
    return [row.normalized_text or row.raw_text or "" for row in observations]
```

`cluster_evaluation_tags` 输入从 Answer 列表改为归一化文本列表（`_cluster_by_rule`/`_match_tags` 逻辑原样复用）。其余各文件按「删除 legacy 分支、保留 ObservationScope 分支」逐点收敛；`analysis_scope.py` 收敛后只保留 Observation 解析委托。

- [ ] **Step 4：适配既有测试与回归**

legacy 种子用例改为 observation 种子（`observation_factories.py`）；`test_timezone_orm_writes.py` 若依赖旧 ORM 模型，改为用 `geo_provider_batch` 或事实模型验证时区写入语义。

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_evaluation_tags_api.py backend\tests\geo_monitoring\test_conversations_api.py backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_competitor_metric_api.py backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py backend\tests\worker\test_analysis_actor.py
grep -rn "Answer\b\|SourceStat\|PlatformAnalysis\|MetricSnapshot" backend/app --include="*.py" | grep -v "models.py\|services/analysis.py\|observation_models.py"
grep -rn "QueryTask" backend/app/geo_monitoring/worker/actors/analysis.py backend/app/geo_monitoring/services/analysis.py backend/app/geo_monitoring/services/prompts.py backend/app/geo_monitoring/services/brands.py backend/app/geo_monitoring/repositories/runs.py
grep -rn "repositories.answers\|from app.geo_monitoring.repositories.answers\|from app.geo_monitoring.repositories import answers" backend/app
git diff --check
```

Expected: `backend/app` 中旧表模型引用只剩 ORM 定义与保留文件；第二个 grep 无命中（QueryTask 在上述 5 个文件归零）；第三个 grep 无命中（repositories/answers.py 已删除且无残留导入）；专项测试零失败。

- [ ] **Step 5：授权后精确提交（由用户执行）**

```powershell
git add backend/app/geo_monitoring/services/analysis_scope.py backend/app/geo_monitoring/services/conversations.py backend/app/geo_monitoring/services/answers.py backend/app/geo_monitoring/services/competitor_analysis.py backend/app/geo_monitoring/services/source_analysis.py backend/app/geo_monitoring/services/dashboard.py backend/app/geo_monitoring/services/prompts.py backend/app/geo_monitoring/services/brands.py backend/app/geo_monitoring/services/analysis.py backend/app/geo_monitoring/services/evaluation_tags.py backend/app/geo_monitoring/services/domain_source_types.py backend/app/geo_monitoring/services/provider_brand_analysis.py backend/app/geo_monitoring/agents/nodes.py backend/app/geo_monitoring/api/conversations.py backend/app/geo_monitoring/repositories/runs.py backend/app/geo_monitoring/repositories/prompts.py backend/app/geo_monitoring/repositories/brands.py backend/app/geo_monitoring/repositories/answers.py backend/app/worker/actors/analysis.py backend/app/worker/actors/analytics_cache.py backend/tests/geo_monitoring backend/tests/worker/test_analysis_actor.py
git commit -m "refactor(readers): read observation facts only"
```

阶段 B gate：全仓旧表读点归零 grep 通过 + Task 5 专项回归通过；旧表仍在。

---

### Task 6：删除旧 ORM 模型并收敛脚本与测试

**文件：**

- Modify: `backend/app/geo_monitoring/models.py`（删除 `QueryTask`(532)、`Answer`(626)、`AnswerCitation`(695)、`AnswerBrandResult`(753)、`AnswerReasoning`(793)、`AnswerProviderBrandRanking`(813)、`BrandSentimentExtraction`(1037)、`BrandSentimentPhrase`(1102)；保留 `ProviderBatch`(473) 等）
- Modify: `backend/app/geo_monitoring/services/analysis.py`（删除 `PlatformAnalysis`(131)、`MetricSnapshot`(188)、`PromptCompetitiveness`(256)、`SourceStat`(300)；保留 `AgentExecution`(79)）
- Delete: `backend/app/geo_monitoring/services/observation_fact_backfill.py`、`backend/scripts/backfill_observation_facts.py`、`backend/scripts/verify_backfill_observation_facts.py`、`backend/scripts/audit_brand_directed_prompt_scope.py`、`backend/scripts/audit_period_fact_coverage.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`（`_soft_delete_run_cascade` :924-997 收敛，只软删 ProviderBatch/AgentExecution/新事实）
- Delete: `backend/tests/geo_monitoring/test_observation_fact_backfill.py`、`backend/tests/scripts/test_audit_period_fact_coverage.py`
- Modify: `backend/tests/geo_monitoring/test_models.py`、`test_expand_schema_compatibility.py`、`test_cutover_fact_authority.py`、`test_observation_models.py`、`test_fact_integrity.py`、`test_run_lifecycle.py`、`test_security.py`、`test_projects.py`（:15 的 `QueryTask` 导入移除；:337-452 的 QueryTask 种子用例与 cancel 状态断言 :377-379/:452 改为 Observation/Attempt 生命周期语义）、`backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py`（:21-35 的 legacy 模型导入、:143-167 的 QueryTask/Answer/AnswerBrandResult 种子、:225-239 的 MetricSnapshot/SourceStat/PromptCompetitiveness 查询断言全部改写为 Observation 事实种子与断言）、`backend/tests/geo_monitoring/reports/` 系列、`backend/tests/scripts/test_release_observability.py`

**接口：**

- Consumes: Task 2–5 收敛后的代码、`observation_factories.py` 事实种子。
- Produces: legacy ORM 类不存在；全仓 import 门禁通过；可部署态（代码不再引用旧表，旧表仍在库中）。

- [ ] **Step 1：写 import 门禁 RED 测试**

```python
LEGACY_MODEL_NAMES = ["QueryTask", "Answer", "AnswerCitation", "AnswerBrandResult",
                      "AnswerReasoning", "AnswerProviderBrandRanking",
                      "BrandSentimentExtraction", "BrandSentimentPhrase",
                      "PlatformAnalysis", "MetricSnapshot", "SourceStat", "PromptCompetitiveness"]


@pytest.mark.parametrize("name", LEGACY_MODEL_NAMES)
def test_legacy_orm_model_is_removed(name):
    from app.geo_monitoring import models as m, services.analysis as a
    assert not hasattr(m, name) and not hasattr(a, name)
```

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_models.py -k "legacy_orm"
```

- [ ] **Step 3：删除 ORM 类与级联收敛**

删除 `models.py` 8 个 legacy 类（含其 `__table_args__` 索引）与 `services/analysis.py` 4 个快照类；`_soft_delete_run_cascade` 中对应 ORM 的软删调用删除（`QueryTask`/`Answer`/`AnswerCitation`/`AnswerBrandResult`/`AnswerReasoning`/`AnswerProviderBrandRanking`/`BrandSentimentExtraction`/`BrandSentimentPhrase`/`PlatformAnalysis`/`MetricSnapshot`/`PromptCompetitiveness`/`SourceStat`），保留 `ProviderBatch`/`AgentExecution`/Observation 事实族。删除回填与审计服务/脚本。

- [ ] **Step 4：适配全部剩余测试**

按 `observation_factories.py` 种子改写仍引用 legacy 模型的用例（test_cutover_fact_authority.py 的 `forbid_legacy_fact_access` monkeypatch 改为断言模型不存在；test_security.py 中依赖 legacy 模型的用例改用事实模型；reports 系列测试种子同步；test_projects.py :337-452 的 QueryTask 生命周期用例改为 Observation/Attempt 生命周期；test_analysis_llm_degradation.py :143-167/:225-239 的 legacy 种子与快照断言改为 Observation 事实断言）。

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
grep -rn "QueryTask\|AnswerCitation\|AnswerBrandResult\|AnswerReasoning\|AnswerProviderBrandRanking\|BrandSentimentExtraction\|BrandSentimentPhrase\|MetricSnapshot\|PlatformAnalysis\|SourceStat\|PromptCompetitiveness" backend/app backend/scripts --include="*.py"
git diff --check
```

Expected: 完整回归零失败；`backend/app`+`backend/scripts` 无 legacy 模型符号（保留 `AgentExecution` 相关为允许项）；`observation_fact_backfill` 等已删文件不在 grep 结果内。

- [ ] **Step 5：授权后精确提交（由用户执行）**

```powershell
git add backend/app/geo_monitoring/models.py backend/app/geo_monitoring/services/analysis.py backend/app/geo_monitoring/services/observation_fact_backfill.py backend/app/geo_monitoring/services/runs.py backend/scripts backend/tests
git commit -m "refactor(models): remove legacy ORM models"
```

阶段 C gate：完整回归零失败 + import 门禁通过；此状态为可部署态（代码不再触碰旧表，旧表仍在库中）。

---

### Task 7：Contract 迁移 0031 与情感表重命名（含 ORM 同步与演练）

**文件：**

- Create: `backend/alembic/versions/20260805_0031-geo_monitoring_0031_legacy_schema_contract.py`
- Modify: `backend/app/geo_monitoring/observation_models.py`（`ObservationSentimentPhrase` → `BrandSentimentPhrase`，`__tablename__ = "geo_brand_sentiment_phrase"`）
- Modify: `backend/app/geo_monitoring/repositories/observations.py`、`backend/app/geo_monitoring/services/brand_sentiment.py`（类名引用同步）
- Modify: `backend/tests/geo_monitoring/test_expand_schema_compatibility.py`、`test_observation_models.py`、`test_brand_sentiment_analysis.py`
- Modify: `backend/tests/test_migration_baseline.py`（EXPECTED_MIGRATIONS :87-119 追加 0031 文件名，否则 `test_alembic_has_monitoring_migrations_in_order` :122-129 必然失败；head 断言 :136 改 `geo_monitoring_0031`）
- Modify: `backend/tests/test_migration_roundtrip.py`（`test_molizhishu_migration_on_postgresql` :357-360 的 geo_query_task 列断言删除——0031 后表不存在，`QUERY_TASK_PROVIDER_COLUMNS` :237-246 随删，仅保留 geo_monitor_run 列检查；integration 测试在 Step 5 演练环境验证）
- Modify: `Jenkinsfile`（`check_no_running_geo_tasks` :268-298 中 :277 的 `SELECT COUNT(*) FROM geo_query_task WHERE status = 'running'` 改按 `geo_monitor_run.collection_status` 或 Observation 活跃状态判定，或删除该检查项——0031 后查询不存在的表会报错并阻断部署）、`Jenkinsfile.prod`（同上 :339-372/:348，含 `is_deleted = false` 变体）
- Modify: `backend/tests/test_deployment_contract.py`（`assert_running_task_guard_queries_active_work` :41-50 的 `"geo_query_task WHERE status = 'running'"` 断言随守卫数据源变更同步；其余 `upgrade head` 相关断言 :86/:156/:400 不受影响）
- Modify: `scripts/init_geo_monitoring.sql`（空库全量建表 SQL 删除 12 张旧表 CREATE/索引 :197-461 与旧情感表名，按新 schema 生成，保证空库初始化结果与 head 迁移一致）

**接口：**

- Consumes: 设计 §3.1 删除清单与 §3.2 重命名定义、Task 6 可部署态。
- Produces: revision `geo_monitoring_0031`（down_revision=`geo_monitoring_0030_covering`）；`BrandSentimentPhrase` ORM 映射最终表名；迁移测试与演练证据。

- [ ] **Step 1：写迁移 RED 测试**

```python
def test_contract_migration_drops_only_legacy_tables():
    dropped, renamed = contract_0031_schema_changes()
    assert dropped == {
        "geo_answer_citation", "geo_answer_brand_result", "geo_answer_reasoning",
        "geo_answer_provider_brand_ranking", "geo_brand_sentiment_extraction",
        "geo_brand_sentiment_phrase", "geo_answer", "geo_query_task",
        "geo_metric_snapshot", "geo_platform_analysis", "geo_source_stat",
        "geo_prompt_competitiveness",
    }
    assert renamed == ("geo_observation_sentiment_phrase", "geo_brand_sentiment_phrase")


def test_surviving_tables_untouched_by_contract_migration():
    # 对比 0031 前后 metadata：存活表结构（列/约束/索引）完全一致
    assert surviving_table_ddl_equal(before_0031, after_0031)


def test_renamed_sentiment_table_keeps_columns_and_constraints():
    table = BrandSentimentPhrase.__table__
    assert table.name == "geo_brand_sentiment_phrase"
    assert {c.name for c in table.columns} == {"id", "observation_brand_id", "sentiment",
        "raw_phrase", "normalized_phrase", "evidence_text", "confidence",
        "extraction_model_provider", "extraction_model_name", "extraction_version"}
```

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_expand_schema_compatibility.py backend\tests\geo_monitoring\test_observation_models.py -k "contract or rename or surviving"
```

- [ ] **Step 3：实现 0031 迁移与 ORM 同步**

```python
revision = "geo_monitoring_0031"
down_revision = "geo_monitoring_0030_covering"


def upgrade() -> None:
    # L1
    op.drop_table("geo_answer_citation")
    op.drop_table("geo_answer_brand_result")
    op.drop_table("geo_answer_reasoning")
    op.drop_table("geo_answer_provider_brand_ranking")
    # L2
    op.drop_table("geo_brand_sentiment_extraction")
    op.drop_table("geo_brand_sentiment_phrase")  # 旧表，先删后重命名
    # L3
    op.drop_table("geo_answer")
    # L4
    op.drop_table("geo_query_task")
    # L5
    op.drop_table("geo_metric_snapshot")
    op.drop_table("geo_platform_analysis")
    op.drop_table("geo_source_stat")
    op.drop_table("geo_prompt_competitiveness")
    # 重命名：新情感表到最终名称
    op.rename_table("geo_observation_sentiment_phrase", "geo_brand_sentiment_phrase")


def downgrade() -> None:
    # 不恢复：数据已物理删除，downgrade 只重建空表结构（设计 §7）
    raise NotImplementedError("Contract migration is destructive; restore from backup")
```

ORM 同步：`observation_models.py` 中类改名 `BrandSentimentPhrase` 且 `__tablename__ = "geo_brand_sentiment_phrase"`（表名/类名同步改，其他列与约束不动）；`repositories/observations.py`、`brand_sentiment.py` 中类引用同步替换；`check` 约束/索引名称保留 `geo_observation_sentiment_phrase` 前缀（设计 §3.2 接受的偏差，注释说明）。

- [ ] **Step 4：运行 GREEN 与迁移检查**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_expand_schema_compatibility.py backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\test_migration_baseline.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
grep -rn "geo_query_task" Jenkinsfile Jenkinsfile.prod
```

Expected: 唯一 head 为 `geo_monitoring_0031`；离线 SQL 只含 §3.1 的 12 条 `DROP TABLE` + 1 条 `ALTER TABLE ... RENAME`，无存活表改动、无 `DROP ... CASCADE`、无新外键；`test_migration_baseline.py` 全绿（EXPECTED_MIGRATIONS 含 0031、唯一 head 断言通过）；grep 无命中（部署守卫不再引用 geo_query_task）；`test_migration_roundtrip.py` 的 geo_query_task 列断言已移除（PG integration 在 Step 5 演练环境复跑）；专项测试零失败。

- [ ] **Step 5：生产副本演练（需要 PostgreSQL 与授权）**

```powershell
# 在数据库副本或等价预发布环境（目标数据规模）
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
```

记录并核对：`information_schema` 中 12 张表的外键依赖顺序与设计 §3.1 一致；每张 DROP 的执行时间与 `pg_locks` 采样；总执行时间（3 次取稳定值）；升级前后表数量与 `pg_database_size`；演练后应用 smoke（新事实 Run 采集→分析→完整性→页面→报告）通过。发现未记录的 FK 依赖立即停止并修订设计 §3.1，不跳过顺序。

- [ ] **Step 6：授权后精确提交（由用户执行）**

```powershell
git add backend/alembic/versions/20260805_0031-geo_monitoring_0031_legacy_schema_contract.py backend/app/geo_monitoring/observation_models.py backend/app/geo_monitoring/repositories/observations.py backend/app/geo_monitoring/services/brand_sentiment.py backend/tests/geo_monitoring/test_expand_schema_compatibility.py backend/tests/geo_monitoring/test_observation_models.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py backend/tests/test_migration_baseline.py backend/tests/test_migration_roundtrip.py backend/tests/test_deployment_contract.py Jenkinsfile Jenkinsfile.prod scripts/init_geo_monitoring.sql
git commit -m "feat(contract): drop legacy tables and rename sentiment phrase table"
```

阶段 D gate：Task 7 测试 + 离线 SQL + 演练证据齐备；演练证据（时间/锁/SQL 文本）写入 Task 9 change-note。

---

### Task 8：目标环境执行 Contract 迁移（仅授权后）

**文件：**（无代码改动；执行与验证）

- Verify: `backend/alembic/versions/20260805_0031-geo_monitoring_0031_legacy_schema_contract.py`

**接口：**

- Consumes: Task 7 演练证据、设计 §6.1 全部门槛。
- Produces: 目标环境 12 表物理删除、情感表重命名、唯一 head `geo_monitoring_0031`。

- [ ] **Step 1：执行前复验门槛与备份**

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
# 目标环境：确认 §6.1 门槛证据（旧表读写归零、在途归零、备份完成）
```

- [ ] **Step 2：执行破坏性迁移**

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
```

Expected: 无报错；执行时间与演练量级一致；无长锁告警。

- [ ] **Step 3：执行后验证与 smoke**

```sql
-- 12 张旧表不存在
SELECT count(*) FROM information_schema.tables
WHERE table_schema = 'public' AND table_name IN (...12 张表名...);  -- = 0
-- 重命名表存在且结构正确
SELECT column_name FROM information_schema.columns
WHERE table_name = 'geo_brand_sentiment_phrase';  -- 10 列
```

应用 smoke：新建事实 Run 全链路（采集→分析→完整性→页面→报告→缓存失效）通过；`/ready` 正常；号段服务 `id_generator` ready。

- [ ] **Step 4：异常处理路径**

迁移或验证失败：**不执行 downgrade**，立即停止并记录现场；在演练环境复现、前向修复（新建修订迁移或代码修复）后重新评估；数据恢复走备份（§7 归档方式）。

---

### Task 9：专项文档、完整验证与最终交付

**文件：**

- Create: `docs/change-notes/legacy-schema-contract.md`
- Modify: `docs/采集任务生命周期说明.md`、`README.md`、`.env.example`（已在 Task 2 删除 `GEO_FACT_WRITE_ENABLED`，此处复核）
- Modify: `docs/geo-platform_schema.sql`（删除 12 张旧表定义与 `geo_observation_sentiment_phrase` 旧表名，按 0031 后实际 schema 更新；若为导出产物则重新导出）
- Modify: `docs/ER图.md`（删除旧表实体与关系 :111-136，保留存活表与 Observation 事实族关系）
- Modify: `docs/PostgreSQL远程建表操作文档_无需部署代码.md`（删除旧表清单与章节 :240-263/:487-828 相关段落，保留存活表与新情感表名）
- Verify only: `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`docs/change-notes/_integration-log.md`

**接口：**

- Consumes: Task 0–8 全部证据、设计 §3/§6/§7。
- Produces: 功能分支 change-note、生命周期/README/配置说明、最终完整验收证据；不修改两份总文档。

- [ ] **Step 1：写 change-note 与专项运行文档**

change-note 必须包含：

```markdown
# 旧 Schema Contract 物理清理变更

## 契约变化
- `/runs/{id}/query-tasks` 恒返回空列表（存根）；`/runs/{id}/retry-failed` 恒 no-op
- `/projects/{id}/conversation-questions/{prompt_id}/evaluation-tags` 数据源切换（契约不变）
- 删除 12 张旧表；`geo_observation_sentiment_phrase` 重命名为 `geo_brand_sentiment_phrase`
- 移除 `GEO_FACT_WRITE_ENABLED` 配置；新 Run 恒走 Observation 事实路径
- 调度器定时 Run（`_create_scheduled_run`）创建流程与手动 Run 对齐：冻结版本 + 品牌范围 + Observation 矩阵，删除 legacy `build_query_tasks`/provider batch 预建路径
- 部署守卫 `check_no_running_geo_tasks` 不再查询 `geo_query_task`（改 Observation/Run 状态判定）；空库全量建表 SQL 不再创建旧表
- 旧 schema 兼容写入/读取全部删除；仅含未回填旧 Run 的窗口返回 `unavailable`

## 发布边界
- 代码权威化（Task 2–6）可独立部署（旧表仍在）
- 0031 破坏性迁移（Task 7–8）：FK 依赖顺序、执行时间、锁影响、升级 SQL 演练证据
- 应用回滚边界：pre-Contract 应用以 GEO_FACT_WRITE_ENABLED=true 运行可读新事实；query-tasks/retry-failed 不可用；数据库 downgrade 不支持
- 旧表数据备份与归档方式、恢复演练说明

## 验证证据
- 完整回归、Alembic 离线 SQL、演练/生产执行记录、smoke 结果
```

生命周期文档删除旧/新 Run 双路由描述，只保留 Observation 单一路径；README/.env 删除开关说明，补充 0031 迁移顺序、备份与回滚边界。

- [ ] **Step 2：运行完整后端与迁移验证**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 完整回归零失败；唯一 head 为 `geo_monitoring_0031`；SQL 只含已验收的 DROP/RENAME。

- [ ] **Step 3：复验全仓旧表引用归零**

```powershell
grep -rn "geo_query_task\|geo_answer\|geo_metric_snapshot\|geo_source_stat\|geo_platform_analysis\|geo_prompt_competitiveness\|geo_brand_sentiment" backend/app backend/scripts --include="*.py"
grep -rn "geo_query_task\|geo_answer\|geo_metric_snapshot\|geo_platform_analysis\|geo_prompt_competitiveness\|geo_source_stat" Jenkinsfile Jenkinsfile.prod scripts/init_geo_monitoring.sql docs/geo-platform_schema.sql docs/ER图.md
```

Expected: 第一个 grep 无命中（`geo_brand_sentiment_phrase` 作为新最终表名仅出现在 ORM/迁移文件属于预期命中，人工复核区分）；第二个 grep 无命中（部署守卫、空库建表 SQL 与 schema/ER 文档均已随 Task 7–9 同步删除旧表引用）。

- [ ] **Step 4：同步 CodeGraph 并验证状态**

```powershell
codegraph status
codegraph sync
codegraph status
```

仅在根目录存在 `.codegraph/` 时执行；索引失败单独报告，不推翻已通过测试。

- [ ] **Step 5：最终范围审查和授权后精确提交（由用户执行）**

```powershell
git status --short
git diff --check
git add .env.example README.md "docs/采集任务生命周期说明.md" docs/change-notes/legacy-schema-contract.md docs/geo-platform_schema.sql docs/ER图.md "docs/PostgreSQL远程建表操作文档_无需部署代码.md"
git commit -m "docs(geo): document legacy schema contract cleanup"
```

确认没有修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`docs/change-notes/_integration-log.md`，也没有在 0031 之外追加删除迁移。

## 设计覆盖矩阵

| 设计要求 | 实施任务 |
| --- | --- |
| Contract 准入门槛（§6.1 八条） | Task 0、Task 8 Step 1 |
| 死代码清理前置（2026-08-04 清单） | Task 1 |
| 开关删除、create_run/调度器单一路径、query-tasks/retry-failed 存根 | Task 2 |
| legacy actor/回调/轮询/写点/ProviderBatch legacy 分支删除 | Task 3 |
| 分析写入权威化（nodes/brand_sentiment/快照写点） | Task 4 |
| 读取回退单一化（含 provider_brand_analysis 读链与仓库层 answers 整删）、evaluation-tags 数据源迁移、legacy-only 窗口 unavailable | Task 5 |
| 旧 ORM 删除、脚本删除、级联收敛、import 门禁 | Task 6 |
| 0031 迁移（12 DROP + 1 RENAME）、ORM 同步、演练 | Task 7 |
| 迁移测试适配（baseline EXPECTED_MIGRATIONS/head、roundtrip geo_query_task 列） | Task 7 |
| 部署守卫与空库建表 SQL 同步（Jenkinsfile×2、test_deployment_contract.py、init_geo_monitoring.sql） | Task 7 |
| 目标环境执行与验证、异常前向修复 | Task 8 |
| change-note、生命周期、README、完整回归、CodeGraph | Task 9 |
| schema/ER/建表文档同步（geo-platform_schema.sql、ER图、PostgreSQL 建表文档） | Task 9 |
| 情感表最终名称与约束保留 | Task 7（设计 §3.2） |
| 存活表零改动（ProviderBatch/AgentExecution/domain_source_type） | Task 6–7 门禁 |
| 回滚边界与备份归档 | Task 8 Step 4、Task 9 change-note |

## 执行完成后的交接

Contract 完成条件：12 张旧表在目标环境物理删除、情感表重命名生效、全仓无旧 schema 读写、完整回归零失败、change-note 与专项文档齐全。生产执行（Task 8）必须由用户逐项授权；所有 git commit 由用户本人执行。若演练或生产暴露设计 §3.1 未记录的外键依赖，先修订设计再继续，不跳过依赖顺序。
