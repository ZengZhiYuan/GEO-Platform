# 周报 2.6 全部追踪文章历史引用数据：Claude Code 顺序执行 Prompt

将下面完整 Prompt 粘贴到当前功能工作树中的 Claude Code。该 Prompt 要求当前主 Agent 直接按实施计划 Task 1～5 顺序完成，不创建新任务、不并行委派、不提交、不推送。

~~~text
你是本次“周报 2.6 全部追踪文章历史引用数据”功能的实施 Agent。请直接在当前 Claude Code 任务、当前仓库、当前工作树和当前功能分支中，严格按已确认的实施计划顺序连续完成代码、测试、迁移、模板、文档和验收。

不要创建新的 Claude Code task，不要使用 subagent，不要并行派发实现，不要创建或切换工作树。除非遇到必须由用户裁决的真实阻断，否则完成一个 Task 的测试和自审后立即进入下一个 Task，不要逐阶段询问“是否继续”。

## 一、唯一目标与事实来源

目标：在 `competitive_periodic_v2` 周报第 2 章新增“2.6 全部追踪文章历史引用数据”，展示报告生成时当前未删除、且从各自入库时间起至报告周期结束前至少被引用一次的全部追踪文章；字段参照现有 2.4；正式报告失败重试和强制再生必须复用冻结快照，不能随实时数据漂移。

按以下优先级读取和执行：

1. 仓库根目录 `AGENTS.md`；如存在适用的嵌套 `AGENTS.md`，一并遵守；
2. 设计文档：`docs/superpowers/specs/2026-09-14-competitive-periodic-v2-historical-work-citations-design.md`；
3. 实施计划：`docs/superpowers/plans/2026-09-14-competitive-periodic-v2-historical-work-citations.md`；
4. 当前代码、同模块测试、fixture、Alembic 迁移链与现行报告文档；
5. 历史设计或计划只作背景，不得覆盖上述当前事实。

设计文档负责业务语义裁决，实施计划负责 Task 1～5 的执行顺序和验收清单。开始编辑前必须完整读取两份文档，不得只读取摘要。

如果设计、计划与当前代码存在真正冲突：先完成一次全局冲突扫描，将冲突位置、实际影响和建议裁决集中报告，然后暂停等待用户确认。不要边开发边零散追问，也不要自行改变已确认口径。

## 二、当前工作树与受保护输入

当前预期分支：

`dev-feat/zzy-add_historical_citation_data_for_all_articles_in_the_weekly_report`

当前工作树中以下未提交文档是本需求已确认的受保护输入：

- `docs/superpowers/specs/2026-09-14-competitive-periodic-v2-historical-work-citations-design.md`
- `docs/superpowers/plans/2026-09-14-competitive-periodic-v2-historical-work-citations.md`
- `docs/superpowers/plans/2026-09-14-competitive-periodic-v2-historical-work-citations-claude-code-prompt.md`

不得删除、还原、覆盖或把它们误判为无关脏文件。实现中可读取它们，但除非发现明确自相矛盾并获得用户确认，不修改设计和计划正文。

未经用户另行明确授权，不执行：

- `git commit`、`git push`、merge、rebase、创建 PR；
- 创建、切换或删除分支/工作树；
- `git reset --hard`、`git checkout --`、`git restore`、递归删除等可能丢失改动的操作；
- 访问生产数据库、生产 Redis、生产 Nacos、真实 Provider、真实 LLM 或任何可能付费的外部服务；
- 使用系统 Python、Conda 或其他项目虚拟环境。

## 三、开始前必须完成的检查

任何代码编辑前执行并记录：

```powershell
git branch --show-current
git status --short
git rev-parse --git-dir
git rev-parse --git-common-dir
```

然后完成：

