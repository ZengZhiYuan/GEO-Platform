# 对话回答 brand_results 补充品牌排名

- 分支：`feat/geo-page-analytics`
- 修改接口：`GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers`

## 响应变更

`data.items[].brand_results[]` 在既有字段（`brand_id` / `brand_name` / `is_mentioned` / `mention_count` / `first_position` / `sentiment`）基础上**新增**以下字段；不删除、不改名既有字段：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `rank` | `int \| null` | 该品牌在该回答中的排名 |
| `rank_source` | `str \| null` | 排名口径：`molizhishu` 或 `local`；无法计算时为 `null` |
| `rank_source_detail` | `str \| null` | molizhishu 时为 provider `effective_rank_source`；local 时为 `"first_position"`；无排名时为 `null` |
| `rank_conflict` | `bool \| null` | 仅 molizhishu provider 排名冲突信息；local / 无排名时为 `null` |

仍只返回 `is_mentioned=true` 的品牌结果。

## 排名口径

1. **`collection_source=molizhishu`**
   - 按 `answer_id + brand_id` 读取已 eager load 的 `answer.provider_brand_rankings`
   - `rank` = `effective_rank`
   - `rank_source` = `"molizhishu"`
   - `rank_source_detail` = `effective_rank_source`
   - `rank_conflict` = `rank_conflict`
   - 未命中行或 `effective_rank` 为空时，四个排名字段均为 `null`

2. **非 molizhishu（local）**
   - 对同一回答中 `is_mentioned=true` 且 `first_position` 非空的品牌，按 `first_position` 升序（同分再按 `brand_id`）计算从 1 开始的相对排名
   - `rank_source` = `"local"`
   - `rank_source_detail` = `"first_position"`
   - `rank_conflict` = `null`
   - `first_position` 为空或无法计算时，`rank` 及相关字段为 `null`，不影响既有字段

不新增数据库表或字段；复用 `geo_answer_brand_result` 与 `geo_answer_provider_brand_ranking`。查询侧为 `_load_prompt_answers_page` 补齐 `selectinload(Answer.provider_brand_rankings)`，避免 N+1。

## 相关测试

```powershell
backend\.venv\Scripts\python.exe -m pytest backend/tests/geo_monitoring/test_conversations_api.py -v
```

覆盖用例：

- `test_conversation_answer_brand_results_molizhishu_rank`
- `test_conversation_answer_brand_results_local_rank_by_first_position`
- `test_conversation_answer_brand_results_rank_null_when_unavailable`

结果：`14 passed`。

## 其他文档影响

- 采集任务生命周期：无
- README：无
- `.env.example`：无
- 部署文档：无
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由集成阶段统一同步，本分支不直接修改
