# Answers / Conversations 切换至 eligible Observation

- 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

Task 16：答案详情 / 运行答案列表 / AI 对话记录主表与问题下回答详情，从 Answer/QueryTask 切到同一 `ObservationScope` 下的 eligible `Observation`（`all_valid`：`status=success` 且 `is_valid=true`）。

## 契约变化

### 答案

| 接口 | 变化 |
| --- | --- |
| `GET /answers/{answer_id}` | `answer_id` 必须为 12 位 Observation ID（`100000000000..999999999999`）；响应新增兼容字段 `answer_id`（与 `id` 同值）；读 Observation 子事实 |
| `GET /answers?answer_ids=` | 同上；批量批量加载 citations / brands，禁止 lazy N+1 |
| `GET /runs/{run_id}/answers` | 显式 Run 必须 eligible（否则 `40910` 未就绪）；仅返回 all_valid Observation |

- `task_id` 在 Observation 读路径可为 `null`。
- `brand_results[].brand_identity_id` 仅 Provider-only 品牌返回；配置品牌保持 `null`。

### 对话记录

| 接口 | 变化 |
| --- | --- |
| `GET /projects/{id}/conversation-questions` | 读 eligible Observation；`answer_id` 为 12 位 ID；运行中 / 完整性未通过 Run 不进入；显式未就绪 Run → `40910` |
| `GET /.../conversation-questions/{prompt_id}/answers` | 同上；批量加载推理 / 搜索词 / 截图 / 引用 / 品牌排名 |
| `GET /.../conversation-questions/export` | 与列表同源 Observation 范围 |

- 会话样本池与 Metric Engine `all_valid` 对齐。
- `evaluation-tags` 本任务未切换（仍 AnalysisScope + 旧短语路径）。

## 原型影响

- 「查看回答」继续用 `answer_id` 调答案详情；需使用 12 位 Observation ID。
- 对话主表字段名不变；数据源改为 Observation。

## 测试

- Observation 回归：`test_answer_id_*`、`test_conversations_match_all_valid_scope`、`test_conversation_*_observation*` / batch query_count
- Fix1 补测：`test_conversation_observation_filter_combo`、`test_conversation_observation_period_data_scope_and_export`、`test_conversation_observation_contains_brand_envelope`、`test_conversation_observation_brand_identity_provider_only`
- 旧 Answer/QueryTask 种子用例已窄化 skip，并指向上述替换

## 生命周期 / 配置

- 无 migration；测试与运行需 `ID_SEGMENT_NAMESPACE=12`；未改总 API 文档。
