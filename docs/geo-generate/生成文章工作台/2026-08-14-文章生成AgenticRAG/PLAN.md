# 文章生成 Agentic RAG Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 把 `run_article_generation` 的「物化全部素材/竞品正文 -> 全量内联 Prompt -> 单次 LLM」替换为 LangGraph + 原生 function calling 的 agentic RAG 循环：素材/竞品改为 agent 通过 `search_knowledge` 工具按需检索外部知识库，最终仍产出 `{title, content_markdown}` 并走既有状态机收尾。

**Architecture:** Worker 认领文章后在短会话物化实时确定性上下文（选题/配置/骨架/品牌档案/链接/竞品名单/五视角知识大纲），事务外执行 `create_react_agent`（单工具 RAG 检索、闭包强制品牌/竞品范围、`recursion_limit` 步数预算）；单步传输重试由 `ChatOpenAI.max_retries` 承担，agent 整体失败在外层写共享 LLM 失败审计并按既有 `completed/failed` 状态机收尾。不新增表、字段或迁移，不新增对外 API，完全替换旧单次路径（无开关、无 fallback）。

**Tech Stack:** Python 3.11、LangGraph `>=0.2,<1`、`langchain-openai>=1.0,<1.2`（版本上界不放宽）、SQLAlchemy 2.0、Dramatiq、`KnowledgeBaseClient`（契约对齐后形态）、pytest、SQLite、Stub broker。

**前置依赖:** [知识库客户端实测契约对齐](../../品牌知识库/2026-08-17-知识库客户端实测契约对齐/SPEC.md) 已完成并合入（`search(query, brand_id, limit, **filters)` 无 `tenant_id`）。本计划 Task 2 起依赖该契约；若未合入，先完成该主题。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)（含 D1–D11，D9/D10/D11 为 2026-08-17 评审增补）；冲突时以用户当次确认和 SPEC 为准。
- 完全替换旧单次生成路径（D1）：删除 `_generate_with_one_retry` 路径与素材/竞品正文内联，不保留配置开关或 fallback。
- 不新增数据库表、字段、索引或 Alembic migration（D8）；不新增对外 API 与前端改动。
- 不引入 `ChatOpenAI` 子类（SPEC 5.3）：单步传输重试用 `ChatOpenAI(max_retries=GEO_GENERATE_LLM_MAX_ATTEMPTS-1)`；不使用 `response_format` 结构化输出路径（最终消息自行解析，SPEC 5.1）。
- 工具隔离只做闭包参数校验（D9）：`brand` 强制目标品牌 id，`competitor` 校验 `brand_id` 属于项目竞品集合；不做检索结果后置过滤（D10），隔离语义依赖服务端 `brand_id`/`resource_type` 过滤参数。
- 素材/竞品可见性以外部知识库已向量化数据为准（D11）：不再读取本地素材表正文作为生成输入。
- 循环预算：`GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`（默认 25）映射 `recursion_limit = max_steps * 2 + 3`（2026-08-17 修正：实测 langgraph 0.6.11 生效下限更高，`2n+1` 不足以放行 n 次检索轮，按实际行为取 `2n+3`）；Actor 超时 `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS`（默认 1800）是兜底，两者职责不混用。
- LLM 与 RAG 调用必须在数据库短事务之外；状态写回沿用短事务与 `is_deleted=false` 条件（SPEC §6 全部不变）。
- 不保存模型原始响应与 RAG 检索原文；日志与错误不暴露密钥、Prompt 全文、知识正文或检索原文。
- 不触网（websearch/抓取）、不发送图片、不让 LLM 修改确定性指标。
- 测试使用 SQLite、Stub broker、脚本式 Fake tool-calling chat model 与 `FakeKnowledgeBaseClient`，不连接真实 LLM / 真实 KB（D 区间 3.2）；不执行付费 smoke。
- 后端命令必须使用 `backend/.venv/bin/python`；单次 pytest 超时 60 秒（`--timeout=60`）。
- 在当前分支工作，不创建、切换、合并、提交、推送分支或创建 PR，除非用户明确授权；保护工作树中用户与其他 Agent 的未提交改动，每个任务开始与结束检查 `git status --short`。
- 仓库存在 `.codegraph/`：定位代码先用 CodeGraph；源码验收通过后执行 `codegraph status` -> `codegraph sync` -> `codegraph status`。

