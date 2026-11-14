# 周报运营复盘总结变更记录

> 分支：`dev-feat/zzy-week_report_add_some_module_content`
> 迁移头：`geo_monitoring_0067`（本批唯一新增迁移）
> 适用模板：`competitive_periodic_v2` 周报。2026-11-09 起新报告无人工材料也自动生成三节；旧报告保持原版交付。

## 2026-11-14：Top3 小模块、来源与内容侧重分析、平台化工作重点

本节调整目录下三组总结的内容结构，仍不新增第 4～6 章、表格或目录项。

- **工作说明：** 在原有结论与关键数据之后新增「Top3率（以上周数据为基准）」子模块，按非品牌核心词逐一展示各平台 Top3 提及率从紧邻上期到本期的变化，例如「杭州亲子游：豆包 22.11%→39.74%；DeepSeek 77.03%→54.55%」。核心词命中目标品牌标准名或启用别名时排除；上周不可比或缺分母时只展示本期值并标注，不计算方向。发布登记之后新增一至两句发布意义，说明本周文章旨在解决什么问题、补强哪些内容或希望改善哪些指标，使用目标语气，不写成已实现效果。
- **大模型变化情况：** 移除各平台各核心词的提及率、Top3 提及率明细与样例变化叙述，改为三个子模块：一、各平台引用来源占比变化，按平台展示变化最明显的三个来源类型（新闻/行业媒体、内容社区、企业官网等）由上期到本期的占比，并由服务端固定事实句给出数值与方向；模型只解释来源结构变化对内容与品牌可见度的含义。二、核心词引用内容侧重变化，按非品牌核心词归纳当前与上期引用文章标题、站点和来源类型的内容侧重差异。三、发布内容补强方向，说明本周已登记文章要完善或强化哪些内容不足。标题样例去链接、去重并限量，按不可信材料处理。
- **下周工作重点：** 不再标注品牌方、优化团队、监测团队等责任方。按平台输出一至两条最需要解决的文章内容问题，以及一至两条与问题对应的内容与营销策略。模型未返回平台建议或模块降级时，回退到确定性建议的交付物与复测指标，同样不显示责任方、真实人员或承诺日期。
- **数据与证据口径：** Top3 矩阵复用冻结的上一期基准指标；来源占比统计冻结范围内有效、非品牌导向回答的有效引用条数，按展示来源类型归并，无引用时不推断变化；引用内容只使用标题、站点和来源类型，不读取全文、不访问外链。各平台内容缺口由确定性指标（提及率/Top3 环比下降或偏低）和来源结构变化生成，避免模型凭空指定问题。
- **生成与校验：** 工作、变化、行动三个 Prompt 分别升至 `2.2.0`、`3.0.0`、`3.0.0`；内部 narrative schema 升至 `3.0`，事实 schema 升至 `2`。新增字段中的数字、百分比、日期、趋势结论、未知识别、未知核心词/平台、责任方与已实现效果断言均拒绝；单模块校验失败仍只降级该模块。旧事实/旧 sections（schema 1）继续按原布局只读渲染，不回写、不补调模型。
- **API/生命周期/配置/部署：** 不新增公开 API 参数、响应字段、数据库迁移、队列或配置；受理、冻结、重试和上传生命周期不变。已上传报告不自动覆盖，需按现有强制再生入口生成新版本。统计与展示口径变化见本节，不修改 `docs/API接口文档.md` 的接口契约。
- **验证：** 新增 Top3 品牌词排除与上期基准、来源占比归并、引用标题脱敏与限量、平台缺口、发布意义位置、三子模块渲染、平台问题/策略、责任方与数字拒绝、旧 schema 兼容及最终 HTML 测试。使用 SQLite、Fake LLM、Fake OSS，不连接真实平台或执行付费 smoke。

## 2026-11-11：工作说明以结论和关键数据为主

本节替代早期「程序逐项展示指标明细，再追加模型解释」的工作说明策略。

