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
| `provider_screenshot` | integer/null | 否 | 默认 `null`（继承全局）；显式传 `0/1/2` 作为项目级策略；非 0/1/2 或布尔值返回 422（实现用 `StrictInt \| None`，布尔值在类型层即被拒） |

### 运行 `provider_screenshot` 解析优先级（手动 `POST /runs`、定时调度、一步创建 `run_after_create` 一致）

1. 运行显式传 `provider_screenshot`；
2. 否则（仅 `collection_source=molizhishu`）取项目 `monitor-setup` 持久化的 `provider_screenshot`（非 `null`）；
3. 否则取全局 `MOLIZHISHU_DEFAULT_SCREENSHOT`。

> 非 molizhishu 运行不继承项目级截图策略，固定为 `0`（与既有 `validate_molizhishu_provider_options` 约束一致）。

### 内部实现要点（不影响外部契约）

- `MonitorProject` 新增可空列 `provider_screenshot`（`Integer NULL`）。
- `MonitorSetupSave` 新增 `provider_screenshot: StrictInt | None = None` 字段与校验器，复用 `PROVIDER_SCREENSHOT_VALUES`。
- `RunCreate.apply_molizhishu_default_screenshot` 改用 `object.__setattr__` 回填全局默认，避免污染 `model_fields_set`，使服务层 `_resolve_run_provider_screenshot` 能区分「客户端显式传值」与「校验器兜底」。该改动不改变 schema 的值行为，既有 schema 用例全部通过。

## 原型影响

- 编辑配置页「监测设置」新增「问答截图策略」单项（不截 / 截图 / 提及截图 / 默认继承）。

## 数据库迁移

- 新增 `geo_monitoring_0026`：`geo_monitor_project` 增加 `provider_screenshot INTEGER NULL`。不回填；存量项目为 `NULL`，行为不变（继续走全局默认）。

## 配置与部署

- `.env.example` 的 `MOLIZHISHU_DEFAULT_SCREENSHOT` 注释更新为「项目未自定义时的兜底默认」，取值与语义不变。
- 生产升级需先备份；该列可空，downgrade 安全（应用回滚不默认 downgrade 数据库）。

## 测试

- `test_monitor_setup.py`：schema 校验（收 None/0/1/2，拒 3 与 bool）、API 往返、默认 `null`。
- `test_runs.py`：`_resolve_run_provider_screenshot` 三级优先级单测、手动运行继承项目值、显式值覆盖项目值。
- `test_schedules_service.py`：定时运行继承项目值。
- `test_models.py`：`MonitorProject.provider_screenshot` 可空。

## 待集成阶段同步（功能分支不直接改）

- `docs/API接口文档.md` 8.1 出参、8.2 入参、运行创建小节优先级说明。
- `docs/原型功能_API映射整合精简版.md`（如涉及编辑配置页字段映射）。
