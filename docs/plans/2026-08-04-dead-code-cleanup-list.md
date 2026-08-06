# 死代码清理清单（2026-08-04）

> 用途：接口功能验证通过后统一清理。本文只列死代码与清理注意事项，不修改任何代码。
> 检测方法：AST 零引用扫描（`backend/app` + `backend/scripts`，引用图含 `backend/tests`、`backend/alembic`）+ ruff F401 + 全仓 grep（含字符串/注释/测试）交叉核验；**全部候选均经人工确认**。
> 误报控制：router / dramatiq actor / alembic 迁移 / 框架按名回调（middleware）已自动排除并单独列出（§5）。

## 一、整模块死代码（3 个，可直接删文件）

| 模块 | 证据 | 备注 |
| --- | --- | --- |
| `backend/app/geo_monitoring/reports/oss_login_crypto.py` | 全仓（含 tests）零 import；实际加密统一走 `app.core.oss_login_crypto`（[config.py:707](../../backend/app/core/config.py#L707)、[oss_client.py:140](../../backend/app/geo_monitoring/reports/oss_client.py#L140)） | 与 core 版本重复 |
| `backend/app/geo_monitoring/repositories/base.py` | 无任何模块 import 它（repositories 其余模块均被 `from app.geo_monitoring.repositories import X` 引用） | 仓库层无基类消费者 |
| `backend/app/geo_monitoring/services/trend_realtime.py` | 仅自身测试 `test_trend_realtime.py` 引用；[dashboard.py:79](../../backend/app/geo_monitoring/services/dashboard.py#L79) 只有一条说明注释 | overall 实时重算已被 observation readers 取代；**删除时连 `backend/tests/geo_monitoring/test_trend_realtime.py` 一起删** |

## 二、`services/dashboard.py` 遗留死代码块（重构后最大残留）

以下函数**全仓零调用方**（AST + grep 双重确认）。删除后建议重跑扫描器清级联（见 §6 方法）。

**旧趋势链路（读 MetricSnapshot / PlatformAnalysis 快照的实现）：**

- `_run_dates_map` (133)、`_load_run_completed_at` (137)、`_load_brand_name_map` (166)、`_normalize_trend_platform_codes` (210)
- `_build_per_platform_brand_trend_page` (218)、`_build_overall_trend_page` (256)
- `_build_precomputed_overall_trend_page` (607)、`_build_multi_platform_combo_trend_page` (666)、`_trend_page_with_scope` (851)

**旧概览 / 分析 payload 实现：**

- `_platform_analysis_payload` (989)、`_aggregated_platform_analysis_payload` (1286)、`_platform_payload_from_answer_summary` (1358)
- `_metric_snapshot_payload` (1406)、`_aggregate_metric_snapshots` (1528)
- `_unrecoverable_history_run_ids` (1128)、`_raise_unrecoverable_history` (1152)（[competitor_analysis.py:53](../../backend/app/geo_monitoring/services/competitor_analysis.py#L53) 的 import 已被 ruff F401 标记为死导入）
- `_resolve_platform_codes` (1778)、`_load_platform_comprehensive_ranks` (1798)、`_extract_extended_kpis_from_competitor_data` (1841)
- `_load_overview_answers` (1869)、`_summary_from_filtered_answers` (1932)、`_summary_to_kpis_payload` (2050)

**级联死代码（只被上述死函数调用，先删上面再删这些）：**

- `_snapshot_trend_payload` (177)、`_resolve_overall_rank_score_decay_factors` (394)
- `_resolve_precomputed_baseline_metadata` (453)、`_precomputed_trend_conditions` (576)、`_select_precomputed_trend_candidates` (551)

> dashboard.py 顶部未使用导入（`to_snapshot_metric_code`、`resolve_history_scope`、`resolve_metric_scope`，ruff F401）会随本块删除自动消除。

## 三、其他零引用函数（按模块分组，行号为当前分支）

### backend/app/core/
- [logging.py:86](../../backend/app/core/logging.py#L86) `log_context`、[:219](../../backend/app/core/logging.py#L219) `timed_log`（其余 logging 函数均被引用）
- [response.py:54](../../backend/app/core/response.py#L54) `PageData`（`success`/`paginate`/`fail` 均不使用它）
- [timestamp_migration.py:38](../../backend/app/core/timestamp_migration.py#L38) `alter_timestamp_to_timestamptz_sql`、[:80](../../backend/app/core/timestamp_migration.py#L80) `list_timestamp_without_tz_columns`、[:103](../../backend/app/core/timestamp_migration.py#L103) `convert_timestamptz_columns`（时区迁移文档已删除，函数为遗留）

### backend/app/geo_monitoring/adapters/
- [key_pool.py:35](../../backend/app/geo_monitoring/adapters/key_pool.py#L35) `RedisClient.expire` —— **测试引用**（`adapters/conftest.py`、`test_brand_directed_prompt_scope_audit.py`），删除需同步改测试

### backend/app/geo_monitoring/analysis/
- [public_metrics.py:47](../../backend/app/geo_monitoring/analysis/public_metrics.py#L47) `is_competitor_metric_code`

### backend/app/geo_monitoring/api/
- [analysis.py:91](../../backend/app/geo_monitoring/api/analysis.py#L91) `_platform_analysis_payload`（与 dashboard.py:989 同名各自定义，均无调用；测试里只有注释提及）

### backend/app/geo_monitoring/reports/
- [renderer.py:49](../../backend/app/geo_monitoring/reports/renderer.py#L49) `html_escape`
- [storage.py:236](../../backend/app/geo_monitoring/reports/storage.py#L236) `mark_report_retained`

### backend/app/geo_monitoring/repositories/
- [answers.py:25](../../backend/app/geo_monitoring/repositories/answers.py#L25) `list_by_ids`、[:132](../../backend/app/geo_monitoring/repositories/answers.py#L132) `list_references_by_answer_ids`
- [observations.py:67](../../backend/app/geo_monitoring/repositories/observations.py#L67) `count_attempts`
- [runs.py:124](../../backend/app/geo_monitoring/repositories/runs.py#L124) `count_runs`、[:129](../../backend/app/geo_monitoring/repositories/runs.py#L129) `count_query_tasks` —— **测试引用**（`observation_factories.py`）

### backend/app/geo_monitoring/schemas.py（8 个未引用的响应模型类）
- [:88](../../backend/app/geo_monitoring/schemas.py#L88) `CollectionSource`、[:638](../../backend/app/geo_monitoring/schemas.py#L638) `AiBrandWordsGenerateOut`、[:674](../../backend/app/geo_monitoring/schemas.py#L674) `AiCompetitorsGenerateOut`、[:795](../../backend/app/geo_monitoring/schemas.py#L795) `AiQuestionsGenerateOut`
- [:1437](../../backend/app/geo_monitoring/schemas.py#L1437) `ConversationQuestionRead`、[:1630](../../backend/app/geo_monitoring/schemas.py#L1630) `SourceAnalysisOut`、[:1648](../../backend/app/geo_monitoring/schemas.py#L1648) `BrandSentimentOverviewRead`、[:1687](../../backend/app/geo_monitoring/schemas.py#L1687) `SourceUrlAnalysisRead`

### backend/app/geo_monitoring/services/
- [answers.py:470](../../backend/app/geo_monitoring/services/answers.py#L470) `create_answer`
- [collection.py:2290](../../backend/app/geo_monitoring/services/collection.py#L2290) `_increment_provider_batch_poll_count`（轮询已改走 `_record_provider_batch_poll`）、[:2588](../../backend/app/geo_monitoring/services/collection.py#L2588) `_persist_success`、[:4242](../../backend/app/geo_monitoring/services/collection.py#L4242) `stop_molizhishu_provider_tasks_for_run` —— **测试 monkeypatch 引用**（`test_run_lifecycle.py:425`、`test_stop_monitoring.py:219`）；当前 stop 流程走 `collect_molizhishu_run_stop_targets` + `schedule_molizhishu_provider_stop`，此函数为重构遗留
- [competitor_analysis.py:390](../../backend/app/geo_monitoring/services/competitor_analysis.py#L390) `_load_platform_analyses`、[:562](../../backend/app/geo_monitoring/services/competitor_analysis.py#L562) `_aggregate_platform_analyses` —— **测试引用**、[:659](../../backend/app/geo_monitoring/services/competitor_analysis.py#L659) `_load_answers` —— **测试引用**、[:744](../../backend/app/geo_monitoring/services/competitor_analysis.py#L744) `_aggregate_top1_kpi`、[:759](../../backend/app/geo_monitoring/services/competitor_analysis.py#L759) `_compute_top1_rate_from_answers`、[:1707](../../backend/app/geo_monitoring/services/competitor_analysis.py#L1707) `_build_metric_item`
- [competitor_scope.py:13](../../backend/app/geo_monitoring/services/competitor_scope.py#L13) `_MentionLike`
- [conversations.py:361](../../backend/app/geo_monitoring/services/conversations.py#L361) `_count_prompt_answers`、[:392](../../backend/app/geo_monitoring/services/conversations.py#L392) `_load_prompt_answers_page`、[:437](../../backend/app/geo_monitoring/services/conversations.py#L437) `_load_prompt_summary_answers`、[:529](../../backend/app/geo_monitoring/services/conversations.py#L529) `_target_brand_result`、[:536](../../backend/app/geo_monitoring/services/conversations.py#L536) `_is_answer_valid`、[:1561](../../backend/app/geo_monitoring/services/conversations.py#L1561) `_count_matching_answer_records`、[:1594](../../backend/app/geo_monitoring/services/conversations.py#L1594) `_load_matching_answer_records_page`、[:1697](../../backend/app/geo_monitoring/services/conversations.py#L1697) `_serialize_conversation_record`、[:1970](../../backend/app/geo_monitoring/services/conversations.py#L1970) `_serialize_answer_detail`
- [metric_engine.py:673](../../backend/app/geo_monitoring/services/metric_engine.py#L673) `_sql_brand_metric`、[:827](../../backend/app/geo_monitoring/services/metric_engine.py#L827) `_sql_brand_stats`、[:942](../../backend/app/geo_monitoring/services/metric_engine.py#L942) `_sql_brand_day_stats`、[:1433](../../backend/app/geo_monitoring/services/metric_engine.py#L1433) `sql_organic_count`（同模块 `sql_rank_histograms` 是活的，勿删）
- [provider_batches.py:624](../../backend/app/geo_monitoring/services/provider_batches.py#L624) `batch_idempotency_key`（幂等键已改为列字段，不再由函数生成）
- [provider_brand_analysis.py:248](../../backend/app/geo_monitoring/services/provider_brand_analysis.py#L248) `_quantized_average`、[:841](../../backend/app/geo_monitoring/services/provider_brand_analysis.py#L841) `_configured_brand_alias_index`、[:662](../../backend/app/geo_monitoring/services/provider_brand_analysis.py#L662) `aggregate_all_rankings_mentioned_brands`（[competitor_analysis.py:78](../../backend/app/geo_monitoring/services/competitor_analysis.py#L78) 的 import 为死导入）
- [source_analysis.py:261](../../backend/app/geo_monitoring/services/source_analysis.py#L261) `_source_stats_to_agg_rows`、[:576](../../backend/app/geo_monitoring/services/source_analysis.py#L576) `_load_agg_rows`、[:656](../../backend/app/geo_monitoring/services/source_analysis.py#L656) `_count_distinct_article_urls`、[:712](../../backend/app/geo_monitoring/services/source_analysis.py#L712) `_compute_kpi_citation_rate`

### backend/scripts/
- [validate_observation_fact_import.py:57](../../backend/scripts/validate_observation_fact_import.py#L57) `validate_fact_import_staging`

## 四、未使用导入（ruff F401，44 处，全部可 `--fix` 自动修）

`backend\.venv\Scripts\ruff.exe check --select F401 --exclude backend/tests --fix backend/app`

分布（行号略，均自动修复）：

- `reports/renderer.py` 10 处（CoreKeyword / MonitorProject / MonitorRun / Prompt / template_builder 5 个死导入等）
- `services/competitor_analysis.py` 4 处（`ProviderAnswerScope`、`_raise_unrecoverable_history`、`aggregate_all_observed_brand_rankings`、`aggregate_all_rankings_mentioned_brands`）
- `services/brand_sentiment.py` 4 处（Answer、`resolve_history_scope`、`scope_payload`、`resolve_reader_scope`）
- `analysis/metrics.py` 3 处、`services/analysis.py` 3 处、`services/dashboard.py` 3 处
- `services/ai_generation.py` 2 处、`services/collection.py` 2 处、`schemas.py` 2 处
- 单处：`api/analysis.py`、`api/answers.py`、`api/conversations.py`、`api/source_analysis.py`、`services/brands.py`、`services/core_keywords.py`、`services/monitor_setup.py`、`services/prompts.py`、`services/provider_batches.py`、`services/provider_brand_analysis.py`、`services/source_analysis.py`

## 五、已排除的误报（勿删）

- `app/main.py:71` `RequestContextMiddleware.dispatch` —— Starlette 按名调用
- `worker/id_generator_middleware.py` `after_process_boot` / `before_worker_shutdown` —— Dramatiq 按名调用
- 所有 `@router.*` 端点、`@actor` 任务函数、`@dataclass` 等装饰器注册符号
- alembic 迁移中的 `upgrade` / `downgrade`（alembic 按名调用，且为历史记录不删）

## 六、清理方法与注意事项

1. **顺序**：先删 §1 整模块 → §2 dashboard 死代码块 → §3 各函数 → §4 死导入 → 最后跑回归。
2. **级联验证**：dashboard 删除后重跑 AST 扫描器（§7）直到无新候选，避免漏掉只被死函数调用的级联代码。
3. **测试耦合项**（删除时必须同步改测试，共 6 处）：
   - `trend_realtime.py` 整模块 + `test_trend_realtime.py`
   - `stop_molizhishu_provider_tasks_for_run`（`test_run_lifecycle.py:425`、`test_stop_monitoring.py:219` monkeypatch）
   - `RedisClient.expire`（`adapters/conftest.py`、`test_brand_directed_prompt_scope_audit.py`）
   - `count_query_tasks`（`observation_factories.py`）
   - `_aggregate_platform_analyses`、`_load_answers`（`test_competitor_analysis_api.py`）
4. **不删**：alembic 迁移、ORM 模型与表结构、`docs/`。
5. **验证**：每轮改动后 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring`；清理完执行 `ruff check backend/app`、`git diff --check`、`codegraph sync`。

## 七、检测复现（临时脚本，未入库）

脚本 `C:\Users\PC\AppData\Local\Temp\find_dead_code.py`（AST 零引用扫描，纯 stdlib；`backend/app` + `backend/scripts` 为扫描目标，tests/alembic 只做引用图）。如需长期保留可移至 `backend/scripts/` 并在执行时确认。
