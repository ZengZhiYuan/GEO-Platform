# 删除监测项目：允许关联运行并级联软删除

## 变更摘要

`DELETE /api/geo-monitoring/projects/{project_id}` 不再因存在监测运行引用而拒绝删除。删除时在同一数据库事务中：

1. 取消该项目下全部未终态运行（QueryTask / ProviderBatch 置为 `cancelled`，运行状态置为 `cancelled`）
2. 对模力指数采集使用 `collect_molizhishu_run_stop_targets` 收集 stop 目标（覆盖 ProviderBatch 与 QueryTask 的 provider taskId），事务提交后异步调度 `schedule_molizhishu_provider_stop`
3. 软删除监测项目（`geo_monitor_project`）
4. 软删除该项目下全部未删除运行（`geo_monitor_run`）
5. 软删除该项目下全部未删除定时任务配置（`geo_monitor_schedule`，同时 `enabled=false`，含默认周一/周四调度）

全部使用现有 `is_deleted` / `deleted_at` 软删除字段与 `now_store()` 时间规范，不做物理删除，不依赖 DB `ON DELETE CASCADE`。

`GET /api/geo-monitoring/projects/{project_id}/delete-check` 同步调整：有运行时仍返回 `run_count` 等计数供确认，但 `can_delete` 恒为 `true`，`blocking_reasons` 不再因运行记录阻塞。

## 接口变更

| 类型 | 路径 | 说明 |
| --- | --- | --- |
| 修改 | `DELETE /api/geo-monitoring/projects/{project_id}` | 允许删除已被运行引用的项目；先取消未终态运行，再级联软删除运行与调度 |
| 修改 | `GET /api/geo-monitoring/projects/{project_id}/delete-check` | `can_delete` 不再因 `run_count > 0` 为 false |

路径、统一响应结构、鉴权与租户隔离不变。

### 正式文档同步口径

功能分支阶段以本 change-note 为准，**不直接修改**两份总文档；由 `main` / 文档集成分支统一同步：

- `docs/API接口文档.md`：DELETE 项目允许有 Run；delete-check `can_delete` 恒 true；错误码表删除项目场景不再使用 `40903`
- `docs/原型功能_API映射整合精简版.md`：删除按钮流程按确认计数后删除，不再因 `can_delete=false` 阻断

## 错误码变化

| 错误码 | 变化 |
| --- | --- |
| `40903` | **删除项目场景废弃**：不再因「项目已被监测运行引用」返回。停止监测等其它场景仍可复用该码。 |

项目不存在 / 已删除 / 跨租户访问仍返回既有 `40400` 约定。

## 未级联范围

本任务不软删除报告、品牌、Prompt、Answer 等其它关联表。QueryTask / ProviderBatch 不做软删除，但对未终态任务与未终态 ProviderBatch 执行取消；模力指数 stop 目标同时覆盖 `ProviderBatch.provider_task_id` 与 `QueryTask.provider_task_id`。调度进程通过 `is_deleted=false AND enabled=true` 过滤，软删除后不会继续触发。

## 专项复测脚本约束

`backend/scripts/run_api_focused_retest.py` 删除场景只创建并删除带 `FOCUS-DEL-*` 标记的隔离 fixture，不再从最新 Run 推导并删除现有项目。创建 fixture 时逐步校验，并要求 delete-check `run_count >= 1`。非本机环境需 `--allow-destructive` 或 `GEO_FOCUSED_RETEST_ALLOW_DESTRUCTIVE=1`。

## 相关测试

- `backend/tests/geo_monitoring/test_projects.py`
- `backend/tests/geo_monitoring/test_collection_contract.py`
- `backend/tests/geo_monitoring/test_project_overview_api.py`
- `backend/tests/test_security.py::test_delete_project_respects_tenant_isolation`
- `backend/tests/scripts/test_focused_retest_delete_fixture.py`
- `backend/tests/test_documentation_boundary.py`
