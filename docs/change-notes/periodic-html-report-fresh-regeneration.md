# 二期周报 fresh 重生成与交互式 HTML 报告

日期：2026-09-17
分支：`dev-fix/zzy-update_work_report_template`

## 变更摘要

1. `POST /api/geo-monitoring/projects/{project_id}/reports/periodic` 的
   `force_regenerate=true` 语义由「基于父版本冻结范围重放」改为「按请求周期 fresh 重算」：
   每次成功受理都在**受理时**解析并冻结请求周期的数据范围，写入新的 schema v4 快照，
   在项目行锁内分配 `max(generation_no)+1`，并新建一行报告；**不再要求来源报告已完成、
   合格**，也不再复制来源的任何事实。
2. 新生成的 `competitive_periodic_v2` 周报产物格式为**自包含 HTML**（`format=html`）；
   历史 `format=pdf` 报告保持合法、可查询、可下载、可重试，不重命名、不批量转换。
3. 报告版本序号改为**跨格式连续**：逻辑版本键不再包含 `format`，第 N 版文件名为
   ASCII `(N)` 后缀置于扩展名前。
4. 周报第 1.2 节趋势图改为**交互式**：指标 / 核心词 / 平台三个单选框、本期与对比期图例、
   鼠标与键盘均可触发的明细浮层；曲线数据全部由后端预计算，浏览器只做切换展示。
5. 八项趋势指标统一在指标层先排除品牌导向问题（`Observation.contains_brand = true`），
   与数据大盘复用同一套确定性指标注册表与计算引擎。

## 接口契约变化

### 创建 / 强制重生成（`force_regenerate=true`）

仅二期模板 `competitive_periodic_v2` 走新的 fresh 路径；一期 `structured` 强制再生保持既有
状态机不变（其 `completed` 分支对非二期来源仍以 `40923` 终止，本特性不改写一期行为）。

每次成功受理：

- 在受理时解析请求周期的本期 / 对比期 Run 集合、Prompt 范围、平台与指标口径并冻结；
- 在共享项目行锁（`lock_project_configuration`，与 Monitor Setup / Run 创建同一把锁）内
  读取同逻辑键的最大 `generation_no`，分配 `max(generation_no)+1`；序号不回收
  （含失败、进行中与软删除行）；
- 新建一行 `status=pending` 的报告并提交，**提交后**才投递 Worker（broker 调用不在数据库
  事务内）。

不再基于最新版本的状态做决策：最新版本为 `pending` / `generating` / `failed` / `completed` /
软删除都各自新建下一代，不返回 `reused`。旧前置条件——「来源必须是已完成、具备完整冻结
范围的二期 PDF，否则 `40923`」——**在 force 创建路径上被移除**；来源快照为 v1、字段缺失、
元数据不一致、`current`/`previous` 为空都不再阻止新建（来源快照不被使用也不被修改）。

请求周期无可用数据时（冻结 Run 集合为空，或勾选 Prompt 范围内无有效观测）返回
`action=no_data`，不建档、不投递。

并发：同号冲突由数据库唯一键 `uq_geo_report_period` 兜底，服务只重试「分配版本号 + 插入」
（上限 3 次），绝不合并为 `reused`，也不返回 500；重试耗尽返回 `40923`「强制再生并发冲突，
请稍后重试」。

### 错误码 `40923` 的适用范围变化

`40923`（HTTP 409）的触发条件收窄为**报告行自身的冻结范围不可用**：

- force 创建路径不再因「来源快照不合格」返回 `40923`（该前置条件已移除）；
- Worker 消费某一行时其**本行** `data_scope_snapshot`（v2 / v3 / v4）版本不受支持、
  缺少运行集、v4 缺少 `scope_origin` / `scope_materialized` 等，或 legacy replay 行缺少
  必需的 2.6 冻结快照时，仍返回 `40923`，绝不回退实时数据；
- force 并发冲突重试耗尽时也返回 `40923`（文案为「强制再生并发冲突，请稍后重试」）。

`details` 仍只携带 `report_id`、`scope_schema_version`（若有）与缺失 / 非法字段，不泄露
Run ID 与 LLM 审计内容。

### `force_regenerate=false`（幂等语义不变）