- **行为与原型影响：** 工作说明优先呈现重点判断，把所选指标的本期值、可比基准变化和简短解释放在同一段。最多选择三个重点平台/意图，每项只保留最能支撑判断的一个指标；同组其它基准仍一并保留，走势相反时明确表述分化。发布登记合并为一段，仅列主要两个渠道并保留缺日期说明；作品引用以匹配数和进入 Top3 的回答数支撑判断，不再同时重复总体/匹配比率。回答元素合并为一段、最多两项重点线索。保持目录下原布局，第 1～3 章及另外两个总结模块不变。
- **生成与证据：** 工作模块 Prompt 升至 `2.1.0`；新增可选内部 `chapter4_insights`，用受控事实键、指标名和最多 120 字的解释定位重点。归纳读取同平台/意图的受限回答短摘，作为不可信材料处理。未知/重复键、跨平台/意图合并、解释中的数值或趋势断言仍拒绝；方向和关键数据由程序从对应冻结事实生成，不由模型填写。不编造发布、投放动作或效果因果。
- **边界与兼容：** 不可比、缺分母时不生成方向或差值，部分引用覆盖及数据水位继续显示。无模型、旧快照或模块失败时，按平台/意图合并基准，优先归纳幅度最大的三个重点变化；旧 points/summary 兼容只读展示，不回写快照、不新增模型调用。
- **API/生命周期/配置/部署：** 无公开 API 参数、响应、数据库迁移或配置变化，受理/冻结/重试/上传生命周期不变。README 已同步。更新 API 和 worker-report 后，新生成报告采用本策略；已上传报告需按现有强制再生入口生成新版本，不自动覆盖。
- **验证：** 覆盖关键指标与解释同段、两基准反向变化、模型仅选有利基准、非法事实归属和数字、不可比/缺分母、引用计数缺失、重点数量限制、三模块隔离与短摘关联、新旧路径最终 HTML。使用 SQLite、Fake LLM、Fake OSS，不执行真实付费 smoke。Windows 沙箱内 asyncio 本地 socket 初始化受阻，测试在批准的沙箱外环境运行。

## 2026-11-09：三部分并发、上海时间与领导版文案

- **页面/文案：** 工作说明、大模型变化情况、下周工作重点统一将结构化时间及文字中的 ISO/UTC 时间转为上海时间显示，含水位、截止时间、跨日和历史 sections；已带 +08:00 的值不会重复加八小时。复用趋势指标中文标签，将 mention_rate、top3_rate、average_rank 等变为中文业务描述，常见普通字段及未知 snake_case 标识也不直接出现在可见文字中。保持目录下的分点布局及原第 1～3 章。
- **生成协议：** 正常出报使用 `weekly_operations_work`、`weekly_operations_changes`、`weekly_operations_actions` 三个独立 Prompt/schema，并发发起三个请求。每个请求只接收所需的冻结事实，不读取其它请求结果。三次请求共用同一事件循环/客户端，全部结束后关闭；外部调用期间不持有报告数据库事务。旧单次模板仅保留兼容。
- **降级/审计：** 分别校验各模块，单模块超时、返回失败或结构/业务校验不合格时只降级该模块。扩展快照 narrative schema 2.0 保存各模块状态和模型；部分成功为 partial，全部失败为 degraded。原 accepted → facts_ready → sections_ready 与 CAS、上传确认和旧快照契约继续复用，不引入并行数据库写入；同一代重试不重复调用模型。
- **API/配置/部署：** API 入参出参及 UTC 存储不变，不新增迁移或配置；沿用 AGENT_LLM_* 的模型、超时和有限重试。README 已更新，既有生命周期不新增阶段或队列。部署需更新 API 和 worker-report，已上传旧报告仍需 fresh 再生才能更新文件。
- **验证：** 新增并发屏障证明三请求同时在途、输入/输出隔离、单部分失败隔离、无事务调用和关闭时序、分模块审计、UTC/其它偏移量/无时区存储值/跨日与已是上海时间的转换、旧快照只读转换及中文字段文案测试。使用 SQLite/Fake LLM/Fake OSS，未执行真实付费 smoke。

## 2026-11-09：工作说明补充回答元素提示

