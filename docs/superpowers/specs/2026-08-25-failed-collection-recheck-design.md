# 失败采集全量结果重查与补录改造设计

## 1. 背景与目标

当前 `POST /api/geo-monitoring/runs/{run_id}/backfill-failed-collections` 的设计目标是恢复“本地轮询达到上限，但模力指数子任务可能已晚到完成”的假失败。因此，它只选择同时满足 `error_code=pending` 且 `error_message` 包含 `batch poll limit exceeded` 的失败 Attempt。

这导致同一 Run 中由第三方主任务失败、结果查询异常、历史错误分类或其他原因形成的失败 Attempt，即使对应 subtask 此后已完成，也不会被重新查询和补录。

本改造将保留接口路径、鉴权边界和异步投递模型，将其语义改为：

> 对终态且采集结果不完整的模力指数 Run，重查全部具备完整第三方 task/subtask 标识的失败 Attempt；只有第三方 subtask 返回 `completed` 且结果可解析时，才恢复本地事实。任何未完成、上游失败、查询异常或标识缺失的记录均保持原失败事实，不重新提交第三方任务。

本设计服务于 Run 137 及同类历史失败 Run；它不是“重新创建采集任务”或“自动重跑 Prompt × Platform”的方案。

## 2. 范围与非目标

### 2.1 范围

- 保留既有 `backfill-failed-collections` 接口路径、无 Body 的请求形式和异步 collection Actor 投递方式。
- 删除候选筛选中对 `CollectionAttempt.error_code` 与 `error_message` 的 poll-limit 专属限制。
- 不再以 Provider 主任务状态为查询 subtask 结果的前置门禁。
- 对第三方已完成的 subtask，使用受控的内部恢复路径写入既有 Observation、Attempt、引用、Batch 与 Run 事实链路。
- 在 Run 的 `collection_backfill_runtime` 中记录本次重查结果与跳过原因摘要。

### 2.2 非目标

- 不创建新的 ProviderBatch、第三方 task、subtask 或 CollectionAttempt。
- 不对没有可用 `provider_task_id`、`provider_subtask_id`、平台、模式或 `molizhishu_platform` 的失败记录做猜测性重试。
- 不放宽公网第三方 callback 的恢复权限；普通 callback 仍遵循当前“轮询上限假失败”恢复边界。
- 不改变 Run 的冻结范围：`total_tasks`、`expected_query_count`、原 `completed_at` 与 `finished_at` 均不重算。
- 不修改数据库结构，不新增 Alembic migration。

## 3. 接口与运行门禁

接口保持不变：

```text
POST /api/geo-monitoring/runs/{run_id}/backfill-failed-collections
```

请求和响应字段保持兼容。`eligible_attempt_count` 的新含义为“可通过已有 provider task/subtask 标识执行结果重查的失败 Attempt 数”，不再表示 poll-limit 假失败数。

现有 Run 级门禁继续有效：

- 仅支持 `collection_source=molizhishu`；
- Run 必须已终态、未取消，且 `collection_status` 为 `partial_success` 或 `failed`；
- `analysis_status` 不得为 `pending` 或 `running`；
- 已存在 `queued` 或 `running` 的补录 job 时返回同一 job，保持幂等；
- `collection_status=completed` 时仍返回 `noop_completed`。

因此，`no_eligible_attempts` 在新语义下只表示没有“可安全查询”的失败 Attempt；它不表示 Run 中绝对不存在失败计数。

## 4. 候选选择规则

### 4.1 可查询失败 Attempt

`list_collection_backfill_candidates` 改为选择满足全部以下条件的记录：

1. `ProviderBatch.run_id` 与请求的 `run_id` 一致，且 Batch 未软删除；
2. `Observation.run_id` 与请求的 `run_id` 一致，且 `Observation.status='failed'`；
3. `CollectionAttempt.provider_status='failed'`；
4. Batch 与 Attempt 均有非空 `provider_task_id`，且二者严格一致；
5. Attempt 有非空 `provider_subtask_id`、`provider_platform_code` 和 `provider_mode`；
6. `attempt.request_json.molizhishu_platform` 为非空字符串。

以下两个旧条件必须删除：

- `CollectionAttempt.error_code='pending'`；
- `CollectionAttempt.error_message` 包含 `batch poll limit exceeded`。

