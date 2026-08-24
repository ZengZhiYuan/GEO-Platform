# 移除运行分析阶段旧洞察 Agent

## 变更摘要

运行分析不再执行 `classify_recommendation`、`assess_risk`、`generate_insights`，并移除仅服务于这条旧洞察链路的瞬态 `calculate_metrics` 路径。新运行不会再写入 `geo_platform_insight`，也不会生成这三类 Agent 执行审计记录。

保留的分析能力为运行级信源类型分类、事实归一化、品牌情感短语提取和运行状态审计。所有监测指标继续由 Metric Engine 或既有确定性聚合计算，LLM 不生成或修改这些指标。

## 接口与页面影响

- `GET /api/geo-monitoring/runs/{run_id}/analysis` 保持响应字段兼容：每个平台的 `improvement_json` 与 `summary_json` 继续存在，但固定返回 `null`；历史 `PlatformInsight` 不再被读取。
- 每个平台的 `status` 改由锚定 Run 的确定性分析状态推导（不再依赖旧 LLM 洞察状态）：`completed` 保持历史值 `success`，`partial_success` / `failed` / `skipped` 按运行真实状态返回，不再无条件固定为 `success`；平台数据可用性继续由 `data_status`（`complete` / `incomplete` / `unavailable`）表达。
- `GET /api/geo-monitoring/runs/{run_id}/agent-executions` 不再返回三类废止任务的历史审计记录；当前有效的信源类型分类、品牌情感和分析编排审计不受影响。
- 报告 context 与 Markdown/HTML 模板移除旧平台总结、风险和 Agent 建议展示；确定性 KPI、作品引用数据和既有确定性兜底建议保留。

## 数据与迁移

不删除 `geo_platform_insight` 表，也不删除既有 `geo_agent_execution` 行；历史数据仍保留在数据库中用于审计。本次没有 Alembic migration，也不影响已有监测事实表。

## 与报告信源优化的边界

“优化哪个信源”的 LLM 分析将归属 `report-worker` 的竞争周期报告生成阶段，以第 1 章确定性指标和第 2 章作品引用事实的冻结快照为输入。它不依赖 `geo_generate`，也不复用已废止的运行分析阶段洞察任务。

## 配置、运行与验证

- 未新增配置、队列或 Worker；保留的信源分类和品牌情感仍使用既有 Agent LLM 配置。
- 已验证（使用主仓库同一项目的 `backend/.venv` 显式可执行文件，工作树自身无 venv）：
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\graph backend/tests/geo_monitoring/agents/test_graph.py`
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\degradation backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py`
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\brand-sentiment backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\analysis-api backend/tests/geo_monitoring/test_analysis_api.py`
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\report-kpis backend/tests/geo_monitoring/reports/test_report_kpis.py`
  - `backend/.venv/Scripts/python.exe -m pytest -q --basetemp .pytest-tmp\\actor backend/tests/worker/test_analysis_actor.py`
  - 全量回归：`backend/tests/geo_monitoring`（2110 passed / 257 skipped）、`backend/tests/worker` + `backend/tests/scripts`（160 passed），0 failed。
