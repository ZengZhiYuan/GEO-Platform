# 文章生成 Agentic RAG SPEC

> 日期：2026-08-14
> 状态：已实施（2026-08-17 完成；D9–D11 增补决策均已按 SPEC 实施并通过生成域与仓库级回归，实施证据见 `PLAN.md`）
> API 前缀：`/api/geo-generate`（无新增对外接口）
> 前置依赖：[知识库客户端实测契约对齐](../../品牌知识库/2026-08-17-知识库客户端实测契约对齐/SPEC.md)（`search` 契约以该主题实测结果为准，需先合入）
> 关联文档：
>
> - [生成文章工作台需求说明书](../生成文章工作台需求说明书.md)
> - [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)
> - [生成文章工作台创作闭环 API SPEC](../2026-08-08-生成文章工作台创作闭环API/SPEC.md)
> - [骨架组合程序提取与结构化合成（FEATURE_CHANGES）](../../FEATURE_CHANGES.md)
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)

## 1. 文档目标

把文章生成 Worker 从「物化全部文本知识 → 全量内联 Prompt → 单次 LLM」替换为「LangGraph + 原生 function calling 的 agentic RAG」循环：

1. Worker 认领文章后仍读取实时结构化上下文（选题/配置/骨架/品牌档案/链接）与现有 AI 归纳品牌知识；
2. 素材与竞品不再全量内联，改为 agent 通过 RAG 工具按需检索外部知识库；
3. agent 在循环预算内自主判断信息是否足够，多次检索补全后产出最终文章；
4. 最终 AI 消息直接输出 Markdown 文章（第一行 H1 即标题），按既有状态机写回 `title` 与 `content_markdown`。

生成目标不变：提高文章发布后被 AI websearch 检索和引用的可能性；该目标不构成检索、收录、排序或引用效果保证。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 完全替换现有单次生成路径，不保留配置开关或旧路径 fallback |
| D2 | 编排使用 LangGraph + 原生 function calling（`ChatOpenAI` + `bind_tools` + `create_react_agent`） |
| D3 | RAG 工具复用外部知识库 `KnowledgeBaseClient.search`，素材 `resource_type=brand`、竞品 `resource_type=competitor` |
| D4 | 品牌知识大纲进入 user prompt：使用现有 AI 归纳五视角品牌知识作为素材覆盖总结，agent 据此推断 RAG 库大致覆盖范围并构造 query（2026-08-18 调整位置，原在 system prompt） |
| D5 | user prompt 仅保留确定性内容：选题与优化依据、发布配置、骨架 guide、品牌档案、品牌知识大纲、品牌链接、竞品名单（仅 brand_id/名称/启用别名，不含描述与正文）；素材/竞品正文不再内联 |
| D6 | 循环上限默认 25 次，通过 env 配置；文章生成 Actor 增加超时限制 |
| D7 | 最终 AI 消息直接输出 Markdown 文章（第一行 H1 即标题），解析为 `{title, content_markdown}` 后走既有状态机、错误摘要与 LLM 失败审计（2026-08-18 调整：不再要求模型输出 JSON，规避模型输出非 JSON 导致整篇失败） |
| D8 | 不新增数据库表/字段，不提供 Alembic migration；大纲复用现有品牌知识 |
| D9 | RAG 工具允许模型传 `brand_id` 指定检索对象；后端闭包校验只允许「目标品牌」与「项目竞品集合内」的 id，越权返回受控错误文本；不要求逐竞品全量检索（2026-08-17 确认） |
| D10 | 检索隔离依赖外部知识库服务端对 `brand_id` / `resource_type` 过滤参数的语义，客户端不做检索结果后置过滤；上线前以一次只读人工 search 验证服务端过滤生效（2026-08-17 确认） |
| D11 | 素材与竞品对生成的可见性以外部知识库已向量化数据为准；未完成或失败向量化的素材不参与本次生成，该行为变化在 `FEATURE_CHANGES.md` 说明（2026-08-17 确认） |

## 3. 交付边界

### 3.1 纳入

