# Monitor Run 项目流程收尾与作品引用追踪设计

**日期：** 2026-08-11

**状态：** 2026-08-12 已修订：监测域提供模式感知的引用追踪触发接口；项目负责人决定在各项目流程的何处调用

**范围：** 自动全流程与手动仅采集两种 Run 模式、采集事实冻结锁协议、双触发门禁、共用作品引用追踪执行器、状态复用、取消释放、异常恢复、并发幂等和测试

**不在范围：** 时间窗口、强制超时、定时扫描、前端页面改造、作品链接检查改造、存量 Run 自动回填

## 1. 背景

项目运行存在两种明确的业务模式：自动运行执行采集、项目原有回答分析和事实完整性校验等完整流程；手动运行只执行采集，不进入项目原有分析。监测域不决定项目级调用位置，而是提供同一个模式感知的作品引用追踪触发接口：项目负责人在 `full` 的分析和事实完整性校验通过后调用，在 `collection_only` 的采集完成后调用。

采集阶段已经持久化 `ObservationCitation`、`is_citation`、标准化 URL 和回答有效性，因此手动 Run 的作品引用匹配不依赖 LLM、项目原有回答分析或完整性发布。分析与完整性仍然是自动全流程 Run 的发布门禁，不能被作品引用追踪绕过。

因此本设计采用“两个上游门禁、一个引用追踪执行器”：运行模式决定何时允许入队，URL 匹配、去重、统计、快照发布和失败重试保持单一实现。

## 2. 已确认决策

1. 每个新 Run 持久化不可变 `workflow_mode`：自动运行是 `full`，手动运行是 `collection_only`；不得仅凭 `trigger_type` 推断，因为 `retry` 无法表达原始流程模式。
2. 删除全部 60/120 分钟限制，不保存分析最早时间或采集硬截止时间；不增加新的硬超时、心跳、自动退避或 stale 回收机制。
3. `on_observation_terminal()` 只刷新并提交 Run 基础计数和采集状态；不得收口 Run、派发分析或派发作品引用追踪。
4. `full`：项目负责人先调用既有 finalize/analysis 编排；只有 `analysis_status IN ('completed', 'partial_success')` 且 `fact_integrity_status='passed'` 时，引用追踪触发接口才允许投递。
5. `collection_only`：不运行项目原有分析、事实完整性校验或报告生成；项目负责人调用引用追踪触发接口时，该接口在确认采集终态后写入收口屏障并投递追踪。
6. 两种模式共用同一个引用追踪 Actor、URL 匹配 SQL、状态机、快照结构和显式失败重试接口；只允许门禁策略不同。
7. 报告生成不是引用追踪前置条件。`full` 的确定终点是分析发布并通过事实完整性校验。
8. 作品引用追踪继续复用 `geo_monitor_run` 保存阶段状态，不新增任务表或引用事实表。
9. 引用明细仍随单条回答采集立即落库，作品链接检查继续独立运行；引用追踪不调用 LLM、Provider、DNS 或作品页面 HTTP。
10. 作品引用追踪只由公开 trigger 接口投递；项目负责人负责将它接入项目自动流程或手动流程。页面无需自行决定触发时机，公开接口同时承担幂等恢复和显式失败重试。
11. 所有采集写事务与采集收口共享同一个 Run 行锁；屏障成功后，晚到采集写入必须 ignored。
12. 软删除、跨租户和不存在的 Run 统一返回 `40400`；可见但 cancelled 的 Run 返回 `40910`。
13. `full` 的分析失败重跑和强制重分析必须重新把引用追踪准备为 pending，并与同项目其他活动 Run 串行；`collection_only` 不允许通过分析接口隐式升级为 `full`。
14. `full` 的完整性复查撤销 passed 状态时，已有引用追踪快照同步失效；`collection_only` 没有事实完整性状态依赖。
15. 现有 Provider 请求超时、Worker 安全时限和既有分析 stale 保护不在本设计改造范围。

## 3. 目标流程

```mermaid
flowchart TD
    A["回答与引用采集"] --> B["所有采集任务终态；仅刷新 Run 聚合"]
    B --> C{"项目负责人调用位置"}
    C -- "full：finalize / 分析完成 / 完整性通过" --> D["调用引用追踪 trigger"]
    C -- "collection_only：采集完成" --> D
    D --> E{"workflow_mode 门禁"}
    E -- "full：分析与完整性已通过" --> I["入队共用作品引用追踪 Actor"]
    E -- "collection_only：接口内收口采集事实" --> I
    I --> K["URL 匹配、去重和 Run 快照"]
    K --> L["completed / failed"]
```

