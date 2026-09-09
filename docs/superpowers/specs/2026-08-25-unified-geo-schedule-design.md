# 统一定时任务调度表改造设计

**日期：** 2026-08-25

**修订日期：** 2026-08-26

**状态：** 复审三次修订稿，待复核

**范围：** `geo_monitor_schedule` / `geo_monitor_schedule_execution_log` 通用化、Scheduler 进程职责、Cron/Interval 任务同步、任务 Handler 注册、既有业务与维护任务迁移、兼容和发布

**不在范围：** 替换 APScheduler、将 Worker 重试迁入 Scheduler、开放平台任务给普通租户管理、执行真实付费 smoke、修改无关前端页面

## 1. 背景

项目当前存在两套定时任务配置方式：

1. 项目监测频次写入 `geo_monitor_schedule`，Scheduler 周期读取数据库并将启用行注册为 APScheduler Cron Job；
2. 优化分析、骨架分析、竞争分析订阅、事实巡检、LLM 失败日志清理和作品引用维护等任务，由 `backend/app/scheduler/main.py` 直接调用各 `register_*` 函数静态注册。

两套机制导致新增或调整非监测任务时必须修改代码并发布，业务任务无法统一启停和审计，Nacos、代码常量和数据库还可能同时控制同一调度周期。现有 `backend/app/scheduler/jobs.py` 也同时承担通用同步、监测运行触发、业务 Actor 投递和维护任务实现，职责边界不清晰。

本改造将 `geo_monitor_schedule` 提升为项目统一调度表 `geo_schedule`。除调度系统启动所必需的 bootstrap 任务外，所有业务任务和可配置的系统维护任务均通过 `geo_schedule` 调配。

## 2. 目标

1. `geo_schedule` 成为除 bootstrap 外所有定时任务触发配置的单一事实来源。
2. 同时支持项目级、全局级、业务类和系统维护类任务。
3. 同时支持 Cron 和 Interval 触发器。
4. 统一启停、配置同步、执行日志、幂等、错误隔离和运行状态观测。
5. 保持现有项目监测调度 API、`monitor_frequency` 和 MonitorRun 触发契约兼容。
6. `main.py` 只负责进程生命周期和 bootstrap，不再依赖具体业务领域。
7. 新增普通表控任务时不修改 `main.py`，只新增受控 Handler 和调度配置。
8. Scheduler 只执行轻量数据库操作或投递 Worker，不承载 LLM、外部 HTTP 和长时间批处理。

## 3. 已确认设计决策

1. `geo_monitor_schedule` 重命名为 `geo_schedule`，原主键不变。
2. `geo_monitor_schedule_execution_log` 同步重命名为 `geo_schedule_execution_log`。
3. 唯一由代码固定注册的周期任务是 `system:sync_geo_schedules`。
4. 骨架 reconciliation、事实完整性巡检、LLM 日志清理、作品引用恢复扫描和每日维护均迁入 `geo_schedule`，但标记为平台管理任务。
5. 数据库只保存受控 `task_type` 和结构化参数，不保存 Python 模块路径、函数路径或可执行表达式。
6. `geo_schedule` 决定任务何时触发；Settings/Nacos 仅保留任务内部执行参数和功能能力开关。
7. 平台任务不复用现有项目调度 CRUD；普通租户不能修改、删除或手工触发平台任务。
8. Actor 类 Handler 的执行日志 `success` 只表示成功交付 Broker，不表示异步业务最终完成。
9. 调度触发采用至少一次语义，业务 Handler 和 Actor 必须保持领域幂等。
10. 调度配置是否变化由静态字段的规范化指纹自动判断，不依赖人工维护版本号。
11. Cron 和 Interval 的幂等槽位均使用 APScheduler 提交事件给出的真实 `scheduled_run_time`，不根据回调到达时间反推。
12. 过期 `started` 日志只终态化为“投递结果未知”，不由 bootstrap 重放 Handler 或补跑历史槽位。
13. 所有表控 Handler 只做校验、轻量幂等判断和 Actor 投递；巡检、清理、维护及 MonitorRun 创建均在 Worker 执行。
14. 执行日志采用通用作用域和业务对象引用，不保留指向监测项目或 MonitorRun 的专用外键。
15. 物理表改名采用“先扩展、后改名”的两阶段发布，以保留快速应用回滚能力。
16. 计划时刻交接同时处理 `SUBMITTED` 和 `MISSED`，不使用会残留过期时刻的盲 FIFO。
17. `monitor_run` Handler 允许执行有索引的只读预检以保留现有 `skipped` 契约，Actor 内再次校验以收敛竞态。
18. expand 阶段保持旧写路径可用；最终非空约束、通用检查约束和旧索引清理延后到 contract 窗口。
19. Job 注册时的配置指纹必须在执行前与当前规范化配置比较，代际不一致时 fail closed 并等待同步重排。
20. `started` 执行租约默认 60 秒；迟到回调使用条件更新，不能覆盖恢复器已经写入的终态。
21. `skip_reason` / `error_code` 使用集中稳定词汇表，只有能证明 Broker 未接收的错误才可进入失败槽位重试白名单。
22. `EVENT_JOB_MAX_INSTANCES` 只记录容量拒绝指标，不创建并未实际进入回调的执行日志。

## 4. 任务边界

### 4.1 代码注册的 bootstrap

| Job ID | 责任 | 必须代码注册的原因 |
| --- | --- | --- |
| `system:sync_geo_schedules` | 同步数据库调度、移除失效 Job、重排配置变更 Job、收敛过期 `started` 状态 | 它负责读取 `geo_schedule`，不能依赖自身先从该表加载；否则形成启动闭环 |

Scheduler 启动校验、日志初始化、ID Generator 初始化、信号处理和优雅退出属于进程生命周期，不是表控定时任务。

### 4.2 表控业务任务

| 平台编码 | `task_type` | 作用域 | 触发类型 | 当前默认值 |
| --- | --- | --- | --- | --- |
| 无，项目行使用 ID | `monitor_run` | `project` | `cron` | 保留项目原有配置 |
| `optimization_analysis.weekly` | `optimization_analysis` | `global` | `cron` | 周一 06:00，`Asia/Shanghai` |
| `skeleton_analysis.daily` | `skeleton_analysis` | `global` | `cron` | 每日 03:00，`Asia/Shanghai` |
| `competitive_subscription.weekly` | `competitive_subscription` | `global` | `cron` | 周一 07:00，`Asia/Shanghai` |

### 4.3 表控系统维护任务

| 平台编码 | `task_type` | 触发类型 | 当前默认值 |
| --- | --- | --- | --- |
| `skeleton.reconciliation` | `skeleton_reconciliation` | `interval` | 当前配置值，缺省 60 秒 |
| `monitoring.fact_integrity_audit` | `fact_integrity_audit` | `interval` | 900 秒 |
| `system.llm_failure_log_purge` | `llm_failure_log_purge` | `cron` | 每日 03:15，Scheduler 时区 |
| `system.schedule_execution_log_purge` | `schedule_execution_log_purge` | `cron` | 每日 03:30，Scheduler 时区 |
| `work_citation.projection_recovery` | `work_citation_projection_recovery` | `interval` | 当前作品引用扫描配置值 |
| `work_citation.daily_maintenance` | `work_citation_daily_maintenance` | `cron` | 当前维护配置值，缺省每日 04:00 |

这些任务属于 `task_class=system`，但其触发时间可配置，因此不属于 bootstrap。它们由平台初始化、受平台权限保护，不出现在项目调度接口中。

## 5. 总体架构

```text
Scheduler 进程启动
  ├─ 初始化 ID Generator
  ├─ 初始化 Handler 注册表
  ├─ 注册 Job submitted/missed/max-instances 事件监听器
  ├─ 注册 system:sync_geo_schedules
  ├─ 启动前立即同步一次（自行计算 next_run_at）
  └─ 启动 APScheduler
          │
          ▼
system:sync_geo_schedules
  ├─ 读取 geo_schedule 有效行
  ├─ 校验 task_type / trigger / payload
  ├─ 新增、重排或移除 APScheduler Job
  ├─ 更新 next_run_at / sync_error_*
  └─ 将租约已过期的 started 标记为 dispatch_outcome_unknown
          │
          ▼
geo_schedule:{schedule_id}
  ├─ EVENT_JOB_SUBMITTED 保存真实 scheduled_run_time
  ├─ EVENT_JOB_MISSED 精确清理未执行时刻
  ├─ EVENT_JOB_MAX_INSTANCES 记录容量拒绝指标
  └─ execute_schedule(schedule_id, registered_fingerprint)
          ├─ 重新读取与校验调度
          ├─ 取得真实计划槽位，超时则 fail closed
          ├─ 获取执行幂等权与租约
          ├─ 通过 task_type 查找 Handler
          ├─ 在数据库事务外投递领域 Actor
          └─ 写执行终态与运行时间
```

## 6. 数据模型

### 6.1 `geo_schedule`

ORM 类从 `MonitorSchedule` 重命名为 `GeoSchedule`，移动到 `backend/app/models/schedule.py`。模型仍继承项目公共 `BaseModel`，保留原审计、租户和软删除字段。

| 字段 | 类型 | 可空 | 说明 |
| --- | --- | --- | --- |
| `id` | bigint | 否 | 原调度主键保持不变 |
| `code` | varchar(100) | 是 | 平台管理任务的稳定编码；项目监测任务为空 |
| `name` | varchar(100) | 否 | 显示名称 |
| `task_class` | varchar(20) | 否 | `business` / `system` |
| `task_type` | varchar(64) | 否 | Handler 注册键 |
| `scope_type` | varchar(20) | 否 | `project` / `global` |
| `scope_id` | bigint | 是 | 作用域对象 ID；项目任务存原 `project_id`，全局任务为空 |
| `managed_by` | varchar(20) | 否 | `project` / `platform` |
| `trigger_type` | varchar(20) | 否 | `cron` / `interval` |
| `cron_expr` | varchar(100) | 是 | Cron 表达式，仅 Cron 使用 |
| `interval_seconds` | integer | 是 | Interval 秒数，仅 Interval 使用 |
| `timezone` | varchar(64) | 是 | Cron 的 IANA 时区；Interval 不依赖墙上时间 |
| `anchor_at` | timestamptz | 是 | Interval 的 UTC 槽位锚点；Cron 为空 |
| `task_payload` | json/jsonb | 否 | Handler 参数，默认 `{}`；禁止保存密钥 |
| `enabled` | boolean | 否 | 是否启用 |
| `misfire_policy` | varchar(20) | 否 | `fire_once` / `ignore` |
| `next_run_at` | timestamptz | 是 | 下次计划触发时刻 |
| `last_run_at` | timestamptz | 是 | 最近一次终态触发的实际时刻 |
| `sync_error_code` | varchar(64) | 是 | 最近同步配置错误码 |
| `sync_error_message` | text | 是 | 最近同步错误的脱敏摘要 |
| `sync_error_at` | timestamptz | 是 | 最近同步错误时间 |

