# 项目概览 latest_run 增加作品引用追踪徽标

> 本次与 Monitor Run 收尾流程的统一提交范围、审核修复和排除项，见 [Monitor Run 与作品引用追踪变更控制报告](./work-citation-tracking-change-control-report.md#本次交付范围2026-08-12)。

## 变更摘要

`GET /api/geo-monitoring/projects/overview` 的非空 `latest_run` 新增必填派生字段 `citation_tracking_badge`：

```json
{
  "code": "completed_no_works",
  "label": "追踪完成·未配置作品"
}
```

该徽标用于让项目概览直接说明最新 Run 的作品引用追踪是否尚未开始、正在等待、运行中、完成、失败或已跳过。尤其在项目没有配置作品、业务列表没有数据时，`completed_no_works` 可以明确表示流程已经成功运行，避免把“没有结果数据”误判为“没有执行”。

没有 Run 的项目仍返回 `latest_run: null`。徽标只描述最新 Run，不表示历史执行情况，也不区分自动或手动触发来源。

## 状态契约

| code | label | 后端判定 |
| --- | --- | --- |
| `not_started` | 未开始追踪 | `citation_tracking_status=pending`，且没有 `dispatching` / `queued` 审计状态 |
| `waiting` | 等待追踪 | `citation_tracking_status=pending`，且 dispatch 状态为 `dispatching` / `queued` |
| `running` | 追踪中 | `citation_tracking_status=running` |
| `completed` | 追踪完成 | `citation_tracking_status=completed`，且 `tracked_work_count > 0`；计数缺失或非法时也保守返回该通用完成态 |
| `completed_no_works` | 追踪完成·未配置作品 | `citation_tracking_status=completed`，且 `tracked_work_count` 是非 bool 整数 0 |
| `failed` | 追踪失败 | `citation_tracking_status=failed` |
| `skipped` | 已跳过追踪 | `citation_tracking_status=skipped` |

后端只提供稳定 code 和中文 label，不提供颜色。前端后续可按 code 映射徽标样式，但本次不修改 `frontend/`。

正常完成快照一定写入非负整数 `tracked_work_count`。如果存量或异常数据中该计数缺失、为负数或类型错误，后端不得据此断言“未配置作品”，而是保守显示“追踪完成”。

## 实现与性能

- 复用现有 `ProjectOverviewBadgeRead`，未新增数据库字段或迁移。
- 从项目概览已经批量加载的最新 `MonitorRun` 派生，不新增逐项目查询。
- SQL 计数回归测试对比单项目与多项目请求，确认项目数量增长不会增加 SELECT 数量。
- 不改变追踪调度、终态、重试、Provider、LLM 或数据库连接行为。

## 验证

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_overview_api.py --basetemp .pytest-tmp\project-overview-badge-final
backend\.venv\Scripts\ruff.exe check backend\app\geo_monitoring\schemas.py backend\app\geo_monitoring\services\project_overview.py backend\tests\geo_monitoring\test_project_overview_api.py
```

专项测试覆盖七种徽标 code、完成但没有作品、缺失或非法结果载荷、无 Run 项目以及批量查询约束。

## 文档集成影响

当前功能分支不直接修改监测总文档。合入 `test` 或指定文档集成分支时，应根据本变更记录同步：

- `docs/API接口文档.md` 中项目概览 `latest_run` 响应字段；
- `docs/原型功能_API映射整合精简版.md` 中项目概览页面字段覆盖。

无需修改生命周期、README、环境变量、Docker 或部署说明。
