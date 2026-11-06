# GEO 周报运营复盘三模块开发实施计划

> 实施人员按任务顺序完成复选项。业务行为采用 Red-Green 验证，每项以专项测试和差异审阅收尾。提交、发布及真实平台 smoke 按仓库授权规则执行。

**目标**　在二期品牌竞争周报按项目和自然周追加第 4 章「工作说明」、第 5 章「大模型变化情况」、第 6 章「下周工作重点」。

**架构**　周期运营材料按修订追加。出报受理时冻结采用的材料和基准范围，Worker 首次物化确定性事实，再填充受控归纳结果并交付 HTML。实时预览复用事实和展示模型。

**技术栈**　FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、Jinja、Agent LLM、OSS。

**规格**　以[方案第 1 至 7 节](2026-11-03-geo-weekly-operations-sections.md)为准。以下任务细化原方案第 8 节，接口和快照中的新增名称为本计划拟定的实施契约。

## 全局约束

- 周期使用 `Asia/Shanghai` 自然周，接口接收显式 UTC 边界，左闭右开。发生时间、运营确认截止、事实读取时间分开保存，项目统计时区随快照保存。
- 仅当新建的 `competitive_periodic_v2` 周报有已确认输入时开启三节。空台账加 `unknown` 可启用监测版。旧行的两列为 NULL，按原交付规则处理。
- 保留第 1 至 3 章、交互图、订阅周批次、现有报告版本键和 OSS 上传／确认协议。新建二期报告采用 HTML，历史 PDF 按已有制品与格式处理。
- 运营确认与证据受项目及租户约束。发布成功由运营凭证确认。指标由 SQL／Python 计算，无分母为 `null`，比率和百分点使用 Decimal。
- 外部 LLM 与 OSS 调用在数据库长事务之外。报告和普通接口使用各自的展示白名单，快照及受限证据通过授权的项目路径访问。
- 初始输入上限为请求体 1 MiB、发布记录 2,000 条、观察和行动各 100 条。样本至多自动选 4 组，合并重点组至多 6 组，每组每期至多 12 条，任一侧可配对样本少于 5 条时仅展示样例。
- 本工作树的迁移单头已核对为 `geo_monitoring_0066`。开发开始前复查迁移头；总 API 文档与原型总表由集成阶段同步。参考[周期报告契约](../../API接口文档.md)和[HTML 与 fresh 再生变更](../../change-notes/periodic-html-report-fresh-regeneration.md)。

## 审查重点

| 输入或故障 | 预期 | 覆盖任务 |
| --- | --- | --- |
| 提交成功后客户端丢失响应，重试时当前修订已推进 | 同键同规范化内容返回原修订 | 1 |
| 排队期间修订材料，基准之间还有重叠 Run | 当前版本使用原修订，各基准各自计数 | 2、4 |
| 投影只覆盖部分回答，且一条回答引用多稿 | 在覆盖样本上重算四格与独立分母，一答一次 | 2 |
| 回答片段要求输出私有链接或声称内部检索机制已证实 | 展示仅取经过审核的字段和证据，非法模型结果进入降级 | 3 |
| 旧 Worker 在认领超时后才返回，或上传后确认失败 | 旧认领写入失效，已有 OSS ID 的重试只确认 | 4 |

## 文件与职责

| 路径（相对仓库根目录） | 职责 | 任务 |
| --- | --- | --- |
| `backend/app/geo_monitoring/weekly_report_input_models.py`、`weekly_report_input_schemas.py`（同目录） | 修订模型、版本化输入与响应 | 1 |
| `backend/app/geo_monitoring/services/weekly_report_inputs.py`、`backend/app/geo_monitoring/api/weekly_report_inputs.py` | 授权、幂等追加、批量引用校验、路由 | 1 |
| `backend/alembic/env.py`、`backend/alembic/versions/`、`backend/app/geo_monitoring/api/__init__.py` | 模型注册、扩展迁移、路由注册 | 1 |
| `backend/app/geo_monitoring/reports/weekly_operations_facts.py`、同目录 `periodic_service.py`、`competitive_periodic_scope.py` | 冻结修订和基准，复用范围、度量及作品引用 | 2 |
| `backend/app/geo_monitoring/reports/weekly_operations_narrative.py` | 分层抽样、结构化归纳校验、展示模型 | 3 |
| `backend/app/geo_monitoring/reports/storage.py`、同目录 `competitive_periodic_context.py`、`backend/app/geo_monitoring/api/reports.py` | 审计列、Worker 断点、预览 | 1、4 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 渲染第 4 至 6 章和目录锚点 | 4 |
| `backend/tests/geo_monitoring/reports/`、`backend/tests/test_migrations.py` | 输入、事实、文案、生命周期和迁移验收 | 1–4 |
| `docs/change-notes/weekly-operations-sections.md` | 记录可发布的契约及运行影响 | 5 |