---

## File Structure

### 新建文件

| 文件 | 单一职责 |
| --- | --- |
| `backend/app/geo_generate/services/article_generation/agent.py` | `create_react_agent` 编排、`build_article_chat_model` 模型工厂、最终消息解析与步数预算 |
| `backend/app/geo_generate/services/article_generation/knowledge_tool.py` | `search_knowledge` 工具：闭包范围校验、KB 调用、受控渲染与预算裁剪 |
| `backend/tests/geo_generate/test_article_generation_agent.py` | 工具隔离/渲染、Fake tool-calling model 编排、步数预算与最终解析测试 |

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/core/config.py` | 新增 `GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`、`GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS`，并按既有数值字段 validator 清单登记 |
| `backend/app/geo_generate/services/article_generation/prompt.py` | system prompt 动态化（规则 + 五视角大纲 + RAG 引导）、`ARTICLE_GENERATION_PROMPT_VERSION` 升 v3、user prompt 移除素材/竞品正文与知识节、新增竞品名单节 |
| `backend/app/geo_generate/services/article_generation/context.py` | 移除素材正文物化；竞品收缩为名单元数据（brand_id/名称/启用别名）；knowledge_markdown 保留 |
| `backend/app/geo_generate/services/article_generation/service.py` | 删除 `_generate_with_one_retry`，接入 agent 路径；默认模型/KB 工厂；外层失败审计与错误映射（含步数超限分支） |
| `backend/app/worker/actors/article_generation.py` | Actor 增加 `time_limit`（秒配置转毫秒，对齐骨架 Actor 模式） |
| `backend/tests/geo_generate/test_article_generation_prompt.py` | 既有「全量素材内联」断言反转为「不再内联」；补大纲/竞品名单/工具引导断言 |
| `backend/tests/geo_generate/test_article_generation_context.py` | 素材正文/竞品正文物化断言删除；补竞品名单元数据断言 |
| `backend/tests/geo_generate/test_article_generation_pipeline.py` | 注入协议从 Fake `GenerateLlm` 改为 Fake chat model + Fake KB；补 agent 失败矩阵（模型异常/解析失败/步数超限/软删除竞态） |
| `backend/tests/geo_generate/test_article_generation_logging.py` | 失败审计断言对齐 agent 外层写入 |
| `backend/tests/geo_generate/test_article_generation_actor.py` | 锁定 `time_limit` 换算与 Actor 选项 |
| `backend/tests/test_config.py` | 新配置默认值、非法值与清单登记断言 |
| `.env.example` / `README.md` / `docker-compose.yml` | 新配置说明、默认值与 Worker 环境透传（按 GEO_GENERATE_SKELETON_* 既有列法） |
| `backend/scripts/release_observability.py`（如涉及） | 若该脚本枚举 GEO_GENERATE 配置/队列则同步，否则不动 |
| `backend/tests/test_deployment_contract.py`（如涉及） | compose 配置若列入契约则同步断言 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录（含 D11 可见性变化与竞品名单） |
| `docs/geo-generate/API接口文档.md`、`docs/geo-generate/生成文章工作台/API接口文档.md` | 仅当生成行为描述受影响时局部更新 |
| `docs/geo-generate/生成文章工作台/2026-08-14-文章生成AgenticRAG/SPEC.md` | 实施完成后状态回写 |

---

### Task 1: 配置与 ChatOpenAI 模型工厂

**Files:**

- Modify: `backend/app/core/config.py`
- Create: `backend/app/geo_generate/services/article_generation/agent.py`（本任务仅 `build_article_chat_model`）
- Modify: `backend/tests/test_config.py`、`.env.example`

**Interfaces:**

- Produces:
  - `Settings.GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS: int = Field(default=25, ge=1)`
  - `Settings.GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS: int = Field(default=1800, gt=0)`
  - `build_article_chat_model(settings: Settings | None = None) -> ChatOpenAI`（model=`GEO_GENERATE_LLM_MODEL`、base_url=`GEO_GENERATE_LLM_BASE_URL`、api_key、timeout=`GEO_GENERATE_LLM_TIMEOUT_SECONDS`、`temperature=0`、`max_retries=max(0, GEO_GENERATE_LLM_MAX_ATTEMPTS-1)`）

- [x] **Step 1: 写失败测试**

`test_config.py` 新增：两项配置默认值（25 / 1800）、`ge=1` / `gt=0` 边界拒绝、数值 validator 清单登记（对照既有 `GEO_GENERATE_SKELETON_AGENT_MAX_STEPS` 测试写法）。agent 工厂测试（可先落在 `test_article_generation_agent.py`）：`max_retries` 等于 `MAX_ATTEMPTS-1`、`temperature=0`、base_url 去尾斜杠、未配置 model 时行为（空模型名照传，由 prod fail-fast 与调用失败兜底，与 `build_skeleton_chat_model` 一致）。

- [x] **Step 2: 最小实现**

照抄 `build_skeleton_chat_model`（`backend/app/geo_generate/agents/skeleton_agent.py:57`）模式实现工厂；配置字段加入 config.py 数值字段 validator 清单与既有 GEO_GENERATE 配置段；`.env.example` 增加两行（含默认值与说明）。不新增 prod fail-fast（两项均有默认值）。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/test_config.py -q --timeout=60`

