# 统一调度表改造（unified-geo-schedule）

> 对应设计文档 `docs/superpowers/specs/2026-08-25-unified-geo-schedule-design.md`，实施计划 `docs/superpowers/plans/2026-08-26-unified-geo-schedule.md`。
> 本 change-note 记录功能分支最终实现事实（Alembic 单一 head `geo_monitoring_0055`）；历史迁移 revision 文件不做改写。
>
> **revision 编号顺延说明**：合并同步 origin/test 时，test 分支已合入报告再生迁移 `geo_monitoring_0051`（`20260825_0051-periodic_report_regeneration`，down=`0050`），与本分支调度链首原 `geo_monitoring_0051` 撞号。为保持迁移图线性单一 head，本分支调度链 revision 整体顺延为 **0052（expand）→ 0053（contract）→ 0054（改名）→ 0055（清理）**，链首挂在报告再生 0051 之后；本分支合并前提交中使用的 0051-0054 旧编号仅为历史记录，不在任何已执行环境中生效。

## 变更摘要

监测与平台维护的周期任务统一由公共调度表 `geo_schedule` / `geo_schedule_execution_log` 单一事实来源控制：项目监测调度、优化分析、骨架日扫与调和、竞争订阅、事实完整性巡检、LLM 失败日志清理、调度执行日志清理、作品引用投影恢复与每日维护全部迁入统一表控。Scheduler 进程只做「同步 → 注册 Trigger → 按 APScheduler 计划时刻投递」；`backend/app/scheduler/main.py` 不再静态注册任何领域任务（`scheduler/jobs.py` 已删除）。

## 数据库变化

### 最终表名（0055 head 后不再存在旧物理表名）

| 旧物理表名（已删除） | 最终表名 |
| --- | --- |
| `geo_monitor_schedule` | `geo_schedule` |
| `geo_monitor_schedule_execution_log` | `geo_schedule_execution_log` |

- `geo_schedule`：通用调度配置（`code`、`task_class`、`task_type`、`scope_type`、`scope_id`、`managed_by`、`trigger_type`、`cron_expr`、`interval_seconds`、`timezone`、`anchor_at`、`task_payload`、`enabled`、`misfire_policy`、`next_run_at`、`last_run_at`、`sync_error_code/message/at`）。监测专用兼容列（`project_id`）由 0055 删除；旧索引（`uq_geo_monitor_schedule_project_name`、`ix_geo_monitor_schedule_project_enabled`）由 0053 删除。
- `geo_schedule_execution_log`：统一执行日志（`schedule_id` FK、`planned_fire_time`、`actual_fire_time`、`finished_at`、`status`、`skip_reason`、`idempotency_key`、`error_code/message`、`details_json`、`schedule_code`、`task_class`、`task_type`、`trigger_type`、`scope_type`、`scope_id`、`subject_type`、`subject_id`、`blocking_subject_type`、`blocking_subject_id`、`attempt_count`、`lease_expires_at`）。监测专用兼容列（`project_id` / `run_id` / `blocking_run_id` 及对应 FK）由 0055 删除。
- 项目调度与执行日志均以通用 `scope_type='project'` / `scope_id`（= 项目 ID）表达；执行日志的 Run 引用以 `subject_type='monitor_run'` / `subject_id`（Run ID 字符串）多态表达。日志表不再声明指向监测域（项目 / Run）的外键。

### 迁移链（expand-contract，0052 → 0055 线性，单一 head）

| revision | 阶段 | 作用 |
| --- | --- | --- |
| `geo_monitoring_0052` | Release A expand | 旧物理表上增加通用字段、日志快照/租约与多态引用列，兼容默认值，回填原监测调度与执行日志 |
| `geo_monitoring_0053` | Release B contract 约束 | 校验通用列完整性，在线校验/补建缺失索引，建立最终 NOT NULL / CHECK 约束，删除旧约束/索引（`uq_geo_monitor_schedule_project_name`、`ix_geo_monitor_schedule_project_enabled`、`ix_geo_schedule_execution_log_project_planned`）与监测域外键 |
| `geo_monitoring_0054` | Release B contract 改名 | 两张物理表独立改名为 `geo_schedule` / `geo_schedule_execution_log`，统一剩余索引/约束/FK 名称；反向只做反向命名不撤销通用数据 |
| `geo_monitoring_0055` | Release B 稳定后清理 | 仅删除旧兼容列（无索引操作）；downgrade 只重建可空兼容列并从通用列确定性回填，不删除通用数据 |

