# 第二期 GEO 品牌竞争分析周期报告（PDF）设计

> 日期：2026-08-20
>
> 状态：设计完成，待实施
>
> 范围：监测域周期报告、GEO 生成域优化结果的只读接入、作品引用追踪、PDF 模板与必要的运营台账
> 设计依据：用户提供的《GEO品牌竞争分析报告-杭州宋城千古情.html》仅作为第二期报告的视觉和模块参考；其中品牌、时间、数字及文案均为示例，不是业务事实或实现指令。

## 1. 背景

当前平台已能按 `Prompt × Platform` 采集回答与引用，计算品牌、竞品、平台、趋势和信源指标，并已具备周期 PDF 报告、优化问题分析、文章生成及作品引用追踪能力。现有报告为结构化通用报告，本期不修改其模板、接口默认行为或既有 PDF 结果。

第二期报告采用参考 HTML 的信息结构，定位为面向运营复盘的“品牌竞争分析周期报告”。同一套模板覆盖周报、月报和季报；年报继续使用一期 `structured` 模板，本期不改动。它把下列事实放在同一份 PDF 中：

- 本报告周期与上期的品牌表现、平台差异和竞品表现；
- 被 AI 引用的外部信源与可验证的优化问题；
- 已发布作品被 AI 引用的结果和证据；
- 由运营人员维护的内容计划、预期目标和行动闭环。

报告必须区分三类内容：确定性监测事实、带证据的模型分析文本、人工录入的运营目标。不得把目标值、排期或模型建议呈现为已经发生的监测事实。

## 2. 目标与非目标

### 2.1 目标

1. 新增独立模板 `competitive_periodic_v2`，生成周报、月报和季报 PDF；年报及现有 `structured` 模板保持不变。
2. 复用已有 Observation、指标计算、竞品、信源、GEO 优化问题、文章和作品引用追踪数据，不重复采集或新建平行分析链路。
3. 覆盖参考 HTML 的“数据概览”“指标分析”“文章引用追踪”三大章节；对缺失数据明确展示不可用、待维护或无数据状态。
4. 固化跨周、跨月、跨季可比性、时间范围、数据完整度和来源口径，保证结果可审计。
5. 为内容排期、目标和行动复盘提供最小的结构化运营台账，使第二期报告能逐步完成闭环。
6. PDF 是二期报告唯一正式交付、存储和下载格式；HTML 仅作为预览和 Chromium 的渲染源，不作为周期报告的最终存档。
7. 指标计算优先复用现有 scope、指标注册、确定性聚合和作品引用服务；仅在现有能力不能安全提供报告所需字段时做最小增量。

### 2.2 非目标

- 不替换、重写或改变一期报告模板、Markdown/HTML 导出和单 Run 报告行为。
- 不新增 AI 平台采集、爬虫或外部内容发布能力。
- 不让 LLM 生成、覆盖或预测确定性 KPI。
- 不把文章“已生成”视为“已发布”，也不把作品“已登记”视为“已返稿”。
- 不在本期自动发布内容到第三方媒体或网站。
- 不恢复或猜测外部返稿台账的历史状态；未导入的历史信息只显示为不可用。

## 3. 方案选择

### 3.1 备选方案

| 方案 | 描述 | 结论 |
| --- | --- | --- |
| 在一期 `structured` 模板上增改模块 | 为现有 `ReportDocument` 追加周报卡片、引用追踪和运营区块 | 不采用。会改变一期版式和默认周期报告，且与通用报告的数据模型耦合。 |
| 独立二期上下文 + 独立 HTML 模板 | 复用已有统计服务，构建服务于周/月/季报的 context，渲染为单独 PDF | 采用。隔离清晰，可保留一期默认行为，也能按模块管理数据完整度。 |
| 新建独立报告子系统并复制采集/分析逻辑 | 单独维护项目、指标和引用统计 | 不采用。会形成重复事实来源，违背现有监测域的单一事实原则。 |

### 3.2 总体架构

```text
Observation / 指标 / 竞品 / 信源分析 ───────┐
GEO 优化问题 / 骨架分析 / 文章生成快照 ───────┼─> CompetitivePeriodicContext
作品引用追踪 / 引用证据 ──────────────────────┤        ↓
运营行动、内容排期、返稿台账（新增） ────────┘   competitive_periodic_v2.html.j2
                                                        ↓
                                                Chromium 打印为 PDF
                                                        ↓
                                                   GeoReport / OSS
```

