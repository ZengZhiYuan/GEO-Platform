# 第二期 GEO 品牌竞争分析周期报告（PDF）实施计划

> 日期：2026-08-21
>
> 状态：待实施
>
> 设计依据：[第二期 GEO 品牌竞争分析周期报告（PDF）设计](../specs/2026-08-20-competitive-weekly-report-v2-design.md)
>
> 范围：后端报告、监测指标、周期任务、作品引用追踪、生成结果投影、运营台账与 API；一期 `structured` 报告、既有单 Run 报告和前端页面不在本次改动范围。

## 1. 实施原则与完成边界

### 1.1 不变项

- `structured` 是一期报告的默认模板；现有单 Run、周/月/季/年报告的触发、渲染、OSS 生命周期和接口默认值不得改变。
- `competitive_periodic_v2` 只允许 `weekly/monthly/quarterly + pdf`；`yearly` 继续使用一期 `structured`，不新增平行采集、排名或引用事实链路。
- 监测指标只能由 SQL/Python 的确定性实现计算；优化理由、文章建议、运营目标和实际监测结果必须以字段和视觉标签分离。
- `geo_monitoring` 不得导入 `geo_generate`。生成域只能向监测域写入报告用的只读投影，报告只能读取监测域实体和投影。
- 二期采用与一期默认相同的 `Jinja HTML -> Playwright/Chromium -> PDF -> OSS` 链路，并共用现有 Chromium 引擎、超时和可执行文件配置；直到二期存在章节等价的 ReportLab 渲染器前，Chromium 不可用或渲染失败时报告失败并按现有任务策略重试，禁止交付 ReportLab 缩减版。
- 指标、scope、竞品、信源和作品引用均先调用现有确定性逻辑；新增代码只能是二期 context 的最小适配或现有逻辑确实缺失时的最小扩展。
- 报告生成/预览不调用 LLM：`classify_recommendation` 的已落库结果仅间接支撑推荐率；`assess_risk` 与 `generate_insights` 仅可选显示为锚点 Run 平台洞察，不是周期总结。现阶段不新增报告 Agent。

### 1.2 交付顺序

| 里程碑 | 可交付能力 | 不包含 |
| --- | --- | --- |
| A. 独立二期报告骨架 | 模板选择、周/月/季元数据、数据范围、数据概览、PDF/预览 | 优化诊断、作品追踪、运营闭环。 |
| B. 分析与引用事实 | 信源优化诊断投影、作品引用汇总/证据 | 排期、返稿台账、行动结果。 |
| C. 运营闭环 | 模板订阅、行动项、3.4 作品引用自动总结与自动周/月/季报 | 前端管理页面；2.3 排期本期不上线（不建表/不提供 API）。 |

每个里程碑结束后均可生成二期 PDF。未接入的章节必须显示结构化状态，不得从 PDF 中静默消失。

### 1.3 测试约定

