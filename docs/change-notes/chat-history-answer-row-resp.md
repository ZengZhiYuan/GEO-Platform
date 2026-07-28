# AI 对话记录主表改为回答粒度出参

## 变更摘要

`GET /projects/{project_id}/conversation-questions`（及同筛选条件的 `/export`）主表由「按问题聚合」改为「一行 = 一条平台回答」，对齐新原型列：AI 平台 / 端点、意图、核心词、问题内容、监测时间、是否提及品牌、情绪倾向。

## 契约变化

### `GET .../conversation-questions`

- **行粒度**：`items[]` 从 `(run_id × prompt_id)` 聚合行改为 Answer 行。
- **有效行过滤**：仅 `QueryTask.status=success` 且 `normalized_text` 去空白后非空的回答（与指标 `is_valid_answer` 对齐）；失败任务 / 空正文不进入主表与导出。
- **出参 `items[]` 新字段**（`ConversationRecordRead`）：
  - `answer_id` / `run_id` / `run_no`
  - `platform_code` / `platform_name` / `endpoint_type` / `endpoint_type_label`（`网页`/`手机`）/ `logo_url`
  - `prompt_id` / `prompt_text` / `prompt_type` / `prompt_type_label`
  - `core_keyword_id` / `core_keyword`
  - `collected_at`（监测时间）
  - `is_brand_mentioned`（目标品牌是否在该回答中被提及）
  - `sentiment`（`positive`/`neutral`/`negative`/`mixed`；未提及时为 `null`）
- **移除主表聚合指标**：`valid_answer_count`、`visibility_rate`、`mention_count`、`average_rank`、`top*_rate`、`share_of_voice`、情感率计数、`platform_metrics`、`contains_brand`、`conversation_at` 等不再出现在主表 `items[]`。
- **筛选 / 分流口径不变**：无 `run_id` 无时间为全历史；有时间为 `daily_latest`；传 `run_id` 为单 Run。排序改为 `collected_at` 倒序、`answer_id` 倒序。
- **缓存**：canonical params 增加 `shape=answer_row_v1`，避免旧聚合缓存命中。

### 前端展示映射（建议）

| 字段 | 展示 |
| --- | --- |
| `platform_name` + `endpoint_type_label` | 如「豆包 / 网页」 |
| `prompt_type_label` | 字典标签（如「品牌情绪」）；原型「…类」可由前端追加「类」 |
| `logo_url` | 可空；空时用 `GET /platform-endpoints` 图标兜底 |
| `is_brand_mentioned` | true→是 / false→否 |
| `sentiment` | positive→正面，neutral→中性，negative→负面，mixed→褒贬不一，null→— |

### 「查看回答」推荐路径

1. 主表行取 `answer_id`（及翻页用的相邻行 `answer_id`）。
2. 详情调用：`GET /api/geo-monitoring/answers/{answer_id}`。
3. 若仍需「同一问题下各平台回答」列表，可继续用  
   `GET /projects/{project_id}/conversation-questions/{prompt_id}/answers`（契约未改；请带行内 `run_id`）。

### `GET .../conversation-questions/export`

导出列改为：

`AI平台` / `端点` / `意图` / `核心词` / `问题内容` / `监测时间` / `是否提及品牌` / `情绪倾向`

导出范围与主表相同（含有效回答过滤）。

### Dashboard `recent_questions`

仍走内部 `list_conversation_question_aggregates`（问题聚合），大盘预览契约不变。

### 未改接口

- `.../answers`、`.../evaluation-tags` 契约不变。

## 原型影响

- AI 对话记录页可直接用主表字段渲染表格；「查看回答」用 `answer_id` 调答案详情。
- 数据大盘「AI对话记录」预览继续用 `recent_questions` 聚合字段。

## 测试

- `backend/tests/geo_monitoring/test_conversations_api.py`
- `backend/tests/geo_monitoring/test_answer_export_api.py`

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md` §16.1 / §16.4
- `docs/原型功能_API映射整合精简版.md` §8
- `docs/change-notes/_integration-log.md`
