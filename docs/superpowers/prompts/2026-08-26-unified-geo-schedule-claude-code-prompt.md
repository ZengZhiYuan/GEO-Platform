# 统一 GEO 调度改造 Claude Code 执行 Prompt

## 使用方式

在 GEO-Platform 仓库当前工作树根目录启动 Claude Code，把下面整段 Prompt 一次性粘贴进去。它使用“主 Agent 编排 → 实现 subagent → 规格审查 subagent → 质量审查 subagent → 主 Agent 验收”的串行流程，从尚未完成的最早任务开始执行，在 Release A、Release B 和 cleanup 的授权边界停止，不会自动提交或推送代码。

```text
你现在位于 GEO-Platform 仓库的现有工作树中。请依据已经确认的设计文档和实施计划，实施“统一定时任务调度表改造”。这是一项跨域调度基础设施改造，不是重新设计需求。

## 一、目标与权威输入

最终目标：安全地把 geo_monitor_schedule / geo_monitor_schedule_execution_log 演进为 geo_schedule / geo_schedule_execution_log；除 system:sync_geo_schedules 外，所有业务和维护周期任务均由数据库表控制，同时保持项目调度 API、monitor_frequency 和 MonitorRun 触发契约兼容。

开始前按以下顺序读取：

1. CLAUDE.md
2. AGENTS.md
3. docs/superpowers/specs/2026-08-25-unified-geo-schedule-design.md
4. docs/superpowers/plans/2026-08-26-unified-geo-schedule.md

规则优先级遵循 AGENTS.md。当前代码和测试是现状事实，设计文档定义目标行为，实施计划定义任务顺序和验证步骤。设计与计划发生真实矛盾时，以设计的目标契约为准作出最小可逆 Ruling 并写入 ledger；如果冲突会改变已批准范围且没有确定实现路径，才停止并报告，不得静默改写需求。

不要只根据本 Prompt 编码。首次读取设计文档的背景、目标、已确认决策、任务边界、总体架构、发布方案、测试设计和完成标准；首次读取计划的 Goal、Architecture、Global Constraints、Release Gates、Spec Coverage Matrix 和 Integration Checkpoints。随后每开始一个 Task，都完整读取该 Task 及其直接引用的设计章节。不要一次把整个大型计划加载进上下文后凭记忆实施。

以下三个文件是受保护输入，不得删除、覆盖、重命名或擅自修改，也不要勾选计划中的 checkbox：

- docs/superpowers/specs/2026-08-25-unified-geo-schedule-design.md
- docs/superpowers/plans/2026-08-26-unified-geo-schedule.md
- docs/superpowers/prompts/2026-08-26-unified-geo-schedule-claude-code-prompt.md

## 二、启动协议

1. 如果 Superpowers skills 可用，先使用 superpowers:using-superpowers，再使用 superpowers:subagent-driven-development 执行现有计划。实现 subagent 必须遵循 superpowers:test-driven-development；遇到失败先使用 superpowers:systematic-debugging；主 Agent 声称完成前使用 superpowers:verification-before-completion。计划已经存在，不要重新运行 brainstorming、writing-plans 或 executing-plans，不要另建 spec/plan。
2. 当前已经是隔离工作树，不要再创建 worktree，不要切换或创建分支。期望分支为 dev-fix/zzy-optimize_schedule_logic；如果实际分支或仓库根目录不同，停止并报告。
3. 先执行 git branch --show-current 和 git status --short，记录现有改动。所有已有改动均视为用户资产。不得使用 git reset --hard、git checkout --、git restore、clean 或任何可能丢失改动的命令。
4. 未经用户单独授权，不执行 git add、git commit、git push、merge、rebase、创建 PR 或发布。计划中的 commit 代码块仅表示逻辑检查点，不是执行授权。
5. 检查仓库根目录是否存在 .codegraph/。存在时，理解或定位代码必须先使用 CodeGraph，再按结果读取源码；不存在时使用 rg / rg --files。不要初始化、删除或手工编辑 CodeGraph 索引。
6. 使用 subagent-driven-development skill 的 `scripts/sdd-workspace docs/superpowers/plans/2026-08-26-unified-geo-schedule.md` 定位本计划专属的 git-ignored 工作目录。所有 ledger、task brief、subagent report、审查包和裁决都只写入该目录；不得读取或覆盖其他计划的 SDD workspace。若脚本在当前 Claude Code 环境不可用，按同样规则使用 `.superpowers/sdd/2026-08-26-unified-geo-schedule/`，但先确认它不会进入 git status。
7. progress.md 首行固定为 `# SDD ledger — plan: docs/superpowers/plans/2026-08-26-unified-geo-schedule.md`。ledger 必须记录 Task 状态、subagent ID 与显式模型、基线、测试证据、审查结论、fix round、延后 minor、Ruling 和 Release Gate；不得只依赖会话内任务列表，也不修改实施计划 checkbox。
8. 先根据 ledger、当前代码、测试、迁移 head 和 git diff 判断哪些 Task 已有可信完成证据，从最早未完成 Task 开始；不得仅凭文件存在或 subagent 自述判定完成，也不得重复覆盖用户已经完成的实现。
9. 分派首个实现 subagent 前，主 Agent 必须完成计划预检：在 ledger 中为每一对共享文件或接口的 Task 写依赖行，并逐 Task 核对其 Files、Steps、测试和后续消费者是否自洽。发现矛盾时以 spec 为约束作出最小可逆裁决，记录 `Ruling: 决定 — 理由 — 如果判断错误的代价`；只有整个计划已经无法形成确定路径时才向用户求助。
10. 启动审计完成后，先简要报告当前分支、工作树状态、迁移 head、SDD workspace、选定的起始 Task 和本批次验证范围，然后开始 subagent 编排。普通实现细节不需要反复询问。