- 对每项外部可观察行为先写失败测试，再做最小实现。
- 复用 `backend/tests/geo_monitoring/reports/conftest.py` 的 SQLite 报告夹具；新增“跨周/月/季、多平台、多竞品、含作品引用”的专用 fixture，避免污染共享基础 fixture。
- 所有 Python、pytest、Alembic 命令使用 `backend\.venv\Scripts\` 下的显式可执行文件。
- 自动化测试使用 Stub broker、mock HTTP 与 Fake LLM；不得调用真实平台、真实 OSS 或外部发布渠道。

## 2. 里程碑 A：独立报告骨架

### 任务 1：建立模板注册表并扩展 `GeoReport` 元数据

**目标：** 让同一项目、同一自然周期能同时保存一期 `structured` 和二期 `competitive_periodic_v2` 两份 PDF，且不影响历史报告。

**文件：**

- 新增：`backend/app/geo_monitoring/reports/template_registry.py`
- 修改：`backend/app/geo_monitoring/reports/storage.py`
- 新增：`backend/alembic/versions/` 下从实施时现有 head 线性衔接的“二期报告模板元数据” revision
- 修改：`backend/tests/geo_monitoring/reports/test_report_model_fields.py`
- 修改：`backend/tests/geo_monitoring/reports/test_report_model_migration.py`
- 新增：`backend/tests/geo_monitoring/reports/test_template_registry.py`

**步骤：**

1. 写失败测试，定义两个模板代码及其允许的组合：
   - `structured` 维持现有全部报告类型和既有格式行为；
   - `competitive_periodic_v2` 只允许 `report_type in {'weekly','monthly','quarterly'}` 且 `format='pdf'`，拒绝 `yearly`；
   - 同项目同一自然周期、不同 `template_code` 可共存；相同模板重复触发仍复用同一报告。
2. 新建显式模板注册表，集中提供 `validate_template_for_report()`、模板显示名和 `is_chromium_only`，禁止在 API、存储和 Worker 内重复硬编码字符串。
3. 为 `GeoReport` 增加：
   - `template_code`：非空，服务端默认 `structured`；
   - `data_scope_snapshot`：可空 JSON，仅保存 ID、时间边界、完整度和选择规则；
   - `data_completeness`：可空枚举值 `complete/partial/unavailable`。
4. 修改周期唯一约束，加入 `template_code`；同时迁移全部历史行的模板代码为 `structured`。更新 ORM、创建服务和查询条件，避免旧记录因空值绕过唯一性。
5. 在迁移测试中验证升级后的表约束、历史回填、同周期双模板共存、同模板重复拒绝，以及 Alembic head 连通性。
6. 运行本任务专项测试，确认旧报告模型/存储测试仍通过。

**验收：** 旧请求不传 `template_code` 时返回和生成的仍是 `structured`；二期报告元数据可安全持久化，迁移不丢失旧记录。

### 任务 2：复用周期 scope、现有 Top10 与跨期可比性

**目标：** 让二期周/月/季报所有确定性 KPI 复用现有 `daily_latest` 选择和品牌指标，不在模板层重新计算。

**文件：**

- 修改：`backend/app/geo_monitoring/reports/observation_context.py`
- 修改：`backend/app/geo_monitoring/reports/renderer.py`
- 新增（仅在现有 scope 不能直接返回二期所需元数据时）：`backend/app/geo_monitoring/reports/competitive_periodic_scope.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py`

**步骤：**

1. 用现有周期上下文夹具写失败测试，锁定 `resolve_observation_scope` / `build_observation_periodic_report_context` 的 `daily_latest` 选择结果；先做 characterization test，再只提炼必要的可重用 helper，保证一期周期报告数值不变。
2. 直接复用已有 Top10 指标及其同一 scope 聚合结果；分母为空遵循现有指标的 `null` 语义，不要在 Jinja、前端或 report renderer 内写排名公式。
3. 不新增 Top10 指标注册、公共指标 API 字段或平行排名聚合；二期 context 只做现有结果的字段适配。
4. 在已有 scope 基础上构建当前周期、紧邻上期和趋势范围的只读适配：输入为项目、`report_type`、自然周期、项目时区和模板选项，输出选中 Run、Prompt、平台端点、有效/失败 Observation 计数。趋势粒度为周报日、月报周、季报月。
5. 实现 `ComparableScope` 判断：Prompt 集版本、Prompt ID 范围、平台端点集合、有效数据及完整度均满足设计稿规则才允许显示环比；否则输出 `not_comparable` 与稳定原因代码，不用零或空字符串模拟变化。
6. 覆盖周/月/季无数据、Prompt 集变更、平台集合变更、部分数据、空分母、跨时区边界和趋势缺点场景。

**验收：** 现有周期报告仍调用原有语义的 scope；二期获得可审计的 scope 快照和明确的 `comparable/not_comparable` 状态。

### 任务 3：构建二期确定性报告 context（第 1 章）

**目标：** 新增独立 `CompetitivePeriodicContext`，在不改 `ReportDocument` 和一期模板的前提下覆盖数据概览章节。

**文件：**

- 新增：`backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- 新增：`backend/app/geo_monitoring/reports/competitive_periodic_model.py`
- 修改：`backend/app/geo_monitoring/reports/renderer.py`（仅复用已公开 helper 时做最小提取）
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- 修改：`backend/tests/geo_monitoring/reports/conftest.py`

**步骤：**

