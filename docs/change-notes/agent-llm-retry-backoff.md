# Agent LLM 可恢复传输错误退避重试

**日期：** 2026-08-10
**分支：** dev-feat/zzy-analyze_stage_LLM_invocation_failures
**接口：** 无 API 契约变化

## 变更摘要

分析阶段 Agent LLM 的 timeout、network、rate_limited 错误改由应用层进行有限重试。默认总调用次数由 2 次提升为 3 次；重试前采用指数退避加随机抖动。OpenAI SDK 继续使用 max_retries=0。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | ---: | --- |
| AGENT_LLM_MAX_ATTEMPTS | 3 | 单次调用总次数，包含首次。 |
| AGENT_LLM_RETRY_BASE_SECONDS | 0.5 | 首次重试前基础等待秒数，必须大于 0。 |
| AGENT_LLM_RETRY_MAX_DELAY_SECONDS | 2.0 | 指数退避上限，不含 jitter，必须大于 0。 |
| AGENT_LLM_RETRY_JITTER_SECONDS | 0.25 | 每次等待附加的均匀随机抖动上限；设为 0 可关闭抖动。 |

限流响应有有效数值型 Retry-After 时优先使用该秒数后再加 jitter；无 header 或 header 无效时回退指数公式。provider、解析、校验、认证和参数错误仍立即失败。

## 可观测性与影响范围

- 每次安排重试记录脱敏 warning，包含 attempt、next_delay_ms、exception_type；最终失败不输出完整堆栈、prompt、Authorization 或 API Key。
- geo_llm_call_log.attempts 继续记录实际总传输调用次数；表结构、失败审计、分析状态机和 partial_success 语义不变。
- 不新增 API、数据库迁移、页面或部署结构变更。部署方仅在需要覆盖默认值时更新已有 .env、Nacos 或进程环境变量。

## 验证

实际执行结果（2026-08-10，含代码审核后修复）：

- `pytest -q backend/tests/test_config.py backend/tests/geo_monitoring/agents backend/tests/geo_monitoring/test_llm_call_log.py backend/tests/geo_monitoring/test_evaluation_tags_api.py backend/tests/geo_monitoring/test_ai_generation_api.py`：**281 passed**
- `pytest -q backend/tests/geo_monitoring`（完整监测域回归）：**1503 passed, 236 skipped**
- `ruff check`（本次改动全部文件）：**All checks passed**
- `git diff --check`：通过
- 敏感信息扫描（`sk-…`/Authorization/API Key 模式）：仅命中配置键名与测试假值，无真实凭证

审核修复补充（Codex 代码审核后）：

- 失败审计 `geo_llm_call_log.attempts` 现为主调用实际传输次数与 repair 实际次数的累计（此前在「重试成功后解析失败」链路少计）；
- 评价标签、AI 生成客户端的 Agent LLM retry policy（base/max_delay/jitter）随 `AGENT_LLM_*` 配置透传，不再静默回退默认值；
- Retry-After 负数、NaN、Infinity 与无 header 场景回退指数退避，并有测试覆盖。
