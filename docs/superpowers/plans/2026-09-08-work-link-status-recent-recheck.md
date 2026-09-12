# 作品链接状态与近 30 天周期复查 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让新增/导入作品在首次 URL 检查完成前保持 `checking`，并使每日周期复查只投递维护边界前滚动 30 天内创建的到期作品。

**Architecture:** 继续复用 `create_works`、`execute_work_link_check` 和 `dispatch_periodic_link_rechecks` 三个现有单一入口，不建立平行流程。新增一个有界 Settings 参数定义周期复查窗口，候选 SELECT 与 token CAS 共享同一组资格条件；首次检查、恢复扫描、队列、租约和代理安全协议保持不变。

**Tech Stack:** Python 3、FastAPI、Pydantic Settings、SQLAlchemy 2.0、Dramatiq、pytest、SQLite 测试数据库、PostgreSQL 生产数据库。

**Spec:** `docs/geo-monitor/作品链接状态与近30天周期复查设计.md`

## Global Constraints

- 开始实施前完整阅读设计文档；实现不得扩大到 URL 规范化、引用统计、代理、防火墙或新队列。
- 所有后端 Python 和 pytest 命令必须使用 `backend\.venv\Scripts\python.exe`。
- 可观察行为变更采用 Red-Green TDD：先运行新增断言并确认因目标行为缺失而失败，再做最小实现。
- 测试只使用 fake fetch、mock HTTP 和 Stub broker，不访问公网或真实平台，不产生付费调用。
- 30 天口径固定为 `created_at >= maintenance_boundary - timedelta(days=window_days)`；精确边界纳入。
- `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS` 默认 30，允许 1～365；不得复用 `RECHECK_DAYS` 表达范围。
- 周期窗口只约束 `dispatch_periodic_link_rechecks`；首次直接投递和 `work_link_check_scan_callback` 不增加创建时间过滤。
- 超过窗口后保留最后链接状态和 `next_check_at`；不做数据库结构或存量数据迁移。
- 当前工作树已有用户确认的未跟踪设计文档，以及另一个任务对 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 和 `docs/change-notes/_integration-log.md` 的并发改动；必须保留。实施本计划时只在 API 文档 §21.2、原型 §14 局部合并链接状态口径，并只向 integration log 追加本主题记录，不覆盖或改写现有内容。
- 未经用户明确授权，不创建或切换分支，不提交、推送或创建 PR；每个任务以 diff checkpoint 代替 commit。
- 源码变更验收后执行 `codegraph status → codegraph sync → codegraph status`；文档-only 阶段不单独同步索引。

---

## File Map

### Runtime and behavior

- `backend/app/core/config.py`：声明周期复查窗口配置及 Pydantic 边界。
- `backend/app/geo_monitoring/services/work_citation_tracking.py`：手工新增和导入共用的初始 `link_status`。
- `backend/app/geo_monitoring/services/work_link_checker.py`：404/410 状态转换、周期候选资格和 token CAS。

### Automated tests

- `backend/tests/test_config.py`：配置默认值、覆盖值、边界和 `.env.example` 键契约。
- `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`：手工新增、导入及直接投递失败的初始状态。
- `backend/tests/geo_monitoring/test_work_link_checker.py`：404/410 两次确认和滚动 30 天候选边界。
- `backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py`：每日维护现有分支隔离回归，不新增业务实现。

### Configuration and documentation

