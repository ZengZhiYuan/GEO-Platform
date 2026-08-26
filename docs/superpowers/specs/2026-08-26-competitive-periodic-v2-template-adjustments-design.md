# 二期竞争周期报告（competitive_periodic_v2）模板调整设计

日期：2026-08-26（分支 dev-feat/zzy-report_template_V2）

## 背景

competitive_periodic_v2「品牌竞争分析周报」当前渲染存在以下问题与调整诉求：

1. 数据窗口说明与页脚暴露 `query_scope` 状态（partial 等），对读者无价值且造成困惑；
2. 目录 `<ol>` 自动编号与手写数字叠加，渲染为「1. 1 数据概览」；
3. 项目一周仅监测 3 天是常态，趋势图对无数据日断线，且每周都提示「趋势存在 N 处数据缺口」；
4. 样本规模模块展示「有数据日 / 无数据日」，与「无数据不显示为零」的口径精神不一致；
5. 打印时每章强制分页，章节末尾留下大片空白；
6. 第 2 章各小节标题与内容口径需要与「上周新发作品 + 本周引用」的业务口径对齐；
7. 2.4 有效引用样本需改为「本周期内有引用发生的作品」口径（不要求本周发布），并展示完整字段。

报告已确认为仅周报（见 `periodic-report-remove-phase1-cron-weekly-only.md`），标题中的「上周」可直接硬编码。

## 设计决策（已与用户确认）

| 决策点 | 结论 |
| --- | --- |
| 趋势无数据日处理 | 跳过无数据日直接连线（不插值、不补 0、不断线） |
| 趋势缺口状态 | 去掉缺口 partial 提示；有数据即 complete；`gaps` 字段保留 |
| 2.4 样本排序 | 引用次数降序，并列按最近引用时间降序，最多 5 条 |
| 2.4 问题清单 | 展示完整 `prompt_text`，去重后「；」连接 |

## 变更明细

### 1. 数据窗口 note 去掉 query_scope

- `competitive_periodic_v2.html.j2` 数据窗口 note（L142）删除 `，query_scope 状态 {{ work_citation_tracking.query_scope.status if ... }}`，保留「引用按计算窗口（business_at 左闭右开）」。
- 页脚（L379）同步删除 `（引用范围 {{ ... }}）`。
- context 中 `query_scope` 字段保留（2.5 总结与 API 契约依赖），仅不再渲染。

### 2. 目录与章节标题编号

- 根因：`<ol>` 默认自动编号 + `<li>` 手写数字「1 」叠加 → 渲染「1. 1 数据概览」。
- 方案：删除 `<li>` 手写数字，保留 `<ol>` 自动编号 →「1. 数据概览」。
- h2 章节标题同步改为「1. 数据概览」「2. 文章引用追踪（GEO 作品）」「3. 指标分析（优化哪个信源）」。

### 3. 趋势图平滑处理

`competitive_periodic_context.py` `_build_trend_svg`（L347-437）：

- 去掉按缺口分段逻辑：每条序列把所有实际监测点连成一条连续路径（无数据日无点、不补 0）。
- 折线改平滑曲线：Catmull-Rom 转三次贝塞尔 `<path d="M ... C ...">`。
- `_trend_section` 状态：有数据点即 `complete`（reason「趋势数据完整」），不再因缺口标记 partial；无数据分支（无 eligible runs）维持 NO_DATA。`gaps` 字段仍计算并保留（测试断言依赖）。
- 保留：网格线、上下期分隔虚线、x 轴逐点日期标签、平坦序列垂直中线处理。

### 4. 样本规模去掉「有数据日 / 无数据日」

- 模板 1.5 表格删除「有数据日 / 无数据日」行。
- context `_sample_section` 删除 `days_with_data` / `days_without_data` 字段（无测试引用）。
- 保留底部说明「样本口径与监测窗口一致；无数据不显示为零」。

### 5. 章节间空白

- 删除 `@media print` 中 `h2 { break-before: page; }`，章节连续排版。
- 保留 `h3 { break-after: avoid }` 与 h2 外边距；`h2.h2-first` 规则保留（无害）。