- 同逻辑键已存在记录时，按最新版本状态返回 `completed` / `generating` / `reused` /
  `deleted`，**绝不新建版本**；
- 无任何记录时才创建第一版（`generation_no=1`，`action=created`）。
- `enqueue=false` 行为不变（建档保持 `pending` 但不投递 Worker）。

### 响应语义

| 字段 | 说明 |
| --- | --- |
| `action` | 无历史版本时为 `created`；存在前驱版本时为 `regenerated` |
| `source_report_id` | 受理时最新版本的报告 ID；无前驱时为 `null`（**仅审计指针**） |
| `report.supersedes_report_id` | 同上，写入新版本行（**仅审计指针**） |

`source_report_id` / `supersedes_report_id` 只表示版本链上的前驱关系，**不再蕴含数据继承**：
新版本的数据范围、2.6 作品引用历史快照与第 3 章 LLM 结果全部由新版本自行生成并冻结，
不复用父报告；同一报告重试时读回本行已保存结果，不重复调用 LLM。

### 产物格式与版本命名

- 新建 `competitive_periodic_v2` 周报写入 `format=html`（首选格式由
  `template_registry.preferred_periodic_format` 单点定义，API / 存储 / Worker 不重复硬编码）；
- `competitive_periodic_v2` + `weekly` + `pdf` 仍合法（历史报告与历史重放），
  `structured` 及其它报告类型不受影响；
- 逻辑版本键为 `project_id + report_type + period_start + period_end + template_code`，
  `format` 不再参与；
- 文件名规则：第 1 版无序号后缀，第 2 版起在扩展名前追加 ASCII `(N)`，例如
  `示例品牌 2026 年第 33 周品牌竞争分析报告(2).html`；文件名总长仍受 255 字符约束，
  超长时截断品牌名前缀；
- 历史 `（第 N 版）.pdf` 全角命名**不重命名**，历史 PDF 不批量转换。

### 版本范围归并（`version_scope`）

- `version_scope=latest`：按上述逻辑键（**不含 `format`**）分区，只保留每区
  `generation_no` 最大的未删除行。历史 `generation_no=1/pdf` 与新 `generation_no=2/html`
  因此归入**同一条版本链**；`is_latest` 标记同口径（历史 PDF 行在新 HTML 版本存在时
  不再被判为 latest）。
- `version_scope=all`（默认）：返回完整历史，PDF 与 HTML 行各自保留真实 `format`、
  文件大小与下载信息。

### 受理时冻结的数据范围（schema v4）

force 新建版本写入 `scope_schema_version=4`、`scope_origin=fresh_period_request`、
`scope_materialized=true`，冻结内容：

- 本期 / 对比期 Run ID 集合、Prompt ID 范围与冻结 cohort 锚点的 Prompt 集版本；
- 平台 code、周期边界与时区、对比期边界；
- 指标定义指纹（`metric_definition_fingerprint`）与冻结品牌比较范围；
- 第 1.2 节筛选维度 `trend_filter_scope`（核心词分组及其 Prompt ID 集、平台列表）。

消费规则：

- Worker 只从本行冻结范围重建当前 / 上期 / 合并窗口，不触发实时 cohort 解析；
- 受理之后新增的 Run、Prompt、回答**不进入**已排队报告；需要纳入时由后续 force 请求
  重新取数并生成新版本；
- 快照不合格（版本不受支持、缺少运行集、v4 缺少物化标记等）在冻结入口统一 `40923`，
  绝不回退实时数据；
- v2 / v3 历史快照仍受支持（历史重放路径），其缺失必需快照时维持既有 `40923` 安全失败。

### 第 1.2 节交互式趋势图

- 三个单选控件：**指标**、**核心词**（含「全部核心词」）、**平台**（含「全部平台」）；
- 图例：本期（实心点）与上期（空心点）；
- 浮层（鼠标悬停与键盘聚焦均触发，`role=status`）：日期、`本期/上期` 标记、格式化后的
  指标值、分子 / 分母、自然样本数（organic 回答数）、排除的品牌导向回答数；
- 可选指标八项：提及率、首位提及率、Top3 提及率、Top10 提及率、声量占比 SOV、
  被提及时平均排名、排名竞争力、综合排名；
