# 导出文件时间统一按上海时区展示（UTC+8，粒度到秒）

## 变更摘要

导出文件（CSV / XLSX）中的时间字段统一从 UTC 转换为上海时区（`Asia/Shanghai`，UTC+8）后展示，格式为 `YYYY-MM-DD HH:MM:SS`（**无毫秒**）。

### 覆盖的导出接口

| 接口 | 文件类型 | 变化的时间字段 |
| --- | --- | --- |
| `GET /projects/{project_id}/conversation-questions/export` | CSV / XLSX | `监测时间`（原 UTC 原样输出，现转上海） |
| `GET /projects/{project_id}/source-analysis/export` | CSV | 无时间字段（无需变更） |
| `GET /projects/{project_id}/citation-tracking/works/export` | XLSX | 查询范围表（请求开始/结束、实际开始/结束、计算水位）、作品汇总表（发布时间、创建追踪时间、首次引用时间、末次引用时间）、引用明细表（引用时间、数据到达时间）；导出文件名时间戳同步转上海 |

### 实现方式

- 共享工具 `services/exports.py::format_export_datetime`：解析 ISO8601 字符串 / datetime（naive 视为已按 UTC 存储，兼容 SQLite 测试库），统一 `astimezone(Asia/Shanghai)` 后 `strftime("%Y-%m-%d %H:%M:%S")`。
- 作品引用追踪导出复用该工具（原为 API `+00:00` 序列化字符串直写单元格）；文件名时间戳由无参 `datetime.now()` 改为 `now_store()` 转上海。

## 影响范围

- 监测侧 3 个导出接口的导出文件内容（API JSON 响应不受影响，仍为 UTC `Z`/`+00:00`）。
- 前端 / 用户直接打开导出文件看到上海时间，无需自行转换。

## 测试

- `test_answer_export_api.py`：`test_format_export_datetime` 更新为上海时区断言，新增 naive（SQLite 语义）转上海用例。
- `test_work_citation_tracking_api.py` / `test_work_citation_projection_api.py`：导出工作簿查询范围表断言更新为上海格式。
- 导出列格式正则断言（`YYYY-MM-DD HH:MM:SS`）不变，仍覆盖无毫秒要求。

## 生命周期 / 配置

- 无 migration、无 `.env` 变更、无部署影响；总文档（`docs/API接口文档.md`）由集成阶段按本 change-note 同步。
