# Claude Code 执行提示词：作品引用导入去重与失败原因（当前会话内执行）

将以下内容完整粘贴到 Claude Code 中执行。

---

你负责在当前 Claude Code 会话内实现“作品引用数据上传调整”。用户已经明确选择当前会话内按实施计划串行执行的模式：不要派发子代理，不要建立 SDD 工作区、台账、task brief、实现报告或 review package，也不要等待独立 reviewer。你本人负责逐 Task 实现、TDD、自检、验证和交付。

## 1. 目标与事实来源

目标：完整实现作品引用 XLS/XLSX 上传的文件内 URL 去重、项目内已有 URL 跳过回传、文章标题取消长度限制，以及上传失败原因标准化。

按以下优先级判断事实：

1. 仓库根目录 AGENTS.md 和适用的嵌套 AGENTS.md；
2. 实施计划：docs/superpowers/plans/2026-08-18-work-citation-import-dedup.md；
3. 设计：docs/superpowers/specs/2026-08-18-work-citation-import-dedup-design.md；
4. 当前代码、自动化测试，以及计划点名的现行接口文档；
5. 历史文档仅作背景，不能覆盖当前代码、测试和已确认设计。

设计是语义裁决依据，实施计划是执行清单。实施前先批判性检查计划；发现无法按设计安全解决的关键冲突、缺少必要环境、反复失败的验证或不明确指令时，暂停并向用户报告证据与所需决定。不要用猜测替代明确需求。

## 2. 授权范围与禁止事项

本 Prompt 明确授权你：

- 在当前功能分支中按计划修改代码、测试、迁移、接口文档和 change-note；
- 使用项目虚拟环境运行测试、Alembic、静态检查和只读诊断；
- 在每个通过该 Task 验证的任务结束后创建有意义的本地 Git 提交；
- 连续执行 Task 1 到 Task 4，不在任务间询问是否继续。

本 Prompt 不授权你：

- 创建或切换分支、合并、rebase、push、创建 Pull Request；
- 访问或修改生产数据库、生产 Redis、生产 Nacos、真实 Provider、真实 LLM 或可能产生费用的外部服务；
- 使用 git reset --hard、git checkout --、git restore、git clean、递归删除或其他可能丢失改动的操作；
- 使用系统 Python、Conda 或其他项目环境执行后端命令；
- 降低断言、删除测试、吞掉异常、伪造测试结果，或复制现有作品创建/别名/投影写入逻辑；
- 在数据库长事务内调用外部 HTTP、Provider 或 LLM；
- 修改 docs/API接口文档.md 或 docs/原型功能_API映射整合精简版.md。

以下文件是本任务启动时的受保护输入：不得删除、还原、覆盖或纳入实现 Task 的提交，除非用户之后明确要求：

- docs/superpowers/specs/2026-08-18-work-citation-import-dedup-design.md
- docs/superpowers/plans/2026-08-18-work-citation-import-dedup.md
- docs/superpowers/plans/2026-08-18-work-citation-import-dedup-claude-code-prompt.md

任何其他启动前的未提交改动也视为用户输入。先记录并在每次提交前排除它们。

## 3. 必须使用的技能

开始前，完整读取并遵守：

1. superpowers:using-superpowers
2. superpowers:using-git-worktrees
3. superpowers:executing-plans
4. superpowers:test-driven-development
5. superpowers:verification-before-completion
6. 全部实现和验证结束后使用 superpowers:finishing-a-development-branch

遇到测试失败或其他非预期行为时，先加载 superpowers:systematic-debugging，完成根因分析后再修改代码。收到用户的代码审查意见并准备修改时，先加载 superpowers:receiving-code-review。

用户已明确选择 inline execution，即使环境支持子代理也不要改用 subagent-driven-development。

## 4. 启动检查

任何编辑前执行并记录：

~~~powershell
git branch --show-current
git status --short
git rev-parse --git-dir
git rev-parse --git-common-dir
git merge-base main HEAD
git rev-parse HEAD
Test-Path .\backend\.venv\Scripts\python.exe
Test-Path .\backend\.venv\Scripts\alembic.exe
~~~

