# AI 生成接口增加 `enable_thinking` 深度思考开关 — 设计文档

- 日期：2026-07-07
- 分支：`feat/geo-agent-analysis`
- 状态：已与用户确认设计，待编写实现计划

## 1. 背景与目标

阿里云百炼（Model Studio）的 Qwen3 系列模型（当前使用的 `qwen3.7-plus` 即属此类）是**混合思考模型**，支持通过 `enable_thinking` 参数控制是否在生成回复前先进行推理（"深度思考"）。开启后，模型在逻辑推理、复杂任务上准确性更高，但响应时间与 token 消耗也会显著上升。

目前三个 AI 生成接口（`brand-words` / `competitors` / `questions`）均无法让调用方控制该开关。本设计在不破坏现有行为的前提下，为这三个接口的入参加入 `enable_thinking` 字段，默认不开启，允许调用方按需开启深度思考。

### 技术事实（已通过阿里云官方文档确认）

- OpenAI 兼容模式下，`enable_thinking` 不是 OpenAI SDK 标准字段，需通过 `extra_body={"enable_thinking": <bool>}` 传递。
- 当前 `AGENT_LLM_PROVIDER=openai_compatible`，`AGENT_LLM_BASE_URL` 指向百炼 `compatible-mode/v1` 端点，正走该路径。
- 现有 `OpenAIChatTransport.create_chat_completion(**kwargs)` 会把 kwargs 透传给 `AsyncOpenAI.chat.completions.create(**kwargs)`，因此只要调用链带上 `extra_body` 即可生效。
- 开启深度思考后，响应中除 `content` 外还会包含 `reasoning_content`（思考过程），本设计只消费 `content`。

## 2. 范围

### 涉及接口（共 6 个路由）

| 路由 | schema |
|------|--------|
| `POST /ai/brand-words:generate` | `AiBrandWordsGenerateIn` |
| `POST /ai/competitors:generate` | `AiCompetitorsGenerateIn` |
| `POST /ai/questions:generate` | `AiQuestionsGenerateIn` |
| `POST /projects/{project_id}/ai/brand-words:generate` | `AiBrandWordsGenerateIn` |
| `POST /projects/{project_id}/ai/competitors:generate` | `AiCompetitorsGenerateIn` |
| `POST /projects/{project_id}/ai/questions:generate` | `AiQuestionsGenerateIn` |

### 非目标（YAGNI，本次不做）

- 不引入 `thinking_budget`（思考 token 预算）字段。
- 不引入全局配置项（如 `AI_GENERATION_ENABLE_THINKING_DEFAULT`）；默认值固定在 schema 层。
- 不修改默认超时配置（见第 6 节）。
- 不返回思考过程 `reasoning_content` 给前端。
- 不改动 `agents/` 分析洞察主链路（仅改 AI 生成辅助链路）。

## 3. 详细设计

### 3.1 schema 层（产品语义）

三个入参 schema 各新增一个字段：

```python
enable_thinking: bool = Field(
    default=False,
    description="是否开启模型深度思考，默认不开启；开启后响应时间会显著增加",
)
```

字段名采用 `enable_thinking`，与百炼官方参数同名，便于 API 文档与阿里云文档直接对照。

### 3.2 透传链路（分层职责）

核心原则：**产品语义在 schema，通用透传在 agent 层，不让百炼术语污染通用的 `agents/llm.py`**。agent 层使用 OpenAI SDK 标准扩展机制 `extra_body`，厂商中立、可复用。

```text
schema.enable_thinking
  → service：翻译为 extra_body={"enable_thinking": ...}
  → _generate_structured(extra_body=...)
  → AgentLLMRequest(extra_body=...)
  → AgentLLMClient.generate_structured
  → _call_with_retries(extra_body=...)
  → transport.create_chat_completion(extra_body=...)
```

#### 各层改动

| 层 | 文件 | 改动 |
|----|------|------|
| schema | `backend/app/geo_monitoring/schemas.py` | 三个 `*GenerateIn` 各加 `enable_thinking` 字段，默认 `False` |
| service | `backend/app/geo_monitoring/services/ai_generation.py` | `generate_brand_words` / `generate_competitors` / `generate_questions`（含 `*_for_project`）读取 `payload.enable_thinking`，仅当为 `True` 时构造 `extra_body={"enable_thinking": True}` 传入 `_generate_structured`；`False` 时传 `None` |
| agent 通用 | `backend/app/geo_monitoring/agents/llm.py` | `AgentLLMRequest` 新增 `extra_body: dict[str, Any] \| None = None`；`generate_structured` 将 `request.extra_body` 透传给主调用的 `_call_with_retries` |
| transport | 同上 | `_call_with_retries` 新增 `extra_body` 形参；调用 `create_chat_completion` 时，仅当 `extra_body` 非空才并入 kwargs |

### 3.3 翻译规则（向后兼容的关键）

- `payload.enable_thinking == False`（含未传字段走默认）：service 传 `extra_body=None`；`_call_with_retries` 不向 kwargs 写入 `extra_body`。**最终请求体与现状完全一致**，保证不传字段时所有现有行为、测试、mock 调用不变。
- `payload.enable_thinking == True`：service 传 `extra_body={"enable_thinking": True}`；最终透传到 SDK。

### 3.4 两条 transport 路径的兼容

