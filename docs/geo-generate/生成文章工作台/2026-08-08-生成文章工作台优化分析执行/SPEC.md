# 生成文章工作台优化分析执行 SPEC

> 日期：2026-08-08
> 状态：待评审
> API 前缀：`/api/geo-generate`
> 实施计划：本 SPEC 确认后在同目录创建 `PLAN.md`
> 关联文档：
>
> - [生成文章工作台需求说明书.md](../生成文章工作台需求说明书.md)（业务真源，本主题落地其 §9 与 §22 第 1/2/5/6 项，并回改 §9.4/§21.1/BR-003）
> - [生成文章工作台数据库设计说明书_V1.0.md](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（表、字段、`platform_results`、状态机、TODO 真源；本主题回改 §8.3 并落地 §18 三个 TODO）
> - [生成文章工作台数据库设计 SPEC](../2026-08-07-生成文章工作台数据库设计/SPEC.md)（ORM 与仓储契约，已实现）
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（已实现的 `GET optimization-issues` 读取最新成功批次）
> - [优化理由 LLM 生成 SPEC](../2026-08-09-优化理由LLM生成/SPEC.md)（后续主题落地 `generate_optimization_reason_todo`）
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)（生成域通用响应）

## 1. 文档目标

本主题实现"周期性生成待优化记录"，即**执行优化分析**并落库 `geo_optimization_analysis`（分析批次）与 `geo_optimization_issue`（待优化问题快照），使已实现的 `GET /projects/{id}/optimization-issues` 能读取到真实批次。

本 SPEC 固化：调度触发、分析范围选择、确定性平台判定、优先级计算、执行编排（事务/幂等/失败隔离）、人工重跑接口的契约与验收。**本主题交付时优化理由 LLM 生成保留为具名 TODO，不在本主题实装**；该 TODO 已由后续主题 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/SPEC.md) 落地（勿将当时未接入状态回写成已实现）。

落地数据库设计 §18 中的 `schedule_optimization_analysis_todo`、`select_analysis_scope_todo`、`resolve_optimization_priority_todo`；本主题新增并保留 `generate_optimization_reason_todo`（由后续主题解决）。

## 2. 交付边界

### 2.1 纳入

| 项 | 说明 |
| --- | --- |
| 调度 | APScheduler 固定 Cron 每周触发一次批量分析（复用 `register_periodic_report_jobs` 模式） |
| 异步编排 | 两级 Dramatiq 投递：batch actor 扫 active 项目并 pre-filter → 单项目 analyze actor 执行 |
| 范围选择 | 复用 `resolve_observation_scope`，最近 7 天窗口 + anchor 版本 cohort，落 `period_start/period_end/monitor_run_ids` |
| 确定性判定 | 逐 `prompt × platform` 复用监测 `metric_engine` 计算提及率与情绪，写 `platform_results` |
| 优先级 | 平台级三档 + 问题级取最高档，写 `priority` |
| 人工重跑 API | `POST /projects/{id}/optimization-analysis-runs`，异步投递单项目分析 |
| 幂等与隔离 | advisory lock（PG）+ 批次认领条件更新；单项目失败隔离 |
| 文档回改 | 需求说明书 §9.4/§21.1/BR-003、数据库设计 §8.3；勾销需求 §22 第 1/2/5/6 项；`FEATURE_CHANGES.md` |
| 部署 | 新增 `optimization_analysis` 队列的 worker 进程；README / compose / `.env.example` 相应说明 |
| 测试 | SQLite + Stub broker + 无真实 LLM；覆盖判定阈值、优先级、状态机、幂等、隔离、事务外调用 |

### 2.2 明确不做

- **优化理由 LLM 生成**（`generate_optimization_reason_todo`）：**本主题边界内**不调用 LLM、不写 `reason_model` / `reason_prompt` / `optimization_reason` 的真实内容；能力由 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/SPEC.md) 落地。
- 文章创作闭环（候选、创建、导出、删除）——见创作闭环 API SPEC，不在本主题。
- 新增数据库表或修改三张已建表结构（含新增唯一约束 / 幂等键）。
- 待优化问题的业务侧修改 / 删除接口。
- 历史批次清理与保留期策略。
- 性能 SLA 与专有索引优化。

