# Run 收尾与作品引用追踪独立接口

## 变更摘要

Run finalize 继续只负责采集事实冻结和分析投递。作品引用追踪改为完全独立的显式 API 能力：调用方在采集终态后自行决定何时触发；采集终态处理、finalize、分析 Actor、完整性复查、调度器和 production business-loop 均不自动调用追踪。

## 接口契约

标准与 v1 监测前缀行为一致：

```http
GET  /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}/trigger
```

- GET 可在采集进行中查询，返回 `collection_ready=false`，不因 finalize、workflow mode、分析或完整性状态返回 409。
- POST 只检查 Run、Observation、CollectionAttempt 和 ProviderBatch 是否全部采集终态；Attempt 仅允许 `success/failed/cancelled/completed/error/stopped`，`NULL`、未知值和其他进行中状态均保守阻塞；未就绪返回 HTTP 409 / `40910` 和三类阻塞计数。
- POST 不写 `workflow_finalized_at`，不触发分析，不检查或修改事实完整性。
- pending 可幂等投递；running/completed/skipped 不重开；failed 可由同一接口显式重试，不受同项目其他 Run 影响。
- 已取消 Run 返回 HTTP 409 / `40910`；不存在、项目不匹配、软删除、跨租户或功能关闭保持 `40400` 隐藏语义。
- Broker 投递失败保持既有 `50303`、脱敏错误、dispatch owner 和显式重试语义。
- pending/running owner 超过 30 分钟后，同一 trigger 会归档旧 token 并重新投递；租约内重复调用仍幂等，认领、快照边界、完成和失败写入均校验 token，迟到旧 Actor 不能移动新一轮库存边界或覆盖结果。
- `dispatch_history` 只保留最近 50 条 owner 审计，累计执行次数继续由 `attempt_count` 保存，避免长期失败 Run 无限放大 `result_json`。

`POST /runs/{run_id}/finalize` 为兼容既有调用方继续返回只读的 `citation_tracking_status`，但 finalize 不检查、推进或修改该状态。

## 状态与并发

Actor 在认领和发布快照前都复查采集终态。若认领时采集重新活动，消息不认领、释放当前 owner 且状态保持 pending；若计算期间采集重新活动，本轮追踪进入 failed 且不发布快照。取消或删除 Run 仍会把未完成追踪收敛为 `skipped/run_cancelled`，该动作只用于资源清理。

追踪状态不再阻塞新 Run、重分析、报告或项目流程。重分析和完整性复查不重置、不跳过、不撤销已发布追踪快照。历史 `skipped/fact_integrity_revoked` 数据仍可查询，但新流程不再产生该联动状态。

## 数据、配置与部署

- 没有新增或修改数据库结构，不需要 Alembic migration。
- 没有新增环境变量；继续使用既有 `WORK_CITATION_TRACKING_ENABLED` 和 `work_tracking` 队列。
- 没有执行远程数据库迁移、回填或真实 Provider/LLM 调用。
- 实时作品引用汇总改为读取未删除、未取消、采集终态、当前事实版本兼容且 success+valid 的 Observation，不依赖分析与完整性状态。

## 文档与前端影响

- 前端按 `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 接入 `collection_ready`。
- 调用方只在自身需要时 POST trigger；GET 可用于按钮可用性与状态轮询。
- 本次不包含前端代码，不修改监测总 API 文档或原型总映射。

## 验证范围

- 独立 trigger/GET 双前缀契约、采集中查询与 409 阻塞计数。
- workflow mode、finalize、分析、完整性与同项目其他 Run 的解耦。
- Actor 认领/发布前采集终态复查、并发认领、幂等投递、失败重试和脱敏审计。
- finalize、分析 Actor、完整性审计、项目删除与 production smoke 回归。
