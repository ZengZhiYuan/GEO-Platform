# 监测设置模力指数截图策略入参 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `PUT/GET /projects/{project_id}/monitor-setup` 暴露并持久化模力指数截图策略 `provider_screenshot`（0/1/2），作为项目默认供后续运行（手动 / 定时 / 一步创建）继承。

**Architecture:** `MonitorProject` 新增**可空** `provider_screenshot` 列（`null`=继承全局）；`MonitorSetupSave` 新增同名字段并复用 `PROVIDER_SCREENSHOT_VALUES` 校验；运行创建经共享 helper `_resolve_run_provider_screenshot` 实现「显式传值 > 项目值 > 全局默认」三级优先级，手动 `create_run` 与定时 `_create_scheduled_run` 共用。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0 ORM、Alembic、pytest（SQLite + Stub 运行时）。

## Global Constraints

- **后端运行环境：** 所有 Python/pytest/alembic 命令必须用 `backend/.venv` 显式可执行；UTF-8 输出。Windows 报告存储测试用 `--basetemp .pytest-tmp`。
- **TDD：** 可自动测试的业务行为先写失败测试再实现（Red-Green）。
- **API 契约：** 前缀 `/api/geo-monitoring`；普通响应 `{code,message,data}`；字段命名沿用既有 `provider_screenshot`。
- **文档边界（重要）：** 当前分支 `dev-fix/zzy-add_param_for_Q&A_screenshot` 是**功能分支**，**不得直接修改**总文档 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；契约变化只写入新增 `docs/change-notes/monitor-setup-provider-screenshot.md`。`.env.example` 注释可按实际影响在功能分支直接更新。
- **提交策略（AGENTS.md 优先）：** 未经用户明确授权，**不得**创建/切换/合并/提交/推送分支或创建 PR。本计划每个 Task 末尾的 commit 步骤为「条件提交」——仅当用户本会话已授权提交时执行 `git commit`；否则只 `git add` 暂存并保留待审，跳过 commit。
- **最小化与复用：** 复用 `PROVIDER_SCREENSHOT_VALUES`、既有 fixtures（`client`/`molizhishu_client`/`project_id`/`session_factory`/`db`/`schedule_setup`）；不为同一能力新建平行流程。
- **CodeGraph：** 源码改动验收后执行 `codegraph status && codegraph sync && codegraph status`。

---

## File Structure

| 文件 | 责任 | 动作 |
| --- | --- | --- |
| `backend/app/geo_monitoring/models.py` | `MonitorProject` 新增可空列 | Modify |
| `backend/alembic/versions/20260728_0026-geo_monitoring_0026_project_provider_screenshot.py` | DDL 迁移 | Create |
| `backend/app/geo_monitoring/schemas.py` | `MonitorSetupSave` 新增字段+校验 | Modify |
| `backend/app/geo_monitoring/services/monitor_setup.py` | 持久化与回显 | Modify |
| `backend/app/geo_monitoring/services/runs.py` | 新增 helper + 手动运行串联 | Modify |
| `backend/app/geo_monitoring/services/schedules.py` | 定时运行串联 helper | Modify |
| `.env.example` | `MOLIZHISHU_DEFAULT_SCREENSHOT` 注释微调 | Modify |
| `docs/change-notes/monitor-setup-provider-screenshot.md` | 契约增量记录 | Create |
| `backend/tests/geo_monitoring/test_models.py` | 项目列可空测试 | Modify |
| `backend/tests/geo_monitoring/test_monitor_setup.py` | schema 校验 + API 往返测试 | Modify |
| `backend/tests/geo_monitoring/test_runs.py` | helper 单测 + 手动运行继承/覆盖测试 | Modify |
| `backend/tests/scheduler/test_schedules_service.py` | 定时运行继承测试 | Modify |

---

## Task 1: 项目模型新增可空 `provider_screenshot` 列 + 迁移

**Files:**
- Modify: `backend/app/geo_monitoring/models.py`（`MonitorProject`，约 `search_enabled_by_platform` 之后，`monitoring_paused` 之前）
- Create: `backend/alembic/versions/20260728_0026-geo_monitoring_0026_project_provider_screenshot.py`
- Test: `backend/tests/geo_monitoring/test_models.py`

**Interfaces:**
- Produces: `MonitorProject.provider_screenshot: Mapped[int | None]`（`nullable=True, default=None`），供 Task 3/4 读写。

