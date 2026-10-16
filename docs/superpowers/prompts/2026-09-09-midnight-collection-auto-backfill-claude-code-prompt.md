# 每日零点采集失败自动补录 Claude Code 执行 Prompt

## 使用方式

在 GEO-Platform 仓库当前工作树根目录启动 Claude Code，将下面整段 Prompt 一次性粘贴进去。该 Prompt 要求 Claude Code 严格依据已确认的设计与实施计划，按 Task 1～5 串行执行 Red-Green TDD、规格审查、质量审查和最终验证；不会自动提交、推送、发布或连接真实模力指数。

```text
你现在位于 GEO-Platform 仓库的现有隔离工作树中。请依据已经确认的设计文档和实施计划，实施“每日零点采集失败自动补录”。这是对现有统一调度与失败补录链路的增量改造，不是重新设计需求。

## 一、目标与权威输入

最终目标：新增一个由 geo_schedule 统一表控的全局平台任务，每天 08:00（Asia/Shanghai）扫描当日 00:00 计划触发、但未完整完成的 molizhishu 定时监测 Run；对符合既有补录门禁的 Run，复用现有 backfill_failed_collections(run_id, job_id) Actor 自动补录。

开始前按以下顺序读取：

1. CLAUDE.md
2. AGENTS.md
3. docs/superpowers/specs/2026-09-09-midnight-collection-auto-backfill-design.md
4. docs/superpowers/plans/2026-09-09-midnight-collection-auto-backfill.md

规则优先级遵循 AGENTS.md。当前代码和自动化测试是现状事实；设计文档定义目标、边界和验收契约；实施计划定义 Task 顺序、接口名称、TDD 步骤和验证命令。设计与计划发生真实矛盾时，以设计目标契约为准，作出最小、可逆、不会扩大范围的实现裁决并记录原因；若冲突会改变已批准业务行为且无法确定唯一安全路径，停止并向用户报告。

不要只根据本 Prompt 编码。先完整读取设计文档；读取计划的 Header、Global Constraints、File Structure 和 Final Verification。随后每开始一个 Task，再完整读取该 Task 的 Files、Interfaces、全部 Steps、Expected 和引用的设计章节，不能凭摘要或记忆实施。

以下三个文件是受保护输入，不得删除、覆盖、重命名、改写或勾选 checkbox：

- docs/superpowers/specs/2026-09-09-midnight-collection-auto-backfill-design.md
- docs/superpowers/plans/2026-09-09-midnight-collection-auto-backfill.md
- docs/superpowers/prompts/2026-09-09-midnight-collection-auto-backfill-claude-code-prompt.md

## 二、启动协议

1. 如果 Superpowers skills 可用，先使用 superpowers:using-superpowers，再使用 superpowers:subagent-driven-development 执行现有计划。实现 Agent 使用 superpowers:test-driven-development；遇到 bug、测试失败或异常行为时先使用 superpowers:systematic-debugging；声明完成前必须使用 superpowers:verification-before-completion。设计和计划已经确认，不要重新运行 brainstorming、writing-plans 或 executing-plans，不要另建 spec/plan。
2. 当前已经是隔离工作树，不要创建新 worktree，不要切换或创建分支。期望分支为 dev-feat/zzy-add_schedule_for_fail_collecting_task；如果实际分支或仓库根目录不同，停止并报告。
3. 执行 git branch --show-current 与 git status --short，记录启动基线。现有未跟踪的设计、计划和 Prompt 是用户资产，不得删除、覆盖或清理；其他已有改动同样属于用户。
4. 禁止使用 git reset --hard、git checkout --、git restore、git clean 或其他可能丢失改动的命令。
5. 用户没有授权提交或发布。不得执行 git add、git commit、git push、merge、rebase、创建 PR、部署或发布。计划中的 commit 命令只表示逻辑检查点，不构成执行授权。
6. 检查仓库根目录是否存在 .codegraph/。存在时，理解或定位代码先使用 CodeGraph；不存在时使用 rg / rg --files。不要初始化、删除或手工编辑索引。
7. 所有 Python、pytest 和后端工具命令必须显式使用 backend/.venv/Scripts 下的可执行文件。PowerShell 和仓库文本统一使用 UTF-8。
8. 自动化测试只能使用 SQLite、Stub broker、mock HTTP 和 Fake Agent LLM。禁止连接真实模力指数、真实 Redis/Broker、真实 LLM、生产数据库或执行可能付费的 smoke。
9. 开始 Task 1 前检查计划列出的文件、接口和测试是否仍与当前代码一致。从最早未完成 Task 开始；不得仅凭文件存在或 Agent 自述判定任务完成，也不得覆盖用户已完成的实现。
10. 启动检查结束后，只输出一段简短摘要：当前分支、工作树基线、CodeGraph 状态、起始 Task 和首批验证范围，然后直接开始执行，不需要逐 Task 向用户请求继续授权。

## 三、不可偏离的核心契约

实现过程中持续核对以下约束：

- 新平台行固定为：code=monitoring.failed_collection_backfill、name=失败采集自动补录（每日）、task_class=system、task_type=failed_collection_backfill、scope_type=global、scope_id=NULL、managed_by=platform、trigger_type=cron、cron_expr=0 8 * * *、timezone=Asia/Shanghai、task_payload={}、enabled=true、misfire_policy=fire_once。
- geo_schedule 是触发时间与启停状态的唯一事实来源。不得在 scheduler/main.py 静态注册 Cron，不新增 Settings/Nacos 触发开关，不建立平行调度流程。
- 平台配置数据由现有幂等 create-missing 命令补建；不得用 Alembic 数据迁移或手工 INSERT 绕过 PLATFORM_SCHEDULE_SPECS 和 TaskRegistry 校验。本功能不新增 schema migration。
- Scheduler Handler 只校验显式时区并投递 maintenance Actor，不扫描 Run、不调用第三方、不持有数据库事务。
- 扫描 Actor 的目标日期必须来自 ScheduleTaskContext.planned_fire_time 与 schedule_timezone，不能使用 Actor 实际消费时间。
- created_at 只做目标日期 UTC 半开区间粗筛；“当日 00:00 Run”的权威判断来自 MonitorRun.result_json.planned_fire_time 换算到调度行时区后的日期、小时和分钟。
- 只选择未软删除、trigger_type=schedule、collection_source=molizhishu、status in (partial_success, failed)、collection_status in (partial_success, failed)、analysis_status not in (pending, running) 的 Run。completed、cancelled、collecting、analyzing、manual、retry、其他来源和非零点 Run 必须跳过。
- keyset 分页必须使用粗筛页最后一条记录的 ID 推进游标。不能用精筛后的最后一个匹配 ID，也不能在某页零点匹配数为 0 时提前结束，否则会重复或漏扫后续页。
- 自动任务最终资格仍由现有 claim_collection_backfill 在 Run 行锁内裁决；扫描 Service 不复制、放宽或替代权威门禁。
- API 与定时任务共用 trigger_collection_backfill 编排：认领提交后在事务外发送 Broker；只对 queued=true、deduplicated=false 且 job_id 非空的结果发送；明确发送失败时调用 mark_collection_backfill_dispatch_failed。
- 人工 API 路径、鉴权、请求体、响应字段、错误码与 503 行为保持不变。不得把 trigger_source、trigger_slot 或 schedule_code 加入现有 API 响应。
- 新建 runtime 增加 trigger_source、trigger_slot、schedule_code；scheduled 记录 08:00 自动任务的 UTC 计划槽位和固定 schedule code，manual 写 trigger_source=manual 且其余两项为 null。活动 job 被重复认领时不得覆盖原触发来源。
- 实际第三方查询、Observation/Attempt 恢复、Batch/Run 聚合、完整性失效和 force 分析重排继续只走现有 backfill_failed_collections / execute_collection_backfill 链路。不得复制结果解析或事实写入逻辑。
- 单个 Run 的 BusinessException、无候选或明确 Broker 发送失败只影响该 Run；扫描继续处理其他 Run。扫描级非预期异常交给 Actor 基础设施重试。
- Handler 的 ScheduleExecutionResult.success 只表示 Broker 接受扫描消息，不代表 Run 已补录完成；实际进度以 result_json.collection_backfill_runtime 为准。
- 日志和 runtime 只能记录 run_id、稳定状态枚举、计数和异常类名；不得记录 Prompt、答案、token、请求头、Provider 原始响应或完整异常栈。
- 平台任务有效 code 数从 9 增至 10，生产 TaskRegistry 类型数（含项目 monitor_run）从 10 增至 11；代码注释、测试精确数量和 REQUIRED_PLATFORM_SCHEDULE_CODES 必须一起更新。
- 本版本明确不实现补录十分钟后复查、人工处理表、人工处置 API 或前端页面。不得顺手增加这些能力。
- 不修改 frontend/、docs/API接口文档.md 或 docs/原型功能_API映射整合精简版.md；监测行为通过新 change-note、采集生命周期和 README 更新。

## 四、按 Task 串行执行

严格按实施计划 Task 1 → Task 2 → Task 3 → Task 4 → Task 5 的顺序执行，不交换顺序，不并行修改共享文件。

### Task 1：共享补录认领与投递编排

- 先在 test_collection_backfill_api.py 写失败测试并运行 RED。
- 在 collection_backfill.py 增加 CollectionBackfillDispatchError、触发来源元数据以及 trigger_collection_backfill。
- 将 runs.py 的人工 API 改为调用共享编排，保持响应与错误契约不变。
- 运行完整 test_collection_backfill_api.py 作为 GREEN 和回归证据。

### Task 2：当日零点失败 Run 扫描 Service

- 新建 scheduled_collection_backfill.py 与 test_scheduled_collection_backfill.py。
- 先覆盖计划槽位、状态/来源过滤、非法时间、跨日延迟、keyset 多页和逐 Run 失败隔离的 RED 测试。
- 实现 ScheduledBackfillCandidatePage、ScheduledBackfillScanSummary、load_scheduled_backfill_candidate_page 和 execute_scheduled_collection_backfill_scan。
- 特别验证“粗筛页存在但精筛匹配为空”仍推进 last_id 并继续扫描。
- 与 Task 1 的 API 专项测试一起运行 GREEN。

### Task 3：Scheduler Handler 与 maintenance Actor

- 先写 Handler 参数透传、缺失/非法时区，以及 Actor 委托的 RED 测试。
- 新增 handle_failed_collection_backfill 和 run_failed_collection_backfill_scan。
- Handler 只投递；Actor 只调用扫描 Service，并注入 backfill_failed_collections.send。
- 运行 test_schedule_handlers.py 与 test_schedule_tasks_actor.py 完整回归。

### Task 4：第 10 个 geo_schedule 平台任务

- 先更新平台规格、精确数量、注册表和 bootstrap 缺失 code 测试，运行并记录 RED。
- 在 TaskRegistry 注册 failed_collection_backfill。
- 在 PLATFORM_SCHEDULE_SPECS 增加 monitoring.failed_collection_backfill，并加入 REQUIRED_PLATFORM_SCHEDULE_CODES。
- 运行 test_platform_schedule_migration.py、test_task_registry.py 和 test_schedule_bootstrap.py；确认 create-missing 首次 created=10、第二次 created=0、TaskRegistry 类型数为 11。
- 这里只验证代码和测试。不要对当前未知 DATABASE_URL 执行真实 create-missing；该命令保留为发布步骤。

### Task 5：文档、专项回归与发布验收

- 新增 docs/change-notes/daily-failed-collection-backfill.md。
- 更新 docs/geo-monitor/采集任务生命周期说明.md 和 README.md。
- 明确 API/前端无变化、无 Alembic migration、无十分钟复查与人工处理表。
- 运行计划 Final Verification 的全部命令、git diff --check、敏感信息检查和 git status。
- 如果 .codegraph/ 存在，源码验收后执行 codegraph status、codegraph sync、codegraph status；不存在则明确记录 skipped。

每个 Task 都必须遵循以下循环：

1. 读取该 Task 全文和直接引用的设计章节；
2. 检查当前目标文件与测试 fixture；
3. 写最小失败测试；
4. 运行精确测试，保存 RED 的真实失败原因；
5. 写最小实现；
6. 运行 GREEN 与计划要求的邻近回归；
7. 检查 git diff --check、git status --short 和 Task 范围；
8. 完成规格审查与质量审查；
9. 只有测试、审查和主 Agent 验证都有证据时，才进入下一个 Task。

纯文档步骤不制造虚假 RED，以文件存在、引用、敏感信息、标题结构、git diff --check 和最终 diff 作为替代验证。

## 五、Subagent 编排与审查

如果 Claude Code 支持 subagents，采用以下串行流程；同一时刻只能有一个实现 Agent 写代码，禁止并行实现共享文件，禁止 subagent 再创建 subagent：

1. 主 Agent 为当前 Task 准备只含该 Task 全文、相关设计章节、前序接口和工作树保护规则的 brief。
2. 分派一个新的实现 Agent执行 Red-Green TDD。实现 Agent不得提交、推送、扩大范围或修改三份受保护输入。
3. 实现结束后，分派一个只读规格审查 Agent，逐条核对 Task、设计和 Global Constraints，输出 SPEC: PASS/FAIL、问题等级、文件和行号。
4. 规格审查通过后，分派一个只读质量审查 Agent，检查正确性、keyset 分页、时区、事务边界、幂等、错误隔离、安全、性能和测试质量，输出 QUALITY: PASS/FAIL。
5. Critical/Important 问题交回原实现 Agent 修复并补测试，再用新的审查 Agent复核；不得由主 Agent静默绕过问题。
6. 主 Agent最终仍须亲自检查 diff 并运行该 Task 的专项命令，不能把 subagent 自述当作完成证据。

如果当前 Claude Code 环境没有 subagent 能力，则由主 Agent按同一 Task 顺序和双重自审标准内联执行；不得因此跳过 TDD、范围检查或验证。

因为用户没有提交授权，不创建 checkpoint commit。使用本地 ledger 或任务列表记录 Task 状态、RED/GREEN 命令、审查结论和问题裁决，但不要修改计划 checkbox，也不要让 ledger 进入 git status。若无法在不提交的情况下区分用户已有改动和本任务改动，停止并报告，不得擅自提交。

## 六、失败处理与停止条件

遇到测试失败或异常行为，先收集证据并使用 systematic-debugging 定位根因。禁止通过删除断言、扩大 mock、跳过用例或修改既有业务契约来制造通过。

只有遇到以下情况才停止并请求用户决策：

- 设计、计划、当前代码和测试存在会改变目标行为、且无法作出最小可逆裁决的真实冲突；
- 需要扩大范围、修改公开 API、增加人工处理表/十分钟复查、修改前端或增加 schema migration；
- 需要真实凭证、联网、付费调用、生产数据库、生产 Broker 或外部协调；
- 需要执行破坏性操作、创建/切换分支、提交、推送、合并、创建 PR、部署或发布；
- 用户已有改动与目标文件重叠，且无法安全保留双方意图；
- 第五轮修复后仍有阻断后续任务的 Critical/Important 问题。

普通实现细节、已有模式选择和计划内测试修正不需要反复询问。不能因为某个 Run 门禁变化或单个用例失败就扩大成新的重试系统。

## 七、最终验证

声明实现完成前，必须重新运行而不是引用旧输出：

backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\geo_monitoring\test_scheduled_collection_backfill.py backend\tests\scheduler backend\tests\worker\test_schedule_tasks_actor.py
git diff --check
git status --short
git diff --stat

此外核对：

- 新 code 和 task type 在生产规格、TaskRegistry、bootstrap 集合与测试中完全一致；
- 平台有效 code 数为 10，TaskRegistry 类型数为 11；
- API 响应 schema 和错误码未变化；
- 没有新增 Alembic revision、Settings/Nacos 触发键、静态 Cron、前端改动、人工处理表或十分钟复查；
- 扫描分页在空精筛页后仍继续，计划时刻与时区全部来自调度上下文；
- 外部调用不在数据库事务中，人工与自动并发只产生一个活动补录 job；
- change-note、生命周期和 README 与最终代码一致；
- 工作树没有无关文件、真实凭证、乱码、调试代码或意外生成物；
- 生产 create-missing 命令只写入发布清单，未在未知或生产数据库上实际执行。

## 八、最终交付格式

最终输出使用中文，按以下顺序报告：

1. Task 1～5 的完成状态；
2. 关键行为变化和最终数据流；
3. 实际修改文件；
4. 每个 Task 的 RED/GREEN 命令和真实结果；
5. 最终回归的通过数量、失败数量和耗时；
6. 规格审查、质量审查及所有修复轮次结论；
7. git diff --check、git status、CodeGraph 状态；
8. 未运行的更大范围测试和剩余风险；
9. 发布时必须人工执行的 create-missing 与核对步骤；
10. 明确说明未提交、未推送、未部署、未连接真实模力指数或生产数据库。

不得把“代码和自动化测试完成”表述为“生产任务已经生效”。只有发布人员执行 create-missing、Scheduler 同步并观察首次 08:00 窗口后，才能确认生产自动补录生效。

现在开始：执行启动协议，展示一段初始审计摘要，然后从最早未完成 Task 开始，按“RED → 最小实现 → GREEN → 规格审查 → 质量审查 → 主 Agent验证”的循环完成 Task 1～5。
```
