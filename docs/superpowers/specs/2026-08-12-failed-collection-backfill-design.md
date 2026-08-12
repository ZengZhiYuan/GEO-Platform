# 失败采集数据手工补录接口设计

**日期：** 2026-08-12

**状态：** 已确认（用户逐节批准）

**分支：** `dev-feat/zzy-Re-collect_data_for_failed_acquisition_tasks`

## 1. 背景与目标

模力指数 ProviderBatch 采集采用有限次数轮询。达到
`COLLECTION_MOLIZHISHU_MAX_POLLS` 后，final sweep 仍无法取得结果的子任务会在本地收敛为失败：

- `geo_collection_attempt.provider_status = failed`
- `geo_collection_attempt.error_code = pending`
- `geo_collection_attempt.error_message` 包含 `batch poll limit exceeded`
- 对应 `geo_observation.status = failed`
- Run 自然进入 `partial_success` 或 `failed`，随后可能已经执行过一次分析

第三方任务可能在本地轮询窗口结束后才完成。如果回调未送达或送达失败，本地将长期保留“轮询超限假失败”，导致有效答案、引用、指标和 Agent 洞察不完整。

本设计新增一个手工触发、队列异步执行的补录接口。它只查询既有模力指数任务，不新建或重新付费提交采集任务；取得晚到结果后复用现有唯一 Provider 结果写入路径，修复事实、聚合状态并重跑分析。

### 1.1 目标

1. 仅处理已经结束采集、但结果不完整的模力指数 Run。
2. 仅恢复“本地轮询超限、第三方后来完成”的假失败，不误恢复真实失败。
3. 外部 HTTP 不占用数据库长事务，单 Batch/Attempt 故障相互隔离。
4. 回填复用现有适配、归一化、Observation/Attempt/引用写入和分析入队逻辑。
5. 同一 Run 的重复请求、重复队列消息和晚到 callback 均保持幂等。
6. 记录最近一次补录任务的状态和计数，便于从 Run 详情查询与审计。

### 1.2 非目标

- 不重新提交模力指数采集任务，不创建新的 ProviderBatch 或 CollectionAttempt。
- 不补录鉴权、参数、网络、内容安全、provider 显式失败等真实失败。
- 不处理 `official` 或历史 `aidso` 采集源。
- 不处理采集仍在运行或已取消/软删除的 Run。
- 不自动重新生成既有 Markdown/HTML/PDF 报告文件。
- 不新增补录历史表或独立任务查询接口；第一阶段只保留最近一次任务状态。

## 2. 现有能力与复用边界

当前代码已经提供本功能所需的大部分原子能力：

| 能力 | 现有入口 | 本功能用途 |
| --- | --- | --- |
| 查询第三方主任务状态 | `adapters/molizhishu.py::get_molizhishu_task_status` | 判断 ProviderBatch 对应任务是否已经 `completed` |
| 查询单子任务结果 | `adapters/molizhishu.py::get_molizhishu_subtask_result` | 取得晚到的回答与扩展字段 |
| 结果转标准答案 | `platform_answer_from_molizhishu_result` | 统一回答、引用、截图、情感、推理和排名解析 |
| 按 provider 唯一键定位 Attempt | `resolve_provider_target` | 由 taskId/subTaskId 精确定位 Observation |
| Provider 结果路由与落库 | `handle_molizhishu_callback` → `apply_observation_provider_result` | 复用 callback/轮询同一写入路径 |
| Observation 成功写入 | `persist_observation_success` | 写回答事实、Attempt 终态和引用骨架 |
| Batch 聚合 | `refresh_batch_counters` | 修正成功/失败计数和 Batch 状态 |
| Run 聚合 | `refresh_run_aggregation` | 重算任务计数、有效答案和完整率 |
| 强制重跑分析 | `retrigger_run_analysis_after_recovery` → `maybe_enqueue_run_analysis(force=True)` | 晚到数据恢复后更新分析结果 |

新增实现应做编排和范围门禁，不建立第二套 provider 响应解析或事实写表逻辑。

## 3. 方案选择

### 3.1 方案 A：独立补录 Actor + `MonitorRun.result_json`（选定）

