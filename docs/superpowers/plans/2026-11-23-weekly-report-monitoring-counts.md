# 每周报告份数与调度证据分开展示实施方案

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 每周报告面板按报告覆盖的自然周，准确展示最新版本的生成、完成和失败份数，同时单独展示周一07:00调度的执行情况与关联缺口。

**Architecture:** 继续使用现有单副本 state-exporter。在现有核心结果快照中增加直接来自 `geo_report` 的只读汇总，保留原有依赖执行日志关联的批次指标；两组数据在第7面板分别展示，不相互覆盖。复用现有报告周期与版本身份规则，不新增数据库表、迁移、HTTP接口或后台进程。

**Tech Stack:** Python、SQLAlchemy 2.0、pytest/SQLite、Prometheus/promtool、Grafana。

**Spec:** 用户已明确“每周一上海时间07:00生成上一周报告”；本文“拟定统计口径”为本次增量设计。当前实现基线见[核心业务结果监控规格](../../geo-monitor/observability/核心业务结果监控规格与实施计划.md)、[部署说明](../../geo-monitor/observability/接入与部署说明.md)。

**状态（2026-11-24）：** 已按用户确认方案实施本地代码、测试、文档和部署准备；未构建镜像、未替换测试/生产容器、未应用生产新面板。勾选仅代表已完成的具体步骤，部署验收不借本地预览代替。独立审查发现的3项P1已补Red-Green回归并修复，最终命令结果见[增量部署与验收](../../geo-monitor/observability/每周报告监控增量部署与验收.md)。

## Global Constraints

- 周一07:00按 `Asia/Shanghai` 解释；报告覆盖上一自然周，周一00:00至下周一00:00，左闭右开。数据库边界使用UTC。
- 只有报告 `status=completed` 算完成；调度 `success`、消息入队和批次已扫描都不等于报告完成。
- 历史报告缺少调度关联时，展示可验证的报告份数，批次应生成数与完整性保持未知；不补造历史关联或应生成数量。
- 生产范围继续为 `environment=production`、`job=geo-production-application-metrics`；测试环境使用其独立job。每个查询分支和数据质量条件都必须隔离环境。
- 八面板数量不增加；修改第7面板，生产与测试UID分开维护。保留现有TSDB、测试配置、基础监控与通知路由。
- 不改变周一07:00的业务计划，不触发报告生成、补采、重试或真实LLM，不读报告正文或LLM快照。
- 不创建、切换、提交、合并或推送分支。生产部署是后续操作，本方案不构成镜像更新或业务容器重建授权。

## Review Focus

1. 同一项目旧版本completed、新版本failed或generating：选最新版本后再统计状态，不能取“最新已完成版本”制造绿色结果。由任务1测试固定。
2. 历史报告全部无调度关联：报告计数仍准确，但不能证明应出报告齐全。由任务1、2、3测试固定。
3. 下周手动重生成上周内容的报告：仍归属原内容周，不能因created_at变化挤入另一周。由任务1测试固定。
4. 周一07:00前、过创建宽限无调度、存在调度但报告处理中：分别展示未到期、漏调度、处理中，不能把零条记录直接判失败。由任务1、3测试固定。
5. 数据库失败、超时、达到查询上限、快照过期、测试数据同名：不得展示为正常零值或串入生产。由任务1、2、3测试固定。

## 已核实的问题与生产例子

2026-11-23只读核查得到：周报调度ID41，Cron为 `0 7 * * mon`，时区为 `Asia/Shanghai`。每周只有1次调度，一次可产生8份项目报告。

| 计划生成时间（上海） | 报告覆盖周 | 调度日志数 | 未删除报告版本记录 | 项目数 | 当前报告状态 |
| --- | --- | ---: | ---: | ---: | --- |
| 11月23日07:00 | 11月16日至22日 | 1 | 8 | 8 | 全部completed |
| 11月16日07:00 | 11月9日至15日 | 1 | 10 | 8 | 全部completed，其中两个项目各有两个版本 |

