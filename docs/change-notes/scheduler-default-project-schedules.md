# Scheduler Default Project Schedules Change Note

## 变更范围

- 新项目创建后自动生成两个启用的默认监测调度：
  - `默认周一零点监测`: `0 0 * * mon`, `Asia/Shanghai`
  - `默认周四零点监测`: `0 0 * * thu`, `Asia/Shanghai`
- 调度触发前检查同项目是否存在运行中 Run。
- 若存在运行中 Run，本次调度跳过执行并记录执行日志。
- 新增项目调度执行日志查询接口。

## 新增接口

- `GET /api/geo-monitoring/projects/{project_id}/schedule-execution-logs`

查询参数：

- `page`: 页码，默认 `1`
- `page_size`: 每页数量，默认 `10`，最大 `100`
- `schedule_id`: 可选，按调度计划过滤
- `status`: 可选，按日志状态过滤，取值为 `started`、`success`、`skipped`、`failed`

响应字段：

- `id`
- `schedule_id`
- `project_id`
- `planned_fire_time`
- `actual_fire_time`
- `finished_at`
- `status`
- `skip_reason`
- `run_id`
- `blocking_run_id`
- `idempotency_key`
- `error_code`
- `error_message`
- `details_json`
- `created_at`
- `updated_at`

## 数据库变化

- 新增表：`geo_monitor_schedule_execution_log`
- 新增唯一约束：`uq_geo_schedule_execution_log_idempotency_key`
- 新增状态约束：`ck_geo_schedule_execution_log_status`
- 新增索引：
  - `ix_geo_schedule_execution_log_project_planned`
  - `ix_geo_schedule_execution_log_schedule_planned`
  - `ix_geo_schedule_execution_log_status`

## 行为变化

- 新建项目默认有两个调度计划（周一/周四 00:00，`Asia/Shanghai`）。
- 已有历史项目不会通过 migration 自动补默认调度。
- 调度触发时，如果同项目存在 `pending`、`collecting`、`analyzing` 或 `reporting` 状态的 Run，则本次调度不创建新 Run，记录一条 `skipped` 执行日志（`skip_reason=running_run_exists`），并推进该调度的 `next_run_at`。
- 跳过、成功和失败都会写入调度执行日志（`started` / `success` / `skipped` / `failed`）。

## 测试影响

- 需要同步更新调度 service、scheduler job、项目创建、项目 setup、migration 测试。
- 不访问真实第三方采集接口。