`anchor_at` 用于稳定计算 Interval 计划槽位：

```text
slot(n) = anchor_at + n × interval_seconds
```

新增或迁移 Interval 调度时必须设置 `anchor_at`。通过受控 Service/CLI 修改 `interval_seconds` 时，默认将 `anchor_at` 重置为本次配置生效时刻，使新周期从变更时刻开始，语义最直观；如运维明确需要保持原有相位，可以保留旧 anchor。事件驱动后幂等键直接使用真实 `scheduled_run_time`，因此直接 SQL 修改间隔时不再硬性要求同时修改 anchor，但运维摘要必须显示“保留相位”还是“重置相位”。

`scope_id` 是公共调度层的多态作用域引用，不建立对 `geo_monitor_project` 的数据库外键，避免公共基础设施反向依赖监测域。项目调度 Service 必须验证 `scope_type='project'` 对应项目存在且租户可访问；项目删除流程显式软删除对应 `scope_type='project' AND scope_id=:project_id` 的调度。

### 6.2 检查约束

```text
scope_type = 'project'
  → scope_id IS NOT NULL

scope_type = 'global'
  → scope_id IS NULL

trigger_type = 'cron'
  → cron_expr IS NOT NULL
  → timezone IS NOT NULL
  → interval_seconds IS NULL
  → anchor_at IS NULL

trigger_type = 'interval'
  → interval_seconds > 0
  → anchor_at IS NOT NULL
  → cron_expr IS NULL
  → timezone IS NULL

managed_by = 'platform'
  → code IS NOT NULL

managed_by = 'project'
  → scope_type = 'project'
  → task_class = 'business'
  → task_type = 'monitor_run'
  → code IS NULL
```

`task_type` 不使用数据库 Enum。新增类型必须先注册应用 Handler；未知类型不会动态导入或执行。

### 6.3 索引

1. `uq_geo_schedule_active_code`：`code` 有值且 `is_deleted=false` 的有效行唯一；
2. `uq_geo_schedule_active_project_name`：`(scope_id, name)` 在 `scope_type='project' AND scope_id IS NOT NULL AND is_deleted=false` 时唯一；
3. `ix_geo_schedule_sync_candidates`：`(task_type, trigger_type)`，部分索引谓词为 `enabled=true AND is_deleted=false`，直接匹配同步器查询；
4. `ix_geo_schedule_project_enabled`：`(scope_id, enabled)`，部分索引谓词为 `scope_type='project' AND is_deleted=false`，兼容现有项目查询；
5. `ix_geo_schedule_class_managed_enabled`：`(task_class, managed_by, enabled)`。

### 6.4 派生配置指纹

不保存、也不要求调用方维护 `config_version`。同步器每次读取行后，对下列静态字段生成配置指纹：

- `task_class`
- `task_type`
- `scope_type`
- `scope_id`
- `managed_by`
- `trigger_type`
- `cron_expr`
- `interval_seconds`
- `timezone`
- `anchor_at`
- `task_payload`
- `enabled`
- `misfire_policy`

指纹算法固定为：按固定字段集合生成 canonical JSON，键排序、紧凑分隔，时间统一为 UTC ISO-8601，JSON payload 递归排序，再计算 SHA-256。同步器将计算结果与 APScheduler Job kwargs 中的 `config_fingerprint` 比较；Job 不存在或指纹变化时才新增/重排。即使平台运维通过 SQL 修改配置而没有调用应用 Service，下一轮同步也能检测变化。

`name`、`last_run_at`、`next_run_at` 和 `sync_error_*` 不影响调度行为，不进入指纹。不得每个轮询周期无条件 `replace_existing`，否则 Interval Job 会持续重置首次运行时间而永远不触发。

### 6.5 `geo_schedule_execution_log`

ORM 类重命名为 `GeoScheduleExecutionLog`，作为公共调度层的通用日志。明确保留 `schedule_id`、`planned_fire_time`、`actual_fire_time`、`finished_at`、`idempotency_key`、状态、错误和审计字段，移除监测专用的 `project_id`、`run_id`、`blocking_run_id` 及其跨域外键，增加：

| 字段 | 说明 |
| --- | --- |
| `schedule_code` | 平台调度编码快照 |
| `task_class` / `task_type` / `trigger_type` | 执行时配置快照 |
| `scope_type` / `scope_id` | 执行时作用域快照 |
| `subject_type` / `subject_id` | Handler/Actor 回填的主要领域对象；类型为 varchar，ID 使用 varchar(128) 兼容 bigint/UUID，例如 `monitor_run` |
| `blocking_subject_type` / `blocking_subject_id` | 主动跳过时的阻塞领域对象；采用同样的多态字符串 ID |
| `attempt_count` | 同一槽位的实际尝试次数，默认 `1` |
| `lease_expires_at` | `started` 状态的执行租约 |

状态继续使用：

```text
started / success / skipped / failed
```

- `started`：已取得当前计划槽位执行权；
- `success`：Handler 已成功返回；Actor 类任务表示 Broker 已接受消息；
- `skipped`：任务因业务条件主动跳过，例如已有运行中 Run、功能能力关闭或无候选数据；
- `failed`：Handler 校验或 Broker 投递失败；`error_code=dispatch_outcome_unknown` 专门表示进程中断后无法判定是否已经投递。

执行日志记录的是调度触发结果，不替代 MonitorRun、分析批次、报告等领域实体的最终状态。

多态 `scope_*`、`subject_*` 不建立领域表外键，由各 Handler/Service 负责类型白名单和对象存在性校验。原项目 API 输出时，仅在 `scope_type='project'` 时映射 `project_id=scope_id`，仅在 `subject_type='monitor_run'` 时映射原 `run_id`/`blocking_run_id` 字段，保持外部契约兼容。

执行日志索引至少包括：

1. 全局唯一 `idempotency_key`；
2. `(schedule_id, planned_fire_time)`，支持单调度审计；
3. `(scope_id, planned_fire_time DESC, id DESC)`，部分索引谓词为 `scope_type='project' AND is_deleted=false`，支持项目执行日志倒序分页；
4. `(finished_at, id)`，部分索引限定 `status IN ('success', 'skipped', 'failed')`，支持保留期清理。

项目日志接口必须使用第 3 个索引对应的查询谓词；实施验收通过 PostgreSQL `EXPLAIN` 或等价集成测试确认没有退化为全表扫描。

PostgreSQL 部分索引谓词允许使用 `IN`，因此保留显式终态集合，不改写为更宽泛的 `status <> 'started'`。清理 Worker 使用与索引一致的复合 keyset：

```text
WHERE status IN ('success', 'skipped', 'failed')
  AND finished_at < :cutoff
  AND (finished_at, id) > (:last_finished_at, :last_id)
ORDER BY finished_at, id
LIMIT :batch_size
```

每批先选 ID 再物理删除，提交后推进 `(last_finished_at, last_id)`；实施时用 PostgreSQL `EXPLAIN` 确认使用清理部分索引。所有实际进入统一执行器的触发均记录终态日志，以保留统一审计与幂等事实；MISSED、MAX_INSTANCES 拒绝和回调前调度硬删除等未进入有效执行主体的进程事件按 §7.4/§10.2 只记结构化日志与指标。为控制 60 秒任务带来的增长，新增表控任务 `system.schedule_execution_log_purge`。其 Worker 每日分批删除超过 `SCHEDULE_EXECUTION_LOG_RETENTION_DAYS` 的终态日志，绝不删除 `started`；保留期默认 90 天且必须大于 0，批次大小属于 Worker 内部参数。仅两项 60 秒平台任务全部启用时约产生 2,880 行/天、90 天约 25.9 万行，尚未包含项目任务，数据库容量必须按“启用的高频任务 + 项目调度量”联合估算。

## 7. Trigger 与 misfire 语义

### 7.1 Cron

使用 `CronTrigger.from_crontab(cron_expr, timezone=ZoneInfo(timezone))`。执行幂等槽位直接采用 APScheduler 提交事件中的 `scheduled_run_time` 并统一转为 UTC，不根据实际回调时刻反推。

### 7.2 Interval

使用：

```text
IntervalTrigger(
  seconds=interval_seconds,
  start_date=anchor_at,
  timezone=UTC,
)
```

计划槽位由 `anchor_at` 和 `interval_seconds` 确定，不使用 Scheduler 进程启动时刻作为隐式锚点。

### 7.3 misfire

保持现有两种策略：

| 策略 | APScheduler 语义 |
| --- | --- |
| `fire_once` | `coalesce=true`、`max_instances=1`、固定 grace window，仅补最近一次 |
| `ignore` | `coalesce=true`、`max_instances=1`、`misfire_grace_time=1`，超过极短 grace 后跳过 |

本改造不增加“补跑所有遗漏槽位”。大量历史槽位补跑可能造成付费、报告重复和业务洪峰。

### 7.4 真实计划时刻传递

APScheduler 3.x 不会将 `scheduled_run_time` 作为 Job 函数参数传入，但 `EVENT_JOB_SUBMITTED` 的 `JobSubmissionEvent.scheduled_run_times` 会提供真实值。`run_job()` 仍可能在提交后根据 grace 丢弃该时刻并发送 `EVENT_JOB_MISSED`，因此 Registry 不能只监听 SUBMITTED，也不能盲目消费 FIFO 队头。

所有表控 Job 均设置 `coalesce=true` 和 `max_instances=1`，所以每次 SUBMITTED 事件最多携带一个待执行时刻。Scheduler 在启动前注册线程安全的 `SubmittedRunTimeRegistry`，按以下规则交接：