- **行为与页面影响：** 目录下的工作说明增加程序生成的回答元素总结点，并向现有 LLM 传递线索供解释。覆盖百度地图有效来源引用、百度地图 POI/地点信息表述、POI/地点卡片表述、路线接驳、距离步行和票务预约信息；最多展示六条重点提示，优先新观察及地图相关线索。不新增表格、章节、人工流程或 API 参数。
- **证据口径：** 扫描本项目冻结 Run、Prompt、平台范围内有效且非品牌导向、品牌分析成功的完整回答，正文后部也可命中；使用有效引用及规范化域名识别百度地图来源，非引用链接、伪装域名及否定表述不作为正向证据。链接从元素短摘中移除；只保留少量短摘及证据键。仅有截图地址不做视觉识别，地图引用不能升级为 POI 卡片。
- **两期比较：** 使用紧邻上期冻结范围，按平台比较同问题覆盖；上期可比且覆盖本期相关问题时，才区分「新观察」与「延续出现」。无上期、不可比或问题覆盖不足时只记本期可见。均明确限于监测范围，不宣称平台首次上线或内部机制变化。已删除/损坏的冻结范围继续沿用既有失败契约，不回退实时范围。
- **归纳与兼容：** 内部 `chapter4.answer_elements` 为可选事实及展示字段，随既有 facts/sections 快照物化。Prompt 升至 1.3.0，同一调用读取受限线索元数据和按平台/元素/证据键关联的不可信短摘；无相应证据或缺少可比上期时，拒绝 POI/错误新增断言。预览/归纳降级仍展示程序事实；旧快照字段缺失时保持兼容，旧产物不回填，fresh 才读取新数据。数字和统计口径不由模型修改。
- **运行/配置/部署：** 不新增迁移、配置、队列、外部地图/OCR 调用或生成域依赖；无需付费 smoke。README 已同步。更新 API 与 worker-report 后，用原周期接口生成新版本即可。
- **测试：** 覆盖正文后部线索、有效引用/域名伪装/非引用、否定与 URL 脱敏、相同问题和平台的两期比较、无上期/不可比/覆盖不足、冻结范围损坏、无依据 POI/新增拒绝、LLM 事实包传递及最终工作说明 HTML。

## 2026-11-09：目录下分点总结布局

本节替代下文初版的「追加第 4～6 章」展示方案，默认全自动取数与 LLM 归纳行为继续保留。

- **页面影响：** 目录仍仅保留原第 1～3 章。目录结束后、第 1 章之前，依次展示「工作说明」「大模型变化情况」「下周工作重点」三组无章节编号的小标题及分点总结。移除原尾部三章、锚点与其中的对比表格/样例表格；原第 1～3 章表格、趋势图和交互不变。
- **归纳与兼容：** 复用单次 `weekly_operations_narrative` 调用，Prompt 升至 1.2.0、内部 narrative schema 升至 1.1，新增可选 `chapter4_points` / `chapter5_points`，工作建议继续复用既有结构。新总结点只承载解释性文字，不复述数字或趋势结论；程序始终依据冻结字段生成发布量、比率和有符号差值的事实句，防止模型串用其它指标的合法数字。样本不足、不可比、部分引用覆盖和数据水位均由程序强制保留。沿用链接/机制断言校验，补充计数校验，观察保留声明状态。渲染出口统一适配新点与旧摘要/事实/分组/行动，不修改已冻结快照、不额外调用模型。无 LLM 的预览/降级也输出确定性分点文字。
- **契约与部署：** API 入参、普通出参及配置不变，无新增迁移；README 与 `.env.example` 同步展示位置说明。更新 API、worker-report 后，新生成产物采用新布局；已上传旧文件不自动覆盖，需要 `force_regenerate=true` 出新版本。
- **验证：** 新增目录后位置、无额外目录项/章节/总结表格、多点输出、安全校验、旧 sections_ready 无模型重试及确定性数字保留测试；本地合成 HTML 检查桌面、窄屏、打印布局，不将截图中的数据当作业务事实，不触发真实 LLM/OSS。

## 2026-11-09：默认全自动生成

本节替代下文初版中的「有已确认材料才启用」条件；人工材料接口仍兼容。