1. 确认当前目录已经是功能工作树，分支不是 `main`、`master` 或 `test`；不要再创建工作树。
2. 确认上述三份未提交文档存在且内容可读。
3. 检查 `.codegraph/`：存在时理解或定位代码先使用 CodeGraph；不存在时使用 `rg`，不要初始化索引。
4. 确认 `backend/.venv/Scripts/python.exe` 与 `backend/.venv/Scripts/alembic.exe` 可用。
5. 检查 Alembic 当前单 head 是否为 `geo_monitoring_0061`。如果 head 已变化，不要抢占 `0062`；将迁移冲突作为阻断报告给用户。
6. 局部读取当前实现和测试：
   - `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
   - `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
   - `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
   - `backend/app/geo_monitoring/reports/storage.py`
   - `backend/app/geo_monitoring/reports/periodic_service.py`
   - `backend/app/geo_monitoring/reports/competitive_periodic_scope.py`
   - `backend/tests/geo_monitoring/reports/` 下计划点名的测试和 fixture
   - `docs/API接口文档.md` 的二期周期报告、强制再生、预览和订阅相关段落
7. 用当前代码复核以下事实：2.4 仅按本报告周期引用事件聚合且最多 5 篇；普通报告 API 会直接返回 `data_scope_snapshot`；强制再生当前依赖冻结 Run 范围和 LLM 审计数据。
8. 建立 Task 1～5 的执行清单。所有 Task 串行执行，不能提前实现后续 Task。

如 `backend/.venv` 缺失，或关键命令需要下载依赖、外网或额外权限，停止并报告精确阻断；禁止改用系统 Python。

## 四、必须遵守的实现口径

以下约束不可自行放宽：

1. 仅调整 `competitive_periodic_v2` 的 `weekly` 报告。
2. 2.6 放在 2.5 之后、第 3 章之前。
3. 候选作品为报告生成时项目内所有 `TrackedWork.is_deleted=false` 的作品。
4. 每篇作品的统计范围独立为：

   `WorkCitationEvent.business_at >= TrackedWork.created_at`

   且统一满足：

   `WorkCitationEvent.business_at < GeoReport.period_end`

5. 只展示历史引用次数大于 0 的作品；未被引用过的作品只参与 `active_tracked_work_count`，不生成空卡片。
6. 所有符合条件的作品全部展示，不截断为前 5、不抽样、不静默降级。
7. 引用次数使用 `COUNT(WorkCitationEvent.id)`；禁止累加 `matched_citation_count`。
8. 可见字段与 2.4 对齐：文章标题、发布平台、发布时间、引用平台、文章 URL、历史引用次数、最近引用时间、涉及问题数量和完整问题文本。
9. 2.6 不展示“非上周新发”标签，不调用 LLM，不修改任何确定性指标。
10. 不修改 2.1～2.5 的口径、排序、截断或文案。
11. 历史聚合必须使用批量 SQL；禁止按作品循环查询，禁止把全部事件读入 Python 后再按 `created_at` 过滤。
12. 使用 `WorkCitationEvent` 作为唯一引用事实；不要与 `WorkCitationDaily` 相加。
13. 预览实时计算且无副作用；正式报告首次生成冻结完整 2.6 快照。
14. 正式报告快照写入新的内部字段，不放入 `data_scope_snapshot`：
    - `report_work_citation_history_snapshot`
    - `report_work_citation_history_hash`
15. 快照必须在 Chromium/PDF/OSS 外部操作前以短事务提交；同一报告失败重试只读已保存快照。
16. 强制再生深拷贝来源历史快照和 hash，不查询实时历史数据。
17. 历史来源报告缺失、损坏或 hash 不匹配时返回现有 `40923`，不创建子版本、不回退实时查询。
18. 新内部快照不得进入普通报告 API、日志、错误详情、`data_scope_snapshot` 或 `report_llm_input_snapshot`。
19. 不升级现有 `data_scope_snapshot.scope_schema_version=3`；历史引用快照独立使用 `schema_version="1.0"`。
20. 不回填历史报告，不扫描生产数据。迁移只新增两个 nullable 列，downgrade 只删除这两列。

## 五、开发方法

开始实现前加载并遵守当前环境可用的以下技能：

- `superpowers:executing-plans`：按计划 Task 1～5 顺序执行；
- `superpowers:verification-before-completion`：完成声明前使用新鲜验证输出；
- 遇到 bug、失败测试或非预期行为时使用 `superpowers:systematic-debugging`；
- 如进行代码审查，使用 `superpowers:requesting-code-review`，但不得因此创建新 task 或并行实现。

如果某个技能在当前 Claude Code 环境不可用，记录该事实，并继续严格执行本 Prompt 中的等价流程；不要因为技能缺失而跳过 TDD、验证或自审。

所有可自动测试的业务行为使用 Red-Green TDD：

1. 先新增一个能证明目标行为缺失的最小失败测试；
2. 使用准确命令运行并记录失败原因；
3. 做当前 Task 的最小实现；
4. 运行同一测试确认转绿；
5. 运行当前 Task 的相关回归；
6. 查看 diff，确认没有提前实现后续 Task 或修改受保护文件；
7. 完成当前 Task 自审后进入下一 Task。

纯迁移和文档不制造人为失败，但必须执行结构、离线 SQL、引用、敏感信息和 diff 检查。

测试失败时先区分：目标 Red、实现缺陷、测试数据错误、环境问题、既有无关失败。禁止通过删除测试、降低断言、吞异常或改成只测 mock 来“转绿”。

## 六、固定实施顺序

### Task 1：历史引用聚合与快照 Schema

严格执行计划 Task 1，先创建失败测试，再新增：

- `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py`
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py`