## 任务 1　周期输入与追加修订

**接口**　在 `services/weekly_report_inputs.py` 提供 `get_weekly_report_input(db: Session, project_id: int, period_start: datetime, period_end: datetime, revision_no: int | None = None) -> WeeklyReportInput | None` 和 `append_weekly_report_input(db: Session, project_id: int, request: WeeklyReportInputSubmit) -> WeeklyReportInput`。服务从授权上下文读取操作者。路由为 GET／POST `/api/geo-monitoring/projects/{project_id}/reports/weekly-inputs`，兼容监测域既有 v1 前缀。

- [ ] 在 `test_weekly_report_inputs.py` 增加 `test_revision_replay_precedes_base_revision_check`、`test_references_are_scoped_to_project`、`test_invalid_week_and_body_limit`、`test_confirmed_zero_differs_from_unknown`。验证重试返回原修订，换内容或旧基线冲突返回 409，跨租户项目返回 404，非法引用响应不携带其他项目元数据，超过 1,048,576 字节返回 413。
- [ ] 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_weekly_report_inputs.py --basetemp .pytest-tmp-weekly-inputs`。先确认路由、修订或权限断言因目标行为缺失而失败。
- [ ] 实现输入模型、注册和迁移。新表采用 PostgreSQL JSONB／SQLite JSON，写入项目所有者租户，保留现有空租户访问语义。数据库约束包含项目周修订唯一、项目周提交键唯一、`period_start < period_end`。在 `GeoReport` 加两个可空列 `report_weekly_operations_snapshot`、`report_weekly_operations_hash`，hash 保存 SHA-256 十六进制串。
- [ ] 用 `WeeklyReportInputSubmit` 接收 `period_start`、`period_end`、`base_revision`、`submission_key`、`schema_version=1` 和 `payload`。首份材料 `base_revision=0`，首修订为 1。GET 按精确周期查询，默认最新；指定 `revision_no` 时精确命中，缺失返回 404。POST 返回 `revision_no`、`confirmed_at`、`can_generate`，后者表示材料已确认且具备启用资格。GET 响应使用授权项目所需的字段白名单，受限凭证通过授权入口解析。业务错误码在开发时核对全仓占用并登记 change-note。
- [ ] 严格验证方案 §3 的所有列表、枚举和关联。对日期、发布标识和 URL 先规范化，按渠道与发布物去重，身份冲突直接拒绝；发布成功记录须属于提交周并有凭证。保持基准有序，批量校验 Run、端点、Prompt、核心词、作品、Observation、前序报告与行动键。前序行动更新须指向同项目可访问的前一周报告及其实际行动。读取请求时对实际字节计数，覆盖无 `Content-Length` 的请求。
- [ ] 复用 `ensure_project_tenant_access` 和可信操作者上下文。当前报告入口的租户校验只提供项目隔离。上线前按方案确认现有写权限和可信操作者满足确认权限，再开放 POST。校验与落库采用短事务，锁定项目行后先按提交键核对规范化内容 hash，再比较 `base_revision` 并追加。唯一冲突回滚后重新读取，按幂等重放或 409 返回。
- [ ] 重跑输入专项，加 `backend/tests/test_migrations.py` 的 SQLite 扩展验证和授权 PostgreSQL 并发验证。两个独立会话同时提交同一基础修订，断言只追加一行，败方按同键重放或 409 返回。SQLite 用例验证唯一约束，PostgreSQL 用例验证项目行锁。运行 Alembic 单头及离线 SQL 检查，确认老报告读到 NULL。

## 任务 2　受理冻结与确定性事实

**接口**　在 `weekly_operations_facts.py` 定义版本化 `WeeklyOperationsScope`、`WeeklyOperationsFacts`，提供 `freeze_weekly_operations_scope(db: Session, report: GeoReport, input_revision: WeeklyReportInput) -> WeeklyOperationsScope` 和 `build_weekly_operations_facts(db: Session, report: GeoReport, frozen_scope: WeeklyOperationsScope, context: dict[str, Any]) -> WeeklyOperationsFacts`。预览用临时报告参数和同一构建器，调用方负责持久化。

- [ ] 在 `test_weekly_operations_facts.py` 增加 `test_overlapping_baselines_aggregate_independently`、`test_incomparable_baseline_retains_values_without_delta`、`test_answer_join_deduplicates_multi_work_matches`、`test_partial_projection_recomputes_on_shared_scope` 和 `test_campaign_counts_by_week_with_as_of_revisions`。覆盖固定 Run 不回退、双基准独立、无样本为 NULL、跨周材料缺失与未追踪发布物。
- [ ] 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py --basetemp .pytest-tmp-weekly-facts`，确认上述范围或数值断言失败。
- [ ] 接入 `periodic_service._trigger_default_flow` 的二期周报新行与 `_create_fresh_generation`。普通新建当前调用 `_build_creation_snapshot` 保存 Prompt／订阅配置，实施时复用 `_fresh_scope_snapshot` 冻结启用版的 v4 范围并保留封面配置。复用与排队重试分支读取已有行。记录 `report_id`、`generation_no`、`input_revision_id`、`input_hash`、`cutoff_at`、各相交周采用的修订 ID、项目时区和完整基准范围。
- [ ] 紧邻上期沿用报告已冻范围。补充基准按运营窗口解析，`fixed_runs` 走 `resolve_frozen_observation_scope`，`daily_latest` 复用现有周期选 Run 逻辑。先用 `evaluate_scope_comparability`，再检查具体 Prompt 范围、采集模式、地区和品牌可比性。输出稳定原因码、两期值与可空差值，缺采集元数据标为未知。
- [ ] 按基准单独调用 `metric_engine.aggregate_brand_metrics_by_period_filters`，池化原始分子分母后出率。快照保存每核心词、端点、周期的提及和 Top3 计数、分母、排名覆盖及状态。比较差值在展示舍入前计算。
- [ ] 发布事实按冻结修订和真实发布时间计算。交叉统计使用同一自然品牌有效回答母集，沿 `competitive_periodic_work_citations.py` 的实时／投影选择复用合格引用与精确 URL 别名读路径，通过回答 ID 关联并去重。覆盖不完整时先确定共享可用范围，再重算四格及独立分母，记录覆盖与水位。投放作品取冻结截止前确认并具备归属的关联作品及明确标记的历史作品。
- [ ] 在发布事实中分别记录渠道分布、本周专项量与跨周专项覆盖。跨周总量按专项键和发布物标识去重，缺相交周材料时标注范围不完整。完整材料确认为零时显示「本周发布 0 篇」，部分材料显示「已登记 X 篇」，未知显示「投放量待核实」。核验过的发布后来下架仍计入发生周。
- [ ] 重跑专项，断言四格和等于对应范围的 Top3 分母、两格 Top3 和等于对应分子；确认发布总量、可追踪作品、被引作品和匹配回答独立输出。加跑报告 scope、趋势、作品引用周报及 `backend/tests/geo_monitoring/test_work_citation_projection_service.py`。用批量查询用例比较单作品和多作品的查询次数。

