# 周期报告移除 1 期定时任务与二期仅周报 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 下线 1 期 structured 周期报告定时任务（cron/回调/actor/批量服务及测试），并将二期 competitive_periodic_v2 的生成限制为仅周报。

**Architecture:** 1 期定时链路为「固定 cron（period.py 规范 → jobs.py 注册）→ actor → 全项目批量服务」，整条删除，手动触发服务 `trigger_periodic_report_for_project` 保留。二期仅周报通过在入口层收紧（cron 规范、`validate_template_for_report`、订阅 API pattern、模型 CheckConstraint）实现，渲染层月/季分支代码保留不动。模板组合校验的单一事实来源是 `template_registry.validate_template_for_report`。

**Tech Stack:** Python 3.11 / FastAPI / APScheduler / Dramatiq / SQLAlchemy 2.0 / pytest（SQLite）

**设计文档:** `docs/superpowers/specs/2026-08-24-periodic-report-weekly-only-design.md`（决策 D1–D5）

## Global Constraints

- 后端 pytest 必须使用显式可执行文件：`backend/.venv/Scripts/python.exe -m pytest ...`（Windows，工作目录为仓库根 `d:\workspace\GEO-Platform\.worktrees\dev-feat\zzy-report_template_V2`）。
- 提交信息遵循仓库中文 conventional 风格（`feat(geo-monitoring): ...` / `docs(geo-monitoring): ...`），结尾附 `Co-Authored-By: Claude <noreply@anthropic.com>`。
- **不生成 Alembic 迁移**（D3，用户确认）：仅改模型定义，已有库约束保持原样，代码层校验为实际拦截层。
- 历史已生成的 PDF 报告一律保留，不删除任何 `geo_report` 行（D2 之外的前提）。
- 二期渲染层内部月/季分支代码与对应测试保留不动（D4）。
- `_period_suffix` 的月/季/年分支保留（structured 手动生成仍支持，D5）。
- 所有命令输出为 UTF-8；Windows 下报告测试若遇沙箱限制使用 `--basetemp .pytest-tmp`。

---

### Task 1: 二期模板校验收紧为仅周报（template_registry + models 约束）

**Files:**
- Modify: `backend/app/geo_monitoring/reports/template_registry.py`（`_COMPETITIVE_V2_REPORT_TYPES` 与 docstring）
- Modify: `backend/app/geo_monitoring/models.py`（`GeoReportTemplateSubscription` CheckConstraint 与 docstring）
- Test: `backend/tests/geo_monitoring/reports/test_template_registry.py`

**Interfaces:**
- Consumes: `app.geo_monitoring.reports.template_registry.validate_template_for_report(template_code, report_type, fmt)`（现有）
- Produces: 收紧后的校验行为 —— v2 模板仅接受 `("weekly", "pdf")`，monthly/quarterly/yearly/single_run 一律 BusinessException(40060)。此行为被订阅服务、手动 API、预览 API 共用。

- [ ] **Step 1: 更新模板注册表测试（先写失败断言）**

在 `backend/tests/geo_monitoring/reports/test_template_registry.py`：

1. 修改文件 docstring 第 3-4 行：
   ```
   一期 ``structured`` 保持现有全部行为；二期 ``competitive_periodic_v2``
   仅允许 weekly / monthly / quarterly + pdf，拒绝 yearly 与非 PDF。
   ```
   →
   ```
   一期 ``structured`` 保持现有全部行为；二期 ``competitive_periodic_v2``
   仅允许 weekly + pdf，拒绝 monthly / quarterly / yearly / single_run 与非 PDF。
   ```