- [ ] **Step 1: 写失败测试（模型列可空）**

在 `backend/tests/geo_monitoring/test_models.py` 末尾追加：

```python
def test_monitor_project_provider_screenshot_is_nullable():
    from app.geo_monitoring.models import MonitorProject

    table = MonitorProject.__table__
    assert "provider_screenshot" in table.c
    assert table.c.provider_screenshot.nullable is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_models.py::test_monitor_project_provider_screenshot_is_nullable -v`
Expected: FAIL（`provider_screenshot` 列不存在）。

- [ ] **Step 3: 在模型加列**

在 `backend/app/geo_monitoring/models.py` 的 `MonitorProject` 中，`search_enabled_by_platform` 字段块之后、`monitoring_paused` 之前插入（`Integer` 与 `Mapped` 已在文件顶部导入，参照同文件 `MonitorRun.provider_screenshot` 写法）：

```python
    provider_screenshot: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_models.py::test_monitor_project_provider_screenshot_is_nullable -v`
Expected: PASS。

- [ ] **Step 5: 新增迁移 `geo_monitoring_0026`**

创建 `backend/alembic/versions/20260728_0026-geo_monitoring_0026_project_provider_screenshot.py`：

```python
"""Add nullable provider_screenshot to geo_monitor_project."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0026"
down_revision = "geo_monitoring_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_monitor_project",
        sa.Column("provider_screenshot", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_monitor_project", "provider_screenshot")
```

- [ ] **Step 6: 校验迁移**

Run: `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`
Expected: 单一 head `geo_monitoring_0026 (head)`。

Run: `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`
Expected: 输出包含 `ADD COLUMN provider_screenshot`（PostgreSQL）或对应 SQLite 的 `ADD COLUMN` 语句；downgrade 含 `DROP COLUMN provider_screenshot`。

- [ ] **Step 7: 条件提交**

```bash
git add backend/app/geo_monitoring/models.py backend/alembic/versions/20260728_0026-geo_monitoring_0026_project_provider_screenshot.py backend/tests/geo_monitoring/test_models.py
```
仅当用户本会话已授权提交时执行：`git commit -m "feat(monitor): 新增 MonitorProject.provider_screenshot 可空列与迁移 0026"`。否则保留暂存待审。

---

## Task 2: `MonitorSetupSave` 新增 `provider_screenshot` 字段与校验

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py`（`MonitorSetupSave`，约 1311–1333；`field_validator` 与 `PROVIDER_SCREENSHOT_VALUES` 已可用）
- Test: `backend/tests/geo_monitoring/test_monitor_setup.py`

**Interfaces:**
- Produces: `MonitorSetupSave.provider_screenshot: int | None = None`（`None`=继承全局，`0`=显式关闭，`1/2`=截图策略）；校验拒 bool、拒非 0/1/2。供 Task 3 持久化。

- [ ] **Step 1: 写失败测试（schema 校验）**

在 `backend/tests/geo_monitoring/test_monitor_setup.py` 顶部若无 `import pytest` 则补充，并在文件末尾追加：

```python
def test_monitor_setup_save_accepts_none_and_valid_provider_screenshot():
    from app.geo_monitoring.schemas import MonitorSetupSave

    assert MonitorSetupSave().provider_screenshot is None
    assert MonitorSetupSave(provider_screenshot=0).provider_screenshot == 0
    assert MonitorSetupSave(provider_screenshot=2).provider_screenshot == 2


def test_monitor_setup_save_rejects_invalid_provider_screenshot():
    import pytest
    from pydantic import ValidationError

    from app.geo_monitoring.schemas import MonitorSetupSave

    with pytest.raises(ValidationError):
        MonitorSetupSave(provider_screenshot=3)


def test_monitor_setup_save_rejects_bool_provider_screenshot():
    import pytest
    from pydantic import ValidationError

    from app.geo_monitoring.schemas import MonitorSetupSave

    with pytest.raises(ValidationError):
        MonitorSetupSave(provider_screenshot=True)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_monitor_setup.py::test_monitor_setup_save_rejects_invalid_provider_screenshot backend\tests\geo_monitoring\test_monitor_setup.py::test_monitor_setup_save_accepts_none_and_valid_provider_screenshot -v`
Expected: FAIL（字段不存在；`provider_screenshot=3` 不报错）。

- [ ] **Step 3: 实现字段与校验**

在 `backend/app/geo_monitoring/schemas.py` 的 `MonitorSetupSave` 中，于 `search_enabled_by_platform` 字段之后加字段：

```python
    provider_screenshot: int | None = None
