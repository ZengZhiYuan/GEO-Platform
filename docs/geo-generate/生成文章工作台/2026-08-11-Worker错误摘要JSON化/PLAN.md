# Worker 错误摘要 JSON 化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `worker-geo-generate` 三类任务的失败摘要统一为 `error_summary` JSON（`message`/`detail`/`stage`/`exc_type`），API 仅投影 `message` 字符串。

**Architecture:** 新建单一 helper 作为写库与 API 投影的唯一入口；Alembic 将文章/骨架的 `error_message` 改名为 `error_summary` 并与优化分析列一并转为 JSON；三类 fail 路径改为传入 dict；Actor 日志与 JSON 字段对齐。不新建任务流水表。

**Tech Stack:** SQLAlchemy 2.0 `JSON_VALUE`、Alembic、FastAPI/Pydantic、pytest、Dramatiq Stub。

## Global Constraints

- 后端 Python 一律 `backend/.venv/bin/python`（macOS/Linux）或 `backend\.venv\Scripts\python.exe`（Windows）；单次 pytest `--timeout=60`。
- 遵循 [SPEC.md](./SPEC.md) 决策 D1–D10；敏感内容不得进入 `message`/`detail`/日志正文。
- API `error_summary` **永远是** `str | null`，禁止响应 object。
- 素材 / `geo_brand_kb_task` / 监测域表不改。
- 文档仅改 `docs/geo-generate/`；监测侧总文档不改。
- Commit 步骤仅在用户明确要求时执行。
- 可测行为变更走 Red-Green TDD。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/error_summary.py` | Create | 构造 / 投影 / 旧文本兼容 |
| `backend/alembic/versions/20260811_0041-geo_generate_0006_error_summary_json.py` | Create | 三表列迁移（合并 test 后顺延 0041，接 `geo_monitoring_0040`） |
| `backend/app/geo_generate/models.py` | Modify | 三模型字段 |
| `backend/app/geo_generate/repositories/articles.py` | Modify | `error_summary: dict` |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | Modify | fail 写 JSON |
| `backend/app/geo_generate/repositories/skeleton.py` | Modify | fail 写 JSON；参数改名 |
| `backend/app/geo_generate/services/article_generation.py` | Modify | 失败组装 JSON |
| `backend/app/geo_generate/services/articles.py` | Modify | 投递失败 JSON |
| `backend/app/geo_generate/services/optimization_analysis.py` | Modify | 诊断进 `message`；detail/exc |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | Modify | 受控码 + detail/stage |
| `backend/app/worker/actors/article_generation.py` | Modify | 结构化日志 |
| `backend/app/worker/actors/optimization_analysis.py` | Modify | 结构化日志 |
| `backend/app/worker/actors/skeleton_analysis.py` | Modify | 结构化日志 |
| `backend/tests/geo_generate/test_error_summary.py` | Create | helper 单测 |
| `backend/tests/geo_generate/test_article_generation_*.py` 等 | Modify | 断言 JSON / API 字符串 |
| `docs/geo-generate/**` | Modify | FEATURE_CHANGES、API 文档、交叉 SPEC、OpenAPI（若有暴露） |

---

### Task 1: `error_summary` helper + 单测

**Files:**
- Create: `backend/app/geo_generate/services/error_summary.py`
- Test: `backend/tests/geo_generate/test_error_summary.py`

**Interfaces:**
- Produces:
  - `ERROR_SUMMARY_MESSAGE_MAX = 500`
  - `ERROR_SUMMARY_DETAIL_MAX = 1000`
  - `ErrorSummaryStage` 字面量集合（与 SPEC §5.2 一致）
  - `build_error_summary(*, message: str, detail: str | None = None, stage: str | None = None, exc: BaseException | None = None) -> dict[str, Any]`
  - `project_error_summary_message(value: Any) -> str | None`
  - `legacy_text_to_error_summary(text: str | None) -> dict[str, Any] | None`

**行为细则：**
- `build_error_summary`：对 `message`/`detail` 调 `redact_sensitive_text` 后截断；`exc_type=type(exc).__name__`（无 exc 则入参/`null`）；始终返回四键。
- 若传入 `exc` 且 `detail is None`：默认 `detail = f"{exc_type}: {redact(str(exc))[:...]}"`（仍截断）。
- `project_error_summary_message`：`None`→`None`；`str`（兼容未迁完）→当 message；`dict`→`dict["message"]`；其它→`None` 或安全降级（单测钉死）。
- `message` 去空白后为空则视为实现错误：允许 raise `ValueError`（仅内部）。

- [ ] **Step 1: 写失败测试**（截断、脱敏、四键、投影、legacy）

```python
def test_build_error_summary_includes_four_keys_and_exc_type():
    data = build_error_summary(
        message="文章生成失败",
        stage="llm",
        exc=RuntimeError("boom"),
    )
    assert set(data) == {"message", "detail", "stage", "exc_type"}
    assert data["message"] == "文章生成失败"
    assert data["exc_type"] == "RuntimeError"
    assert "RuntimeError" in (data["detail"] or "")


def test_project_only_returns_message():
    assert project_error_summary_message(
        {"message": "x", "detail": "SECRET", "stage": "llm", "exc_type": "E"}
    ) == "x"


def test_redacts_secret_in_detail():
    # 使用项目 redact 可识别的样例（参照既有 redact 测试）
    ...
```

- [ ] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/test_error_summary.py -v --timeout=60
```

Expected: FAIL（模块不存在）

- [ ] **Step 3: 最小实现 helper**

- [ ] **Step 4: 跑测通过**

Expected: PASS

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/services/error_summary.py backend/tests/geo_generate/test_error_summary.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add error_summary JSON helper

EOF
)"
```

---

### Task 2: Alembic migration

**Files:**
- Create: `backend/alembic/versions/20260811_0041-geo_generate_0006_error_summary_json.py`（revision id / down_revision 以 `alembic heads` 为准）
- Modify: 无业务代码（本任务只 migration）

**Interfaces:**
- Produces: 可 `upgrade head` 的迁移；三表最终列为可空 JSON/JSONB，名均为 `error_summary`

**升级步骤（PostgreSQL 逻辑）：**

1. `geo_generate_article`：`error_message` → 临时或直接 rename 为 `error_summary`，再 `USING` 转为 jsonb 对象（legacy 规则）。
2. `geo_skeleton_analysis_run`：同上。
3. `geo_optimization_analysis`：`error_summary` TEXT → JSONB（`USING` legacy 规则）。

**SQLite（测试库）：** 按仓库既有 JSON 迁移写法（`JSON_VALUE` / batch alter）；保证 pytest 建表或 upgrade 后 ORM 可用。

**Downgrade：** 将 JSON `message` 取回 TEXT，列名文章/骨架还原为 `error_message`；`detail` 丢弃（文档声明可接受）。

- [ ] **Step 1: 生成/手写 migration，写 SQL 层自检或 alembic `--sql` 人工审阅**

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql | head -n 200
```

- [ ] **Step 2: 本地空库或测试库 upgrade 冒烟**（无生产数据操作除非用户授权）

- [ ] **Step 3: Commit**（仅用户要求时）

```bash
git add backend/alembic/versions/20260811_0041-geo_generate_0006_error_summary_json.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): migrate worker error_summary to JSON

EOF
)"
```

---

### Task 3: ORM 模型对齐

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Test: 可依赖 Task 4+ 仓储测；或轻量 `test_error_summary_models.py` 断言列类型存在

**Interfaces:**
- `GenerateArticle.error_summary: Mapped[dict | None]`（删 `error_message`）
- `OptimizationAnalysis.error_summary: Mapped[dict | None]`
- `SkeletonAnalysisRun.error_summary: Mapped[dict | None]`（删 `error_message`）
- 均使用 `JSON_VALUE`，nullable

- [ ] **Step 1: 改模型**
- [ ] **Step 2: 导入/metadata 冒烟**（pytest 收集不报 AttributeError）
- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 4: 文章仓储与流水线

**Files:**
- Modify: `backend/app/geo_generate/repositories/articles.py`
- Modify: `backend/app/geo_generate/services/article_generation.py`
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/worker/actors/article_generation.py`
- Test: `backend/tests/geo_generate/test_article_generation_repository.py`、`test_article_generation_pipeline.py`、`test_article_generation_actor.py`、`test_article_closure_api.py`

**Interfaces:**
- `fail_pending_article(..., error_summary: dict, ...)`
- `fail_generating_article(..., error_summary: dict, ...)`
- 成功完成：`error_summary=None`
- `_sanitize_article_generation_error` 保留映射 `message`；失败时 `build_error_summary(message=..., stage=..., exc=exc)`
- 投递失败：`message="文章生成任务投递失败"`, `stage="dispatch"`
- Actor：`[geo-generate] queue=article_generation biz_id=... status=...`；失败带 `exc_type`；流水线已吞掉的业务失败不误报「完成」——若当前存在「业务 failed 仍打完成」需在本任务一并修正（与 FEATURE 2026-08-11 LLM failure_context 修复对齐）

- [ ] **Step 1: 改测试断言为 dict / 投影字符串**
- [ ] **Step 2: 跑测 RED**
- [ ] **Step 3: 实现仓储+服务+Actor**
- [ ] **Step 4: 跑测 GREEN**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/geo_generate/test_article_closure_api.py
```

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 5: 优化分析写路径

**Files:**
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`
- Modify: `backend/app/geo_generate/repositories/optimization_analyses.py`（若 fail 在 repo）
- Modify: `backend/app/worker/actors/optimization_analysis.py`
- Test: 覆盖失败诊断摘要的既有测试（如 `test_optimization_reason_*` / analysis pipeline 失败用例）

**Interfaces:**
- `fail_analysis` / `fail_pending_analysis` 接受 `error_summary: dict` 或在 service 内 `build_error_summary` 后写入
- 诊断模板字符串 → `message`；若长度 >500：`message` 截断 500，完整脱敏诊断放入 `detail`（再截断 1000）
- `stage`：理由循环内失败 → `pipeline` 或 `llm`（理由 LLM 失败用 `llm`；前置无 Run 等用 `pipeline`）
- Actor 结构化日志；去掉默认 `logger.exception` 敏感堆栈（改 `exc_type`）

**截断策略（钉死）：**
1. `full = redact(诊断全文)`
2. `message = full[:500]`
3. `detail = (exc_detail or full)[:1000]` — 若 `message` 已截断，`detail` 至少包含完整 `full` 的前 1000 字以便排障

- [ ] **Step 1: 更新失败诊断相关测试**
- [ ] **Step 2: RED → 实现 → GREEN**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

（实际文件名以仓库为准，覆盖「失败写 error_summary」的用例集。）

- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 6: 骨架分析写路径

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Modify: `backend/app/worker/actors/skeleton_analysis.py`
- Test: `backend/tests/geo_generate/skeleton/` 下 dispatch_failed / 终态失败相关用例

**Interfaces:**
- `fail_pending_run(..., error_summary: dict, ...)`
- 终态 `finish_*` 使用 `error_summary` dict 或 `None`
- `dispatch_failed` → `message="dispatch_failed", stage="dispatch"`
- 受控业务码保持在 `message`；异常路径填 `exc_type`/`detail`
- Actor 结构化日志

- [ ] **Step 1: 更新测试**
- [ ] **Step 2: RED → 实现 → GREEN**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate/skeleton
```

- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 7: API 投影护栏

**Files:**
- Modify: 任何把三表错误摘要填进 Pydantic 的 schema/service（检索 `error_message`/`error_summary` 赋值）
- Test: 若有 HTTP 断言；否则 service 级断言 `project_error_summary_message`

**规则：** 响应字段类型 `str | None`；OpenAPI 同步。

- [ ] **Step 1: rg 排查残留**

```bash
rg -n "error_message|error_summary" backend/app/geo_generate backend/tests/geo_generate --glob '*.py'
```

- [ ] **Step 2: 补投影与测试**
- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 8: 文档收尾

**Files:**
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首新增 2026-08-11 条目）
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`（`error_message=dispatch_failed` 等表述）
- Modify: 交叉 SPEC：`2026-08-10-文章生成异步执行/SPEC.md` §10.3；`2026-08-10-优化分析失败诊断摘要/SPEC.md` D2；`2026-08-10-骨架分析定时调度与Worker合并/SPEC.md`；`2026-08-11-骨架与优化分析人工触发/SPEC.md`
- Modify: `docs/geo-generate/apifox/geo-generate.openapi.json`（若有相关字段）
- Modify: 本主题 `SPEC.md` 状态 → 已实施

**局部目录检查：**
- 主题目录名 `YYYY-MM-DD-中文功能名`
- `SPEC.md` / `PLAN.md` 齐全
- `FEATURE_CHANGES.md` 已同步
- 内部相对链接可解析

- [ ] **Step 1: 改文档**
- [ ] **Step 2: `git diff --check`**
- [ ] **Step 3: Commit**（仅用户要求时）

---

### Task 9: 总验证

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_error_summary.py \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/skeleton
# 外加优化分析失败相关用例文件（实现时补全精确路径）
```

Expected: 全部 PASS；`git status` 无无关文件。

---

## 风险与回滚

| 风险 | 缓解 |
| --- | --- |
| 外部 SQL/报表依赖 `error_message` 列名 | 发布说明列改名；downgrade 可回到 TEXT |
| 优化诊断 >500 被截断 | `detail` 保留更长脱敏诊断；单测覆盖 |
| 旧代码读 str | `project_error_summary_message` 兼容 str/dict |
| Actor 日志变少 | 结构化字段保证可检索 `exc_type` |

生产升级：先备份 DB → migration → 滚动 `worker-geo-generate` 与 API（同版本发布，避免新代码读旧 TEXT 列或旧代码读 JSON）。
