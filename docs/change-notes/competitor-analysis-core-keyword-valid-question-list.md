# competitor-analysis：core_keyword 增加 valid_question_list；brands 按 value 排序

**分支：** `dev-fix/wzx-trends-overall-scalar-realtime`

## 1. 契约变化

### 1.1 `valid_question_list`（仅 `result_level=core_keyword`）

`GET /api/geo-monitoring/competitor-analysis` 在 `result_level=core_keyword` 时，每个 `items[]` 增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `valid_question_list` | `int[]` | 请求 `prompt_ids` 中落入该 `(prompt_type, core_keyword_id)` 组的**全部** `prompt_id`；组内按 `Prompt.sort_order` → `prompt_id` 排序 |

- **仅** core_keyword 模式的每个 item 返回；`result_level=prompt` 的顶层与 items **均不返回**该字段。
- **与自然样本池无关**：不因 `contains_brand=true`、无回答或平台过滤后无自然样本而剔除；全品牌导向时列表仍为该组请求内全部 prompt。
- **不反查**核心词下未传入的 Prompt；只反映本次请求实际传入且归入该组的问题。
- 响应 **不**新增 `contains_brand` 字段。
- **指标计算口径不变**：`valid_answer_count` / `mention_rate` / topN / `comprehensive_rank` 仍仅用自然样本池；自然为空时 value 仍为 `null`，可与非空 `valid_question_list` 并存。

### 1.2 `brands[]` 排序（core_keyword 与 prompt 明细行共用）

每个 `items[]` 的 `brands[]` 排序规则：

1. **目标品牌**（`brand_type=target`）固定**第一位**；
2. **竞品**（`brand_type=competitor`）按 `value`：
   - 比率类（decimal 字符串）：**降序**（大者在前）；
   - `comprehensive_rank`（整数名次）：**升序**（小者在前，名次更好）；
   - `value=null` 置后；
3. 并列时按 `brand_id` 升序。

示例（比率）：目标固定首位，竞品 `0.8000 → 0.5000 → 0.2000`。

## 2. 原型影响

- 竞品分析核心词表格可展示该行请求范围内的问题 ID 列表，便于下钻（含全品牌导向核心词）。
- 品牌列/横向对比默认按表现排序，目标品牌始终置顶。

## 3. 测试

`backend/tests/geo_monitoring/test_competitor_metric_api.py`：

- `test_core_keyword_valid_question_list_includes_all_group_prompt_ids`
- `test_core_keyword_valid_question_list_when_all_brand_directed`
- `test_competitor_metric_brands_sorted_target_first_then_value_desc`

## 4. 其它

- 无 migration / 配置 / 部署 / 采集协议变化。
- 总文档本功能分支不直接改；集成阶段按本 change-note 同步。