```

并在该类现有 `@field_validator(...)` 附近新增校验器（复用 `PROVIDER_SCREENSHOT_VALUES`）：

```python
    @field_validator("provider_screenshot")
    @classmethod
    def validate_provider_screenshot(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("provider_screenshot 必须为整数 0、1 或 2")
        if value not in PROVIDER_SCREENSHOT_VALUES:
            raise ValueError("provider_screenshot 只允许 0、1 或 2")
        return value
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_monitor_setup.py -v -k provider_screenshot`
Expected: PASS（3 个新测试全过）。

- [ ] **Step 5: 条件提交**

```bash
git add backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_monitor_setup.py
```
授权则提交：`git commit -m "feat(monitor): MonitorSetupSave 新增 provider_screenshot 字段与校验"`。

---

## Task 3: monitor-setup 持久化与回显

**Files:**
- Modify: `backend/app/geo_monitoring/services/monitor_setup.py`（`persist_monitor_setup` 约第 474–476；`get_monitor_setup` 返回字典约第 207–234）
- Test: `backend/tests/geo_monitoring/test_monitor_setup.py`

**Interfaces:**
- Consumes: Task 1 的 `MonitorProject.provider_screenshot`；Task 2 的 `MonitorSetupSave.provider_screenshot`。
- Produces: `GET /monitor-setup` 响应含 `provider_screenshot`；`PUT /monitor-setup` 持久化该值。

- [ ] **Step 1: 写失败测试（API 往返）**

在 `backend/tests/geo_monitoring/test_monitor_setup.py` 末尾追加：

```python
def test_get_monitor_setup_provider_screenshot_default_null(client, project_id):
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert data["provider_screenshot"] is None


def test_monitor_setup_persists_and_returns_provider_screenshot(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "selected_platform_codes": ["molizhishu_doubao_web"],
        "provider_screenshot": 1,
        "activate_prompt_set": False,
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    assert saved["data"]["provider_screenshot"] == 1

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["provider_screenshot"] == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_monitor_setup.py::test_monitor_setup_persists_and_returns_provider_screenshot backend\tests\geo_monitoring\test_monitor_setup.py::test_get_monitor_setup_provider_screenshot_default_null -v`
Expected: FAIL（响应无 `provider_screenshot` 键 / 不回写）。

- [ ] **Step 3: `persist_monitor_setup` 写回项目字段**

在 `backend/app/geo_monitoring/services/monitor_setup.py` 的 `persist_monitor_setup` 中，紧接 `project.search_enabled_by_platform = stored_search`（约第 476 行）之后新增一行：

```python
    project.provider_screenshot = payload.provider_screenshot
```

- [ ] **Step 4: `get_monitor_setup` 回显字段**

在同一文件 `get_monitor_setup` 返回字典中，`"search_enabled_by_platform": resolved_search,` 之后新增：

```python
        "provider_screenshot": project.provider_screenshot,
```

- [ ] **Step 5: 运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_monitor_setup.py -v`
Expected: PASS（含原有用例与新增 2 个）。

- [ ] **Step 6: 条件提交**

```bash
git add backend/app/geo_monitoring/services/monitor_setup.py backend/tests/geo_monitoring/test_monitor_setup.py
```
授权则提交：`git commit -m "feat(monitor): monitor-setup 持久化与回显 provider_screenshot"`。

---

## Task 4: 运行创建三级优先级 helper + 串联手动/定时路径

**Files:**
- Modify: `backend/app/geo_monitoring/services/runs.py`（新增 helper，约 `_resolve_run_provider_modes` 之后第 410 行后；`create_run` 约第 421–438 行）
- Modify: `backend/app/geo_monitoring/services/schedules.py`（runs 导入块约第 441–447；`_create_scheduled_run` 约第 467–485 行）
- Test: `backend/tests/geo_monitoring/test_runs.py`、`backend/tests/scheduler/test_schedules_service.py`

**Interfaces:**
- Consumes: Task 1 `MonitorProject.provider_screenshot`；`RunCreate.provider_screenshot` 与其 `model_fields_set`。
- Produces: `runs._resolve_run_provider_screenshot(payload: RunCreate, project: MonitorProject) -> int`，供 `create_run` 与 `schedules._create_scheduled_run` 共用。

- [ ] **Step 1: 写失败测试（helper 三级优先级单测）**

在 `backend/tests/geo_monitoring/test_runs.py` 末尾追加（用 `SimpleNamespace` 作 project 替身，运行时不校验类型注解）：

```python
def test_resolve_run_provider_screenshot_explicit_wins_over_project():
    from types import SimpleNamespace

    from app.geo_monitoring.schemas import RunCreate
    from app.geo_monitoring.services.runs import _resolve_run_provider_screenshot

    payload = RunCreate(
        project_id=1,
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
        provider_screenshot=2,
    )
    project = SimpleNamespace(provider_screenshot=1)
    assert _resolve_run_provider_screenshot(payload, project) == 2


def test_resolve_run_provider_screenshot_inherits_project_when_omitted():
    from types import SimpleNamespace

    from app.geo_monitoring.schemas import RunCreate
    from app.geo_monitoring.services.runs import _resolve_run_provider_screenshot

    payload = RunCreate(
        project_id=1,
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
    )
    project = SimpleNamespace(provider_screenshot=1)
    assert _resolve_run_provider_screenshot(payload, project) == 1


def test_resolve_run_provider_screenshot_falls_back_to_global_when_project_unset(
    monkeypatch,
):
    from types import SimpleNamespace

    from app.geo_monitoring.schemas import RunCreate
    from app.geo_monitoring.services.runs import _resolve_run_provider_screenshot

    monkeypatch.setattr("app.core.config.settings.MOLIZHISHU_DEFAULT_SCREENSHOT", 2)
    payload = RunCreate(
        project_id=1,
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
    )
    project = SimpleNamespace(provider_screenshot=None)
    assert _resolve_run_provider_screenshot(payload, project) == 2
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_runs.py -v -k resolve_run_provider_screenshot`
Expected: FAIL（`_resolve_run_provider_screenshot` 不存在，ImportError）。

- [ ] **Step 3: 在 `runs.py` 实现 helper**

在 `backend/app/geo_monitoring/services/runs.py` 的 `_resolve_run_provider_modes` 函数（约第 391–410 行）之后新增（`MonitorProject` 与 `RunCreate` 均已在本文件导入/使用）：

```python
def _resolve_run_provider_screenshot(
    payload: RunCreate, project: MonitorProject
) -> int:
    if "provider_screenshot" in payload.model_fields_set:
        return payload.provider_screenshot
    if project.provider_screenshot is not None:
        return project.provider_screenshot
    return payload.provider_screenshot
```

- [ ] **Step 4: 运行单测确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_runs.py -v -k resolve_run_provider_screenshot`
Expected: PASS（3 个）。

- [ ] **Step 5: 写失败测试（手动运行继承 + 显式覆盖）**

在 `backend/tests/geo_monitoring/test_runs.py` 末尾追加：

```python
def test_create_molizhishu_run_inherits_project_provider_screenshot(
    molizhishu_client, session_factory, project_id
):
    _seed_platforms(session_factory)
    _active_prompt_setup(molizhishu_client, project_id, prompt_count=1)
    # 通过 monitor-setup 设置项目级截图策略（activate_prompt_set=False 不触碰已激活问题集）
    molizhishu_client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "selected_platform_codes": ["molizhishu_doubao_web"],
            "provider_screenshot": 1,
            "activate_prompt_set": False,
        },
    )

    run = molizhishu_client.post(
        "/api/geo-monitoring/runs",
        json={
            "project_id": project_id,
            "collection_source": "molizhishu",
            "platform_codes": ["molizhishu_doubao_web"],
        },
    ).json()["data"]
    assert run["provider_screenshot"] == 1


