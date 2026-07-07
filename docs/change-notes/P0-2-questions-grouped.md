# P0-2 AI 问题生成按核心词分组 变更片段

- 分支：`feat/geo-agent-analysis`
- 涉及接口：`POST /api/geo-monitoring/ai/questions:generate`、`POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate`（含 `/api/v1/geo-monitoring` 兼容前缀）

## 入参变更（Breaking）

- `limit` 语义由「问题总数」改为「**每个核心词的问题数**」，默认仍为 5。
- `limit` 上限由 50 收窄为 **10**；传入 `limit > 10` 返回 422。
- 其余入参（`brand_name / region / industry / competitors / is_use_model`）不变。

## 响应变更

新增 `groups` 字段，保留扁平 `questions`（向后兼容）：

```json
{
  "questions": [{"prompt_text": "...", "prompt_type": "...", "core_keyword": "..."}],
  "groups": [
    {"core_keyword": "千古情", "prompt_type": null, "questions": [...]},
    {"core_keyword": null, "prompt_type": "brand_sentiment", "questions": [...]}
  ],
  "generation_method": "llm | rule_fallback"
}
```

- LLM 模式：`groups` 按词库核心词分组，每项 `core_keyword` 有值、`prompt_type` 为 `null`。
- 规则兜底：`groups` 按 5 种 `prompt_type` 分组，每项 `core_keyword` 为 `null`、`prompt_type` 有值。
- 默认总问题数：LLM 模式最多 5 核心词 × `limit` = 最多 25（`limit=5` 时）。

## 影响范围

- `docs/API测试文档.md`：需同步该接口的入参上限、`groups` 字段与示例。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由集成阶段统一更新，本分支不直接修改。
