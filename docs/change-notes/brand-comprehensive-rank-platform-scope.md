# 品牌综合排名平台隔离与多平台组合查询

**分支：** `dev-fix/zzy-average_ranking_calculation`

**关联 spec：** `docs/superpowers/specs/2026-07-21-brand-comprehensive-rank-platform-scope-design.md`

**关联历史 change-note：** `global-brand-comprehensive-ranking-trends.md`

## 背景

`global-brand-comprehensive-ranking-trends.md` 把 `brand_comprehensive_rank` 定义为 Run 级预计算序数指标，趋势只读取 `geo_metric_snapshot.platform_code IS NULL` 的整体快照，并显式拒绝 `platform_code` / `platform_codes`（返回 `40068`），因此无法查询单平台或任意多平台组合的综合排名趋势。

综合排名是 **不可加、不可平均、不可池化** 的序数。平台过滤会同时改变有效 Answer 分母、排名观测次数与排名价值之和、参与排名的全品牌候选集合，以及最终 competition ranking 名次与 `cohort_size`。因此单平台名次与多平台组合名次都必须在对应 Answer 全集上重新聚合，不能由已存名次二次计算。

本次变更采用已确认的混合方案：**保留整体和单平台快照，显式选择两个及以上平台时实时计算组合排名**。复用现有全品牌聚合算法、`geo_metric_snapshot` 表与既有唯一维度，**不新增数据库表、字段或 Alembic migration**，不修改前端，不调用真实 Provider / LLM / 其它付费服务。

## API 契约变化

接口路径不变：

```text
GET /api/geo-monitoring/projects/{project_id}/trends
GET /api/v1/geo-monitoring/projects/{project_id}/trends
```

`metric_code=brand_comprehensive_rank` 仍要求 `platform_scope=overall`、仍要求 `brand_id` 或 `brand_ids`。平台入参归一化后分派三条只读路径：

| 归一化后的平台入参 | 数据来源 | 是否实时计算 | 是否写快照 | 出参 `platform_code` |
| --- | --- | --- | --- | --- |
| 未传 `platform_code` / `platform_codes` | `platform_code IS NULL` 整体快照 | 否 | Run 完成时写入 | `null` |
| `platform_code=a` | `platform_code=a` 单平台快照 | 否 | Run 完成时写入 | `a` |
| `platform_codes=[a]`（去重后 1 个） | 归一化为单平台 a，读单平台快照 | 否 | Run 完成时写入 | `a` |
| `platform_codes=[a,b,...]`（去重后 ≥ 2 个） | 所选平台 Answer + Provider 排名明细 | 是 | 否 | `null` |

### 参数归一化

- `platform_codes` 去除首尾空白并去重后再决定单平台/多平台模式（`[a,b]` 与 `[b,a,a]` 语义一致）。
- 平台编码去首尾空白；空串不作为平台编码参与查询，沿用通用趋势筛选的既有行为。
- `brand_comprehensive_rank` 仍要求 `platform_scope=overall`，否则 `40066`；该 `overall` 表示「对当前所选平台范围返回一条综合排名序列」，**允许** `platform_code` 作为单平台范围过滤，是相对通用趋势规则的专用行为。

### 错误码变化

| 错误码 | 处理 |
| --- | --- |
| `40065` | 保留：`brand_comprehensive_rank` 的 `platform_code` 与 `platform_codes` 不能同时传入 |
| `40066` | 保留：综合排名只支持 `platform_scope=overall` |
| `40067` | 保留：综合排名必须指定 `brand_id` 或 `brand_ids` |
| `40068` | **废止**：合法的 `platform_code` / `platform_codes` 不再触发该错误码，从综合排名契约移除 |

未知但格式合法的平台编码沿用趋势筛选既有行为：单平台查询无匹配快照返回空 `items`；多平台组合中无有效 Answer 的平台不贡献数据，若全部所选平台均无有效 Answer，对应候选点返回 `null` 指标且 `is_comparable=false`；只有部分所选平台有有效 Answer 时按实际数据计算，该点 `is_comparable=false`。

