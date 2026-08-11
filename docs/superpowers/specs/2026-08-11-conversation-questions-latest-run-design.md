# AI 对话记录默认最新 Run 与时间筛选设计

## 1. 背景与目标

接口 `GET /api/geo-monitoring/projects/{project_id}/conversation-questions` 当前在未传 `run_id`、`start_at`、`end_at` 时，绕过统一范围解析，直接返回项目全部历史有效 Observation 回答。该默认值会使 AI 对话记录页混合多个监测批次，和“查看当前一次监测结果”的页面预期不一致。

本次目标：

1. 未传 `run_id` 且未传时间边界时，只返回项目**最新一条合格监测 Run**的对话记录。
2. 保持显式 `run_id` 的单 Run 查询行为不变。
3. 明确并回归保护 `start_at` / `end_at` 时间筛选；无 `run_id` 的时间范围返回窗口内的兼容合格 Run 集合。
4. 复用既有 Observation 范围、合格性、缓存和 `data_scope` 机制，不新增平行查询逻辑。

## 2. 现状核查

- 路由 `backend/app/geo_monitoring/api/conversations.py::list_conversation_questions` 已声明并下传 `start_at`、`end_at`；时间参数不是缺失的 API 入参。
- 该路由仅在“无 Run、无时间”时走全历史特殊分支；其他路径已通过 `resolve_reader_scope()` 和 `_build_conversation_questions_from_scope()` 查询。
- `resolve_reader_scope()` 在无 Run、无时间时默认启用 `latest_snapshot`，可复用来选取最新合格 Run。
- 现有总文档把无 Run 的期间查询记为 `daily_latest`，但当前真实 Observation 代码与有效回归测试的 `data_scope.mode` 为 `compatible_cohort`。本设计以当前代码与测试为准，并在后续文档集成中修正该不一致。

## 3. 范围

### 3.1 本次范围

- 主表接口 `/projects/{project_id}/conversation-questions` 的默认 Run 选择。
- 主表接口的时间边界契约、测试和变更记录。
- 默认响应中已有 `run_id`、`data_scope` 字段的值变化。

### 3.2 非范围

- `.../conversation-questions/{prompt_id}/answers` 的默认全历史语义。
- `.../conversation-questions/export` 的默认全历史语义。
- 数据库模型、迁移、配置、采集生命周期和部署配置。
- 新增“全历史模式”参数或前端页面功能。

详情页应继续使用主表行的 `items[].run_id` 显式调用 answers 接口，以与主表当前 Run 对齐。

## 4. API 契约

请求参数与响应 schema 均不新增字段。`run_id`、`start_at`、`end_at`、`platform_codes`、`keyword`、`prompt_ids`、分页参数继续沿用现有命名与校验。

| 条件 | Run 选择及回答筛选 | `data_scope.mode` | 顶层 `data.run_id` |
| --- | --- | --- | --- |
| 传 `run_id`，无时间或有时间 | 指定 Run；有时间时再按 `Observation.collected_at` 裁剪回答 | `single_run` | 指定 Run ID |
| 不传 `run_id`，传任一时间边界 | 选取时间窗内的兼容合格 Run 集合，并返回集合内回答 | `compatible_cohort` | scope anchor Run ID；无命中为 `null` |
| 不传 `run_id`，不传时间边界 | 仅选择项目最新合格 Run | `latest_run` | 最新 Run ID；无合格 Run 为 `null` |

### 4.1 最新合格 Run

不自行编写 SQL 查询“最新 Run”，而是复用 ObservationScope 的 eligible 规则：排除运行中、完整性未通过、与锚点事实版本不兼容的 Run；无时间边界时锚点还必须属于当前事实 schema 版本。候选按 `(completed_at, id)` 取最大值，确保完成时间相同也有稳定结果。

### 4.2 时间筛选

- `start_at`、`end_at` 均可单独传入，格式为 ISO8601 datetime。
- 无 `run_id` 时，统一范围解析器按项目时区归一化边界，再在窗口中选择兼容的合格 Run；这不是“全历史回答按采集时间过滤”。
- 传 `run_id` 时，Run 范围固定，再由现有 Observation 查询按 `collected_at` 过滤。
- 时间窗内无合格 Run 时返回 `200` 空分页结果及对应 `data_scope`，不得回退到项目最新或其他历史 Run。
- 非法 datetime 由 FastAPI 参数校验拒绝；开始时间晚于结束时间复用范围解析器的既有业务校验。

