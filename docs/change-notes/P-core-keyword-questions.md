# P-core-keyword-questions：AI 问题生成接口支持核心词模式

## 变更日期

2026-07-08

## 影响范围

### 新增/修改接口

- `POST /api/geo-monitoring/ai/questions:generate` — 入参新增字段
- `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate` — 入参新增字段

### 请求字段变化

**新增字段：**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `question_mode` | `Literal["brand", "core_keyword"]` | 否 | `"brand"` | 生成模式 |
| `core_keyword` | `str \| null` | 条件必填 | `null` | 核心词，max 100 |

**现有字段变化：**

| 字段 | 变化 |
|------|------|
| `brand_name` | 从 `min_length=1` 改为 `default=""`，`question_mode="brand"` 时仍必填（条件校验） |

**条件校验：**
- `question_mode="brand"` 时 `brand_name` 必填非空
- `question_mode="core_keyword"` 时 `core_keyword` 必填且 strip 后非空
- 不满足时返回 `code=422`，`message` 含 `PydanticCustomError` 类型 `brand_name_required` 或 `core_keyword_required`

### 响应结构

不变。两种模式均复用 `AiQuestionsGenerateOut`（`groups` + `generation_method`）。

| 模式 | groups 产出 | generation_method |
|------|-------------|-------------------|
| `brand` | 多个 group，每个对应一个核心词（LLM 判断）或 `prompt_type`（规则回退） | `llm` 或 `rule_fallback` |
| `core_keyword` | 1 个 group，`core_keyword`=传入核心词，含 `limit` 条 questions | `llm` 或 `rule_fallback` |

### 新增 LLM prompt template

- `template_key` = `generate_core_keyword_questions`（`agents/prompts.py`，version 1.0.0）
- `agent_code` = `generate_core_keyword_questions`
- 复用现有 `AiQuestionsLLMOutput` 作为输出 schema（`agents/schemas.py` OUTPUT_SCHEMAS 注册）
- `enable_thinking` 透传机制与 brand 模式一致

### 规则回退

核心词模式 LLM 失败时，复用现有 `_QUESTION_TEMPLATES`（5 种 prompt_type），用核心词填充品牌/品类/竞品占位符，轮询生成 `limit` 条。

### 测试

- `backend/tests/geo_monitoring/test_ai_generation_api.py` 新增 7 个测试（schema 校验 × 4、规则回退 × 2、LLM 成功 × 1）
- 全量回归 47/47 通过

### 不涉及

- 数据库 migration
- 前端改动
- 现有 brand 模式逻辑改动（入口分派，零侵入）

### 需同步的文档

- `docs/API接口文档.md`：集成阶段统一更新
- `docs/原型功能_API映射整合精简版.md`：集成阶段统一更新
- `docs/API测试文档.md`：测试清单已同步（本文档即为测试覆盖说明）
