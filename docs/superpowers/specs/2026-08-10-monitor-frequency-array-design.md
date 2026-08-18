# 监测设置多频次调度配置设计

- 日期：2026-08-10
- 状态：已确认，待实施
- 分支：`dev-feat/zzy-add_configuration_monitoring_frequency`
- 所属模块：监测设置、项目创建、监测调度、Alembic 迁移

## 1. 背景

当前 `PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 只保存品牌、
平台、问题集和采集开关等项目级配置。定时监测调度独立存放于
`geo_monitor_schedule`，并通过单条调度 CRUD 接口管理。

新项目经 `POST /projects` 或 `POST /projects:setup` 创建时，
`services/schedules.py::ensure_default_project_schedules` 会自动生成两条启用的
默认周度调度（周一、周四 00:00）。这会让实际监测频次不受创建向导提交内容控制，
也不能在一次保存中原子地将项目频次配置替换为用户选定的完整集合。

本次改造将频次配置并入 monitor-setup：前端用 `monitor_frequency` 数组提交项目
的完整调度集合；服务端仅在该数组为非空时比较并替换现有有效调度。新项目必须通过
带有至少一条频次配置的一步创建接口建立，不再自动生成默认调度。

## 2. 已确认决策

| 决策点 | 结论 |
| --- | --- |
| 字段名与类型 | 使用 `monitor_frequency`，类型为调度对象数组；字段名按产品约定保持单数。 |
| 单项字段 | 复用现有 `ScheduleCreate`：`name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy`。 |
| 新建项目 | 仅允许 `POST /projects:setup`；`monitor_setup.monitor_frequency` 必须为非空数组。 |
| 直接创建入口 | `POST /projects` 拒绝创建，返回统一业务错误并提示改用 `POST /projects:setup`。 |
| 更新时省略字段 | `PUT /monitor-setup` 未传 `monitor_frequency` 不修改任何调度。 |
| 更新时空数组 | `PUT /monitor-setup` 传 `monitor_frequency: []` 同样不修改任何调度；空数组不表示清空。 |
| 更新时非空数组 | 数组是项目调度的完整目标集合；静态配置集合相同则不写库，不同则软删除全部旧有效调度后创建全量新调度。 |
| 数组顺序 | 不参与相等性判断；GET 使用稳定排序返回。 |
| 历史项目 | 不做自动回填或自动删除；其已有调度由 GET 原样返回，首次提交非空数组时才替换。 |

## 3. 目标与非目标

### 3.1 目标

- 在 monitor-setup 的 GET / PUT 与一步创建请求中暴露多条项目监测频次。
- 新项目在同一事务内保存业务配置、问题集和至少一条调度，任一步失败均不留下项目。
- 更新频次时对完整调度集合做幂等比较，避免相同保存产生新调度或重算运行时间。
- 对不同集合保持“旧调度失效、新调度生效”的可审计语义，保留旧调度执行日志。
- 复用现有 Cron、时区、`next_run_at` 计算和单条调度 CRUD 的核心逻辑。

### 3.2 非目标

- 不新增项目表字段；频次仍只存储在 `geo_monitor_schedule`。
- 不改变 APScheduler 的轮询、misfire、同项目运行互斥或定时运行创建逻辑。
- 不提供通过 `[]` 清空项目全部调度的能力；如未来需要，另行设计显式清空操作。
- 不迁移、删除或合并已有项目的历史调度和执行日志。
- 不修改前端；后端契约变化由功能实现阶段的 change-note 交付，集成阶段再同步总文档。

## 4. API 与 Schema 契约

### 4.1 频次项

`MonitorSetupSave` 新增：

```python
monitor_frequency: list[ScheduleCreate] = Field(default_factory=list)
```

数组项直接复用现有 `ScheduleCreate` 的校验与默认值：

```json
{
  "name": "每周一上午监测",
  "cron_expr": "0 9 * * mon",
  "timezone": "Asia/Shanghai",
  "enabled": true,
  "misfire_policy": "fire_once"
}
```

- `name`、`cron_expr`、`timezone` 的去空白校验，`enabled` 与
  `misfire_policy` 的默认值均沿用 `ScheduleCreate`。
- 在 `MonitorSetupSave` 对数组补充校验：去空白后的 `name` 在同一数组内不得
  重复。重复时使用现有参数校验响应（`code=422`）。
- Cron 语法与时区有效性继续由调度服务的 `validate_cron_expr`、`get_zoneinfo`
  校验；发生错误时分别沿用 `40050`、`40051`。

### 4.2 `PUT /projects/{project_id}/monitor-setup`

请求示例：

```json
{
  "brand": {"brand_name": "宋城演艺", "brand_words": ["宋城"]},
  "selected_platform_codes": ["qwen"],
  "monitor_frequency": [
    {
      "name": "每周一上午监测",
      "cron_expr": "0 9 * * mon",
      "timezone": "Asia/Shanghai",
      "enabled": true,
      "misfire_policy": "fire_once"
    },
    {
      "name": "每周四上午监测",
      "cron_expr": "0 9 * * thu",
      "timezone": "Asia/Shanghai",
      "enabled": true,
      "misfire_policy": "fire_once"
    }
  ]
}
```

处理规则：

1. 字段未传或值为 `[]`：跳过调度读取与写入；既有调度保持不变。
2. 数组非空：先完整校验所有项，再读取该项目全部 `is_deleted=false` 的调度。
3. 将输入与现有记录都规约为 `(name, cron_expr, timezone, enabled,
   misfire_policy)`，按 `name` 排序后比较。`id`、`next_run_at`、
   `last_run_at`、创建/更新时间与数组顺序均不参与比较。
4. 相等：不创建、更新、软删除或刷新任何调度行。
5. 不相等：在本次 monitor-setup 事务内软删除并禁用全部旧有效行，flush 后按输入
   数组创建全部新行；每条新行计算自己的 `next_run_at`。

频次变化是调度控制配置，不纳入 `PromptSet.schema_fingerprint`，不得导致问题集
版本滚动或激活。

### 4.3 `GET /projects/{project_id}/monitor-setup`

响应新增 `monitor_frequency`，为该项目全部有效调度的静态配置数组：

```json
{
  "monitor_frequency": [
    {
      "name": "每周一上午监测",
      "cron_expr": "0 9 * * mon",
      "timezone": "Asia/Shanghai",
      "enabled": true,
      "misfire_policy": "fire_once"
    }
  ]
}
```

- 固定按 `name ASC, id ASC` 返回，以保证前端回填与测试稳定。
- 不返回 `id`、`next_run_at`、`last_run_at` 等运行态字段；这些信息继续由现有调度
  查询接口获取。
- 无有效调度的历史项目返回 `[]`。随后原样 PUT `[]` 仍是不修改语义，不会清空或
  新建调度。

### 4.4 项目创建入口

`POST /projects:setup` 的 `ProjectSetupCreate` 增加跨字段校验：

```python
if not self.monitor_setup.monitor_frequency:
    raise ValueError("创建项目必须至少配置一条监测频次")