### 4.3 兼容性

这是默认结果集的有意契约变更：原先不带范围的客户端会由“全历史”变为“最新 Run”。需要查看特定历史批次的调用方应显式传 `run_id`；需要查看期间数据的调用方应传时间边界并读取 `data_scope`。不提供隐式回退或新的全历史开关。

## 5. 实现设计

### 5.1 路由统一范围解析

修改 `backend/app/geo_monitoring/api/conversations.py::list_conversation_questions`：

1. 删除无 `run_id`、无时间时直接以 `scope=None` 调用 builder 的全历史特殊分支。
2. 所有请求均调用 `resolve_reader_scope()`。默认分支使用 `latest_snapshot=True`（或省略该形参并采用 resolver 的同等默认规则）；显式 Run 与时间范围不启用 latest snapshot。
3. 将返回的 `scope` 交给既有 `cache_aside_get_or_build()`，再由 `_build_conversation_questions_from_scope()` 生成唯一的 DB 查询结果。
4. 保持 `request_start_at`、`request_end_at`、平台、关键词、问题 ID、分页参数原样传递，确保筛选只在已选 Run 范围中执行。

不修改 `ConversationQuestionsOut`：其已有 `run_id: int | None` 和 `data_scope: AnalysisDataScopeRead | None` 足以表达新默认值。

### 5.2 缓存与预热

现有 canonical 参数保持 `page=1`、`page_size=10`、`shape=answer_row_v1`。缓存键由 scope 的选择指纹隔离；默认路径改为最新 Run 后使用新的 latest-run scope，不会命中此前的全历史响应。缓存预热 Actor 已调用同一 `_build_conversation_questions_from_scope()`，不需新增缓存格式、清理动作或预热分支。

## 6. 测试设计

在 `backend/tests/geo_monitoring/test_conversations_api.py` 使用当前有效的 Observation fixture / seed 新增或调整测试。业务变更遵循 Red-Green：先写出默认请求仅返回最新 Run 的断言，确认旧实现仍返回多 Run 而失败，再修改路由。

| 测试场景 | 断言 |
| --- | --- |
| 默认存在多个合格 Run | 仅返回最新 Run 的 Observation；顶层 `run_id` 正确；`data_scope.mode=latest_run` |
| 最新记录不合格 | 运行中、完整性失败、事实版本不匹配的 Run 均被跳过 |
| 无合格 Run | `200`、`items=[]`、`total=0`、latest-run scope；不回退到历史脏数据 |
| 显式 `run_id` | 指定历史 Run 的结果与现有行为一致 |
| 无 Run 的双边与单边时间窗 | 仅返回窗口内兼容 Run；`mode=compatible_cohort`；窗外 Run 不出现 |
| 时间窗无命中 | 空结果，不回退到最新 Run |
| `run_id` 加时间窗 | 仅保留该 Run 内 `collected_at` 落入范围的 Observation |
| 组合筛选 | `platform_codes`、`keyword`、`prompt_ids`、分页均只作用于选定 scope |
| 缓存回归 | 默认在线查询与预热使用相同 latest-run scope，且不调用公共 API wrapper |

建议执行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analytics_cache.py
```

## 7. 文档与发布

功能分支新增 `docs/change-notes/2026-08-11-conversation-questions-default-latest-run.md`，记录：默认 scope 由全历史改为 latest-run、时间范围的 compatible-cohort 口径、前端需读取 `data_scope` / 行内 `run_id`，以及测试结果。

仅在 `test` 或指定文档集成分支同步以下总文档：

- `docs/API接口文档.md`：替换默认全历史说明，并修正期间模式为 `compatible_cohort`。
- `docs/原型功能_API映射整合精简版.md`：更新 AI 对话记录页默认加载与时间范围交互说明。
- `docs/change-notes/_integration-log.md`：记录两份总文档的同步结果。

无需修改 README、采集生命周期、配置、部署文档或数据库迁移。

## 8. 验收标准

1. 默认请求绝不跨 Run 返回对话记录，且返回 latest-run 的 `data_scope` 与 Run ID。
2. 显式 Run、无 Run 期间、显式 Run 加时间窗三种语义相互独立且无错误回退。
3. 前端可通过顶层 `run_id` 和 `data_scope` 识别实际数据范围，并用行内 Run ID 拉取一致的详情。
4. 主表专项测试与分析缓存专项测试均通过；变更记录完整且总文档在集成分支同步。
