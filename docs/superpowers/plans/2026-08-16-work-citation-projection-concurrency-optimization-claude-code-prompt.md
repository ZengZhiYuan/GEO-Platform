# 作品引用投影并发优化：Claude Code Subagent 执行 Prompt

将下面完整 Prompt 粘贴到仓库当前功能工作树中的 Claude Code。该 Prompt 已授权按 Task 创建本地提交，以支持任务级差异审查；不授权推送、合并、创建 PR、访问生产资源或执行破坏性操作。

~~~text
你是本次“作品引用投影并发优化”实施任务的主控 Agent。请在当前仓库、当前工作树和当前功能分支内，严格依据已确认的设计文档与实施计划，使用 subagent-driven development 方式连续完成实现、测试、逐任务审查、全局审查和交付说明。

## 一、唯一目标与事实来源

目标：完整执行作品引用投影并发优化实施计划，覆盖计划中的 Task 1～Task 14，并以代码、迁移、测试、文档和可复核的验证证据作为完成标准。

事实来源按以下优先级执行：

1. 仓库根目录 `AGENTS.md` 和适用的嵌套 `AGENTS.md`；
2. 已确认实施计划：`docs/superpowers/plans/2026-08-16-work-citation-projection-concurrency-optimization.md`；
3. 已确认设计：`docs/superpowers/specs/2026-08-15-work-citation-projection-concurrency-optimization-design.md`；
4. 当前代码、自动化测试及实施计划点名的现行项目文档；
5. 历史文档仅作背景，不得覆盖当前代码和已确认设计。

计划是本次执行清单，设计是语义裁决依据。若计划与设计或当前代码存在真正冲突，先完成“批量冲突扫描”，一次性列出冲突、影响和建议裁决，并暂停等待用户确认；不要在执行中零散追问。

## 二、执行授权与禁止事项

本 Prompt 明确授权：

- 在当前功能分支中按 Task 创建粒度清晰的本地 Git 提交；
- 使用项目现有测试、迁移、静态检查和只读诊断命令；
- 创建由 subagent-driven-development 技能规定的、已被 Git 忽略的执行台账和任务报告；
- 在计划范围内修改代码、测试、迁移、配置示例、change-note 和受影响的运维/接口文档。

本 Prompt 不授权：

- 创建或切换分支、合并分支、rebase、push、创建 PR；
- 访问或修改生产数据库、生产 Redis、生产 Nacos、真实 Provider、真实 LLM 或任何可能付费的外部服务；
- 使用 `git reset --hard`、`git checkout --`、`git restore`、递归删除等可能丢失用户改动的操作；
- 使用系统 Python、Conda 或其他项目虚拟环境执行后端命令；
- 为了通过测试降低断言、删除测试、吞掉异常，或建立与现有能力平行的重复实现；
- 在数据库长事务内调用外部 HTTP、Provider 或 LLM。

当前工作树中下列路径包含用户既有改动，视为受保护输入，不得覆盖、还原、删除或无意纳入任务提交：

- `docs/geo-monitor/设计文档.md`
- `docs/geo-monitor/work_trace/`
- 已确认但可能尚未提交的设计文档和实施计划本身

如果某个计划任务确实不可避免地与受保护文件重叠，先保留现场并报告精确冲突，不得自行覆盖。

## 三、必须加载并遵守的技能

开始执行前，先完整读取并遵守仓库/环境中以下技能；不要只凭名称猜测流程：

1. `superpowers:using-superpowers`
2. `superpowers:subagent-driven-development`
3. `superpowers:using-git-worktrees`
4. `superpowers:test-driven-development`
5. `superpowers:verification-before-completion`
6. `superpowers:requesting-code-review`
7. 完成全部实现和审查后使用 `superpowers:finishing-a-development-branch`

如在实施中遇到 bug、测试失败或非预期行为，再加载并遵守 `superpowers:systematic-debugging`；收到审查意见并准备修复时，加载并遵守 `superpowers:receiving-code-review`。

技能导致暂停、改变执行动作或引入额外检查时，在进度更新中简短说明。技能流程与本 Prompt 发生冲突时，以 `AGENTS.md` 和本 Prompt 的授权边界为准，并记录裁决。

