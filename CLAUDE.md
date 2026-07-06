# CLAUDE.md

Claude Code 项目入口文件。

Claude Code 读取 `CLAUDE.md`，不会自动读取 `.cursor/rules/*.mdc`。本文件只负责把仓库共享规则和仍有效的 Cursor 规则显式加载到 Claude Code 上下文；项目规则正文继续以 `AGENTS.md` 为准，避免维护两份长文档。

@AGENTS.md

## Claude Code Rule Bridge

以下导入用于让 Claude Code 继续遵守当前阶段仍有效的 `.cursor/rules` 工作流。项目流程变更时，优先更新 `AGENTS.md` 和对应规则文件，再同步这里的导入列表。

@.cursor/rules/cursor-api-gap-tasks.mdc

@.cursor/rules/cursor-molizhishu-tasks.mdc

@.cursor/rules/cursor-production-readiness-tasks.mdc

@.cursor/rules/superpowers-dev-workflow.mdc

@.cursor/rules/code-review-workflow.mdc

## Archived Rules

`.cursor/rules/mvp-v2-backend-tasks.mdc` 是历史归档规则，启动时故意不导入；仅当用户明确要求追溯 MVP V2 历史背景、核对旧任务或审计已完成工作时，再局部读取。

## Maintenance

- `AGENTS.md` 是跨 Agent 共享规则的唯一正文来源。
- 本文件只放 Claude Code 专用加载说明和 `@` 导入。
- 不要把 `AGENTS.md` 全文复制到这里，避免规则漂移。
