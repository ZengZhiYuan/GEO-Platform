# 监测设置语义保存与历史 Run 目标范围适配

> 日期：2026-08-29
>
> 范围：`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 语义差异化保存、
> `geo_monitoring_0057` 历史 Run 目标范围重基线、数据大盘 `prompt_ids` 筛选契约。
>
> 关联设计：`docs/superpowers/specs/2026-08-29-monitor-setup-semantic-diff-design.md`

## 契约与行为

`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 的请求与响应形状保持不变。

保存链路重构为「锁定项目后读取规范化现状 → 构造无副作用候选快照 → 计算语义差异 →
按差异定向写入」：

- 相同规范化配置为完全 no-op：不更新任何业务表审计时间、不换 PromptSet、不换
  `target_scope_version`、不创建 Prompt 行，且不失效 analytics cache；平台集合按
  去重排序集合比较（仅交换平台数组顺序是语义 no-op，落库仍保留请求顺序）；
- 保存后输出结构化 info 日志（`monitor_setup persisted`：project_id、各 diff 布尔、
  旧 / 新指纹前 12 位、复用或新建的 PromptSet ID），竞品变化同时伴随定义变化时
  记录 `monitor_setup competitor change with definition change` warning（客户端
  序列化问题诊断信号，不阻止换版）；不记录 Prompt 原文、品牌隐私字段或凭证；
- 仅竞品新增、删除、恢复、改名、别名或启停变化：只更新竞品生命周期数据，active
  PromptSet、定义指纹、Prompt 行与 `target_scope_version` 全部不变；
- 目标品牌、平台、核心词或问题的真实语义变化：仍创建新 PromptSet 并归档旧版本；
- 定义已变化但未提交完整问题列表时，仍返回 `40022`，且拒绝发生在任何写入之前
  （计划阶段零写入）；
- `definition_fingerprint` 为空的历史 active PromptSet：先从当前持久化定义重建指纹
  后比较，相同保存不得以空指纹强制创建新版本；
- 完全 no-op 保存不再调用 `invalidate_project_scope_cache()`；竞品、定义或采集配置
  变化仍按原逻辑失效缓存。

## 历史数据迁移

`geo_monitoring_0057` 为一次性数据迁移（`down_revision = geo_monitoring_0056`，不新增
表或列，不修改运行时服务）：

- 只校准 active、未删除项目中可进入数据大盘（运行与分析终态、完整性 `passed`、
  已完成、事实架构 / 归一化 / 指标版本非空）且 `prompt_set_version` 等于该项目当前
  唯一 active、未删除 PromptSet 的 `version_no` 的 `legacy:*` Run；
- 唯一写入为 `geo_monitor_run.target_scope_version = geo_monitor_project.target_scope_version`
  （项目现有 `tsv_*`）；不修改 `prompt_set_version`、采集来源、归一化 / 指标 / 事实
  版本、Run 状态、Observation、PromptSet 或项目配置；
- 写入前整体预检：候选项目 active PromptSet 不唯一、`version_no` 为空或项目目标
  范围不是 `tsv_*` 时，任何项目的数据都不得改写（整体回滚）；
- 更新条件始终保留 `target_scope_version LIKE 'legacy:%'`，重复执行更新数为零；
- `tsv_` 前缀判定在线（Python `startswith`）与离线（PostgreSQL
  `starts_with(column, 'tsv_')`）均为字面匹配，不使用 `LIKE 'tsv_%'`（`_` 是
  LIKE 通配符，会放宽预检并错误校准 `tsvX...` 值）；
- 不提供自动 downgrade；回退须恢复发布前数据库备份并部署对应旧版本应用；
- 迁移不放宽运行时版本兼容判定（`ObservationScope._is_version_compatible()` 保持
  原样），也不修改 Prompt、Observation 或其他 Run 版本轴。

## 原型与前端影响

数据大盘 `prompt_ids` 语义不变：未传表示不按 Prompt 过滤；显式传空或非法 ID 表示
空范围；显式合法 ID 仍严格过滤。

- 用户未显式选择问题时，调用方必须省略 `prompt_ids`，禁止传递「当前 active
  PromptSet 的全部 Prompt ID」；
- 仅在用户主动选择具体问题时传 `prompt_ids`；
- PromptSet 换版后清空旧问题筛选并要求重新选择，不得将新 Prompt ID 自动映射到历史
  Prompt ID；
- 前端本地 diff 只可用于禁用「无改动保存」按钮或减少请求，不得替代后端语义比较。

当前仓库 `frontend/` 中不存在数据大盘 API 调用方（已审计 `dashboard/overview` /
`DashboardOverview`），本次未新增前端源文件。

## 测试

- `backend/tests/geo_monitoring/test_monitor_setup.py`：全量重复保存审计快照 no-op、
  仅竞品删除隔离、候选 / 差异单元测试、no-op 不失效缓存、空指纹 active 集复用；
- `backend/tests/geo_monitoring/test_dashboard_api.py`：未传 `prompt_ids` 读取兼容历史
  Prompt、显式传当前 Prompt ID 严格过滤为空；
- `backend/tests/geo_monitoring/test_history_target_scope_rebaseline_migration.py`：
  0057 SQLite 在线迁移候选 / 预检回滚 / 幂等 / downgrade 拒绝；
- `backend/tests/geo_monitoring/test_competitor_scope_migration_contract.py`：0056 迁移
  契约保持通过。

## 验证与发布

生产前备份数据库，在脱敏副本执行迁移预检，核对候选 / 更新数；生产实际执行顺序为：
备份 → 停止写入或保持应用未启动 → `alembic upgrade head`（先 `0056`、后 `0057`）→
启动应用。在线升级后对至少一个有迁移候选的项目验证 7 天与 30 天
`data_scope.run_ids` 覆盖迁移前的 eligible legacy Run、`excluded_incompatible_run_count`
下降，且不同 `prompt_set_version` 或其他版本轴不同的 Run 仍被隔离。

生命周期影响：无任务创建路径变化；README / 配置影响：无新增环境变量或配置。
