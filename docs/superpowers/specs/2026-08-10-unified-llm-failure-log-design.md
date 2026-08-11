# 统一 LLM 失败审计日志设计

- 日期：2026-08-10
- 状态：已确认，待实施计划评审
- 范围：`geo_monitoring` 与 `geo_generate` 的所有大模型调用失败

## 1. 背景与目标

现有 `geo_llm_call_log` 仅服务于监测分析阶段：`run_id` 非空，失败写入器会跳过无 Run 上下文的调用，模型与写入逻辑位于 `geo_monitoring.services.analysis`。这使监测域 AI 生成、评价标签，以及 GEO 生成域的竞品别名、知识库归纳和素材删除联动重构无法共享失败证据。

本次将该表重设计为全平台的 LLM 失败审计表。目标是：

- 所有业务调用大模型的最终失败均落入 `geo_llm_call_log`，包括配置缺失、客户端初始化、传输、供应商响应、解析、校验和 repair 失败；
- 通过来源、操作、通用业务实体和项目 / Run 上下文定位失败；
- 保持失败日志写入与业务调用解耦：日志持久化失败不得改变业务返回、降级路径或任务状态机；
- 为运维提供统一、租户隔离的查询接口，并在 90 天后物理清理敏感正文。

非目标：

- 不记录成功调用，包括 repair 成功的调用；
- 不新增前端页面；
- 不存储 API Key、Authorization、Cookie、完整堆栈或未脱敏正文；
- 不回填历史数据。当前表为空。

## 2. 方案决策

采用共享审计组件，而不是将泛化逻辑继续保留在分析服务中。

- `app/models/llm_call_log.py` 定义通用 ORM 模型 `LLMCallLog`；Alembic 环境显式导入该模型。
- `app/core/llm_failure_log.py` 定义 `LLMCallContext`、`LLMCallFailureRecord`、来源常量、脱敏与截断函数、`DbLLMFailureSink` 和过期清理函数。
- `AgentLLMClient` 与 `GenerateLlm` 都接收相同的失败记录器和调用上下文；业务代码不直接操作 ORM。
- 业务入口先创建 `LLMCallContext`，再解析或调用客户端。因此配置缺失、客户端初始化失败也拥有来源、业务和租户信息。
- 一次逻辑调用生成一个 UUID `call_id`。最终失败只写一行；内部传输重试累加到 `attempts`。同一业务的后续新调用生成新的 `call_id`，保留故障历史。
- `DbLLMFailureSink` 用独立短会话按 `call_id` 幂等写入；异常只记录 warning，不向调用方抛出。

## 3. 来源与业务上下文

`source` 是经共享常量登记的来源，`operation` 是来源内的具体调用操作。禁止由业务代码传入任意字符串。

| source | operation 示例 | biz_type / biz_id |
| --- | --- | --- |
| `geo_monitoring.analysis` | `classify_recommendation`、`source_domain_classifier` | `monitor_run` / `run_id` |
| `geo_monitoring.ai_generation` | `generate_brand_words`、`generate_competitors`、`generate_questions` | 有项目时为 `project` / `project_id`；无持久业务实体时为 `ai_generation_request` / `call_id` |
| `geo_monitoring.evaluation_tags` | `cluster_evaluation_tags` | `monitor_run` / `run_id` |
| `geo_generate.competitor_alias` | `generate_competitor_aliases` | `project` / `project_id` |
| `geo_generate.knowledge_summary` | `execute_ai_summary` | `brand_kb_task` / `task_id` |
| `geo_generate.material_delete_rebuild` | `execute_material_deleted_rebuild` | `brand_kb_task` / `task_id` |

`project_id`、`run_id`、`platform_code` 是可选快捷关联列。同步 API 从当前认证上下文写入 `tenant_id`；异步 Worker 按已加载的 Run 或项目实体显式传递其 `tenant_id`。不依赖后台线程中的请求上下文。

