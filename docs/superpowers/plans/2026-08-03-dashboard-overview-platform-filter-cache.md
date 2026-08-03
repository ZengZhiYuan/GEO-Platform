# Dashboard Overview 平台过滤请求接入 analytics 缓存 — 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 大盘页固定 8 平台请求（== anchor run 全量采集集）归一化为无过滤请求，复用现有 canonical analytics 缓存与预热 payload。

**Architecture:** 在 `build_dashboard_overview` 构建缓存 params 前做归一化判定：请求平台集与 anchor run 实际平台集（排序后）相等时把 `platform_codes` 置 None。缓存 key、预热 Actor、`is_canonical_endpoint_params` gate 全部不动；非全量组合（超集/子集）保持过滤并绕过缓存。

**Tech Stack:** Python 3 / FastAPI / SQLAlchemy / pytest / Redis（仅测试用 Fake）。

## Global Constraints

- 工作树：`d:\workspace\GEO-Platform\.worktrees\dev-fix\zzy-update_top10_calculate_logic`，分支 `dev-fix/zzy-update_top10_calculate_logic`，只改目标文件，不做无关重构。
- 所有后端命令必须用 `backend\.venv\Scripts\python.exe`，禁止系统 Python / Conda。
- 测试默认 SQLite + Stub broker + Fake Redis；不连接真实 Redis / 平台。
- 归一化判定必须基于 **anchor run 的实际平台集**（`scope.anchor_run_id`），不硬编码平台列表；判定条件为 `sorted(platform_codes) == sorted(run.platform_codes or [])`。
- 两份总文档（`API接口文档.md`、`原型功能_API映射整合精简版.md`）不修改；契约变化写 `docs/change-notes/`。
- 完成前运行匹配测试并核对 `git diff --check` 与最终 diff。

**对 spec 的一处偏差（已在设计确认后核实）：** spec 原计划修改 `test_analytics_cache.py:710` 的 gate 回归测试。核实后 `is_canonical_endpoint_params` gate 本身**不改动**，该测试断言仍成立，保持不变；归一化是新行为，测试落在 service 层（`test_dashboard_api.py`）。

---

### Task 1: 归一化单元测试（Red）

**Files:**
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`（追加测试）
- Test: 同一文件

**Interfaces:**
- Consumes: `_seed_run`（`tests.geo_monitoring.agents.test_graph`，已在 test_dashboard_api.py 导入）；`MonitorRun` 字段 `platform_codes` / `analysis_status` / `completed_at` / `finished_at`；`app.geo_monitoring.services.analytics_cache.standard_window_bounds`；`app.geo_monitoring.services.dashboard.build_dashboard_overview(db, project_id, *, run_id, platform_codes, start_at, end_at, prompt_ids)`
- Produces: monkeypatch 捕获 `cache_aside_get_or_build` 的 `params` 并断言的测试——证明全量平台请求的 params 不含 `platform_codes`，子集/超集请求仍含

测试要点（已核实的实现细节）：
- `build_dashboard_overview` 函数体内 `from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build` 在调用时解析模块属性 → `monkeypatch.setattr("app.geo_monitoring.services.analytics_cache.cache_aside_get_or_build", fake)` 生效。
- daily_latest 候选 Run 需 `analysis_status in ('completed','partial_success')` 且 `completed_at` 落在窗口内；`_seed_run` 默认 `analysis_status="pending"`、`completed_at=None`，测试需手动改：`completed_at = datetime(2026, 7, 20, 12, 0, 0)`（now = 2026-07-25 Asia/Shanghai，7 天窗口 07-19 ~ 07-25）。
- 传入 params 的 `platform_codes` 是 `sorted()` 后的列表。

- [ ] **Step 1: 追加三个测试用例到 `backend/tests/geo_monitoring/test_dashboard_api.py` 末尾**

在文件顶部补 `from zoneinfo import ZoneInfo` 导入（当前已有 `from datetime import datetime, timezone`，追加一行）。

```python
# ---------------------------------------------------------------------------
# 平台过滤缓存归一化：全量平台请求 == anchor run 实际采集集 → 复用无过滤 canonical 缓存
# ---------------------------------------------------------------------------


