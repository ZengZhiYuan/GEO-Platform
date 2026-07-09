# 停止监测接口（stop-monitoring）变更片段

> **Task：** 停止监测 / 停止采集（模力指数）
> **分支：** `feat/geo-third-party-collector`
> **日期：** 2026-07-09
> **外部依据：** 模力指数停止监控 `PUT /task/{taskId}/stop`（https://doc.molizhishu.com/docs/api/stop-task）
> **设计文档：** `docs/superpowers/specs/2026-07-09-stop-monitoring-molizhishu-design.md`

## 1. 新增接口

| 方法 | 路径 | 兼容前缀 |
| --- | --- | --- |
| `POST` | `/api/geo-monitoring/runs/{run_id}/stop-monitoring` | `/api/v1/geo-monitoring/runs/{run_id}/stop-monitoring`（由现有 router 自动兼容） |

鉴权沿用 `require_api_auth`（runs router 已挂载）。无请求体。

## 2. 请求 / 响应字段

### 2.1 路径参数

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | int | 目标监测运行 ID |

### 2.2 成功响应 data

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 123,
    "stopped": true,
    "soft_deleted": true,
    "provider_stop_scheduled": true,
    "provider_task_ids": ["ec617e1996174c129a872680fa27078e"],
    "affected_query_task_count": 12,
    "affected_provider_batch_count": 1,
    "message": "已停止采集，该 run 不会进入数据分析与报告阶段；模力指数 assigned 子任务可能仍会完成并计费，但本地不再推进流程。"
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | int | 被停止的 run |
| `stopped` | bool | 固定 `true` |
| `soft_deleted` | bool | 固定 `true` |
| `provider_stop_scheduled` | bool | 是否已调度后台 molizhishu stop（无目标 taskId 时为 `false`） |
| `provider_task_ids` | list[str] | 收集到的唯一第三方 taskId（ProviderBatch + QueryTask 合并去重） |
| `affected_query_task_count` | int | 本次软删除的 QueryTask 数 |
| `affected_provider_batch_count` | int | 本次软删除的 ProviderBatch 数 |
| `message` | str | 说明停止语义与 assigned 子任务计费风险 |

## 3. 错误码

| 场景 | `code` | HTTP status | message |
| --- | --- | --- | --- |
| run 不存在 | `40400` | 200 | 监测运行不存在（沿用 `get_run` 既有约定） |
| 不在采集阶段（非 `status=collecting` 且 `collection_status=running`） | `40903` | 409 | 当前运行不在采集阶段，无法停止监测 |
| 非 molizhishu 采集源 | `40904` | 409 | 当前停止监测接口仅支持模力指数采集任务 |

> 非 molizhishu run 一律返回 `40904`，**绝不**调用第三方 stop。

## 4. 仅允许采集阶段调用

- 只允许 `status = collecting` 且 `collection_status = running` 的 run 调用。
- `pending / analyzing / reporting / completed / partial_success / failed / cancelled` 均返回 `40903`。

## 5. 调用后的本地状态变化

- run：`status = cancelled`、`collection_status = cancelled`、`analysis_status = skipped`、`report_status = skipped`、`completed_at / finished_at = now`，随后 `is_deleted = true`、`deleted_at = now`。
- 未终态 QueryTask（`pending/queued/running`）→ `cancelled`；全部 QueryTask → `is_deleted = true`（**含已 success 的任务**，status 保持 `success`）。
- 未终态 ProviderBatch → `cancelled`；全部 ProviderBatch → `is_deleted = true`。
- 软删除范围（仅 `is_deleted/deleted_at`，不物理删除）：
  - `QueryTask`、`ProviderBatch`、`Answer`、`AnswerCitation`、`AnswerBrandResult`、`AnswerReasoning`；
  - 分析/报告阶段按 `run_id` 关联的 `AgentExecution`、`PlatformAnalysis`、`MetricSnapshot`、`PromptCompetitiveness`、`SourceStat`、`GeoReport`（仅报告元数据行，**不删物理报告文件**）。
  - **不处理** `MonitorScheduleExecutionLog`（审计日志，FK 为 `SET NULL`，保留审计历史）。