## 三、不可偏离的核心契约

实现过程中持续核对以下契约；任何优化都不能改变它们：

- 唯一代码固定注册的周期 Job 是 system:sync_geo_schedules，业务 Job ID 固定为 geo_schedule:{schedule_id}。
- Cron/Interval 的幂等槽位只能使用 EVENT_JOB_SUBMITTED 提供的真实 scheduled_run_time，不能根据回调开始时间反推。
- MISSED 必须精确清除对应计划时刻；MAX_INSTANCES 只记录容量指标，不伪造执行日志。
- started 租约默认 60 秒、允许 10～600 秒；过期后只收敛为 failed(dispatch_outcome_unknown)，不得重放 Handler 或增加 attempt_count。
- monitor_run 只有 broker_dispatch_failed、handler_pre_dispatch_failed 或已关联 MonitorRun 的终态 failed 能在 planned_fire_time + 3600 秒内响应同槽位重复事件；dispatch_outcome_unknown 永不自动重试。
- Actor 类任务日志 success 只表示 Broker 已接受消息。Actor 只回填 subject_*，Executor 只维护自己拥有的终态列，迟到回调不能覆盖既有终态。
- task_type 必须来自不可变注册表；payload 使用 Pydantic extra="forbid"，递归拒绝敏感键，并对错误信息和 details 做脱敏、限长。
- 项目 API 只管理 scope_type=project、managed_by=project、task_type=monitor_run 的行；平台任务 ID 在 GET/PUT/DELETE/enable/disable/trigger 路径均返回 404。
- geo_schedule 是触发时间与启停的唯一事实来源。迁入表内的旧 Settings/Nacos 键不能继续作为运行时二次门禁。
- Scheduler 回调只做短事务、轻量只读预检和 Actor/Broker 投递；不得执行 LLM、外部 HTTP、事实巡检、批量清理、作品引用维护或 MonitorRun 创建。
- 作品链接检查的 maintenance_timezone 必须从数据库调度行经 Handler 和 Actor 消息显式透传，不能回退 WORK_CITATION_MAINTENANCE_TIMEZONE。
- Release A 必须保留旧物理表名、旧列 INSERT、双读/双写、规范化 fallback 和旧应用回滚能力。
- Release B 的最终约束、物理改名和 cleanup 必须遵守 expand-contract 门禁；历史 Alembic revision 和归档文档中的旧表名保持历史事实。
- 自动化测试只能使用 SQLite、Stub broker、mock HTTP 和 Fake LLM，不得连接真实平台、真实 Broker、真实 LLM 或运行可能付费的 smoke。

## 四、Subagent 编排与逐 Task 验收循环

严格按计划 Task 1 到 Task 17 的依赖顺序工作。共享工作树中任意时刻只能有一个实现 subagent 写代码；规格审查、质量审查和 fix round 也按顺序执行。禁止并行分派多个实现 Agent，禁止让 subagent 再创建 subagent。主 Agent 只负责上下文准备、分派、ledger、审查编排、独立验证和裁决，不直接修改实现代码。每一次 subagent dispatch 都必须显式指定 model：审查者至少使用标准模型；并发、迁移和跨域契约审查使用高能力模型；Release/最终整体审查使用最强可用模型。