2. 将 `test_competitive_v2_allows_weekly_monthly_quarterly_pdf` 替换为：
   ```python
   def test_competitive_v2_allows_weekly_pdf():
       validate_template_for_report(COMPETITIVE_PERIODIC_V2, "weekly", "pdf")


   def test_competitive_v2_rejects_monthly_quarterly():
       for report_type in ("monthly", "quarterly"):
           with pytest.raises(BusinessException) as excinfo:
               validate_template_for_report(COMPETITIVE_PERIODIC_V2, report_type, "pdf")
           assert excinfo.value.code == 40060
   ```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_template_registry.py -v`
Expected: `test_competitive_v2_rejects_monthly_quarterly` FAIL（当前 monthly/quarterly 仍被允许，断言未抛异常）。

- [ ] **Step 3: 收紧模板注册表**

在 `backend/app/geo_monitoring/reports/template_registry.py`：

1. 第 4-6 行模块 docstring：
   ```
   一期 ``structured`` 维持现有全部行为；二期 ``competitive_periodic_v2`` 仅允许
   weekly / monthly / quarterly + pdf，年报继续使用一期模板。
   ```
   →
   ```
   一期 ``structured`` 维持现有全部行为；二期 ``competitive_periodic_v2`` 仅允许
   weekly + pdf（月报/季报已下线），年报继续使用一期模板。
   ```

2. 第 16-17 行：
   ```python
   # 二期模板允许的自然周期类型（yearly 不适用；single_run 不是周期报告）
   _COMPETITIVE_V2_REPORT_TYPES = frozenset({"weekly", "monthly", "quarterly"})
   ```
   →
   ```python
   # 二期模板允许的自然周期类型（月报/季报已下线；yearly 不适用；single_run 不是周期报告）
   _COMPETITIVE_V2_REPORT_TYPES = frozenset({"weekly"})
   ```

3. 第 36-38 行校验 docstring：
   ```
   - ``structured``：维持现有全部报告类型与格式；
   - ``competitive_periodic_v2``：仅 weekly / monthly / quarterly + pdf。
   ```
   →
   ```
   - ``structured``：维持现有全部报告类型与格式；
   - ``competitive_periodic_v2``：仅 weekly + pdf。
   ```

- [ ] **Step 4: 收紧模型 CheckConstraint**

在 `backend/app/geo_monitoring/models.py`（`GeoReportTemplateSubscription`，约 1243-1248 行）：

1. docstring 第 1246-1247 行：
   ```
   唯一键 (project_id, template_code, report_type)；二期仅允许
   ``competitive_periodic_v2 + weekly/monthly/quarterly``（服务与检查约束双重校验）。
   ```
   →
   ```
   唯一键 (project_id, template_code, report_type)；二期仅允许
   ``competitive_periodic_v2 + weekly``（服务与检查约束双重校验）。
   ```

2. 约 1265-1268 行 CheckConstraint：
   ```python
   CheckConstraint(
       "report_type IN ('weekly', 'monthly', 'quarterly')",
       name="ck_geo_report_subscription_type",
   ),
   ```
   →
   ```python
   CheckConstraint(
       "report_type IN ('weekly')",
       name="ck_geo_report_subscription_type",
   ),
   ```

- [ ] **Step 5: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_template_registry.py -v`
Expected: 全部 PASS（含新 `test_competitive_v2_rejects_monthly_quarterly`）。

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/reports/template_registry.py backend/app/geo_monitoring/models.py backend/tests/geo_monitoring/reports/test_template_registry.py
git commit -m "feat(geo-monitoring): 二期模板校验收紧为仅周报（registry + 订阅表约束）

Co-Authored-By: Claude <noreply@anthropic.com>"
```

> 注：本任务后 `test_competitive_periodic_subscription.py` 的 monthly upsert 用例会失败，属预期，由 Task 2 同步修复；本任务只跑 registry 测试。

---

### Task 2: 二期订阅服务与 API 收紧为仅周报

**Files:**
- Modify: `backend/app/geo_monitoring/api/template_subscription.py`（report_type pattern 与 summary/docstring）
- Modify: `backend/app/geo_monitoring/services/template_subscription.py`（docstring）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`

**Interfaces:**
- Consumes: Task 1 收紧后的 `validate_template_for_report`（服务层 upsert 会抛 40060 拒绝 monthly）
- Produces: 订阅 API `report_type` 仅接受 `weekly`（其它值 422）；`upsert_template_subscription` 对 monthly/quarterly 抛 BusinessException(40060)

- [ ] **Step 1: 更新订阅测试（先写失败断言）**

在 `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`：

1. 文件 docstring 第 3 行：`覆盖：订阅唯一键与幂等 upsert、二期仅周/月/季、...` → `覆盖：订阅唯一键与幂等 upsert、二期仅周报、...`

