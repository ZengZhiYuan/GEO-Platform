# 新增追踪作品即时近 90 天引用分析

## 变更摘要

- 手工批量添加与 XLS/XLSX 导入作品成功时，响应中的每个 `items[]` 新增 `citation_summary`。
- 新增/导入响应按项目时区固定分析最近 90 个自然日：本地今天往前 89 天的 00:00（含）至本地明天 00:00（不含）。调用方不能通过请求参数改变该窗口。
- 公共引用汇总新增 `is_cited`，固定由 `citation_count > 0` 确定性派生。
- 页面概览、作品列表、详情和引用证据仍按现有 `start_at` / `end_at` 筛选；不传时仍为项目时区最近 7 个自然日。

因此，新增响应可能显示最近 90 天内已被引用，而当前近 7 天页面显示未引用；这表示引用发生在两个筛选范围的差集内，并非数据不一致。

## 接口影响

影响以下两个标准接口及其 `/api/v1/geo-monitoring` 兼容前缀：

```text
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import
```

每个创建结果新增：

```json
{
  "citation_summary": {
    "is_cited": false,
    "citation_count": 0,
    "citing_prompt_count": 0,
    "first_cited_at": null,
    "last_cited_at": null,
    "platforms": [],
    "citing_prompts_preview": [],
    "remaining_prompt_count": 0
  }
}
```

作品列表与详情的既有 `citation_summary` 同样新增 `is_cited`，但其含义随该读取接口的当前时间和平台筛选范围确定。接口路径、请求字段和错误码均不变化。

## 事实与事务边界

- 只消费当前项目内成功、有效且具有真实引用事实的 Observation。
- 只消费未删除、当前事实 Schema、分析为 `completed/partial_success` 且 `fact_integrity_status=passed` 的 Run。
- URL 哈希、历史完整 URL 兜底、租户隔离和作品/别名可见性规则保持不变。
- 批量作品和别名写入后，在同一事务内执行一次集合汇总；汇总失败则整批回滚。
- 汇总成功并提交后，仍可按现有配置投递链接可用性检查；投递失败只返回 `link_check_queued=false`。

## 非影响范围

- 不创建或重跑 AI 采集任务。
- 不调用 LLM、Provider 或外部 AI 平台。
- 不投递 Run 级作品引用追踪 Actor。
- 不新增持久化汇总、副本表、任务表或 Alembic migration。
- 不新增配置或部署步骤；现有 `work_tracking` 链接检查行为不变。
- 本仓库不包含对应独立前端页面实现，只更新前端对接契约。

## 测试与验证

- TDD RED：3 个新增响应、90 天边界和完整性门禁测试按预期失败，原因均为创建结果缺少 `citation_summary`。
- 核心 GREEN：新增响应、双口径边界、完整性门禁和既有读取事实组合共 `4 passed`。
- 原子性、25 件批量一次汇总、双前缀、真实 XLS/XLSX 导入和无额外调度组合共 `7 passed`。
- 作品引用追踪 API 文件回归：`79 passed`。
- 最终组合回归：作品引用追踪 API、Run 级追踪 Actor 与链接检查共 `127 passed`。
- Ruff、目标 Python 文件 `compileall` 与 `git diff --check` 均通过。
- 额外执行后端全量回归，十分钟时运行到 65% 并因命令超时终止；终止前未输出失败，但不据此声明全量通过。

## 回滚

回退应用代码与响应 Schema 即可；无数据库 downgrade、数据清理或历史汇总删除步骤。
