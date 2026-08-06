# 旧 Schema Contract 物理清理设计（2026-08-05）

> 关联设计基线：`docs/superpowers/specs/2026-07-30-prompt-filter-unified-fact-model-design.md`（§6 旧表处置、§18.5 Contract、§20.2 最终态）
> 关联首次 Cutover 计划：`docs/superpowers/plans/2026-07-30-prompt-filter-unified-fact-model.md`（Task 19 交接）
> 关联前置清单：`docs/plans/2026-08-04-dead-code-cleanup-list.md`（死代码清理，未执行）

## 1. 背景与依据

首次 Cutover（Task 19）完成后进入 Stabilize 稳定观察期。依据 2026-07-30 计划「执行完成后的交接」与设计 §18.5，稳定期结束且满足 Contract 准入门槛后，必须**基于届时最新代码、Alembic head 和数据库实际依赖另写独立 Contract 计划**，不得恢复首次计划中旧版固定 `0031` 删除步骤。

当前事实（2026-08-05）：

- Alembic 唯一 head：`geo_monitoring_0030_covering`（迁移链 `0028 → 0029 → 0030 → 0030_covering`）。
- 2026-08-03 完整后端回归 **1870 passed / 249 skipped / 0 failed**（HEAD `d234018`）；PostgreSQL Gate D 五端点全部通过（overview 51.87ms、trends_year_daily 329.09ms、source 264.18ms、competitor 755.14ms、sentiment 614.03ms，均为 p95 冷查询）。
- 历史数据回填已交付（`scripts/backfill_observation_facts.py` + `observation_fact_backfill` 服务，项目 1/5/7/13 已迁移并按 Run 打 `fact_schema_version=1`）。
- API 全量功能验证报告（2026-08-04，168 用例）与死代码清理清单（2026-08-04）已产出；清理清单尚未执行。
- 用户确认稳定期已结束，授权编写本 Contract 设计/计划。

## 2. 目标与交付边界

**目标：** 物理删除 12 张旧事实/聚合表，把 `geo_observation_sentiment_phrase` 重命名为最终名称 `geo_brand_sentiment_phrase`，并删除全部旧 schema 写入、读取回退与兼容代码，使 Observation 新事实模型成为唯一事实来源。

**交付边界（本设计明确接受）：**

- 只删除 §3 列出的 12 张表；`geo_provider_batch`、`geo_agent_execution`、`geo_domain_source_type` 等存活表**不做任何结构改动**。
- 不把旧表数据迁移到任何新表——回填门禁已覆盖存量数据，Contract 阶段旧表数据随表物理删除；删除前必须备份并按 §7 留存归档方式。
- 不恢复任何旧查询/旧写入分支；旧 schema 非终态 Run、队列消息、ProviderBatch、回调窗口按 §6.1 门禁必须在执行前归零。
- 应用回滚边界：Contract 版本回滚到 pre-Contract 应用是**可接受但不默认**的路径（pre-Contract 应用已以 `GEO_FACT_WRITE_ENABLED=true` 运行时可继续读写新事实）；数据库 downgrade 不支持，回滚优先前向修复。
- `geo_observation_sentiment_phrase` 重命名前后都只允许一个新模型写入目标表名；旧 `geo_brand_sentiment_phrase` 必须先删除后重命名（同一迁移事务内）。

## 3. 最终 Schema 清单

### 3.1 删除（12 张，Alembic revision `geo_monitoring_0031`）

| 表 | 创建迁移 | 删除顺序层 | 被谁指向 |
| --- | --- | --- | --- |
| `geo_answer_citation` | 0002 | L1 | —（FK→answer） |
| `geo_answer_brand_result` | 0002 | L1 | —（FK→answer/brand） |
| `geo_answer_reasoning` | 0020 | L1 | —（FK→answer） |
| `geo_answer_provider_brand_ranking` | 0021 | L1 | —（FK→answer/brand） |
| `geo_brand_sentiment_extraction` | 0026 | L2 | —（FK→answer/project/run/prompt/brand） |
| `geo_brand_sentiment_phrase`（旧） | 0026 | L2 | —（FK→answer/project/run/prompt/brand） |
| `geo_answer` | 0002 | L3 | L1/L2 表 FK→answer（先删） |
| `geo_query_task` | 0001 | L4 | Answer FK→query_task（先删）；**无存活表指向** |
| `geo_metric_snapshot` | 0003 | L5 | —（FK→project/run/brand/prompt） |
| `geo_platform_analysis` | 0003 | L5 | —（FK→run/platform） |
| `geo_source_stat` | 0003 | L5 | —（FK→run） |
| `geo_prompt_competitiveness` | 0003 | L5 | —（FK→run/prompt/platform） |

