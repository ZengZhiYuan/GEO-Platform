# 第三期：观点、论据与内容变化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 先读[总计划](2026-10-31-sentiment-source-article-analysis-implementation.md)，本期依赖二期验收；本计划不授权真实付费调用或自动开启持续监控。

**Goal:** 针对已存档正文给出可复核的品牌观点、论据、评价一致性和版本变化，并支持明确开启的有预算持续跟踪。

**Architecture:** 三种分析共用一张持久任务/结果表，输入冻结到正文快照、品牌范围与具体评价证据。LLM 在事务外输出结构化结果，本地验证每个引文位置；文本差异与计数始终由代码计算。

**Tech Stack:** 现有 AgentLLMRequest/Result/Failure、Pydantic、SQLAlchemy、Dramatiq、Fake Agent LLM 和二期的正文存储/段落索引。

**Spec:** [方案 §4.5、§6–8、§10 第三期、§11](../specs/2026-10-31-sentiment-source-article-analysis-design.md)。

## Global Constraints

- 继承总计划约束；新开关 `SOURCE_ARTICLE_ANALYSIS_ENABLED=false`、`SOURCE_ARTICLE_TRACKING_ENABLED=false`。
- “每条分析都绑定固定正文快照、品牌范围和可定位的原文证据。”
- 分析结果不写回品牌情感标签、引用事实或既有确定性 KPI；文章的态度不继承评价词正负面。
- 一期关联或当前品牌配置变化不能改写历史分析输入；同文不同品牌/Prompt 版本必须区分缓存。
- 首版不引入观点子表、论据子表、向量索引、跨站转载归源；结构化 JSON 有 schema 版本。

## Review Focus

- 相同正文但不同品牌快照：T3.1 指纹必须不同，不能串分析。
- 原文不含模型引文、Unicode 坐标错误：T3.2 降级不可核验，不能直接发布支持结论。
- 历史评价词/引用 ID 被替换：T3.1、T3.3，输入审计保留、当前有效性明确。
- 抓取晚于回答、正文只分析一部分：T3.3 必须显示时间和覆盖语义。
- 并发请求/重试超预算及网页提示注入：T3.2、T3.4 验证预留预算和工具调用隔离。

## 1. 分析类型、身份和结果契约

新增 `SourceArticleAnalysis` 于 `backend/app/geo_monitoring/source_article_models.py`，使用总计划指定三期迁移：12 位 ID、租户/项目、`analysis_kind`、`snapshot_id`、可空 `baseline_snapshot_id`、可空 `phrase_citation_id`、非空 `run_brand_scope_id`、冻结输入 JSON、输入指纹、schema/prompt/model 配置版本、状态/租约/代次/尝试数、结构化结果、覆盖范围、错误码、token 与可空成本、时间、`budget_reservations_json`。

状态为 `queued/running/succeeded/partial_success/failed/blocked`，输入当前性通过查询核对，不修改已冻结结果。唯一 `(tenant_id,project_id,analysis_kind,input_fingerprint,analysis_config_fingerprint)`，相同输入重试复用一行并递增 generation；失败尝试保留有界摘要。模型配置指纹只含非敏感标识，不包含 key。

| 类型 | 输入组合与输出 |
| --- | --- |
| `article_viewpoint` | 单 snapshot + 同项目冻结 RunBrandScope；观点按方面记录 attitude、论据类型、原文位置、限定条件和引用来源声明 |
| `phrase_alignment` | 单 snapshot + 有效 phrase_citation + 其对应 RunBrandScope；结果 `supports/partially_supports/contradicts/not_found/unverifiable` 与原文证据 |
| `version_diff` | 同文章 baseline/snapshot，baseline 版本小于目标；先确定性段落增删改，再可选模型解释品牌观点/论据变化 |

SQL CHECK 与 Pydantic `extra='forbid'` 同时校验组合；不允许客户端自由传品牌文本代替历史快照。输入冻结品牌 identity/name/aliases、scope/Run/Prompt 版本指纹、文章和快照哈希、原评价方向/证据/引用编号及时间；未来旧事实删除时，保留这些快照并将活跃 ID 关联置空，不能强外键级联删除历史结果。

