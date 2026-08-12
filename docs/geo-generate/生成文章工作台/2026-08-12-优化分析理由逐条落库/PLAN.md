# 优化分析理由逐条落库 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 优化分析多问题理由生成改为成功一条落库一条；部分失败时批次仍 `succeeded`，并在 `error_summary.failed_prompts` 记录失败项。

**Architecture:** 理由生成仍在事务外、受控并行；去掉「首败 cancel + 内存攒齐后原子 bulk 发布」。每条成功用独立短事务 `create_issue`；全部结束后一次短事务 `finalize_analysis`。0 成功走 `failed`，≥1 成功走 `succeeded`（可带 `failed_prompts`）。

**Tech Stack:** Python 3.11、SQLAlchemy 2.0、Dramatiq（既有 actor）、pytest、SQLite、Fake 理由生成器。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)；冲突时以用户当次确认和 SPEC 为准。
- 不新增表、列、状态枚举、Alembic migration。
- 不引入 `partial_success`；不做失败补跑；不改骨架分析；不改前端契约。
- 外部 LLM 调用不得位于数据库长事务内；每条 issue 独立短事务。
- 测试必须使用 SQLite、Stub broker、Fake 生成器；不连接真实模型 / Redis。
- 后端命令必须使用 `backend/.venv/bin/python`；单次 pytest 工具超时 ≤60s。
- 当前分支工作；仅当用户明确要求时才 commit / push / PR。
- 保护工作树中其它未提交改动；改前改后检查 `git status --short`。
- 有 `.codegraph/` 时优先 CodeGraph；源码验收通过后 `codegraph sync`。

---

