# AI 生成接口新增 `enable_thinking` 字段

- 分支：`feat/geo-agent-analysis`
- 日期：2026-07-07
- 关联设计：`docs/superpowers/specs/2026-07-07-ai-generation-enable-thinking-design.md`
- 关联计划：`docs/superpowers/plans/2026-07-07-ai-generation-enable-thinking.md`

## 涉及接口

| 接口 | 变化 |
|------|------|
| `POST /api/geo-monitoring/ai/brand-words:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/ai/competitors:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/ai/questions:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/brand-words:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/competitors:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate` | 入参新增 `enable_thinking` |

## 字段说明

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `enable_thinking` | boolean | `false` | 是否开启模型深度思考，默认不开启；开启后响应时间会显著增加 |

## 请求/响应字段变化

- 请求体新增可选字段 `enable_thinking`，默认 `false`。
- 响应结构不变。
- 错误码不变（竞品生成失败仍为 `50302`）。

## 行为

- `enable_thinking=false`（含未传）：请求体与改造前完全一致（不发送 `extra_body`），向后兼容。
- `enable_thinking=true`：
  - OpenAI 兼容模式（当前 `AGENT_LLM_PROVIDER=openai_compatible`）：经 `extra_body={"enable_thinking": true}` 透传给百炼 `compatible-mode` 端点。
  - DashScope provider 路径：翻译为 `Generation.call` 顶层 `enable_thinking=True` 参数。
- `_repair`（JSON 修复）调用不带 `enable_thinking`，保持轻量。
- 只消费 `message.content`，不返回思考过程 `reasoning_content`。

## 性能与配置提醒

开启深度思考会显著拉长响应时间（可能从 ~40s 涨到分钟级）。若启用 `enable_thinking=true`，建议同时上调 `AI_GENERATION_TIMEOUT_SECONDS`（当前默认 60s 在开思考时可能不够）。

## 影响的非总文档

- `docs/API测试文档.md`：仓库当前不存在该文件，本次不同步；`enable_thinking` 字段的测试覆盖以 `backend/tests/geo_monitoring/test_ai_generation_api.py`、`backend/tests/geo_monitoring/agents/test_llm.py`、`backend/tests/geo_monitoring/agents/test_dashscope_transport.py` 为准。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由 main 集成阶段统一更新，本分支不直接修改。
- `.env.example`：无变化。
- 数据库：无结构变化，无 Alembic migration。