然后：

1. 完整读取 AGENTS.md，并检查 CLAUDE.md 是否存在及其约束；
2. 用 using-git-worktrees 确认当前目录已经是隔离工作树，且当前分支不是 main 或 master；已在功能工作树时不创建或切换新工作树；
3. 检查 .codegraph：存在时，理解或定位代码必须先使用 CodeGraph；不存在时使用 rg，禁止初始化、删除或手工编辑索引；
4. 完整读取实施计划和设计，建立 Task 1 到 Task 4 的当前会话 todo；
5. 检查任务间的文件重叠、迁移 head、Schema 字段名、错误码/错误原因、API 响应模型、测试 fixture、文档边界和受保护文件；
6. 若 backend/.venv 缺失，先阅读 README 的本地环境准备方式。若准备环境需要下载依赖、访问外网或新增权限，停止并请求授权；绝不改用系统 Python。

所有后端命令只能使用：

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest ...
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini ...
~~~

## 5. 当前会话内的逐 Task 执行协议

对 Task 1 至 Task 4 逐一执行实施计划中的精确步骤：

1. 将当前 Task 标记为 in_progress；
2. 阅读该 Task 点名的代码、同模块测试、fixture 和接口文档；
3. 先添加或更新能证明目标行为缺失的失败测试；
4. 运行该测试，确认其因目标行为尚未实现而失败；
5. 只实现让该 Task 测试转绿的最小改动，复用已有 URL 规范化、作品创建、别名、链接检查和投影调度能力；
6. 运行该 Task 指定的专项测试、迁移或替代验证；
7. 自检计划覆盖、类型/响应契约、事务边界、错误处理、无关改动和敏感信息；
8. 检查 git diff 与 git status，只暂存本 Task 的允许文件，然后按计划中的提交信息创建本地提交；
9. 将 Task 标记为 completed，立即进入下一个 Task。

纯迁移、文档或配置步骤可按 AGENTS.md 使用风险匹配的替代验证，但不得跳过迁移 SQL、文档引用、diff 或敏感信息检查。

## 6. 固定任务顺序和验收要求

### Task 1：标题限制与迁移

- TrackedWorkCreateInput.title 移除 max_length=255，但保留 trim 和非空；
- TrackedWork.title 从 VARCHAR(255) 改为 TEXT；
- 创建迁移 20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py，down_revision 为 20260816_0045；
- SQLite 使用 batch_alter_table，PostgreSQL 使用 alter_column；
- downgrade 遇到任一标题超过 255 字符时显式失败，禁止截断；
- 添加超过 255 字符的手工批量创建测试和 OpenAPI 不含 maxLength 测试，先失败后通过；
- 运行实施计划指定的专项测试、alembic heads 和 upgrade head --sql，再提交。

### Task 2：导入物理行号与失败原因

- 引入 TrackedWorkImportRow(row_no, title, url)；
- XLS/XLSX 解析链保留 Excel 物理行号；
- 保留所有既有格式和安全校验；
- 每个预期 parser 错误都返回 field、reason、message，行级错误还返回 row_no；
- 使用计划指定的固定 reason 枚举，例如 empty_file、invalid_workbook、formula_not_allowed、invalid_header、required_url、required_title、empty_import；
- 标题模型校验和 URL 规范化延后到导入编排，让后出现的文件内重复项可先被跳过；
- 新增物理行号与 formula_not_allowed 响应测试，运行文件安全回归并提交。

### Task 3：导入去重、响应与并发恢复