- **`OpenAIChatTransport`（provider=`openai_compatible`，当前主路径）**：`extra_body` 由 kwargs 直接透传给 `AsyncOpenAI.chat.completions.create`，再由 SDK 透传给百炼。无需改动该类。
- **`DashScopeGenerationTransport`（provider=`dashscope`）**：DashScope 原生 `Generation.call` 中 `enable_thinking` 是顶层参数而非 `extra_body`。在该类的 `create_chat_completion` 内，从 `kwargs` 弹出 `extra_body`，取出 `enable_thinking`，作为顶层参数传入（仅在非 `None` 时传入）。做对称兼容，保证切换 provider 时行为一致。

### 3.5 行为细节

- **只消费最终回复**：`_extract_content` 仍只取 `message.content`，忽略 `reasoning_content`。
- **`_repair`（JSON 修复）不带 `enable_thinking`**：`_repair` 内部调用 `_call_with_retries` 时不传 `extra_body`，保持修复请求轻量、快速。
- **规则兜底无关**：brand-words / questions 在 LLM 失败时走 `rule_fallback`，此时 `enable_thinking` 不生效（未发起 LLM 调用）；competitors 无兜底，字段直接影响 LLM 调用。

## 4. 数据流示例

### 默认调用（`enable_thinking` 未传）

```text
POST /ai/competitors:generate  { "brand_name": "杭州宋城", ... }
→ payload.enable_thinking = False
→ _generate_structured(extra_body=None)
→ AgentLLMRequest(extra_body=None)
→ _call_with_retries(extra_body=None)
→ transport.create_chat_completion(model=..., messages=..., temperature=...)
（与现状完全一致）
```

### 开启深度思考

```text
POST /ai/competitors:generate  { "brand_name": "杭州宋城", ..., "enable_thinking": true }
→ payload.enable_thinking = True
→ _generate_structured(extra_body={"enable_thinking": True})
→ AgentLLMRequest(extra_body={"enable_thinking": True})
→ _call_with_retries(extra_body={"enable_thinking": True})
→ transport.create_chat_completion(model=..., messages=..., temperature=..., extra_body={"enable_thinking": True})
→ AsyncOpenAI → 百炼（深度思考模式）
```

## 5. 超时与性能提醒

本功能紧接一次线上事故：竞品生成因 `AI_GENERATION_TIMEOUT_SECONDS=30` 小于实际耗时（~38–44s）而稳定超时，已将超时上调到 60s 解决默认场景。

**开启深度思考会进一步显著拉长响应时间**（可能从 ~40s 涨到分钟级），60s 在 `enable_thinking=true` 时很可能不够。本设计**不为开思考而改默认超时**（避免拖慢默认场景），但采取以下措施：

- schema 字段 `description` 注明"开启后响应时间会显著增加"。
- API 变更片段明确提示："开启深度思考时建议同时上调 `AI_GENERATION_TIMEOUT_SECONDS`。"
- 不在代码层对"开思考 + 短超时"做特殊兜底（保持简单；这是运维侧权衡）。

## 6. 测试策略（TDD）

先写失败测试，再实现。新增/扩展测试位于 `backend/tests/geo_monitoring/`。

1. **schema 测试**：三个 `*GenerateIn` 默认 `enable_thinking=False`；传入 `True` 可校验通过；传入非布尔拒绝。
2. **service 测试**（mock `AgentLLMClient`）：
   - `enable_thinking=True` 时，传给 `_generate_structured` 的 `extra_body == {"enable_thinking": True}`。
   - `enable_thinking=False`（含默认）时，`extra_body is None`。
   - 覆盖 `generate_brand_words` / `generate_competitors` / `generate_questions`。
3. **transport 测试**：
   - `OpenAIChatTransport`：传 `extra_body` 时透传到 `AsyncOpenAI` 调用 kwargs；不传时 kwargs 不含 `extra_body`。
   - `DashScopeGenerationTransport`：`extra_body={"enable_thinking": True}` 被翻译为 `Generation.call` 的顶层 `enable_thinking=True`。
4. **API 端到端测试**（mock transport）：`POST` 三个接口（含 `projects/{id}` 版本）带 `enable_thinking: true` 能被接受并透传到 transport 层；不带字段时响应与现状一致。
5. **回归**：现有 `test_ai_generation_api.py` 全部通过，确保未传字段时行为不变。

## 7. 文档与变更片段（按 AGENTS.md「文档集成与冲突规避」）

功能分支**不直接修改**总文档 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。

- 新增变更片段：`docs/change-notes/ai-generation-enable-thinking.md`（本需求为新增增强，不对应任务书既有 Task 编号，文件名使用描述性 slug）
  - 三个接口入参新增 `enable_thinking` 字段（类型、默认值、语义）
  - 错误码无变化
  - 超时性能提醒
- `docs/API测试文档.md`：仓库当前不存在该文件，本次不同步；`enable_thinking` 的测试覆盖以 `backend/tests/geo_monitoring/test_ai_generation_api.py` 为准。
- 总文档与原型映射由 `main` 集成阶段统一更新。

## 8. 验收标准

1. 三个 `*GenerateIn` 均含 `enable_thinking: bool = False` 字段。
2. 默认调用（不传字段）下，transport 收到的调用 kwargs 与改动前完全一致（无 `extra_body`）。
3. `enable_thinking=true` 时，百炼请求体含 `extra_body={"enable_thinking": True}`。
4. 两条 transport 路径（OpenAI 兼容 / DashScope）均支持开关。
5. 全部新增测试与现有 `test_ai_generation_api.py` 回归通过。
6. 已提交 `docs/change-notes/` 变更片段（`docs/API测试文档.md` 仓库当前不存在，不同步）。
7. 纯配置/代码改动，无数据库结构变化，无需 Alembic migration。