二期模板只读取已完成的监测和生成结果；报告生成任务不得触发采集、优化分析、文章生成、链接检查或任何第三方发布动作。

## 4. 模板隔离与报告生命周期

### 4.1 模板标识

新增报告模板代码：

| 模板代码 | 适用报告类型 | 行为 |
| --- | --- | --- |
| `structured` | 现有 `single_run`、`weekly`、`monthly`、`quarterly`、`yearly` | 保持当前默认和现有渲染链路。 |
| `competitive_periodic_v2` | `weekly`、`monthly`、`quarterly` | 新增的第二期品牌竞争分析周期 PDF；`yearly` 不适用。 |

`report_type` 继续表示自然周期类型，不能用“第二期”另造一个报告类型。`template_code` 表示版式和上下文契约。二者分离后，同一项目、同一自然周期可以同时保存一期结构化报告与二期竞争报告。

### 4.2 `GeoReport` 扩展

为报告元数据新增以下字段并迁移历史记录：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `template_code` | `varchar(64)`，非空，默认 `structured` | 选择渲染器和上下文构建器。 |
| `data_scope_snapshot` | JSON，可空 | 二期报告生成时保存数据范围、选中 Run、Prompt、平台、优化分析和引用查询范围的轻量快照；不保存完整原始回答或凭证。 |
| `data_completeness` | `varchar(16)`，可空 | `complete`、`partial`、`unavailable`；用于报告中心和 PDF 提示。 |

周期报告唯一约束由 `(project_id, report_type, period_start, period_end, format)` 改为包含 `template_code` 的组合。历史报告统一回填 `structured`。`competitive_periodic_v2` 与 `yearly` 或非 PDF 组合必须被模型/服务校验拒绝。

### 4.3 触发与调度

现有全项目周期任务继续生成 `structured` 周/月/季/年报告，不因本设计改变任何项目的默认输出。

新增“项目模板订阅”配置。**产品决策（2026-08-21）**：二期自动周期报告**默认对全部 active 项目生成**，订阅作为停用与范围配置手段（`enabled=false` 的项目跳过且不删除历史 PDF；`prompt_ids` 勾选统计范围，空 = 全量）。建议表 `geo_report_template_subscription`：

| 字段 | 说明 |
| --- | --- |
| `project_id`、`template_code`、`report_type` | 唯一订阅身份；二期为 `competitive_periodic_v2 + weekly/monthly/quarterly`。 |
| `enabled` | 停用开关：`false` 的项目不随周期批次生成（默认不建行 = 生成）。 |
| `location_label` | 封面展示地点，可空。 |
| `display_title`、`display_subtitle` | 可选展示文案；为空时回退项目报告标题/副标题。 |
| `created_at`、`updated_at`、租户字段 | 审计与租户隔离。 |

手工接口在原有周期报告创建请求中新增可选字段：

```json
{
  "report_type": "weekly",
  "period_start": "2026-08-10T16:00:00Z",
  "period_end": "2026-08-17T16:00:00Z",
  "template_code": "competitive_periodic_v2",
  "enqueue": true
}
```

省略 `template_code` 时仍为 `structured`。二期模板仅接受其 `report_type` 对应的自然周、自然月或自然季边界；传入年报、非法边界或无项目权限时，返回现有报告参数/权限错误；不静默回退一期模板。

可新增周期预览接口，接收相同的周期和 `template_code`，只返回 HTML，不建报告记录、不投递任务、不调用 OSS。现有单 Run `template=structured` 预览保持不变。

二期订阅批次（`Asia/Shanghai`：周报每周一 07:00、月报每月 1 日 07:15、季报每个自然季度首月 1 日 07:30）**默认对全部 active 项目生成二期报告**，`enabled=false` 的订阅项目跳过；不改变一期四类全项目周期任务。批次只等待既有数据落库，不等待或触发 LLM；优化投影尚未就绪时按章节状态生成 `partial` 报告。

### 4.4 渲染策略

