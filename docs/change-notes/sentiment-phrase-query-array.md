# 评价词下钻与来源接口改为 Query 数组入参

日期：2026-11-04
分支：`dev-feat/zzy-evaluation_word_citation_traceability`
范围：监测域品牌情绪分析读取接口；只改契约与取数条件，不改解析、统计口径、迁移、配置或部署。

## 1. 契约变化

原先放在 Path 中的单个 `normalized_phrase` 改为 Query 数组 `normalized_phrase`（必填，可重复传多个）：

| 原路径 | 新路径 |
| --- | --- |
| `GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/answers` | `GET /api/geo-monitoring/brand-sentiment/phrases/answers` |
| `GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/sources` | `GET /api/geo-monitoring/brand-sentiment/phrases/sources` |
| `GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/sources/summary` | `GET /api/geo-monitoring/brand-sentiment/phrases/sources/summary` |

- 兼容前缀 `/api/v1/geo-monitoring/...` 同步生效。
- 示例：`GET /api/geo-monitoring/brand-sentiment/phrases/sources?project_id=1&normalized_phrase=很好&normalized_phrase=推荐`。
- `normalized_phrase` 缺失或为空数组返回项目统一 `code=422`；值按 URL 解码、去空白、去重后取并集。
- 其他筛选（`run_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`、`prompt_type`、`sentiment`、`keyword`、`page`、`page_size`）与响应字段不变。

## 2. 多词口径

- `answers`：返回命中所选评价词的明细行，`items[].normalized_phrase` 区分来源短语；分页在合并结果上切片。
- `sources`：按 URL 跨词聚合；`phrase_count` 为命中该 URL 的去重评价词事实数，`answer_count` 为去重 Observation 数。
- `sources/summary`：各状态计数、`source_phrase_count`、`source_article_count`、`answer_count` 均按所选评价词并集汇总，`coverage_rate` 口径不变。
- 旧 Path 接口已移除，不保留并行别名；前端需同步切换到新路径与 Query 数组。

## 3. 原型与文档影响

- 原型页面「评价词下钻」「来源文章分析」的请求方式需同步调整；页面交互与展示字段不变。
- 已更新 `docs/geo-monitor/来源文章分析前端对接接口文档.md`。
- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 属监测侧总文档，按仓库规则留待 `test`/指定集成分支依据本 change-note 同步。

## 4. 测试与验证

- 更新 `backend/tests/geo_monitoring/test_sentiment_source_api.py`、`backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` 的路径与参数。
- 新增多词用例：`answers` 合并明细、`sources` 跨词聚合、`summary` 并集覆盖率和缺失参数 `code=422`。
- 执行：`backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_sentiment_source_api.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py backend/tests/test_api_contract.py`。

## 5. 生命周期、配置与部署影响

- 无迁移、无新增配置、无 Worker/队列/OSS 变化。
- 仅 API 契约变化，随常规应用发布生效；回滚需同时回滚前端调用。