def test_create_molizhishu_run_explicit_provider_screenshot_overrides_project(
    molizhishu_client, session_factory, project_id
):
    _seed_platforms(session_factory)
    _active_prompt_setup(molizhishu_client, project_id, prompt_count=1)
    molizhishu_client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "selected_platform_codes": ["molizhishu_doubao_web"],
            "provider_screenshot": 1,
            "activate_prompt_set": False,
        },
    )

    run = molizhishu_client.post(
        "/api/geo-monitoring/runs",
        json={
            "project_id": project_id,
            "collection_source": "molizhishu",
            "platform_codes": ["molizhishu_doubao_web"],
            "provider_screenshot": 2,
        },
    ).json()["data"]
    assert run["provider_screenshot"] == 2
```

> 注：第二个测试中的 `_active_prompt_setup(molizhishu_client, project_count=1) if False else ...` 三元仅为避免与第一个测试复制粘贴时漏改；实现时直接写 `_active_prompt_setup(molizhishu_client, project_id, prompt_count=1)` 一行即可。

- [ ] **Step 6: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_runs.py::test_create_molizhishu_run_inherits_project_provider_screenshot backend\tests\geo_monitoring\test_runs.py::test_create_molizhishu_run_explicit_provider_screenshot_overrides_project -v`
Expected: 继承用例 FAIL（run 为全局默认 `0`/`settings` 值，非 `1`）；覆盖用例应已 PASS（显式传值原路径生效）。