- `.env.example`：新增 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=30` 及职责说明。
- `README.md`：更新作品链接检查配置、首次状态和周期复查范围。
- `docs/geo-monitor/作品引用追踪前端对接接口文档.md`：更新创建响应和页面状态展示。
- `docs/geo-monitor/AI应用监测平台操作手册.md`：更新状态解释、维护范围和排错信息。
- `docs/geo-monitor/采集任务生命周期说明.md`：记录首次检查与每日近 30 天复查的生命周期边界。
- `docs/geo-monitor/数据流转说明.md`：更新链接检查数据流摘要。
- `docs/API接口文档.md`：在 `test` 集成分支同步监测接口状态口径。
- `docs/原型功能_API映射整合精简版.md`：在 `test` 集成分支同步页面映射。
- `docs/change-notes/work-link-checking-recent-recheck.md`：新增本次监测侧契约增量。
- `docs/change-notes/_integration-log.md`：记录两份总文档的集成同步结果。
- `docs/geo-monitor/作品链接状态与近30天周期复查设计.md`：实现全部验收后将状态更新为“已实施”。

---

### Task 1: Add the configurable 30-day periodic recheck window

**Files:**

- Modify: `backend/app/core/config.py:318-325`
- Modify: `backend/tests/test_config.py:428-526`
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py:956-1027`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py:1657-1721`

**Interfaces:**

- Consumes: `dispatch_periodic_link_rechecks(*, session_factory, maintenance_date, maintenance_boundary, maintenance_timezone=None) -> int`.
- Produces: `Settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS: int`，默认 30、范围 1～365；周期派发只为窗口内作品生成消息。
- Preserves: `work_link_check_scan_callback` 的首次检查候选条件、`WORK_TRACKING_LINK_CHECK_RECHECK_DAYS` 的频率语义、消息参数与抖动算法。

- [ ] **Step 1: Add failing Settings tests**

在 `backend/tests/test_config.py` 的作品链接配置测试附近新增：

```python
def test_work_link_recheck_window_days_default_and_override(tmp_path):
    default_settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    custom_settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS="45",
    )

    assert default_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS == 30
    assert custom_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS == 45


@pytest.mark.parametrize("value", [0, 366])
def test_work_link_recheck_window_days_rejects_out_of_bounds(tmp_path, value):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=value,
        )
```

- [ ] **Step 2: Run the Settings tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_config.py::test_work_link_recheck_window_days_default_and_override `
  backend\tests\test_config.py::test_work_link_recheck_window_days_rejects_out_of_bounds
```

Expected: FAIL because `Settings` does not yet expose `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`; the out-of-range values are not yet rejected.

- [ ] **Step 3: Add the minimal Settings field**

在 `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS` 后声明独立窗口配置：

```python
WORK_TRACKING_LINK_CHECK_RECHECK_DAYS: int = Field(default=1, ge=1, le=30)
# 每日周期复查只覆盖维护边界前滚动 N 天内创建的作品；不限制首次检查。
WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS: int = Field(
    default=30, ge=1, le=365
)
```

- [ ] **Step 4: Run the Settings tests and verify GREEN**

Run the Step 2 command again.

Expected: 3 parametrized cases PASS.

- [ ] **Step 5: Extend the periodic dispatch test fixtures**

在 `_scan_dispatch_settings()` 增加：

```python
WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=30,
```

让 `_recheckable_work` 可以固定创建时间：

```python
def _recheckable_work(
    session_factory,
    project_id,
    next_check_at: datetime,
    *,
    source_url: str = "https://short.example/article",
    created_at: datetime | None = None,
) -> int:
    work_id = _create_tracked_work(session_factory, project_id, source_url=source_url)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        work.last_checked_at = now_utc() - timedelta(days=1)
        work.next_check_at = next_check_at
        if created_at is not None:
            work.created_at = created_at
        db.commit()
    return work_id