### 响应约定

- 整体快照：`items[].platform_code = null`。
- 单平台快照：`items[].platform_code = a`。
- 多平台组合：`items[].platform_code = null`（结果不属于某一个平台）。
- 三种模式均返回 `platform_scope="overall"`。
- `metric_value` 继续表示整数综合名次（6 位小数对齐列精度），**不得返回平台名次的平均值**。
- 多平台组合无有效 Answer 或历史 `decay_factor` / 计算版本非法时：`metric_value=null`、`rank_score=null`、`cohort_size=0`、`is_comparable=false`，不回退整体名次。
- `rank_score`、`cohort_size`、`ranking_scope`、`decay_factor`、`calculation_version`、`is_comparable` 继续返回；本次不新增 `calculation_mode` 或组合键响应字段。

## 实现变化

### `services/provider_brand_analysis.py`

`aggregate_all_observed_brand_rankings` 增加可选 `decay_factor: Decimal | None = None`：

- 不显式传入时继续使用 `settings.RANK_COMPETITIVENESS_DECAY_FACTOR`，实时分析与历史回填口径不变。
- 多平台历史趋势从对应 Run 的整体综合排名快照 `metric_json.decay_factor` 读取并显式传入，避免历史结果随当前配置漂移。

### `agents/nodes.py`

`_upsert_run_comprehensive_rank_snapshots`（`persist_results` 平台循环结束后调用一次）扩展为：

1. 解析 Run 平台集合：优先 `MonitorRun.platform_codes` 归一化去重；为空时回退该 Run `Answer.platform_code` 去重集合（`_resolve_run_platform_codes`）。
2. 整体快照：`platform_codes=None` 全品牌聚合；每个平台 `p` 以 `platform_codes=[p]` 重新聚合并写单平台快照。每范围只保存目标品牌和配置竞品。
3. 写入完成后按「本次实际落库的 `(platform_code, brand_id)` 集合」做统一 stale 清理：任一活动快照若本次未被刷新则软删。该规则一次性覆盖三类陈旧——品牌不再属于 target/competitor、单平台快照所在平台已不在当前平台集合、以及某仍选 scope 本次无有效 Anser（`comprehensive_rank=None` 未写新行，旧快照会被软删，避免趋势返回陈旧名次）。
4. 强制重分析按既有唯一维度（`project_id + run_id + metric_code + coalesce(platform_code,'') + coalesce(prompt_id,-1) + coalesce(brand_id,-1)`）幂等更新；整体(NULL) scope 本次有 rank 时已刷新，不因平台集合变化被误删。

单平台快照与整体快照 `metric_json` 结构一致（`cohort_size` 取该范围全品牌行数），单平台归属由结构化列 `platform_code` 表达，不在 `metric_json` 建立第二份事实来源。

### `services/dashboard.py`

`build_project_trends` 命中 `brand_comprehensive_rank` 时按平台参数数量分派：

- 整体 / 单平台：复用 `_build_precomputed_overall_trend_page`（新增 `platform_code` 参数：`None`=整体 `IS NULL`，单平台=等值）。单平台基线查询包含 `MetricSnapshot.platform_code == platform_code`，不与整体或其它平台混合。
- 多平台组合：`_build_multi_platform_combo_trend_page`，候选点来自整体快照（`platform_code IS NULL`），沿用既有同日去重、时间范围、分页与 `total` 口径；每个不同 `run_id` 调一次 `aggregate_all_observed_brand_rankings`（`brand_ids` 共享同一 Run 聚合结果，禁止 `run_id × brand_id` 重复计算）；`decay_factor` / `calculation_version` 取自该 Run 整体快照 `metric_json`。多品牌查询对同一 `run_id` 只聚合一次。
- 可比性口径：组合点除比较元数据四元组外，还要求该 Run 覆盖全部请求平台（与聚合 `valid_answer` 同口径统计每平台有效 Anser）；只覆盖部分所选平台时仍返回实际计算的 rank，但强制 `is_comparable=false`。`decay_factor` 解析为 `Decimal` 后必须 `is_finite()`，NaN/Infinity 等非法历史值返回 null 点且 `is_comparable=false`，不 500。
- `_select_precomputed_trend_candidates` / `_precomputed_trend_conditions` 为三条路径共享的候选点选择与条件构造，避免平行实现。

