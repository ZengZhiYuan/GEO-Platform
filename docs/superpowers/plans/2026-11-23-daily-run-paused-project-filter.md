# 每日 Run 排除暂停项目实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 每日 Run 指标仅统计 `monitoring_paused=false` 项目的实际 Run 和计划槽位。

**Architecture:** 复用现有有界查询，在 SQL 取数、排序截断前筛选项目。每日计划和计划关联日志查询复用 `_load_schedules` / `_load_logs`，保留其他定时任务和周报的原统计范围。

**Tech Stack:** Python、SQLAlchemy、pytest、SQLite。

**Spec:** 用户本次请求及此前已确认的诊断：补上暂停项目筛选，同时避免正常暂停被判为 missed。

## Global Constraints

- 当前工作树直接修改；不创建、切换、提交、推送或合并分支。
- 完成数仍严格按对应状态 `completed` 计算。
- today/yesterday 均按项目当前暂停状态筛选，不推断历史暂停时段。
- 不修改业务状态、业务接口、数据库结构或真实采集流程。
- 后端验证使用 `backend/.venv/Scripts/python.exe`，只使用测试数据库。

## Review Focus

- 暂停项目的手动、计划 Run 不进入 created、completed 或状态分布。
- 暂停项目没有 Run 时不进入 expected/missed，其他调度面板仍保留 skipped 证据。
- 今天和昨天使用同一项目筛选条件。
- 恢复监测后既有 Run 和计划重新纳入；全部暂停时结果为 empty。
- 暂停项目在 Run、计划和关联日志查询截断前被排除；正常项目的日志证据截断时保留 unknown，旧日志缺少 scope 快照仍可关联停用/软删调度的 Run。

## Task 1: 筛选、回归和文档

**Files:**
- Modify: `backend/app/observability/core_results.py`
- Test: `backend/tests/observability/test_core_results.py`
- Modify: `README.md`、`docs/geo-monitor/observability/` 下受影响说明、核心 Grafana 面板说明。
- Create: `docs/change-notes/daily-run-paused-project-filter.md`

**Interfaces:**
- Consumes: `MonitorProject.monitoring_paused`、`MonitorRun.project_id`、`GeoSchedule.scope_id`。
- Produces: 原有 `geo_daily_run_*` 指标，名称、标签和 completed 判定不变。

- [x] 增加暂停项目、窗口、触发方式、恢复和查询上限回归；先运行并确认目标断言失败。
- [x] `_load_runs` 在 SQL 中筛选未暂停项目；`_load_schedules` / `_load_logs` 增加每日查询选项，仅每日调用启用此筛选。
- [x] 执行专项及 observability 回归，确认暂停跳过和其他任务证据不受影响（最终完整目录 100 passed）。
- [x] 同步指标说明、面板说明和 change-note；核对 diff 与文档引用。
- [x] 按 requesting-code-review 技能做只读审核，修复日志额度问题后复核通过（独立核心测试 45 passed），CodeGraph status/sync/status 成功；未提交。

验证命令：`backend/.venv/Scripts/python.exe -m pytest -q backend/tests/observability --basetemp .pytest-tmp/paused-project-filter`；`git diff --check`。