- [ ] **Step 7: 在 `create_run` 串联 helper**

在 `backend/app/geo_monitoring/services/runs.py` 的 `create_run` 中，紧接 `provider_mode_by_platform = _resolve_run_provider_modes(project, payload, resolved_platform_codes, molizhishu_mappings)`（约第 421–423 行）之后新增：

```python
    provider_screenshot = _resolve_run_provider_screenshot(payload, project)
```

并把 `MonitorRun(...)` 构造里的 `provider_screenshot=payload.provider_screenshot,`（约第 438 行）改为：

```python
        provider_screenshot=provider_screenshot,
```

- [ ] **Step 8: 运行手动运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\test_runs.py -v`
Expected: PASS（含继承、覆盖及原有用例）。

- [ ] **Step 9: 写失败测试（定时运行继承项目值）**

在 `backend/tests/scheduler/test_schedules_service.py` 末尾追加：

```python
def test_fire_schedule_inherits_project_provider_screenshot(db, schedule_setup):
    from app.geo_monitoring.models import MonitorProject

    schedule = _create_schedule(db, schedule_setup["project_id"])
    project = db.get(MonitorProject, schedule_setup["project_id"])
    project.provider_screenshot = 1
    db.commit()

    planned = datetime(2026, 6, 17, 1, 0, tzinfo=timezone.utc)
    run = schedule_service.fire_schedule(db, schedule.id, planned)

    assert run.provider_screenshot == 1
```

- [ ] **Step 10: 运行测试确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_inherits_project_provider_screenshot -v`
Expected: FAIL（定时运行用全局默认，非 `1`）。

- [ ] **Step 11: 在 `schedules.py` 串联 helper**

在 `backend/app/geo_monitoring/services/schedules.py` 的 `_create_scheduled_run` 顶部 `from app.geo_monitoring.services.runs import (...)` 导入块（约第 441–447 行）中，把 `_resolve_run_provider_modes` 那一组导入扩展，加入 `_resolve_run_provider_screenshot`：

```python
    from app.geo_monitoring.services.runs import (
        _collection_max_attempts,
        _new_run_no,
        _resolve_run_provider_modes,
        _resolve_run_provider_screenshot,
        _start_collection,
        prepare_run_create,
    )
```

在 `_create_scheduled_run` 内，紧接 `provider_mode_by_platform = _resolve_run_provider_modes(project, payload, resolved_platform_codes, molizhishu_mappings)`（约第 467–469 行）之后新增：

```python
    provider_screenshot = _resolve_run_provider_screenshot(payload, project)
```

并把 `MonitorRun(...)` 构造里的 `provider_screenshot=payload.provider_screenshot,`（约第 485 行）改为：

```python
        provider_screenshot=provider_screenshot,
```

