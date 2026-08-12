# 项目概览作品引用追踪徽标设计

**日期：** 2026-08-12

**状态：** 已确认，已实施

**范围：** 仅扩展后端 `GET /api/geo-monitoring/projects/overview` 的 `latest_run` 响应；不修改当前仓库前端，不新增数据库字段、查询接口或追踪流程。

## 1. 目标

项目概览当前只返回最新 Run 的采集和分析状态。作品引用追踪即使已成功执行，但由于项目没有配置作品，页面仍可能没有任何业务数据，用户无法直观看出是否运行。

本设计在 `latest_run` 中增加派生字段 `citation_tracking_badge`。徽标用于直接表达最新 Run 的追踪进度或结果，前端无需组合多个底层字段，也不得用空作品列表推断“未运行”。

## 2. 接口契约

```json
{
  "latest_run": {
    "run_id": 123,
    "run_no": "RUN-20260812-001",
    "status": "completed",
    "collection_status": "completed",
    "analysis_status": "completed",
    "completed_at": "2026-08-12T12:10:00",
    "citation_tracking_badge": {
      "code": "completed_no_works",
      "label": "追踪完成·未配置作品"
    }
  }
}
```

`citation_tracking_badge` 对有最新 Run 的项目始终存在，只包含稳定的 `code` 和中文 `label`。没有任何 Run 时，`latest_run` 继续为 `null`。

## 3. 状态映射

| code | label | 判定依据 |
| --- | --- | --- |
| `not_started` | 未开始追踪 | tracking 为 pending，且没有 dispatching/queued 审计状态 |
| `waiting` | 等待追踪 | tracking 为 pending，且 dispatch 状态为 dispatching/queued |
| `running` | 追踪中 | tracking 为 running |
| `completed` | 追踪完成 | tracking 为 completed，且结果 `tracked_work_count > 0`；计数缺失或非法时也保守回退到该通用完成态 |
| `completed_no_works` | 追踪完成·未配置作品 | tracking 为 completed，且结果包含非 bool 整数 `tracked_work_count == 0` |
| `failed` | 追踪失败 | tracking 为 failed |
| `skipped` | 已跳过追踪 | tracking 为 skipped |

兼容存量 Run：迁移把存量 Run 初始化为 skipped，因此显示“已跳过追踪”，不伪装成已完成或未开始。

## 4. 语义边界

- 徽标只表示项目的最新 Run，不表示项目历史上是否曾经执行过追踪。
- 徽标不区分自动触发和手工 trigger；当前公开事实没有稳定的触发来源字段。
- 徽标不替代 Run 追踪状态接口。失败原因、跳过原因、运行时间和统计结果仍由 `GET /projects/{project_id}/citation-tracking/runs/{run_id}` 提供。
- 后端不返回颜色。前端按 `code` 自主映射视觉样式，避免把 UI 主题固化为 API 契约。
- `completed_no_works` 表示流程已成功执行，只是执行快照内没有追踪作品，不属于失败。
- 正常快照始终写入非负整数 `tracked_work_count`。缺失、负数、字符串或布尔值属于异常载荷，不能据此断言“未配置作品”，因此只显示通用“追踪完成”。

## 5. 实现与性能

派生函数只读取 `_load_latest_runs()` 已批量加载的 `MonitorRun` 字段和 `result_json.citation_tracking`，不得为每个项目新增查询，保持项目概览无 N+1。

Schema 复用现有 `ProjectOverviewBadgeRead`，在 `ProjectOverviewLatestRunRead` 增加必填字段：

```python
citation_tracking_badge: ProjectOverviewBadgeRead
```

## 6. 验收

1. 七种 code/label 映射均有自动化测试。
2. completed 且无作品返回 `completed_no_works`，页面可以明确展示“追踪完成·未配置作品”。
3. completed 但计数缺失或非法时返回通用 `completed`，不把脏数据伪装成未配置作品。
4. 没有 Run 的项目仍返回 `latest_run=null`。
5. 项目概览查询数量不因项目数量线性增长。
6. 不修改前端、不新增迁移、不访问真实 Provider、LLM 或作品 URL。
