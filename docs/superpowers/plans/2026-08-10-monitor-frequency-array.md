# 多频次监测调度配置 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 monitor-setup 以 `monitor_frequency` 数组原子地管理项目完整调度集合，并禁止创建未提供频次的项目。

**Architecture:** `MonitorSetupSave` 承载频次数组；非空数组由 monitor-setup 服务委派给调度服务的集合协调函数，空数组与字段缺失均不触碰调度。调度服务复用既有 Cron、时区与下次触发时间逻辑，在外层事务中执行软删除加全量新建；部分唯一索引允许同名历史调度保留执行日志。项目只能经事务式 setup 接口创建，普通创建路由在写库前返回迁移指引。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、Alembic、APScheduler、pytest、SQLite（测试）与 PostgreSQL（生产）。

## Global Constraints

- 以 `docs/superpowers/specs/2026-08-10-monitor-frequency-array-design.md` 为唯一已确认设计；不扩展为前端改造或清空调度功能。
- 字段名固定为 `monitor_frequency`，类型固定为 `list[ScheduleCreate]`；更新请求中字段缺失与 `[]` 均表示“不修改调度”。
- 新项目只能经 `POST /api/geo-monitoring/projects:setup` 创建，且 `monitor_setup.monitor_frequency` 必须非空；普通 `POST /projects` 返回 `40058`，不写库。
- 新项目不再自动创建周一/周四默认调度；历史项目不做数据回填或自动删除。
- 集合比对只包含 `name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy`，忽略数组顺序、ID、运行态和审计字段。
- 替换调度必须软删除并禁用旧行，保留 `geo_monitor_schedule_execution_log`；不得物理删除调度或执行日志。
- 实现业务行为变化必须先写失败测试，再写最小实现；所有后端命令均使用 `backend\.venv\Scripts\python.exe` 或 `backend\.venv\Scripts\alembic.exe`。
- 功能分支只新增 `docs/change-notes/monitor-frequency-array.md`；不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。
- 不创建或切换分支，不提交、不推送；保留工作树中与本任务无关的改动。

---

## File Structure

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/models.py` | 将调度名称约束由普通唯一索引改为有效行部分唯一索引。 |
| `backend/alembic/versions/20260810_0039-geo_monitoring_0039_schedule_active_name_index.py` | 将数据库索引从 `(project_id, name)` 普通唯一改为 `is_deleted=false` 的部分唯一索引。 |
| `backend/app/geo_monitoring/schemas.py` | 定义 `monitor_frequency` 数组、重复名称校验及一步创建的非空校验。 |
| `backend/app/geo_monitoring/services/schedules.py` | 提炼无提交的调度创建/删除 helper，并实现频次集合读取、比较和协调替换。 |
| `backend/app/geo_monitoring/services/monitor_setup.py` | 保存非空频次数组、GET 回填静态频次数组。 |
| `backend/app/geo_monitoring/services/projects.py` | 删除默认调度创建调用。 |
| `backend/app/geo_monitoring/api/projects.py` | 将普通项目创建入口改为 `40058` 迁移指引。 |
| `backend/tests/scheduler/test_schedules_service.py` | 覆盖协调替换、同名重建、幂等、错误前验证和事务语义。 |
| `backend/tests/geo_monitoring/test_monitor_setup.py` | 覆盖 GET/PUT 频次数组、空数组语义及 PromptSet 不滚动。 |
| `backend/tests/geo_monitoring/test_project_setup_api.py` | 覆盖一步创建频次必填、多条频次创建、响应回填与无默认调度。 |
| `backend/tests/geo_monitoring/test_projects.py` | 将默认调度断言改为普通创建拒绝断言，并改造项目 seed helper。 |
| `backend/tests/conftest.py` | 将公共 `project_id` fixture 改为直接建立测试项目，避免调用被禁用的 HTTP 创建入口。 |
| `backend/tests/scheduler/test_schedule_api.py` | 去除“项目自动有两条调度”的计数假设。 |
| `docs/change-notes/monitor-frequency-array.md` | 记录功能分支契约、原型、迁移、测试和运行影响。 |

## Interfaces

任务 1 产出的调度服务接口是后续任务唯一可调用的集合能力：

```python
def list_project_monitor_frequencies(
    db: Session, project_id: int
) -> list[dict[str, str | bool]]:
    """按 name ASC、id ASC 返回项目全部有效调度的五个静态配置字段。"""


