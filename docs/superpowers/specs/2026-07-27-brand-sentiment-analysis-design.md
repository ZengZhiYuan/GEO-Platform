# 品牌情绪分析功能设计

## 背景

GEO-Platform 现有监测链路已经按 `Prompt × Platform` 采集 AI 回答，并计算品牌可见度、排名、平台情绪等指标。新功能需要进一步从品牌相关 prompt 的 AI 回答中提取目标品牌的正向和负向评价短语，用于品牌情绪趋势、词云聚合和原始问答下钻。

第一版只开发后端分析链路与后端 API，为后续“品牌情绪分析”页面提供数据能力；本阶段不开发前端页面，不补算历史数据，不进入 Markdown / HTML / PDF 报告导出。

## 已确认口径

- 分析范围以 Prompt 文案为准：Prompt 文案包含目标品牌名或任一启用的目标品牌别名时，该 Prompt 下的新 run 回答进入分析。
- 回答正文不要求再次出现目标品牌名；回答可以用“它”“该项目”“这场演出”等方式指代品牌。
- 只提取正向和负向短语，不提取中性或事实描述短语。
- 评价词颗粒度为短语级，例如“视觉冲击力强”“价格偏高”。
- 使用 Agent LLM 结构化提取，不使用规则词典兜底生成结果。
- LLM 失败不影响主监测 run 状态，只记录单条回答的提取失败。
- 历史数据不补算，只分析功能上线后的新 run。
- 词云大小按回答命中次数计算；同一回答内同一归一短语重复出现只计一次。
- 保留 LLM 提取的原始短语，同时使用 `normalized_phrase` 做聚合展示。
- 点击评价词后，可以查询所有出现该评价词的原始 AI 问答记录。

## 数据流

```text
Prompt + Answer
  -> 判断 prompt 是否包含目标品牌/别名
  -> Agent LLM 提取短语级正/负评价词
  -> 写入回答级提取状态
  -> 写入评价词明细
  -> 聚合品牌情绪趋势指标
  -> API 返回趋势、词云、原始问答下钻
```

分析链路应接入现有 run 分析流程。评价词提取属于增强分析结果，不应覆盖现有确定性品牌指标，也不应改变主 run 的成功、失败或 partial_success 判定。

## 数据模型

### 评价词明细

新增表建议命名为 `geo_brand_sentiment_phrase`，用于保存可追溯的短语明细。

主要字段：

- `id`
- `project_id`
- `run_id`
- `answer_id`
- `prompt_id`
- `platform_code`
- `brand_id`
- `sentiment`: `positive` 或 `negative`
- `raw_phrase`
- `normalized_phrase`
- `evidence_text`
- `confidence`
- `extraction_model_provider`
- `extraction_model_name`
- `created_at`
- `updated_at`

建议唯一或去重口径为同一 `answer_id + brand_id + sentiment + normalized_phrase` 只保存一次，避免同一回答重复短语放大词云计数。

### 回答级提取状态

新增表建议命名为 `geo_brand_sentiment_extraction`，用于区分“成功但无短语”“失败”“跳过”。

主要字段：

- `id`
- `project_id`
- `run_id`
- `answer_id`
- `prompt_id`
- `platform_code`
- `brand_id`
- `status`: `success`、`failed`、`skipped`
- `matched_alias`
- `positive_phrase_count`
- `negative_phrase_count`
- `error_message`
- `started_at`
- `finished_at`
- `created_at`
- `updated_at`

趋势分母只统计 `status = success` 的回答。LLM 返回空 `items` 时状态仍为 `success`，并计入趋势分母。

### 趋势指标

复用现有 `geo_metric_snapshot` 存储趋势指标，新增 metric codes：

- `brand_sentiment_positive_rate`
- `brand_sentiment_negative_rate`

每个趋势点按每天最新完成 run 计算，并按平台分别写入或查询。`metric_json` 建议包含：

- `evaluable_answer_count`
- `positive_answer_count`
- `negative_answer_count`
- `extraction_failed_count`
- `prompt_ids`
- `prompt_type_filter`
- `daily_latest_run`

## LLM 提取契约

新增 Agent LLM 结构化任务建议命名为 `extract_brand_sentiment_phrases`。

输入包含：

- 目标品牌名
- 启用别名
- Prompt 文案
- Prompt 类型
- 平台 code
- AI 回答正文

输出结构：