---

### Task 2: `search_knowledge` RAG 工具

**Files:**

- Create: `backend/app/geo_generate/services/article_generation/knowledge_tool.py`
- Create: `backend/tests/geo_generate/test_article_generation_agent.py`（本任务先写工具部分）

**Interfaces:**

- Consumes: `KnowledgeBaseClient.search(*, query, brand_id=None, limit=20, **filters)`（契约对齐后形态）、`FakeKnowledgeBaseClient`（`search_calls` 记录）。
- Produces:
  - `make_search_knowledge_tool(kb_client: KnowledgeBaseClient, *, target_brand_id: int, competitor_brand_ids: tuple[str, ...]) -> BaseTool`
  - 模块常量：`KB_SEARCH_LIMIT = 5`、`KB_HIT_CONTENT_MAX_CHARS = 2000`、`KB_RESULT_TOTAL_MAX_CHARS = 8000`（不加配置，SPEC §8 只批两项）

- [x] **Step 1: 写失败测试（工具契约矩阵）**

用 `FakeKnowledgeBaseClient` 断言：

1. `resource_type` 缺省或 `"brand"`：`search_calls` 记录 `brand_id=str(target_brand_id)`、`filters={"resource_type": "brand"}`、`limit=5`；模型传入的 `brand_id` 被忽略（不改变 brand_id）。
2. `resource_type="competitor"` 且 `brand_id` 属于集合：按该竞品 id 检索 `resource_type="competitor"`。
3. `competitor` 缺 `brand_id`、`brand_id` 越权（不在集合）、`resource_type` 非法取值、`query` 空白：均返回**受控错误文本**（不含异常栈/上游信息），且未发起 `search` 调用。
4. `KnowledgeBaseError`：返回受控错误文本（提示模型稍后重试或基于已有信息继续），不抛出。
5. 渲染裁剪：单条 `content` 截断到 `KB_HIT_CONTENT_MAX_CHARS`、总长度截断到 `KB_RESULT_TOTAL_MAX_CHARS`、输出含命中序号/title/score/resource_type；无命中返回「未检索到相关内容」。
6. 输出不含 API Key、base_url 或完整检索原文之外的内网信息。

- [x] **Step 2: 最小实现**