- [ ] **Step 12: 运行定时运行测试确认通过**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\scheduler\test_schedules_service.py -v`
Expected: PASS（含新增继承用例与原有调度用例）。

- [ ] **Step 13: 条件提交**

```bash
git add backend/app/geo_monitoring/services/runs.py backend/app/geo_monitoring/services/schedules.py backend/tests/geo_monitoring/test_runs.py backend/tests/scheduler/test_schedules_service.py
```
授权则提交：`git commit -m "feat(run): 运行创建 provider_screenshot 三级优先级（显式>项目>全局）"`。

---

## Task 5: 文档（`.env.example` 注释 + change-note）

**Files:**
- Modify: `.env.example`（第 107–108 行 `MOLIZHISHU_DEFAULT_SCREENSHOT` 注释）
- Create: `docs/change-notes/monitor-setup-provider-screenshot.md`

**Interfaces:**
- 无代码接口；仅文档增量。

- [ ] **Step 1: 微调 `.env.example` 注释**

把 `.env.example` 第 108 行注释由：

```
# 模力指数 Run 未显式传 provider_screenshot 时的默认值；允许 0/1/2，语义与 RunCreate.provider_screenshot 一致
```

改为：

```
# 模力指数截图策略兜底默认（0 不截 / 1 截图 / 2 提及截图）；仅当运行未显式传值且项目 monitor-setup 未自定义 provider_screenshot 时生效
```

- [ ] **Step 2: 新增 change-note**

创建 `docs/change-notes/monitor-setup-provider-screenshot.md`：

````markdown
# 监测设置新增模力指数截图策略入参 change-note

**分支：** `dev-fix/zzy-add_param_for_Q&A_screenshot`
**日期：** 2026-07-28
**关联设计：** `docs/superpowers/specs/2026-07-28-monitor-setup-provider-screenshot-design.md`

## 契约变化

### `GET /api/geo-monitoring/projects/{project_id}/monitor-setup` 出参新增

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `provider_screenshot` | integer/null | 模力指数截图策略：`0` 不截 / `1` 截图 / `2` 提及截图；`null` 表示未自定义，运行时继承全局 `MOLIZHISHU_DEFAULT_SCREENSHOT` |

### `PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 入参新增

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `provider_screenshot` | integer/null | 否 | 默认 `null`（继承全局）；显式传 `0/1/2` 则作为项目级策略；非 0/1/2 或布尔值返回 422 |

### 运行 `provider_screenshot` 解析优先级（手动 `POST /runs`、定时调度、一步创建 `run_after_create` 一致）

1. 运行显式传 `provider_screenshot`；
2. 否则取项目 `monitor-setup` 持久化的 `provider_screenshot`（非 `null`）；
3. 否则取全局 `MOLIZHISHU_DEFAULT_SCREENSHOT`。

## 原型影响

- 编辑配置页「监测设置」新增「问答截图策略」单项选择（不截/截图/提及截图/默认）。

## 数据库迁移

- 新增 `geo_monitoring_0026`：`geo_monitor_project` 增加 `provider_screenshot INTEGER NULL`。不回填；存量项目为 `NULL`，行为不变（继续走全局默认）。

## 配置与部署

- `.env.example` 的 `MOLIZHISHU_DEFAULT_SCREENSHOT` 注释更新为「项目未自定义时的兜底默认」，取值与语义不变。
- 生产升级需先备份；应用回滚不默认 downgrade 数据库（该列可空，downgrade 安全）。

## 测试

- `test_monitor_setup.py`：schema 校验、API 往返、默认 `null`。
- `test_runs.py`：helper 三级优先级单测、手动运行继承与显式覆盖。
- `test_schedules_service.py`：定时运行继承项目值。
- `test_models.py`：`MonitorProject.provider_screenshot` 可空。

## 待集成阶段同步

- `docs/API接口文档.md` 8.1 出参、8.2 入参、运行创建小节优先级说明。
- `docs/原型功能_API映射整合精简版.md`（如涉及编辑配置页字段映射）。
````

- [ ] **Step 3: 文档自检**

Run: `git diff --check`
Expected: 无空白错误。

检查：change-note 文件存在；`.env.example` 仅改注释行；未改动 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`（功能分支禁止）。

- [ ] **Step 4: 条件提交**

```bash
git add .env.example docs/change-notes/monitor-setup-provider-screenshot.md
```
授权则提交：`git commit -m "docs: monitor-setup provider_screenshot change-note 与 .env.example 注释"`。

---

## 验收（全部 Task 完成后）

- [ ] **回归：** `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring backend\tests\scheduler` 全绿。
- [ ] **迁移：** `alembic -c backend\alembic.ini heads` 单一 head；`upgrade head --sql` 含新列。
- [ ] **CodeGraph：** `codegraph status && codegraph sync && codegraph status`（索引失败单独报告）。
- [ ] **diff 自检：** `git status` 与 diff 不含无关改动、敏感信息、乱码；未直接修改两份总文档。
- [ ] **完成标准对照：** 与设计 spec 第 7 节逐项核对。
