# 核心业务结果监控（每日 Run / 每周报告 / 全部定时任务 / API 精确非 200）

日期：2026-11-20

## 契约变化

本次为监控指标与数据库关联字段变更，**不新增或修改业务 API 响应**。

### API 指标

`geo_api_requests_total` 新增受控 `status_code` 标签，保留 `method`、`route`、`status_class`：

- 实际 HTTP 状态码 100–599 原样记录；
- 客户端取消、断开或尚未返回响应时 `status_code="none"`、`status_class="other"`，不伪造 500；
- HTTP 200 的业务码错误仍只进入 `geo_api_business_errors_total`，不进入非 200；
- 非 200 查询必须使用 `status_code=~"[1-5][0-9]{2}", status_code!="200"`；旧序列没有 `status_code`，负匹配会误选缺失标签；
- 精确口径指 HTTP 分类准确；Prometheus `rate/increase` 是窗口估算，不是数据库业务台账。每日 Run/周报完成数使用数据库事实聚合。

### 核心结果指标

由单一 state exporter 新增：

- 每日 Run：`geo_daily_run_expected/created/scheduled_created/collection_completed/analysis_completed/completed/status/collection_status/analysis_status/not_completed/unknown/outcome/evidence_complete` 与北京时间窗口时间戳；
- 每周报告：`geo_weekly_report_schedule_expected/schedule_created/expected/created/completed/status/not_completed/skipped/unknown/outcome/evidence_complete`，以及内容周和生成触发周的边界时间戳；
- 全部定时任务：`geo_schedule_task_info/expected/state/latest_expected/next_expected/unfinished/unfinished_executions/skipped_executions/unknown/evidence_complete` 与 `geo_schedule_unfinished_tasks/unfinished_executions/in_progress_executions/not_yet_due_tasks/skipped_executions/unknown_tasks`。

口径要点：

- 北京时间自然日/周；计划任务先按 `geo_schedule.timezone` 计算计划时刻，再换算北京时间归属；
- 计划 Run 按计划触发日归属，手动 Run 按创建日归属；重试/重复投递复用既有幂等语义，不重复计数；
- 只有业务终态 `completed` 算完成；`partial_success`、`failed`、`cancelled`、`skipped`、`pending`、`running` 分别保留；
- 周报最终完成证据是关联 `geo_report.status=completed`；调度 success、消息入队、Worker 开始执行都不算完成；
- 11 种注册任务逐项实现完成证据；`in_progress`、`not_yet_due`、`skipped` 不伪装为 completed/failed；
- 历史无证据输出 unknown；查询超上限输出 unknown 且 `evidence_complete=0`，不显示为绿色零值。

### 数据库

迁移 `geo_monitoring_0069`（`backend/alembic/versions/20261120_0072-geo_monitoring_0069_core_results_observability.py`）：

- `geo_schedule_execution_log` 新增 nullable `business_status/business_finished_at/business_expected_count/business_error_code/business_detail`，并新增 `planned_fire_time` 索引；
- `geo_report`、`geo_optimization_analysis`、`geo_skeleton_analysis_run` 新增 nullable `schedule_execution_log_id` 与索引；
- 不新增表、不复制状态机；旧行不 backfill。旧执行日志 `business_status IS NULL` 表示历史未知。

执行日志 `status` 仍是原始调度状态（success/skipped/failed/started）；`business_status` 是异步业务结果证据，两者不互相覆盖。

## 原型与前端影响

前端业务 API 无变化。监控中心只保留一个应用核心仪表盘 `geo-test-core-monitoring`（最多 8 面板）：

1. 项目服务容器在线状态；
2. API 健康与依赖就绪；
3. 队列待处理消息；
4. API 请求平均耗时；
5. API 精确非 200 请求；
6. 每日采集/分析 Run 完成情况；
7. 每周报告完成情况；
8. 未正常完成定时任务的名称及数量。

旧的三张应用宽表仪表盘已从仓库移除，不得重新作为默认部署结果。主机、容器和基础健康仪表盘继续保留。

## 实现与验证

- 新增 `backend/app/observability/core_results.py`，由现有 `business_state.collect_business_snapshot` 调用；state exporter scrape 只读缓存。
- 调度执行日志新增业务证据写入原语 `record_business_outcome`；各 Worker Actor 在真实完成后回写，报告/优化分析/骨架 run 在创建时写入执行日志关联。
- 监控只读，不触发报告生成、补采、重试、取消或外部调用。

本地验证：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\observability backend\tests\scheduler --basetemp .pytest-tmp-core-monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\observability\test_core_results.py backend\tests\observability\test_state_exporter.py backend\tests\observability\test_api_metrics.py --basetemp .pytest-tmp-core-monitoring
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
```

Prometheus/Grafana：

```bash
promtool check rules ops/observability/prometheus/alerts.yml
promtool test rules ops/observability/prometheus/tests/geo-application.test.yml
```

本地使用 Prometheus 3.16.0 `promtool`：`check config` SUCCESS、`check rules` 11 条 SUCCESS、`test rules` SUCCESS。仪表盘 JSON、targets JSON、scrape/alerts/test YAML 均通过解析。

## 生命周期、README、配置与部署影响

- 需要执行迁移 `geo_monitoring_0069`；生产升级先备份数据库与报告目录。
- 新增 `OBSERVABILITY_DAILY_RUN_*`、`OBSERVABILITY_RUN_*`、`OBSERVABILITY_WEEKLY_REPORT_TIMEOUT_SECONDS`、`OBSERVABILITY_SCHEDULE_*`、`OBSERVABILITY_MAX_*`、`OBSERVABILITY_TASK_*` 配置；已同步 `.env.example`。
- 更新 `docs/geo-monitor/observability/应用内部可观测性设计.md`、`接入与部署说明.md`、`采集任务生命周期说明.md`、`分析任务生命周期说明.md`、`ops/observability/README.md` 与根 `README.md`。
- Prometheus 增量合并 `geo-application-metrics` job 与 `metric_relabel_configs` 保留名单；不要整份覆盖 `prometheus.yml`，不删除 TSDB 历史。
- 本次未连接生产机/监控机、未重启远程容器、未执行真实付费采集/LLM smoke。