监测域不从采集终态事件或分析 Actor 自动推进追踪。项目负责人只需在其确定的流程节点调用同一 trigger；重复调用、重复消息和运维恢复由 Run 状态机幂等收敛。

## 4. 采集事实和基础计数

### 4.1 单条事实继续立即保存

每条回答采集成功后继续立即提交：

- `geo_observation` 回答事实；
- `geo_observation_citation` 引用明细；
- `geo_collection_attempt` 采集尝试；
- 品牌、信源及 URL 规范化相关事实。

该行为不等待项目流程收尾。原因是单条事实落库是数据安全边界，负载也显著低于外部采集和 LLM 分析。

### 4.2 采集写入与 finalize 的共同锁协议

只检查 `workflow_finalized_at` 不足以冻结事实，因为检查与写入之间存在并发窗口。所有会修改 Run 采集事实的事务必须使用统一锁顺序：

```text
MonitorProject（仅创建、取消、旧 Run 重启时）
→ MonitorRun FOR UPDATE
→ ProviderBatch / Observation FOR UPDATE
→ CollectionAttempt / ObservationCitation
```

单条写回在已知 Observation ID 时，先只读取得 `run_id`，再锁 Run，检查 Run 未删除、未取消且 `workflow_finalized_at IS NULL`，最后锁 Observation 并重新验证归属和状态。Provider callback、轮询恢复、官方采集成功/失败、Observation 认领和 ProviderBatch 终态写回都使用同一规则。

该协议保证只有两种结果：

- 采集写事务先获得 Run 锁：它提交后 finalize 才能继续，finalize 看到最新事实；
- finalize 先获得 Run 锁：晚到写事务随后看到已收尾屏障，返回 `ignored`，不修改任何采集事实。

Provider、LLM、DNS、作品页面和 Broker 调用不得发生在持有数据库行锁的事务内。

### 4.3 采集终态事件与外部编排边界

`on_observation_terminal()` 及 ProviderBatch 终态写回只刷新聚合并提交。它们不调用 finalize、分析或追踪 Broker。项目负责人通过既有流程 API 与下列引用追踪 trigger 进行编排；引用追踪接口执行：

1. 对 `full`：只检查已持久化的收口、分析和完整性门禁，再投递追踪；
2. 对 `collection_only`：锁定 Run、刷新聚合、复查所有采集前置任务，首次写入 `workflow_finalized_at` 后提交，再投递追踪；
3. 对未就绪 Run：返回 `40910` 与既有阻塞/上游错误语义，不写收口屏障、不投递。

终态写回函数不得直接执行 LLM 分析、引用匹配或 Broker 调用。trigger 的收口检查必须重新读取 Run 并检查全部 Observation、CollectionAttempt 和 ProviderBatch 状态；Broker 调用必须发生在收口事务提交后。

## 5. 采集收口与显式恢复入口

### 5.1 API

```http
POST /api/geo-monitoring/runs/{run_id}/finalize
POST /api/v1/geo-monitoring/runs/{run_id}/finalize
```

用途：作为完整流程的收口与分析恢复入口，也供运维显式确认 `full` Run 已满足收口条件。它不投递作品引用追踪；追踪一律由本设计的 trigger 接口投递。

