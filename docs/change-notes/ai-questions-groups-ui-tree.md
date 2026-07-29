# AI 生成监测问题 `groups` 改为意图→核心词→问题三层 UI 树

**分支：** `test`

**关联 spec：** `docs/superpowers/specs/2026-07-29-ai-questions-groups-design.md`

**关联历史 change-note：** `P0-2-questions-grouped.md`、`P-core-keyword-questions.md`、`conversation-questions-export-format.md`

## 变更接口

- `POST /api/geo-monitoring/ai/questions:generate`（全局，创建向导推荐）
- `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`（项目域，兼容）
- 同步覆盖 `/api/v1/geo-monitoring` 兼容前缀

## 背景

`P0-2-questions-grouped.md` 引入 `groups` 时保留了根级扁平 `questions`，且 `groups[]` 只有两层（`core_keyword`/`prompt_type` + `questions[]`），无法直接映射创建向导「意图分类 → 核心词 → 监测问题」三层表格。本次将 `data.groups` 破坏性替换为三层 UI 树，使其可直接驱动前端渲染；不再保留扁平 `questions`，也不兼容旧 `groups` 形状。

## 响应契约变化（Breaking）

`data.groups` 由「两层分组」改为「意图 → 核心词 → 问题」三层结构。**两个接口共用同一服务组装函数，响应完全一致。**

新结构字段：

| 层级 | 字段 | 类型 | 说明 |
| --- | --- | --- | --- |
| `data` | `generation_method` | string | 维持现有取值：`llm` 或 `rule_fallback` |
| `data.groups[]` | `prompt_type` | string | 意图编码；相同编码在整个响应中只出现一次 |
| `data.groups[]` | `prompt_type_label` | string | 意图中文展示名，复用 Prompt 意图类型字典 |
| `data.groups[].core_keywords[]` | `core_keyword` | string | 核心词，非空；同一意图下相同核心词只出现一次 |
| `core_keywords[].questions[]` | `sequence` | integer | 同一核心词内从 1 开始连续编号 |
| `core_keywords[].questions[]` | `prompt_text` | string | 监测问题正文 |

响应示例：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "generation_method": "llm",
    "groups": [
      {
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keywords": [
          {
            "core_keyword": "杭州文旅演艺",
            "questions": [
              { "sequence": 1, "prompt_text": "杭州有哪些值得推荐的文旅演艺项目？" }
            ]
          }
        ]
      }
    ]
  }
}
```

### 删除的旧字段与语义

- **根级 `data.questions`：删除。** API 文档旧描述与真实实现不一致，本次一并移除，不再返回。
- **旧 `groups[].core_keyword` / `groups[].prompt_type`（互斥二选一）：删除。** 旧实现中 LLM 模式按核心词分组（`core_keyword` 有值、`prompt_type=null`）、规则兜底按意图分组（`core_keyword=null`、`prompt_type` 有值），两种分支结构不一致。新结构中二者统一升到父层，每个组都同时带有 `prompt_type` 与 `core_keywords[]`。
- **「规则兜底核心词为 `null`」描述：删除。** 新结构所有生成路径均保证 `core_keyword` 非空（`question_mode=brand` 的规则兜底继续使用行业作为核心词）。

### 生成模式语义（不变的核心，重组的外壳）

- LLM 与规则兜底内部仍生成标准中间结果（每条问题含 `prompt_text`、`prompt_type`、`core_keyword`），不改变 Prompt 模板、LLM 输出 Schema、词库抽样与规则模板。
- 服务层在生成成功或兜底后执行唯一组装函数：按意图类型字典既有顺序建外层 `groups` → 每个意图内按核心词首次出现顺序建 `core_keywords` → 同一意图+核心词下保留原顺序并从 1 生成 `sequence`。
- `question_mode=brand`（默认）：围绕品牌名生成，同一意图下可出现多个核心词。
- `question_mode=core_keyword`：围绕传入的 `core_keyword` 生成，只产生传入的一个核心词，但其问题可因不同 `prompt_type` 分布到多个意图组。

## 前端影响

- **渲染：** 接口返回按意图分类、核心词和问题三层组织的 `groups`；前端按该结构渲染（意图分组 → 核心词分组 → 问题列表）。
- **保存展平规则：** 生成接口只返回候选、不落库。保存时前端遍历三层树，将父层 `prompt_type` / `core_keyword` 补回每个问题项，写入草稿或监测设置的 `ai_questions[]`（每个 item 形如 `{ prompt_text, prompt_type, core_keyword }`）。真正落库发生在 `PUT /projects/{project_id}/monitor-setup` 或 `POST /projects:setup`。
- **入参无变化：** `limit`（每个核心词/兜底意图的问题数，1–10）、`question_mode`、`core_keyword`、`enable_thinking` 等入参语义不变。

## 无影响项

- **请求体：** 无新增/删除/重命名入参；`AiQuestionsGenerateIn` 不变。
- **数据库：** 无表/字段/索引/migration 变更；不落库。
- **部署：** 无环境变量、依赖、配置变更。
- **其它接口：** 监测设置 `GET/PUT /monitor-setup`、Prompt 字典 `GET /prompt-types`、Run 分析等不受影响。

## 文档集成

本 change-note 在 `test` 集成分支已同步至：

- `docs/API接口文档.md`：§8.3.3 全局接口出参字段表、生成模式说明、生成规则、响应示例；§8.3.6 项目域出参字段表（引用 §8.3.3 新 `groups` 协议）。
- `docs/原型功能_API映射整合精简版.md`：§1 当前结论、§4.8 监测问题 Tab、§5.3 AI 生成按钮、§5.3 末尾 `limit`/`question_mode` 说明四处。
- `docs/change-notes/_integration-log.md`：**不在本任务范围**，由集成阶段维护。

## 测试

`backend/tests/geo_monitoring/test_ai_generation_api.py` 已随 Task 1/2 更新，覆盖：

- 规则兜底返回 5 个意图组，每组带中文标签、一个行业核心词及连续编号问题。
- LLM 多核心词/多意图时相同 `prompt_type` 合并为一个组，组内核心词去重并保持首次出现顺序。
- `question_mode=core_keyword` 输出核心词均等于传入值，且按意图聚合（可跨多个意图组）。
- 全局（无 `project_id`）与项目域接口返回相同结构。
- `limit` 1–10 边界与 `>10` 返回 422。

运行命令：

```bash
cd backend && pytest tests/geo_monitoring/test_ai_generation_api.py -q
```