def reconcile_project_schedules(
    db: Session,
    project_id: int,
    payloads: list[ScheduleCreate],
) -> bool:
    """非空目标集合与有效调度相同返回 False，否则在当前事务中替换并返回 True。"""
```

`reconcile_project_schedules` 不执行 `commit()` 或 `rollback()`；它在写入时仅
`flush()`。公开的 `create_schedule`、`delete_schedule` 继续各自提交，且保留当前
函数签名和响应契约。

### Task 1: 调度集合协调、同名软删除重建与索引迁移

**Files:**

- Create: `backend/alembic/versions/20260810_0039-geo_monitoring_0039_schedule_active_name_index.py`
- Modify: `backend/app/geo_monitoring/models.py:552-588`
- Modify: `backend/app/geo_monitoring/services/schedules.py:1-426`
- Test: `backend/tests/scheduler/test_schedules_service.py`

**Consumes:** 现有 `ScheduleCreate`、`validate_cron_expr`、`get_zoneinfo`、`compute_next_fire_time`、`MonitorSchedule`、`now_store` 和 `to_store`。

**Produces:** `list_project_monitor_frequencies` 与 `reconcile_project_schedules`；可在软删除同名旧行后插入同名新行的有效行部分唯一索引。

- [x] **Step 1: 为集合比较、替换与同名重建写失败的 service 测试。**

  在 `test_schedules_service.py` 增加可复用频次工厂，并添加以下用例：

  ```python
  def _frequency(name: str, cron_expr: str = "0 9 * * *") -> ScheduleCreate:
      return ScheduleCreate(name=name, cron_expr=cron_expr)


  def test_reconcile_same_unordered_collection_does_not_write(db, project_id):
      first = _create_schedule(db, project_id, name="mon", cron_expr="0 9 * * mon")
      second = _create_schedule(db, project_id, name="thu", cron_expr="0 9 * * thu")
      before = [(item.id, item.next_run_at, item.updated_at) for item in (first, second)]

      changed = schedule_service.reconcile_project_schedules(
          db,
          project_id,
          [_frequency("thu", "0 9 * * thu"), _frequency("mon", "0 9 * * mon")],
      )

      db.refresh(first)
      db.refresh(second)
      assert changed is False
      assert [(item.id, item.next_run_at, item.updated_at) for item in (first, second)] == before
  ```

  再增加：变更同名 `cron_expr` 后旧行 `is_deleted is True` 且 `enabled is False`、
  新有效行使用新 ID 和已计算的 `next_run_at`；数组第二项为非法 Cron 时抛
  `BusinessException(code=40050)` 且旧行没有软删除；同项目同名有效项由输入前的
  schema 去重保证，但“旧行软删除后同名新建”必须在 SQLite 测试中成功。

- [x] **Step 2: 运行新测试，确认集合接口和索引尚不存在。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedules_service.py -k "reconcile"
  ```

  Expected: FAIL，原因是 `reconcile_project_schedules` 尚未定义；同名替换测试在
  当前普通唯一索引下无法完成。

- [x] **Step 3: 在调度服务提炼无提交的内部 persistence helper。**

  在 `services/schedules.py` 中删除 `DEFAULT_PROJECT_SCHEDULES`、
  `DEFAULT_PROJECT_SCHEDULE_TIMEZONE` 和 `ensure_default_project_schedules`。新增以下
  私有职责，并将现有 `create_schedule` / `delete_schedule` 改为调用它们后再自行
  `commit()`：

  ```python
  def _schedule_static_key(schedule: MonitorSchedule) -> tuple[str, str, str, bool, str]:
      return (
          schedule.name,
          schedule.cron_expr,
          schedule.timezone,
          schedule.enabled,
          schedule.misfire_policy,
      )


  def _payload_static_key(payload: ScheduleCreate) -> tuple[str, str, str, bool, str]:
      return (
          payload.name,
          payload.cron_expr,
          payload.timezone,
          payload.enabled,
          payload.misfire_policy.value,
      )
  ```

  对每一条非空输入先调用 `validate_cron_expr(payload.cron_expr)` 与
  `get_zoneinfo(payload.timezone)`，再构建 `MonitorSchedule` 并用
  `to_store(compute_next_fire_time(...))` 设置 `next_run_at`。软删除 helper 必须设置
  `is_deleted=True`、`deleted_at=now_store()`、`enabled=False`。

  `reconcile_project_schedules` 必须完整验证所有 payload 后再读取有效调度；对两侧
  static key 排序后相等立即返回 `False`。不相等时先软删除所有有效行、`db.flush()`，
  再 add 全部新行并 `db.flush()`，返回 `True`。仅捕获本次 flush 的 `IntegrityError`
  并转换成现有 `BusinessException(code=40904, status_code=409)`；不在此函数提交。

