# 待优化问题列表冷启动 ensure Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `GET optimization-issues` 上对「零分析记录」项目异步 ensure 一次优化分析，并返回 `analysis_run_status` 供前端轮询。

**Architecture:** 扩展 `get_workbench_issues`：有成功批次则照旧返回 issues 且 status=`succeeded`；否则读取最新任意状态批次做投影；仅当完全无记录时调用 `trigger_manual_run`（GET 路径将 broker 不可用降级为 `none`）。Schema/API 追加字段，不改路径与人工 POST。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、既有 Dramatiq `analyze_optimization_analysis`、pytest + Fake dispatch。

## Global Constraints

- 复用 `trigger_manual_run`，禁止平行建批/投递实现。
- GET 不跑流水线、不调真实 LLM；测试用 Fake `dispatch`。
- 后端 Python 一律 `backend/.venv/bin/python`；单次 pytest 超时 ≤60s。
- 不改 `frontend/`、不改监测侧总文档、无 Alembic。
- 文档落点：`docs/geo-generate/`；行为变更写入 `FEATURE_CHANGES.md`。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | Modify | `get_latest_analysis`（任意状态） |
| `backend/app/geo_generate/services/articles.py` | Modify | ensure + 返回 status |
| `backend/app/geo_generate/services/optimization_analysis.py` | Modify（可选薄封装） | GET 专用 ensure，吞 broker 503 |
| `backend/app/geo_generate/schemas/articles.py` | Modify | `analysis_run_status` |
| `backend/app/geo_generate/api/optimization_issues.py` | Modify | 组装响应 |
| `backend/tests/geo_generate/test_article_api.py`（或新 `test_optimization_issues_ensure.py`） | Create/Modify | API/服务行为 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 变更记录 |
| 查询与编辑 / 优化分析执行 SPEC 与 API 文档 / openapi | Modify | 交叉修订 |

---

### Task 1: 仓储「最新任意状态批次」

**Files:**
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`
- Test: `backend/tests/geo_generate/test_optimization_analyses_repo.py`（若无则新建，或并入既有 optimization 仓储测试）

**Interfaces:**
- Produces: `get_latest_analysis(db, *, project_id: int, tenant_id: int | None = None) -> OptimizationAnalysis | None`
- 排序：`created_at.desc()`, `id.desc()`；过滤 `is_deleted=false` 与可选 `tenant_id`；**不**按 status 过滤。

- [ ] **Step 1: 写失败测试**

```python
def test_get_latest_analysis_returns_newest_any_status(db, project):
    older = create_analysis(db, project_id=project.id, status="failed")
    newer = create_analysis(db, project_id=project.id, status="pending")
    db.commit()
    got = optimization_analyses.get_latest_analysis(db, project_id=project.id)
    assert got is not None and got.id == newer.id
```

- [ ] **Step 2: 跑测确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_optimization_analyses_repo.py::test_get_latest_analysis_returns_newest_any_status -v --timeout=60`

Expected: FAIL（符号不存在或行为不符）

- [ ] **Step 3: 最小实现**

在 `optimization_analyses.py` 增加 `get_latest_analysis`，查询模式对齐 `get_latest_succeeded`，去掉 `status==succeeded`，排序改 `created_at.desc(), id.desc()`。

- [ ] **Step 4: 跑测通过**

Run: 同上命令  
Expected: PASS

- [ ] **Step 5: Commit**（仅当用户明确要求提交时执行）

```bash
git add backend/app/geo_generate/repositories/optimization_analyses.py backend/tests/geo_generate/test_optimization_analyses_repo.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add get_latest_analysis for workbench ensure

EOF
)"
```

---

### Task 2: Service 冷启动 ensure + status 投影（TDD）