```

- [ ] **Step 6: Add the failing rolling-window boundary test**

在现有 `test_dispatch_periodic_link_rechecks_threads_timezone` 后新增：

```python
def test_periodic_rechecks_only_dispatch_recent_window_including_left_boundary(
    monkeypatch, session_factory, project_id
) -> None:
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    sent: list[int] = []

    def _fake_send_with_options(*, args, delay):
        sent.append(args[0])

    monkeypatch.setattr(check_tracked_work_link, "send_with_options", _fake_send_with_options)
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)
    boundary = utc(2026, 9, 8, 4, 0)
    due_at = boundary - timedelta(hours=1)
    inside_id = _recheckable_work(
        session_factory,
        project_id,
        due_at,
        source_url="https://short.example/inside",
        created_at=boundary - timedelta(days=30) + timedelta(seconds=1),
    )
    edge_id = _recheckable_work(
        session_factory,
        project_id,
        due_at,
        source_url="https://short.example/edge",
        created_at=boundary - timedelta(days=30),
    )
    expired_id = _recheckable_work(
        session_factory,
        project_id,
        due_at,
        source_url="https://short.example/expired",
        created_at=boundary - timedelta(days=30, seconds=1),
    )

    dispatched = work_link_checker.dispatch_periodic_link_rechecks(
        session_factory=session_factory,
        maintenance_date=date(2026, 9, 8),
        maintenance_boundary=boundary,
        maintenance_timezone="Asia/Shanghai",
    )

    assert dispatched == 2
    assert set(sent) == {inside_id, edge_id}
    with session_factory() as db:
        expired = db.get(TrackedWork, expired_id)
        assert expired.link_check_dispatch_token is None
        assert expired.link_status == "checking"
        assert from_store(expired.next_check_at) == due_at
```

同时增加首次恢复扫描的 characterization test，明确旧作品的首次检查不受周期窗口影响：

```python
def test_first_check_recovery_does_not_apply_periodic_age_window(
    monkeypatch, session_factory, project_id
) -> None:
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        work.created_at = utc(2020, 1, 1)
        db.commit()
    sent = []
    monkeypatch.setattr(
        check_tracked_work_link,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)

    dispatched = work_link_checker.work_link_check_scan_callback(
        session_factory=session_factory
    )

    assert dispatched == 1
    assert sent[0][0][0] == work_id
```

- [ ] **Step 7: Run the periodic test and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_periodic_rechecks_only_dispatch_recent_window_including_left_boundary
```

Expected: the rolling-window test FAILS with `dispatched == 3` because the current query still selects the expired work. Run the characterization test separately and confirm it already PASSES before implementation:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_first_check_recovery_does_not_apply_periodic_age_window
```

- [ ] **Step 8: Implement one shared eligibility predicate for SELECT and CAS**

在 `dispatch_periodic_link_rechecks` 中读取配置并计算固定窗口：

```python
window_start = maintenance_boundary - timedelta(
    days=runtime_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS
)
eligible_conditions = (
    TrackedWork.is_deleted.is_(False),
    TrackedWork.last_checked_at.is_not(None),
    TrackedWork.next_check_at.is_not(None),
    TrackedWork.next_check_at <= maintenance_boundary,
    TrackedWork.created_at >= window_start,
)
```

候选 SELECT 改为：

```python
select(TrackedWork.id)
.where(*eligible_conditions)
.order_by(TrackedWork.next_check_at.asc(), TrackedWork.id)
.limit(max_candidates)
```

预订 UPDATE 改为：

```python
update(TrackedWork)
.where(TrackedWork.id == work_id, *eligible_conditions)
.values(
    next_check_at=dispatch_until,
    link_check_dispatch_token=dispatch_token,
)
```

同时更新函数 docstring，明确窗口只适用于 `last_checked_at IS NOT NULL` 的周期复查，且 Actor 不按实际消费时刻再次判断窗口。

- [ ] **Step 9: Run focused periodic/config tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_config.py::test_work_link_recheck_window_days_default_and_override `
  backend\tests\test_config.py::test_work_link_recheck_window_days_rejects_out_of_bounds `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_dispatch_periodic_link_rechecks_threads_timezone `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_periodic_rechecks_only_dispatch_recent_window_including_left_boundary `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_first_check_recovery_does_not_apply_periodic_age_window `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_work_link_scan_callback_threads_maintenance_timezone