查询前后都使用同一套基础谓词。Actor 在每次外部请求前和结果写入前重新验证该谓词，防止正常 callback 或并发补录已将同一 Observation 恢复为成功后被重复处理。

### 4.2 不可查询的失败

Actor 在创建候选快照时，先统计该 Run 中 `Observation.status='failed'` 且 `CollectionAttempt.provider_status='failed'` 的全部失败 Attempt，再按 4.1 划分为“可查询候选”和“不可查询失败”。有失败计数、但缺少上列任一 provider 标识的 Attempt 不属于候选。它们不投递第三方请求，也不修改本地状态。运行时统计记录 `skipped_unqueryable_attempt_count`，以便区分“无失败”与“失败但无法重查”。

## 5. 执行流程

```text
API 认领 job
  -> 快照全部可查询失败 Attempt
  -> 按 ProviderBatch 分组并获取凭证
  -> 对每个 Attempt 直接查询 /task/result/{taskId}/{subTaskId}
  -> subtask completed + 合法结果
       -> 锁内重验 + 受控恢复写入
       -> 刷新受影响 Batch
  -> 刷新 Run 确定性聚合
  -> 若有实际恢复：失效完整性、重排分析
  -> 收敛 runtime 为 completed
```

### 5.1 主任务状态

本次执行路径不调用 `/task/status/{taskId}`，而是直接查询每个 subtask 结果。Provider 主任务显示 `failed`、`processing` 或状态查询不可用时，都不得阻止对已有 subtask 的结果查询。

### 5.2 subtask 结果处理

每个候选均直接调用既有 `GET /task/result/{taskId}/{subTaskId}` 适配器方法：

| 第三方结果 | 本地动作 |
| --- | --- |
| `completed` 且 payload 可解析 | 进入受控恢复路径，写入成功事实。 |
| `pending` / `assigned` / `processing` | 保持原失败事实；增加 `pending_attempt_count`。 |
| `failed` / `stopped` / 其他终态失败 | 保持原失败事实；增加 `provider_failed_attempt_count`。 |
| HTTP、认证、网络或响应 envelope 异常 | 保持原失败事实；增加 `request_failed_attempt_count`，仅在 runtime 记录脱敏摘要。 |
| `completed` 但 answer/payload 非法 | 保持原失败事实；增加 `invalid_result_attempt_count`，仅记录脱敏摘要。 |

“保持原失败事实”包括不覆盖现有 `error_code`、`error_message`、`invalid_reason` 与终态时间；本次重查的状态只写入运行时统计和允许的原始状态审计字段。

## 6. 受控恢复写入边界

当前 `handle_molizhishu_callback` / `apply_observation_provider_result` 只允许 poll-limit 假失败恢复。不能简单删除该判断：那会使任何外部 callback 都有机会覆盖历史的真实失败。

改造新增仅供本补录 Actor 使用的内部恢复入口。该入口应接收已验证的 `CollectionBackfillCandidate` 和第三方结果，而不能依赖可由外部构造的 payload `_meta` 字段作为授权依据。

内部入口的处理顺序：

1. 对 Observation 与 Attempt 加行锁；
2. 重验 Run 未软删除或取消、Observation 与 Attempt 仍为 `failed`，并核对 candidate 中的 task/subtask/mode 与当前 Attempt 一致；
3. 使用现有的结果解析、标准化、引用写入与 `persist_observation_success` 链路；
4. 仅该内部入口允许把任意“可查询失败”恢复为成功；普通 callback 继续沿用原有严格恢复规则；
5. 若并发 callback 已成功恢复，按 `duplicate` 处理，不回写失败事实。

实现时可将成功持久化的公共部分提炼为内部函数，但不得复制一套 Observation/Attempt/引用写入流程。恢复后仍通过 `refresh_batch_counters` 和 `refresh_run_aggregation_after_backfill` 从数据库事实重建聚合。

## 7. 运行时统计与分析重排队

保留 `result_json.collection_backfill_runtime` 存储位置与 job 生命周期字段：`job_id`、`status`、`eligible_attempt_count`、`queued_at`、`started_at`、`finished_at`、`error_summary`。

新 job 应写入下列统计字段：

