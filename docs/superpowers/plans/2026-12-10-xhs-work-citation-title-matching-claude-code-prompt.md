# Claude Code 执行提示词：指定项目小红书文章按标题匹配

将以下内容完整粘贴到 Claude Code，或让 Claude Code 完整读取本文件后执行。

---

请直接根据已确定的设计和实施计划，完成“指定项目的小红书作品引用按标题匹配”的代码、数据库迁移、配套文档和相关测试。不要只分析、重复编写计划、仅给代码示例，或完成第一个任务后结束。

## 1. 工作目录、必读文档与执行方式

工作目录：

```text
D:\workspace\GEO-Platform\.worktrees\dev-feat\zzy-change_in_matching_rules_for_quoted_articles_on_xhs
```

开始前核对当前目录，执行 `git branch --show-current`、`git status --short`，阅读根目录 `AGENTS.md`、`CLAUDE.md` 及影响目录的补充规则，记录和保护已有改动。然后完整阅读：

1. `docs/superpowers/specs/2026-12-10-xhs-work-citation-title-matching-design.md`
2. `docs/superpowers/plans/2026-12-10-xhs-work-citation-title-matching.md`

设计定义业务含义与契约，实施计划定义 8 个任务、接口及验收；当前代码和测试用于核实实现事实。历史文档不覆盖本次已确定需求。上述文档和本提示词可能尚未被 Git 跟踪，仍是受保护的任务输入，不得删除或还原。

采用当前 Claude Code 会话内顺序实施，由你本人完成任务 1～8、测试、自查与交付，不默认启动子 Agent，不再要求我选择执行方式。计划首部提到的执行技能若在 Claude Code 不可用，使用等价的逐任务 TDD、验证和自审流程继续，不因工具名称不同停止。

在当前分支工作；不自动创建、切换、提交、合并、推送分支或创建 PR。实现与验证完成前，不在任务之间询问“是否继续”。

## 2. 明确的业务规则

1. 新增 `WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS`，默认空列表，按英文逗号配置项目 ID；非法、非正、越界 ID 和非空列表中的空项必须报错，合法重复 ID 去重。
2. 只有“项目已配置、追踪作品属于小红书、采集引用来源也属于小红书”同时成立，才使用标题分支；其他组合保留现有 URL 精确匹配。
3. 比较作品表 `geo_tracked_work.title` 与引用事实表 `geo_observation_citation.title` 的整理后完整值，不使用 URL/URL 哈希决定标题命中。
4. 标题整理只做设计规定的全角 ASCII/全角空格转换、首尾空白去除和连续空白压缩；保留大小写、标点、emoji、数字、词序和单个词间空格，不截断、不模糊匹配。
5. 进入标题分支后，标题为空、不相等或存在同名歧义时不命中，不能再以 URL 相等兜底。
6. `quoted_text` 完全不参与匹配，继续按现有方式保存、展示和导出；不要增加正文抓取、引文比对或 LLM 判定。
7. 小红书来源仅认可 `xiaohongshu.com`、`xhslink.com` 及带点边界的子域名；拒绝 `xiaohongshu.com.example.org`、`notxiaohongshu.com`。AI 回答平台、`content_social` 和 `site_name` 不能单独证明文章来自小红书。已认可短链不要求联网展开。
8. 相同项目、NULL 安全相同租户、未删除的小红书作品中，同一个整理后标题只有一篇时才允许标题命中；多篇同名则均不通过该标题自动归属。先判断完整库存唯一性，再应用分页、关键词、平台或 work_id 筛选；多条 URL 别名只算一篇作品，链接状态不佳的作品仍参与同名判断。
9. 保留作品 URL 入库去重、链接展示/验活、项目鉴权、租户隔离、软删除、Run 完整性与分析门禁，以及现有时间/平台范围。
10. 事件唯一键继续为 `(work_id, observation_id)`。同回答多来源命中同作品只计一个事件；总引用包含参考来源，实际引用只统计 `is_citation=true`，不改写原标记，不跨桶简单累加 Prompt 去重数。