```

Expected: all selected tests PASS; existing first-check scan still dispatches an eligible never-checked work.

- [ ] **Step 10: Add and run a lost-CAS no-dispatch regression test**

用测试包装器让候选 SELECT 成功、预订 UPDATE 返回零行，验证丢失 CAS 的候选绝不发送消息：

```python
def test_periodic_recheck_does_not_send_when_reservation_cas_loses(
    monkeypatch, session_factory, project_id
) -> None:
    from app.geo_monitoring.services import work_link_checker
    from app.worker.actors.work_link_check import check_tracked_work_link

    boundary = utc(2026, 9, 8, 4, 0)
    _recheckable_work(
        session_factory,
        project_id,
        boundary - timedelta(hours=1),
        created_at=boundary - timedelta(days=1),
    )
    sent = []

    class _NoReservedRow:
        def scalar_one_or_none(self):
            return None

    class _CasLosingSession:
        def __init__(self):
            self._session = session_factory()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._session.close()

        def execute(self, statement, *args, **kwargs):
            if getattr(statement, "is_update", False):
                return _NoReservedRow()
            return self._session.execute(statement, *args, **kwargs)

        def commit(self):
            self._session.commit()

    monkeypatch.setattr(check_tracked_work_link, "send_with_options", lambda **kw: sent.append(kw))
    monkeypatch.setattr(work_link_checker, "get_settings", _scan_dispatch_settings)

    dispatched = work_link_checker.dispatch_periodic_link_rechecks(
        session_factory=_CasLosingSession,
        maintenance_date=date(2026, 9, 8),
        maintenance_boundary=boundary,
        maintenance_timezone="Asia/Shanghai",
    )

    assert dispatched == 0
    assert sent == []
```

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_periodic_recheck_does_not_send_when_reservation_cas_loses
```

Expected: PASS after the shared SELECT/CAS implementation; the test proves only successfully reserved IDs enter `reservations`.

- [ ] **Step 11: Review the Task 1 diff checkpoint**

Run:

```powershell
git diff --check
git diff -- backend/app/core/config.py backend/app/geo_monitoring/services/work_link_checker.py backend/tests/test_config.py backend/tests/geo_monitoring/test_work_link_checker.py
```

Confirm: no index/migration was added; `work_link_check_scan_callback` is unchanged; no commit is made without user authorization.

---

### Task 2: Make new works pending until checked and preserve first-404 tolerance

**Files:**

- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:307-345`
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py:645-679`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py:305-320,683-700`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py:755-815,1440-1466`

**Interfaces:**

- Consumes: `create_works(...) -> dict` and `execute_work_link_check(...) -> None`.
- Produces: newly persisted works and create/import response items start as `checking`; a 404/410 preserves the previous status while `consecutive_failures < 2`, then writes `invalid`.
- Preserves: reachable-status set `{2xx, 401, 403, 405, 429}`、`unsafe_url` immediate invalidation、three-strike transient failure behavior、post-commit enqueue and recovery semantics.

- [ ] **Step 1: Change existing create/import assertions to the desired pending state**

将导入测试重命名并修改断言：

```python
def test_import_creates_works_with_default_checking_link_status(
    client, project_id
) -> None:
    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://example.com/import-default-checking", "导入作品")],
    )
    assert response.status_code == 200, response.text
    item = response.json()["data"]["items"][0]
    assert item["link_status"] == "checking"
    assert item["link_status_label"] == "待检查"
```

在 `test_batch_add_list_duplicate_and_route_domain_contract` 中将列表断言改为：

```python
assert body["data"]["items"][0]["link_status"] == "checking"
assert body["data"]["items"][0]["link_status_label"] == "待检查"
```

- [ ] **Step 2: Add a failing enqueue-failure persistence test**

在创建 API 测试文件中新增，直接复用服务入口验证提交后的真实数据库状态：

