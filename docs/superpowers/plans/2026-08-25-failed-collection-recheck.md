# 失败采集全量结果重查与补录 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将既有失败采集补录接口改为重查全部可查询的失败 Attempt，并且只在对应模力指数 subtask 返回有效 `completed` 结果时恢复事实。

**Architecture:** 保留现有 API、Run 认领和 collection Actor。候选筛选从 poll-limit 假失败扩展为所有具有完整且一致 provider 标识的失败 Attempt；Actor 不再以主任务状态阻断，而是逐 Attempt 直查 subtask 结果。新增仅供 Actor 调用的受控恢复入口，允许已验证的失败 Attempt 回写成功，同时保持公网 callback 的严格 poll-limit 恢复边界。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、Dramatiq、pytest、respx、SQLite 测试库。

**Spec:** `docs/superpowers/specs/2026-08-25-failed-collection-recheck-design.md`

## Global Constraints

- 仅支持 `collection_source=molizhishu`、Run 已终态且 `collection_status in {partial_success, failed}`、Run 未取消、分析未 `pending/running` 的既有门禁。
- 不创建 ProviderBatch、第三方 task/subtask 或 CollectionAttempt；缺失已有 provider 标识的失败 Attempt 不得猜测性重试。
- 主任务状态不得作为 subtask 结果查询门禁；每个可查询失败 Attempt 都直接请求既有 `/task/result/{taskId}/{subTaskId}`。
- 只有有效 `completed` 结果可以恢复事实；`pending`、第三方失败、请求错误、非法结果与标识缺失均保留原失败事实。
- 普通第三方 callback 的非 poll-limit 失败恢复边界不得放宽；仅本 Actor 的可信内部调用可恢复已验证失败。
- 外部 HTTP 不得位于数据库长事务内；错误摘要必须脱敏、限量、限长。
- 不改数据库结构、不新增路由或 Pydantic 请求体；`eligible_attempt_count` 改为“可查询失败 Attempt 数”，原响应字段保持兼容。
- 不创建、切换、提交、推送分支；所有后端命令使用 `backend\.venv\Scripts\python.exe`。

---

## File Structure

| 文件 | 责任 |
| --- | --- |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 分类失败 Attempt、认领 job、逐 subtask 查询、受控恢复编排、runtime 统计和 Run/Batch 聚合。 |
| `backend/app/geo_monitoring/services/collection.py` | 区分可信手工重查与公网 callback，复用成功事实写入而不放宽 callback 恢复权限。 |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py` | 覆盖候选、Actor 状态分支、runtime 计数、并发去重和重分析行为。 |
| `backend/tests/geo_monitoring/test_molizhishu_callback.py` | 锁定普通 callback 对非 poll-limit 失败仍为 `ignored` 的安全边界。 |
| `docs/API接口文档.md` | 在 `test` 集成分支更新接口候选语义和运行结果说明。 |
| `docs/change-notes/failed-collection-recheck.md` | 记录监测接口行为变更、页面影响、验证和运行/部署影响。 |

## Task 1: 扩展候选分类与 API 认领语义

**Files:**

- Modify: `backend/app/geo_monitoring/services/collection_backfill.py:26-188`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py:43-440`

**Interfaces:**

- Produces: `CollectionBackfillScan(candidates: list[CollectionBackfillCandidate], skipped_unqueryable_attempt_count: int)`。
- Produces: `scan_collection_backfill_candidates(db: Session, run_id: int) -> CollectionBackfillScan`。
- Preserves: `list_collection_backfill_candidates(db, run_id, attempt_id=None) -> list[CollectionBackfillCandidate]`，供逐条并发重验调用。
- Consumes later: `CollectionBackfillScan.skipped_unqueryable_attempt_count` 写入 job runtime 并由 Actor 初始化 counters。

- [ ] **Step 1: 写候选放宽的失败测试**

在 `test_collection_backfill_api.py` 的候选测试区新增以下测试，并保留原有“缺 task/subtask/平台/模式/`molizhishu_platform` 必须排除”的覆盖：