真实项目 ID 和生产历史时间范围不是本轮开发的前置条件：使用隔离 fixture 验证配置能力，在 `.env.example` 保持空默认值，交付时说明部署者如何填入真实值；不要猜测或写死业务项目。

## 3. 按实施计划连续完成全部范围

按计划顺序实施，复用现有模块，不做平行流程或无关重构：

1. 配置校验、标题整理、来源边界及 SQL/Python 等价性。
2. 两表 `title_match_value`、项目匹配控制字段、索引、Alembic revision，以及作品/引用新数据写入。
3. 扩展现有 `work_citation_matching.py`，实现统一 `build_work_citation_matches` 关系，保留原 URL helper 作为互斥分支。
4. 接入实时统计、证据、两种导出及 Run/Work 的 SQLite/PostgreSQL 投影；实现规则快照、匹配代次和统一读取门禁。
5. 扩展现有回填脚本，支持派生值回填、受控规则切换、全范围重建、共用对账和条件发布。
6. 新增/导入/删除作品、批量 URL 修改及链接检查来源变化时，处理旧/新同名组；通过现有恢复与维护任务自动重建和发布。
7. 报告冻结元数据、旧 V1/V2 快照兼容、跨接口对账和性能验证。
8. 专项文档、README、`.env.example`、监测 change-note、最终回归与交付说明。

迁移父版本和拟定文件名须先与实际 Alembic head 核对，不能照抄旧编号制造第二个 head。计划中的新增函数、参数和测试文件是待实现内容，不要假定已存在。

## 4. 不可遗漏的实现与历史处理

- 索引使用标题前 128 字符帮助查找，匹配和唯一性仍比较完整标题；公共长前缀不能造成误匹配，不新增标题长度限制。
- 原 title 是事实，`title_match_value` 是派生值；区分空标题、尚未回填和派生值过期，不因派生值为空改变匹配分支。
- 项目控制表复用已有表，新增 `matching_policy_code`、`matching_generation`、`matching_published_generation`；规则代号使用 `url_v1`、`xhs_title_v1`。通用投影版本保持 2，不用全平台升版强迫其他项目重建。
- 配置期望与数据库目标不一致返回 `matching_policy_mismatch`；目标已登记但重建未发布返回 `matching_rebuild_pending`。实时与汇总读取使用同一门禁，统计不可用时为 null，不伪造零值；库存和链接状态保持原契约。
- 一个请求/任务冻结一次规则；最终返回或交换前复核。控制行先确保存在再锁定，避免并发初始化空行锁失效。发布同时校验目标规则、匹配代次和审计冻结的 source_generation，不覆盖旧 token/请求代次保护。
- Actor 暂存为空也要复核并发变化。不得通过项目独占长锁破坏不同作品的现有并行提交；锁序改动必须通过既有 PostgreSQL 并发测试。
- 新增同名 B 后，原唯一 A 的旧事件必须被清除；删除 B 后，A 要重新获得符合规则的历史引用。不能只处理新增/删除的那一行作品。
- 候选 Run 来自旧事件和原始来源的并集，包含以前没有命中的 Run。旧/新同名组、已请求但尚未完成的历史范围都要保留，不能被新任务默认 30 天窗口缩短。
- 同名组重建请求、库存变化及匹配失效在同一事务登记；消息投递失败可由既有持久状态恢复。不新增平行 Scheduler，不让每次同名变化都依赖人工跑脚本。
- 回填复用 `backend/scripts/backfill_work_citation_projection.py`，按计划新增 `--backfill-title-values`、`--switch-matching-policy`、`--expected-matching-generation`，保留原参数和输出键；新模式默认 dry-run 且不写库，只有显式 `--apply` 写入。
- 新模式的参数冲突、当前代次、时间边界和配置一致性按计划严格校验。相同未发布目标可恢复原代，重复执行幂等；不能把原 bootstrap 的 resume_cursor 改成另一种游标。
- 全部要保留的历史须重建并对账后才发布，不把普通 30/180 天默认窗口当成全部历史。新结果为零也要替换旧事件并重建旧日桶；非整日范围保留范围外事件。
- 对账比较实际事件键、每事件总/实际来源数、日桶、Prompt 去重、时间和覆盖，不能只比较总行数；审计或发布前任一代次变化都不得标为完成，“队列为空”不等于正确。
- 证据 `matched_alias_type` 新增 `title`；数据库 URL alias_type 仍只有 submitted/redirect/canonical，不把标题命中伪装为 submitted。
- 新历史快照 V3 和周报运营事实包 V3 的匹配元数据按计划实现；通用投影仍为 2。旧 V1/V2 模型、输出、规范 hash 和父快照复用保持不变，不给旧报告补猜当前规则，不将技术元数据展示到正文。
- 只修改必要后端及配套文档；仅证实枚举等契约确实影响前端时联动，不顺带重做页面或修改生成域。监测总文档留待集成，新增 `docs/change-notes/work-citation-xhs-title-matching.md`。

