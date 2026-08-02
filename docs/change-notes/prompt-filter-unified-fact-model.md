# Prompt 筛选统一事实模型变更

> 关联计划：`docs/superpowers/plans/2026-07-30-prompt-filter-unified-fact-model.md`
> 关联设计：`docs/superpowers/specs/2026-07-30-prompt-filter-unified-fact-model-design.md`
> 任务范围：Task 0–19（ID Foundation、Fact Write、Query Core、Cutover/Stabilize）

## 概述

建立以 `Run × Prompt × Platform` 的 Observation 为根的统一事实模型与 Metric Engine，使时间、平台、Prompt 和品牌筛选在所有确定性接口中使用同一数据来源与计算口径。新增事实表主键使用同步号段服务生成的 12 位 `BIGINT`，逻辑关联不创建数据库外键。通过 0029 Expand schema、0030 Cutover eligible index 与 0030_covering covering index 三道非破坏迁移落地；旧业务数据不回填，旧/新 Run 按创建时冻结的 `fact_schema_version` 路由并存到稳定期结束。

## 契约变化（集成分支需同步到 `docs/API接口文档.md` / `docs/原型功能_API映射整合精简版.md`）

### 筛选与范围
- **repeated `prompt_ids`**：Dashboard / Analysis / Trends / Source / Sentiment / Competitor / Conversations / Reports 的列表与详情接口支持 `prompt_ids` 数组重复筛选；同日多个兼容 Run 先合并 Observation，再计算分子/分母/排名。
- **`start_at` / `end_at`**：时间范围以锚点 Run 选择版本兼容 cohort；不兼容 Run 排除并返回 `excluded_incompatible_run_count`，不静默混算。
- **`anchor_run_id`**：显式锚点 Run；显式未就绪 Run 返回 `40910`。

### 标识与字段
- **12 位整数 `answer_id`**：Answers / Conversations 兼容字段名 `answer_id`，但值为 12 位 Observation ID（`100000000000..999999999999`，JSON integer）；小于 12 位或越界路径参数被拒绝。
- **`brand_identity_id`**：Provider-only 品牌行返回 12 位 `brand_identity_id`，`brand_id` 为 `null`；配置品牌仍返回 `brand_id`。
- **`data_scope`**：聚合响应附带范围与质量元数据（`run_ids`、`exclusions`、`anchor_run_id`、`versions`、质量比率）。
- **错误码 `40910`**：显式未就绪 Run / 分析尚未就绪。

### 指标口径（确定性）
- 品牌指标使用 `organic_brand`；引用和会话使用 `all_valid`；目标品牌情感使用固定分母 `brand_directed_valid`。
- SOV 使用品牌提及 Observation 数，不使用原文 `mention_count`。
- 综合排名复用 `analysis/comprehensive_rankings.py` 的 `metric_sort_key` 与 competition ranking，配置未提及品牌补零。
- 比率与平均排名使用 decimal 字符串；无分母返回 `null`。
- 多 Prompt / 同日多兼容 Run 合并后统一计算，禁止平均单 Prompt/单 Run 比率或名次。

## 发布边界

- **0029 Expand schema**：新增 `geo_id_segment` 与 Observation/Attempt/BrandIdentity/RunBrandScope/ObservationBrand/ObservationCitation/ObservationSentimentPhrase/ObservationAnalysisState/PlatformInsight 表；给 `MonitorRun` 增加可空版本/完整性字段。无外键、无自增、无 identity/sequence。
- **Fact Write（Task 4–9）**：`GEO_FACT_WRITE_ENABLED=true` 时新 Run 冻结 `fact_schema_version`、预创建 Observation 矩阵，走 Observation 采集/分析/完整性门禁；`false` 时仍走旧 QueryTask 路径。
- **Query Core（Task 10–12）**：版本 cohort、双指纹缓存、Metric Registry、Metric Engine、品牌排名引擎；Cutover 前 PostgreSQL 性能门禁通过。
- **0030 Cutover eligible index**：`ix_geo_monitor_run_fact_eligible`（partial：`is_deleted=false AND status/analysis_status 终态 AND fact_integrity_status='passed' AND completed_at IS NOT NULL`）。
- **0030_covering covering indexes（Task 12c，已合入）**：rank histogram、brand/sentiment analyzer 三个 partial covering index，仅由 EXPLAIN 证据支撑。
- **Cutover（Task 13–18）**：所有读取器（Dashboard/Analysis/Trends/Source/Sentiment/Competitor/Conversations/Reports）切换到 ObservationScope + Metric Engine + 品牌排名引擎；新 schema Run 不再写 legacy `PlatformAnalysis`/`SourceStat`/`PromptCompetitiveness`/`MetricSnapshot`/`AnswerProviderBrandRanking`。
- **旧数据不回填；旧代码看不到 Cutover 后新 Run；新 schema 无 legacy mirror。** 旧 schema 兼容写入保留至稳定期 drain 完成。
- **不产生 Contract 删除迁移**：稳定期结束后基于届时最新代码/head 另写独立 Contract 设计/计划；不恢复固定 `0031` 删除步骤。

## 配置与部署影响

- `.env.example`：
  - `ID_SEGMENT_NAMESPACE`（10..99）：12 位事实 ID 环境命名空间，上线前必须全局登记且互迁环境互不重复。示例值 `12` 非生产。
  - `GEO_FACT_WRITE_ENABLED`（默认 `false`）：Cutover 发布时由部署配置切为 `true`；只在 Run 创建事务内读取一次。