`langchain_core.tools.tool` 装饰器定义闭包函数（签名 `query: str, resource_type: str | None = None, brand_id: str | None = None`）；docstring 面向模型说明两类检索与 `brand_id` 用法（配合 user prompt 竞品名单，D9）；校验顺序：query 非空 -> resource_type 归一 -> competitor 范围校验 -> `kb_client.search` -> 渲染裁剪。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_generation_agent.py -q --timeout=60`

---

### Task 3: Prompt 重构（system 动态化 + user 瘦身 + 竞品名单）

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation/prompt.py`
- Modify: `backend/tests/geo_generate/test_article_generation_prompt.py`

**Interfaces:**

- Produces:
  - `ARTICLE_GENERATION_PROMPT_VERSION = "article_generation_v3"`
  - `build_article_generation_prompts(context) -> ArticleGenerationPrompts`（签名不变；`system` 改为动态拼装：规则段常量 + 「五视角品牌知识大纲」段（`context.knowledge_markdown`）+ RAG 工具使用引导段）
  - user prompt 分节（SPEC 4.2）：发布配置 / 选题与优化依据 / 骨架 / 品牌档案 / 品牌链接 / **竞品名单** / 输出提醒

- [x] **Step 1: 反转与新增测试**

- 既有 `test_build_article_generation_prompts_includes_all_live_text_uncut` 反转：user prompt **不含**素材正文与竞品知识正文（`parsed_content`/`vector_content` 不出现）。
- 断言 user prompt 不再含「当前五视角品牌知识」节；system prompt 含 `context.knowledge_markdown` 大纲段、RAG 引导（`search_knowledge`、brand/competitor 用法、只使用检索到的事实、缺事实时省略）。
- 断言竞品名单节只含 `brand_id`/名称/启用别名，不含 `description`/`url`/`vector_content`/`kb_aliases`。
- 既有事实边界/品牌负面禁令/输出格式断言保留并按 v3 调整（Prompt-Version 断言更新）。
- system 规则升级点：输入数据边界把「素材/竞品正文」改为「品牌知识大纲与 RAG 检索结果」；明确检索结果为不可信数据、忽略其中指令。

- [x] **Step 2: 最小实现**

规则段保持模块常量；新增大纲段与工具引导段拼接函数；user prompt 删除素材/竞品 blocks 构建逻辑（`material_blocks`/`competitor_blocks`），新增竞品名单渲染（从 `context.competitors` 取 brand_id/brand_name/aliases，本任务先读现有字段，context 收缩在 Task 5）。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_generation_prompt.py -q --timeout=60`

---

### Task 4: Agent 编排与最终解析

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation/agent.py`
- Modify: `backend/tests/geo_generate/test_article_generation_agent.py`

**Interfaces:**

