# 每日零点采集失败自动补录设计

## 1. 背景

当前模力指数采集通过 `COLLECTION_MOLIZHISHU_MAX_POLLS` 与
`COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS` 控制 ProviderBatch 轮询上限。在现网配置
`COLLECTION_MOLIZHISHU_MAX_POLLS=540`、
`COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS=10` 下，部分第三方 subtask 在本地轮询窗口结束后才返回结果，Run 会以
`partial_success` 或 `failed` 收敛，失败 Attempt 常见错误为
`pending: molizhishu batch poll limit exceeded`。

平台已经提供人工补录接口：

```text
POST /api/geo-monitoring/runs/{run_id}/backfill-failed-collections
```

该接口会重查具备完整第三方 task/subtask 标识的失败 Attempt，只在第三方返回有效
`completed` 结果时恢复 Observation，并按实际恢复结果刷新 Run、重排分析。当前每天早上需要人工检查当日零点的定时监测 Run；只要 Run 未完成，便手工调用该接口。

本设计把上述人工触发动作改为统一调度表控制的每日自动任务，并复用现有补录认领、幂等和执行链路，不建立第二套补录实现。

## 2. 目标与非目标

### 2.1 目标

- 每天 08:00（`Asia/Shanghai`）自动扫描当日 00:00 计划触发、但未完整完成的模力指数定时监测 Run。
- 对符合现有补录接口门禁的 Run 自动认领并投递已有
  `backfill_failed_collections(run_id, job_id)` Actor。
- 新任务必须作为 `managed_by=platform` 的全局平台任务写入 `geo_schedule`，继续以统一调度表作为触发时间和启停状态的唯一事实来源。
- API 手工触发与定时触发共用同一认领和 Broker 投递编排，保持并发幂等。
- 单个 Run 的认领或投递失败不得阻断其他 Run；第三方请求继续在数据库事务外执行。
- 提供能够区分人工触发和定时触发的审计信息、结构化日志和自动化测试。

### 2.2 非目标

- 不调整 `COLLECTION_MOLIZHISHU_MAX_POLLS`、轮询间隔或 ProviderBatch final sweep 规则。
- 不创建新的 ProviderBatch、CollectionAttempt 或第三方 task/subtask，不重新提交 Prompt。
- 不改变 `/backfill-failed-collections` 的路径、鉴权、请求体、响应字段或错误码。
- 不自动处理普通人工 Run、非零点计划 Run、非模力指数 Run、取消 Run 或仍在采集/分析的 Run。
- 按用户最新范围，本版本不实现“补录十分钟后复查”、人工处理记录表、人工处置 API 或前端页面。
- 不新增调度管理 API；平台任务仍通过现有幂等初始化命令写入 `geo_schedule`。

## 3. 现有能力与约束

### 3.1 统一调度约束

当前 Scheduler 只固定注册 `system:sync_geo_schedules`。所有业务和维护周期任务均由
`geo_schedule` 有效行同步为 APScheduler Job，Job ID 为
`geo_schedule:{schedule_id}`。平台任务由 `PLATFORM_SCHEDULE_SPECS` 定义、TaskRegistry 白名单校验，并通过以下命令幂等补建缺失行：

```powershell
backend\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing
```

因此本功能不得在 `scheduler/main.py` 增加静态 Cron，也不得用 Alembic 数据迁移绕开平台任务初始化和注册表校验。

### 3.2 现有补录门禁

`claim_collection_backfill(db, run_id)` 已在 Run 行锁内实施以下规则：

- `collection_source` 必须为 `molizhishu`；
- `collection_status=completed` 返回 `noop_completed`；
- Run 必须已终态且未取消，`collection_status` 必须为 `partial_success` 或 `failed`；
- `analysis_status` 不得为 `pending` 或 `running`；
- 当前已有 `queued` 或 `running` job 时返回原 `job_id`，不创建第二个 job；
- 没有可查询失败 Attempt 时返回 `no_eligible_attempts`。

自动任务只负责找出可能符合条件的 Run，最终资格仍以该函数在行锁内的判断为准，禁止在扫描服务中复制或放宽权威门禁。

### 3.3 定时 Run 的计划时刻

项目调度创建 MonitorRun 时已在 `result_json` 保存：

```json
{
  "schedule_idempotency_key": "schedule:{schedule_id}:{planned_fire_time}",
  "planned_fire_time": "UTC ISO-8601"
}
```

自动任务以 `planned_fire_time` 判定 Run 是否属于“当日 00:00 计划槽位”，不以
`created_at` 的分钟值替代计划时刻。这样即使 Worker 消费稍有延迟，Run 仍归属正确的调度槽位；也不会误选同一天 06:00 等其他计划 Run。