## 6. 不再进入数据分析与报告阶段

停止监测后，下游链路阻断由「run / 关联数据软删除」+ 既有 `is_deleted` 过滤 + 写入点二次校验共同保证：

- `run_repo.get_by_id` 过滤 `is_deleted` → 软删除 run 对 `get_run` 不可见（404）。
- worker `_claim_task_for_execution` / `execute_provider_batch` 过滤 `MonitorRun.is_deleted` → **新进入**的采集不再执行。
- `execute_provider_batch` 在外部提交 / 状态查询返回后、回写子任务结果前，**重新查询** run / batch 的 `is_deleted`，已软删除则立即退出（应对执行中 batch 与 stop-monitoring 并发）。
- `_write_platform_answer_to_session` 入口用带 `is_deleted=False` 过滤的查询重新校验 task 与 run（而非 `db.get` 的身份映射缓存对象），确保看到其它会话已提交的软删除，**不在已软删除 run/task 下回写新答案**。
- `on_query_task_terminal` / `maybe_enqueue_run_analysis` 过滤 `is_deleted` → 不触发 run 聚合与分析入队。

> 残留风险：guard 通过后到写入提交之间存在极窄的 TOCTOU 窗口（微秒级，需 stop-monitoring 恰在该窗口提交）。常见「worker 在长外部请求期间被停止」场景已被上述写入点校验覆盖。

## 7. 模力指数 stop 行为与限制

- taskId 来源：**优先** `ProviderBatch.provider_task_id`（非终态批），同时兼容 `QueryTask.provider_task_id`（非终态任务）；按 taskId 去重，**同一 taskId 只 stop 一次**（`collect_molizhishu_run_stop_targets` + `_stop_molizhishu_provider_tasks_async` dict 保证）。
- 调用方式：本地事务提交后**后台线程**调度 `schedule_molizhishu_provider_stop` → `MolizhishuAdapter.stop_task` 发起 `PUT /task/{taskId}/stop`（Bearer 鉴权，错误脱敏），**不阻塞 API**，外部 HTTP 不在 DB 事务内。
- 后台 stop 失败仅记日志，本地 run 仍保持已停止 / 软删除。
- **submit 窄窗口补偿**：若 `stop-monitoring` 发生在 provider batch 首次 submit HTTP 已发出（第三方任务已创建）、但 `provider_task_id` 尚未提交之前，`collect_molizhishu_run_stop_targets` 收集不到该 taskId。`execute_provider_batch` 在 submit 落库后用 `_refresh_run_or_compensate_provider_stop` 重新校验 run，发现已软删除时**用内存中的 `provider_task_id` 直接调度一次 stop**兜底，避免第三方任务无人停止 / 继续计费。
- 第三方行为限制（依据模力指数文档）：
  - 只适用于尚未结束的主任务；`processing` 主任务可停止。
  - `pending/failed` 子任务会被拦截；`assigned` 子任务**无法立即中断，后续仍可能完成并计费**。
  - `completed/success` 子任务结果保留；停止后第三方主任务状态为 `stopped`；已结束任务不可停止（第三方返回 `code=500 任务已结束，不能停止`，本地按脱敏 `AdapterError` 记录，不复活 run）。

## 8. 本地 `cancelled + soft delete` 与第三方 `stopped` 映射口径

| 维度 | 本地（stop-monitoring 后） | 第三方（molizhishu） |
| --- | --- | --- |
| 主任务 | run `status=cancelled`、`is_deleted=true` | 主任务 `status=stopped`（成功 stop 时） |
| 已完成子任务 | QueryTask `status=success` + `is_deleted=true`（结果保留但本地不再统计） | 子任务 `completed/success` 结果保留 |
| 未完成子任务 | QueryTask `status=cancelled` + `is_deleted=true` | `pending/failed` 被拦截；`assigned` 可能仍完成计费 |
| 流程推进 | 不再进入分析 / 报告 | 第三方状态不回写本地、不复活 run |

