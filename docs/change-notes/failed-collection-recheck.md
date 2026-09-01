# 失败采集全量结果重查与补录改造变更片段

> **日期：** 2026-08-25
> **设计：** `docs/superpowers/specs/2026-08-25-failed-collection-recheck-design.md`
> **前置功能：** `docs/change-notes/failed-collection-backfill.md`（2026-08-12，手工补录接口初版）

## 1. 契约变化

- 接口路径、请求体、响应字段与 Run 级门禁不变：`POST /api/geo-monitoring/runs/{run_id}/backfill-failed-collections`（兼容 `/api/v1/geo-monitoring/runs/{run_id}/backfill-failed-collections`），无 Body；`status` 仍为 `queued` / `running` / `noop_completed` / `no_eligible_attempts`；`job_id`、`queued`、`deduplicated` 语义不变。
- `eligible_attempt_count` 语义改为「可通过既有 provider task/subtask 标识执行结果重查的失败 Attempt 数」，不再表示 poll-limit 假失败数。
- 候选筛选删除 `error_code=pending` 与 `error_message` 含 `batch poll limit exceeded` 的限制；候选改为「Observation 与 Attempt 均为 failed、Batch 未软删除、Batch/Attempt task ID 非空且一致、Attempt 有 subtask/平台/模式、`request_json.molizhishu_platform` 非空」的全部失败 Attempt。
- 不再调用 `/task/status/{taskId}`，不要求 Provider 主任务 `completed`；每个候选直接查询 `/task/result/{taskId}/{subTaskId}`。
- 只有 subtask 返回可解析的 `completed` 结果才恢复事实；`pending`/`assigned`/`processing`、`failed`/`stopped`、HTTP/认证/网络/非法 envelope、非法 completed payload 均保持原失败事实（不覆盖 `error_code`、`error_message`、`invalid_reason`、`finished_at`），不重新提交第三方任务。
- 新增可信内部手工重查恢复入口（仅补录 Actor 调用）：任意可查询失败 Attempt 可被有效 `completed` 结果恢复；普通公网 callback 对非 poll-limit 失败仍返回 `ignored`，恢复权限未放宽。
- `result_json.collection_backfill_runtime` 新增计数：`checked_attempt_count`、`recovered_attempt_count`、`duplicate_attempt_count`、`pending_attempt_count`、`provider_failed_attempt_count`、`request_failed_attempt_count`、`invalid_result_attempt_count`、`skipped_unqueryable_attempt_count`、`remaining_eligible_attempt_count`；旧的 `provider_incomplete_batch_count` / `request_failed_batch_count` / `checked_batch_count` 不再写入新 job（历史 runtime 原样保留，读取端兼容缺失）。
- 只有实际恢复数 > 0 时才失效完整性并重排分析（force）；无恢复时不动分析、报告与作品引用投影状态。API 文档新增「11.10 手工补录失败采集数据」章节。

## 2. 原型影响

- 无新增页面字段、无新增按钮；既有「失败采集手工补录」入口行为保持。
- 页面/前端在展示 `queued` / `running` 状态时应避免把「已排队」解释为「必然恢复」：接口只重查既有第三方任务，是否恢复取决于 subtask 实际结果；建议结合 `collection_backfill_runtime` 的 `recovered_attempt_count` / `pending_attempt_count` / `provider_failed_attempt_count` 等计数展示重查结果。
- `no_eligible_attempts` 只表示「无具备完整 provider 标识的失败 Attempt 可重查」，不表示 Run 中绝对没有失败计数（缺失标识的失败计入 `skipped_unqueryable_attempt_count`）。

## 3. 测试

- `backend/tests/geo_monitoring/test_collection_backfill_api.py`：候选放宽（非 poll-limit 失败可认领）、扫描分类与不可查询计数、逐 subtask 直查（不调用主任务状态）、非 completed/终态失败/请求异常/非法 payload 均保持原失败事实、受控恢复、并发 callback 按 duplicate 收敛、计数与 runtime 断言、有/无恢复时 Batch/Run 聚合与分析重排队、投影 stale、重复/旧 job/软删除安全。
- `backend/tests/geo_monitoring/test_molizhishu_callback.py`：普通 callback 对非 poll-limit 失败仍为 `ignored`，poll-limit 晚到恢复不受影响。
- 关联回归：`test_molizhishu_provider_batch.py`、`test_analysis_api.py`。
- 测试只使用 mock HTTP、Stub broker 与 Fake Agent LLM，不访问真实模力指数任务。

## 4. 生命周期、README、配置和部署影响

- 无数据库结构变化、无 Alembic migration、无新路由/请求体/ProviderBatch/第三方任务。
- 无新增配置项、无 `.env.example` / Docker / README / 部署变化；复用既有模力指数凭证池、超时、速率限制与费用控制配置。
- 发布后手工对历史 Run（如 Run 137）调用接口并核对 runtime 统计、Observation/Attempt/Batch/Run 聚合与重分析结果；应用回滚恢复旧筛选与写入语义即可，已成功补录的事实不自动回退。
