# 核心结果监控计数口径修复（每日缺口归属 / 未知任务去重）

日期：2026-11-20

## 契约与口径变化

本次只修复监控聚合口径，不新增或修改业务 API 响应，不改变数据库结构、业务状态机、任务执行、重试或幂等语义，也不回填历史记录。

### 每日 Run：历史关联缺口不再跨日累计

`geo_daily_run_unknown{window,reason="missing_planned_time"}` 和每日 Run 综合结论的口径修正为：

- Run 查询窗口仍向目标日两侧扩展 `OBSERVABILITY_DAILY_RUN_LOOKBACK_HOURS`，用于发现“计划触发日在目标日、Run 次日凌晨才创建”的合法任务；
- 每个 Run 先计算归属日：有可靠计划时间按计划触发日，缺少计划关联的历史计划 Run 按创建日保守归属并保留 unknown，手动 Run 按创建日；
- 只有归属日等于目标统计日时，才把该 Run 计入该窗口，并累计其 `missing_planned_time` 缺口；
- 昨天或更早的缺口只保留在对应日期，不再进入今天；今天自身的缺口仍计入今天，不通过清零 unknown 让面板变绿；
- 时间窗口继续使用 `Asia/Shanghai` 自然日并换算回 UTC，区间左闭右开。

因此，当今天全部计划 Run 关联完整且 completed、只有其他日期存在历史缺口时，今天允许输出 `all_completed`；今天自身存在关联缺口时仍为 anomaly/unknown，不会显示全部完成。

### 定时任务：未知任务数按任务去重

- `geo_schedule_unknown_tasks` 的单位改为**当前启用且未删除的 `schedule_id` 去重任务数**。同一任务有多次未知执行、多个未知原因，或最近一次为 unknown 但原因计数字典为空，都只增加 1。
- `geo_schedule_task_unknown{task_type,schedule_id,reason}` 保持原有用途，单位明确为**未知证据条次**；同一任务可累计多条。其值不是任务数，也不是按执行 ID 去重的“未知执行次数”。
- 快照 summary 新增 `unknown_evidence_records`，保留修复前“未知证据条次总和”的信息；`unknown_tasks` 改为去重任务数。
- 查询截断、调度配置非法等全局证据不完整仍通过 `evidence_complete=0` 表达，不把一个全局标记直接折算成全部任务未知。
- 停用/删除任务不进入任务集合，未知任务数不会超过当前启用未删除任务数。

## 兼容性

- 指标名称不变；`geo_schedule_unknown_tasks` 的**数值含义发生变化**（从证据条次改为去重任务数）。依赖该指标的看板/告警必须按新单位解释。
- `geo_schedule_task_unknown` 名称和数值含义不变，仅 HELP 文本明确为证据条次。
- 按任务 ID 去重的 Grafana 备用查询继续有效；核心仪表盘仍为 8 个面板，只在面板 8 增加全局任务数一致性行。
- 若生产 Prometheus 配置曾因旧口径临时移除 `geo_schedule_unknown_tasks`，升级后需增量加回保留名单；不要整份覆盖现网配置。
- 无 Alembic 迁移；历史执行日志/报告/分析关联不补造，历史缺口继续显示 unknown。

## 原型与前端影响

业务 API 和前端页面无变化。监控中心只更新 `geo-test-core-monitoring` 面板 8 的查询和说明，不新增重复面板。

## 测试

新增回归覆盖：

- 今天全部计划 Run 关联完整且 completed、昨天存在无计划关联 Run：今天 `missing_planned_time=0` 且 `all_completed`，昨天保留缺口；
- 今天自身存在无计划关联的计划 Run：保留 unknown，结果不为 `all_completed`；
- 上海 23:55 计划、次日 00:05 创建 Run：仍归属计划触发日；
- UTC 11-19 16:00 = 上海 11-20 00:00 计入当天；窗口左闭右开，结束边界进入下一日；
- planned Run 的 partial_success、分析 skipped 不计入 completed，阶段完成数和状态分布保持正确；
- 同一任务两次未知执行：未知任务数 1、未知证据条次 2；
- 同一任务多个未知原因：未知任务数仍为 1；
- 两个任务分别有未知证据：未知任务数 2；停用/删除任务不计入；未知任务数不超过启用未删除任务数；
- 最近一次 completed 但回看期有未知证据：最新状态保持 completed，未知任务数仍包含该任务；
- 最近一次 unknown 但原因字典为空：仍计 1 个未知任务；
- 无未知任务为 0；全局查询截断只置 `evidence_complete=0`，不把全部任务计为未知；
- state exporter：`geo_schedule_unknown_tasks` 导出任务数，`geo_schedule_task_unknown` 保留证据条次，HELP 单位明确。

本地验证：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\observability\test_core_results.py backend\tests\observability\test_state_exporter.py --basetemp .pytest-tmp-core-results-fix
```

Prometheus/Grafana 材料继续执行 JSON/YAML 解析、`promtool check config`、`promtool check rules`、`promtool test rules`。

## 生命周期、README、配置与部署影响

- 无需数据库迁移；业务状态、存储时区和历史数据保持不变。
- 需要发布包含本次修复的 `state-exporter` 镜像；只 reload Prometheus 不会改变旧 exporter 的计算结果。
- Prometheus 增量更新：确认 `geo_schedule_unknown_tasks` 在 `metric_relabel_configs` 保留名单；若现网曾移除，只加回该名称。
- Grafana 增量更新：更新 `geo-test-core-monitoring` 面板 8，增加 `geo_schedule_unknown_tasks` 一致性行；保留按任务 ID 去重的备用查询。
- 已同步更新 `docs/geo-monitor/observability/核心业务结果监控规格与实施计划.md`、`应用内部可观测性设计.md`、`接入与部署说明.md`。
- 本次未连接生产机/监控机，未重启远程容器，未执行真实采集/LLM 调用。
