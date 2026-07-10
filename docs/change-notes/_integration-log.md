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
| 2026-07-09 | stop-monitoring-molizhishu | `docs/change-notes/stop-monitoring-molizhishu.md` | `docs/API接口文档.md` | 新增 `POST /runs/{run_id}/stop-monitoring`（API §11.9）。**注意错误码复用：** 该接口返回 `40903`（不在采集阶段）/`40904`（非模力指数），与既有 `40903`（项目已被运行引用）/`40904`（调度名称重复、答案写入冲突）含义重叠，已在附录 A 标注多场景复用；**建议后续为停止监测分配独立错误码**。原型无直接映射，未改原型文档 |