- `checked_attempt_count`
- `recovered_attempt_count`
- `duplicate_attempt_count`
- `pending_attempt_count`
- `provider_failed_attempt_count`
- `request_failed_attempt_count`
- `invalid_result_attempt_count`
- `skipped_unqueryable_attempt_count`
- `remaining_eligible_attempt_count`

旧的 `provider_incomplete_batch_count` 与 `request_failed_batch_count` 不再作为新 job 的业务判断依据；已存在历史 runtime 原样保留，新 job 读取端应兼容其缺失。

只有 `recovered_attempt_count > 0` 时，才失效事实完整性、将 `analysis_status` 置为 `pending` 并投递 force 分析。没有实际恢复时，不触碰既有分析、报告或作品引用投影状态。

## 8. 并发、幂等与安全

- API 认领继续使用 Run 行锁与 `queued/running` runtime 状态，避免并发创建多个 job。
- 外部 HTTP 请求全在事务外执行；每个结果写入前重新打开短事务并加锁。
- 一个候选在扫描期被实时 callback 恢复时，补录 Actor 计为 `duplicate`，不覆盖成功事实。
- 遇到 Run 被停止、软删除或取消时停止后续扫描并收敛 job，不再写入事实。
- 适配器和第三方错误仅写脱敏、限量、限长摘要；不得将 token、Cookie、Authorization 或完整异常栈写入数据库、日志或 API 响应。
- 本接口只重查既有任务，可能增加第三方结果查询次数；需沿用现有超时、凭证池、速率限制和费用控制配置。

## 9. 改动点

| 文件/模块 | 改动 |
| --- | --- |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 放宽候选谓词；改为逐 Attempt 直查 subtask；调整 counters、收尾和重验逻辑。 |
| `backend/app/geo_monitoring/services/collection.py` | 提供仅内部补录调用的受控失败恢复入口，复用现有成功事实写入链路；保持普通 callback 的严格恢复边界。 |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py` | 更新候选、Actor、并发、计数与分析重排队测试。 |
| `backend/tests/geo_monitoring/test_molizhishu_callback.py` | 覆盖普通 callback 不因本改造而放宽恢复权限。 |
| `docs/API接口文档.md` | 实施并集成时更新候选语义、响应字段说明和第三方查询行为。 |
| `docs/change-notes/failed-collection-recheck.md` | 实施分支记录监测接口语义、原型影响、验证以及运行/部署影响。 |

不涉及新路由、Pydantic 请求体或数据库迁移；原 API 响应字段保持兼容。

## 10. 测试与验收

至少新增或更新以下自动化测试：

1. `error_code=invalid_request`、错误信息非 poll-limit，但 subtask 返回合法 `completed` 时成功恢复；
2. Provider 主任务为 `failed` 或状态查询异常时，subtask 已完成仍能恢复；
3. subtask 为 `pending`、`processing`、`failed`、`stopped` 时保留原失败事实；
4. HTTP/认证/超时/非法 envelope/非法 completed payload 时保留原失败事实且错误摘要已脱敏；
5. 缺失 task、subtask、平台、模式或 `molizhishu_platform` 时不投递外部请求，并正确计数；
6. 并发 callback 先恢复同一 Observation 时，补录按 `duplicate` 收敛；
7. 普通 callback 对非 poll-limit 历史失败仍不恢复，证明外部恢复边界未被放宽；
8. 有恢复时 Batch/Run 聚合、完整性失效和 force 分析重排队正确；无恢复时上述状态不变；
9. 重复调用接口复用活动 job，Actor 重复消息不重复写入。

验收标准：对 Run 137 中每一条具备完整第三方标识的失败 Attempt，接口都会尝试查询对应 subtask；仅第三方返回有效 `completed` 的记录恢复为成功，其余记录保持原失败事实；Run 与 Batch 的计数最终与 Observation 事实一致。

## 11. 发布与回滚

- 发布前使用 mock HTTP、Stub broker 和 Fake Agent LLM 完成专项回归；不得用真实模力指数任务作为自动化测试。
- 上线后先对历史 Run 137 手工调用并核对 runtime 统计、Observation、Attempt、Batch、Run 聚合与重分析结果。
- 该改造不改表、也不回填历史数据。应用回滚恢复旧筛选与写入语义即可；已成功补录的事实不自动回退。