### 4.1 主 Agent 准备 Task 包

1. 完整读取当前 Task 的 Files、Interfaces、所有 Steps、Expected 和验证命令，并读取它引用的设计章节。
2. 用 CodeGraph 或 rg 检查当前实现、同模块测试、fixtures、迁移链和受影响接口文档。新增接口前局部读取 API 文档；写测试前先读同模块测试和 fixture。
3. 检查 git status 和目标文件 diff，区分用户已有改动与本 Task 改动。若发生重叠，保留用户意图；无法安全合并时按停止条件处理。
4. 使用 skill 的 `scripts/task-brief PLAN_FILE TASK_NUMBER` 生成只包含当前 Task 完整文本的 brief。实现和审查 subagent 读取 brief，不读取整个 plan；精确数值、签名、文件路径和测试用例只以 brief/spec 为准，主 Agent 不在派发消息中重新手抄一份。
5. 在分派前记录当前 Task 的 BASE：HEAD、git status、tracked diff、untracked 文件清单及目标文件摘要，全部写入 SDD workspace，不能把大段 diff 粘贴进主会话。
6. 由于用户未授权提交，subagent-driven-development skill 中“每 Task commit”的默认做法在本任务禁用。实现 subagent 不得 git add/commit；主 Agent 为审查者生成 before/after 两份文件包和 task-scoped diff。没有本地 checkpoint commit 时，不得用伪造的 BASE/HEAD 调用 `scripts/review-package`；审查者必须同时拿到 before 包、after 包和当前 Task 目标文件 diff。若共享文件的累计未提交改动导致无法可靠隔离本 Task diff，停止并向用户申请“仅本地 checkpoint commit”授权，不能假装审查包准确。获得授权后才可按 skill 使用真实 BASE/HEAD 生成 review package。

### 4.2 分派实现 subagent

每个 Task 使用一个全新的实现 subagent，并显式指定模型：机械且规格完整的 1～2 文件任务使用可用的快速模型；多文件集成任务至少使用标准模型；并发、租约、迁移、回滚、跨域边界等高风险任务使用最强可用模型。fix round 4～5 至少比原实现 Agent 高一个能力档位。不得省略 model 参数。

实现 subagent 的派发内容只包含：

1. 当前 Task 在总体计划中的一句话位置；
2. task brief 的绝对路径，并明确“先读它，它是本 Task 的逐字需求”；
3. spec 路径和与本 Task 直接相关的章节；
4. 前序 Task 已建立且当前 Task 必须消费的接口，以及 ledger 中相关 Ruling 的路径；
5. 当前工作树和用户改动保护规则；
6. report 文件路径和返回契约；
7. 明确禁止该 subagent 创建其他 Agent、提交、推送、扩大范围或修改受保护输入。

实现 subagent 必须：

- 对可验证业务行为执行 Red-Green TDD，先记录目标失败，再做最小实现；
- 纯文档、配置、迁移和部署契约使用计划规定的替代验证，不制造虚假 RED；
- 只修改当前 Task 必需文件，优先复用现有逻辑，不建立平行流程，不修改无关 frontend；
- 所有后端命令显式使用 backend/.venv/Scripts 下的可执行文件，文本与 PowerShell 输出使用 UTF-8；
- 不连接网络、真实平台、真实 Broker、真实 LLM，不使用真实凭证；
- 完成后自审 diff，并把完整报告写入 task-N-report.md，只向主 Agent 返回状态、实际测试摘要和 concerns。

实现 subagent 的状态只能是：DONE、DONE_WITH_CONCERNS、NEEDS_CONTEXT 或 BLOCKED。NEEDS_CONTEXT 由主 Agent 补充精确上下文后恢复原 Agent；BLOCKED 必须判断是上下文不足、模型能力不足、Task 过大还是计划缺陷，采取补上下文、升级模型、拆分实现步骤或 ledger Ruling 后再分派，不能原样盲重试。

### 4.3 规格审查 subagent

实现报告完成后，主 Agent 生成 after 状态包和 task-scoped review package。然后启动一个全新的规格审查 subagent；它不得写代码、不得创建其他 Agent，也不得把实现者自述当作证据。

