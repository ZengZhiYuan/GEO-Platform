# Claude Code 执行提示词：作品总引用与实际引用改造

请直接实施“作品引用追踪总引用与实际引用双指标”功能，完成代码、迁移、隔离测试和配套文档。不要只分析、重复编写计划，或完成第一项任务后就结束。

## 工作目录与必读输入

工作目录：
`D:\workspace\GEO-Platform\.worktrees\dev-feat\zzy-reference_and_citation_indicators`

先检查当前目录、`git branch --show-current` 和 `git status --short`，读取根目录 AGENTS.md、CLAUDE.md 及影响目录中的补充规则，保护所有已有未提交和未跟踪改动。下面两份文档是任务输入，即使未跟踪也必须保留。

完整阅读：
1. `docs/superpowers/specs/2026-11-14-work-citation-total-and-actual-metrics-design.md`
2. `docs/superpowers/plans/2026-11-14-work-citation-total-and-actual-metrics.md`

以上路径相对工作目录。设计文档定义业务与契约，实施计划规定任务及验收，当前代码和测试用于核实实现事实。本提示词是本次执行要求。

采用当前会话顺序实施，不需要再让我选择执行方式；不默认创建子 Agent。若计划提到的专用 skill 在 Claude Code 中不可用，使用等价的逐任务 TDD、验证和自审流程继续，不因工具名称不同停工。

## 本次实施范围

在当前分支连续完成计划的全部 8 项任务，包括：
1. 数据模型、Alembic migration、旧值初始化、来源匹配索引；
2. Run/作品、ORM/PostgreSQL 临时表等全部投影写入路径；
3. 成功快照版本、覆盖范围、维护对账及状态并发保护；
4. 五个 JSON 读接口的双口径统计与完整 actual_ 字段；
5. XLSX 汇总和明细；
6. 新报告双口径及旧冻结快照兼容；
7. 历史回填脚本、双口径对账与受控覆盖发布；
8. 相关文档、回归验证和最终交付说明。

不得自行创建、切换、提交、合并、推送分支或创建 PR。不要发布应用，不要连接业务库执行迁移或历史回填，不要调用真实采集平台或付费 LLM。数据库升级执行只限已确认的一次性隔离测试库；生产操作本轮交付步骤和命令，不实际执行。

## 必须保持的业务定义

- 总引用：上传作品 URL/有效别名与 geo_observation_citation 匹配，不限制 is_citation。
- 实际引用：上述匹配结果中，只统计 is_citation=true。
- 总引用包含实际引用。不得把“命中过 true 的回答数”和“命中过 false 的回答数”直接相加作为总次数。
- 事件唯一键保持 (work_id, observation_id)。同一作品同一回答有多条来源、多个别名或同时有 true/false，最多形成一个总事件和一个实际事件。
- 原有对应出参字段名称、位置、类型保留，改为总口径；实际指标以原字段前加 actual_ 输出。
- 不新增 total_citation_count，不让旧 citation_count 继续表示实际口径，不建平行参考事件表。
- 保留项目/租户隔离、软删除、有效回答、分析就绪、事实完整性、URL 精确匹配、项目时区及左闭右开区间。
- 总/实际共用同一 query_scope。作品数、Prompt 数、天数各自精确去重，不跨桶简单累加。
- 保留采集适配器和原始 is_citation 语义，不全局删除其他业务的 true 筛选，不改变其他监测 KPI 或生成域采样口径。

以设计第 3 节数据集作为固定验收基准：项目库存 3，被引用作品数 2/实际 1，引用次数 5/实际 2，引用问题数 3/实际 1；作品 A 次数 4/实际 2、命中来源 6/实际 2、天数 3/实际 2。重复别名连接不能改变这些结果。

actual_ 必须等于相同原始事实和范围按旧 true 筛选算法重算的结果。如果旧投影本来漏失，不把其错误存量数字当作固定正确基线。

## 实施方法

- 先梳理现有调用链、所有写入/读取/回填消费点，再修改。优先复用已有模块和匹配/状态协议，避免平行流程、无关重构及当前需求不需要的扩展。
- 当前根目录有 .codegraph 时先用 CodeGraph；没有则用常规定位工具，不初始化索引。若 CodeGraph 返回其他工作树的结果，核对相关源码一致性，以当前分支为准。
- 写测试前阅读同模块测试与 fixture。针对行为变更先增加会因目标功能缺失而失败的测试，确认失败原因，再最小实现并运行回归。
- 迁移与文档按仓库要求做对应验证，不为了形式制造失败测试。
- 计划中的测试名、函数签名和迁移编号是拟实施内容，先核对实际代码与 Alembic head；不要假定它们已经存在。
- 若当前实现与计划局部不同，在不改变用户业务定义和接口契约的前提下作最小适配，并同步文档。遇到影响核心口径的矛盾才提出具体问题；环境缺失时继续不依赖该环境的工作。
- 持续更新实施计划的进度和真实验证结果；仅在对应实现与验证完成后勾选任务，不提前勾选。
- 定期用简洁中文报告进度，说明已完成、发现的问题和下一步验证。

## 不可遗漏的实现细节

