# 分析阶段域名分类回写死锁修复

## 变更摘要

每日调度 Run 的分析阶段偶发 PostgreSQL 死锁（`psycopg2.errors.DeadlockDetected`，
错误码 e3q8），报错落在 `geo_observation_citation` 的
`UPDATE ... SET source_type=... WHERE id IN (...)`。根因：同一 Run 被并发分析
（`ANALYSIS_STALE_SECONDS` 阈值内 stale 自动重入队、或补录 `force` 重算）时，
两个分类进程各自调用 LLM 得到不同结果，`classify_run_source_types` 回写阶段
（`_backfill_current_run`）按 `source_type` 分桶逐桶发 UPDATE；分桶顺序随 LLM
结果变化，两个进程对同一批引用行的加锁顺序相反，循环等待触发死锁。

修复分两层：

1. **回写层（纵深防御，本变更核心）**：`_backfill_current_run` 将回写合并为
   **单条** UPDATE（CASE 表达式按 `id` 映射 `source_type`），全量行按一致顺序
   一次加锁，并发只能串行排队，不再死锁。LLM 结果不同仅影响回写值，不影响
   加锁顺序。
2. **并发源头（stale 阈值对齐）**：`ANALYSIS_STALE_SECONDS` 默认值由 `900`
   调整为 `3600`，与 `analyze_run` actor `time_limit`（3600000ms）对齐——正常
   运行的分析不再被误判 stale 重复入队；进程被 `time_limit` 杀掉后
   （`TimeLimitExceeded` 不被 `except Exception` 捕获）状态停留 `running`，
   到点后 stale 恢复照常接管。

## 接口影响

- 无新增/修改接口、请求字段或响应字段，无错误码变化。

## 数据与流程

- 无表结构变化，无 migration。
- 回写语义不变：同一域名仍统一写为当次分类结果；并发场景下最后提交的进程覆盖
  先提交者的值（与修复前一致，死锁不再中断分析）。
- 回写 SQL 形状变化：每条 `source_type` 桶一条 UPDATE（N 条）→ 单条
  `UPDATE ... SET source_type = CASE id ... END WHERE id IN (...)`。
- 配置变化：`ANALYSIS_STALE_SECONDS` 默认 `900` → `3600`（与 `analyze_run` actor
  `time_limit` 对齐）。行为影响：`running` 卡死的恢复窗口由 15 分钟延长到 1 小时；
  正常分析（< 1h）不再被误判 stale 重复入队，减少重复 LLM 消耗与并发窗口。

## 自动化测试

- `test_domain_source_type_classifier.py::test_classifier_backfill_emits_single_update`
  （新增，Red-Green）：断言分类回写仅发出单条 UPDATE 且含 CASE 表达式；修复前
  实现发出 3 条 UPDATE（多桶），该测试失败。
- `test_domain_source_type_backfill_postgres.py`（新增，opt-in，仅
  `MIGRATION_TEST_DATABASE_URL` 配置时运行）：两个进程（分类结果相反 → 修复前
  桶序相反）并发回写同一 Run，断言无死锁且每个引用行最终为合法分类值；回归旧
  实现时以 DeadlockDetected 失败。
- `test_config.py::test_analysis_stale_seconds_covers_analyze_run_actor_time_limit`
  （新增）：断言 `ANALYSIS_STALE_SECONDS × 1000 >= analyze_run.time_limit`，防止
  单方面调低 stale 阈值导致死锁回归。
- 回归：`tests/geo_monitoring` + `tests/worker` 全量 2058 passed（既有
  `test_report_volume_permissions.py::test_entrypoint_does_not_touch_report_storage_dir`
  在干净基线同样失败，与本变更无关）。

## 文档影响

- `.env.example` 与 `docs/geo-monitor/分析任务生命周期说明.md` 已同步 stale 默认值
  与对齐约束；监测侧总文档无契约变化，集成阶段统一核对。
