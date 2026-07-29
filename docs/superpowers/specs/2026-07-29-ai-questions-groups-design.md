# AI 生成监测问题分组响应设计

## 目标

将以下两个接口的 `data.groups` 直接替换为创建向导“意图分类 → 核心词 → 监测问题”的三层结构，使其可直接映射监测问题步骤的表格：

- `POST /api/geo-monitoring/ai/questions:generate`
- `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`

本次不新增 `intent_groups`，不保留根级 `questions`，也不兼容旧的 `groups` 响应结构。

## 最终响应契约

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
              {
                "sequence": 1,
                "prompt_text": "杭州有哪些值得推荐的文旅演艺项目？"
              }
            ]
          }
        ]
      }
    ]
  }
}
```

### 字段约束

| 层级 | 字段 | 类型 | 约束与语义 |
| --- | --- | --- | --- |
| `data` | `generation_method` | string | 维持现有取值：`llm` 或 `rule_fallback`。 |
| `data.groups[]` | `prompt_type` | string | 现有五类意图编码之一。相同编码在整个响应中只出现一次。 |
| `data.groups[]` | `prompt_type_label` | string | 对应意图的中文展示名，复用现有 Prompt 意图类型字典。 |
| `data.groups[].core_keywords[]` | `core_keyword` | string | 核心词；本接口所有生成路径均保证非空。相同 `prompt_type` 下相同核心词只出现一次。 |
| `questions[]` | `sequence` | integer | 在同一 `prompt_type + core_keyword` 内从 1 开始连续编号。 |
| `questions[]` | `prompt_text` | string | 监测问题正文。 |

`prompt_type` 和 `core_keyword` 由其父层表达，问题项不重复返回这两个字段。前端保存时按树遍历，将父层字段补回现有 `ai_questions[]` 项即可。

## 响应转换设计

LLM 和规则兜底内部仍生成现有的标准中间结果：每个问题至少具有 `prompt_text`、`prompt_type` 与 `core_keyword`。不改变 Prompt 模板、LLM 输出 Schema、词库抽样和规则模板。

服务层在生成成功或规则兜底后，执行唯一的响应组装函数：

1. 按 Prompt 意图类型字典的既有顺序建立外层 `groups`；没有问题的意图不输出。
2. 在每个意图内，按核心词首次出现顺序建立 `core_keywords`。
3. 保留同一意图和核心词下的原始问题顺序，并从 1 生成 `sequence`。
4. 通过既有元数据映射生成 `prompt_type_label`，避免复制意图中文名称。

因此，一个 `prompt_type` 只对应一个 `groups`；同一意图下多个核心词收敛到该组的 `core_keywords[]`。`question_mode=core_keyword` 仍只出现传入的一个核心词，但其问题可因不同 `prompt_type` 分布到多个意图组。

## 边界与兼容性

- 这是对 `groups` 的破坏性替换：旧的 `groups[].core_keyword`、`groups[].questions[]` 及 `groups[].prompt_type` 的旧含义不再返回。
- 不返回根级 `questions`。现有 API 文档对此字段的描述与真实实现不一致，实施时一并删除。
- `question_mode=brand` 的规则兜底继续使用行业作为核心词；不再输出文档中已过时的 `null` 描述。
- 两个路由必须调用同一服务转换函数，保证响应完全一致。

## 测试与验收

1. 全局接口在规则兜底时返回五个意图组，每个组有中文标签、一个行业核心词及连续编号的问题。
2. LLM 返回多个核心词和多个意图时，相同 `prompt_type` 必须合并为一个组；同一组内核心词去重并保持首次出现顺序。
3. `question_mode=core_keyword` 的所有输出核心词都等于请求中的 `core_keyword`，且问题按意图聚合。
4. 项目域接口返回相同结构；`/api/v1/geo-monitoring` 兼容前缀同样覆盖。
5. API 文档只描述新 `groups` 结构，且不再出现根级 `questions`、旧分组语义或规则兜底核心词为 `null` 的说法。
