# AI 生成监测问题入参：`prompt_type` / `core_keywords` 替换 `question_mode` / `core_keyword`

**分支：** `test`

**关联 spec：** `docs/superpowers/specs/2026-07-29-ai-questions-groups-design.md`

**关联历史 change-note：** `ai-questions-groups-ui-tree.md`、`P0-2-questions-grouped.md`、`P-core-keyword-questions.md`

## 变更接口

- `POST /api/geo-monitoring/ai/questions:generate`（全局，创建向导推荐）
- `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`（项目域，兼容）
- 同步覆盖 `/api/v1/geo-monitoring` 兼容前缀

两个接口共用同一请求 Schema（`AiQuestionsGenerateIn`）与服务组装函数，入参语义完全一致。本次为**入参破坏性变更**，响应结构不变。

## 背景

原入参以 `question_mode`（`brand` / `core_keyword` 二选一）+ 单数 `core_keyword` 区分「围绕品牌名」与「围绕单个核心词」两种生成模式。新需求改为以**意图**（`prompt_type`，五类合法编码之一）+ **核心词列表**（`core_keywords`）驱动生成：可指定单一意图或生成全部五类，可限定若干核心词或交由 LLM 归纳。由此移除旧的双模式开关与单数核心词字段。

## 入参契约变化（Breaking）

### 删除的字段

| 字段 | 原语义 |
| --- | --- |
| `question_mode` | 旧生成模式：`brand`（围绕品牌名）或 `core_keyword`（围绕核心词） |
| `core_keyword` | 单数核心词（`max_length=100`），旧 `core_keyword` 模式必填 |

### 新增的字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `prompt_type` | string | 否 | 单个意图编码；不传时生成全部五类意图。合法取值：`brand_sentiment`、`brand_info`、`category_sentiment`、`competitor_comparison`、`category_recommendation` |
| `core_keywords` | string[] | 否 | 核心词列表，需配合 `prompt_type` 使用（单项 `max_length=100`） |

### 变化的字段

| 字段 | 旧 | 新 |
| --- | --- | --- |
| `limit` 默认 | `5` | `2`（范围仍 1–10，传 `>10` 返回 422） |
| `brand_name` | 条件必填（`question_mode=brand` 时） | **必填**，strip 后非空 |
| `competitors` | 可选 | **必填**，去重后须非空 |

### 合法入参组合

| `prompt_type` | `core_keywords` | 生成行为 |
| --- | --- | --- |
| 不传 | 不传 | LLM 自由归纳全部五类意图，每个意图约 1 个核心词 |
| 传入 | 不传 | 仅生成该 1 类意图，核心词由 LLM 归纳 |
| 传入 | 传入（N 个） | 仅生成该 1 类意图，核心词限定为这 N 个 |
| 不传 | 传入 | **非法，返回 422** |

### 校验失败（HTTP 422）

- `brand_name_required`：缺 `brand_name`。
- `competitors_required`：缺 `competitors`（去重后为空）。
- `prompt_type_invalid`：`prompt_type` 不在五类合法值内。
- `core_keywords_requires_prompt_type`：传了 `core_keywords` 但未传 `prompt_type`。

## 响应契约（不变）

响应结构与 `ai-questions-groups-ui-tree.md` 一致，仍为三层 `groups`（意图 → 核心词 → 问题），本次**未改动**：

```
data.groups[].prompt_type
data.groups[].prompt_type_label
data.groups[].core_keywords[].core_keyword
data.groups[].core_keywords[].questions[].sequence
data.groups[].core_keywords[].questions[].prompt_text
```

`generation_method` 维持 `llm` 或 `rule_fallback`。

## Prompt 模板变化

- **`generate_questions`：** 版本升至 `1.6.0`，模板变量新增 `{prompt_type}` 与 `{core_keywords}`；规则要求传入单一意图时仅生成该类、传入核心词时限定在这些核心词内。
- **`generate_core_keyword_questions` 模板：删除。** 旧的「核心词模式」专用模板不再存在，统一由 `generate_questions` 承载。

## 无影响项

- **数据库：** 无表 / 字段 / 索引 / migration 变更；生成接口不落库。
- **部署：** 无环境变量、依赖、配置变更。
- **响应：** 结构不变，仅入参变化。

## 文档集成

本 change-note 在 `test` 集成分支已同步至：

- `docs/API接口文档.md`：§8.3.3 全局接口 Body 入参表与入参组合说明；§8.3.6 项目域 Body 入参表（引用 §8.3.3）。
- `docs/原型功能_API映射整合精简版.md`：§5.3 AI 生成按钮 `limit` 默认说明、核心词模式说明（改写为 `prompt_type` / `core_keywords` 合法组合）。
- `docs/change-notes/_integration-log.md`：**不在本任务范围**，由集成阶段维护。

## 测试

`backend/tests/geo_monitoring/test_ai_generation_api.py`、`backend/tests/geo_monitoring/agents/test_prompts.py` 已随 Task 2 更新，覆盖：

- 五类 `prompt_type` 合法值校验与非法值返回 422。
- 单一 `prompt_type` 仅生成对应意图；`prompt_type` + `core_keywords` 限定核心词。
- 仅传 `core_keywords`（不传 `prompt_type`）返回 422。
- `brand_name` / `competitors` 缺失返回 422。
- `limit` 默认 2 与边界。

运行命令：

```bash
cd backend && pytest tests/geo_monitoring/test_ai_generation_api.py tests/geo_monitoring/agents/test_prompts.py -q
```

运行结果：`61 passed, 1 warning in 4.65s`。