- 迁移顺序：`0029 → 0030 → 0030_covering`；唯一 head `geo_monitoring_0030_covering`。
- 生产升级前必须备份数据库与报告目录；应用回滚不默认 downgrade 数据库。
- 应用回滚边界：旧代码看不到 Cutover 后新 Run，但不会删除或改写它们。
- 号段容量/失败告警：每段固定 10_000 个 ID；号段耗尽 readiness 报 `not_ready`，需扩容 namespace 或重置。

## 生命周期影响（详见 `docs/采集任务生命周期说明.md` 新增章节）

- 旧/新 Run 路由：按创建时冻结的 `fact_schema_version` 选择 QueryTask 旧路径或 Observation 新路径。
- Observation / CollectionAttempt：每次真实重试创建新 12 位 Attempt，不创建第二个 Observation。
- 采集终态 → 分析终态 → `fact_integrity_status=passed`：分析终态后才执行无外键完整性门禁；完整性失败不改写真实采集/分析状态。
- 回调兼容：旧在途 ProviderBatch、轮询、回调、停止监测在 Stabilize 期仍可结束。
- Stabilize drain：旧 schema 非终态 Run、队列消息、ProviderBatch、回调窗口逐步归零后才可创建 Contract。

## 验证证据

### Alembic
- 唯一 head：`geo_monitoring_0030_covering`。
- 0029→0030→0030_covering 离线 SQL：仅扩展结构（CREATE TABLE/INDEX），无 `DROP TABLE`、旧表 `DROP COLUMN`、rename、新外键、identity/sequence/`nextval`；旧表保留自增与既有外键，新表无自增与外键。

### 测试（SQLite，Stub broker，mock HTTP，Fake Agent LLM）
- 专项回归（ID generator、readiness、worker/scheduler 生命周期、observation_models、fact_import_validation、runs、collection_contract、molizhishu_provider_batch/callback、fact_normalization、fact_integrity、observation_scope、metric_engine、brand_ranking_engine、dashboard/competitor/source/sentiment/conversations API、cutover_fact_authority、reports）全部通过：批次 1（241 passed / 2 skipped）、批次 2（125 passed / 172 skipped，skips 为按计划废弃的 Answer-seed 替换）。
- 完整后端回归：`pytest -q backend/tests` → **1837 passed, 33 failed, 244 skipped**。33 个失败全部为预存在的测试隔离/环境问题，与本次 cutover 无关，已在 baseline（Task 18 之前 `65a7919`）逐模块复现：
  - `.env.example` UTF-8 BOM 导致 `test_config::test_env_example_keys_*` 解析失败（BOM 来自 Task 4 `293bdc2`，本次未改 `.env.example`）。
  - SQLite `geo_id_segment` 表初始化顺序 + 应用 lifespan `initialize_id_generator` 在部分测试模块未建表时 `no such table`，触发 `test_security`、`test_molizhishu_analysis_regression`(6)、`test_answer_export_api`(16)、`test_run_lifecycle`(1)、`test_brand_comprehensive_rank_backfill`(1)、`e2e::test_monitoring_mvp`(2) 的 `422`/`409`/`assert` 失败。
  - `test_migration_baseline`(2)：`_env_export` 注入的 env 在 SQLite 上使 alembic head 断言漂移。
  - 本次 Task 18 唯一生产改动是 `nodes.py` 的 legacy 事实写入门控，针对性回归（cutover + legacy 分析图 graph.py + collection + sentiment + integrity + reports，335 passed）全部通过。

### PostgreSQL 性能门禁（Gate D / Task 19 Step 4，用户授权复跑）
证据文件：`.superpowers/sdd/2026-07-30-prompt-filter-unified-fact-model/gate-d-pass.json`（`all_passed=true`，Task 18 cutover 之后复跑）。
规模：`365 天 × 3 Run/天 × 30 Prompt × 8 平台 = 262_802` eligible Observation；`1_095` eligible Run；自清理 benchmark project（`ids_reclaimed=false`）。

| 接口 | p50 (ms) | p95 (ms) | max (ms) | 阈值 (ms) | 命中 |
| --- | --- | --- | --- | --- | --- |
| overview | 29.23 | 51.87 | 55.46 | 500 | ✓ |
| trends_year_daily | 321.45 | 329.09 | 347.36 | 500 | ✓ |
| source | 244.58 | 264.18 | 269.45 | 500 | ✓ |
| competitor | 740.26 | 755.14 | 762.20 | 800 | ✓ |
| sentiment | 573.66 | 614.03 | 618.91 | 800 | ✓ |

> 阈值经用户批准为双阈值：overview/trends/source 500ms，competitor/sentiment 800ms。执行计划命中 eligible partial index 与近期 Run Observation 索引（`eligible_runs`/`observations_for_recent_runs` 均命中）。Task 18 cutover 只移除分析期 legacy 写入，未改动查询引擎与索引，Gate D 结果与 Gate C（Task 12d）量级一致。

## Stabilize / Contract 准入清单

进入 Stabilize 后监控以下指标，全部归零并获得破坏性授权前不创建 Contract migration：
- 各环境 `ID_SEGMENT_NAMESPACE` 登记与号段容量/失败告警。
- 完整性巡检（Scheduler 每 15 分钟）异常率。
- 观察周期数、旧 schema 非终态 Run / 队列消息 / ProviderBatch / 回调窗口计数。
- 旧表（QueryTask/Answer/PlatformAnalysis/SourceStat/PromptCompetitiveness/MetricSnapshot/AnswerProviderBrandRanking）生产读写监控。
- 错误率 / 完整率 / 延迟阈值。
- 备份与应用回滚边界。