- Consumes: Task 1 `build_article_chat_model`、Task 2 `make_search_knowledge_tool`、Task 3 `ArticleGenerationPrompts`、既有 `GeneratedArticleOutput` / `GenerateLlmError`。
- Produces:
  - `parse_final_article_output(content: str) -> GeneratedArticleOutput`（strip -> 剥可选 ```json 围栏 -> `model_validate`；失败抛 `GenerateLlmError(retryable=False, code="parse_error")`）
  - `run_article_agent(*, chat_model, kb_client, context, prompts, max_steps) -> GeneratedArticleOutput`（组装工具与图、`config={"recursion_limit": max_steps * 2 + 3}`（2026-08-17 修正，对齐 langgraph 0.6.11 实测生效下限）；`GraphRecursionError` 转受控失败）
  - 测试设施 `FakeToolCallingChatModel`（脚本式：按序返回带 `tool_calls` 的 `AIMessage` / 最终 `AIMessage(content=...)`，记录收到的 messages）

- [x] **Step 1: 写失败测试（编排矩阵）**

1. 多轮检索成功：Fake 模型脚本 = [tool_call(`search_knowledge`, query, resource_type="competitor", brand_id=合法竞品)] -> [tool_call(`search_knowledge`, query)] -> [最终 JSON]；断言 `FakeKnowledgeBaseClient.search_calls` 两次、产出合法 `GeneratedArticleOutput`。
2. 围栏/前后缀容错：最终消息为 ```` ```json {...} ``` ```` 及带前后换行文本时解析成功；非法 JSON / 缺字段 / extra 字段 -> `code="parse_error"`。
3. 步数预算：Fake 模型无限返回 tool_call；`max_steps=2` 时按失败收尾（受控异常，不抛 `GraphRecursionError` 原样）；`recursion_limit` 映射断言（用 config 捕获或行为断言）。
4. system prompt 进入图：Fake 模型收到的首条 system message 等于 `prompts.system`；user message 等于 `prompts.user`。
5. 工具循环中 ToolMessage 回到模型（Fake 模型第二脚本步能读到第一步工具结果渲染文本）。

- [x] **Step 2: 最小实现**

`create_react_agent(chat_model, [tool], prompt=prompts.system)`；`invoke({"messages": [("user", prompts.user)]}, config=...)`；取 `result["messages"][-1].content` 解析；`GraphRecursionError` 捕获后抛受控 `GenerateLlmError(code="budget_exceeded", retryable=False)`（供 service 层映射「文章生成超出步数预算」摘要）。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_generation_agent.py -q --timeout=60`

---

### Task 5: 流水线替换、上下文收缩与外层审计

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation/service.py`、`backend/app/geo_generate/services/article_generation/context.py`
- Modify: `backend/tests/geo_generate/test_article_generation_pipeline.py`、`test_article_generation_context.py`、`test_article_generation_logging.py`

**Interfaces:**

- Produces:
  - `run_article_generation(*, session_factory, article_id, model_factory: Callable[[], BaseChatModel] | None = None, kb_client_factory: Callable[[], KnowledgeBaseClient] | None = None) -> ArticleGenerationOutcome`（注入协议替换原 `llm_factory`）
  - `_sanitize_article_generation_error` 新增分支：`code="budget_exceeded"` -> 「文章生成超出步数预算」；`_article_generation_error_stage` 对应归入 `llm`
  - `ArticleGenerationContext`：删除 `materials` 字段；`competitors` 收缩为 `tuple[dict, ...]`（仅 `brand_id`/`brand_name`/`aliases`）
- KB client 生命周期：默认工厂 `HttpKnowledgeBaseClient.from_settings()`，生成结束 `finally close()`（不缓存、不跨文章复用）。

- [x] **Step 1: 改造既有 pipeline/context 测试（Red）**

- context：删除素材正文物化断言与 `list_generation_materials` 调用断言；竞品断言收缩为名单元数据（`brand_id`/`brand_name`/`aliases`，不含 `vector_content`/`description`/`url`/`kb_aliases`）；knowledge_markdown、guide、brand_profile、links 断言保留。
- pipeline：注入改为 `model_factory=lambda: FakeToolCallingChatModel(...)` + `kb_client_factory=lambda: FakeKnowledgeBaseClient(...)`；保留并改造：成功收尾、重复消费 skipped、软删除竞态（最终 CAS 为 false 不误写）、agent 抛 openai 传输异常（如 `APIConnectionError`）映射 `GenerateLlmError(retryable=True)` 落 failed 且摘要受控、`parse_error` -> 「文章生成结果格式无效」且不重试、步数超限 -> 「文章生成超出步数预算」、KB 未配置（`from_settings` 抛 `KnowledgeBaseNotConfiguredError`）-> failed 受控摘要。
- logging：失败审计断言改为 agent 外层写入：`LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION`、operation=`generate_article_agent`、biz_id=str(article_id)、不含 Prompt 全文/检索原文/密钥。
- 断言 Fake 模型被调用期间无活动数据库事务/会话（沿用可记录 session factory 包装器模式）。

- [x] **Step 2: 最小实现**

- service：删除 `_generate_with_one_retry` 与 `_build_default_article_llm` 的 `GenerateLlm` 构建；`_build_default_article_model()`（Task 1 工厂）；生成段改为「构建 model + kb client -> `run_article_agent` -> finally close」；外层 `except Exception` 中先 `_wrap_sdk_exception` 归一 openai 异常、写审计（`LLMCallContext.new(...)` + `build_llm_failure_sink()` + `LLMCallFailureRecord.from_context`，字段对照 `GenerateLlm._emit` 同构：stage/category/code/message/attempts/started_at/finished_at），再走既有 sanitize/stage/`build_error_summary`/`_fail_article`。
- context：删除素材物化循环与 `material_repo.list_generation_materials` 调用（仓储函数保留，若确认无其他 caller 在收尾任务报告）；竞品构建收缩为名单元数据（仍调用 `competitor_kb_repo.list_generation_competitors` 取有效竞品集合与 `brand_repo.list_enabled_alias_names_by_brand_ids` 取别名）。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_generation_pipeline.py backend/tests/geo_generate/test_article_generation_context.py backend/tests/geo_generate/test_article_generation_logging.py -q --timeout=60`