```

因此 `monitor_frequency` 缺失、`null` 或 `[]` 都在请求校验阶段返回统一
`code=422`，不会进入项目落库逻辑。项目创建成功后，`ProjectSetupOut.monitor_setup`
经 GET 回填，包含已保存的频次数组。

`POST /projects` 保留路由以便显式反馈迁移指引，但不再调用创建服务，统一返回：

```json
{
  "code": 40058,
  "message": "创建项目请使用 POST /projects:setup 并提供 monitor_setup.monitor_frequency",
  "data": {}
}
```

`40058` 在当前监测域错误码中未被占用。该拒绝发生在写库前；保留
`ProjectCreate` 作为 `ProjectSetupCreate.project` 的嵌套模型，不改变其字段契约。

## 5. 服务与事务设计

### 5.1 monitor-setup 编排

`services/monitor_setup.py::persist_monitor_setup` 继续负责品牌、竞品、关键词、
问题集与项目采集开关的持久化。在完成既有参数规范化后：

- 当 `payload.monitor_frequency` 非空时，调用
  `schedule_service.reconcile_project_schedules(db, project.id, payload.monitor_frequency)`；
- 当其为空数组时，不调用调度服务；
- 调度服务不得自行提交事务，由 `save_monitor_setup` 或 `setup_project` 的现有
  外层 `commit` / `rollback` 统一处理。

这样 `POST /projects:setup` 在项目 flush 后经 `persist_monitor_setup` 创建频次，
并与 PromptSet 激活、`run_after_create` 前置校验处于同一数据库事务。移除
`projects.create_project` 与 `projects.setup_project` 对
`ensure_default_project_schedules` 的调用，不再有默认调度旁路。

`get_monitor_setup` 调用调度服务的全量读取 helper，并把序列化结果写入
`monitor_frequency`。为避免 `projects`、`monitor_setup`、`schedules` 的导入环，
调度服务在 `persist_monitor_setup` 内按需导入，或将只读/编排 helper 放在没有
反向依赖的模块；实现不得新增 `geo_monitoring` 内的反向分层依赖。

### 5.2 调度服务复用与新增内部能力

在 `services/schedules.py` 提炼不提交事务的内部操作，供“单条 CRUD”与“整组替换”
共同使用：

- 校验频次项并计算 `next_run_at`；
- 根据 `ScheduleCreate` 构建并 `db.add()` 一个 `MonitorSchedule`；
- 软删除并禁用一个调度；
- 无分页读取项目全部有效调度；
- 序列化静态频次字段；
- 比较静态频次集合；
- `reconcile_project_schedules`：完成非空完整集合的幂等比较与原子替换。

既有 `create_schedule`、`delete_schedule` 保留对外签名与各自提交行为，改为调用
上述内部能力；`update_schedule` 仍保留按单条更新、Cron/时区变化时重算
`next_run_at` 的现有语义。`ensure_default_project_schedules` 与
`DEFAULT_PROJECT_SCHEDULES`、`DEFAULT_PROJECT_SCHEDULE_TIMEZONE` 整体删除。

`reconcile_project_schedules` 的顺序必须是：

1. 校验数组全部元素、检查项目可用性，并读取当前有效行；
2. 若静态集合相等，返回“未变”且不写库；
3. 标记全部当前有效行 `is_deleted=true`、`deleted_at=now_store()`、
   `enabled=false`；
4. 执行 `db.flush()`；
5. 创建输入数组对应的全部新行并再次 flush，交由调用方提交。

任何步骤发生 `BusinessException` 或唯一键竞争冲突时，外层已有 rollback 语义将同时
回滚 monitor-setup、PromptSet 和调度变更；唯一键冲突需转换为现有同名调度错误
`40904`，不得泄露 `IntegrityError` 或返回 500。

### 5.3 软删除与同名重建约束

现有普通唯一索引 `uq_geo_monitor_schedule_project_name(project_id, name)` 会让
“软删除旧行后新建同名行”失败。直接物理删除又会因
`geo_monitor_schedule_execution_log.schedule_id` 的级联外键丢失调度执行历史，
不符合本次替换的审计要求。

因此新增 Alembic 迁移，执行：

1. 删除现有普通唯一索引 `uq_geo_monitor_schedule_project_name`；
2. 用相同名称建立“仅有效行唯一”的部分唯一索引 `(project_id, name)`：
   PostgreSQL 条件为 `is_deleted = false`，SQLite 测试条件为 `is_deleted = 0`；
3. `downgrade` 只在确认不存在同项目、同名称的多条历史软删除行时恢复普通唯一索引；
   否则显式失败并提示先处置历史数据，避免静默丢失记录。

模型 `MonitorSchedule.__table_args__` 与迁移必须使用相同索引名及 PostgreSQL /
SQLite 方言条件。该约束保证每项目只存在一条同名有效调度，同时允许旧行保留执行
日志、新行使用相同名称。

## 6. 兼容性与异常处理

- **已有项目：** 继续调度已有有效行；GET 返回完整数组。只有 PUT 带非空数组才会
  替换，不进行后台批量改写。
- **空数组回填：** 历史项目无有效调度时，GET 的 `[]` 被 PUT 原样提交不会改变状态，
  符合“空数组表示不修改”。
- **同内容重放：** 即使输入数组顺序变化，也不重置 `next_run_at`、不软删除旧行、
  不产生新调度 ID。
- **非法项：** 空白/重复名称通过 Pydantic 返回 `422`；非法 Cron/时区返回
  `40050` / `40051`；任一项失败不会部分替换。
- **无频次新建：** `POST /projects:setup` 返回 `422`；`POST /projects` 返回
  `40058`；两者均不创建项目。
- **运行中项目：** 频次替换不取消已创建或运行中的 Run。调度器下次同步时只读取新
  的有效且启用行，旧行因软删除/禁用不再触发。
- **租户与鉴权：** 延续 `require_active_project`、既有调度读取与项目访问边界，不
  增加新入口或绕过 tenant access。

## 7. 文件影响与实施边界

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_monitoring/schemas.py` | `monitor_frequency` 数组、重复名称校验、`ProjectSetupCreate` 的非空跨字段校验。 |
| `backend/app/geo_monitoring/services/monitor_setup.py` | 保存时编排非空频次数组；GET 回填静态频次数组。 |
| `backend/app/geo_monitoring/services/schedules.py` | 删除默认调度逻辑，提炼无提交 helper，实现集合比对/替换，并保持单条 CRUD 行为。 |
| `backend/app/geo_monitoring/services/projects.py` | 移除默认调度调用；一步创建改由 monitor-setup 频次编排。 |
| `backend/app/geo_monitoring/api/projects.py` | `POST /projects` 返回 `40058`，不落库。 |
| `backend/app/geo_monitoring/models.py` | 将调度名称约束声明改为有效行部分唯一索引。 |
| `backend/alembic/versions/20260810_0039-geo_monitoring_0039_schedule_active_name_index.py` | 替换普通唯一索引为有效行部分唯一索引（合并 origin/test 后 `geo_monitoring_0038` 已被统一 LLM 失败日志迁移占用，本迁移顺延为 0039）。 |
| `backend/tests/geo_monitoring/test_monitor_setup.py` | monitor-setup 多频次、幂等和回滚测试。 |
| `backend/tests/geo_monitoring/test_project_setup_api.py` | 一步创建频次必填、无默认调度和多条创建测试。 |
| `backend/tests/geo_monitoring/test_projects.py` | 直接创建拒绝测试，移除默认调度断言。 |
| 依赖 `POST /projects` 的公共/端到端测试夹具 | 改为直接构造测试项目或使用携带完整 setup 的工厂，避免以已弃用入口建立测试前置数据。 |
| `docs/change-notes/monitor-frequency-array.md` | 实现阶段记录契约、原型、迁移、测试和运行/部署影响。 |