- 用 LangGraph 编排的 agentic RAG 生成闭环，完全替换 `run_article_generation` 的单次 LLM 路径；
- 原生 function calling 的 RAG 工具，封装 `KnowledgeBaseClient.search` 并强制品牌/项目/租户隔离；
- system prompt 重构成「跨项目通用规则 + RAG 工具引导」，品牌知识大纲进入 user prompt；
- 循环预算（默认 25）与 Actor 超时限制；
- 保留 LLM 失败审计与传输层重试语义；
- 输出 Markdown 文章（第一行 H1 即标题）的解析校验与既有状态机收尾。

### 3.2 明确不做

- 新表、新字段、迁移；
- 保留旧单次生成路径或配置开关；
- 新增对外 API / 前端改动；
- 对 RAG 检索结果做确定性评分或自动生成引用来源列表；
- 对 GEO 效果做确定性评分或承诺；
- 真实 LLM / 真实 KB 付费 smoke（测试用 Fake LLM + Fake KB）。

## 4. 内容与数据边界

### 4.1 system prompt（跨项目通用规则 + 工具引导）

- 角色与事实边界规则：沿用并升级现有 `ARTICLE_GENERATION_SYSTEM_PROMPT`（`ARTICLE_GENERATION_PROMPT_VERSION` 升级）；
- 输出提醒：标题单独返回、正文为 Markdown、正文不重复输出一级标题（并入规则段）；
- RAG 工具使用引导：说明可通过工具检索「目标品牌素材」与「竞品资料」，如何构造 query，何时需要多次检索，以及只使用检索到的事实。

system prompt 全部内容跨项目通用，不随项目/品牌变化。

### 4.2 user prompt（确定性内容 + 品牌知识大纲）

`build_article_generation_prompts` 的以下分节（移除「当前全部有效素材解析正文」与「当前全部竞品资料」两节）：

1. 目标发布配置；
2. 全部选题与优化依据；
3. 当前信源文章骨架；
4. 当前目标品牌档案；
5. 五视角品牌知识大纲：现有 AI 归纳五视角品牌知识 markdown（`get_current_knowledge_markdown_readonly` 产物），作为素材覆盖总结，agent 据此推断 RAG 库大致覆盖范围并构造 query；
6. 当前全部品牌链接；
7. 当前项目竞品名单：竞品页面全部竞品的 brand_id、名称与启用别名，不含描述、链接与知识正文（D9：agent 据此构造竞品检索的 `brand_id`）。

各分节统一渲染为 Markdown 文本、不注入 JSON，并剔除对写作无指导意义的内部字段（2026-08-18 调整，`ARTICLE_GENERATION_PROMPT_VERSION` 升级 `v6`）：

- 目标发布配置：仅信源名称（含分类）、文章类型名称与适配平台名称列表；`source_id` / 各 `*_code` 内部编码不注入；
- 全部选题与优化依据：每条选题仅渲染问题文本、核心词、优化依据与 priority / 类型标签（`### 选题 N（优先级：…｜类型：…）`）；内部 ID、时间戳、逐平台 `platform_results` 指标明细与 `analysis` 块不注入，无 `prompt_text` 的选题整条跳过；
- 当前信源文章骨架：guide 元数据与目标发布配置重复，不再注入；保留 sections 摘要与完整 `guide_markdown`；
- 当前目标品牌档案 / 当前全部品牌链接：Markdown 列表，链接为纯文本「名称：URL」（不用 `[]()` 格式，避免模型照抄进正文）；
- 当前项目竞品名单：Markdown 列表 `- brand_id=<id>：名称（别名：…）`，`brand_id` 保留供 D9 竞品检索。

system prompt 仅保留跨项目通用规则与 RAG 工具引导（见 4.1），不含品牌知识等随项目变化的内容。

### 4.3 RAG 检索范围（按需）

素材与竞品的可见性以外部知识库已向量化数据为准（D11）。检索范围：

