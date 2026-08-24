# 分析阶段 PostgreSQL 死锁：写阶段串行化 + 执行 token fencing + 有限死锁重试

## 变更摘要

消除同一 Run 并发分析写入导致的 PostgreSQL 死锁（psycopg2 DeadlockDetected, e3q8），并防止 stale 接管后旧 worker 覆盖新 worker 的数据/状态：

1. **写阶段硬串行化**：`classify_run_source_types` 的持久化段与 LangGraph `persist_results` 节点在 PostgreSQL `pg_advisory_xact_lock`（63 位稳定哈希键，命名空间 + run_id 映射，兼容 BIGINT Run ID）内执行，同一 Run 的并发写事务在锁内排队，不再依赖 UPDATE 隐式扫描顺序或 IN 参数顺序保证无死锁。
2. **分析生命周期 fencing（防 TOCTOU）**：每次 `begin_run_analysis` 认领生成新的 execution token（`result_json.analysis_runtime.execution_token`，认领行锁内原子写入）；旧 worker 写入引用/缓存/分析状态/执行记录前必须校验仍持有当前 token，被接管则抛 `AnalysisExecutionFenced` 安全退出。token 校验以 `SELECT ... FOR UPDATE` 锁定 MonitorRun 行并持有至 commit，与认领行锁互斥——旧执行校验通过后新执行无法在其提交前完成认领，不存在「校验通过后再被换 token」的窗口。
3. **死锁作为有限兜底重试**：SQLSTATE 40P01 仅重试短写事务（rollback + 指数退避 + 上限），绝不重试 LLM 分类或整轮 LangGraph 分析。
4. **stale 重入队并发控制**：`maybe_enqueue_run_analysis` 的读改写以 `SELECT ... FOR UPDATE + populate_existing` 串行化，两个调度/事件触发器并发触发 stale 接管时只入队一次。
5. **情感写入 fencing**：`extract_observation_brand_sentiments_for_run` 透传 execution token，每个 LLM 后的逐品牌短写事务在 commit 前做锁内 token 校验——接管发生在情感 LLM await 期间时，旧 worker 不得删除/覆盖新执行的 BrandSentimentPhrase / sentiment_label / AnalysisState。
6. **事实归一化 fencing**：LangGraph `load_run_data` 的品牌/引用归一化写入（`normalize_run_observation_facts`）纳入写临界区（advisory lock + 锁内 token 校验，40P01 有限重试）——旧 worker 在归一化前被 fence，不写品牌/引用/分析状态事实，也不与新执行并发改引用表。
7. **完整性发布 fencing**：Actor 在 `publish_run_after_integrity_check` 前校验 execution token（FOR UPDATE 与认领互斥），分析结束到发布之间被接管则跳过发布、由新执行负责完整性门禁；publish 失败兜底（`_mark_fact_integrity_failed_after_publish_error`）同样校验 token，不得把新执行的完整性状态改写为 `failed`。

## 根因

生产死锁 SQL 形态为 `UPDATE ... SET source_type = CASE id ... END WHERE id IN (...)`（`geo_observation_citation` 回写）。此前修复把回写合并为单条 CASE UPDATE，但只保证**单语句**加锁顺序；同一 Run 至少两个分析事务并发执行（stale 自动重入队后旧 worker 仍在跑 / 补录 force 重算）时，写阶段包含多语句多表写入：

- `geo_domain_source_type` 缓存 `INSERT ... ON CONFLICT DO UPDATE`；
- `geo_observation_citation` 单条 CASE UPDATE；
- `geo_agent_execution` upsert；
- （`persist_results` 阶段）`geo_platform_insight` upsert + run 状态更新。

两个事务对这些行/表按不同顺序加锁时形成循环等待，PostgreSQL 以 40P01 终止其中一个事务。生产日志证实单条 UPDATE 后仍偶发死锁。

## 行为变化

- **写阶段进入数据库级临界区（仅 PostgreSQL）**：advisory lock 只在短写事务内持有（commit 自动释放），LLM 调用在锁外；SQLite 测试环境跳过加锁 SQL，仅保留 token 校验语义。
- **execution token**：`begin_run_analysis` 每次认领写入新的 `result_json.analysis_runtime.execution_token`（32 位 hex）；stale 接管产生新执行时旧 token 失效。
- **旧 worker fencing**：写 source type（引用回写 + 缓存 + classifier 执行记录）、`persist_results`（PlatformInsight + AgentExecution + run 状态）、失败收尾（`record_run_analysis_error`）前校验 token；失效则抛 `AnalysisExecutionFenced`，Actor 记 info 日志后安全返回，**不**把新执行的 running 状态改写为 failed。
- **LLM 节点入口前置检查**：`classify_run_source_types` 的 LLM 分批与图内 `classify_answers` / `generate_insights` / `extract_brand_sentiment` 节点在调用 LLM **之前**校验 token，已被接管的旧 worker 立即中止，不再消耗剩余 LLM 调用；检查通过后立即 rollback 关闭读事务，保证 LLM await 期间不持有 DB 事务。写阶段锁内校验继续兜底「接管发生在检查之后」的窗口。
- **死锁兜底重试**：写事务遇 40P01 时 rollback 后指数退避（0.2s / 0.4s / 0.8s，上限 2s）重试，最多 3 次；日志含 run_id、execution token、重试次数与 sqlstate，不含密钥/完整 SQL 参数。
- **stale 重入队串行化**：`maybe_enqueue_run_analysis` 对 MonitorRun 行加 `FOR UPDATE` 并以 `populate_existing` 强制刷新，避免持有旧快照的会话重复入队。
- **接口与存储契约不变**：无 API/DB schema 变化，无 Alembic migration（token 存于既有 `result_json.analysis_runtime`）。

