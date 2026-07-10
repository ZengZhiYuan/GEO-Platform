# 分析可靠性修复：采集终态必触发分析 + partial_success 不再让 dashboard analysis 为 null

## 背景

线上观察到两个相关问题（典型如 run_id=39：`collection_status=partial_success`、`analysis_status=running`，但 `geo_platform_analysis` 行数 0、`geo_agent_execution` 行数 0，数据大盘 `analysis: null`）：

1. **采集进入 partial_success 后分析卡死**：`begin_run_analysis` 把 `analysis_status` 置为 `running` 但不落任何 `analysis_orchestrator` 执行记录；`maybe_enqueue_run_analysis` 仅在 `analysis_status=="skipped"` 时入队，一旦卡在 `running` 就再无重入路径；`analyze_run` `max_retries=0`，无 stale 判断。
2. **确定性指标在 LLM 后才落库**：LangGraph 把确定性 `calculate_metrics` 结果压在状态里，直到 `classify_answers` / `generate_insights` 两个 LLM 节点都成功后才由末尾 `persist_results` 一次性写库。任一 LLM 节点逃逸异常或 worker 进程中断，`persist_results` 不执行 → `geo_platform_analysis` 为空 → 数据大盘 `platforms[].analysis` 返回 `null`。

本变更在 **`feat/geo-agent-analysis` 分支**内修复 Agent/分析侧（方案 C 触发侧、D、E-nodes）。采集侧根因（方案 A ProviderBatch poll limit 前 final sweep、方案 B 晚到结果回填）与 `services/dashboard.py` 读取侧不在本分支，见文末「跨分支待办」。

## 配置变化

- 新增 `.env` 配置：
  - `ANALYSIS_STALE_SECONDS`，默认 `900`：`analysis_status=running` 超过该阈值视为卡死，允许自动重试。
  - `ANALYSIS_MAX_AUTO_RETRIES`，默认 `3`：stale 自动重试上限；超限则把 run 收尾为 `analysis_status=failed`，避免永久卡死。
- 两者均加入 `Settings.validate_positive_int` 校验（必须 > 0），测试中可通过环境变量 + `get_settings.cache_clear()` 覆盖为小值。
- 需要同步 `.env.example`（集成阶段或本分支按影响范围补）。

## 行为变化（本分支）

### D — analysis running 卡死兜底（`services/analysis.py`、`worker/actors/analysis.py`）

- `begin_run_analysis` 认领运行后立即 upsert 一条 `analysis_orchestrator` 的 `geo_agent_execution`（`status=running`、`started_at=now`），并在 `run.result_json.analysis_runtime` 写入 `started_at`、`attempt`、`auto_retry_count`。保证 `analysis_status=running` 一定可查到执行记录。
- `record_run_analysis_error` 同步把 orchestrator 收尾为 `failed`（带脱敏错误、`finished_at`）。
- `persist_results` 末尾把 `begin_run_analysis` 预写的 orchestrator 收尾为终态：成功（无 LLM 失败）→ `success`（run 的 `completed` 对应 `geo_agent_execution.status` 的 `success` 枚举，该枚举为 `pending/running/success/failed/skipped`，**无** `completed`/`partial_success`），有 LLM 失败 → `failed`（既有），skipped → `skipped`（既有）。三条路径统一沿用 `analysis_runtime.started_at` 作为真实开始时间（不覆盖为完成时间），保证单次分析耗时可审计，避免“run 已终态但 `geo_agent_execution` 仍挂 running”。
- `maybe_enqueue_run_analysis` 新增 stale 判断与重试上限：
  - `running` 且超过 `ANALYSIS_STALE_SECONDS`（或 `result_json.analysis_runtime.started_at` 缺失）→ 视为 stale，`auto_retry_count +1` 后重置 `pending` 重新入队；
  - `auto_retry_count >= ANALYSIS_MAX_AUTO_RETRIES` → 调 `record_run_analysis_error(status="failed")` 收尾，不再入队；
  - `running` 且未 stale → 不重复入队。

### C — 采集终态触发分析契约（`worker/actors/analysis.py`）

- `maybe_enqueue_run_analysis` 不再仅在 `skipped` 入队，而是明确状态机：
  - 终态且仍有 pending/queued/running QueryTask → 不入队（采集未真正结束）；
  - 终态且 `valid_answer_count == 0` → 直接标记 `analysis_status=skipped`（`skip_reason=no_valid_answers`），不入队；
  - `skipped` → 首次入队（partial_success 在 `RUN_TERMINAL_STATUSES` 内，自动触发）；
  - `pending/failed/completed/partial_success` → 默认不重复入队；`force=True` 时重新入队（供晚到结果回填后重算 / 手工强制重跑）。
- 新增 `force: bool = False` 形参（向后兼容；`on_query_task_terminal` 仍以默认 `force=False` 调用）。

### E — 确定性平台分析先落库（`agents/graph.py`、`agents/nodes.py`）