**外键依赖事实（已核实）：** `geo_provider_batch` 的 FK 只有 `→ geo_monitor_run.id`（models.py:497），不存在指向 `geo_query_task` 的外键；`QueryTask.provider_batch_id → geo_provider_batch.id (SET NULL)` 是 QueryTask 侧外键（models.py:602），随 QueryTask 一并删除。`geo_monitor_schedule_execution_log.run_id → geo_monitor_run SET NULL` 指向存活表，不受影响。因此**存活表不存在指向被删表的外键**，drop 顺序仅在被删表内部按上述 L1→L5 排列即可；该顺序必须在演练环境用 `information_schema` 复核后执行（§6.5）。

### 3.2 重命名（1 张）

`geo_observation_sentiment_phrase` → `geo_brand_sentiment_phrase`（设计 §5.9 最终名称）。

- 同一迁移事务内：先 `DROP TABLE geo_brand_sentiment_phrase`（旧表），再 `ALTER TABLE geo_observation_sentiment_phrase RENAME TO geo_brand_sentiment_phrase`。
- ORM 同步（同一发布）：`ObservationSentimentPhrase` 类改名为 `BrandSentimentPhrase`，`__tablename__ = "geo_brand_sentiment_phrase"`；同步修改引用点（repositories/observations.py、services/brand_sentiment.py、测试）。
- 约束/索引名称保留 `geo_observation_sentiment_phrase` 前缀为接受的美观性偏差（不产生功能影响，不为此在 SQLite/PG 间制造不可移植的 rename_constraint）；唯一约束 `uq_geo_observation_sentiment_phrase_brand_sent_norm` 语义不变。
- 重命名不得改变列、检查约束、索引定义本身；`ck_geo_observation_sentiment_phrase_*` 两个 12 位范围检查与新表名下的事实 ID 语义一致（该表 id 与 observation_brand_id 均为 12 位事实 ID）。

### 3.3 保留（不触碰）

`geo_id_segment`、`geo_observation`、`geo_collection_attempt`、`geo_brand_identity`、`geo_brand_identity_alias`、`geo_run_brand_scope`、`geo_observation_brand`、`geo_observation_citation`、`geo_observation_sentiment_phrase`（重命名后）、`geo_observation_analysis_state`、`geo_platform_insight`、`geo_provider_batch`、`geo_agent_execution`、`geo_domain_source_type` 及核心域表（project/brand/prompt/run/platform/schedule/report 等）。`geo_agent_execution` 继续保存 Agent 执行审计（api/analysis.py 审计端点 + `_soft_delete_run_cascade` 级联软删）。

## 4. 代码收敛设计

### 4.1 新建 Run 权威化（开关删除）

`GEO_FACT_WRITE_ENABLED`（config.py:227，默认 `false`）是 Contract 前唯一的旧路径触发条件。Contract 删除该配置项（config.py、`.env.example`、配置测试），`create_run`（services/runs.py:469-584）删除 legacy 分支（:551-557 `run_repo.build_query_tasks` + :568 `create_provider_batches_for_run` legacy 传参），只保留 Observation 矩阵路径（:516-547）；删除分支内**不再调用 `create_provider_batches_for_run`**（ProviderBatch 由 `enqueue_run_observations` collection.py:757-841 在入队阶段创建，create_run 内调用会造成双建）。

**调度器必须一并改造**（初版「`execute_schedule_fire` 无需改动——开关删除后天然全部走新路径」与代码事实不符，已修订）：`_create_scheduled_run`（schedules.py:427-537）**无条件**调用 `build_query_tasks`（:504-510）+ `create_provider_batches_for_run`（:511-519）+ `_start_collection`（:533），且从不冻结 `fact_schema_version`（schedules.py 全文件无 observation/fact 引用）。开关删除后其仍走 legacy 路径，导致 §6.1 门槛 3/4 永不可达（调度周期内旧表读写无法归零、调度 Run 的 `fact_schema_version` 恒 NULL），且 Task 6 删除 QueryTask 模型后定时 Run 直接崩溃。改造为与 `create_run` 同语义：删除两处 legacy 调用，run 构造后冻结 `fact_schema_version`/`normalization_version`/`metric_version` + `freeze_run_brand_scope` + `create_observation_matrix`（参数参照 `create_run` 改造后），`_start_collection`（:533）改 `_start_observation_collection`。`retry_failed_tasks`（runs.py:1002-1053）删除 legacy QueryTask 更新逻辑，对事实 Run 保持 no-op 语义。

