# 分析范围筛选项改为意图整树出参

## 变更摘要

`GET /projects/{project_id}/analysis-filter-options` 由「扁平 core_keywords + prompts + 服务端按意图/核心词过滤」改为一次返回创建项目时配置的 **意图 → 核心词 → 监测问题** 整树，供前端本地级联；主查询仍只认 `prompt_ids`。

## 契约变化

### `GET .../analysis-filter-options`

- **移除 Query**：`prompt_type`、`core_keyword_ids`（传入亦忽略，不再过滤）。
- **新 `data` 形状**：

```json
{
  "intents": [
    {
      "prompt_type": "category_recommendation",
      "prompt_type_label": "品类推荐",
      "core_keywords": [
        {
          "id": 4,
          "keyword": "杭州旅游景点推荐",
          "prompts": [
            {"id": 101, "prompt_text": "去杭州旅游，哪些是必去的景点？"}
          ]
        }
      ]
    }
  ]
}
```

- 数据范围：当前项目 **active（无则 draft）** Prompt 集中 `enabled` 且未删除的问题。
- 存储层历史别名（如 `recommendation`）归并到字典意图 `code`（如 `category_recommendation`）。
- 无核心词绑定或核心词已删除的问题：挂在对应意图下 `id/keyword = null` 的节点。
- 已禁用（`enabled=false`）问题不进入树。
- 空项目 / 无 Prompt 集：`{"intents": []}`。
- 响应 schema：`AnalysisFilterOptionsOut`（`response_model` 已挂载）。

### 前端用法

1. 进入分析页调一次本接口，本地缓存整树。
2. 意图 / 核心词 / 问题下拉前端联动过滤。
3. 查大盘 / 对话 / 信源时，把选中问题的 `prompts[].id` 展开为 `prompt_ids`（「全部」则展开当前可见全部 id；都不选则不传）。

字段为仓库惯例 snake_case（非 camelCase）；展示「品类推荐类」可由前端在 `prompt_type_label` 后追加「类」。

## 测试

- `backend/tests/geo_monitoring/test_analysis_filter_options_api.py`

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md`
- `docs/原型功能_API映射整合精简版.md`
- `docs/change-notes/_integration-log.md`
- 可更新或标注 `page-api-prompt-taxonomy-filters.md` 中选项接口段落已由本 note 覆盖