## 任务 3　受控归纳、行动与展示模型

**接口**　在 `weekly_operations_narrative.py` 提供 `async generate_weekly_operations_narrative(facts: WeeklyOperationsFacts, llm_client: AgentLLMClient) -> WeeklyOperationsNarrative` 和 `build_weekly_operations_sections(facts: WeeklyOperationsFacts, narrative: WeeklyOperationsNarrative | None = None) -> WeeklyOperationsSections`。客户端类型沿用第 3 章实际使用的 Agent 协议；`WeeklyOperationsSections` 仅保存可公开渲染字段。

- [ ] 在 `test_weekly_operations_narrative.py` 加 `test_pairing_caps_samples_and_small_side_is_examples_only`、`test_unknown_keys_and_injected_claims_rejected`、`test_confirmed_actions_precede_and_dedupe_suggestions`、`test_deterministic_sections_without_narrative`。断言 4／6 组和每侧 12 条上限，任一侧 4 条时只显示样例；未知证据、虚构数字、越权负责人、机制误标均无法进入展示。
- [ ] 运行 `backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_weekly_operations_narrative.py --basetemp .pytest-tmp-weekly-narrative`，确认契约测试先失败。
- [ ] 按绝对百分点变化排序选组，与运营重点按稳定键去重。每组选一个可比基准，按方案中的有序基准列表选择可比的首项；未配置补充基准时使用紧邻上期。按同一 Prompt、端点、采集模式和地区配对，覆盖提及／未提及与 Top3／非 Top3。记录两期样本数、证据键、理由、脱敏短摘。受控标签为 `distance`、`route`、`age`、`budget`、`season`、`weather`、`activity`、`ticket`、`poi_card`、`other`。
- [ ] 复用现有 Agent 结构化调用，新增 `weekly_operations_narrative` schema。输出使用已知事实键、证据键、标签、角色和受控建议类型。服务端计算标签数并由模板填数字。区分可见变化、可能解释、运营待验证；一手公开确认由已审核运营事实提供。带入答案、自由文本和截图引用前限长与脱敏。
- [ ] 按证据和可执行性组织行动。先取已确认事项，按发现键和交付物去重，再列建议；角色限定品牌方、优化团队、监测团队，`suggested` 的人员和承诺时间为空。分开展示交付物和复测指标，前期进度与证据来自已确认回填。缺证据时仅展示补证／观察。
- [ ] 重跑文案专项，用 Fake LLM 验证合法输出、超时与非法输出；将失败交给任务 4 记录降级，由同一展示模型呈现事实和已确认事项。