1. 先写 context 单测，定义稳定的顶层对象：`report_meta`、`data_scope`、`overview`、`periodic_comparison`、`trend_series`、`platform_snapshots`、`competitor_board`、`sample_coverage`、`section_statuses`；`report_meta` 提供周/月/季动态标题、当前/上期和章节标签。
2. 定义统一的章节状态模型：`complete`、`partial`、`unavailable`、`not_configured`、`not_applicable`。每个状态必须带对用户安全的原因文本和机器可读 reason code。
3. 复用任务 2 的 scope 聚合目标品牌 KPI、平台快照、目标+启用竞品榜单、样本量和来源计数。禁止把 `candidate` 或知识库竞品混入“关注竞品”。
4. 生成与报告类型匹配的趋势点及内联 SVG 坐标数据：周报为当前/上周 14 日日点、月报为当前/上月周点、季报为当前/上季月点；缺失时点使用空点，不补零。趋势绘制函数只接收已计算的数据，不访问数据库。
5. 组装 `data_scope_snapshot`：自然周期、项目时区、选中 Run IDs、Prompt IDs、平台端点、比较状态、有效/缺失样本和生成时间。不得写完整回答、URL 查询参数、token 或密钥。
6. 通过测试覆盖每种报告类型的“完整数据”“仅当前期数据”“无竞品”“平台无数据”“无排名分母”“部分可用”场景，并对现有 `build_periodic_report_context()` 运行回归。
7. 实现不调用 LLM 的确定性叙述组装器：根据 KPI、比较状态、数据缺口和章节状态输出固定可审计句式；第 2 章仅复用已有带证据范围的 `optimization_reason`，运营区只读台账事实。若展示已有 `PlatformInsight`，只展示锚点 Run 的 `assess_risk` / `generate_insights` 内容，并附 Run/生成时间及“非确定性平台洞察”标签；不得将其汇总为周期结论。
8. 用 mock Agent/查询断言验证报告构建与预览均不会触发新的 Agent 或 LLM 调用；不新增报告 Agent。

**验收：** context 可在没有生成域和作品追踪数据时完整返回第 1 章，其他章节以 `not_configured`/`unavailable` 显式占位。

### 任务 4：实现独立 HTML 模板、Chromium PDF 与视觉回归

**目标：** 将已交付的静态 A4 样稿转为唯一可维护的 Jinja 渲染源，保证二期报告不影响一期 HTML/PDF。

**文件：**

