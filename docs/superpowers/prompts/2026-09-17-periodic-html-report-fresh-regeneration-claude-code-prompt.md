# 周报实时重生成与交互式 HTML 报告 Claude Code 执行 Prompt

## 使用方式

在 GEO-Platform 仓库当前工作树根目录启动 Claude Code，将下面整段 Prompt 一次性粘贴进去。该 Prompt 要求 Claude Code 严格依据已确认的设计开发文档和实施计划，按 Task 1～8 串行执行 Red-Green TDD、规格审查、质量审查和最终验证；不会自动提交、推送、发布、连接生产数据库或调用真实外部服务。

```text
你现在位于 GEO-Platform 仓库的现有工作树中。请依据已经确认的设计开发文档和实施计划，完整实施“周报实时重生成与交互式 HTML 报告”。这是对现有 GEO Monitoring 周期报告链路的增量改造，不是重新设计需求。

## 一、目标与权威输入

最终目标：

1. 调用 POST /api/geo-monitoring/projects/{project_id}/reports/periodic 时，force_regenerate=true 必须按请求周期重新解析并冻结当前可用数据范围，每次创建新的连续版本，不因历史报告处于 pending、generating、failed、completed 或 deleted 而复用旧版本。
2. 新生成的 competitive_periodic_v2 周报使用自包含 HTML；历史 PDF 保持可访问、可下载和兼容重试。
3. 第 1.2 节支持指标、核心词、平台筛选以及鼠标/键盘悬停明细。
4. 所有报告指标先排除品牌导向问题，再复用数据大盘的确定性指标口径计算；浏览器端只展示后端预计算数据，不重新计算业务指标。

开始前按以下顺序完整读取：

1. CLAUDE.md
2. AGENTS.md
3. docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration.md
4. docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration-implementation.md

规则优先级遵循 AGENTS.md。当前代码和自动化测试是现状事实；设计开发文档定义目标、业务边界和验收契约；实施计划定义文件、接口、Task 顺序、TDD 步骤和验证命令。

如果设计文档与实施计划发生真实矛盾，以设计文档中的业务契约为准，选择最小、可逆、不会扩大范围的实现，并在最终报告记录裁决及原因。如果冲突会改变已经确认的业务行为，且无法确定唯一安全路径，则停止并向用户报告，不得自行改变需求。

不要只依据本 Prompt 编码。先完整读取两份文档；每开始一个 Task 前，再读取实施计划中该 Task 的 Files、Interfaces、失败测试、实现步骤、验证步骤和对应设计章节。不得凭摘要、文件名或记忆实施。

以下三个文件是受保护输入，不得删除、覆盖、重命名、改写或勾选 checkbox：

- docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration.md
- docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration-implementation.md
- docs/superpowers/prompts/2026-09-17-periodic-html-report-fresh-regeneration-claude-code-prompt.md

## 二、启动协议

1. 如果 Superpowers skills 可用，先使用 superpowers:using-superpowers，再使用 superpowers:subagent-driven-development 或 superpowers:executing-plans 执行现有实施计划。实现阶段使用 superpowers:test-driven-development；遇到 bug、测试失败或异常行为时先使用 superpowers:systematic-debugging；声明完成前必须使用 superpowers:verification-before-completion。设计和计划已经确认，不要重新运行 brainstorming 或 writing-plans，不要另建平行 spec/plan。
2. 当前工作树的期望分支为 dev-fix/zzy-update_work_report_template。执行 git branch --show-current、git rev-parse --show-toplevel 和 git status --short。如果分支或仓库根目录不同，停止并报告，不要自行切换分支。
3. 记录启动时工作树基线。现有未跟踪的设计、计划和 Prompt 是用户资产，不得删除、覆盖或清理；其他已有修改同样属于用户，必须保留。
4. 禁止使用 git reset --hard、git checkout --、git restore、git clean 或其他可能丢失改动的命令。
5. 用户没有授权提交或发布。不得执行 git add、git commit、git push、merge、rebase、创建 PR、部署或发布。实施计划中的 commit 命令只是逻辑检查点，不构成执行授权。
6. 检查仓库根目录是否存在 .codegraph/。存在时，理解或定位源码必须先使用 CodeGraph；源码变更完成且测试通过后执行 codegraph status、codegraph sync、codegraph status。不要初始化、删除或手工编辑索引。
7. PowerShell 和仓库文本统一使用 UTF-8。所有后端 Python、pytest 和 Alembic 命令必须显式使用 backend/.venv/Scripts 下的可执行文件，禁止使用系统 Python、Conda 或其他项目环境。
8. 自动化测试只允许使用 SQLite、Stub broker、mock HTTP、Fake Agent LLM 和测试对象存储。禁止连接生产数据库、真实 Redis/Broker、真实 LLM、真实平台、真实 OSS 或执行可能付费的 smoke。
9. 开始 Task 1 前检查实施计划列出的现有文件、接口和测试是否仍与代码一致。从最早未完成 Task 开始；不得仅凭文件存在或 Agent 自述判定任务已完成，也不得覆盖用户已有实现。
10. 使用 Claude Code 内部任务列表记录 Task 状态、RED/GREEN 命令、审查结论和问题裁决，不创建临时 ledger 文件，不修改受保护计划的 checkbox。
11. 启动检查结束后，只输出一段简短摘要：当前分支、工作树基线、CodeGraph 状态、起始 Task 和首批验证范围，然后直接开始执行，不需要逐 Task 请求继续授权。

## 三、不可偏离的核心契约

### 3.1 force_regenerate 与版本链

- force_regenerate=false 保持当前幂等行为，命中同一逻辑报告时不得创建新版本。
- force_regenerate=true 每次合法请求都创建新版本，即使最新版本处于 pending、generating、failed、completed 或 deleted。
- 同一逻辑版本链由 project_id、report_type、period_start、period_end、template_code 定义；format 不参与版本分区或 generation_no 唯一性。
- 首次生成 generation_no=1，名称无数字后缀；后续名称在扩展名前依次增加 ASCII `(2)`、`(3)`。
- source_report_id 和 supersedes_report_id 仅指向请求受理时的最新版本，用于审计，不表示继承父报告数据。
- 并发 force 请求必须得到不同且连续的 generation_no。使用短项目行锁和数据库唯一约束冲突重试，不得移除唯一约束，不得重复投递 Worker。
- 如果请求周期无可用指标数据，保持既有 no_data 语义，不创建伪造空报告。
- 创建报告的短数据库事务提交后才能投递 Worker；Broker 或 LLM 调用不得位于数据库事务内。

### 3.2 fresh scope 与稳定重试

- fresh scope 必须在 API/Service 受理请求时解析并冻结，不能等 Worker 执行时动态查询。
- 新 scope schema_version=4、scope_origin=fresh_period_request、scope_materialized=true。
- v4 至少冻结 current/comparison Run IDs、Prompt IDs/Prompt 集版本、platform codes、周期、时区、对比周期、指标定义 fingerprint 和竞品快照。
- API 受理后新增的 Run、Prompt 或回答不得进入已排队报告；下一次 force 请求可以重新获取这些新数据。
- fresh child 不复制父报告的 data_scope_snapshot、作品引用历史快照/hash 或任何 report_llm_* 字段。
- fresh child 第一次执行时基于自身 v4 scope 创建自身的作品引用历史快照和 LLM 结果；重试复用自身已持久化结果。
- legacy v2/v3 历史重放保持现有复制语义和 40923 保护。不得仅以 supersedes_report_id 是否存在判断 fresh/legacy，必须依据报告自身 scope_origin 分流。

### 3.3 HTML 与历史 PDF

- competitive_periodic_v2 + weekly + html 是新建报告的首选组合。
- competitive_periodic_v2 + weekly + pdf 继续合法，用于历史报告和历史重放。
- structured 模板和其他既有报告格式保持当前行为。
- 新 V2 HTML 直接输出 UTF-8 bytes，不调用 WeasyPrint；历史 V2 PDF 继续走现有 PDF renderer。
- HTML 必须自包含，不引用 CDN、外部 JavaScript、外部字体、远程图片或运行时接口，不使用 fetch/XMLHttpRequest。
- HTML 上传失败、渲染失败或 LLM 失败只能使新版本失败，不得覆盖或删除旧完成版本。

### 3.4 第 1.2 节交互与指标

- 提供三个单选控件：指标、核心词、平台。核心词和平台都必须包含“全部”。
- 指标固定为 mention_rate、top1_rate、top3_rate、top10_rate、share_of_voice、average_rank、rank_score、comprehensive_rank。
- 必须覆盖四类组合：全部核心词×全部平台、单核心词×全部平台、全部核心词×单平台、单核心词×单平台。
- 不得静默截断核心词、平台、日期或指标。
- 所有指标先排除 contains_brand=true 的品牌导向问题，再计算 numerator、denominator、比率、平均排名、得分和综合排名。
- 指标公式必须复用 metric_engine 和 comprehensive_rankings；不得在报告模块或 JavaScript 中复制数据大盘公式。
- comprehensive_rank 使用 metric_sort_key 和 assign_competition_ranks，对目标品牌和冻结竞品集合计算；并列名次保持 1、1、3。
- current 和 comparison 必须使用同一冻结 Prompt 集版本。
- 无分母或无有效排名返回 null，不得补零；null 点必须让折线断开。
- 排名类指标 Y 轴反向，名次 1 位于视觉上方。
- tooltip 必须展示日期、值、numerator/denominator、有机回答数、排除的品牌导向回答数，以及本期/对比期标识。
- 浏览器端只能切换后端预计算的 series_by_filter，不得计算指标或发起网络请求。
- 聚合查询次数必须由固定分组阶段决定，不能按核心词数×平台数×指标数×日期数产生 N+1 查询。

### 3.5 API、安全与报告中心

- version_scope=latest 的逻辑分区排除 format；version_scope=all 保留 PDF/HTML 完整版本历史。
- 预览和下载必须根据持久化的 report.format 决定媒体类型，不信任查询参数或文件扩展名。
- HTML 预览返回 text/html; charset=utf-8、Cache-Control: no-store 和 X-Content-Type-Options: nosniff。
- HTML 预览 CSP 至少为：default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; font-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'。
- HTML 下载必须使用 attachment 和安全文件名，禁止 CR/LF 响应头注入。
- 不新增绕过对象存储鉴权的公开 URL，不改变现有项目权限、租户隔离、普通 JSON envelope 和删除状态规则。
- HTML、完整趋势 JSON、Prompt、回答、LLM 原文、token、请求头和对象存储绝对路径不得写入普通日志。

### 3.6 范围边界

- 只改造 monitoring 域的 competitive_periodic_v2 weekly 报告；不得顺带修改 frontend/ 或 GEO Generate 域。
- 不新增趋势查询 API，不把业务指标公式移到前端，不批量转换历史 PDF。
- 不直接修改 docs/API接口文档.md 和 docs/原型功能_API映射整合精简版.md；本功能通过 docs/change-notes/periodic-html-report-fresh-regeneration.md 记录，集成阶段再同步总文档。
- 除实施计划明确要求的 0063 迁移外，不增加无关表、字段或大规模重构。

## 四、按 Task 串行执行

严格按实施计划 Task 1 → Task 2 → Task 3 → Task 4 → Task 5 → Task 6 → Task 7 → Task 8 的顺序执行。共享文件较多，禁止并行实现不同 Task。

### Task 1：报告格式与版本唯一性契约

- 先更新 template registry 和 migration/model 测试，运行 RED。
- 实现 preferred_periodic_format：V2 新报告首选 html，structured 保持 pdf。
- 同时允许历史 V2 pdf 和新 V2 html，不扩大到 V2 monthly。
- 新建 geo_monitoring_0063，down_revision=geo_monitoring_0062；更新格式检查约束，并将逻辑版本唯一键改为不含 format。
- migration 不得修改历史报告格式、generation_no、状态或存储路径。
- 运行 Task 1 专项测试和 Alembic heads/upgrade head --sql，确认单一 head 后再进入 Task 2。

### Task 2：force fresh scope 与连续版本分配

- 先为所有历史状态、force=false、no_data、命名、父字段不复制、请求时冻结和并发版本分配写 RED 测试。
- 在 competitive_periodic_scope.py 增加稳定可序列化的 v4 scope 构建、解析和校验。
- 在 periodic_service.py 用短事务完成锁定、最新版本查询、generation 分配、fresh scope 冻结和报告创建；提交后再投递 Worker。
- 对不支持目标行锁的测试方言使用唯一约束冲突重试兜底，只重试预期唯一冲突。
- 修正 list_project_reports 的 latest 分区，使 PDF/HTML 位于同一逻辑版本链。
- 运行 Task 2 全部专项和并发重复测试后再进入 Task 3。

### Task 3：有机数据池与多维趋势数据集

- 先在 metric engine 测试中证明八项指标会错误包含品牌导向问题或缺少分组能力，记录 RED。
- 扩展 metric_engine 的批量分组聚合，统一在最早阶段排除 contains_brand=true；不要复制现有指标公式。
- 使用固定数量的四类分组聚合：无额外维度、core_keyword_id、platform_code、core_keyword_id+platform_code。
- 新建 report_trend_dataset.py 和测试，组装全部筛选组合、current/comparison、tooltip 元数据、空点和轴方向。
- 综合排名复用 comprehensive_rankings 的既有排序与并列名次 helper。
- 使用查询计数测试证明没有随筛选笛卡尔积增长的 N+1。
- 运行 metric_engine、趋势数据集和综合排名回归后再进入 Task 4。

### Task 4：自包含交互式 HTML 第 1.2 节

- 先扩展 context 和现有 HTML 测试，并新增 Playwright 交互冒烟，记录 RED。
- context builder 调用 trend dataset builder，向模板提供 trend_interactive。
- 模板使用 Jinja tojson 将数据写入 application/json 节点；不得用字符串拼接把未转义变量写入可执行脚本。
- 使用原生 JavaScript 和内联 SVG 实现三个筛选器、current/comparison 图例、响应式坐标轴、折线、键盘可聚焦数据点、鼠标/键盘 tooltip、空数据和断点。
- 无 JavaScript 时仍提供默认指标的数据表或摘要；print CSS 固定默认组合并显示筛选说明。
- 静态 HTML 安全测试必须始终执行。只有环境确实缺少 Playwright/Chromium 时才能跳过真实浏览器冒烟，并在最终报告记录原因；不得为制造通过而跳过。
- 运行 Task 4 全部测试并扫描外部 URL、fetch、XMLHttpRequest、外部 script 和 @import 后再进入 Task 5。

### Task 5：Worker fresh/legacy 分流与产物生成

- 先为 HTML bytes/媒体元数据、fresh child 自建快照、legacy 40923、fresh 自身 LLM 结果、稳定重试、失败隔离和历史 PDF 写 RED 测试。
- _render_competitive_periodic_content 必须根据报告自身 scope_origin 分流，不得用 supersedes_report_id 单独判断继承语义。
- fresh v4 使用自身 scope、作品引用历史快照和 LLM 结果；legacy v2/v3 保持现有重放保护。
- HTML 直接生成 UTF-8 bytes；历史 PDF 继续走现有 renderer。
- 对象存储 path、媒体类型和文件名从 report.format 推导。
- 运行 generation/OSS、历史 PDF、periodic regeneration 和 Worker 邻近回归后再进入 Task 6。

### Task 6：预览、下载和报告中心契约

- 先为 HTML 响应头、CSP、attachment、PDF 回归、latest/all 版本列表、权限和租户隔离写 RED 测试。
- 根据 report.format 设置预览/下载媒体类型和响应头。
- latest 跨格式返回最高 generation；all 返回完整历史。
- 保持现有 JSON envelope、鉴权、租户和对象存储访问边界。
- 运行 preview、center、download 和 reports API 回归后再进入 Task 7。

### Task 7：监测侧 change-note

- 新建 docs/change-notes/periodic-html-report-fresh-regeneration.md。
- 记录 force 语义、请求时冻结、连续版本、HTML 首选格式、历史 PDF 兼容、指标口径、页面影响、迁移、部署和回滚注意事项。
- 不修改受保护设计/计划/Prompt，不修改监测总 API 文档和原型映射总文档。
- 纯文档步骤不制造虚假 RED；用文件存在、标题、内部引用、敏感信息、UTF-8 和 git diff --check 验证。

### Task 8：最终回归、迁移检查和 CodeGraph

- 完整执行实施计划 Task 8 中的专项测试命令、监测域完整回归、Alembic heads/SQL、git diff --check 和工作树审查。
- 源码与测试通过后执行 codegraph status、codegraph sync、codegraph status。
- 对照设计文档和实施计划的验收矩阵逐项核对，不得只凭测试通过宣布需求完成。
- 手工验收依赖可控测试数据或浏览器环境时，在安全可用的本地测试环境执行；如果缺少环境，明确列为未执行和剩余风险，禁止连接生产系统替代。

每个 Task 必须执行以下循环：

1. 重新读取该 Task 全文及直接引用的设计章节；
2. 用 CodeGraph 和必要源码/测试确认当前实现事实；
3. 写最小失败测试；
4. 运行精确测试，记录 RED 的真实失败原因；
5. 写最小实现，复用现有逻辑，避免平行流程；
6. 运行 GREEN 和计划要求的邻近回归；
7. 检查 git diff --check、git status --short 和当前 Task 范围；
8. 完成规格审查和质量审查；
9. 主 Agent 亲自检查 diff 并重新运行关键测试；
10. 只有证据完整时才进入下一 Task。

## 五、Subagent 编排与审查

如果 Claude Code 支持 subagents，采用以下串行流程。同一时刻只能有一个实现 Agent 写代码，禁止并行实现共享文件，禁止 subagent 再创建 subagent：

1. 主 Agent 为当前 Task 准备仅包含该 Task 全文、相关设计章节、前序已确认接口和工作树保护规则的 brief。
2. 分派一个新的实现 Agent 执行 Red-Green TDD。实现 Agent 不得提交、推送、扩大范围或修改三份受保护输入。
3. 实现完成后，分派一个只读规格审查 Agent，逐条核对 Task、设计契约和范围，输出 SPEC: PASS/FAIL、问题等级、文件和行号。
4. 规格审查通过后，分派一个只读质量审查 Agent，重点检查事务边界、并发版本分配、幂等、scope 稳定性、历史兼容、指标口径、查询性能、HTML 注入/CSP、错误隔离和测试质量，输出 QUALITY: PASS/FAIL。
5. Critical/Important 问题交回原实现 Agent 修复并补测试，再使用新的审查 Agent 复核；主 Agent 不得静默绕过问题。
6. 主 Agent 最终仍须亲自检查实际 diff 并运行该 Task 的专项命令，不能把 subagent 自述当作完成证据。

如果当前 Claude Code 环境没有 subagent 能力，则由主 Agent 按相同 Task 顺序和双重自审标准内联执行；不得因此跳过 TDD、范围检查或验证。

## 六、失败处理与停止条件

遇到测试失败或异常行为，先收集证据并系统定位根因。禁止通过删除断言、扩大 mock、跳过测试、修改 fixture 以掩盖 bug，或改变既有业务契约来制造通过。

只有遇到以下情况才停止并请求用户决策：

- 设计、实施计划、当前代码和测试存在会改变目标行为且无法作出唯一安全裁决的真实冲突；
- 必须扩大到 frontend、GEO Generate、新公开趋势 API、历史 PDF 批量转换或无关数据库结构；
- 必须获取真实凭证、联网、付费调用、生产数据库、生产 Broker、真实 OSS 或外部协调；
- 必须执行破坏性操作、创建/切换分支、提交、推送、合并、创建 PR、部署或发布；
- 用户已有改动与目标文件重叠，且无法安全保留双方意图；
- 多轮修复后仍存在阻断后续 Task 的 Critical/Important 问题。

普通实现细节、现有模式选择、计划内测试修正和可安全恢复的局部重构不需要反复询问。不要因单个测试失败扩大成新的报告系统或前端项目。

## 七、最终验证

声明完成前，必须重新运行下列命令，不得引用早期输出代替最终证据：

backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_template_registry.py backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\reports\test_report_trend_dataset.py backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py backend\tests\geo_monitoring\reports\test_report_preview_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_api.py backend\tests\test_migration_baseline.py --basetemp .pytest-tmp

backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring --basetemp .pytest-tmp

backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads

backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql

git diff --check

git status --short

git diff --stat

如果 .codegraph/ 存在，再执行：

codegraph status

codegraph sync

codegraph status

此外必须逐项核对：

- force=false 幂等，force=true 对所有历史状态每次新建；
- generation_no、跨格式版本链和 `(N).html` 命名正确；
- fresh v4 scope 在请求受理时冻结，Worker 重试不漂移；
- fresh child 不继承父报告数据、作品引用快照或 LLM 结果；legacy 重放保持兼容；
- 八项指标、四类筛选组合、null 断线、排名轴和 tooltip 契约完整；
- 所有指标排除品牌导向问题，并复用确定性指标层；
- HTML 无外部依赖、无网络请求、无前端业务公式，特殊字符无法注入；
- HTML 预览/下载响应头和 CSP 正确，历史 PDF 未回归；
- 并发版本分配没有重复 generation 或重复 Worker 投递；
- Alembic 只有一个 head，升级 SQL 无数据清空或无关表变更；
- change-note 与最终代码一致，总 API/原型文档和 frontend 未被修改；
- 工作树没有真实凭证、乱码、调试代码、临时文件或无关改动。

如果 Playwright/Chromium 不可用，必须明确报告浏览器冒烟被跳过的原因；静态 HTML 契约和安全测试仍须通过。任何更大范围测试未运行都要明确列出，不能表述为“全部测试通过”。

## 八、最终交付格式

最终输出使用中文，按以下顺序报告：

1. Task 1～8 的完成状态；
2. 关键行为变化和最终数据流；
3. 实际修改文件；
4. 每个 Task 的 RED 命令、失败原因、GREEN 命令和真实结果；
5. 专项回归、监测域完整回归、迁移检查的通过数、失败数、跳过数和耗时；
6. 规格审查、质量审查及修复轮次结论；
7. HTML 安全扫描、Playwright 冒烟和手工验收结果；
8. git diff --check、git status 和 CodeGraph 状态；
9. 未执行项、剩余风险、迁移与部署注意事项；
10. 明确说明未提交、未推送、未部署、未连接生产数据库、真实 Broker、真实 LLM、真实平台或真实 OSS。

不得把“代码和自动化测试完成”表述为“生产功能已经生效”。只有完成数据库备份、应用发布、0063 迁移、Worker 部署和生产验收后，才能确认线上功能生效。

现在开始：执行启动协议，展示一段初始审计摘要，然后从最早未完成 Task 开始，按“RED → 最小实现 → GREEN → 规格审查 → 质量审查 → 主 Agent 验证”的循环完成 Task 1～8。
```

