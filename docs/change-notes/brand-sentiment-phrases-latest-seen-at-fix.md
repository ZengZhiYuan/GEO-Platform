# 品牌情绪短语 latest_seen_at 字段修复

- 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 问题与修复

`GET /api/geo-monitoring/brand-sentiment/phrases` 出参 `items[].latest_seen_at` 自 schema 重构（`ce5442a`）后恒为 `null`：新表 `BrandSentimentPhrase` 无时间戳列，重构保留输出键但丢失了计算逻辑。

修复：以 `Observation.collected_at` 为来源，按 `(sentiment, normalized_phrase)` 分组内取最大值（该短语最近一次被看到的观测采集时间）。`collected_at` 为 `null` 的观测不参与计算，组内全部为空时仍返回 `null`。

## 契约变化

- 字段语义恢复为既有契约：`items[].latest_seen_at`（ISO-8601 字符串，可能为 `null`）

## 原型影响

- 词云列表可按短语展示最近出现时间（前端可显示"最近 N 天看到"）

## 测试

- `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py::test_sentiment_phrases_latest_seen_at_is_max_collected_at`
- 回归：`backend/tests/geo_monitoring` 全量通过（1476 passed）

## 生命周期 / README / 配置 / 部署

- 无影响