1. `EVENT_JOB_SUBMITTED`：仅处理 `geo_schedule:` 前缀 Job，将 `(job_id, scheduled_run_time, misfire_deadline)` 记为未认领；
2. `EVENT_JOB_MISSED`：按 `(job_id, scheduled_run_time)` 精确删除，并记录 `schedule_misfire_total`，绝不留下供下一次回调消费；
3. `EVENT_JOB_MAX_INSTANCES`：记录被容量限制拒绝的 Job ID、计划时刻和 `schedule_max_instances_total{task_type}`；由于 Job 回调没有进入，不向 Registry 添加条目，也不创建执行日志；
4. `execute_schedule(schedule_id, registered_fingerprint)` 记录自身 `callback_started_at`，先删除 `misfire_deadline + 100ms < callback_started_at` 的过期条目，再认领该 Job 最新且未认领的有效时刻；100ms 只吸收 APScheduler grace 检查到函数入口之间的进程内开销，不扩大业务 misfire 窗口，也不读取旧 FIFO 队头；
5. executor 可能先进入回调，因此 callback 使用 Condition/rendezvous 最多等待 2 秒；等待期间新到达的 SUBMITTED 条目可被认领；
6. 2 秒内仍无有效时刻时，记录 `scheduled_run_time_unavailable` 和被清理的条目数量并 fail closed，不调用 Handler；
7. `EVENT_JOB_EXECUTED` / `EVENT_JOB_ERROR` 对同一键执行幂等清理，作为异常路径兜底；Registry 条目的最终 TTL 为 `misfire_deadline + max(2 × SCHEDULER_POLL_SECONDS, 60s)`，避免监听器异常造成无界内存增长；
8. 多 Scheduler 实例各自维护本地 Registry，跨实例幂等仍由数据库唯一键保证。

2 秒是计划时刻的进程内交接上限，不是允许的回调延迟。默认 APScheduler executor 为 10 个线程，最坏情况下最多有 10 个回调各等待 2 秒；事件监听器运行在 Scheduler 线程，不依赖这些 executor 线程，因此不会因线程全部等待而阻断 SUBMITTED 交接。真实回调即使比计划时刻晚 60 秒以上，只要 APScheduler 已在 grace 内决定执行，仍使用事件携带的原计划时刻。

该机制同时覆盖 Cron、短 Interval、宕机超过 grace 后恢复以及 coalesce 场景，不使用“当前时刻对齐最近槽位”的近似算法。对于 `fire_once`，APScheduler 在 `_process_jobs()` 已因 `coalesce=true` 将累计时刻截为最后一个；这里处理的关键是 SUBMITTED 后又 MISSED 的残留，而不是重放累计 K 个槽位。

## 8. Handler 注册表

新增 `backend/app/scheduler/task_registry.py`。每种任务注册一个不可变定义：

```python
TaskDefinition(
    task_type="skeleton_reconciliation",
    allowed_scopes={"global"},
    allowed_trigger_types={"interval"},
    payload_model=SkeletonReconciliationPayload,
    retry_failed_slot=False,
    failed_slot_retry_window_seconds=None,
    execute=execute_skeleton_reconciliation,
)
```

注册表负责：

1. 校验 `task_type` 是否存在；
2. 校验作用域和触发类型；
3. 使用 Pydantic 校验 `task_payload`；
4. 返回受控 Handler；
5. 禁止数据库提供任意 Python 路径。

所有 payload 模型必须 `extra="forbid"`，只允许显式声明的非敏感业务参数，并递归拒绝名称包含 `password`、`token`、`secret`、`api_key`、`authorization`、`cookie` 等敏感含义的键。平台运维 CLI 和任何未来管理 API 必须调用同一注册表校验，不能直接接受任意 JSON。

首批注册类型：

```text
monitor_run
optimization_analysis
skeleton_analysis
competitive_subscription
skeleton_reconciliation
fact_integrity_audit
llm_failure_log_purge
schedule_execution_log_purge
work_citation_projection_recovery
work_citation_daily_maintenance
```

Handler 使用统一接口：

```python
def handle_schedule_task(
    context: ScheduleTaskContext,
    *,
    session_factory: sessionmaker,
) -> ScheduleExecutionResult: ...
```

`ScheduleTaskContext` 是不可变值对象，只包含 `schedule_id`、`execution_log_id`、`schedule_code`、`task_type`、`scope_type/scope_id`、`planned_fire_time`、Cron 调度时区和已通过 Pydantic 校验的 `payload`；不传 ORM 对象、活动 Session、Registry 句柄或密钥。Handler 可读取一次当前 Settings 快照，并可在自行关闭的短 Session 中执行有索引、只读、结果有上限的预检；Broker 投递前必须关闭该 Session。

Handler 不得直接执行事实巡检、日志清理、作品引用扫描/维护、批量写 SQL、LLM、外部 HTTP 或报告渲染。`monitor_run` 是只读预检的明确用例：Handler 复用监测域查询检查项目启用/暂停状态、同幂等键非失败 Run 和同项目运行中 Run；暂停或非活动分别返回 `skipped(project_paused)` / `skipped(project_inactive)`，命中既有运行冲突返回 `skipped(running_run_exists)` 并写 `blocking_subject_type='monitor_run'` / `blocking_subject_id`。项目 scope 不存在则由 Executor 在调用 Handler 前写 `failed(scope_not_found)`。预检通过后只投递 Actor；Actor 在创建 MonitorRun 前重复相同领域检查，以收敛预检与执行之间的竞态。

若竞态发生在预检之后，调度日志保持 `success`（表示 Broker 已接收），Actor 在领域日志中记录幂等复用或冲突 no-op，不反向改写为 `skipped`。这是 Actor 化后无法完全消除的时间窗口，必须在 §15 和 change-note 中明确。

`monitor_run` Actor 负责复用现有监测 Service 创建 MonitorRun 并启动采集。Actor 可用 `execution_log_id` 回填通用日志的 `subject_type/subject_id`，但不得改变 `status`、`finished_at`、`skip_reason` 或调度错误字段；Executor 的终态更新也不得覆盖 `subject_*`。两者按列分权、更新顺序无关，不能假设 Actor 一定晚于 Executor 提交终态。

任务按现有领域队列隔离：监测 Run 投递 `collection`，事实巡检投递 `analysis`，作品引用恢复和维护投递 `work_tracking`，优化/骨架/竞争任务继续使用各自现有队列；LLM 失败日志和调度日志清理进入专用 `maintenance` 队列。实施时必须在 worker 启动配置、Docker Compose 和部署清单中补齐新 Actor/队列消费者，并为每个 Actor 设置领域级幂等和 Worker 重试。

统一返回：

```python
ScheduleExecutionResult(
    status="success",  # success / skipped
    subject_type=None,  # Actor 后续可回填领域对象
    subject_id=None,
    skip_reason=None,
    details={"dispatched": True},
)
```

`details` 只记录脱敏、限长的审计信息，不保存 token、Authorization、Cookie、Prompt/回答正文或完整异常栈。

## 9. 同步流程

`system:sync_geo_schedules` 保留系统级 `SCHEDULER_POLL_SECONDS` 作为 bootstrap 自身节拍，默认 30 秒；它不属于某个表控业务任务，继续由 Settings/Nacos 提供并在 Scheduler 进程启动时读取，首期修改后需重启 Scheduler 生效，不承诺热重排 bootstrap。每次 tick 执行两个互相隔离的步骤：

```python
def bootstrap_tick():
    sync_schedule_jobs()
    recover_stale_schedule_executions()
```

### 9.1 同步算法

Release A 的同步器和执行器统一通过 `LegacyCompatibleScheduleView` 读取调度行：项目行的 `scope_id` 为空时临时取 `project_id`，其余新增分类字段为空时应用 expand 期同名兼容默认值；平台行绝不从旧项目列推导 scope。Trigger 校验、payload 校验和指纹计算全部基于这一规范化视图，而不是各自实现 fallback。该视图只做进程内映射，不回写数据库，并在 contract 确认通用列完整后删除。

1. 查询所有 `enabled=true AND is_deleted=false` 的 `GeoSchedule`，并转换为上述规范化视图；
2. 获取 APScheduler 中 `geo_schedule:` 前缀的现有 Job；
3. 移除数据库中已禁用、已软删除或不存在的 Job，并将对应 `next_run_at` 置空；
4. 对每个启用行校验 Trigger、Handler 和 payload；校验失败时移除可能残留的同 ID 旧 Job，并将 `next_run_at` 置空；
5. 基于规范化视图计算当前行的 canonical `config_fingerprint`；
6. Job 不存在时新增；Job kwargs 中指纹不同时重排；指纹相同时保持原 Job，不重置 Interval 首次运行时间；
7. 使用同一个 Trigger 对象的 `get_next_fire_time(previous_fire_time=None, now=utc_now)` 计算下次计划时刻；仅当数据库值与计算值不同时才更新 `next_run_at`；
8. 单行配置非法时写 `sync_error_*` 并跳过该行，继续同步其他任务；
9. 配置恢复正常后清空该行 `sync_error_*`。

APScheduler Job ID 统一为：

```text
geo_schedule:{schedule_id}
```

Job kwargs 至少绑定 `schedule_id` 和 `config_fingerprint`，不绑定完整 ORM 对象或数据库会话。这里的指纹不仅用于同步阶段比较，也作为回调执行前的配置代际令牌，具体消费规则见 §10。

### 9.2 启动同步

Scheduler 创建后、`scheduler.start()` 前立即同步一次。APScheduler 3.x 的 pending Job 此时尚未设置 `next_run_time`，启动同步严禁读取 `job.next_run_time`，必须按 §9.1 第 7 步自行计算。运行中的后续同步也以应用计算结果为 `next_run_at` 的权威来源；`getattr(job, "next_run_time", None)` 仅可用于诊断差异，不写回业务字段。

同步单行错误不能阻止其他任务启动；数据库不可访问、表不存在或 Handler 注册表初始化失败属于进程级错误，Scheduler 拒绝启动并返回非零状态。该设计保留启动前同步，不需要绕行未启动状态下可正常工作的 `reschedule_job`。

### 9.3 `next_run_at` 写入职责

- 项目 CRUD、平台运维 CLI 在同一写事务中按新 Trigger 计算一个 provisional `next_run_at`，用于 API 立即响应；
- 同步器注册/重排 Job 后重新计算并权威校正 `next_run_at`；
- 执行器只写 `last_run_at` 和执行日志，不写 `next_run_at`；
- 两条写路径使用 `trigger.py` 中同一个纯函数，避免计算规则分叉。
- 同步器对 `next_run_at`、`sync_error_*` 均执行“值变化才 UPDATE”，禁止每 30 秒无条件刷新所有启用行。

### 9.4 过期执行恢复

`recover_stale_schedule_executions()` 只执行状态收敛，不重放 Handler：

1. 分批选择 `status='started' AND lease_expires_at <= now()` 的行；
2. 条件更新为 `failed`，写 `error_code='dispatch_outcome_unknown'`、脱敏说明和 `finished_at`；
3. 保持原 `attempt_count`，不创建新执行记录、不投递 Actor、不补跑任何历史槽位；
4. 与正常 Handler/Broker 失败分开计量和告警，因为 Actor 可能已被 Broker 接收，不能据此判定业务失败。

