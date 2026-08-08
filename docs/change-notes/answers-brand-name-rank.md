# 答案详情 brand_results 补充品牌名与名次

## 变更摘要

`GET /api/geo-monitoring/answers/{answer_id}`（单条）与 `GET /api/geo-monitoring/answers?answer_ids=...`（批量）的 `AnswerDetailRead.brand_results[]` **新增**两个字段：

- `brand_name`：品牌展示名，取自 Run 冻结的 `RunBrandScope.display_name_snapshot`（配置品牌为目标/竞品本名，Provider-only 品牌为 provider 返回名）。
- `rank`：该品牌在该回答中的名次，取自 canonical `ObservationBrand.rank_no`（molizhishu 为 provider 有效名次 `effective_rank`；本地来源为按 `first_position` 排序的相对名次；无排名时为 `null`）。

不删除、不改名既有字段：`first_position` 仍是品牌词在回答文本中首次出现的**字符位置**，语义不变。

## 背景与口径

此前 `brand_results[]` 只有 `first_position`（字符位置），前端拿到后容易把它当名次使用；且缺少 `brand_name`，Provider-only 品牌（无 `brand_id`）连名称都取不到。项目既有口径（`M-provider-brand-rankings.md`、`conversation-answer-brand-rank.md`、§16.2 `ConversationAnswerBrandResultRead`）已确立"品牌排名业务指标只读 canonical `rank_no`"，本次将答案详情端点对齐该口径，仅按用户要求提供 `brand_name` 与 `rank` 两个字段（未加 `rank_source` / `rank_source_detail` / `rank_conflict`）。

## 契约变化

`brand_results[]` 新增字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brand_name` | string/null | 品牌展示名（`RunBrandScope.display_name_snapshot` 快照） |
| `rank` | integer/null | 该品牌在该回答中的名次（canonical `ObservationBrand.rank_no`）；无法计算时为 `null` |

## 测试

- `backend/tests/geo_monitoring/test_collection_contract.py::test_answer_id_round_trips_as_json_integer`：断言 `brand_name == "杭州宋城"`、`rank == 1`、`first_position` 仍为字符位置（0）。
- 回归：`test_collection_contract.py`（32 passed）、`test_conversations_api.py` / `test_answer_export_api.py`（32 passed）。

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md` §2.11 `brand_results[]` 字段表（补 `brand_name`、`rank`）
- `docs/change-notes/_integration-log.md`
