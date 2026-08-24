# 二期品牌竞争分析周期报告（competitive_periodic_v2）视觉改版设计

> 日期：2026-08-22
>
> 状态：设计完成，待实施
>
> 设计依据：用户提供的《GEO品牌竞争分析报告-杭州宋城千古情.html》（`tmp/` 下参考样稿）
> 视觉与信息结构参考、[2026-08-20-competitive-weekly-report-v2-design.md](./2026-08-20-competitive-weekly-report-v2-design.md) 内容契约。
> 参考样稿中的品牌、时间、数字、文案均为示例，不是业务事实或实现指令。

## 1. 背景与目标

二期报告（`competitive_periodic_v2`）当前预览/PDF 为「蓝色科技风 + 5 个显式分页块 + 页眉条」版式，
与参考样稿（宋城千古情 HTML）的「居中文章流 + 封面 KPI + 数据窗口说明 + 目录 + 章结论句」信息结构差距较大。

本改版的**目标**：

1. 版式采用参考样稿的**文章流信息结构**：居中白纸卡、居中封面（org 标签 → 标题 → 品牌·地点 → 日期行 → 4 KPI 卡）、黄色数据窗口 note、目录、1/2/3 章连续排版、文末居中 footer；打印时按章断页，保持约 4–5 页 A4。
2. 视觉基调按用户确认采用**偏蓝色、高端大气**风格：模块标题/小标题带浅蓝背景底且字号大于正文；表格圆角、表头浅蓝色；蓝色为主色系，绿色仅表示上升、红色表示下降、琥珀色作为警示/第三序列。
3. 内容契约不做扩展性变更：章节结构与字段消费沿用既有 context（详见第 5 节），仅做三处确定性最小增量（详见第 6 节）。
4. 预览与 PDF 同源；一期 `structured` 模板、API、存储、调度行为不变。

## 2. 非目标

- 不改变公开 API、数据模型、迁移、订阅与调度行为（**唯一例外**：删除 `geo_report_operational_action` 行动项台账，见 §10）。
- 不新增内容排期（2.3）与人工闭环台账（参考样稿 3.5）模块；3.4 总结与建议继续由作品引用计算数据自动生成。
- 报告**不存在人工填写环节**：所有内容由监测观测、指标、信源、优化投影与作品引用三类表（`geo_tracked_work` / `geo_work_citation_daily` / `geo_work_citation_event`）等既有事实数据推导；参考样稿中的「运营心得/人工备注」不进入报告。
- 不引入外部 JS、字体、图片或网络资源；图表保持服务端内联 SVG。
- 不新增 LLM 调用；所有叙述文本继续使用确定性固定句式。

## 3. 总体方案

`competitive_periodic_v2.html.j2` 是唯一视觉源。本次完全重写该模板的样式与排布：

```text
Jinja HTML（重构版式 + 蓝色视觉体系）
  -> 预览：屏幕媒体（居中白纸卡）
  -> PDF：Chromium 打印（h2 断页、A4、页眉页脚机制不变）
```

context 顶层结构不做改变（`report_meta / data_scope / overview / periodic_comparison /
trend_series / platform_snapshots / competitor_board / sample_coverage /
source_optimization / work_citation_tracking / work_citation_summary / section_statuses`）。

## 4. 样式规范

### 4.1 色彩体系（蓝色高端风）

| 变量 | 值 | 说明 |
| --- | --- | --- |
| `--navy` | `#16324F` | 正文/深色文字 |
| `--accent` | `#14508C` | 主蓝（封面标签、KPI 大数字、h2 装饰、prio 徽章底） |
| `--accent-soft` | `#E6F0FA` | 浅蓝底（KPI 卡、best 行、h2/h3 背景底） |
| `--accent-soft-2` | `#F2F7FC` | 更浅蓝底（h3 背景、偶数行） |
| `--blue-2` | `#4777E6` | 第二序列/辅助蓝 |
| `--ok` | `#168A3F` | 上升（绿色，语义同参考样稿：上升=绿） |
| `--bad` | `#C64C4C` | 下降/最弱行（红色） |
| `--warn` | `#B7791F` | 第三序列/警示（琥珀） |
| `--bg` / `--paper` | `#F5F7FA` / `#fff` | 页面底 / 白纸卡 |
| `--muted` / `--line` | `#5E6B7A` / `#D9E3EF` | 附注小字 / 表格描边 |

### 4.2 组件样式要点