- **契约与原型影响：** `POST /projects/{project_id}/reports/periodic` 使用原入参，二期 weekly 新建/强制再生自动包含三节；不要求先调用 `weekly-inputs`，不要求开启确认开关或配置确认者。报告列表/下载响应字段不变，目录默认追加三节。预览也自动展示三节的确定性内容，仍无写入、无 LLM。
- **来源：** 无人工材料时查询当前项目未删除的 `geo_tracked_work`，按 `published_at` 归入本周或历史集合；缺日期作品单独计数、不猜发布时间。复用现有 Run/Prompt/品牌事实、回答样例、作品引用读路径计算跨期指标并交给受控 LLM。追踪作品按来源域名分组，登记不代表自有投放或全部发布；无数据库依据的专项、人员、承诺日期、实际完成状态不编造。无可比上期时仍提供本期回答样例并说明不足。
- **生命周期：** 自动来源使用现有扩展快照的 scope schema v2，保存 payload/hash，修订 ID/号为 null；不写人工确认表。旧 scope v1 与已确认材料继续兼容。自动来源在受理时冻结，事实/章节仍沿 accepted → facts_ready → sections_ready 推进；重试复用，fresh 才读取新增数据，旧报告不回填。
- **LLM 与配置：** 正常出报自动调用既有 `weekly_operations_narrative`，复用 `AGENT_LLM_*`，无需新增配置；模型失败沿用事实/建议降级交付。`WEEKLY_OPERATIONS_CONFIRM_ENABLED` / `_ACTOR_IDS` 仅控制兼容人工材料 POST。
- **README/部署：** README 与 `.env.example` 已更新。无需新增迁移；仍需已有 `geo_monitoring_0067` 的表/快照列。测试环境需同步更新 API 与 `worker-report`，不能只更新调用端；已生成报告需 fresh 再生。
- **验证：** 新增无材料出报并调用 LLM、确认关闭不阻断、自动作品筛选/隔离、排队后修改与 fresh、旧报告兼容、无上期样例、自动来源 hash 及无副作用预览测试。使用 SQLite、Fake LLM 与 Fake OSS，不连接真实平台或执行付费 smoke；实际运行结果见本次交付说明。

## 1. 接口与契约

### 1.1 新增接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/geo-monitoring/projects/{project_id}/reports/weekly-inputs` | 按精确周期读取最新或指定修订 |
| POST | 同上 | 确认并追加一个修订 |

兼容前缀：`/api/v1/geo-monitoring/...` 由监测域路由统一挂载，无需单独注册。

GET 查询参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `period_start` / `period_end` | 是 | 显式 UTC 边界（`Z` 或 `+00:00`），左闭右开，必须是 Asia/Shanghai 自然周 |
| `revision_no` | 否 | 指定修订；省略返回最新修订；不存在返回 `40421` |

POST 请求体：

```json
{
  "period_start": "2026-08-09T16:00:00Z",
  "period_end": "2026-08-16T16:00:00Z",
  "base_revision": 0,
  "submission_key": "week-33-ops-1",
  "schema_version": 1,
  "payload": {
    "baseline_refs": [],
    "publication_coverage": "complete",
    "publications": [],
    "campaigns": [],
    "legacy_promoted_work_ids": [],
    "observations": [],
    "confirmed_actions": [],
    "previous_action_updates": []
  }
}
```

响应字段：`project_id`、`period_start`、`period_end`、`revision_no`、`base_revision`、`submission_key`、`schema_version`、`payload_hash`、`payload`、`confirmed_at`、`created_by`、`can_generate`。不返回租户内部字段或其他项目元数据。

### 1.2 修订与幂等语义

- 一行代表 `项目 × 自然周 × 修订`；首版 `revision_no=1`、`base_revision=0`，后续提交必须携带当前最新修订号。
- 同 `submission_key` + 同规范化内容 hash：即使 `base_revision` 已过期，也返回原修订（客户端丢失响应后的重试）。
- 同 `submission_key` + 异内容：`40927`。
- 新提交键 + 过期 `base_revision`：`40926`。
- 并发：项目行锁 `lock_project_configuration` 串行化同项目写入；数据库唯一键兜底。SQLite 用例验证唯一约束；PostgreSQL 行锁并发验证需授权测试库（见 §7）。
- 输入上限：请求体 1 MiB（按实际字节计数，覆盖无 `Content-Length` 请求）、发布记录 2,000 条、观察 100 条、确认行动 100 条、前序更新 100 条、专项 100 条、基准 8 条。

### 1.3 错误码

| code | HTTP | 含义 |
| --- | --- | --- |
| `40066` | 200（统一 envelope） | 周期非法、参数校验失败、引用不属于当前项目、发布物冲突、错周发布、观察/端点不一致等 |
| `40305` | 403 | 未开启确认入口，或操作者不在确认白名单 |
| `40400` | 200（统一 envelope） | 项目不存在或跨租户不可见（沿用既有语义） |
| `40421` | 404 | 指定周期/修订的运营输入不存在 |
| `40926` | 409 | 修订基线过期 |
| `40927` | 409 | 同一提交键已用于其他内容 |
| `40928` | 409 | Worker/快照内部完整性错误（材料与报告身份不一致、冻结范围损坏等） |
| `41301` | 413 | 请求体超过 1 MiB |

