# geo-scheduler-runflow 开发边界

**Worktree:** `.worktrees/geo-scheduler-runflow`  
**Branch:** `feat/geo-scheduler-runflow`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 调度、Run 生命周期、任务入队、幂等、取消/重试编排和 worker 队列衔接。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-scheduler-runflow` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-scheduler-runflow`，或者需求主责不属于调度与运行编排，立即停止任务并提示正确分支。
- 典型命中词：调度、定时任务、Run 生命周期、取消、重试、队列入队、worker 编排、APScheduler、Dramatiq、misfire。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- APScheduler 任务、调度 CRUD、misfire、时区、幂等触发。
- Run 创建后的入队编排、状态流转、取消/重试的 orchestration。
- worker broker 和 actor 间的队列约定，不深入各 actor 内部业务实现。

## 可修改路径

- `backend/app/scheduler/*`
- `backend/app/geo_monitoring/api/schedules.py`
- `backend/app/geo_monitoring/api/runs.py`
- `backend/app/geo_monitoring/services/schedules.py`
- `backend/app/geo_monitoring/services/runs.py`
- `backend/app/geo_monitoring/repositories/runs.py`
- `backend/app/worker/broker.py`
- `backend/app/worker/actors/__init__.py`
- `backend/tests/scheduler/*`
- `backend/tests/geo_monitoring/test_runs.py`
- `backend/tests/geo_monitoring/test_run_lifecycle.py`
- `backend/tests/worker/*` 中队列/入队契约相关测试
- `docs/采集任务生命周期说明.md` 中 Run 与调度阶段

## 共享文件规则

- `backend/app/geo_monitoring/services/collection.py` 仅通过公开函数触发采集，不修改 provider 执行细节。
- `backend/app/worker/actors/collection.py`、`analysis.py`、`report.py` 只改消息签名或入队契约，业务处理交给对应模块。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改 Run、QueryTask、Schedule schema。
- `docs/API接口文档.md` 只改运行、任务、调度章节。

## 禁止范围

- 不改 Molizhishu adapter、callback、ProviderBatch 内部提交/轮询策略。
- 不改 Agent 分析 prompt、报告渲染、页面指标口径。
- 不在数据库长事务内调用外部 API 或 LLM。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/scheduler backend/tests/geo_monitoring/test_runs.py backend/tests/geo_monitoring/test_run_lifecycle.py backend/tests/worker`
- 涉及 DB 结构时追加 Alembic heads 与 upgrade SQL 检查。
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与采集模块确认取消/重试入口和 provider stop 行为一致。
- 与 Agent/报告模块确认 Run 终态触发 analysis/report 的条件稳定。
- 调度触发必须具备幂等键，避免重复创建 Run。