- 四种筛选组合（全部×全部、单核心词×全部、全部×单平台、单核心词×单平台）全部由后端
  预计算，按 `指标|核心词|平台` 键查表；
- 浏览器**只切换后端预计算序列**：不做任何业务指标计算、不发任何网络请求；HTML 自包含
  （无 CDN、外部字体、远程脚本），离线打开仍可交互；
- 打印 / PDF 场景固定展示默认组合（提及率 · 全部核心词 · 全部平台）的数据表与筛选说明，
  隐藏交互控件；无脚本环境可读同一张表。

### 指标口径（八项指标共用 organic 样本池）

- 八项指标统一在指标层（`backend/app/geo_monitoring/reports/report_trend_dataset.py` 组合
  `backend/app/geo_monitoring/services/metric_engine.py` 的确定性聚合）先排除品牌导向问题，
  分子、分母、比率、平均排名、得分与综合排名**共用同一自然样本池**；
- 品牌导向问题只进入 `MetricQuality` 的「排除品牌导向」计数，不进入任何业务指标分母；
- 与数据大盘复用同一套指标注册表与计算引擎（含综合排名的 competition ranking 并列规则）；
- 分母缺失或无有效名次返回 `null`，**绝不补 0**；`null` 点不绘制数据点、不参与缩放，
  但曲线跨缺口**平滑连接**（2026-09-21 修订，见 `2026-09-21-periodic-trend-gap-connection.md`）；
- 名次位置类指标（`average_rank`、`comprehensive_rank`）Y 轴反向（名次 1 显示在最上方）；
  `rank_score` 是排名竞争力**得分**（越高越好），Y 轴**不反向**。

### 交付与响应头

- 正式 HTML 通过既有 OSS upload / confirm 链路上传，`content_type=text/html; charset=utf-8`；
- 周期预览（`POST /api/geo-monitoring/projects/{project_id}/reports/periodic/preview`）返回
  `text/html; charset=utf-8` 与加固响应头：`Cache-Control: no-store`、
  `X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none';
  img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none';
  font-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'`；
- 下载接口（`GET /api/geo-monitoring/reports/{report_id}/download`）继续强制 `attachment`，
  `Content-Disposition` 同时给出 ASCII `filename="…"` 回退与 RFC 5987 `filename*=UTF-8''…`
  百分号编码，纯中文名不再触发响应头编码错误或注入；
- **不新增任何公开 / 匿名 URL**；租户访问校验、报告下载权限与 OSS 凭证边界、255 字符文件名
  限制全部保持不变。

## 影响范围

### 页面 / 原型覆盖

- 报告中心（`GET /projects/{project_id}/reports`）的列表项与详情响应中的 `format` 不再恒为
  `pdf`；页面需**按响应中的 `format` 选择预览 / 下载处理**（HTML 走浏览器内预览或下载后
  本地打开，PDF 维持既有查看方式），不得按文件后缀或历史假设硬编码。
- 第 1.2 节交互由 HTML 报告自身提供，**不新增任何趋势查询 API**；报告中心无需为交互图
  额外请求接口。
- 报告名称由历史 `（第 N 版）.pdf` 全角后缀变为 ASCII `(N).html`，原型 / 页面文案中的
  示例名称与筛选说明需同步。
- 本次**未修改** `frontend/` 代码（当前前端无报告中心调用点）。

### 生命周期 / README / 配置 / 部署

- 无新增环境变量、无新增配置项、无 Worker 队列或调度变更；二期订阅周报的触发方式与
  `geo_schedule` 表控不变。
- 依赖：HTML 产物不再经过 Chromium；PDF 历史报告与历史重放继续走既有 Chromium-only 渲染。
- `README.md`「周期报告与报告中心」段落仍写「唯一键 `project_id+report_type+period_start+
  period_end+format`」「渲染 PDF」「当前唯一 head 为 `geo_monitoring_0059`」，与本特性分支
  后的实现不一致，需在集成阶段一并更新（本分支按任务范围未修改 README）。
- 升级前备份数据库与报告目录 / 对象存储；历史 PDF 无需任何转换或搬运。

## 迁移与回滚

### `geo_monitoring_0064`（revises `geo_monitoring_0063`）