普通响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 123,
    "workflow_finalized": true,
    "workflow_finalized_at": "2026-08-11T14:30:00",
    "workflow_mode": "full",
    "next_stage_queued": true,
    "analysis_status": "pending",
    "citation_tracking_status": "pending"
  }
}
```

接口使用现有 Bearer 鉴权、租户隔离和 Run 可见性规则。跨租户或不可见 Run 使用 `40400` 隐藏语义。

错误语义固定为：不存在、跨租户和软删除 Run 返回 `40400`；可见但 cancelled 的 Run 返回 `40910`。finalize 不得绕过现有未删除查询去识别软删除 Run。

### 5.2 前置任务终态检查

收尾接口直接锁定 Run 行后检查；finalize 不锁 Project，Project 行锁仅用于创建、取消和重激活流程：

- Observation 不存在 `pending/running`；
- CollectionAttempt 不存在 `pending/running/submitted`；
- ProviderBatch 全部处于 `completed/partial_completed/failed/cancelled`；
- Run 未删除、未取消；
- Run 的采集状态已经是终态。

任一条件不满足时：

- 不写 `workflow_finalized_at`；
- 不修改 `analysis_status`；
- 不发送分析消息；
- 返回 HTTP 409、业务码 `40910`；
- `data` 返回各类未终态任务数量，便于调用方定位。

监测数据库不可见的外部任务不作为本功能门禁。项目负责人决定何时调用 finalize、分析和引用追踪 trigger；手动运行的业务边界明确为仅采集加作品引用追踪。

### 5.3 收尾事务

finalize 显式恢复检查通过后，在同一短事务中：

1. 再次执行 `refresh_run_aggregation()`，确保使用最新已提交事实；
2. 写入 `workflow_finalized_at=now`；
3. 保留现有采集终态和 `completed_at/finished_at` 语义；
4. 提交事务；
5. 对 `full`，事务提交后调用统一分析入队服务；`collection_only` 不经此接口路由引用追踪。

接口不执行 Provider、LLM 或作品 URL 外部请求。

重复 finalize 不改写首次 `workflow_finalized_at`。若上一次阶段消息未成功投递，重复调用可以再次调用统一推进服务；若对应阶段已经 pending/running/completed，则只返回当前状态，不重复投递。

### 5.4 取消未收尾的终态 Run

现有 cancel 接口增加“取消后置工作流”语义，解决采集已终态但长期未 finalize 时项目永久阻塞的问题：

- 采集仍活动时，保持现有取消采集行为；
- 采集已终态、`workflow_finalized_at IS NULL` 时，允许取消整个 Run 后置流程；
- 保留 Observation/Citation、采集计数和真实 `collection_status`；
- `run.status=cancelled`、`analysis_status=skipped`、`citation_tracking_status=skipped`；
- 跳过原因 `run_cancelled`，并在 `result_json.workflow_cancel` 记录取消时间；
- 后续 finalize 返回 `40910`；
- 项目不再被该 Run 阻塞。

本设计不增加新的 abandon API。停止监测的软删除语义保持不变。

## 6. 分析触发规则

### 6.1 `full` 模式的分析触发条件

`maybe_enqueue_run_analysis()` 增加持久化门禁：

```text
workflow_finalized_at IS NOT NULL
AND workflow_mode = 'full'
AND collection_status 是终态
AND 不存在进行中的采集任务
AND valid_answer_count > 0
```

显式 finalize 恢复和手工分析共用同一个持久化屏障与入队函数。`collection_only` 即使已经写入 `workflow_finalized_at`，也不得进入分析。

### 6.2 手工分析接口

现有：

```http
POST /api/geo-monitoring/runs/{run_id}/analyze
```

继续用于已收尾 `full` Run 的手工重跑或恢复，但不能绕过 `workflow_finalized_at`。未收尾或 `workflow_mode='collection_only'` 时返回 `40910`。

`force=True` 只允许突破分析自身的 completed/failed 幂等状态，不允许突破项目流程收尾和采集终态门禁。

手工重跑或强制重分析属于“重新激活旧 Run”，必须先锁项目再锁 Run，并确认同项目不存在其他活动 Run。若前一次引用追踪仍为 pending/running，返回 `40910`，不得让新旧分析和追踪并行。

允许重跑时，统一执行分析准备：

1. 将 `analysis_status` 置为 pending；
2. 将已终态的引用追踪状态重置为 pending；
3. 清除本次 tracking started/finished/error，保留累计 `attempt_count` 和历史摘要；
4. 提交后再投递分析消息。

这样分析失败后的 `skipped/analysis_failed`、完整性失败后的 `skipped/fact_integrity_failed`，以及已完成 Run 的强制重分析，都能在新分析通过完整性后再次由项目负责人调用追踪 trigger。

### 6.3 无有效答案

收尾成功但 `valid_answer_count=0` 时，两种模式都不发送作品引用追踪任务：

- `analysis_status=skipped`；`collection_only` 本来即为 skipped；
- `citation_tracking_status=skipped`；
- 跳过原因 `no_valid_answers`；
- 不发送 LLM 或作品引用追踪任务。

这仍然是一次成功的采集收口。

## 7. 双门禁后的作品引用追踪

### 7.1 启动条件

共用入队服务先检查两种模式共有条件：`workflow_finalized_at IS NOT NULL`、采集状态终态、Run 未删除且未取消、作品引用追踪功能已启用、至少一个成功有效回答。然后按 `workflow_mode` 选择门禁：

```text
full:
  analysis_status IN ('completed', 'partial_success')
  AND fact_integrity_status = 'passed'