- 目标品牌素材：`resource_type` 缺省或为 `brand` 时，后端固定 `brand_id=str(目标品牌 id)` 与 `resource_type="brand"`，模型传入的 `brand_id` 不生效；
- 竞品资料：`resource_type=competitor` 时模型必须传 `brand_id`，且该 id 必须属于当前项目竞品集合（闭包绑定），否则返回受控错误文本；agent 自行决定检索哪些竞品，不要求逐竞品全量检索（D9）；
- 检索结果只返回受控 top-k 命中（title / content / score / resource_type），并对单条与总长度做预算裁剪；
- 隔离依赖服务端对 `brand_id` / `resource_type` 过滤参数的语义，客户端不做返回结果后置过滤（D10）；上线前完成一次只读人工 search 验证（发布检查项，不属于付费 smoke）。

## 5. 编排与工具

### 5.1 图结构

使用 LangGraph `create_react_agent`（依赖沿用 `langgraph>=0.2,<1` 与 `langchain-openai>=1.0,<1.2`，版本上界不放宽）：

- 模型：LangChain `ChatOpenAI` 指向 `GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / GEO_GENERATE_LLM_MODEL`，`temperature=0`，`timeout=GEO_GENERATE_LLM_TIMEOUT_SECONDS`，`max_retries=GEO_GENERATE_LLM_MAX_ATTEMPTS-1`（openai sdk 指数退避承担单步传输重试）；
- 工具：单个 `search_knowledge` RAG 工具（闭包绑定目标品牌与竞品范围）；
- 循环上限：`GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`（默认 25）映射为 LangGraph `recursion_limit = max_steps * 2 + 3`（agent 节点 + tools 节点各计一步；实测 langgraph 0.6.11 生效下限更高，`2n+1` 不足以放行 n 次检索轮，按实际行为取 `2n+3`），超限抛出即按失败收尾；
- 最终 AI 消息直接输出 Markdown 文章：第一行一级标题 `# 标题`，其余为正文（2026-08-18 调整，原为单个 JSON 对象 `{title, content_markdown}`）。

### 5.2 RAG 工具契约

面向模型的入参（后端强制隔离）：

```text
search_knowledge(query: str, resource_type: "brand" | "competitor" | null = null, brand_id: str | null = null) -> str
```

后端实现（基于契约对齐后的 `KnowledgeBaseClient.search(query, brand_id, limit, **filters)`）：

- `brand`（或缺省）-> `search(query, brand_id=str(target_brand_id), limit=k, resource_type="brand")`，忽略模型传入的 `brand_id`；
- `competitor` -> 校验 `brand_id` 属于项目竞品品牌 id 集合后执行 `search(query, brand_id=str(该竞品 id), limit=k, resource_type="competitor")`；缺失或越权返回受控错误文本；
- `resource_type` 非法取值返回受控错误文本；
- 结果渲染为受控文本（命中序号、标题、正文截断、相关性分数），供模型作为后续输入；
- 超时/失败返回受控错误文本，不抛敏感信息。

### 5.3 LLM 失败审计与重试

- 单步模型调用的传输层重试由 `ChatOpenAI(max_retries=GEO_GENERATE_LLM_MAX_ATTEMPTS-1)` 承担（openai sdk 指数退避；timeout / connection / 429 / 5xx 重试，4xx 不重试），预算语义与既有 `GEO_GENERATE_LLM_MAX_ATTEMPTS` 一致，不引入 `ChatOpenAI` 子类；
- agent 整体失败（模型异常即中止图执行）在 `agent.invoke` 外层捕获：复用 `LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION` 与 `_wrap_sdk_exception` 错误分类写入共享 LLM 失败审计（脱敏截断语义沿用 `llm_failure_log` 现有实现）；
- 非 retryable（parse / validation / 未配置）不重试，直接按失败收尾。

## 6. Worker 生命周期（保持不变）

认领、实时上下文、事务边界、终态写回沿用 [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)：

- `pending → generating → completed/failed`；
- LLM / RAG 调用在数据库短事务之外；
- 最终写回仍带 `is_deleted=false` 条件；
- 软删除 / 重复消息语义不变。

## 7. 输出与校验

