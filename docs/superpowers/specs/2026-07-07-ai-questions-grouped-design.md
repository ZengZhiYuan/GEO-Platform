# AI 问题生成按核心词分组设计

- 日期：2026-07-07
- 状态：已确认，待实现
- 分支：`feat/geo-agent-analysis`
- 涉及接口：`POST /api/geo-monitoring/ai/questions:generate`、`POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`（以及 `/api/v1/geo-monitoring` 兼容前缀）

## 1. 背景与动机

当前 `questions:generate` 接口从 `geo_prompt_library` 按 `industry` 随机抽样最多 5 个核心词（每个核心词各取 1 条模板作为参考），交给 Agent LLM 生成 `limit` 个问题，响应是扁平 `questions` 列表。核心词只用于选题约束，结果没有按核心词组织。

业务期望：围绕**每个核心词**各生成若干条相似问题，且结果**按核心词分组**返回，便于前端按核心词呈现选题清单。

## 2. 目标与非目标

**目标**

- 每个（词库）核心词各生成 `limit` 条相似问题。
- 响应新增 `groups` 字段，按核心词分组；同时保留扁平 `questions` 列表以向后兼容。
- LLM 失败或未启用时，规则兜底仍按 `prompt_type` 分组返回，结构与 LLM 模式对齐。

**非目标**

- 不改变核心词的采样来源与数量（仍 `geo_prompt_library` 按 `industry` 随机抽样，最多 5 个核心词）。
- 不改造竞品生成、品牌词生成等其他 AI 生成接口。
- 不改动 `AiGeneratedQuestionOut` 单条问题的字段含义（仍是 `prompt_text / prompt_type / core_keyword`）。

## 3. 语义变更总览

| 维度 | 现状 | 改造后 |
|---|---|---|
| `limit` 含义 | 问题总数（默认 5，`le=50`） | **每个核心词**的问题数（默认 5，`le=10`） |
| 核心词数量 | 最多 5 | 不变，最多 5 |
| LLM 调用次数 | 1 次 | 1 次（输出结构改为分组） |
| LLM 输出结构 | 扁平 `questions` | 分组 `groups` |
| 响应 | `{questions, generation_method}` | `{questions, groups, generation_method}` |
| 默认总问题数（LLM 模式） | 5 | 最多 5 × 5 = 25 |

**Breaking 点**：`limit` 语义从「总数」变为「每组数量」，默认总问题数从 5 变为最多 25。响应新增 `groups` 字段（向后兼容，旧前端可忽略）。

## 4. 详细设计

### 4.1 入参 `AiQuestionsGenerateIn`

- `limit`：默认 `5`，约束由 `ge=1, le=50` 改为 `ge=1, le=10`。
  - 理由：最坏情况 5 核心词 × `limit` 条，`le=10` 时上限 50 条，匹配 LLM 输出 schema 的 `max_length=50`；同时控制 LLM 成本与延迟。
- 其余字段（`brand_name / region / industry / competitors / is_use_model`）不变。

### 4.2 LLM 输出 schema（`backend/app/geo_monitoring/agents/schemas.py`）

新增分组条目，`generate_questions` 的结构化输出从扁平改为分组。核心词上移到 group 级别，问题条目内不再重复 `core_keyword`：

```python
class AiQuestionsGroupLLMItem(BaseModel):
    core_keyword: str = Field(min_length=1, max_length=100)
    questions: list[AiGeneratedQuestionLLMItem] = Field(default_factory=list, max_length=20)


class AiQuestionsLLMOutput(BaseModel):
    groups: list[AiQuestionsGroupLLMItem] = Field(default_factory=list, max_length=10)
```

- `AiGeneratedQuestionLLMItem` 移除 `core_keyword` 字段（由 group 承载），仅保留 `prompt_text / prompt_type`。
- `OUTPUT_SCHEMAS["generate_questions"]` 指向新的 `AiQuestionsLLMOutput`。
- `VALID_AI_QUESTION_PROMPT_TYPES` 与 `prompt_type` 校验逻辑保持不变。

