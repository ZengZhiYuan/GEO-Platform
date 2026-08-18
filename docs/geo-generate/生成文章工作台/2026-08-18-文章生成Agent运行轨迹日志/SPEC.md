# 文章生成 Agent 运行轨迹日志

> 状态：已实施（2026-08-18）

## 1. 背景与目标

文章生成 AgenticRAG 为黑盒多轮过程（提示词注入 → 每轮模型输出/思考 → 工具检索 → 最终 JSON），
现有标准日志仅记录 article_id 级摘要、LLM 失败审计仅记录失败摘要，无法排查"某篇文章为什么这样生成"、
"检索命中是否合理"、"失败发生在哪一轮"。目标：默认记录每次生成的全量运行轨迹，供运行时排障。

## 2. 决策

| # | 决策 |
| --- | --- |
| D1 | **默认开启、全量、纯文本文件**：不引入数据库表；每篇文章写一个人类可读的 `.txt` 轨迹文件（用户拍板：文本格式，非 JSON） |
| D2 | **捕获方式用 LangGraph 回调**：经 `invoke(config={"callbacks": [...]})` 注入 `BaseCallbackHandler` 实时收集；失败路径（模型错误、超步数）也能保留已发生的中间轮次（事后遍历 `result["messages"]` 拿不到失败时的状态） |
| D3 | 实测 langgraph 0.6.11 下 `on_chat_model_end` 不触发，改用 `on_llm_end` 取模型消息（LLMResult 类，仅 generations 层级不同），`on_tool_end` 的 output 为 `ToolMessage`，提取 `.content` |
| D4 | 思考过程从模型消息 `additional_kwargs["reasoning_content"]`（或同名属性）尽力提取，缺失跳过 |
| D5 | **修订 AgenticRAG 既有「不保存模型原始响应与检索原文」约束**：现默认持久化轨迹（含提示词全文、每轮模型输出、检索命中、最终输出/错误）；以脱敏降低敏感面 |
| D6 | 写盘失败只告警不阻断生成；每篇 recorder 为局部变量，无共享状态 |
| D7 | 提供 `GEO_GENERATE_AGENT_TRACE_ENABLED`（默认 true）用于生产应急关闭，目录可配置 |

## 3. 记录范围（全量）

1. 系统提示词与用户提示词全文；
2. 每轮模型输出：思考内容（如有）、回复文本、工具调用（`search_knowledge` 及参数）；
3. 每轮工具检索结果（外部知识库命中受控文本）；
4. 最终输出（title + content_markdown）或受控错误摘要。

统一脱敏：写入前对每段调用 `app.core.logging.redact_sensitive_text`（sk-*/Bearer/token 等）。

## 4. 文件格式

单篇一个文件：`article_{article_id}_{YYYYMMDD_HHMMSS}.txt`，人类可读分节文本（非 JSON）：

```
====================================================================
文章生成 Agent 运行轨迹
时间: 2026-08-18T11:00:00+08:00
article_id: 123  project_id: 42
====================================================================

【系统提示词】
<全文，脱敏>

【用户提示词】
<全文，脱敏>

====================================================================
【运行轮次】
====================================================================

--- 第 1 轮 · 模型输出 ---
工具调用: search_knowledge 参数: {"query": "..."}

--- 第 1 轮 · 工具结果 ---
1. 标题：...
正文：...

--- 第 2 轮 · 模型输出 ---
回复:
{...}

====================================================================
【最终输出】或【错误】
====================================================================
```

## 5. 配置

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `GEO_GENERATE_AGENT_TRACE_ENABLED` | `true` | 总开关，生产应急可关 |
| `GEO_GENERATE_AGENT_TRACE_DIR` | `/app/logs/geo-generate/article_agent_trace` | 目录，Settings 校验时尝试递归创建；不可创建/写盘失败仅告警，不影响生成业务与服务启动（2026-08-18 调整：原默认 `./data/article_agent_trace`，且不可创建 fail-fast） |

- 容器部署：`GEO_GENERATE_AGENT_TRACE_DIR=/app/logs/geo-generate/article_agent_trace` + 独立 volume `article_agent_trace_data`（挂载点同目录）；entrypoint 在 root 阶段创建目录并 `chown` 给降权用户，修复 named volume 首次挂载归 root 导致的写盘失败。
- 目录已由根 `.gitignore` 的 `data/` 规则忽略。

## 6. 交付边界

纳入：

- 新模块 `agent_trace.py`（`ArticleAgentTrace` 记录器、`ArticleAgentTraceHandler` 回调、`write_agent_trace_file` 落盘）；
- `agent.py` 的 `run_article_agent` 新增可选 `trace` 参数并注入回调；
- `service.py` 的 `run_article_generation` 创建轨迹、成功/失败收尾落盘；
- 配置、`.env.example`、docker-compose、测试、文档联动。

明确不做：

- 数据库表 / Alembic 迁移 / 管理端查询接口（排障读文件即可）；
- 磁盘轮转与保留策略（每次生成独立文件，目录可整体安全删除）；
- 记录检索原文之外的额外 LLM 元数据（token、耗时已有失败审计/标准日志承担）。

## 7. 测试与验证

- 新增 `test_article_generation_agent_trace.py`：文本渲染与脱敏、handler 提取思考/工具调用/工具结果、集成（Fake 多轮 + Fake KB 全轨迹）、失败保留已发生轮次、写盘与写失败不抛。
- `test_config.py`：两项配置默认值、目录创建与不可创建 fail-fast、`.env.example` 键白名单登记。
- 生成域专项 1110 passed / 10 skipped / 0 failed；`alembic heads` 单头不变。