### 4.2 采集与回调权威化

- 删除 legacy actor `collect_query_task`（worker/actors/collection.py:16-27）与其 enqueue 入口 `_enqueue_individual_query_tasks`（collection.py:650-683，:682 `collect_query_task.send`）；保留 `collect_observation`（:31）与 `collect_provider_batch`（:43，Observation Run 复用）。
- 删除 `execute_query_task`（collection.py:736）；`execute_provider_batch`（:1235）保留，删除其 legacy QueryTask 分支。
- 删除 `_write_platform_answer_to_session`（collection.py:2689，写 Answer 及全部子表）与 legacy 回调链路 `_handle_molizhishu_legacy_query_task_callback`（:3747-3978）；`route_provider_result`（:3281）只保留 Observation/Attempt 分支。目标解析在 collection.py 内完成：`resolve_provider_target`（:3244）删除 legacy fallback（`find_query_task_by_molizhishu_ids` :3266-3277），只走 `find_attempt_by_provider_ids`（:3216）；`apply_legacy_query_task_result`（:3291）与 `find_query_task_by_molizhishu_ids`（:3476）整体删除。`api/provider_callbacks.py` 是薄封装（只调 `collection_service.handle_molizhishu_callback`，:54），无解析逻辑、无需改动。
- `services/provider_batches.py` 删除 legacy 分支与辅助：`build_batch_items_for_query_tasks`（:367-402）、`create_provider_batches_for_run` legacy else（:515-523）、`refresh_batch_counters` legacy else（:562-566）、`prepare_provider_batch_retry` legacy（:584-599）、`run_eligible_for_provider_batch_creation` legacy（:339-356），删除 `QueryTask` 导入（:13）；`repositories/provider_batches.py` 删除 `list_tasks_for_batch`（:37-45，内部 QueryTask 查询）。
- 停止监测 `stop_molizhishu_provider_tasks_for_run`（:4242，死代码）按清理清单删除。

### 4.3 分析写入权威化

- `agents/nodes.py` 删除 legacy 分析分支：`persist_deterministic_metrics`（:349-396）中 PlatformAnalysis/SourceStat/PromptCompetitiveness/MetricSnapshot 写入、`extract_brand_sentiment`（:572-627）legacy 分支、`persist_results`（:643-734）legacy 写入、`_upsert_run_comprehensive_rank_snapshots`（:1644，写 MetricSnapshot）。
- `services/brand_sentiment.py` 删除 `_upsert_extraction`（:309）、`_replace_phrases_for_answer`（:361）、`_save_metric_snapshot`（:446）、`_write_platform_metrics`（:493）legacy 写。
- 新 schema 分析路径（ObservationBrand/ObservationAnalysisState/ObservationSentimentPhrase/PlatformInsight）不做任何改动。

### 4.4 读取回退单一化