- 新建 `competitive_periodic_v2.html.j2`，复用参考 HTML 的静态 CSS、分页和 SVG 风格，所有数据来自受控 context。
- 二期采用与一期默认一致的链路：`Jinja HTML -> html_to_pdf.render_pdf_from_html() -> Playwright sync_api -> Chromium page.pdf() -> OSS`；共用 `REPORT_PDF_ENGINE`（默认 `chromium`）、`REPORT_PDF_RENDER_TIMEOUT_MS` 和 `REPORT_CHROMIUM_EXECUTABLE_PATH` 配置，不另起 PDF 技术栈。
- 一期已有的 `REPORT_PDF_ENABLE_FALLBACK` / ReportLab 行为保持不变。二期在尚未实现章节等价的 ReportLab 渲染器前，即使全局开启该兜底，也必须以可重试失败结束，**不得**交付缺章 PDF；这是一项交付完整性约束，不改变默认 Chromium 链路。
- 模板不加载外部 JavaScript、字体、图片或网络资源；图表使用服务端构建的内联 SVG，确保 OSS 后的 PDF 可复现。
- HTML 中所有普通文本做转义；仅经白名单净化的受控富文本可使用安全 HTML 输出。

### 4.5 PDF 存储、导出与视觉模板

二期报告沿用周期报告的 `format='pdf'` 约束。报告任务完成后，PDF 字节写入现有 OSS 链路，`GeoReport` 仅保存 OSS 标识、校验和、模板代码、生成状态和数据范围快照；不把可失效的下载 URL、外部凭证或 HTML 正文写入数据库。

生成和导出路径如下：

```text
CompetitivePeriodicContext
  -> competitive_periodic_v2.html.j2（仅预览/渲染源）
  -> Chromium 打印 A4 PDF
  -> GeoReport(format=pdf, template_code=competitive_periodic_v2)
  -> OSS 上传与业务确认
  -> 报告中心下载正式 PDF
```

本设计同时交付一份无业务数据的静态视觉样稿
`output/pdf/competitive-weekly-report-v2-template.pdf`。它覆盖五页 A4：数据概览、平台与竞品、信源优化、内容排期与作品引用、引用证据与行动闭环。样稿中的“待接入”“运营目标”和范围标签是字段占位与验收基线，不属于生产渲染实现，也不应作为 ReportLab 兜底来源。

正式实现时，HTML/Jinja 模板是唯一可维护的视觉源；每次模板改动均需用固定富数据夹具导出 PDF，并与该样稿检查章节顺序、页眉页脚、A4 边距、表格换行、中文字体和状态提示是否一致。对外导出只返回已完成的 PDF 文件。

## 5. 数据范围与统一口径

### 5.1 时间边界

项目时区使用项目配置，缺省 `Asia/Shanghai`。所有报告周期均左闭右开并持久化为 UTC aware 时间；二期根据 `report_type` 计算自然周期：

| 二期类型 | 当前周期 | 对比周期 | 报告名称 |
| --- | --- | --- | --- |
| `weekly` | `[周一 00:00, 下周一 00:00)` | 紧邻前一自然周 | GEO 品牌竞争分析周报 |
| `monthly` | `[当月 1 日 00:00, 下月 1 日 00:00)` | 紧邻前一自然月 | GEO 品牌竞争分析月报 |
| `quarterly` | `[自然季首月 1 日 00:00, 下季首月 1 日 00:00)` | 紧邻前一自然季 | GEO 品牌竞争分析季报 |
| `yearly` | 不适用于二期 | — | 继续使用一期 `structured` 年报 |

报告同时维护以下互不混淆的窗口：

| 名称 | 用途 | 口径 |
| --- | --- | --- |
| 当前监测窗口 | KPI、趋势、竞品、信源 | 当前报告周期内的 `daily_latest` 可用 Run。 |
| 对比监测窗口 | 环比 KPI 和趋势基线 | 紧邻前一同类型自然周期，且必须满足可比性规则。 |
| 作品发布窗口 | “本报告周期发布的 GEO 作品”清单 | `TrackedWork.published_at` 落在当前报告周期。 |
| 作品引用窗口 | 作品被引用的统计和证据 | 由报告配置的截至时间或监测窗口确定，基于 `WorkCitationEvent.business_at`。 |
| 返稿窗口 | 外部交付/返稿台账 | 仅在新台账存在时按 `delivered_at` 统计。 |

页脚必须逐项输出这些窗口及数据生成时间，不得把作品发布时间、引用发生时间和返稿时间写成同一时间范围。

### 5.2 可比性规则

本报告周期与上期的 KPI 只有同时满足下列条件时才显示变化值：

