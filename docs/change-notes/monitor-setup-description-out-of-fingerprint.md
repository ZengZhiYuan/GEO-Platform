# 监测设置：description 退出定义指纹 + 比较侧按当前状态重建指纹

> 日期：2026-08-31
>
> 范围：`definition_fingerprint` 计算口径移除目标品牌 `description`；
> `PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 的 `definition_changed`
> 判定改为「候选 vs 当前库内状态重建指纹」；`geo_monitoring_0058` 一次性数据迁移
> 刷新 active PromptSet 存储指纹。

## 背景

品牌知识库 `PUT /api/geo-generate/projects/{project_id}/brand-kb/profile` 直接修改
目标品牌行的 `brand_name` / `description`，但不走监测侧版本同步（不重算指纹、不
同步 `target_scope_version`、不失效缓存），成为设计 6.4「不能产生旁路」的旁路写入。
此后 active PromptSet 上**存储的指纹**与实际定义状态不一致，语义差异保存把任意
保存（含仅新增竞品）误判为定义变化而换版（产生问题完全相同的空版本）。

产品决策：品牌知识库维护的 `description` 属生成域素材，**不属于监测定义**——
任何路径（品牌知识库、monitor-setup、直接写入口）的 description 变化都不触发换版。

## 契约与行为

`GET` / `PUT monitor-setup` 请求与响应形状均不变。行为变化：

- **`description` 退出 `definition_fingerprint` 计算**：目标品牌 description 不再
  是 Prompt 定义指纹输入；修改 description（任何路径）不再导致换版，字段仍可
  正常持久化（`target_changed` 仍按原始值比较并写库）；
- **`definition_changed` 判定改为按当前库内状态重建**：`_load_monitor_setup_state`
  不再信任 active 集存储的指纹，始终用 `_rebuild_definition_fingerprint` 按当前
  平台 / 目标品牌 / 核心词 / 问题重建后与候选比较。存储指纹降级为审计值，任何
  旁路写入（含品牌知识库改 name/description）都不会让过期指纹触发误换版；
- 真实定义变化（问题、核心词、平台、brand_words、brand_name、official_domain
  与库内状态不一致）仍创建新 PromptSet 并归档旧版本；
- `monitor_setup persisted` 日志的 `old_fingerprint_prefix` 现为重建值（不再是
  存储值前缀）。

## 数据迁移

`geo_monitoring_0058` 为一次性数据迁移（`down_revision = geo_monitoring_0057`，
纯数据刷新，不加列/表，离线 `--sql` 不支持——指纹在 Python 端重算）：

- 只刷新 `status='active' AND is_deleted=false` 的 PromptSet：按当前库内状态
  （新口径，不含 description）重算 `definition_fingerprint`；archived 集保留原值
  作历史审计（仅 active 被运行时比较路径读取）；
- 无目标品牌的项目保持 NULL（与运行时 `_rebuild_definition_fingerprint` 同口径）；
- 幂等：重复执行零语义变化；不提供自动 downgrade，回退须恢复发布前备份；
- 需要 0058 的原因：`roll_prompt_definition_from_current_state`（Brand/别名/核心词
  直接写入口）与 `activate_prompt_definition_if_changed` 仍以存储指纹为参照，旧
  口径存储值（含 description）与新计算永不相等，会让直接写入口首次调用误造空版本；
- 部署顺序建议：先执行迁移再上线新代码（或启动时 `upgrade head` 先于流量接管）。

## 原型与前端影响

无 API 形状变化，无页面覆盖变化。监测设置页中品牌 description 仍可编辑保存，
只是不再影响问题集版本。

## 测试

- `backend/tests/geo_monitoring/test_monitor_setup.py`：新增「存储指纹过期 + 忠实
  快照 + 新增竞品不换版」「仅 description 变化不换版但字段持久化」「过期存储指纹
  + 全量重放 no-op」；
- `backend/tests/geo_monitoring/test_project_configuration.py`：指纹单测反转
  `test_target_description_change_does_not_change_fingerprint`（description 变化
  指纹不变）；
- `backend/tests/geo_monitoring/test_fingerprint_refresh_migration.py`：0058 契约
  测试（active 刷新为新口径且与运行时计算同口径、不同 description 刷新同指纹、
  archived 保留、无目标品牌保持 NULL、幂等、downgrade 拒绝）；
- 既有 113 条 monitor-setup / project-configuration 用例保持通过。

## 验证与发布

生产前备份数据库；`alembic upgrade head`（先 0057 后 0058）后启动应用。上线后验证：
对曾出现「仅竞品保存换版」的项目，再次仅竞品保存不再新增 PromptSet 行，且存储
指纹保持 0058 刷新值不变。

生命周期影响：无任务创建路径变化；README / 配置影响：无新增环境变量或配置。
