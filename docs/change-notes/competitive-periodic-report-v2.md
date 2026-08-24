# 第二期 GEO 品牌竞争分析周期报告（competitive_periodic_v2）

> 分支：`dev-feat/zzy-report_template_V2`
>
> 设计：[2026-08-20-competitive-weekly-report-v2-design](../superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md)
> 计划：[2026-08-21-competitive-weekly-report-v2](../superpowers/plans/2026-08-21-competitive-weekly-report-v2.md)
> 数据概览调整设计：[2026-08-24-competitive-periodic-v2-overview-fixes-design](../superpowers/specs/2026-08-24-competitive-periodic-v2-overview-fixes-design.md)
> 数据概览调整计划：[2026-08-24-competitive-periodic-v2-overview-fixes](../superpowers/plans/2026-08-24-competitive-periodic-v2-overview-fixes.md)

## 变更摘要

新增独立二期报告模板 `competitive_periodic_v2`，支持 `weekly` / `monthly` / `quarterly` 三类 PDF 报告；`yearly` 继续使用一期 `structured` 模板。二期报告是面向运营复盘的“品牌竞争分析”报告，覆盖数据概览、指标分析与优化信源、作品引用追踪（含 3.4 自动总结与行动建议）三大块；同一项目同一自然周期可并存一期与二期报告。2.3 内容发布排期本期不上线。

- 二期 PDF 复用一期默认链路：`Jinja HTML -> html_to_pdf.render_pdf_from_html() -> Playwright/Chromium -> PDF -> OSS`，共用 `REPORT_PDF_ENGINE` / `REPORT_PDF_RENDER_TIMEOUT_MS` / `REPORT_CHROMIUM_EXECUTABLE_PATH` 配置。
- 二期在尚无章节等价的 ReportLab 模板前，Chromium 失败时报告失败并进入既有失败/重试流程，**绝不**交付缺章 PDF（不调用 `pdf_renderer.render_pdf()`，避免一期 fallback 行为影响二期完整性）。
- 指标全部复用现有确定性实现（`resolve_observation_scope` + `aggregate_brand_metrics` / `build_overview_metrics_payload` / `get_competitor_analysis` / `aggregate_brand_metrics_by_day`）；Top10 直接复用统一指标层的 `top10_rate`，无分母保持 `null`（不补零）。
- 环比可比性五条件（双期数据、Prompt 集版本、Prompt 范围、平台端点集合、数据完整度）任一不满足即显示“不可比”+ 稳定 reason code。
- 报告生成与预览不调用 LLM / Agent：总结由确定性叙述组装器生成；`optimization_reason` 只作为带分析批次锚点的优化分析展示。（2026-08-24 起报告不再展示 `PlatformInsight` 平台洞察模块，落库数据不受影响。）
- 生成域结果经监测域只读投影表（`geo_report_generation_projection`）提供给报告；`geo_monitoring` 无 `geo_generate` 反向依赖（有导入边界测试）。
- 二期报告全部由既有事实数据推导：3.4 自动总结、样例分析结论均来自引用事件事实；行动项台账（`geo_report_operational_action`）因无消费者已移除；二期订阅批次默认全项目生成，订阅 `enabled=false` 作为停用开关，不影响一期四类全项目周期任务。

## API 契约变化

| 操作 | 变化 |
| --- | --- |
| `POST /api/geo-monitoring/projects/{project_id}/reports/periodic` | 新增可选 `template_code`，默认 `structured`；`competitive_periodic_v2` 仅接受自然周/月/季，拒绝年报（40060）。 |
| `POST /api/geo-monitoring/projects/{project_id}/reports/periodic/preview` | 新增无副作用二期预览：不创建 `GeoReport`、不投递 Worker、不上传 OSS、不调用 LLM；受 `REPORT_PREVIEW_ENABLED` 控制。 |
| `GET /api/geo-monitoring/projects/{project_id}/reports` | 新增 `template_code` 筛选；响应新增 `template_code` / `data_completeness` / `data_scope_snapshot`（脱敏，仅 ID/边界/完整度/选择规则）。 |
| `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` | 管理二期自动周/月/季报订阅（`report_type` 枚举 weekly/monthly/quarterly）；唯一键 `project_id + template_code + report_type`。 |