```python
def test_create_keeps_checking_and_recovery_scan_repairs_enqueue_failure(
    db, session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = SimpleNamespace(
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_CITATION_PROJECTION_ENABLED=False,
        WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED=False,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
    )

    def _send_fails(_work_id):
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(work_citation_tracking, "get_settings", lambda: runtime_settings)
    monkeypatch.setattr(work_link_checker, "get_settings", lambda: runtime_settings)
    monkeypatch.setattr(check_tracked_work_link, "send", _send_fails)

    result = work_citation_tracking.create_works(
        db,
        project_id,
        [TrackedWorkCreateInput(title="待补派作品", url="https://example.com/pending")],
    )

    assert result["link_check_queued"] is False
    assert result["items"][0]["link_status"] == "checking"
    db.expire_all()
    stored = db.get(TrackedWork, result["items"][0]["work_id"])
    assert stored.link_status == "checking"
    assert stored.last_checked_at is None

    repaired_messages = []
    monkeypatch.setattr(
        check_tracked_work_link,
        "send",
        lambda *args, **kwargs: repaired_messages.append((args, kwargs)),
    )
    dispatched = work_link_checker.work_link_check_scan_callback(
        session_factory=session_factory
    )
    assert dispatched == 1
    assert repaired_messages[0][0][0] == stored.id
```