两周期报告均为 `report_type=weekly`、`template_code=competitive_periodic_v2`。上述历史报告的 `schedule_execution_log_id` 全为空，对应日志的 `business_status`、`business_expected_count` 也为空。

当前 `_weekly_report_window` 以调度日志为入口，`_load_reports` 只加载能关联到日志的报告。因此调度次数1是正确的，但这些已完成报告不能进入当前批次完成数。Grafana又将证据不足的报告计数隐藏成未知，用户看不到已经存在的8份报告。

## 拟定统计口径

### 1. 报告周期作为主行

主表按报告的 `period_start/period_end` 归属，不按报告记录创建周归属。展示最近两个已结束的内容周，指标标签仅使用 `last_week`、`week_before_last`，不把具体日期写进标签。

- 11月23日07:00计划生成11月16日00:00至11月23日00:00的报告；UTC边界为 `[2026-11-15T16:00:00Z, 2026-11-22T16:00:00Z)`。
- 11月30日07:00计划生成11月23日00:00至11月30日00:00的报告。
- 11月23日00:00至06:59，11月16日至22日这行可以显示已有报告数0，但计划状态必须为“未到生成时间”，不判失败。
- 跨周手动重生成仅改变原内容周的版本记录和最新状态，不把报告搬到重生成所在周。
- 计划时间复用调度配置计算，实际执行时间取调度日志；不把Unix时间戳再加8小时，不用日期或任务ID静态映射时刻。

### 2. 报告份数直接读取报告表

限定 `report_type=weekly`、`template_code=competitive_periodic_v2`，并精确匹配上述自然周的period边界；排除软删除报告。默认不将项目当前暂停状态或订阅开关用于删去历史报告事实。

同一报告身份使用现有五列：`project_id + report_type + period_start + period_end + template_code`。在未删除记录中按 `generation_no DESC, id DESC` 取最新版本，再统计其状态；PDF和HTML属于同一版本链，格式不拆分份数。

| 展示字段 | 定义 | 单位 |
| --- | --- | --- |
| 已生成报告 | 每个报告身份的最新未删除版本数 | 份 |
| 已完成 | 最新版本中status=completed的数量 | 份 |
| 待处理 / 生成中 / 失败 | 最新版本中pending / generating / failed的数量 | 份 |
| 全部版本记录 | 周期内全部未删除版本数 | 条 |
| 额外版本记录 | 全部版本记录减已生成报告 | 条 |
| 未关联调度的报告 | 最新版本中schedule_execution_log_id为空的数量 | 份 |

“已生成报告”是存在的报告记录数，包含pending、generating、failed；不代表成功生成可用文件。四种状态之和必须等于已生成报告数。

主表只统计已有事实，不推算历史应生成总份数。`已完成8 / 已生成8`应解释为“已有8份全部完成”；只在应生成对象和完成证据都齐全时，才能判定计划批次完整完成。

不同模板、single_run、monthly等不混入本次面板。该方案不修改报告中心API的版本筛选语义；批量汇总复用其逻辑身份和窗口排序规则，不能循环调用逐项目分页接口形成N+1。

### 3. 调度次数与批次验收单列

保留原 `geo_weekly_report_*` 的含义，不把原有“1次”改写为“8份”。原schedule_expected统计截至快照时已到期的计划次数，辅助列明确写为“应执行调度次数（已到期，次）”“实际调度次数（次）”。周一07:00前已到期次数为0，并单独展示即将到来的07:00计划时间；07:00后才计1次，避免再把未来计划总数与已到期次数混用。

原 `business_expected_count` 是批次应新建的报告行数，重用既有报告不重复计入，展示名改为“本批次应新建报告（份）”。它不是当时所有项目应出周报数；不能用今天的活跃项目数或订阅开关反推历史分母。

历史应新建数缺失时显示“未知”；关联缺失单列“历史批次关联不足”。当前代码已有的关联与计数记录流程继续使用，不新增反向匹配或日期猜测回填。

