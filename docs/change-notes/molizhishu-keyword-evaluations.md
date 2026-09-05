# 模力指数 keywordEvaluations 接管品牌评价词

## 契约变化

- `collection_source=molizhishu` 的目标品牌评价词权威来源改为 Provider
  `data.keywordEvaluations`，分析阶段不再为该来源调用
  `template_key=extract_brand_sentiment_phrases`（零评价词 LLM 调用、零费用）。
- `keywordEvaluations[].keyword` / `nature` / `context` 分别映射到
  `BrandSentimentPhrase` 的 `raw_phrase`+`normalized_phrase` / `sentiment` /
  `evidence_text`；`keyword` 不要求是 `context` 的精确子串，但完整 `context`
  必须是回答原文子串。
- Provider 评价词 `confidence` 为 `null`；`extraction_model_provider` 为
  `molizhishu`，`extraction_model_name` 为 `null`；不合成置信度与模型标识。
- `GET /brand-sentiment/filters` 的 `sentiments[]` 增加
  `{"value": "neutral", "label": "中性"}`。
- `GET /brand-sentiment/phrases` 与 `GET /brand-sentiment/phrases/{normalized_phrase}/answers`
  的 `sentiment` 入参支持 `positive`、`negative`、`neutral`；默认不筛选时词云返回
  三种情感方向。
- 下钻 `answers` 的 `confidence` 出参由必有 decimal 字符串改为 `string | null`：
  Provider 项返回 `null`，LLM 项继续返回实际置信度字符串。
- `provider_sentiment` 文档语义修正为模力指数针对 `monitorKeywords` 返回的本品情感，
  不再是“无品牌指向的回答整体情感”。

## 失败与兼容

- 字段缺失、外层类型非法、非空数组全部非法、空数组且无合法 `provider_sentiment`
  时情感分析不可用：短语清空、`sentiment_label=NULL`，状态分别为
  `failed/provider_keyword_evaluations_unavailable` 或
  `failed/provider_keyword_evaluations_invalid`；任何不可用路径都不回退评价词 LLM。
- `keywordEvaluations=[]` 且 `provider_sentiment` 合法（positive/negative/neutral）时
  短语为空、标签采用 Provider 值，整体 `success`。
- 只处理 `RunBrandScope.brand_role='target'` 的品牌：目标品牌未提及写
  `skipped/brand_not_mentioned`，范围缺失写 `skipped/scope_missing`，竞品与
  Provider-only 品牌写 `skipped/provider_target_only`；重跑清除旧目标及竞品 LLM
  短语、置 `sentiment_label=NULL`，不残留旧来源事实。
- sentiment analysis version 升级为 `2`（`CURRENT_SENTIMENT_ANALYSIS_VERSION`），
  `extraction_version`、`ObservationBrand.analysis_version`、sentiment
  `ObservationAnalysisState.analysis_version` 一致；读侧
  `require_sentiment_compatible=True` 保证新旧口径不进入同一兼容 cohort，
  ObservationScope 已按 `collection_source` 隔离 cohort。
- 不从历史 `raw_response_json` 回退解析评价列表，不自动回填历史数据；升级前历史
  回答在结构化列（`geo_observation.provider_keyword_evaluations_json`）为空时保持
  不可用。
- `sentiment_job_count` 继续表示处理的品牌级任务数；新增
  `sentiment_llm_call_count` 表示真实评价词 LLM 调用数，两者分离。

## 原型影响

- 评价词词云与下钻新增中性项；filters 提供 neutral 筛选项。
- 趋势不增加中性序列：`trend` 仍只返回 `positive_rate` / `negative_rate`。
- overview 六类 outcome 分母与既有 Metric Engine 口径不变。
- 不把 `keywordEvaluations` 复制到 `raw_response_safe`，前端继续读标准品牌情感接口。

## 验证

以下命令均在本功能分支实际执行并通过（SQLite / mock HTTP / Stub broker / Fake LLM，
无真实 Provider 或付费 LLM 请求）：

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_molizhishu_keyword_evaluations_migration.py backend\tests\test_migration_baseline.py`（39 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\adapters\test_molizhishu.py -k "keyword_evaluations"`（6 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_collection.py -k "keyword_evaluations or screenshot_sentiment"`（4 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_callback.py -k "keyword_evaluations or completed_callback"`（2 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_provider_batch.py -k "final_sweep"`（4 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py`（56 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analysis_write_guard.py`（sentiment 相关 passed）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_graph.py`（passed，含 molizhishu 零 sentiment LLM 用例）
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_optimization_reason_evidence.py backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py`（37 passed）
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`（唯一 head `geo_monitoring_0059`）
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade geo_monitoring_0058:head --sql`（离线 DDL 含新 JSON 列与 `DROP NOT NULL`，无历史数据更新；完整 `upgrade head --sql` 受历史 0058 数据迁移既定限制，不作为本功能验收）

## 生命周期、配置与部署影响

- 新增 Alembic migration `geo_monitoring_0059`：`geo_observation` 增加可空 JSON
  `provider_keyword_evaluations_json`；`geo_brand_sentiment_phrase.confidence` 放宽为
  可空；不扫描历史 `raw_response_json`，不更新历史行。
- 发布顺序：先备份数据库与报告目录并执行 Alembic upgrade，再同步部署 API / worker /
  scheduler（避免不同情感分析版本并行处理）。
- 仅新采集和人工强制重跑的历史 Run 应用新逻辑；不运行自动回填。
- 无新增配置或密钥；`MIN_SENTIMENT_PHRASE_CONFIDENCE` 继续只作用于 LLM 路径。
- 应用回滚不自动 downgrade 数据库（0059 `downgrade()` 拒绝）；新 Provider 行允许
  `confidence=NULL`，回滚前恢复发布前备份，必要时按受影响 Run 人工重跑旧 LLM 逻辑。
- 空库全量建表 SQL `scripts/init_geo_monitoring.sql` 已同步新列与可空置信度。
