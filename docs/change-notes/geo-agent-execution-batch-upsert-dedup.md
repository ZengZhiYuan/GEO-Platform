# 修复：AgentExecution 批量 upsert 同键重复导致 UniqueViolation

**日期：** 2026-08-07
**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`
**接口：** 无新增 / 无变更

## 背景

`!89`（`feat:分析任务单Run时延优化`）将 AgentExecution 落库从逐条 `_upsert_execution`（每条 add 后立即 flush）改为批量 `upsert_execution_records`（全部 records 一次查询、统一 flush）。批量实现只把**数据库已有行**装入 `existing_by_key`，同一批内若存在多条唯一键完全相同的记录，会各自 `db.add()` 为独立对象，最后一次 flush 合成一条多行 INSERT，触发 `uq_geo_agent_execution_run_agent` 唯一约束冲突。

生产真实场景：同一 run 同平台存在多条有效回答（Prompt 集中多个问题各自产生回答）时，`classify_answers` 为每条回答生成一条 `classify_recommendation` 执行记录，其唯一键 `(run_id, agent_code, schema_version, platform_code)` 完全相同。旧逐条逻辑会在第二次插入时 SELECT 到刚落库的行并走 merge 分支，因此历史上不会冲突；批量逻辑缺失了批内去重。报错示例：

```
duplicate key value violates unique constraint "uq_geo_agent_execution_run_agent"
Key (run_id, agent_code, schema_version, COALESCE(platform_code, ''))=(12144, classify_recommendation, 1.0, molizhishu_doubao_web) already exists.
```

受影响范围：任何同平台 ≥2 条有效回答的 run 都会在分析 persist 阶段整体失败（`analysis_error.kind = analysis_failed`），LLM 调用已完成但执行记录无法落库。

## 修复

`backend/app/geo_monitoring/agents/nodes.py` 的 `upsert_execution_records`：`db.add()` 新记录后，将该 pending 对象按唯一键登记进 `existing_by_key`，本批内后续同键记录走 `_merge_execution_record` 合并进该 pending 对象（保留 `execution_history` 内容与顺序），同一行不重复插入。

- 唯一键语义、`execution_history` 合并逻辑、外部契约均不变；不新增数据库表、不生成 Alembic migration。
- 单行 `_upsert_execution`（orchestrator / 信源分类 / 品牌情绪路径）不受影响。

## 测试

- `test_graph.py::test_upsert_execution_records_dedupes_same_key_within_one_batch`：单次调用内同键多条记录合并为一行，execution_history 保留旧快照、顺序递增（修复前以 `UNIQUE constraint failed: uq_geo_agent_execution_run_agent` 失败）。
- `test_graph.py::test_same_platform_multiple_answers_merge_classify_execution_records`：端到端回归——同平台 3 条有效回答（3 个 prompt 各 1 条回答）的 run 分析正常 `completed`，classify 执行记录同键合并为一行（修复前以同一唯一约束失败）。
- 测试 fixture `_seed_run` 支持 `answers_per_platform`（同平台多条回答来自 Prompt 集中的多个问题，符合 `geo_observation` 唯一键 `(run_id, prompt_id, platform_code)`）。

验证：`backend/tests/geo_monitoring` 全量 1478 passed、`backend/tests/worker/test_analysis_actor.py` 与 `backend/tests/test_security.py` 46 passed。

## 影响

- 外部接口、错误码、分析状态判定与报告无变化；无配置 / 部署影响。
- 已因该缺陷失败的存量 run（`analysis_status=failed` 且带 `analysis_error`）重新触发分析即可恢复。