如果同槽位调用恰好与恢复并发，条件更新保证只有一方改变 `started`；任何一方看到租约已经过期，都不得直接“取得恢复权并重放”。

### 9.5 执行租约参数与迟到写保护

执行租约由 Settings/Nacos 的 `SCHEDULE_EXECUTION_LEASE_SECONDS` 控制，默认 60 秒，允许范围 10～600 秒。`started` 日志创建时写入 `lease_expires_at = now_utc + lease_seconds`。所有 Handler 的职责仅限轻量预检和 Actor/Broker 投递，目标耗时不超过 30 秒；Broker 客户端超时必须低于租约，批处理和外部业务调用不得占用该租约。

首期不实现心跳续租。正常终态更新必须使用 `WHERE status='started' AND attempt_count=:owned_attempt` 的条件更新；影响行数为 0 表示租约已由恢复器或其他尝试收敛，当前迟到回调只记录 `execution_lease_lost` 日志/指标，不得覆盖既有终态，尤其不能把 `dispatch_outcome_unknown` 改写为 success。恢复器默认随 30 秒 bootstrap 运行，因此过期状态的预期收敛上界约为“租约 60 秒 + 一个轮询周期 30 秒”，而非实时故障判定。

## 10. 统一执行流程

`execute_schedule(schedule_id, registered_fingerprint)` 执行：

1. 从 `SubmittedRunTimeRegistry` 取得该次真实 `planned_fire_time`；没有时 fail closed；
2. 重新读取调度行；Release A 使用 §9.1 的 `LegacyCompatibleScheduleView`，硬删除或不存在时记录进程级 `schedule_not_found_before_fire`，因外键主体不存在而不创建执行日志；
3. 基于规范化视图重新计算当前 `config_fingerprint`，并生成幂等键：

   ```text
   schedule:{schedule_id}:{planned_fire_time_utc_iso}
   ```

4. 在短事务内尝试创建 `started` 执行日志并设置租约；若调度已禁用/软删除，则直接收敛为 `skipped(schedule_disabled_before_fire)`；若当前指纹与 `registered_fingerprint` 不同，则收敛为 `skipped(config_changed_before_fire)`，不调用 Handler，下一轮同步负责按新配置重排；
5. 指纹一致时校验 Handler、Trigger、payload 和 scope，防止非法配置进入投递；Trigger/Handler/payload 非法收敛为 `failed(invalid_schedule_config)`，项目 scope 已不存在或已删除收敛为 `failed(scope_not_found)`；
6. 唯一键冲突时读取已有日志：

   - `success` / `skipped`：当前槽位已经终态，不重复执行；唯一例外是 `monitor_run` 已关联的 MonitorRun 后续进入终态 `failed`，且仍在明确定义的重试窗口内；
   - `failed(error_code='dispatch_outcome_unknown')`：结果不确定，保持终态，不自动重试；
   - 其他 `failed`：默认不重复执行；只有 `TaskDefinition.retry_failed_slot=true`、错误属于白名单且仍在重试窗口内时，才允许原子转回 `started` 并递增 `attempt_count`；
   - `started` 且租约未过期：其他实例正在执行，当前实例退出；
   - `started` 且租约过期：按 §9.4 原子终态化为 `dispatch_outcome_unknown` 并退出，不执行 Handler；

7. 提交短事务；
8. 在事务外调用 Handler；
9. 新事务只更新 Executor 所有的 `status` / `finished_at` / `skip_reason` / 调度错误与 details 字段，不覆盖 Actor 可能已经回填的 `subject_*`；
10. 更新 `last_run_at`；
11. 失败只影响当前任务，不中断 Scheduler 和其他任务。

默认任务的 `failed` 槽位不自动再次执行，下一个正常计划槽位照常运行。`monitor_run` 为保持现有生产语义，注册：

```text
retry_failed_slot = true
failed_slot_retry_window_seconds = 3600
retryable_error_codes = {broker_dispatch_failed, handler_pre_dispatch_failed}
```

窗口判断固定为 `now_utc <= planned_fire_time + failed_slot_retry_window_seconds`。同一真实计划时刻再次到达时，只有 Broker 明确未接收、Handler 在投递前明确失败，或同幂等键 MonitorRun 已进入终态 `failed`，才可复用原日志重试并递增 `attempt_count`；非失败 MonitorRun 仍阻止重复创建。`dispatch_outcome_unknown` 明确不在白名单，不因其 `status='failed'` 而重试。

该重试分支只响应同一计划事件的重复到达，不由 bootstrap 扫描或主动生成重试 Job，也不补跑更早历史槽位。任何人工处置 `dispatch_outcome_unknown` 必须走独立受控工具并依靠 `schedule_idempotency_key` 保证领域幂等。

### 10.1 `skip_reason` 规范

`skipped` 表示调度器已确定当前槽位无需投递，而不是系统错误。Handler 和 Executor 只能写以下稳定值：

| `skip_reason` | 适用场景 | 附加信息 |
| --- | --- | --- |
| `running_run_exists` | `monitor_run` 只读预检发现同项目已有运行中 Run | 写 `blocking_run_id` / `blocking_subject_*` |
| `project_paused` | 周期触发时项目处于暂停状态 | 预期运营状态，不告警 |
| `project_inactive` | 周期触发时项目非活动状态 | 预期业务状态，不告警 |
| `feature_disabled` | Handler 对应能力总开关关闭 | 写明能力标识，不记录敏感配置值 |
| `no_candidates` | 扫描/维护任务没有符合条件的候选 | 正常空跑 |
| `config_changed_before_fire` | 已注册 Job 的指纹与执行前配置不一致 | 不使用旧配置投递，等待同步重排 |
| `schedule_disabled_before_fire` | Job 提交后调度被禁用或软删除 | 不调用 Handler |

这一定义有意把周期 `monitor_run` 的暂停/非活动项目收敛为可观察的 skipped；现有手工立即触发 API 的 BusinessException 契约不随之改变。

### 10.2 `error_code` 规范

| `error_code` | 判断边界 | 自动重试 |
| --- | --- | --- |
| `invalid_schedule_config` | 执行前复核发现 Trigger、Handler 或 payload 非法 | 否，等待配置修复和同步 |
| `scope_not_found` | 调度引用的项目已不存在或已删除 | 否 |
| `handler_pre_dispatch_failed` | Handler 在调用 Broker 前明确失败 | 仅 TaskDefinition 白名单允许 |
| `broker_dispatch_failed` | Broker 明确返回“未接收/拒绝”，可以确认消息未入队 | 仅 TaskDefinition 白名单允许 |
| `dispatch_outcome_unknown` | 发送超时、连接中断、进程崩溃等无法确认 Broker 是否接收 | 否，需受控人工处置 |
| `execution_lease_lost` | 迟到回调的条件终态更新未命中；仅写进程日志/指标 | 不适用，不覆盖执行日志终态 |
| `scheduled_run_time_unavailable` | 无法取得真实计划时刻；仅写进程日志/指标 | 不适用，不创建执行日志 |
| `schedule_not_found_before_fire` | 回调执行前调度行已硬删除；仅写进程日志/指标 | 不适用，不创建执行日志 |

实现不得把 Broker 请求超时归入 `broker_dispatch_failed`；只有能证明消息未被接收的同步拒绝才属于该可重试错误。所有未知异常默认不可重试并按发生阶段映射到最保守的结果分类。

## 11. 幂等与并发

1. `geo_schedule_execution_log.idempotency_key` 继续全局唯一；
2. PostgreSQL 使用唯一键和原子租约更新保证多个 Scheduler 副本只有一个获得执行权；
3. 当前单 Scheduler 部署不依赖单实例假设保证数据正确性；
4. Broker 发送成功但日志终态提交前崩溃时，恢复只标记 `dispatch_outcome_unknown`；任何后续人工或同槽位重试仍可能重复发送，因此 Actor 必须领域幂等；
5. `monitor_run` 继续复用现有 `schedule_idempotency_key` 和计划触发时间，避免重复创建 Run；
6. 优化分析、骨架分析和竞争报告继续复用各领域已有批次/周期幂等，不在 Scheduler 复制领域规则；
7. 外部 API、LLM 和 Broker 发送不得位于数据库长事务内。

现有监测 API 的立即触发继续走监测领域 `trigger_schedule_now` 语义，使用独立手工幂等键，不伪造成 Cron/Interval 计划槽位。本改造不新增平台任务立即触发公共 API。当前 `trigger_schedule_now` 创建 MonitorRun、但不创建 `geo_schedule_execution_log`；Release A 保持该契约，因此不存在项目/通用执行日志的手工触发双写。若未来需要统一记录手工触发，应作为独立契约变更设计，不能在本次迁移中暗中增加日志语义。

## 12. 系统任务保护与权限

### 12.1 项目调度

现有项目调度 API 和 `monitor_frequency` 只查询或修改：

```text
scope_type = 'project'
managed_by = 'project'
task_type = 'monitor_run'
```

客户端不得传入或覆盖 `code`、`task_class`、`task_type`、`scope_type`、`scope_id`、`managed_by`、`trigger_type`、`task_payload` 和 `anchor_at`；这些字段由服务端注入。项目 API 继续接收路径参数 `project_id`，由服务端转换为 `scope_id`。

`ScheduleCreate` / `ScheduleUpdate` 必须保持显式字段白名单；Service 只能对 `PROJECT_SCHEDULE_MUTABLE_FIELDS` 与 `model_dump(exclude_unset=True)` 的交集执行赋值。未来 schema 扩字段时必须显式同步白名单和权限测试，不允许沿用无约束的泛化 `setattr`。

项目调度及其执行日志继续按关联项目执行租户校验，并写入项目所属 `tenant_id`；不得因为模型移动到公共目录而绕过现有 `ensure_project_tenant_access` 边界。

### 12.2 平台任务

`managed_by=platform` 的任务：

- 不出现在项目调度 API；
- 不随项目删除；
- 普通租户不能创建、修改、软删除或手工触发；
- 由一次性平台调度迁移命令初始化；Alembic 只负责 schema 和原监测数据回填；
- 首期通过内部 service 或运维 CLI 调整，不新增公开管理员 API；
- 允许调整 `enabled`、Trigger 和非敏感 `task_payload`，但不能修改 `code` 和 `managed_by`。

所有基于 `/schedules/{schedule_id}` 的 GET、PUT、DELETE、enable、disable 和 trigger 路径，在租户校验前先显式要求 `managed_by='project' AND scope_type='project'`；传入平台任务 ID 一律返回 404。不能依赖 `scope_id=NULL` 导致项目查询失败的偶然 fail-closed 行为。

