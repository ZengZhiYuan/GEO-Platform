# 趋势接口 per_platform 单平台筛选修复

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/trends`

## 行为变更

1. **`platform_scope=per_platform` + `platform_code` + 品牌维度（`brand_id` / `brand_ids`）**
   - 同一品牌、同一日历日若存在多次 run 快照，仅保留 `snapshot_at` 最新的一条。
   - 避免前端按日聚合时在同日 0% 与正常值之间取错（如竞品分析折线图）。

2. **新增 `platform_codes` 查询参数（仅 `platform_scope=overall` 生效）**
   - 支持部分平台多选时的跨平台加权聚合（与全选 overall 口径一致，但限定平台集合）。
   - 与 `platform_code` 互斥，同传返回 `40065`。

3. **趋势查询统一排除 `prompt_id` 非空的快照**，仅返回 run 级指标序列。

## 错误码

| code | 说明 |
| --- | --- |
| `40065` | `platform_code` 与 `platform_codes` 不能同时传入 |

## 前端建议

- 平台全选：继续 `platform_scope=overall`（不传 `platform_codes`）。
- 平台部分选择：优先 `platform_scope=overall&platform_codes=...`（可传多个）。
- 单平台折线：可继续 `platform_scope=per_platform&platform_code=...`（品牌趋势已按日去重）。