- [ ] **Step 3: Run create/import tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_creates_works_with_default_checking_link_status `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_batch_add_list_duplicate_and_route_domain_contract `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_create_keeps_checking_and_recovery_scan_repairs_enqueue_failure
```

Expected: FAIL because `create_works` still writes and serializes `normal`.

- [ ] **Step 4: Apply the minimal creation-state implementation**

在 `create_works` 唯一构造点修改状态和注释：

```python
# 手工新增与批量导入在首次链接检查完成前统一为待检查。
link_status="checking",
```

不要根据 `WORK_TRACKING_LINK_CHECK_ENABLED` 或 `link_check_queued` 把状态改回 `normal`；不要修改 `TrackedWork` 模型默认值或数据库约束。

- [ ] **Step 5: Run create/import tests and verify GREEN**

Run the Step 3 command again.

Expected: all selected tests PASS.

- [ ] **Step 6: Add the failing two-strike 404/410 state tests**

在链接检查测试文件中新增参数化测试：

```python
@pytest.mark.parametrize(
    ("initial_status", "status_code"),
    [("checking", 404), ("normal", 404), ("checking", 410), ("normal", 410)],
)
def test_not_found_keeps_status_once_then_marks_invalid(
    session_factory,
    project_id,
    monkeypatch,
    initial_status,
    status_code,
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        db.get(TrackedWork, work_id).link_status = initial_status
        db.commit()

    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=status_code,
            final_url="https://short.example/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(work_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work.link_status == initial_status
        assert work.consecutive_failures == 1
        work.next_check_at = now_store() - timedelta(seconds=1)
        db.commit()

    execute_work_link_check(work_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work.link_status == "invalid"
        assert work.consecutive_failures == 2
```

- [ ] **Step 7: Run the state test and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_not_found_keeps_status_once_then_marks_invalid
```

Expected: the `checking` cases FAIL after the first request because current code immediately assigns `invalid`; the `normal` cases document preserved behavior.

- [ ] **Step 8: Decouple first-404 tolerance from previous status**

将 404/410 分支收敛为通用失败阈值：

```python
if result.status_code in {404, 410}:
    work.consecutive_failures = previous_failures + 1
    work.link_status = (
        "invalid" if work.consecutive_failures >= 2 else previous_status
    )
```

不要修改 `result is None` 的 `unsafe_url`/三次瞬时失败分支，也不要改变 reachable 状态集合。

- [ ] **Step 9: Add explicit unchanged-branch state tests**

增加三次瞬时失败测试；每次写回后把 `next_check_at` 调整为过去，以模拟下一维护日到期：

```python
def test_third_transient_failure_changes_checking_to_unknown(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout")),
    )

    for attempt in range(3):
        execute_work_link_check(work_id)
        with session_factory() as db:
            work = db.get(TrackedWork, work_id)
            if attempt < 2:
                assert work.link_status == "checking"
                work.next_check_at = now_store() - timedelta(seconds=1)
                db.commit()

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work.link_status == "unknown"
        assert work.consecutive_failures == 3
```

增加 unsafe URL 的执行层状态测试：

```python
def test_unsafe_url_immediately_marks_checking_work_invalid(
    session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: (_ for _ in ()).throw(UnsafeWorkUrlError("unsafe")),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work.link_status == "invalid"
        assert work.check_error_code == "unsafe_url"
```

将现有 `test_link_check_treats_forbidden_as_reachable` 参数化，覆盖从非正常状态恢复：

```python
@pytest.mark.parametrize("initial_status", ["checking", "unknown", "invalid"])
def test_link_check_treats_forbidden_as_reachable(
    session_factory, project_id, monkeypatch, initial_status
) -> None:
    from app.geo_monitoring.services import work_link_checker

    work_id = _create_tracked_work(session_factory, project_id)
    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        work.link_status = initial_status
        work.consecutive_failures = 2
        db.commit()
    monkeypatch.setattr(work_link_checker, "SessionLocal", session_factory)
    monkeypatch.setattr(work_link_checker, "get_settings", _link_settings)
    monkeypatch.setattr(
        work_link_checker,
        "fetch_work_page",
        lambda _url: WorkLinkFetchResult(
            status_code=403,
            final_url="https://example.com/article",
            redirect_urls=(),
            metadata=WorkPageMetadata(),
        ),
    )

    execute_work_link_check(work_id)

    with session_factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work.link_status == "normal"
        assert work.consecutive_failures == 0
```

- [ ] **Step 10: Run focused state-machine tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_not_found_keeps_status_once_then_marks_invalid `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_third_transient_failure_changes_checking_to_unknown `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_unsafe_url_immediately_marks_checking_work_invalid `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_first_transient_failure_keeps_checking_and_lease_prevents_duplicate_fetch `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_link_check_treats_forbidden_as_reachable `
  backend\tests\geo_monitoring\test_work_link_checker.py::test_first_check_explicit_failure_releases_same_generation_debounce
```

Expected: all selected tests PASS; transient and first-check projection behavior are unchanged.

- [ ] **Step 11: Review the Task 2 diff checkpoint**

Run:

```powershell
git diff --check
git diff -- backend/app/geo_monitoring/services/work_citation_tracking.py backend/app/geo_monitoring/services/work_link_checker.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py backend/tests/geo_monitoring/test_work_link_checker.py
```

Confirm: there is one creation default, one 404/410 transition branch, no frontend code change, no schema/migration, and no commit without user authorization.

---

### Task 3: Integrate configuration and monitoring-domain documentation

**Files:**

- Modify: `.env.example:85-90`
- Modify: `backend/tests/test_config.py:17-90,1610-1628`
- Modify: `README.md:556-581,643`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md:296-307,1362-1367`
- Modify: `docs/geo-monitor/AI应用监测平台操作手册.md:821,928`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md:1043-1077`
- Modify: `docs/geo-monitor/数据流转说明.md:346-354`
- Modify: `docs/API接口文档.md:4964-4976`
- Modify: `docs/原型功能_API映射整合精简版.md:749-754`
- Create: `docs/change-notes/work-link-checking-recent-recheck.md`
- Modify: `docs/change-notes/_integration-log.md:132`
- Modify: `docs/geo-monitor/作品链接状态与近30天周期复查设计.md:1-7`

**Interfaces:**

- Consumes: Tasks 1–2 的最终配置名、30 天左闭边界、状态机与测试结果。
- Produces: 部署配置样例、用户/前端契约、生命周期说明、监测侧 change-note 和集成记录均与实现一致。
- Preserves: `link_status` 枚举及筛选仍为 `normal|invalid`；业务 API 路径、请求结构和数据库结构不变。

- [ ] **Step 1: Make the env-example contract fail for the new deployment key**

在 `_SETTINGS_FIELDS_IN_ENV_EXAMPLE` 的链接检查键集合中加入：

```python
"WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS",
```

此时先不修改 `.env.example`。

- [ ] **Step 2: Run the env contract test and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_config.py::test_env_example_keys_match_settings_deployment_whitelist
```

Expected: FAIL，错误中的 `missing` 包含 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`。

- [ ] **Step 3: Document the new environment key and verify GREEN**

在 `.env.example` 的 `RECHECK_DAYS` 后加入：

```dotenv
# 每日周期复查只覆盖维护边界前滚动 N 天内创建的作品；精确边界纳入，首次检查不受限
WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=30
```

重新运行 Step 2 命令。

Expected: PASS.

- [ ] **Step 4: Update README and operational docs with exact semantics**

所有文档统一使用以下事实，不引入同义配置名：

```text
新增/导入作品初始 link_status=checking（待检查）；首次检查成功后才写 normal。
每日 04:00 周期复查同时受 RECHECK_DAYS 和 RECHECK_WINDOW_DAYS 控制。
周期候选要求 created_at >= maintenance_boundary - RECHECK_WINDOW_DAYS。
默认窗口 30 天、精确 30 天边界纳入；首次直接检查与恢复扫描不受窗口限制。
超过窗口后保留最后状态和 next_check_at，不再参与每日周期复查。
```

具体落点：

- `README.md` 配置表区分复查频率与创建窗口，并修正“全部到期作品”表述；
- 前端对接文档把 5.4 和验收清单中的默认 `normal` 改为 `checking`，说明 `link_check_queued=false` 时仍待检查；
- 操作手册在状态说明和排错表中增加“新增待检查”和“仅近 30 天周期复查”；
- 生命周期与数据流转说明明确首次检查与周期复查为两条不同候选链路。

- [ ] **Step 5: Update integrated API/prototype truth on the `test` branch**

在 `docs/API接口文档.md` §21.2 将状态段改为：

```text
作品链接状态为 checking、normal、invalid、unknown。手工新增与批量导入默认 checking（待检查）；业务接口不等待公网请求。首次 404/410 在连续失败数为 1 时保持原状态，达到 2 时 invalid；瞬时失败达到 3 时 unknown。每日周期复查仅覆盖维护边界前滚动 WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS（默认 30）内创建的到期作品，首次检查不受窗口限制。
```

在原型映射 §14 将新增展示改为“待检查”，保留 `checking/unknown` 只能从“全部”查看的筛选约束。

- [ ] **Step 6: Create the monitoring change-note**

创建 `docs/change-notes/work-link-checking-recent-recheck.md`，必须包含以下章节和事实：

```markdown
# 新增作品待检查与近 30 天链接周期复查

## 契约变化
- 手工新增/导入默认 checking；检查成功后才 normal。
- 第一次 404/410 保持原状态，连续失败数达到 2 时 invalid。

## 配置与生命周期
- 新增 WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=30（1～365）。
- 每日周期复查使用滚动左闭窗口；首次检查与恢复不受限。
- 无数据库迁移、无存量状态批量改写。

## 前端影响
- 创建后展示“待检查”；筛选参数不变。

## 验证
- 列出实际执行且通过的 pytest 命令与覆盖场景。
```

不要写尚未执行的测试为“已通过”；Task 4 验证后再补充实际结果。

- [ ] **Step 7: Record the integrated documentation update**

在 `_integration-log.md` 增加 2026-09-08 行，主题固定为 `work-link-checking-recent-recheck`，记录 API §21.2 和原型 §14 已同步。

本阶段保留设计文档的“待实施”状态；只有 Task 4 的全部自动化验证完成后才能改为“已实施”。

- [ ] **Step 8: Validate documentation locally**

Run:

```powershell
rg -n "默认.*normal|新增.*正常|不再出现.*待检查" `
  README.md `
  docs\API接口文档.md `
  docs\原型功能_API映射整合精简版.md `
  docs\geo-monitor `
  docs\change-notes
git diff --check
git status --short
```

Expected: `rg` 只允许命中明确标记为历史事实的旧 change-note；当前文档不得继续宣称新作品默认 `normal`。`git diff --check` 无输出。检查所有相对链接存在、中文为 UTF-8、示例不含凭证。

- [ ] **Step 9: Review the Task 3 diff checkpoint**

Run:

```powershell
git diff -- .env.example README.md backend/tests/test_config.py docs
```

Confirm: 配置名在代码、样例和文档中完全一致；change-note 不覆盖旧历史记录；没有提交或修改无关文档。

---

### Task 4: Run full verification and synchronize CodeGraph

**Files:**

- Verify: all files listed in Tasks 1–3
- Do not create: Alembic migration, frontend changes, proxy/firewall changes

**Interfaces:**

- Consumes: Tasks 1–3 的实现和文档。
- Produces: 新行为的完整测试证据、干净的目标 diff 和与源码一致的 CodeGraph 索引。

- [ ] **Step 1: Run the focused configuration and link-check suites**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_config.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  backend\tests\geo_monitoring\test_work_link_checker.py `
  backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py
```

Expected: all tests PASS. Any failure must be diagnosed before changing implementation; do not weaken assertions or broaden scope.

- [ ] **Step 2: Run the complete monitoring regression suite**

Run with a workspace-local base temp directory:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring --basetemp .pytest-tmp\work-link-recheck
```

Expected: all monitoring tests PASS with no real network calls.

- [ ] **Step 3: Verify no database migration is required**

Run:

```powershell
git diff --name-only -- backend\alembic
```

Expected: no output. The implementation uses existing `created_at`, `link_status`, `next_check_at` and constraints.

- [ ] **Step 4: Review scope, whitespace and sensitive-data safety**

Run:

```powershell
git diff --check
git status --short
git diff --stat
git diff -- backend/app/core/config.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/app/geo_monitoring/services/work_link_checker.py backend/tests .env.example README.md docs
rg -n "AKIA[0-9A-Z]{16}|BEGIN .*PRIVATE KEY|api[_-]?key\s*[:=]|password\s*[:=]" `
  backend\app\core\config.py `
  backend\app\geo_monitoring\services\work_citation_tracking.py `
  backend\app\geo_monitoring\services\work_link_checker.py `
  .env.example `
  README.md `
  docs
```

Expected: diff only contains planned files; `git diff --check` has no output; sensitive scan finds no real credentials. Review existing user-owned untracked design/plan files as intended scope, not as disposable artifacts.

- [ ] **Step 5: Synchronize CodeGraph after source verification**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: final status reports the index synchronized with current source. If synchronization fails, report it separately without invalidating passing pytest evidence.

- [ ] **Step 6: Finalize verification evidence and the design status**

Replace the change-note verification section with the exact commands from Steps 1–2 and their actual pass counts. Do not claim the full suite passed if only focused tests ran.

全部要求的验证通过后，将设计文档头部更新为：

```markdown
**状态：** 已实施
```

然后再次运行 `git diff --check`，确认最终文档修改没有引入空白错误。

- [ ] **Step 7: Produce the implementation handoff**

Report:

```text
- Behavior: new works start checking; reachable checks produce normal; 404/410 uses two-failure threshold.
- Scope: daily periodic rechecks only include works created within the configured rolling window.
- Compatibility: no API field/schema or database migration; existing checked state is preserved.
- Verification: exact pytest commands and pass/fail counts.
- CodeGraph: final sync status.
- Worktree: planned files changed; no commit/push/PR unless separately authorized.
```

Do not describe the task as complete until every acceptance criterion in the design document has a corresponding passing test or documented manual verification.