## 4. 表结构

表名保持 `geo_llm_call_log`，继承 `BaseModel` 的 `id`、审计时间、软删除标记与租户 / 操作人字段。日志过期时物理删除，软删除字段不用于保留清理。

| 字段 | 类型与约束 | 说明 |
| --- | --- | --- |
| `call_id` | `String(36)`，非空，唯一 | 每个逻辑调用的 UUID；日志幂等键 |
| `request_id` | `String(128)`，非空 | 客户端或链路关联标识，不唯一 |
| `source` / `operation` | `String(64)`，非空 | 已登记的调用来源与操作 |
| `biz_type` / `biz_id` | `String(64)` / `String(128)`，可空 | 泛化业务实体关联 |
| `project_id` / `run_id` | `BigInteger`，可空 | 项目与监测 Run 快捷关联，无外键 |
| `platform_code` | `String(32)`，可空 | 监测平台上下文 |
| `provider` / `model` | `String(64)` / `String(128)`，可空 | 实际供应商和模型；配置阶段可能为空 |
| `template_key` / `prompt_version` | `String(64)` / `String(50)`，可空 | Prompt 模板与版本 |
| `failure_stage` | `String(20)`，非空 | `setup`、`invoke`、`parse` |
| `error_category` | `String(20)`，非空 | `config`、`initialization`、`timeout`、`rate_limited`、`network`、`provider`、`parse`、`validation`、`unknown` |
| `error_code` | `String(64)`，可空 | 原始异常或内部错误码的稳定标识 |
| `error_message` | `Text`，可空 | 脱敏后的摘要 |
| `rendered_prompt` / `raw_response` | `Text`，可空 | 脱敏并截断后的证据；不能取得时为 `NULL` |
| `attempts` | `Integer`，非空，默认 `0` | 实际传输尝试总数； setup 失败为 `0` |
| `repair_attempted` | `Boolean`，非空，默认 `false` | 是否执行过修复调用 |
| `prompt_tokens` / `completion_tokens` | `Integer`，可空 | 供应商可用时记录 |
| `started_at` / `finished_at` | `DateTime`，可空 | 调用起止时间；查询排序以 `finished_at DESC, id DESC` |

约束与索引：

- 唯一索引 `uq_geo_llm_call_log_call_id(call_id)`；不再使用 `(run_id, request_id)` 唯一键。
- 分类和阶段采用表级 CheckConstraint，值为上表固定集合。
- 索引 `ix_geo_llm_call_log_run(run_id)`、`ix_geo_llm_call_log_project(project_id)`、`ix_geo_llm_call_log_tenant_source_created(tenant_id, source, created_at)`、`ix_geo_llm_call_log_tenant_biz_created(tenant_id, biz_type, biz_id, created_at)`。
- 不添加任何外键，保持现有数据库兼容边界。

## 5. 失败采集行为

两个客户端均在其最终失败出口构造记录：

- `AgentLLMClient` 记录配置、初始化、传输耗尽、供应商失败、JSON 解析、输出校验与 repair 失败；成功和 repair 成功不记录。
- `GenerateLlm` 将 `from_settings` 配置失败、OpenAI 客户端构造失败、同步 completion 调用失败及空 / 缺失内容响应分类记录；生成域服务对业务格式校验失败在捕获点补充 `parse` 或 `validation` 记录。
- 生成域不得继续在 FastAPI `Depends` 中无上下文创建 LLM。服务完成项目 / 租户校验后，使用已构造的上下文调用生成客户端工厂。
- 所有正文执行“整体脱敏后截断”；最大长度由 `LLM_FAILURE_LOG_MAX_CHARS` 控制，默认 20000。
- 日志开关 `LLM_FAILURE_LOG_ENABLED=false` 时不创建持久化记录，但不改变现有业务异常与降级语义。

## 6. 迁移

当前已发布 head 为 `geo_monitoring_0037`，且 `geo_llm_call_log` 没有数据。

