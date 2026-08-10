# 分析阶段 LLM 失败调用日志（geo_llm_call_log）设计

- 日期：2026-08-07
- 状态：已确认（分节评审通过）
- 分支：test

## 1. 背景与问题

分析阶段调用大模型（classify_recommendation / assess_risk / generate_insights /
source_domain_classifier / extract_brand_sentiment_phrases）出现各类报错时，
Run 进入 `partial_success` 或 `failed`，但现有记录无法支撑根因判断：

- `geo_agent_execution`（AgentExecution）只保存**摘要级审计**：`input_snapshot`
  仅含模板 key / request_id / 原始变量，**不保存渲染后的完整 prompt**；
  失败时 `output_json=None`，`AgentLLMFailure.raw_text`（模型原始输出）被直接丢弃
  （见 `nodes.py::_execution_record_from_result`）；
- 错误分类（timeout / rate_limited / network / provider / parse / validation）、
  重试次数、是否做过 repair 修复均无结构化落库；
- `run.result_json.analysis_error` / `run.error_message` 只有摘要文本。

## 2. 目标与非目标

### 目标

- 新增 `geo_llm_call_log` 表：一行 = 一次**失败** LLM 调用，完整记录渲染后
  prompt 与模型原始输出（截断存储）、错误分类、重试与修复元信息。
- 新增后端查询 API，供开发/运维按 run 定位失败原因（前端暂不展示）。
- 采集在 `AgentLLMClient` 失败出口单点完成，覆盖全部分析 LLM 调用点，
  不改动各调用点业务逻辑。

### 非目标

- 不记录成功调用（含 repair 成功）的输入输出。
- 不做前端展示页面。
- 不记录 `UnconfiguredAgentLLMClient`（LLM 未配置）的失败——环境配置问题，
  已由 `run.error_message` 覆盖。
- 不改动 `geo_agent_execution` 结构与语义（其合并执行历史的行为保持原样）。

## 3. 方案决策

| 决策点 | 结论 |
| --- | --- |
| 记录粒度 | 只记失败调用（含重试后的最终失败） |
| 使用方式 | 后端查询 API（前端不做） |
| 存储内容 | 渲染后 prompt 与原始响应**截断存储**（默认上限 20000 字符） |
| 数据存放 | **新建子表 `geo_llm_call_log`**（方案 B），与 AgentExecution 摘要审计互补 |
| 外键 | **不加外键**：`run_id` 仅普通索引列（与 legacy-schema-contract 禁止新增外键约束一致） |
| 写入点 | `AgentLLMClient.generate_structured` 失败出口，注入式 sink 持久化 |

方案对比（供追溯）：

- 方案 A 扩展 `geo_agent_execution` 加列：受唯一键
  `(run_id, agent_code, schema_version, platform_code)` 与 `execution_history`
  合并语义限制，同 agent 多回答的失败详情会被后续调用覆盖丢失，**不可行**。
- 方案 C 结构化 jsonl 日志文件：无法按 run 关联查询，不满足"日志表"目标，不采用。

## 4. 数据模型

表 `geo_llm_call_log`，继承项目 `BaseModel`（自带 id / created_at / updated_at /
is_deleted / deleted_at）。

| 列 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| run_id | BigInteger | 非空，普通索引 | 关联 run；**无外键** |
| agent_code | String(64) | 非空 | 失败 agent |
| platform_code | String(32) | 可空 | 无平台场景（source_domain_classifier）为 NULL |
| template_key | String(64) | 非空 | prompt 模板 key |
| request_id | String(128) | 非空 | 唯一键组成 |
| prompt_version | String(50) | 可空 | |
| error_category | String(20) | 非空 | CheckConstraint：timeout / rate_limited / network / provider / parse / validation |
| error_message | Text | 可空 | 脱敏后的错误消息 |
| rendered_prompt | Text | 可空 | system+user 渲染后正文，按上限截断 |
| raw_response | Text | 可空 | 模型原始输出，按上限截断；provider 类错误为 NULL |
| repair_attempted | Boolean | 默认 False | |
| attempts | Integer | 默认 1 | 含重试的尝试次数 |
| prompt_tokens / completion_tokens | Integer | 可空 | 失败时 provider 可能仍返回 usage |
| started_at / finished_at | DateTime | 可空 | |

约束与索引：

- 唯一约束 `(run_id, request_id)`：同 run 重跑分析时同 request_id 再次失败，
  upsert 覆盖保留最新一次。
- 索引 `run_id`（查询入口按 run 维度）。
- 表级 CheckConstraint `ck_geo_llm_call_log_category`。

## 5. 采集链路

### 5.1 AgentLLMRequest 扩展

`AgentLLMRequest` 增加字段：`run_id: int`、`platform_code: str | None = None`。

4 个调用点同步传入（均在 run 分析上下文内，取值明确）：

| 调用点 | run_id | platform_code |
| --- | --- | --- |
| nodes.py::classify_answers | state["run_id"] | 平台循环变量 |
| nodes.py::generate_insights | state["run_id"] | 平台循环变量 |
| domain_source_types.py::classify_run_source_types | run_id | None |
| brand_sentiment.py::_run_sentiment_job | run_id | job.platform_code |