1. Event 增加 actual_matched_citation_count，总/实际都按 citation_id 去重；同步 PostgreSQL 临时表 DDL、选择列、复制列和 SQLite 序列化。
2. Daily 增加设计规定的实际次数、来源条数、Prompt 数、首次/末次时间及约束。跨平台趋势的 Prompt 数从事件精确去重。
3. 来源 URL 哈希及 legacy URL 两项部分索引覆盖全部来源，不只覆盖 true；核对隔离 PostgreSQL 查询计划。
4. 投影版本升级为 2；旧 actual 字段可由原实际数据初始化，但不得把未重建旧数据的版本直接改成 2。
5. 区分请求版本与成功快照版本；成功扫描上界不能用任务完成时间冒充。复用代次、token、租约、source_generation、别名指纹、屏障和原子交换保护。
6. 按设计第 6 节逐字段落实 6 个接口，不能只增加 citation_count 的实际字段而遗漏作品数、问题数、时间、天数、预览及信源统计。
7. 详情原本没有 citation_summary.citation_count，保持该结构；作品列表的 total 是库存总数，不加 actual_total；证据分页才新增 actual_total，且它是整个范围的实际回答数。
8. 证据 matched_citations 包含全部匹配来源，每条新增 is_citation；实际预览从完整实际集合产生，不能只过滤总预览或当前页。
9. complete/partial/unavailable 的原有语义保留，两套指标同范围；未知不填 0。XLSX 原列及顺序保留，新增实际列追加，继续处理公式注入。
10. 新作品引用报告使用双口径；V1 历史报告和强制再生保留原快照、原值与原版本。缺失旧 actual 信息不得假填 0，缺失/损坏快照不得回退实时查询。
11. 维护对账的范围与成功快照覆盖区间一致，不能把全历史事件数和最近 30 天任务计数混比。
12. 不修改无关前端页面、生成域能力或监测总文档；按计划更新专项 API 文档、生产实施说明和监测 change-note。

## 历史回填要求

改造现有 backend/scripts/backfill_work_citation_projection.py，不另建同功能脚本。

- 保留既有参数及输出键，按设计增加 --finalize-work-coverage 和 actual 对账/覆盖结果。
- 显式时间范围内的旧 completed Run 也要重算，不只补缺失状态。
- 对账按事件键和数值比较，能识别“总量相等但实际标记分布错误”，不能仅比较总行数。
- 冻结截止点、项目来源代次、作品代次和别名指纹；全部批次及对账成功后，受控发布已验证的成功版本和覆盖区间。
- 遇到有效租约、新请求、删除/purge、来源或指纹变化时，不覆盖其他任务或错误标为完成。
- 非整日范围保留范围外事件，并按完整受影响日桶重建和校验。
- 默认不带 --apply 的 dry-run 会执行模拟 DML 后回滚，并非纯只读；本轮也不得对当前业务库擅自运行。
- 单作品重试默认 30 天、批量脚本默认 180 天，不把默认窗口冒充全历史。
- --bootstrap-work-states 只补缺失状态；--resume-cursor 仅属于现有 bootstrap，不虚构为 Run 回填续跑参数。
- 隔离测试覆盖重复 apply 幂等、失败批次回滚、已提交批次保留、冲突不发布、零事件成功、未来 end 截断和失败退出码。
- 历史来源事实缺失时如实报告，不猜测补造，也不擅自重新付费采集。

## 验证与环境

全部后端命令使用当前仓库 backend/.venv 的显式可执行文件，禁止系统 Python、Conda 或其他项目环境。文本读取、写入和命令输出使用 UTF-8。

按计划运行各任务专项，最后运行相关完整回归：
~~~powershell
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring backend/tests/scripts/test_work_citation_projection_backfill.py backend/tests/worker/test_work_citation_projection_actor.py --basetemp .pytest-tmp
backend/.venv/Scripts/alembic.exe -c backend/alembic.ini heads
backend/.venv/Scripts/alembic.exe -c backend/alembic.ini upgrade head --sql
~~~

迁移、并发或共享状态影响到其他测试时按实际范围补充回归。PostgreSQL 的临时表、并发、锁及索引验证只能使用已确认隔离的测试环境；环境不可用时明确列出未执行项，不用 SQLite 通过冒充 PostgreSQL 已验证。

不要通过删断言、跳过关键测试、放宽边界或屏蔽异常制造通过。完成前核对总/实际跨接口对账、原字段兼容、代码范围、内部链接、敏感信息、乱码、git diff --check 和最终 diff/status。若当前工作树已有 CodeGraph 索引，按 AGENTS 要求同步；不要创建索引。

## 最终交付

完成后用中文给出：
1. 已实现内容与实际修改文件；
2. 6 个接口原字段的新含义及新增 actual_ 字段；
3. 实际执行的测试/迁移验证、结果、失败或未执行项；
4. 历史重建使用的新版脚本参数、先模拟后 apply 的操作说明、对账成功条件和回滚边界；
5. 尚需在隔离 PostgreSQL或生产发布阶段执行的事项。

清楚区分“代码完成”“隔离测试通过”和“生产历史数据已重建”。本次没有授权执行生产迁移、生产回填或发布，不得把开发完成写成生产数据已补齐。现在开始实施，持续完成全部可执行任务。
