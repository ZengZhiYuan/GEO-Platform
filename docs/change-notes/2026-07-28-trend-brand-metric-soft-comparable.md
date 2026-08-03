# 趋势接口移除 calculation_version 口径硬过滤

**分支：** `dev-feat/wzx-all-mentioned-brand-ranking`

**关联历史 change-note：** `brand-directed-prompt-metric-filter.md`（引入 `calculation_version=2` 双样本池与趋势 v2 硬过滤）

## 背景

`brand-directed-prompt-metric-filter`（39b83a3）在趋势接口对品牌自然池指标强制 `calculation_version=2` 硬过滤，目的是防止 v1/v2 不同样本池口径的分子分母在趋势中混合。

该过滤造成回归：改造前写入的历史快照 `metric_json` 不含 `calculation_version` 字段（NULL），被 `==2` 过滤一刀切排除，导致历史品牌指标趋势（overall 与 per_platform 均）在重新分析前整段为空——即使这些数据在 39b83a3 之前能正常展示。

## 根因

`calculation_version` 字段语义错配：

- 该字段由 `ffad681` 引入，**设计初衷是综合排名跨 run 的可比性标记**（与 `prompt_set_version + decay_factor + ranking_scope` 组成四元组，判断两条综合排名能否放在一起比较），值恒为 1。
- 39b83a3 把它扩展为"全品牌自然池指标的样本池口径版本"（值=2），并用作趋势查询的准入门槛。但旧分析链路写入的快照 `metric_json` 从未包含该字段（NULL），无法事后判断其样本池口径，被 `==2` 一刀切清零。

`calculation_version` 应**只服务于综合排名可比性**，不应用作全品牌指标的过滤依据。

## 接口变化

### URL

不变：

```http
GET /api/geo-monitoring/projects/{project_id}/trends
GET /api/v1/geo-monitoring/projects/{project_id}/trends
```

### 行为变化

**移除 `calculation_version=2` + `is_comparable=True` 硬过滤**，覆盖所有路径：

| 路径 | 改造前（39b83a3 后） | 改造后 |
| --- | --- | --- |
| `platform_scope=overall` | 品牌自然池指标仅返回 v2 快照，历史数据为空 | 全部快照参与聚合（回到 39b83a3 之前行为） |
| `platform_scope=per_platform`（默认） | 品牌自然池指标仅返回 v2 快照 | 全部快照返回（回到 39b83a3 之前行为） |

综合排名（`brand_comprehensive_rank`）路径**不受影响**，仍按其独立的 `calculation_version==1` + 四元组可比性逻辑运行（该字段本就为其设计）。

### 响应字段变化

逐条路径（per_platform / 默认分页）`items[]` **不新增任何字段**，回到 39b83a3 之前的出参结构。综合排名路径的 `is_comparable` 字段保持不变。

## 代码清理

移除仅为 v2 过滤而存在的代码：

- `_BRAND_SCOPE_TREND_METRICS` 常量与 `_is_brand_scope_trend_metric` 函数（`services/dashboard.py`）
- `build_project_trends` 中 overall 路径的 `calculation_version==2` + `is_comparable==True` 条件注入

## 测试

- `test_project_trends_brand_metric_returns_all_snapshots_without_version_filter`：改写自原 `excludes_v1_snapshots`，验证逐条路径返回 v2 + v1 + legacy 三条且不挑口径、不输出 `is_comparable` 字段。
- `test_project_trends_overall_brand_metric_aggregates_all_versions`：改写自原 `filters_v1_before_aggregation`，验证 overall 路径 v1 / v2 各按 run 聚合为独立趋势点，不再按口径过滤。
- `test_project_trends_default_per_platform_unchanged_and_omits_platform_scope`：回退 `is_comparable` 断言，回到原始出参契约。
- `test_project_trends_brand_mention_rate_with_brand_id_queries_brand_snapshots`：回退 `is_comparable` 断言。
- 全量回归 `backend/tests/geo_monitoring`：1267 passed, 1 skipped。

## 已知风险

移除过滤后，**已重新分析（产生 v2 数据）的项目**，其 overall 趋势会混合 v1（全量池分母）与 v2（自然池分母）的分子分母聚合。理论上同一时间点可能出现轻微口径偏差。但：

- 绝大多数项目尚未重新分析，所有数据同口径，聚合正确。
- 该风险是 39b83a3 双样本池改造引入的过渡期问题，非 overall 聚合固有缺陷；39b83a3 之前 overall 无此过滤，长期运行未报告数据错误。
- 若后续需精确隔离 v1/v2，应由分析链路在写入时提供可靠的样本池口径标记（而非复用综合排名的 `calculation_version`），趋势层据此分组聚合。

## 生命周期 / 部署影响

无。纯查询逻辑变更，不涉及数据库结构、采集链路、配置或部署。