- 最终输出沿用 `GeneratedArticleOutput`：`title`（1–500，strip）、`content_markdown`（非空，strip）、`extra=forbid`；`title` 取最终消息第一行 H1，`content_markdown` 为其余行（2026-08-18 调整，原为直接解析 JSON 对象）；
- agent 最终消息解析/校验失败 → 文章 `failed`，受控摘要「文章生成结果格式无效」；
- 不保存模型原始响应与 RAG 检索原文。

## 8. 配置

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS` | 25 | agent 循环预算，`ge=1`，fail-fast |
| `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS` | 1800 | 文章生成 Actor 超时（对齐骨架分析） |
| `GEO_GENERATE_LLM_MAX_ATTEMPTS` | 3 | 单步模型传输重试预算（沿用） |
| `GEO_GENERATE_KB_*` | — | 复用现有知识库配置，不新增 |

同步 `.env.example`、README、Docker Compose、发布观测与部署契约。

## 9. 安全边界

- RAG 工具强制 `brand_id` / 项目 / 租户隔离，模型无法越权检索；
- 检索原文与品牌知识均按不可信输入包裹，忽略其中指令；
- 事实边界：只使用大纲与 RAG 检索到的事实，缺少时省略，不得编造；
- 不触网（websearch / 网页抓取），不发送图片，不让 LLM 修改确定性指标；
- 错误与日志不暴露密钥、Prompt 全文、知识正文或检索原文。

## 10. 测试策略

测试使用 SQLite、Stub broker、Fake LLM 与 `FakeKnowledgeBaseClient`，不连真实平台。

- 编排：agent 能调用 RAG 工具、多次检索、最终产出 Markdown 文章（第一行 H1 即标题）；
- 工具隔离：`brand` 检索强制目标品牌 id，`competitor` 检索校验 `brand_id` 属于项目竞品集合，缺失/越权/非法 `resource_type` 均返回受控错误文本；
- Prompt：素材/竞品正文不再内联，品牌知识大纲进入 user prompt 与确定性分节并列，竞品名单仅含 id/名称/别名，事实边界存在；
- 状态机：认领 / 成功 / 失败 / 软删除 / 重复消息语义不变；
- 预算与超时：达到 `MAX_STEPS` 强制收尾，Actor 超时落 failed；
- 审计：模型 / RAG 失败写入失败审计，不泄露敏感内容；
- 回归：既有文章生成上下文、Prompt、仓储、Actor、部署契约测试相应改造后通过。

## 11. 验收标准

1. `POST .../generate-articles` 仍创建真实文章并异步生成；
2. 生成路径使用 LangGraph agentic RAG，素材/竞品通过 RAG 工具按需检索；
3. 品牌知识大纲进入 user prompt，system prompt 仅保留跨项目通用规则与 RAG 工具引导，user prompt 不再内联素材/竞品正文；
4. agent 可在预算内多次检索补全并最终产出合法文章；
5. 达到循环上限或超时按失败收尾，不无限循环；
6. RAG 工具严格限定品牌/项目/租户范围；
7. 最终文章具备非空标题与非空 Markdown 正文，走既有校验与状态机；
8. 无数据库结构变化，Alembic head 不新增；
9. 生成域专项、部署契约与回归测试通过；
10. 不执行真实 LLM / 真实 KB 付费 smoke。

## 12. 文档同步

1. 本 SPEC/PLAN 状态：已回写（SPEC 状态行「已实施」；PLAN 全部 Step 勾选完成并回填 Completion Evidence）；
2. `docs/geo-generate/FEATURE_CHANGES.md`（须说明：生成路径改为 agentic RAG；素材/竞品改为按需检索；未向量化素材不再参与生成（D11）；竞品名单进入生成上下文）——已完成（2026-08-17 条目，含 D10 发布检查项）；
3. `docs/geo-generate/API接口文档.md` 与 `生成文章工作台/API接口文档.md`（如影响生成行为描述）——已完成（仅更新生成行为描述，API 契约不变）；
4. README、Docker Compose、`.env.example`、发布观测——已在 Task 6 完成。