## 4. 方案选择

采用“统一调度 Handler → 扫描 Actor → 现有逐 Run 补录 Actor”的两级投递方案：

```text
geo_schedule 每日 08:00 平台行
  -> Scheduler Handler（只投递）
  -> maintenance 队列：每日失败采集扫描 Actor
  -> 扫描当日 00:00 的候选 Run ID
  -> 对每个 Run 调用共享的认领与投递编排
  -> collection 队列：既有 backfill_failed_collections(run_id, job_id)
  -> 既有候选重查、事实恢复、聚合刷新与 force 分析链路
```

不采用以下方案：

- **Scheduler Handler 直接扫描并补录：** 会让 Scheduler 承担领域批处理和较长执行，违背 Handler 只做轻量预检与 Broker 投递的约定。
- **定时任务内部调用 HTTP API：** 会引入服务自调用、鉴权凭据、网络可用性和 API 进程依赖，并把内部编排错误伪装成 HTTP 错误。
- **复制一套自动补录 Service：** 容易使人工接口与自动任务的候选、状态机和恢复口径分叉。

## 5. `geo_schedule` 平台配置

在 `PLATFORM_SCHEDULE_SPECS` 增加下列稳定规格，部署时由
`create-missing` 命令在 `geo_schedule` 中插入缺失行：

| 字段 | 值 |
| --- | --- |
| `code` | `monitoring.failed_collection_backfill` |
| `name` | `失败采集自动补录（每日）` |
| `task_class` | `system` |
| `task_type` | `failed_collection_backfill` |
| `scope_type` | `global` |
| `scope_id` | `NULL` |
| `managed_by` | `platform` |
| `trigger_type` | `cron` |
| `cron_expr` | `0 8 * * *` |
| `timezone` | `Asia/Shanghai` |
| `task_payload` | `{}` |
| `enabled` | `true` |
| `misfire_policy` | `fire_once` |

`code` 是软删除范围内唯一的稳定标识。已有有效同 code 行时，
`create-missing` 必须保持“不覆盖存量配置”的当前语义；运维后续可直接通过受控表配置调整 Cron 或启停，Settings/Nacos 不增加第二个触发开关。

TaskRegistry 新增 `failed_collection_backfill` 定义，仅允许：

```text
scope_type = global
trigger_type = cron
payload = {}
retry_failed_slot = false
```

同时把 `monitoring.failed_collection_backfill` 加入
`REQUIRED_PLATFORM_SCHEDULE_CODES`。平台任务基准数由 9 增至 10，生产任务定义总数（含项目 `monitor_run`）由 10 增至 11；相关代码注释、启动缺失 gauge 和精确数量测试必须同步更新。

## 6. 候选 Run 规则

### 6.1 目标日期

扫描 Handler 把本次 `context.planned_fire_time` 的 UTC ISO 字符串和
`context.schedule_timezone` 传给 Actor。Actor 使用显式传入的调度行时区（初始配置为
`Asia/Shanghai`）把计划时刻换算为本地日期 `target_date`，再构造：

```text
target_midnight = target_date 00:00:00 schedule_timezone
next_midnight   = target_date + 1 day 00:00:00 schedule_timezone
```

不得使用 Actor 实际消费时间推导日期，避免 08:00 消息延迟到次日后错误扫描新的日期。

### 6.2 数据库粗筛

按主键升序分批查询 Run ID，数据库条件至少包含：

```text
is_deleted = false
trigger_type = 'schedule'
collection_source = 'molizhishu'
status IN ('partial_success', 'failed')
collection_status IN ('partial_success', 'failed')
analysis_status NOT IN ('pending', 'running')
created_at >= target_midnight_utc
created_at <  next_midnight_utc
```

`created_at` 仅作为有索引的日期粗筛，权威槽位判断仍使用
`result_json.planned_fire_time`。查询只返回本批需要的 Run ID 和计划时刻数据，不预加载 Observation、Attempt 或 ProviderBatch，避免扫描阶段形成 N+1 重对象读取。

### 6.3 计划槽位精筛

对粗筛结果解析 `result_json.planned_fire_time`，换算到本次显式
`schedule_timezone` 后必须同时满足：

- 日期等于 `target_date`；
- 时、分均为 `00:00`；
- ISO 字符串带明确 UTC offset，无法解析、缺失或为 naive datetime 时跳过并记录脱敏原因。

`status=completed`、`cancelled`、手工或 retry Run、其他采集来源、非零点计划 Run 均不进入认领。虽然当前轮询上限使 08:00 基本不会出现 `collecting` 或
`analyzing`，实现仍须防御性跳过这些状态；自动任务不停止、不强制终态化这些 Run。