新增迁移 `geo_monitoring_0038`，其 `down_revision` 为 `geo_monitoring_0037`：

1. 在升级前运维预检 `geo_llm_call_log` 为空并完成数据库备份；
2. 删除旧空表；
3. 用第 4 节定义的新结构、约束和索引重建同名表；
4. 降级时删除新表并按 0036 的旧定义重建表，使回退到 0037 后模型与表结构一致。

不做历史数据回填，也不保留旧字段的数据库兼容层；第 7 节定义的 Run 查询 API 仅保留请求与响应别名兼容。

## 7. 查询 API 与权限

新增通用查询与详情 API：

- `GET /api/geo-monitoring/llm-call-logs`：`page`、`page_size`、`source`、`operation`、`biz_type`、`biz_id`、`project_id`、`run_id`、`platform_code`、`failure_stage`、`error_category`、`request_id`、`start_at`、`end_at` 均为可选筛选参数；默认每页 50、最大 200。
- `GET /api/geo-monitoring/llm-call-logs/{call_id}`：返回单条完整记录和脱敏后的正文。
- 既有 `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs` 保留。它查询 `run_id`，旧 `agent_code` 参数映射到 `operation`，兼容响应中的 `agent_code` 取 `operation`，并增加新的泛化字段。

全局列表只返回摘要、`has_rendered_prompt` 与 `has_raw_response`，不在分页项中返回正文。三个接口均过滤 `is_deleted=false` 并应用当前租户条件；详情未找到或不属于当前租户时返回 `40400`。

## 8. 保留与清理

新增配置：

- `LLM_FAILURE_LOG_RETENTION_DAYS=90`，最小值为 0；值为 0 时禁用自动清理。
- 沿用 `LLM_FAILURE_LOG_ENABLED=true` 与 `LLM_FAILURE_LOG_MAX_CHARS=20000`。

在 APScheduler 注册每日一次的固定系统 Job。Job 在保留期大于 0 时按 `finished_at`（空值回退 `created_at`）计算截止时间，以每批 500 条物理删除过期行并提交；单批异常只记录 warning，后续周期继续执行。Job 不影响监测计划同步、周期报告或事实完整性巡检。

## 9. 测试与验收

按 Red-Green TDD 实施，至少覆盖：

1. `0038` 升级 / 降级 SQL、空表重建、约束与索引；`alembic heads` 指向 `geo_monitoring_0038`。
2. 共享记录器的 `call_id` 幂等、独立会话、写失败吞没、脱敏先于截断、各错误分类及 `attempts=0`。
3. `AgentLLMClient` 的配置、初始化、传输重试、解析、校验、repair 和成功不记录。
4. `GenerateLlm` 的配置、初始化、同步调用、空响应，以及生成域格式解析失败。
5. 六个已登记来源的来源值、业务 ID、项目 / Run、平台与租户字段。
6. 全局列表的分页、组合筛选、摘要无正文、详情正文、租户隔离 404 和 Run 兼容接口。
7. 清理截止边界、每批提交、保留期为 0、调度注册和清理异常隔离。
8. `backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring` 与生成域相关测试；`backend/.venv/Scripts/alembic.exe -c backend/alembic.ini heads`、`upgrade head --sql`；源码完成后执行 CodeGraph `status → sync → status`。

## 10. 文档影响

- 新增监测侧 `docs/change-notes/llm-failure-log-generalization.md`，说明结构、接口、配置、迁移、兼容与验证。
- 更新 `.env.example` 与受影响生命周期 / 运行说明。
- GEO 生成域同步 `docs/geo-generate/FEATURE_CHANGES.md`，并在 `docs/geo-generate/品牌知识库/2026-08-10-LLM失败日志统一审计/` 维护 `SPEC.md` 与 `PLAN.md`。
- 监测总 API 文档仅在 `test` 或指定文档集成分支根据 change-note 汇总更新。