### 2.3 已确认并复用的口径

- 分析粒度为 `项目 × 问题`；同一问题不按平台拆多条（需求 §7.1）。
- 平台必须逐个判断，禁止跨平台综合（需求 §7.2、BR-001）。
- `contains_brand` 以 `Observation.contains_brand`（Run 冻结值）为准，而非当前 `Prompt.contains_brand`。
- `succeeded` 且存在问题行时每问题必须有 `optimization_reason`（数据库设计 §6.5、§7.2 NOT NULL）。
- 当前批次由 `get_latest_succeeded` 决定（已实现）。
- 确定性指标只由监测事实与确定性计算产生，LLM 不得改动（BR-022）。

## 3. 关键决策摘要（本主题拍板项）

| # | 决策 |
| --- | --- |
| D1 | 触发：固定 Cron **每周一次** + 人工重跑接口（异步），本主题一并交付 |
| D2 | 范围：最近 **7 天**窗口 `[period_end-7d, period_end]`，窗口内最新 eligible Run 为 anchor 做同版本 cohort |
| D3 | 空窗口：**人工触发**且窗口内无 eligible Run → `failed`；**定时批量**对无候选 Run 的项目 **pre-filter 不投递**（不建批次、不产生 failed 噪音） |
| D4 | 判定：非品牌导向按提及率、品牌导向按情绪，见 §6 |
| D5 | 情绪规则变更：**仅"全部正面"不优化**，负面/褒贬不一/中性均纳入待优化（回改需求 §9.4 与 DB §8.3） |
| D6 | 优先级：平台级三档，问题级取最高档，见 §7 |
| D7 | 优化理由：本主题设为 `generate_optimization_reason_todo`，未接入时有待优化问题的批次 `failed`（后续由 2026-08-09 主题落地真实生成） |
| D8 | 编排：两级投递 + pre-filter + advisory lock + 批次认领条件更新，单项目失败隔离 |
| D9 | 人工接口：异步返回新建批次 `id` + `status`；前端复用 `optimization-issues` 轮询；失败经该接口 `analysis_run_status=failed` 感知（见冷启动 ensure 主题） |

## 4. 显式 TODO 与未接入行为

| TODO | 本主题交付时状态 | 本 SPEC 固定的未接入行为（历史边界） | 后续落地 |
| --- | --- | --- | --- |
| `generate_optimization_reason_todo` | 本主题未接入 | 发现待优化问题时无法生成必填 `optimization_reason` → 批次 `failed`；不写伪理由、不写空理由；零待优化问题批次不受影响可 `succeeded` | 已由 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/SPEC.md) 落地 |

本主题**解决**数据库设计 §18 的以下 TODO（不再阻断）：`schedule_optimization_analysis_todo`（§5）、`select_analysis_scope_todo`（§5.4）、`resolve_optimization_priority_todo`（§7）。

## 5. 调度与执行编排

### 5.1 触发层（APScheduler 进程）

- 在 `backend/app/scheduler/jobs.py` 新增固定 Cron 注册（仿 `register_periodic_report_jobs`），由 `create_scheduler` 调用。
- 默认 Cron：**每周一 06:00 `Asia/Shanghai`**（避开监测周一/周四 0 点与周期报告 02–05 点）。
- Job 回调只投递 batch actor，**不读监测事实、不调 LLM、不建批次**。
- Cron 表达式硬编码（对齐周期报告风格），不写入 `geo_monitor_schedule`。

### 5.2 批量层（batch actor）

新增 `backend/app/worker/actors/optimization_analysis.py`，队列 `optimization_analysis`。

`run_optimization_analysis_batch()`：

1. 加载全部 `status=active` 且未删除的 `MonitorProject`。
2. 对每个项目执行 **pre-filter 与幂等门槛**：
   - 幂等：本自然周内该项目已存在 `status IN (pending, running, succeeded)` 的批次（`period_end >= 本周周一 00:00`）→ 跳过。
   - pre-filter：7 天窗口内无候选 eligible Run（轻量复用 `resolve_eligible_runs` 或等价只读查询）→ 跳过（不建批次、不 failed）。
