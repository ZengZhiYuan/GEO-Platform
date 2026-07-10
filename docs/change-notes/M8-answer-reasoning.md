# 回答推理过程独立表变更说明（M8）

## 背景

模力指数 `GET /task/result/{taskId}/{subTaskId}` 响应 `data.reasoningProcess.content` 可能为超长文本。此前推理内容仅散落在 `geo_answer.raw_response_json`（受 `COLLECTION_RAW_RESPONSE_ENABLED` 影响，可能不落库）并在展示层截断，无法可靠获取完整推理。本次新增独立表 `geo_answer_reasoning`，完整存储推理内容，与 `geo_answer` 主表解耦。

## 数据库与模型变化

迁移 `geo_monitoring_0020`（`down_revision = geo_monitoring_0019`）新建表 `geo_answer_reasoning`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint PK | 主键（沿用 BaseModel） |
| `answer_id` | bigint, not null, unique, FK `geo_answer.id` on delete cascade | 一条 answer 最多一条 reasoning（`uq_geo_answer_reasoning_answer`） |
| `provider_name` | varchar(64), nullable | 例如 `molizhishu` |
| `reasoning_summary` | text, nullable | 对应 `data.reasoningProcess.summary`（非空字符串时写入） |
| `reasoning_content` | text, not null | 对应 `data.reasoningProcess.content`，**完整不截断** |
| `created_at` / `updated_at` / `deleted_at` / `is_deleted` / `tenant_id` / `created_by` / `updated_by` | — | 沿用 BaseModel |

新增 ORM `AnswerReasoning`，与 `Answer` 一对一（`Answer.reasoning`，`cascade="all, delete-orphan"`）。

## 采集与分析行为

- 采集期：`MolizhishuAdapter` 从 `data.reasoningProcess.summary` / `.content` 提取（`content` 非空字符串才有效，**不截断**）经 `PlatformAnswer.reasoning_summary` / `reasoning_content` 传递。
- `_write_platform_answer_to_session` 写 `Answer` 成功后，仅当 `reasoning_content` 有值时创建 `AnswerReasoning`（`provider_name=snapshot.collection_source`，模力指数为 `molizhishu`）；仅在新答案分支创建，受 `answer_id` 唯一约束保护避免重复。
- `raw_response_json` 仍保留原始 `reasoningProcess`，但不作为完整推理内容唯一来源（受 `COLLECTION_RAW_RESPONSE_ENABLED` 影响）。
- `raw_response_safe.reasoningProcess.content` 继续按白名单截断展示，**不影响** `geo_answer_reasoning.reasoning_content` 的完整存储。

## 接口影响

- 答案详情 `GET /api/geo-monitoring/answers/{id}`（`AnswerDetailRead`）：
  - 新增 `reasoning_summary`、`reasoning_content`（可空；`reasoning_content` 为完整内容，不截断）。
  - `reasoning_text` 行为调整：有 `geo_answer_reasoning` 记录时优先取 `reasoning_content`（按展示策略截断）；无记录时回退原 `raw_response_json` metadata。
- 会话答案 `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers`（`ConversationAnswerRead`，列表性质）：
  - 新增 `reasoning_summary`（可空）；`reasoning_text` 同样优先取记录（截断）。
  - **不返回** 完整 `reasoning_content`，避免列表响应膨胀。
- 答案列表接口（`AnswerRead`）不变：不返回 `reasoning_content` / `reasoning_summary`。
- 请求字段、错误码无变化；新增字段均向后兼容、可空。

## 文档同步建议

- `docs/API接口文档.md`（总文档）：集成阶段补充 `AnswerDetailRead` 的 `reasoning_summary`/`reasoning_content`、`reasoning_text` 优先级说明，以及会话答案 `items[]` 新增 `reasoning_summary`、列表接口不返回完整推理的口径。功能分支不直接修改总文档。
- `docs/采集任务生命周期说明.md`：已在功能分支同步（6.1 独立推理表说明、6.5 `reasoningProcess` 字段映射）。
- `docs/API测试文档.md`：本分支该文件缺失（既有漂移）；本次新增字段与行为均有单测覆盖（见下）。
- `.env.example` / README / 部署文档：无影响。

## 测试覆盖

- `backend/tests/geo_monitoring/adapters/test_molizhishu.py`：`reasoningProcess.summary`/`content` 映射；`content` 完整保留（>20000 字符不截断）；`content`/`summary` 为空、缺失、非字符串时为 `None`。
- `backend/tests/geo_monitoring/test_molizhishu_collection.py`：采集后 `geo_answer_reasoning` 记录创建（`answer_id` 关联、`provider_name="molizhishu"`、`reasoning_content` 完整不截断）；无 `reasoningProcess.content` 时不创建记录。
- `backend/tests/geo_monitoring/test_answer_export_api.py`：答案详情接口返回完整 `reasoning_content`（不截断）、`reasoning_summary`，`reasoning_text` 优先取记录（截断）。
