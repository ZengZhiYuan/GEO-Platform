# Monitor Run 项目流程收尾与作品引用追踪

> 本次作品引用追踪统一交付范围、审核修复和提交边界，见 [Monitor Run 与作品引用追踪变更控制报告](./work-citation-tracking-change-control-report.md#本次交付范围2026-08-12)。

## 变更摘要

监测 Run 不再因采集任务全部终态而自动进入分析。`on_observation_terminal()` 只刷新
Run 的采集计数和采集状态；调用方在自身管理的其他项目前置任务也完成后，显式调用项目流程
收尾接口。对于 `full` Run，收尾屏障成功持久化后，既有流程依次执行：

```text
采集事实落库 → 调用方其他前置任务 → finalize → 分析 → 事实完整性 → 调用 tracking trigger
```

本次删除的时间限制仅是曾讨论的 60/120 分钟项目收尾窗口。没有新增 Scheduler、硬截止、
心跳或退避扫描；现有 Provider 请求/轮询超时、Worker 安全时限和分析 stale 保护保持不变。

## API 契约

新增项目流程收尾接口，标准和 v1 监测前缀行为一致：

```http
POST /api/geo-monitoring/runs/{run_id}/finalize
POST /api/v1/geo-monitoring/runs/{run_id}/finalize
```

成功响应 `data` 包含 `run_id`、`workflow_finalized`、`workflow_finalized_at`、
`analysis_queued`、`analysis_status` 和 `citation_tracking_status`。重复 finalize 保留首次
`workflow_finalized_at`，并按当前状态幂等推进，不重复投递已经 pending/running/终态的分析。

收尾前检查 Observation、CollectionAttempt、ProviderBatch 和 Run 采集状态：仍有前置任务非
终态时返回 HTTP 409 / `40910`，并在 `data` 返回阻塞计数；不存在、跨租户或软删除 Run
统一返回 `40400`，不泄露资源；可见但已取消 Run 返回 HTTP 409 / `40910`。分析消息投递失败
返回 HTTP 503 / `50303`，已写入的收尾屏障保留，调用方可安全重试 finalize。

作品引用追踪由原 9 个公开操作扩展为 11 个，新增：

```http
GET  /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/runs/{run_id}/trigger
```

两者也支持 `/api/v1/geo-monitoring` 前缀。GET 返回 Run 的 `workflow_mode`、上游门禁、追踪状态、开始/结束时间、
累计尝试次数、确定性结果、跳过/失效时间、受控错误和 `queued=false`；POST 返回同一结构，并用
`queued` 表示本次请求是否真正取得投递权。pending 可投递，running/completed 幂等返回，
failed 可显式重置并重试，skipped 不由该接口重开。GET 唯一的上游门禁例外是未取消且已
持久化为 `skipped/fact_integrity_revoked` 的 Run，此时返回 `invalidated_at`；普通 skipped、
其他未收尾或上游未就绪的 GET，以及所有上游未就绪的 POST、可见取消或同项目存在其他活动
Run，均返回 `40910`。`full` 仅在既有收口、分析和完整性通过后可投递；`collection_only` 在采集均终态时由该 POST 先写入收口屏障、提交后再投递。采集终态处理和分析 Actor 不会自动调用 POST，具体调用位置由项目负责人决定。隐藏资源仍为 `40400`。原生成域路径不恢复。

## 数据与迁移

Alembic revision `geo_monitoring_0043` 下接 `geo_monitoring_0042`，在
`geo_monitor_run` 增加四个字段：

- `workflow_finalized_at`
- `citation_tracking_status`
- `citation_tracking_started_at`
- `citation_tracking_finished_at`

引用追踪状态为 `pending/running/completed/failed/skipped`。迁移先以 `skipped` 回填存量行，
再把新行 server default 调整为 `pending`，因此不会自动收尾、分析或回填历史 Run。本流程
继续复用 `geo_monitor_run.result_json.citation_tracking` 保存阶段审计和汇总，不新增追踪任务表
或引用事实表；引用明细仍在单条回答采集成功时写入 `ObservationCitation`。

后续 `geo_monitoring_0044` 把新作品的 `link_status` 默认值调整为 `normal`；
`geo_monitoring_0045` 为 Run 增加 `workflow_mode=full/collection_only`，并按既有
Run 来源确定模式。三份迁移形成 `0042 → 0043 → 0044 → 0045` 的单一链，当前唯一
Alembic head 为 `geo_monitoring_0045`。

## 运行、并发与恢复语义

### 持久化屏障和事实冻结

所有采集写事务与 finalize 共用锁顺序：

```text
MonitorProject（仅创建、取消、重启）
→ MonitorRun FOR UPDATE
→ ProviderBatch / Observation FOR UPDATE
→ CollectionAttempt / ObservationCitation
```

写入方先取得 Run 锁时，finalize 等待并看到最新事实；finalize 先取得锁时，晚到 callback、
轮询或 Worker 等待后返回 `ignored`，不改 Observation、Citation、Attempt 或 ProviderBatch。
外部 Provider、LLM、Broker、DNS 和作品 URL 请求不在行锁事务内执行。该协议必须由真实
PostgreSQL 双会话测试证明；SQLite 不能替代 `FOR UPDATE` 并发验收。

### 取消、项目串行与重分析

- 采集仍活动时，cancel 保持原取消采集行为。
- Observation 认领对已取消但未 finalize 的 Run 保留一个窄例外：在 Run → Observation 锁内仅把未完成 Observation 收敛为 `cancelled` 后退出，不创建 Attempt、不访问外部 Provider；其他写回和 finalize 后晚到消息仍由屏障拒绝。
- 采集已终态但尚未 finalize 时，cancel 取消整个后置流程：保留真实采集状态、事实和计数，
  将 Run、分析、报告和追踪收敛为取消/跳过，并在 `result_json.workflow_cancel` 留痕；该 Run
  随后不能 finalize，且不再阻塞同项目下一 Run。
- 未 finalize 的终态 Run、分析 pending/running 或追踪 pending/running 均继续占用项目；
  创建、调度、旧 Run 重分析和 failed 追踪重试复用同一项目锁与繁忙判断。
- 手工/强制重分析不能绕过 finalize。允许重分析时，终态追踪重置为 pending，清除当前轮
  started/finished/error/skip/invalidated/dispatch 字段，同时保留累计 `attempt_count`、追踪
  历史和分析重启历史；追踪仍为 pending/running 或同项目有其他活动 Run 时拒绝重分析。

### 分析、完整性与作品引用追踪

`full` 模式只在分析 `completed/partial_success` 且事实完整性 `passed` 后自动投递作品引用
追踪；`collection_only` 模式不依赖分析结果，公开 trigger 会先在采集事实全部终态时持久化
收口屏障，再直接基于采集事实投递。分析失败、完整性失败、功能关闭、无有效答案和 Run
取消分别以受控原因进入 skipped。报告状态不是追踪前置条件。现有作品链接检查、URL 精确
匹配版本/哈希和 summary/detail/citations 实时查询口径不变。

追踪严格限定当前 `source_run_id` 的 success + valid Observation 及 `is_citation=true` 引用。
TrackedWork/URL alias 不随 finalize 冻结；本次作品库存以
`citation_tracking_started_at` 为边界，在 PostgreSQL REPEATABLE READ 一致性快照中通过一条
CTE 聚合库存数、命中数和去重计数。后续库存变化只影响实时查询或下一次显式重跑。

追踪 Actor 分两阶段提交：Phase A 认领后立即持久化 `status=running` 和递增后的
`attempt_count`，此时 `started_at` 仍可能为 null；Phase B 开启权威一致性快照后才写
`citation_tracking_started_at`，该时间同时是库存边界。若进程在两阶段之间崩溃，状态接口会
显示 running + 已递增 attempt + null started_at，当前实现没有追踪 stale 自动恢复，需要运维
按审计状态介入。

投递前会先持久化唯一 `dispatch_token` 和 dispatch 状态，避免并发 POST 重复发送或旧失败
回写覆盖新投递。若进程在“持久化投递所有权”和“Broker 已确认/Actor 已认领”之间崩溃，
Run 可能停在 pending + dispatching/queued；公开 trigger 为避免重复消息不会抢占已有 token，
当前没有基于时间的自动回收，需结合 `result_json.citation_tracking` 运维诊断并人工恢复。
若 Broker 在当前请求内明确返回投递失败，后端会清除当前 dispatch owner、把 tracking 写为
failed 并保存脱敏错误，然后返回 HTTP 503 / `50303`；同一 trigger 可在服务恢复后显式重试。

完整性定期复查若把 passed 撤销为 failed，会将追踪置为
`skipped/fact_integrity_revoked`、写 `invalidated_at` 并保留旧统计供审计；GET 返回该失效
状态、原因和失效时间，但 `result=null`，不再把旧结果表示为有效快照。只有手工重分析并重新
通过完整性后，才能生成新快照。复查会先锁定 Run，重验未取消、已 finalize、分析终态和
`fact_integrity_status=passed`，并在同一锁事务内重新校验和应用报告；它不取得 Project 锁，
因此与重分析/删除的 Project → Run 顺序兼容，也不会让旧审计报告覆盖更新轮次。

## 文档、配置与部署影响

- 已更新采集生命周期、分析生命周期和作品引用追踪前端对接文档。
- 当前功能分支不直接修改监测总 API 文档或原型/API 映射；由集成阶段依据本 change-note
  同步 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`。
- Run 级追踪本身不新增环境变量或 Scheduler；同一交付中的链接检查配置变化见
  `work-link-direct-stream-status-check.md`。
- 部署需按既有流程执行当前单一 Alembic head；不执行存量 Run 回填，不因应用回滚默认
  downgrade 数据库。

## 验证

- 2026-08-12 审核修复以既有 `test_cancelled_run_skips_external_api` 完成 Red-Green：修复前稳定得到 `pending != cancelled`，修复后该用例 `1 passed`；取消、finalize、回调和 ProviderBatch 相邻回归为 `70 passed, 5 skipped`。
- 同一代码树完成后端全量回归：`3027 passed, 262 skipped, 0 failed`；此前由取消屏障不可达分支造成的唯一失败已清零。

- 2026-08-12 完成审核修订后的本任务范围五组不重叠专项回归为
  `452 passed, 1 skipped`；本地未配置 PostgreSQL 时 7 个真实并发用例按预期 skipped。
  更早使用隔离 PostgreSQL 的组合验收为 `7 passed, 0 skipped`，以下结果保留为更早的
  分域与全量覆盖证据。
- 本次统一提交的迁移链为 0042 → 0043 → 0044 → 0045，唯一 head 为
  `geo_monitoring_0045`；`alembic upgrade head --sql` 已验证可生成 PostgreSQL 离线 SQL。
- 116 个 `geo_monitoring` 测试文件按不超过单命令 60 秒的规模分组执行；本地默认环境不重叠
  汇总为 `1736 passed, 238 skipped`。发现的三个旧 fixture/断言已按 finalize 屏障和晚到
  写入 no-op 契约修正，受影响完整文件复跑分别为
  `21 passed, 88 skipped`、`18 passed`、`11 passed, 37 skipped`。超时命令的部分输出不计入
  验收结果。
- 隔离的 `postgres:16-alpine` 真实 PostgreSQL 验收覆盖 finalize Run 锁交错（`2 passed`）、
  追踪 MVCC 库存边界与并发去重（`2 passed`）、分析持久化与项目删除锁顺序（`1 passed`）。
- 四份本任务文档的本地链接、标题、UTF-8、11 个公开操作计数、过时措辞与敏感信息检查通过；
  `git diff --check` 通过，任务实现模块、迁移和新增测试 Ruff 通过。监测总 API/原型映射文档
  保持未修改，留待集成阶段同步。

全部自动化测试使用 Stub/mock/Fake 边界，不调用真实 Provider、LLM、作品 URL 或付费服务。