2. `test_subscription_unique_key_and_idempotent_upsert`（38-58 行）末尾：
   ```python
   # 不同 report_type 可并存
   upsert_template_subscription(
       db, pid, template_code="competitive_periodic_v2", report_type="monthly", enabled=True
   )
   db.commit()
   assert len(db.execute(select(GeoReportTemplateSubscription)).scalars().all()) == 2
   ```
   →
   ```python
   # 二期已下线月报：monthly 订阅被模板校验拒绝
   from app.core.exceptions import BusinessException

   with pytest.raises(BusinessException) as excinfo:
       upsert_template_subscription(
           db, pid, template_code="competitive_periodic_v2", report_type="monthly", enabled=True
       )
   assert excinfo.value.code == 40060
   assert len(db.execute(select(GeoReportTemplateSubscription)).scalars().all()) == 1
   ```

3. `test_subscription_api_rejects_yearly`（111-119 行）整体替换为参数化拒绝用例，**断言精确到 422**（pattern 层拒绝；当前是 40060，形成红→绿）：
   ```python
   @pytest.mark.parametrize("report_type", ["yearly", "monthly", "quarterly"])
   def test_subscription_api_rejects_non_weekly(client, session_factory, report_type):
       seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
       resp = client.put(
           f"/api/geo-monitoring/projects/{seed['project_id']}/report-template-subscriptions/competitive_periodic_v2",
           params={"report_type": report_type},
           json={"enabled": True},
       )
       # Query pattern 层拒绝：非 weekly 一律 422
       assert resp.json()["code"] == 422
   ```
   在文件顶部新增 `import pytest`（当前只有函数内局部 import；模块级 param 装饰器需要顶部 import。函数内已有的局部 import 可保留，无害）。

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py -v`
Expected: `test_subscription_unique_key_and_idempotent_upsert` FAIL（monthly 未抛异常）；`test_subscription_api_rejects_non_weekly[monthly/quarterly]` FAIL（pattern 仍放行）。

- [ ] **Step 3: 收紧订阅 API 与服务**

在 `backend/app/geo_monitoring/api/template_subscription.py`：

1. 模块 docstring 第 1 行：`"""二期模板订阅 API：competitive_periodic_v2 周/月/季报订阅管理。` → `"""二期模板订阅 API：competitive_periodic_v2 周报订阅管理。`
2. 第 50 行 summary：`summary="查询二期模板订阅（weekly/monthly/quarterly）"` → `summary="查询二期模板订阅（weekly）"`
3. 第 54 行：`report_type: str = Query("weekly", pattern="^(weekly|monthly|quarterly)$"),` → `report_type: str = Query("weekly", pattern="^weekly$"),`
4. 第 67 行 summary：`summary="写入二期模板订阅（显式启用/停用）"` 不变。

在 `backend/app/geo_monitoring/services/template_subscription.py`：

5. 模块 docstring 第 1 行：`"""二期模板订阅服务：competitive_periodic_v2 周/月/季报订阅读写。` → `"""二期模板订阅服务：competitive_periodic_v2 周报订阅读写。`
6. 第 49 行注释：`"""写入订阅：项目租户校验 + 模板组合校验（二期仅周/月/季）。` → `"""写入订阅：项目租户校验 + 模板组合校验（二期仅周报）。`

- [ ] **Step 4: 运行订阅测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py -v`
Expected: 除 `test_subscription_scheduler_jobs_registered` 外全部 PASS（该用例由 Task 3 收紧）。

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/api/template_subscription.py backend/app/geo_monitoring/services/template_subscription.py backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py
git commit -m "feat(geo-monitoring): 二期订阅服务与 API 收紧为仅周报

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: 二期订阅 Cron 仅注册周报