非法引用响应只携带字段名，不返回其他项目或资源元数据。

## 2. 权限与租户

- GET：沿用项目访问权限（`ensure_project_tenant_access`）；跨租户统一 `40400`，不泄露项目存在性。
- POST：在项目访问权限之外，额外要求运营确认权限：
  - `WEEKLY_OPERATIONS_CONFIRM_ENABLED=true`；默认 `false`（fail-closed）。
  - 鉴权启用时，操作者 `actor_id` 必须命中 `WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS`；空名单拒绝全部确认。
  - 未开启或未命中返回 `40305`。
- 输入行的 `tenant_id` 取项目所有者，`created_by` 取可信操作者上下文；请求体不接受这两个字段。
- 上线前由业务明确确认者名单，再开启 POST；不满足授权要求时仅开放 GET/预览。

## 3. 统计口径

### 3.1 周期与基准

- 周期为 Asia/Shanghai 自然周，接口接收 UTC 边界；报告行、材料行、回答业务时间、事实冻结时点分别保留。
- 紧邻上期沿用报告已冻结范围；`fixed_runs` 只使用显式 Run ID，不回退选择最近 Run。
- 每个基准独立聚合，允许同一 Run 在多个重叠基准各计一次。
- 可比性先复用 `evaluate_scope_comparability`（Prompt 集版本/范围、平台端点、分析完整度），再检查可知的采集模式、地区与品牌比较范围；不可比保留两期值，差值为 `null`。
- 比率由聚合分子/分母重算；无分母返回 `null`，不补 0。百分点差在展示舍入前用 Decimal 相减。

### 3.2 发布台账与引用交叉统计

- 发布总量只统计 `status=published` 且属于提交周的记录；`planned`/`failed` 不计入成功数。
- 材料覆盖：`complete` 且确认为零 → 「本周发布 0 篇」；`partial` → 「已登记 X 篇」；`unknown` → 「投放量待核实」。
- 专项按本周发布记录计入周总；跨周总量按专项键与发布物身份去重，缺相交周材料时 `range_complete=false`，总量为 `null`。
- 引用效果集合 = 本周期及以前已确认发布记录关联的 `tracked_work_id` + 本期明确标记的历史投放作品，按 ID 去重。
- 交叉四格以本期自然品牌有效回答为母集，用 `EXISTS` 关联投放作品；一条回答命中多稿只计一次。四格和等于有效分母，两格 Top3 和等于 Top3 分子。
- 投影读路径部分可用时只在共享可用样本（`collected_at < calculated_end`）上重算，独立分母与水位随快照保存；不可用时相关值为 `null`。

### 3.3 第 5 章与第 6 章

- 自动挑选绝对百分点变化最大的至多 4 组平台 × 核心词，合并运营标记重点组后最多 6 组。
- 每组每期最多 12 条回答样例；任一侧可配对样本少于 5 条时只展示样例观察，不下方向性结论。
- 受控标签：`distance`、`route`、`age`、`budget`、`season`、`weather`、`activity`、`ticket`、`poi_card`、`other`；标签计数由服务端按模型返回的证据标签统计。
- 模型只能引用已知事实键、证据键、标签与角色；未知键、虚构百分比、URL、人员姓名、承诺日期与未经一手证据的机制确认均被拒绝。
- 已确认事项优先并按发现键 + 交付物去重；自动建议保持 `suggested`，不填真实人员与承诺日期。交付物与复测指标分列。

## 4. 报告模板与页面影响

- 仅当新建 `competitive_periodic_v2` 周报在对应自然周存在已确认输入时，报告追加：
  - 第 4 章「工作说明」：发布台账、基准指标对比、投放匹配与 Top3 四格、运营观察；
  - 第 5 章「大模型变化情况」：可见变化 / 可能解释 / 运营排查与待验证，样例证据与标签计数；
  - 第 6 章「下周工作重点」：已确认事项优先、自动建议、上一期行动进展；
  - 目录同步追加三个锚点。
- 无输入或旧报告：不渲染第 4～6 章与目录项，原 1～3 章与交互图不变。
- 预览接口：读取该周期最新已确认输入，标记「实时预览」；无写入、无 Worker、无 LLM。
- HTML 只输出脱敏短摘、受控标签与经白名单字段；Jinja autoescape 覆盖运营自由文本。不内联原始回答、内部 ID、完整运营材料或私有凭证地址。
- 报告快照 `report_weekly_operations_snapshot` 不进入普通 `ReportOut`；两列为内部审计字段。