全局平台调度及其执行日志使用 `tenant_id=NULL`，表示平台级资源；它们只允许在 Scheduler 内部或平台运维上下文读取和修改，不能被普通租户的 `tenant_id=NULL` 兼容逻辑当作公共可见资源。

平台任务缺失或配置非法时输出结构化错误和指标，但不能因为单行错误阻止其他有效任务运行。

## 13. 配置单一事实来源

### 13.1 迁入 `geo_schedule` 的配置

| 现有配置 | 新事实来源 |
| --- | --- |
| `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS` | `geo_schedule.interval_seconds` |
| `WORK_CITATION_PROJECTION_SCAN_SECONDS` | `geo_schedule.interval_seconds` |
| `WORK_CITATION_MAINTENANCE_ENABLED` | `geo_schedule.enabled` |
| `WORK_CITATION_MAINTENANCE_HOUR/MINUTE` | `geo_schedule.cron_expr` |
| `WORK_CITATION_MAINTENANCE_TIMEZONE` | `geo_schedule.timezone` |

完成兼容迁移后，上述调度字段从 Settings/Nacos 废弃，配置热更新 Hook 不再重排这些 Job。`WORK_CITATION_MAINTENANCE_ENABLED` 同时从 `run_work_citation_daily_maintenance()` 的 service 内部门禁删除：调度行禁用时不投递 Actor，已投递 Actor 和显式运维命令不再被第二个同义开关静默 no-op。该字段不作为能力总开关保留，避免与 `geo_schedule.enabled` 形成两个事实来源。

作品引用每日维护 Actor 接收本次真实 `planned_fire_time` 和调度时区，以该计划时刻作为 `maintenance_boundary`；候选到期判断不使用实际开始时间，也不再读取 `WORK_CITATION_MAINTENANCE_HOUR/MINUTE/TIMEZONE`，因此迁移触发配置不会改变现有业务边界语义。

### 13.2 继续保留在 Settings/Nacos 的配置

- Worker 进程、线程和队列；
- Scheduler bootstrap 的 `SCHEDULER_POLL_SECONDS`（默认 30 秒，重启生效）和 Scheduler 时区；
- 业务批次大小、扫描上限和执行租约 `SCHEDULE_EXECUTION_LEASE_SECONDS`（默认 60 秒，范围 10～600 秒）；
- LLM 失败日志保留天数；
- 调度执行日志保留天数与清理批次大小；
- 作品引用、链接检查等能力总开关；
- Handler 内部超时、速率限制和费用控制。

原则是：

> `geo_schedule` 决定何时触发，Settings/Nacos 决定 Handler 内部如何执行和对应能力是否可用。

能力总开关关闭但调度仍启用时，Handler 返回 `skipped` 并记录 `skip_reason=feature_disabled`，不伪装为成功。对于现有 `LLM_FAILURE_LOG_RETENTION_DAYS=0`，首个兼容版本保留 no-op，并记录同类跳过原因；后续可单独废弃“0 表示关闭”，统一使用调度 `enabled`。

`work_citation.projection_recovery` 保留当前合并 Job 的 OR 语义：

```text
projection_branch = WORK_CITATION_PROJECTION_ENABLED
link_check_branch = WORK_CITATION_TRACKING_ENABLED
                    AND WORK_TRACKING_LINK_CHECK_ENABLED
should_dispatch = projection_branch OR link_check_branch
```

- 两个分支均关闭：Handler 返回 `skipped(feature_disabled)`；
- 仅一个分支开启：投递合并 Actor，Actor 只执行该分支；
- 两个分支均开启：Actor 执行两者并分别返回计数和错误；一个分支失败不抹掉另一个分支结果。

## 14. 代码结构

建议新增或重构：

```text
backend/app/models/
└─ schedule.py
   ├─ GeoSchedule
   └─ GeoScheduleExecutionLog

backend/app/scheduler/
├─ main.py
├─ bootstrap.py
├─ executor.py
├─ trigger.py
├─ submitted_run_times.py
├─ task_registry.py
└─ handlers/
   ├─ monitoring.py
   ├─ geo_generate.py
   ├─ reports.py
   └─ maintenance.py
```

职责如下：

| 模块 | 职责 |
| --- | --- |
| `main.py` | 进程生命周期、ID Generator、信号、bootstrap 注册和启动 |
| `bootstrap.py` | 数据库任务同步、过期执行恢复 |
| `trigger.py` | Cron/Interval 校验、构建和计划槽位计算 |
| `submitted_run_times.py` | 接收 `EVENT_JOB_SUBMITTED` / `EVENT_JOB_MISSED` / `EVENT_JOB_MAX_INSTANCES`，向回调交接、清理真实计划时刻并暴露容量拒绝指标 |
| `executor.py` | 幂等、租约、通用日志和 Handler 调用 |
| `task_registry.py` | `task_type` 白名单、元数据和 payload 校验 |
| `handlers/*` | 领域适配器，只调用现有服务或投递 Actor |

`backend/app/geo_monitoring/services/schedules.py` 保留项目监测调度 CRUD、MonitorRun 创建、同项目运行冲突和监测领域幂等；通用 Trigger、同步和执行日志逻辑移入 `app.scheduler`。

现有 `resolve_missed_fire_time` 没有生产调用，本次不迁入公共 Scheduler：删除该 helper 及只验证死代码的测试。宕机恢复只遵循 APScheduler misfire/coalesce 和 §9.4 的日志收敛，不额外实现全时段补跑。

`main.py` 最终不再直接出现任何领域 `register_*`：

```python
def create_scheduler(session_factory=None):
    scheduler = BlockingScheduler(timezone=settings.SCHEDULER_TIMEZONE)
    install_scheduled_run_time_listeners(scheduler)
    register_schedule_bootstrap_job(scheduler, session_factory)
    sync_geo_schedules(scheduler, session_factory)
    return scheduler
```

新增长任务 Actor 放在现有领域模块或 `backend/app/worker/actors/schedule_maintenance.py`，不得在 `app.scheduler.handlers` 中复制领域服务实现。部署文件必须显式启动 `maintenance` 队列消费者；若运维不接受新增队列，则在实施计划确认阶段指定现有隔离队列及容量，不能静默落到默认队列。

## 15. API 兼容

现有监测调度 API 路径、请求体和响应字段保持不变：

```text
GET    /projects/{project_id}/schedules
POST   /projects/{project_id}/schedules
GET    /schedules/{schedule_id}
PUT    /schedules/{schedule_id}
DELETE /schedules/{schedule_id}
POST   /schedules/{schedule_id}/enable
POST   /schedules/{schedule_id}/disable
POST   /schedules/{schedule_id}/trigger
```

兼容要求：

1. `ScheduleOut.project_id` 在项目接口中继续非空；
2. `monitor_frequency` 只返回项目 `monitor_run`；
3. 项目删除和 delete-check 只统计/软删除项目调度；
4. 全局平台任务不进入项目概览和项目删除计数；
5. `MonitorRun.triggered_by` 继续保存原 schedule ID；
6. 项目调度执行日志接口只返回当前项目的监测调度日志；
7. 不新增前端联动要求。

响应结构保持兼容，但 `monitor_run` Actor 化带来一个必须显式披露的时间语义变化：

- `skipped(running_run_exists)` 由 Handler 的只读预检继续写入，并映射 `blocking_run_id=blocking_subject_id`；
- 周期触发遇到暂停/非活动项目时分别写 `skipped(project_paused)` / `skipped(project_inactive)`；手工 `POST /schedules/{schedule_id}/trigger` 仍返回现有 BusinessException 且不创建调度执行日志；
- `success` 从“MonitorRun 已在 Scheduler 线程创建”改为“Broker 已接收 MonitorRun Actor”；此时 `run_id` 可以暂时为 `null`；
- Actor 创建或复用 Run 后异步回填 `subject_type='monitor_run'` / `subject_id`，后续查询再映射为 `run_id`；
- 若预检后出现新的运行冲突，调度日志仍为投递 `success`，Actor 的 no-op 原因只记录在领域日志中。

这不是响应 schema 破坏，但会影响依赖“`success` 查询后立即存在 Run”的调用方，必须进入监测 change-note、生命周期说明和回归测试；前端若只展示状态无需改动，若立即跳转 Run 则需要容忍短暂 `run_id=null`。

平台调度管理 API 不在本次范围。未来如新增，必须使用独立平台管理员权限和独立 schema，不能复用项目调度写接口。

## 16. 数据库迁移

新增位于实施时实际 Alembic head 之后的一组线性 revisions；expand、最终约束/改名和后续旧列清理不得压成一个不可回退的大 revision。

### 16.1 物理表名选项与决策

| 选项 | 优点 | 代价/风险 | 决策 |
| --- | --- | --- | --- |
| 保留 `geo_monitor_schedule` 物理名，只改 ORM 和列 | 成本最低，可直接滚动发布 | 违背本次明确的统一表改名需求，长期让公共调度单一事实来源仍带监测域命名 | 不采用 |
| 直接改名并提供旧名兼容视图 | 旧读路径可能继续工作 | 旧写路径无法自然提供新的非空、多态和 payload 字段；两张表都需 `INSTEAD OF` 触发器与双向映射，增加数据漂移和清理风险 | 不采用 |
| 两阶段 expand-contract 后物理改名 | 最终满足统一命名，第一阶段可滚动，第二阶段可快速反向改名回滚 | 需要多个线性 revision、两个发布批次和一个短维护窗口 | 采用 |

物理改名本身不是 Handler/Interval 等能力的技术前提，但它是用户明确要求，并能消除长期的领域误导。因此不取消改名，改用 §17 的两阶段方案控制一次性风险。

### 16.2 结构迁移