- [x] **Step 4: 将 ORM 索引与 Alembic 迁移改为有效行部分唯一。**

  在 `MonitorSchedule.__table_args__` 用下列 `Index` 取代原普通唯一索引声明：

  ```python
  Index(
      "uq_geo_monitor_schedule_project_name",
      "project_id",
      "name",
      unique=True,
      postgresql_where=text("is_deleted = false"),
      sqlite_where=text("is_deleted = 0"),
  )
  ```

  新迁移的 revision 固定为 `geo_monitoring_0039`、`down_revision` 固定为
  `geo_monitoring_0038`（合并 origin/test 后统一 LLM 失败日志迁移已占用
  `geo_monitoring_0038`，原定编号 0038 顺延为 0039）。`upgrade()` 先 drop 原索引，再以
  相同名称创建带 `postgresql_where=sa.text("is_deleted = false")` 与
  `sqlite_where=sa.text("is_deleted = 0")` 的唯一索引。

  `downgrade()` 先查询是否存在任一 `(project_id, name)` 具有多条
  `is_deleted=true` 行；若存在则抛出 `RuntimeError` 并拒绝恢复普通唯一索引。无冲突时
  drop 部分唯一索引，再创建原普通唯一索引。

- [x] **Step 5: 验证 Task 1，并确认既有单条调度行为未回归。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedules_service.py
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  ```

  Expected: service 测试通过；Alembic 只有 `geo_monitoring_0039` 一个 head；SQL 包含
  删除普通唯一索引及建立有效行部分唯一索引的语句。

### Task 2: Schema 契约、一步创建必填校验与普通创建入口封闭

**Files:**

- Modify: `backend/app/geo_monitoring/schemas.py:1043-1085, 1308-1319`
- Modify: `backend/app/geo_monitoring/api/projects.py:43-47`
- Test: `backend/tests/geo_monitoring/test_project_setup_api.py:25-52, 88-285`
- Test: `backend/tests/geo_monitoring/test_projects.py:19-157`
- Modify: `backend/tests/conftest.py:220-227`
- Modify: `backend/tests/scheduler/test_schedule_api.py:4-35`

**Consumes:** Task 1 的 `ScheduleCreate` 语义；统一参数校验响应 `code=422`；
`app.core.response.fail` 的统一失败封装。

**Produces:** `MonitorSetupSave.monitor_frequency`、`ProjectSetupCreate` 的非空频次
校验，以及不会写库的 `POST /projects` 错误入口。

- [x] **Step 1: 写失败的 API/schema 测试并让现有 setup helper 带默认有效频次数组。**

  在 `test_project_setup_api.py::_setup_payload` 的 `monitor_setup` 增加两项频次，确保
  现有成功用例继续是完整请求。新增：缺失该字段、显式 `null`、显式 `[]` 都返回
  `code=422` 且项目总数不变；数组中两个经 strip 后相同的 `name` 返回 `422`。

  在 `test_projects.py` 将默认调度用例替换为：

  ```python
  def test_create_project_requires_setup_frequency(client):
      before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]

      body = client.post(
          "/api/geo-monitoring/projects",
          json={"project_name": "不允许直接创建", "industry": "文旅"},
      ).json()

      after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
      assert body == {
          "code": 40058,
          "message": "创建项目请使用 POST /projects:setup 并提供 monitor_setup.monitor_frequency",
          "data": {},
      }
      assert after == before
  ```

  将 `test_schedule_api.py::test_schedule_crud_and_list` 的列表总数从 3 改为 1，
  因其 fixture 项目不再自动拥有两条调度。

- [x] **Step 2: 运行目标测试，确认新契约尚未实现。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_setup_api.py backend\tests\geo_monitoring\test_projects.py backend\tests\scheduler\test_schedule_api.py
  ```

  Expected: FAIL；当前 `MonitorSetupSave` 不识别或不强制 `monitor_frequency`，普通
  `POST /projects` 仍会创建项目和默认调度。