## 配置影响

- `ANALYSIS_STALE_SECONDS` 保持 3600（生产/Nacos 固定），**未通过调大该配置规避问题**；`ANALYSIS_MAX_AUTO_RETRIES` 保持默认 3。stale 恢复能力保留：超过阈值仍自动重置 pending 重新入队，新执行通过新 token 自动 fence 掉旧 worker。
- 无新配置项。

## 并发时序（stale 接管）

```text
T0   Worker-A  begin_run_analysis：FOR UPDATE 认领 → running + token=A（提交）
T1   Worker-A  采集样本/读缓存（短读事务）→ LLM 分类（锁外，长耗时）
T2   Scheduler  maybe_enqueue_run_analysis：FOR UPDATE 看到 running 且 stale
     → pending + auto_retry_count+1 + analyze_run.send（提交）
T3   Worker-B  begin_run_analysis：FOR UPDATE 认领 → running + token=B（提交）
T4   Worker-A  persist 写阶段：pg_advisory_xact_lock(run_id) 排队 →
     锁内校验 token（FOR UPDATE 行锁，与认领互斥）：A ≠ B →
     AnalysisExecutionFenced → rollback，零写入
T5   Worker-B  persist 写阶段：pg_advisory_xact_lock(run_id) → token=B 通过 →
     缓存/引用/执行记录短事务提交 → 后续 persist_results 正常落库
T6   Worker-A  归一化 / persist_results / 失败收尾 / 完整性发布：同样被 fence，
     不写品牌/引用/分析状态/完整性状态，不覆盖新执行
```

两个并发写阶段在 advisory lock 上排队，后到者等待；即使被接管前同时进入写阶段，锁内 token 校验（FOR UPDATE 与认领行锁互斥，无 TOCTOU）也保证只有一个执行真正写入。

## 测试

- 新增 `backend/tests/geo_monitoring/test_analysis_write_guard.py`（SQLite，始终运行）：token 写入与轮换、fencing 不写引用/缓存/状态/执行记录、死锁重试仅限短写事务（非死锁/fenced 不重试、有限次数）、SQLite 不产生 advisory lock SQL、classify/persist_results/record_run_analysis_error 的 fencing、**load_run_data 归一化 fencing**（stale token 在归一化前中止、current token 正常归一化）、情感逐品牌写 fencing（含 LLM await 期间接管）、stale 重入队串行行为与旧快照刷新。
- 新增 `backend/tests/geo_monitoring/test_analysis_write_guard_postgres.py`（opt-in：仅 `MIGRATION_TEST_DATABASE_URL` 门控，绝不连接生产库）：同一 Run 并发写事务在 advisory lock 下串行化且无 DeadlockDetected；stale 接管后旧 token 写入被 fence、新 token 正常落库；两个触发器并发 stale 接管只入队一次；**TOCTOU 回归**（旧执行写事务在途时新执行认领被行锁阻塞，校验与写入原子化）；**BIGINT Run ID 回归**（run_id > 2^31-1 时 advisory lock 与认领正常工作）。
- 新增 actor 级 fencing 测试（`tests/worker/test_analysis_actor.py`）：被接管执行安全退出、不写 failed 状态。
- 保留既有单条 UPDATE 契约测试（`test_classifier_backfill_emits_single_update`）与 PG 行锁契约测试（`test_concurrent_backfill_no_deadlock`）。

验证命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring backend\tests\worker
# PostgreSQL 并发契约（需配置 MIGRATION_TEST_DATABASE_URL 指向专用测试库）
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analysis_write_guard_postgres.py
```

## 剩余风险

1. **LLM 费用沉没窗口**：前置检查覆盖「节点入口时刻已被接管」的情况；接管发生在某个 LLM 节点执行**期间**时，该节点已发出的调用仍会完成（各写事务的锁内校验仍保证其结果不落库）。窗口被 `ANALYSIS_STALE_SECONDS`（3600s）+ 节点级检查限制为单节点 LLM 时长。
2. PG 并发契约测试需 `MIGRATION_TEST_DATABASE_URL` 指向专用测试库方可执行；SQLite 行为契约已全部覆盖。
3. `analysis` 队列 1×1 并发建议不变；advisory lock 只对同一 Run 的写事务排队，多 Run 并发写不受影响。情感逐品牌写事务经 run 行锁（FOR UPDATE）串行化，未走 advisory lock（复用批量预加载的 ORM 对象，避免逐品牌重查退化为 N+1）。

## 文档影响

- `docs/geo-monitor/分析任务生命周期说明.md`：§2 前置条件、阶段 2 Actor 认领、阶段 3 域名来源分类、§5.1 状态机补充写阶段并发保护与 fencing 语义、LLM 节点前置检查。
- `docs/geo-monitor/采集任务生命周期说明.md`：无契约变化（stale 配置与恢复行为不变）。
- README / `.env.example`：无变化（无新配置）。