功能分支不直接修改 `docs/API接口文档.md` 与
`docs/原型功能_API映射整合精简版.md`；在 `test` 或指定集成分支依据 change-note
同步其中关于 `POST /projects`、monitor-setup 与默认周调度的描述。

## 8. 测试策略

本改造属于可观察业务行为变化，实施时按 Red-Green TDD 执行。最小覆盖如下：

1. **Schema：** 频次数组项的默认值、名称去空白、重复名称 `422`；项目 setup 的
   缺失、`null`、`[]` 都返回 `422`。
2. **一步创建：** 非空两项数组创建项目后仅存在这两条调度，不再生成周一/周四默认行；
   `next_run_at` 已计算；频次随 setup 响应回填。
3. **直接创建拒绝：** `POST /projects` 返回 `40058`，项目总数不变。
4. **GET 回填：** 只返回全部有效行的五个静态字段，按名称稳定排序；历史无调度项目
   返回 `[]`。
5. **更新幂等：** 已有多条调度时以相同集合（含不同数组顺序）保存，行 ID、
   `next_run_at`、`updated_at` 均不变。
6. **更新替换：** 任一静态字段增加、删除或改变时，旧行均软删除且禁用，新集合全量
   创建；同名项可成功重建，旧执行日志仍关联旧 `schedule_id`。