必须实现并保持名称一致：

```python
WORK_CITATION_HISTORY_SCHEMA_VERSION = "1.0"

build_work_citation_history_snapshot(
    db, project_id, period_end, timezone
) -> dict[str, Any]

validate_work_citation_history_snapshot(
    payload, *, project_id, period_end
) -> dict[str, Any]

work_citation_history_section(payload) -> dict[str, Any]
```

必须使用 Pydantic 校验快照：报告身份、schema、work_id 唯一、计数非负、`citation_count >= 1`、`question_count == len(questions)`、`historically_cited_work_count == len(works)`。

测试必须覆盖：

- 本周无引用但历史有引用；
- `business_at < created_at` 排除；
- `business_at == created_at` 包含；
- `business_at == period_end` 排除；
- 软删除作品排除；
- 未引用作品不生成卡片；
- `matched_citation_count > 1` 仍只计一个事件；
- 平台和 Prompt 去重；
- 字段完整；
- 排序稳定；
- 6 篇以上全部返回；
- 两种空态；
- 非法快照不泄露原值并返回 `40923`。

Task 1 结束前运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
```

通过后检查 diff，再进入 Task 2。

### Task 2：接入 Context 与 Jinja 2.6

严格执行计划 Task 2，修改：

- `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`

顶层 context 新增：

```python
context["work_citation_history"]
context["section_statuses"]["work_citation_history"]
```

context 没有收到 `options["work_citation_history_snapshot"]` 时实时构建；收到时先校验身份和 Schema，再从冻结 `section` 深拷贝展示数据，不能查询实时历史数据。

模板标题固定为：

`2.6 全部追踪文章历史引用数据`

卡片沿用 2.4 视觉结构，并增加独立 class 供测试。确保长 URL/问题可换行、卡片尽量避免跨页拆分。空态必须区分无追踪作品和有作品但无历史引用。

测试必须证明 2.6 位于 2.5 与第 3 章之间、6 篇全部渲染、字段完整、Jinja 自动转义有效、2.6 不出现“非上周新发”。

Task 2 结束前运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py
```

通过后检查 2.1～2.5 相关断言未被改变，再进入 Task 3。

### Task 3：数据库字段与正式报告首次冻结/重试

