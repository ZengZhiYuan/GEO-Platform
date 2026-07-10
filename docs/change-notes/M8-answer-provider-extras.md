# 回答 provider 扩展字段变更说明（M8）

## 背景

模力指数 `GET /task/result/{taskId}/{subTaskId}` 响应包含对话原文截图、引用站点名称/图标、对话情感等字段。此前这些信息仅散落在 `raw_response_json`，未结构化落库，难以查询与展示。本次将其归一化为 `geo_answer` / `geo_answer_citation` 的结构化字段，并在响应中暴露。

## 数据库与模型变化

迁移 `geo_monitoring_0019`（`down_revision = geo_monitoring_0018`）：

- `geo_answer` 新增可空字段：
  - `page_screenshot_url`（Text）：对话原文截图 URL，取自 `data.pageScreenshot`。
  - `provider_sentiment`（String(30)）：对话整体情感，取自 `data.sentiment`，仅 `positive`/`negative`/`neutral` 落库；非法值不写结构字段但保留在 `raw_response_json`。
- `geo_answer_citation` 新增可空字段：
  - `site_name`（String(255)）：引用站点名称，取自 `site`/`siteName`（`citationList` 优先，`referenceList` 兜底）。
  - `icon_url`（Text）：站点图标 URL，取自 `icon`，兼容字符串与对象形式（`url`/`src`/`href`/`raw`），无法识别则忽略。

## 采集与分析行为

- 采集期：provider sentiment 有效且品牌为项目目标品牌时，写入 `AnswerBrandResult.sentiment`；竞品不写入，避免把目标品牌情感复制给竞品。`context_json.provider_sentiment` 行为不变。
- 完整 provider 结果继续保留在 `geo_query_task.provider_result_json` 与 `geo_answer.raw_response_json`，不作为上述结构字段的唯一查询来源。
- `raw_response_safe` 白名单补充 `sentiment`（标量）与 `icon`（citationList/referenceList，仅字符串透出，对象形式忽略以防泄漏）。

## 情感判定来源变化

- 情感（`AnswerBrandResult.sentiment`，被确定性指标 `compute_sentiment_rates` 与报告/看板读取）现由采集期 provider sentiment 提供（模力指数目标品牌）。
- 移除 Agent LLM `classify_sentiment` 分类节点及其 `SentimentOutput`/`SentimentLabel` schema 与 prompt 模板。原因：其产物 `classifications[answer_id]["sentiment"]` 为孤儿数据——`persist_results` 不持久化、`generate_insights` 不消费，仅留存 LLM 调用日志；从未写入 `AnswerBrandResult.sentiment`，对任何指标无影响。移除后无功能回归（官方 API 采集答案情感改前改后均为 neutral）。
- 保留 `classify_recommendation`（→ `agent_recommendation` → 推荐指标）不变。
- 无 provider sentiment 的答案（官方 API 采集或模力指数未返回有效值）情感留空（neutral），不兜底。

## 接口影响

- 答案详情 `GET /api/geo-monitoring/answers/{id}`：`AnswerRead`/`AnswerDetailRead` 新增 `page_screenshot_url`、`provider_sentiment`（可空）；`CitationRead` 新增 `site_name`、`icon_url`（可空）。
- 会话答案 `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers`：`items[]` 新增 `page_screenshot_url`、`provider_sentiment`；`citations[]` 新增 `site_name`、`icon_url`。
- 请求字段、错误码均无变化。新增字段均为可空，向后兼容。

## 文档同步建议

- `docs/API接口文档.md`（总文档）：集成阶段补充 `AnswerRead`/`CitationRead`/会话答案 `items[]` 的新字段说明，以及 `raw_response_safe` 模力指数白名单新增 `sentiment`/`icon`。功能分支不直接修改总文档。
- `docs/采集任务生命周期说明.md`：已在功能分支同步（6.1 写入 Answer、6.2 写入引用、6.3 品牌情感、6.5 模力指数字段映射表）。
- `docs/API测试文档.md`：本分支该文件缺失（既有漂移）；本次新增字段均有单测覆盖（见下），无额外接口契约测试需补充。
- `.env.example` / README / 部署文档：无影响。

## 测试覆盖

- `backend/tests/geo_monitoring/adapters/test_molizhishu.py`：`pageScreenshot`/`sentiment`（含非法值）/引用 `site`/`icon`（字符串与对象多字段、无法识别忽略）映射。
- `backend/tests/geo_monitoring/test_molizhishu_collection.py`：采集落库后 `geo_answer.page_screenshot_url`/`provider_sentiment`、`geo_answer_citation.site_name`/`icon_url`、目标品牌 `AnswerBrandResult.sentiment`（竞品不写入、provider 非值时不写入）断言。
- `backend/tests/geo_monitoring/test_answer_metadata.py`：`raw_response_safe` 白名单 `sentiment`/`icon` 透出与对象 icon 跳过。
