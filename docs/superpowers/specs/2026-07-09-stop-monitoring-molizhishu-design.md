# 停止监测接口（stop-monitoring）设计

> 日期：2026-07-09
> 分支：`feat/geo-third-party-collector`
> 外部依据：模力指数停止监控 `PUT /task/{taskId}/stop`（https://doc.molizhishu.com/docs/api/stop-task）

## 1. 目标

新增「停止监测」接口，针对**采集阶段**的 run：停止后续采集、阻断分析与报告、调用模力指数 stop、并对 run 及其关联数据做软删除；已停止 run 的 late callback / 轮询结果不得恢复流程。

## 2. 复用既有能力（不重造轮子）

现有代码已具备：

- `services/runs.py::cancel_run` —— 取消 run、取消非终态 QueryTask、调度 molizhishu stop（但不软删除、阶段校验宽松、不限 molizhishu）。
- `services/collection.py::collect_molizhishu_provider_stop_targets` —— 仅从 QueryTask 收集 taskId。
- `services/collection.py::schedule_molizhishu_provider_stop` —— 后台线程调度 stop；`_stop_molizhishu_provider_tasks_async` 按 taskId dict 天然去重。
- `adapters/molizhishu.py::MolizhishuAdapter.stop_task` —— 已实现 `PUT /task/{taskId}/stop`，带认证与错误脱敏。
- worker `_claim_task_for_execution` / `execute_provider_batch`、`on_query_task_terminal`、`maybe_enqueue_run_analysis`、callback `find_query_task_by_molizhishu_ids` 均已过滤 `is_deleted`。

本设计在上述能力之上补齐：严格阶段校验、全量软删除级联、ProviderBatch taskId 收集、显式 late-callback 守卫。

## 3. 接口

- 路径：`POST /api/geo-monitoring/runs/{run_id}/stop-monitoring`（`/api/v1/...` 由现有 router 自动兼容）。
- 鉴权：沿用 `require_api_auth`（runs router 已挂载）。
- 返回：`{ "code": 0, "message": "success", "data": {...} }`。

`data` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| run_id | int | 被停止的 run |
| stopped | bool | 固定 true |
| soft_deleted | bool | 固定 true |
| provider_stop_scheduled | bool | 是否已调度后台 molizhishu stop |
| provider_task_ids | list[str] | 收集到的唯一第三方 taskId |
| affected_query_task_count | int | 软删除的 QueryTask 数 |
| affected_provider_batch_count | int | 软删除的 ProviderBatch 数 |
| message | str | 说明：已停止采集、不进入分析/报告；assigned 子任务可能仍计费但本地不再推进 |

### 3.1 错误码

| 场景 | code | HTTP status |
| --- | --- | --- |
| run 不存在 | 40400 | 200（沿用 get_run 既有约定） |
| 不在采集阶段（非 `collecting+running`） | 40903 | 409 |
| 非 molizhishu 采集源 | 40904 | 409 |

## 4. 服务层 `stop_monitoring(db, run_id)`

校验顺序：

1. `get_run(db, run_id)` —— 不存在抛 `code=40400`（含租户校验）。
2. 非 `status=="collecting" and collection_status=="running"` → `BusinessException(code=40903, status_code=409, "当前运行不在采集阶段，无法停止监测")`。
3. `collection_source != "molizhishu"` → `BusinessException(code=40904, status_code=409, "当前停止监测接口仅支持模力指数采集任务")`，**绝不调用第三方 stop**。

执行（推荐流程，外部 HTTP 不在 DB 事务内）：

1. `targets = collect_molizhishu_run_stop_targets(db, run_id)`（新函数，见 §5）。
2. 单个 DB 事务内：
   - 非终态 QueryTask（pending/queued/running）→ `status="cancelled"`、`completed_at/finished_at=now`。
   - 非终态 ProviderBatch → `status="cancelled"`、`completed_at=now`。
   - run → `status="cancelled"`、`collection_status="cancelled"`、`analysis_status="skipped"`、`report_status="skipped"`、`completed_at=finished_at=now`。
   - 全量软删除（见 §6）。
   - `commit`。
3. `provider_stop_scheduled = schedule_molizhishu_provider_stop(run_id, targets)`（**后台线程**，不阻塞；失败仅记日志，本地状态不变）。
4. 组装并返回 `data`。

## 5. taskId 收集（新函数）

`services/collection.py::collect_molizhishu_run_stop_targets(db, run_id) -> dict[str, list[str|None]]`：

- 校验 `run.collection_source == "molizhishu"`，否则返回 `{}`。
- **优先** ProviderBatch：取本 run 下 `provider_task_id` 非空、`provider_name=="molizhishu"` 的非终态 batch 的 provider_task_id。
- **兼容** QueryTask：取本 run 下 `provider_task_id` 非空的非终态任务（与现有 `collect_molizhishu_provider_stop_targets` 同口径）。
- 合并去重（按 taskId 作 key，subtask id 列表聚合）。同一 taskId 只 stop 一次由现有 `_stop_molizhishu_provider_tasks_async` 的 dict 保证。
- 不在长事务内做 HTTP，仅读 DB。