- [x] **Step 3: 实现频次数组与创建期非空校验。**

  在 `MonitorSetupSave` 加入：

  ```python
  monitor_frequency: list[ScheduleCreate] = Field(default_factory=list)

  @field_validator("monitor_frequency")
  @classmethod
  def ensure_monitor_frequency_names_unique(
      cls, value: list[ScheduleCreate]
  ) -> list[ScheduleCreate]:
      names = [item.name for item in value]
      if len(names) != len(set(names)):
          raise ValueError("monitor_frequency 中的调度名称不能重复")
      return value
  ```

  在 `ProjectSetupCreate` 使用 `@model_validator(mode="after")`，当
  `not self.monitor_setup.monitor_frequency` 时抛出
  `ValueError("创建项目必须至少配置一条监测频次")`。这使缺失与 `[]` 返回 `422`；
  `null` 因字段类型为 list 同样在请求校验中返回 `422`。

  将 `api/projects.py` 的 response import 扩展为 `fail, paginate, success`，并把
  `create_project` 函数体替换为：

  ```python
  return fail(
      code=40058,
      message="创建项目请使用 POST /projects:setup 并提供 monitor_setup.monitor_frequency",
      data={},
  )
  ```

  不调用 `project_service.create_project`。显式传入 `data={}`，使响应与已确认契约
  完全一致，而不是让 `BusinessException` 默认序列化为 `data=null`。

- [x] **Step 4: 改造测试项目工厂，避免被禁用 HTTP 路由污染其余测试。**

  将 `backend/tests/conftest.py::project_id` 改为接收 `session_factory`，在独立 session
  中 `db.add(MonitorProject(project_name="测试监测项目", status="active"))`、提交后返回
  ID；不要经 HTTP `POST /projects` 创建。

  将 `test_projects.py::_create_project` 改为使用同样的 `MonitorProject` seed helper，
  并在调用点传入 `session_factory`。对其他通过 `POST /projects` 仅为准备数据的测试，
  逐一改用该 seed 模式；保留专门断言 `40058` 的 API 测试，不让任何成功路径依赖已
  禁用端点。

- [x] **Step 5: 验证 Task 2。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_setup_api.py backend\tests\geo_monitoring\test_projects.py backend\tests\scheduler\test_schedule_api.py
  ```

  Expected: 所有新建校验、普通入口拒绝、公共 fixture 与调度 API 计数断言通过。

### Task 3: monitor-setup GET/PUT 的频次数组编排

**Files:**

- Modify: `backend/app/geo_monitoring/services/monitor_setup.py:238-291, 657-770`
- Test: `backend/tests/geo_monitoring/test_monitor_setup.py:730-1225`

**Consumes:** Task 1 的 `list_project_monitor_frequencies` 与
`reconcile_project_schedules`，Task 2 的 `MonitorSetupSave.monitor_frequency`。

**Produces:** monitor-setup GET 的静态频次数组回填；PUT 非空数组的事务式协调；
频次单独变化时 PromptSet 不滚动的回归保证。

- [x] **Step 1: 写失败的 monitor-setup 集成测试。**

  在 `_full_setup_payload` 增加一个非空 `monitor_frequency` 便于创建初始状态，并增加
  以下测试：

  ```python
  def test_save_monitor_setup_monitor_frequency_is_unordered_idempotent(
      client, project_id, session_factory
  ):
      _seed_setup_platforms(session_factory)
      first = _save_setup(client, project_id, _full_setup_payload())
      before = _load_active_schedule_rows(session_factory, project_id)

      payload = _full_setup_payload(
          ai_questions=_echo_questions(first["data"]),
          monitor_frequency=list(reversed(first["data"]["monitor_frequency"])),
      )
      second = _save_setup(client, project_id, payload)

      assert second["code"] == 0
      assert _load_active_schedule_rows(session_factory, project_id) == before
      assert second["data"]["active_prompt_set_id"] == first["data"]["active_prompt_set_id"]
  ```

  `_load_active_schedule_rows` 必须读取有效 schedule 的 ID、`next_run_at`、
  `updated_at` 与静态字段。另增加：GET 回填只有五个字段并按名称排序；PUT 不传字段
  与传 `[]` 均不改变 rows；改变同名 Cron 后旧行软删除/禁用、新行 ID 不同；数组任一
  非法 Cron 后品牌、PromptSet、有效/已删除调度行均维持保存前状态。

- [x] **Step 2: 运行测试，确认 monitor-setup 尚未调用集合协调服务。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py -k "monitor_frequency"
  ```

  Expected: FAIL；GET 响应没有 `monitor_frequency`，PUT 不创建或替换调度。