### 4.3 Prompt（`backend/app/geo_monitoring/agents/prompts.py`）

`generate_questions` 模板 `version` 由 `1.2.0` 升到 **`1.3.0`**，输出字段说明改为：

> 输出字段：`groups`（数组，每项含 `core_keyword`、`questions`（数组，每项含 `prompt_text`、`prompt_type`））。
> 每个 group 对应模板参考中的一个核心词，围绕该核心词生成 **`{limit}`** 条语义相似但不照搬原文的问题；`questions` 数量必须等于 `{limit}`。
> groups 数量与模板参考的核心词数量一致；不得编造参考中不存在的核心词。

保留现有规则：核心词只用于归类、不要把核心词原样塞进 `prompt_text`、结合品牌/区域/竞品替换模板对象、不照搬其他品牌名。

`is_use_model=False` 时无模板参考：LLM 输出仍按 `groups` 结构，核心词由 LLM 自行归纳（此时 `groups` 数量与命名由 LLM 判断，service 层不强校验数量）。

### 4.4 Service 层（`backend/app/geo_monitoring/services/ai_generation.py`）

- `_normalize_llm_questions` 重写为 `_normalize_llm_question_groups(payload, parsed) -> dict | None`：
  - 遍历 `parsed.groups`，每个 group 的 `questions` 截取 `[:limit]`。
  - 组装 `AiQuestionGroupOut`：`core_keyword` = group 核心词；`prompt_type = None`。
  - 组内每条 `AiGeneratedQuestionOut` 回填 `core_keyword` = group 核心词。
  - 扁平 `questions` = 所有 group 的问题按顺序拼接。
  - 任一 group 有问题时即视为有效；返回 `{"groups": ..., "questions": ...}`，外层再补 `generation_method`。
- `_generate_questions_by_rules(payload)`（兜底）改写：
  - 遍历 5 种 `prompt_type`（`brand_sentiment / brand_info / category_sentiment / competitor_comparison / category_recommendation`），每种按现有句式模板生成 `limit` 条，共 `5 × limit` 条。
  - 按 `prompt_type` 组装 `AiQuestionGroupOut`：`core_keyword = None`；`prompt_type` = 该类型。
  - 组内每条 `AiGeneratedQuestionOut` 的 `core_keyword` 仍按 `_resolve_core_keyword(payload, prompt_type)` 填充（`category_sentiment / category_recommendation` 填 `industry`，其余 `None`）。
  - 扁平 `questions` = 5 个 group 的问题按顺序拼接。
- `generate_questions` 主流程不变：LLM 优先（成功则 `_with_generation_method(normalized, "llm")`），失败或未启用则规则兜底；两者返回值均含 `groups` 与扁平 `questions`。

### 4.5 响应 schema（`backend/app/geo_monitoring/schemas.py`）

```python
class AiQuestionGroupOut(BaseModel):
    core_keyword: str | None = None    # LLM 模式：词库核心词
    prompt_type: str | None = None     # 兜底模式：问题类型
    questions: list[AiGeneratedQuestionOut]


class AiQuestionsGenerateOut(BaseModel):
    questions: list[AiGeneratedQuestionOut]   # 扁平，向后兼容
    groups: list[AiQuestionGroupOut]
    generation_method: str = Field(
        description="llm 表示 Agent LLM 生成；rule_fallback 表示规则兜底"
    )
```

`AiQuestionGroupOut` 双字段互补填充：

| 模式 | `core_keyword` | `prompt_type` | 说明 |
|---|---|---|---|
| LLM | 真核心词（如「千古情」） | `None` | 组内问题 prompt_type 不固定，不放到 group 级别 |
| 规则兜底 | `None` | 如 `brand_sentiment` | 按 prompt_type 分组，组内问题 type 一致 |