## 四、主控 Agent 的职责边界

你是调度者和质量门禁，不是实现者：

- 主控负责读取全量计划、维护 todo/台账、生成 task brief、派发 subagent、审查报告完整性、运行或复核最终验证以及决定是否进入下一 Task；
- 所有代码实现和修复都交给实现 subagent；主控不得直接修改业务代码来“顺手修一下”；
- 每个 Task 使用一个全新的实现 subagent，Task 之间不复用实现上下文；
- 同一时刻只能有一个实现 subagent 写工作树，禁止并行派发多个实现代理；
- 每个 Task 完成实现后，必须使用独立的新 reviewer subagent 审查；reviewer 不得修改代码；
- reviewer 必须同时给出“规格符合性”和“代码质量”两个独立结论；
- 最终再派发一个未参与实现的最强 reviewer，对本分支相对基线的全部改动做整体审查；
- 不要在每个 Task 后询问“是否继续”。除非真正 BLOCKED、需要用户裁决的计划冲突，或全部完成，否则连续执行。

## 五、模型分配

每次派发 subagent 时必须显式指定当前 Claude Code 可用的具体模型，并在台账记录模型名称。先根据当前环境把以下能力档映射到实际模型，不得使用含糊的“默认模型”：

- 标准实现档：Task 1、6、7、10、11、13；
- 最强实现档：Task 2、3、4、5、8、9、12、14，以及所有涉及并发、事务、租约、调度屏障、幂等或 PostgreSQL 查询计划的修复；
- 标准审查档：机械性配置、文档和局部工具任务；
- 最强审查档：Task 2、3、4、5、8、9、12、14及最终整体审查；
- 修复回路第 4～5 轮必须使用新的、最强能力实现 subagent。

如果环境只有一个模型，则所有 subagent 显式使用该模型，并在台账说明能力档降级事实；不要伪造不存在的模型。

## 六、启动检查

任何编辑前完成以下检查，并把结果写入执行台账：

1. 完整读取根 `AGENTS.md`；如存在 `CLAUDE.md`，确认它是否只是规则桥接；
2. 执行并记录：
   - `git branch --show-current`
   - `git status --short`
   - `git rev-parse --git-dir`
   - `git rev-parse --git-common-dir`
3. 使用 `superpowers:using-git-worktrees` 验证当前目录确实是隔离工作树且当前分支不是 `main`/`master`；当前路径已是功能工作树时不要再创建或切换工作树；
4. 检查 `.codegraph/`：若存在，在理解或定位代码时先用 CodeGraph，再按需读取源码；若不存在，使用 `rg`，不得主动初始化索引；
5. 确认 `backend/.venv` 可用。所有 Python、pytest、Alembic、Uvicorn、Dramatiq 和 pip 命令都必须显式使用 `backend/.venv` 中的可执行文件；
6. 如果 `backend/.venv` 缺失，先按 README 判断可否在授权范围内安全准备。若需要下载依赖、访问外网或新权限，立即报告 BLOCKED 并请求授权；绝不改用系统 Python；
7. 读取实施计划一次，建立 Task 1～14 的 todo；记录开始时的 `MERGE_BASE` 和当前 `HEAD`；
8. 对全部 Task 做一次前置冲突扫描，重点检查：文件重叠、迁移 head、模型/字段命名、队列和 Actor 注册、配置来源、API 契约、测试 fixture、受保护文件以及计划内前后依赖；
9. 若发现会阻止实施的冲突，合并成一份报告后暂停；若无阻断冲突，直接进入 Task 1。

不得因为现有工作树不是 clean 就擅自清理。先区分用户既有改动与本任务改动，后续每个提交只包含当前 Task 的允许范围。

## 七、初始化 SDD 工作区和台账

按照 `superpowers:subagent-driven-development` 技能定位其实际脚本目录，不要假设脚本位于仓库根目录。使用技能提供的等价命令初始化：

- `scripts/sdd-workspace PLAN_FILE`
- `scripts/task-brief PLAN_FILE N`
- `scripts/review-package PLAN_FILE BASE HEAD`

其中：