def _capture_cache_aside_params(session_factory, monkeypatch, *, platforms, requested):
    """seed 一个 completed run 后调用 build_dashboard_overview，捕获 cache-aside params。"""
    from app.geo_monitoring.services import dashboard as dashboard_module
    from app.geo_monitoring.services.analytics_cache import standard_window_bounds

    with session_factory() as db:
        seeded = _seed_run(db, platforms=platforms)
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == seeded["run_id"])
        ).scalar_one()
        run.analysis_status = "completed"
        run.completed_at = datetime(2026, 7, 20, 12, 0, 0)
        run.finished_at = run.completed_at
        db.commit()

    captured: dict[str, Any] = {}

    def fake_cache_aside(db, *, project, scope, endpoint, params, builder, **kwargs):
        captured["params"] = params
        return builder()

    monkeypatch.setattr(
        "app.geo_monitoring.services.analytics_cache.cache_aside_get_or_build",
        fake_cache_aside,
    )
    now = datetime(2026, 7, 25, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
    with session_factory() as db:
        dashboard_module.build_dashboard_overview(
            db,
            seeded["project_id"],
            platform_codes=requested,
            start_at=start,
            end_at=end,
        )
    return captured


def test_dashboard_overview_full_platform_set_normalizes_to_unfiltered_cache_params(
    session_factory, monkeypatch
):
    """请求平台集 == anchor run 全量采集集（乱序传入）→ params 归一化为 canonical。"""
    captured = _capture_cache_aside_params(
        session_factory,
        monkeypatch,
        platforms=("qwen", "deepseek"),
        requested=["deepseek", "qwen"],
    )
    assert captured["params"] == {"shape": "overview_preview_v2"}


@pytest.mark.parametrize(
    "requested",
    [
        ["qwen"],  # 子集
        ["qwen", "deepseek", "baiduai"],  # 超集
    ],
)
def test_dashboard_overview_non_full_platform_set_keeps_filtered_cache_params(
    session_factory, monkeypatch, requested
):
    """子集/超集请求不得归一化：params 保留 platform_codes（保持绕过缓存）。"""
    captured = _capture_cache_aside_params(
        session_factory,
        monkeypatch,
        platforms=("qwen", "deepseek"),
        requested=requested,
    )
    assert captured["params"]["platform_codes"] == sorted(requested)
    assert captured["params"] != {"shape": "overview_preview_v2"}
```

- [ ] **Step 2: 运行测试，确认 Red**

Run（在仓库根目录执行）：
```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_dashboard_api.py -k "normalizes_to_unfiltered or non_full_platform_set" -q
```
Expected: 3 failed（2 个 parametrize 变体 + 1 个全量归一化）——当前实现 params 含 `platform_codes`，断言不成立。

---

### Task 2: 实现归一化（Green）

**Files:**
- Modify: `backend/app/geo_monitoring/services/dashboard.py` — `build_dashboard_overview`，约 2446-2456 行（`platform_codes = _normalize_platform_codes(...)` 与 `params: dict = ...` 之间）
- Test: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: `scope.anchor_run_id`（`AnalysisScope` 属性，daily_latest 下有候选 run 时恒有值）；`get_run`（模块顶部已导入，dashboard.py:53）
- Produces: 归一化后的 `build_dashboard_overview` 行为——全量平台请求 params 变为 `{"shape": "overview_preview_v2"}`，builder lambda 闭包捕获的 `platform_codes` 为 None（构建无过滤 payload，与缓存 key 一致）

- [ ] **Step 1: 在 `build_dashboard_overview` 的 params 构建前插入归一化判定**

```python
    # 请求平台 == anchor run 实际全量采集平台时，过滤与无过滤语义等价：
    # 归一化为无过滤 canonical 缓存并复用预热 payload；超集/子集保持过滤、绕过缓存。
    if (
        platform_codes
        and scope.anchor_run_id is not None
        and sorted(platform_codes)
        == sorted(get_run(db, scope.anchor_run_id).platform_codes or [])
    ):
        platform_codes = None
```

插入位置：`scope = resolve_metric_scope(...)` 之后、`params: dict[str, Any] = {"shape": "overview_preview_v2"}` 之前。归一化后下方 `if platform_codes or normalize_id_list(prompt_ids) is not None:` 的 params update 自然跳过 `platform_codes` 键；builder lambda 闭包捕获的 `platform_codes` 为归一化后的值。

- [ ] **Step 2: 运行 Task 1 测试，确认 Green**

```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_dashboard_api.py -k "normalizes_to_unfiltered or non_full_platform_set" -q
```
Expected: 3 passed。

- [ ] **Step 3: 追加 API 级等价性测试（安全前提：全量过滤 payload == 无过滤 payload）**

追加到 test_dashboard_api.py 末尾：

```python
def test_dashboard_overview_full_platform_filter_equals_unfiltered_payload(
    client, multi_platform_analyzed_run
):
    """全量平台过滤与无过滤 payload 一致——归一化共享缓存 key 的正确性前提。

    multi_platform_analyzed_run 的平台集为 (qwen, deepseek)，seed 顺序即排序序。"""
    project_id = multi_platform_analyzed_run["project_id"]
    base = f"/api/geo-monitoring/projects/{project_id}/dashboard/overview"
    unfiltered = client.get(base).json()["data"]
    full = client.get(
        base, params={"platform_codes": ["qwen", "deepseek"]}
    ).json()["data"]
    assert full == unfiltered
```

- [ ] **Step 4: 运行完整相关回归**

```bash
backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\worker\test_analytics_cache_actor.py -q
```
Expected: 全部 passed（含未改动的 gate 回归 `test_global_rank_prompt_filter_is_not_canonical_cache_params`）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/services/dashboard.py backend/tests/geo_monitoring/test_dashboard_api.py
git commit -m "feat: dashboard overview 全量平台请求归一化为无过滤 canonical 缓存
```
（提交信息以仓库现有中文风格补全标题与说明，末尾带 Co-Authored-By: Claude <noreply@anthropic.com>）

---

### Task 3: change-note 文档与收尾验证

**Files:**
- Create: `docs/change-notes/dashboard-overview-platform-filter-cache-normalization.md`

**Interfaces:**
- Consumes: Task 2 的已合入行为；spec：`docs/superpowers/specs/2026-08-03-dashboard-overview-platform-filter-cache-design.md`

- [ ] **Step 1: 创建 change-note**

内容要点（照 spec 与实现填写）：
- 分支与变更主题：大盘 overview 全量平台请求归一化接入 canonical 缓存。
- 契约变化：原"不缓存平台筛选"→"请求平台集（排序去重后）等于 anchor run 实际全量采集集时，归一化为无过滤 canonical 缓存（同一 key、同一预热 payload）；子集/超集仍绕过缓存直接查库"。
- 等价性依据：`_resolve_platform_codes` 对"传全量"与"不传"落到同一组平台，payload 一致。
- 边界：`anchor_run_id` 为 None（无候选 run）短路；single_run/latest_run 模式本就绕过（`canonical_window_days` 返回 None）；归一化只影响缓存参数与 builder 入参，不影响确定性指标。
- 测试：新增 3 个 service 层归一化用例 + 1 个 API 等价性用例；回归 `test_dashboard_api.py` / `test_analytics_cache.py` / `test_analytics_cache_actor.py`。
- 影响：无迁移、无配置、无预热 Actor 改动、两份总文档不在功能分支修改。
- 已知行为：run 少采平台时自动降级绕过缓存，只损失加速不损失正确性。

- [ ] **Step 2: 收尾验证**

```bash
git diff --check
git status --short
git log --oneline -3
```
Expected：`git diff --check` 无输出；status 只含 change-note 新文件（未提交）与已提交内容；核对最终 diff 无无关改动、敏感信息、乱码。

- [ ] **Step 3: Commit**

```bash
git add docs/change-notes/dashboard-overview-platform-filter-cache-normalization.md
git commit -m "docs: change-note——dashboard overview 全量平台请求接入 canonical 缓存
```
（同上，补全标题并带 Co-Authored-By: Claude <noreply@anthropic.com>）

---

## Self-Review

- **Spec coverage**：归一化实现 → Task 2；判定条件/边界 → Task 2 Step 1 + Task 3 change-note；测试（改 gate 测试 → 偏差说明，新增 3+1 用例）→ Task 1/2；文档 → Task 3。无遗漏。
- **Placeholder scan**：所有步骤含具体代码与命令，无 TBD/TODO。
- **Type consistency**：`build_dashboard_overview` 签名、`AnalysisScope.anchor_run_id`、`MonitorRun.platform_codes` / `analysis_status` / `completed_at`、`standard_window_bounds("Asia/Shanghai", 7, now=...)` 返回 `(start, end)`，与现有测试（test_analytics_cache.py:483-538）及模块源码逐一核对一致。
