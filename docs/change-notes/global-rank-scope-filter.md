# global-rank-competitiveness 新增 scope 筛选参数

- 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

全部提及品牌排名分页榜需支持按"关注品牌"（目标品牌 + 竞品）筛选，便于页面切换查看。

## 契约变化

### `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness`

新增可选 Query 参数：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `scope` | string | 否 | 枚举 `all` / `followed`，默认 `all`。`all` 返回全部提及品牌（与原行为一致）；`followed` 仅返回目标品牌与当前 active 竞品，名次保持全池名次（过滤后可能跳号）。枚举外值返回 422 |

- 默认 `all` 完全向后兼容，既有调用无需改动。
- 缓存：`scope=followed` 使参数集偏离 canonical，绕过标准 7/30 天缓存；`scope=all` 不进入缓存参数，canonical 键与命中行为不变。
- 过滤与 `is_target` / `is_followed_competitor` 标签同源：仅当前 active 且未软删的 target / competitor 品牌进入 followed 视图；未知品牌（无 `brand_id`）不进入。

## 原型影响

- 全品牌榜页面可增加"全部 / 关注品牌"切换；前端改动不在本任务范围，接口默认行为不变。

## 测试

- `test_global_rank_scope_followed_returns_only_followed_brands`
- `test_global_rank_scope_followed_keeps_global_ranks_with_gaps`
- `test_global_rank_scope_all_equals_default`
- `test_global_rank_scope_followed_pagination`
- `test_global_rank_scope_invalid_value_rejected`
- `test_global_rank_scope_followed_excludes_deleted_followed_brand`
- `test_analytics_cache.py` 补充 `scope=followed` 非 canonical 守卫断言

## 生命周期 / 配置

- 无 migration；无 `.env` 变更；未改总 API 文档。