（2.3 内容发布排期本期不上线：不建 `geo_content_publication_plan` 表、不提供 content-publication-plans API，后续恢复时重新实现）

错误码：非法模板/组合 `40060`；预览关闭 `40320`；周期无数据沿用 `PeriodicReportNoData -> failed`。

## 数据概览模块调整（2026-08-24）

- 周对比标签修正：`previous_period_label` 按项目时区计算 ISO 周/月/季（此前按 UTC 墙钟计算，跨周一/月初边界会错标一周，如第 34 周报告显示「对比第 32 周」，实为第 33 周；对比数据窗口本身不变）。
- 趋势图 x 轴：逐点输出日期标签（周报 MM-DD / 月报 Wnn / 季报 YYYY-MM），移除「上周/本周 + 起止区间」文本；上下期虚线分隔保留。
- 竞品对比表：移除「平均排名」「状态」列，新增「首位」（`top1_rate`）列；target + 竞品合并后按提及率全局降序（并列按提及数、brand_id），名次重排。
- 样本规模表：移除「Prompt 集」「排除批次」「引用来源」3 行；新增每核心词有效对话数（口径 = 有效回答，`{核心词名}总对话数`），未关联核心词的 prompt 归「未分组总对话数」（仅计数 > 0 展示）。
- 移除「1.6 平台洞察（非确定性分析）」模块（含 context 字段与 `section_statuses` 项；`PlatformInsight` 落库数据不受影响，仅报告不再展示）。
- API 影响：`GET /competitor-analysis` 的 board 行新增 `top1_rate` 字段（纯新增，无破坏）。
- 模板：仅 `competitive_periodic_v2`（一期 structured 不受影响）。

## 数据表与迁移

Alembic revisions（自 head `geo_monitoring_0046` 线性衔接，实施过程合并为单一版本）：

| Revision | 内容 |
| --- | --- |
| `geo_monitoring_0047` | `geo_report` 新增 `template_code`（默认 `structured`，历史回填）/ `data_scope_snapshot` / `data_completeness`；周期唯一约束加入 `template_code`（同周期双模板可并存）。 |
| `geo_monitoring_0048` | 新建 `geo_report_generation_projection`：生成域 → 监测域脱敏投影（`(project_id, source_type, source_id)` 唯一；source_type ∈ optimization_analysis/article）。 |
| `geo_monitoring_0047`（合并） | 二期报告结构变更合并为一个版本：`geo_report` 模板元数据 + 唯一约束；`geo_report_generation_projection` 投影表；`geo_report_template_subscription` 订阅表（含 `prompt_ids`）。行动项台账 `geo_report_operational_action` 因无消费者已移除，不建表；2.3 排期不建表；返稿由作品表提供。 |

- `article_id` / `optimization_issue_id` / `tracked_work_id` 只保存外部 ID，不建立跨域外键；可见性经监测域作品表与投影表校验。
- 生产升级前按既有规范备份数据库与报告存储；应用回滚不默认 downgrade 数据库。

## 指标口径与可比性

- 所有 KPI（提及率、首位提及率、Top3、Top10、SOV、综合排名、平均排名）来自统一指标层同一 scope 聚合；空分母为 `null`（`—`），不显示为 0。
- 趋势：周报 = 当前/上周 14 日（日粒度）；月报 = 当前/上月（ISO 周粒度，分子分母求和后重算）；季报 = 当前/上季（自然月粒度）。缺失时点为 gap，不补零；SVG 由已计算数据纯函数生成（内联，无外网资源）。
- 可比性 reason code：`no_current_data` / `no_previous_data` / `prompt_set_version_changed` / `prompt_set_changed` / `platform_endpoints_changed` / `data_completeness_changed`。
- 竞品榜只含 `target` 与启用的 `competitor`；无竞品时章节 `partial` + `no_competitors`。
- 优化分析优先级枚举为 `high/medium/low`（生成域），报告映射显示“高/中/低”；不出现 P0/P1/P2 策略卡中的伪优先级。
- 作品引用：发布窗口 = `TrackedWork.published_at ∈ 报告周期`；引用窗口 = `resolve_citation_query_scope`（business_at 左闭右开）；`partial` / `unavailable` 不显示为零。

## 视觉改版（2026-08-22）

预览 / PDF 由一期表格流改造为参考样稿同款的「居中文章流」信息结构与蓝色高端风：