1. 两期均存在有效 Observation；
2. 使用相同的 Prompt 集版本和相同 Prompt 范围；
3. 使用相同的平台端点集合；
4. 数据完整度均为 `complete`，或报告明确为相同、可接受的 `partial` 覆盖；
5. 目标品牌和竞品配置在比较范围内可追溯。

任一条件不满足时，报告保留当前值，并将对比值和涨跌显示为“不可比”，同时说明原因。不得用不同问题集、不同平台集合或空分母计算环比。

### 5.3 指标定义

所有数值复用监测域当前确定性指标实现；二期渲染器不复制公式。

| 展示指标 | 数据来源/规则 |
| --- | --- |
| 提及率、首位提及率、Top3、Top10、SOV、综合排名 | 复用已公开的品牌指标和同一 scope 的聚合逻辑。 |
| Top10 | 直接复用现有品牌 Top10 指标及同一 scope 聚合结果，不重新计算或新增 Top10 指标注册。无分母为 `null`，不能在 Jinja 中计算。 |
| 平台快照 | 在同一监测 scope 下按平台分别聚合；平台名称取平台元数据，缺失时按既有安全回退显示 code。 |
| 竞品排名 | 仅包含 `target` 与已启用的 `competitor` 品牌；候选品牌、知识库竞品不自动进入榜单。 |
| 趋势曲线 | 均按 `daily_latest` 聚合且保留缺口、不以零填充：周报显示本周及上周的日粒度（14 日）；月报显示本月及上月的周粒度；季报显示本季及上季的月粒度。 |
| 样本量 | 显示有效 Observation、失败/缺失数量、Prompt 数、平台数和引用来源数；无数据不是零。 |

## 6. 二期报告上下文契约

新增 `build_competitive_periodic_context(db, project_id, report_type, period_start, period_end, options)`。它应先复用 `resolve_observation_scope`、`build_observation_periodic_report_context` 及已有 read service，再只对二期版式做适配；函数负责组装，不在模板内查询数据库或计算指标。

顶层 context 至少包括：

```text
report_meta
data_scope
overview
periodic_comparison
trend_series
platform_snapshots
competitor_board
sample_coverage
source_optimization
work_citation_tracking
work_citation_summary
section_statuses
```

每个章节均携带 `status`：`complete`、`partial`、`unavailable`、`not_configured` 或 `not_applicable`，以及非敏感的 `reason`。模板必须渲染状态提示，不能因为字段为空而消失整章。

### 6.1 数据概览（HTML 第 1 章）

| 子模块 | context 字段 | 数据来源 | 处理规则 |
| --- | --- | --- |
| 首屏四 KPI | `overview.kpis` | 品牌公共指标 | 显示当前值、上期值、可比状态及变化。 |
| 核心指标环比 | `periodic_comparison` | 当前/上期同口径 scope | Top10 复用统一指标层的已有结果；不可比时不显示伪变化。 |
| 趋势图 | `trend_series` | Observation 事实 | 周/月/季按第 5.3 节对应粒度生成数据点和内联 SVG 路径；缺口可见。 |
| 平台快照 | `platform_snapshots` | 平台级指标 | 显示提及、首位、Top3、Top10、SOV、综合排名和覆盖样本。 |
| 竞品对比 | `competitor_board` | 品牌竞争指标 | 目标品牌单独视觉标记；全部排名使用同一 scope。 |
| 样本说明 | `sample_coverage` | Prompt、Observation、Citation | 列表与总数的统计窗口一致；“未提及样本”基于品牌识别事实。 |

### 6.2 指标分析/优化信源（HTML 第 2 章）

该章的事实基础分为两层：

1. 监测域信源分析提供来源/域名、来源类型、引用数量、引用率、平台分布和 URL 明细；
2. GEO 生成域优化分析提供 Prompt、优先级、待优化平台和经证据约束的 `optimization_reason`。文章候选服务可给出可投放的被引网页信源、适配平台和文章类型。

**依赖边界：** `geo_monitoring` 不得反向导入 `geo_generate` 的 ORM、服务或 API。为使报告能够读取生成域结果，监测域定义只读的“生成报告投影”模型与写入服务；GEO 生成域在优化分析或文章状态成功落库后，调用该监测域服务写入脱敏快照。二期报告只读监测域的投影与监测事实。历史可用生成结果由生成域受控回填任务补投影，不在报告生成任务中跨域查询或调用 LLM。

