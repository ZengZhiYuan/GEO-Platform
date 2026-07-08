# 报告模块增强变更片段（report-modules-enhancement）

- 分支：`feat/geo-report-export`
- 日期：2026-07-08
- 关联设计：`docs/superpowers/specs/2026-07-08-report-modules-enhancement-design.md`
- 关联计划：`docs/superpowers/plans/2026-07-08-report-modules-enhancement.md`

本次升级结构化诊断报告 9 个模块，覆盖 HTML 预览、PDF（Chromium 主路径 + ReportLab 兜底）与 Markdown 三种输出，全部确定性计算，不引入 LLM 生成指标。**报告接口契约（`/runs/{run_id}/reports`、`/reports/{id}/download`、`/runs/{run_id}/reports/preview`）不变**，对 `docs/API接口文档.md` 无字段变化，无需更新 `docs/API测试文档.md`。

## 数据库

- **无 Alembic 迁移**：`AIPlatform.platform_name`（`models.py`）与 `AnswerCitation.site_name`（`models.py`，注释「引用站点名称 site/siteName」）列均已存在；`RecommendationCard`/`SourceCard` 为 dataclass，不落库。

## 新增依赖

- `nh3>=0.2,<1`（`backend/requirements.txt`）：原始回答 Markdown → HTML 渲染后的白名单净化，剥离 `<script>`、内联事件、`javascript:` 链接等。

## 各模块字段 / 列变化

1. **整体表现 KPI**：由 6 个扩展为 9 个——新增 `情感正中占比`（positive + neutral）、`负向占比`（negative）、`品牌提及率`（目标品牌跨平台池化提及率）。HTML 为 3 列 × 3 行；ReportLab `kpi_strip` 改为每行 3 个、自动换行。新增 `compute_overall_kpis(context)` 公共函数，供结构化 `ReportDocument` 与 Markdown 共用。
2. **平台展示**：所有面向用户的 `platform_code` 替换为 `platform_name`（标题、表格、热力图列、引用 Top10、平台洞察、品牌得分、竞品排名、原始回答摘录）。兜底口径：`AIPlatform.platform_name` → `services/platforms.py` 官方/模力指数/历史 Aidso 字典 → `platform_code`。
3. **表格完整展示**：HTML 表格 `table-layout: fixed; word-break: break-word; overflow-wrap: anywhere;` 小字号；`.table-wrap` 由 `overflow:hidden` 改为 `overflow-x:auto`，不再裁切。ReportLab 调整各表列宽权重与小字号，不删字段。
4. **梯队解释**：新增 `template_builder.TIER_SCORES`（`{1:100,2:70,3:50}`，≥4→30）与 `tier_explanation()`（含义/枚举/计算），在「高/低表现问题场景」模块渲染；计算规则绑定 `analysis/competitors.py:compute_prompt_competitiveness_rows`。
5. **各平台引用 Top10**：保留按平台分组（`platform_code is None` 归「未知平台」），表头「来源(source_name)」改为「站点名称(site_name)」，标题用平台展示名。
6. **高权重来源内容追踪**：由 Top10 收敛为 Top5，卡片展示 `domain（站点名称）`（site_name 为空则只展示域名）。来源按 domain 全量聚合，覆盖目标品牌与竞品品牌。
7. **高价值信源机会**：表头新增/改为「站点名称(site_name)」。
8. **优化建议**：`RecommendationCard` 扩展 `target_platforms / target_sources / content_form / channel / expected_metric`；`renderer._build_recommendations` 确定性产出覆盖 GEO 内容生成 / 文章发布 / 市场营销三方向的详细建议。仍为模板确定性生成，未接入 LLM。
9. **原始回答摘录**：按核心词（`prompt_id` 问题场景）分组，每组稳定取 1 条（最早 `collected_at`、次最小序号、非空 `raw_text`）；**移除旧 `[:6]` / `[:800]` 截断**，完整保留 `raw_text`；标注「问题」「回答内容」两段（「思考过程」本期不渲染，结构与模板预留扩展位）。HTML 用 `markdown` + `nh3` 净化后渲染；ReportLab 区分问题/回答、自然分页；Markdown 原样输出。新增 `build_appendix_rows(answers)` 公共函数供两路径共用。

## 口径说明