- 新增：`backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- 新增：`backend/app/geo_monitoring/reports/competitive_periodic_renderer.py`
- 修改：`backend/app/geo_monitoring/reports/html_to_pdf.py`
- 修改：`backend/app/geo_monitoring/reports/storage.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py`
- 参考：`output/pdf/competitive-weekly-report-v2-template.pdf`

**步骤：**

1. 写 HTML 渲染失败测试：每个章节标题、所有表头、数据范围页脚、`unavailable` 状态和“运营目标”标签必须出现；空章节不得被删除。
2. 基于 PDF 样稿的五页结构实现 Jinja/CSS：数据概览、平台/竞品、信源优化、内容/引用概览、引用明细/行动闭环。周/月/季的标题、“本期/上期”、作品和行动标签均由 context 动态输出；所有文本默认转义，长域名和长 Prompt 强制换行。
3. 在独立 renderer 中生成内联 SVG 趋势图，输入为空/部分数据时绘制明确空状态；模板不加载网络资源、运行时 JavaScript或外部字体。
4. 在 `storage._render_report_content()` 中按模板注册表分派：
   - `structured` 继续现有上下文和渲染；
   - `competitive_periodic_v2` 使用新 context、HTML renderer 和 Chromium PDF。
5. 复用一期默认 `html_to_pdf.render_pdf_from_html()` 的 Playwright/Chromium 调用和配置；为二期模板添加完整性 guard。Chromium 抛错或全局 fallback 被触发时，二期任务应保留失败摘要并进入既有重试流程，绝不调用当前非等价的 `pdf_renderer.render_pdf()`。
6. 使用富数据 fixture 导出 PDF，断言为 A4、多页、无外网资源、关键标题文本存在；用 Poppler 渲染 PNG 并人工检查页眉页脚、页码、表格边界、中文字体、长文本换行和分页。
7. 运行现有 `test_html_report_renderer.py`、`test_pdf_template_renderer.py`、`test_html_to_pdf_*`，确认一期无回归。

**验收：** 二期 PDF 和预览来自同一 HTML/Jinja；Chromium 不可用时不交付缺章 PDF；一期输出字节/关键结构不变。

### 任务 5：接入报告创建、预览、列表和异步生成

**目标：** 让用户可手工生成/预览二期自然周、自然月或自然季报告，并在报告中心按模板识别；API 请求不同步渲染或上传。

**文件：**

- 修改：`backend/app/geo_monitoring/api/reports.py`
- 修改：`backend/app/geo_monitoring/reports/periodic_service.py`
- 修改：`backend/app/geo_monitoring/reports/storage.py`
- 修改：`backend/app/worker/actors/report.py`（仅当模板代码需显式传递时）
- 修改：`backend/tests/geo_monitoring/reports/test_api.py`
- 修改：`backend/tests/geo_monitoring/reports/test_report_center_api.py`
- 修改：`backend/tests/geo_monitoring/reports/test_report_preview_api.py`
- 修改：`backend/tests/geo_monitoring/reports/test_report_generation_oss.py`

**步骤：**

1. 写失败 API 测试：周期创建请求新增可选 `template_code`，默认 `structured`；`competitive_periodic_v2` 接受自然周/月/季，拒绝年报和各类型非法边界。
2. 扩展 `PeriodicReportTriggerRequest`、Pydantic 请求模型、`trigger_periodic_report_for_project()` 和文件命名；二期文件名按类型输出“品牌 + 2026年第 N 周/2026年M月/2026年Qn + 品牌竞争分析报告.pdf”，不覆盖一期文件。
3. 扩展报告详情/列表 payload 与筛选参数，返回 `template_code`、`data_completeness` 和脱敏 `data_scope_snapshot` 摘要。默认列表行为不变。
4. 新增项目周期报告预览端点，复用项目租户权限和二期 context，但不得创建 `GeoReport`、投递 Worker、渲染 OSS 或调用 LLM。现有单 Run `template=structured` 预览保持只支持一期。
5. 覆盖 API 幂等、跨租户不可见、无数据、`enqueue=false`、Worker-only 渲染、OSS 确认成功/失败、二期 Chromium 失败和历史一期报告读取。

**验收：** 手工二期周报、月报、季报可独立创建、预览、异步生成、OSS 存储和查询；旧 API 调用与默认列表不变。

## 3. 里程碑 B：分析与引用事实

### 任务 6：建立生成域到监测域的报告只读投影

**目标：** 在不破坏单向依赖的前提下，使二期报告可读取优化问题、候选发布信源和已生成文章。

**文件：**

- 修改：`backend/app/geo_monitoring/models.py`
- 新增：`backend/app/geo_monitoring/services/generation_report_projection.py`
- 新增：`backend/app/geo_monitoring/report_generation_projection_schemas.py`
- 新增：`backend/alembic/versions/` 下从实施时现有 head 线性衔接的“生成报告投影” revision
- 修改：`backend/app/geo_generate/services/optimization/analysis.py`
- 修改：`backend/app/geo_generate/services/article_generation/service.py`
- 新增：`backend/app/geo_generate/services/report_projection.py`
- 新增：`backend/scripts/backfill_generation_report_projection.py`
- 新增：`backend/tests/geo_monitoring/test_generation_report_projection.py`
- 新增：`backend/tests/geo_generate/test_report_projection_publish.py`

**步骤：**

1. 写失败测试，要求监测域仅读取本域投影，静态检查不得出现 `app.geo_generate` 导入；生成域发布器可调用监测域的类型化 upsert 服务。
2. 在监测域创建投影表，建议最小字段：`project_id`、`source_type`（`optimization_analysis`/`article`）、`source_id`、`source_status`、`effective_at`、`snapshot_json`、租户字段、创建/更新时间，以及 `(project_id, source_type, source_id)` 唯一约束。
3. `snapshot_json` 只保留报告所需、已脱敏的字段：分析时间窗、问题/优先级/平台/优化理由、文章标题/状态/目标来源/文章类型/关联问题；不得保存完整提示词、LLM trace、知识库正文或密钥。
4. 在 GEO 生成域的优化分析成功发布和文章状态完成后，以短事务调用投影发布器。LLM、文章生成和投影写入不得位于同一长事务；投影失败记录可重试错误但不回滚已成功的生成业务。
5. 编写仅允许生成域 -> 监测域的导入边界测试；测试重复事件幂等更新、跨项目隔离、失败生成不覆盖已成功快照和部分成功状态。
6. 提供 `--dry-run`/`--apply` 的生成域回填脚本，按当前可用分析/文章补齐投影。脚本不在报告任务、启动流程或自动化测试中运行。

**验收：** 二期 context 读取投影即可得到已完成生成结果；`geo_monitoring` 无反向依赖，历史数据可在获授权后安全回填。

### 任务 7：接入信源优化和作品引用追踪 context

**目标：** 覆盖第 2、3 章的自动化事实，并严格传播数据范围和完整度。

**文件：**

- 修改：`backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- 修改：`backend/app/geo_monitoring/services/source_analysis.py`（仅提炼已存在的聚合）
- 修改：`backend/app/geo_monitoring/services/work_citation_tracking.py`
- 新增：`backend/app/geo_monitoring/reports/competitive_periodic_sources.py`
- 新增：`backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py`