## 5. 迁移

新增 Alembic 迁移 `geo_monitoring_0067`（文件 `20261103_0070-geo_monitoring_0067_weekly_report_inputs.py`）：

- 新建 `geo_weekly_report_input`：
  - `(project_id, period_start, period_end, revision_no)` 唯一；
  - `(project_id, period_start, period_end, submission_key)` 唯一；
  - `period_start < period_end`、`revision_no >= 1`、`0 <= base_revision < revision_no`；
  - `payload` PostgreSQL JSONB / SQLite JSON；`confirmed_at`、`created_by`、`tenant_id` 服务端写入。
- `geo_report` 新增可空列：`report_weekly_operations_snapshot`、`report_weekly_operations_hash`。
- 旧报告两列保持 `NULL`，不回填；应用回滚到旧版本时新列被忽略。
- 部署回滚默认不 downgrade 数据库；如确需降级，先备份数据库与报告目录，并确认无新版本报告依赖扩展快照。

## 6. 运行、配置与可观测性

- 不新增调度；沿用现有周报批次与 `worker-report`。
- 受理时在短事务内冻结材料修订、hash、截止时点与基准范围；Worker 首次物化事实后按 `accepted → facts_ready → sections_ready` 整包更新，每次同步 hash。
- 外部 LLM/OSS 调用在数据库长事务之外；已上传 `oss_id` 的重试只确认，不重新渲染/调用 LLM。
- 模型超时、校验失败或证据缺失：仍交付确定性事实、已确认事项与降级提示；第 3 章沿用其原有失败契约。快照 hash 不一致属于数据完整性错误，报告失败且不上传。
- 新增配置：
  - `WEEKLY_OPERATIONS_CONFIRM_ENABLED`（默认 `false`）
  - `WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS`（逗号分隔 actor_id）
- 观测事件（只含 ID、计数与耗时）：
  - `weekly_operations_facts_ready`：报告 ID、输入修订 ID、指标行数、组数、材料覆盖、耗时；
  - `weekly_operations_sections_ready`：报告 ID、输入修订 ID、归纳状态、模型名、组数、降级次数、耗时；
  - 归纳失败在 `weekly_operations_narrative` 日志记录脱敏错误分类，不记录模型原文。

## 7. 验证与未验证项

### 已执行

| 命令 | 结果 |
| --- | --- |
| `backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_weekly_report_inputs.py` | 11 passed |
| `... test_weekly_operations_facts.py` | 10 passed |
| `... test_weekly_operations_narrative.py` | 7 passed |
| `... test_weekly_operations_report.py` | 11 passed |
| `... backend/tests/geo_monitoring/reports`（全目录） | 708 passed, 1 skipped |
| `... backend/tests/geo_monitoring/test_work_citation_projection_service.py backend/tests/test_migrations.py backend/tests/test_api_contract.py` | 145 passed |
| `backend\.venv\Scripts\alembic.exe -c backend/alembic.ini heads` | `geo_monitoring_0067 (head)` |
| `... upgrade geo_monitoring_0066:geo_monitoring_0067 --sql` | 成功生成输入表、唯一/检查约束与报告两列 |
| `git diff --check` | 通过（exit 0） |

### 未验证 / 上线条件

- **PostgreSQL 并发追加与行锁**：仅使用 SQLite 验证唯一约束；未连接已授权的 PostgreSQL 测试库，未执行双会话行锁并发验证。
- **真实平台 smoke 与真实 LLM/OSS**：本次未执行（需另行授权）。
- **确认者权限**：`WEEKLY_OPERATIONS_CONFIRM_ENABLED` 默认关闭；上线前必须由业务确认确认者名单并配置白名单。
- **总文档同步**：按 AGENTS.md，功能分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；由集成阶段依据本 change-note 同步。
- **全量离线 `upgrade head --sql`**：仓库既有迁移 `geo_monitoring_0058` 明确禁止 offline SQL（需 online 重算指纹）；本次改为对 `0066:0067` 单独生成离线 SQL 并成功。

### 代码质量

- `ruff check` 覆盖本次新增与修改的 Python 文件：通过。
- 工作树根目录不存在 `.codegraph/` 索引，按 AGENTS.md 跳过 CodeGraph 同步；未主动初始化索引。
