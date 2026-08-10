# 分析任务单 Run 时延优化（受控并发）

**日期：** 2026-08-06
**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`（功能分支，非总文档集成分支）
**接口：** 无新增 / 无变更（`POST /runs/{id}/analyze` 与自动分析链路契约不变）

## 背景

单个 MonitorRun 的分析执行时间为分析链路主要时延来源：平台间、品牌级 LLM 调用全程串行，且事实归一化 / AgentExecution 落库存在逐 Observation 的重复查询。本变更在不改变任何外部契约与计算口径的前提下，将分析链路内 LLM 调用改为**节点内受控并发**（不做 LangGraph 并行分支），并消除分析阶段的重复读查询。

## 契约变化

**无。** 以下全部保持不变：

- API、请求 / 响应字段、错误码不变；`analysis_status`（`completed` / `partial_success` / `failed` / `skipped`）判定不变。
- 确定性指标口径与计算版本不变（`CALCULATION_VERSION`、`metric_version`、`normalization_version`）；LLM 不生成、不覆盖确定性统计指标。
- Agent LLM 的 Prompt / Schema 不变；**正常场景 LLM 调用次数不变**（同一 run 同一配置下逐次调用仍一一对应，仅执行窗口重叠）。
- 平台失败隔离与快速失败语义不变：同平台推荐分类快速失败后跳过该平台剩余回答；`assess_risk` 快速失败后不调用同平台 `generate_insights`；`partial_success` 语义不变。
- 状态判定、完整性门禁、`geo_agent_execution` 唯一键与 `execution_history` 保留逻辑不变。
- 不新增数据库表、不生成 Alembic migration；不扩 worker、不合并 Prompt、不做增量重分析。

## 行为变更（内部执行方式）

1. **并发范围**：推荐分类按平台分组、平台洞察按平台、品牌情绪按 ObservationBrand，组内 / 节点内串行，组间受控并行（`asyncio.gather` + `Semaphore`，结果按输入顺序合并）；**不允许 LangGraph 并行分支**，并发只在节点内部。
2. **并发上限**：新增 `ANALYSIS_LLM_MAX_CONCURRENCY`（默认 `4`，正整数；配置为 `1` 时严格恢复全串行）。超时 / 限流等异常仍按既有快速失败处理，**不得伪造成功、不得静默修正非法配置**。
3. **事务边界**：LLM 输入先物化为普通 dict / dataclass 并结束数据库事务后再并发调用；并发协程**不共享 SQLAlchemy Session**；所有写入仍使用单一 Session 串行提交。
4. **数据库读优化**（查询次数固定，不随 Observation / 品牌数线性增长）：
   - 品牌情绪分析：批量预加载 observations / prompts / scopes / ObservationBrand / 品牌别名 / 既有 AnalysisState，落库 upsert 注入已预加载行，取消逐 job SELECT。
   - 事实归一化：Run 级预加载 RunBrandScope + 冻结别名 + 引用骨架 + brand/citation AnalysisState，Observation 循环内不再重复查询。
   - AgentExecution 落库：新增 `upsert_execution_records` 批量接口，同 run 全部执行记录一次查询、内存按键合并；orchestrator 单行路径保留原 `_upsert_execution` 接口。
5. **非预期异常**向上暴露，不吞错；保留 LLM client 内部重试 / 结构化修复 / 错误分类。

## 实现落点

- 新增 `backend/app/geo_monitoring/agents/concurrency.py`（`gather_bounded`：`Semaphore` 限流 + 按输入顺序合并）。
- 修改 `backend/app/geo_monitoring/agents/nodes.py`（`load_run_data` 事务提交、`classify_answers` / `generate_insights` 节点内受控并行、`persist_results` 批量执行记录落库、`stage_durations_ms` 分阶段真实耗时）。
- 修改 `backend/app/geo_monitoring/agents/graph.py`（状态键与节点顺序编排，删除重复指标计算节点）。
- 修改 `backend/app/geo_monitoring/services/brand_sentiment.py`（品牌情绪批量预加载 + 品牌级受控并行 + 落库状态注入）。
- 修改 `backend/app/geo_monitoring/services/fact_normalization.py`（Run 级预加载，循环内零重复读）。
- 修改 `backend/app/geo_monitoring/repositories/observations.py`（`set_observation_analysis_state` 支持注入预加载行；`ANALYSIS_STATE_UNSEEN` 三态）。
- 修改 `backend/app/geo_monitoring/services/analysis.py`（单次分析耗时窗口审计字段）。
- 修改 `backend/app/core/config.py` 与 `.env.example`（`ANALYSIS_LLM_MAX_CONCURRENCY=4`，`validate_positive_int` 校验）。
- 测试：
  - `backend/tests/geo_monitoring/agents/test_concurrency.py`（新增：并发上限、按序合并、非法值）
  - `backend/tests/geo_monitoring/agents/test_graph.py`（并发窗口、调用次数、串行降级、SELECT 计数、批量 upsert）
  - `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`（品牌情绪并发、SELECT 计数上界、Session 隔离）
  - `backend/tests/geo_monitoring/test_fact_normalization.py`（归一化 SELECT 计数不随 Observation 数增长）

## 文档影响

- `README.md`：环境变量表补充 `ANALYSIS_LLM_MAX_CONCURRENCY`。
- `docs/采集任务生命周期说明.md`：§9.4 后补充「单 Run 分析时延优化」小节（并发范围、默认 4、配置 1 串行、快速失败不变、写入仍串行）。
- 总文档 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：**无接口契约变化，不需要修改**；如需在集成阶段确认口径，由 test / 集成分支处理。

## 风险与发布建议

- **限流 / 费用**：并发提升可能提高瞬时 LLM 调用速率，发布建议先设 `ANALYSIS_LLM_MAX_CONCURRENCY=1`（严格串行，行为与旧版一致）灰度，稳定后升至 `2`，确认无误后按 `4` 观察。
- **确定性**：并发仅重叠执行窗口，不改变任何指标输入与 LLM Prompt/Schema，输出与串行一致。
- **审计**：`geo_agent_execution` 行数与 `execution_history` 语义不变；`run.result_json.analysis_runtime` 新增分阶段耗时字段（只增不改既有键）。
