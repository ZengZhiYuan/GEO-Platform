# GEO 周报运营复盘三模块实施方案

> 实施按下方任务逐项执行 Red-Green 验证。分支、提交和发布按仓库规则另行授权。

**目标**　在现有二期品牌竞争周报增加「工作说明」「大模型变化情况」「下周工作重点」，使数字、平台判断和建议分别有可回溯的依据。

**架构**　复用监测域的报告调度、统计、作品匹配和 HTML 交付。在周报侧新增一份可修订的周期输入，以及每个报告版本的冻结扩展快照。运营提供项目侧事实和已确认事项，平台计算数字，模型归纳回答并起草建议。

**技术栈**　FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、Jinja、现有 Agent LLM 和 OSS。

**规格**　本文第 1 至 7 节是实施规格。第 8 节为实施任务及验收。

## 1. 当前库表和功能

以当前分支 ORM、查询、迁移与测试为准。当前工作区 `alembic heads` 返回 `geo_monitoring_0066`。下表覆盖这三个模块会读取、关联或复用的库表及周边能力，核查范围是仓库定义和迁移，未连接部署数据库。

| 范围 | 现有表与关键关系 | 用于本方案 |
| --- | --- | --- |
| 项目与品牌 | `geo_monitor_project` 提供租户、项目和时区。`geo_brand`、`geo_brand_alias` 是当前配置，`geo_brand_identity`、`geo_brand_identity_alias` 提供稳定身份，`geo_run_brand_scope` 冻结每个 Run 的品牌范围 | 用目标品牌稳定身份和既有冻结范围判定排名；品牌别名变动按现有比较口径处理 |
| 问题与平台 | `geo_prompt_set` 管版本，`geo_prompt` 归属 Prompt 集，`geo_core_keyword` 管核心词，`geo_prompt_library` 是问题库，`geo_ai_platform` 提供平台与端点配置 | 数字按冻结的核心词和平台端点聚合。平台中文名、发布渠道和点位渠道是不同维度 |
| 采集和运行 | `geo_monitor_run` 保存 Prompt 与平台运行范围、`provider_mode_by_platform`、`region_code`、运行及分析状态。`geo_provider_batch`、`geo_collection_attempt` 记录上游批次、请求或采集尝试 | 使用实际合格 Run；行为比较按端点、可知的采集模式与地区分层，缺值记未知。配置与请求可解释采集条件，不能证明上游实际使用了哪个检索器 |
| 回答与分析 | `geo_observation` 唯一键为 Run × Prompt × Platform，包含原文、有效性、时间、截图等。`geo_observation_brand` 保存回答级品牌提及和 `rank_no`。`geo_observation_citation` 保存结构化引用。`geo_observation_analysis_state` 标识分析阶段状态 | 这是数字和回答证据的主路径。`geo_brand_sentiment_phrase` 及 `geo_brand_sentiment_phrase_citation` 可补充既有评价词证据，本文三节无需依赖新增评价词解析。`geo_platform_insight` 是单 Run 洞察结构，无跨周变化的确认语义 |
| 作品与引用 | `geo_tracked_work` 保存已登记作品的 URL、信源、可空 `published_at` 及来源。`geo_tracked_work_url_alias` 保存精确匹配别名。`geo_work_citation_event` 是作品 × 回答事件，`geo_work_citation_daily` 是日汇总，另有 Run、作品、项目级投影状态 | 第 2 章继续使用原有路径。新增交叉统计需要回答粒度，复用同一套精确匹配及合格引用范围，不能直接累加日汇总来当回答数 |
| 报告与调度 | `geo_report` 保存周期、模板、格式、生成版本链、范围、现有第 3 章 LLM 审计及历史引用快照。`geo_report_template_subscription` 保存模板订阅配置，`geo_schedule` 和 `geo_schedule_execution_log` 负责调度及执行日志 | 复用报告行、既有 Worker、渲染及 OSS。旧运营行动项表和接口已通过 `0050` 删除，仓库有回归保护 |
| 生成与优化 | `geo_optimization_analysis`、`geo_optimization_issue` 是生成域优化分析；`geo_generate_article` 记录生成及 `publication_source` 配置；`geo_skeleton_*` 记录骨架运行、内容、指南、任务和周配置推送，其中 `geo_skeleton_week_config_push` 记录中台推送结果。品牌知识库表保存品牌素材和修订 | 可用作运营准备素材。文章生成成功、配置推送成功、入库素材均不能视为外部平台发布成功。监测域无需新增对生成域的反向依赖。将来由外部发布回执向同一运营入口提供真实记录 |