## 任务 4　Worker、版本链与 HTML 预览

**接口**　扩展快照使用 `schema_version=1` 和阶段 `accepted → facts_ready → sections_ready`。每次写入整包与 hash。最后一阶段记录模型 schema、状态、模型名及可渲染 sections。模板从 context 的 `weekly_operations_sections` 读取可选展示数据。

- [ ] 扩展 `test_periodic_report_regeneration.py`、`test_report_generation_oss.py`、`test_report_preview_api.py`、`test_competitive_periodic_html.py`、`test_competitive_periodic_pdf.py`。先断言排队后确认新材料仍使用原修订；同代失败重试复用已物化事实；fresh 采用新修订；旧版仍可下载；未启用时无三章及目录；过期 Worker 无法覆盖；hash 失配标记失败且无上传；OSS 已落 ID 时只确认。
- [ ] 运行上述报告专项，确认新增断言在旧行为下失败。
- [ ] 在 `storage.process_report_generation` 现有认领和 OSS 分支内串联扩展阶段。在 `_render_competitive_periodic_content` 复用既有 context 与冻结范围，首次取数后提交事实包和 `facts_frozen_at`。业务时间在统计窗、事实首次物化时可见且属于冻结范围才入选。提交后再调用 LLM。以报告 ID、当前认领标记、旧 hash、期望阶段及未上传条件更新整包；竞争失败时重读，失去认领则停止该次写入和交付。认领标记沿用现有原子认领的时间戳时，应保存本次认领值，并验证后续阶段写入及 stale 回收时的比较语义。
- [ ] 超时或模型校验失败写入确定性 sections 和降级原因。包 hash 损坏走完整性失败，记录脱敏分类。首次上传前完成快照，既有 OSS ID 的重试仍只确认。第 3 章沿用当前 LLM 失败契约。
- [ ] 在 HTML 模板同时增加第 4 至 6 章和目录锚点，保持标题层级。仅渲染经过白名单处理的短摘、标签及 HTTP(S) 外链，沿用 Jinja 转义。预览复用只读事实和确定性 sections，标记「实时预览」，保持既有 CSP、无缓存、无 Worker、无 LLM、无数据库写入。
- [ ] 跑报告目录回归。用合成宋城样例核对下表，覆盖栏目顺序、证据状态、截图和 URL 的转义，以及注入文本无法成为标签、脚本或私有链接。验证在失败重试和 fresh 之后旧版本 HTML／PDF 可独立下载。

| 验收样例 | 断言 |
| --- | --- |
| 渠道 133、36、58、3，专项 21、10 | 渠道总量 230，专项合计 31。跨周按发布发生周归属。独立口径的 27 需要对应明细与过滤条件 |
| DeepSeek 夜游 73.12%／83.78% → 88.07% | +14.95／+4.29 个百分点，匹配样本 Top3 为 96/105 = 91.43%，整体 Top3 单列 |
| 豆包亲子 68.48%／22.11% → 39.74% | −28.74／+17.63 个百分点，展示较里程碑回升、仍低于月底基准 |
| 豆包西湖周边 14 条匹配、1 条匹配且 Top3 | 1/14 = 7.14%。距离偏好可作为样例观察，内部候选入池为待验证 |
| 维护 POI、补路线、监测复测 | 有发现来源、角色、交付物、复测指标，确认事项才有承诺时间 |

## 任务 5　变更记录与发布验收

- [ ] 新增 `docs/change-notes/weekly-operations-sections.md`，记录接口字段与错误码、项目授权、报告页面影响、数据口径、旧制品兼容、迁移、回滚、测试与生命周期／README／配置影响。运行说明按实际变化更新。
- [ ] 运行下方命令，归档实际输出。SQLite 验证模型和迁移，使用受控测试数据库补 PostgreSQL 并发及行锁验证。执行前确认 ORM、Alembic 和空库建表路径一致。

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\test_migrations.py --basetemp .pytest-tmp-weekly-operations
git diff --check
git status --short
```

- [ ] 上线前确认确认者权限，备份数据库与报告目录，再执行扩展迁移并部署兼容版本。先给内部项目指定周确认材料，核对新版 HTML、旧制品下载、预览和 OSS 断点，再扩大启用范围。应用回滚沿用原制品与兼容表结构。
- [ ] 核对脱敏日志包含版本与修订 ID、阶段耗时、事实数量、覆盖状态、模型校验分类和降级次数。补历史时先确认材料与基准，再走 fresh。若工作树有现成 CodeGraph 索引，在源码验收后执行 `codegraph status`、`codegraph sync`、`codegraph status`。