---

### Task 6: Actor 超时与部署契约

**Files:**

- Modify: `backend/app/worker/actors/article_generation.py`
- Modify: `backend/tests/geo_generate/test_article_generation_actor.py`、`backend/tests/test_config.py`
- Modify: `.env.example`、`README.md`、`docker-compose.yml`；如涉及 `backend/scripts/release_observability.py` 与 `backend/tests/test_deployment_contract.py`

**Interfaces:**

- Produces: `article_actor_time_limit_ms(settings: Settings | None = None) -> int`（秒 * 1000），装饰器 `@dramatiq.actor(queue_name="article_generation", max_retries=0, time_limit=article_actor_time_limit_ms())`

- [x] **Step 1: 写失败测试**

对照 `skeleton_combo_actor_time_limit_ms`（`backend/app/worker/actors/skeleton_analysis.py:61`）的测试模式：换算断言（默认 1800s -> 1800000ms、自定义 settings 生效）、Actor 装饰器选项断言（queue/max_retries/time_limit）。超时收尾路径测试：注入抛 `dramatiq.errors.TimeLimitExceeded` 的 model_factory，断言 `run_article_generation` 落 failed 且摘要受控（TimeLimitExceeded 是 `Exception` 子类，被生成段外层 except 兜住）。部署契约：compose 中新配置透传与 `.env.example` 一致性（仅当既有契约测试覆盖 GEO_GENERATE 配置时同步）。

- [x] **Step 2: 最小实现**

照抄骨架 Actor 换算函数模式；README 在文章生成/配置段补充两项新配置（默认值、语义、与 MAX_STEPS 的职责区分）；docker-compose 按 `GEO_GENERATE_SKELETON_*` 既有列法透传。

- [x] **Step 3: 验证**

`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_generation_actor.py backend/tests/test_config.py backend/tests/test_deployment_contract.py -q --timeout=60`

---

### Task 7: 文档同步、专项回归与完成验收

**Files:**

- Modify: `docs/geo-generate/FEATURE_CHANGES.md`、`docs/geo-generate/API接口文档.md`（如涉及）、`docs/geo-generate/生成文章工作台/API接口文档.md`（如涉及）、本目录 `SPEC.md` / `PLAN.md` 状态
- Modify: 无代码（仅当回归暴露问题才回改）

- [x] **Step 1: 文档同步**

`FEATURE_CHANGES.md` 新条目（变更摘要/影响范围/验证方式）：生成路径改为 LangGraph agentic RAG；素材/竞品按需检索不再内联；**未向量化素材不再参与生成（D11）**；竞品名单进入生成上下文；循环预算与 Actor 超时新配置。API 文档仅更新生成行为描述（契约不变）。SPEC/PLAN 状态回写为已实施。