1. expand schema revision 在旧物理表上增加通用调度字段、日志快照/租约和多态引用字段。新字段先允许 NULL；为兼容旧 schedule INSERT，临时设置 `task_class='business'`、`task_type='monitor_run'`、`scope_type='project'`、`managed_by='project'`、`trigger_type='cron'` 的 server defaults，`task_payload` 使用最终默认 `{}`；`scope_id` 仍由新应用或回填从 `project_id` 复制；
2. 同一 expand revision 将两表旧 `project_id` 改为可空，并将 schedule 旧 `cron_expr`、`timezone` 改为可空、删除旧 `timezone` server default。前者允许全局执行日志，后两者允许 Interval 平台行；旧 `ScheduleCreate` 本身会提供项目时区，因此这些变更只放宽旧 schema，不破坏旧项目写入；
3. expand 期不建立最终 NOT NULL 和跨字段检查约束，也不删除旧列/旧索引。首次回填后可并存地创建 `uq_geo_schedule_active_code` 和 §6.3/§6.5 的新索引（PostgreSQL 大表使用并发建索引策略），但旧索引继续承担滚动期旧写入约束；随后发布能够双读/双写的新应用。滚动期间旧实例产生的新行允许 `scope_id` 暂为空，新应用读取项目行时临时 fallback `scope_id <- project_id`；
4. Release A 双写/兼容路径必须逐项实现：

   - 项目 schedule CRUD、`monitor_frequency` reconcile 和项目删除同时维护 `project_id` 与 `scope_id`；
   - 通用 Executor 写项目日志时同时维护 `project_id` 与 `scope_*`，平台日志只写 `scope_*`、旧 `project_id=NULL`；
   - `monitor_run` Actor 继续写 MonitorRun，并在日志中同时维护 `run_id` 与 `subject_type/subject_id`；Handler 跳过时同时维护 `blocking_run_id` 与 `blocking_subject_*`；
   - schedule/log 读路径优先使用通用列，为 NULL 时 fallback 到旧列；同步器和 Executor 必须共同使用 §9.1 的 `LegacyCompatibleScheduleView`，不能只在 API schema 中兼容；平台行不得 fallback 为项目资源；
   - `trigger_schedule_now` 继续创建 MonitorRun 而不创建调度执行日志，故没有日志双写；迁移不得为了形式补造一条手工触发日志；
   - 旧 Scheduler 必须在平台行初始化前完全停止，不能与 API 一样滚动，因为它会把启用的平台行误识别为旧监测 Cron。

5. API 实例全部升级后重复执行幂等回填，覆盖滚动窗口内的旧写入；Release A 保留临时 defaults、旧索引和应用 fallback，使 API 可以回滚。通用字段的完整性在此阶段由新应用校验和巡检报告保证；
6. contract 维护窗口停止 API/Scheduler/相关 Worker 写入后，最后回填并验证通用列无非法 NULL，再按顺序：

   - 删除五个分类字段的 expand 临时 server defaults，保留 `task_payload={}` 的最终默认；
   - 建立并验证 §6.2 的检查约束和最终 NOT NULL，验证/补齐 §6.3/§6.5 的新索引；
   - 显式删除已被取代的 `uq_geo_monitor_schedule_project_name`、`ix_geo_monitor_schedule_project_enabled`、`ix_geo_schedule_execution_log_project_planned` 以及所有仍带旧表语义的约束/索引；
   - 删除兼容列上的监测项目/Run 外键，但暂时保留可空旧列以支持反向改名回到 Release A；
   - 在上述验证全部通过后执行一个只负责命名 contract 的独立 revision：将两张物理表分别重命名为 `geo_schedule` / `geo_schedule_execution_log`，并统一剩余索引、约束和外键名称。该 revision 的反向操作只做反向命名，不撤销通用数据。

7. contract 应用只使用 `scope_*` / `subject_*`；旧兼容列在 contract 稳定观察后由后续清理 revision 删除，不与首次改名捆绑；
8. 更新 Alembic `env.py` 的公共 schedule 模型注册；依据最终 head 重新生成/同步 `scripts/init_geo_monitoring.sql`，保证空库直接创建新物理表和全部最终约束。

历史 Alembic revision 文件不可修改。迁移测试分三类处理：

- 断言历史 revision 源码或历史切片（例如 `0003:0004`、旧 revision downgrade）的测试继续断言旧表名；
- 断言 upgrade head、当前模型 metadata、空库建表 SQL 和最终 roundtrip 现状的测试改为新表名/新字段；
- 为新 expand/contract revision 新增旧数据回填、双写兼容、物理改名、反向改名和数据保护测试。

实施时逐条核对 `backend/tests/test_migrations.py` 与 `backend/tests/test_migration_roundtrip.py` 的全部旧表名引用，按上述语义分类，不能按字符串批量替换。原评审提出“历史 revision 断言与 head 现状断言必须区分”的原则成立；逐行复核时，个别被列入影响范围的行号仍属于历史切片，应继续保留旧名。

### 16.3 原监测数据回填

```text
code = NULL
task_class = 'business'
task_type = 'monitor_run'
scope_type = 'project'
scope_id = project_id
managed_by = 'project'
trigger_type = 'cron'
interval_seconds = NULL
anchor_at = NULL
task_payload = '{}'
```

回填必须保留：

- 原调度 ID；
- 创建、更新、删除审计字段；
- 启停状态和 Cron/时区；
- `last_run_at` / `next_run_at`；
- 执行日志关联；
- `MonitorRun.triggered_by`。

原执行日志回填：`scope_type='project'`、`scope_id=project_id`；`run_id` 非空时写 `subject_type='monitor_run'` / `subject_id=CAST(run_id AS varchar)`，`blocking_run_id` 同理映射为 `blocking_subject_*`。回填后对源列与目标列做数量、空值和抽样关联核对。

### 16.4 平台任务初始化

Alembic 只创建通用 schema 并回填原监测行，不直接插入平台任务。平台任务既包含代码固定时间，也包含由 Settings/Nacos 控制周期的任务；为了让初始化使用同一套应用校验、当前有效时区和现网配置，统一由一次性、幂等命令创建：

```text
backend/.venv/Scripts/python.exe -m app.scheduler.migrate_legacy_schedule_settings
```

命令负责：

1. 读取当前有效 Settings/Nacos；
2. 读取任务注册表中的平台任务定义和默认值；
3. 按稳定 `code` 插入全部缺失的平台任务；
4. 对已有旧配置来源的任务，将当前 interval、cron、timezone 和 enabled 写入新行；
5. 已存在有效 `code` 时默认不覆盖，迁移模式下只覆盖明确的旧配置字段；
6. 不写入任何密钥或敏感配置；
7. 输出脱敏的迁移前后摘要；
8. 支持重复执行且结果一致；
9. 提供显式 legacy rollback 模式：仅将全部平台行置为 `enabled=false`、清空其 `next_run_at` 并输出核对摘要，不删除调度或执行历史；旧 Scheduler 只能在该模式执行并验收后恢复。

### 16.5 downgrade 与快速回滚

downgrade 前检查：

- 是否存在 `task_type != 'monitor_run'` 的有效或历史调度；
- 是否存在 `scope_type != 'project'` 的执行日志；
- 是否存在 Interval 调度；
- 是否存在全局平台任务执行历史。

存在任一项时拒绝将 expand schema 降回旧结构，不静默删除平台调度或审计日志。contract 改名 revision 的反向操作只把两张表改回旧物理名，不删除通用列和数据，因此可以快速回到 expand 应用；数据库备份/PITR 仍作为灾难恢复手段，而不是日常应用回滚的唯一手段。

## 17. 发布方案

采用两个可独立验收的发布批次：

**Release A：expand 与调度逻辑切换**

1. 导出当前固定任务和 Nacos 调度配置摘要并完成数据库备份；
2. 在旧物理表名上执行 expand schema revision 和首次回填；新列仍可空并带兼容 defaults，旧 `project_id` / `cron_expr` / `timezone` 已按 §16.2 放宽；
3. 发布映射旧物理表名、支持 fallback 和双写的新应用；旧 API INSERT 不提供新列仍可成功，因此 API 实例可以滚动发布；
4. 确认全部 API 实例已升级后再次幂等回填滚动窗口数据，再停止旧 Scheduler 并等待回调退出；
5. 执行一次性平台调度初始化命令，启动只含 bootstrap 的新 Scheduler，确认表控任务齐全后下线全部静态领域 Job；
6. 核对项目调度、日志、平台 `code`、指纹、Trigger、`next_run_at`、Actor 队列消费者和 `sync_error_*`；
7. 观察至少覆盖 60 秒、900 秒和一个每日任务的窗口。Release A 保持旧物理表名、兼容 defaults、旧索引和读侧 fallback；新 API 可直接回滚。若必须恢复旧 Scheduler，须先用幂等回滚命令禁用全部平台行并验证启用集合只剩项目 `monitor_run`，否则旧同步器会误注册平台任务。

“平台任务开始表控”和“静态注册停止”必须在同一 Scheduler 切换窗口完成，不能让同一业务任务被两套 Job 同时触发。

**Release B：contract 物理改名**

1. Release A 稳定后，进入短维护窗口并停止 API/Scheduler/相关 Worker 写入；
2. 执行 contract revisions：最终回填、建立最终约束和新索引、删除旧索引/领域外键、将两张表改为最终名称，并校验行数、约束和序列；
3. 发布只映射新物理表名的 contract 应用并执行启动同步；
4. 运行 read/write smoke，观察至少一个同步周期后恢复流量；
5. 若失败，立即停止写入，执行已演练的反向改名 revision，重新部署 Release A；通用列和发布期间数据全部保留；
6. 旧兼容列和外键仅在 Release B 稳定观察后另行清理。

## 18. 可观测性与错误处理

结构化日志至少包含：

```text
schedule_id
schedule_code
task_class
task_type
trigger_type
planned_fire_time
execution_log_id
attempt_count
status
skip_reason
error_code
```

建议指标：

- 当前启用/注册/配置错误调度数；
- 同步新增、重排、移除和跳过数；
- 各 `task_type`、稳定 `skip_reason` 和稳定 `error_code` 的 success/skipped/failed 数；
- 过期 `started` 收敛为 `dispatch_outcome_unknown` 的次数（与业务失败分开）；
- `schedule_misfire_total`、`schedule_max_instances_total{task_type}`、Registry 过期/TTL 清理数、`scheduled_run_time_unavailable` 次数和交接等待延迟；
- `execution_lease_lost` 次数、started 租约年龄和恢复收敛延迟；
- 实际触发相对计划槽位的延迟；
- 平台必需调度 `code` 缺失告警；
- 执行日志总量、每日增长量、最老终态时间和每次清理数量。

错误隔离规则：

- 单行配置非法不阻止其他任务同步；
- 单个 Handler 失败不关闭 Scheduler；
- 清理、巡检和维护 Actor 投递失败记录调度失败，Actor 内部失败由领域重试和领域指标负责；
- 数据库不可连接、schema 缺失或注册表初始化失败属于进程级启动失败；
- 真实计划时刻无法取得时不猜测槽位、不执行 Handler；
- 错误消息必须脱敏和限长。

## 19. 测试设计

业务行为改造采用 Red-Green TDD。先新增失败测试证明现有系统不支持通用任务、Interval 稳定同步和平台任务保护，再做最小实现。