**步骤：**

1. 先写信源章节测试：来源数量/类型/引用数/平台分布来自现有信源事实；P0/P1/P2 读取投影中的优化问题。无可用投影时显示“未生成优化分析”，不编造策略。
2. 生成“优先级与信源机会”行时，将当前引用数、来源类型和证据化优化理由与候选发布来源拼接；没有人工行动时，“预期指标”固定为“暂无运营目标”。
3. 先写作品追踪测试：仅统计 `TrackedWork.published_at` 位于当前报告周期的作品，汇总来源、引用次数、关联平台/Prompt 和引用证据；不得复用当前“全部库存”汇总替代周期结果。
4. 以 `WorkCitationEvent.business_at` 实现“截至日期的系统引用事实”；用显式列名而非“返稿台账”。引用查询 `complete/partial/unavailable` 必须贯穿总览、来源、明细和样例。
5. 按来源、Prompt、平台一次性预取并在 Python 聚合，避免作品/引用/Prompt 的 N+1 查询；写 SQL 计数断言或 query-count regression test。
6. 覆盖作品追踪关闭、无作品、无引用、部分投影、相同 URL 多别名、长 URL、跨项目资源、章节状态和富数据视觉回归。

**验收：** 第 2、3 章只使用可追溯事实或明确标记的分析文本；`partial` 和 `unavailable` 不显示为零。

## 4. 里程碑 C：运营闭环与自动周期报告

### 任务 8：运营台账（行动项 / 内容发布计划）与 3.4 自动总结

**目标（2026-08-21 产品变更后）：**
- 行动项 `GeoReportOperationalAction` 提供最小可审计数据模型与 API；**2.3 内容发布排期本期不上线**（不建 `geo_content_publication_plan` 表、不提供排期 API）；返稿事实不建独立表，统一由作品表 `geo_tracked_work` 提供；
- 报告 3.4 节由**作品引用追踪计算数据**自动生成“作品引用总结与行动建议”（引用总览、来源分布、趋势方向、规则化建议），**不再展示人工行动台账**；LLM 生成作为可选异步扩展，不进入渲染链路。

**文件：**