- `services/analysis_scope.py` 删除 legacy 回退：`resolve_metric_scope`（:80-134）/`resolve_history_scope`（:137-205）的 legacy 分支、`_window_has_legacy_analyzed`（:282-306）、`_daily_latest_scope`（:659-730）。删除后仅含 legacy（未回填）Run 的窗口由 ObservationScope 返回 `unavailable`，不静默回退。
- `conversations.py`（legacy Answer 读分支）、`dashboard.py`（legacy 分支与死代码块）删除 Answer/快照读取分支；`conversations.py` 的 `_answer_filter_conditions`（:153）/`_answers_base_query`（:204）仅被 `evaluation_tags.py` 导入，随其迁移一并删除。`competitor_analysis.py` 的 6 个死函数（:390/:562/:659/:744/:759/:1707）与 `source_analysis.py` 的 4 个死函数（:261/:576/:656/:712）已在 §4.7/Task 1 按清单 §3 删除（测试耦合项同步），此处**不重复**——仅处理仍存活的 legacy 分支：`source_analysis.py` `_load_source_stats`（:126）。
- `provider_brand_analysis.py` 删除 legacy Answer 读链（`_valid_answer_scope_conditions` :139-207、`_base_conditions` :210-240、`_ranking_joins` :242-246、`_count_query_tasks_missing_brand_snapshot` :256-326、`_count_valid_answers` :329-364、`_query_configured_brand_histogram` :397-491、`_query_unknown_brand_histogram` :493-559、`aggregate_all_observed_brand_rankings` :562-660（nodes.py `_upsert_run_comprehensive_rank_snapshots` 随 §4.3 删除后无存活调用方）、`_enrich_observed_provider_names` :766-797、`_build_provider_brand_rankings_from_scope` :979-1047 的 legacy AnalysisScope 分支 :1025-1047）与 `QueryTask`/`Answer`/`AnswerProviderBrandRanking` 导入（:43-47）；保留 Observation 路径（`aggregate_provider_brand_rankings` :874、`get_provider_brand_rankings` :1050、`get_provider_brand_ranking_trends` :1172、`_serialize_ranking_row` :798、`_provider_identity_ids` :825、`_resolve_configured_brand_ids_for_key` :1118、`_build_provider_brand_rankings_from_scope` ObservationScope 分支）。
- `domain_source_types.py` `_load_domain_samples`（:212-250）删除 legacy AnswerCitation/Answer/QueryTask 采样；`agents/nodes.py:1142-1187` legacy join 与 `_resolve_run_platform_codes`（:1749-1757）legacy 回退删除。
- `worker/actors/analytics_cache.py`（`_scope_has_molizhishu` :66-76 与 `_build_endpoint_payload` :79-172 的 AnalysisScope legacy 分支）warm actor 删除 legacy 分支，只预热 ObservationScope 缓存。
- `worker/actors/analysis.py` `maybe_enqueue_run_analysis`（:55-143）删除 in-progress QueryTask 查询（:85-98），改按 CollectionAttempt 判定运行中；删除 `QueryTask` 导入（:17）。
- **evaluation-tags**（`services/evaluation_tags.py`，Task 16 未切换的存活读取器）：`_load_prompt_answers`（:96-121）由 Answer 读取改为 Observation 读取（复用 `ObservationScope` + 答案正文归一化），`_cluster_by_rule`/`_match_tags` 聚类逻辑不变；`api/conversations.py:245` 注释随之更新。这是本设计中唯一的**行为迁移型功能**（对外契约不变，内部数据源切换），必须 RED 测试先行。
- `answers.py` 删除 `create_answer`（:470，仅测试引用）与 legacy 回退读取；`api/answers.py`、`api/conversations.py` 的 12 位 `answer_id` 契约不变。
- 仓库层收敛：`repositories/answers.py` **整模块删除**（只服务 Answer/AnswerBrandResult/AnswerCitation/AnswerReasoning/QueryTask，导入方 `services/answers.py`、`collection.py`、`source_analysis.py` 的引用随本任务与 §4.2 清除，删除前 grep 确认无残留）；`repositories/runs.py` 删除 `build_query_tasks`（:58-88）/`list_query_tasks`（:92-120）；`services/prompts.py` `delete_prompt`（:344-357）删除 `has_query_tasks` 守卫（:348，`repositories/prompts.py` :195-204 随之删除）；`services/brands.py` `delete_brand`（:191-198）删除 `has_answer_results` 守卫（:193，`repositories/brands.py` :147-156 随之删除）；`services/analysis.py` `load_run_context`（:477-573）中 Answer+QueryTask join（:530-550）换源为 Observation/Citation 读取（被 nodes.py `load_run_data` :271 调用，属新 schema 分析路径的输入加载，不可删只可换源）。

### 4.5 API 表面决策

- `GET /runs/{run_id}/query-tasks`（api/runs.py:112）与 `POST /runs/{run_id}/retry-failed`（:103）：**保留为存根**（query-tasks 恒返回 `items: [], total: 0`；retry-failed 对已无 legacy 任务的事实 Run 恒返回成功 no-op），避免前端联动与 API 文档变更。其内部 legacy 查询实现删除。
- `GET /projects/{id}/conversation-questions/{prompt_id}/evaluation-tags` 契约不变（数据源切换见 §4.4）。
- `POST /provider-callbacks/molizhishu` 契约不变（只解析 Attempt）。
- 其余聚合接口契约全部不变。

### 4.6 模型与脚本收敛

