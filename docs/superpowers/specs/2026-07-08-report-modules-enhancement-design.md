# 诊断报告模块增强设计（2026-07-08）

分支：`feat/geo-report-export`（worktree `.worktrees/geo-report-export`）。

目标：按产品需求升级结构化诊断报告的 9 个模块，覆盖 HTML 预览、PDF（Chromium 主路径 + ReportLab 兜底）与 Markdown 三种输出，全部确定性计算、不引入 LLM 生成指标。

## 现状架构（已确认）

- `build_report_context(db, run_id)`（`reports/renderer.py:373`）→ context dict。加载 `PlatformAnalysis`、`SourceStat`、`AgentExecution`、`Prompt`、`Answer+Citation`，并派生 `platform_scoreboard`、`prompt_scene_cards`、`source_type_distribution`、`top_source_cards`、`action_recommendations`、`diagnosis`。
- `build_structured_report(context)`（`reports/template_builder.py:629`）→ `ReportDocument`（按 section 顺序，无数据模块自动省略）。
- 渲染：
  - HTML 预览/导出：`render_structured_html(document)` → `templates/report/structured_report.html.j2`。
  - PDF：`REPORT_PDF_ENGINE=chromium`（默认）先渲染同款 HTML 再用 Playwright 打印；失败按 `REPORT_PDF_ENABLE_FALLBACK` 回退 `render_structured_pdf(document)`（`pdf_renderer.py` + `pdf_components.py` + `pdf_style.py`）。
  - Markdown（仍在用，默认导出含 `md`）：`render_markdown(context)` → `templates/report/report.md.j2`，**直接渲染 context，不经过 `ReportDocument`**。
- `generate_report_content`（`reports/storage.py:230`）按 `format` 分派 md/html/pdf。

## 已确认的数据来源

| 需求字段 | 来源 | 现状 |
|---|---|---|
| 平台展示名 | `AIPlatform.platform_name`（`models.py:287`，已存在）；`services/platforms.py` 内 `OFFICIAL_PLATFORMS`/`MOLIZHISHU_PLATFORM_MAPPINGS` 字典 | `build_report_context` 未加载，报告全部展示裸 `platform_code` |
| 情感率 | `summary_json.metrics.{positive,neutral,negative}_rate`（`RateMetric{numerator,denominator}`，由 `compute_platform_metrics` 在生产写入） | `_extract_sentiment` 已读取，无数据时返回 None |
| 品牌提及率 | `summary_json.metrics.brand_visibility`（目标品牌，RateMetric）与 `brand_metrics[].mention_rate` | 已可聚合 |
| 梯队（target_rank） | `analysis/competitors.py:102 compute_prompt_competitiveness_rows`：按目标品牌在回答中**首次出现位置**排序的 1-based 名次；`_RANK_SCORES={1:100,2:70,3:50}`，≥4→30，未提及→None；`_position_label` 枚举 | 报告层渲染 `第 N 梯队`（`renderer.py:176`、`template_builder.py:346`） |
| 站点名称 site_name | `AnswerCitation.site_name`（`models.py:671`，已存在；采集期写入） | `build_report_context` 在组装 citation dict 时丢弃；`SourceStat` 仅有 `source_name` |
| 思考过程 | 无独立字段；候选 `Answer.raw_response_json` | **本期不实现**（见决策 2） |

## 关键决策（已与用户确认）

1. **Markdown 全量对齐**：`report.md.j2` 同步全部 9 项改动，保持 API 文档「三种格式共用」承诺。
2. **思考过程本期不展示**：原始回答摘录只渲染 `问题` + `回答内容` 两段；数据结构与模板预留 `思考过程` 扩展位（注释/空槽），后续迭代再接入 `raw_response_json`。
3. **站点名称列**：Top10、高价值信源机会表中，将原「来源(source_name)」列改为「站点名称(site_name)」——避免新增列使表格更宽（与需求 3「缩小表格」一致）；site_name 取自 `AnswerCitation.site_name`，回退 `SourceStat.source_name`，再回退 domain。高权重来源追踪卡片按 `domain（站点名称）` 展示。
4. **品牌提及率 KPI 口径**：跨平台汇总（目标品牌被提及数总和 / 有效回答数总和），与品牌排名池化口径一致，确定性。
5. **平台名兜底**：`AIPlatform.platform_name` → 平台字典（合并 `services/platforms.py` 的官方/模力指数映射）→ `platform_code`。
6. **Markdown→HTML 安全**：原始回答含 Markdown 时先 `markdown` 库渲染为 HTML，再用 `nh3`（新增依赖）按白名单净化后 `|safe` 输出；现有 XSS 测试改为校验「净化后无 `<script>`」。

