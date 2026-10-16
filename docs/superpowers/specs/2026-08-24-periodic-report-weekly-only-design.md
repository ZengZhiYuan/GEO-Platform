# 周期报告：移除 1 期定时任务、二期仅周报 — 设计

日期：2026-08-24
分支：dev-feat/zzy-report_template_V2
状态：已获用户确认

## 背景与目标

当前存在两条周期报告自动生成链路：

1. **1 期定时任务**：`PERIODIC_REPORT_JOB_SPECS`（周/月/季/年 4 个固定 cron）→ `periodic_report_fire_callback` → `run_periodic_report_batch` actor → `run_periodic_report_batch_for_all_projects`，为全部 active 项目生成 structured「综合监测分析报告」。
2. **二期订阅任务**：`COMPETITIVE_SUBSCRIPTION_JOB_SPECS`（周/月/季 3 个 cron）→ `competitive_subscription_fire_callback` → `run_competitive_subscription_batch` actor，按 `competitive_periodic_v2` 模板与项目订阅生成「品牌竞争分析报告」。

需求（用户确认）：

- **去掉 1 期报告生成定时任务**：仅下线「定时」自动生成；手动 API `POST /projects/{project_id}/reports/periodic` 触发 structured 模板生成完整保留（含周/月/季/年）。
- **二期仅生成周报**：月报/季报不再生成。入口层（cron / 模板校验 / 订阅 API）限制为 weekly；渲染层内部月/季分支代码保留（不可达但为纯函数、已有测试覆盖，不做大改动）。
- 历史已生成的 PDF 报告一律保留，不删除。

## 决策记录

| # | 决策 | 依据 |
| --- | --- | --- |
| D1 | 1 期定时任务连 actor 与批量服务一并删除，不保留死代码 | 用户确认「连 actor/批量服务一并删除」 |
| D2 | 二期仅周报的校验收紧在入口层：cron 仅 weekly、`validate_template_for_report` 仅允许 weekly、订阅 API `report_type` 仅允许 weekly | 单一事实来源原则：模板组合校验集中在 `template_registry`，API/存储/Worker 不重复硬编码 |
| D3 | 数据库存量无 monthly/quarterly 订阅行，不生成 Alembic 迁移；仅更新模型 CheckConstraint 为 `report_type IN ('weekly')` | 用户确认；已有数据库约束保持原样，代码层校验是实际拦截层（后续如需生产库同步可另补纯 DDL 迁移） |
| D4 | context 与模板内部的月/季分支代码保留不清理 | 用户确认「仅入口限制，内部代码保留」；改动风险最小 |
| D5 | `_period_suffix` 的月/季/年分支保留 | structured 手动生成仍支持周/月/季/年，`periodic_file_name` 两模板共用该函数 |

## 变更范围

### 变更 1：移除 1 期报告生成定时任务

删除以下代码（均为 1 期定时链路专用，无其他调用方）：

| 文件 | 删除内容 |
| --- | --- |
| `backend/app/geo_monitoring/reports/period.py` | `PERIODIC_REPORT_JOB_SPECS` 常量；模块 docstring 同步更新 |
| `backend/app/scheduler/jobs.py` | `PERIODIC_REPORT_JOB_PREFIX` 常量、`periodic_report_fire_callback`、`register_periodic_report_jobs`、`run_periodic_report_batch` import |
| `backend/app/scheduler/main.py` | `register_periodic_report_jobs(scheduler)` 调用与注释 |
| `backend/app/worker/actors/report.py` | `run_periodic_report_batch` actor |
| `backend/app/geo_monitoring/reports/periodic_service.py` | `run_periodic_report_batch_for_all_projects` 与 `PeriodicReportBatchResult` |

删除对应测试：

| 文件 | 删除内容 |
| --- | --- |
| `backend/tests/scheduler/test_periodic_report_jobs.py` | 整个文件 |
| `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py` | 仅批量 actor/服务相关 7 个测试：`test_no_data_project_skipped_not_created`、`test_idempotent_create_and_dispatch`、`test_completed_report_skipped_not_redispatched`、`test_generating_report_not_redispatched`、`test_stale_generating_report_is_redispatched`、`test_soft_deleted_report_not_revived`、`test_periodic_batch_service_returns_existing_count_shape`；保留手动触发相关的 8 个测试 |
| `backend/tests/geo_monitoring/reports/test_period_bounds.py` | 仅 `PERIODIC_REPORT_JOB_SPECS` 相关断言（约 131-138 行）；`compute_previous_period` / `is_natural_period` 全类型测试保留（手动 structured API 仍支持） |

保留不动：`compute_previous_period`、`is_natural_period`、`PERIODIC_REPORT_TYPES`、`PERIODIC_REPORT_TIMEZONE`、`PeriodicJobSpec`（二期订阅 cron 仍复用）。

### 变更 2：二期仅周报

| 文件 | 修改内容 |
| --- | --- |
| `backend/app/scheduler/jobs.py` | `COMPETITIVE_SUBSCRIPTION_JOB_SPECS` 仅保留 weekly 一条（周一 07:00） |
| `backend/app/geo_monitoring/reports/template_registry.py` | `_COMPETITIVE_V2_REPORT_TYPES` 改为 `frozenset({"weekly"})`；模块 docstring 与校验注释同步更新。手动 API / 订阅 API / 预览 API 统一经此拒绝 monthly/quarterly |
| `backend/app/geo_monitoring/api/template_subscription.py` | `report_type` Query pattern 改为 `^(weekly)$`；summary/docstring 更新（保留参数名与默认值，兼容前端既有调用） |
| `backend/app/geo_monitoring/models.py` | `ck_geo_report_subscription_type` 收紧为 `report_type IN ('weekly')`；模型 docstring 更新 |
| `backend/app/geo_monitoring/services/template_subscription.py` | docstring 中「周/月/季」表述更新 |

测试更新：

| 文件 | 修改内容 |
| --- | --- |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py` | `test_subscription_unique_key_and_idempotent_upsert` 中 monthly upsert 改为断言 BusinessException（40060，服务层 `validate_template_for_report` 拒绝）；`test_subscription_scheduler_jobs_registered` 仅断言 weekly job |
| `backend/tests/geo_monitoring/reports/test_template_registry.py` | v2 模板校验测试：monthly/quarterly 改为断言拒绝，weekly 断言通过 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py` / `test_competitive_periodic_html.py` / `test_competitive_periodic_scope.py` | **不动**（月/季分支纯函数测试保留，D4） |

### 文档

新增 `docs/change-notes/periodic-report-remove-phase1-cron-weekly-only.md`，记录：1 期定时任务下线、二期订阅契约收紧为 weekly、手动 structured API 不受影响、历史 PDF 保留。

### 不做的事（非目标）

- 不删除历史 PDF 报告与 `geo_report` 中的存量行。
- 不删除 context / 模板内部月/季渲染分支与对应测试。
- 不生成 Alembic 迁移（D3）。
- 不修改前端（当前前端未接入订阅 API；如后续接入需同步移除月/季入口）。

## 验证

- 专项回归：`backend/.venv/Scripts/python.exe -m pytest -v backend/tests/scheduler backend/tests/geo_monitoring/reports`
- `git diff --check`，最终 diff 无乱码、无敏感信息、无无关改动
- 无数据库结构变化，无需执行 alembic heads / upgrade
