# 文档集成记录

本文件记录哪些 `docs/change-notes/<Task编号>-<short-topic>.md` 片段已经同步到总文档。

总文档包括：

- `docs/API接口文档.md`
- `docs/原型功能_API映射整合精简版.md`

## 使用规则

1. 功能分支提交自己的变更片段，不直接修改两个总文档。
2. `main` 集成阶段或指定文档集成分支根据已合入代码和变更片段更新两个总文档。
3. 总文档更新完成后，在下表追加一行记录；不需要回写每个 Task 片段。
4. 发布前检查所有已合入 Task 是否都已出现在本表中。

## 集成记录

| 集成日期 | Task | 变更片段 | 已同步总文档 | 集成提交 / 备注 |
| --- | --- | --- | --- | --- |
| 2026-07-07 | scheduler-default-project-schedules | `docs/change-notes/scheduler-default-project-schedules.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步默认周一/周四调度、运行中 Run 跳过规则与 `GET /projects/{project_id}/schedule-execution-logs` |
| 2026-07-07 | P0-2 | `docs/change-notes/P0-2-questions-grouped.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 同步 AI 生成监测问题 `limit` 新语义、1–10 上限、`groups` 响应与前端分组展示建议 |
| 2026-07-07 | agent-llm-retry-control | `docs/change-notes/agent-llm-retry-control.md` | `docs/API接口文档.md` | 同步 `AI_GENERATION_MAX_ATTEMPTS` 与前台 AI 生成辅助重试口径 |
| 2026-07-07 | pdf-dual-failure-font-chromium-fix | `docs/change-notes/pdf-dual-failure-font-chromium-fix.md` | `docs/API接口文档.md`；`docs/原型功能_API映射整合精简版.md` | 接口契约无变更；同步 PDF 运行说明为未显式配置 Chromium 路径时使用 Playwright headless shell |
| 2026-07-07 | report-storage-volume-permissions | `docs/change-notes/report-storage-volume-permissions.md` | 无总文档契约变更（已确认） | 报告生成接口路径、入参、响应与错误码不变；运行部署说明已在对应分支处理 |
| 2026-07-07 | prompt-library-sampling-test-isolation | `docs/change-notes/prompt-library-sampling-test-isolation.md` | 无总文档影响（test-only，已确认） | 仅测试隔离修复，不涉及接口、Schema、原型页面或字段口径 |