- `models.py` 删除 8 个 legacy 类：`QueryTask`(532)、`Answer`(626)、`AnswerCitation`(695)、`AnswerBrandResult`(753)、`AnswerReasoning`(793)、`AnswerProviderBrandRanking`(813)、`BrandSentimentExtraction`(1037)、`BrandSentimentPhrase`(1102)；`ProviderBatch`(473) **保留**——见 §3.3。
- `services/analysis.py` 删除 4 个快照类：`PlatformAnalysis`(131)、`MetricSnapshot`(188)、`PromptCompetitiveness`(256)、`SourceStat`(300)；**保留 `AgentExecution`**(79)。
- 删除 legacy 服务/脚本：`observation_fact_backfill.py`、`backfill_observation_facts.py`、`verify_backfill_observation_facts.py`、`provider_brand_backfill.py`、`backfill_provider_brand_rankings.py`、`backfill_brand_comprehensive_rank.py`、`audit_brand_directed_prompt_scope.py`（读 QueryTask）、`audit_period_fact_coverage.py`（读 MetricSnapshot）。
- 保留：`release_observability.py`（只读 ProviderBatch，存活表）、`benchmark_observation_metrics.py`、`validate_observation_fact_import.py`、`warm_analytics_cache.py`、smoke 系列。
- `_soft_delete_run_cascade`（runs.py:924-997）删除对已删模型的级联调用，只保留 ProviderBatch/AgentExecution/新事实的软删。

### 4.7 死代码清理前置

执行 `docs/plans/2026-08-04-dead-code-cleanup-list.md` 全部清单（§1 整模块、§2 dashboard 遗留块、§3 零引用函数、§4 F401），作为 Contract 的 Task 1。清理与 §4.1-§4.6 重叠的部分（如 `trend_realtime.py`、`create_answer`、`count_query_tasks`）由 Contract 任务统一处理，清单中注明去重。

## 5. 测试收敛

- 新增/改写测试按 §4 各功能点 RED→GREEN；重点：create_run 无开关单一路径、query-tasks 存根、evaluation-tags Observation 数据源、回调只解析 Attempt、legacy 窗口返回 `unavailable`。
- 删除 legacy 专属测试：`test_trend_realtime.py`、`test_provider_brand_backfill.py`、`test_brand_comprehensive_rank_backfill.py`、`test_observation_fact_backfill.py`、`test_audit_period_fact_coverage.py` 及引用已删脚本的测试。
- 适配 ~30 个仍引用 legacy 模型的测试文件（2026-07-30 计划 Task 19 已列基线；种子改用 `observation_factories.py`），最终完整回归必须零失败。
- `test_cutover_fact_authority.py` 的「新 Run 禁读旧表」monkeypatch 门禁保留并强化为「全仓 import 即失败」（legacy 模型删除后自动生效）。

## 6. 破坏性迁移与门禁

### 6.1 Contract 准入门槛（Task 0 验证，全部满足才可执行迁移）

1. 最新 HEAD 完整后端回归零失败；Alembic 唯一 head。
2. 目标环境已运行若干完整新事实 Run，采集→分析→完整性→查询→报告验收通过。
3. **旧表生产读写归零**：代码搜索 + 应用遥测（日志/慢查询）+ 数据库访问监控（`pg_stat_statements` 或等价）证明 12 张旧表连续一个完整调度周期无 SELECT/INSERT/UPDATE/DELETE。
4. 旧 schema 非终态 Run、队列消息、ProviderBatch、轮询任务、可到达回调窗口全部归零；`MonitorRun` 中 `fact_schema_version IS NULL` 或 `fact_integrity_status != 'passed'` 的 Run 数量为 0（回填门禁）。
5. 已备份数据库与报告目录；旧数据保留/归档/恢复方式已明确并获确认。
6. 删除迁移已在生产数据库副本或等价预发布环境验证：FK 依赖顺序、执行时间、锁影响、升级 SQL（§6.5）。
7. 回滚方案不再依赖旧表（§7）。
8. 获得明确的生产破坏性变更授权。

### 6.2 阶段门禁

| 阶段 | 包含任务 | 进入下一阶段必要证据 |
| --- | --- | --- |
| A. 代码权威化（写路径） | Task 2–4 | 全仓无旧表写点（grep 门禁）、专项回归通过、旧表仍在 |
| B. 读取单一化 | Task 5 | 全仓无旧表读点（含 evaluation-tags 切换）、专项回归通过 |
| C. 模型/测试/脚本收敛 | Task 6 | 全仓 import 门禁通过（legacy 模型不存在）、完整回归零失败、可部署态（旧表仍在） |
| D. 破坏性迁移 0031 | Task 7–8 | 演练证据（§6.5）、§6.1 全部门槛、授权执行 |
| E. 文档与交付 | Task 9 | change-note、生命周期/README/.env、完整回归、CodeGraph 同步 |

