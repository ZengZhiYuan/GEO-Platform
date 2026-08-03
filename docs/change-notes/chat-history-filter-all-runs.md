# AI 对话记录：全历史展示与筛选

## 契约变化

合入 `test` 的期间 / `data_scope` 能力后，对话主表与详情的口径如下。

### 请求分流（主表 / answers / export 一致）

| 条件 | 口径 |
| --- | --- |
| 无 `run_id` 且无 `start_at`/`end_at` | **全历史**：一行 = `(run_id × prompt_id)`；顶层 `data.run_id = null`；不附 `data_scope`（或为 `null`） |
| 无 `run_id` 但有时间范围 | **`daily_latest` 期间**：按 prompt 跨所选 Run 汇总；附 `data_scope`；顶层 `run_id` 为 anchor |
| 传 `run_id` | **单 Run**；有时间时按 `Answer.collected_at` 裁剪；附 `data_scope.mode = single_run` |

平台 / 关键词筛选：

- 全历史路径：在全项目历史回答上过滤
- 期间 / 单 Run 路径：在 scope 选定的 Run 集合上过滤

### `GET .../conversation-questions`

| 项 | 行为 |
| --- | --- |
| 排序（全历史） | `conversation_at` 倒序，再 `run_id` 倒序、`prompt_id` 升序 |
| `items[].run_id` | 行所属运行（全历史为真实 run；期间汇总行为 anchor run） |

### `GET .../conversation-questions/{prompt_id}/answers`

- 全历史：顶层 `run_id = null`；`items[].run_id` / `items[].run_no` 标识所属运行
- 期间：跨选定 Run 的回答；顶层 `run_id` 为 anchor；明细仍带回各答案的 `run_id` / `run_no`
- 出参 schema：`ConversationAnswersOut`（含可选 `data_scope`）

### `GET .../conversation-questions/export`

- 筛选与主表同一分流口径；文件流不带 JSON `data_scope` envelope

### `GET .../evaluation-tags`

- **不**走全历史默认：无 `run_id` 无时间 → `latest_run`；有时间 → `daily_latest`
- 前端展开历史行时请带上主表 / 回答行的 `items[].run_id`

## 原型影响

- AI 对话记录页默认（无 Run、无时间）可见全部历史问题行
- 选择时间范围后切换为期间 `daily_latest` 汇总（与 Dashboard / 其他分析页一致），不是「全历史上按 Answer 时间再筛一遍」
- 平台 / 关键词可在当前口径内筛选
- 查看回答可用 `items[].run_id`；评价标签请显式带 `run_id`

## 测试

- `backend/tests/geo_monitoring/test_conversations_api.py`
  - `test_conversation_questions_lists_all_runs_and_supports_filters`
    - 全历史多 `run_id`、关键词 / 平台筛选、answers 跨 run
    - 有时间无 `run_id` → `daily_latest`（非全历史行结构）
  - 期间用例：`test_conversation_questions_period_*` / export / empty period / single_run 时间窗
  - 回归更新：不传 `run_id` 时顶层 `run_id is None`；明细含 `run_id`
- 回归：`test_conversations_api.py`、`test_evaluation_tags_api.py`、`test_answer_export_api.py`、`test_dashboard_api.py`

## 联调验证（Apifox）

- 环境：`BASE_URL=http://127.0.0.1:8000`，项目 / 问题按本地库选择
- 主表不传 `run_id`、不传时间：顶层 `run_id=null`，多 `items[].run_id`
- answers 不传 `run_id`、不传时间：顶层 `run_id=null`，明细出现多个 `run_id`

## 其他影响

- 生命周期 / README / 配置 / 部署：无额外变更（期间能力来自已合入的 `test`）
- Dashboard `recent_questions` 显式传 `run_id` + 可选 `run_ids`，不受全历史默认影响
- 总文档 `docs/API接口文档.md` 与原型映射由集成分支依据本 change-note 同步（需写清全历史 vs 期间分流，以及 `items[].run_id` / `run_no`）