- 0052 在旧物理表名上建立的关键部分索引（PostgreSQL，设计 §6.3/§6.5）：`uq_geo_schedule_active_code`、`uq_geo_schedule_active_project_name`、`ix_geo_schedule_sync_candidates`、`ix_geo_schedule_project_enabled`、`ix_geo_schedule_class_managed_enabled`；执行日志 `ix_geo_schedule_execution_log_scope_planned`（项目倒序分页）、`ix_geo_schedule_execution_log_finished`（`(finished_at, id)` keyset 清理）。0053 只在线校验存在性并补建缺失（离线 `--sql` 渲染跳过补建），0055 无索引操作。
- 原监测调度 ID、审计字段、启停/Cron/时区、`last_run_at`/`next_run_at`、执行日志关联与 `MonitorRun.triggered_by` 全部保留。
- 历史 revision 源码与历史切片断言继续使用旧表名，不做批量改写；描述当前结构的活文档（ER 图、数据流、生命周期、README）一律使用最终表名。

## 任务类型与平台任务

10 个 `task_type`：项目 `monitor_run`（`scope_type=project`，Cron）+ 9 个全局平台任务：

| code | task_type | 触发 | 默认时间 |
| --- | --- | --- | --- |
| `optimization_analysis.weekly` | `optimization_analysis` | cron | 每周一 06:00 Asia/Shanghai |
| `skeleton_analysis.daily` | `skeleton_analysis` | cron | 每日 03:00 Asia/Shanghai |
| `competitive_subscription.weekly` | `competitive_subscription` | cron | 每周一 07:00 Asia/Shanghai |
| `skeleton.reconciliation` | `skeleton_reconciliation` | interval | 60 秒 |
| `monitoring.fact_integrity_audit` | `fact_integrity_audit` | interval | 900 秒 |
| `system.llm_failure_log_purge` | `llm_failure_log_purge` | cron | 每日 03:15（部署时区） |
| `system.schedule_execution_log_purge` | `schedule_execution_log_purge` | cron | 每日 03:30（部署时区） |
| `work_citation.projection_recovery` | `work_citation_projection_recovery` | interval | 60 秒 |
| `work_citation.daily_maintenance` | `work_citation_daily_maintenance` | cron | 每日 04:00 Asia/Shanghai |

平台任务由一次性幂等 CLI 初始化（`backend/.venv/Scripts/python.exe -m app.scheduler.migrate_legacy_schedule_settings`，`--mode create-missing`），平台行启用集合 = 9 个 code；Release A 的 `--mode migrate-legacy` 旧配置迁移在 0055（Task 16）后不可用（CLI 返回 2 并输出「Release A 已完成」）。`--mode legacy-rollback` 保留：全部平台行置为 `enabled=false`、清空 `next_run_at`、不删除调度与执行历史，供旧 Scheduler 回滚闸门验收。

## API 兼容（项目接口 schema 不变）

- 调度 API 路径、请求体与响应字段保持不变：`GET/POST /projects/{project_id}/schedules`、`GET/PUT/DELETE /schedules/{schedule_id}`、`POST /schedules/{schedule_id}/enable|disable|trigger`、`GET /projects/{project_id}/schedule-execution-logs`。
- `ScheduleOut.project_id` 在项目接口中继续非空（由通用 `scope_type='project'` / `scope_id` 映射）；执行日志的 `run_id` / `blocking_run_id` 只从 `subject_type='monitor_run'` 多态主体映射。
- 项目删除与 delete-check 只统计/软删除项目调度（`scope_id == project_id AND scope_type='project'`）；全局平台任务不进入项目概览与项目删除计数。
- 用平台任务 ID 调用项目 GET/PUT/DELETE/enable/disable/trigger 一律返回 404；平台调度管理不属于项目接口范围，未来如需新增必须使用独立平台管理员权限与独立 schema。

### 必须披露的观察语义变化（影响依赖「success 查询后立即存在 Run」的调用方）