### 19.1 模型和迁移

1. 新旧表名、列、外键、索引和约束正确；
2. expand/contract 两阶段迁移、反向改名和原监测 schedule ID/执行日志关联不变；
3. 项目/全局与 Cron/Interval 组合约束正确；
4. 平台有效 `code` 唯一；
5. 原监测行回填字段正确；
6. 平台任务初始化命令幂等并继承旧配置；
7. downgrade 数据保护生效；
8. PostgreSQL 部分唯一索引和 SQLite 测试契约均通过；
9. 历史 revision 源码/切片断言保持旧表名，head/roundtrip 断言使用新表名；
10. `scripts/init_geo_monitoring.sql` 空库结构与 Alembic head 一致；
11. expand 后用旧列集合 INSERT 项目 schedule/执行日志仍成功，全局 Cron/Interval 行允许旧 `project_id=NULL`；
12. 滚动窗口旧写入经重复回填后通用列完整，contract 才建立最终非空/检查约束；
13. contract 后旧命名索引/约束不存在，项目日志查询使用新的 scope 部分索引；
14. Release A 反向兼容和独立命名 revision 的 upgrade/downgrade 均不丢数据。

### 19.2 同步器

1. 只注册启用且未删除的任务；
2. 禁用或软删除后一个轮询周期内移除；
3. 派生指纹不变时不重排 Job；
4. 频繁同步不会推迟 Interval 下一运行时间；
5. 任一静态字段变化时正确重排 Cron/Interval；直接 SQL 修改且不存在人工版本号时同样生效；
6. 未知 `task_type` 和非法 payload 只隔离当前行并写 `sync_error_*`；
7. 配置修复后清空同步错误；
8. 启动前 pending Job 没有 `next_run_time` 时仍可完成同步并正确计算 `next_run_at`；
9. 运行中同步也不依赖 APScheduler Job 反写 `next_run_at`；
10. 非 `geo_schedule:` Job 不被误删；
11. payload 额外字段和敏感字段名被拒绝并脱敏记录；
12. `next_run_at` 与 `sync_error_*` 未变化时不执行 UPDATE，1,000 条稳定调度不会每 30 秒产生 1,000 次写入；
13. bootstrap 在进程启动时使用 `SCHEDULER_POLL_SECONDS` 默认 30 秒，任务 Trigger 配置不覆盖该系统节拍；
14. `fire_once` / `ignore` 均设置 `coalesce=true`，每次 SUBMITTED 事件最多携带一个时刻；
15. Release A 中只有旧 `project_id`、`scope_id=NULL` 的旧写入行无需等待再次回填即可被规范化、计算指纹并正常同步；
16. 已注册 Job 的指纹成为执行参数；配置在同步后、触发前变化时，旧回调不得按新旧任一配置投递，下一轮同步按新指纹重排；
17. Interval 周期变更默认重置 anchor，显式保留旧 anchor 时仍可稳定同步且使用真实计划时刻。

### 19.3 执行器

1. Cron 与 Interval 均使用 `EVENT_JOB_SUBMITTED` 的真实计划时刻；
2. 同一计划槽位只产生一条幂等日志；
3. 多 Scheduler 实例只有一个取得有效租约；
4. 活跃 `started` 不重复执行；
5. 过期 `started` 只变为 `dispatch_outcome_unknown`，不递增尝试次数、不调用 Handler；
6. Broker 明确拒绝写 `failed(broker_dispatch_failed)`；发送超时或确认不明写 `failed(dispatch_outcome_unknown)`，二者不能混用；
7. Actor 投递成功写 `success`；
8. Handler 主动跳过写正确 `skip_reason`；
9. 单任务异常不影响其他任务；
10. 日志和数据库不泄露敏感信息；
11. 回调先于 SUBMITTED 监听器时最多等待 2 秒并正确 rendezvous；回调开始延迟超过一个 Interval 周期但仍在 grace 内时使用原计划时刻；
12. SUBMITTED 后产生 MISSED 时按精确时刻清除 Registry；宕机超过 grace 恢复后的下一次正常触发只消费当前槽位；
13. 计划时刻等待超时、过期条目或 Registry TTL 清理均 fail closed，Handler 不执行且指标可见；
14. `monitor_run` 同槽位已失败 Run/明确投递前失败可在 `planned_fire_time + 3600s` 内重试，`dispatch_outcome_unknown`、非失败 Run 和其他任务终态仍去重；
15. Executor 与 Actor 分别更新终态列和 `subject_*`，两种提交顺序均不相互覆盖；
16. 执行器不写 `next_run_at`；
17. 日志清理按 `(finished_at, id)` 复合 keyset 分批删除超过保留期的终态日志，不删除 `started`，PostgreSQL `EXPLAIN` 使用对应部分索引；
18. 默认 60 秒租约到期后只由恢复器收敛；迟到 Handler 的条件终态更新不覆盖 `dispatch_outcome_unknown`，并记录 `execution_lease_lost`；
19. 每个 §10.1 skip reason 和 §10.2 error code 都有设置点、日志形态和重试分类用例；
20. `EVENT_JOB_MAX_INSTANCES` 增加计数，但不写 Registry 条目和执行日志。

### 19.4 业务回归

1. 项目调度 CRUD、启停、软删除和立即触发不变；
2. `monitor_frequency` 完整替换、同名软删除重建和租户边界不变；
3. 项目暂停/非活动继续阻止新的 MonitorRun，并分别产生 `skipped(project_paused)` / `skipped(project_inactive)` 周期执行日志；手工立即触发仍保持原 BusinessException；
4. 项目删除不影响全局平台任务；
5. 优化分析、骨架日扫和竞争订阅 Cron 行为不变；
6. 骨架 reconciliation、事实巡检、LLM 清理、作品引用恢复和维护行为不变；
7. 旧 Nacos 调度字段不再重排数据库任务；
8. 作品引用能力开关关闭时 Handler 记录 `skipped`；
9. 投影恢复两个能力分支的四种开关组合保持现有 OR 行为；
10. 每日维护使用真实计划时刻和调度时区计算 boundary；
11. `WORK_CITATION_MAINTENANCE_ENABLED` 从 Settings/Nacos 和 service 门禁移除；schedule 禁用不投递，已投递/显式运维执行不被第二道门静默跳过；
12. `monitor_run` 只读预检继续产生 `skipped(running_run_exists)` 和 `blocking_run_id`，Actor 重检覆盖竞态；
13. 重任务 Handler 只投递 Actor，不在 Scheduler 线程执行批处理；
14. 项目日志 `success` 允许短暂 `run_id=null`，Actor 回填后映射正确；
15. 用平台任务 ID 调用项目 GET/PUT/DELETE/enable/disable/trigger 均返回 404；
16. 项目更新 schema 新增字段不会绕过 `PROJECT_SCHEDULE_MUTABLE_FIELDS`；
17. `main.py` 不包含任何领域任务注册或领域任务 ID；
18. `resolve_missed_fire_time` 及仅覆盖死代码的测试已删除；
19. `trigger_schedule_now` 继续创建 MonitorRun 且不创建通用调度执行日志，Release A 不引入不存在的日志双写。

### 19.5 建议验证命令

实施时至少运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton backend\tests\geo_generate\test_optimization_analysis_actors.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_subscription.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_nacos_config.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

最终验证范围按实际改动补充，不用真实平台或付费任务做自动化测试。

## 20. 文档影响

实施阶段按实际代码行为同步：

1. 监测侧新增 `docs/change-notes/unified-geo-schedule.md`，说明表名、内部任务类型、API 兼容、测试和部署影响；必须单列 `monitor_run` 日志 `success` 改为 Actor 投递成功、`run_id` 可短暂为空、周期暂停/非活动改记 skipped、手工触发不写通用执行日志以及预检后竞态 no-op 的观察语义变化；
2. 更新 `docs/geo-monitor/采集任务生命周期说明.md` 中项目定时 Run 和系统维护任务来源；
3. 更新 `docs/geo-monitor/ER图.md` 和 `docs/geo-monitor/数据流转说明.md` 中的表名、关系和调度数据流；
4. 更新 README、配置说明和 `.env.example`，废弃已迁入数据库的调度字段及 service 内 `WORK_CITATION_MAINTENANCE_ENABLED` 门禁，并增加执行日志保留参数及 maintenance worker/queue；
5. 同步 `scripts/init_geo_monitoring.sql`，使空库结构与最终 Alembic head 一致；
6. 更新 `docs/geo-generate/FEATURE_CHANGES.md`，记录优化分析、骨架日扫和 reconciliation 从代码注册改为统一表控；
7. 当前功能分支不直接修改监测总 API 文档和原型映射，按仓库集成规则由 `test` 或指定集成分支统一同步。

本主题是跨域调度基础设施改造，不新建 `docs/geo-generate/<分组>/YYYY-MM-DD-功能名/` 产品主题目录；实现时只同步受影响的既有 GEO Generate 规格引用和 `FEATURE_CHANGES.md`。本设计复审确认后、开始编码前，使用 writing-plans 产出 `docs/superpowers/plans/2026-08-26-unified-geo-schedule.md`，按 expand、逻辑切换、contract 和清理拆分可验证任务。

历史 Alembic revision、已归档规格、计划和 change-note 中对旧表名的历史事实不做批量改写；只更新描述当前结构和运行行为的活文档。

本设计文档本身不改变运行行为，因此创建本文件时无需提前更新 change-note 或 `FEATURE_CHANGES.md`。

## 21. 完成标准