### 5.2 失败出口采集（llm.py）

在 `AgentLLMClient.generate_structured` 内两处失败出口统一采集：

1. `_call_with_retries` 抛 `AgentLLMError`（timeout / rate_limited / network /
   provider）→ 组装记录 → 调用 sink → 按原契约继续抛出；
2. 返回 `AgentLLMFailure`（parse / validation / repair 失败）→ 组装记录 →
   调用 sink → 返回。

成功路径（含 repair 成功后返回 `AgentLLMResult`）不采集。

错误分类映射（`AgentLLMError.category` 直用；`AgentLLMFailure.error_code`
按下列表映射；`agent_llm_not_configured` 仅来自
`UnconfiguredAgentLLMClient`，不进新表）：

| error_code | error_category |
| --- | --- |
| timeout | timeout |
| rate_limited | rate_limited |
| network | network |
| provider / provider_error | provider |
| parse_failed | parse |
| validation_failed | validation |

### 5.3 记录结构与截断/脱敏

- 新增 dataclass `LLMCallFailureRecord`，字段与表列一一对应。
- `rendered_prompt` / `raw_response` 落库前复用现有 `_truncate_text`，上限
  `LLM_FAILURE_LOG_MAX_CHARS`（默认 20000）；
- `error_message` 沿用 `AgentLLMError` / `AgentLLMFailure` 已有的脱敏；
  `rendered_prompt` / `raw_response` 对 client secrets 做 `sanitize_message`
  兜底。

### 5.4 注入式 sink

- `AgentLLMClient.__init__(..., failure_sink: LLMFailureSink | None = None)`，
  类型 `Callable[[LLMCallFailureRecord], None]`；
- 生产：`DbLLMFailureSink`——自开短会话、独立提交（upsert 语义）；**记录失败
  绝不抛出**，只 `logger.warning`，保证日志写入不影响分析结果与状态机；
- 测试：内存 sink 断言采集内容。

### 5.5 接线

`resolve_agent_llm_client()` 增加 `failure_sink` 参数；worker `analyze_run`
（actor/analysis.py）注入 `DbLLMFailureSink`。`LLM_FAILURE_LOG_ENABLED=False`
时 sink 为空实现（不采集）。

## 6. 查询 API

- `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`
- Query：`page`、`page_size`（≤200）、`platform_code`、`agent_code`、
  `error_category`（均可选）
- 响应：分页 `items` / `total` / `page` / `page_size`；item 字段与表列对齐
  （含 rendered_prompt、raw_response、error_category、repair_attempted、
  attempts、tokens、时间戳）
- 排序：`id desc`
- 鉴权/租户：沿用 `list_agent_executions` 同款 `get_run` 校验模式，不引入新边界
- 在 `backend/app/geo_monitoring/api/__init__.py` 注册 router

## 7. 配置与迁移

### 配置（app/core/config.py + .env.example）

- `LLM_FAILURE_LOG_ENABLED: bool = True` —— 采集总开关（默认开）
- `LLM_FAILURE_LOG_MAX_CHARS: int = 20000` —— 正文截断上限

### 迁移

- Alembic `0036`：建表 `geo_llm_call_log`（唯一约束、run_id 索引、
  category CheckConstraint；无外键）

## 8. 测试

按 Red-Green TDD（行为变更先证失败再做最小实现）：

1. `llm.py` 单测：
   - 成功调用不采集；
   - `AgentLLMFailure`（parse / validation / repair）采集，`repair_attempted`
     正确；
   - `AgentLLMError`（timeout / provider）采集，`attempts` 正确；
   - 截断生效；
   - sink 抛异常被吞，不影响调用方返回值。
2. `DbLLMFailureSink` 单测：独立会话写入、独立提交、upsert 覆盖、写失败不抛。
3. API 测试：分页、筛选（platform_code / agent_code / error_category）、
   租户隔离。
4. 回归：现有 analysis / agent 相关测试全绿。

## 9. 文档

- 新增 `docs/change-notes/llm-failure-log.md`（契约变化、原型影响、测试、
  生命周期 / README / 配置 / 部署影响）；
- 当前在 `test` 分支：同步 `docs/API接口文档.md`（新增小节）、
  `docs/geo-monitor/分析任务生命周期说明.md`、`.env.example`；
- 完成后 `codegraph status → sync → status`。

## 10. 验收标准

1. 分析中出现 LLM 失败（timeout / rate_limited / network / provider / parse /
   validation）时，`geo_llm_call_log` 有对应行，含渲染后 prompt 与模型原始
   输出（截断）；
2. 成功调用不产生任何日志行；
3. 日志写入失败（如 DB 异常）不影响分析结果与状态机（run 仍按原逻辑
   partial_success / completed）；
4. 同 run 重跑时同 request_id 只保留最新一次失败记录；
5. 查询 API 分页与筛选正确，租户隔离不绕过；
6. 相关测试全绿，文档与 change-note 齐全，无敏感信息入库。
