# 报告导出四项问题修复（feat/geo-report-export）

- 分支：`feat/geo-report-export`
- 日期：2026-07-08
- 范围：诊断报告（Markdown / HTML / PDF）渲染输出，不改任何对外接口签名、不改数据库结构。

## 背景

线上导出的诊断报告存在 4 个面向用户的问题，本次仅修改报告渲染链路，不涉及接口契约与表结构。

## 变更内容

### 1. 「GEO 综合得分」与品牌/竞品综合排名口径统一

- 问题：「整体表现 KPI」的「GEO 综合得分」原先取 `diagnosis.overall_score`（各平台综合得分的均值，
  来自 `renderer._build_diagnosis`），而「品牌/竞品综合排名」中目标品牌的「品牌得分」取
  `summary_json.metrics.brand_metrics.brand_score` 的跨平台均值（`template_builder._extract_brand_metrics`）。
  两个口径输入不同，导致同一份报告里出现两套「GEO 综合得分」：KPI 显示品牌得分，而「整体表现诊断」
  标题/摘要、Markdown 诊断分数仍显示平台得分均值。
- 统一口径（报告级单一来源）：新增公开函数 `template_builder.target_brand_score(platforms, target_brand_name)`，
  复用 `_extract_brand_metrics` 取目标品牌行的 `brand_score`。两处派生都基于它：
  - `renderer._build_diagnosis` 把 `diagnosis.overall_score / level / summary` 改为优先取 `target_brand_score`，
    无 `brand_metrics` 时回退平台得分均值 —— 诊断标题、诊断摘要、Markdown 诊断分数由此统一。
  - `template_builder.compute_overall_kpis` 的 KPI「GEO 综合得分」与 tone 同样基于 `target_brand_score`。
- 结果：同一份报告里 KPI、整体诊断标题/摘要、Markdown 诊断分数的「GEO 综合得分」全部 == 品牌排名中
  目标品牌的「品牌得分」（有 brand_metrics 时）；无 brand_metrics 时统一回退平台得分均值，不崩溃。

### 2. 梯队计算说明去掉代码路径

- 问题：`template_builder.tier_explanation()["calc"]` 文案包含
  `analysis/competitors.py:compute_prompt_competitiveness_rows` 与 dict 字面量 `{1: 100, 2: 70, 3: 50}`，
  暴露了开发者信息。
- 修复：改写为纯业务文案——按品牌首次出现位置排序，目标品牌从 1 开始的排名即梯队；第 1/2/3 梯队
  分别对应 100/70/50 分竞争力得分，第 4 梯队及以后记 30 分，未提及不参与高竞争力判定。
- 业务规则（`TIER_SCORES` 与 `analysis/competitors.py._RANK_SCORES` 绑定）未变，仅替换用户可见文案。

### 3. 「各平台引用 Top10」改为「各平台引用 Top5」并展示所有平台

- 问题：模块标题为「各平台引用 Top10」，每个平台取引用数 Top10；Markdown 导出完全没有该模块，
  只输出全量来源统计，与 HTML/PDF 不一致。
- 修复：
  - `template_builder._build_platform_source_top_tables`（已公开为 `build_platform_source_top_tables`）
    截取量由 `10` 改为新增常量 `_PLATFORM_SOURCE_TOP_N = 5`；section 标题改为「各平台引用 Top5」。
  - HTML 模板 `structured_report.html.j2` 与 ReportLab `pdf_renderer._render_platform_source_top10`
    的子标题「xxx 平台引用 Top10」同步改为「xxx 平台引用 Top5」。
  - Markdown 同步：`renderer.build_report_context` 注入 `context["platform_source_top5_tables"]`，
    `report.md.j2` 新增「## 各平台引用 Top5」模块，按平台分组、每平台最多 5 条。
  - 现有按 `platform_code` 分组逻辑本就为每个有来源数据的平台生成一张表（已用多平台用例回归覆盖）。
  - section 内部标识 `platform_source_top10` 作为不面向用户的代码 key 保留，避免跨 4 文件重命名的
    无关 churn（用户可见标题/子标题已全部为 Top5）。

### 4. 排名展示去掉前导 `#`

- 问题：排名 label 带前导 `#`，如 `#1.0`、`#1`。
- 修复：去掉排名数字前的 `#`，覆盖三处数据源与三类导出：
  - `template_builder._extract_brand_metrics` 的 `avg_rank_label`：`#2.0` → `2.0`（HTML/PDF 品牌排名列）。
  - `template_builder._build_prompt_heatmap` 热力图单元格 `label`：`#1` → `1`（HTML/PDF 热力图）。
  - `renderer._avg_rank_label`：`#2.0` → `2.0`（Markdown/HTML 平台品牌得分「平均排名」列）。
- Markdown 标题 `#`、`##` 与「第 1 梯队」中文梯队文案不受影响。

## 影响的文档

- 不涉及接口契约、错误码、原型映射字段变化，`docs/API接口文档.md` 与
  `docs/原型功能_API映射整合精简版.md` 无需在本分支修改（由集成阶段统一同步）。
- 本变更片段即为该 Task 的文档变更记录。

## 测试

- 新增/补充测试见 `backend/tests/geo_monitoring/reports/`：
  `test_report_kpis.py`（GEO 得分口径 + 诊断模块统一：`_build_diagnosis` 取目标品牌得分、
  KPI/诊断标题/诊断摘要/Markdown 不再出现旧口径分数）、`test_report_tier_and_recommendations.py`（梯队文案）、
  `test_report_sources_and_excerpts.py` + `test_report_tables.py`（Top5 + 全平台 + Markdown Top5 模块）、
  新增 `test_report_rank_labels.py`（排名去 `#`，覆盖 HTML/MD/PDF）。
- 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp`
  → 117 passed；`pytest tests/geo_monitoring` 全量回归通过。
