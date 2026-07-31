# competitor-analysis：core_keyword 增加 valid_question_list

**分支：** `dev-fix/wzx-trends-overall-scalar-realtime`

## 1. 契约变化

`GET /api/geo-monitoring/competitor-analysis` 在 `result_level=core_keyword` 时，每个 `items[]` 增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `valid_question_list` | `int[]` | 本行自然样本池中至少 1 条有效回答的 `prompt_id`；组内按 `Prompt.sort_order` → `prompt_id` 排序 |

- **仅** core_keyword 模式的每个 item 返回；`result_level=prompt` 的顶层与 items **均不返回**该字段。
- 与 `valid_answer_count` 同池：自然样本（`contains_brand is False` 的有效回答）。
- 自然池为空时为 `[]`。
- 响应 **不**新增 `contains_brand` 字段。
- 指标计算口径不变：`mention_rate` / topN / `comprehensive_rank` 仍仅用自然样本池；自然为空时 value 仍为 `null`。

示例：

```json
{
  "result_level": "core_keyword",
  "items": [
    {
      "prompt_type": "brand_sentiment",
      "prompt_type_label": "品牌情绪",
      "core_keyword_id": 20,
      "core_keyword": "宋城千古情评价",
      "valid_answer_count": 10,
      "valid_question_list": [12, 18],
      "brands": []
    }
  ]
}
```

## 2. 原型影响

- 竞品分析核心词表格可展示该行参与自然指标计算的问题 ID 列表，便于下钻。

## 3. 测试

`backend/tests/geo_monitoring/test_competitor_metric_api.py`：

- `test_core_keyword_valid_question_list_uses_organic_prompt_ids`

## 4. 其它

- 无 migration / 配置 / 部署 / 采集协议变化。
- 总文档本功能分支不直接改；集成阶段按本 change-note 同步。