3. 通过门槛的项目：短事务创建 `pending` 批次（写入声明 `period_start/period_end`，`monitor_run_ids=[]`），随后 `analyze_optimization_analysis.send(analysis_id)`。
4. 单项目异常不影响其他项目：捕获、记录、计数，继续遍历。

先建 `pending` 再投递，保证下游幂等以已存在批次行为准。

### 5.3 单项目层（analyze actor）

`analyze_optimization_analysis(analysis_id)`：

1. **认领**：短事务条件更新 `status pending → running`（`UPDATE ... WHERE id=:id AND status='pending'`）；影响行数为 0 表示已被处理或已终态 → 直接返回（幂等，防重投）。写 `started_at`。
2. **范围解析（事务外）**：`select_analysis_scope`（§5.4）解析精确 `monitor_run_ids` 与实际 `period_start/period_end`。
   - 无 eligible Run → 转 §5.5 失败收尾（`failed`）。
3. **确定性判定（事务外）**：逐 `prompt × platform` 计算 `platform_results`（§6），派生每问题待优化平台与优先级（§7）。
4. **优化理由**：对存在待优化平台的问题调用理由生成钩子 —— **本主题交付时**为 `generate_optimization_reason_todo`（未接入 → 抛受控异常 → 转 §5.5 失败收尾）；真实生成由 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/SPEC.md) 接入同一编排点。
5. **发布 / 终态**：~~原「短事务原子写入全部 issue + `succeeded`」~~ 已被 [2026-08-12-优化分析理由逐条落库](../2026-08-12-优化分析理由逐条落库/SPEC.md) 覆盖：理由成功一条即独立短事务落库一条；全部结束后再短事务更新 `monitor_run_ids`、`reason_model`、`status`、`completed_at` 与 `error_summary`。有 ≥1 条成功 issue → `succeeded`（部分失败时可带 `failed_prompts`）；0 条成功 → `failed`。有问题行时 `reason_model` 非空、无问题行时允许 `null`。
6. 零待优化问题：不写问题行，直接 `succeeded`（空批次），`reason_model=null`。

`analyze actor` 的 `max_retries` 设为 0（与采集一致），失败即失败收尾，不自动重试整批（重试策略属后续 TODO）。

### 5.4 范围选择 `select_analysis_scope`

- 复用 `app.geo_monitoring.services.observation_scope.resolve_observation_scope`。
- 窗口：`period_end = 触发时刻（存储时区）`，`period_start = period_end - 7 天`；按 `completed_at ∈ [period_start, period_end]` 过滤。
- 以窗口内最新 eligible Run 为 anchor，纳入版本兼容 cohort（`prompt_set_version` / `brand_scope_version` / `collection_source` / `normalization_version` / `metric_version`；品牌导向情绪还要求 `sentiment_analysis_version` 兼容）。
- 输出精确 `monitor_run_ids`（去重、正整数、属当前项目）。
- `succeeded` 批次必须至少一个 Run（数据库设计 §6.3）；无 Run → `failed`。

### 5.5 失败收尾

任何步骤异常：

1. 回滚当前事务；
2. 新短事务加载批次行；
3. 写脱敏并截断的 `error_summary`、`completed_at`；**默认** `status=failed` 且不写任何问题行；
4. 不影响上一个成功批次。

**后续覆盖（理由阶段）**：若异常收尾前已有 ≥1 条已落库 issue，终态改为 `succeeded` + `failed_prompts` 并保留已写行，见 [2026-08-12-优化分析理由逐条落库](../2026-08-12-优化分析理由逐条落库/SPEC.md) §5.1 / §5.3。非理由阶段且尚未写 issue 的失败仍按本条 `failed`。

### 5.6 会话与并发

- 会话统一 `SessionLocal`（actor 支持注入 `session_factory` 供测试）。
- 并发保护：PG 下对 `(project, 本周窗口)` 使用 `pg_try_advisory_xact_lock` 防并发建批次；批次认领用条件更新兜底（跨数据库通用）。SQLite 测试环境无 advisory lock，仅依赖认领条件更新与串行执行。

