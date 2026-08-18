# 文章生成 Agent 运行轨迹日志 — 实施计划

> 状态：全部完成（2026-08-18）
> 规格：见同目录 `SPEC.md`

## Step 1：配置项

- [x] `backend/app/core/config.py`：新增 `GEO_GENERATE_AGENT_TRACE_ENABLED: bool = True` 与 `GEO_GENERATE_AGENT_TRACE_DIR: str = "./data/article_agent_trace"`（文章生成段）；新增通用 `_ensure_dir(value, *, label)` 并把 `_ensure_report_storage_dir` 收敛到它；为 `GEO_GENERATE_AGENT_TRACE_DIR` 加 `field_validator`（递归创建目录，不可创建 fail-fast）。
- [x] 根 `.env.example` GEO_GENERATE_ 段补充两项配置与注释。
- [x] `docker-compose.yml`：`x-backend-common` 与 `scheduler` 显式透传 `GEO_GENERATE_AGENT_TRACE_ENABLED`（插值默认 true）与 `GEO_GENERATE_AGENT_TRACE_DIR=/app/backend/data/article_agent_trace`；新增 volume `article_agent_trace_data` 并挂载。
- [x] 验证：`test_config.py` 新增默认值 / 目录创建 / fail-fast 断言；`.env.example` 键白名单登记。

## Step 2：新模块 `agent_trace.py`

- [x] `backend/app/geo_generate/services/article_generation/agent_trace.py`：
  - `ArticleAgentTrace` 记录器（article_id/project_id/started_at、record_prompts、record_step、set_final_output、set_error、render_text）；
  - `ArticleAgentTraceHandler(BaseCallbackHandler)`：`on_llm_end` 记录模型消息（思考/回复/工具调用）、`on_tool_end` 提取 `ToolMessage.content` 记录工具结果（实测 langgraph 0.6.11 下 `on_chat_model_end` 不触发，改用 `on_llm_end`）；
  - `write_agent_trace_file`：`mkdir(parents=True)` + 写入，异常仅 `warning` 不抛出。

## Step 3：agent.py 集成

- [x] `run_article_agent` 新增 `trace: ArticleAgentTrace | None = None`；`trace` 非空时 `record_prompts` 并把 `ArticleAgentTraceHandler` 挂进 `invoke` 的 `config["callbacks"]`；其余路径不变（trace 参数可选，向后兼容）。

## Step 4：service.py 集成

- [x] `run_article_generation`：新增 `_build_agent_trace`（按 `GEO_GENERATE_AGENT_TRACE_ENABLED` 创建）与 `_flush_agent_trace`（按 `GEO_GENERATE_AGENT_TRACE_DIR` 落盘）；
- [x] 生成前创建 trace 并传给 `run_article_agent`；成功路径 `set_final_output`、失败路径（Exception 与 TimeLimitExceeded）`set_error` 后统一 `_flush_agent_trace`；写盘不阻塞业务。

## Step 5：测试

- [x] 新增 `test_article_generation_agent_trace.py`：文本渲染/脱敏、handler 提取（思考/工具调用/结果）、集成全轨迹（Fake 多轮 + Fake KB）、失败保留已发生轮次、写盘与写失败不抛。
- [x] `test_config.py` 新增两项配置断言与 `.env.example` 白名单登记。
- [x] `test_article_generation_pipeline.py::test_agent_budget_exceeded_fails_with_controlled_summary` monkeypatch 的 `SimpleNamespace` 补 `GEO_GENERATE_AGENT_TRACE_ENABLED=False`（该测试不涉及轨迹，显式关闭）。

## Step 6：文档

- [x] 新建本主题目录 `SPEC.md`（本文件）；`FEATURE_CHANGES.md` 新增 2026-08-18 条目（含对「不保存模型原始响应与检索原文」决策的修订说明）。

## Step 7：验证

- [x] 冒烟：Fake 多轮验证回调收集完整（模型输出→工具结果→最终轮）。
- [x] 生成域专项：1110 passed / 10 skipped / 0 failed（基线 1102 + 新增 8）；`git diff --check` clean；`alembic heads` 单头不变。