- 文章流结构：封面（组织标识 / 报告标题 / 品牌地点 / 周期日期 / 首屏 4 KPI 卡 / 口径行）→ 数据窗口 note → 目录 → 第 1 章数据概览 → 第 2 章指标分析（优化哪个信源）→ 第 3 章文章引用追踪 → 文档 footer；章节 h2 各自成页起排，小节 h3 分页处不孤悬（`break-after: avoid`）。
- 蓝色高端风要点：h2 / h3 带浅蓝背景底（`--accent-soft` / `--accent-soft-2`）与左侧 accent 竖条；表格圆角（`border-radius` + `overflow:hidden`）配浅蓝表头（`--th` #D7E6F6）；偶数行条纹与 target / best / weak 行底色。
- 1.3 分平台快照 best / weak 行：最强行浅蓝底、最弱行浅红底，并附确定性结论句（并列最强附加「与最强并列」限定）。
- 趋势图：内联 SVG 三序列（提及率 / 首位提及率 / SOV）配图例（序列色块 + 标签）与上周/本周虚线分隔（`stroke-dasharray`），缺口断线不补零；图卡白底圆角。
- 数据窗口 note：封面后统一说明第 1 / 2 / 3 章各自口径（监测窗口、发布窗口、引用计算窗口 business_at 左闭右开）与生成时间。
- 目录与文档 footer（报告标题 / 数据概览窗口 / 作品发布窗口 / 来源 / 模板代码）并存；Chromium 页脚（监测与对比窗口、生成时间、第 N 页 / 共 N 页）每页呈现。
- 预览与 PDF 同源（同一 `competitive_periodic_v2.html.j2` 渲染源），样式零外网资源（字体走系统 / 镜像内嵌字体，SVG 内联）。
- 状态胶囊精简（2026-08-24 用户确认）：模块标题下不再渲染状态胶囊（如「complete · 数据完整」）；非 `complete` 章节（不可比 / 部分可用 / 未生成等）的状态原因改为正文浅色说明行（`.sec-note`）提示，信息不丢失；1.6 平台洞察的锚点 Run / 生成时间保留为小字行。
- 时间显示格式（2026-08-24 用户确认）：报告内全部时间（周期窗口、生成时间、作品发布时间、样例引用时间、策略卡生成时间等）统一为项目时区 `YYYY-MM-DD HH:MM:SS`，不带 T / 时区偏移 / 毫秒；`data_scope_snapshot` 仍持久化 ISO 边界（可审计）。

## 纯数据推导

- 3.4 有效引用样例的每条「分析结论」（insight 句）与 3.5 总结 / 行动建议全部由 `geo_work_citation_event`（引用事件聚合）与 `geo_work_citation_daily`（按日统计）规则化推导：作品级引用事实聚合 + 单作品 / 整体趋势方向（前半 / 后半窗口切半比较），固定可审计句式，不调用 LLM。
- 报告全部字段来自既有事实数据（监测指标、生成域只读投影、作品引用追踪），无人工填写实体；「运营目标」为固定标签文案（人工台账接入前显示「暂无运营目标」），不编造预期值。

## 台账移除（2026-08-22）

- 删除无人消费的行动项台账 `geo_report_operational_action`：模型（`GeoReportOperationalAction`）、report-actions API、schema、service、专项测试 `test_report_operations_api.py` 全部移除；未发布迁移不再建表（`geo_monitoring_0048` 实施合并，不新增 revision）。
- 本 change-note「待集成到总文档的清单」API 增量草稿已删除 report-actions 行；「测试」清单已删除 `test_report_operations_api.py`；「实施决策记录」决策 4 已追加「变更（2026-08-22）：行动项台账已移除」。
- 与设计文档 §7.1 / §8.2 追加注记、实施计划任务 8 注记一致：报告纯数据推导，恢复时按设计文档规则重新实现。

## 生成域 → 监测域投影

