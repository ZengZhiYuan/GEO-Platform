# 品牌情绪分析后端

- 分支：`dev-feat/zzy-brand_sentiment_analysis`
- Alembic：`geo_monitoring_0026`（`geo_brand_sentiment_extraction` / `geo_brand_sentiment_phrase`）
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

对 Prompt 文案包含目标品牌名或启用别名的新 run 回答，用 Agent LLM 提取目标品牌正向/负向短语级评价词，供后续「品牌情绪分析」页面展示趋势、词云与原始问答下钻。本阶段只交付后端分析链路与 API；不补算历史、不进入报告导出、不改前端。

## 分析口径

- 分析范围以 Prompt 文案为准；回答正文不要求再次出现品牌名。
- 只提取 `positive` / `negative`；不提取中性或事实描述。
- LLM 返回空 `items` → extraction `success`，计入趋势分母，不计入正负分子。
- LLM 失败 → extraction `failed`，不影响主 run `analysis_status`。
- 同一 `answer_id + brand_id + sentiment + normalized_phrase` 只保存一次。
- 新增 metric codes：`brand_sentiment_positive_rate`、`brand_sentiment_negative_rate`（写入 `geo_metric_snapshot`，不覆盖既有确定性品牌情绪指标）。

## 接口矩阵

| 接口 | 说明 |
| --- | --- |
| `GET /api/geo-monitoring/brand-sentiment/trend` | 每天最新完成 run 的正负向占比，按平台拆分 |
| `GET /api/geo-monitoring/brand-sentiment/phrases` | 词云聚合；`answer_count` 为默认大小依据 |
| `GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/answers` | 评价词下钻原始 AI 问答 |
| `GET /api/geo-monitoring/brand-sentiment/filters` | 情绪方向枚举；项目/平台/Prompt 复用既有接口 |

通用筛选：`project_id`、`start_at` / `end_at`、`platform_codes`、`prompt_ids`、`prompt_type`；词云/下钻另支持 `sentiment`、`keyword`。

趋势分母：当前筛选下 LLM 提取成功的品牌相关回答数。分子：至少命中一个对应情绪短语的回答数；同一回答可同时计入正负。

历史范围使用 `resolve_history_scope`（daily-latest，同 Prompt 集版本）。

## LLM 契约

- template / agent：`extract_brand_sentiment_phrases`
- 输出：`items[]` 含 `sentiment`、`raw_phrase`、`normalized_phrase`、`evidence_text`、`confidence`

## 测试

- `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
  - Prompt 品牌名/启用别名命中与未命中跳过
  - 成功提取、空 items、LLM 失败隔离
  - 同回答归一短语去重
  - 趋势 daily-latest + 平台拆分
  - 词云与 answers 下钻、filters

## 不做范围

- 历史补算、报告导出、前端页面/路由/组件/图表
- 用 LLM 结果覆盖既有确定性品牌指标
- 改变主 run 成功/失败/`partial_success` 判定