> 同步 `origin/test` 时，`0063` 已被「域名规范站点名」迁移占用，本迁移顺延为 `0064`，
> 接在其后；变更内容与此前一致。

只对 `geo_report` 重建两个约束：

1. `uq_geo_report_period` 由「含 `format` 的七元组」改为逻辑版本键
   `(project_id, report_type, period_start, period_end, template_code, generation_no)`；
2. `ck_geo_report_type_combo` 的周期分支由 `format = 'pdf'` 改为 `format IN ('pdf','html')`。

不新建 / 删除表，不新增 / 删除列，不改动历史报告的 `format`、`file_name`、`generation_no`、
`status`、`oss_id` 或存储路径，不触碰任何历史数据行。PostgreSQL 使用直接 DDL；SQLite 使用
batch 表重建。`downgrade` 精确恢复原约束（含 `format` 的七元组 + 周期仅允许 `pdf`）。

### 回滚注意事项

- 0064 之后数据库中可能合法存在 `format=html` 的周期报告行。执行 `downgrade` 会重新加回
  「周期报告仅允许 `pdf`」的检查约束，届时这些行会导致迁移**显式失败**。
- 因此**应用回滚不默认执行数据库 downgrade**；确需降级时须先按业务确认并显式处理这些
  `html` 行（例如导出留档或改为历史产物形态），再执行迁移降级。
- 升级前备份数据库与报告目录 / 对象存储。

### 离线 SQL 说明

`alembic upgrade head --sql` 无法整体渲染，原因是**既有**迁移 `0058` 带有离线守卫
（`RuntimeError: offline --sql for geo_monitoring_0058 is not supported: the fingerprint
refresh recomputes values in Python; run online`），与本特性及 0064 无关。可渲染部分为
`0059:0064` 区间，其中 0060 / 0061 亦按既有约定在离线模式下跳过数据回填。

## 测试与验证

本任务实际执行并记录的输出：

```powershell
# 报告专项回归
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
# → 638 passed, 1 skipped, 2 warnings in 88.24s (0:01:28)

# 浏览器相关文件分别执行（确认哪些真实浏览器执行、哪些仍跳过）
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py --basetemp .pytest-tmp
# → 11 passed, 2 warnings in 13.73s（真实浏览器：Edge 通道）
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py --basetemp .pytest-tmp
# → 8 passed, 2 warnings in 8.46s（含 2 项经系统 Edge 真实出 PDF 的冒烟）
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_html_to_pdf_smoke.py --basetemp .pytest-tmp
# → 1 skipped, 1 warning in 0.46s（本文件无安装浏览器回退，仍跳过）

# 迁移头
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
# → geo_monitoring_0064 (head)

# 离线 SQL（从 backend/ 目录执行，DATABASE_URL 指向 postgresql+psycopg2）
backend\.venv\Scripts\alembic.exe -c alembic.ini upgrade head --sql
# → 失败（既有 0058 离线守卫，与 0064 无关）：
#   RuntimeError: offline --sql for geo_monitoring_0058 is not supported:
#   the fingerprint refresh recomputes values in Python; run online

backend\.venv\Scripts\alembic.exe -c alembic.ini upgrade geo_monitoring_0059:geo_monitoring_0064 --sql
# → 成功渲染，0064 段输出为：
#   ALTER TABLE geo_report DROP CONSTRAINT ck_geo_report_type_combo;
#   ALTER TABLE geo_report DROP CONSTRAINT uq_geo_report_period;
#   ALTER TABLE geo_report ADD CONSTRAINT uq_geo_report_period UNIQUE
#     (project_id, report_type, period_start, period_end, template_code, generation_no);
#   ALTER TABLE geo_report ADD CONSTRAINT ck_geo_report_type_combo CHECK (... format IN ('pdf', 'html') ...);

git diff --check
# → 干净（仅有既有文件的 LF/CRLF 提示，非差异内容）
```

专项用例覆盖要点（均位于 `backend/tests/geo_monitoring/`）：

- 强制再生状态机：无历史版本 `created`、有前驱 `regenerated`、最新版本为
  pending / generating / failed / deleted 时仍新建下一代、来源快照 v1 / 缺字段 / 元数据不一致
  不再阻止新建、新行 `data_scope_snapshot.scope_schema_version=4` 且 `scope_materialized=true`、
  来源行保持不变；
