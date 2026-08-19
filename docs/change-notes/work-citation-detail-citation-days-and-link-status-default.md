# 作品详情引用天数与链接状态默认值调整

## 契约变化

### 1. 手工新增与批量导入的 `link_status` 默认 `normal`

`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch` 与
`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import` 新建的
作品（响应 `items[]` 及后续列表/详情）`link_status` 由 `checking` 改为 `normal`，
`link_status_label` 为「正常」。

- 创建路径统一收敛于 `create_works`，手工新增与导入共用一处默认值。
- 开启链接检查（`WORK_TRACKING_LINK_CHECK_ENABLED=true`）时，检查器仍按检查结果改写为
  `normal` / `invalid` / `unknown`；新作品首次检查请求失败且未达 3 次连续失败时保持
  `normal`（与既有「曾经正常作品重试」语义一致），首次 404 时保持 `normal`、第二次起转为
  `invalid`。
- 未投递成功的作品保持 `normal`，不再出现「待检查」；列表/详情筛选只支持 `normal` / `invalid`，
  行为不变。
- 数据库列默认值（`default`/`server_default` 仍为 `checking`）未改：所有写入路径均显式赋值，
  无需迁移。

### 2. 作品详情 `citation_summary` 移除 `citation_count`、新增引用天数

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}` 的
`data.citation_summary` 契约变更：

- **移除** `citation_count` 字段。
- **新增** `citation_days`（integer，非空）：该作品被引用次数不为 0 的去重自然日总和（按项目
  时区折算），统计全追踪历史，**不受请求 `start_at` / `end_at` 与 `platform_codes` 筛选影响**。
- 其余字段（`citing_prompt_count`、`first_cited_at`、`last_cited_at`、`platforms`、
  `citing_prompts_preview`、`remaining_prompt_count`）仍按共享 `calculated_period` 与平台筛选统计。
- `query_scope.status='unavailable'` 时 `citation_summary` 仍为 `null`，不返回 `citation_days`。
- 口径：实时读路径按事件 `collected_at` 折算项目时区自然日；投影读路径按
  `WorkCitationEvent.stat_date` 去重（投影写入时已按项目时区折算），两者均与趋势接口的日口径一致。

**列表与导出不受影响**：`GET .../works` 的 `items[].citation_summary` 与导出「作品汇总」
继续使用含 `citation_count` 的 `CitationSummary`；列表排序 `sort_by=citation_count` 不变。

## 前端影响

- 详情引用汇总区不再读取 `citation_count`，改用 `citation_days` 展示引用天数；切换日期或平台
  筛选后该数值不变（全历史统计），其余汇总数字随筛选变化。
- 新建作品（手工新增/导入）状态展示「正常」而非「待检查」。
- TypeScript 类型新增 `WorkDetailCitationSummary`，`TrackedWorkDetail.citation_summary` 改用
  该类型。

## 生命周期、配置与部署影响

无配置项、worker、任务生命周期、数据库迁移或部署变化。

## 验证

专项测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py
```

覆盖：

- 手工新增与批量导入默认 `link_status=normal` / 「正常」。
- 实时与投影两路径下详情 `citation_summary` 无 `citation_count`、`citation_days` 正确。
- 时间窗口收窄、平台筛选（实时路径）与跨日事件（投影路径）下 `citation_days` 不受影响，
  范围统计字段仍随筛选收窄。
- 从未被引用作品 `citation_days` 为真实零值；`unavailable` 时 `citation_summary` 仍为 `null`。
- 列表 `citation_summary.citation_count` 与导出、排序行为保持不变。
