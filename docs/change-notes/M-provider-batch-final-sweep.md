# 模力指数 ProviderBatch 轮询上限 final sweep + 晚到结果恢复

## 背景

`collection_source=molizhishu` 的批量采集（`MOLIZHISHU_PROVIDER_BATCH_ENABLED`）依赖轮询 `/task/result/{taskId}/{subTaskId}` 回填 QueryTask。当 `COLLECTION_MOLIZHISHU_MAX_POLLS` 轮询上限到达时，旧实现直接把所有仍未终态（pending/assigned/processing）的 subtask 一次性标 `failed(pending)`，存在两类可靠性缺口：

1. **轮询上限误判**：第三方实际已经完成（result 已有 `answerContent`），但本地恰好在最后一轮把它查为 pending 后立即放弃 → 本可成功的 subtask 被误判 failed，run 被拖进 `partial_success`。
2. **晚到结果无回收**：被误判 failed 的 subtask 之后才经 callback 推送完成结果，但 `_handle_molizhishu_single_subtask_callback` 的幂等写入 `_write_platform_answer_to_session(require_running=False)` 会跳过 `failed` 终态任务（返回 False），导致晚到结果被当作 `duplicate` 静默丢弃，任务无法恢复、分析无法刷新。

本任务在**采集侧**修这两件事（分析侧的触发可靠性由 `feat/geo-agent-analysis` 的 `maybe_enqueue_run_analysis(force=True)` 改造负责，见跨分支依赖）。

## 行为变化

### A. 轮询上限触发 final sweep

`execute_provider_batch()` 在 `pending_any and poll_count >= COLLECTION_MOLIZHISHU_MAX_POLLS` 时，不再立刻 `_fail_pending_provider_batch_tasks`，改为调用新增的 `_final_sweep_pending_subtasks()`：

- 对每个仍未终态的 subtask 再做**一次** `_fetch_molizhishu_subtask_answer`；
- result 已有 `answerContent` → 复用主轮询的归一化与幂等写入（`_write_platform_answer_to_session`）回填 Answer/引用/品牌匹配，QueryTask 标 `success`；
- 仍 `pending/assigned/processing` → 标 `failed`，`error_code=pending`、`error_message` 保持 `molizhishu batch poll limit exceeded`（供晚到结果恢复识别）；
- result 显式失败（`failed/error/stopped`）→ 按该错误标 `failed`。

之后照常 `refresh_batch_counters` → `db.commit()` → `_after_task_terminal` 刷新 run 聚合。复用 `_write_platform_answer_to_session` 的幂等保护，重复 sweep 不重复写 Answer。

旧 helper `_fail_pending_provider_batch_tasks`（fail-all）被替换为单任务 `_mark_task_poll_limit_exceeded` + 异步 `_final_sweep_pending_subtasks`。

### B. 晚到结果恢复（callback）

`_handle_molizhishu_single_subtask_callback` 的 `completed` 分支新增恢复逻辑：

1. 写入前判断 `_is_poll_limit_failed_task(task, provider_subtask_id)`：`status==failed`、`error_code==pending`、`error_message` 含 `batch poll limit exceeded`、且 provider_subtask_id 匹配；
2. 命中则 `_reset_task_for_late_result_recovery` 把任务重置回 `running`（清理 pending/failed 错误字段），交由既有幂等写入回填 Answer 并标 `success`；
3. `_after_task_terminal` 刷新 run 聚合（`valid_answer_count` 上升）；
4. **仅当恢复前 run 早已终态**时，调用新增 `retrigger_run_analysis_after_recovery(db, run_id)` 以 `force=True` 重新触发分析；run 仍在采集中时不重复触发，由自然终态过渡负责入队。

非匹配场景（subtask_id 不符、`error_message` 不含 poll limit、任务非 failed 或非 pending 错误码）不触发恢复，保持既有 `duplicate`/`task_not_found` 行为。

### 版本兼容的 force 重算

`retrigger_run_analysis_after_recovery`（位于 `services/runs.py`）调用 `maybe_enqueue_run_analysis(run_id, force=True, db=db)`，并对 `force` 形参缺失的旧签名做兼容：

```python
try:
    return maybe_enqueue_run_analysis(run_id, force=True, db=db)
except TypeError as exc:
    if "force" in str(exc):
        return maybe_enqueue_run_analysis(run_id, db=db)  # 旧签名：对已分析 run 为 no-op
    raise
```

恢复 + 聚合刷新在本分支即可独立工作并测试；`force=True` 的真正重算依赖 `feat/geo-agent-analysis` 合入后生效（见跨分支依赖）。

## 跨分支依赖