- 新增专用补录 service 和 collection queue Actor。
- API 只校验、认领并入队，不同步执行第三方请求。
- `MonitorRun.result_json.collection_backfill_runtime` 保存最近一次任务状态。
- Actor 按 Batch 查询状态、按 Attempt 查询结果，复用现有 callback 写入路径。
- 无新表、无 migration，改动范围最小，并与现有事实模型保持单一写入来源。

限制是只保留最近一次补录任务的状态，不能提供长期任务历史。该限制符合当前手工修复场景；若未来需要运营审计、自动重试策略或多次任务历史，再单独设计 Job 表。

### 3.2 方案 B：新增 `geo_collection_backfill_job` 表（未选）

每次补录有独立记录和完整历史，可支持任务分页、错误明细和自动调度，但需要 migration、模型、API 和保留策略。当前需求不需要这一整套任务系统。

### 3.3 方案 C：重新投递原 ProviderBatch Actor（未选）

现有 Actor 对终态 Batch 会直接返回。改变它会混合正常采集、原轮询、final sweep 和人工补录的状态机，还可能重新提交任务，风险高于新增一个只读第三方任务的补偿编排器。

## 4. API 契约

### 4.1 触发接口

| 项 | 值 |
| --- | --- |
| 名称 | 手工补录失败采集数据 |
| 方法 | `POST` |
| 路径 | `/api/geo-monitoring/runs/{run_id}/backfill-failed-collections` |
| 兼容前缀 | `/api/v1/geo-monitoring/runs/{run_id}/backfill-failed-collections` |
| 请求体 | 无 |
| 鉴权 | 复用监测域 `require_api_auth` 和现有 Run 查询的租户隔离语义 |
| 执行方式 | 投递 `collection` 队列，HTTP 请求不等待补录完成 |

### 4.2 前置条件和响应语义

校验顺序如下：

1. Run 必须存在、未软删除且属于当前租户。
2. `collection_source` 必须为 `molizhishu`。
3. `collection_status=completed` 时幂等成功，不投递任务。
4. 只允许 Run 整体已终态且 `collection_status IN ('partial_success', 'failed')`。
5. `analysis_status=running` 时拒绝认领，避免旧分析与补录后分析并发写入。
6. 查询符合 §6.1 的候选 Attempt；没有候选时幂等成功，不投递任务。
7. 若同一 Run 最近一次任务仍为 `queued/running`，返回原 `job_id`，不重复投递。
8. 其余情况生成新 UUID `job_id`，锁定 Run，合并写入 `result_json` 后提交，再投递队列。

| 场景 | HTTP | code | 结果 |
| --- | ---: | ---: | --- |
| 首次成功认领 | 200 | 0 | `status=queued`、`queued=true` |
| 同一 Run 已有进行中任务 | 200 | 0 | 返回原任务及其实际 `queued/running` 状态，`deduplicated=true` |
| `collection_status=completed` | 200 | 0 | `status=noop_completed`、`queued=false` |
| 无符合条件的 Attempt | 200 | 0 | `status=no_eligible_attempts`、`queued=false` |
| Run 不存在/软删除/租户不可见 | 404 | 40400 | 不泄露其他租户 Run |
| 非模力指数 Run | 409 | 40912 | 不支持该采集源 |
| Run/采集状态不允许 | 409 | 40913 | 仍运行、取消或其他非目标状态 |
| 分析正在运行 | 409 | 40911 | 等待旧分析结束后重试 |

`40912`、`40913` 是监测域新增错误码；实施时在 change-note 登记，集成阶段再同步总 API 文档。

### 4.3 首次投递响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 123,
    "job_id": "7fd5e96f-4ea2-4b67-b2df-7116fb563d7a",
    "status": "queued",
    "eligible_attempt_count": 8,
    "queued": true,
    "deduplicated": false
  }
}
```

### 4.4 无操作响应

已完整 Run：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 123,
    "job_id": null,
    "status": "noop_completed",
    "eligible_attempt_count": 0,
    "queued": false,
    "deduplicated": false
  }
}
```

无候选 Attempt 时仅将 `status` 改为 `no_eligible_attempts`。

## 5. 异步任务状态

### 5.1 Actor

新增 collection 队列 Actor：