- 版本链与命名：历史 PDF 与 HTML 共用序号链（`(2)`、`(3)`）、第一版无后缀、历史 PDF 文件名不变；
- 数据隔离：受理后新增 Run / Prompt 不进入已排队报告，新版本不继承父报告的 v4 快照、2.6 快照
  与 `report_llm_*` 结果；
- 迁移：`backend/tests/test_migrations.py` 的 0064 SQLite upgrade / downgrade（历史行原样保留、
  跨格式版本键生效、downgrade 恢复后 html 周期行重新被拒），
  `backend/tests/test_migration_baseline.py` 的单一 head 断言；
- 交互与指标：`test_competitive_periodic_html_interaction.py`（**真实浏览器**：筛选切换、悬停与
  键盘聚焦浮层、空组合提示、无脚本数据表、`emulate_media(media="print")` 打印固定默认组合、
  恶意筛选标签不执行脚本）、`test_report_trend_dataset.py`（四种组合齐全、八项指标元数据、
  organic 样本与排除计数、缺失日为 `null` 不断线、名次指标 Y 轴反向、查询数不随维度增长）、
  `test_metric_engine.py`（品牌导向问题统一排除、分母缺失返回 `null`）；
- 交付与响应头：`test_report_preview_api.py`（周期预览媒体类型与精确 CSP / nosniff / no-store，
  单 Run 预览头不回归）、`test_api.py`（下载 `filename*` 中文名往返、CR/LF 不得注入响应头、
  纯中文 / 无扩展名 / 内嵌引号等异常名称不返回 500）。

完整最终回归与验收矩阵由任务 8 执行，本节不预先声明其结果。

## 兼容性与遗留

### 已知限制

以下均为**已接受**的限制（不是缺陷修复项），各自附触发条件，便于判断影响面。

**1. 冻结范围以 Run 集合为粒度。** v4 快照记录 Run ID 集合，但**不记录受理时间戳**。触发
条件：受理之后有回答被追加到某个已被冻结的 Run。此时该报告首次渲染或失败重试仍可能读到
这些追加回答（其事实来自同一 Run 集合）。如需严格按受理时刻切片，需要在快照中额外保存
受理时间并在观测查询上按时间过滤；当前实现未包含该能力。

**2. 冻结后被重新归类 / 清空核心词的 Prompt 会让序列静默变小。** 第 1.2 节的筛选维度在
冻结时已固定（冻结的 label 与声明单元格），但分组单元格仍按**渲染时**的
`Prompt.core_keyword_id` 取值。触发条件：某 Prompt 在冻结之后被改挂到别的核心词（或清空
核心词）。后果是它落到了冻结单元格之外——该核心词的那条序列会静默变小，而「全部核心词」
序列（冻结 Prompt 集的并集）仍把它算进去，同一份报告里出现两个范围不一致的「全部」。
反向情形（冻结时为「未归类」、冻结后才挂上核心词）由 `_frozen_trend_filter_groups` 的
「当前无核心词」收窄处理排除，会让「全部核心词」序列变小（并可能与第 1 章样本规模不一致，
「未归类」选项也可能消失）。代码注释见 `competitive_periodic_context.py` 的
`_frozen_trend_filter_groups` 文档串；如需两侧始终一致，需要在冻结时把未归类 Prompt 集
一并写入快照。

**3. 第 1.2 节与第 1.1 节的口径不完全一致。** 趋势分组由**本期**有观测的 Prompt 集构建
（冻结路径用冻结的本期 Run 集，实时路径用 `snapshot.current.run_ids`）。触发条件：某 Prompt
只有对比期观测、本期没有观测。该 Prompt 不会进入任何核心词分组，也不进入「未归类」，因此
第 1.2 节的对比期分母可能小于第 1.1 节对比期列的样本数。该形态当前既无测试覆盖，也未被
其它文档记录。