| 子模块 | 可自动填充字段 | 不可自动视为事实的字段 |
| --- | --- | --- |
| 信源集中度摘要 | 来源占比、平台分布、引用数、来源类型 | “某页面未覆盖某内容”的页面语义结论，除非骨架分析提供对应证据。 |
| 优先级表 | `priority`、Prompt、优化理由、受影响平台、当前引用数、来源类别 | “预计提升”数值。 |
| P0/P1/P2 策略卡 | 优化理由、候选投放来源、适配平台、文章类型、已生成文章标题 | 具体行动承诺、成功阈值和量化 uplift。 |
| ~~本报告周期内容区~~ | ~~已创建文章、目标信源、关联优化问题、适配平台~~ | ~~排期、负责人、真实发布状态、真实发布 URL~~（2.3 内容发布排期本期不上线） |

`optimization_reason` 可作为“优化诊断”显示，但必须标注为“基于监测证据的优化分析”，并关联分析周期。它不是确定性 KPI，不能修改统计数值。

### 6.4 现有分析 Agent 的适用性与结论

二期报告不在渲染或预览链路中同步调用 LLM。对现有分析阶段任务的评估如下：

| Agent 任务 | 当前输入和产出 | 对二期总结文本的作用 | 结论 |
| --- | --- | --- | --- |
| `classify_recommendation` | 对单条回答输出推荐意图、置信度和证据 | 间接支撑确定性的推荐率/意图统计；不产出周期、信源或作品叙述 | 复用其已落库结果，不把它当文本生成器。 |
| `assess_risk` | 针对单个 Run × 平台，以有效回答数、可见度、引用率、推荐率、竞品差距生成风险等级/摘要 | 可作为“锚点 Run 平台风险洞察”提示；缺少跨期、信源、作品和行动输入，不能代表周/月/季总结 | 可选只读展示，必须标明锚点 Run 和生成时间；不纳入总览结论。 |
| `generate_insights` | 针对单个 Run × 平台输出平台摘要、缺口和 P0/P1/P2 建议 | 可作为同一锚点 Run 的平台建议；无跨期比较、引用证据和运营台账语义 | 可选只读展示，必须标明其非确定性分析属性；不作为周期章节通用总结。 |

**决策：本期不新增报告 Agent。** 第 1、3 章的总结性阐述由确定性“叙述组装器”根据已计算 KPI、可比状态、缺口、来源/作品事实和章节状态生成固定、可审计的句式；第 2 章复用带范围和证据约束的 `optimization_reason`，运营部分只显示台账事实及运营备注。这样能完整覆盖模板所需的事实性说明，且不会让 LLM 改写数值或在导出时引入额外失败路径。

若后续产品明确要求超出固定叙述的自由文本跨期总结，才另行设计一个报告专用异步 Agent：输入必须包含 `section_code`、周期类型/边界、已核验事实、指标 ID、证据引用和数据完整度；输出必须包含摘要和可追溯证据引用。它不得在 PDF 渲染器中调用，也不得写入或覆盖任何确定性指标。本设计不包含该增量。

### 6.3 作品引用追踪（HTML 第 3 章）

| 子模块 | 数据来源 | 实施要求 |
| --- | --- | --- |
| 引用总览 | `TrackedWork`、`WorkCitationEvent`、日聚合 | 按作品发布窗口过滤，并显示 `query_scope`。 |
| 发布来源统计 | 作品来源 + 引用事件 | 新增报告专用聚合，不能直接复用全库存汇总。 |
| 作品明细 | 作品、URL、发布时间、平台/Prompt 关联 | 支持来源、发布时间、引用次数、平台、Prompt 和数据状态。 |
| 有效引用样例 | 作品引用证据 | URL、来源、平台、Prompt 均从事件事实读取；分析心得只能是运营备注。 |
| 截至日期对比 | 引用事件 `business_at` | 可重算“截至某日的系统引用事实”；不能称为“返稿台账”。 |

作品追踪功能关闭、尚未配置作品、或引用查询范围为部分可用时，章节保留并提示原因。`partial` 不得显示为引用数为零。