- **站点名称**：以采集期写入 `geo_answer_citation.site_name` 为准，按 domain 聚合（取众数），回退 `SourceStat.source_name`，再回退 domain。`build_report_context` 新增 `_load_domain_site_name_map(db, run_id)`。
- **品牌提及率 KPI**：跨平台池化（目标品牌被提及数总和 / 有效回答数总和），与品牌/竞品排名一致。
- **情感率**：沿用 `summary_json.metrics.{positive,neutral,negative}_rate`（由 `compute_platform_metrics` 写入）。
- **XSS 防护变化**：原始回答由「HTML 转义」改为「Markdown 渲染 + nh3 白名单净化」；`<script>` 被剥离而非转义。相关测试（`test_structured_html_*`、`test_render_html_*`）已更新为校验净化行为。

## Markdown 对齐

- `report.md.j2` 同步上述全部改动：9 KPI、platform_name、站点名称、梯队说明、Top5、详细建议六要素、按核心词摘录。`build_report_context` 写入 `overall_kpi_items` / `tier_note` / `appendix_rows` 供 Markdown 直接渲染，避免口径重复实现。

## 测试

- 新增：`test_report_model_fields.py`、`test_report_kpis.py`、`test_report_platform_name.py`、`test_report_tier_and_recommendations.py`、`test_report_sources_and_excerpts.py`、`test_report_tables.py`。
- 新增夹具 `rich_analyzed_run`（`reports/conftest.py`）：多平台且 `platform_name != platform_code`、citation 带 `site_name`、目标品牌 `AnswerBrandResult.sentiment`。
- 修正 `test_pdf_style_fonts.py` 字体隔离夹具 teardown：清理后置 `_ACTIVE_FONT_NAME = None`，避免缓存短路导致后续 ReportLab PDF 构建 `KeyError`。
- 更新 `test_html_report_renderer.py`、`test_renderer.py` 的 XSS 用例为净化校验。

## 不在范围内 / 风险

- **思考过程**本期不渲染（采集层未落库独立字段，后续迭代接入 `Answer.raw_response_json`）。
- PDF 视觉完整性以「生成不报错 + pypdf 提取关键文本（platform_name / 站点名称 / 梯队说明）+ 表格列宽样式」自动验证；像素级排版需人工抽检。
- 梯队常量 `TIER_SCORES` 与 `analysis/competitors.py` 私有 `_RANK_SCORES` 以注释 + 单测绑定，存在漂移风险。

## 代码审核二轮修复（2026-07-08）

依 Codex 代码审核报告追加修复，逐条核验合理性后再处理：

- **P0-2 原始回答摘录按核心词分组（已修复）**：`build_appendix_rows` 改为优先按 `core_keyword_id` 分组（同一核心词下多个 Prompt 只摘一条），无核心词时回退到 `prompt_id` 粒度；`renderer.build_report_context` 关联 `Prompt.core_keyword_id` 与 `CoreKeyword.keyword` 并写入回答上下文。HTML/ReportLab/Markdown 摘录头在存在核心词时展示「核心词：X · 」。测试：`test_report_sources_and_excerpts.py::test_appendix_groups_by_core_keyword`。
- **P1-1 诊断文案泄漏 platform_code（已修复）**：`renderer._build_diagnosis` 的 best/worst 改用 `platform_name or platform_code`，整体表现诊断不再出现裸 `qwen 平台` 等。测试：`test_report_platform_name.py::test_diagnosis_uses_platform_name_not_code`、`test_html_diagnosis_does_not_leak_platform_code`。
- **P2 梯队常量漂移绑定（已修复）**：`test_tier_scores_match_analysis_rule` 改为直接断言 `TIER_SCORES == {r:int(v) for r,v in competitors._RANK_SCORES.items()}` 并校验 `_score_for_rank(4/99)==30`，与分析层真实实现绑定。
- **P0-1 思考过程（按用户决策本期不做）**：原始需求 #9 要求展示，但用户明确决定本期只展示「问题 / 回答内容」，维持现状。已确认可经 `services/answer_metadata.extract_answer_metadata()` 从 `raw_response_json` 提取 `reasoning_text`，后续迭代再接入。
- **P1-2 全量 geo_monitoring 测试 3 失败（跨分支、不在本分支修复）**：失败位于 `backend/tests/geo_monitoring/agents/test_llm.py`（`NameError: _sentiment_payload`），已确认在 HEAD 既有、未被本次报告改动触及，属 agent/LLM 域（→ `feat/geo-agent-analysis`）。本分支（report-export）不修改该测试，需在 agent 分支修复后随合并回主干。

本轮验证：`backend\.venv\Scripts\python.exe -m pytest tests\geo_monitoring\reports --basetemp .pytest-tmp` → `101 passed`。