## 5. 开发方式与异常处理

- 如根目录存在 `.codegraph/`，先用 CodeGraph 理解/定位代码；不存在则用常规工具，不初始化索引，不以其他工作树索引代替当前源码。
- 写测试前阅读同模块测试和 fixture。每项可测试行为遵循先失败测试、确认因目标缺失而失败、最小实现、回归通过；不要把环境或 fixture 无关错误当作有效失败证据。
- 迁移、文档、配置和操作脚本执行风险匹配的结构/SQL/dry-run 验证，不为形式制造异常。
- 每个任务完成后更新实施计划真实进度；没有执行或仍失败的检查不勾选为完成。定期用中文说明已完成、发现的问题及下一项验证。
- 局部文件名、迁移编号或内部实现与当前代码有差异时，在保持业务与契约不变的前提下作最小适配并更新文档。只有影响核心口径或无法确定授权边界的冲突才提出具体问题，继续完成不受影响工作。
- 遇到失败先定位根因，不删除断言、降低边界、吞异常、强行跳过或伪造数据制造通过。区分本次回归与已有失败；持续修复本次范围问题，环境不足则明确报告剩余验证，不能用它结束其他可完成任务。
- 不新增不必要依赖，不复制现有作品创建、URL 别名、投影或对账能力，不把数据库大查询改成 Python 全量两两比较。

## 6. 运行环境与测试要求

所有后端命令使用本工作树的 `backend/.venv` 显式可执行文件，禁止系统 Python、其他项目环境或 Conda。PowerShell 输出和文本读写统一 UTF-8；Python 显式使用 UTF-8。SQLite 测试、Stub broker、mock HTTP 和 Fake LLM 沿用现有 fixture。

先完成各任务的新增失败/通过验证，再执行完整的相关专项回归。可用以下清单组织最终回归；先实现新增文件，再执行：

```powershell
$xhsTestTargets = @(
  'backend/tests/test_config.py'
  'backend/tests/test_nacos_config.py'
  'backend/tests/geo_monitoring/test_work_citation_matching.py'
  'backend/tests/geo_monitoring/test_work_citation_xhs_title_migration.py'
  'backend/tests/geo_monitoring/test_work_citation_models.py'
  'backend/tests/geo_monitoring/test_work_citation_urls.py'
  'backend/tests/geo_monitoring/test_work_citation_tracking_api.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_state.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_service.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_api.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_completeness.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py'
  'backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py'
  'backend/tests/geo_monitoring/test_work_link_checker.py'
  'backend/tests/scripts/test_work_citation_projection_backfill.py'
  'backend/tests/worker/test_work_citation_projection_actor.py'
  'backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py'
  'backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py'
  'backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py'
  'backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py'
)
& backend/.venv/Scripts/python.exe -m pytest -q @xhsTestTargets --basetemp .pytest-tmp-xhs-title
```