**4. 服务端与前端百分比末位进位在极端 tie 上可能相差 1 个末位。** 服务端用
`ROUND_HALF_UP`，浏览器用 `toFixed(2)`（IEEE-754 近似）。触发条件：比率恰好是十进制 tie
且该小数在二进制中不可精确表示——测试已固定真实例子 `0.28495`（服务端 `28.50%`、浏览器
`28.49%`；`0.03125` 这类可精确表示的 tie 两侧一致）。实际可达性：需要分母达到**万级**
（`0.28495` 精确等于 `5699/20000`），因此正常周期的数据规模下影响面很小，但同一份报告的
无脚本数据表与浮层显示可能出现 1 个末位差异。

### 遗留行为说明

- 本机 Playwright **自带** Chromium 修订版缺失（`chromium_headless_shell-1228` 可执行文件不存在），
  浏览器类冒烟改走本机已安装的 Edge 通道（`playwright.chromium.launch(headless=True,
  channel="msedge")`，Edge 149，真实 Chromium 引擎）：
  `test_competitive_periodic_html_interaction.py` 11 项交互冒烟全部真实浏览器执行（0 跳过）；
  `test_competitive_periodic_pdf.py` 中 2 项 Chromium-only PDF 冒烟（A4 多页、历史章丰富数据
  多页）由文件内的浏览器探测回退到系统 Edge 执行（该文件 8 项全部通过、0 跳过）。
  `test_html_to_pdf_smoke.py` 的 1 项真实 Chromium 端到端 PDF smoke 仍**跳过**（该文件只探测
  Playwright 自带 Chromium，没有安装浏览器回退路径），因此「容器内系统 Chromium 端到端出 PDF」
  这一类证据目前仍不由报告专项提供，不在本分支证据范围内。
- 其余 PDF / 渲染相关用例仍按既有方式 monkeypatch 替换 `render_pdf_from_html` 或
  `render_competitive_periodic_pdf` 返回假字节绕过真实渲染；context 构建、冻结范围消费、
  LLM 复用与 OSS 上传链路真实执行。
- 浏览器冒烟通过 `page.set_content(html)` 直接加载报告 HTML，验证的是报告自身的交互与脚本
  行为（含 `emulate_media(media="print")` 打印规则）；接口层响应头（`Cache-Control` /
  `nosniff` / CSP）由 `test_report_preview_api.py` 在 HTTP 层断言，**未**在浏览器中验证
  CSP 策略的实际执行效果。
- `_versioned_file_name` 与一期 legacy 派生链路（`_validate_regeneration_source` →
  `_create_child_generation`）按一期冻结约定原样保留；其来源校验之后的派生产物路径对任何
  输入均不可达，不据此推断生产行为。
- **打印筛选口径的实现偏离（有意为之，非缺陷）**：设计 §5.3 要求「打印时保留用户当前选择；
  禁用交互控件外观但不隐藏当前筛选说明」，实现按实施计划 §4.4 改为「打印固定为默认筛选
  组合（提及率 · 全部核心词 · 全部平台）的数据表，并显式输出筛选条件说明」。设计该条的
  目的——打印页不得让人看不出曲线是哪个筛选组合画的——仍然满足：打印版始终带有
  「打印版固定为默认筛选组合：…」说明与对应的无脚本数据表，不存在「图与说明不一致」的
  情形。Chromium / PDF 管线不受影响：它每次新加载页面，选择本来就是默认组合，因此打印
  结果与设计预期一致；偏离只在用户**下载 HTML 后先切换筛选再打印**时可见（那时输出的是
  默认组合表 + 说明，而不是当前选择）。已由浏览器冒烟
  `test_print_media_pins_default_combination` 固定该行为；按本分支约定不修改代码或测试。

### 总文档说明

当前分支为 `dev-fix/zzy-update_work_report_template`（非 `test` / 文档集成分支），按仓库规范
**未直接修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，由集成阶段依据
本 change-note 同步。已知需同步的既有描述：

- API 文档 §19.8 的 `force_regenerate` 状态决策、冻结快照版本（v2 / v3 → 增加 v4）、
  版本唯一键列（含 / 不含 `format`）、`40923` 触发条件；
- API 文档与原型映射中的 `ReportOut.generation_no` 逻辑键说明、`version_scope` 归并口径、
  周期报告命名示例（`（第 N 版）.pdf` → `(N).html`）；
- 原型映射第 6 / 7 条与页面覆盖表中关于报告下载 / 预览按 `format` 分支、以及无新增趋势
  查询接口的说明。