若已有报告仍pending/generating/failed，即使批次本次新建数为0，也不能将面板整体描述为“全部完成”。批次是否新建完成、已有报告最新状态分别展示。

### 4. 数据质量与结果判断

分开表达三种情况：

1. 数据读取成功，8份报告真实completed，但历史关联缺失：展示8份已完成，批次验收待核实。
2. 数据读取成功，但最新报告有失败或处理中：显示真实数量与状态，不回退旧completed版本。
3. 数据库失败、查询证据截断或快照过期：主表显示“数据不可用/未知”，不补0，不使用旧快照冒充当前结果。

`geo_report`没有partial_success或cancelled报告状态，不为它编造这些份数。这些结果仍由已有批次/调度证据分别表达。

### 5. 第7面板预期效果

标题建议为“每周报告生成与完成情况（份）”。主表优先展示：

| 报告覆盖周 | 计划生成时间（上海） | 已生成 | 已完成 | 待处理 | 生成中 | 失败 | 全部版本记录 | 批次验收 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 11月16日至22日 | 11月23日07:00 | 8 | 8 | 0 | 0 | 0 | 8 | 历史关联不足，待核实 |
| 11月9日至15日 | 11月16日07:00 | 8 | 8 | 0 | 0 | 0 | 10 | 历史关联不足，待核实 |

上述为已核查数据在新口径下的预期，不是已经上线的展示。辅助信息保留调度次数、应新建份数、额外版本数、未关联份数和数据新鲜度；不让所有列都依赖批次evidence_complete。

## 文件与职责

| 文件 | 修改职责 |
| --- | --- |
| `backend/app/observability/core_results.py` | 增加按内容周读取报告事实的有界SQL汇总，追加快照字段，保留原批次聚合 |
| `backend/app/observability/state_exporter.py` | 从同一缓存快照导出新增报告事实指标；scrape时不查询数据库 |
| `backend/tests/observability/test_core_results.py` | 周窗口、版本、状态、历史无关联、模板范围和查询上限回归 |
| `backend/tests/observability/test_state_exporter.py` | 新指标样本、失败不出绿色0、旧指标兼容回归 |
| `ops/observability/prometheus/scrape.example.yml` | 增量加入新指标保留名单 |
| `ops/observability/prometheus/tests/geo-application.test.yml` | 验证旧批次告警与新事实指标分离、数据质量门控 |
| `ops/observability/grafana/dashboards/geo-test-core-monitoring.json` | 更新第7面板及时间/单位说明，保持8面板 |
| `docs/geo-monitor/observability/核心业务结果监控规格与实施计划.md`、`接入与部署说明.md`、`ops/observability/README.md` | 实施后同步真实口径与上线步骤 |
| `docs/change-notes/weekly-report-monitoring-counts.md` | 实施后记录指标、面板影响与验证；不直接修改监测侧两份总API文档 |

生产现网第7面板是独立配置，实施时从现网备份增量更新，不能拿仓库测试JSON整份覆盖生产；`geo-production-core-monitoring`与`geo-test-core-monitoring`保持独立UID。

## Task 1: 增加按内容周统计的报告事实快照

**Interfaces:** 新增 `_weekly_report_inventory(db: Session, *, start: datetime, end: datetime, settings: Any) -> dict[str, Any]`。输出 `created`、`status_counts`（pending/generating/completed/failed）、`version_rows`、`unlinked_latest`、`query_complete`、`content_start`、`content_end`。

`collect_core_results_snapshot`追加 `weekly_report_inventory`，键为 `last_week`、`week_before_last`；现有 `weekly_reports`和`schedule_tasks`保持兼容。

