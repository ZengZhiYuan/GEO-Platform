# 监测设置新增模力指数截图策略入参设计

**日期：** 2026-07-28

**分支：** `dev-fix/zzy-add_param_for_Q&A_screenshot`

**状态：** 已确认，待实施

**所属模块：** 监测设置、项目模型、运行创建、定时调度、采集链路

## 1. 背景

模力指数上游 `POST /task/batch/shared` 的平台配置 `PlatformConfig.screenshot` 控制「是否返回原始问答截图」，取值 `0-不截图 / 1-截图 / 2-提及截图`，默认 `0`（见 <https://doc.molizhishu.com/docs/api/submit-task>）。

本平台已在**运行级**实现该控制：

- `RunCreate.provider_screenshot`（[schemas.py](backend/app/geo_monitoring/schemas.py) `RunCreate`），未显式传入时由 `apply_molizhishu_default_screenshot` 校验器回填全局配置 `MOLIZHISHU_DEFAULT_SCREENSHOT`。
- `MonitorRun.provider_screenshot`（[models.py:402](backend/app/geo_monitoring/models.py#L402)）。
- 经 `provider_batches` 与 molizhishu 适配器 `_resolve_screenshot` 在提交任务时按 `{"screenshot": ...}` 下发到每个平台。

但**项目级监测设置** `PUT /projects/{project_id}/monitor-setup` 目前没有该入参。监测设置是项目级采集默认（已选平台、深度思考/联网搜索开关）的持久化入口，截图策略理应在此可配，并作为该项目后续运行的默认值。

## 2. 已确认决策

- **粒度：** 单一项目级值 `provider_screenshot`（0/1/2），应用到该项目全部模力指数平台。与现有运行级 `provider_screenshot` 语义一致，不引入按平台分别配置（`*_by_platform`）。
- **流转：** 持久化到 `MonitorProject`；运行创建（手动 `POST /runs` 与定时调度，含一步创建 `run_after_create`）在未显式传入时继承项目值。
- **优先级（三级）：** 显式运行级传值 > 项目 monitor-setup 值 > 全局 `MOLIZHISHU_DEFAULT_SCREENSHOT`。
- 为保留全局兜底（第三级可达），项目列**可空**：`null` 表示「未自定义，继承全局」。
- 存量项目迁移后为 `null`，行为与改造前**完全一致**（继续走全局默认）。
- 不直接修改总文档 `docs/API接口文档.md`（当前为功能分支）；契约变化以 change-note 记录，由集成阶段同步总文档。

## 3. 目标

- 在 `PUT /monitor-setup` 入参与 `GET /monitor-setup` 出参中暴露 `provider_screenshot`。
- 将该值持久化到项目，并保证 GET 往返一致。
- 运行创建在客户端未显式指定截图策略时，使用项目值；项目也未自定义时回退全局默认。
- 存量项目与历史运行行为零变化。
- 校验规则与运行级 `provider_screenshot` 一致（拒 bool、仅允许 0/1/2）。

## 4. 非目标

- 不做按平台分别配置截图策略（`provider_screenshot_by_platform`）。
- 不改造运行级 `provider_screenshot` 的模型结构、`provider_batches` 或 molizhishu 适配器（仍是单一值下发到全部平台）。
- 不改变 `MonitorRun.provider_screenshot` 列与采集链路。
- 不由 LLM 或 Provider 字段生成或覆盖该值。
- 不在本设计阶段同步两份总文档。

## 5. 详细设计

### 5.1 数据模型

`MonitorProject`（[models.py:37](backend/app/geo_monitoring/models.py#L37)）在 `search_enabled_by_platform` 之后新增：

```python
provider_screenshot: Mapped[int | None] = mapped_column(
    Integer, nullable=True, default=None
)
```

- `null` = 未自定义 → 运行继承全局 `MOLIZHISHU_DEFAULT_SCREENSHOT`。
- `0/1/2` = 项目级显式策略。
- 无 `server_default`（可空列，NULL 即默认语义）。`Integer` 已在 models 顶部导入。

### 5.2 数据库迁移

新增 `backend/alembic/versions/20260728_0026-geo_monitoring_0026_project_provider_screenshot.py`，基于当前 head `geo_monitoring_0025`：

- `upgrade`：`op.add_column("geo_monitor_project", sa.Column("provider_screenshot", sa.Integer(), nullable=True))`。
- `downgrade`：`op.drop_column("geo_monitor_project", "provider_screenshot")`。
- 不回填（NULL 即「继承全局」，等价于改造前行为）。

### 5.3 Schema

`MonitorSetupSave`（[schemas.py:1311](backend/app/geo_monitoring/schemas.py#L1311)）新增字段与校验，复用现有 `PROVIDER_SCREENSHOT_VALUES = frozenset({0, 1, 2})`：

```python
provider_screenshot: StrictInt | None = None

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

- 用 `StrictInt | None`（与 `RunCreate.provider_screenshot` 一致）：布尔值在类型层即被拒（`int | None` 会把 `True` 强转为 `1` 绕过 after 模式校验器）。
- `None` = 不自定义 / 继承全局；显式 `0` = 关闭截图。两者语义不同，均需支持。
- `ProjectSetupCreate` 内嵌 `MonitorSetupSave`，自动获得该字段。
- `RunCreate.apply_molizhishu_default_screenshot` 校验器**保留**，但其回填改用 `object.__setattr__`（见 5.5），不改变值行为，保留全局兜底与现有 schema 测试。

### 5.4 monitor-setup 服务

`services/monitor_setup.py`：

- `persist_monitor_setup`：在写回项目字段处新增 `project.provider_screenshot = payload.provider_screenshot`（replace 语义，与 `deep_thinking/search_enabled_by_platform` 一致；GET 回填保证前端可往返）。
- `get_monitor_setup`：返回字典新增 `"provider_screenshot": project.provider_screenshot`。

### 5.5 运行创建串联（三级优先级）

新增共享 helper 避免在两处重复，放在 `services/runs.py`（定时调度已从该模块导入 `_resolve_run_provider_modes` 等）：

```python
def _resolve_run_provider_screenshot(
    payload: RunCreate, project: MonitorProject
) -> int:
    if "provider_screenshot" in payload.model_fields_set:
        return payload.provider_screenshot          # ① 显式运行级传值
    if (
        payload.collection_source.value == "molizhishu"
        and project.provider_screenshot is not None
    ):
        return project.provider_screenshot          # ② 项目 monitor-setup 值（仅 molizhishu）
    return payload.provider_screenshot              # ③ schema 校验器已填的全局默认 / 非 molizhishu 的 0
```

调用点（两处 `MonitorRun(...)` 构造前）：

- `services/runs.py` `create_run`（[runs.py](backend/app/geo_monitoring/services/runs.py) `create_run`）：解析后用 `provider_screenshot=_resolve_run_provider_screenshot(payload, project)` 传入。`run_after_create` 经 `create_run` 自动覆盖。
- `services/schedules.py` 定时运行（`_create_scheduled_run`）：同样调用该 helper。

`model_fields_set` 判定依据：`apply_molizhishu_default_screenshot` 校验器对 `provider_screenshot` 的回填改用 `object.__setattr__`（普通赋值会把字段加入 `model_fields_set`，使「客户端显式传值」与「校验器兜底」无法区分）。该改动不改变 schema 的值行为，既有 schema 用例全部通过。`collection_source` 守卫确保 official 等非 molizhishu 运行不继承项目级截图策略，固定为 `0`。

### 5.6 文档与配置

- 新增 `docs/change-notes/monitor-setup-provider-screenshot.md`：记录 8.1 GET 出参、8.2 PUT 入参变化、三级优先级、`.env.example` 的 `MOLIZHISHU_DEFAULT_SCREENSHOT` 语义微调（明确其为「项目未自定义时的兜底」）、迁移与测试。
- `.env.example` 第 107–108 行注释按需微调，说明该配置现为「项目未自定义 provider_screenshot 时的兜底默认」。

## 6. 测试策略（TDD）

业务行为可自动测试，采用 Red-Green。新增/补充：

1. **monitor-setup 往返**：保存 `provider_screenshot=1` → GET 返回 1；新项目默认 `null`。
2. **monitor-setup 校验**：`provider_screenshot=3`、`true`（bool）均 422；`null` 与 `0` 均合法。
3. **运行继承 — 项目值**：项目设 `1`，`RunCreate` 省略 `provider_screenshot` → `run.provider_screenshot == 1`。
4. **运行继承 — 显式覆盖**：项目设 `1`，`RunCreate` 显式传 `2` → `run.provider_screenshot == 2`。
5. **运行继承 — 全局兜底**：项目 `provider_screenshot is None`，`RunCreate` 省略 → `run.provider_screenshot == settings.MOLIZHISHU_DEFAULT_SCREENSHOT`（保留现有行为）。
6. **定时运行继承**：项目设 `1`，定时触发 → 运行 `provider_screenshot == 1`。
7. **迁移**：列可空、upgrade/downgrade SQL 正确（按现有迁移测试模式，若存在）。

现有 `test_models.py` 中 `RunCreate` 相关 schema 测试保持通过（校验器不变）。

## 7. 完成标准

- 新增列与迁移存在且 `alembic heads` 单一、`upgrade head --sql` 可正确生成。
- monitor-setup GET/PUT 支持 `provider_screenshot`，校验与运行级一致。
- 运行创建三级优先级在手动、定时、一步创建路径均正确。
- 存量项目与历史运行行为零变化。
- change-note 完整；CodeGraph 在源码改动后同步；`git status` 无无关改动、无乱码、无敏感信息。

## 8. 影响面

- **代码：** `models.py`、`schemas.py`、`services/monitor_setup.py`、`services/runs.py`、`services/schedules.py`。
- **迁移：** 新增 `geo_monitoring_0026`。
- **文档：** 新增 change-note；`.env.example` 注释微调；总 API 文档待集成阶段同步。
- **测试：** `test_monitor_setup.py`、`test_runs.py`、`test_models.py`、定时调度相关测试、迁移测试。
- **不涉及：** 前端（后端任务）、采集链路、确定性指标、报告。