```text
backfill_failed_collections(run_id: int, job_id: str)
```

Actor 使用 `max_retries=0`。外部错误由业务流程逐 Batch/Attempt 隔离并记录，避免 Dramatiq 重试整个任务造成已成功记录被反复扫描。用户可在失败或未完全恢复后再次调用触发接口。

### 5.2 `result_json` 结构

最近一次任务写入：

```text
MonitorRun.result_json.collection_backfill_runtime
```

示例：

```json
{
  "job_id": "7fd5e96f-4ea2-4b67-b2df-7116fb563d7a",
  "status": "completed",
  "eligible_attempt_count": 8,
  "checked_batch_count": 3,
  "provider_incomplete_batch_count": 1,
  "request_failed_batch_count": 0,
  "checked_attempt_count": 6,
  "recovered_attempt_count": 5,
  "duplicate_attempt_count": 0,
  "provider_failed_attempt_count": 1,
  "request_failed_attempt_count": 0,
  "remaining_eligible_attempt_count": 2,
  "analysis_queued": true,
  "started_at": "2026-08-12T10:00:00",
  "finished_at": "2026-08-12T10:00:08",
  "error_summary": null
}
```

状态枚举：

| 状态 | 含义 |
| --- | --- |
| `queued` | API 已认领并投递 |
| `running` | Actor 已开始且 `job_id` 仍有效 |
| `completed` | 本次扫描完成；允许仍有上游未完成或请求失败的候选 |
| `failed` | Actor 级错误导致无法完成扫描，例如运行配置/凭证不可用或候选查询失败 |

`completed` 表示本次补录扫描结束，不等同于 Run 已完整。调用方以计数和 Run 的 `collection_status` 判断结果。

每次更新必须在 Run 行锁下重新读取最新 `result_json` 并做字典合并，只覆盖 `collection_backfill_runtime`，保留 `analysis_runtime`、错误摘要、缓存等其他现有字段。错误摘要必须脱敏且限制长度；不得写入 API Key、Bearer Token、完整 Authorization header 或连接串。

### 5.3 查询方式

不新增任务查询接口。调用方通过现有：

```http
GET /api/geo-monitoring/runs/{run_id}
```

读取 `data.result_json.collection_backfill_runtime`。现有 Run 详情已暴露 `result_json`。

## 6. 候选筛选

### 6.1 精确筛选条件

补录服务通过 `MonitorRun → ProviderBatch → CollectionAttempt → Observation` 联查，只选择同时满足以下条件的记录：

```text
MonitorRun.id = :run_id
MonitorRun.is_deleted = false
MonitorRun.collection_source = 'molizhishu'
MonitorRun.collection_status IN ('partial_success', 'failed')
MonitorRun.status IN RUN_TERMINAL_STATUSES

ProviderBatch.run_id = MonitorRun.id
ProviderBatch.is_deleted = false
ProviderBatch.provider_task_id IS NOT NULL

CollectionAttempt.provider_batch_id = ProviderBatch.id
CollectionAttempt.provider_task_id = ProviderBatch.provider_task_id
CollectionAttempt.provider_subtask_id IS NOT NULL
CollectionAttempt.provider_status = 'failed'
CollectionAttempt.error_code = 'pending'
CollectionAttempt.error_message LIKE '%batch poll limit exceeded%'

Observation.id = CollectionAttempt.observation_id
Observation.run_id = MonitorRun.id
Observation.status = 'failed'
```

同时要求 provider task/subtask ID 去除首尾空白后非空。查询按 `ProviderBatch.id`、`CollectionAttempt.id` 稳定排序。

候选资格既在 API 认领前统计，也在 Actor 外部请求前重新检查。API 的数量是投递时快照，最终数量允许因 callback 先到而下降。

### 6.2 明确排除

- `error_code != pending`。
- 错误信息不是 poll-limit 标记。
- Observation 已成功、取消或不属于该 Run。
- Attempt 未关联当前 Run 的 ProviderBatch。
- Attempt 与 Batch 的 `provider_task_id` 不一致。
- provider task/subtask ID 缺失。
- Run/Batch 已软删除，或 Run 已取消。

## 7. 数据流与事务边界

### 7.1 API 认领

