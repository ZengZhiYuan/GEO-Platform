# LLM 失败日志统一审计（geo_llm_call_log 泛化重建 + 全域查询）

**日期：** 2026-08-10
**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`
**接口：** 新增 `GET /api/geo-monitoring/llm-call-logs`、`GET /api/geo-monitoring/llm-call-logs/{call_id}`；改造 `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`（`agent_code` 兼容）

## 背景

原 `geo_llm_call_log`（迁移 `geo_monitoring_0036`）只覆盖分析阶段 Agent LLM 调用，以 `(run_id, request_id)` 唯一，无业务来源与租户上下文。本次将失败日志泛化为**全域 LLM 失败审计**：监测域（分析 Agent / AI 生成 / 评估标签 / 品牌情绪等全部 LLM 失败阶段）与生成域（竞品别名 / AI 归纳 / 素材删除重建）统一上报，支持按来源与业务上下文审计、租户隔离查询和物理保留清理。

## 迁移：`geo_monitoring_0038`（空表重建）

- 已确认表 `geo_llm_call_log` **当前无数据**，升级直接删除旧表并重建泛化结构，**无需回填**；
- **迁移前置检查：** 升级前备份数据库与报告目录；如生产存在存量数据，先核对空表（`SELECT count(*) FROM geo_llm_call_log`）再执行 `alembic upgrade head`；
- 新结构：唯一键改为 `uq_geo_llm_call_log_call_id(call_id)`（按调用幂等，重跑只保留最新一次）；新增 `source` / `operation` / `biz_type` / `biz_id` / `project_id` / `run_id` / `tenant_id` / `failure_stage` / `error_code` / `provider` / `model` 等泛化列；`error_category` 扩展为 `config / initialization / timeout / rate_limited / network / provider / parse / validation / unknown`，`failure_stage` 由 CheckConstraint 约束为 `setup / invoke / parse` 三值（客户端初始化失败记 `setup`、传输失败记 `invoke`、响应解析 / 校验 / repair 最终失败记 `parse`）；
- 索引：`ix_geo_llm_call_log_run(run_id)`、`ix_geo_llm_call_log_project(project_id)`、`ix_geo_llm_call_log_tenant_source_created(tenant_id, source, created_at)`、`ix_geo_llm_call_log_tenant_biz_created(tenant_id, biz_type, biz_id, created_at)`；无外键；
- `downgrade` 恢复 `geo_monitoring_0036` 的旧表定义（仅用于回滚场景，不默认执行）。

## 契约变化

1. **共享组件**（`app/core/llm_failure_log.py`）：`LLMCallContext`（按调用生成 UUID `call_id`，未传 `request_id` 时复用）、`LLMCallFailureRecord.from_context`、`DbLLMFailureSink`（按 `call_id` 幂等、独立短会话、写失败吞异常仅告警）、`build_llm_failure_sink(settings)`（`LLM_FAILURE_LOG_ENABLED=false` 时返回 `None`）、`purge_expired_llm_failure_logs`（批量物理清理）。
2. **已登记来源（六类）：** `geo_monitoring.analysis`（Agent 分析 / 品牌情绪等，按 `operation` 区分）、`geo_monitoring.ai_generation`、`geo_monitoring.evaluation_tags`、`geo_generate.competitor_alias`、`geo_generate.knowledge_summary`、`geo_generate.material_delete_rebuild`。
3. **覆盖失败阶段：** 配置缺失（`setup` / `config`）、客户端初始化、传输调用（`invoke`）、响应解析与空内容（`parse`）、输出校验、repair 仍失败——统一先脱敏后截断，**不写入凭证 / Authorization / Cookie / 完整堆栈**。
4. **新增全局列表** `GET /api/geo-monitoring/llm-call-logs`：`source` / `operation` / `biz_type` / `biz_id` / `project_id` / `run_id` / `platform_code` / `failure_stage` / `error_category` / `request_id` / `start_at` / `end_at` 组合筛选，分页默认 50、上限 200，按 `finished_at DESC, id DESC`；**分页项不含正文**，只输出 `has_rendered_prompt` / `has_raw_response` 标记。
5. **新增详情** `GET /api/geo-monitoring/llm-call-logs/{call_id}`：返回单条完整记录与脱敏正文；不存在或跨租户返回 `40400`。
6. **Run 兼容入口保留** `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`：旧 `agent_code` 参数映射为 `operation` 筛选，兼容响应中的 `agent_code` 取 `operation`，并增加泛化字段；run 不存在返回 `40400`。原列表中的 `rendered_prompt` / `raw_response` 不再返回（与全局列表一致）。
7. 三个接口均附加 `is_deleted=false` 与当前租户条件（`list_tenant_filter()`）；标准 `/api/geo-monitoring` 与 `/v1/geo-monitoring` 前缀均可访问。

## 行为

- **生成域 LLM 延迟创建：** `GenerateLlm.from_settings(failure_context=...)` + `get_generate_llm_factory()` 懒工厂，配置缺失不再影响无关接口（如素材删除），在调用点记录 `setup/config` 失败并映射 `50340`；失败调用返回 `50341` / 任务 `failed`，素材状态与重试语义不变；
- **失败日志写入不影响业务：** sink 吞异常，不改变分析状态机（`partial_success`）、任务状态与降级判定；
- **租户上下文：** 监测域从 Run / 任务提取；生成域竞品别名取自项目、AI 归纳与素材删除重建取自品牌知识任务（任务创建时盖章租户）。

## 配置

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `LLM_FAILURE_LOG_ENABLED` | `true` | 失败日志落库总开关；关闭后不接线 sink |
| `LLM_FAILURE_LOG_MAX_CHARS` | `20000` | 脱敏后 prompt / 原始响应最大记录字符数 |
| `LLM_FAILURE_LOG_RETENTION_DAYS` | `90` | 物理保留天数；`0` 表示禁用自动清理 |

## 清理 Job

调度进程（`app/scheduler/main.py`）每日 03:15（`SCHEDULER_TIMEZONE`）注册固定 Job `llm_failure_log_purge`：保留期大于 0 时按 `finished_at`（空值回退 `created_at`）以每批 500 条物理删除过期行并提交；单批异常只记录 warning，后续周期继续执行；不影响监测计划同步、周期报告与事实完整性巡检。

## 测试

- 专项：`backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_llm_call_log.py`（泛化模型、sink 幂等 / 脱敏先于截断 / 写失败吞没、清理截止与保留期 0、全局列表摘要无正文、组合筛选、分页排序、详情 40400、租户隔离、Run `agent_code → operation` 兼容、`/v1` 前缀）；
- 生成域：`test_generate_llm.py`（配置 / 初始化 / SDK 异常分类 / 空内容）、`test_competitor_alias_generate.py` / `test_ai_summary_api.py` / `test_material_api.py`（来源与业务上下文、50340/50341、任务 failed）；
- 配置与调度：`test_config.py`、`backend/tests/scheduler/test_schedule_jobs.py`、`test_id_generator_startup.py`；
- 回归：`backend/tests/geo_monitoring` 全量 + `backend/tests/geo_generate` 全量 PASS。

## 生命周期 / README / 部署影响

- `docs/geo-monitor/分析任务生命周期说明.md` 已同步全域失败审计说明、查询入口与清理配置；
- `.env.example` 已同步三配置项；GEO 生成域变更记录见 `docs/geo-generate/FEATURE_CHANGES.md` 与 `docs/geo-generate/品牌知识库/2026-08-10-LLM失败日志统一审计/`；
- 监测总 API 文档（`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`）由集成阶段在 `test` 分支统一汇总，本分支不修改；
- 无前端改动；存量数据无需回填。