- **`success` 语义变化**：`success` 从「MonitorRun 已在 Scheduler 线程创建」改为「Broker 已接收 MonitorRun Actor」，此时 `run_id` 可短暂为 `null`；Actor 创建或复用 Run 后异步回填 `subject_type='monitor_run'` / `subject_id`，后续查询再映射为 `run_id`。
- **暂停 / 非活动周期日志改记 skipped**：周期触发遇到暂停 / 非活动项目分别写 `skipped(project_paused)` / `skipped(project_inactive)`；`skipped(running_run_exists)` 由 Handler 只读预检写入并映射 `blocking_run_id`。
- **手工 trigger 不写通用执行日志**：`POST /schedules/{schedule_id}/trigger` 继续创建 MonitorRun（`trigger_type=manual` 语义下的立即执行）且**不创建调度执行日志**，已有异常语义不变。
- **预检后竞态 no-op**：预检通过投递后若出现新的运行冲突，调度日志仍为投递 `success`，Actor 的 no-op 原因只记录在领域日志中。
- **项目执行日志查询的严格 scope 谓词（Release A 窗口可见性）**：项目日志查询使用严格谓词 `scope_type='project' AND scope_id=:project_id`；Release A 滚动窗口内由旧实例写入的执行日志（scope 列为 NULL）在 0053 的重复幂等回填完成前不会出现在项目日志接口中——Release A 阶段只依赖新实例 API 双写的新日志，旧实例日志需等 0053 回填后才可见。
- **入队失败观察语义（success 不等于采集启动）**：MonitorRun Actor 在 `_start_observation_collection` 入队 Observation 失败（如 broker 不可用）时，调度执行日志保持投递 `success`（Broker 已接收消息）；Actor 重试经复用路径（同幂等键已存在非失败 Run）静默 no-op，不写失败标记。采集启动失败只能通过领域 Run 生命周期观察（旧 `fire_schedule` 会在同一失败下把执行日志改写为 `failed` 供审计——该审计能力已随 Actor 投递架构移除）。
- **next_run_at 不再由触发路径反写**：`trigger_schedule_now` 与 Executor/Actor 均不写 `next_run_at`，由同步器在同步周期内权威校正；查询接口读到的 `next_run_at` 是最新同步计算值。
- 前端若只展示状态无需改动；若依赖 `success` 后立即跳转 Run，需要容忍短暂 `run_id=null`（等 Actor 回填）。

## 执行语义（调度触发链路）

- 计划时刻来自 APScheduler `EVENT_JOB_SUBMITTED` 的真实 `scheduled_run_time`（`submitted_run_times` Registry 携带）；回调先于监听器时最多等待 2 秒 rendezvous，无法取得真实计划时刻时不猜测槽位、不执行 Handler（`scheduled_run_time_unavailable`）。
- `misfire_policy=fire_once|ignore` 均设置 `coalesce=true`、`max_instances=1`；`EVENT_JOB_MISSED` 按精确计划时刻清除 Registry，宕机超过 grace 后旧槽位不会交给下一次回调；`EVENT_JOB_MAX_INSTANCES` 只增加计数指标，不写 Registry 与执行日志。
- 执行日志 `started` 写入 `lease_expires_at = now + SCHEDULE_EXECUTION_LEASE_SECONDS(60)`；过期 `started` 只由恢复器/下一次 acquire 原子收敛为 `failed(dispatch_outcome_unknown)`，不递增尝试次数、不调用 Handler，迟到回调的条件终态更新不覆盖既有终态并记 `execution_lease_lost`。
- Broker 明确拒绝写 `failed(broker_dispatch_failed)`；发送超时或确认不明写 `failed(dispatch_outcome_unknown)`，二者不混用；Handler 主动跳过写对应 `skip_reason`。
- 日志清理按 `(finished_at, id)` 复合 keyset 分批删除超过 `SCHEDULE_EXECUTION_LOG_RETENTION_DAYS(90)` 的终态日志（不删除 `started`），单批上限 `SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE(1000)`，由 `system.schedule_execution_log_purge` 表控触发。
- 平台任务 Handler 只投递领域 Actor（`run_scheduled_monitor`、`run_fact_integrity_audit`、`run_llm_failure_log_purge`、`run_schedule_execution_log_purge`、`run_work_citation_projection_recovery`、`run_work_citation_daily_maintenance_task` 等），不在 Scheduler 线程执行批处理；领域幂等与 Worker 重试语义不变。

## 配置废弃与新增

### 已删除（0055 后不再存在，剩余命中仅为历史断言元组）

- `WORK_CITATION_PROJECTION_SCAN_SECONDS`（60 秒兜底扫描时刻 → `work_citation.projection_recovery` 平台行）
- `WORK_CITATION_MAINTENANCE_ENABLED` / `WORK_CITATION_MAINTENANCE_HOUR` / `WORK_CITATION_MAINTENANCE_MINUTE` / `WORK_CITATION_MAINTENANCE_TIMEZONE`（每日维护时刻 → `work_citation.daily_maintenance` 平台行）
- `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS`（调和间隔 → `skeleton.reconciliation` 平台行）