```text
BEGIN
  SELECT MonitorRun ... FOR UPDATE（含租户门禁）
  校验采集源、Run/采集/分析状态
  统计候选 Attempt
  检查现有 collection_backfill_runtime
  生成 job_id，合并写 queued 状态
COMMIT
backfill_failed_collections.send(run_id, job_id)
```

若 broker 投递同步失败，API 再以短事务把同一 `job_id` 标为 `failed`，返回可识别的服务异常；不得留下永久 `queued` 假状态。

### 7.2 Actor 扫描

```text
1. 锁定 Run，校验 job_id + status=queued，改为 running，提交
2. 短事务读取候选 Batch/Attempt 标识快照，提交
3. 按 Batch 顺序处理：
   3.1 事务外 GET /task/status/{taskId}
   3.2 data.status != completed → 记录 incomplete，继续下一 Batch
   3.3 data.status = completed → 逐候选 Attempt 处理
4. 每个 Attempt：
   4.1 短事务重查候选资格；已被 callback 修复则记 duplicate/skip
   4.2 事务外 GET /task/result/{taskId}/{subTaskId}
   4.3 把已知 taskId/subTaskId 合并进响应 data，构造标准 provider payload
   4.4 新会话调用 handle_molizhishu_callback，复用唯一结果写入路径
5. 刷新涉及的 Batch 和 Run 恢复聚合
6. 重新统计 remaining_eligible_attempt_count
7. 若至少恢复一条 Observation，失效旧完整性结论并入队分析重算
8. 写 completed/failed 终态和计数
```

一个 Run 的补录 Actor 内部顺序调用第三方接口，不额外制造请求突发；多个 Run 的并发由现有 collection worker 并发度控制。

### 7.3 第三方接口门禁

对每个 ProviderBatch 先调用模力指数“查询任务状态”接口。只有响应 envelope 成功且 `data.status == completed` 才进入子任务查询。

Batch 未完成时：

- 不调用该 Batch 的 result 接口。
- 不修改本地 Attempt/Observation 失败状态。
- 增加 `provider_incomplete_batch_count`。
- 继续处理其他 Batch，不让单 Batch 阻断整个 Run。

### 7.4 标准结果 payload

子任务结果接口的 `data` 不一定包含父 `taskId`。补录服务使用本地已验证 ID 补齐：

```json
{
  "data": {
    "taskId": "provider-task-id",
    "subTaskId": "provider-subtask-id",
    "status": "completed",
    "answerContent": "...",
    "referenceList": [],
    "citationList": []
  }
}
```

该 payload 交给 `handle_molizhishu_callback()`，由其完成唯一键解析、幂等判定、provider 结果归一化和事实写入。补录服务不得自行复制字段映射。

### 7.5 数据库短事务原则

- 模力指数 HTTP 请求前必须提交/回滚当前事务。
- 每个子任务独立写入；单条失败不回滚其他成功项。
- 写 Observation 前沿用现有 `SELECT ... FOR UPDATE`。
- Run runtime、恢复聚合和分析认领分别使用短事务。
- 任何异常路径都关闭 session；不得在网络 await 期间持有行锁。

## 8. 结果写入与状态修正

### 8.1 成功恢复

补录取得结果后必须先复用现有 callback/Observation 成功路径更新单条事实，再刷新
ProviderBatch，最后以整个 Run 的 Observation 事实矩阵重新聚合 MonitorRun。禁止只把
Observation 改为成功而遗漏 Attempt、Batch 或 Run 计数。

#### 8.1.1 `geo_collection_attempt`

成功恢复对应的原 Attempt，不创建新 Attempt、不增加 `attempt_no`：

| 字段 | 更新规则 |
| --- | --- |
| `provider_status` | 置为 `success` |
| `provider_request_id` | 写入本次结果对应的 provider subTaskId（沿用现有成功写入语义） |
| `provider_result_json` | 写入现有持久化路径定义的脱敏结果摘要；完整上游响应由 Observation 的 `raw_response_json` 保存 |
| `error_code` | 清空原 `pending` |
| `error_message` | 清空原 `molizhishu batch poll limit exceeded` |
| `finished_at` | 更新为补录成功写入时间 |
| `response_http_status` | result 请求能取得 HTTP 状态时写入实际状态；当前适配层未透出时保持原值/空值，不伪造 |