- 图中在 `calculate_metrics` 与 `classify_answers` 之间新增节点 `persist_deterministic_metrics`：在任意 LLM 调用之前 upsert `geo_platform_analysis`（`status=running`、确定性指标、洞察字段留空）、`geo_source_stat`、`geo_prompt_competitiveness`、`geo_metric_snapshot` 并提交。
- LLM 分类/洞察完成后，末尾 `persist_results` 仍按原口径覆盖为 `completed/partial_success` 并补 `improvement_json` / `summary_json` / Agent 执行记录（终态与字段口径不变）。
- 结果：LLM 抛逃逸异常或 worker 中断时，`geo_platform_analysis` 已非空，数据大盘不再返回 `analysis: null`；LLM 失败不影响已落库的确定性统计指标（LLM 仍不生成/不修改确定性指标）。

## 接口影响

- HTTP 接口请求/响应字段无变化；错误码无变化。
- 新增内部函数形参 `maybe_enqueue_run_analysis(..., force=False)`，供采集域（晚到结果回填）与调度/手工入口按需重算。
- `run.result_json` 新增 `analysis_runtime`（`started_at` / `attempt` / `auto_retry_count` / `last_auto_retry_at`）与无答案时的 `skip_reason`，仅诊断/审计用途。

## 测试（均 mock，不访问真实模力指数/LLM 接口）

新增/覆盖用例：
- `test_begin_run_analysis_records_orchestrator_running`
- `test_successful_analysis_finalizes_orchestrator_execution`（成功后 orchestrator 收尾为 success、保留真实 started_at）
- `test_maybe_enqueue_recovers_stale_running_analysis`
- `test_maybe_enqueue_does_not_reenqueue_fresh_running_analysis`
- `test_maybe_enqueue_marks_failed_when_auto_retries_exhausted`
- `test_partial_success_run_auto_enqueues_analysis`（test #4）
- `test_maybe_enqueue_skips_run_with_no_valid_answers`（test #7）
- `test_maybe_enqueue_force_reanalyzes_completed_run`（晚到结果回填重算接口）
- `test_deterministic_metrics_persisted_before_llm_survive_crash`（test #6 service 层）
- `test_dashboard_overview_analysis_not_null_after_analysis_failure`（test #6 dashboard 层）

验收命令与结果见 Task 汇报。

## 跨分支待办（不在本分支实现）

- **`feat/geo-third-party-collector`（方案 A/B）**：
  - A：`services/collection.py` 中 ProviderBatch 达到 `COLLECTION_MOLIZHISHU_MAX_POLLS` 前，对未终态 subtask 做最后一次 result 查询（final sweep）；有 answerContent 则写 Answer/引用/品牌匹配并标 success，仍 pending 再标 failed；刷新 ProviderBatch counters 与 `refresh_run_aggregation`。需保持幂等。
  - B：模力指数 callback/repair 链路在回填 failed+pending(poll limit exceeded) 的 QueryTask 后，调 `refresh_run_aggregation` 刷新 `valid_answer_count`，再调 `maybe_enqueue_run_analysis(run_id, force=True)` 重新触发分析（本分支已提供该入口）。
- **`feat/geo-page-analytics`（dashboard.py）**：本次确认 `services/dashboard.py` **无需修改**——`analysis: null` 根因是 `geo_platform_analysis` 无行，E 修复后自然非 null。仅当后续要在「无任何分析行」时展示基于成功答案的兜底口径，才需在该分支调整 `build_dashboard_overview`。
- **`feat/geo-scheduler-runflow`（周期兜底）**：建议增加定时任务周期性扫描 `analysis_status=running` 的终态 run 并调用 `maybe_enqueue_run_analysis`（已 stale-aware + 重试上限），作为无人值守的最终兜底。`get_run_detail` 是否在读路径触发恢复由该分支评估。

## 历史 run（如 run_id=39）安全 repair 步骤（不直接改生产库，待人工确认）

> 仅诊断/建议，不在本分支执行任何生产数据修改。

1. 备份：`pg_dump` 涉及库 + 报告目录。
2. 诊断该 run 当前状态（只读）：
   ```sql
   SELECT id, status, collection_status, analysis_status, valid_answer_count, result_json
   FROM geo_monitor_run WHERE id = 39;
   SELECT count(*) FROM geo_platform_analysis WHERE run_id = 39;
   SELECT count(*) FROM geo_agent_execution WHERE run_id = 39;
   ```
3. 若 `valid_answer_count > 0` 但无 `geo_platform_analysis` 行：
   - 先确认采集确已终态（无 pending/queued/running QueryTask）；
   - 在部署了本次修复的环境中，对 run 39 调用 `POST /api/geo-monitoring/runs/39/analyze`（手工重跑），或由调度/内部脚本调用 `maybe_enqueue_run_analysis(39, force=True)`。新链路会先落确定性指标，再跑 LLM，dashboard 随即非 null。
4. 若该 run 在旧代码下卡在 `analysis_status=running`，部署修复后由 stale 兜底自动重试；如需立即恢复，同样用第 3 步手工重跑。
5. 所有 repair 操作前后均保留 `result_json.analysis_runtime` 与 `analysis_error` 审计痕迹。