- `PLAN_FILE=docs/superpowers/plans/2026-08-16-work-citation-projection-concurrency-optimization.md`
- SDD 工作区应位于 `.superpowers/sdd/2026-08-16-work-citation-projection-concurrency-optimization/`
- 工作区必须已被 Git 忽略；不得把台账、brief 或审查包提交进仓库
- 台账首行必须是：`# SDD ledger — plan: docs/superpowers/plans/2026-08-16-work-citation-projection-concurrency-optimization.md`

如果技能脚本无法定位或执行，不要临时发明一套不兼容流程；报告精确错误并按技能的 fallback 指引处理。上下文压缩或会话恢复后，以台账和 Git 历史为准，从第一个未完成 Task 继续，不得从头重复。

每个 Task 的台账至少记录：Task 编号、状态、BASE、HEAD、实现模型、实现报告、测试命令和结果、审查模型、规格结论、质量结论、修复轮次、延后/搁置项及裁决理由。

## 八、固定执行顺序

严格按计划依赖串行执行，不因可见代码较少而打乱顺序：

1. Task 1：配置、ORM 与 Alembic 控制面基础
2. Task 2：作品请求代际、双租约与项目来源代数
3. Task 3：SQL 时间下推、集合式暂存与作品行锁原子交换
4. Task 4：统一 Dispatcher、8 槽背压与可恢复 P0 Barrier
5. Task 5：Run/Work Actor、双租约执行与即时补位
6. Task 6：Run 发布、作品导入与删除的可靠状态触发
7. Task 7：首次 URL 检查、每日复查与独立队列
8. Task 8：60 秒兜底、每日 04:00 维护、游标与 Nacos 热更新
9. Task 9：Projection API、可信覆盖、partial 与幂等重试
10. Task 10：存量作品状态引导、回填与增量对账工具
11. Task 11：可观测性、独立 Worker 与部署契约
12. Task 12：PostgreSQL 并发、查询计划与单项目 300 件容量验收
13. Task 13：Change-note、前端契约与运维文档
14. Task 14：完整验证、CodeGraph 同步与发布交接

Task 12 必须使用隔离的本地/测试 PostgreSQL 环境验证并发和查询计划，不得连接生产数据库。若没有已授权、可用的测试 PostgreSQL，不能用 SQLite 结果冒充；将该验收项明确标为 BLOCKED 并请求所需环境授权。

## 九、每个 Task 的强制执行协议

对 Task N 重复以下步骤：

### A. 生成任务上下文

1. 在 Task 开始前记录 `BASE=$(git rev-parse HEAD)`；
2. 通过技能脚本从实施计划生成 Task N 的独立 brief；
3. brief 是实现 subagent 的唯一计划来源。不要把完整计划、完整会话历史或其他 Task 的实现细节灌给它；
4. 只额外提供本 Task 依赖的已落地接口、全局约束、受保护文件列表、允许修改范围和报告路径；
5. 要求 subagent 先读根 `AGENTS.md`、brief 点名的文件、同模块测试/fixture，以及涉及接口时的现行 API 文档；存在 `.codegraph/` 时先用 CodeGraph。

### B. 派发全新实现 subagent

实现 subagent 必须：

- 只处理 Task N，不提前实现后续 Task；
- 遵循 Red-Green TDD：先运行/新增能证明目标行为缺失的失败测试，再做最小实现，再运行覆盖测试；纯迁移、文档、配置等按 `AGENTS.md` 采用替代验证；
- 先复用和安全提炼现有能力，不建立平行流程；
- 保护用户既有改动，提交前查看 `git diff` 和 `git status`；
- 使用有意义的 Task 级本地提交，不把受保护文件、SDD 工作区或无关改动放入提交；
- 将完整执行报告写入 `.superpowers/sdd/.../task-N-report.md`；
- 返回给主控的短消息只包含：状态、提交哈希、测试一句话摘要、concerns。

实现报告状态必须且只能是：

- `DONE`
- `DONE_WITH_CONCERNS`
- `NEEDS_CONTEXT`
- `BLOCKED`

完整报告至少包含：需求映射、改动文件、关键设计决定、Red/Green 证据、实际执行的验证命令及结果、提交哈希、遗留风险、是否触碰受保护路径。

