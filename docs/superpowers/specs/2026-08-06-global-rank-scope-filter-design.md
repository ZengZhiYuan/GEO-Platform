# global-rank-competitiveness 接口新增 scope 筛选参数

- 日期：2026-08-06
- 分支：dev-restructure/zzy-restructure_all_schema_and_service_logic
- 状态：设计已确认

## 背景与目标

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness`（全部提及品牌排名分页榜）当前固定返回全部出现过且有观测的品牌行。产品需要按"关注品牌"维度筛选：新增查询参数 `scope`，枚举 `all` / `followed`：

- `scope=all`（默认，即当前行为）：查询所有品牌的排名，行为不变。
- `scope=followed`：只返回目标品牌与本项目竞品的排名（过滤掉其他品牌）。

已与用户确认口径：**仅过滤，保留全局名次** —— `mention_rank` / `comprehensive_rank` 仍是全品牌池中的名次（过滤后可能出现跳号，如 1、3、5），仅删除非关注品牌行，语义与 `all` 视图可对照。

## 现状（代码事实）

- API 层：`backend/app/geo_monitoring/api/competitor_analysis.py:83` `get_global_rank_competitiveness`，入参 `run_id`、`platform_codes`、`prompt_ids`、`start_at`、`end_at`、`page`、`page_size`。
- 缓存：`cache_aside_get_or_build(endpoint="competitor_global_rank", params=...)`。canonical 参数集为 `{"page": 1, "page_size": 20}`（`analytics_cache.py:102`），默认无筛选时命中标准 7/30 天缓存；任一筛选使参数集偏离 canonical 即绕过缓存。`params` 仅在存在 `platform_codes` / `prompt_ids` 时加入筛选键。
- 服务层：
  - `competitor_analysis.py:596` `_build_global_rank_from_scope`：唯一 DB builder，两条分支（`ObservationScope` / `AnalysisScope`）均调用 `get_global_rank_competitiveness`。
  - `competitor_analysis.py:1231` `get_global_rank_competitiveness`：`build_comprehensive_ranking(db, scope, ranking_scope="all")` → 过滤 `rank_observation_count > 0` → `order_by_mention_count` → `_load_current_brand_types`（当前项目 active 且未软删品牌的 `brand_type` 映射）→ 构建 items（含 `is_target` / `is_followed_competitor` 标签）→ 分页。
- "关注品牌" 语义与标签同源：`brand_type ∈ (target, competitor)` 且 `status="active"`、未软删。未知品牌（`brand_id=None`）、candidate/disabled/软删品牌均无标签。
- 空榜响应 `_empty_mentioned_brand_ranking_envelope` 不区分筛选维度。
- 前端未调用该接口，参数为新增可选参数，向后兼容。

## 设计

### 1. API 入参（api/competitor_analysis.py）

新增：

```python
scope: Literal["all", "followed"] = Query("all")
```

- 默认 `all`，现有调用完全兼容。
- 非法值由 FastAPI 校验返回 422，与现有 `page` / `page_size` 的 `ge` / `le` 校验风格一致。

缓存参数：

- 仅当 `scope == "followed"` 时将 `"scope": "followed"` 加入 `params` 字典（在现有 `params` 构建分支之后统一追加，覆盖有/无 platform_codes、prompt_ids 两种情况）。
- `scope=all`（默认）不进入 `params`，保持 canonical `{"page": 1, "page_size": 20}`，标准 7/30 天缓存键与命中行为完全不变。
- `scope=followed` 时参数集偏离 canonical，绕过缓存走短 TTL 路径，符合既有"任一筛选绕过 canonical"的规则。

API 层将 `scope` 映射为布尔后透传：`scope == "followed"` → `followed_only=True`。

### 2. 服务层透传（competitor_analysis.py）

- `_build_global_rank_from_scope` 新增关键字参数 `followed_only: bool = False`，两条分支（`ObservationScope` / `AnalysisScope`）均透传给 `get_global_rank_competitiveness`。
  - 注意：该函数签名已有一个定位参数 `scope`（ObservationScope / AnalysisScope 对象），故筛选参数不命名为 `scope`，统一用 `followed_only` 避免命名冲突。
- `get_global_rank_competitiveness` 新增关键字参数 `followed_only: bool = False`（内部命名，避免与既有 `brand_scope="top5"`（`get_competitor_analysis`）语义混淆）。

### 3. 过滤逻辑（get_global_rank_competitiveness）

items 构建完成后、分页（`start_index` 计算）之前：

```python
if followed_only:
    items = [item for item in items if item["is_target"] or item["is_followed_competitor"]]
```

- `mention_rank` / `comprehensive_rank` 保持全池名次，不重编号。
- `total` / `cohort_size` 为过滤后的关注品牌数；分页基于过滤后的 items。
- 未知品牌（`brand_id=None`）与 candidate/disabled/软删品牌因无标签自然被过滤。
- 关注品牌池为空时返回空 items、`total=0`，不报错；空榜响应不感知 `scope`。

### 4. 测试（backend/tests/geo_monitoring/）

新增用例（复用现有 seed 与模式）：

- `scope=followed`：仅返回 `is_target` 或 `is_followed_competitor` 的行；`mention_rank` 保留全局名次（存在跳号断言）；`total` 等于关注品牌数；分页正确。
- `scope=all` 与不传 `scope`：响应一致，与现状回归（可与现有测试对齐）。
- 非法 `scope` 值（如 `scope=abc`）：422。
- 关注品牌中存在未知品牌 / 非 active / 软删品牌时被排除。
- 缓存：`scope=followed` 参数集非 canonical（如有缓存相关断言则补充，否则依赖现有缓存测试回归）。

### 5. 文档

- 新增 `docs/change-notes/global-rank-scope-filter.md`：契约变化（新增 `scope` 查询参数）、原型/前端影响（无，向后兼容）、测试说明、缓存影响。
- 不动 `docs/API接口文档.md`（监测侧总文档，功能分支不直接修改，由集成分支统一同步）。

## 边界情况

| 场景 | 行为 |
| --- | --- |
| `scope=followed` 且池内无关注品牌 | 空 items、`total=0`，不报错 |
| 未知品牌（`brand_id=None`） | followed 视图下被过滤 |
| 关注品牌被软删 / 非 active | followed 视图下被过滤（与标签同源） |
| `scope=all` | 与现状完全一致，含 canonical 缓存命中 |
| 非法 scope 值 | 422 |

## 不做的事

- 不重排子集内名次（已确认仅过滤）。
- 不改 `ranking_scope` 字段（仍为 `all_rankings`）。
- 不改 `valid_answer_count` 口径（自然样本池，与品牌筛选无关）。
- 不动排名引擎 `build_comprehensive_ranking`。
- 不改前端。

## 验收

1. 服务层与 API 层新增参数链路完整（API → `_build_global_rank_from_scope` → `get_global_rank_competitiveness`）。
2. 新增测试通过；现有 `backend/tests/geo_monitoring` 回归通过。
3. `scope=followed` 响应仅含关注品牌且名次保持全局（可对照 `scope=all`）。
4. 默认调用缓存行为不变（canonical 参数集未变）。
5. change-note 齐备，diff 无无关改动。