- 修改：`backend/app/geo_monitoring/models.py`
- 新增：`backend/app/geo_monitoring/report_operations_schemas.py`
- 新增：`backend/app/geo_monitoring/services/report_operations.py`
- 新增：`backend/app/geo_monitoring/api/report_operations.py`
- 修改：`backend/app/geo_monitoring/api/__init__.py`
- 新增：`backend/alembic/versions/` 下从实施时现有 head 线性衔接的“报告运营台账” revision
- 新增：`backend/tests/geo_monitoring/test_report_operations_models.py`
- 新增：`backend/tests/geo_monitoring/test_report_operations_api.py`
- 修改：`backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**步骤：**

1. 为 `GeoReportOperationalAction` 写失败模型/租户/API 测试（优先级、状态机、`expected_metrics` 带 `kind='target'`、跨项目不可见、软删除）。
2. 使用监测域的项目和租户字段；`article_id` / `optimization_issue_id` 只保存外部 ID，经投影表校验可见性，避免跨域 ORM 关系。
3. 实现项目级 `GET/POST/PATCH/DELETE`：`report-actions`；标准分页与可见性校验；返稿不设台账接口（作品表既有单条/批量能力）。
4. 实现 3.4 自动总结：复用 `build_work_citation_section` 的 overview/source_stats/works 与引用事件日聚合，推导引用率、来源分布、趋势方向（前半/后半比较），生成规则化建议（固定可审计句式，每条可追溯事实）；叙述组装不调用 LLM。
5. 模板：移除 2.3 内容发布排期区块；3.4 改版为“作品引用总结与行动建议”，标注“由作品引用追踪数据自动计算，非人工录入”。
6. 章节状态随 query_scope 传播（complete/partial/unavailable）；`partial` 不显示为零；无作品/无引用显示对应事实提示。
7. 写跨周/月/季、无作品、引用为零、趋势上升/下降/持平、partial 范围、PDF 标签测试。

**验收：** 3.4 内容全部来自作品引用计算数据且可追溯；2.3 不在 PDF 中展示；行动项/排期 API 与状态机测试通过。

> 变更（2026-08-22）：行动项台账删除，仅保留 3.4 自动总结与 2.3 不上线规则存档。

### 任务 9：实现二期模板订阅与周期调度

**目标（产品决策 2026-08-21 更新）：** 二期周/月/季报**默认对全部 active 项目自动生成**；订阅 `enabled=false` 作为停用开关（跳过且不删除历史 PDF），`prompt_ids` 勾选统计范围（空 = 全量）。不改变现有全项目一期周期报告任务。

**文件：**

- 修改：`backend/app/geo_monitoring/models.py`
- 修改：`backend/app/geo_monitoring/report_operations_schemas.py`
- 修改：`backend/app/geo_monitoring/services/report_operations.py`
- 修改：`backend/app/geo_monitoring/api/report_operations.py`
- 修改：`backend/app/geo_monitoring/reports/periodic_service.py`
- 修改：`backend/app/worker/actors/report.py`
- 修改：`backend/app/scheduler/jobs.py`
- 新增：`backend/alembic/versions/` 下从实施时现有 head 线性衔接的“二期周期报告订阅” revision
- 修改：`backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`
- 新增：`backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`
- 修改：`backend/tests/scheduler/test_periodic_report_jobs.py`

**步骤：**

1. 为 `GeoReportTemplateSubscription` 写失败测试：`project_id + template_code + report_type` 唯一；二期只能订阅 `competitive_periodic_v2 + weekly/monthly/quarterly`；封面地点/标题/副标题可空回退项目配置。
2. 增加项目级 `GET/PUT /report-template-subscriptions/competitive_periodic_v2`，写入前执行项目租户校验和模板组合校验；停用订阅不删除历史 PDF。
3. 新增“二期订阅批次”服务/Actor：默认扫描全部 active 项目（与一期全项目批次一致），有订阅且 `enabled=false` 的项目跳过；逐项目复用现有 `trigger_periodic_report_for_project()` 的幂等、无数据、短事务和 Worker 投递逻辑，订阅 `prompt_ids`/封面配置在建档时快照。
4. 保持现有四个全项目周期任务只生成 `structured`。二期增加三类订阅批次：每周一 `Asia/Shanghai` 07:00、每月 1 日 07:15、每个自然季度首月 1 日 07:30；任务不等待 LLM。优化投影未就绪时生成 `partial` 报告并显示章节状态。
5. 覆盖重复 Cron、重复 Actor、订阅停用、无数据、已完成报告、生成中报告、入队失败、跨项目隔离和调度时间/时区。

**验收：** 二期周/月/季自动生成默认覆盖全部 active 项目（订阅 `enabled=false` 项目跳过）；一期调度任务、频率和输出保持不变。

## 5. 文档、发布与验证

### 任务 10：补齐变更记录、接口说明和验证证据

**文件：**

- 新增：`docs/change-notes/competitive-weekly-report-v2.md`
- 修改：`docs/superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md`（仅在实施中确有已确认设计变更时）
- 修改：`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 仅限 `test` 或用户指定的文档集成分支

**步骤：**

