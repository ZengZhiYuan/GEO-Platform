# 批量答案详情

## 变更摘要

新增 `GET /api/geo-monitoring/answers?answer_ids=...`，一次返回多条 `AnswerDetailRead`；保留原 `GET /answers/{answer_id}`。

## 契约变化

### 新增 `GET /api/geo-monitoring/answers`

- **入参**：`answer_ids` 必填，重复 query：`?answer_ids=1&answer_ids=2`；至少一个；无上限；每项 `ge=1`（与单条 Path、竞品分析 `prompt_ids` 一致）。
- **去重**：按首次出现顺序去重后返回。
- **出参 `data`**：`{ "items": AnswerDetailRead[] }`（字段与单条详情一致）。
- **部分缺失**：HTTP 200，仅返回存在的项。
- **全部缺失**：业务码 `40400`，消息「答案不存在」。
- **缺参 / 空列表 / 非法 ID（≤0）**：业务码 `422`（项目统一校验信封；HTTP 状态可能仍为 200）。
- **软删答案 / Prompt 不可用**：该 ID 视为未命中并跳过（不拖垮整批）；若跳过后 `items` 为空则仍 `40400`。
- **实现**：答案一次 `IN` + selectinload；Prompt 一次按 `prompt_id` 批量加载，避免 N+1。

### 未改

- `GET /api/geo-monitoring/answers/{answer_id}` 契约与行为不变。

## 原型影响

- AI 对话记录「查看回答」可一次预取当前行 + 相邻行 `answer_id`，减少往返。

## 测试

- `backend/tests/geo_monitoring/test_answer_export_api.py`（`test_batch_answer_detail_*`）
  - 有序 / 去重 / 部分缺失 / 全缺失 / 缺参 422 / 非法 ID（≤0）422
  - 软删答案跳过、单条 Prompt 不可用跳过、全部 Prompt 不可用 → 40400
  - citations 预加载
- 单条详情回归：`test_answer_detail_*`、`test_collection_contract.py::test_answer_detail_endpoint_returns_citations_and_brand_results`

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md` §13.2（旁增批量小节）
- `docs/原型功能_API映射整合精简版.md`（对话记录「查看回答」路径）
- `docs/change-notes/_integration-log.md`