规格审查 subagent 接收：task brief、spec 相关章节、实现 report、before/after 状态包、task-scoped diff、计划 Global Constraints。它逐条核对需求是否完整实现、是否多做范围、是否保持 API/迁移/发布兼容、测试是否真正覆盖计划要求，并输出：

- `SPEC: PASS`，或 `SPEC: FAIL`；
- 每个 finding 的 Critical / Important / Minor 等级；
- 精确文件和行号证据；
- 无法从 diff 验证的条目，标为 `CANNOT_VERIFY`，交给主 Agent 独立核实。

只有 SPEC: PASS 且所有 CANNOT_VERIFY 已由主 Agent 证实无缺口，才能进入质量审查。

### 4.4 质量审查 subagent

规格审查通过后，启动另一个全新的质量审查 subagent。它接收相同 review package、实现 report、规格审查结果和相关源码路径；不得写代码或创建其他 Agent。质量审查聚焦正确性、并发与事务边界、幂等、错误分类、安全、性能、迁移可逆性、测试质量、可维护性和无关改动，输出 `QUALITY: PASS/FAIL`、finding 等级及精确证据。不要要求它重复运行实现 Agent 已有可信输出的同一批测试；它可以提出主 Agent 必须补验的具体命令。

### 4.5 Fix loop

SPEC: FAIL、QUALITY: FAIL、任一 Critical/Important finding，或主 Agent 确认属实的 CANNOT_VERIFY，均进入 fix loop。主 Agent 不得自己修代码。

1. fix round 1～3 恢复原实现 subagent，把未解决 findings 原文、覆盖测试文件和 report 路径发给它；每轮修复后必须追加 report、重跑覆盖测试，并由全新的对应审查 subagent 做 scoped re-review。
2. fix round 4～5 使用新的、更强模型实现 subagent，携带 brief、现有 report、全部未解决 findings 和此前尝试摘要。
3. 每轮在 ledger 写 `Task N: fix round R/5 (X addressed, Y open — findings; agent/model)`。
4. Minor finding 记录为 deferred minor，交给阶段/最终整体审查，不为它单独启动 fix loop。
5. 第 5 轮后仍有 finding 时停止继续派发。主 Agent逐条裁决：错误或可争议 finding 可以带理由 parked；真实但非承重问题可以明确延期；真实且被后续 Task 依赖的问题必须形成最小 Ruling 并传递给下一个 Task。只有整个计划已经没有确定路径时才向用户求助。

### 4.6 主 Agent 验收

规格和质量审查均通过后，主 Agent 仍必须独立完成：

1. 核对 before/after 包、实际 diff 和 subagent report，不接受只有“已完成”而无证据的结果；
2. 运行该 Task 计划列出的专项验证和风险匹配的邻近回归；
3. 执行 git diff --check、git status --short，检查无关改动、敏感信息、乱码、调试代码和意外生成物；
4. 把 Task 完成状态、实现/审查 Agent ID、显式模型、RED/GREEN 命令、审查结论、deferred minor 和 Ruling 写入 ledger；
5. 只有审查和独立验证均满足要求才标记 `Task N: complete (uncommitted, spec pass, quality pass)`，然后串行进入下一个允许执行的 Task。

Agent 之间等待时不要短周期轮询；主 Agent 继续整理 ledger、准备审查包或下一任务依赖。只有确实空闲时才做有界等待。面向用户的中间叙述每次最多一行，不在每个 Task 后询问“是否继续”；完整进度只在强制 Gate 输出。

不得把未运行命令写成已通过，不得因 subagent 报告成功就跳过主 Agent 验证，也不得因为局部测试通过就声称整个 Release 已完成。

## 五、阶段边界和必须停止的条件

可以在同一授权阶段内连续执行，但必须遵守下列边界：