### 6.4 最终门禁

每个精筛 Run 都重新调用 `claim_collection_backfill`。扫描结果只是候选快照；扫描后到认领前发生的 callback、人工补录、停止或分析状态变化，均由 Run 行锁内的现有门禁处理。

## 7. 组件设计

### 7.1 Scheduler Handler

新增 `handle_failed_collection_backfill(context, *, session_factory)`：

1. 校验并使用 `context.schedule_timezone`，缺失或非法时抛出异常，由 Executor 收敛为 `handler_pre_dispatch_failed`；
2. 不持有数据库事务；
3. 向 `maintenance` 队列投递每日扫描 Actor，参数为计划时刻 UTC ISO 与显式时区；
4. 返回 `ScheduleExecutionResult(status="success")`，`details` 标记
   `dispatched=true`、`queue=maintenance`。

执行日志中的 `success` 继续只表示 Broker 已接收扫描消息，不表示所有 Run 已补录完成。无候选属于 Actor 的正常空跑结果，不反向改写 Scheduler 执行日志。

### 7.2 每日扫描 Actor

在 `app.worker.actors.schedule_tasks` 增加
`run_failed_collection_backfill_scan(planned_fire_time_iso, schedule_timezone)`：

- `queue_name="maintenance"`；
- 只负责日期计算、候选 ID 扫描和逐 Run 投递，不调用第三方 API；
- 扫描级数据库或代码异常可使用 Actor 基础设施重试；单个 Run 的业务门禁或投递失败被隔离、计数并继续处理后续 Run；
- 按固定批大小和主键 keyset 迭代，避免一次把全部候选加载到内存；批大小为内部常量，不新增运行配置。

### 7.3 共享认领与投递编排

把 API 路由中现有的“认领 → 判断是否需要投递 → Broker 发送 → 发送失败收尾”提炼为内部应用编排函数，供 API 和每日扫描 Actor 共同使用。建议接口形态：

```python
trigger_collection_backfill(
    db,
    run_id,
    *,
    dispatch,
    trigger_source,
    trigger_slot=None,
) -> CollectionBackfillTrigger
```

约束如下：

- `dispatch` 由调用方注入，领域 Service 不直接依赖 Dramatiq Actor，避免循环导入；
- 先调用现有 `claim_collection_backfill` 并提交短事务，再在事务外发送 Broker 消息；
- 仅 `queued=true`、`deduplicated=false` 且有 `job_id` 时发送；
- 同步确认发送失败时复用
  `mark_collection_backfill_dispatch_failed` 收敛 runtime；
- API 将投递异常继续映射为现有 503 契约；扫描 Actor 记录该 Run 失败并继续，不改变 API 行为；
- `noop_completed`、`no_eligible_attempts` 和活动 job 去重均视为正常结果，不重复投递。

为便于审计，在新建 runtime 时增加兼容字段：

```text
trigger_source = manual | scheduled
trigger_slot   = scheduled 时的计划时刻 UTC ISO；manual 时为 null
schedule_code  = scheduled 时为 monitoring.failed_collection_backfill
```

已有 runtime 和 API 读取端必须允许这些字段缺失；重复认领活动 job 时保留原 job 的触发来源，不覆盖为新的调用来源。

### 7.4 现有补录 Actor

`backfill_failed_collections(run_id, job_id)` 及其
`execute_collection_backfill` 主体保持唯一执行路径：

- 逐条查询既有模力指数 subtask；
- 仅合法 `completed` 结果恢复事实；
- 外部 HTTP 全部在数据库事务外；
- 每次写入前重验候选和 job；
- 最终刷新 Batch/Run 聚合；
- 只有实际恢复数大于 0 才失效完整性并 force 重排分析；
- 不自动重生成报告。

本次不得复制结果解析、Observation 成功持久化或分析重排逻辑。

## 8. 幂等、并发与失败隔离

- `geo_schedule_execution_log.idempotency_key` 保证同一 08:00 计划槽位只由一个 Scheduler 实例取得执行权。
- API 与自动任务同时触发同一 Run 时，`claim_collection_backfill` 的 Run 行锁和
  `queued/running` runtime 保证只创建一个 job；另一方取得原 `job_id` 且不再次发送。