> 注：不改动既有 `collect_molizhishu_provider_stop_targets`（cancel_run 仍用旧契约），避免影响 cancel 行为。

## 6. 软删除级联

仅 `is_deleted=True, deleted_at=now`，不物理删除，不依赖 `ON DELETE CASCADE`。事务内一次性 bulk UPDATE：

| 实体 | 模型 | 关联 |
| --- | --- | --- |
| 查询任务 | QueryTask | run_id |
| Provider 批 | ProviderBatch | run_id |
| 答案 | Answer | 经 QueryTask(run_id) join |
| 答案引用 | AnswerCitation | answer_id |
| 品牌识别 | AnswerBrandResult | answer_id |
| 推理过程 | AnswerReasoning | answer_id |
| Agent 执行 | AgentExecution | run_id |
| 平台分析 | PlatformAnalysis | run_id |
| 指标快照 | MetricSnapshot | run_id |
| Prompt 竞争力 | PromptCompetitiveness | run_id |
| 信源统计 | SourceStat | run_id |
| 报告元数据 | GeoReport | run_id（仅行，不删物理文件） |

**已 success 的 QueryTask 及其 Answer（引用/品牌/推理）一并软删除**（符合需求第 9 条），status 保持 success 不变。

**不处理**：`MonitorScheduleExecutionLog`（审计日志，FK 为 SET NULL，保留审计历史）。

循环依赖规避：`services/analysis.py` 与 `reports/storage.py` 在模块顶层 import `services/runs.py`，故分析/报告模型的 import 在 `stop_monitoring` 函数体内**惰性执行**。

实现位置：新增 `repositories/runs.py::soft_delete_run_cascade(db, run_id, now) -> dict[str,int]`，返回各表受影响行数（惰性 import 分析/报告模型）。

## 7. 下游阻断

- **worker 采集**：`_claim_task_for_execution`、`execute_provider_batch` 已过滤 `MonitorRun.is_deleted`（补测试固化）。
- **分析入队**：`on_query_task_terminal`、`maybe_enqueue_run_analysis` 已过滤 `is_deleted`（补测试固化）。
- **late callback**：`find_query_task_by_molizhishu_ids` 已过滤 `QueryTask.is_deleted` → 任务软删除后回调找不到任务即 `task_not_found`。**新增显式守卫**：`_handle_molizhishu_single_subtask_callback` 锁定任务后，若 `run.is_deleted` → 直接返回 `ignored`，不写答案、不改任务、不触发聚合/分析（防御 + 可测）。
- **轮询**：`execute_provider_batch` 已过滤 run `is_deleted` 并对 `status=="cancelled"` 标记 batch cancelled。

## 8. 不引入新状态、不需要 migration

复用 `cancelled` 状态，不新增 `stopped` 枚举；`is_deleted/deleted_at` 已在 BaseModel 全表存在，**无需 Alembic migration**。

## 9. TDD 测试（先写失败测试）

1. 采集中 molizhishu run 调用成功 → run 软删除，analysis/report 不推进。
2. QueryTask / ProviderBatch / Answer（及引用/品牌/推理）均软删除。
3. 已软删除 run 不触发 `maybe_enqueue_run_analysis`。
4. late callback 命中已停止 run → 不恢复、不入分析。
5. 非采集阶段 run → 409（code=40903）。
6. 非 molizhishu run → 409（code=40904），且不调用第三方 stop。
7. 多 QueryTask / ProviderBatch 共享同一 provider_task_id → stop 只调度一次（targets 去重）。
8. `MolizhishuAdapter.stop_task` 使用 `PUT /task/{taskId}/stop`，认证头与错误脱敏正确（已有 adapter 测试覆盖，补充断言）。
9. 已 success 结果在停止后本地关联数据软删除，不再参与分析统计。
10. 无需 migration（无 schema 变更，断言 `alembic heads` 仍单 head，软删除列已存在）。

## 10. 文档

- 新增 `docs/change-notes/stop-monitoring-molizhishu.md`（接口路径、请求/响应、错误码、阶段限制、软删除范围、stop 行为限制、late callback/轮询口径、`cancelled+soft delete` ↔ 第三方 `stopped` 映射、对 API 测试文档/生命周期说明/.env/README 的影响）。
- 更新 `docs/API测试文档.md`（新增 stop-monitoring 用例）。
- 更新 `docs/采集任务生命周期说明.md`（停止监测节点）。
- 不直接改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（集成阶段汇总）。

## 11. 验收命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
codegraph status && codegraph sync && codegraph status
```