`provider_batch_id`、`provider_task_id`、`provider_subtask_id`、`provider_platform_code`、
`provider_mode`、`request_json`、`started_at` 和 `attempt_no` 保持原记录语义，不因补录重建。

#### 8.1.2 `geo_observation`

成功结果按现有 `persist_observation_success()` 语义更新：

| 字段 | 更新规则 |
| --- | --- |
| `status` | `failed → running → success`；中间态用于复用现有短事务写入门禁 |
| `is_valid` | 按标准化回答是否非空重新计算 |
| `invalid_reason` | 有效回答置空；空回答使用现有空答案原因 |
| `raw_text` / `normalized_text` | 写入上游回答和统一标准化文本 |
| `model_name` | 写入当前平台解析出的模型名 |
| `prompt_tokens` / `completion_tokens` / `total_tokens` | 按 provider 标准答案 usage 写入；上游未提供时沿用现有 `0` 语义 |
| `latency_ms` | 按标准答案写入；补录接口不自行推算第三方历史耗时 |
| `collected_at` | 写入本地成功补录落库时间 |
| `page_screenshot_url` | 写入上游 `pageScreenshot` |
| `provider_sentiment` | 写入上游 `sentiment` |
| `reasoning_summary` / `reasoning_content` | 写入上游 `reasoningProcess` |
| `raw_response_json` | 保存经现有安全边界处理的完整 result 响应，标识其来自补录结果路径 |

`project_id`、`run_id`、`prompt_id`、`platform_code`、`contains_brand`、
`contains_brand_match_json` 和版本字段不得因补录改变。引用继续写入
`geo_observation_citation`：复用现有引用映射，按 Observation 幂等落库，不产生重复事实。

#### 8.1.3 `geo_provider_batch`

每个 Batch 的候选 Attempt 处理完后，必须基于该 Batch 关联 Observation 的当前状态调用
`refresh_batch_counters()`，而不是按本次恢复数对旧计数做增减：

```text
completed_items = count(Observation.status = 'success')
failed_items = count(Observation.status IN ('failed', 'cancelled'))
```

`status` 按现有规则重新推断：

| 条件 | `geo_provider_batch.status` |
| --- | --- |
| `completed_items == total_items` | `completed` |
| `completed_items == 0` 且 `failed_items == total_items` | `failed` |
| 已全部终态且成功、失败/取消混合 | `partial_completed` |
| 尚有未终态 Observation | 保持/修正为 `processing` |

同时将最新第三方主任务状态响应合并写入 `raw_status_json`。本功能明确更新
`status`、`completed_items`、`failed_items`；`total_items` 不变，已有 `completed_at`
保持不变，仅在 Batch 首次进入终态且原值为空时补写。

#### 8.1.4 `geo_monitor_run`

所有 Batch/Attempt 处理结束后，无论本次是恢复成功、上游真实失败还是仍有未完成 Batch，
都必须对 Run 执行一次最终事实聚合。以下字段从整个 Run 的 Observation 当前事实重算，
不得以“旧值 ± 本次处理数”的方式更新：

```text
success_count = count(Observation.status = 'success')
failed_count = count(Observation.status = 'failed')
cancelled_count = count(Observation.status = 'cancelled')
valid_count = count(Observation.status = 'success' AND is_valid = true)
total = MonitorRun.total_tasks or MonitorRun.expected_query_count

success_query_count = success_count
failed_query_count = failed_count
valid_answer_count = valid_count
succeeded_tasks = success_count
failed_tasks = failed_count
cancelled_tasks = cancelled_count
data_completeness_rate = valid_count / total（total > 0，Decimal 保留 4 位）
                         否则为 0
error_summary = 重新汇总仍处于 failed 的 Observation 对应最近一次 Attempt 错误
```

因此本功能明确更新用户指定的 `success_query_count`、`failed_query_count`、
`valid_answer_count`、`data_completeness_rate`、`succeeded_tasks`、`failed_tasks`、
`error_summary`；同时为保持现有聚合不变量同步重算 `cancelled_tasks`。`total_tasks`、
`expected_query_count` 不因补录改变。

### 8.2 上游真实失败