**Files:**
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`（建议新增 `ensure_initial_optimization_analysis`）
- Test: `backend/tests/geo_generate/test_optimization_issues_ensure.py`

**Interfaces:**
- Produces:
  - `ensure_initial_optimization_analysis(db, *, project_id, dispatch=None) -> str`  
    返回将写入响应的 `analysis_run_status`；仅在零记录时调用 `trigger_manual_run`；捕获/映射 broker 不可用 → 返回 `"none"` 且不建批。
  - `get_workbench_issues(...) -> tuple[OptimizationAnalysis | None, list[OptimizationIssue], str]`  
    第三项为 `analysis_run_status`。
- Consumes: `get_latest_succeeded`、`get_latest_analysis`、`trigger_manual_run`

行为表（断言用）：

| 前置 | dispatch 调用次数 | status | analysis/issues |
| --- | --- | --- | --- |
| 无记录 | 1 | `pending` | null / [] |
| 无记录，第二次 | 0（已有 pending） | `pending` | null / [] |
| 仅 failed | 0 | `failed` | null / [] |
| pending/running | 0 | 对应状态 | null / [] |
| succeeded（issues 可空） | 0 | `succeeded` | 非 null / 列表 |
| 无记录 + broker 不可用 | 0 | `none` | null / [] |

- [ ] **Step 1: 写失败测试（核心分支）**

```python
def test_workbench_issues_ensures_once_when_no_analysis(db, project, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(
        "app.geo_generate.services.optimization_analysis.analyze_optimization_analysis",
        type("A", (), {"send": staticmethod(lambda aid: sent.append(aid))}),
        raising=False,
    )
    # 更稳妥：向 get_workbench_issues / ensure 注入 Fake dispatch
    analysis, issues, status = article_service.get_workbench_issues(
        db, project_id=project.id, dispatch=sent.append  # 若签名支持
    )
    assert analysis is None and issues == [] and status == "pending"
    assert len(sent) == 1
    # 第二次
    analysis2, issues2, status2 = article_service.get_workbench_issues(
        db, project_id=project.id, dispatch=sent.append
    )
    assert status2 == "pending" and len(sent) == 1
```

补齐上表其余用例（failed / succeeded 空 issues / broker 降级）。实现时优先给 `get_workbench_issues` 增加可选 `dispatch` 便于单测，生产默认走 `trigger_manual_run` 内置 send。

- [ ] **Step 2: 跑测确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_optimization_issues_ensure.py -v --timeout=60`

Expected: FAIL

- [ ] **Step 3: 最小实现**

1. `ensure_initial_optimization_analysis`：按 SPEC §4 分支；零记录时 `trigger_manual_run`；broker/`BusinessException(code=50343)` → `"none"`。
2. `get_workbench_issues`：成功批次短路返回 `succeeded`；否则调 ensure/投影；**保持调用方兼容**——若有其它测试仍解包二元组，一并改为三元组或增加新函数 `get_workbench_issues_with_status` 并让 API 用新函数（二选一，推荐直接改三元组并修编译点）。

- [ ] **Step 4: 跑测通过**

Run: 同上 +  
`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_optimization_analysis_pipeline.py -v --timeout=60`  
Expected: PASS（含解包点修复）

- [ ] **Step 5: Commit**（仅当用户要求）

---

### Task 3: Schema + API 契约（TDD）

**Files:**
- Modify: `backend/app/geo_generate/schemas/articles.py`
- Modify: `backend/app/geo_generate/api/optimization_issues.py`
- Modify: `backend/tests/geo_generate/test_article_api.py`（及 `test_api_contract.py` 若断言 response 模型）

**Interfaces:**
- `OptimizationIssuesResponse.analysis_run_status: str`（必填；可用 `Literal` 或校验枚举集合 `none|pending|running|succeeded|failed`）

- [ ] **Step 1: 写失败 API 测试**

```python
def test_list_optimization_issues_cold_start_returns_pending(client, project, monkeypatch):
    monkeypatch_dispatch(monkeypatch)
    r = client.get(f"/api/geo-generate/projects/{project.id}/optimization-issues")
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["analysis"] is None
    assert body["issues"] == []
    assert body["total"] == 0
    assert body["analysis_run_status"] == "pending"
```

- [ ] **Step 2: 跑测确认失败**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_api.py -k cold_start -v --timeout=60`

Expected: FAIL（缺字段）

- [ ] **Step 3: 组装响应**

`list_optimization_issues` 解包三元组，填入 `analysis_run_status`。

- [ ] **Step 4: 跑相关测试**

Run:  
`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_api_contract.py backend/tests/geo_generate/test_optimization_issues_ensure.py -v --timeout=60`  
Expected: PASS

- [ ] **Step 5: Commit**（仅当用户要求）

---

### Task 4: 文档与收尾

- [ ] **Step 1: 更新 `FEATURE_CHANGES.md`**

顶部新增条目：摘要（GET 冷启动 ensure + `analysis_run_status`）、影响范围（工作台待优化列表）、验证命令（本 PLAN 测试路径）。

- [ ] **Step 2: 交叉修订**

- `2026-08-08-生成文章工作台查询与编辑API/SPEC.md`、`API接口文档.md`、`article-workbench.openapi.json`
- `2026-08-08-生成文章工作台优化分析执行/SPEC.md` §8.4（failed 经 status 暴露）
- 可选：`docs/geo-generate/apifox/geo-generate.openapi.json` 若该路径已收录本接口

- [ ] **Step 3: 局部目录检查**

主题目录命名、`SPEC.md`/`PLAN.md` 齐全、内部相对链接有效、无敏感信息。

- [ ] **Step 4: 全量相关回归**

Run:  
`backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_optimization_issues_ensure.py backend/tests/geo_generate/test_optimization_analysis_pipeline.py backend/tests/geo_generate/test_api_contract.py -v --timeout=60`  
Expected: PASS

- [ ] **Step 5: `git diff --check`**

---

## Spec coverage checklist

| SPEC 要求 | Task |
| --- | --- |
| D1 GET 挂载 | Task 2–3 |
| D2 仅零记录 ensure | Task 2 |
| D3 异步空列表 | Task 2–3 |
| D4 `analysis_run_status` | Task 3 |
| D5 failed 不自动重试 | Task 2 |
| D6 进行中不新建 | Task 2 |
| D7 成功批次语义 | Task 2 |
| D8 复用 `trigger_manual_run` | Task 2 |
| D9 broker → `none` | Task 2 |
| 文档回改 | Task 4 |

## 执行方式

文档已落盘。需要实施时二选一：

1. **Subagent-Driven（推荐）** — 每 Task 新开 subagent，任务间评审  
2. **Inline Execution** — 本会话按 Task 连续做并设检查点  

回复选项编号即可开始实现（实现前仍须你明确批准改代码）。