- [x] 在`test_core_results.py`增加并运行失败测试：无关联的8份completed仍输出created=8、completed=8、unlinked_latest=8；原批次evidence_complete=0不变。
- [x] 增加并运行失败测试：10条版本记录对应8个报告身份时，version_rows=10、created=8；旧completed+新failed得到failed=1、completed=0；新generating同理。
- [x] 增加并运行失败测试：周一06:59与07:00前后、UTC边界、跨周重生成、软删除、PDF/HTML同版本链、其他模板和其他报告类型排除。
- [x] 在现有`_REPORT_TABLE`补足查询需要的标量列，使用窗口函数一次批量筛选最新版本，再按状态聚合；不得读取正文、快照或result_json，不逐项目查询。
- [x] 复用`_beijing_week`计算两个内容周，接入同一只读刷新事务。复用现有statement timeout和查询额度；超过额度时query_complete=0，不把截断数据当全量，也不在聚合前静默LIMIT。
- [x] 验证同一次完整查询中`sum(status_counts.values()) == created`、`version_rows >= created`、`0 <= unlinked_latest <= created`；有数据缺口时不发布可用的计数样本。
- [x] 运行本任务及原有核心结果测试，确认不改变日Run、任务去重与旧周报批次结果。

## Task 2: 导出兼容指标并接入保留名单

**Interfaces:** 新增以下Gauge，标签仅用`content_week`，状态指标另加有界的`status`：

- `geo_weekly_report_inventory_created`：已有最新报告份数。
- `geo_weekly_report_inventory_status`：最新报告状态份数。
- `geo_weekly_report_inventory_version_rows`：全版本记录条数。
- `geo_weekly_report_inventory_unlinked`：最新报告缺关联份数。
- `geo_weekly_report_inventory_query_complete`：报告事实查询是否完整，与历史批次关联是否完整分开。
- `geo_weekly_report_inventory_period_start_timestamp_seconds`、`geo_weekly_report_inventory_period_end_timestamp_seconds`：内容周边界。

旧批次指标名称、标签、含义不变。新指标固定统计当前周报模板，不增加项目ID、报告ID、具体日期或自由文本标签。

- [x] 在`test_state_exporter.py`先证明当前版本缺少新增样本；随后在`_core_result_families`从任务1快照输出上述指标。
- [x] 测试历史缺关联时仍导出8份completed；首次DB失败不导出0份；刷新失败保留旧快照并报告失败/过期；单副本Gauge不做多实例相加。
- [x] 保留原周报指标样本与测试断言，证明兼容。
- [x] 将全部7个新增指标名称增量加入scrape示例的保留名单；生成测试/生产环境各自的增量配置，保留既有指标。
- [x] 运行exporter专项、完整observability回归及promtool配置/规则测试。

## Task 3: 更新第7面板并固定展示验证

**Interfaces:** 主数量列消费`geo_weekly_report_inventory_*`；原`geo_weekly_report_*`仅用于辅助调度/批次列。原`generation_week=this_week/last_week`在查询中分别映射到`content_week=last_week/week_before_last`后关联；不按报告created_at或ID猜测周期。

- [x] 先记录现有查询遇到“8份completed但无关联”会隐藏数量的复现结果，作为展示回归基线。
- [x] 主数量列只受“本环境state-exporter up、DB刷新成功、快照未过期、inventory_query_complete=1”门控；不再受旧批次evidence_complete门控。
- [x] 应执行/实际列改名并标注单位“次”，应执行列注明仅已到期；报告数量标注“份”，版本记录标注“条”。关联不足显示在独立列，不覆盖主数量。
- [x] 周一07:00以前显示未到期；空周期显示无已生成报告，不显示全部完成。已有报告仍生成中/失败时显示其最新状态；批次缺证据仍显示待核实。
- [x] 为报告事实查询保留生产job/environment筛选，辅助条件、映射、备用查询也逐一检查；仓库测试配置保持测试筛选。
- [x] 在promtool中覆盖旧证据不足仍产生查看用unknown、事实8份不会消除unknown、新指标缺失不补零、测试同名数据不能进入生产。
- [ ] 在测试Grafana验证查询返回值及最终表格转换，检查列名/单位/时区/NaN映射与截图。不能只凭HTTP200宣布展示正确；第1—6、8面板及测试/生产UID保持。