```json
{
  "items": [
    {
      "sentiment": "positive",
      "raw_phrase": "视觉冲击力极强",
      "normalized_phrase": "视觉冲击力强",
      "evidence_text": "这场演出的视觉冲击力极强，舞台效果很震撼",
      "confidence": 0.92
    }
  ]
}
```

约束：

- `sentiment` 只能是 `positive` 或 `negative`。
- `raw_phrase` 和 `normalized_phrase` 必须是短语级，不返回单字词。
- `evidence_text` 必须来自回答原文。
- 只抽取回答中明确表达的目标品牌评价。
- 不抽取事实描述。
- 不抽取竞品评价。
- 不基于常识或模型知识补充回答外的评价。
- 没有正负评价时返回空 `items`，提取状态为 `success`。
- LLM 调用失败或输出不合法时，提取状态为 `failed`。

## API 设计

新增接口建议放在 `/api/geo-monitoring/brand-sentiment` 下，普通响应继续使用项目统一 envelope。

### `GET /trend`

返回每天最新 run 的品牌正负向情绪占比，支持：

- `project_id`
- `start_at`
- `end_at`
- `platform_codes`
- `prompt_ids`
- `prompt_type`

返回数据按日期、平台和情绪方向组织。正负向占比的分母为该 run、该平台、当前筛选条件下 LLM 提取成功的品牌相关回答数；分子为至少命中一个对应情绪短语的回答数。同一回答可同时计入正向和负向。

### `GET /phrases`

返回词云数据，支持：

- `project_id`
- `start_at`
- `end_at`
- `platform_codes`
- `prompt_ids`
- `prompt_type`
- `sentiment`
- `keyword`

返回字段建议包含：

- `sentiment`
- `normalized_phrase`
- `answer_count`
- `raw_phrase_count`
- `platform_breakdown`
- `latest_seen_at`

`answer_count` 是词云大小的默认依据。

### `GET /phrases/{normalized_phrase}/answers`

返回点击评价词后的原始 AI 问答记录列表，继承 `/phrases` 的筛选条件，并追加：

- `normalized_phrase`
- `sentiment`

返回字段建议包含：

- `run_id`
- `run_no`
- `run_completed_at`
- `platform_code`
- `platform_name`
- `prompt_id`
- `prompt_text`
- `prompt_type`
- `answer_id`
- `answer_text`
- `raw_phrase`
- `normalized_phrase`
- `evidence_text`
- `sentiment`
- `confidence`

### `GET /filters`

可新增筛选项接口，也可复用现有项目、平台、Prompt 和 Prompt 类型接口。页面需要的筛选项包括：

- 项目
- 时间范围
- 平台多选
- Prompt 多选
- Prompt 类型
- 情绪方向
- 短语搜索

## 前端页面边界

本阶段不开发前端页面、路由、组件或可视化图表，只提供后端 API 数据能力。后续前端“品牌情绪分析”页面可基于本 spec 中的 API 实现：

- 顶部筛选区：项目、时间范围、平台多选、Prompt 多选、Prompt 类型、情绪方向、短语搜索。
- 品牌正负向情绪趋势：单图多平台对比，展示每天最新 run 的正向占比和负向占比。
- 品牌情绪词：正向/负向切换词云，短语大小按回答命中次数展示。
- 下钻抽屉或列表：点击词云短语后展示出现该评价词的原始 AI 问答记录。

后端接口需要返回前端实现这些交互所需的数据，包括空结果、`extraction_failed_count` 和 `evaluable_answer_count` 等数据完整性字段。

## 验证计划

后端测试覆盖：

- Prompt 文案命中目标品牌时进入分析。
- Prompt 文案命中启用别名时进入分析。
- Prompt 文案不命中目标品牌或别名时跳过。
- LLM 成功返回正向短语。
- LLM 成功返回负向短语。
- LLM 返回空 `items` 时计入分母但不计入正负分子。
- LLM 失败时记录失败，不影响 run 状态。
- 同一回答同一 `normalized_phrase + sentiment` 只计一次。
- 每天多次 run 时只取当天最新完成 run。
- 趋势按平台拆分。
- 词云按回答命中次数排序。
- 点击短语可以查到原始 AI 问答记录。

## 不做范围

- 不补算历史数据。
- 不进入 Markdown / HTML / PDF 报告导出。
- 不开发前端页面、路由、组件、词云图或趋势图。
- 不提取中性或事实描述短语。
- 不提取竞品评价词。
- 不用 LLM 结果覆盖已有确定性品牌指标。
- 不改变主 run 状态判定。
