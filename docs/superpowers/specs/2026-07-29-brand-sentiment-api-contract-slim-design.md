# 品牌情绪读接口契约收敛设计

## 背景

品牌情绪分析读接口已落地：`/brand-sentiment/trend` 按平台拆分日点，接受 `prompt_type`；`/brand-sentiment/phrases` 返回词云聚合但无 `answer_ids`、无分页。前端当前消费需要更精简的趋势序列，以及可分页、可下钻回答的词云列表。

`GET /answers/{answer_id}` 的 `AnswerDetailRead` 已包含并返回 `geo_answer.page_screenshot_url`，本需求不再改动该接口。

## 目标

- `trend`：去掉入参 `prompt_type`；出参按天聚合全平台为一条；每条仅含 `date`、`positive_rate`、`negative_rate`；保留 `data_scope`。
- `phrases`：去掉入参 `prompt_type`；聚合项增加 `answer_ids`；支持标准分页（`page` / `page_size` / `total`）。
- 保留 `platform_codes`、`prompt_ids` 等筛选能力（用于收窄统计范围，不影响出参形态）。
- 功能分支以 change-note 记录契约增量，不直接改总 API 文档。

## 非目标

- 不改 `answers/{answer_id}`。
- 不改 `/phrases/{normalized_phrase}/answers` 下钻接口。
- 不改提取链路、表结构、metric snapshot 写入。
- 不预聚合趋势到 `geo_metric_snapshot`。
- 不改前端。

## 决策

### 1. 实现路径：最小契约收敛

只调整 `trend` / `phrases` 的 API 入参与读模型聚合形状，复用现有 `resolve_history_scope` 与「回答去重」占比口径。不做快照表改造，不新增平行接口。

### 2. `GET /brand-sentiment/trend`

**入参**

| 参数 | 变更 |
| --- | --- |
| `project_id` | 保留，必填 |
| `start_at` / `end_at` | 保留 |
| `platform_codes` | 保留（筛选参与聚合的平台） |
| `prompt_ids` | 保留 |
| `prompt_type` | **删除** |

**出参**

```json
{
  "items": [
    {
      "date": "2026-07-29",
      "positive_rate": "0.5000",
      "negative_rate": "0.2500"
    }
  ],
  "data_scope": {}
}
```

约束：

- 同一天所有平台合并为 1 条（按 `date` 聚合）。
- 分母：当日筛选下 extraction `status=success` 的去重 `answer_id`。
- 分子：至少命中一条对应情绪短语的去重 `answer_id`；同一回答可同时计入正负。
- 比率使用 decimal 字符串；无分母返回 `null`。
- 去掉 `run_id` / `run_no` / `platform_code` / `platform_name` / 计数类字段 / `timezone`。
- 去掉「按请求平台补空点」逻辑；仅返回有可聚合 extraction（非 skipped）的日期，与现无平台筛选时的行为一致。
- `data_scope` 继续由 `scope_payload(resolve_history_scope(...))` 提供。

### 3. `GET /brand-sentiment/phrases`

**入参**

| 参数 | 变更 |
| --- | --- |
| 现有筛选（`project_id`、时间、`platform_codes`、`prompt_ids`、`sentiment`、`keyword`） | 保留 |
| `prompt_type` | **删除** |
| `page` | **新增**，默认 `1`，`ge=1` |
| `page_size` | **新增**，默认 `20`，`ge=1`，`le=100` |

**出参**

```json
{
  "items": [
    {
      "sentiment": "positive",
      "normalized_phrase": "服务好",
      "answer_count": 3,
      "raw_phrase_count": 2,
      "answer_ids": [101, 102, 103],
      "platform_breakdown": [
        { "platform_code": "deepseek", "answer_count": 2 }
      ],
      "latest_seen_at": "2026-07-29T12:00:00"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 20,
  "data_scope": {}
}
```

约束：

- 仍按 `(sentiment, normalized_phrase)` 聚合。
- `answer_ids` 为该聚合桶内去重后的回答 ID 列表；`answer_count == len(answer_ids)`。
- 排序不变：`answer_count` 降序 → `sentiment` → `normalized_phrase`。
- 先全量聚合排序，再按 `page` / `page_size` 切片；`total` 为聚合后条数。
- API 层返回结构与下钻接口一致，包含分页字段与 `data_scope`。

### 4. `GET /answers/{answer_id}`

确认现状已满足：`AnswerRead` / `AnswerDetailRead` 含 `page_screenshot_url`，`build_answer_detail_read` 经 `AnswerRead.model_validate(answer)` 输出。本需求零改动。

## 实现落点

| 文件 | 变更 |
| --- | --- |
| `backend/app/geo_monitoring/api/brand_sentiment.py` | 去掉 `trend`/`phrases` 的 `prompt_type`；`phrases` 增加分页参数 |
| `backend/app/geo_monitoring/services/brand_sentiment.py` | 调整 `get_brand_sentiment_trend`、`list_brand_sentiment_phrases` |
| `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` | 更新契约测试 |
| `docs/change-notes/brand-sentiment-api-contract-slim.md` | 记录契约增量 |

## 测试计划

- trend：同日多平台 fixture → `items` 仅 1 条；字段仅 `date`/`positive_rate`/`negative_rate`；保留 `data_scope`。
- trend：带 `platform_codes` 时只计入筛选平台，但仍按天一条。
- phrases：响应含 `answer_ids`，且与 `answer_count` 一致；含 `total`/`page`/`page_size`。
- phrases：分页切片正确（第 2 页不与第 1 页重复）。
- trend / phrases：不再接受或不再使用 `prompt_type`（测试改为不传；若框架仍传入则行为与忽略一致——本设计选择 API 层直接删除该 Query 参数）。
- 既有提取链路与下钻 answers 用例继续通过。

## 风险与兼容

- **破坏性变更**：旧前端若依赖 trend 的平台拆分字段或 `prompt_type` 筛选会失效；需前端同步。
- phrases 新增分页后，未传 `page_size` 时默认 20，可能截断原先一次返回的完整词云；前端需按 `total` 翻页或显式调大 `page_size`。