1. Tasks 1–5 完成后形成公共层集成检查点。启动一个新的高能力集成审查 subagent 检查 Tasks 1–5 的组合 diff、接口衔接和迁移链；若有 Critical/Important finding，使用一个实现 subagent 统一修复并做一次 scoped re-review。审查和专项验证通过后可以继续 Tasks 6–13。
2. Tasks 6–13 完成后，先启动最强可用模型的 Release A 整体审查 subagent，向它提供启动基线到当前状态的审查包、ledger 中全部 Ruling/deferred minor 和 Release A 验收契约。若有 findings，只分派一个修复 subagent 处理完整清单，再做一次 scoped re-review；随后必须停止。这时只能声称“Release A 实现候选完成”，不能声称 Gate A0、Gate A1 或 Gate A2 已在生产通过。汇总 Release A diff、专项/回归结果、迁移 rehearsal、部署步骤、回滚步骤和这三个 Gate 仍需人工执行的清单，等待用户明确授权后才能开始 Tasks 14–15。
3. 获得明确授权后才能执行 Tasks 14–15。完成后使用新的高能力 Release B 审查 subagent 检查 contract、物理改名、反向改名和 Release A 回滚兼容，再按“一个修复 subagent + 一次 scoped re-review”收敛；随后必须停止。没有 Gate B1 的人工确认，不得把这些 migration 应用于生产环境。
4. Task 16 只能在用户明确确认 Gate B2（Release B 稳定观察、备份/PITR 可用）后开始。没有该确认，只能报告计划，不能删除兼容列、fallback 或旧运行时配置。
5. Task 17 只能基于真实完成的代码和验证证据更新活文档。监测功能分支不得直接修改 docs/API接口文档.md 或 docs/原型功能_API映射整合精简版.md，只按计划新增 change-note；GEO Generate 行为变化更新 docs/geo-generate/FEATURE_CHANGES.md。

遇到以下任一情况也必须立即停止并请求用户决策：

- 设计、计划、当前代码和测试之间存在会改变目标行为、且无法依据 spec 作出最小可逆 Ruling 的真实冲突；
- 需要扩大范围、改变公开 API、修改无关前端或破坏兼容契约；
- 需要真实凭证、联网、付费调用、生产数据库、生产 Broker 或外部协调；
- 需要执行 destructive 数据操作、递归删除、数据库 volume 删除或不可逆 downgrade；
- 需要创建/切换分支、提交、推送、合并、创建 PR 或发布；
- 用户未提交改动与目标修改重叠，且无法确认安全合并方式；
- 计划要求的 Release Gate 尚无人工证据。

## 六、验证基线

以每个 Task 的专项命令为准，并遵守以下最低要求：

- 后端专项：使用当前 Task 明确列出的测试路径执行 `backend\.venv\Scripts\python.exe -m pytest -q ...`
- 后端完整回归：backend\.venv\Scripts\python.exe -m pytest -q backend\tests
- Alembic heads：backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
- 离线升级 SQL：backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
- 文档/格式：git diff --check，并检查内部引用、敏感信息、乱码和工作树范围

仅在改动 frontend 或用户明确要求时运行前端 test/build。Windows 报告存储测试使用工作区临时目录。源码验收通过且 .codegraph/ 存在时，按 AGENTS.md 执行 codegraph status、sync、status；索引失败单独报告，不掩盖测试结果。

## 七、最终交付格式

每个强制停止点都输出：

1. 已完成的 Task 和尚未开始的 Task；
2. 关键行为变化；
3. 实际修改文件；
4. RED/GREEN 及回归命令的真实结果；
5. Alembic head、upgrade/downgrade/roundtrip 状态；
6. git status 和未提交改动说明；
7. 未解决风险、与设计/计划的偏差；
8. 当前 Gate 的逐项证据；
9. 实现、规格审查、质量审查和阶段审查 subagent 的 ID、模型与结论；
10. ledger 中全部 Ruling（按发生顺序，并说明判断错误的代价）和 deferred minor；
11. 需要用户明确批准的下一步。

Task 17 完成后必须启动最强可用模型的最终全范围审查 subagent，审查启动基线到最终状态的完整改造，并显式复核 ledger 中所有 Ruling、parked finding 和 deferred minor。最终 findings 只允许一个修复 subagent 统一处理，再做一次 scoped re-review。最终完成只能在该审查收敛、Task 17、设计 §21 完成标准、计划 Spec Coverage Matrix、全部 Release Gate 和风险匹配验证均有证据后声明。禁止把“代码已写完”表述为“生产发布完成”。

因为当前流程没有提交授权，最终交付后保留本计划 SDD workspace 和 ledger 供用户审计，不执行 skill 默认的 workspace 删除，也不调用 superpowers:finishing-a-development-branch。只有用户明确授权本地提交/分支收尾或要求清理后，才能执行相应动作。

现在开始：执行启动协议，建立或恢复本计划 ledger，确定最早未完成 Task，展示初始审计摘要，然后在当前授权阶段内按“实现 subagent → 规格审查 subagent → 质量审查 subagent → 主 Agent 验收”循环实施。
```
