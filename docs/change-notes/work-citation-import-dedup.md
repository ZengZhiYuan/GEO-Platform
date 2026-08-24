# 作品引用导入去重与标题限制调整

## 契约变化

作品引用导入接口 `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import` 的重复处理与成功响应调整：

- 仅导入接口（`/works/import`）的重复 URL 改为“重复成功跳过”；手工批量接口（`/works/batch`）对项目内重复 URL 仍返回 HTTP 409、`code=40944`、`reason=duplicate_in_project`，语义不变。
- 文件内去重按 `build_citation_url_match_key` 的 `version`、`sha256`、`normalized_url` 键匹配，保留首次出现的行；后续重复行返回 `reason=duplicate_in_file`、`duplicate_of_row_no`（首个相同 URL 行的物理行号）和“作品链接与文件第 N 行重复，已跳过”。
- 当前项目未软删除的 `TrackedWorkUrlAlias`（含 submitted / redirect / canonical 别名）命中时返回 `reason=duplicate_in_project`、`existing_work_id` 和“作品链接已在当前项目追踪，未重复创建”。
- 成功 `data` 新增三个字段：`unique_row_count`（文件内去重后的候选行数）、`skipped_count`（跳过数，等于 `skipped_items.length`）、`skipped_items`（`TrackedWorkImportSkippedItem` 数组，字段为 `row_no` / `title` / `url` / `reason` / `message` / `duplicate_of_row_no` / `existing_work_id`；`row_no` 为原始 Excel 物理行号，表头占第 1 行）。
- 全部行都被跳过时仍返回 HTTP 200、`code=0`、`created_count=0`、`items=[]`，不会投递链接检查或投影任务。
- 非重复的校验错误保持原子失败，`code=42215` 不变；每个 `data.errors[]` 项统一包含 `field`、`reason`、`message`，行级错误还包含物理 `row_no`。解析器错误 reason 固定为：`empty_file`、`file_too_large`、`unsupported_file_format`、`invalid_workbook`、`encrypted_workbook`、`external_links_not_allowed`、`embedded_content_not_allowed`、`formula_not_allowed`、`merged_cells_not_allowed`、`workbook_limit_exceeded`、`invalid_header`、`unexpected_column_data`、`required_url`、`required_title`、`empty_import`；URL 无法构造匹配键时返回 `invalid_url`。
- 并发唯一索引冲突由导入编排回滚后重新查询并转为 `duplicate_in_project` 跳过，重试次数不超过候选数加一；耗尽时返回安全的 `persist_failed`（HTTP 500），不暴露 SQL 或内部异常。
- 文章标题 `TrackedWorkCreateInput.title` 移除 `max_length=255`，保留去首尾空白后非空；URL 仍受现有 2048 字符匹配限制。

## 数据库与迁移

- `geo_tracked_work.title` 从 `VARCHAR(255)` 迁移为 `TEXT`（迁移 `geo_monitoring_0046`），不修改现有数据，不新增表或索引。
- downgrade 恢复 `VARCHAR(255)` 前先检查 `MAX(length(title))`，存在超过 255 字符的标题时显式失败，禁止静默截断。
- 既有活跃 URL 唯一索引保持不变，仍作为并发去重的最终边界。

## 前端影响

- 上传完成反馈需展示 `skipped_items` 及其原因（文件内重复 / 项目已追踪），全部跳过时按上传完成展示（`code=0`、`created_count=0`），不弹失败提示。
- 导入行级错误继续按 `data.errors[]` 展示物理行号与消息；页面路由和交互流程无变化。

## 生命周期、配置与部署影响

- 无配置项、worker、任务生命周期或部署配置变化；仅需在升级时执行数据库迁移 `geo_monitoring_0046`。

## 验证

专项测试（`backend/tests/geo_monitoring/test_work_citation_tracking_api.py`，62 项）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

迁移链检查：

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

实际结果：62 passed；`heads` 唯一 head 为 `geo_monitoring_0046`；PostgreSQL 方言 `--sql` 输出 `ALTER TABLE geo_tracked_work ALTER COLUMN title TYPE TEXT`（无表重建）。覆盖标题超长创建与 OpenAPI 契约、物理行号保留、解析器 reason、文件内/库内去重跳过、全跳过零值响应、无效 URL 原子失败、并发唯一索引冲突恢复，以及手工批量 40944 回归。
