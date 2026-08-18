# LLM 失败日志统一审计（生成域）SPEC

**日期：** 2026-08-10
**分组：** 品牌知识库
**关联：** 监测侧 `docs/superpowers/specs/2026-08-10-unified-llm-failure-log-design.md`、`docs/change-notes/llm-failure-log-generalization.md`

## 1. 背景

生成域（竞品别名、AI 归纳、素材删除重建）的 LLM 调用失败此前无持久化证据：竞品别名只返回 `50341` 摘要，AI 归纳任务只落 `failed`，无法区分配置缺失 / 网络 / 限流 / 解析失败，也无法跨租户审计。本功能将生成域 LLM 失败与监测域统一写入同一张审计表，共享组件与脱敏规则，并附带业务与租户上下文。

## 2. 目标

1. 生成域三类 LLM 调用（配置 / 初始化 / 调用 / 空内容 / 格式解析失败）全部记录失败审计日志；
2. 每条日志携带来源与业务上下文（`source` / `operation` / `biz_type` / `biz_id` / `project_id` / `run_id` / `tenant_id`）；
3. 日志写入失败不影响业务状态机（别名 503 错误码、任务 failed、素材状态、重试语义均不变）；
4. 生成域 LLM 延迟创建：配置未配置不影响无关接口，仅在调用点报错并记录。

## 3. 非目标

- 不引入生成域自有日志表 / 平行查询 API（统一走 `geo_monitoring/api/llm_call_logs.py` 三条查询入口）；
- 不改动监测总 API 文档（`docs/API接口文档.md`）；
- 不改 `frontend/`；
- 不记录成功调用。

## 4. 来源与业务上下文（已确认）

| 来源 `source` | `operation` | `biz_type` | `biz_id` | 租户 |
| --- | --- | --- | --- | --- |
| `geo_generate.competitor_alias` | `generate_competitor_aliases` | `project` | `str(project_id)` | 项目 `tenant_id`（`ensure_project_tenant_access` 后经 `project_repo.get_by_id` 读取） |
| `geo_generate.knowledge_summary` | `execute_ai_summary` | `brand_kb_task` | `str(task.id)` | `task.tenant_id`（任务创建时 `stamp_tenant_fields` 盖章） |
| `geo_generate.material_delete_rebuild` | `execute_material_deleted_rebuild` | `brand_kb_task` | `str(task.id)` | `task.tenant_id` |

> **素材删除重建真实入口当前停用**（`materials.py` 删除素材后不再自动触发知识重建，注释块见 `delete_material`）；`execute_material_deleted_rebuild` 服务层执行路径与失败日志接入已就绪，恢复入口时打开注释即可，无需新增审计代码。

## 5. 组件与失败阶段

- `GenerateLlm`（`app/geo_generate/services/llm.py`）：openai-compatible 同步 chat completion 封装，不依赖监测域 `geo_monitoring.agents.llm`；`from_settings(settings=None, *, failure_context, failure_sink=None)` 在配置缺失时记录 `setup/config`（`attempts=0`）后抛 `GenerateLlmNotConfiguredError`；OpenAI 客户端构造失败记录 `initialization` 后抛 `GenerateLlmError`；
- `generate_text(*, system_prompt, user_prompt, failure_context=None)`：SDK 异常按 `APITimeoutError → timeout`、`RateLimitError → rate_limited`、`APIConnectionError → network`、`APIError → provider`、其余 `unknown` 分类记录后抛出；缺 `choices[0].message.content` 记录 `parse/missing_message_content`；空 / 空白内容记录 `parse/empty_content`；
- `get_generate_llm_factory()`（`api/deps.py`）：返回 `Callable[[LLMCallContext], GenerateLlm]` 懒工厂，不在 Depends 阶段调 `from_settings`；测试可 `dependency_overrides` 为返回 Fake 的工厂；
- 共享记录组件：`LLMCallContext.new(...)` 生成 UUID `call_id`（幂等键，`request_id` 缺省复用）；`LLMCallFailureRecord.from_context`；`DbLLMFailureSink`（独立短会话、按 `call_id` 幂等、写失败吞异常仅告警）；`build_llm_failure_sink(settings)`（`LLM_FAILURE_LOG_ENABLED=false` 返回 `None`）；
- 脱敏规则：`error_message` / `rendered_prompt` / `raw_response` 先经 `sanitize_message` 整体脱敏再按 `LLM_FAILURE_LOG_MAX_CHARS` 截断；不写入 API Key / Authorization / Cookie / 完整堆栈。

## 6. 错误映射（行为不变）

| 场景 | 现有映射 | 附加日志 |
| --- | --- | --- |
| 配置缺失 | `50340` / 任务 failed | `setup/config` |
| 调用 / 解析失败 | `50341` / 任务 failed | `invoke` / `parse` |

## 7. 查询

统一由监测域提供：全局列表（摘要 + `has_*` 标记，无正文）、详情（完整脱敏正文）、Run 兼容入口（`agent_code → operation`）；三个接口按当前租户过滤，跨租户详情 `40400`。生成域不新增查询 API。

## 8. 测试与验收

- `test_generate_llm.py`：配置缺失（`setup/config`、`attempts=0`、写库）、OpenAI 构造失败（`initialization`）、5 类 SDK 异常分类、空内容 `parse/empty_content`；
- `test_competitor_alias_generate.py`：失败时 `source=geo_generate.competitor_alias`、`biz_type=project`、`biz_id=str(project_id)`、`project_id`、`tenant_id=project.tenant_id`；`50340` / `50341` 语义不变；
- `test_ai_summary_api.py` / `test_material_api.py`：归纳与素材删除重建失败任务置 `failed`，上下文 `source` / `biz_type=brand_kb_task` / `biz_id=str(task.id)` / `project_id` / `tenant_id=task.tenant_id`；删除素材与重试语义不变；
- 监测域 `test_llm_call_log.py`：全域列表 / 详情 / Run 兼容 / 租户隔离；
- 回归：`backend/tests/geo_generate` 全量 PASS；`backend/tests/geo_monitoring` 全量 PASS。
