# 手工批量添加已追踪 URL 的复用语义

## 变更摘要

- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`
  对「项目内已追踪的 URL」不再整批返回 HTTP 409 / `40944` / `duplicate_in_project`：
  该行不重复写入，按库内记录返回已有作品，与新建行同批返回正常成功响应。
- 响应形状不变：`items` 仍按请求行号返回，长度恒等于请求行数；`created_count`
  只统计**实际新建**行，因此可能出现 `created_count < items.length`，全部行都已
  追踪时返回 `created_count=0` 且 `items` 非空。
- 批次内 URL 重复（`duplicate_in_batch`）仍是请求错误：HTTP 409 + `40944`，整批
  不写入，`data.errors[0].row_no` 指向第二条重复行。
- 并发唯一索引冲突（预检查通过后、提交前另一请求写入同一 URL）改为回滚后重新
  查询冲突行并转为复用，其余行有界重试；仅当重试耗尽时仍返回 HTTP 409 +
  `40944` + `duplicate_concurrent`。
- 导入接口 `/works/import` 与批量修改 URL 接口 `/works/urls/batch` 语义不变。
- 无数据库结构变化、无 Alembic migration。

## 契约变化

- 已追踪判定沿用既有语义：当前项目未软删除的 `TrackedWorkUrlAlias`（含
  `submitted` / `redirect` / `canonical` 别名，按 `url_match_version` +
  `url_match_hash` + `normalized_url` 匹配），与引用匹配一致。
- 复用行的出参取自库内记录，不使用提交内容：`title`、`source_url`、
  `normalized_url`、`source_name`、`source_type`、`author`、`published_at`、
  `link_status` 等均为已有作品现值（`source_url` 可能因重定向/规范化与提交 URL
  不同）；`projection` 为 `null`。
- 复用行不产生副作用：不重复写作品与别名、不重置 `link_status`、不投递链接检查、
  不创建引用投影请求、不重新做 LLM 域名分类；`link_check_queued` 与
  `projection_pending_count` 只反映本批真正新建的行。
- 行级校验（URL 非法 `42215`、批内重复 `duplicate_in_batch`）仍为整批原子失败，
  与新建批次一致；全部行合法时不再有「项目内重复」这一失败路径。
- OpenAPI 响应模型未变化（仍为 `TrackedWorkBatchResult` / `TrackedWorkCreatedItem`），
  复用行只是 `projection` 为 `null`、`created_count` 与 `items` 长度可能不等。

### 错误码

| code | HTTP | reason | 场景 |
| --- | --- | --- | --- |
| `40944` | 409 | `duplicate_in_batch` | 同一批次内两条 URL 规范化后重复（不变） |
| `40944` | 409 | `duplicate_concurrent` | 并发冲突重试耗尽（仅兜底，正常竞态已转为复用） |
| `42215` | 200 | `invalid_url` 等 | 行级校验失败，整批不写入（不变） |

- `duplicate_in_project` 不再由 `/works/batch` 返回（仍由 `/works/urls/batch`
  与导入跳过的 `skipped_items` 使用）。

## 原型影响

- `docs/原型功能_API映射整合精简版.md` 中「手工批量添加」一行描述的是原子写入与
  失败回滚；该接口成功路径新增「重复行复用、不重复创建」语义，需在集成阶段由
  `test` 分支同步到两份总文档（`docs/API接口文档.md` §21.3 批量、文件与安全限制、
  `docs/原型功能_API映射整合精简版.md` §14）时补记。
- 页面交互无新增：提交成功后仍关闭弹窗并刷新 `summary` / `works`；已追踪行返回
  的 `work_id` 可直接用于详情跳转。

## 测试

`backend/tests/geo_monitoring/test_work_citation_tracking_api.py`：

- 新增 `test_batch_create_reuses_tracked_url_without_inserting`：混合批次（1 行已
  存在 + 1 行新建）返回 `created_count=1`、`items` 两行且顺序与请求一致、复用行
  返回库内 `title`/`source_url`/`work_id` 且 `projection=null`，库内作品与别名
  数量不增加。
- 新增 `test_batch_create_all_tracked_urls_writes_nothing`：整批已追踪时
  `created_count=0`、`items` 非空、`link_check_queued=false`、
  `projection_pending_count=0`，无任何写入。
- 新增 `test_batch_create_reuses_work_inserted_by_concurrent_request`：预检查窗口
  内竞争请求提交同一 URL，本批回滚后复用竞争对手作品，其余行继续创建
  （`created_count=1`）。
- 新增 `test_batch_duplicate_in_batch_message_prefixes_row_no`：批内重复仍为
  `40944` + `row_no=2` +「第 2 行：作品链接在本批次内重复」。
- 更新 `test_batch_add_list_duplicate_and_route_domain_contract`：重复提交同一
  URL 改为断言 200 / `created_count=0` / 返回既有 `work_id`。
- 导入去重、批量 URL 修改、投影与 LLM 域名分类相关用例保持通过（未改变语义）。

## 生命周期 / README / 配置 / 部署影响

- 无配置项、worker、任务生命周期、README、Docker 或部署配置变化；不涉及迁移。
- 链接检查与引用投影的补偿扫描路径未改动：复用行本就不需要新的检查/重建任务。

## 验证

专项与全量回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

实际结果：`test_work_citation_tracking_api.py` 120 passed；`backend\tests\geo_monitoring`
2657 passed, 26 skipped（skipped 为需要 PostgreSQL 的集成用例）。覆盖混合批次复用、
整批复用零写入、并发竞态复用、批内重复行号前缀、导入去重与批量 URL 修改回归。