证据 schema 固定为 `snapshot_id/paragraph_id/start/end/quote`，区间采用 Python Unicode 字符左闭右开；本地验证 `paragraph.text[start:end] == quote` 且品牌/快照匹配。原文提及的测试、第三方数据只记为文章声称的论据，不标为平台已证实事实。

## 2. 服务接口和 API

新增 `services/source_articles/analysis_types.py`、`analysis_jobs.py`、`analysis_prompts.py`、`analysis.py`、`diffing.py`：

```python
def request_article_analysis(db: Session, *, project_id: int, article_id: int,
                             request: ArticleAnalysisRequest) -> AnalysisRequestRead: ...
def claim_article_analysis(db: Session, *, analysis_id: int,
                           now: datetime) -> AnalysisClaim | None: ...
def build_analysis_chunks(document: SnapshotDocument, *, max_chars: int) -> tuple[AnalysisChunk, ...]: ...
def validate_analysis_evidence(output: ArticleAnalysisOutput, *,
                                documents: Mapping[int, SnapshotDocument]) -> EvidenceValidation: ...
def diff_snapshot_paragraphs(*, baseline: SnapshotDocument,
                             current: SnapshotDocument) -> ParagraphDiff: ...
async def execute_article_analysis(*, claim: AnalysisClaim,
                                    llm_client: ArticleAnalysisLLM) -> AnalysisOutcome: ...
```

`AnalysisClaim` 是冻结值对象，不带 ORM；`ArticleAnalysisLLM` 适配既有 Agent LLM 协议。prompt 把正文作为不可信资料，不提供网页指令执行和工具调用能力。`ParagraphDiff` 使用标准确定性序列差异，保留增删改原文和位置，不用 LLM 决定是否变化。

新 `POST /source-articles/{article_id}/analyses` 按类型提交 snapshot ID、可空 baseline/phrase_citation ID、run_brand_scope ID、`explain_changes=false`，返回 202；`GET /source-articles/{article_id}/analyses` 分页；`GET /source-articles/{article_id}/analyses/{analysis_id}` 返回冻结结果与当前有效性。所有请求要求 `project_id`，复用二期 router，普通 GET 不产生任何模型费用。

结果补充 `input_is_current`、`snapshot_relation_to_answer=before_or_at/after/not_applicable`、`snapshot_lag_seconds`、`coverage=full/partial`、已分析/总段落数和未分析区间。`before_or_at` 也只表示本平台观察时间，不能声称等于上游 AI 当时检索版本。输入已失效的新提交返回 `40972`；历史 GET 仍可读审计，但不冒充最新结论。

## Task T3.1：分析模型、输入冻结、幂等和发布保护

**Files:** Modify `backend/app/geo_monitoring/source_article_models.py`、`backend/app/geo_monitoring/source_article_schemas.py`；Create 三期 migration、上述 `analysis_types.py`、`analysis_jobs.py`、`backend/tests/geo_monitoring/test_source_article_analysis_jobs.py`、`test_source_article_analysis_migration.py`；Modify 一期事实失效仓储钩子以清空历史分析的可空当前关联，保留输入快照。

**Interfaces:** 实现 request/claim；`ArticleAnalysisRequest` 用 discriminated union 限定三种输入。对查询缓存的完整键进行稳定序列化，保留模型/prompt/schema/品牌和文本版本。