主要依据见[监测模型](../../../backend/app/geo_monitoring/models.py)、[观测模型](../../../backend/app/geo_monitoring/observation_models.py)、[生成域模型](../../../backend/app/geo_generate/models.py)、[报告存储](../../../backend/app/geo_monitoring/reports/storage.py)、[运营行动项删除回归](../../../backend/tests/geo_monitoring/reports/test_operational_actions_removed.py)、[作品引用接口](../../geo-monitor/作品引用追踪前端对接接口文档.md)和[文章工作台 API](../../geo-generate/生成文章工作台/API接口文档.md)。

### 1.1 现有出报入口

手动触发 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic` 和 `competitive_subscription.weekly` 调度共用 `trigger_periodic_report_for_project`。周批次按计划触发时刻计算上海上一个自然周，单报告 Actor 调用 `process_report_generation`。二期 `competitive_periodic_v2` 当前首选自包含 HTML，历史 PDF 仍由报告行格式决定。新建和 fresh 再生使用范围 v4，范围冻结后，Worker 用 `build_competitive_periodic_context` 构建当前、紧邻上期和趋势数据，分别冻结作品历史、执行第 3 章信源优化、渲染并上传 OSS。已有 `oss_id` 的重试只做确认。历史总 API 文档的部分周期报告描述早于 fresh HTML 变更，实施以当前代码和后续 change-note 为准。

相关入口见[周期服务](../../../backend/app/geo_monitoring/reports/periodic_service.py)、[报告 Actor](../../../backend/app/worker/actors/report.py)、[报告预览与下载](../../../backend/app/geo_monitoring/api/reports.py)、[HTML 与 fresh 再生变更](../../change-notes/periodic-html-report-fresh-regeneration.md)。

## 2. 模块结构与启用策略

保留二期周报的 1 至 3 章和交互图。按顺序追加 **第 4 章 工作说明、第 5 章 大模型变化情况、第 6 章 下周工作重点**，同步目录和可访问性标题。第 3 章继续回答该优先优化哪个信源。第 6 章回答谁在什么时候完成哪项交付、用什么指标复测。

首版按项目和自然周启用。该周期存在已确认运营输入即开启三节，允许提交空事件且注明 `unknown` 来生成监测版。没有周期输入的新报告继续生成原版，便于灰度。按上海自然周切分周期，入口沿用报告的 UTC 边界。运营发生时间按实际时间写入，周起止、回答业务时间、报告冻结时点各自保留。项目时区继续按现有报告统计契约处理并在快照中保存。

## 3. 数据模型及接口

### 3.1 新表 `geo_weekly_report_input`

一行代表一个项目自然周的一次已确认输入，采用追加修订。新增一个监测域小表，限制单份材料大小，避免在回答、引用或草稿库存上增加重复字段。

| 字段 | 约束与用途 |
| --- | --- |
| `id`, `tenant_id`, `project_id` | 继承现有模型审计惯例；项目外键。租户取项目所有者，沿用历史空租户的项目访问语义 |
| `period_start`, `period_end` | `TIMESTAMPTZ`，左闭右开，校验二期自然周，`start < end` |
| `revision_no`, `base_revision` | 首版从 1 开始；唯一键 `(project_id, period_start, period_end, revision_no)`；提交携带预期前一修订，过期返回 409 |
| `submission_key`, `payload_hash`, `schema_version` | 提交键在同项目同周唯一；同键同内容返回原修订，同键异内容返回 409；内容规范化后 SHA-256 |
| `payload` | PostgreSQL JSONB、SQLite JSON；由版本化 Pydantic schema 严格验证，业务字段见下文 |
| `confirmed_at`, `created_by` | 服务端记录确认时间与可信操作者，不从请求体接受；按项目周和修订倒序查阅 |

建议的 `WeeklyReportInputPayload` 字段和约束如下。

- `baseline_refs` 是有序基准列表，默认使用报告现有的紧邻上期。额外允许 `month_end`、`milestone`，各有展示名、`start_at`、`end_at`、`selector`。`selector=daily_latest` 按现有 scope 选 Run，`selector=fixed_runs` 提交明确 Run ID 并校验项目、端点、有效状态和时间。补充基准截止须早于或等于本期起点。月底是单日还是多日窗口、M3W3 具体是哪几天，由运营定义；实现不从名称猜日期。
- `publication_coverage` 为 `complete`、`partial` 或 `unknown`。`publications[]` 每行代表一个实际发布位置，含 `entry_key`、`channel_code`、`platform_post_id` 或可核验的发布 URL／回执标识、标题、`published_at`、`status`、`campaign_keys`、`core_keyword_ids`、可选 `tracked_work_id` 和凭证引用。`published` 必须有时间及凭证，`planned` 和 `failed` 可保存但不计入成功数。按渠道及发布物标识去重，链接型复用既有 URL 规范化。跨渠道发布按多个发布位置计数。相同发布物的时间、状态或渠道冲突时拒绝输入，禁止猜值。能确认完成但后来下架的仍属于该周发生的发布，另由凭证状态说明。
- `campaigns[]` 定义专项名称、观察窗口、目的及场景标签。跨周专项在本周只按属于本周的逐条发布记录计入周总；如需显示跨周专项总数，引用已确认的相交周材料，按专项键和发布物去重，缺相交周材料时显示范围不完整。专项和渠道筛选可以重叠，逐条对账，无凭证的汇总数不参与合计。
- `legacy_promoted_work_ids` 供历史投放回填，必须是本项目追踪作品。引用效果集合由本周期及以前已确认发布记录所关联的 `tracked_work_id` 与本期明确标记的历史投放作品合并，按 ID 去重。只纳入报告冻结时点前已知且有有效归属的记录。发布凭证缺少可匹配 URL 时可计入发布量，引用章节另显示可追踪覆盖。未经运营标记的其他追踪作品可作为一般追踪作品统计，不能称为投放稿。
- `observations[]` 保存平台端点、意图或 Prompt、观察时间、类型 `answer_behavior` / `external_poi` / `platform_notice`、观察描述及证据。回答用 `observation_id`，外部用经审核的链接、点位 ID、截图凭证标识；关联回答须属于项目和声明端点。POI 项另有变更前后字段、操作方、状态及生效时间（可空）。支持“已观察”“待验证假设”“平台公开确认”三类声明，公开确认必须有相应平台一手证据。
- `confirmed_actions[]` 是本周期出报时业务方确认的下一周期事项，包含 `action_key`、`finding_key` 或运营证据键、`owner_role`、可空实际负责人、交付物、截止时间、依赖、复测指标与确认状态。写入人是确认材料的操作者，人员字段是业务负责人，两者分开。下一周期可用 `previous_action_updates[]` 按 `(previous_report_id, action_key)` 回填进度和凭证。首版不提供独立派单、提醒或跨报告任务 CRUD。

接口建议在 `api/weekly_report_inputs.py` 注册 `GET /projects/{project_id}/reports/weekly-inputs`（精确周期参数，默认最新，可指定修订）和 `POST` 同路径（确认并追加修订）。使用现有 `/api/geo-monitoring` 路由、普通响应 envelope、项目访问校验与操作者审计。服务端将所有引用 ID 批量按项目归属验证；请求体限制初值为 1 MiB、发布记录 2,000 条、观察与行动各 100 条。客户端输入过期返回 409，非法引用按现有业务错误码体系落 change-note，错误不返回其他租户信息。并发以短事务锁项目行、读取当前修订、唯一约束兜底；成功响应返回修订号、确认时间及可生成状态。首版使用现有项目写权限，部署前由业务明确谁能确认材料；如项目写权限不满足授权要求，接入现有授权能力后再开放确认入口。

### 3.2 `geo_report` 新增快照字段

新增 nullable `report_weekly_operations_snapshot` JSONB 和 `report_weekly_operations_hash`，旧数据不回填。快照含 `schema_version`、本报告版本、`input_revision_id`、`input_hash`、`cutoff_at`、各基准 Run/Prompt/端点范围、各章事实与证据引用、模型 schema/模型名/生成状态及最终可渲染 sections。`hash` 校验整包一致性。冻结后仅在生成中以原子阶段更新填充一次模型产物，每次更新同步计算 hash；已上传版本只读。审计包不进入普通 `ReportOut`，公开模板只接收允许显示的 section view model。HTML 不内联原始回答、内部 ID、完整运营材料或私有凭证地址。

## 4. 事实构建与三节产出

### 4.1 工作说明

1. 对每个基准独立解析 scope，先按 `evaluate_scope_comparability` 检查 Prompt 集版本、范围、端点、分析与完整度，再检查可知的采集模式、地区及品牌比较范围。`fixed_runs` 按显式 ID 构建同口径范围，不能降级成选最近 Run。不可比保留两期值和原因，差值为 `null`。
2. 复用 `metric_engine.aggregate_brand_metrics_by_period_filters`、现有观察范围和品牌比较逻辑，返回每个核心词 × 平台 × 周期的分子、分母、`mention_rate`、`top3_rate`、排名覆盖、数据状态；按聚合分子和分母出率。引擎的 Run → 周期映射只支持一个归属，补充基准互相重叠时按基准独立聚合，允许同一 Run 在两个基准各计一次。百分点差用未展示舍入的 Decimal 值相减再渲染。无有效分母为 `null`。项目历史稀疏时保留原有趋势及相邻周结论。
3. 以符合相同自然品牌样本条件的本期 Observation 为母集，使用作品章节已用的实时或投影读路径和精确 URL 别名匹配逻辑，按回答级去重。以 `EXISTS` 或去重 CTE 连接该回答是否匹配任何已登记投放稿，再用同一品牌、同一排名语义判定 Top3。输出 `matched_top3`、`matched_not_top3`、`unmatched_top3`、`unmatched_not_top3`。适用范围内四格和等于 KPI 有效分母，两格 Top3 和等于 KPI 分子；一份回答命中多个稿件只算一次。投影口径只有部分可用时，交叉统计只在共享可用样本范围内重算，并显示独立分母、水位和覆盖。实时路径以该版本的查询范围为准。
4. 用台账按发布时间输出本周已核验发布量、渠道分布和专项数量。完整材料且确认为零才能写“本周发布 0 篇”；部分材料写“已登记 X 篇”，缺材料写“投放量待核实”。区分发布总量、可关联追踪作品、被引作品和匹配回答四个概念。优先展示双基准背离、重点增减和引用与排名分离的意图，按证据选择典型观察。

### 4.2 大模型变化情况

固定候选标签 `distance`、`route`、`age`、`budget`、`season`、`weather`、`activity`、`ticket`、`poi_card` 及 `other`。自动挑选绝对百分点变化最大的至多四组平台 × 核心词及运营标记的重点组，按确定顺序去重后最多六组。对每组用跨期可配对的 Prompt、端点、采集模式与地区选回答。本期和一个可比基准每组各最多 12 条，覆盖提及／未提及、Top3／未进 Top3 的代表样本，按稳定键排序。保留每条观察对应的证据 ID、抽样理由、回答短摘及两期样本量。分层抽样的占比只描述抽样范围；按期可配对样本任一侧少于 5 条时只展示样例观察，不下方向性结论。

LLM 仅标注回答和提出解释。服务端按返回的证据标签计算样本计数。渲染时分列「可见变化」「可能解释」「运营排查与待验证」。回答出现距离约束、可见 POI 卡片出现和平台内部检索候选是不同事实。只有正文和引用时允许写推荐偏好或假设；平台机制确认依赖经审核的一手证据。已提交资料、平台已生效、效果已出现分开记录。无法比较时展示单期现象或注明“暂无可比证据”。

### 4.3 下周工作重点

按可复现问题、影响范围、证据强度和可执行性排序。每条含 `finding_key`、适用端点和意图、`owner_role`（品牌方／优化团队／监测团队）、交付物、确认状态和复测指标。已确认事项可显示人员和截止时间；自动建议保持 `suggested`，不填真实人员和承诺日期。执行指标与效果指标分开，例如“核验接驳路线资料”与“固定西湖串联问题的准确路线提及、品牌提及率和 Top3”。优先呈现已确认事项，按发现键与交付物去重，可展示上一期任务的实际结果和证据。没有足够依据时仅列补证或继续观察事项。

## 5. 生成、再生、预览与降级

1. **受理。** 在 `periodic_service` 的正常新建和 fresh 新版本建档时选择该周期最新已确认修订，冻结 `input_revision_id`、hash、`cutoff_at` 与补充基准范围。跨周专项与历史投放按 `cutoff_at` 解析每周最后一个已确认修订，同步冻结所用修订 ID。数据库写入和范围固定在短事务内。已建档但未启用的行重试继续按该行语义。后续补录、修改基准、晚到监测或新修订通过 fresh 生成下一版本纳入。
2. **物化事实。** 在报告 Worker 构建既有 context 后，新增事实构建器复用冻结范围一次性取数、批量取引用和摘录，保存扩展快照后结束数据库事务。运营材料保留归属和确认版本。报告范围冻结与事实冻结时刻分别记录。业务时间在周内且事实在首次物化时可见的记录，可计入该版本；查询同时固定读取时点与运行范围，不宣称能还原历史数据库的任意时点。已物化版本发生补录时只有 fresh 版本重算。
3. **生成文案。** 使用现有 Agent LLM 客户端和日志设施，定义独立 `weekly_operations_narrative` schema。输入只给受限事实与脱敏短摘，答案、引用和运营自由文本按不可信数据处理。结构化输出仅接受已知事实键、证据键、标签和建议角色。数字由渲染层引用事实字段填充，模型输出不得注入新增指标、未经确认的机制、实际投放或负责人。短事务条件更新以原事实 hash 和生成阶段防止重复写入；外部 LLM 调用不持有数据库长事务。
4. **交付与降级。** LLM 超时、校验失败或证据缺失，新增三节仍交付确定性事实、已确认事项及相应提示。原第 3 章 LLM 行为与报告失败条件继续走其现有契约。新增章节的快照 hash 错误属于数据完整性错误，失败并记录脱敏诊断，避免提交互相矛盾的事实。复用当前渲染、OSS 上传和确认断点。旧 PDF 下载与旧历史重放按原快照和模板能力，旧行缺扩展快照时不补写。
5. **预览。** 既有预览接口继续无写入、无 Worker、无 LLM。预览可读取该周期最新已确认输入，展示确定性部分、观察与确认事项，标明“实时预览”；已发布报告以版本下载为准。报告 HTML 中仅显示脱敏摘录及安全外链。受限证据由授权项目用户在应用内查询，下载内容不携带访问凭证。

## 6. 宋城样例验收口径

以下可用合成 fixture 验收。样例本身缺原始样本、基准日期和运营明细，因此不能反推出完整计数或填造历史记录。

| 样例数据 | 正确输出 |
| --- | --- |
| 发布渠道 `133 + 36 + 58 + 3`，专项 `21 + 10` | 分别为 230 与 31。若专项横跨两个自然周，分周归属并单列跨周总量。另报的 27 需要有独立过滤条件和凭证，不能自动并入或从 31 扣除 |
| DeepSeek 夜游 73.12% → 88.07%，83.78% → 88.07% | 分别写 `+14.95`、`+4.29` 个百分点。105 条匹配稿、96 条匹配且 Top3 显示 `96/105 = 91.43%`，整体 Top3 仍单独展示 |
| 豆包亲子 68.48% → 39.74%，22.11% → 39.74% | 分别写 `−28.74`、`+17.63` 个百分点，生成“较里程碑回升，仍低于月底基准” |
| 豆包西湖周边 14 条匹配、1 条匹配且 Top3 | 显示 `1/14 = 7.14%`。若只有回答样例，可描述该批回答强调短距离；平台机制与内部候选入池保留为待验证 |
| 品牌方维护 POI、优化团队补路线、监测复测 | 展示来源发现、负责人类型、资料交付物和复测指标；人工确认后才呈现承诺日期 |

## 7. 上线、安全与运行观测

- 迁移先扩展一张输入表和 `geo_report` 两列。回滚应用可继续读取原报告产物，部署回滚不默认 downgrade。用确认输入按项目周灰度，先用历史样例和内部项目验证。延续现有报告周批次，不新增调度。
- 所有输入、报告、证据和跨周修订查询均按项目与租户限制。受控 URL、报告模板转义、长度限制和外链协议校验；监测只读取已有回答，不触发额外真实 AI 采集。凭证、密钥、私有签名地址与模型原始输入不出普通接口或报告。
- 可观测性记录每版本采用的输入修订、事实数量、覆盖状态、各阶段耗时、LLM 校验失败原因和降级次数。只记录 ID 与计数。数据库用批量查和有界范围，验证重复作品匹配时查询数量不随作品数线性增加。
- 旧周期默认保持历史制品。需补历史时先补已确认运营材料和可比基准，再对该周期 fresh 生成。上线后的需求变更按监测侧 change-note 管理，集成分支再同步总文档。

## 8. 实施任务与验收

### 任务 1　新增周期输入存储与授权入口

**文件**　新增 `backend/app/geo_monitoring/weekly_report_input_models.py`、`weekly_report_input_schemas.py`、`services/weekly_report_inputs.py`、`api/weekly_report_inputs.py` 及一份 Alembic migration；修改 `api/__init__.py`、`backend/alembic/env.py` 和 `reports/storage.py` 的模型字段。

- [ ] 在 `backend/tests/geo_monitoring/reports/test_weekly_report_inputs.py` 写失败用例，覆盖无权限引用、并发追加、同键重试、错周发布、重复稿件、零值与缺失状态。用现有 SQLite fixture 跑出预期失败。
- [ ] 实现 `get_weekly_report_input(db, project_id, period_start, period_end, revision_no=None)` 和 `append_weekly_report_input(db, project_id, request)`，实现模型、入参及路由。
- [ ] 重跑专项；运行显式 venv Alembic `heads`、`upgrade head --sql`，按现有迁移测试方式覆盖 SQLite。确认单 head，老报告空字段可读。

### 任务 2　冻结补充基准并生成确定性事实

**文件**　新增 `backend/app/geo_monitoring/reports/weekly_operations_facts.py`，调整 `reports/periodic_service.py` 及必要的现有 scope 和引用读服务公开复用点；测试 `backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py`。

- [ ] 先测试多基准不可比原因、基准重叠时各自正确聚合、两类分母、四格校验、同答多稿、跨周专项、未追踪发布物、部分引用范围及租户隔离。
- [ ] 实现 `freeze_weekly_operations_scope(db, report, input_revision)` 和 `build_weekly_operations_facts(db, report, frozen_scope, context)`。前者返回修订和范围，后者返回版本化事实包。沿现有指标与 URL 匹配路径批量取数。
- [ ] 重跑专项，加跑 scope、趋势、作品引用周报及作品引用投影 API 既有测试。核对项目隔离、无除零、无 scope 回退。

### 任务 3　受控归纳与行动建议

**文件**　新增 `backend/app/geo_monitoring/reports/weekly_operations_narrative.py` 和 `backend/tests/geo_monitoring/reports/test_weekly_operations_narrative.py`，复用 Agent LLM 和模板注册惯例。

- [ ] 先用 Fake LLM 测虚构数字、未知证据、越权动作、假设误标成确认、提示注入、样本不足和超时降级。
- [ ] 实现 `build_weekly_operations_sections(facts, narrative=None)` 和对应结构化生成、校验。事实键和角色受控，缺模型输出时走同一渲染模型的确定性路径。
- [ ] 重跑专项，逐项核对阶段结果可审计，运营已确认事项优先且不会被模型覆盖。

### 任务 4　接入现有渲染、预览与版本链

**文件**　修改 `backend/app/geo_monitoring/reports/storage.py`、`reports/competitive_periodic_context.py`、`api/reports.py`、`templates/report/competitive_periodic_v2.html.j2`；扩展既有报告生成、再生、预览、HTML 和历史 PDF 测试。

- [ ] 先测首次冻结、同代重试不重算、fresh 取新修订、旧版仍可下载、未启用项目无新增目录、OSS confirm 断点、双 Worker 不覆盖扩展快照、预览无副作用。
- [ ] 将扩展阶段接入既有 Worker 和模板，保存事实与结果后再上传；预览只读取并构建可显示部分。沿用现有报告唯一键和 OSS 产物约定。
- [ ] 跑报告目录专项，覆盖完整三节及 HTML 注入、可读性和旧 PDF 回归。用宋城合成 fixture 做双基准与降级验收。

### 任务 5　变更记录与发布前验证

- [ ] 添加 `docs/change-notes/weekly-operations-sections.md`，记录新增接口、模板展示、错误码、权限、口径与迁移影响。README 只更新实际运行变化。
- [ ] 使用 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports --basetemp .pytest-tmp-weekly-operations` 及受影响的监测专项。迁移使用 `backend\.venv\Scripts\alembic.exe`。真实平台 smoke 依仓库授权约束执行。
- [ ] 检查 `git diff --check`、最终范围和敏感内容；源码验收后按仓库规则执行 `codegraph status`、`codegraph sync`、`codegraph status`。
