# 骨架与优化分析人工触发 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为测试/联调提供按项目的骨架分析与优化分析人工触发 HTTP API，进行中冲突拒绝，并补齐可审计的中文流程日志。

**Architecture:** 复用既有 `create_skeleton_run` + `analyze_skeleton_run` 与 `trigger_manual_run` + `analyze_optimization_analysis`；仓储增加「进行中最新一条」查询；`BusinessException` 可选 `data` 承载 `40948` 冲突体；API 仅负责鉴权、触发与响应，不跑 pipeline。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、Dramatiq（Stub/Fake dispatch）、pytest、既有 `require_api_auth` / `ensure_project_tenant_access` / broker 预检。

## Global Constraints

- 后端 Python 一律 `backend/.venv/bin/python`；单次 pytest 超时 ≤60s。
- 禁止平行 pipeline/actor；禁止真实 LLM/抓取进自动化测试。
- 无 Alembic；不改 `frontend/`；不改监测侧总文档。
- 文档落点仅 `docs/geo-generate/`；行为变更写入 `FEATURE_CHANGES.md`。
- 人工触发绕过周期幂等；`pending`/`running` → `40948`。
- Commit 步骤仅在用户明确要求时执行。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/core/exceptions.py` | Modify | `BusinessException.data` + handler |
| `backend/app/geo_generate/repositories/skeleton.py` | Modify | `get_in_progress_run` |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | Modify | `get_in_progress_analysis` |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | Modify | `trigger_manual_skeleton_run` + 触发日志 |
| `backend/app/geo_generate/services/optimization_analysis.py` | Modify | `trigger_manual_run` 冲突校验 + 中文阶段日志 |
| `backend/app/geo_generate/schemas/articles.py`（或 `schemas/skeleton.py`） | Modify/Create | `SkeletonAnalysisRunResponse` |
| `backend/app/geo_generate/api/skeleton_analysis.py` | Create | POST skeleton-analysis-runs |
| `backend/app/geo_generate/api/optimization_analysis.py` | Modify（若需） | 保持薄封装 |
| `backend/app/geo_generate/api/__init__.py` | Modify | 注册 router |
| `backend/app/worker/actors/skeleton_analysis.py` | Modify | 中文日志校对 |
| `backend/app/worker/actors/optimization_analysis.py` | Modify | 中文日志 |
| `backend/tests/geo_generate/...` | Create/Modify | API/service/repo/日志断言 |
| `docs/geo-generate/**` | Modify | FEATURE_CHANGES、API 文档、交叉 SPEC、OpenAPI |

---

### Task 1: BusinessException 可选 data

**Files:**
- Modify: `backend/app/core/exceptions.py`
- Test: `backend/tests/geo_generate/test_business_exception_data.py`（或并入既有 core/exceptions 测试若存在）

**Interfaces:**
- Produces: `BusinessException(message, code=1, status_code=200, data=None)`；handler → `fail(..., data=exc.data)`

- [ ] **Step 1: 写失败测试**

```python
def test_business_exception_data_in_response(client_or_handler):
    # 触发任意会抛 BusinessException(data={"id": 1, "status": "pending"}, code=40948, status_code=409) 的路由/handler
    # assert body["code"] == 40948 and body["data"]["id"] == 1
```

或直接单测 handler：构造 Request + `BusinessException(..., data={...})`，断言 JSON。

- [ ] **Step 2: 跑测确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_business_exception_data.py -v --timeout=60`  
Expected: FAIL

- [ ] **Step 3: 最小实现**

为 `BusinessException` 增加 `self.data`；handler 传给 `fail`。

- [ ] **Step 4: 跑测通过**

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/core/exceptions.py backend/tests/geo_generate/test_business_exception_data.py
git commit -m "$(cat <<'EOF'
feat(core): allow BusinessException to carry response data

EOF
)"
```

---

### Task 2: 仓储「进行中最新任务」

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_repo_in_progress.py`、`backend/tests/geo_generate/test_optimization_analyses_repo.py`（或新建）

**Interfaces:**
- Produces:
  - `get_in_progress_run(db, *, project_id: int, tenant_id: int | None = None) -> SkeletonAnalysisRun | None`
  - `get_in_progress_analysis(db, *, project_id: int, tenant_id: int | None = None) -> OptimizationAnalysis | None`
- 过滤：`status.in_(("pending","running"))`、未删除、可选 `tenant_id`；排序 `created_at.desc(), id.desc()`；`limit 1`。

- [ ] **Step 1: 写失败测试**（两类各至少：无进行中→None；pending+succeeded→pending；两 pending→最新）

- [ ] **Step 2: 跑测 RED**

- [ ] **Step 3: 实现查询**

- [ ] **Step 4: 跑测 GREEN**

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 3: 优化分析 `trigger_manual_run` 冲突 + 中文日志

**Files:**
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`
- Modify: `backend/app/worker/actors/optimization_analysis.py`
- Test: `backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py`（新建或扩展既有）

**Interfaces:**
- Consumes: `get_in_progress_analysis`
- Modifies: `trigger_manual_run` — 建批前若进行中则  
  `raise BusinessException(message="优化分析任务执行中", code=40948, status_code=409, data={"id": int(...), "status": str(...)})`
- 仍绕过周幂等；broker 预检顺序：租户 → broker → 进行中检查 → 建批 → dispatch
- `run_analysis_pipeline` 与 actor：按 SPEC §6 补 `[优化分析]` 中文 INFO

- [ ] **Step 1: 写失败测试**

```python
def test_trigger_manual_run_rejects_when_pending(db, project, monkeypatch):
    # 先造 pending analysis
    with pytest.raises(BusinessException) as ei:
        trigger_manual_run(db, project_id=project.id, dispatch=lambda _id: None)
    assert ei.value.code == 40948
    assert ei.value.data["status"] == "pending"
```

另测：无进行中可新建且 dispatch 被调用；caplog 含「[优化分析]」。

- [ ] **Step 2: RED**

- [ ] **Step 3: 实现冲突校验与日志**

- [ ] **Step 4: GREEN**（含既有优化分析相关回归子集）

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py backend/tests/geo_generate/test_optimization_issues_ensure.py -v --timeout=60`

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 4: 骨架 `trigger_manual_skeleton_run` + API

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Create: `backend/app/geo_generate/api/skeleton_analysis.py`
- Modify: `backend/app/geo_generate/api/__init__.py`
- Modify/Create: schema
- Modify: `backend/app/worker/actors/skeleton_analysis.py`（日志校对）
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py`

**Interfaces:**
- Produces: `trigger_manual_skeleton_run(db, *, project_id, dispatch=None, settings=None) -> SkeletonAnalysisRun`
- API: `POST /projects/{project_id}/skeleton-analysis-runs` → `success(SkeletonAnalysisRunResponse(...))`
- 投递失败：`fail_pending_run` + 抛 `50343`（`生成分发器不可用`）；不得返回 `code=0` 的 pending。

- [ ] **Step 1: 写 API/服务失败测试**（新建、冲突 40948、broker 50343、跨租户 40400、dispatch 参数注入）

- [ ] **Step 2: RED**

- [ ] **Step 3: 实现 service + router + 注册 + schema**

- [ ] **Step 4: GREEN**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py -v --timeout=60`

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 5: 优化分析 API 冲突契约测试 + 日志回归

**Files:**
- Test: 扩展既有 optimization analysis API 测试（若有）或新建 `test_optimization_analysis_api.py`
- Modify: pipeline 日志若 Task 3 未覆盖完则补齐

- [ ] **Step 1: API 级测试 pending 冲突返回 HTTP 409 / code 40948 / data**

- [ ] **Step 2: RED → 实现缺口 → GREEN**

- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 6: 文档收口

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首追加本主题）
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`
- Modify: `docs/geo-generate/API接口文档.md`（附录 A 增 `40948`；路由表）
- Modify: `docs/geo-generate/apifox/geo-generate.openapi.json`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-骨架分析定时调度与Worker合并/SPEC.md`（手动触发指向本主题）
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台优化分析执行/SPEC.md` §8.1 冲突
- 本目录 SPEC 状态改为「已确认」或「已实施」（按实际）

- [ ] **Step 1: 按实施事实更新文档，禁止写未实现行为**

- [ ] **Step 2: 局部目录检查**（主题目录 SPEC/PLAN 齐全；内部链接有效）

- [ ] **Step 3: `git diff --check`**

- [ ] **Step 4: 回归命令**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py \
  backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py
```

- [ ] **Step 5: Commit**（仅用户要求时）

---

## 联调示例（实施完成后写入 API 文档）

```bash
# 优化分析
curl -X POST "$BASE/api/geo-generate/projects/$PROJECT_ID/optimization-analysis-runs" \
  -H "Authorization: Bearer $TOKEN"

# 骨架分析
curl -X POST "$BASE/api/geo-generate/projects/$PROJECT_ID/skeleton-analysis-runs" \
  -H "Authorization: Bearer $TOKEN"
```

观察 `worker-geo-generate` 控制台中带 `[优化分析]` / `[骨架分析]` 的中文阶段日志。