```python
def test_backfill_candidate_accepts_non_poll_limit_failed_attempt(db):
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    attempt.error_code = "invalid_request"
    attempt.error_message = "molizhishu provider batch failed"
    db.commit()

    candidates = list_collection_backfill_candidates(db, seeded["run_id"])

    assert [candidate.attempt_id for candidate in candidates] == [seeded["attempt_id"]]


def test_backfill_scan_counts_failed_attempt_without_queryable_provider_ids(db):
    seeded = _seed_backfill_run(db)
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    attempt.provider_subtask_id = None
    db.commit()

    scan = scan_collection_backfill_candidates(db, seeded["run_id"])

    assert scan.candidates == []
    assert scan.skipped_unqueryable_attempt_count == 1
```

同时更新既有 `test_backfill_candidate_requires_every_recovery_predicate` 参数矩阵：将 `{"error_code": "invalid_request"}` 和 `{"error_message": "provider timeout"}` 两行的期望值从 `0` 改为 `1`；保留 `{"provider_status": "error"}`、`{"provider_subtask_id": None}` 与 `Observation.status="success"` 的期望值 `0`。这使旧测试明确表达新的候选边界。

- [ ] **Step 2: 运行新增测试，确认当前实现失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py -k "accepts_non_poll_limit or counts_failed_attempt_without_queryable"
```

Expected: FAIL。第一条会因旧 `error_code/error_message` 谓词返回空候选；第二条会因扫描接口尚不存在而失败。

- [ ] **Step 3: 实现统一失败扫描与候选谓词**

在 `collection_backfill.py` 紧邻 `CollectionBackfillCandidate` 定义不可变扫描结果类型，并实现“先枚举失败 Attempt、再分类”的单一入口。候选行仍使用 Batch/Attempt/Observation 的同一联表事实；不可查询计数来自全部失败 Attempt 减去满足完整标识的候选数，而不是从 Run 汇总计数推导。

```python
@dataclass(frozen=True)
class CollectionBackfillScan:
    candidates: list[CollectionBackfillCandidate]
    skipped_unqueryable_attempt_count: int


def scan_collection_backfill_candidates(
    db: Session, run_id: int
) -> CollectionBackfillScan:
    failed_attempt_count = _count_failed_backfill_attempts(db, run_id)
    candidates = _list_collection_backfill_candidates(db, run_id)
    return CollectionBackfillScan(
        candidates=candidates,
        skipped_unqueryable_attempt_count=failed_attempt_count - len(candidates),
    )


def list_collection_backfill_candidates(
    db: Session, run_id: int, attempt_id: int | None = None
) -> list[CollectionBackfillCandidate]:
    return _list_collection_backfill_candidates(db, run_id, attempt_id=attempt_id)
```

`_list_collection_backfill_candidates` 必须保留以下约束：Batch 未软删除、Batch/Attempt task ID 非空且一致、Attempt subtask/platform/mode 非空、`request_json.molizhishu_platform` 非空、Observation 与 Attempt 均为 `failed`。删除 `error_code == "pending"` 与 `error_message.contains(POLL_LIMIT_ERROR_FRAGMENT)`；删除后若 `POLL_LIMIT_ERROR_FRAGMENT` 没有其他生产用途，一并移除该常量和对应无效 import/reference。

在 `claim_collection_backfill` 使用 `scan_collection_backfill_candidates`：仍以 `len(scan.candidates)` 决定 `no_eligible_attempts` 和 API 的 `eligible_attempt_count`，并把 `skipped_unqueryable_attempt_count` 写入新 runtime。不要更改 Run 级门禁或响应 schema。

- [ ] **Step 4: 运行候选与 API 认领回归测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py -k "backfill_candidate or backfill_api_claims or backfill_api_completed"
```

Expected: PASS。非 poll-limit 失败可认领；缺失标识不入队；原 API 幂等、Run 门禁和无候选行为不回归。

- [ ] **Step 5: 检查本任务的最小差异，不提交**

Run:

```powershell
git diff --check -- backend/app/geo_monitoring/services/collection_backfill.py backend/tests/geo_monitoring/test_collection_backfill_api.py
```

Expected: 无输出。保留改动供下一任务继续使用，不创建 Git commit。

## Task 2: 改为逐 subtask 直查并保留未恢复失败事实

**Files:**