- **白纸卡**：`max-width: 1080px`，居中，内边距 `48px 56px`（打印时 `16px 20px`、去阴影），圆角 12px。
- **封面**：居中；org 标签蓝字 `letter-spacing .08em` 13px；h1 32px；品牌·地点 14px 灰；日期行 14px；4 KPI 卡浅蓝底圆角 12px、大数字 26px 主蓝、涨跌小字（↑绿 / ↓红 / 持平灰）；平台口径小字 12px 灰。
- **数据窗口 note**：黄色底 `#FFF8E7` + 琥珀描边圆角 8px（沿用样稿提示色，与主体蓝形成对比）。
- **目录**：h3 样式 + 有序列表，链接主蓝。
- **h2 模块标题**：20px、加粗、主蓝前景，**浅蓝背景底 + 左 5px 主蓝边 + 圆角 8px**（padding `10px 14px`），比正文（14px）明显大。
- **h3 小标题**：16px、加粗、蓝字，**更浅蓝背景底 + 左 3px 蓝边 + 圆角 6px**（padding `7px 12px`）。
- **表格**：圆角 10px（`table { border-collapse: separate; border-spacing: 0; overflow: hidden; border: 1px solid var(--line) }`），**表头浅蓝底** `#D7E6F6`、深蓝字加粗；偶数行 `var(--accent-soft-2)`；`.best` 行浅蓝底、`.weak` 行浅红底；目标品牌行蓝底。
- **趋势图卡**：圆角 12px 边框卡；内联 SVG 三序列（提及率=主蓝粗线、首位提及率=辅助蓝、SOV=琥珀），图例彩条、上周/本周虚线分隔、缺口说明；空状态保留。
- **策略卡**：`.prio` 深蓝 chip 白字；表格式内容（文章类型/候选投放来源/适配平台/生成时间/预期指标·标注运营目标）。
- **footer**：居中、灰、上边框，12px。

### 4.3 打印规则

```css
@media print { body { background: #fff; } .paper { box-shadow: none; margin: 0; max-width: none; padding: 16px 20px; } h2 { break-before: page; } .h2-first { break-before: auto; } }
```

`@page { size: A4; }` 与现有 Chromium 页眉页脚机制（数据窗口/生成时间/页码）保持。

## 5. 内容映射（模板 → context 字段）