1. 新增监测侧 change-note，说明模板代码、数据表、API、指标口径、订阅策略、PDF Chromium-only 行为、配置/部署影响、测试和已知限制。
2. 总 API 文档和原型映射按仓库集成规则不在本功能分支直接修改；将待集成的章节和字段清单写入 change-note。
3. 不新增真实凭证、默认外部 URL、测试平台或 LLM 配置。若 Chromium 是生产必需依赖，在 README/部署文档中补充 fail-fast 与镜像验收要求。
4. 依次运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate -k "optimization or article or projection"
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
git status --short
```

5. 以固定富数据 fixture 生成一次二期 PDF，使用 Poppler 渲染全部页面，人工检查页眉、页脚、页码、中文字体、A4 边距、表格换行、状态提示和无外网资源依赖。
6. 仓库当前没有 `.codegraph/`，本任务不执行 CodeGraph 同步；若实施开始时已建立索引，则按仓库规则在源码验收后执行 `codegraph status`、`codegraph sync`、`codegraph status`。

**验收：** 文档、迁移、专项测试、受影响回归和 PDF 视觉检查均有实际证据；最终 diff 不含无关文件、敏感信息或乱码。

## 6. API 契约汇总

| 操作 | 变化 |
| --- | --- |
| `POST /projects/{project_id}/reports/periodic` | 增加可选 `template_code`，默认 `structured`；二期接受自然周/月/季，拒绝年报。 |
| 项目周期报告预览 | 新增无副作用二期预览，输入项目、自然周/月/季和模板代码。 |
| `GET /projects/{project_id}/reports` | 增加 `template_code` 筛选和模板/完整度/范围摘要字段。 |
| `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` | 管理二期自动周/月/季报订阅与封面展示配置。 |
| `GET/POST/PATCH/DELETE /projects/{project_id}/report-actions` | 管理运营行动与目标/实际结果（报告 3.4 不展示，API 保留）。 |
（2.3 内容发布排期本期不上线：不建表、不提供 content-publication-plans API）

所有响应继续使用 `{ "code": 0, "message": "success", "data": {} }`，列表继续使用 `items/total/page/page_size`，项目租户不可见保持现有隐藏语义。

## 7. 风险关卡

| 关卡 | 阻断条件 | 处理方式 |
| --- | --- | --- |
| 数据可比性 | Prompt 集、平台端点或完整度不可比 | 报告只显示当前值和“不可比”原因。 |
| 领域依赖 | 监测域出现 `geo_generate` 导入 | 停止合并，改为生成域 -> 监测域投影。 |
| PDF 完整性 | Chromium 失败或模板章节缺失 | 标记报告失败；不走 ReportLab 兜底。 |
| 运营真实性 | 目标/排期/返稿被当作监测事实 | 使用独立实体、状态和“运营目标”标签。 |
| 引用完整度 | `partial/unavailable` 被渲染为零 | 传播 `query_scope` 与章节状态。 |
| 迁移安全 | 旧报告无法回填/同周期双模板冲突 | 先在 SQLite/离线 SQL 验证迁移和唯一约束。 |

## 8. 实施完成定义

1. 二期报告可手工生成、预览、异步存储和下载，正式交付物仅为 PDF。
2. 一期模板、现有周期任务和单 Run 报告行为通过回归验证且无语义变化。
3. 报告的第 1 章确定性指标、趋势、平台和竞品全部来自统一 scope；第 2、3 章的状态、事实来源和时间窗口可审计。
4. 生成域结果通过监测域只读投影供报告消费，未引入反向依赖。
5. 排期、目标、返稿和行动闭环由运营台账显式维护；没有记录时报告准确显示不可用或暂无。
6. 所有新增迁移、API、租户边界、专项测试、受影响回归和 PDF 视觉检查完成，并在 change-note 中记录。

## 9. 自检

- 计划严格遵循设计稿的独立模板、PDF 正式交付、数据口径和三类信息分层。
- 计划补充了仓库单向依赖要求：生成域向监测域写投影，监测域不反向导入生成域。
- 每个阶段均可交付可用 PDF，并把无法自动化的运营字段后置到有结构化数据之后。
- 当前 `frontend/` 仅含基础路由和主页，没有现有报告页面可在本计划中安全扩展；待用户提出前端交互需求后，再基于已稳定 API 单独制定前端实施计划。