遇到 `NEEDS_CONTEXT` 时，主控只补充完成当前 Task 必需的最小上下文后恢复该 subagent。遇到 `BLOCKED` 时，主控先验证阻断是否真实；能在授权范围内解决则派发新的诊断/实现 subagent，必须扩大权限或需要产品裁决时才暂停询问用户。

### C. 生成精确审查包

实现完成后记录 `HEAD=$(git rev-parse HEAD)`，用 `BASE..HEAD` 生成 review package，绝不能用 `HEAD~1` 猜测范围。审查包应包含：

- Task brief 路径；
- 实现报告路径；
- `BASE..HEAD` 的提交和 diff；
- 本 Task 全局约束与验收条件；
- 测试证据；
- 未提交工作树状态，用于发现遗漏或污染，但 reviewer 不得改动文件。

### D. 派发独立 reviewer subagent

Reviewer 必须独立核对代码和测试，不得仅复述实现报告。输出两个明确 verdict：

1. `SPEC_COMPLIANCE: PASS | FAIL`
2. `CODE_QUALITY: PASS | FAIL`

并按 `Critical / Important / Minor` 列出 findings。每个 finding 必须包含文件和精确行号、违反的计划/设计条款、实际风险及建议修复方向。还必须检查：

- 测试是否能在实现前失败、实现后通过，是否只是测 mock；
- 并发、锁、租约、幂等、代际、事务边界和失败恢复是否真实成立；
- SQL 时间过滤是否下推，是否存在 N+1、全表扫描、锁范围过大或外部调用占用事务；
- 配置是否遵循现有来源和 Nacos 热更新边界；
- API、迁移、Actor/队列注册、部署和文档是否同步；
- 是否误改或提交用户受保护文件；
- 是否存在范围外重构、重复实现、敏感信息或生产回退。

### E. 修复回路

- 两个 verdict 均为 PASS 且无 Critical/Important finding，才可完成 Task；
- Minor finding 写入台账的 deferred 区，可在最终修复波次统一处理；
- 属于计划强制要求但与设计/代码事实冲突的 finding，不得自行改写需求，汇总后请求用户裁决；
- Critical、Important 或真实验收缺口必须进入修复回路，最多 5 轮；
- 第 1～3 轮恢复原实现 subagent；第 4～5 轮改派新的最强实现 subagent；
- 每轮只修当前 findings，必须重新运行能覆盖修复的测试，将结果追加到 task report，并重新生成从本轮 BASE 到新 HEAD 的 scoped review package；
- 每轮都由 reviewer 重新审查，主控不得自行判定“应该没问题”；
- 第 5 轮后若只是非承重、低风险意见，可在台账写出证据和明确裁决后 park；若仍是承重的规格、正确性、数据安全、并发或可恢复性问题，则将任务标记 BLOCKED 并停止，不得假装完成。

### F. 完成 Task

只有在 Task 的实现、专项验证和审查门禁通过后，才把 todo 标记完成，并在台账记录最终 `BASE..HEAD`、提交列表、测试结果和 reviewer verdict。然后立即进入下一个 Task。

## 十、实现中的全局技术底线

除各 Task 细节外，始终检查以下不可退让条件：

- `geo_work_citation_projection_state` 按已确认设计改造成作品级投影状态；Run 级状态与作品级/项目级状态职责不得混淆；
- 作品默认回看窗口为 30 天且可配置；缺失 Run 状态的补偿窗口为 180 天，不得恢复成 366 天；
- 同一项目每日集中新增 300 个作品与存量作品 Scheduler 计算都必须纳入容量和公平性验证；
- 投影写入必须采用时间范围下推、集合式处理、作品级行锁及短事务；
- 运行时容量为 2 进程 × 4 线程，总计 8 槽，并落实计划定义的 7/1 配额、背压、双租约、P0 barrier 和即时补位语义；
- 采集/分析正常完成后的即时触发与 Scheduler 兜底不得重复制造任务风暴；
- Scheduler 保留 60 秒控制面兜底，并将 URL 周期复查和原每日维护逻辑安排在每日 04:00；首次 URL 检查仍应即时且走独立队列；
- 同域 URL 检查必须限速，外部 HTTP 不得处于数据库长事务；
- API 必须正确区分 `processing`、`stale`、`failed`、真实零值和 `partial`，重试需幂等；
- 存量 `geo_tracked_work` 必须可引导状态、补录 `geo_work_citation_daily` 与 `geo_work_citation_event`，并提供增量对账；
- 不为该日常维护在 `geo_monitor_schedule` 新增业务 schedule 行，除非实施计划明确改变了这一裁决；调度周期/参数遵循计划定义的现有配置与 Nacos 边界；
- 数值指标由 SQL/Python 确定性计算，LLM/Provider 字段不得覆盖；
- SQLite 单测不能替代 PostgreSQL 行锁、`SKIP LOCKED`、并发和 EXPLAIN 验收。

