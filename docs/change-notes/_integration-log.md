# 文档集成记录

本文件记录哪些 `docs/change-notes/<Task编号>-<short-topic>.md` 片段已经同步到总文档。

总文档包括：

- `docs/API接口文档.md`
- `docs/原型功能_API映射整合精简版.md`

## 使用规则

1. 功能分支提交自己的变更片段，不直接修改两个总文档。
2. `main` 集成阶段或指定文档集成分支根据已合入代码和变更片段更新两个总文档。
3. 总文档更新完成后，在下表追加一行记录；不需要回写每个 Task 片段。
4. 发布前检查所有已合入 Task 是否都已出现在本表中。

## 集成记录

| 集成日期 | Task | 变更片段 | 已同步总文档 | 集成提交 / 备注 |
| --- | --- | --- | --- | --- |
| 2026-07-07 | scheduler-default-project-schedules | `docs/change-notes/scheduler-default-project-schedules.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步默认周一/周四调度、运行中 Run 跳过规则与 `GET /projects/{project_id}/schedule-execution-logs` |
| 2026-07-07 | P0-2 | `docs/change-notes/P0-2-questions-grouped.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 AI 生成监测问题 `limit` 新语义、1–10 上限、`groups` 响应与前端分组展示建议 |
| 2026-07-07 | agent-llm-retry-control | `docs/change-notes/agent-llm-retry-control.md` | `docs/API接口文档.md` | 同步 `AI_GENERATION_MAX_ATTEMPTS` 与前台 AI 生成辅助重试口径 |
| 2026-07-07 | pdf-dual-failure-font-chromium-fix | `docs/change-notes/pdf-dual-failure-font-chromium-fix.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 接口契约无变更；同步 PDF 运行说明为未显式配置 Chromium 路径时使用 Playwright headless shell |
| 2026-07-07 | report-storage-volume-permissions | `docs/change-notes/report-storage-volume-permissions.md` | 无总文档契约变更（已确认） | 报告生成接口路径、入参、响应与错误码不变；运行部署说明已在对应分支处理 |
| 2026-07-07 | prompt-library-sampling-test-isolation | `docs/change-notes/prompt-library-sampling-test-isolation.md` | 无总文档影响（test-only，已确认） | 仅测试隔离修复，不涉及接口、Schema、原型页面或字段口径 |
| 2026-07-09 | M8-answer-provider-extras | `docs/change-notes/M8-answer-provider-extras.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `AnswerRead`/`AnswerDetailRead` 新增 `page_screenshot_url`/`provider_sentiment`、`CitationRead` 新增 `site_name`/`icon_url`、会话答案 `items[]` 同步、`raw_response_safe` 模力指数白名单补 `sentiment`/`icon`；原型 §8.4/§8.5 回答详情字段 |
| 2026-07-09 | M8-answer-reasoning | `docs/change-notes/M8-answer-reasoning.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `AnswerDetailRead` 新增 `reasoning_summary`/`reasoning_content`、`reasoning_text` 优先取完整推理记录说明、会话答案仅返回 `reasoning_summary`（不返回完整 `reasoning_content`）；原型 §8.4/§8.5 |
| 2026-07-09 | M-provider-batch-rectangular-chunking | `docs/change-notes/M-provider-batch-rectangular-chunking.md` | 无总文档契约变更（已确认） | 批量拆批改为完整 prompt×platform 矩形；接口/字段/错误码不变，仅行为修复 |
| 2026-07-09 | M-provider-batch-final-sweep | `docs/change-notes/M-provider-batch-final-sweep.md` | 无总文档契约变更（已确认） | 轮询上限 final sweep + 晚到结果恢复；callback `outcome` 取值与错误码不变 |
| 2026-07-09 | P0-4 | `docs/change-notes/P0-4-source-type-trends.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 新增 `GET /projects/{project_id}/source-analysis/type-trends`（API §17.2，原导出 CSV 顺延为 §17.3）；原型新增 §9.7 + §1 信源类型分布趋势 |
| 2026-07-09 | P-core-keyword-questions | `docs/change-notes/P-core-keyword-questions.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | `ai/questions:generate`（全局 §8.3.3 / 项目域 §8.3.6）入参新增 `question_mode`/`core_keyword`，`brand_name` 改为条件必填；原型 §5.3 核心词模式说明 |
| 2026-07-09 | ai-generation-enable-thinking | `docs/change-notes/ai-generation-enable-thinking.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 6 个 AI 生成接口（品牌词/竞品/监测问题 × 全局/项目域）入参新增 `enable_thinking`（默认 `false`），§8.3 新增深度思考说明；原型 §5.3 |
| 2026-07-09 | report-modules-enhancement | `docs/change-notes/report-modules-enhancement.md` | 无总文档契约变更（已确认） | 报告 9 模块渲染增强；`/runs/{id}/reports`、`/reports/{id}/download`、`/preview` 契约不变，无字段变化 |
| 2026-07-09 | report-export-fixes | `docs/change-notes/report-export-fixes.md` | 无总文档契约变更（已确认） | 报告导出 4 项渲染修复（GEO 得分口径统一、梯队文案、Top5、排名去 `#`）；接口契约与表结构不变 |
| 2026-07-09 | analysis-reliability-dashboard-non-null | `docs/change-notes/analysis-reliability-dashboard-non-null.md` | 无总文档契约变更（已确认） | 分析可靠性修复；HTTP 接口字段/错误码不变，仅新增 `ANALYSIS_STALE_SECONDS`/`ANALYSIS_MAX_AUTO_RETRIES` 配置与 `run.result_json.analysis_runtime` 审计字段（属 `.env`/非总文档） |
| 2026-07-09 | stop-monitoring-molizhishu | `docs/change-notes/stop-monitoring-molizhishu.md` | `docs/API接口文档.md` | 新增 `POST /runs/{run_id}/stop-monitoring`（API §11.9）。**注意错误码复用：** 该接口返回 `40903`（不在采集阶段）/`40904`（非模力指数），与既有 `40904`（调度名称重复、答案写入冲突）含义重叠，已在附录 A 标注多场景复用；**建议后续为停止监测分配独立错误码**。后续 2026-07-17 已同步原型运行操作入口；删除项目场景已废弃 `40903` |
| 2026-07-17 | run-collection-progress-endpoint | `docs/change-notes/run-collection-progress-endpoint.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 新增轻量轮询接口 `GET /runs/{run_id}/progress`，同步 5 字段响应、只读边界、错误码与原型运行中轮询建议 |
| 2026-07-17 | nacos-config-center | `docs/change-notes/nacos-config-center.md` | 无总文档影响（已确认） | Nacos 配置中心接入影响运行配置、ready 探针和部署说明；无业务 API、Schema、页面调用或字段契约变化 |
| 2026-07-17 | M-provider-brand-rankings | `docs/change-notes/M-provider-brand-rankings.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步模力指数结构化品牌排名口径、新增 `GET /provider-brand-rankings` 与 `/provider-brand-rankings/trends`、竞品分析 `rank_source` 与 provider 排名页面建议 |
| 2026-07-17 | M8-citation-persistence | `docs/change-notes/M8-citation-persistence.md` | `docs/API接口文档.md` | 同步模力指数仅 completed 落库、`citation_no` 优先上游正整数 `index` 且不保证连续；引用持久化字段结构不变 |
| 2026-07-17 | PA-source-name-from-site-name | `docs/change-notes/PA-source-name-from-site-name.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步信源矩阵 `sites[].source_name` 优先使用采集引用 `site_name` 的展示口径 |
| 2026-07-17 | page-analytics-trends-per-platform-dedupe | `docs/change-notes/page-analytics-trends-per-platform-dedupe.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `/trends` 新增 `platform_codes`（overall 部分平台加权聚合）、品牌维度 per_platform 同日快照去重、排除问题级快照与错误码 `40065` |
| 2026-07-17 | M8-citation-list-only | `docs/change-notes/M8-citation-list-only.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步模力指数结构化引用仅使用 `citationList`，`referenceList` 不再回退生成引用行；信源分析与对话详情在仅有 `referenceList` 时返回空引用 |
| 2026-07-17 | M-molizhishu-submit-context | `docs/change-notes/M-molizhishu-submit-context.md` | 无总文档契约变更（已确认） | 模力指数提交 payload 补充目标品牌、别名和竞品上下文；内部 `/runs`、`projects:setup` 入参与响应、错误码不变 |
| 2026-07-17 | M-orphan-citation-markers | `docs/change-notes/M-orphan-citation-markers.md` | 无总文档契约变更（已确认） | 新采集答案落库时清理无对应引用行的正文孤儿引用标记；接口字段结构不变 |
| 2026-07-17 | conversation-answer-brand-rank | `docs/change-notes/conversation-answer-brand-rank.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `GET /conversation-questions/{prompt_id}/answers` 的 `brand_results[]` 新增 `rank`、`rank_source`、`rank_source_detail`、`rank_conflict` |
| 2026-07-17 | conversation-questions-export-format | `docs/change-notes/conversation-questions-export-format.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `conversation-questions/export` 新增 `format=csv|xlsx`、XLSX Content-Type/文件名/样式与导出列口径 |
| 2026-07-17 | PA-brand-mention-overlap-dedup | `docs/change-notes/PA-brand-mention-overlap-dedup.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步同一品牌内重叠命中去重后的 `mention_count` / `first_position` 口径；不同品牌互不去重 |
| 2026-07-17 | PA-domain-source-type-classification | `docs/change-notes/PA-domain-source-type-classification.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步信源 8 类展示字典、旧值映射、新 Run 分析前域名智能分类、`source-analysis`/`type-trends`/`export` 与答案引用 `source_type` 语义 |
| 2026-07-17 | PA-source-url-details | `docs/change-notes/PA-source-url-details.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 新增 `GET /runs/{run_id}/source-urls`，同步入参、响应、URL 规范化/去重、平台列、不变量与信源页站点下钻流程 |
| 2026-07-17 | page-analytics-trends-overall-snapshot-align | `docs/change-notes/page-analytics-trends-overall-snapshot-align.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `/trends?platform_scope=overall` 同 run 多品牌 `snapshot_at` 对齐为同 `run_id + prompt_set_version` 最大时间；原型保留稀疏序列处理建议 |
| 2026-07-17 | platform-name-baiduwenxin | `docs/change-notes/platform-name-baiduwenxin.md` | `docs/API接口文档.md` | 模力指数平台对照表 `molizhishu_baiduai_web` 展示名由“百度 AI+”改为“百度文心” |
| 2026-07-17 | project-config-cascade-soft-delete-project | `docs/change-notes/project-config-cascade-soft-delete-project.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步删除项目允许有关联运行、`delete-check.can_delete` 恒 true、级联软删除项目/运行/调度与删除项目场景废弃 `40903` |
| 2026-07-17 | competitor-analysis-average-rank-scope-and-trend-removal | `docs/change-notes/competitor-analysis-average-rank-scope-and-trend-removal.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `competitor-analysis` 移除 `trends` 字段、`brand_scope` 仅校验回显、`boards.average_rank` 仅目标品牌+竞品且按平均排名升序空值居后 |
| 2026-07-21 | citation-source-type-name | `docs/change-notes/citation-source-type-name.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步答案引用 `citations[].source_type_name` 中文展示名，前端引用来源标签可直接使用该字段 |
| 2026-07-21 | M-citation-is-citation-flag | `docs/change-notes/M-citation-is-citation-flag.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `geo_answer_citation.is_citation` 口径：模力指数以 `referenceList` 入库、`citationList.index` 命中标正文引用；答案详情返回两类行，信源统计/报告仅统计正文引用 |
| 2026-07-21 | rank-competitiveness-score | `docs/change-notes/rank-competitiveness-score.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步竞品分析与大盘新增 `rank_score`、`rank_observation_count`、`rank_coverage_rate`、`boards.rank_competitiveness`、`brand_rank_score` 趋势及 `RANK_COMPETITIVENESS_DECAY_FACTOR` 口径 |
| 2026-07-21 | global-brand-comprehensive-ranking-trends | `docs/change-notes/global-brand-comprehensive-ranking-trends.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步全品牌综合排名：`competitor-analysis` 新增全品牌分页榜与 `comprehensive_rank`，provider 品牌榜补排名竞争力字段，`dashboard/overview` 和 `/trends?metric_code=brand_comprehensive_rank` 补整体综合排名趋势与 `40066`/`40067`/`40068` |
| 2026-07-27 | brand-directed-prompt-metric-filter | `docs/change-notes/brand-directed-prompt-metric-filter.md` | `docs/API接口文档.md`；`docs/采集任务生命周期说明.md` | 同步 `contains_brand` 收口为后端只读分类、Run 扇出冻结 `request_json.contains_brand`、分析侧严格读取 + 双样本池（`metric_scope=organic_brand`）、`calculation_version=2`、新增 `brand_metric_answer_count`/`excluded_brand_answer_count`、品牌导向问题自然指标 null、趋势跨版本不可比、Provider 原始排名仍为全量诊断口径、报告自然样本省略规则与错误码 `42200`。API 文档更新 §2.7/§8.1/§9.8/§14.2/§15.1/§15.2/§15.3/§16.1/§16.2/§16.4/§18.1/§18.2/§18.3/§19.1 + 附录 A；生命周期更新 §1.3 扇出冻结、新增 §9.4 严格读取与双样本池、§10 边界表。原型映射文档无页面覆盖变更，未同步。**备注：** 代码按项目 no-commit 策略未提交（工作树改动，`test` 分支）；本集成记录登记文档同步，不登记 merge。 |
| 2026-07-27 | competitor-analysis-global-rank-endpoint-split | `docs/change-notes/competitor-analysis-global-rank-endpoint-split.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步全品牌综合排名榜拆分：`GET /competitor-analysis` 移除出参 `global_rank_competitiveness` 与入参 `global_rank_page`/`global_rank_page_size`；新增 `GET /competitor-analysis/global-rank-competitiveness`（API 新 §18.2，原 §18.2/§18.3 顺延为 §18.3/§18.4）；原型全品牌榜改为调用新接口 |
| 2026-07-30 | competitor-analysis-prompt-metric | `docs/change-notes/competitor-analysis-prompt-metric.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步公开竞品分析改为必传 `projectId + prompt_ids + metric` 的单项指标接口；响应新增可判别的 `scope`，区分核心词聚合父行与单问题子行；多 Prompt 限定同一核心词和同一意图 |
| 2026-07-27 | brand-comprehensive-rank-platform-scope | `docs/change-notes/brand-comprehensive-rank-platform-scope.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `brand_comprehensive_rank` 平台矩阵：`platform_scope=overall` 下允许 `platform_code`（单平台快照）与 `platform_codes`（≥2 实时多平台组合），出参 `platform_code` 语义按模式区分；**废止错误码 `40068`**（合法平台过滤不再触发，附录 A 标注），`40065`/`40066`/`40067` 保留 |
| 2026-07-27 | dashboard-overview-platform-comprehensive-rank | `docs/change-notes/dashboard-overview-platform-comprehensive-rank.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `GET /dashboard/overview` 的 `data.platforms[].analysis.comprehensive_rank`（int/null，目标品牌单平台综合排名，复用单平台快照）；原型平台卡新增该字段展示，`GET /dashboard` 列表不注入 |
| 2026-07-27 | daily-latest-period-analytics-cache | `docs/change-notes/daily-latest-period-analytics-cache.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步时间筛选 daily-latest Run 选择与独立 analytics cache：新增公共模型 §2.14 `AnalysisDataScopeRead`（`data_scope`），overview/competitor/global-rank/conversation-questions/source-analysis/source-urls 出参补 `data_scope`、run_id/时间筛选改 daily-latest 口径、`insight_run_id`、Provider trends `run_id` 仅锚定版本与来源、错误码 `40930`、缓存无关正确性说明；原型各页与导出同 scope |
| 2026-07-27 | async-report-worker-zombie-reaper | `docs/change-notes/async-report-worker-zombie-reaper.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 `POST /runs/{run_id}/reports` 改为异步：创建元数据后投递 `report` 队列，返回 `status=pending`，调用方轮询 `GET /reports/{report_id}` 至 `completed` 再下载（`40921` 不变），多格式入队失败补偿；原型下载流程改为「创建→轮询→下载」 |
| 2026-07-27 | citation-source-type-backfill-references | `docs/change-notes/citation-source-type-backfill-references.md` | 无总文档契约变更（已确认） | 域名分类回填范围扩展到 `is_citation=false` 参考资料行（取代 M-citation-is-citation-flag 的采样/回填子句，历史片段不回改）；信源统计口径不变，无接口字段变更 |
| 2026-07-27 | report-strip-citation-markers | `docs/change-notes/report-strip-citation-markers.md` | 无总文档契约变更（已确认） | 报告预览/导出（HTML/PDF/Markdown）的原始回答摘录剥离 `[citation:N]`/`[reference:N]` 标记；不改对外接口字段与数据库，历史报告需重新生成生效 |
| 2026-07-28 | chat-history-filter-all-runs | `docs/change-notes/chat-history-filter-all-runs.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步对话记录全历史默认与三路分流：主表 / answers / export 在无 `run_id` 无时间时为**全历史**（一行 = `run_id × prompt_id`，跨项目全部历史 Run，顶层 `run_id=null`、不附 `data_scope`）、无 `run_id` 有时间为 `daily_latest` 期间、传 `run_id` 为单 Run（有时间按 `Answer.collected_at` 裁剪）。API §16 章首新增分流表与 `evaluation-tags` 不走全历史说明；§16.1 入参/出参 `run_id`、`data_scope` 与 `items[].run_id` 语义、全历史排序；§16.2 出参标 `ConversationAnswersOut`（含可选 `data_scope`）并补 `items[].run_id`/`run_no`；§16.3 evaluation-tags 改 `latest_run`/`daily_latest` 口径；§16.4 export 同分流且文件流不带 `data_scope` envelope。原型 §8.1/§8.2/§8.4/§8.5 同步全历史默认、期间切换非全历史上再筛、回答明细 `run_id`/`run_no` 与评价标签显式带 `run_id` |