- 扫描 Actor 因基础设施异常重复执行时，已活动的 job 会被去重；已不再符合条件的 Run 会在粗筛或最终门禁处跳过。
- 一个 Run 的 `40911/40912/40913`、无候选或 Broker 投递失败只影响该 Run，不回滚已处理的其他 Run。
- 扫描 Session 不跨 Broker 发送；补录 Actor 的第三方 HTTP 不进入数据库事务。
- 不把 Provider token、请求头、原始响应或完整异常栈写入调度 details、runtime 或业务日志。
- 已成功投递但结果未知的 Broker 场景沿用现有 at-least-once 与 Actor 幂等边界，不把超时直接判定为“明确未接收”并盲目重复发送。

## 9. 可观测性

### 9.1 调度层

`geo_schedule_execution_log` 继续记录：

- `schedule_code=monitoring.failed_collection_backfill`；
- 计划/实际触发时刻、执行状态和错误码；
- Handler 投递成功时的目标队列；
- 配置非法、缺失 Handler、Broker 明确拒绝等统一调度错误。

`schedule_required_platform_missing` gauge 的基准集合增加新 code。生产启动后若缺少该行，必须产生现有格式的逐 code warning 和缺失计数。

### 9.2 扫描层

扫描 Actor 输出一条脱敏结构化摘要，至少包含：

```text
target_date
scanned_run_count
eligible_run_count
queued_run_count
deduplicated_run_count
noop_completed_count
no_eligible_attempts_count
skipped_run_count
dispatch_failed_count
```

单 Run 日志允许记录 `run_id`、稳定结果枚举和异常类名，不记录 Prompt、答案、第三方 token 或原始响应。

### 9.3 Run 层

每个 Run 的实际补录进度和结果继续以
`result_json.collection_backfill_runtime` 为准，包括 job 状态、候选数、检查数、恢复数、pending 数、上游失败数和脱敏错误摘要；新增触发来源字段用于区分人工与自动任务。

## 10. 数据库与迁移

本功能不改变表结构，因此不新增 Alembic schema migration。需要新增的是
`geo_schedule` 平台配置数据，写入路径严格遵循现有统一调度约定：

1. 代码发布包含新的 `PLATFORM_SCHEDULE_SPECS` 与 TaskRegistry 定义；
2. 发布窗口执行一次幂等 `create-missing` 命令；
3. 核对命令摘要显示新 code 被创建，第二次执行显示 `created=0`；
4. 启动或等待 Scheduler 同步，确认该行生成 `next_run_at` 且
   `sync_error_*` 为空；
5. 不用手工 INSERT 绕开注册表和规范化校验。

已有环境和空库环境都通过同一命令补建平台行。`create-missing` 不覆盖同 code
存量行，因此上线前若已存在带外同 code 数据，应先检查其 Cron、时区、task type、scope 和管理类型，不能静默沿用错误配置。

## 11. 预计改动范围

| 文件/模块 | 设计改动 |
| --- | --- |
| `backend/app/scheduler/platform_schedules.py` | 增加第 10 个平台任务规格，更新平台任务数量说明与注册表全量校验。 |
| `backend/app/scheduler/bootstrap.py` | 把新 code 加入必需平台任务集合。 |
| `backend/app/scheduler/task_registry.py` | 注册 `failed_collection_backfill` 全局 Cron 任务。 |
| `backend/app/scheduler/handlers/maintenance.py` | 新增只投递扫描 Actor 的 Handler。 |
| `backend/app/worker/actors/schedule_tasks.py` | 新增 maintenance 队列每日扫描 Actor。 |
| `backend/app/geo_monitoring/services/scheduled_collection_backfill.py` | 新增日期/槽位判定、候选 Run keyset 扫描和逐 Run 隔离编排。 |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 提炼 API/定时任务共享的认领与投递编排，记录触发来源。 |
| `backend/app/geo_monitoring/api/runs.py` | 改为调用共享编排，保持 HTTP 契约不变。 |
| `backend/tests/scheduler/` | 更新平台任务数量、迁移、bootstrap、TaskRegistry 和 Handler 测试。 |
| `backend/tests/worker/` | 覆盖扫描 Actor 参数透传和 Service 调用。 |
| `backend/tests/geo_monitoring/` | 覆盖候选选择、跨时区、幂等、失败隔离及 API 回归。 |
| `docs/change-notes/daily-failed-collection-backfill.md` | 记录监测行为、配置数据、测试和发布影响。 |
| `docs/geo-monitor/采集任务生命周期说明.md` | 在补录章节增加每日自动触发链路及筛选边界。 |
| `README.md` | 更新平台任务数量与发布后的 `create-missing` 核对步骤。 |

功能分支不直接修改监测总 API 文档或原型映射；本功能没有 API 契约变化，change-note 仍需明确“接口与前端无变化”。

## 12. 测试设计

### 12.1 平台调度