## 数据库

**无需 Alembic 迁移**：`platform_name`、`AnswerCitation.site_name` 列均已存在；`RecommendationCard`/`SourceCard` 为 dataclass，不落库。

## 改动清单（按需求 1–9）

### 共享基础（`reports/renderer.py`）
- 新增 `_load_platform_name_map(db)`：查 `AIPlatform` 构建 `code→name`，提供 `_display_platform_name(code, name)`（含字典兜底）。
- `build_report_context` 中给 `platforms`、`answers`、`sources`、`agent_insights`、`platform_scoreboard`、`prompt_scene_cards` 附加 `platform_name`。
- 新增 `_load_domain_site_name_map(db, run_id)`：从 `AnswerCitation` 按 domain 聚合最常见的非空 `site_name`；给每个 `sources[]` 行与 `top_source_cards` 附加 `site_name`（回退 source_name）。
- citation dict 增加 `site_name`（来自 `AnswerCitation.site_name`），供摘录/Top10 使用。
- 扩展 `_build_recommendations`：产出结构化字段（见需求 8），覆盖 GEO 内容生成 / 文章发布 / 市场营销三方向。

### 需求 1：整体表现 KPI（9 个，3×3）
- `_build_overall_kpis` 接收 `sentiment` 与目标品牌池化提及率，新增：
  - `情感正中占比` = positive_rate + neutral_rate（口径与现有 positive/neutral/negative 一致；无数据→`—`）。
  - `负向占比` = negative_rate（无数据→`—`）。
  - `品牌提及率` = 跨平台池化目标品牌提及率。
- HTML：`.kpi-grid` 已 `repeat(3,1fr)`，9 卡天然 3 行 3 列；补强小屏/换行 CSS。
- PDF（ReportLab）：`kpi_strip` 改为每行 3 个、自动换行成 3 行（当前是单行 N 卡）。

### 需求 2：platform_name 全量替换
- `template_builder` 与两个模板、`pdf_renderer` 中所有面向用户的 `platform_code` 改为 `platform_name`：标题、表格、热力图列、引用 Top10、摘录、平台洞察、品牌得分、竞品排名等。内部仍用 `platform_code` 做分组/字典键。

### 需求 3：表格完整展示（HTML + ReportLab）
- HTML CSS：表格 `table-layout: fixed; word-break: break-word; font-size: 11px;`，`th/td` 减 padding、`overflow-wrap:anywhere`，`.table-wrap` 不再 `overflow:hidden` 截断（改 `overflow-x:auto` 或保证不裁切），长文本/长域名自动换行。
- ReportLab：`data_table` 已用 `Paragraph` 换行；调整各 `_render_*` 的列宽权重（更小字号、压缩 padding），保证品牌得分/竞品排名/Top10/机会表在 A4 内容宽内完整。**不允许删字段**。
- 新增多品牌 / 多竞品 / 多平台场景测试断言关键列与值都在输出中。

### 需求 4：梯队解释
- `template_builder` 新增可测常量 + `tier_explanation()`：含义（目标品牌在该问题回答中的相对位置）、枚举值（`第 1/2/3…梯队`、`未提及`）、计算方法（按首次出现位置的 1-based 名次；得分映射 `_RANK_SCORES`，引用 `analysis/competitors.py:102`）。
- 注入 `prompt_scene_extremes.data["tier_note"]`，在 HTML/Markdown/PDF 该模块渲染解释块。常量值以代码注释绑定分析层规则，单测断言不漂移。

### 需求 5：各平台引用 Top10
- `_build_platform_source_top_tables` 已按 platform 分组（保留）；修正：`platform_code is None` 归为「未知平台」并稳定排序；行增加 `site_name`；标题用 `platform_name`。
- 表头「来源(source_name)」→「站点名称(site_name)」（见决策 3）。
- 多平台测试：≥2 平台各出一张 Top10 表，含 site_name。

### 需求 6：高权重来源内容追踪（Top5）
- `_build_top_source_cards` 截断 `[:10]`→`[:5]`；卡片附 `site_name`。
- 展示 `domain（站点名称）`（site_name 为空则只展示 domain）。
- 覆盖目标 + 竞品：来源按 domain 全量聚合（不按品牌过滤），天然覆盖两类品牌；测试覆盖多品牌场景。

### 需求 7：高价值信源机会
- `_collect_source_opportunities` 行附 `site_name`；表头新增/改为「站点名称(site_name)」。
- Markdown/HTML/PDF 输出均出现 site_name 字段。

