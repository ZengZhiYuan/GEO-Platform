# 采集进度轮询接口（progress）变更片段

> **Task：** 前端轮询查询采集任务当前完成度（Run 生命周期 / 轻量只读接口）
> **分支：** `feat/geo-scheduler-runflow`
> **日期：** 2026-07-09
> **外部依据：** 无（仅读取 `geo_monitor_run` 当前记录）

## 1. 新增接口

| 方法 | 路径 | 兼容前缀 |
| --- | --- | --- |
| `GET` | `/api/geo-monitoring/runs/{run_id}/progress` | `/api/v1/geo-monitoring/runs/{run_id}/progress`（由现有 router 自动兼容） |

- 挂在既有 `runs` router 下（`backend/app/geo_monitoring/api/runs.py`），鉴权沿用 `require_api_auth`（runs router 已挂载），无需新增 API 文件或注册。
- 无请求体、无 Query 参数。
- 仅供前端**高频轮询**采集进度，定位为轻量只读接口。

## 2. 请求 / 响应字段

### 2.1 路径参数

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | int | 目标监测运行 ID（`ge=1`，非法值返回 `422`） |

### 2.2 成功响应 data

统一响应契约：`{"code": 0, "message": "success", "data": { ... }}`。`data` **仅**包含以下 5 个字段：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 123,
    "status": "collecting",
    "collection_status": "running",
    "analysis_status": "skipped",
    "progress_rate": "0.5000"
  }
}
```

| 字段 | 类型 | 来源（`geo_monitor_run` 列） | 说明 |
| --- | --- | --- | --- |
| `id` | int | `id` | 运行 ID |
| `status` | str | `status` | 运行整体状态 |
| `collection_status` | str | `collection_status` | 采集阶段状态 |
| `analysis_status` | str | `analysis_status` | 分析阶段状态 |
| `progress_rate` | str（decimal 字符串） | 即时计算：`(succeeded_tasks + failed_tasks + cancelled_tasks) / (total_tasks or expected_query_count)` | **采集完成率 = 终态任务 / 总任务**，与 `GET /runs/{run_id}` 详情 `progress_rate` 同口径；`Decimal` 保留 4 位小数，无总任务时为 `"0"`。注意：**不**等于 `data_completeness_rate`（有效答案完整率，是另一列，仅在详情接口返回）。 |

> **不返回任何额外字段**（无 `run_no`、`project_id`、计数、时间戳等），不做跨表聚合，不展开子任务；`progress_rate` 仅由 run 行已落库的计数列做一次除法。

## 3. 错误码

| 场景 | `code` | HTTP status | message |
| --- | --- | --- | --- |
| run 不存在（含软删除） | `40400` | 200 | 监测运行不存在（沿用 `get_run` 既有约定） |
| `run_id` 非法（`<1` 或非整数） | `422` | 200 | 参数校验失败（Pydantic path 校验） |

> 启用鉴权后，跨租户访问统一返回 `40400`（不泄露资源归属），与既有 runs 接口一致。

## 4. 行为边界（轻量只读）

- **只读当前记录**：复用 `run_service.get_run(db, run_id)`，仅查 `geo_monitor_run` 当前行，**不调用 `refresh_run_aggregation`**，不触发采集 / 分析 / 报告刷新，不入队任何 worker 任务。
- 复用 `run_repo.get_by_id`，自动过滤 `is_deleted` → 软删除 run 返回 `40400`。
- 复用 `ensure_project_tenant_access` 租户校验，与 `GET /runs/{run_id}`、`cancel`、`retry-failed` 等同一访问口径。
- `progress_rate` 由 run 行已落库的计数列（`succeeded_tasks` / `failed_tasks` / `cancelled_tasks` / `total_tasks` 或 `expected_query_count`）即时计算，口径与 `GET /runs/{run_id}` 详情的 `progress_rate`（`_to_run_detail` 的 `finished/total`）一致；仅做一次除法，无跨表聚合。

## 5. 与既有 `GET /runs/{run_id}` 的关系

| 维度 | `GET /runs/{run_id}` | `GET /runs/{run_id}/progress` |
| --- | --- | --- |
| 用途 | 运行详情 + 汇总统计 | 前端轮询进度 |
| 字段 | 完整 `MonitorRunOut` + `progress_rate` | 仅 5 个状态 / 进度字段 |
| `progress_rate` 口径 | `finished/total`（`_to_run_detail`） | **同口径** `finished/total`（即时计算计数列） |
| 副作用 | 调用 `refresh_run_aggregation` 刷新并提交聚合状态 | 无（纯只读） |
| 体积 / 成本 | 较重 | 极轻，适合高频轮询 |

> 两个接口的 `progress_rate` 语义一致（采集完成度）。有效答案完整率 `data_completeness_rate`（有效答案 / 总任务）是另一列，仅在详情接口返回，**不在本轮询接口暴露**，避免前端把完整率当采集进度使用。

## 6. 对其他文档的影响

| 文档 | 影响 | 处理 |
| --- | --- | --- |
| `docs/API接口文档.md`（总文档） | 新增接口契约（11.x 运行章节） | **不在功能分支直接修改**，由 `main` 集成阶段汇总本片段 |
| `docs/原型功能_API映射整合精简版.md`（总文档） | 无直接原型映射 | 不改 |
| `docs/采集任务生命周期说明.md` | 无新阶段，仅暴露已有状态 | 不改 |
| `docs/API测试文档.md` | 本分支不存在该文件 | 测试用例见 `backend/tests/geo_monitoring/test_runs.py` |
| `.env.example` / `README.md` | 无新增配置 | 不改 |

## 7. 数据库迁移

- **无新增 migration**：仅读取既有 `geo_monitor_run` 列（`status`、`collection_status`、`analysis_status`、`total_tasks`/`expected_query_count` 与 `succeeded_tasks`/`failed_tasks`/`cancelled_tasks` 计数列），无表 / 字段 / 索引变化。

## 8. 测试

`backend/tests/geo_monitoring/test_runs.py` 新增 2 项：

1. `test_get_run_progress_reports_finished_over_total`：写入终态计数（3 成功 2 失败 1 取消，`total_tasks=6`）并把 `data_completeness_rate` 设为 `0.5000`，断言 `data` 字段集合**恰好**为 `{id, status, collection_status, analysis_status, progress_rate}`，且 `progress_rate == "1.0000"`（终态 6/6）——即采集结束即满进度，与有效答案完整率 `0.5000` 明确区分；同时锁定与详情接口 `progress_rate` 同口径。
2. `test_get_run_progress_returns_404_when_run_missing`：不存在的 `run_id` 返回 `code=40400`、HTTP 200、message 含「不存在」。
