# AI 对话记录：全历史展示与筛选

## 契约变化

### `GET /api/geo-monitoring/projects/{project_id}/conversation-questions`

| 项 | 原行为 | 新行为 |
| --- | --- | --- |
| 不传 `run_id` | 默认取最近已分析/终态 run，仅返回该 run 内问题 | 返回项目**全部历史**对话，一行 = `(run_id × prompt_id)` |
| 传 `run_id` | 限定该 run | 不变，仍限定该 run |
| 顶层 `data.run_id` | 实际使用的 run id | 等于请求中的 `run_id` 过滤值；未传时为 `null` |
| `items[].run_id` | 所属 run | 不变，标识该行所属运行 |
| 排序 | 按 `prompt_id` | 按 `conversation_at` 倒序，再 `run_id` 倒序、`prompt_id` 升序 |
| `platform_codes` / `start_at` / `end_at` / `keyword` | 仅在单 run 内过滤 | 在全历史（或指定 run）范围内过滤 |

### `GET .../conversation-questions/{prompt_id}/answers`

- 不传 `run_id`：返回该问题在项目全部历史运行中的回答（可叠加平台/时间筛选）；顶层 `data.run_id` 为 `null`。
- 传 `run_id`：行为与原先一致。
- `items[].run_id`：**新增**，标识该回答所属运行；全历史展开时前端可据此再请求评价标签等需 `run_id` 的接口。
- 排序：按 `collected_at` 倒序，再 `platform_code`、`id`。
- 出参 schema：新增 `ConversationAnswersOut`，接口挂载 `response_model` 校验。

### `GET .../conversation-questions/export`

- 筛选与主表一致；不传 `run_id` 时导出全历史匹配行。

### `GET .../evaluation-tags`

- 暂保持原「不传 `run_id` 则取最近 run」行为；前端展开历史行时请带上 `items[].run_id`。

## 原型影响

- AI 对话记录页默认可见全部历史问题行，不再只显示最近一次监测。
- 时间范围、平台端、关键词筛选可跨多次运行生效。
- 查看回答时可直接使用 `items[].run_id`；评价标签仍建议带主表/回答行的 `run_id`（该接口不传时仍取最近 run）。

## 测试

- `backend/tests/geo_monitoring/test_conversations_api.py`
  - `test_conversation_questions_lists_all_runs_and_supports_filters`
    - 全历史主表排序与多 `run_id`
    - 时间 / 关键词 / 平台筛选
    - answers 不传 `run_id` 跨 run；传 `run_id` 限定单 run；明细含 `items[].run_id`
  - 更新 `test_conversation_questions_aggregate_by_prompt`（不传 `run_id` 时顶层 `run_id is None`）
  - 更新 `test_conversation_question_answers_detail`（顶层 `run_id is None`，明细带回 `run_id`）
- 回归：`test_conversations_api.py`、`test_evaluation_tags_api.py`、`test_answer_export_api.py`

## 联调验证（Apifox）

- 环境：`BASE_URL=http://127.0.0.1:8000`，`projectId=197`，`promptId=2583`
- 主表不传 `run_id`：`code=0`，顶层 `run_id=null`，`total=40`
- answers 不传 `run_id`：`code=0`，顶层 `run_id=null`，明细出现多个 `run_id`（如 66 / 64 / 61）

## 其他影响

- 生命周期 / README / 配置 / 部署：无。
- Dashboard `recent_questions` 显式传 `run_id`，不受默认全历史影响。
- 总文档 `docs/API接口文档.md` §16 与原型映射由集成分支依据本 change-note 同步（需补充 `items[].run_id` 与顶层 `run_id` 可空说明）。
