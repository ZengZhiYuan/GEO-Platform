# brand_top1/3/10 提及率新增品牌维度快照

**分支：** `dev-fix/wzx-ai-questions-refactor`

## 背景

`brand_top1_mention_rate` / `brand_top3_mention_rate` / `brand_top10_mention_rate` 三个指标此前**仅在平台级（`brand_id=NULL`）落库**，代表目标品牌（target brand）的 Top N 率。趋势接口 `GET /projects/{project_id}/trends` 传 `brand_id` / `brand_ids` 查这三个指标时返回空，无法支持「指定品牌 / 多品牌对比」的 Top N 率趋势。

本次改动让每个品牌（目标 + 竞品）在分析时各自计算并写入一条 `brand_id` 非空的 Top N 率快照，使趋势接口支持品牌维度查询。

## 接口变化

### URL

不变：

```http
GET /api/geo-monitoring/projects/{project_id}/trends
GET /api/v1/geo-monitoring/projects/{project_id}/trends
```

### 行为变化

| metric_code | 改造前 | 改造后 |
| --- | --- | --- |
| `brand_top1_mention_rate` | 仅平台级（`brand_id=NULL`） | 平台级 + 品牌维度（每品牌一条 `brand_id` 非空快照） |
| `brand_top3_mention_rate` | 仅平台级 | 平台级 + 品牌维度 |
| `brand_top10_mention_rate` | 仅平台级 | 平台级 + 品牌维度 |

传 `brand_id` / `brand_ids` 查询这三个指标时，改造前返回空，改造后返回对应品牌的趋势序列。平台级行为不变。

查询层（`services/dashboard.py`）**零改动**：品牌维度查询条件与整体聚合 GROUP BY 已天然支持 `brand_id` 分组，新增快照行被自动命中；三个指标不在 `_OVERALL_UNSUPPORTED_METRICS` / `_OVERALL_DECIMAL_RATIO_METRICS` / `_OVERALL_SUM_COUNT_METRICS` 中，走通用比率聚合分支。

### 响应字段变化

无新增字段。`items[]` 结构与现有品牌维度快照一致（`numerator` / `denominator` / `metric_value` / `brand_id` 等）。

## 口径

- **竞品品牌 Top N 率分母沿用自然样本池（`organic_brand`）**，与目标品牌平台级口径一致，保证可比性。
- 计算复用 `compute_brand_rank_rate`（`analysis/metrics.py`），在 `compute_brand_metrics_rows`（`analysis/brands.py`）的品牌循环内按 `brand.brand_id` 各算一次。
- 落库复用 `_upsert_metric_snapshots`（`agents/nodes.py`）品牌维度循环的 RateMetric 分支，`metric_scope=organic_brand`，`completeness_rate=metrics.brand_visibility.rate`，与平台级 Top N 快照完全一致。

## 改动文件

- `backend/app/geo_monitoring/analysis/dto.py`：`BrandMetricsRow` 新增 `brand_top1_mention_rate` / `brand_top3_mention_rate` / `brand_top10_mention_rate` 三个 `RateMetric` 必填字段。
- `backend/app/geo_monitoring/analysis/brands.py`：`compute_brand_metrics_rows` 品牌循环内补算三个 Top N 率并注入构造；新增 `compute_brand_rank_rate` import。
- `backend/app/geo_monitoring/agents/nodes.py`：
  - `_upsert_metric_snapshots` 的 `brand_metric_rows` 字典追加三条（落入现有 RateMetric 分支，零新增分支）。
  - `_deserialize_platform_metrics` 的 `BrandMetricsRow` 反序列化补三个字段（容错 `row.get(...) or empty_rate`，兼容缺字段的旧 state dict）。

## 数据影响

- **历史数据不回刷**（明确决策）：存量 run 不会补写品牌维度 Top N 率快照。改造前完成分析的 run，查指定品牌 Top N 率趋势仍为空；改造后新分析的 run 起才有品牌维度曲线。
- 无数据库结构变化（`geo_metric_snapshot` 表无新列），无需 Alembic migration。
- 快照行数增长：每平台每 run 每品牌多 3 行 Top N 率快照，量级可控。

## 测试

- `test_compute_brand_metrics_rows_expose_per_brand_topn_mention_rates`（`analysis/test_metrics.py`）：验证目标品牌与竞品品牌各自的 Top1/3/10 率计算正确，竞品分母沿用自然池。
- `test_project_trends_top_mention_rates_with_brand_id_queries_brand_snapshots`（`test_dashboard_api.py`）：验证三个指标传 `brand_id` 查询返回对应品牌的趋势行。
- 现有平台级 Top N 值断言、快照完整性、报告渲染、collection_contract、molizhishu 回归均不受影响（无字段集 / 计数断言依赖）。

## 生命周期 / 部署影响

无。无数据库结构变化、无配置项变化、无采集链路改动、无部署调整。重新分析即可产出新品牌维度快照。

## 总文档同步

`docs/API接口文档.md` §15.3 趋势接口的 `metric_code` 说明（把 `brand_top1/3/10_mention_rate` 从「平台级编码」补注为「平台级 + 品牌维度」）与 `docs/原型功能_API映射整合精简版.md` 的 Top1/3/10 趋势图示例（补 `brand_id` 用法）由集成分支依据本 change-note 同步，功能分支不直接修改总文档。