记录该命令实际收集、通过、失败、跳过的数量和退出码；不要只运行 `-k xhs` 就宣称相关完整回归通过。因改动触及的其他既有用例继续按实际影响补跑，已通过后不无理由重复全量运行。

迁移与差异检查分别执行并核对输出：

```powershell
backend/.venv/Scripts/alembic.exe -c backend/alembic.ini heads
backend/.venv/Scripts/alembic.exe -c backend/alembic.ini upgrade head --sql
git diff --check
git status --short
```

PostgreSQL 临时表、行锁、并发和索引计划只能在已确认的一次性隔离测试库验证，沿用 `MIGRATION_TEST_DATABASE_URL` 门控；配置键存在不等于连接目标已获确认。满足条件后执行：

```powershell
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_postgres.py backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py --basetemp .pytest-tmp-xhs-title-pg
```

缺少隔离 PostgreSQL 时，完成其他实现、SQLite 回归及 SQL 检查，明确列出无法执行的并发/索引验证；不以 SQLite 通过冒充 PostgreSQL 已验证，不勾选该验收已通过。

至少验证：未配置/非小红书旧规则、同标题不同 URL、同 URL 空/不同标题不兜底、引用文本不影响结果、同名组与筛选/空租户、多来源总/实际去重、增加/删除同名成员、180 天以前历史、零结果旧日桶清理、配置/匹配/事实代次竞争、dry-run 零写入、重复 apply 与失败恢复、报告旧快照 hash、跨接口和 XLSX 一致性、分页无逐作品额外查询。

## 7. 本轮执行边界

本轮执行的是开发和隔离测试。不要修改真实 `.env`、Nacos 或业务配置，不输出密钥，不调用真实采集平台或付费 LLM，不部署应用。

不要对当前业务数据库执行迁移、回填或规则切换，包括标记为 dry-run 的脚本调用；旧脚本模式可能模拟 DML 后回滚，不能仅凭名字当作纯只读。新增 CLI 的 dry-run/apply、迁移 roundtrip 等写入验证只限 fixture 或确认的一次性隔离测试数据库。生产启用、全历史重建与回滚交付步骤和命令，本轮不实际执行。

不要使用 `git reset --hard`、`git checkout --`、`git restore`、`git clean` 或其他丢失已有改动的操作；不要删除数据卷。存在用户原有修改时，只编辑完成本需求所需部分。

## 8. 完成前自查与最终输出

逐条复核设计验收表和计划覆盖表；核查所有旧 URL 调用点都已通过统一分支接入，不能只改一个接口。检查迁移、配置说明、专项对接文档、change-note、内部引用、敏感信息、乱码及最终 diff。已有 CodeGraph 索引按仓库规则同步，没有则跳过。

最后用中文给出：

1. 实施任务 1～8 的完成情况、必要偏差与实际修改文件。
2. 最终匹配规则、配置示例、新响应值及同名作品处理方式。
3. 新增行为的先失败/后通过证据，以及实际测试命令、通过/失败/SKIP 数量、退出码；未执行项及原因单列。
4. Alembic 实际 revision/head、SQL 与隔离迁移验证结果。
5. 新版 CLI 参数和从派生值准备、统一配置、dry-run、apply、对账发布到回切的操作说明；说明尚未对生产执行。
6. 剩余的环境验证、部署条件和已知准确性边界。

清楚区分“代码已实现”“哪些隔离测试已通过”“生产项目已启用/历史已重建”。没有生产操作就不能声称线上已生效；仍有关键验证缺失时不能声称全部验收通过。

现在开始读取规则和两份文档，按任务顺序完成全部可执行开发、测试和交付。
