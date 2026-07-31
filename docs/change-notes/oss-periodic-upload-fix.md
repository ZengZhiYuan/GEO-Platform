# OSS 周期 PDF 上传修复

> 日期：2026-07-31
> 分支：`dev-feat/zzy-add_report_center`

本变更修复周期 PDF 报告上传时缺少文件扩展名的问题，并提高 OSS 业务失败的安全可观测性。**不修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；集成阶段依据本记录同步总文档。

## 1. 契约与兼容性

- 新建的 `weekly`、`monthly`、`quarterly`、`yearly` PDF 报告的 `file_name` 统一以 `.pdf` 结尾，且包括扩展名在内不超过 `geo_report.file_name` 的 255 字符上限。
- 既有 `completed` 报告不改名；已失败（或超时可回收）的历史周期 PDF 在下一次通过周期接口或批次重试入队前，会在同一条 `geo_report` 记录中补齐 `.pdf`，再投递报告 worker。
- 因此 `report_id=12` 一类失败记录无需删除或新建；部署后再次以 `enqueue=true` 调用同周期接口即可复用并修复其上传文件名。

## 2. OSS 失败诊断

- 当 OSS HTTP 响应成功但业务 `code != 200` 时，worker 日志新增 `business_code`、最多 160 字符的脱敏上游消息，以及上游提供的 `x-request-id` / `x-trace-id` / `trace-id`。
- `GeoReport.error_message` 与 API 响应仍只保留既有安全摘要，例如 `oss step=upload business_code=500`；不回传上游完整响应。
- 不记录或持久化密码、access token、Authorization、encrypt-key、登录/上传请求体或完整 OSS 响应体。

## 3. 部署影响

- 无数据库迁移、配置项或接口路径变更。
- 重建并重启 `worker-report`（API 进程亦建议同版本发布）后重试失败周期报告；观察 worker 的 `business_code`、`upstream_message` 和 `trace_id`。若 OSS 仍返回 `code=500`，将该 trace ID 提供给 OSS 服务方排查。

## 4. 测试

- `test_periodic_batch_actor.py`：四类周期名称、255 字符截断、手工创建，以及历史失败周期报告重试时的文件名修复。
- `test_oss_client.py`：业务失败异常保持不变、上游消息脱敏、trace ID 日志记录。
- `test_report_generation_oss.py`：上传/确认、失败状态与断点恢复回归。
