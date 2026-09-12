# 每日失败采集自动补录

> **日期：** 2026-09-09
> **设计：** `docs/superpowers/specs/2026-09-09-midnight-collection-auto-backfill-design.md`

## 变更摘要
- 新增 `monitoring.failed_collection_backfill` 平台调度行，每日 08:00（Asia/Shanghai）触发。
- 仅扫描当日 00:00 计划触发且符合既有补录门禁的 molizhishu 定时 Run。
- 人工 API 与自动任务共用认领、幂等和 collection Actor 执行链路；API 契约不变。

## 配置与部署影响
- `geo_schedule` 平台有效 code 数由 9 增至 10。
- 发布后执行 `docker compose exec scheduler python -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing`。
- 不新增 Settings/Nacos 键，不新增 Alembic migration。

## 原型与接口影响
- 无新页面、无新路由、无请求或响应字段变化。
- 本版本不包含十分钟复查或人工处理表。

## 验证范围
- `test_collection_backfill_api.py`
- `test_scheduled_collection_backfill.py`
- `backend/tests/scheduler`
- `test_schedule_tasks_actor.py`
- 自动化测试使用 Stub broker 和 mock HTTP，未访问真实模力指数或付费 LLM。

## 触发链路与候选规则

平台行字段：`task_class=system`、`task_type=failed_collection_backfill`、`scope_type=global`、
`scope_id=NULL`、`managed_by=platform`、`trigger_type=cron`、`cron_expr=0 8 * * *`、
`timezone=Asia/Shanghai`、`task_payload={}`、`enabled=true`、`misfire_policy=fire_once`。

```text
geo_schedule: monitoring.failed_collection_backfill（0 8 * * *，Asia/Shanghai）
  -> Handler（只校验时区并投递，不查 Run、不持 Session）
  -> maintenance 扫描 Actor（run_failed_collection_backfill_scan）
  -> 当日 00:00 scheduled + molizhishu + 终态不完整 Run
  -> 共享认领/投递（trigger_collection_backfill）
  -> collection backfill Actor（backfill_failed_collections(run_id, job_id)）
```

- 目标日期取 `context.planned_fire_time` 按调度行时区换算（不是 Actor 消费时刻）；
  零点身份取每个 Run 的 `result_json.planned_fire_time` 按调度时区换算后落在当日 00:00，
  `created_at` 只作粗筛 UTC 窗口。
- 候选条件：未软删除、`trigger_type=schedule`、`collection_source=molizhishu`、
  `status ∈ {partial_success, failed}`、`collection_status ∈ {partial_success, failed}`、
  `analysis_status ∉ {pending, running}`。
- 跳过：`completed`、已取消、采集中/分析中、手工触发、重试触发、其他来源与非零点槽位。
- 新 job 的 `result_json.collection_backfill_runtime` 增加审计字段：
  `trigger_source`（`manual` / `scheduled`）、`trigger_slot`（scheduled 为 UTC ISO，manual 为 `null`）、
  `schedule_code`（manual 为 `null`，scheduled 为 `monitoring.failed_collection_backfill`）；
  重复认领活动 job 保留原触发来源，不覆盖。
- 最终执行仍走既有补录门禁、幂等与 runtime 收敛（见生命周期说明 §6.5.5、§8.5），
  自动扫描不复制门禁、不新增写入链路。

## 部署与回滚

- 发布后执行 `docker compose exec scheduler python -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing`：
  首次插入缺失的平台行，第二次执行应为 `created=0`（幂等，不覆盖存量配置）。
- 核对 `next_run_at` 为下一个 Asia/Shanghai 08:00、`sync_error_*` 为空；
  `worker-maintenance`（消费 `maintenance` 队列执行扫描）与
  `worker-collection`（消费 `collection` 队列执行补录 Actor）必须在线。
- 需要止血时先将该平台行 `enabled=false` 并清空 `next_run_at`，不删除历史。
- 无新 API、无前端改动、无 Alembic migration；总 API 文档与原型映射由集成阶段同步。

## 测试

- 新增 `backend/tests/geo_monitoring/test_scheduled_collection_backfill.py`：候选页粗筛/零点精筛、
  跳过矩阵、扫描计数与逐 Run 隔离。
- 补充 `test_collection_backfill_api.py`（自动/手工共用编排与 runtime 审计字段）、
  `backend/tests/scheduler`（平台行、注册表、bootstrap 必需 code、Handler 投递）与
  `test_schedule_tasks_actor.py`（扫描 Actor 透传计划时刻与时区）。