- [x] **Step 3: 在 monitor-setup 服务接线集合服务，保持既有事务边界。**

  在 `get_monitor_setup` 的响应字典增加：

  ```python
  "monitor_frequency": schedule_service.list_project_monitor_frequencies(
      db, project_id
  ),
  ```

  在 `persist_monitor_setup` 完成现有平台/项目字段赋值后，仅当
  `payload.monitor_frequency` 为真时调用：

  ```python
  schedule_service.reconcile_project_schedules(
      db,
      project.id,
      payload.monitor_frequency,
  )
  ```

  将 `schedule_service` 放在不会形成模块循环的导入位置。不得给
  `save_monitor_setup` 添加第二次提交，也不得把 `monitor_frequency` 写入
  `_structural_fingerprint`；既有 `BusinessException` / 非预期异常 rollback 逻辑必须
  原样包住该调用。

- [x] **Step 4: 验证 Task 3。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py
  ```

  Expected: 频次数组的 GET/PUT、幂等、替换、回滚与既有 PromptSet 幂等化测试全部通过。

### Task 4: 一步创建的频次落库、默认调度移除与回归闭环

**Files:**

- Modify: `backend/app/geo_monitoring/services/projects.py:70-165`
- Modify: `backend/tests/geo_monitoring/test_project_setup_api.py:25-285`
- Modify: `backend/tests/scheduler/conftest.py:62-72`（仅在 fixture 对默认调度有隐含依赖时）
- Test: `backend/tests/geo_monitoring/test_project_setup_api.py`
- Test: `backend/tests/scheduler/test_schedule_api.py`
- Test: `backend/tests/scheduler/test_schedules_service.py`

**Consumes:** Task 1 的无提交协调服务，Task 2 的 setup 非空校验，Task 3 的
`persist_monitor_setup` 接线。

**Produces:** `POST /projects:setup` 在单一事务内创建用户提交的全部频次，且代码库无
默认周一/周四调度创建路径。

- [x] **Step 1: 将一步创建默认调度测试改为频次数组创建测试。**

  用下列断言取代 `test_setup_project_creates_default_weekly_schedules`：

  ```python
  def test_setup_project_creates_submitted_monitor_frequencies(client, session_factory):
      _seed_platforms(session_factory, enabled_codes=["qwen"])
      payload = _setup_payload(project_name="一步创建自定义调度项目")
      payload["monitor_setup"]["monitor_frequency"] = [
          {"name": "周二上午", "cron_expr": "0 9 * * tue"},
          {"name": "周五下午", "cron_expr": "30 15 * * fri", "enabled": False},
      ]

      body = client.post("/api/geo-monitoring/projects:setup", json=payload).json()
      assert body["code"] == 0
      assert body["data"]["monitor_setup"]["monitor_frequency"] == [
          {"name": "周二上午", "cron_expr": "0 9 * * tue", "timezone": "Asia/Shanghai", "enabled": True, "misfire_policy": "fire_once"},
          {"name": "周五下午", "cron_expr": "30 15 * * fri", "timezone": "Asia/Shanghai", "enabled": False, "misfire_policy": "fire_once"},
      ]
  ```

  在数据库中再断言该项目恰有两条有效调度，均不叫“默认周一零点监测”或
  “默认周四零点监测”，且 `next_run_at` 非空。

- [x] **Step 2: 运行一步创建和 scheduler 回归，确认移除默认调用后现有行为需要接线。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_setup_api.py backend\tests\scheduler\test_schedule_api.py backend\tests\scheduler\test_schedules_service.py
  ```

  Expected: 在删除 `ensure_default_project_schedules` 调用前，新增断言失败；完成 Task 3
  接线后，剩余失败仅来自旧默认调度断言或 fixture 假设。

