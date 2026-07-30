# 手动触发周期报告接口

## 背景

上线前需要在不等待固定 Cron 的情况下验证周报/月报/季报/年报生成链路，包括周期数据聚合、PDF 渲染、OSS 上传与报告中心展示。

## 接口变化

新增 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic`。

请求体：

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `report_type` | string | 是 | - | `weekly` / `monthly` / `quarterly` / `yearly` |
| `period_start` | datetime | 是 | - | 周期左闭边界，本地存储时区 `Asia/Shanghai` |
| `period_end` | datetime | 是 | - | 周期右开边界，本地存储时区 `Asia/Shanghai` |
| `enqueue` | boolean | 否 | `true` | 是否投递 `generate_report_task` |

响应 `data`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `action` | string | `created` / `reused` / `completed` / `generating` / `deleted` / `no_data` |
| `enqueue_failed` | boolean | 入队是否失败 |
| `error_message` | string/null | 入队异常摘要 |
| `report` | object/null | [ReportOut]；无数据或软删除占键时为 `null` |

## 行为说明

- 本接口复用定时周期报告逻辑，不接受任意报告指标 JSON。
- 报告数据由 `project_id + report_type + period_start + period_end` 决定，按 daily-latest scope 从已有分析结果聚合。
- 仅允许自然周期边界；非法周期返回 `code=40060`。
- 非法 `report_type`（如 `daily`）同样返回 `code=40060`（由 service 校验，不走 FastAPI `422` Literal 校验）。
- 新建周期报告固定 `format=pdf`、`run_id=null`、`relative_storage_path=null`。
- 新建周期报告 `file_name` 使用中文展示名（品牌 + 周期文案 +「综合监测分析报告」），规则见 `docs/change-notes/report-center-keyword-and-periodic-naming.md`。
- 默认 `enqueue=true`，只入队，不在 API 请求内同步渲染 PDF 或调用 OSS。
- 入队失败时 `enqueue_failed=true`，`error_message` 固定为「周期报告入队失败」；异常细节只写服务端日志，不返回给客户端。
- 已存在同项目、同周期、同类型 PDF 报告时复用现有记录；已完成报告不重复入队。
- 共享实现位于 `backend/app/geo_monitoring/reports/periodic_service.py`；定时批次 Actor 与本 API 共用同一套逻辑。

## 测试

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py`
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py -k "manual_periodic_report"`

## 部署影响

- 无数据库迁移。
- 无新增环境变量。
- 生产仍依赖既有 `report` worker、OSS 配置和 API 鉴权。

## 总文档说明

当前分支为 `dev-feat/zzy-add_report_center`（非 `test` / 文档集成分支），按仓库规范**未直接修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；由集成阶段依据本 change-note 同步。