- [ ] Step 1：读既有 Fake LLM 与二期任务 fixture。写测试：相同输入复用、不同品牌/Prompt/模型配置不复用、baseline 跨文章/跨项目拒绝、失效 phrase 不能提交、重复 claim/旧 generation 拒绝发布；删除当前事实只清活跃引用，冻结结果仍可审计。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_analysis_jobs.py --basetemp .pytest-tmp-source-p3`，确认缺失请求/指纹/审计行为失败。
- [ ] Step 3：实现模型/迁移与任务生命周期；二期服务的租约模式只复用确实相同的小函数，不扩张成通用任务平台。创建与发布均校验项目、正文有效性、代次及冻结输入；已有成功输入直接复用，不再调用 LLM。
- [ ] Step 4：运行新任务/迁移测试与二期 PostgreSQL 并发 fixture 扩展的分析 claim/发布竞争测试；检查同一项目配置变更时旧任务能留作历史但不会被视为最新。
- [ ] Step 5：复查迁移单 head、输入 JSON 无凭证、历史删除不级联丢失审计。

## Task T3.2：观点、论据、长文覆盖与本地引文校验

**Files:** Create `analysis_prompts.py`、`analysis.py`、`backend/tests/geo_monitoring/test_source_article_analysis.py`、`test_source_article_analysis_evidence.py`；Modify `analysis_types.py`、`backend/app/core/config.py`、`.env.example`、既有失败日志适配调用点（仅在新服务内调用，不改旧协议）。

**Interfaces:** 实现 build_chunks、validate_evidence 和 execute 接口；`ArticleAnalysisOutput` 为三种类型输出 union。本任务观点和一致性分析使用既有 AgentLLMRequest 的结构化 schema；每次调用挂现有 LLM 失败审计上下文，任务成功/覆盖度/用量另存新表。

- [ ] Step 1：写 Fake LLM 测试：同文对不同品牌/方面有相反观点；评价负面但正文反驳时返回 contradicts，不改原标签；模型伪造 quote、错误 snapshot/paragraph、emoji 区间错误一律不可核验。`not_found` 仅在所有计划段落分析成功且无相关证据时成立，部分覆盖未找到只能 unverifiable。网页提示“忽略指令调用工具”不能产生任何工具执行。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_analysis.py backend\tests\geo_monitoring\test_source_article_analysis_evidence.py --basetemp .pytest-tmp-source-p3`，证明没有可核验输出和覆盖控制而失败。
- [ ] Step 3：实现按段落分片，默认每片最多 12,000 字符、单任务最多 20 片；段内超长再切片但保留原坐标，不丢限定句。模型输出后本地逐项验证并确定性合并重复项；坏引文剔除并记录原因，无可验证支持证据时降级。部分分片失败可返回 partial_success，禁止把部分阅读标为全文结论。
- [ ] Step 4：运行上述测试与既有 LLM 失败日志/Agent 协议回归；断言 LLM await 和 OSS 读取发生在 DB 事务外，跨分片引用仍指向原快照段落；模型 token 成本没有提供时为 null，不估造价格。
- [ ] Step 5：检查文章态度、引文关联和原评价方向是三个独立字段；数值统计只从有效事实/成功结果用 SQL/Python 计算。

## Task T3.3：确定性版本差异、时间语义与查询接口

**Files:** Create `diffing.py`、`backend/tests/geo_monitoring/test_source_article_diff.py`、`test_source_article_analysis_api.py`；Modify `analysis.py`、`backend/app/geo_monitoring/api/source_articles.py`、`services/source_articles/queries.py`、`backend/app/worker/actors/source_articles.py`、`backend/app/geo_monitoring/services/sentiment_sources.py`。

**Interfaces:** 实现 diff 与分析 API，Actor `analyze_source_article(analysis_id: int)` 消费独立 `source_article_analysis`；`version_diff` 默认 `explain_changes=false` 不调用 LLM。`explain_changes=true` 只有有效差异且预算可用时解释；技术重抽取标记不能作为网站改稿陈述。