业务内部执行参数保留：`WORK_CITATION_MAINTENANCE_BATCH_SIZE` / `WORK_CITATION_MAINTENANCE_MAX_CANDIDATES`、`GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE` / `GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE`。`WORK_CITATION_MAINTENANCE_ENABLED` 已从 Settings/Nacos 与 service 门禁移除：schedule 禁用不投递，已投递/显式运维执行不被第二道门静默跳过。

- **作品链接维护时区显式透传**：时区来源从 `WORK_CITATION_MAINTENANCE_TIMEZONE` Settings 改为调度行 `schedule_timezone`，链路为 调度行 → Handler（`handle_work_citation_daily_maintenance` 取 `context.schedule_timezone`；`handle_work_citation_projection_recovery` 读 daily maintenance 调度行）→ Actor 消息参数（`maintenance_timezone` / `schedule_timezone`）→ `execute_work_link_check` 边界计算。全链路不再回退 `WORK_CITATION_MAINTENANCE_TIMEZONE` Settings（写回边界仅保留代码级默认常量兜底，非 Settings 读取）；调度行缺失或时区非法 → 执行日志以 `handler_pre_dispatch_failed` 结束且不投递。

### 保留与新增

- `SCHEDULER_POLL_SECONDS`（默认 30）：系统级 bootstrap 节拍，重启生效，不属于某个表控业务任务；任务 Trigger 配置不覆盖该系统节拍。
- 新增 `SCHEDULE_EXECUTION_LEASE_SECONDS=60`、`SCHEDULE_EXECUTION_LOG_RETENTION_DAYS=90`、`SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE=1000`。
- maintenance Worker：新增 `worker-maintenance` 服务（Compose），`dramatiq app.worker.actors.schedule_tasks -Q maintenance --processes ${MAINTENANCE_WORKER_PROCESSES:-1} --threads ${MAINTENANCE_WORKER_THREADS:-1}`，消费 LLM 失败日志与调度执行日志清理；`schedule_tasks` 模块同时被 `worker-collection`（`run_scheduled_monitor`）、`worker-analysis`（`run_fact_integrity_audit`）、`worker-work-tracking`（投影恢复 / 每日维护）导入消费，不新增独立队列。

## 发布方案（expand-contract 两阶段）

- **Release A**（expand 与调度逻辑切换）：备份并导出配置摘要 → 执行 `geo_monitoring_0052`（含首次回填）→ 滚动发布支持 fallback/双写的新 API → 全部实例升级后重复幂等回填滚动窗口 → 停旧 Scheduler 并等待回调退出 → 一次性平台任务初始化（`create-missing`，旧配置用 `migrate-legacy`）→ 启动新 Scheduler 与 `worker-maintenance` → 核对 9 个 code、指纹、Trigger、`next_run_at` 与 `sync_error_*` → 观察至少覆盖 60 秒、900 秒与一个每日任务窗口。
- **回滚闸门**：Release A 保留旧物理表名、兼容 defaults、旧索引与读侧 fallback，新 API 可直接回滚；若必须恢复旧 Scheduler，先执行 `--mode legacy-rollback` 并验证启用集合只剩项目 `monitor_run`，否则旧同步器会误注册平台任务。「平台任务开始表控」与「静态注册停止」必须在同一 Scheduler 切换窗口完成。
- **Release B**（contract 物理改名与清理）：短维护窗口停止写入 → 0053（最终回填 + 约束/索引 + 删旧索引/领域 FK）→ 0054（物理改名，行数/序列/约束/索引/FK 校验）→ 0055（旧兼容列清理）→ 发布只映射新表名的 contract 应用。若失败可执行已演练的反向改名 revision 回到 Release A；通用列与发布期间数据全部保留。
- **数据保护**：0053 contract 前完成最终回填并验证通用列无非法 NULL（0055 upgrade 自带审计校验，任一不一致事务整体回滚）；downgrade 0054→0053 反向改名可重复读取全部通用数据；演练失败不得用 `docker compose down -v` 清库，使用专用迁移测试库重建机制。

## 演练证据引用（Gate A/B，主 Agent 独立执行）