### `scripts/backfill_brand_comprehensive_rank.py`

`backfill_brand_comprehensive_ranks` 扩展为补齐整体与各单平台快照：

- 每个 Run 解析平台集合（同 `_resolve_run_platform_codes`，历史缺失时从 Answer 平台集合回退），`dry-run` 与写入计数都覆盖整体 + 单平台范围。
- 不生成任何多平台组合快照。
- `dry-run` 执行聚合但不写库，`planned_snapshots` 可信；连续执行幂等，活动快照数量稳定。
- `snapshot_at` 继续使用 Run 历史完成时间（`completed_at` → `finished_at` → `updated_at` → `created_at`）。
- 非 `molizhishu` Run、无 Provider 排名数据的 Run 继续跳过。

## 只读约束

多平台组合查询不得：调用 `_save_metric_snapshot`、更新整体或单平台快照、写入组合缓存行、触发历史回填、用实时结果修正既有报告或竞品分析快照。测试在实时请求前后断言 `geo_metric_snapshot` 行数与内容不变。

## 测试

- `test_dashboard_api.py`：整体读取、单平台隔离（不返回 `40068`）、`platform_codes=[a]` 与 `platform_code=a` 等价、`40065/40066/40067` 保留、多平台组合非平均反例、`[a,b]` 与 `[b,a,a]` 一致、请求前后快照不变、历史 `decay_factor` 不受当前 settings 影响、组合无有效 Answer 返回 null 点、**组合只覆盖部分所选平台时返回实际 rank 但 `is_comparable=false`**、**历史 `decay_factor` 为 NaN 等非法值返回 null 且不 500**、跨运行可比性。
- `agents/test_graph.py`：新 Run 写入整体 + 各单平台快照且各范围独立聚合、强制重分析幂等不重复、品牌 stale 与平台 stale 软删（平台缩减时单平台快照被软删、整体快照保留）、**仍选平台本次无有效 Anser 时旧单平台快照被软删**。
- `test_brand_comprehensive_rank_backfill.py`：`dry-run` 计数包含整体与单平台、非 dry-run 两次后活动快照稳定、多平台 Run 回填整体 + 单平台且无组合快照、历史 Run 缺失平台字段时从 Answer 回退、聚合函数显式 `decay_factor` 参数。
- 覆盖平台隔离、参数归一化、实时组合、只读约束、历史衰减因子、分页、多品牌复用、幂等与 stale 清理。

## 部署与发布影响

- **无需** 修改 README、环境变量、Docker 或部署配置；**无需** 数据库 migration。
- 历史数据上线顺序建议：先部署兼容整体快照的新代码 → `dry-run` 确认规模 → 分批回填单平台快照 → 开放前端单平台筛选入口。回填未完成期间单平台趋势允许只返回已有快照，不做隐式实时兜底。
- 发布操作说明需记录历史回填命令：

  ```bash
  .venv\\Scripts\\python.exe scripts\\backfill_brand_comprehensive_rank.py --dry-run
  .venv\\Scripts\\python.exe scripts\\backfill_brand_comprehensive_rank.py --project-id <id>
  ```

## 集成阶段待同步（功能分支不直接修改总文档）

以下总文档变更由 `test` / 集成分支依据本 change-note 与已合入代码统一同步，并在 `docs/change-notes/_integration-log.md` 登记：

- `docs/API接口文档.md`：更新 `brand_comprehensive_rank` 平台参数矩阵、响应 `platform_code` 语义、错误码 `40068` 的废止；`platform_scope=overall` 在该指标下允许 `platform_code` 单平台过滤的专用说明。
- `docs/原型功能_API映射整合精简版.md`：综合排名趋势支持整体、单平台与多平台组合。
- `docs/采集任务生命周期说明.md`：分析收尾写入整体与单平台综合排名快照。