严格执行计划 Task 3，新增：

`backend/alembic/versions/20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py`

迁移固定：

```python
revision = "geo_monitoring_0062"
down_revision = "geo_monitoring_0061"
```

为 `geo_report` 新增：

```text
report_work_citation_history_snapshot JSON NULL
report_work_citation_history_hash VARCHAR(64) NULL
```

同步在 `GeoReport` ORM 增加同名字段。

在 `storage.py` 实现首次冻结和复用：

- 首次正式生成：构建、Pydantic 校验、计算规范 JSON SHA-256、写 ORM、`db.commit()`；
- 已存在快照：校验 schema、project_id、period_end 和 hash；
- 再生报告缺少快照：抛 `40923`；
- 把已校验快照通过 `options["work_citation_history_snapshot"]` 传给 context；
- 提交发生在 PDF/Chromium/OSS 前；
- 不把快照合并进 `data_scope_snapshot`。

先写测试模拟第一次 Chromium 渲染失败，然后修改/删除作品和补充事件；第二次重试必须仍使用第一次保存的 2.6 section。

Task 3 结束前运行：

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k "work_citation_history_snapshot and retry"
```

必须确认单 head 为 `geo_monitoring_0062`，再进入 Task 4。

### Task 4：强制再生复制与 API/LLM 隔离

严格执行计划 Task 4，修改：

- `backend/app/geo_monitoring/reports/periodic_service.py`
- `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`
- `backend/tests/geo_monitoring/reports/test_api.py`
- 如事实包隔离测试最适合现有文件，可局部修改 `backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py`

在创建强制再生子版本前校验来源历史快照及 hash，并深拷贝到子版本。校验必须发生在 `db.add(child)` 前。错误详情只能返回报告 ID、字段路径和稳定 reason，不能包含 URL、Prompt 或快照正文。

同步更新现有 regeneration 测试 helper，为合格历史来源设置固定历史快照和正确 hash；不要让既有测试因新增前置条件全部退化成非法来源测试。

必须覆盖：

- 子版本内容相等但 JSON 对象独立；
- 子版本 hash 一致；
- legacy 来源缺失快照返回 `40923` 且不建行；
- hash、project_id、period_end 不一致均拒绝；
- Worker 再生路径不调用实时历史 builder；
- 创建响应、列表、详情均不返回两个内部字段；
- 完整 URL 和 Prompt 不进入 API payload；
- `build_report_source_optimization_fact_snapshot()` 不包含 `work_citation_history`、完整 URL 或完整历史问题。

Task 4 结束前运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py backend\tests\geo_monitoring\reports\test_api.py
```

通过后检查强制再生现有 current/previous Run、品牌范围和 LLM 审计复制行为未回归，再进入 Task 5。

### Task 5：Change-note、完整回归与 PDF 视觉验收

新增：

`docs/change-notes/competitive-periodic-v2-historical-work-citations.md`

change-note 必须准确记录：

- 2.6 章节和 `[created_at, period_end)` 口径；
- 只展示未删除且至少被引一次、全量不截断；
- 两个内部数据库字段；
- 普通 API 无新增响应字段；
- legacy 报告强制再生新增 `40923` 触发条件；
- migration -> API/report-worker 的发布顺序；
- 不回填历史报告；
- 实际执行的测试和验证结果；
- 集成分支后续同步总 API 文档与原型/API 映射的提示。

当前功能分支不要直接修改：

- `docs/API接口文档.md`
- `docs/原型功能_API映射整合精简版.md`
- `docs/change-notes/_integration-log.md`

除非当前分支在执行期间已被用户明确指定为文档集成分支。

运行专项和报告域回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py backend\tests\geo_monitoring\reports\test_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