**Files:**
- Modify: `backend/app/scheduler/jobs.py`（`COMPETITIVE_SUBSCRIPTION_JOB_SPECS` 与注释）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`（`test_subscription_scheduler_jobs_registered`）

**Interfaces:**
- Consumes: 无新依赖（沿用 `PeriodicJobSpec` / `PERIODIC_REPORT_TIMEZONE` / `compute_previous_period`）
- Produces: 调度器只注册 `competitive_subscription:weekly`（周一 07:00 Asia/Shanghai）

- [ ] **Step 1: 更新调度注册测试（先写失败断言）**

在 `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py` 中替换 `test_subscription_scheduler_jobs_registered`（237-266 行）：
```python
def test_subscription_scheduler_jobs_registered():
    from apscheduler.schedulers.background import BackgroundScheduler

    from app.scheduler import jobs as scheduler_jobs

    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler.start()
    try:
        scheduler_jobs.register_competitive_subscription_jobs(scheduler)
        ids = {j.id for j in scheduler.get_jobs()}
        assert ids == {"competitive_subscription:weekly"}

        weekly = scheduler.get_job("competitive_subscription:weekly")
        nxt = weekly.next_run_time
        assert nxt.hour == 7 and nxt.minute == 0 and nxt.weekday() == 0
        assert scheduler.get_job("competitive_subscription:monthly") is None
        assert scheduler.get_job("competitive_subscription:quarterly") is None
    finally:
        scheduler.shutdown()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py::test_subscription_scheduler_jobs_registered -v`
Expected: FAIL（monthly/quarterly job 仍存在，`ids == {"competitive_subscription:weekly"}` 不成立）。

- [ ] **Step 3: 收紧订阅 Cron 规范**

在 `backend/app/scheduler/jobs.py` 的 `COMPETITIVE_SUBSCRIPTION_JOB_SPECS`（652-671 行）：
1. 删除 monthly、quarterly 两个条目，仅保留 weekly。
2. 第 687 行注释：`# 注册三类二期订阅 Cron（周一 07:00 / 每月 1 日 07:15 / 每季度首月 1 日 07:30）。` → `# 注册二期订阅周 Cron（周一 07:00）。`

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/scheduler/jobs.py backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py
git commit -m "feat(geo-monitoring): 二期订阅 Cron 仅注册周报

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: 移除 1 期周期报告定时任务（cron 规范/注册/回调）

**Files:**
- Modify: `backend/app/geo_monitoring/reports/period.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/scheduler/main.py`
- Delete: `backend/tests/scheduler/test_periodic_report_jobs.py`
- Modify: `backend/tests/geo_monitoring/reports/test_period_bounds.py`

**Interfaces:**
- Consumes: 无
- Produces: `register_periodic_report_jobs` / `periodic_report_fire_callback` / `PERIODIC_REPORT_JOB_PREFIX` / `PERIODIC_REPORT_JOB_SPECS` 全部不存在；调度器不再注册 `periodic_report:*` job。
- 保留（后续任务/手动 API 依赖）：`compute_previous_period`、`is_natural_period`、`PERIODIC_REPORT_TYPES`、`PERIODIC_REPORT_TIMEZONE`、`PeriodicJobSpec`

- [ ] **Step 1: 删除 cron 规范**

在 `backend/app/geo_monitoring/reports/period.py`：
1. 模块 docstring 第 1-2 行：`"""周期报告类型、固定 Cron 规范与自然周期边界计算。` → `"""周期报告类型与自然周期边界计算。`
2. 删除 `PERIODIC_REPORT_JOB_SPECS` 整块（35-53 行，含第 34 行注释 `# 四个固定系统 Cron：错峰触发（02/03/04/05），时区 Asia/Shanghai。`）。
3. 确认文件顶部无残留 import（`PeriodicJobSpec` 仍被保留并继续使用）。

- [ ] **Step 2: 删除 jobs.py 中 1 期注册函数与回调**

在 `backend/app/scheduler/jobs.py`：
1. 第 17-21 行 import：删除 `PERIODIC_REPORT_JOB_SPECS,` 一行，保留其余（`PERIODIC_REPORT_TIMEZONE`、`PeriodicJobSpec`、`compute_previous_period`）。
2. 第 24 行：删除 `from app.worker.actors.report import run_periodic_report_batch`。
3. 第 37 行：删除 `PERIODIC_REPORT_JOB_PREFIX = "periodic_report:"`。
4. 删除 `periodic_report_fire_callback`（148-153 行）与 `register_periodic_report_jobs`（156-177 行）。

- [ ] **Step 3: 删除 main.py 注册调用**

在 `backend/app/scheduler/main.py` 删除第 52-53 行：
```python
    # 注册四个固定系统周期报告 Cron（周/月/季/年），不写入 geo_monitor_schedule
    scheduler_jobs.register_periodic_report_jobs(scheduler)
```

- [ ] **Step 4: 删除对应测试**

1. 删除文件 `backend/tests/scheduler/test_periodic_report_jobs.py`（整文件，`git rm`）。
2. 在 `backend/tests/geo_monitoring/reports/test_period_bounds.py`：
   - 第 10 行 import：删除 `PERIODIC_REPORT_JOB_SPECS,` 一行。
   - 删除 `test_job_specs_cover_four_types_with_staggered_hours`（130-139 行）。

