# 失败采集数据手工补录接口变更片段

> **日期：** 2026-08-12
> **设计：** `docs/superpowers/specs/2026-08-12-failed-collection-backfill-design.md`

## 1. 接口

| 方法 | 标准路径 | v1 兼容路径 |
| --- | --- | --- |
| POST | `/api/geo-monitoring/runs/{run_id}/backfill-failed-collections` | `/api/v1/geo-monitoring/runs/{run_id}/backfill-failed-collections` |

## 2. 前置条件与错误码

- 仅 `collection_source=molizhishu`、Run 已终态、`collection_status=partial_success/failed`。
- `completed` 返回 `noop_completed`；无 poll-limit 候选返回 `no_eligible_attempts`。
- `40911`：分析进行中（含已排队未消费的 `pending`，避免旧分析消息在补录后启动）；`40912`：非模力指数；`40913`：Run 状态不允许；`40914`：补录运行中禁止手工分析。

## 3. 候选与第三方门禁

- 仅 `provider_status=failed + error_code=pending + batch poll limit exceeded + Observation failed`。
- Batch 上游状态必须 completed 才查询 result。

## 4. 回填与聚合字段

- Attempt 成功时更新 `provider_status=success`、`provider_request_id`、
  `provider_result_json`、`finished_at`，清空 poll-limit `error_code/error_message`；
  不创建新 Attempt，不改变 provider IDs、批次、模式和 `attempt_no`。
- Observation 更新回答、标准化文本、模型、tokens、延迟、截图、provider 情感、推理、
  原始响应、`collected_at`、`status/is_valid/invalid_reason`；身份、Prompt、平台、品牌导向
  快照和版本字段不变；引用按 Observation 幂等写入。
- `ProviderBatch.completed_items=count(success Observation)`；
  `failed_items=count(failed/cancelled Observation)`；全成功为 `completed`，全失败为
  `failed`，终态混合为 `partial_completed`，仍有未终态为 `processing`。
- `MonitorRun.success_query_count=succeeded_tasks=count(success)`；
  `failed_query_count=failed_tasks=count(failed)`；
  `cancelled_tasks=count(cancelled)`；
  `valid_answer_count=count(success AND is_valid)`；
  `data_completeness_rate=valid_answer_count/(total_tasks or expected_query_count)`，
  Decimal 保留 4 位；`error_summary` 从仍失败 Observation 的最新 Attempt 重建。
- Run 原 `completed_at/finished_at` 不变；Batch 原 `total_items`、Run 原
  `total_tasks/expected_query_count` 不变；Batch 首次进入终态且 `completed_at` 为空时才补写。

## 5. 队列、幂等和分析

- collection Actor、`result_json.collection_backfill_runtime`、job_id 幂等、callback 竞态和有恢复才 force 分析；补录活动期间分析 Actor 门禁跳过（`begin_run_analysis` 40911），旧分析消息不得覆盖补录结果；补录收尾先原子提交「runtime completed + analysis pending + 完整性失效」，再投递分析消息，避免 actor 门禁误吞 force 重跑消息。
- force 入队对「非 stale 的 running」一律跳过（`maybe_enqueue_run_analysis`）：该窗口内手工 `/analyze` 抢先启动的分析必然基于补录 completed 提交后的数据，再次入队只会产生重复消息，消费时可能整轮重跑并重复消耗 LLM。

## 6. 测试

- API：queued、completed no-op、无候选、状态/来源/租户门禁、重复认领和 dispatch failure。
- Provider：Batch completed 门禁、result 状态矩阵、HTTP/解析失败隔离、事务外请求。
- 持久化：Attempt/Observation 字段、引用幂等、Batch/Run 全量事实聚合与时间保留。
- 并发：callback 先后顺序、重复/旧 Actor 消息、软删除 Run、安全脱敏。
- 分析：有恢复才 force 重跑、无恢复不入队、活动补录与手工分析双向互斥。
- 回归：`test_molizhishu_collection.py`、`test_molizhishu_callback.py`、
  `test_molizhishu_provider_batch.py`、Run 生命周期/API 与 `test_analysis_actor.py`。

## 7. 其他影响

- 无 migration、无配置、无 Docker/README 变化；报告不自动重生成；总 API/原型文档由集成阶段同步。