### 需求 8：优化建议（更详细可执行）
- `RecommendationCard` 扩展可选字段：`target_platforms`、`target_sources`、`content_form`、`channel`、`expected_metric`。
- `_build_recommendations`（确定性模板）至少产出三条分别覆盖：GEO 内容生成、文章发布、市场营销；每条含：问题依据、具体动作、目标平台/信源、内容形态、发布/执行渠道、预期改善指标。
- HTML/Markdown/PDF 卡片渲染新字段；禁止空泛表述。
- 保持确定性；如未来接入 Agent，schema/prompt 在 `agents/` 调整，本期用 deterministic stub 验证结构。

### 需求 9：原始回答摘录（每核心词一条，完整不截断）
- 重写 `_build_appendix_answers`：按 `prompt_id`（核心词/问题场景粒度）分组，每组按稳定规则取 1 条（最早 `collected_at`，次按最小 `answer.id`，需非空 `raw_text`）；**移除 `[:6]` 与 `[:800]` 截断**。
- 每条结构：`问题`(prompt_text) + `回答内容`(raw_text 全量)；`思考过程` 预留空槽不渲染（决策 2）。附 `platform_name` 标签。
- HTML：raw_text 经 `markdown` 渲染 + `nh3` 净化后 `|safe`。
- Markdown：原样输出 raw_text（天然 Markdown）。
- PDF：区分 `问题`/`回答内容`，长内容自然分页，不 substring 截断。
- 稳定选择规则单测覆盖。

## 新增依赖

- `nh3`（HTML 白名单净化）加入 `backend/requirements.txt`。若沙箱无法安装，回退 `bleach`；最终以实际可用为准并在 change-note 注明。

## 测试计划（TDD，先写失败测试）

`backend/tests/geo_monitoring/reports/`：

- 新增 `test_template_builder_kpi.py`（或扩展现有）：9 个 KPI label/value；3×3 布局结构（HTML `kpi-grid` + 9 卡 / ReportLab `kpi_strip` 3 行）。
- 扩展 `test_html_report_renderer.py` / 新增 `test_report_platform_name.py`：platform_name 出现、platform_code 不出现在用户可见处（用 platform_name≠code 的夹具）。
- 新增 `test_report_top10_and_sites.py`：多平台各一张 Top10、站点名称列、site_name 出现；机会表 site_name；追踪 Top5 + `domain（站点名称）`。
- 新增 `test_report_tier_explanation.py`：梯队解释含含义/枚举/计算，常量与 `competitors.py` 一致。
- 新增 `test_report_recommendations.py`：三方向、六要素字段齐备、非空泛。
- 新增 `test_report_appendix_excerpts.py`：每 prompt 一条、问题/回答内容标签、不截断、稳定选择、Markdown 渲染 + 净化（`<script>` 被剥离）。
- 新增 `test_report_table_completeness.py`：多品牌/多竞品/多平台，关键列与值在 HTML 与 ReportLab 表格样式/列宽配置中完整。
- 扩展 Markdown 测试（`test_renderer.py`）：`report.md.j2` 含新 KPI/platform_name/site_name/梯队解释/详细建议/每核心词摘录。
- DB 夹具：在 `reports/conftest.py` 新增 `rich_analyzed_run`（多平台、`platform_name≠code`、citation 带 `site_name`、`provider_sentiment`、`summary_json.metrics` 含 brand_metrics+情感率），不动共享 `_seed_run`。

模块逻辑测试优先用手工构造 context（沿用 `_minimal_context` 模式）保证确定性；集成测试用 DB 夹具。报告存储相关测试在 Windows 沙箱用 `--basetemp .pytest-tmp`，必要时提权。

## 文档同步

- 不改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`。
- 新增 `docs/change-notes/report-modules-enhancement.md`：列明各模块字段/列变化、站点名称口径、Markdown 净化、新依赖、梯队口径来源。

## 不在范围内 / 风险

- **思考过程**本期不渲染（决策 2）。
- **PDF 视觉完整性**只能部分自动验证：断言生成不报错、关键文本存在、表格列宽/样式配置正确；像素级排版需人工抽检。
- 梯队常量与 `analysis/competitors.py` 私有 `_RANK_SCORES` 存在漂移风险，以注释 + 单测绑定。
- `nh3` 依赖需能在 `backend/.venv` 安装；失败则回退 bleach 并更新说明。
- 平台名兜底字典需与 `services/platforms.py` 保持一致（直接复用其映射，避免重复维护）。

## 验收命令

```
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
codegraph status && codegraph sync && codegraph status
```