- Gate B1 已在真实 PostgreSQL 16（专用演练库 `geo_schedule_b1_test`）验证：`test_unified_schedule_contract_explain_uses_final_indexes_on_postgresql` 在 `SET LOCAL enable_seqscan=off` 下确认项目分页查询命中 `ix_geo_schedule_execution_log_scope_planned`、`(finished_at, id)` keyset 清理查询命中 `ix_geo_schedule_execution_log_finished`，无顺序扫描；同批 contract/回填/改名/数据保护用例全部 PASS。
- Release A/B 数据与回滚演练由主 Agent 在隔离演练库独立执行并记录（升级 0052、旧列 INSERT、滚动期重复回填、`create-missing` 两次幂等：首次 created=8、二次 created=0/unchanged=9（第 9 个 code 为演练种子已存在）、`migrate-legacy` 单次执行 exit=2 并输出「Release A 已完成」（0055 后不可用，无二次幂等演练）、`legacy-rollback` 后启用集合只剩项目 `monitor_run`、0053/0054 改名与反向改名、0055 兼容列映射）；本 change-note 不重复记录演练明细。

## 测试影响

- 专项：`backend/tests/scheduler` 全套件（同步器/执行器/租约/unknown 恢复/观察语义）；`backend/tests/geo_generate/skeleton` + `test_optimization_analysis_actors.py`（优化/骨架/调和迁移后回归）；`backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`；`backend/tests/worker/test_schedule_tasks_actor.py` + `test_work_citation_projection_maintenance.py` + `test_work_citation_projection_dispatch.py`。
- 配置/迁移：`test_config.py` / `test_nacos_config.py` / `test_deployment_contract.py` / `test_migrations.py` / `test_migration_roundtrip.py`；`alembic heads` 单一 `geo_monitoring_0055 (head)`；`alembic upgrade head --sql` 离线渲染包含 0052→0055 顺序；`scripts/init_geo_monitoring.sql` 与最终 head 一致。
- 既有失败证据（交付报告已记录）：`geo_generate/skeleton` 9 个日历漂移失败（`test_skeleton_preparation.py` 7 + `test_skeleton_manual_trigger_api.py` 2，`FIXED_NOW` 2026-08-13 vs 真实时钟，经 `git archive HEAD` 干净基线对照实验证明先于本计划存在）；`test_migration_baseline.py` 2 个失败（`test_alembic_has_monitoring_migrations_in_order` / `test_alembic_migration_graph_has_one_unique_head` 硬编码 0048 head，本计划未改动该文件，需集成分支把 `EXPECTED_MIGRATIONS` 与 head 断言更新到 0055）；`test_migration_roundtrip.py` 的 PG 用例（硬编码 0045 head / 顺序污染）与 PG 门控 skip 按 fixture 处理。
- 自动化测试全部使用 SQLite + Stub broker + mock HTTP，不连真实平台/数据库。

## 部署影响

- Alembic head 升级链 0052→0055 线性；生产升级先备份数据库与报告目录；0055 的 upgrade 自带数据审计校验，生产旧列数据未回填完整时升级会失败回滚（符合预期，需先完成 Release A 回填观察）。
- 部署需新增 `worker-maintenance` 服务（或把 `-Q maintenance` 并入已有 worker 过渡）；scheduler 镜像/命令不变但职责收敛为 bootstrap 同步。
- `.env.example` / README / 生命周期 / ER 图 / 数据流文档 / `docs/geo-generate/FEATURE_CHANGES.md` 已同步；六旧触发键删除后，Nacos 中残留旧键不重排数据库任务（领域 reload hook 已删除）。

## 集成分支同步说明

本功能分支未修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（仓库集成规则）。`test` / 指定集成分支合入后需同步：

- API 文档 §2.12.1 `ScheduleExecutionLogOut`：`run_id` 可短暂为 `null`（`success` = Broker 接收后 Actor 回填）；§12 调度章节补充：周期触发遇暂停/非活动项目记 `skipped(project_paused)` / `skipped(project_inactive)`、手工 trigger 不写通用执行日志、平台任务 ID 调用项目调度接口返回 404、`next_run_at` 由同步器校正。
- 原型映射：项目调度页面行为不变（无前端联动要求）；执行日志状态/原因展示语义按上述说明对齐。
- 测试基线：`backend/tests/test_migration_baseline.py` 的 `EXPECTED_MIGRATIONS` 与 `get_heads()` 断言已由本分支随合并同步（追加 0052–0055 并改为单一 `geo_monitoring_0055 (head)`，timestamptz 白名单同步追加）；其余迁移链断言按既有分类（历史切片保留旧表名、head 断言用新表名）核对。
- 历史 revisions、归档 specs/plans/change-notes 的旧表名不做批量改写。
