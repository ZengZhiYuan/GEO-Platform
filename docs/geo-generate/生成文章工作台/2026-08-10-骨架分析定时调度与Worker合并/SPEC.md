# 骨架分析定时调度与 GEO 生成 Worker 合并 SPEC

- 日期：2026-08-10
- 状态：已确认(用户于对话中确认范围与周期)
- 关联主题：`2026-08-09-信源文章骨架分析`(pipeline 与 actor 既有实现)

> **当前行为（2026-08-13 起）**：到期项目不再投递长 Actor `analyze_skeleton_run`。批次扫描建 `pending` run 后投递短 Planner `prepare_skeleton_run`；分类/组合走独立 `skeleton_task` 队列。`worker-geo-generate` 仍消费 `skeleton_analysis`（批次 / Planner / reconciliation），不再用单长 run 占住该队列。见 [骨架分析逐任务化与同步初始化 SPEC](../2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md)。下文保留本主题历史决策。
>
> **当前调度（2026-10-20 起）**：平台任务 `skeleton_analysis.daily` 每周日 22:00（Asia/Shanghai）触发，见 `docs/geo-generate/FEATURE_CHANGES.md`。下文每日 03:00 的触发时间为历史方案。

## 1. 背景与问题

1. 信源骨架分析已有 actor(~~`analyze_skeleton_run`~~ **已被覆盖（2026-08-13）**：该长 Actor 已删除；当时队列 `skeleton_analysis` 仍存在，现只承载批次扫描、短 Planner 与 reconciliation)与独立 worker 服务,但没有任何定时触发链路:scheduler 未注册 cron,代码中也没有 `.send()` 调用方,run 无法自动产生。
2. GEO 生成侧两个后台任务(优化分析、骨架分析)各占一个 docker-compose worker 服务,均为低频批处理,单独部署造成维护负担;后续新增 GEO 生成后台任务还会继续增加服务数。

## 2. 范围

### 2.1 骨架分析定时触发(每 30 天一次)

- 采用与优化分析一致的「cron 只投递、批次 actor 扫描」模式:
  - scheduler 注册每日 cron(03:00 Asia/Shanghai),回调仅 `run_skeleton_analysis_batch.send()`,不查库、不建 run。
  - 新增批次 actor `run_skeleton_analysis_batch`(队列 `skeleton_analysis`,`max_retries=0`):扫描 `status='active'` 且未删除的项目,逐项目判定是否到期,到期则建 pending run 并投递 ~~`analyze_skeleton_run`~~ **已被覆盖（2026-08-13）**：改为投递短 Planner `prepare_skeleton_run`；见逐任务化 SPEC D3 / §8.3。
- 「每 30 天一次」以数据判定而非调度器状态判定(重启安全、漏跑自愈):
  - 项目存在 `status != 'failed'` 且 `created_at >= now - interval_days` 的骨架 run 时跳过(`skipped_recent`);
  - 否则创建 run 并投递。pending/running/succeeded/partial_success 均计入「近期已有」;failed 不阻塞,次日批次自动重试。
- 周期通过配置 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`(默认 30,>0)控制。
- 单项目隔离:任一项目建 run 或投递失败不影响其他项目;投递失败时将该 pending run 条件置为 `failed`（库内 `error_summary.message="dispatch_failed"`，JSON 四键；见 [Worker 错误摘要 JSON 化 SPEC](../2026-08-11-Worker错误摘要JSON化/SPEC.md)）,避免孤儿 pending 永久屏蔽后续批次。
- 批次结果返回计数 `{enqueued, skipped_recent, failed}` 并记 INFO 日志。

### 2.2 Worker 合并

- docker-compose 新增 `worker-geo-generate`,消费 `-Q optimization_analysis skeleton_analysis`(加载两个 actor 模块),进程/线程数由 `GEO_GENERATE_WORKER_PROCESSES` / `GEO_GENERATE_WORKER_THREADS` 控制,默认 1/1。
- 删除 `worker-optimization-analysis` 与 `worker-skeleton-analysis` 两个服务及其专属环境变量(`OPTIMIZATION_ANALYSIS_WORKER_*`、`SKELETON_ANALYSIS_WORKER_*`)。
- 队列名与 actor 代码不变,消息契约无变化;监测侧 4 个 worker(collection/analysis/report/analytics-cache)不动。

## 3. 非目标

- 不改动骨架分析 pipeline 本身的阶段逻辑、状态机与参数快照。
- 手动触发 API 不在本主题交付；已由 [骨架与优化分析人工触发](../2026-08-11-骨架与优化分析人工触发/SPEC.md) 补齐（`POST .../skeleton-analysis-runs`）。~~当时为异步 POST 入队长 Actor~~ **当前行为（2026-08-13）**：该 POST 改为同步 Stage A + 分类/组合异步，见 [逐任务化 SPEC](../2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md) §8.2。
- 不引入新的任务框架或持久化 jobstore。

## 4. 关键决策

| 决策 | 理由 |
| --- | --- |
| 每日 cron + DB 到期判定,而非 30 天 IntervalTrigger | APScheduler 使用内存 jobstore,IntervalTrigger 的锚点随进程重启重置,30 天间隔在频繁发布场景下可能永不触发;DB 判定重启安全且漏跑自愈 |
| failed run 不计入近期幂等 | 与优化分析 `has_non_failed_analysis_in_week` 语义一致,失败后次日自动重试 |
| worker 按域合并而非全部合一 | 采集延迟敏感、监测分析为小时级长任务,与低频批处理混布会互相饿死 |
| 合并后默认 1 进程 1 线程 | 骨架 run 内部 Playwright 并发受 `GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY` 控制,吞吐提升优先加副本 |

## 5. 已知取舍

- ~~`worker-geo-generate` 单线程时,骨架长 run 会推迟同队列组的优化分析消息消费;两者均为低频周期任务,分钟~小时级延迟可接受。~~ **已被覆盖（2026-08-13）**：`skeleton_analysis` 上不再跑长流水线；分类/组合在独立 `worker-skeleton-task`。同进程内分类仍可能排在长 combo 之后，默认 `processes=2` 用于跨进程重叠。
- 持续失败的项目会每日重试一次骨架分析,存在 LLM 成本;与优化分析的周重试语义一致,暂不做退避。

## 6. 验收

- 批次服务:到期建 run 并投递、30 天内跳过、failed 不阻塞、投递失败置 failed,均有单测覆盖。
- 批次 actor:队列 `skeleton_analysis`、`max_retries=0`,调用批次服务并返回计数。
- scheduler:注册 `skeleton_analysis:daily_scan`(每日 03:00 Asia/Shanghai),回调只投递批次 actor。
- docker-compose:`worker-geo-generate` 存在且消费两个队列,两个旧服务删除;`.env.example`、README 同步。
- `docs/geo-generate/FEATURE_CHANGES.md` 已记录本次变更。
