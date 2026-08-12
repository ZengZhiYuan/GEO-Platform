# Run 作品引用追踪独立接口设计

**日期：** 2026-08-11

**修订日期：** 2026-08-12

**状态：** 已实施并完成专项验证

## 1. 目标

作品引用追踪是监测域内一项独立的 Run 后置能力。系统只提供触发和状态查询接口，调用方自行决定在项目流程的哪个节点调用；采集、项目 finalize、分析、事实完整性、报告和调度流程均不得自动触发或编排作品引用追踪。

追踪仍以 `project_id + run_id` 定位事实，并复用现有鉴权、租户隔离、作品库存、URL 精确匹配和 `work_tracking` 队列，但不参与项目 Run 生命周期决策。

## 2. 已确认决策

1. 保留现有独立接口路径，不新增 TrackingJob 表或任务 ID。
2. trigger 的唯一业务前置条件是 Run 采集全部终态。
3. 采集未完成时返回 HTTP 409 / `40910`，不投递任务、不发布半成品快照。
4. trigger 不调用 finalize，不写 `workflow_finalized_at`。
5. trigger 不检查 `workflow_mode`、`analysis_status` 或 `fact_integrity_status`。
6. finalize、分析 Actor、完整性复查、调度和采集终态处理均不调用追踪 trigger 或内部入队函数。
7. 追踪状态不阻塞新 Run、重分析、取消、报告或其他项目生命周期操作。
8. 追踪结果只表示调用时该 Run 已落库的采集引用事实与追踪开始时可见的作品库存，不代表分析或事实完整性结论。
9. 重复 trigger 保持幂等；失败仍由同一 trigger 显式重试。
10. 已取消、软删除、跨租户或不存在的 Run 继续按既有安全边界拒绝。

## 3. API 契约

### 3.1 触发或重试

```http
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}/trigger
POST /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}/trigger
```

处理顺序：

```text
鉴权与项目访问校验
→ 校验 Run 属于项目且可见
→ 锁定 Run 并复查采集终态
→ 按 tracking 状态取得幂等投递权
→ 提交投递所有权
→ 向 work_tracking 队列发送 track_run_citations
→ 返回 queued 与当前状态
```

采集终态检查覆盖：

- Run 未删除、未取消；
- Observation 不存在 `pending/running`；
- CollectionAttempt 不存在 `pending/running/submitted`；
- ProviderBatch 全部处于终态；
- Run 的 `collection_status` 已进入终态。

接口不修改上述采集对象，也不承担采集收口。采集未完成时返回：

```json
{
  "code": 40910,
  "message": "采集前置任务尚未全部结束",
  "data": {
    "observation_count": 1,
    "attempt_count": 0,
    "provider_batch_count": 0
  }
}
```

状态语义：

- `pending`：取得投递权并入队；
- `running/completed`：幂等返回，`queued=false`；
- `failed`：显式重置并重试；
- `skipped`：不由 trigger 自动重开；
- Broker 投递失败：持久化脱敏错误并返回 HTTP 503 / `50303`。

### 3.2 查询状态

```http
GET /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}
GET /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}
```

GET 只查询追踪状态，不要求项目 finalize、分析完成或完整性通过。对可见且未取消的 Run，即使采集尚未结束，也应返回当前 tracking 状态和 `collection_ready=false`，便于调用方判断何时触发；不得因未达到 trigger 门禁而返回 409。

响应保留现有追踪状态、时间、尝试次数、受控错误和确定性结果，并增加或明确：

- `collection_ready`：当前采集是否满足 trigger 门禁；
- `queued`：GET 固定为 `false`；
- `result`：仅 `completed` 且快照有效时返回。

`workflow_mode`、分析状态和完整性状态不再是追踪契约字段；若为兼容旧客户端暂时保留，只能作为 Run 元数据返回，不能影响接口行为，并应在后续版本按 API 兼容策略退役。

## 4. Actor 与快照

`track_run_citations` 继续运行在 `work_tracking` 队列中。Actor 认领任务前及发布结果前都必须复查 Run 未删除、未取消且采集仍为终态，防止 trigger 校验与执行之间的状态竞争。

Actor 使用当前 Run 的成功、有效 Observation 与 `is_citation=true` 的引用事实，在一致性事务中固定追踪开始时可见的作品库存，确定性计算：

- `tracked_work_count`；
- `cited_work_count`；
- `citation_count`；
- `citing_prompt_count`。

