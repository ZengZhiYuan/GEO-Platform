# 品牌情绪读接口契约收敛

- 分支：`dev-feat/zzy-update_sentiment_logic`
- Spec：`docs/superpowers/specs/2026-07-29-brand-sentiment-api-contract-slim-design.md`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 契约变化

### `GET /api/geo-monitoring/brand-sentiment/trend`

- 删除入参 `prompt_type`
- 保留 `project_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`
- 出参 `items[]` 按天聚合全平台，每天仅一条
- 每条字段仅：`date`、`positive_rate`、`negative_rate`（decimal 字符串；无分母 `null`）
- 保留 `data_scope`

### `GET /api/geo-monitoring/brand-sentiment/phrases`

- 删除入参 `prompt_type`
- 新增 `page`（默认 1）、`page_size`（默认 20，最大 100）
- 聚合项新增 `answer_ids: int[]`（去重排序，与 `answer_count` 一致）
- 出参增加 `total` / `page` / `page_size`，保留 `data_scope`

### `GET /api/geo-monitoring/answers/{answer_id}`

- 无改动（已返回 `page_screenshot_url`）

## 原型影响

- 品牌情绪趋势图改为单序列（不再分平台）
- 词云列表需按分页拉取；可用 `answer_ids` 跳转回答详情

## 测试

- `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

## 生命周期 / README / 配置 / 部署

- 无影响