若 result 返回 `failed/error/stopped`：

- 不把 Observation 恢复为成功。
- 更新 Attempt 的 `provider_status`、provider 结果、真实错误分类/脱敏消息和结束时间。
- Observation 保持 `failed`，`stopped` 映射为 `cancelled` 时沿用现有 provider 写入语义。
- 清除“轮询超限候选”语义，使该 Attempt 不再被下一次补录选中。
- 增加 `provider_failed_attempt_count`，继续其他 Attempt。

若 result 仍是 `pending/assigned/processing`，保持本地 poll-limit 失败和候选资格，供以后再次补录。

### 8.3 Run 恢复聚合

现有 `refresh_run_aggregation()` 为保护已终态状态，只对非终态 Run 推断自然终态。本功能需要新增一个范围受限的恢复聚合函数，内部复用相同计数口径，但只允许本设计的终态、未删除模力指数 Run：

| Observation 汇总 | Run 状态 |
| --- | --- |
| 全部 `success` | `status=completed`、`collection_status=completed` |
| success 与 failed/cancelled 混合 | `status=partial_success`、`collection_status=partial_success` |
| 全部 failed | `status=failed`、`collection_status=failed` |
| 全部 cancelled | `status=cancelled`、`collection_status=cancelled`（仅可能由本次查询确认上游全部 `stopped` 产生） |

无论状态如何变化，均不修改原 `completed_at/finished_at`，避免补录执行时间改变历史 Run 的周期归属。`data_completeness_rate` 仍按有效 Observation/总任务数计算，可能在 `collection_status=completed` 时小于 1（例如 provider 完成但答案归一化后无效）；采集完成率和有效数据完整率继续保持不同语义。

恢复聚合不得处理调用前已经 cancelled 或软删除的 Run；但补录查询若确认全部原假失败
子任务实际为 `stopped`，应沿用现有自然聚合语义把原 failed Run 收敛为 cancelled。

聚合执行顺序固定为：单 Attempt/Observation 成功或真实失败写入提交 → 对受影响 Batch
刷新 `status/completed_items/failed_items` 并提交 → 全部 Batch 扫描结束后统一刷新 Run
计数、完整率、错误摘要与状态并提交 → 最后才允许投递分析重跑。分析任务不得读取到
“Observation 已恢复但 Batch/Run 聚合仍是旧值”的中间完成态。

### 8.4 完整性与分析

只要 `recovered_attempt_count > 0`：

1. 把旧 `fact_integrity_status` 置为 `pending`，并将 `fact_integrity_checked_at`、`fact_integrity_report_json` 置空，避免修改事实后仍暴露过期的 `passed` 结论；这里清除的是完整性检查报告字段，不删除已生成的报告文件。
2. 调用 `retrigger_run_analysis_after_recovery()`，最终复用 `maybe_enqueue_run_analysis(force=True)` 将 `analysis_status` 置为 `pending` 并投递分析。
3. 新分析完成后继续走现有事实完整性校验和发布流程，恢复 `fact_integrity_status=passed/failed`。

没有恢复任何 Observation 时不重跑分析，避免无意义的 LLM 调用。

若分析配置缺失或入队失败，已恢复的采集事实不回滚；任务记录
`analysis_queued=false` 和脱敏 `error_summary`。运维人员可修复配置后调用现有
`POST /runs/{run_id}/analyze`。

既有报告文件不自动重生成；它们作为当时生成的历史制品保留。需要最新报告时，在补录后的分析与完整性门禁通过后重新创建报告。

## 9. 并发与幂等

### 9.1 API/队列幂等

- Run 行锁内检查并写入 runtime，保证并发触发只产生一个活动 `job_id`。
- 重复 HTTP 请求返回同一 `job_id`，`deduplicated=true`。
- Actor 只有在 runtime 的 `job_id` 匹配且状态为 `queued` 时才能改为 `running`。
- 旧 Actor 消息、重复消息或已经终态的 job 直接退出，不能覆盖新 job 状态。

### 9.2 callback/补录并发