## File Structure

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_generate/services/optimization_analysis.py` | 并行理由：不 cancel；成功即落库；`finalize_analysis`；`failed_prompts` 组装；异常收尾按 SPEC §5.1 |
| `backend/app/geo_generate/services/error_summary.py` | 可选：提供附带 `failed_prompts` 的构造 helper（或在 optimization_analysis 内组装，保持四键 + 扩展键） |
| `backend/tests/geo_generate/test_optimization_analysis_pipeline.py` | 重写/追加：部分失败、全失败、全成功、模型不一致、异常后已有 issue |
| `docs/geo-generate/FEATURE_CHANGES.md` | 实现后追加变更记录 |
| `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台优化分析执行/SPEC.md` | 回改原子发布表述 |
| `docs/geo-generate/生成文章工作台/2026-08-10-优化分析失败诊断摘要/SPEC.md` | 标注被本主题覆盖的 D1 |
| `docs/geo-generate/生成文章工作台/2026-08-11-Worker错误摘要JSON化/SPEC.md` | 标注 succeeded+failed_prompts 例外 |
| `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md` | 回改「failed 不得保留部分问题行 / 原子写入」 |

### 原则上不改

| 文件 | 原因 |
| --- | --- |
| `backend/app/geo_generate/models.py` | 无新状态/列 |
| `backend/app/worker/actors/optimization_analysis.py` | 仍调 `run_analysis_pipeline`；仅当返回值语义需区分日志时最小调整 |
| `backend/app/geo_generate/api/*` | 本轮不暴露 `failed_prompts` |
| `frontend/*` | 不做 |

---

### Task 1: 流水线行为单测（Red）

**Files:**

- Modify: `backend/tests/geo_generate/test_optimization_analysis_pipeline.py`
- Consumes: 现有 pipeline 夹具 / Fake 理由生成器模式
- Produces: 失败测试锁定 SPEC §4

- [ ] **Step 1: 追加/改写断言「部分失败仍 succeeded 且落库成功项」**

```python
def test_partial_reason_failures_persist_successes_and_mark_succeeded(
    db_session, session_factory, ...
):
    """3 题中第 2 题失败：2 条 issue，status=succeeded，failed_prompts 含失败 prompt_id。"""
    # Fake：prompt_id 映射 → 成功或 raise BusinessException
    ...
    outcome = run_analysis_pipeline(session_factory=session_factory, analysis_id=analysis.id, reason_generator=fake)
    assert outcome == "succeeded"
    issues = issue_repo.list_by_analysis(db_session, project_id=..., analysis_id=analysis.id)
    assert {i.prompt_id for i in issues} == {ok1, ok3}
    db_session.refresh(analysis)
    assert analysis.status == "succeeded"
    assert analysis.error_summary["failed_prompts"][0]["prompt_id"] == failed_id
```

- [ ] **Step 2: 追加全失败 / 全成功 / 模型不一致 / 异常收尾用例骨架**

```python
def test_all_reason_failures_mark_failed_without_issues(...): ...
def test_all_reasons_succeed_clears_error_summary(...): ...
def test_reason_model_mismatch_skips_issue_keeps_batch_succeeded(...): ...
def test_pipeline_exception_after_persisted_issue_finalizes_succeeded(...): ...
```

- [ ] **Step 3: 跑测试确认失败（旧原子语义）**

```bash
cd /Users/seam/Documents/01-Work/code-src/GEO-Platform && \
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  -k "partial_reason_failures or all_reason_failures or all_reasons_succeed or reason_model_mismatch or exception_after_persisted" \
  --timeout=60
```

Expected: FAIL（仍整批失败或不写部分 issue，或无 `failed_prompts`）。

- [ ] **Step 4: 可选 commit（仅用户要求时）**

---

### Task 2: 实现逐条落库与 finalize（Green）

**Files:**

- Modify: `backend/app/geo_generate/services/optimization_analysis.py`
- Optional Modify: `backend/app/geo_generate/services/error_summary.py`
- Interfaces:
  - Produces: `persist_issue(session_factory, row: dict) -> None`
  - Produces: `finalize_analysis(db, analysis, *, monitor_run_ids, reason_model, status, error_summary) -> None`
  - Produces: `build_partial_reason_error_summary(*, passed, total, failed_prompts, stage="llm") -> dict`

- [ ] **Step 1: 改造 `_generate_reasons_parallel`（或拆分为 generate+persist）**

要点：

1. `as_completed` 循环内：成功则立刻 `persist_issue`；失败则 append `failed_prompts`，**不** `cancel` 其它 future。
2. 首个成功设置 `reason_model`；后续 `model != reason_model` → 记 `code=reason_model_mismatch`，不落库。
3. 返回 `(persisted_count, reason_model, failed_prompts)`，不再依赖「全成功才返回 issue_rows」。

参考形状：

```python
def _persist_one_issue(session_factory, row: dict) -> None:
    db = session_factory()
    try:
        issue_repo.create_issue(db, **row)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
```

- [ ] **Step 2: 改造 `run_analysis_pipeline` 终态**

```python
# 伪代码
persisted, reason_model, failed_prompts = _generate_reasons_and_persist(...)
if persisted == 0:
    summary = build_partial_reason_error_summary(
        passed=0, total=reason_total, failed_prompts=failed_prompts
    )
    fail_analysis(...)  # 或 finalize status=failed
    return "failed"

error_summary = None
if failed_prompts:
    error_summary = build_partial_reason_error_summary(
        passed=persisted, total=reason_total, failed_prompts=failed_prompts
    )
finalize_analysis(
    ...,
    status="succeeded",
    reason_model=reason_model,
    error_summary=error_summary,  # None ⇒ 清空
    monitor_run_ids=scope.monitor_run_ids,
)
return "succeeded"
```

- [ ] **Step 3: 异常收尾**

在现有 `except Exception` 中：先查该 `analysis_id` 是否已有 issue；有则 `finalize` 为 `succeeded` 并构造 `failed_prompts`（未完成项用 `pipeline_aborted`）；无则保持 `fail_analysis`。

- [ ] **Step 4: 跑 Task 1 相关测试至 PASS**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  -k "partial_reason_failures or all_reason_failures or all_reasons_succeed or reason_model_mismatch or exception_after_persisted" \
  --timeout=60
```

Expected: PASS。

- [ ] **Step 5: 全量优化分析相关回归**

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py \
  --timeout=60
```

Expected: PASS。修复任何仍假设「原子发布 / 首败整批失败」的旧断言。

---

### Task 3: 并行不 cancel 的行为锁

**Files:**

- Modify: `backend/tests/geo_generate/test_optimization_analysis_pipeline.py`
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`（若 Step 2 未完成）

- [ ] **Step 1: Fake 计数器测试**

```python
def test_reason_failure_does_not_cancel_siblings(...):
    calls = []
    class Fake:
        def generate(self, ctx):
            pid = ctx["prompt_id"]
            calls.append(pid)
            if pid == fail_id:
                raise BusinessException(message="优化理由生成服务不可用", code=50346)
            return ("理由", {"system": "s", "user": "u"}, "model-a")
    ...
    run_analysis_pipeline(...)
    assert set(calls) == set(all_prompt_ids)  # 失败题与其它题均被调用
```

- [ ] **Step 2: 跑测至绿**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py::test_reason_failure_does_not_cancel_siblings \
  --timeout=60
```

---

### Task 4: 文档回改与 FEATURE_CHANGES

**Files:**

- Modify: 见 File Structure 文档行
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

- [ ] **Step 1: 回改旧 SPEC / 数据库说明书冲突句**

至少覆盖：

- 优化分析执行 SPEC §5.3 步骤 5「原子写入全部 issue」→ 指向本主题
- 失败诊断摘要 SPEC D1「仍原子发布」→ 标注已被本主题覆盖
- Worker JSON 化 SPEC D3「成功时整列 NULL」→ 增加优化分析部分成功例外
- 数据库设计说明书「failed 不得保留部分问题行 / 同短事务原子写入」→ 按本 SPEC §5.3

- [ ] **Step 2: FEATURE_CHANGES 追加条目**

须含：变更摘要、影响范围、验证方式（对应 pytest 路径）。

- [ ] **Step 3: 局部目录检查**

确认：

- 目录名 `2026-08-12-优化分析理由逐条落库`
- `SPEC.md` / `PLAN.md` 存在
- 内部相对链接可解析
- `git diff --check` 无空白错误

```bash
git diff --check
ls "docs/geo-generate/生成文章工作台/2026-08-12-优化分析理由逐条落库"
```

- [ ] **Step 4: 若存在 CodeGraph，sync**

```bash
codegraph status && codegraph sync && codegraph status
```

---

## Spec Coverage Checklist

| SPEC 要求 | Task |
| --- | --- |
| D1 逐条落库 | Task 2 |
| D2 不 cancel | Task 2 / 3 |
| D3 succeeded / failed 规则 | Task 1 / 2 |
| D4 `failed_prompts` | Task 1 / 2 |
| D5 全成功清空 error_summary | Task 1 / 2 |
| D6 部分成功带 error_summary | Task 1 / 2 |
| D7 工作台仍认 succeeded | 无代码（既有 `get_latest_succeeded`）+ 回归 |
| D8 不做补跑 | 范围外 |
| D9 reason_model / mismatch | Task 1 / 2 |
| D10 不改 API 暴露 | 范围外 |
| D11 无 migration | 全程 |
| 异常后已有 issue → succeeded | Task 1 / 2 |
| 文档 / FEATURE_CHANGES | Task 4 |

## Self-Review Notes

- 无 TBD/TODO 占位实现步骤。
- `publish_succeeded` 可删可留薄包装，但不得再 bulk 依赖「全成功才调用」。
- Actor 日志：业务 `failed` 与 `succeeded`（含部分失败）仍按 `run_analysis_pipeline` 返回值区分；部分成功返回 `succeeded`。
