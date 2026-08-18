# 骨架分析定时调度与 GEO 生成 Worker 合并 PLAN

- 日期：2026-08-10
- 对应规格：本目录 `SPEC.md`
- 方法：业务行为(批次投递、cron 注册)采用 Red-Green TDD;compose/env/README 为部署配置,做替代验证。

## Task 1: 批次投递服务(TDD)

- 测试:`backend/tests/geo_generate/skeleton/test_skeleton_batch.py`
  - active 项目无近期 run → 建 pending run 并 dispatch,`enqueued=1`;
  - 30 天内存在非 failed run(pending/succeeded 各验一)→ 跳过,`skipped_recent`;
  - 30 天内仅有 failed run → 仍建新 run(重试语义);
  - 非 active / 已删除项目不扫描;
  - dispatch 抛错 → 该 run 条件置 failed(`error_message="dispatch_failed"`),`failed+1`,不影响其他项目。
- 实现:
  - `repositories/skeleton.py` 新增 `has_recent_non_failed_run(db, *, project_id, since)` 与 `fail_pending_run(db, *, run_id, error_message, completed_at)`(条件 UPDATE pending→failed);
  - `services/skeleton_pipeline.py` 新增 `SkeletonBatchEnqueueResult` 与 `enqueue_skeleton_batch(db, *, dispatch, now=None, settings=None)`,复用 `create_skeleton_run`;
  - `core/config.py` 新增 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`(默认 30,gt=0,加入正整数校验列表)。

## Task 2: 批次 actor 与 scheduler 注册(TDD)

- 测试:
  - `test_skeleton_actor.py` 补:`run_skeleton_analysis_batch` 队列/queue 声明、调用批次服务并投递;
  - `backend/tests/geo_generate/test_skeleton_schedule_job.py`(或并入 actor 测试):`register_skeleton_analysis_job` 注册每日 03:00 Asia/Shanghai job;`skeleton_analysis_fire_callback` 只 `.send()` 批次 actor。
- 实现:
  - `worker/actors/skeleton_analysis.py` 新增 `run_skeleton_analysis_batch`(队列 `skeleton_analysis`,`max_retries=0`);
  - `scheduler/jobs.py` 新增 `SKELETON_ANALYSIS_JOB_ID`、`skeleton_analysis_fire_callback`、`register_skeleton_analysis_job`;
  - `scheduler/main.py` 的 `create_scheduler` 注册该 job。

## Task 3: 部署配置合并(替代验证)

- `docker-compose.yml`:新增 `worker-geo-generate`(两个 actor 模块 + `-Q optimization_analysis skeleton_analysis`,`GEO_GENERATE_WORKER_PROCESSES/THREADS` 默认 1/1),删除 `worker-optimization-analysis`、`worker-skeleton-analysis`;
- `.env.example`:替换旧 worker 变量为 `GEO_GENERATE_WORKER_*`,新增 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS=30`;
- `README.md`:worker 启动示例同步;
- 验证:`docker compose config` 通过、`rg` 确认旧服务名/变量无残留。

## Task 4: 文档与收尾

- 更新 `docs/geo-generate/FEATURE_CHANGES.md`(变更摘要、影响范围、验证方式);
- docs 局部检查(目录命名、SPEC/PLAN 齐全、内部引用);
- 运行 `backend/tests/geo_generate/skeleton`、`backend/tests/geo_generate/test_optimization_analysis_actors.py`、`backend/tests/scheduler` 及新测试;
- `git diff --check`。