## 9. late callback / 轮询结果处理口径

- callback：`_handle_molizhishu_single_subtask_callback` 锁定任务后，若 `run.is_deleted` → 直接返回 `ignored`（`message=run soft deleted`），**不写答案、不改任务状态、不触发聚合 / 分析**。任务软删除后 `find_query_task_by_molizhishu_ids` 也找不到任务 → `task_not_found`。
- 轮询（执行中 batch 与 stop 并发）：`execute_provider_batch` 在外部提交 / 状态查询返回后**重新查询** run / batch 的 `is_deleted`，已软删除则立即退出；即便继续走到子任务回写，`_write_platform_answer_to_session` 入口也会用 `is_deleted=False` 过滤重新校验 task / run，已软删除则不写入。
- 已成功完成的第三方结果：停止后本地 `Answer` 等关联数据按需求软删除，不再参与分析统计；late callback / 轮询即使携带 `completed` 结果也不会回写或复活 run。

## 10. 与既有 `POST /runs/{id}/cancel` 的区别

| 维度 | `cancel` | `stop-monitoring` |
| --- | --- | --- |
| 阶段限制 | 任意非终态 run | 仅 `collecting + running` |
| 采集源限制 | 无（含官方 / 历史） | 仅 `molizhishu` |
| 软删除 | 否（保留数据可见） | 是（run 及关联数据 `is_deleted`） |
| 成功结果 | 保留可见 | 一并软删除，不再参与统计 |
| 适用场景 | 普通取消 | 停止采集并归档，阻断后续阶段 |

## 11. 对其他文档的影响

| 文档 | 影响 | 处理 |
| --- | --- | --- |
| `docs/API接口文档.md`（总文档） | 新增接口契约 | **不在功能分支直接修改**，由 `main` 集成阶段汇总本片段 |
| `docs/原型功能_API映射整合精简版.md`（总文档） | 无直接原型映射 | 不改 |
| `docs/采集任务生命周期说明.md` | 新增停止监测节点 | 已局部更新（§阶段 8 / §当前实现边界 / callback 口径） |
| `docs/API测试文档.md` | 本分支**不存在该文件**（仅有 `API接口文档.md`） | 测试用例见 `backend/tests/geo_monitoring/test_stop_monitoring.py` 与 `adapters/test_molizhishu.py`；若集成阶段创建 API 测试文档，按本片段补 stop-monitoring 用例 |
| `.env.example` | 无新增配置（复用 `MOLIZHISHU_*`） | 不改 |
| `README.md` | 无 | 不改 |

## 12. 数据库迁移

- **无新增 migration**：复用 `cancelled` 状态，不新增 `stopped` 枚举；`is_deleted / deleted_at` 已在 `BaseModel` 全表存在。
- `alembic heads` 当前单 head `geo_monitoring_0020`，未受影响。

## 13. 测试

`backend/tests/geo_monitoring/test_stop_monitoring.py`（9 项）+ `adapters/test_molizhishu.py`（stop_task PUT / 错误脱敏）覆盖：

1. 采集中 molizhishu run 停止成功 → run 软删除、collection/analysis/report 不推进。
2. QueryTask / ProviderBatch / Answer / 引用 / 品牌 / 推理 均软删除（含 success 答案）。
3. 已软删除 run 不触发 `maybe_enqueue_run_analysis`。
4. late callback（assigned）命中已停止 run → 不改任务、不写答案、不入分析。
5. 非采集阶段 run → `40903`。
6. 非 molizhishu run → `40904`，且不调用第三方 stop。
7. 多 QueryTask / ProviderBatch 共享同一 `provider_task_id` → stop 只调度一次。
8. `MolizhishuAdapter.stop_task` 使用 `PUT /task/{taskId}/stop`，Bearer 鉴权，错误脱敏不泄露 token。
9. 任务无 `provider_task_id` 时，仅靠 `ProviderBatch.provider_task_id` 也能收集 stop 目标。
10. 无 migration：`alembic heads` 仍单 head。