| 位置 | 消费字段 | 说明 |
| --- | --- | --- |
| 封面 | org 标签 = 「GEO 运营」+ `report_meta.report_type_label`（周报/月报/季报）；`report_meta.title/location_label/subtitle/period_label/period_start/period_end/timezone/previous_period_label`；`overview.kpis`（4 张）| KPI 卡含上期值与变化；不可比时显示原因，不伪装变化；**时间统一项目时区 `YYYY-MM-DD HH:MM:SS`（无 T/偏移/毫秒；快照仍持久化 ISO 边界）** |
| 封面口径行 | `data_scope.platform_codes`、`sample_coverage.platform_count/prompt_set_count` | 平台端点/Prompt 集/选择规则小字 |
| 数据窗口 note | `data_scope`（当前/对比窗口、时区）、`work_citation_tracking.overview.query_scope`、`report_meta.generated_at` | 逐章窗口口径 + 生成时间 |
| 目录 | 静态三条（1 数据概览 / 2 指标分析 / 3 文章引用追踪）| — |
| 1.1 环比 | `periodic_comparison`（comparable/reason/rows）| 列：指标 / 本期 / 上期 / 变化 / 方向（上升/改善/持平/不可比）|
| 1.2 趋势 | `trend_series`（升级后 svg/points/gaps/status）| 3 序列 + 图例 + 虚线分隔 + 缺口提示 |
| 1.3 平台 | `platform_snapshots.platforms` + 新增 `summary` | best/weak 行 + 规则化最强/最弱结论句 |
| 1.4 竞品 | `competitor_board` + 新增 `summary` | 本品牌 `.best` 行；领先/差距结论句；无竞品提示 |
| 1.5 样本 | `sample_coverage` 全字段 | 两列表：指标 \| 数值（无数据不显示为零）|
| 1.6 洞察 | `platform_insights` | 非确定性标签 + 锚点 Run + 生成时间 |
| 2.1 优先级 | `source_optimization.priority_rows` | 高/中/低 chip、信源（来源类型+域名数）、核心问题、当前引用数、目标平台、预期指标（运营目标标注）|
| 2.2 策略卡 | `source_optimization.strategy_cards` | 大卡样式 |
| 3.1 概览 | `work_citation_tracking.overview` + 新增 `cited_work_count/citation_rate` | 指标\|数值\|说明 |
| 3.2 来源 | `source_stats` | 信源 / 作品数 / 被引作品 / 引用次数 |
| 3.3 明细 | `works` | 作品 / 来源 / 时间 / 引用次数 / 平台 / Prompt |
| 3.4 样例 | `samples` + 新增 auto insight 字段 | 卡片：标题/来源·日期·URL/覆盖平台·Prompt/**数据推导结论**（引用问题数、覆盖平台、引用时间窗、趋势方向——由 `geo_work_citation_event` 与 `geo_work_citation_daily` 事件事实规则化生成，无人工备注）|
| 3.5 总结建议 | `work_citation_summary` | 「非人工录入」标注 |
| footer | `report_meta` + 窗口字段 | 报告名 · 品牌（地点）· 数据概览窗口 · 作品窗口 · 来源 · 模板说明 |

**章节状态**：所有章节携带 `status`（complete/partial/unavailable/not_configured/not_applicable）+ `reason`；
**模块标题下不渲染状态胶囊**（用户确认 2026-08-24：去掉「complete 数据完整」类胶囊）——非 `complete`
状态的原因以正文浅色说明行（`.sec-note`）提示；空章节不得消失、`partial/unavailable` 不显示为零。

## 6. 后端最小增量（确定性、无 LLM）

1. **趋势图升级**（`competitive_periodic_context.py`）：`_trend_section` 按日聚合 3 项
   `mention_rate / brand_top1_mention_rate / share_of_voice`；`_build_trend_svg` 保持纯函数，
   按 `points[].period` 输出上周/本周虚线分隔与 3 组序列 polyline（序列色内联），保留缺口断线与空状态。
2. **表后结论句**：`_platform_section` 新增 `summary`（提及率最高→「最强」，最低→「最弱」，空数据不评判）；
   `_competitor_section` 新增 `summary`（目标 vs 领先竞品差距；无对手提示）。固定句式、可测试。
3. **作品概览扩展**（`competitive_periodic_work_citations.py`）：overview 增加 `cited_work_count`、
   `citation_rate`（按本周期 works 计算；零样本为 `null`，不显示为零）。
4. **样例数据推导结论**（同上文件）：移除恒为 `None` 的 `operational_note` 占位，新增由引用事件事实
   （`geo_work_citation_event` / `geo_work_citation_daily`）规则化生成的样例结论：引用问题数、覆盖平台、
   引用时间窗、相对上期的新增/趋势方向；与样例 URL/来源/平台/Prompt 同一只读事实源，无人工备注。
5. **删除行动项台账实体**：移除 `GeoReportOperationalAction` 模型、`report-actions` 四端点、
   schema/service、API 注册与专项测试，并从本分支未发布的迁移合并版本中移除建表；详见表 §10。

## 7. 明确不移植项

- 参考样稿 2.3「本周内容排期」（产品决策本期不上线）与 3.5「闭环」人工表格（已替换为 3.4 自动总结）。
- 样稿中的具体品牌、时间、数字、文案、P0/P1/P2 标签与「预期指标」数值（报告以「运营目标」标注或「暂无运营目标」）。

## 8. 测试与验收

- 更新 `test_competitive_periodic_html.py`：org 标签、4 KPI 卡、数据窗口 note、目录、h2/h3 背景样式类、
  浅蓝表头、best/weak 行、图例与分隔线、高/中/低 chip、运营目标 tag、3.5 非人工录入标注、footer；
  标题下无状态胶囊（`status-` 不可出现）、非完整状态理由文本仍在；`unavailable` 不显示为零。
- 更新 context 单测：3 序列趋势（含缺口/无数据）、平台/竞品结论句规则、overview 扩展字段。
- 更新 `test_competitive_periodic_pdf.py` 视觉项：固定富数据夹具导出 A4 多页 PDF，
  人工检查章节标题背景、表格圆角/表头、分页、中文字体、换行、无外网资源。
- 一期 `structured` 回归不变；change-note 增补「视觉改版」段落；`git diff --check`。

## 9. 风险与控制

| 风险 | 控制 |
| --- | --- |
| 表格圆角在 Chromium 打印丢失 | 使用 `overflow: hidden` + 独立 border + 顶部/底部单元格圆角作为兜底；PDF 视觉检查确认 |
| 标题背景底导致分页处难看 | h2 `break-before: page` 后正常起页；人工检查双页边缘 |
| 3 序列趋势误读 | 图例 + 序列色固定 + 「缺口不补零」说明保留 |
| 叙述句被当作统计结论 | 沿用「基于监测证据的优化分析」「自动计算」等固定标注 |

## 10. 精简运营台账（2026-08-22 用户确认）

报告全部内容由既有事实数据（观测、指标、信源、优化投影、`geo_tracked_work` /
`geo_work_citation_daily` / `geo_work_citation_event`）推导，不存在人工填写环节；
行动项台账没有报告引用、没有管理界面消费，保留将违反最小化与单一事实来源原则。

**结论：删除行动项台账。** 具体影响与同步：

| 对象 | 动作 |
| --- | --- |
| `GeoReportOperationalAction` 模型 / `report_operations_schemas.py` / `services/report_operations.py` / `api/report_operations.py` 及 `api/__init__.py` 注册 | 删除 |
| `test_report_operations_api.py` 等专项测试 | 删除；`test_migrations.py` 对应断言同步调整 |
| Alembic 迁移（本分支未发布的合并版本） | 移除 `geo_report_operational_action` 建表；不新增独立 drop 迁移 |
| 上游设计文档 §7.1 / §8.2 与实施计划任务 8 | 加「变更（2026-08-22）」注记：行动项台账移除；2.3 排期维持不上线；3.4 自动总结保留 |
| change-note `competitive-periodic-report-v2.md` | 删除行动项端点契约（含 API 增量草稿中的 report-actions）；增补「视觉改版 + 台账移除」段落 |
| 模板 | 3.4 卡片不再渲染「（人工运营备注，未维护）」占位；「预期指标/暂无运营目标」「自动计算，非人工录入」标注维持（如实说明无人工目标与自动来源）|

「预期指标」列在无行动实体后仍显示「暂无运营目标」+ 运营目标标注：这是如实状态（不存在人工目标），
不视为伪数据；若后续引入运营目标能力，再按独立实体设计接入。
