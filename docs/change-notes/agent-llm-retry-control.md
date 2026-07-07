# Agent LLM 重试控制变更说明

## 背景

AI 生成辅助接口复用 `AGENT_LLM_*` 凭证，但它属于前台交互链路，需要比后台 Agent 分析更快失败。此前 OpenAI SDK 默认内部重试与项目外层重试叠加，可能放大超时等待。

## 配置变化

- 新增 `.env` 配置：`AI_GENERATION_MAX_ATTEMPTS`，默认值 `1`。
- `AI_GENERATION_TIMEOUT_SECONDS` 继续控制 AI 生成辅助接口的单次 LLM 超时，默认值 `30`。
- `AGENT_LLM_MAX_ATTEMPTS` 继续控制后台 Agent 分析链路，默认值 `2`。
- OpenAI-compatible 传输层显式关闭 SDK 内部重试，重试统一由项目 `AgentLLMClient` 管理。

## 接口影响

- 影响 AI 生成辅助接口：品牌词、竞品、监测问题生成。
- 请求/响应字段无变化。
- 错误码无变化；LLM 失败仍按现有规则返回或降级。

## 文档同步建议

- 集成阶段同步 `docs/API接口文档.md` 的 AI 生成辅助配置说明，补充 `AI_GENERATION_MAX_ATTEMPTS`。
- `.env.example` 已同步新增该配置。