周报不新增钉钉推送：现阶段4类生产通知和凌晨5个任务范围保持。历史批次unknown仍是查看信息，不把8份已完成替换为“本次应出报告肯定齐全”，也不批量外发历史异常。

## Task 4: 文档、生产验收与回滚准备

- [x] 实施后同步当前可观测性规格、部署说明、README及监测侧change-note；明确历史数量、最新版本与批次分母的区别。
- [ ] 在测试环境验证“1次调度→8份报告”“10条版本→8份最新报告”、旧completed/新failed、无关联、周一07:00前后及读取失败全部场景。
- [ ] 提供准确待部署镜像Tag/digest、仅state-exporter替换的影响、备份和回滚对象；取得对应生产变更授权后再执行。只改Grafana无法获得当前尚未导出的历史报告事实指标。
- [ ] 更新时先部署兼容的单副本state-exporter，再增量更新生产保留名单并验证抓取新指标，最后更新生产第7面板；API/Worker/Scheduler不为此重建，任务不重跑。
- [ ] 保存生产Prometheus配置、dashboard JSON及exporter原镜像引用；promtool通过后才热加载。确认11个应用目标、原有32个总目标和现有通知仍正常。
- [ ] 用只读SQL与新指标/面板三方对照本方案例子，核对版本、状态与UTC边界。确认无关联报告数量已显示、批次仍待核实。
- [ ] 在自然到来的后续周一07:00验证新调度的关联、应新建数与最终报告状态；这不是本方案阶段执行的smoke，也不为验收触发生成。
- [x] 源码实现验收后按仓库要求CodeGraph status/sync/status；检查git status、diff、凭据和乱码。未经明确要求不提交或发布。

回滚先恢复第7面板，再撤销新增保留名单项；旧批次指标始终保留。必要时将独立state-exporter恢复原镜像，保持单副本，确认抓取恢复。保留TSDB，不改业务数据，不执行数据库downgrade，不删除历史报告版本。

## 验证命令与通过条件

已实际运行与改动相称的pytest、promtool规则/表达式测试、配置语法检查及完整双周指标文本协议检查。完整远端配置文件/凭据/挂载验证留待获授权部署时执行。以下为可复现命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/observability/test_core_results.py backend/tests/observability/test_state_exporter.py --basetemp .pytest-tmp/weekly-report-counts
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/observability --basetemp .pytest-tmp/weekly-report-observability
git diff --check
```

监控环境另外运行实际promtool的`check config`、`check rules`、`test rules`；按本方案任务3检查Grafana最终表格和图像。通过标准是报告份数、调度次数、历史证据、数据质量分别准确，不要求所有格子变绿。

## 本地执行补充（2026-11-24）

- 原计划7个inventory Gauge外，追加 `geo_weekly_report_planned_generation_timestamp_seconds{generation_week}`，用于从真实调度配置显示07:00，避免硬编码偏移；没有新增业务任务或接口。
- 审查修复：导出边界合并同名metric family的样本后统一声明HELP/TYPE，不求和、不改旧标签/值；两内容周完整原始文本已通过promtool check metrics。
- 调度配置/执行日志读取不全时，各自对应的调度次数停止导出，批次结论unknown；历史关联缺失不遮挡健康的调度次数或直接报告份数。无批次日志时“本批次应新建报告”显示未知，实际批次明确记录0时保留0。
- 本机真实Grafana前端已验证groupingToMatrix/organize后的双周表格、中文列名/单位、上海00:00与07:00、8/10版本、最新failed/generating和未知映射并保存截图；尚未部署到测试Grafana/生产，不勾选对应远端步骤。
- 测试看板全局时区由browser固定为Asia/Shanghai，以满足用户明确“Grafana显示上海时间”；这也会影响其他面板的时间轴显示。其余7个panel对象未修改；生产原本已是上海时区，生产Patch不修改该设置。
- 部署材料、原镜像回滚引用、只读SQL已齐全；新镜像尚未授权构建，真实新Tag/digest及上线后三方验收仍待后续阶段。后续自然周一闭环不以人工触发报告代替。