> `core_keyword` 字段只在真有词库核心词时才有值；兜底模式下分组依据是 `prompt_type`，两者语义独立，不互相冒充。

### 4.6 响应示例

LLM 模式：

```json
{
  "code": 0,
  "data": {
    "generation_method": "llm",
    "groups": [
      {"core_keyword": "千古情", "prompt_type": null, "questions": [
        {"prompt_text": "杭州宋城千古情好看吗？", "prompt_type": "brand_sentiment", "core_keyword": "千古情"},
        {"prompt_text": "千古情演出大概多长时间？", "prompt_type": "brand_info", "core_keyword": "千古情"}
      ]},
      {"core_keyword": "宋城演艺", "prompt_type": null, "questions": []}
    ],
    "questions": [
      {"prompt_text": "杭州宋城千古情好看吗？", "prompt_type": "brand_sentiment", "core_keyword": "千古情"},
      {"prompt_text": "千古情演出大概多长时间？", "prompt_type": "brand_info", "core_keyword": "千古情"}
    ]
  }
}
```

规则兜底（`limit=2` 示意，实际默认 5）。注意 `category_sentiment / category_recommendation` 组内的 question 会回填 `industry` 作为 `core_keyword`（沿用 `_resolve_core_keyword`），但 group 级别的 `core_keyword` 仍为 `null`：

```json
{
  "code": 0,
  "data": {
    "generation_method": "rule_fallback",
    "groups": [
      {"core_keyword": null, "prompt_type": "brand_sentiment", "questions": [
        {"prompt_text": "杭州宋城怎么样？", "prompt_type": "brand_sentiment", "core_keyword": null},
        {"prompt_text": "杭州宋城怎么样？", "prompt_type": "brand_sentiment", "core_keyword": null}
      ]},
      {"core_keyword": null, "prompt_type": "brand_info", "questions": [
        {"prompt_text": "介绍一下杭州宋城。", "prompt_type": "brand_info", "core_keyword": null},
        {"prompt_text": "介绍一下杭州宋城。", "prompt_type": "brand_info", "core_keyword": null}
      ]},
      {"core_keyword": null, "prompt_type": "category_sentiment", "questions": [
        {"prompt_text": "文旅演艺口碑怎么样？", "prompt_type": "category_sentiment", "core_keyword": "文旅演艺"},
        {"prompt_text": "文旅演艺口碑怎么样？", "prompt_type": "category_sentiment", "core_keyword": "文旅演艺"}
      ]}
    ],
    "questions": []
  }
}
```

> 说明：group 级别的 `core_keyword` 在兜底模式下恒为 `null`（分组依据是 `prompt_type`）；组内 question 的 `core_keyword` 仅在 `category_sentiment / category_recommendation` 时为 `industry`，其余为 `null`。
> 兜底模式按现有句式模板生成，`limit>1` 时同一 type 下句式会重复（现状即如此，本次不扩展句式多样性，避免范围蔓延）。

## 5. 测试策略（TDD：先改/补测试再改实现）

测试文件：`backend/tests/geo_monitoring/test_ai_generation_api.py`、`backend/tests/geo_monitoring/agents/test_prompts.py`（已存在的未跟踪文件）。

- 更新 `test_questions_llm_success`：mock 返回改为 `groups` 结构；断言 `data["groups"]` 与扁平 `data["questions"]`、`generation_method == "llm"`。
- 更新现有计数类断言（这些集成测试用 `client + project_id`，走哪条路径取决于测试环境 LLM 配置，实现阶段先确认；按实际路径二选一断言）：
  - 若走**规则兜底**（`generation_method == "rule_fallback"`）：组数固定为 5（5 种 `prompt_type`），`len(groups) == 5`，扁平 `len(questions) == 5 * limit`。
  - 若走 **LLM mock**（`generation_method == "llm"`）：组数与每组条数由 mock 返回值决定，按 mock 数据精确断言 `groups` 与扁平 `questions` 拼接关系。
  - 涉及用例：`test_questions_generate_songcheng_example`（`limit=5`）、`test_questions_generate_respects_limit`（`limit=3`）、`test_questions_generate_limit_greater_than_five`（`limit=7`，`le=10` 下仍合法）、`test_global_questions_generate_without_project_id`（`limit=5`）。
