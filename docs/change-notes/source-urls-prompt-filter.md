# 项目级信源 URL 明细接口支持 prompt_ids 过滤 变更片段

- 分支：`dev-fix/zzy-add_prompt_filter_for_intf_source_urls`
- 涉及接口：`GET /api/geo-monitoring/projects/{project_id}/source-analysis/source-urls`（含 `/api/v1/geo-monitoring` 兼容前缀，由现有 `source_analysis_router` + `build_router` 自动覆盖）
- 归属页面：信源引用分析页站点行 URL 下钻

## 变更原因

信源引用分析主接口 `GET /projects/{project_id}/source-analysis` 支持 `prompt_ids` 筛选，但其 URL 下钻接口 `source-analysis/source-urls` 未接收该参数，导致同一筛选条件下下钻明细与主接口数据口径不一致（主接口按问题过滤后，下钻仍返回全量 URL）。

## 入参变更

| 参数 | 位置 | 类型 | 必填 | 约束 | 说明 |
|------|------|------|------|------|------|
| `prompt_ids` | Query | integer[] | 否 | 可重复 query | 监测问题 Prompt ID 多选；空/未传=不过滤；按 `Observation.prompt_id` 过滤引用并参与 scope 解析 |

`prompt_ids` 口径与 `source-analysis` 主接口完全一致：入参先经 `normalize_id_list` 归一化，再由 `_resolve_source_observation_scope` 中的 `resolve_filtered_prompt_ids` 投影到当前项目有效 Prompt 域；非法/跨项目 Prompt 归一为空结果，不回落全量。

## 响应

无响应结构变化。`urls.items` 仅包含命中 Prompt 的引用；过滤后无引用时 `has_citation_data=false`、`urls.items=[]`、`urls.total=0`。

## 实现说明

- API 层 `backend/app/geo_monitoring/api/source_analysis.py`：`get_project_source_urls` 新增 `prompt_ids` Query 入参并归一化后透传服务层（与主接口写法一致）。
- 服务层 `backend/app/geo_monitoring/services/source_analysis.py`：`get_project_source_urls` 新增 `prompt_ids` 形参并透传给 `_resolve_source_observation_scope`（原实现硬编码 `prompt_ids=None`），过滤链路与主接口同源。
- 其他调用方（如生成域测试）不受影响：新形参可选、默认 `None` 保持原行为。

## 测试

- `backend/tests/geo_monitoring/test_source_analysis_api.py::test_project_source_urls_prompt_ids_filter`（新增）：按 `prompt_ids` 过滤后 URL 明细引用数与主接口站点矩阵一致；过滤到不含该域名的 Prompt 返回空结果。Red-Green TDD：先证明接口忽略 `prompt_ids` 导致断言失败，再做最小实现。
- 相关回归：`test_source_analysis_api.py`（12 passed）、`test_molizhishu_analysis_regression.py`、`backend/tests/geo_generate/skeleton/test_skeleton_citations.py`（调用 `get_project_source_urls`）均通过。

## 生命周期 / README / 配置 / 部署影响

无。接口为查询增强，不改存储结构、无迁移、无新配置。