## 6. 确定性平台判定（`platform_results`）

对每个问题，逐 `platform_code` 生成一项，结构遵循数据库设计 §8.1。判定类型由 `Observation.contains_brand`（Run 冻结）决定。

### 6.1 非品牌导向（`evaluation_type=mention_rate`）

- 复用 `aggregate_brand_metrics(scope[prompt_id, platform_code], ["mention_rate"])`，取 `brand_key=target`。
- 口径与 `organic_brand` 一致：分母=窗口内该 `prompt×platform` 中 `status=success ∧ is_valid ∧ contains_brand=false` 的回答数；分子=其中目标品牌被提及数。
- `metrics = { mention_count, denominator, mention_rate }`（decimal 字符串）。
- 判定与档位：

| 条件 | `needs_optimization` | 平台档位 `sev` |
| --- | --- | --- |
| `mention_rate ∈ [0, 0.20)` | true | high |
| `mention_rate ∈ [0.20, 0.40)` | true | medium |
| `mention_rate ∈ [0.40, 0.60)` | true | low |
| `mention_rate ≥ 0.60` | false | — |
| 无有效分母（`denominator=0`） | false | `evaluation_status=excluded`，`mention_rate=null`，写 `exclusion_reason` |

阈值边界为**左闭右开**；`0.60` 严格达标不优化（对齐需求 §9.3 "严格低于 60%"）。

### 6.2 品牌导向（`evaluation_type=sentiment`）

- 按窗口内该 `prompt×platform` 的目标品牌 `ObservationBrand.sentiment_label` 聚合计数：`positive_count / neutral_count / negative_count / mixed_count`。
- 完全未提及、情绪不可用、分析失败、不完整记录计入 `excluded_sample_count`，不进入四类计数。
- `metrics = { positive_count, neutral_count, negative_count, mixed_count }`。
- 判定与档位（**变更后规则**，取平台内最严重情绪定档）：

| 条件（按优先级从上到下匹配） | `needs_optimization` | 平台档位 `sev` |
| --- | --- | --- |
| `negative_count > 0` | true | high |
| 否则 `mixed_count > 0` | true | medium |
| 否则 `neutral_count > 0` | true | low |
| 否则（全部 `positive`，即 `positive_count = valid_sample_count`） | false | — |
| `valid_sample_count = 0`（含"完全未提及"兜底） | false | `evaluation_status=excluded`，写 `exclusion_reason` |

> "完全未提及"业务上视为罕见（品牌导向问题文本含品牌）。代码仍以 `excluded` 兜底，避免除零 / 误判，不为其设专门优化档。

### 6.3 待优化平台派生

对外待优化平台列表由 `platform_results → filter(needs_optimization==true) → project(platform_code, platform_name)` 派生（数据库设计 §8.4），不另存第二份集合。已实现的 `_derive_optimization_platforms` 复用。

### 6.4 问题是否写入

- 存在任一 `needs_optimization=true` 平台 → 写入 `geo_optimization_issue`。
- 所有平台达标或全部 `excluded` → 不写入（数据库设计 §7.1）。

## 7. 优先级

### 7.1 平台级档位 `sev`

由 §6.1 / §6.2 判定表给出：`high` / `medium` / `low`（仅 `needs_optimization=true` 平台有档位）。

### 7.2 问题级 `priority`

= 该问题所有待优化平台档位**取最高**：

- 任一平台 `high` → `high`；
- 否则存在 `medium` → `medium`；
- 否则 → `low`。

必然落入 `high|medium|low`（对齐 `priority` CHECK），不出现空值。

## 8. 人工重跑 API

`POST /api/geo-generate/projects/{project_id}/optimization-analysis-runs`

### 8.1 语义

- 立即对**单个项目**发起一次优化分析，**异步**执行。
- 允许绕过 §5.2 的自然周幂等门槛与 pre-filter（用户主动重跑）；窗口内无 eligible Run 时批次 `failed`（不 pre-filter 跳过）。
- 同项目已存在未删除且 `status ∈ {pending, running}` 的批次时**拒绝新建**：HTTP `409` / `code=40948`，`message=优化分析任务执行中`，`data={"id","status"}`（取最新一条）。终态（含 `failed`/`succeeded`）不阻塞再次触发。详见 [骨架与优化分析人工触发](../2026-08-11-骨架与优化分析人工触发/SPEC.md)。