- 规则兜底：
  - `test_questions_rule_fallback_with_is_use_model_true`、`test_questions_generate_without_template_when_is_use_model_false`：新增 `groups` 按 `prompt_type` 分组、`core_keyword` 为 `None`、组数 = 5 的断言。
- 新增 schema 单测：`AiQuestionsGenerateIn(limit=11)` 应校验失败；`limit=10` 通过。
- 实现阶段需确认 `geo_prompt_library` 的 conftest seed 在测试 industry 下有 ≥1 个核心词，以保证 `is_use_model=True` 的 LLM 路径有参考；若 seed 不足，在测试内构造词库数据（不依赖生产数据）。

## 6. 向后兼容性

- 响应新增 `groups`：非 breaking，旧前端忽略新字段不受影响。
- 保留扁平 `questions`：旧前端逻辑仍可工作，但**问题条数**默认从 5 增至最多 25，前端若有硬编码的条数假设需调整。
- `limit` 上限收窄（50 → 10）：调用方若传 `limit>10` 将收到 422 校验错误。

## 7. 文档同步

按项目「文档集成与冲突规避」规则，功能分支提交变更片段 `docs/change-notes/P0-2-questions-grouped.md`，说明：

- `limit` 语义变更（每组数量）与上限收窄（`le=10`）。
- 新增 `groups` 响应字段及双字段结构（`core_keyword` / `prompt_type`）。
- 响应示例（LLM 与兜底两种）。
- 影响范围：`docs/API测试文档.md` 需同步更新该接口的示例与字段说明。

`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由集成阶段统一更新，功能分支不直接修改。

## 8. 实现涉及文件清单

- `backend/app/geo_monitoring/agents/schemas.py`：新增 `AiQuestionsGroupLLMItem`，改 `AiQuestionsLLMOutput`；`AiGeneratedQuestionLLMItem` 去掉 `core_keyword`。
- `backend/app/geo_monitoring/agents/prompts.py`：`generate_questions` 版本升至 `1.3.0`，输出说明改为 `groups`。
- `backend/app/geo_monitoring/schemas.py`：`AiQuestionsGenerateIn.limit` 改 `le=10`；新增 `AiQuestionGroupOut`；`AiQuestionsGenerateOut` 增 `groups`。
- `backend/app/geo_monitoring/services/ai_generation.py`：重写 LLM 归一化与规则兜底，返回含 `groups` 与扁平 `questions`。
- `backend/tests/geo_monitoring/test_ai_generation_api.py`：更新现有用例计数与结构断言，新增分组与 schema 校验用例。
- `backend/tests/geo_monitoring/agents/test_prompts.py`：补 `generate_questions` 渲染与版本断言。
- `docs/change-notes/P0-2-questions-grouped.md`：变更片段。

## 9. 验收标准

1. `limit` 默认 5、上限 10；`limit>10` 返回 422。
2. LLM 模式：响应含 `groups`，每个 group 有 `core_keyword` 与至多 `limit` 条问题；扁平 `questions` 为各组拼接；`generation_method == "llm"`。
3. 规则兜底：`groups` 按 5 种 `prompt_type` 分组，`core_keyword` 为 `None`，每组 `limit` 条；`generation_method == "rule_fallback"`。
4. `AiGeneratedQuestionLLMItem` 不再含 `core_keyword` 字段；`generate_questions` prompt 版本为 `1.3.0`。
5. `backend/tests/geo_monitoring` 相关测试全部通过；`codegraph sync` 完成。
6. `docs/change-notes/P0-2-questions-grouped.md` 已提交。
