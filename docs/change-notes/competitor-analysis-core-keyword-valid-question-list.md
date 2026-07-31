# competitor-analysis：core_keyword 增加 valid_question_list，comprehensive_rank 自然池空时回退品牌导向池

**分支：** `dev-fix/wzx-trends-overall-scalar-realtime`

## 1. 契约变化

### 1.1 `result_level=core_keyword` 新增字段

`GET /api/geo-monitoring/competitor-analysis` 在 `result_level=core_keyword` 时，每个 `items[]` 增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `valid_question_list` | `int[]` | 实际进入本行计算池、且至少 1 条有效回答的 `prompt_id`；组内按 `Prompt.sort_order` → `prompt_id` 排序 |

- **仅** core_keyword 模式的每个 item 返回；`result_level=prompt` 的顶层与 items **均不返回**该字段。
- 响应 **不**新增 `contains_brand` 字段。
- 列表与本行 `valid_answer_count` 使用同一计算池（见下）。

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

### 1.2 `comprehensive_rank` 样本池回退（公开表格）

公开精简表格 `get_competitor_metric_table` / `_build_competitor_metric_from_scope`：

| 指标 | 自然样本池非空 | 自然为空且存在品牌导向有效回答 | 两池皆空 |
| --- | --- | --- | --- |
| `comprehensive_rank` | 仅自然池 | **回退仅品牌导向有效回答池**，可出整数名次 | 各品牌 `value=null`，`valid_answer_count=0` |
| `mention_rate` / `top1_rate` / `top3_rate` / `top10_rate` | 仅自然池 | **不回退**，各品牌 `value=null`，`valid_answer_count=0`，`valid_question_list=[]` | 同左 |

- 混合场景：只要自然有效回答 > 0，**只用自然池**，品牌导向回答不进分母。
- `valid_answer_count` 表示 **实际参与该次计算的分母**（自然池大小或回退池大小）。
- **不**在 competitor-analysis 枚举中增加 `share_of_voice`。
- 内部旧 `get_competitor_analysis` / boards / global-rank / Dashboard / 报告路径 **本次未改**。

## 2. 原型影响

- 竞品分析核心词表格：可展示该行参与计算的问题 ID 列表，便于下钻。
- 全品牌导向核心词：综合排名可出数；提及率 / TopN 仍为空（null）。

## 3. 测试

`backend/tests/geo_monitoring/test_competitor_metric_api.py`：

- `test_core_keyword_valid_question_list_uses_organic_prompt_ids`
- `test_comprehensive_rank_falls_back_to_brand_directed_pool`
- `test_comprehensive_rank_prefers_organic_when_mixed`

全文件回归：`41 passed`。

## 4. 其它

- 无 migration / 配置 / 部署 / 采集协议变化。
- 总文档 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` **本功能分支不直接改**；集成阶段按本 change-note 同步。
