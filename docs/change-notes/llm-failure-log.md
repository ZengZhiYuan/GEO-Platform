# 分析阶段 LLM 失败调用日志（geo_llm_call_log + 查询 API）

**日期：** 2026-08-08
**分支：** `test`
**接口：** 新增 `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`

## 背景

分析阶段 Agent LLM 调用失败降级（`analysis_status=partial_success`）时，`AgentExecution` 仅记录执行结果与错误摘要，缺少失败调用的输入（渲染后 prompt）与输出（原始响应）证据，无法定位根因（超时 / 限流 / 解析失败 / 平台异常等）。本功能为失败 LLM 调用增加持久化日志与查询入口。

## 契约变化

1. **新增表 `geo_llm_call_log`**（迁移 `geo_monitoring_0036`，无外键）：
   - 唯一键 `uq_geo_llm_call_log_run_request (run_id, request_id)`：同 run 同 request 只保留最新一次记录；
   - 约束 `ck_geo_llm_call_log_category`：`error_category ∈ ('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')`；
   - 索引 `ix_geo_llm_call_log_run (run_id)`；
   - 列：`run_id`、`agent_code`、`platform_code`、`template_key`、`request_id`、`prompt_version`、`error_category`、`error_message`、`rendered_prompt`、`raw_response`、`repair_attempted`、`attempts`、`prompt_tokens`、`completion_tokens`、`started_at`、`finished_at`（含标准 `id` / `is_deleted` / 审计时间列）。
2. **新增 `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`**：分页查询（`page` / `page_size` 默认 50、上限 200），支持 `platform_code` / `agent_code` / `error_category` 筛选，按 `id` 倒序；run 不存在返回 `40400`。
3. **`AgentLLMRequest` 新增可选字段 `run_id` / `platform_code`**：无 run 上下文的调用为 `None`（分析链路之外的使用方不传不影响原有调用）。
4. **`AgentLLMClient` / `create_agent_llm_client` 新增可选 `failure_sink`**（`Callable[[LLMCallFailureRecord], None]`）；`AgentLLMConfig` 新增 `max_failure_log_chars`（默认 20000）。`resolve_agent_llm_client` 在 `LLM_FAILURE_LOG_ENABLED=true` 时默认接线 `DbLLMFailureSink` 落库。

## 行为

- **只记录失败调用**：成功（含 repair 重试后成功）不记录；失败出口（`_emit_failure`）采集；
- **`agent_llm_not_configured` 不进表**（本地占位客户端不走 sink）；`run_id=None` 的失败记录直接跳过；
- **写失败不影响分析状态机**：sink 独立短会话、内部吞异常仅告警日志；LLM 失败分类与降级判定（`partial_success`）逻辑不变；
- **同 run 同 request_id 覆盖更新**：重跑或多次失败只保留最新一次；
- **脱敏与截断**：`error_message` 复用既有 `sanitize_message`；`rendered_prompt` / `raw_response` 先对已知 secrets 整体脱敏，再截断至 `LLM_FAILURE_LOG_MAX_CHARS`——截断边界落在密钥内部时不会残留明文片段；
- **`attempts` 口径**：记录失败链路的总传输尝试次数（含重试）。解析失败未触发 repair 传输调用为 `1`；repair 调用本身遇传输失败时累加内部尝试次数（如主调用 1 次 + repair 内 timeout 重试 2 次 = `3`）；repair 输出仍非法为 `1 + 1 = 2`；
- `prompt_tokens` / `completion_tokens` 列当前为 `NULL`（失败出口未统计），保留字段以便后续补充。

## 配置

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `LLM_FAILURE_LOG_ENABLED` | `true` | 分析链路失败日志落库开关；关闭后 `resolve_agent_llm_client` 不接线 sink |
| `LLM_FAILURE_LOG_MAX_CHARS` | `20000` | 失败日志 prompt / 原始响应最大记录字符数 |

## 测试

- 单测（`test_llm_call_log.py`）：`test_llm_call_log_round_trip`（模型往返）、`test_db_sink_inserts_then_upserts_same_request_id`（同 request_id 覆盖不新增行）、`test_db_sink_skips_record_without_run_id`（无 run 上下文不落库）、`test_db_sink_swallows_write_errors`（写失败不抛）、`test_resolve_agent_llm_client_wires_sink_when_enabled`（开关接线）；
- 单测（`test_llm.py`）：`test_repair_transport_failure_emits_real_category`（repair 传输失败按真实分类 + attempts 累加）、`test_repair_output_still_invalid_counts_attempts`（repair 输出仍非法 attempts=2）、`test_failure_log_redacts_api_key_across_truncation_boundary`（截断边界不残留密钥明文）；
- 端到端：`test_run_analysis_with_failing_llm_writes_llm_call_log`（FailingTransport 全链路 → `partial_success` + `timeout` 分类记录落表，含 `source_domain_classifier`）；
- API：`test_list_llm_call_logs_paginates_and_filters`（分页 + 筛选 + 字段完整性）、`test_list_llm_call_logs_404_for_missing_run`（run 不存在 → `40400`）；
- 回归：`backend/tests/geo_monitoring` 全量 PASS。

## 生命周期 / README / 部署影响

- 无部署结构变更；新表随迁移 `geo_monitoring_0036` 自动创建（升级前备份数据库与报告目录，升级后 `alembic upgrade head`）；
- 分析生命周期文档已补充失败日志查询入口与脱敏规则；`.env.example` 已同步新增两配置项；
- 存量数据无需回填；新增日志不影响既有分析、报告与巡检行为。
