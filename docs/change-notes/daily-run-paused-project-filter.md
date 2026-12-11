# 每日采集/分析 Run 排除暂停项目

日期：2026-11-23

## 契约与统计口径

- `geo_daily_run_*` 的计划槽位与实际 Run 只纳入 `geo_monitor_project.monitoring_paused=false` 的项目。
- 筛选覆盖手动/计划 Run 的创建数、采集/分析/总完成数、状态分布、未完成原因和计划关联缺口。完成仍严格要求对应状态等于 `completed`。
- 暂停项目的启用调度不再计入每日 expected；正常 `project_paused` 跳过不再产生每日 missed。其他定时任务面板仍保留该调度及其 skipped 证据，周报和旧 `geo_business_*` 统计范围保持不变。
- today/yesterday 均按项目当前暂停标记筛选，不重建历史暂停时段。恢复后，窗口内已有 Run 和计划槽位重新纳入；全部暂停且无其他候选时结果为 `empty`。
- 筛选在 SQL 行数上限之前执行，暂停项目不会占用每日 Run、计划或关联日志的查询额度。关联日志仍保留已停用/软删调度，不依赖旧日志可能缺失的 scope 快照；正常项目的关联日志被截断时，输出 `logs_truncated` 和 `evidence_complete=0`，综合结果为 `unknown`。
- 指标名称、标签和业务 API 响应不变；无数据库迁移或历史数据回填。

## 原型与页面影响

Grafana 核心面板 6“每日采集/分析 Run 完成情况”的查询保持不变，说明增加项目筛选范围；业务前端页面无改动。

## 测试与验证

在 `backend/tests/observability/test_core_results.py` 增加 10 个回归实例，覆盖今天/昨天、手动/计划 Run、暂停跳过不计 missed、恢复监测重新纳入、暂停项目不占用 Run/调度/日志查询额度、正常项目日志截断保留 unknown、已停用/软删调度且旧日志缺少 scope 快照时仍保留跨午夜归属。行为修复先确认目标断言失败，再实施修复；既有兼容行为使用补测验证。

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\observability --basetemp .pytest-tmp/paused-project-filter
git diff --check
```

最终验证：完整 `backend/tests/observability` **100 passed**，包含上述 10 个新增实例；`git diff --check`、UTF-8/文档标题与本地链接检查、Grafana JSON 解析及“仅修改面板 6 说明”的比对均通过，CodeGraph status/sync/status 成功。完整目录中的本机 HTTP/异步测试需要沙箱外的回环连接权限；沙箱内端口拒绝和临时目录缺失的问题处理后，最终全目录通过。

## 生命周期、README、配置与部署影响

- [采集任务生命周期](../geo-monitor/采集任务生命周期说明.md)、[指标设计](../geo-monitor/observability/应用内部可观测性设计.md)、[核心结果规格](../geo-monitor/observability/核心业务结果监控规格与实施计划.md)、[接入与部署说明](../geo-monitor/observability/接入与部署说明.md) 与 [README](../../README.md) 同步描述当前筛选范围。
- 发布包含修复的 `state-exporter` 镜像后生效，项目标记变化由下一次成功刷新反映；只 reload Prometheus 无法改变旧 exporter 的计算结果。
- 指标抓取配置、PromQL、告警规则与环境变量不需要调整；Grafana 面板 6 仅更新说明。
- 不回填 Prometheus 已存储的历史样本；不改变采集、分析、取消、重试或任务执行语义。
- 本次不连接真实平台、不运行付费 smoke、不部署远程服务。