### 6. 第 2 章标题

| 现标题 | 新标题 |
| --- | --- |
| 2.1 作品引用概览 | 上周作品效果概览 |
| 2.2 发布来源统计 | 发布信源引用表现（上周新发） |
| 2.3 作品引用明细 | 上周作品明细（节选） |
| 2.4 有效引用样例 | 有效引用样本（含上周之前仍在生效的作品） |
| 2.5 作品引用总结与行动建议 | 不变 |

### 7. 第 2 章模块调整

- **2.1**：删除「引用范围」行。
- **2.2**：删除「数据范围」列（表头 + 单元格）；context `data_scope` 字段保留（测试断言）。
- **2.3**：模板层 `{% for w in work_citation_tracking.works[:5] %}` 仅渲染 5 条（现有排序已按引用次数降序）。context `works` 保持完整列表（2.5 总结/建议基于全部作品计算）。加说明行「按引用次数展示前 5 篇作品」。
- **2.4 样本重定义**（`competitive_periodic_work_citations.py` `_load_citation_samples` 重构）：
  - 口径：查询窗口内（`business_at` 左闭右开；冻结模式按 run_ids 过滤）有引用事件的全部作品（`is_deleted=False`），不要求本周发布。
  - 每条样本按作品聚合，最多 5 条，排序：引用次数降序 → 最近引用时间降序 → work_id 升序。
  - 字段：发布平台名称（`source_name` 或 `normalized_domain`）；发布时间（项目时区格式化，不在本周发布窗口标注「非上周新发」，`published_at` 为空显示「—」）；文章 URL（`source_url`）；引用平台（事件 `platform_code` → `AIPlatform.platform_name`，多个「、」连接）；涉及问题数量 + 完整 `prompt_text` 清单（`prompt_id` 去重，加载 `Prompt` 表，缺失回退「Prompt #{id}」）；引用次数；最近引用时间。
  - 删除原 insight 叙述行（新字段已覆盖其内容）。

## 测试影响

**修改既有测试：**

- `test_competitive_periodic_context.py`：
  - `test_p14_svg_breaks_at_gaps` → 改为断言跨缺口单条连续曲线；
  - `test_svg_renders_three_series_and_split` → `<polyline` 计数改为 `<path` 计数；
  - `test_svg_flat_series_centered_not_bottom_aligned` → 解析 `<path>` 的 `d` 属性取 y 值；
  - `test_weekly_trend_has_day_granularity_points` 的 `gaps == 12` 断言保留（字段仍计算）。
- `test_competitive_periodic_html.py`：章节标题（1. 数据概览 / 2.x 新标题 / 3. 指标分析）、TOC、不再出现「有数据日」「query_scope 状态」「引用范围」。
- `test_competitive_periodic_pdf.py`：章节标题断言同步。
- `test_competitive_periodic_work_citations.py`：
  - samples 语义由「按事件」改为「按作品」：`test_work_citation_section_counts_published_works` 中 2 条事件同属 1 个作品 → 断言 1 条样本；
  - 样本字段断言更新（新增发布平台/发布时间/引用平台/问题清单，去掉 query_scope/insight）。

**新增测试：**

- 样本包含上周之前发布、本周期内被引用的作品（含「非上周新发」标记）；
- 样本字段齐全（发布平台、发布时间、URL、引用平台、问题数量与清单）；
- 2.3 渲染时仅 5 行作品（seed 6 篇作品断言 5 行）；
- 1.5 无「有数据日」、数据窗口 note 无 query_scope 状态。

## 文档

- 新增 `docs/change-notes/competitive-periodic-v2-template-adjustments.md`：变更摘要、契约影响（模板输出变化，API 不变）、测试、部署影响（无）。
- 本分支已有既有 change-note（`competitive-periodic-v2-report-display-fixes.md` 等），本次为独立增量，不合并旧笔记。

## 范围外

- 不改 context 的 `query_scope` / `data_scope` / `works` / `gaps` 等字段（API 契约与 2.5 总结依赖）；
- 不改第 1 章、第 3 章其他内容；不做无关重构；前端不联动。