- 数据库中使用 `geo_schedule` 和 `geo_schedule_execution_log`，不再存在旧物理表名；
- 原项目监测调度和执行历史完整保留；
- 除 `system:sync_geo_schedules` 外，所有周期任务均由 `geo_schedule` 控制；
- `main.py` 不依赖具体业务领域，也不静态注册领域任务；
- Cron 和 Interval 均使用确定性计划槽位；
- 计划槽位来自 APScheduler submitted 事件，回调延迟不会改变幂等键；
- MISSED 事件会精确清理计划时刻，宕机超过 grace 后不会把旧槽位交给下一次回调；
- 频繁同步不会重置 Interval Job；
- 稳定 `next_run_at` 和同步状态不会被每 30 秒无条件重写；
- 配置指纹自动检测 Service、CLI 和直接 SQL 的静态字段变化；
- 已注册指纹在执行前被实际比较，旧代 Job 不会在配置变化后继续投递；
- 普通租户无法管理平台任务；
- 单个无效任务不会阻止其他有效任务运行；
- 同一计划槽位具备数据库幂等；过期租约只收敛为投递结果未知，不重放历史 Handler；
- 执行租约默认值、允许范围、Handler 时限和迟到终态写保护均已定义并验证；
- `monitor_run` 保留同槽位失败重试，其他任务默认失败终态；
- `dispatch_outcome_unknown` 不自动重试，`monitor_run` 重试窗口固定为计划时刻后 3,600 秒；
- Actor 类任务保持至少一次投递和领域幂等；
- `monitor_run` 运行冲突预检继续保留 `skipped` / `blocking_run_id` 契约；
- skip reason 与 error code 使用集中词汇表，暂停/非活动、配置代际变化、Broker 明确拒绝和投递结果未知可稳定区分；
- Scheduler 线程不执行事实巡检、批量清理或作品引用维护，部署具备对应 Worker 消费能力；
- 通用执行日志不依赖监测域外键，并有可验证的保留与分批清理策略；
- 重叠触发被 `max_instances=1` 拒绝时有指标可见，且不会伪造执行日志；
- 项目执行日志分页使用 scope 部分索引，不扫描全表；
- 调度时间在 `geo_schedule` 中只有一个事实来源；
- 作品引用每日维护不再读取第二个 `WORK_CITATION_MAINTENANCE_ENABLED` service 门禁；
- `next_run_at` 由写 Service provisional 计算、同步器权威校正，执行器不写；
- Release B 失败可反向改名并回到 Release A，无需丢弃通用数据；
- Release A 旧 API 写入、同步器/执行器规范化 fallback、滚动期回填以及旧 Scheduler 回滚前平台行禁用均已演练；
- 迁移、专项回归、Alembic 验证、文档影响和发布核对均完成；
- 改动不包含真实凭证、敏感业务正文、乱码或无关修改。

## 22. 设计评审意见处置

| 评审项 | 评估 | 设计处置 |
| --- | --- | --- |
| P0-1 启动前读取 `next_run_time` | 合理，已用 APScheduler 3.11.3 验证 pending Job 读取会抛 `AttributeError` | §9 改为 Trigger 自算，禁止启动同步反读 Job |
| P0-2 过期 `started` 恢复语义空洞 | 合理 | §9.4 固定为 `dispatch_outcome_unknown` 终态化，不重放 |
| P0-3 人工 `config_version` 静默失效 | 合理 | §6.4 删除版本字段，改为 canonical SHA-256 指纹 |
| P1-1 漏掉全量建表 SQL | 合理 | §16.2、§20 纳入 `scripts/init_geo_monitoring.sql` |
| P1-2 迁移测试影响面 | 合理：原评审已经提出历史 revision 与 head 断言必须分类；逐行复核补充纠正个别行号归类 | §16.2 明确三类测试及逐条分类规则 |
| P1-3 高频日志无保留策略 | 合理 | 新增表控清理任务，默认保留 90 天、分批只删终态 |
| P1-4 `monitor_run` 失败重试被改变 | 合理 | §10 保留同槽位失败 Run/明确投递失败的重试语义 |
| P1-5 作品引用维护 boundary 被误当调度配置 | 合理 | §13 用真实计划时刻和调度时区派生 boundary |
| P1-6 回调时间反推短 Interval 槽位不可靠 | 合理 | §7.4 使用 `EVENT_JOB_SUBMITTED` + 有界 rendezvous |
| P1-7 重任务占用 Scheduler 线程 | 合理 | §8 要求全部重任务投递领域 Actor，并补 Worker/queue 部署 |
| P1-8 通用 Result 与监测专用日志列冲突 | 合理 | §6.5 改为 `scope_*` / `subject_*` 多态引用，移除最终跨域外键 |
| P2 Interval 时区约束 | 合理 | §6.2 增加 `timezone IS NULL` |
| P2 项目唯一索引与同步索引 | 合理 | §6.3 明确项目部分谓词，改用匹配真实查询的部分索引 |
| P2 `next_run_at` 双写 | 合理 | §9.3 划分 provisional/authoritative 写入，执行器不写 |
| P2 项目更新字段白名单 | 合理 | §12.1 增加 schema + Service 双白名单硬约束 |
| P2 平台任务 ID 防护测试 | 合理 | §12.2 显式守卫，§19.4 覆盖六类接口 |
| P2 作品引用恢复 OR 开关语义 | 合理 | §13.2 明确四种开关组合和分支结果 |
| P2 `resolve_missed_fire_time` 去向 | 合理 | §14 决定删除，不迁移死代码 |
| P2 活文档旧表名遗漏 | 合理 | §20 增补 ER 图、数据流转、生命周期和安装 SQL |
| P2 payload 密钥防护 | 合理 | §8 使用 `extra=forbid`、字段白名单和敏感键递归拒绝 |
| P2 PLAN 与 GEO Generate 文档位置 | 部分合理：实施前应有 PLAN；但该主题不是新的 GEO Generate 产品能力 | §20 指定 Superpowers PLAN 路径，不新建生成域产品主题 |
| 重新评估物理改名 | 成本与风险判断合理；取消改名不符合本次明确目标 | §16.1 保留改名，采用 expand-contract 和可演练反向改名回滚 |

## 23. 复审意见处置

| 复审项 | 评估 | 设计处置 |
| --- | --- | --- |
| P0-1 SUBMITTED FIFO 与 MISSED 冲突 | 核心问题合理；但 `coalesce=true` 的 `fire_once` 每次提交最多一个时刻，并非累计 K 个全部入队 | §7.3/§7.4 统一 coalesce，监听 MISSED 精确清理，按有效最新条目认领并增加 TTL/超时用例 |
| P1-1 expand 期旧 `project_id` 非空 | 合理；进一步核验发现 Interval 行还要求放宽旧 `cron_expr` / `timezone` | §16.2 在 expand 同时放宽两表 `project_id` 及 schedule 的 Cron 专用旧列 |
| P1-2 Actor 化丢失 `running_run_exists` skip | 合理 | §8 选择只读索引预检方案，Handler 写 skipped/blocking subject，Actor 再检收敛竞态 |
| P1-3 项目日志查询无索引 | 合理 | §6.5 增加项目 scope 倒序分页部分索引和查询计划验收 |
| P1-4 旧唯一索引去留不明 | 合理 | §16.2 contract 显式删除被通用索引取代的旧索引/约束 |
| P1-5 Release A 旧 INSERT 不兼容 | 合理 | expand 新列先可空并带兼容 defaults，新应用 fallback/双写，最终约束延后到 contract |
| P1-6 maintenance service 二次门禁 | 合理 | §13.1 删除 service 内同义门禁，以 schedule.enabled 为唯一启停事实 |
| P2 `monitor_run` 重试窗口未定义 | 合理 | §10 固定为 `planned_fire_time + 3600s`，列出可重试错误并排除 outcome unknown |
| P2 bootstrap 同步周期未定义 | 合理 | §9/§13.2 保留 `SCHEDULER_POLL_SECONDS=30` 作为系统配置 |
| P2 `next_run_at` 写放大 | 合理 | §9.1/§9.3 要求值变化才 UPDATE，并增加稳定千行用例 |
| P2 2 秒交接窗口与“延迟 60 秒” | 部分合理：原文表达有歧义；60 秒指回调开始延迟，不是线程等待时长 | §7.4 明确固定等待 2 秒、10 线程上界及两类时间概念，§19 改写用例 |
| P2 Handler API 未定义 | 合理 | §8 定义不可变 Context、session_factory、Settings/只读查询边界和禁传对象 |
| P2 Actor 回填与终态顺序 | 风险合理，但“终态必须先提交”无法对已投递 Actor 做时序保证 | §8/§10 改为列所有权分离，两种提交顺序都不得覆盖 |
| P2 monitor 日志观察语义未披露 | 合理 | §15/§20 明确 success=Broker 接收、run_id 可短暂为空及 change-note 要求 |
| P2 expand 双写路径不具体 | 合理 | §16.2 点名 CRUD/reconcile、Executor、Actor、skip 与读侧 fallback |
| P2 §22 对原迁移评审措辞偏绝对 | 合理 | §16.2/§22 改为“分类原则一致，个别行号归类补充纠正” |

## 24. 二次修订稿复审意见处置

| 复审项 | 评估 | 依据与设计处置 |
| --- | --- | --- |
| P2-1 部分索引谓词、`finished_at` 与清理 keyset | 部分合理 | “PostgreSQL 部分索引不支持 `IN`”不成立；[PostgreSQL 部分索引文档](https://www.postgresql.org/docs/current/indexes-partial.html)允许只引用本表列的任意谓词，仓库现有作品引用并发迁移和模型也已使用 `status IN (...)` 的部分索引。§6.5 保留精确终态集合，显式列出 `finished_at`，将清理改为与 `(finished_at, id)` 索引一致的复合 keyset，并要求 PostgreSQL `EXPLAIN` 验证 |
| P2-2 同步器/执行器未点名 Release A fallback | 合理 | §9.1 定义两者共用的 `LegacyCompatibleScheduleView`，指纹和校验均基于规范化视图；§10、§16.2 和 §19.2 增加显式消费与旧写入回归 |
| P2-3 项目暂停/不存在的 skip reason 未定义 | 合理 | §10.1 集中定义 skip reason；周期暂停/非活动写 skipped，项目不存在归入 §10.2 `scope_not_found`，并保留手工触发原 BusinessException 契约 |
| P2-4 error code 分类散落 | 合理 | §10.2 集中规定设置边界和重试资格，明确 Broker 超时属于 `dispatch_outcome_unknown`，不能伪装为明确拒绝 |
| P2-5 started 租约时长未定义 | 合理 | §9.5/§13.2 定义 `SCHEDULE_EXECUTION_LEASE_SECONDS=60`、10～600 秒范围、Handler 时限、收敛上界与迟到条件更新 |
| P2-6 注册指纹在执行路径无消费者 | 合理 | §7.4/§9.1/§10 将回调签名改为携带注册指纹；执行前不一致写 `skipped(config_changed_before_fire)` 并等待同步重排 |
| P2-7 anchor 同改硬约束失去必要性 | 合理 | §6.1 改为 Service/CLI 的默认语义策略：改周期默认重置 anchor，也允许显式保留原相位；直接 SQL 不再强制同时改两列，幂等仍由真实计划时刻保证 |
| P2-8 MAX_INSTANCES 与手工触发双写遗漏 | 部分合理 | MAX_INSTANCES 盲区成立，§7.4/§18/§19 增加监听、指标和“不建执行日志”用例；但当前 `trigger_schedule_now` 根本不写调度执行日志，故不存在该日志双写，§11/§16.2 明确保留现状而不虚构新契约 |