- Modify: `backend/app/geo_monitoring/services/collection_backfill.py:211-680`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py:560-1180`

**Interfaces:**

- Consumes: `CollectionBackfillScan` 与放宽后的 `list_collection_backfill_candidates`。
- Produces: `CollectionBackfillCounters` 新字段 `pending_attempt_count`、`invalid_result_attempt_count` 与 `skipped_unqueryable_attempt_count`。
- Produces: Actor 对任意候选以 `last_status=None` 调用 `get_molizhishu_subtask_result`；不再要求 `/task/status/{taskId}` 返回 `completed`。
- Consumes later: `recover_failed_observation_from_manual_recheck`（Task 3）仅在合法 `completed` payload 时调用。

- [ ] **Step 1: 写主任务失败仍可恢复和非完成不改写的失败测试**

在现有 `collection_backfill_env` fixture 下新增下列测试。测试不能 mock `/task/status/{taskId}`；应断言该 URL 未被调用。

```python
@respx.mock
def test_backfill_queries_completed_subtask_when_parent_task_is_failed(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    result_route = respx.get(
        f"{BACKFILL_BASE_URL}/task/result/task-backfill-1/sub-backfill-1"
    ).mock(return_value=httpx.Response(200, json=_completed_result_payload()))
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert result_route.call_count == 1
    with session_factory() as db:
        assert db.get(Observation, seeded["observation_id"]).status == "success"


@respx.mock
@pytest.mark.parametrize("result_status", ["pending", "processing", "failed", "stopped"])
def test_backfill_keeps_existing_failure_for_non_completed_subtask(
    collection_backfill_env, session_factory, result_status
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mock_subtask_result_status(result_status)
    before = _attempt_failure_snapshot(session_factory, seeded["attempt_id"])
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    assert _attempt_failure_snapshot(session_factory, seeded["attempt_id"]) == before
```

`_attempt_failure_snapshot` 必须返回 `provider_status`、`error_code`、`error_message`、`finished_at` 以及 Observation 的 `status`、`invalid_reason`；这防止实现仅保留错误文本却错误改写其他失败事实。

- [ ] **Step 2: 运行 Actor 行为测试，确认当前实现失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py -k "parent_task_is_failed or keeps_existing_failure_for_non_completed"
```

Expected: FAIL。当前 Actor 会先请求主任务状态，并在其非 `completed` 时跳过 subtask 结果请求；当前实现也会把 terminal failure payload 写回 Attempt/Observation。

- [ ] **Step 3: 实现无主任务门禁的逐 Attempt 查询与精确计数**

在 `execute_collection_backfill` 中移除 `get_molizhishu_task_status`、`extract_molizhishu_task_status_payload` 与 `ProviderBatch.raw_status_json` 写入的执行依赖。保持按 Batch 分组和每 Batch 获取凭证，但对每个通过 `_candidate_still_eligible` 重验的候选直接请求结果：

```python
result_response = await get_molizhishu_subtask_result(
    candidate.provider_task_id,
    candidate.provider_subtask_id,
    api_key=credential.api_key or "",
    base_url=runtime.settings.MOLIZHISHU_BASE_URL,
    timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
    molizhishu_platform=candidate.molizhishu_platform,
    mode=candidate.provider_mode,
    last_status=None,
)
```

状态分支必须如下实现：

```python
if result_status in {"pending", "assigned", "processing"}:
    counters.pending_attempt_count += 1
    continue
if result_status in {"failed", "stopped"}:
    counters.provider_failed_attempt_count += 1
    continue
if result_status != "completed":
    counters.invalid_result_attempt_count += 1
    _append_sanitized_error(counters, f"unsupported subtask status: {result_status or 'unknown'}")
    continue
outcome = _apply_backfill_result(runtime.session_factory, candidate, payload)
```

捕获 `AdapterError` 与 `MolizhishuPendingError` 时只增加 `request_failed_attempt_count` 并写入脱敏摘要。`completed` payload 解析失败时只增加 `invalid_result_attempt_count` 并保留旧失败事实；不要调用会将失败改为 `invalid_request` 的旧收敛逻辑。

初始化 `counters.skipped_unqueryable_attempt_count` 为 Task 1 扫描得到的值。`_finalize_collection_backfill` 写入第 7 节定义的全部新计数，并以最终基础候选数写 `remaining_eligible_attempt_count`。

- [ ] **Step 4: 运行 Actor 全量回归测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py
```

Expected: PASS。更新或替换原“主任务未完成不查结果”的测试，使其断言新语义；保留请求失败隔离、重复 job、Run/Batch 聚合和分析重排队的覆盖。

- [ ] **Step 5: 检查运行时统计和最小差异，不提交**

Run:

```powershell
git diff --check -- backend/app/geo_monitoring/services/collection_backfill.py backend/tests/geo_monitoring/test_collection_backfill_api.py
```

Expected: 无输出。确认新 job runtime 同时含 `checked_attempt_count`、`recovered_attempt_count`、`duplicate_attempt_count`、`pending_attempt_count`、`provider_failed_attempt_count`、`request_failed_attempt_count`、`invalid_result_attempt_count`、`skipped_unqueryable_attempt_count` 和 `remaining_eligible_attempt_count`。

## Task 3: 增加可信内部恢复入口并锁定 callback 安全边界

**Files:**

- Modify: `backend/app/geo_monitoring/services/collection.py:1657-1846`
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py:344-425`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py:899-1180`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py:662-725`

**Interfaces:**

- Produces: `recover_failed_observation_from_manual_recheck(db: Session, *, observation_id: int, attempt_id: int, provider_task_id: str, provider_subtask_id: str, provider_mode: str, payload: dict) -> MolizhishuCallbackResult`。
- Produces: `apply_observation_provider_result(db: Session, resolved: ResolvedProviderTarget, payload: dict[str, Any], *, allow_failed_recovery: bool = False) -> MolizhishuCallbackResult` 的内部调用约定；公网 callback 必须始终使用默认 `False`。
- Consumes: Task 2 的合法 completed payload 与 `CollectionBackfillCandidate` 字段。

- [ ] **Step 1: 写受控恢复与 callback 不放宽的失败测试**

在补录测试中增加非 poll-limit 失败被内部 Actor 恢复的断言；在 callback 测试中保留并强化普通 callback 仍忽略同类失败的断言：

```python
def test_manual_recheck_recovers_non_poll_limit_failed_attempt(
    collection_backfill_env, session_factory
):
    seeded = _seed_backfill_run_in_new_session(session_factory)
    _mark_attempt_as_provider_failure(session_factory, seeded["attempt_id"])
    _mock_completed_result_for_seeded_attempt()
    job_id = _claim_job(session_factory, seeded["run_id"])

    asyncio.run(execute_collection_backfill(seeded["run_id"], job_id))

    with session_factory() as db:
        assert db.get(Observation, seeded["observation_id"]).status == "success"
        assert db.get(CollectionAttempt, seeded["attempt_id"]).error_code is None


@pytest.mark.parametrize(
    ("error_message", "error_code"),
    [("provider timeout", "invalid_request")],
)
def test_late_callback_does_not_recover_non_poll_limit_failures(
    session_factory, tmp_path, monkeypatch, error_message, error_code
):
    _configure_callback_runtime(session_factory, tmp_path)
    _patch_analysis_enqueue(monkeypatch)
    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(
            db, error_message=error_message, error_code=error_code
        )
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id=seeded["provider_task_id"],
                subtask_id=seeded["provider_subtask_id"],
            ),
        )
        assert result.outcome == "ignored"
    with session_factory() as db:
        assert db.get(Observation, seeded["observation_id"]).status == "failed"
```

另加 completed 但非法 payload 的断言：`error_code`、`error_message`、Observation `status` 与 `invalid_reason` 必须和调用前一致，runtime 仅增加 `invalid_result_attempt_count`。

- [ ] **Step 2: 运行受控恢复测试，确认当前实现失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\geo_monitoring\test_molizhishu_callback.py -k "manual_recheck_recovers_non_poll_limit or late_callback_does_not_recover_non_poll_limit or invalid_payload"
```

Expected: FAIL。现有 `_apply_backfill_result` 调用公网 callback 路径，非 poll-limit 已完成结果被判为 `ignored`；非法 payload 处理会改写局部失败事实。

- [ ] **Step 3: 实现可信内部入口，复用成功写入链路**

在 `collection.py` 新增 `recover_failed_observation_from_manual_recheck`。它必须在同一短事务中锁定 Observation 与 Attempt，验证以下条件后才调用共享成功写入逻辑：

```python
assert observation.status == "failed"
assert attempt.provider_status == "failed"
assert attempt.id == attempt_id
assert attempt.provider_task_id == provider_task_id
assert attempt.provider_subtask_id == provider_subtask_id
assert attempt.provider_mode == provider_mode
assert run is not None and not run.is_deleted and run.status != "cancelled"
```

将 `apply_observation_provider_result` 的失败恢复判定改为显式 keyword-only 参数：

```python
def apply_observation_provider_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
    *,
    allow_failed_recovery: bool = False,
) -> MolizhishuCallbackResult:
    recovered = observation.status == "failed" and (
        allow_failed_recovery
        or (
            attempt.error_code == ErrorCategory.PENDING.value
            and "batch poll limit exceeded" in (attempt.error_message or "")
        )
    )
```

`handle_molizhishu_callback`、`route_provider_result` 与所有公网 API 调用都使用默认值。只有 `recover_failed_observation_from_manual_recheck` 在完成锁内重验后传入 `allow_failed_recovery=True`。在 `collection_backfill._apply_backfill_result` 改为调用该内部入口；删除或改造 `_mark_invalid_payload_attempt`，使 completed 非法 payload 只返回 `invalid_payload` 供 counter 记录，绝不覆盖原失败事实。

- [ ] **Step 4: 运行受控恢复、callback 和并发回归测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\geo_monitoring\test_molizhishu_callback.py
```

Expected: PASS。手工重查可恢复非 poll-limit 失败；普通 callback 仍不会恢复；并发 callback 先成功时手工重查按 `duplicate` 收敛；非法结果不改写失败事实。

- [ ] **Step 5: 检查服务层安全边界，不提交**

Run:

```powershell
rg -n "allow_failed_recovery|recover_failed_observation_from_manual_recheck" backend/app/geo_monitoring/services backend/tests/geo_monitoring
```

Expected: `allow_failed_recovery=True` 只出现在内部手工重查入口；公网 callback 路径没有显式传入 `True`。

## Task 4: 集成文档、专项验证与索引同步

**Files:**

- Modify: `docs/API接口文档.md:2918-2954`
- Create: `docs/change-notes/failed-collection-recheck.md`
- Verify: `docs/superpowers/specs/2026-08-25-failed-collection-recheck-design.md`
- Verify: `docs/superpowers/plans/2026-08-25-failed-collection-recheck.md`

**Interfaces:**

- Documents: 原接口路径与字段不变，候选语义改为“所有可查询失败 Attempt”，仅有效 completed subtask 才恢复。
- Documents: 主任务状态不再阻断 subtask 查询；未完成/失败/异常保持原失败事实；不重新提交第三方任务。

- [ ] **Step 1: 更新监测 API 契约和 change-note**

在 API 文档的“失败采集数据手工补录”章节替换 poll-limit 专属候选描述，写明下列可观察行为：

```markdown
候选为具备一致 task/subtask 标识、平台、模式和 molizhishu_platform 的失败 Attempt。
接口逐条查询 subtask 结果，不以 Provider 主任务状态作为门禁；仅有效 completed 结果补录，pending、第三方失败、请求异常和非法结果保持原失败事实，不重新提交第三方任务。
```

创建 `docs/change-notes/failed-collection-recheck.md`，包含“契约变化”“原型影响（无新增页面字段，状态文案应避免把 queued 解释为必然恢复）”“测试”“生命周期、README、配置和部署影响（均无新增配置/部署项）”四节。保留用户已有的无关文档修改，不覆盖它们。

- [ ] **Step 2: 执行后端专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\geo_monitoring\test_molizhishu_callback.py
```

Expected: PASS。覆盖候选放宽、subtask 直查、失败事实保护、受控恢复、普通 callback 边界和分析重排队。

- [ ] **Step 3: 执行关联监测回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_analysis_api.py
```

Expected: PASS。ProviderBatch 生命周期与补录后的分析互斥/重排队不回归。

- [ ] **Step 4: 执行文档与差异检查**

Run:

```powershell
git diff --check
```

Expected: 无输出。人工检查 API 文档、change-note、设计和计划中不含凭证、乱码、`TBD`、`TODO` 或未解析的内部引用。

- [ ] **Step 5: 同步 CodeGraph 并记录最终工作区状态，不提交**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
git status --short
```

Expected: CodeGraph 同步后状态正常；`git status --short` 仅包含本改造文件和用户原有改动。不创建 Git commit，等待用户决定后续集成方式。
