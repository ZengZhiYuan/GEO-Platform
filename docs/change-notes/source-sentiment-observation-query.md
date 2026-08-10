# 信源与品牌情感查询切换至 Observation 事实

- 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

Task 15：信源分析与品牌情感查询从 SourceStat / BrandSentimentExtraction / Answer 切到同一 `ObservationScope` 下的 `ObservationCitation` + Metric Engine（引用率）与品牌情感 outcome / presence / coverage。

## 契约变化

### 信源 `GET /projects/{project_id}/source-analysis`

- 范围解析改为 `ObservationScope`（`resolve_reader_scope`）。
- 站点 / 类型分布聚合 `ObservationCitation`（`is_citation=true`），使用冻结 `source_type`。
- KPI `citation_rate` 来自 Metric Engine，与同 scope 的 overview 口径一致；不再读 SourceStat / AnswerCitation。
- 运行中 / 完整性未通过 Run 不进入样本池。

### 信源相邻接口（Task 15 Fix1）

| 接口 | 变化 |
| --- | --- |
| `GET /projects/{project_id}/source-analysis/type-trends` | 切到 `ObservationCitation` + `ObservationScope`；显式 `run_id` 按 `Observation.collected_at` 分桶，未传按 eligible 业务日 |
| `GET /runs/{run_id}/source-urls` | 读 `ObservationCitation` under ObservationScope |
| `GET /projects/{project_id}/source-analysis/source-urls` | 同上，期间 URL 下钻 |

### 品牌情感

| 接口 | 变化 |
| --- | --- |
| `GET /brand-sentiment/overview` | **新增**：六类 outcome（positive/neutral/negative/mixed/not_mentioned/unavailable）固定 `brand_directed` 分母；presence / unavailable_rate / coverage / `data_status` / `data_scope` |
| `GET /brand-sentiment/trend` | 改为 ObservationScope + Metric Engine presence rates；支持可选 `run_id`；`require_sentiment_compatible=True` |
| `GET /brand-sentiment/phrases` | 读 `ObservationSentimentPhrase`；`answer_id` 为 Observation 12 位 ID；支持可选 `run_id` |
| `GET /brand-sentiment/phrases/{normalized_phrase}/answers` | 同上，下钻 Observation 文本 |

语义硬约束：失败进入 `unavailable`，不得改写为 `neutral`；`mixed` 同时计入正负 presence；不兼容 sentiment / metric version 的 Run 排除。

## 原型影响

- 情感页可消费 overview 六类分布与 presence；趋势仍为 `positive_rate` / `negative_rate` 字段名，分母改为 `brand_directed_valid` presence 口径。
- 信源页字段名不变；数据源与引用率口径变更。

## 测试

- Observation 回归：`test_source_*_observation`、`test_sentiment_*_observation`
- Fix1 补测：filter/pagination、reference exclusion、type-trends/urls Observation、sentiment trend daily presence、phrase answers 12-digit Observation id
- 旧 Answer/SourceStat/Extraction/AnswerCitation 种子用例已窄化 skip，并指向上述 Observation 替换

## 生命周期 / 配置

- 无 migration；无 `.env` 变更；未改总 API 文档。