**3.4 作品引用总结与行动建议（自动计算，非人工录入）**：3.4 节内容由作品引用追踪模块的 summary 与趋势数据推导得出，不是运营人员手工填写：
- 确定性部分：引用总览（作品数、引用数、被引作品数与引用率）、来源分布、引用趋势方向（按引用事件 `business_at` 日聚合，前半/后半窗口比较得出上升/下降/持平）；
- 行动建议为基于上述事实的固定规则化句式（如引用率为零 → 建议核查收录；引用集中于单一来源 → 建议扩展渠道；趋势下降 → 建议复盘投放），每条建议可追溯到对应事实；
- 叙述组装沿用固定可审计句式，不把建议呈现为已发生事实；
- LLM 生成作为**可选异步扩展**：若产品后续要求自由文本总结，另行设计报告专用异步 Agent（输入已核验事实、周期边界、指标 ID、证据引用与完整度；输出摘要与证据引用），不得在 PDF 渲染链路中同步调用 LLM；本期不接入。

## 7. 新增运营台账

参考 HTML 中的排期、预期提升、返稿台账和动作复盘不属于现有监测事实。为完整覆盖这些模块，新增下列最小实体；它们均在项目与租户边界内管理。

### 7.1 行动项 `geo_report_operational_action`

用途：记录可复盘的优化行动，而非把行动文本嵌入 PDF。

| 字段 | 说明 |
| --- | --- |
| `project_id`、`period_start`、`period_end` | 所属项目和计划周期。 |
| `priority`、`action_type` | P0/P1/P2 与 `source`、`content`、`publication`、`other`。 |
| `title`、`description` | 行动内容。 |
| `linked_source_domain`、`optimization_issue_id`、`article_id`、`tracked_work_id` | 可选的可追溯关联。 |
| `target_prompt_ids`、`target_platform_codes` | JSON 数组，限定影响范围。 |
| `expected_metrics` | 人工运营目标，例如目标指标、基线、目标值；必须带 `kind: target`。 |
| `owner`、`status`、`completed_at` | 负责人和生命周期：`draft/planned/in_progress/completed/cancelled`。 |
| `result_summary`、`actual_metric_snapshot` | 完成后录入的结果与实际指标快照。 |

报告中的“预期指标”只能从 `expected_metrics` 读取，并固定显示“目标”；实际结果只能从同一范围下重新计算或 `actual_metric_snapshot` 读取。二者不得混排。

> 变更（2026-08-21 产品确认）：报告 3.4 节不再展示人工行动台账，改由作品引用追踪计算数据自动生成“作品引用总结与行动建议”；行动项表与 API 保留，供运营在其他界面维护，报告不直接引用。
>
> 变更（2026-08-22）：`geo_report_operational_action` 与 report-actions API 已删除（无消费者，报告纯数据推导）；恢复时按本节规则重新实现。

### 7.2 内容发布计划（本期不建表，规则存档）

> 变更（2026-08-21 产品确认）：2.3 内容发布排期本期不上线，`geo_content_publication_plan` 表与 API 均不落地；下表为后续恢复时的字段规则存档。

用途：将“文章生成”与“实际发布”分离。

| 字段 | 说明 |
| --- | --- |
| `project_id`、`article_id` | 关联生成域文章；`article_id` 可空，允许先建计划。 |
| `optimization_issue_ids`、`target_prompt_ids`、`target_platform_codes` | 计划解决的问题和目标范围。 |
| `publication_source`、`article_title`、`article_type` | 投放来源及内容信息快照。 |
| `planned_publish_at`、`owner`、`status` | 排期和状态：`draft/planned/published/cancelled`。 |
| `published_url`、`published_at` | 仅 `published` 状态可填写；可一键创建/关联 `TrackedWork`。 |
| `success_criteria` | 人工验收标准，标记为运营目标。 |

> 变更（2026-08-21 产品确认）：2.3 内容发布排期**本期不上线**，不建 `geo_content_publication_plan` 表、不提供排期 API；后续上线时按本节规则重新建表实现。

### 7.3 返稿事实（变更：不建独立台账表）

> 变更（2026-08-21 产品确认）：返稿事实统一由监测域作品表 `geo_tracked_work` 提供（其 `source_url` / `published_at` / `source_name` 即外部交稿后的返稿信息），不另建 `geo_work_delivery_ledger` 平行表；作品单条新增与批量上传复用既有能力。发布窗口即返稿窗口。

| 字段 | 说明 |
| --- | --- |
| `project_id`、`tracked_work_id` | 项目内作品关联；允许在作品尚未登记时先录台账。 |
| `title`、`source_url`、`source_name`、`published_at` | 返稿条目快照。 |
| `delivered_at`、`delivery_status`、`batch_no` | 返稿日期、状态和批次。 |
| `created_by`、`created_at`、`updated_at` | 审计信息。 |

