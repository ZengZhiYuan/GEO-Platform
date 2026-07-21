# 引用信源类型增加中文展示名 `source_type_name`

- 分支：`dev-fix/fqm-citation-source-type-name`（基于 `origin/test` @ `f73336a`）
- 影响接口：
  - `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers`
  - `GET /api/geo-monitoring/answers/{answer_id}`（及复用 `CitationRead` 的答案详情）

## 需求说明

`citations[].source_type` 为信源类型**枚举编码**；接口出参新增 `source_type_name`，返回该编码对应的**枚举中文描述**。不删除、不改名既有 `source_type`。

## 响应变更

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `source_type` | `str \| null` | 枚举编码（如 `ota_travel`），保持不变 |
| `source_type_name` | `str \| null` | 枚举中文描述；仅当 `source_type` 有值时由 `resolve_display_source_type` / `GET /source-types` 字典填充，否则为 `null` |

示例：

| `source_type`（编码） | `source_type_name`（中文描述） |
| --- | --- |
| `ota_travel` | `OTA/旅行平台` |
| `web`（历史存储值） | `新闻/行业媒体` |
| `null` / 空 | `null` |

不新增数据库字段；展示映射与信源分析的 `source_type_label` 同源。

## 原型影响

对话记录「引用来源」标签可直接展示 `source_type_name`，无需前端自行维护 code→中文映射。

## 相关测试

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_metadata_api.py::test_citation_read_fills_source_type_name_from_display_dictionary `
  backend\tests\geo_monitoring\test_conversations_api.py::test_conversation_question_answers_detail `
  backend\tests\geo_monitoring\test_collection_contract.py::test_answer_detail_endpoint_returns_citations_and_brand_results
```