然后运行现有 Chromium PDF 测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py
```

如果环境具备 Chromium，使用固定富数据夹具生成多页 PDF，至少包含 6 篇历史被引作品、长 URL、无发布时间、两个引用平台和长中文问题。逐页检查：

- 2.6 顺序正确；
- 6 篇全部出现；
- 卡片、长 URL 和长问题不越过页面；
- 页眉、页脚、页码正常；
- 2.1～2.5 和第 3 章未破坏。

如果 Chromium 环境不可用，明确记录“PDF 视觉验收未执行”的环境原因；不能把 HTML 测试冒充 PDF 视觉验收通过。

## 七、每个 Task 的自审门禁

每个 Task 完成后，由当前主 Agent 自己执行一次独立视角复核，不派发 subagent。复核至少回答：

1. 本 Task 的计划条款是否全部有代码或测试落点？
2. Red 测试是否因目标行为缺失而失败，而不是造数或导入错误？
3. Green 是否覆盖真实 SQL/模板/服务行为，而不是只断言 mock 调用？
4. 是否出现 N+1、全量事件读入 Python、事件与日表相加、错误计数或时间边界错误？
5. 是否破坏 2.1～2.5、冻结 Run、LLM 审计、API allowlist 或 OSS 生命周期？
6. 是否修改了计划外文件、受保护文件、总文档或用户已有改动？
7. 是否存在完整 URL/Prompt 被写入普通 API、日志、错误详情或 LLM 的泄露路径？
8. 当前 Task 的测试和 diff 是否支持进入下一 Task？

发现问题立即在当前 Task 内修复并重新验证。不要把承重问题推迟到最后。

## 八、最终验证与完成条件

全部 Task 完成后，加载并执行 `superpowers:verification-before-completion` 的要求，以新鲜命令输出为准。至少完成：

1. 计划列出的所有专项测试和整个 `backend/tests/geo_monitoring/reports` 回归；
2. Alembic 单 head 与离线升级 SQL；
3. Chromium PDF 测试及可用环境下的视觉检查；
4. `git diff --check`；
5. `git status --short`；
6. 最终 diff 逐文件审查；
7. 文档标题、内部引用、占位符和敏感信息扫描；
8. 确认没有修改总 API 文档、原型/API 映射和 integration log；
9. 如果 `.codegraph/` 存在且源码有改动，执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

如果 `.codegraph/` 不存在，记录“未启用 CodeGraph，按仓库规范跳过同步”。索引失败单独报告，不推翻测试证据。

以下任一情况存在时不得宣称 COMPLETE：

- 专项或报告域回归失败；
- Alembic 非单 head 或离线 SQL 失败；
- 2.6 仍截断、包含已删除/零引用作品，或时间边界不符合设计；
- 重试/强制再生仍查询实时历史数据；
- 内部快照进入普通 API 或 LLM；
- 迁移、change-note 或计划要求的测试缺失；
- 必需验证因环境缺失未执行且没有明确标为未验证。

## 九、最终输出格式

完成后只输出一份中文交付报告，先给结论，包含：

1. 状态：`COMPLETE` 或 `BLOCKED`；
2. Task 1～5 状态表；
3. 修改/新增文件清单及职责；
4. 业务口径结果：入库下界、周期结束上界、软删除、零引用、全量不截断、字段和排序；
5. 快照结果：首次冻结、失败重试、强制再生、legacy `40923`、hash 校验；
6. API 与 LLM 隔离结果；
7. 实际执行的测试、Alembic、PDF、diff、CodeGraph 命令与真实结果；
8. 未验证项、环境限制和剩余风险；
9. 当前 `git status --short`，区分本次实现与开始前的三份受保护文档；
10. 明确说明未提交、未推送、未合并、未创建 PR。

不要输出“应该通过”“理论无问题”作为验证结论。只依据本次运行得到的新鲜证据。

现在开始：先完整读取 `AGENTS.md`、设计文档和实施计划，执行启动检查与全局冲突扫描；如无真实阻断，直接按 Task 1 → Task 2 → Task 3 → Task 4 → Task 5 连续实施。
~~~