结果写入 `geo_monitor_run.result_json.citation_tracking`。计算不调用 LLM、Provider、DNS 或作品页面 HTTP，不读取分析结果，不把快照解释为完整性认证结果。

## 5. 必须移除的流程耦合

实施时删除下列行为：

1. collection-only trigger 内调用 `finalize_collection_for_tracking()`。
2. `tracking_readiness()` 对 `workflow_finalized_at`、`workflow_mode`、分析和完整性状态的依赖。
3. 分析完成、失败或重跑时自动投递、跳过、重置或阻塞 tracking。
4. 完整性失败或撤销时自动修改、隐藏或失效 tracking 快照。
5. 项目活动 Run 判断把 tracking `pending/running` 作为项目繁忙条件。
6. finalize 恢复逻辑承担 tracking 状态推进职责；finalize 响应可保留只读兼容字段。
7. production business-loop 把 tracking 完成作为项目流程的固定步骤；真实 smoke 如需验证追踪，必须通过显式参数或独立检查调用 trigger。

取消或删除 Run 时允许把仍未终态的 tracking 收敛为 `skipped/run_cancelled`，这是资源生命周期清理，不是流程编排。

## 6. 数据与迁移

本次解耦不新增数据库表或字段。现有 tracking 状态字段与 `result_json.citation_tracking` 继续复用。

`workflow_mode` 和 `workflow_finalized_at` 可继续服务现有项目分析流程，但作品引用追踪不再读取它们作为门禁。已有 completed 快照不回填、不重算；已有因分析或完整性原因进入 skipped 的 Run 不自动恢复，调用方如需重新追踪，应通过明确的兼容或迁移策略处理，不在发布时批量触发。

## 7. 并发与错误处理

- trigger 和 Actor 使用 Run 行锁及 dispatch token 保证重复请求只产生一次有效执行。
- 外部 Broker 调用必须在数据库事务提交后执行。
- 错误文本继续经过脱敏和长度限制，不持久化 Authorization、token 或完整 URL 查询参数。
- 项目访问和 Run 归属校验保持现有租户隔离；跨租户统一返回 `40400`。
- 不新增自动重试或 Scheduler 扫描；仅在调用方再次显式 trigger 时，对超过 30 分钟的 pending/running owner 做行锁内租约回收，并通过 token CAS 阻止迟到旧 Actor 覆盖新一轮。

## 8. 测试要求

### API

1. 采集终态 Run 可以通过 trigger 入队，无论是否 finalize、属于哪种 `workflow_mode`、分析和完整性处于何种状态。
2. 任一 Observation、Attempt 或 ProviderBatch 未终态时返回 `40910`，且不写 finalize 或 tracking 投递状态。
3. GET 在采集未完成时正常返回 `collection_ready=false`。
4. 重复 trigger、running、completed 和 failed 重试保持既有幂等语义。
5. 不存在、跨租户、软删除和取消 Run 保持安全错误语义。

### 解耦回归

1. finalize 不投递 tracking，响应不承担 tracking 推进。
2. 分析完成、失败、重跑均不调用 tracking 服务，也不改 tracking 状态。
3. 完整性检查和撤销不改 tracking 状态或结果。
4. tracking `pending/running/failed` 不阻塞创建新 Run或重分析。
5. 调度和采集终态处理不投递 tracking。

### Actor

1. Actor 发布前复查采集终态；状态竞争时不发布结果。
2. 快照仅使用目标 Run 事实，并保持项目、租户和作品库存隔离。
3. 重复消息只执行一次，失败记录脱敏且可由 trigger 重试。

## 9. 文档影响

- 更新作品引用追踪前端对接文档，明确由调用方显式触发及 `collection_ready` 语义。
- 新增监测 change-note，说明从项目流程编排改为独立接口调用。
- 从采集、分析生命周期和 README 中删除自动推进或固定调用顺序表述。
- 功能分支不直接修改监测总 API 文档和原型/API 总映射；由集成阶段依据 change-note 同步。

## 10. 验收标准

1. 仓库中只有作品引用追踪 trigger 能投递 `track_run_citations`。
2. trigger 唯一业务门禁是采集全部终态，且未完成采集稳定返回 `40910`。
3. trigger 不写项目 finalize 状态，不读取分析或完整性状态作决策。
4. 其他项目流程不推进、重置、失效或阻塞 tracking。
5. GET 可独立查询状态，并向调用方明确采集是否可触发。
6. 幂等、租户隔离、确定性快照和错误脱敏保持有效。
7. 专项测试、监测域回归、迁移图检查和文档检查全部通过。