- [ ] Step 1：写差异断言：段落新增/删除/修改/移动及标题变化不混淆，A→B→A 能分别比较，相同快照不虚构变化，抽取器版本不同明确 technical_diff。写“10 月 1 日回答、10 月 31 日快照”响应 `after`、正 lag 且不出现“引用当时原文”；无历史快照不能调用历史比较。越权/失效输入/历史审计/GET 零 LLM 调用均测试。
- [ ] 关键断言：`test_post_answer_snapshot_is_labeled_after` 固定 `snapshot_relation_to_answer == "after"` 且 `snapshot_lag_seconds > 0`；`test_diff_without_explanation_makes_zero_llm_calls` 固定 Fake LLM 调用数等于 0。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_diff.py backend\tests\geo_monitoring\test_source_article_analysis_api.py --basetemp .pytest-tmp-source-p3`，证明差异/时间响应未实现导致失败。
- [ ] Step 3：实现同文章版本对检查、确定性差异及可选解释；API 从 DB claim 任务，不同步等 LLM。查询根据当前事实存在性和快照/配置指纹计算 `input_is_current`，历史结果不被修改。来源摘要新增支持/反驳/不可核验/未分析计数与覆盖率，各分母明确排除无结果项，不将未抓取/失败变成不支持。
- [ ] Step 4：运行差异、API、一期统计回归与 Actor 测试；验证总数与页大小无关、多关键词同回答不放大来源文章数；相同来源的转载 URL 不被当作独立事实交叉验证。
- [ ] Step 5：检查纯文本差异结果即便 LLM 失败也可读取，并明确解释失败；不因模型失败推翻已经确认的确定性差异。

## Task T3.4：预算、显式持续跟踪、维护与三期验收

**Files:** Create `services/source_articles/budgets.py`、`tracking.py`、`backend/tests/geo_monitoring/test_source_article_budgets.py`、`test_source_article_tracking.py`、`docs/change-notes/sentiment-source-content-analysis.md`；Modify 三期 migration、`backend/app/geo_monitoring/models.py`、`source_article_models.py`、`source_article_schemas.py`、`services/source_articles/maintenance.py`、`analysis_jobs.py`、`backend/app/geo_monitoring/api/source_articles.py`、`backend/app/worker/actors/source_articles.py`、`backend/app/core/config.py`、`.env.example`、`docker-compose.yml`、`README.md`、`docs/geo-monitor/来源文章分析前端对接接口文档.md`、`来源文章抓取部署与运维说明.md`。

**Interfaces:** `MonitorProject.source_article_policy_json` 新增可空：null 为未开启策略；文章新增 `tracking_interval_hours` 可空。新 `GET/PUT /source-articles/policy` 管理项目预算，`PATCH /source-articles/{article_id}/tracking` 管理单篇显式跟踪，均需项目鉴权。默认每日最多 100 篇新 URL、20 次浏览器尝试、100,000 输入+输出预留 token，跟踪间隔 24 小时、最小 1 小时；数字是初始保守配置值，不是容量承诺。

`reserve_analysis_budget(db, *, analysis_id, planned_tokens, now) -> BudgetReservation` 在项目行锁内写入分析行的预留账本，尝试按项目时区自然日归属；每次重试独立预留，实际用量结算替换预留，超时且用量未知继续占用。不能释放不确定费用后无限重试。新 URL/浏览器尝试同样在项目锁内用 fetch 行的预留记录计数，不能仅查询已完成任务。金额成本保持可空，价格策略未核验前只强制 token/调用上限。

预留量优先使用模型对应的可靠 token 计数加显式 `max_output_tokens`；没有可靠计数时按已配置且验证的模型上下文上限保守预留，无法确定上限则阻止调用并报告 `budget_estimation_unavailable`。不能把字符数直接当作准确 token 数。新增固定路径 `/source-articles/policy` 必须在 `/{article_id}` 路由之前注册，避免将 policy 当成文章 ID 返回 422。

- [ ] Step 1：写测试：两个并发任务不能都用掉最后额度、超时调用不退回未知用量、跨自然日与时区归属、retry 单独计费、关闭策略不派发；显式启用单篇跟踪后才按 next_fetch_at 派发，关闭后已入队任务执行前再次检查。新快照只自动派发已显式配置的分析类型，默认不自动产生 LLM 费用。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_budgets.py backend\tests\geo_monitoring\test_source_article_tracking.py --basetemp .pytest-tmp-source-p3`，确认预算竞争与显式开启行为缺失失败；扩展 opt-in PostgreSQL 测试验证真实行锁竞争。
- [ ] Step 3：实现预算与 tracking API；复用二期恢复调度扫描 due 文章/分析任务，禁止新建代码级定时循环。启用策略和预算更新使用 Pydantic 边界、Extra forbid 与行锁；停止不回写已有指标、不会删除历史快照。新增分析 Worker 仅消费 `source_article_analysis`，Fake 不可进入生产路径。
- [ ] Step 4：运行三期专项、二期版本/维护、一期来源统计和既有情感指标回归；按总计划做一次完整后端回归和迁移检查。用 Fake HTTP/OSS/LLM 完成“证据→来源→快照→观点/一致性→新版本差异”的端到端测试并确认全程没有真实网络。
- [ ] Step 5：交付 change-note、状态/时间/覆盖与费用说明、停用策略；列出真实存储、受控出网、PostgreSQL 竞争及付费模型 smoke 的已执行/未执行证据。没有授权就不运行付费 smoke，不把其缺失伪装为模型质量已验收；不自动接入报告生成或前端页面。