- [ ] **Step 5: 运行回归并确认无残留引用**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/scheduler backend/tests/geo_monitoring/reports/test_period_bounds.py -v
```
Expected: 全部 PASS。
然后：
```bash
grep -rn "PERIODIC_REPORT_JOB_SPECS\|periodic_report_fire_callback\|register_periodic_report_jobs\|periodic_report:" backend/app backend/tests
```
Expected: 无输出（backend 代码与测试零残留）。

- [ ] **Step 6: 提交**

```bash
git add -A backend/app/geo_monitoring/reports/period.py backend/app/scheduler/jobs.py backend/app/scheduler/main.py backend/tests/scheduler/test_periodic_report_jobs.py backend/tests/geo_monitoring/reports/test_period_bounds.py
git commit -m "feat(geo-monitoring): 移除1期周期报告定时任务（cron 规范/注册/回调）

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 5: 移除 run_periodic_report_batch actor 与全项目批量服务

**Files:**
- Modify: `backend/app/worker/actors/report.py`
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`
- Test: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**
- Consumes: 无
- Produces: `run_periodic_report_batch`（actor）、`run_periodic_report_batch_for_all_projects`、`PeriodicReportBatchResult` 全部不存在。
- 保留：`trigger_periodic_report_for_project`、`PeriodicReportTriggerRequest`、`PeriodicReportTriggerResult`、`periodic_file_name` 及 `_period_suffix`（手动 API / 二期订阅批次继续使用）

- [ ] **Step 1: 删除 actor**

在 `backend/app/worker/actors/report.py` 删除 `run_periodic_report_batch`（96-124 行）及其上方第 93-94 行注释（`# 周期报告批次 Actor：扫描有效项目、按页面 daily_latest scope 检查数据、` 等两行）。

- [ ] **Step 2: 删除批量服务**

在 `backend/app/geo_monitoring/reports/periodic_service.py`：
1. 模块 docstring 第 1 行：`"""Shared periodic report creation service for scheduler and manual API."""` → `"""Shared periodic report creation service for subscription batch and manual API."""`
2. 删除 `PeriodicReportBatchResult`（364-383 行）与 `run_periodic_report_batch_for_all_projects`（386-421 行）。
3. 确认删除后无残留未使用 import（这两个符号的 import 均为函数内局部导入，模块顶部无需改动）。

- [ ] **Step 3: 清理批量 actor 测试**

在 `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`：
1. 文件 docstring：`"""周期报告批次 Actor 测试。"""` → `"""周期报告手动触发服务测试。"""`
2. 删除以下 9 个测试（均调用被删除的 actor/批量服务）：
   - `test_no_data_project_skipped_not_created`
   - `test_idempotent_create_and_dispatch`
   - `test_completed_report_skipped_not_redispatched`
   - `test_generating_report_not_redispatched`
   - `test_stale_generating_report_is_redispatched`
   - `test_soft_deleted_report_not_revived`
   - `test_periodic_batch_service_returns_existing_count_shape`
   - `test_invalid_natural_period_rejected`
   - `test_invalid_report_type_rejected`
3. 删除仅被上述测试使用的辅助函数 `_weekly_rows`（182-194 行）。
4. 保留：`_put_run_in_period`（手动触发测试仍使用）、`MonitorRun` import、`pytest` import、`GeoReport` import、以下 6 个测试：
   - `test_manual_periodic_trigger_creates_weekly_report_and_dispatches`
   - `test_periodic_file_name_formats_by_report_type`
   - `test_periodic_file_name_truncates_long_brand_within_db_limit`
   - `test_manual_periodic_trigger_reuses_pending_report`
   - `test_manual_periodic_trigger_repairs_failed_legacy_pdf_name_before_dispatch`
   - `test_manual_periodic_trigger_rejects_non_natural_week`

- [ ] **Step 4: 运行回归并确认无残留引用**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py -v
```
Expected: 保留的 6 个测试全部 PASS。
然后：
```bash
grep -rn "run_periodic_report_batch\|run_periodic_report_batch_for_all_projects\|PeriodicReportBatchResult" backend/app backend/tests
```
Expected: 无输出。

- [ ] **Step 5: 提交**

```bash
git add backend/app/worker/actors/report.py backend/app/geo_monitoring/reports/periodic_service.py backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py
git commit -m "feat(geo-monitoring): 移除1期周期报告批量 actor 与全项目批量服务

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 6: change-note 与全量回归

