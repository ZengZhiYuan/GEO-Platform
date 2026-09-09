# 周期报告：移除 1 期定时任务、二期仅周报

日期：2026-08-24（分支 dev-feat/zzy-report_template_V2）

## 变更摘要

1. 下线 1 期 structured「综合监测分析报告」的四个固定全项目定时任务：
   周一 02:00 周报、每月 1 日 03:00 月报、季度首月 1 日 04:00 季报、1 月 1 日 05:00 年报。
   删除 cron 注册、回调、`run_periodic_report_batch` actor 与 `run_periodic_report_batch_for_all_projects` 批量服务。
2. 二期 `competitive_periodic_v2`「品牌竞争分析报告」仅支持周报：
   - 订阅 Cron 仅注册周一 07:00（Asia/Shanghai）weekly；
   - 模板校验 `validate_template_for_report` 仅允许 weekly + pdf；
   - 订阅 API `report_type` 仅允许 `weekly`（monthly/quarterly 返回 422 或 40060）；
   - `geo_report_template_subscription` 模型 CheckConstraint 收紧为 `IN ('weekly')`（不生成 Alembic 迁移，存量库约束不变，代码层校验为实际拦截层）。

## 影响范围

- 契约变化：订阅 API `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` 的 `report_type` 参数仅接受 `weekly`；月报/季报不再自动或手动生成。
- 保留行为：手动 API `POST /projects/{project_id}/reports/periodic` 触发 structured 模板周/月/季/年生成不变；历史已生成 PDF（含月/季）全部保留不删除；二期渲染层月/季分支代码保留但不可达。
- 前端影响：当前前端未接入订阅 API；若后续存在月/季订阅入口需同步移除。本 change-note 取代
  `competitive-periodic-report-v2.md` 中「一期四个全项目周期任务…不变」的表述。

## 测试

- `pytest backend/tests/scheduler backend/tests/geo_monitoring/reports` 专项回归通过；
- 新增/调整用例：模板校验拒绝 monthly/quarterly、订阅 API 拒绝非 weekly、调度注册仅 weekly；
- 删除用例：1 期 cron 注册与触发、批量 actor/批量服务相关 11 项。

## 生命周期 / 部署影响

- 调度进程重启后生效（新代码不再注册 `periodic_report:*` 与 monthly/quarterly 订阅 job）；
- 无数据库迁移；存量 `geo_report_template_subscription` 中 monthly/quarterly 行（如有）不再触发生成。