“截至 X 日返稿数”按 `TrackedWork.published_at < X 的次日 00:00` 统计；“截至 X 日被引用”按 `WorkCitationEvent.business_at` 统计。两个数字和两套口径不得相互替代。

## 8. API 与权限边界

### 8.1 报告接口

- 扩展 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic`：增加 `template_code`，默认 `structured`。
- 扩展报告列表和详情响应：增加 `template_code`、`data_completeness` 和可脱敏展示的 `data_scope_snapshot` 摘要。
- 新增二期周期预览接口，或在现有周期接口下提供无副作用预览子路径；禁止通过 Run 预览接口伪装周期数据。
- 报告中心可按 `template_code` 筛选；下载、状态和 OSS 行为继续复用现有报告生命周期。

### 8.2 运营台账接口

新增项目级 CRUD API，均使用既有项目租户访问校验、统一响应 envelope 和分页约定：

- `GET/POST/PATCH /projects/{project_id}/report-actions`（报告 3.4 不展示人工台账，API 保留供运营维护）
（2.3 内容发布排期本期不上线：不建表、不提供 `content-publication-plans` API，后续恢复时重新实现）
- 变更（2026-08-22）：`geo_report_operational_action` 与 report-actions API 已删除（无消费者，报告纯数据推导）；恢复时按本节规则重新实现
- `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2`

删除使用软删除或取消状态；已交付 PDF 不会被后续台账编辑回写。跨租户、跨项目的 `issue_id`、`article_id`、`tracked_work_id` 必须返回资源不可见语义。

## 9. 异常、完整度与安全

1. 监测数据不足：维持当前“无周期数据不创建空 PDF”规则；局部数据不足则生成 `partial` 报告并说明缺口。
2. GEO 优化分析未完成：第 2 章显示“未生成优化分析”，不在报告任务中同步调用 LLM。
3. 作品引用追踪关闭或数据不可用：第 3 章显示功能状态与原因，不把 `unavailable` 变为零。
4. Chromium 渲染失败：二期报告失败并按既有报告任务策略重试；不得生成 ReportLab 缩减版。
5. 报告任务、PDF 渲染、OSS 上传及可能的通知均位于数据库短事务之外；台账读取和快照保存使用短事务。
6. 日志、PDF、报告快照和 API 响应不得包含密钥、token、完整原始回答或未授权用户信息。
7. 所有 LLM 生成文本必须能追溯到分析 ID 和时间范围；LLM 失败不影响确定性数据概览和作品引用统计。

## 10. 数据库迁移与兼容性

本设计预计至少包含以下迁移：

1. `geo_report` 增加 `template_code`、`data_scope_snapshot`、`data_completeness`；回填历史模板；替换周期唯一约束。
2. 创建 `geo_report_template_subscription`。
3. 创建 `geo_report_operational_action`。
4. 创建 `geo_content_publication_plan`。
5. 创建 `geo_work_delivery_ledger`。

所有迁移必须以当前 Alembic head 为父 revision，不改写既有迁移。生产升级前按既有规范备份数据库和报告存储；应用回滚不默认 downgrade 数据库。

## 11. 实施阶段

### 阶段 A：独立模板和确定性数据概览

- 增加 `template_code`、二期 HTML、Chromium 专用渲染与二期 context。
- 接入当前/上期 KPI、按报告类型变化的趋势粒度、平台快照、竞品、样本和来源统计。
- 直接复用现有 Top10 指标；不新增指标注册、排名统计或平行聚合逻辑。
- 支持手动生成、预览、报告中心识别和范围快照。

验收后，第二期 PDF 可完整展示第 1 章。

### 阶段 B：优化分析与作品引用追踪

- 只读接入优化问题、候选发布来源、已生成文章和信源事实。
- 接入作品发布窗口、来源统计、作品明细和引用证据。
- 统一 `query_scope`、引用截至时间和章节完整度显示。

验收后，第 2 章的事实诊断和第 3 章除返稿/行动闭环外的部分可用。

### 阶段 C：运营闭环

- 实现模板订阅、行动项、内容发布计划和返稿台账。
- 在报告中区分运营目标、已排期、已发布、实际结果和返稿事实。
- 形成“上期动作—结果—本期延续”的可追溯闭环。

只有阶段 C 完成后，才允许按参考 HTML 原意展示“发布排期”“返稿台账”和“上期结论”。

## 12. 测试与验收

### 12.1 单元与集成测试

| 类别 | 核心断言 |
| --- | --- |
| 模板隔离 | `structured` 的现有输出、默认触发和预览不变；同一自然周期可保存两个模板的报告。 |
| 周期/可比性 | 自然周/月/季边界、项目时区、Prompt 集版本和平台集合不一致时不显示环比；二期年报被拒绝。 |
| 指标 | 提及/首位/Top3/Top10/SOV/综合排名复用统一口径；空分母为 `null`，不为零。 |
| 趋势/样本 | `daily_latest`、周/月/季对应粒度、缺失时点和失败样本展示正确。 |
| 竞品 | 只含目标与启用竞品；多竞品、无竞品和品牌配置变更均有明确状态。 |
| 信源/优化 | 信源聚合正确；优化理由带分析范围；LLM 文本不覆盖 KPI。 |
| Agent 边界 | 构建/预览报告不触发 LLM；已有 `PlatformInsight` 如展示必须带锚点 Run 与非确定性标签，且不替代周期结论。 |
| 作品追踪 | 作品发布窗口、来源分组、证据、`complete/partial/unavailable` 和截至日期计算正确。 |
| 台账 | 行动项目标带 `target` 标签；3.4 总结与建议全部来自作品引用计算数据（非人工录入）；2.3 排期不在报告中展示。 |
| 渲染 | Chromium 生成 PDF 成功、核心标题/表头/状态提示存在；Chromium 失败时二期不走 ReportLab 兜底。 |
| 权限与安全 | 租户隔离、项目资源关联校验、HTML 转义、无敏感数据泄露。 |

测试使用 SQLite、Stub broker、mock HTTP 和 Fake LLM，不访问真实 AI 平台、OSS 或外部媒体。PDF 视觉验收除自动检查外，需使用固定富数据夹具进行人工分页、表格换行和中文字体抽检。

### 12.2 完成标准

1. 二期周报、月报和季报可独立生成、预览、存储和下载，且一期行为与输出不受影响；二期年报请求被明确拒绝。
2. 每个 HTML 模块均显示真实数据、明确的无数据状态，或标明为人工运营目标；不出现虚构数值。
3. 环比、趋势、竞品和平台数据的范围可在 PDF 与报告元数据中追溯。
4. 作品发布、引用、返稿和行动时间窗清晰分离。
5. 二期 PDF 不依赖外网资源，Chromium 失败不会交付缺章 PDF。
6. 所有新增 API、迁移、租户校验、专项测试和受影响回归通过；实施分支按监测域规则补充 change-note，集成分支再同步总 API/原型文档。

## 13. 风险与控制

| 风险 | 控制措施 |
| --- | --- |
| 不同问题集或平台集合被拿来环比 | 严格可比性校验；不满足即显示不可比。 |
| LLM 建议被误读为统计结论 | 章节标签、分析 ID、证据范围和“非确定性分析”说明。 |
| 排期/目标与事实混淆 | 使用独立台账实体和固定文案“运营目标”。 |
| 作品引用部分可用时显示为零 | 传播 `query_scope` 与章节状态，不把 null 转 0。 |
| 现有 ReportLab 兜底丢失二期章节 | 二期模板只允许 Chromium 成功后交付。 |
| 周/月/季报重跑结果漂移 | 保存轻量 `data_scope_snapshot`；PDF 作为已交付快照，不回写。 |
| 模板发展反向污染一期报告 | 以 `template_code` 和独立 context/template/renderer 分流，禁止在一期模板中增加二期模块。 |

## 14. 实施前确认项

本设计已经固定的边界是“二期独立模板、一期不动、事实与运营目标分离”。实施开始前仅需产品确认下列运营规则：

1. 二期周/月/季报采用全部活跃 Prompt，还是允许在模板订阅中配置固定 Prompt 范围；
2. 自动周期报告默认只对显式订阅项目启用，还是在阶段 C 后向全部项目开放；**（已确认 2026-08-21：默认全部项目，订阅作为停用/范围配置）**
3. 返稿台账的录入主体、导入格式和已发布作品自动关联规则；
4. 行动项和排期的负责人是否需要接入现有用户/组织体系，或先以文本负责人落地。

在这些规则未确认前，阶段 A 和 B 仍可独立实施；阶段 C 的台账接口和前端交互不应擅自推断。