### 8.2 请求

无请求体（或空对象）。项目与租户由路径与鉴权确定。

### 8.3 处理流程

1. `ensure_project_tenant_access(db, project_id)`；跨租户/项目/不存在 → `40400`。
2. 校验生成分发器（broker）可用；不可用 → `50343`，不建批次。
3. 查询进行中批次；若有 → `40948` + `data`，不建批次。
4. 短事务创建 `pending` 批次（声明 `period_start/period_end`）。
5. `analyze_optimization_analysis.send(analysis_id)`。
6. 返回批次 `id` 与 `status`。

### 8.4 响应

```json
{
  "id": 9001,
  "status": "pending",
  "period_start": "2026-08-01T06:00:00",
  "period_end": "2026-08-08T06:00:00"
}
```

前端复用 `GET /projects/{id}/optimization-issues` 轮询：按 `analysis_run_status` 感知 `pending` / `running` / `failed` / `succeeded`；批次转 `succeeded` 后可见新待优化问题（`error_summary` 仍不经该接口返回）。

### 8.5 注册

新增路由在 `backend/app/geo_generate/api/__init__.py` 注册并由 `backend/app/api/router.py` include；整组依赖 `require_api_auth`。可置于现有 `optimization_issues.py` 或新建 `optimization_analysis.py`。

## 9. 模块落点

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 调度 | `backend/app/scheduler/jobs.py` | 注册每周 Cron，投递 batch actor |
| Worker | `backend/app/worker/actors/optimization_analysis.py` | batch actor + 单项目 analyze actor |
| Service | `backend/app/geo_generate/services/optimization_analysis.py` | 范围选择、判定、优先级、编排、失败收尾、人工触发 |
| 判定复用 | `app.geo_monitoring.services.metric_engine` / `observation_scope` | 提及率、情绪聚合、eligible Run |
| 仓储 | 已实现 `repositories/optimization_analyses.py` / `optimization_issues.py` | 批次与问题读写原语 |
| API | `backend/app/geo_generate/api/optimization_issues.py`（或新文件） | 人工重跑 POST |
| Schema | `backend/app/geo_generate/schemas/articles.py`（或新文件） | 人工触发响应 schema |

依赖注入：LLM 理由生成、broker 分发通过可替换协议注入；测试用 Fake / Stub，不连真实服务。生产路径不得使用 Fake 理由生成器伪造 `optimization_reason`。

## 10. 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目不存在 / 跨租户 / 跨项目 |
| `422` | 200 | 路径参数校验失败 |
| `40948` | 409 | 同项目已有 `pending`/`running` 优化分析批次，拒绝新建；`data={"id","status"}` |
| `50343` | 503 | 生成分发器（broker）未配置或不可用，人工触发不建批次 |

异步分析内部失败不经 HTTP 暴露，落批次 `status=failed` 与脱敏 `error_summary`。所有错误信息经现有敏感信息脱敏并截断，不含上游响应、堆栈、Prompt 或凭证。

## 11. 安全与隔离

- 全部查询限定 `project_id` + `is_deleted=false`，鉴权开启时限定 `tenant_id`。
- 分析读取的监测事实限定当前项目；不跨项目/租户聚合。
- `error_summary` 不含凭证、原始回答全文、Prompt 或堆栈。
- 生产路径 broker 必须为 Redis（`APP_ENV=prod` fail-fast）；调度进程 `SCHEDULER_ENABLED` 校验保持现状。
- 新 worker 队列不改变现有鉴权、租户与回调边界。

## 12. 文档回改（业务真源）

本主题的情绪规则变更需同步以下文档（AGENTS.md：它们是事实来源）：