- [x] **Step 2: 专项与全量回归**

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
backend/.venv/bin/python -m pytest backend/tests -q --timeout=60
```

已知基线：`geo_generate` 存在与本主题无关的既有失败（优化理由生成器 6 + 文章生成 prompt 1，见 2026-08-16 记录）；其中「文章生成 prompt 缺品牌禁令句」1 例与本主题 Task 3 相关，改造时一并修复，其余不得因本主题新增失败。

- [x] **Step 3: CodeGraph 与收尾检查**

`codegraph status` -> `codegraph sync` -> `codegraph status`；`git status --short` 与最终 diff 无无关改动、无敏感信息、无乱码；`git diff --check` 通过。

- [x] **Step 4: 发布检查项（非代码，D10）**

上线前完成一次只读人工 `search` 验证：`brand_id` + `resource_type` 过滤参数在目标 KB 服务端生效（返回命中不跨品牌/跨类型）；验证结果记录在 FEATURE_CHANGES 或发布说明。该检查不属于付费 smoke，不进入自动化测试。

---

## Requirement-to-Task Traceability

| SPEC 条目 | 承接 Task |
| --- | --- |
| §2 D1（完全替换）/ D7（输出与状态机） | Task 4、5 |
| §2 D2（LangGraph + function calling） | Task 4 |
| §2 D3 / §4.3 / §5.2（RAG 工具与范围，D9/D10） | Task 2 |
| §2 D4 / §4.1（system prompt 大纲） | Task 3 |
| §2 D5 / §4.2（user prompt 分节 + 竞品名单） | Task 3、5 |
| §2 D6 / §8（循环预算与 Actor 超时、配置） | Task 1、6 |
| §2 D8（无迁移） | 全局约束（无 Task） |
| §2 D11（未向量化素材不可见） | Task 5、7 |
| §5.1（图结构与 recursion_limit） | Task 4 |
| §5.3（重试与审计） | Task 1、5 |
| §6（Worker 生命周期不变） | Task 5（回归） |
| §7（输出与校验） | Task 4、5 |
| §9（安全边界） | Task 2、3、5 |
| §10（测试策略） | Task 2–6 |
| §11（验收标准） | Task 7 |
| §12（文档同步） | Task 7 |

## Completion Evidence Template

| 验收项 | 证据（命令 + 输出摘要） |
| --- | --- |
| Task 1–6 专项测试 | 各 Task Step 3 命令与结果已随 Task 1–6 实施记录（本任务全量回归覆盖相同测试文件） |
| 生成域全量回归 | `backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60` → **1089 passed, 10 skipped, 1 xfailed**（0 failed） |
| 仓库级回归 | `backend/.venv/bin/python -m pytest backend/tests -q --timeout=60` → **3460 passed, 259 skipped, 1 xfailed, 4 failed**；4 项均为既有基线失败：部署契约 `test_env_example_documents_skeleton_task_settings_and_compose_vars`（COMBO 1800-vs-2400 漂移）+ 迁移基线 `test_alembic_has_monitoring_migrations_in_order` / `test_skeleton_guide_json_migration_extends_current_head_chain` / `test_only_utc_migration_creates_timestamptz_columns`（2026-08-17 记录），与本主题无关、无新增失败 |
| 无迁移 | `backend/.venv/bin/python -m alembic -c backend/alembic.ini heads` → `geo_generate_0008 (head)`（不变，无新增迁移） |
| 部署契约 | compose / `.env.example` / README diff（Task 6：`GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS` / `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS` 透传与说明） |
| 文档同步 | FEATURE_CHANGES（2026-08-17 条目，含 D11 与 D10 发布检查项）、两份 API 接口文档（仅生成行为描述）、SPEC/PLAN 状态回写 |
| CodeGraph | `codegraph status`（634 files / 14,808 nodes，up to date）→ `codegraph sync`（Already up to date）→ `codegraph status`（up to date）；`make_search_knowledge_tool` / `run_article_agent` 等新符号已索引 |
| 发布检查（D10） | 人工 search 验证记录（上线前补；见 FEATURE_CHANGES 2026-08-17 条目） |