### 6.3 迁移设计（`geo_monitoring_0031`）

```python
revision = "geo_monitoring_0031"
down_revision = "geo_monitoring_0030_covering"
```

单迁移内（PG 默认单事务；SQLite 离线 SQL 同构）：

1. `DROP TABLE` 顺序 L1→L5（§3.1），每条 `op.drop_table` 显式列出，不允许 `op.execute("DROP ... CASCADE")`。
2. `DROP TABLE geo_brand_sentiment_phrase`（旧表）后 `op.rename_table("geo_observation_sentiment_phrase", "geo_brand_sentiment_phrase")`。
3. 禁止：删除/重命名存活表或列、新增外键、回填、identity/sequence/`nextval`。

迁移测试断言：`upgrade head --sql` 中仅含上述 DROP/RENAME；存活表全部完整；重命名后 `geo_brand_sentiment_phrase` 的列、检查约束、索引定义与 0029 创建的 `geo_observation_sentiment_phrase` 一致；`alembic_version` 唯一 head 为 `geo_monitoring_0031`。

### 6.4 演练（Task 7，生产副本或等价预发布环境）

- 对生产数据库副本执行 `alembic upgrade head`，记录：总执行时间、每张 DROP 的执行时间与锁类型/锁等待、`pg_locks` 采样、升级前后表数量与 `pg_database_size`。
- `information_schema` 复核 FK 依赖顺序与 §3.1 一致；若发现未记录的 FK，停止并修订本设计 §3.1，不跳过顺序。
- 演练环境重复 3 次取稳定值；演练前后应用 smoke（新事实 Run 全链路）不受影响。
- 演练结果（时间、锁、SQL 文本）写入 change-note 证据。

### 6.5 生产执行（Task 8，仅授权后）

1. 执行前再次确认 §6.1 门槛证据（尤其是旧表读写归零与在途归零）。
2. `pg_dump` 或等价备份后执行 `alembic upgrade head`。
3. 执行后验证：12 表不存在、重命名表存在、唯一 head、应用 smoke（新事实 Run 采集/分析/完整性/页面/报告）、缓存失效正常。
4. 异常时**不执行 downgrade**（数据已物理删除），优先前向修复；演练环境保留作为修复验证场。

## 7. 回滚与数据保留

- **不默认数据库 downgrade**：0031 为破坏性迁移，downgrade 恢复的只是空表结构，不恢复数据。
- 应用回滚（到 pre-Contract 版本）：可行但有限制——pre-Contract 应用以 `GEO_FACT_WRITE_ENABLED=true` 部署时，新 Run 仍写新事实、读取器仍读新事实；但 `query-tasks`/`retry-failed` 会因表缺失而失败（已改为存根的旧应用版本无此问题，故回滚目标限定为本次发布的紧邻前版本），且 legacy 回退读取器对 legacy-only 窗口会报错。回滚边界写入 change-note。
- 数据保留：迁移前备份 + 归档说明（备份文件保留期、恢复演练方式）；旧表数据不再提供在线查询路径，审计历史以备份为准。

## 8. 验证范围

- 每阶段专项测试 + 完整后端回归零失败；`git diff --check` 干净。
- 迁移：`alembic heads` 唯一 `geo_monitoring_0031`；`upgrade head --sql` 内容断言；演练环境执行时间/锁影响证据。
- 门禁 grep：全仓（backend/app + backend/scripts + backend/tests 之外的引用面）对 12 表名与 9 个 legacy 类名的引用为 0。
- `codegraph status/sync/status` 在源码验收后执行（根目录存在 `.codegraph/` 时）。
- 所有后端命令使用 `backend\.venv\Scripts\*.exe`；自动化测试不连接真实平台。

## 9. 不做的事（本设计明确排除）

- 不做 Observation 到旧表的镜像/双写；不保留任何 legacy fallback 分支作为「保险」。
- 不修改首次 Cutover 已验收的指标口径（§7 设计）与版本 cohort 语义。
- 不重排 `geo_id_segment` 号段、不重置 `ID_SEGMENT_NAMESPACE`、不回收已分配 ID。
- 不触碰 `geo_provider_batch`/`geo_agent_execution`/`geo_domain_source_type` 结构与行为。
- 不直接修改两份总文档与 `_integration-log.md`（当前非集成分支）；契约变化写入新 change-note。