- 监测域：`geo_report_generation_projection` 表 + `upsert_generation_report_projection` / `list_generation_report_projections`（幂等，`(project_id, source_type, source_id)` 唯一）。
- 生成域：`backend/app/geo_generate/services/report_projection.py` 发布器，在优化分析 succeeded 与文章 completed 落库后以**独立短事务** best-effort 写入；失败仅记日志，不回滚生成业务。
- 快照脱敏：只保存分析时间窗、问题/优先级/平台 code/优化理由、文章标题/状态/目标来源/文章类型/关联问题；不保存完整提示词、reason_prompt、LLM trace、知识库正文或密钥。
- 回填脚本：`backend/scripts/backfill_generation_report_projection.py`（`--dry-run` / `--apply`，可定向 analysis/article）；不在报告任务或启动流程中运行。
- 依赖边界：`geo_monitoring` 不导入 `geo_generate`（`tests/geo_generate/test_layering_boundaries.py` 守卫继续通过）。

## 订阅与调度

- 二期订阅批次默认对全部 active 项目生成；订阅 `enabled=false` 作为停用开关（跳过且不删除历史 PDF）。一期四个全项目周期任务（周一 02:00 / 每月 1 日 03:00 / 季度首月 04:00 / 1 月 1 日 05:00）不变。
- 二期订阅批次（`Asia/Shanghai`）：周报每周一 07:00、月报每月 1 日 07:15、季报每个自然季度首月 1 日 07:30。
- 批次不等待或触发 LLM；优化投影未就绪时按章节状态生成 `partial` 报告。
- 停用订阅不删除历史 PDF。

## 部署与配置

- 无新增必需环境变量；Chromium/OSS 沿用现有配置。
- 生产镜像必须包含 Chromium 与中文字体（既有 `Dockerfile.playwright-base` 已含 `fonts-wqy-microhei`）；二期 PDF 依赖 Chromium 成功渲染，Chromium 不可用时二期报告失败并重试，不降级。
- `REPORT_PDF_ENABLE_FALLBACK` 一期行为不变；二期模板不受其影响（从不调用 ReportLab）。

## 测试

- 新增专项：`test_template_registry.py`、`test_competitive_periodic_scope.py`、`test_competitive_periodic_context.py`、`test_competitive_periodic_html.py`、`test_competitive_periodic_pdf.py`（含真实 Chromium smoke）、`test_competitive_periodic_api.py`、`test_competitive_periodic_sources.py`、`test_competitive_periodic_work_citations.py`（含 3.4 自动总结：引用率/来源分布/趋势方向/规则化建议）、`test_competitive_periodic_subscription.py`、`test_generation_report_projection.py`（监测侧）、`tests/geo_generate/test_report_projection_publish.py`（生成域侧，15 项）。
- 回归：`backend/tests/geo_monitoring` 全量、`backend/tests/geo_generate -k "optimization or article"`、`backend/tests/test_migrations.py` 全部通过；`test_report_volume_permissions.py` 已按入口本意修复（允许仅限文章轨迹日志目录的 mkdir/chown，报告存储零触碰）。
- PDF 视觉检查（真实 Chromium + pymupdf 栅格化）：周/月/季三份 PDF 均为 A4（595×841.9pt）、MicrosoftYaHei 中文字体嵌入、每页页脚含监测/对比窗口、生成时间与“第 N 页 / 共 N 页”页码、章节标题齐全、动态周期标签正确、不可比提示与原因渲染正确、3.4 自动总结与“非人工录入”标注渲染正确、无外网资源。

## 已知限制

- 首屏四 KPI 与环比表共用同一指标计算（数据概览侧重前四项，环比表含 SOV/排名）；与设计稿“首屏四 KPI”一致。
- `PlatformInsight` 以锚点 Run 非确定性洞察展示（1.6 平台洞察区块，含锚点 Run 与生成时间标注）；无生成时间列时由 `AgentExecution.finished_at` 推导、回退 Run `completed_at`。
- 返稿事实统一来自 `geo_tracked_work.published_at`（产品决策 3），发布窗口即返稿窗口；“截至某日返稿数”与“截至某日被引用”（`WorkCitationEvent.business_at`）口径分离展示。
- 预览为 HTML（正式交付物仅为 PDF）；`GET /reports/{id}/download` 对 OSS-only 报告返回 40922（既有契约，不改动）。**下载功能由中台组在集成侧实现，本项目不提供**（产品确认 2026-08-21）。
- 前端（`frontend/`）未改动；报告中心二期筛选/订阅管理页面待前端计划。

## 实施决策记录（2026-08-21 产品确认）

