# monitor-setup 多频次调度配置

## 契约变化

- `MonitorSetupSave` 新增字段 `monitor_frequency`：`list[ScheduleCreate]`，即监测频次调度数组，缺省为 `[]`。
- `PUT /projects/{project_id}/monitor-setup`：
  - 字段缺失或 `[]` = **不修改调度**（保留现有调度集合）；
  - 非空数组 = 项目的**完整调度集合**，与现有集合按静态字段比较后事务式替换。
- 集合比较忽略数组顺序、ID、运行时状态与审计字段，仅比较 `name`、`cron_expr`、`timezone`、`enabled`、`misfire_policy` 五个静态字段。
- 集合不同 → 同一事务内软删除并禁用全部旧有效调度，flush 后创建全部新调度；集合相同 → 零调度写入（调度行 ID、`next_run_at`、`updated_at` 均不变）。
- `GET /projects/{project_id}/monitor-setup` 与 `POST /projects:setup` 响应新增 `monitor_frequency` 数组，仅含五个静态字段，按 `name ASC, id ASC` 排序。
- `POST /projects:setup`：`monitor_setup.monitor_frequency` 必须为非空数组；缺失、`null` 或 `[]` 返回 `code=422` 且不创建项目。数组内调度名称（strip 后）不能重复，否则 `code=422`。
- `POST /projects`（普通创建入口）不再创建项目，统一返回：
  `{"code": 40058, "message": "创建项目请使用 POST /projects:setup 并提供 monitor_setup.monitor_frequency", "data": {}}`。
- 非法 cron 表达式或时区返回 `code=40050`；频次变化不进入 PromptSet `schema_fingerprint`，不会触发 PromptSet 版本滚动或激活。

## 行为与兼容性

- 移除默认「默认周一零点监测」「默认周四零点监测」两条调度及其全部创建路径（`ensure_default_project_schedules` 已删除）；新项目只落用户提交的频次，老项目现有调度不受影响。
- 频次替换采用软删除（`is_deleted=True`、`deleted_at` 落库、`enabled=False`），保留历史调度行与执行日志，不做物理删除；同名重建依赖有效行部分唯一索引。
- 调度器运行生命周期不变：按有效调度行触发、`next_run_at` 于创建/替换时按 cron 与时区计算落库；调度触发类行为（暂停、立即触发、执行日志、运行中跳过、单条 CRUD）均无变化。
- 历史项目不迁移：存量调度行原样保留，首次保存带 `monitor_frequency` 的 monitor-setup 时才按数组整体替换。
- `POST /projects:setup` 的事务边界保持：平台校验、Cron/时区校验或 run 前置校验失败时，同一回滚同时撤销新项目与新调度。
- 参数校验失败响应保持统一契约：HTTP 200，body `code=422`（此前 Pydantic 校验器 `ValueError` 无法序列化的缺陷已修复）。

## 数据库迁移

- 新迁移 `geo_monitoring_0039`（`20260810_0039-geo_monitoring_0039_schedule_active_name_index.py`）：
  - 将 `geo_monitor_schedule(project_id, name)` 全量唯一约束替换为**仅作用于有效行**的部分唯一索引 `uq_geo_monitor_schedule_project_name`（PostgreSQL `WHERE is_deleted = false`，SQLite `WHERE is_deleted = 0`）。
  - downgrade 会先检查软删除行中是否存在重复 `(project_id, name)` 分组；存在则拒绝回滚（防止重建全量唯一索引失败），否则删除部分唯一索引并重建原唯一约束。
- 迁移编号说明：合并 origin/test 后统一 LLM 失败日志迁移已占用 `geo_monitoring_0038`，本迁移顺延为 `geo_monitoring_0039`（`down_revision = geo_monitoring_0038`）。
- `alembic heads` 唯一 head 为 `geo_monitoring_0039`。

## 原型影响

- 原型「项目监测设置」页：频次从固定两条默认调度改为用户可维护的数组；monitor-setup 表单可增删改多条频次（名称、cron 表达式、时区、启用开关、misfire 策略），保存语义为整体替换。
- 原型「创建项目」页：频次为必填项（至少一条），普通创建入口不可用。
- 总 API 文档（`docs/API接口文档.md`）与原型映射（`docs/原型功能_API映射整合精简版.md`）只能在集成分支同步，本功能分支不修改。

## 测试与验证

- `backend/tests/scheduler/test_schedules_service.py`：集合无序幂等（零写入）、替换（软删除+新建）、全量预校验（任一非法先拒绝）、同名软删除后重建、静态字段列表与排序。
- `backend/tests/geo_monitoring/test_monitor_setup.py`：PUT 无序幂等、GET 五字段回填与排序、缺失/`[]` 不变、同 Cron 替换软删除/禁用旧行且 ID 不同、非法 Cron 全量回滚（品牌/PromptSet/调度行均不变）、PromptSet 不滚动。
- `backend/tests/geo_monitoring/test_project_setup_api.py`：setup 必填频次（缺失/`null`/`[]` → 422 且不建项目）、重名拒绝、提交频次落库（含默认时区/misfire 回填与 `enabled=False` 透传）。
- `backend/tests/geo_monitoring/test_projects.py`：普通 `POST /projects` 返回 40058 且不建项目；全部测试夹具已改为直接种子项目，不再经由被禁用的创建入口。
- 回归覆盖：`pytest backend/tests/geo_monitoring`（含 `test_security.py`、e2e、`geo_generate/test_asset_api.py` 等受夹具影响的模块）与 `pytest backend/tests/scheduler`。

## 生命周期、README、配置与部署影响

- 调度器运行生命周期（`docs/采集任务生命周期说明.md` 相关部分）：语义不变，仅创建路径由默认两条改为用户数组；触发、跳过、执行日志口径无变化。
- README、`.env.example`、Docker 与部署参数：**无需任何新增配置**；数据库结构变化由 Alembic 迁移在发布流程中执行，生产升级先备份数据库与报告目录。
- 无前端改动：前端依赖的接口契约变化通过上述响应字段演进，由前端侧任务跟进。
