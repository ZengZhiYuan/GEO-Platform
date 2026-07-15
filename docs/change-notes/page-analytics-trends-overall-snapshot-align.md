# 趋势 overall：同 run 多品牌 snapshot_at 对齐

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/trends`（`platform_scope=overall`）

## 行为变更

overall 返回的 `snapshot_at`：同 `run_id` + `prompt_set_version` 取 `max(snapshot_at)`，同 run 多品牌时间戳一致。

## 测试

- `test_project_trends_overall_aligns_snapshot_at_across_brands_in_same_run`

## 前端说明（不在本仓库）

详见：`docs/change-notes/page-analytics-trends-frontend-对接说明.md`。

`/trends` 仍为稀疏序列。日历轴缺日应 `null`/断线，勿填 `0`。
