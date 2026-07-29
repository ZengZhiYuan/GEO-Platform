# 分析范围：筛选项接口 + 三页 prompt_ids 过滤

## 变更日期

2026-07-28

## 与前一版偏差（重要）

此前曾在对话/信源主接口同时加入 `prompt_type`、`core_keyword_ids`、`prompt_ids`。按最新需求已调整为：

| 能力 | 最新契约 |
| --- | --- |
| 下拉选项（意图→核心词→问题） | `GET .../analysis-filter-options` 返回整树；前端本地联动（见 `analysis-filter-options-intent-tree.md`） |
| 数据大盘 / 对话记录 / 信源分析主查询 | **仅**新增 `prompt_ids`（数组） |
| 对话/信源导出 | 同主查询，仅 `prompt_ids` |

已移除页面级 `prompt_type` / `core_keyword_ids` 入参（选项级联不再塞进聚合接口）。

## 新增接口

### `GET /api/geo-monitoring/projects/{project_id}/analysis-filter-options`

> **已更新（见 `analysis-filter-options-intent-tree.md`）**：改为一次返回意图→核心词→问题整树，去掉服务端 `prompt_type` / `core_keyword_ids` 过滤；前端本地联动后把选中问题 id 作为 `prompt_ids` 传给三页主接口。

**当前 `data`：**

```json
{
  "intents": [
    {
      "prompt_type": "category_recommendation",
      "prompt_type_label": "品类推荐",
      "core_keywords": [
        {
          "id": 1,
          "keyword": "杭州景点",
          "prompts": [{"id": 10, "prompt_text": "杭州最值得去的景点？"}]
        }
      ]
    }
  ]
}
```

## 修改接口（页面级）

以下接口新增可选 Query `prompt_ids: int[]`（空/未传 = 不过滤）：

- `GET /projects/{project_id}/dashboard/overview`
- `GET /projects/{project_id}/conversation-questions`（及 export）
- `GET /projects/{project_id}/source-analysis`（及 export）

行为：

- 对话 / 信源：按 `Prompt.id` / `Answer.prompt_id` 过滤聚合与导出；cache params 纳入 `prompt_ids`
- 数据大盘：有 `prompt_ids` 和/或 single_run 时间窗时强制 Answer 重算 KPI；**平台卡数值指标与 KPI 同源**（洞察字段仍取锚点 PlatformAnalysis）；`source_preview` / `recent_questions` 同步过滤
- Answer 重算路径下：KPI **不再**用竞品 extended 回填 Answer 口径字段；仅 `comprehensive_rank` 与 `competitor_preview` 仍取竞品（`prompt_ids` 时竞品未按问题过滤）
- `prompt_ids` 会先在 API 层 `normalize`（空数组/`<=0` 视为未传），再在服务层投影到**当前项目**未删除 Prompt；全部非法/跨项目时得到 `[]` 空结果，且二次调用保持空范围不回退全量
- 选项接口已改为整树出参，不再接受/使用 `core_keyword_ids` 服务端过滤（见 `analysis-filter-options-intent-tree.md`）

## 已知未覆盖偏差

- 大盘内 `competitor_preview` 及 `comprehensive_rank` **不**按 `prompt_ids` 过滤（竞品分析由其他同学负责，本轮不改竞品服务）
- 平台卡上的 `top_competitors` / `top_sources` / 洞察文案仍来自锚点 PlatformAnalysis，不随 `prompt_ids` / 时间窗重算
- 选项接口仅覆盖 **active（无则 draft）且 enabled** 的 Prompt 集；历史版本 / 已禁用问题不会出现在下拉里（需前端用当前选项展开 `prompt_ids`）
- `type-trends` / answers / evaluation-tags / competitor-analysis 本轮不加 `prompt_ids`

## 测试

- `test_analysis_filter_options_api.py`（整树、禁用排除、无核心词 null 节点）
- `test_conversations_api.py`：`prompt_ids` 过滤 / export / 非法 ID
- `test_source_analysis_api.py`：`prompt_ids` 过滤 / export / 非法 ID
- `test_dashboard_api.py`：`prompt_ids` 过滤、时间窗平台卡同源、竞品 extended 不回填（`prompt_ids` / 时间窗）
- `test_metadata_api.py`：`expand_prompt_type_compatible_values`

## 需同步的文档

- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`（集成阶段）