1. `create-missing` 首次执行创建 10 个平台 code，新行字段与第 5 节完全一致；再次执行不重复、不覆盖。
2. TaskRegistry 缺少新 task type、Handler 不可调用、scope/trigger/payload 非法时初始化校验失败。
3. bootstrap 缺少新 code 时 gauge 加 1 并记录 warning；补齐后恢复为 0。
4. Handler 使用计划时刻和显式时区投递 maintenance Actor，Broker 明确失败按现有 Executor 规则收敛。

### 12.2 候选选择

1. 当日 00:00、`schedule + molizhishu + partial_success/failed` 且分析不活动的 Run 被选中。
2. `completed`、`cancelled`、`collecting`、`analyzing`、manual、retry、非模力指数和非零点计划 Run 均不被选中。
3. `created_at` 晚于 00:00、但 `planned_fire_time` 为 00:00 的延迟创建 Run仍被选中。
4. `planned_fire_time` 缺失、naive、非法或日期不匹配时安全跳过。
5. 计划时刻使用 Scheduler 提供的槽位而非 Actor 实际消费时刻；跨日延迟消费仍扫描原 target date。
6. 多批 keyset 扫描无重复、无遗漏，只返回必要字段。

### 12.3 认领与执行

1. 自动任务认领后只发送一次现有补录 Actor，并写
   `trigger_source=scheduled`、`trigger_slot` 与 `schedule_code`。
2. 人工 API 仍返回原响应结构，并写 `trigger_source=manual`。
3. 人工与自动并发触发同一 Run 时只生成一个 job，另一方返回或记录 deduplicated。
4. `noop_completed`、`no_eligible_attempts` 和分析活动门禁不发送消息。
5. 某 Run 认领或发送失败后，后续 Run 仍会处理；明确发送失败的 runtime 收敛为 failed。
6. 扫描重复消息不重复发送活动 job；既有补录 Actor 的重复消息不重复恢复事实。

### 12.4 回归与安全

- 运行现有 `test_collection_backfill_api.py`，证明候选重查、恢复、聚合和 force 分析行为不变。
- 运行 Scheduler、Worker Actor 和相关 geo_monitoring 专项测试。
- 自动化测试使用 SQLite、Stub broker、mock HTTP 和 Fake Agent LLM，不连接真实模力指数，不产生付费请求。
- 执行 `git diff --check`，检查文档链接、UTF-8、敏感信息和最终 diff。

## 13. 验收标准

1. `geo_schedule` 存在唯一有效
   `monitoring.failed_collection_backfill` 行，字段符合第 5 节，Scheduler 同步无错误且下次触发时间为每日 08:00（`Asia/Shanghai`）。
2. 每日任务只扫描其计划触发日期对应的 00:00 定时 Run，不误处理其他日期、其他时刻或人工 Run。
3. 符合门禁的 Run 自动进入与手工 API 完全相同的补录执行链路。
4. 同一 Run 的人工和自动并发不会生成两个活动 job，也不会重复恢复 Observation。
5. 单 Run 失败不会阻断同批其他 Run，外部请求不位于数据库事务内。
6. 调度执行日志、扫描摘要和 Run runtime 可以共同回答“任务是否触发、选中了哪些 Run、补录是否恢复数据”。
7. 本版本不产生人工处理表，也不执行十分钟后的状态复查。

## 14. 发布与回滚

### 14.1 发布

1. 发布前运行专项测试并备份数据库；不执行真实付费 smoke，除非获得显式授权。
2. 发布 Scheduler、API、`worker-maintenance` 和 `worker-collection` 的兼容代码。
3. 执行 `create-missing`，确认新增平台行且第二次执行幂等。
4. 确认 `geo_schedule` 行为 enabled、Cron/时区正确、`next_run_at` 已计算、
   `sync_error_*` 为空，并确认 maintenance/collection 队列消费者在线。
5. 首次 08:00 窗口核对执行日志、扫描摘要和目标 Run 的
   `collection_backfill_runtime`；不以 Scheduler 日志 success 代替业务完成判断。

### 14.2 回滚

- 首选止血方式是通过受控数据库操作把该平台行置为 `enabled=false` 并清空
  `next_run_at`，保留执行历史，不删除行。
- 回滚旧应用前先禁用新 code；旧版本即使看到未知 task type 也只能按单行配置错误隔离，不得影响其他调度任务。
- 本功能无 schema migration，无需数据库 downgrade；已经恢复成功的 Observation、Attempt、Batch 和 Run 事实不自动回退。
- 若仅 Actor 或扫描逻辑异常，可保持调度行禁用后回滚应用，人工补录接口继续按原契约使用。