## 十一、最终整体审查与修复

Task 1～14 均通过任务级门禁后：

1. 从启动时记录的 `MERGE_BASE` 到当前 `HEAD` 生成完整 review package；
2. 派发一个从未参与实现的最强 reviewer subagent；
3. reviewer 必须对照完整实施计划、设计覆盖核对、全部任务报告、台账中的 deferred/parked 项以及全分支 diff；
4. 输出最终 `SPEC_COMPLIANCE` 和 `CODE_QUALITY`，并检查任务之间的接口拼接、迁移链、配置加载、Actor 注册、调度竞态、回滚路径、测试真实性和文档一致性；
5. 若存在需修复的 Critical/Important finding，只允许一个“最终修复波次”：派发一个新的最强实现 subagent 统一修复，运行受影响测试并提交；
6. 随后只进行一次针对这些修复的 scoped re-review；不得开启第二个无限修复波次；仍存在承重问题则报告 BLOCKED。

## 十二、最终验证

声称完成前必须加载并遵守 `superpowers:verification-before-completion`，以新鲜命令输出作为证据。至少执行计划 Task 14 指定的全部验证，并包括与实际改动相称的以下检查：

- 作品引用追踪专项测试；
- 受影响的 `backend/tests/geo_monitoring/` 回归；
- 必要时完整后端回归；
- Alembic `heads` 和 `upgrade head --sql`；
- PostgreSQL 并发/锁/查询计划/300 件容量验收；
- 配置、Actor、队列和部署契约检查；
- 文档标题、内部引用、敏感信息扫描；
- `git diff --check`；
- `git status --short`，区分任务改动与启动前受保护改动；
- 若 `.codegraph/` 存在且源码有改动，按 `AGENTS.md` 执行 `codegraph status`、`codegraph sync`、`codegraph status`；索引失败单独报告，不得伪装成功。

测试失败时不得先给完成结论。使用 systematic-debugging 收集证据、定位根因，再派发 subagent 修复并重验。对于因缺少授权环境无法执行的验收，明确列为“未验证/阻断”，不能写成“理论通过”。

## 十三、完成分支流程与最终输出

全部验证和最终审查通过后，使用 `superpowers:finishing-a-development-branch` 检查分支状态，但受本 Prompt 授权限制：

- 不 push；
- 不 merge；
- 不创建 PR；
- 不删除工作树或分支；
- 保留本地 Task 提交，等待用户决定后续集成方式。

最终只输出一份中文交付报告，先给结论，再给证据，至少包含：

1. 完成状态：`COMPLETE` 或 `BLOCKED`；
2. Task 1～14 状态表；
3. 本地提交列表与每个提交对应 Task；
4. 关键实现结果，特别是作品级状态、30/180 天窗口、8 槽与 7/1 配额、双租约、P0 barrier、04:00 维护、URL 队列、API 状态语义和存量回填；
5. 实际运行的测试/迁移/并发/容量命令及结果；
6. Task reviewer 与最终 reviewer 的双 verdict；
7. deferred/parked 风险及裁决依据；
8. 未验证项、环境限制或剩余阻断；
9. 工作树状态，明确哪些是启动前用户改动；
10. 下一步只给选择，不自行执行 push、merge 或 PR。

现在开始：先加载技能、完成启动检查与全计划冲突扫描；若无阻断冲突，连续执行 Task 1～14，不要停下来征询“是否继续”。
~~~