7. **空值更新：** 字段缺失与 `[]` 分别保存，调度集合和审计字段均不变。
8. **原子失败：** 非空数组中任一 Cron/时区非法或插入遇到同名竞争时，品牌/平台/
   PromptSet 与全部调度均回滚，不留下部分新行或已软删除旧行。
9. **回归：** 现有单条调度 CRUD、触发、跳过运行中 Run 和 scheduler 同步测试继续
   通过；受 `POST /projects` 影响的测试夹具改用明确的测试建模方式。
10. **迁移：** `alembic heads` 保持单 head；`upgrade head --sql` 能生成删除普通
    唯一索引和创建 PostgreSQL 有效行部分唯一索引的 SQL；SQLite 测试建表使用对应
    `sqlite_where` 条件。

## 9. 验收标准

- 新项目只能通过 `POST /projects:setup` 建立，且至少拥有一条来自
  `monitor_frequency` 的调度；系统不再生成默认周一、周四调度。
- monitor-setup GET/PUT 对多频次数组可往返；空数组/缺失字段在更新时不改变调度。
- 相同非空集合的重复保存零调度写入；不同集合在一个事务中完整替换。
- 同名调度可在软删除后重建，调度执行日志不被物理删除。
- Cron、时区、名称唯一性、异常码、事务回滚和租户边界符合现有契约。
- 相关 TDD 用例、调度回归、Alembic SQL 验证、`git diff --check` 与 CodeGraph
  同步（实施修改源码后）均通过；功能分支 change-note 完整且无敏感信息。