**Files:**
- Create: `docs/change-notes/periodic-report-remove-phase1-cron-weekly-only.md`

**Interfaces:**
- Consumes: Task 1-5 全部改动
- Produces: 监测侧契约变化记录（供 test 分支总文档同步）

- [ ] **Step 1: 新增 change-note**

创建 `docs/change-notes/periodic-report-remove-phase1-cron-weekly-only.md`，内容：

```markdown
# 周期报告：移除 1 期定时任务、二期仅周报

日期：2026-08-24（分支 dev-feat/zzy-report_template_V2）

## 变更摘要

1. 下线 1 期 structured「综合监测分析报告」的四个固定全项目定时任务：
   周一 02:00 周报、每月 1 日 03:00 月报、季度首月 1 日 04:00 季报、1 月 1 日 05:00 年报。
   删除 cron 注册、回调、`run_periodic_report_batch` actor 与 `run_periodic_report_batch_for_all_projects` 批量服务。
2. 二期 `competitive_periodic_v2`「品牌竞争分析报告」仅支持周报：
   - 订阅 Cron 仅注册周一 07:00（Asia/Shanghai）weekly；
   - 模板校验 `validate_template_for_report` 仅允许 weekly + pdf；
   - 订阅 API `report_type` 仅允许 `weekly`（monthly/quarterly 返回 422 或 40060）；
   - `geo_report_template_subscription` 模型 CheckConstraint 收紧为 `IN ('weekly')`（不生成 Alembic 迁移，存量库约束不变，代码层校验为实际拦截层）。

## 影响范围

- 契约变化：订阅 API `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` 的 `report_type` 参数仅接受 `weekly`；月报/季报不再自动或手动生成。
- 保留行为：手动 API `POST /projects/{project_id}/reports/periodic` 触发 structured 模板周/月/季/年生成不变；历史已生成 PDF（含月/季）全部保留不删除；二期渲染层月/季分支代码保留但不可达。
- 前端影响：当前前端未接入订阅 API；若后续存在月/季订阅入口需同步移除。本 change-note 取代
  `competitive-periodic-report-v2.md` 中「一期四个全项目周期任务…不变」的表述。

## 测试

- `pytest backend/tests/scheduler backend/tests/geo_monitoring/reports` 专项回归通过；
- 新增/调整用例：模板校验拒绝 monthly/quarterly、订阅 API 拒绝非 weekly、调度注册仅 weekly；
- 删除用例：1 期 cron 注册与触发、批量 actor/批量服务相关 9+ 项。

## 生命周期 / 部署影响

- 调度进程重启后生效（新代码不再注册 `periodic_report:*` 与 monthly/quarterly 订阅 job）；
- 无数据库迁移；存量 `geo_report_template_subscription` 中 monthly/quarterly 行（如有）不再触发生成。
```

- [ ] **Step 2: 全量专项回归**

```bash
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/scheduler backend/tests/geo_monitoring/reports
```
Expected: 全部 PASS。

- [ ] **Step 3: 最终检查**

```bash
git diff --check
git status --short
```
Expected: `git diff --check` 无输出；`git status` 仅含本计划涉及的已跟踪文件与 change-note（若 `.gitignore` 有既有改动，不要提交它）。

- [ ] **Step 4: 提交**

```bash
git add docs/change-notes/periodic-report-remove-phase1-cron-weekly-only.md
git commit -m "docs(geo-monitoring): change-note 记录1期定时任务下线与二期仅周报

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

## Self-Review 记录

- **Spec 覆盖**：D1 → Task 4+5（连 actor/批量服务删除）；D2 → Task 1+2+3（入口三层收紧）；D3 → Task 1 Step 4（模型约束、无迁移）；D4 → 无任务改动 context/模板内部（显式非目标）；D5 → `_period_suffix` 未在任务中提及修改。变更 2 的测试更新 → Task 1/2/3；变更 1 的测试更新 → Task 4/5；change-note → Task 6。
- **占位符扫描**：无 TBD/TODO；每步含具体代码或精确删除对象。
- **类型一致性**：`validate_template_for_report` 签名未变；`COMPETITIVE_SUBSCRIPTION_JOB_SPECS` 类型 `tuple[PeriodicJobSpec, ...]` 未变（元素减少）；`run_competitive_subscription_batch` actor 未动，Task 2 的 `test_subscription_fire_callback_dispatches_batch` 继续通过。