| # | 决策 | 落地情况 |
| --- | --- | --- |
| 1 | 默认全量，保留每个项目可自行勾选问题的能力 | 订阅表新增 `prompt_ids`（空 = 全量）；勾选后随报告行 `data_scope_snapshot.prompt_ids` 快照保存，渲染时透传 `ObservationScopeRequest.prompt_ids`（当前/上期/趋势 scope 同口径）；手工触发接口也支持可选 `prompt_ids` |
| 2 | 默认全部项目，保留可订阅报名的功能 | `run_competitive_subscription_batch` 默认扫描全部 active 项目生成二期报告；订阅 `enabled=false` 作为停用开关（跳过且不删除历史 PDF）；订阅仍可配置封面地点/展示标题与 Prompt 范围 |
| 3 | 返稿事实统一来自 `geo_tracked_work`（作品表含返稿 URL 等信息），不另建台账 | 移除 `geo_work_delivery_ledger` 表（迁移 0049 不再创建）；报告作品引用章节 `overview.delivery_basis=tracked_work.published_at`，发布窗口即返稿窗口；作品单条新增/批量上传复用既有能力 |
| 4 | 负责人先以文本落地 | 行动项与内容发布计划均为文本 `owner`；后续接入用户体系时再升级。**追加变更：2.3 排期本期不上线；3.4 不再展示人工行动台账，改由作品引用追踪计算数据自动生成总结与行动建议（规则化句式，LLM 自由文本总结为可选异步扩展，不进渲染链路）**；变更（2026-08-22）：行动项台账已移除 |

## 代码审核修复记录（2026-08-22 第二轮 Codex 审核）

- **P0（订阅边界）**：产品决策已正式写入 spec（§4.3/§8.1/§14）与 plan（任务 9）：二期自动报告默认全部 active 项目，订阅 `enabled=false` 作为停用开关；行为不变。
- **P1-1 信源不可用伪装为零**：`_platform_citation_counts` 失败返回 None；引用数保持 null，章节 `partial` + `source_analysis_unavailable`（不把失败当零事实）。
- **P1-2 选中 Prompt 未参与预检**：scope 层 `prompt_ids` 只参与指纹、不裁剪 run 集合；预检新增按选中 Prompt 校验有效观测（`Observation.is_valid` 计数），无观测 → `no_data` 跳过，不建档投递。
- **P1-3 封面配置漂移**：封面配置（location_label/display_title/display_subtitle）在建档时刻随 `data_scope_snapshot` 快照；渲染只读快照，排队/重试期间修改订阅不影响已建档报告。
- **清理**：`tmp/` 调试文件已清理（保留 `tmp/v2-pdfs/` 验证证据）；预览自然边界测试并入正式 `test_competitive_periodic_api.py`（上一轮并入失败已修正）。
- 下载功能由中台组在集成侧实现，本项目不提供（40922 契约保持）。

## 代码审核修复记录（2026-08-22 第三轮 Codex 审核）

- **P1 封面快照失败丢失**：渲染覆盖 `data_scope_snapshot` 前合并保留建档时刻的 `subscription`；Chromium/OSS 失败后重试封面不回退（`test_p11_cover_snapshot_survives_failed_first_render`）。
- **P1 信源分页截断**：`_platform_citation_counts` 分页循环读取至 `sites.total`，超 500 站点不遗漏（`test_p12_source_pagination_reads_all_sites`）。
- **P1 信源列语义**：优先级表「信源」列改为监测信源事实（来源类型 + 域名数），「当前引用数」改为该 Prompt 周期内引用数（按 `prompt_ids` 过滤信源分析，逐 Prompt 聚合，失败传播 unavailable）；不再用 Prompt 类型充数。
- **P1 测试收集**：`tmp_p1b_tests.py` 的 3 个测试并入正式测试文件并删除临时文件（上一轮合并实际失败，本轮修正）。
- **plan 验收句**：任务 9 验收同步为「默认覆盖全部 active 项目（`enabled=false` 跳过）」。
- `tmp/` 已清理（仅保留 `tmp/v2-pdfs/` 验证证据）。

## 代码审核修复记录（2026-08-22 第四轮 Codex 审核）