- [x] **Step 3: 移除项目服务中的默认调度调用并保留一步创建事务。**

  从 `create_project` 删除 `schedule_service` 局部 import 和
  `ensure_default_project_schedules(..., commit=False)` 调用。从 `setup_project` 删除相同
  import 与调用；不要移除其现有 `db.flush()`、PromptSet 激活、`run_after_create` 前置
  校验或最终 `db.commit()`。

  `setup_project` 已经调用 `persist_monitor_setup`，因此 Task 3 的非空频次协调会在
  `project_repo.add` 后、最终提交前创建调度。任何平台校验、Cron/时区校验或后续运行
  前置校验失败时，既有 `except ...: db.rollback()` 必须同时回滚新项目与新调度。

- [x] **Step 4: 消除剩余测试夹具的默认调度假设。**

  运行以下定位命令并逐处删除“新项目自动有两条调度”的计数或名称断言；调度触发类
  测试需要调度时显式调用现有 `POST /projects/{project_id}/schedules` 或
  `schedule_service.create_schedule` 建立测试数据。

  ```powershell
  rg -n "默认周[一四]零点监测|默认调度|total] == 3|ensure_default_project_schedules" backend\tests backend\app
  ```

  保留对暂停、立即触发、执行日志、运行中跳过和单条 CRUD 的原有行为断言。

- [x] **Step 5: 验证 Task 4。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_setup_api.py backend\tests\scheduler
  ```

  Expected: 一步创建只生成提交的频次数组；不存在默认调度路径；scheduler 既有调度
  行为保持通过。

### Task 5: 功能分支文档、全量验证与交付检查

**Files:**

- Create: `docs/change-notes/monitor-frequency-array.md`
- Modify: `docs/superpowers/specs/2026-08-10-monitor-frequency-array-design.md`（仅在实施发现与已确认设计不一致时同步修正；否则不改）
- Modify: `docs/superpowers/plans/2026-08-10-monitor-frequency-array.md`（仅勾选实际完成步骤，不改写已确认需求）

**Consumes:** Tasks 1–4 的实现、测试输出与迁移 SQL。

**Produces:** 功能分支 change-note、可复核验证记录和无格式问题的最终差异。

- [x] **Step 1: 编写功能分支 change-note。**

  创建 `docs/change-notes/monitor-frequency-array.md`，使用以下明确小节：

  ```markdown
  # monitor-setup 多频次调度配置

  ## 契约变化
  ## 行为与兼容性
  ## 数据库迁移
  ## 原型影响
  ## 测试与验证
  ## 生命周期、README、配置与部署影响
  ```

  记录 `monitor_frequency` 数组及空数组更新语义、setup 创建必填、普通创建 `40058`、
  默认调度移除、有效行部分唯一索引、历史项目不迁移，以及总 API/原型文档只能由集成
  分支同步。明确说明调度器运行生命周期、README、环境配置与部署参数均无需新增配置。

- [x] **Step 2: 运行后端专项回归与迁移验证。**

  Run:

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  git diff --check
  ```

  Expected: 所有目标测试通过；Alembic 只有 `geo_monitoring_0039` 一个 head；SQL 含部分
  唯一索引操作；`git diff --check` 无输出。

- [x] **Step 3: 在源码修改后同步 CodeGraph（仅索引目录存在时）。**

  Run:

  ```powershell
  if (Test-Path .codegraph) {
    codegraph status
    codegraph sync
    codegraph status
  }
  ```

  Expected: 若存在 `.codegraph`，第二次 status 表示索引已同步；若不存在，记录“仓库未
  启用 CodeGraph”，不将其视为测试失败。

- [x] **Step 4: 检查最终变更范围并交付，不执行提交。**

  Run:

  ```powershell
  git status --short
  git diff --check
  git diff -- backend/app/geo_monitoring backend/alembic backend/tests docs/change-notes
  ```

  Expected: 仅包含本计划列出的后端、迁移、测试和 change-note 改动；没有总文档、前端、
  敏感信息或乱码。汇报每条实际运行命令及结果；不要创建 commit、push 或 PR。

## Plan Self-Review

- 设计中的数组契约、创建期必填、更新空数组语义、GET 回填、集合幂等、原子替换、
  同名软删除重建、普通创建拒绝、默认调度移除、测试夹具与 change-note 分别由 Tasks
  1–5 覆盖。
- 任务间接口统一使用 `list_project_monitor_frequencies` 与
  `reconcile_project_schedules`，并明确后者不提交事务。
- 计划不包含前端、总 API 文档、物理删除、无依据的清空接口、分支操作或提交步骤。