- 配套的分析侧可靠性修复（force 重算、`ANALYSIS_STALE_SECONDS`/`ANALYSIS_MAX_AUTO_RETRIES`、`valid_answer_count==0` 落 skipped、running 卡死兜底）属于 `feat/geo-agent-analysis`（`docs/change-notes/analysis-reliability-dashboard-non-null.md`）。
- **本分支采取方案 (b)**：恢复 + 刷新先落地、可独立测试；re-trigger 以版本兼容方式调用 `maybe_enqueue_run_analysis(run_id, force=True)`，未合入时对已分析 run 为 no-op，不在本分支重复实现分析触发逻辑。
- 说明：核对 `feat/geo-agent-analysis` 分支当前 `backend/app/worker/actors/analysis.py` 的 `maybe_enqueue_run_analysis` 签名仍为 `(run_id, *, db=None)`，`force` 形参尚未合入；因此方案 (a)（先合入该分支）当前并不会带来 force 能力，方案 (b) 是当前唯一可在本分支闭环的选择。TODO 注释已留在 `retrigger_run_analysis_after_recovery`，待 geo-agent-analysis 合入后移除兼容分支。

## 接口影响

- API 接口本身不变：模力指数 callback `/api/geo-monitoring/provider-callbacks/molizhishu`（及 `/api/v1/...` 兼容前缀）请求/响应字段、错误码、`outcome` 取值集合（`processed`/`duplicate`/`ignored`/`task_not_found`/`failed_task`/`invalid_payload`）均无变化。晚到恢复命中的 callback 仍返回 `outcome=processed`。
- 无新增/废弃接口，无新增错误码。
- 仅影响 `collection_source=molizhishu` 且启用 `MOLIZHISHU_PROVIDER_BATCH_ENABLED` 的采集链路；其他 `collection_source` 与单任务路径不受影响。
- 未新增任何配置项：复用既有 `COLLECTION_MOLIZHISHU_MAX_POLLS`、`COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS`。

## 数据库影响

- 无表/字段/索引/约束变化，无需 Alembic migration。
- `QueryTask` 复用既有 `status` / `error_code` / `error_message` / `provider_status` 字段表达「pending + batch poll limit exceeded」与恢复语义。

## 文档同步

- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`（总文档）：无字段/接口变化，集成阶段无需更新；本片段为行为可靠性修复说明。
- `docs/采集任务生命周期说明.md`：已补充「轮询上限 final sweep」与「晚到结果恢复」两段（本功能分支内同步）。
- `docs/API测试文档.md`：callback 幂等用例已覆盖晚到恢复的 `processed`/`duplicate` 行为，无新错误码需补。
- `.env.example` / README / 部署文档：无新配置，无影响。

## 测试覆盖

`backend/tests/geo_monitoring/test_molizhishu_provider_batch.py` 新增（A）：

- `test_final_sweep_recovers_pending_subtasks_when_poll_limit_reached`：达到 MAX_POLLS、final sweep 查到最后仍未终态的 subtask 已完成 → 全部 success、batch `completed`、run `completed`，并断言 `maybe_enqueue_run_analysis` 被调用。
- `test_final_sweep_marks_still_pending_subtask_failed_at_poll_limit`：达到 MAX_POLLS、最后 subtask 仍 pending → run `partial_success`、`maybe_enqueue_run_analysis` 被调用、未恢复任务 `failed` + `error_code=pending` + `batch poll limit exceeded`。
- `test_final_sweep_is_idempotent_no_duplicate_answers`：恢复后再次执行 batch（已终态）不重复写 Answer、不重复计数、分析仅入队一次。
- `test_final_sweep_marks_subtask_with_explicit_failure_status`（参数化 `failed`/`error`/`stopped`）：sweep 阶段 result 返回显式失败时按对应 category 标 `failed`（`invalid_request`/`cancelled`，非 pending/poll-limit），且不影响同 batch 其他 subtask 恢复为 success、run 进 `partial_success`。

`backend/tests/geo_monitoring/test_molizhishu_callback.py` 新增（B）：

- `test_late_callback_recovers_poll_limit_failed_task`：failed + pending(poll limit exceeded) 且 subtask 匹配 → 恢复为 success、回填 Answer、`valid_answer_count` 上升，并断言 `maybe_enqueue_run_analysis(run_id, force=True)` 被调用。
- `test_late_callback_recovery_is_idempotent`：重复 callback 不重复写 Answer/引用。
- `test_late_callback_does_not_recover_non_poll_limit_failures`（参数化）：`error_message` 不含 poll limit / 非 pending 错误码不触发恢复。
- `test_late_callback_unknown_subtask_not_found`：subtask_id 不符 → `task_not_found`，不恢复。
- `test_late_callback_skips_recovery_when_run_not_terminal`：run 仍采集中时不走 force 重算（由自然终态过渡负责）。

全部第三方 HTTP 均 mock（respx / MockMolizhishuAdapter），不访问真实模力指数接口；真实 token 不入 fixture。
