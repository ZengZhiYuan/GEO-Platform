# 对话详情 answers 补意图中文标签

## 变更摘要

`GET /projects/{project_id}/conversation-questions/{prompt_id}/answers` 的 `items[]` 补齐 `prompt_type_label`，与主表 `conversation-questions` 及 Prompt 意图字典一致，供 AI 对话详情侧栏直接展示中文意图（如「品类推荐」）。

## 契约变化

### `GET .../conversation-questions/{prompt_id}/answers`

- **`items[].prompt_type_label`**（新增，string）：由 `metadata.resolve_prompt_type_label(prompt_type)` 生成；未知 code 回退为原 `prompt_type` 字符串。
- **未改**：`prompt_type` 及其余既有字段。

### 前端展示映射（建议）

| 字段 | 展示 |
| --- | --- |
| `prompt_type_label` | 意图中文名（如「品类推荐」）；可按产品文案追加「类」 |

## 原型影响

- AI 对话详情侧栏「意图」应绑定 `prompt_type_label`（勿继续绑 `prompt_type` 英文 code）。
- 本接口不走 analytics cache，无需 bump `shape`。
- 仅后端补字段不够：需部署本改动，且前端改绑字段后，Network / 侧栏才会显示中文意图。

## 测试

- `backend/tests/geo_monitoring/test_conversations_api.py::test_conversation_question_answers_detail`（`brand_recommendation`→「品牌推荐」、`category_explore`→「品类探索」）
- 字典映射回归：`test_metadata_api.py::test_resolve_prompt_type_label_maps_code_and_aliases`（含 `category_recommendation` →「品类推荐」）

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md` §16.2 `items[]`：在 `prompt_text` / `prompt_type` 旁补充 `prompt_type_label`
- `docs/原型功能_API映射整合精简版.md` 对话详情相关行（若有）
- `docs/change-notes/_integration-log.md`