- **P1 策略卡关联键错误**：`optimization_issue_ids` 是优化问题主键（issue_id），报告此前误用 `prompt_id` 匹配导致策略卡优先级恒为 `—`；已改为按 `issues[].issue_id` 关联（`test_strategy_card_links_by_issue_id_not_prompt_id`，issue_id 与 prompt_id 不同仍正确关联）。
- **P1 信源聚合 N+1**：新增 `get_source_facts_by_prompt`（一次 scope + 一次按 Prompt 分组的引用聚合），报告侧 `_prompt_source_facts` 改为单次批量调用（`test_prompt_source_facts_single_batch_call` 断言多 Prompt 仅调用一次）；失败仍传播 unavailable。
- **临时产物**：`tmp/` 已清空；PDF/HTML 验证证据移至 `output/pdf/`（与设计样稿同目录的受控资产）。

## 待集成到总文档的清单（集成分支执行）

以下为 `test` / 指定文档集成分支可直接应用的章节草稿；本功能分支不修改两份总文档与 `_integration-log.md`。

### docs/API接口文档.md 增量草稿

```markdown
### 周期报告创建（POST /api/geo-monitoring/projects/{project_id}/reports/periodic）

请求体新增可选字段：

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| template_code | string | structured | 报告模板：structured（一期）/ competitive_periodic_v2（二期，仅 weekly/monthly/quarterly，PDF） |

- `competitive_periodic_v2` + `yearly` 返回 40060「不支持报告类型」；模板缺失返回 40060。
- 二期报告文件名：`{品牌} {2026 年第 N 周 / 2026 年 M 月 / 2026 年第 Q 季度}品牌竞争分析报告.pdf`。
- 响应 `data.report` 新增：`template_code`、`data_completeness`（complete/partial/unavailable，生成后落库）、`data_scope_snapshot`（脱敏范围摘要）。

### 周期报告预览（POST /api/geo-monitoring/projects/{project_id}/reports/periodic/preview）

- 请求体：`report_type`、`period_start`、`period_end`、`template_code`（默认 structured；当前仅支持 competitive_periodic_v2）。
- 无副作用：不创建报告记录、不投递任务、不上传 OSS、不调用 LLM；受 REPORT_PREVIEW_ENABLED 控制（关闭返回 40320）。
- 返回 HTML（text/html），`Cache-Control: no-store`。

### 报告中心（GET /api/geo-monitoring/projects/{project_id}/reports）

- 新增查询参数 `template_code` 筛选；响应项新增 `template_code` / `data_completeness` / `data_scope_snapshot`。

### 二期模板订阅（GET/PUT /api/geo-monitoring/projects/{project_id}/report-template-subscriptions/competitive_periodic_v2）

- 查询参数 `report_type`（weekly/monthly/quarterly）；PUT 请求体：`enabled`、`location_label`、`display_title`、`display_subtitle`。
- 唯一键 project_id + template_code + report_type；仅二期模板可订阅（其余 40060）；停用不删除历史 PDF。

```

### docs/原型功能_API映射整合精简版.md 增量草稿

```markdown
### 报告中心（二期模板）

- 周期报告列表支持按模板筛选（structured / competitive_periodic_v2）；列表项展示模板代码、数据完整度与范围摘要。
- 「生成报告」弹窗新增模板选择；二期模板仅周/月/季可选（年报置灰）。
- 新增「品牌竞争分析」订阅管理：项目页可启用/停用二期自动周/月/季报，配置封面地点与展示标题。

### 二期报告页面（PDF 视觉参考）

- 文章流七块结构：封面（组织标识 / 报告标题 / 品牌地点 / 周期日期 / 首屏 4 KPI 卡 / 口径行）→ 数据窗口 note → 目录 → 第 1 章数据概览 → 第 2 章指标分析（优化哪个信源）→ 第 3 章文章引用追踪 → 文档 footer；共 3 章 13 小节（1.1～1.6 / 2.1～2.2 / 3.1～3.5）；页脚含监测/对比窗口、生成时间与页码。
```

### _integration-log.md 记录（集成分支执行时追加）

```markdown
- YYYY-MM-DD：按 docs/change-notes/competitive-periodic-report-v2.md 同步 API 文档（周期创建 template_code、周期预览、报告中心筛选、订阅）与原型映射（二期报告中心/订阅页面）；二期报告 PDF 视觉结构见该 change-note。
```