- 外部请求前重查 Attempt/Observation 候选资格。
- callback 先恢复：补录重查时跳过；若请求已发出，写入时命中 `duplicate`。
- 补录先恢复：后到 callback 命中 `duplicate`。
- Provider 唯一索引 `(provider_mode, provider_task_id, provider_subtask_id)` 和 Observation 行锁保证只落一份事实。
- 引用沿用现有“Observation 已有引用则不重复插入”语义。

### 9.3 与分析互斥

补录 API 在 `analysis_status=running` 时返回 `40911`。为封闭“补录已入队后又手工触发分析”的反向竞态，现有手工分析入口也需在 Run 行锁下检查：

```text
result_json.collection_backfill_runtime.status IN ('queued', 'running')
```

命中时返回 HTTP 409、`code=40914`（“采集补录正在进行，暂不可触发分析”）。补录 Actor 在准备恢复事实及分析入队前再次检查该互斥条件。这样旧分析不会在补录后的新分析之后覆盖结果。

`40914` 同样在监测侧 change-note 登记。

## 10. 异常处理

| 场景 | 行为 |
| --- | --- |
| Batch 状态请求失败 | 计入 request failure，记录脱敏摘要，继续下一 Batch |
| Batch 未 completed | 跳过该 Batch，不修改本地失败事实 |
| 子任务请求失败/响应不可解析 | 计入 request failure，保持候选，继续下一 Attempt |
| 子任务仍 pending | 保持 poll-limit 假失败，允许下次重试 |
| 子任务显式失败/stopped | 更新真实终态，移出候选，不恢复答案 |
| 子任务 completed 但答案非法/为空 | 复用 adapter 校验；Attempt 改记 `invalid_request` 等真实解析失败并移出 poll-limit 候选，Observation 保持 failed |
| callback 已先恢复 | 记 duplicate/skip，不重复写入 |
| Run 中途被软删除/取消 | 停止后续写入，任务以 failed/ignored 收尾，不复活 Run |
| 单条数据库写入失败 | 回滚该条短事务，记录后继续；Run 级不可恢复错误才终止 Actor |
| 分析入队失败 | 保留已恢复事实，runtime 标记 `analysis_queued=false` |

Actor 级 `failed` 与扫描级 `completed` 的边界：如果还能安全继续扫描，则以 `completed` 收尾并通过计数呈现部分失败；只有无法建立运行环境、无法读取候选、Run/job 身份失效等导致整个扫描无法执行时才记 `failed`。

## 11. 组件与文件规划

实施计划可按现有模块边界落位：