collection_only:
  analysis_status = 'skipped'
  AND fact_integrity_status IS NULL
```

`full` 分析失败时引用追踪进入 `skipped/analysis_failed`；事实完整性失败时进入 `skipped/fact_integrity_failed`。`collection_only` 不运行这两个上游阶段，因此不得因分析或完整性状态被永久留在 pending。

报告状态不作为作品引用追踪前置条件。固定顺序分别是：

```text
full: collection finalize → analysis → fact integrity passed → citation tracking
collection_only: collection finalize → citation tracking
```

### 7.2 执行内容

两种模式的作品引用追踪都只处理当前源 Run：

```text
Observation.run_id = source_run_id
Observation.status = success
Observation.is_valid = true
ObservationCitation.is_citation = true
```

作品范围限定同项目、同租户、未删除的 `TrackedWork` 和 URL alias。继续使用现有 `url_match_version + url_match_hash` 精确匹配，不调用 LLM、Provider 或作品链接 HTTP。

Run 级结果保存：

- `tracked_work_count`；
- `cited_work_count`；
- `citation_count`；
- `citing_prompt_count`；
- `algorithm_version`；
- 受控错误摘要。

零作品或零匹配是正常结果，状态为 `completed`，计数为 0。

TrackedWork 和 URL alias 是独立维护的项目库存，不随 Run finalize 冻结。每次追踪以 `citation_tracking_started_at` 时数据库可见的库存为本次执行口径；库存数、匹配数和去重计数使用单条 SQL/CTE 或同一个数据库一致性快照计算，避免执行中作品增删导致不同计数来自不同数据版本。执行完成后的库存变化只影响实时查询或下一次显式重跑，不回写本次 Run 快照。

完成写回前必须再次锁 Run，并重新检查采集收口、模式对应门禁、删除和取消状态。调用方提供的确定性统计快照不得覆盖 `attempt_count`、started/finished、status、error 等生命周期字段。

### 7.3 事实权威

- Observation/Citation 继续是引用事实唯一权威；`collection_only` 使用已收口的采集事实，`full` 只发布通过完整性校验的事实；
- TrackedWork/URL alias 继续是作品库存唯一权威；
- Run 中只保存本次执行状态和汇总快照；
- 不复制引用明细，不新增作品引用结果表；
- 现有 summary/detail/citations API 继续从权威事实确定性查询。

Run 快照只用于展示本次执行状态和审计，不替代上述实时权威查询。

## 8. `geo_monitor_run` 字段

### 8.1 新增字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `workflow_mode` | `String(30)`, non-null | 不可变运行模式：`full/collection_only` |
| `workflow_finalized_at` | `DateTime`, nullable | 采集事实成功收口时间，也是后续阶段的持久化屏障 |
| `citation_tracking_status` | `String(30)`, non-null | `pending/running/completed/failed/skipped` |
| `citation_tracking_started_at` | `DateTime`, nullable | 引用追踪开始时间 |
| `citation_tracking_finished_at` | `DateTime`, nullable | 引用追踪终态时间 |

不增加：

- `analysis_not_before_at`；
- `collection_hard_deadline_at`；
- `citation_tracking_heartbeat_at`；
- `citation_tracking_next_attempt_at`；
- 独立作品引用追踪任务表。

### 8.2 `result_json`

执行摘要写入：

```json
{
  "workflow_finalize": {
    "trigger_source": "citation_tracking_api",
    "workflow_mode": "collection_only",
    "finalized_at": "2026-08-11T14:30:00"
  },
  "citation_tracking": {
    "algorithm_version": 1,
    "source_run_id": 123,
    "data_basis": "collection",
    "attempt_count": 1,
    "inventory_evaluated_at": "2026-08-11T14:45:00",
    "tracked_work_count": 20,
    "cited_work_count": 6,
    "citation_count": 13,
    "citing_prompt_count": 8,
    "last_error": null,
    "skip_reason": null,
    "invalidated_at": null
  }
}
```

### 8.3 初始值和存量 Run

- 所有新 Run：`citation_tracking_status=pending`；`full` 表示等待采集收口、分析和完整性，`collection_only` 表示只等待采集收口；
- 自动创建入口显式写 `workflow_mode=full`、`fact_integrity_status=pending`；手动创建入口显式写 `workflow_mode=collection_only`、`analysis_status=skipped`、`fact_integrity_status=NULL`；
- 功能关闭不会在 Run 创建时提前设为 skipped；到达各自引用追踪决策点时才设为 `skipped/feature_disabled`；
- 存量 Run 迁移默认：`skipped`，不自动收尾、不自动分析、不回填引用追踪；
- 取消或停止监测：`skipped`，原因 `run_cancelled`。

`workflow_mode` 通过新的前向 Alembic revision 增加，不修改可能已经应用的既有迁移。存量行回填为 `full` 只为满足非空约束；其引用追踪仍保持 `skipped`，不触发历史回填。新 Run 必须由两个生产构造入口显式写入模式，server default 仅作为兼容保护。

## 9. 幂等与并发

### 9.1 收尾接口幂等

同一 Run 重复调用 finalize：

- 第一次检查通过并写 `workflow_finalized_at`；
- 后续调用不改写原收尾时间；
- `full` 的分析 pending/running/completed 时不重复投递；`collection_only` 的 tracking running/completed 时不重复投递；
- 对应下一阶段尚未成功投递或进入可恢复状态时，可再次调用统一推进服务；
- 始终返回同一 Run 当前状态。

### 9.2 分析认领

继续复用现有 `maybe_enqueue_run_analysis()` 和 `begin_run_analysis()` 的 Run 行状态控制。事件、重复 finalize 和手工 analyze 同时发生时，只允许一次有效状态转换和一次正常分析执行。

### 9.3 引用追踪认领

引用追踪 Actor 使用 Run 行锁和条件状态认领：

```text
pending -> running
```

failed 只能先由公开 trigger 的显式恢复路径重置为 pending，Actor 本身不直接认领 failed。重复消息在看到 `running/completed/skipped/failed` 后直接退出。完成写回时再次检查 `workflow_mode` 对应门禁和 Run 未删除/未取消条件。

同项目 Run 的创建入口继续把以下状态视为项目繁忙：

```text
analysis_status in (pending, running)
OR citation_tracking_status in (pending, running)
OR 当前采集 Run 尚未终态
```

人工与调度创建都复用同一项目行锁和繁忙判断。引用追踪 `completed/failed/skipped` 后释放项目；不同项目可以并行。

同一项目活动 Run 查询也用于旧 Run 的手工分析重跑和引用追踪 failed 重试。重新激活旧 Run 时若存在另一个活动 Run，返回 `40910`；不能因为旧 Run 当前为终态就绕过项目负载隔离。

## 10. 异常恢复

本设计采用显式重试，不引入新的时间调度系统。

### 10.1 采集收口后的阶段投递失败

`workflow_finalized_at` 已提交但下一阶段消息发送失败时：

- 保留收尾事实；
- `full` 仅在分析仍为未执行的 `pending` 时按既有策略补偿，并在 `result_json.analysis_runtime` 记录受控 `analysis_dispatch_error`；
- `collection_only` 将引用追踪置为 `failed`，记录受控 `tracking_dispatch_error`，允许只重试引用追踪；
- 返回受控失败；
- 自动恢复程序或调用方可以安全地重复调用 finalize；
- 现有手工 analyze 接口也可恢复已收尾 Run。

### 10.2 分析失败

本节只适用于 `full`。沿用现有分析错误记录和手工重跑能力。分析失败不执行引用追踪；tracking 进入 `skipped/analysis_failed`。手工重跑按 §6.2 重新激活 tracking，成功并再次通过完整性检查后由项目负责人调用 trigger。

### 10.3 引用追踪失败

引用追踪失败写 `citation_tracking_status=failed` 和受控 `last_error`。新增公开触发接口用于幂等恢复：

```http
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}/trigger
```

该接口在 pending 时按 `workflow_mode` 检查对应门禁并投递、running/completed 时返回当前状态、failed 时重置并重试、门禁未满足时返回 `40910`。Broker 在请求内明确投递失败时，先持久化 failed 和脱敏错误、清除本轮 dispatch owner，再返回 HTTP 503 / `50303`。failed 重试前必须锁定项目并确认没有同项目其他活动 Run；如果新 Run 已开始，则拒绝重试，避免旧 Run 与新 Run 并行。不再单独提供 retry 接口、自动退避或心跳恢复。

skipped 是终态，公开 trigger 不自动把 skipped 变为 pending。因分析失败、完整性失败或强制重分析需要恢复时，统一走手工分析重跑入口；因 `feature_disabled` 跳过的 Run 不在功能重新开启后自动回填。

### 10.4 收尾后的事实冻结

项目流程成功收尾后，该 Run 的采集事实进入冻结状态。Provider callback、轮询恢复或晚到 Worker 必须在持有 Run 行锁时检查 `workflow_finalized_at`：

- 已收尾则返回 `ignored`；
- 不恢复失败 Observation；
- 不新增 Citation；
- 不触发二次分析。

这样保证分析和引用追踪始终基于收尾时确定的一致事实集。

冻结范围是采集侧对 Observation、ObservationCitation、CollectionAttempt 和 ProviderBatch 的写入。分析阶段拥有的来源分类、事实规范化、确定性指标和 Agent 洞察写入仍可在 finalize 后执行，不得被采集冻结守卫误拦截。

### 10.5 完整性撤销

本节只适用于 `full`。现有完整性审计若把 Run 从 passed 改为 failed，必须同步使引用追踪结果失效：

- `citation_tracking_status=skipped`；
- `skip_reason=fact_integrity_revoked`；
- 在 `result_json.citation_tracking` 写 `invalidated_at`；
- 保留旧统计快照用于审计，但状态接口不得把它表示为当前有效结果；
- 实时作品引用查询继续因 integrity failed 排除该 Run；
- 只有手工重分析并重新通过完整性后才能生成新的有效追踪快照。

## 11. 接口状态查询

Run 详情和进度响应增加：

- `workflow_mode`；
- `workflow_finalized_at`；
- `citation_tracking_status`；
- `citation_tracking_started_at`；
- `citation_tracking_finished_at`。

作品引用追踪状态继续通过：

```http
GET /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}
```

公开状态接口返回 Run ID、`workflow_mode`、上游阶段状态、引用追踪状态、计数结果、跳过原因和受控错误摘要。`trigger_source` 和 `data_basis` 仅保留在内部 `result_json` 审计元数据中，不作为公开响应字段。

## 12. 测试设计

### 12.1 模式创建与路由

1. 自动调度创建的 Run 为 `workflow_mode=full`、`fact_integrity_status=pending`；
2. 手动创建的 Run 为 `workflow_mode=collection_only`、`analysis_status=skipped`、`fact_integrity_status=NULL`；
3. 两类 Run 在任一 Observation 仍活动时都不由采集终态事件推进后置阶段；
4. `collection_only` trigger 在所有采集任务终态时只写一次 `workflow_finalized_at`；
5. `full` 的 finalize 只入队分析；只有外部 trigger 才入队作品引用追踪；
6. 重复终态事件不产生 Broker 消息，重复 trigger 不产生重复投递；
7. 手动 Run 的 `/analyze` 与 force analyze 返回 `40910`，不能隐式改变模式。

### 12.2 双门禁与共用执行器

1. `full` 只有分析 `completed/partial_success` 且完整性 `passed` 才入队追踪；
2. `full` 分析失败或完整性失败分别进入 `skipped/analysis_failed`、`skipped/fact_integrity_failed`；
3. `collection_only` 由 trigger 在采集收口后无需分析和完整性状态即可入队；
4. 两种模式都严格限定当前 `source_run_id`，只匹配 success + valid + citation 事实；
5. 两种模式调用同一 `compute_run_citation_snapshot()`，URL 匹配、去重和快照字段完全一致；
6. 项目级实时 summary/detail/citations 使用同一个模式感知的事实资格谓词，使已收口手动 Run 可见、未通过完整性的 full Run 不可见；
7. 零作品或零匹配均 `completed` 且计数为 0；无有效回答为 `skipped/no_valid_answers`；
8. 不调用 LLM、Provider、DNS 或作品 URL HTTP。

### 12.3 幂等、失败与恢复

1. 重复终态事件、重复 Actor 消息和重复 trigger 只产生一次有效认领；
2. `collection_only` 首次 Broker 投递失败进入可显式恢复的 `failed`，不重跑采集；
3. `full` 分析重跑会把终态 tracking 重置为 pending，并在再次通过完整性后重跑；
4. failed 可由同一个 trigger 接口按模式门禁重试，running/completed 幂等返回；
5. 确定性快照不能覆盖 `attempt_count`、时间戳、错误和历史元数据；
6. 作品库存并发变化时单次执行使用一致数据库快照；
7. 完整性撤销只使 `full` 的已发布快照失效，不影响 `collection_only`。

### 12.4 事实冻结与项目串行

1. 显式收口后 callback、轮询恢复和晚到 Worker 均 ignored；
2. PostgreSQL 双会话覆盖“采集写先锁”和“收口先锁”两种顺序；
3. 分析或引用追踪 pending/running 时，同项目新 Run 被阻止；
4. 终态阶段完成、失败或跳过后释放项目；
5. failed 的旧 Run 在同项目已有新 Run 时不能重试；
6. 不同项目可以并行；
7. 现有导入导出、链接检查和非引用监测接口回归不变。

## 13. 文档与迁移影响

实施阶段需要：

1. 新增前向 Alembic migration，为 `geo_monitor_run` 增加 `workflow_mode` 及约束；不修改可能已应用的既有 migration；
2. 更新监测侧 change-note，记录双运行模式、trigger 调用契约和晚到写入冻结规则；
3. 更新采集生命周期、分析生命周期和作品引用追踪前端对接说明；
4. 当前功能分支不直接修改监测侧总 API 文档和原型映射，由集成分支统一同步；
5. 不修改作品链接检查配置、README 或部署配置，除非实现过程中发现真实影响。

## 14. 验收标准

1. 自动 Run 明确为 `full`，手动 Run 明确为 `collection_only`，模式持久化且不可隐式改变；
2. 采集终态事件不自动收口或投递后置阶段；项目负责人决定调用位置；
3. `full` 仅在收口、分析完成和事实完整性通过后允许 trigger 执行作品引用追踪；
4. `collection_only` 不运行项目原有分析、事实完整性校验和报告，trigger 在采集终态后完成收口并执行作品引用追踪；
5. 两条路径共用同一个引用追踪 Actor、URL 匹配 SQL、状态机和 Run 快照；
6. 手动 Run 的引用统计使用采集阶段已保存并标准化的 Citation，不调用任何外部接口；
7. 报告生成不阻塞作品引用追踪；
8. 引用追踪复用 MonitorRun 状态，不新增任务表或事实表；
9. 收口后事实冻结，晚到采集写入 ignored；
10. 重复终态事件、消息和恢复调用幂等，不重复执行；
11. 引用追踪失败只重试引用追踪，不重跑采集或分析；
12. 同项目流程保持串行，不同项目可以并行；
13. `full` 的分析重跑会重新激活 tracking，完整性撤销会使其已有快照失效；
14. 项目收口不存在 60/120 分钟或硬截止逻辑；
15. 新迁移、change-note、生命周期文档和专项测试与本修订一致。

审核补充：Observation 认领必须能够在 Run 已取消但尚未收口时按 Run → Observation 锁顺序进入，仅将未完成 Observation 收敛为 `cancelled` 后退出。该窄例外不得用于成功/失败写回、ProviderBatch 或 callback，也不得绕过收口后的事实冻结。

## 15. 实施边界

实施计划按以下顺序拆分：

1. 新增 `workflow_mode` migration、ORM、Schema 和两个 Run 创建入口；
2. 增加 collection-only trigger 内的收口和模式门禁，保持 Run-first 事实冻结协议；
3. 把引用追踪的上游门禁改为模式策略，同时复用一个执行器；
4. 把项目级实时引用查询改为同一模式感知的事实资格谓词；
5. 调整显式 finalize、analyze、tracking trigger 的恢复和错误语义；
6. 增加双模式 TDD、并发、幂等、失败恢复和回归测试；
7. 更新 change-note、采集/分析生命周期和前端对接文档；
8. 运行专项回归、迁移验证和完整后端回归。

本修订尚未实施；实现完成前不得继续以“所有引用追踪都必须等待分析与完整性”为当前目标行为。
