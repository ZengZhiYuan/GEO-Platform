# 答案详情补意图中文标签

## 变更摘要

`GET /api/geo-monitoring/answers/{answer_id}` 与 `GET /api/geo-monitoring/answers?answer_ids=...` 的 `AnswerDetailRead` 增加 `prompt_type_label`，与对话详情 / 主表意图字典一致。

## 契约变化

### `GET /answers/{answer_id}`、`GET /answers?answer_ids=...`

- **`prompt_type_label`**（新增，string）：由 `metadata.resolve_prompt_type_label(prompt_type)` 生成；未知 code 回退为原 `prompt_type`。
- **未改**：`prompt_type` 及其余既有字段；批量去重 / 404 语义不变。

### 前端展示

| 字段 | 展示 |
| --- | --- |
| `prompt_type_label` | 意图中文名（如「品牌推荐」「品类推荐」） |
| `prompt_type` | 存储 code，勿直接展示 |

## 原型影响

- 「查看回答」/ 按 `answer_id` 拉详情时，侧栏意图应绑 `prompt_type_label`。
- 若管理端仍走非 GEO 的 `question-answers`，本改动不会自动覆盖，需前端改调本接口或由 BFF 转发。

## 测试

- `test_answer_export_api.py::test_answer_detail_includes_prompt_and_metadata`（历史 code：`brand_recommendation` →「品牌推荐」）
- `test_answer_export_api.py::test_batch_answer_detail_returns_items_in_request_order`（现行字典：`category_recommendation` →「品类推荐」）
- `test_collection_contract.py::test_answer_detail_endpoint_returns_citations_and_brand_results`（默认 `generic` →「品类情绪」）

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md` 答案详情 / 批量详情 `AnswerDetailRead` 字段
- `docs/change-notes/_integration-log.md`