- 仅 POST /works/import 改为“重复成功跳过”；POST /works/batch 对项目重复 URL 仍返回 HTTP 409、code 40944、reason duplicate_in_project；
- URL 去重必须复用 build_citation_url_match_key，并以 version、sha256、normalized_url 为键；
- 文件内保留首次 URL，后续项返回 duplicate_in_file、duplicate_of_row_no 和计划指定的中文消息；
- 查询同一 project_id 下未删除 TrackedWorkUrlAlias，包含 submitted、redirect、canonical 别名；库内重复返回 duplicate_in_project 和 existing_work_id；
- 复用 create_works 持久化真正需要新建的记录，禁止复制创建作品、别名、投影的写入代码；
- 添加并返回 TrackedWorkImportSkippedItem、unique_row_count、skipped_count、skipped_items；全部跳过仍为 HTTP 200、code 0、created_count 0；
- 其他非重复校验错误保持 42215 和整批不写入；
- 唯一索引并发冲突时回滚、重新查询、将新冲突转换为跳过项、对剩余候选有界重试；耗尽重试返回安全 persist_failed，不能泄露内部异常；
- 完成文件内规范化重复、库内重复、全部跳过、手工接口回归、无效 URL 原子失败和计划指定并发竞争恢复测试，再提交。

### Task 4：文档、变更记录与完整验收

- 更新 docs/geo-monitor/作品引用追踪前端对接接口文档.md，说明标题无长度上限、导入重复成功跳过、新增成功字段、skipped_items、物理行号、错误 reason、全跳过的前端展示和 TypeScript 接口；
- 创建 docs/change-notes/work-citation-import-dedup.md，记录契约、VARCHAR(255) 到 TEXT 迁移、前端影响、无配置/生命周期/部署变化和实际验证结果；
- 不修改两份监测侧总文档；
- 运行完整专项 API 测试、Alembic heads、upgrade head --sql、git diff --check 和标题限制残留搜索；
- 检查敏感信息、乱码、无关改动和受保护文件后提交文档。

## 7. 全局技术门禁

始终满足：

- 只有重复 URL 可以部分成功；其他错误不得部分写入；
- 作品、URL 别名和作品投影状态创建沿用现有 create_works 的事务边界；
- 链接检查与投影派发在提交后发生；没有创建作品时不得投递任务；
- 不新增表或索引，不删除现有 URL 唯一索引；
- URL 保持现有 2048 字符匹配限制；只取消标题上限；
- 对外失败原因稳定可识别，但不得暴露 SQL 或内部异常文本；
- Pydantic 响应模型、OpenAPI、测试和前端文档同步；
- 若 .codegraph 存在且源码有改动，最终执行 codegraph status、codegraph sync、codegraph status；索引失败单独报告。

## 8. 最终验证与交付

Task 1 至 Task 4 全部完成后，先逐项对照设计和实施计划做当前会话内的最终代码审查，检查接口拼接、迁移链、事务、并发重试、回归测试、文档和工作树范围。随后加载 verification-before-completion，并实际运行：

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini heads
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini upgrade head --sql
git diff --check
git status --short
~~~

只有在命令实际通过时才能报告 COMPLETE。若验证失败，使用 systematic-debugging 收集证据、定位根因、修复并重验；若因环境、权限或真实外部依赖无法验证，报告 BLOCKED 或未验证项，不能写成通过。

全部验证通过后，使用 finishing-a-development-branch 检查后续集成选项，但不得自行 push、merge、创建 PR、删除分支或删除工作树。

最终用中文输出交付报告，先给 COMPLETE 或 BLOCKED。报告必须包含：

1. Task 1 至 Task 4 的状态和本地提交；
2. 关键行为：标题无上限、文件内/库内跳过、成功响应、失败 reason、并发重试；
3. 实际运行的测试、迁移和静态检查命令及结果；
4. 当前会话内自检结论，以及未使用独立子代理审查这一用户指定的执行模式；
5. 未验证项、环境限制和剩余风险；
6. git status，区分启动前用户改动、本任务提交和受保护文档；
7. 下一步仅提供集成方式选择，不自行执行远程或合并操作。

现在开始：先加载技能，完成启动检查和计划审阅。若无环境阻断或需要用户裁决的关键冲突，连续按 Task 1 到 Task 4 执行。