| 组件 | 预期改动 |
| --- | --- |
| `backend/app/geo_monitoring/api/runs.py` | 新增触发路由 |
| `backend/app/geo_monitoring/schemas.py` | 新增补录触发响应模型/runtime 类型（如实际 API 风格需要） |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 候选查询、任务认领、Actor 编排辅助、恢复聚合与 runtime 更新 |
| `backend/app/worker/actors/collection.py` | 新增补录 Actor，调用异步 service |
| `backend/app/geo_monitoring/services/collection.py` | 仅提炼/开放必要的既有 provider 结果路由能力，不复制实现 |
| `backend/app/geo_monitoring/api/analysis.py` | 增加活动补录任务互斥门禁 |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py` | API 与 service/Actor 专项测试 |
| 现有 molizhishu/analysis 测试 | 补充必要回归，不大范围重写 fixture |

是否单独创建 `collection_backfill.py` 以实施时的职责清晰度为准；该模块只负责本功能编排，不应重新实现 adapter 或事实持久化。

## 12. 测试与验收

本功能属于可自动测试的业务行为变更，采用 Red-Green TDD。

### 12.1 API

1. `partial_success/failed + molizhishu + 有候选`：写 queued、投递一次 Actor、返回 job 信息。
2. `collection_status=completed`：`noop_completed`，不查询 provider、不投递。
3. 无候选：`no_eligible_attempts`，不投递。
4. 非 molizhishu：HTTP 409 / `40912`。
5. running/pending/cancelled 等状态：HTTP 409 / `40913`。
6. `analysis_status=running`：HTTP 409 / `40911`。
7. Run 不存在、软删除、其他租户：404 / `40400`。
8. 两个并发/连续请求：只投递一次，第二次返回相同 job_id。
9. broker send 失败：runtime 不停留在 queued。

### 12.2 候选筛选

矩阵覆盖 `provider_status`、`error_code`、错误文本、Observation 状态、Batch 关联、taskId 一致性、空 subTaskId 和软删除条件；断言只有 poll-limit 假失败入选。

### 12.3 Provider 数据流

1. Batch `completed` 才调用 result。
2. 一个 Batch 未完成不影响后续已完成 Batch。
3. status/result HTTP 在无未提交事务、无行锁期间执行。
4. completed 结果正确补齐 taskId/subTaskId 并进入现有 callback 路径。
5. pending、failed/error、stopped、非法 envelope 和网络失败分别符合 §8.2/§10。

### 12.4 回填事实

断言回答、标准化文本、截图、provider 情感、推理、原始响应、引用及 Attempt 终态正确；
Attempt 的 `provider_status/provider_request_id/provider_result_json/finished_at` 已更新且
poll-limit `error_code/error_message` 已清空；Observation 的
`status/is_valid/invalid_reason` 与全部结果字段符合 §8.1.2；已有引用不重复插入；真实失败
不误恢复。

### 12.5 聚合与分析

1. 全部 Observation 恢复为 success：Run 变 completed。
2. 部分恢复：Run 保持 partial_success；全部仍失败：保持 failed。
3. Run 的 `success_query_count/failed_query_count/valid_answer_count`、
   `succeeded_tasks/failed_tasks/cancelled_tasks`、`data_completeness_rate` 和
   `error_summary` 均从全量 Observation 重算，不受种子旧值影响。
4. `completed_at/finished_at` 不变，`total_tasks/expected_query_count` 不变。
5. 每个受影响 Batch 的 `status/completed_items/failed_items` 从关联 Observation 重算，
   不受种子旧值影响；`total_items` 不变。
6. 验证更新顺序：分析入队发生在 Attempt/Observation、Batch、Run 聚合提交之后。
7. 有恢复才将完整性置 pending 并调用 `force=True` 分析入队。
8. 无恢复不调用 LLM/分析队列，但仍执行最终 Run 聚合以修正真实失败/error_summary。
9. 活动补录期间手工 `/analyze` 返回 `40914`。
10. 分析入队失败不回滚已恢复事实。

### 12.6 并发和故障隔离

1. callback 先到、补录先到、重复 Actor 消息均只产生一份 Observation/引用事实。
2. 单 Batch/Attempt 请求或写入失败不影响其他候选。
3. Actor 的旧 job_id 不能覆盖新任务 runtime。
4. 中途取消/软删除 Run 不产生晚到写入或分析任务。
5. 日志、API 响应和 `result_json` 不包含凭证。

### 12.7 建议验证命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_collection.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_analysis_actor.py
```

按实际改动补充 Run 生命周期和 API 合同专项测试。测试使用 mock HTTP、Stub broker 和 Fake Agent LLM，不连接或计费真实模力指数/LLM。

## 13. 文档与迁移影响

- 不新增数据库表或字段，无 Alembic migration。
- 新增监测侧 change-note，记录接口、错误码、状态机、测试和生命周期影响。
- 更新 `docs/geo-monitor/采集任务生命周期说明.md`，补充手工补录和分析互斥流程。
- 当前为功能分支，按仓库规则不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；由集成阶段依据 change-note 同步。
- 无 `.env.example`、Docker、README 或部署配置变化；复用现有模力指数凭证、base URL、超时和 collection 队列。

## 14. 完成标准

1. API 只对已结束且不完整的模力指数 Run 开放，完整 Run 幂等 no-op。
2. 只有 poll-limit 假失败被查询和恢复。
3. 第三方主任务未 completed 时绝不查询子任务结果。
4. 外部 HTTP 全部位于数据库事务之外。
5. 回填复用现有唯一 provider 结果写入链路，重复请求/callback 不产生重复事实。
6. Batch/Run 聚合和历史完成时间符合设计。
7. 至少恢复一条时旧完整性结论失效并异步重跑分析；无恢复时不调用 LLM。
8. 补录与分析互斥，旧结果不能覆盖新结果。
9. 最近任务状态可从 Run 详情读取，错误脱敏。
10. 专项及风险匹配回归测试通过，change-note 和生命周期文档齐全。
