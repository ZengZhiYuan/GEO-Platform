# 作品引用追踪远程对齐与提交就绪实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在完整保留当前后端改动的前提下，对齐远程 `dev-feat/fqm-work_citation_tracking`，解决冲突并给出是否可以提交远程分支的证据化结论。

**Architecture:** 以当前分支和工作树为唯一待交付范围，先建立 Git 可恢复备份，再获取远程提交并比较提交图、迁移链和文件重叠。若远程前进，则在干净工作树上快进并恢复本地改动；冲突按“已发布迁移身份不可改写、后端事实优先、前端零改动”处理。最后运行作品专项、GEO 生成域、PostgreSQL 迁移、静态与文档门禁。

**Tech Stack:** Git worktree、FastAPI、SQLAlchemy 2.0、Alembic、PostgreSQL、Pytest、Ruff、OpenAPI。

## Global Constraints

- 保留全部当前用户改动；不得使用 `git reset --hard`、`git checkout --` 或 `git restore`。
- 不创建、切换、提交、推送或合并分支，除非用户后续明确授权。
- 交付范围只含后端、数据库迁移、测试、部署配置和文档；`frontend/` 必须保持零内容差异。
- 已发布 `geo_monitoring_0037` 身份不可改写；作品引用迁移为 `0038/0039`。
- 生产总开关默认关闭，历史回填和容量验收不是本轮自动执行范围。

---

### Task 1: 建立可恢复基线并获取远程状态

**Files:**
- Modify: none
- Verify: Git branch、status、worktree、remote refs

**Interfaces:**
- Consumes: 当前 `dev-feat/fqm-work_citation_tracking` 工作树
- Produces: 可恢复 stash、最新 `origin/dev-feat/fqm-work_citation_tracking` 引用和 ahead/behind 结果

- [x] 记录当前分支、HEAD、工作树清单和前端零差异状态。
- [x] 使用包含未跟踪文件的 Git stash 建立可恢复备份，并核对 stash 条目存在。
- [x] 获取远程分支，计算本地与远程 ahead/behind 和共同祖先。
- [x] 若远程未前进，直接恢复 stash；若远程前进，仅执行安全快进后恢复 stash。

### Task 2: 解决重叠和迁移冲突

**Files:**
- Modify: only files reported by stash apply or remote overlap
- Test: `backend/tests/test_migration_baseline.py`

**Interfaces:**
- Consumes: 远程最新提交和恢复后的本地改动
- Produces: 无 unmerged path、单一 Alembic head、前端零差异的工作树

- [x] 检查 `git diff --name-only --diff-filter=U` 和 stash 恢复输出。
- [x] 对每个冲突比较 base/remote/local，保留远程非冲突变化并重放本轮后端契约（本轮无文本冲突）。
- [x] 核对 `0037=PromptSet`、`0038=作品结构`、`0039=并发索引`，禁止重复 revision。
- [x] 运行迁移基线测试和 Alembic heads/离线 SQL（纳入 Task 4 统一验证）。

### Task 3: 确认功能边界与额外扩充

**Files:**
- Modify: `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/REMEDIATION.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: relevant SPEC/PLAN/API/交接文档 only when current facts changed

**Interfaces:**
- Consumes: 对齐后的实际代码、测试和迁移
- Produces: 产品范围、后端职责、延期项和发布门禁的单一文档结论

- [x] 逐项核对九个作品引用 API、引用事实来源、链接检查、导入导出、异步投递和租户边界。
- [x] 将必要可靠性扩充与产品范围扩充分开，确认未引入新页面、新事实源、模糊匹配或生产自动启用。
- [x] 更新审核整改记录和功能变更记录，写明远程对齐结果与提交边界。
- [x] 检查主题目录、SPEC/PLAN、内部链接、OpenAPI 和前端交接契约。

### Task 4: 提交就绪验证

**Files:**
- Modify: none
- Test: citation、geo_generate、migration、security/scheduler/observability suites

**Interfaces:**
- Consumes: 最终对齐工作树
- Produces: 可提交或不可提交的 findings-first 结论

- [x] 运行作品引用及受影响模块专项测试。
- [x] 运行 GEO 生成域完整回归和 PostgreSQL 迁移往返。
- [x] 运行 Ruff、`git diff --check`、敏感信息、OpenAPI、文档链接和 stale migration 检查。
- [x] 确认本地 HEAD 与最新远程 HEAD 的 ahead/behind、无未合并路径、前端零差异。
- [x] 输出是否可以提交远程分支；若可以，列出提交范围、建议提交信息和仍需在生产启用前完成的外部验收。