| 文档 | 位置 | 变更 |
| --- | --- | --- |
| 需求说明书 | §9.4 | 品牌导向纳入规则改为"仅全部正面不优化；负面 / 褒贬不一 / 中性均纳入待优化" |
| 需求说明书 | §21.1 | 同步验收口径 |
| 需求说明书 | BR-003 | 更新为新情绪规则 |
| 需求说明书 | §22 | 勾销第 1（触发与周期）、2（Run 与窗口）、3（手动重新分析入口）、4（无未达标平台退出方式，由"最新成功批次不含该问题"天然实现）、5（优先级）项；第 6（完全未提及）标注为 `excluded` 兜底 |
| 数据库设计说明书 | §8.3 | 情绪判定表改为四档（含中性 low）与平台档位 |
| `FEATURE_CHANGES.md` | — | 新增本主题变更摘要、影响范围、验证方式 |

回改在本主题实现阶段完成，不在 SPEC 评审阶段修改真源。

## 13. 测试与验收

### 13.1 范围与调度

- Cron 注册存在且时区正确；回调只投递不建批次。
- batch actor：active 项目遍历；同周幂等跳过；pre-filter 无候选 Run 项目不建批次；单项目异常隔离不影响其他项目。
- analyze actor 认领条件更新幂等：重投已 `running`/终态批次不重复处理。

### 13.2 范围选择

- 7 天窗口 + anchor 版本 cohort 正确；`monitor_run_ids` 去重且属当前项目。
- 窗口内无 eligible Run：人工触发 → `failed`；定时批量 → 不建批次。

### 13.3 判定阈值（确定性）

- 提及率边界：`0.199 / 0.20 / 0.399 / 0.40 / 0.599 / 0.60`（左闭右开、`0.60` 达标）。
- 无分母 → `excluded`、`mention_rate=null`、有 `exclusion_reason`。
- 情绪四档：`negative>0`=high；仅 `mixed`=medium；仅 `neutral`=low；全 `positive`=不优化；`valid=0`=excluded。
- `contains_brand` 以 Observation 冻结值为准（构造 Prompt 表与 Observation 不一致的用例）。

### 13.4 优先级

- 单平台各档；多平台混档取最高（high>medium>low）。

### 13.5 状态机与理由 TODO

- 零待优化问题 → `succeeded` 空批次、`reason_model=null`、无问题行。
- 有待优化问题且理由 TODO 未接入 → `failed`、`error_summary` 非空、无问题行、保留上一成功批次。
- `succeeded`（有问题）路径已由理由 LLM 与 [逐条落库](../2026-08-12-优化分析理由逐条落库/SPEC.md) 补测；不再要求「全部 issue 与 `succeeded` 同事务原子写入」。

### 13.6 人工接口

- `40400` 跨租户/项目/不存在；`50343` broker 不可用不建批次。
- 返回新建批次 `id` + `status`；重复调用创建新批次。
- 绕过幂等与 pre-filter；无 Run 时批次 `failed`。

### 13.7 隔离与安全

- 全部查询按租户/项目隔离；`error_summary` 脱敏截断、无凭证。
- 事务外调用断言：监测事实读取与理由生成不在写事务内。

### 13.8 契约与回归

- 人工路由在 `/api/geo-generate` 注册并受鉴权保护。
- 已实现 `GET optimization-issues` 与四查询/编辑接口行为不变。
- 生成域专项测试与 API 鉴权/挂载契约通过。
- 数据库结构无变更（不新增迁移）。

## 14. 设计决策附注

1. "每周一次"用标准 Cron 实现，无需奇偶周或项目级 gate；周期与 7 天回看窗口对齐、相邻批次数据不重叠。
2. 先建 `pending` 再投递，使幂等与重投处理都以数据库批次行为唯一事实源。
3. 情绪规则扩大待优化范围是业务主动决策（D5），以牺牲"健康平台"排除换取更激进的优化线索；随之回改业务真源。
4. 优化理由在本主题留 TODO 是刻意阻断：宁可有待优化问题的批次 `failed`，也不写伪理由；框架先行，理由能力由后续主题 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/SPEC.md) 接入。
5. 不新增幂等唯一约束（数据库设计 §6.4），幂等由"本周窗口存在非 failed 批次"的查询 + advisory lock + 认领条件更新共同保证。
