# 趋势 overall：同一日历日多次 run 只保留最新

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/trends`（`platform_scope=overall`）

## 行为变更

overall 聚合序列在同一日历日存在多次 run 时，仅保留 `snapshot_at` 最新的那次 run，更早的同日 run 全部过滤；不同日历日的 run 仍各自保留。

- 选取规则：先取同日 `max(snapshot_at)`，同刻再取 `max(run_id)`（按 run 过滤，不同于 per_platform 按品牌 snapshot `id` 去重）。
- 修复竞品分析「提及率趋势」在一天多次采集时同日出现多点、图表贴地/抖动的问题。

## 测试

- `test_project_trends_overall_same_day_multi_run_keeps_only_latest`

## 关联

- 前置：`docs/change-notes/page-analytics-trends-overall-snapshot-align.md`、`docs/change-notes/page-analytics-trends-per-platform-dedupe.md`
