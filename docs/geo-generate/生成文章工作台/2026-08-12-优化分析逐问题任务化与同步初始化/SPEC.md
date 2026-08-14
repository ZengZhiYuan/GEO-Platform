# 优化分析逐问题任务化与同步初始化 SPEC

> 日期：2026-08-12
>
> 状态：待评审
>
> API 前缀：`/api/geo-generate`
>
> 实施计划：同目录 [PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台优化分析执行 SPEC](../2026-08-08-生成文章工作台优化分析执行/SPEC.md)
> - [优化理由 LLM 生成 SPEC](../2026-08-09-优化理由LLM生成/SPEC.md)
> - [待优化问题列表冷启动 ensure SPEC](../2026-08-10-待优化问题列表冷启动ensure/SPEC.md)
> - [骨架与优化分析人工触发 SPEC](../2026-08-11-骨架与优化分析人工触发/SPEC.md)
> - [优化分析理由逐条落库 SPEC](../2026-08-12-优化分析理由逐条落库/SPEC.md)
> - [生成文章工作台数据库设计说明书](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)
> - [生成文章工作台 API 接口文档](../API接口文档.md)
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)

## 1. 文档目标

将当前“每个优化分析批次由一个长时间 Actor 完成确定性判定、全部理由生成和终态收尾”的执行方式，改造为：

1. `geo_optimization_analysis` 只表示一次分析快照、任务清单聚合和下游版本边界，不再作为长期占用 Worker 的执行单元。
2. 人工 `POST /projects/{project_id}/optimization-analysis-runs` 在请求内同步完成范围选择和确定性判定，再异步执行每条优化理由任务。
3. 冷启动与周调度仍保持非阻塞，由短生命周期 Planner 调用同一个初始化服务；Planner 不调用 LLM、不等待子任务。
4. 每个待优化 Prompt 对应一条持久化任务和一条 Dramatiq 消息，独立认领、执行、重试和落库。
5. 父批次显式区分 `succeeded`、`partial_success` 和 `failed`，不再把不完整结果伪装成完整成功。

本主题延续“单条理由成功即持久化”的成本保护目标，但把进程内线程并发升级为可恢复、可横向扩展的持久化任务模型。

## 2. 当前事实与问题

### 2.1 当前调用链

当前实现位于：

- `backend/app/geo_generate/services/optimization/analysis.py`
- `backend/app/worker/actors/optimization_analysis.py`
- `backend/app/geo_generate/repositories/optimization_analyses.py`
- `backend/app/geo_generate/repositories/optimization_issues.py`

执行链为：

```text
人工 / 冷启动 / 周调度
  → 创建 pending analysis
  → 投递 analyze_optimization_analysis(analysis_id)
  → Actor 认领 running
  → 范围选择 + 确定性判定
  → 批量加载理由证据
  → ThreadPoolExecutor 并发生成理由
  → 每条成功 issue 独立事务落库
  → 父 analysis 终态收尾
```

### 2.2 已确认的性能事实

范围选择和确定性判定不访问外部网络、不调用 LLM，主要成本为数据库聚合。使用现有测试模型构造 `30 Prompt × 8 Platform × 3 Run = 720 Observation`，本地 SQLite 结果为：

| 项 | 结果 |
| --- | ---: |
| 范围选择 | 3.4 ms |
| 确定性判定 | 656.0 ms |
| 合计 | 659.3 ms |
| SQL 语句数 | 970 |

耗时满足人工触发同步初始化的方向，但当前 `Prompt × Platform` 循环造成 SQL 往返放大。生产 PostgreSQL 延迟不能直接用 SQLite 结果推断，因此同步切换前必须先完成分组聚合优化和性能契约测试。

### 2.3 当前主要问题

- 一个 Actor 覆盖全批次，单批次时限、进程退出或 `TimeLimitExceeded` 会影响所有尚未完成的问题。
- Actor `max_retries=0`，没有逐问题恢复边界。
- 逐条 issue 已落库但父批次尚未 finalize 时，进程退出可能留下永久 `running`。
- 当前只要成功一条 issue 就把父批次标记为 `succeeded`；工作台和文章生成仅判断 `succeeded`，无法识别不完整批次。
- `failed_prompts` 只存在数据库 `error_summary`，公开 API 仍把响应描述为“完整待优化问题”。
- 当前确定性判定约按 `O(Prompt × Platform)` 次聚合调用，限制了同步 API 的稳定时延。

### 2.4 方案比较与父批次判断

| 方案 | 优点 | 主要问题 | 结论 |
| --- | --- | --- | --- |
| 一个批次一条消息，长 Actor 内处理全部 issue | 改动最小，单进程内容易聚合 | 故障半径大，逐问题恢复困难，超时和重试会重复已完成成本 | 不选 |
| 父 Coordinator Actor 投子任务后等待/轮询 | 编排关系直观 | 父 Worker 仍长期占用资源，引入等待、重入和终态竞态 | 不选 |
| 完全取消父批次，仅保留 issue task | 表面模型更少 | 无法稳定表达同一监测窗口、Run 集、Prompt 版本、冻结 model、批次幂等和最新可用快照；下游需重新拼装这些概念 | 本域中长期不选 |
| 父批次仅作 manifest/快照/聚合，每个 issue 独立任务 | 保留版本边界，子任务可恢复/扩容，父无长期 Worker | 需要 task 表、计数 CAS 和 reconciliation | **选择** |

父批次不是所有任务系统的必选项。如果每条 issue 完全独立，不共享输入快照、版本、周幂等或下游聚合语义，可以不建父记录。优化分析恰好需要上述边界，所以中长期保留父批次更合理；但它是数据建模单元，不是 Worker 执行单元。

触发时机同样比较了三种边界：全部异步会让人工 API 无法在返回前确认 manifest；包含 LLM 的全部同步会使请求耗时和可用性不可控；因此选择“确定性初始化同步，付费/外部 LLM 异步”的边界。

## 3. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 父批次保留为持久化 manifest、分析快照和状态聚合记录；不再由一个长期 Actor 执行完整流水线 |
| D2 | 人工 POST 同步完成确定性初始化；请求等待范围选择、确定性判定、任务清单事务提交和首轮分发，不等待任何 LLM 结果 |
| D3 | 冷启动 GET 与周调度继续异步；它们只创建 `pending` 批次并投递短 Planner，Planner 调用与人工 POST 相同的初始化服务后立即退出 |
| D4 | 初始化边界只包含：选择精确 `monitor_run_ids`、确定性 `Prompt × Platform` 判定、冻结模型名、创建逐问题任务；理由证据加载与 LLM 调用必须在 issue Worker 内执行 |
| D5 | 同步切换前必须将确定性判定改为按 `prompt_id + platform_code` 分组聚合；`30 × 8` 性能契约上限为 30 条 SQL，不随矩阵组合数线性增长 |
| D6 | 新增 `geo_optimization_issue_task`；任务行同时承担子任务状态、确定性输入快照和可靠分发台账，不再另建平行 outbox 表 |
| D7 | 每条 task 投递一条仅包含 `task_id` 的消息到统一 `optimization_reason` 队列；“逐问题入队”不表示为每个 issue 创建独立队列 |
| D8 | issue Worker 只处理单条任务，不再在进程内创建 `ThreadPoolExecutor`；并发由 Dramatiq Worker 进程和线程控制 |
| D9 | 父批次在初始化时冻结 `reason_model`；所有子任务必须使用该模型，移除“第一条成功 issue 决定模型”和错模补偿删除竞态 |
| D10 | 父批次状态扩展为 `pending / running / succeeded / partial_success / failed`；零问题为 `succeeded`，全成功为 `succeeded`，部分成功为 `partial_success`，零成功且有任务为 `failed` |
| D11 | 父批次保存 `issue_total / issue_succeeded / issue_failed`；运行中数量由三者推导，不额外保存 `issue_running` |
| D12 | 子任务终态转换和父计数更新必须在同一短事务内；最后一个完成者用 CAS 收敛父批次，不使用等待型父任务 |
| D13 | Scheduler 每 60 秒投递一次 reconciliation Actor；其职责是补投未确认分发的任务、回收过期 lease、修复父计数并收敛遗漏终态 |
| D14 | 子任务表采用“发送后确认”分发：发送成功后写 `dispatched_at`；发送成功但确认失败允许重复消息，由条件认领保证不重复调用已终态任务 |
| D15 | 生成器内部保留现有单请求瞬时错误重试；任务级再次执行只用于 Worker 崩溃、lease 过期或未捕获基础设施失败，不对证据不足、输出校验失败等业务终态自动重试 |
| D16 | 工作台允许使用最新 `succeeded` 或 `partial_success` 批次；`partial_success` 必须通过 API 状态与计数明确暴露，文章生成只允许选择该批次中真实存在的成功 issue |
| D17 | `analysis_run_status` 表示项目最新批次状态；`analysis` 字段表示当前返回问题所属的最新可用批次，两者允许不是同一个批次 |
| D18 | 本主题不增加“人工只重跑失败 Prompt”API；持久化 task 模型为后续能力提供基础，但不提前扩展产品入口 |
| D19 | 现有 `GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY` 随进程内线程池移除；理由并发改由独立 Worker 的 `processes / threads` 部署参数控制 |
| D20 | 当前仓库没有生成文章工作台前端源码；本主题完成后端契约和文档，前端须依据新状态与计数显示部分成功提示，但不在本仓库伪造页面实现 |

## 4. 范围

### 4.1 纳入

- 确定性判定分组聚合与性能契约。
- 父批次计数、`partial_success` 状态和迁移回填。
- 逐问题任务模型、仓储和可靠分发台账。
- 人工触发同步初始化。
- 冷启动、周调度短 Planner。
- 单 issue 理由 Worker、lease、有限恢复、终态聚合。
- 周期 reconciliation。
- 工作台查询、发布配置候选、文章创建对 `partial_success` 的一致语义。
- API Schema、生成域两份 API 文档、Apifox、README、`.env.example`、Compose 和 `FEATURE_CHANGES.md` 的实施同步。

### 4.2 不纳入

- 修改确定性指标阈值、口径或 Prompt 集兼容规则。
- 在初始化阶段加载完整回答证据或调用 LLM。
- 失败 Prompt 的人工选择性重跑接口。
- Provider 级批量 LLM 接口。
- 将任务消息正文扩展为完整 Prompt 或证据快照。
- 删除历史 `geo_optimization_analysis` / `geo_optimization_issue` 数据。
- 在本仓库新增不存在的生成工作台前端工程。

## 5. 目标架构

```text
人工 POST
  └─ API 同步 prepare_analysis(analysis_id)

冷启动 GET / 周调度
  └─ prepare_optimization_analysis(analysis_id) 短 Planner

prepare_analysis
  ├─ 冻结 monitor_run_ids / period / reason_model
  ├─ 批量确定性判定
  ├─ 短事务写 analysis + issue_task 清单
  ├─ 零任务：analysis → succeeded
  └─ 有任务：analysis → running，提交后首轮分发

optimization_reason 队列
  ├─ generate_optimization_issue(task_id)
  ├─ generate_optimization_issue(task_id)
  └─ generate_optimization_issue(task_id)
       ├─ 条件认领 + lease
       ├─ 单 Prompt 证据加载
       ├─ 事务外 LLM
       └─ 单事务：写 issue + task 终态 + 父计数 + 尝试 finalize

每 60 秒 reconciliation
  ├─ 补投未确认分发任务
  ├─ 回收过期 running task
  ├─ 恢复 stale pending analysis
  └─ 重算计数并收敛父终态
```

### 5.1 组件职责

| 组件 | 职责 | 禁止承担 |
| --- | --- | --- |
| `preparation.py` | 范围选择、确定性判定、冻结快照、创建 task manifest | LLM、理由证据加载、等待子任务 |
| `issue_execution.py` | 单任务认领、证据加载、理由生成、结果事务 | 扫描项目、批量初始化、进程内线程池 |
| `dispatch.py` | task 消息发送、发送确认、补投选择 | 业务判定、LLM、父终态计算 |
| `reconciliation.py` | stale 恢复、计数修复、遗漏 finalize | 正常路径轮询等待 |
| `optimization_analyses.py` | 父批次 CAS、可用批次查询、计数更新 | 子任务字段读写 |
| `optimization_issue_tasks.py` | 子任务创建、认领、lease、终态和分发台账 | 公开 issue 查询 |
| `optimization_issues.py` | 只保存并查询成功业务结果 | 任务状态和重试信息 |

## 6. 数据模型

### 6.1 `geo_optimization_analysis` 扩展

新增字段：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `issue_total` | `INTEGER` | `NOT NULL DEFAULT 0` | 初始化冻结的待优化任务数 |
| `issue_succeeded` | `INTEGER` | `NOT NULL DEFAULT 0` | 已成功落业务 issue 的任务数 |
| `issue_failed` | `INTEGER` | `NOT NULL DEFAULT 0` | 已进入终态失败的任务数 |

约束：

```sql
issue_total >= 0
AND issue_succeeded >= 0
AND issue_failed >= 0
AND issue_succeeded + issue_failed <= issue_total
```

状态约束改为：

```text
pending / running / succeeded / partial_success / failed
```

`reason_model` 在准备事务中写入，不再由子任务竞争决定。零待优化问题允许为 `NULL`；存在 task 时必须非空。

### 6.2 新表 `geo_optimization_issue_task`

#### 身份与归属

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `BIGINT` | task 消息唯一业务 ID |
| `analysis_id` | `BIGINT` | 父批次 |
| `project_id` | `BIGINT` | 项目隔离与查询 |
| `prompt_id` | `BIGINT` | 本次任务对应 Prompt |
| 通用审计字段 | 与项目 `BaseModel` 一致 | `tenant_id` 等 |

唯一约束：

```text
(analysis_id, prompt_id)
```

#### 确定性输入快照

| 字段 | 类型 |
| --- | --- |
| `prompt_text` | `TEXT` |
| `prompt_type` | `VARCHAR(50)` |
| `prompt_type_label` | `VARCHAR(100)` |
| `core_keyword_id` | `BIGINT NULL` |
| `core_keyword` | `VARCHAR(100) NULL` |
| `contains_brand` | `BOOLEAN` |
| `priority` | `VARCHAR(16)` |
| `platform_results` | `JSON/JSONB` |
| `platform_severities` | `JSON/JSONB` |

task 必须保存上述快照，子 Worker 不得重新执行确定性判定，也不得读取可能已修改的 Prompt 文本替换快照。

#### 执行与分发字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | `VARCHAR(16)` | `pending / running / succeeded / failed` |
| `attempt_count` | `SMALLINT` | 成功认领次数，默认 `0` |
| `dispatch_attempt_count` | `INTEGER` | 消息发送尝试次数，默认 `0` |
| `dispatched_at` | `DATETIME NULL` | 最近一次已确认发送时间 |
| `next_dispatch_at` | `DATETIME NULL` | pending 任务的下次安全可投时间；初始化为当前时间，认领后清空 |
| `lease_expires_at` | `DATETIME NULL` | running 任务租约截止时间 |
| `error_summary` | `JSON/JSONB NULL` | 四键错误摘要；成功必须 `NULL` |
| `started_at` | `DATETIME NULL` | 首次执行时间 |
| `completed_at` | `DATETIME NULL` | 终态时间 |

必要索引：

- `(analysis_id, status, id)`：父批次聚合与补投。
- `(status, next_dispatch_at, id)`：pending 到期分发扫描与公平轮转。
- `(status, lease_expires_at, id)`：过期 lease 扫描。
- `(tenant_id, project_id)`：租户范围。

### 6.3 历史数据回填

迁移对历史终态 analysis 执行以下回填：

1. 统计其现有 `geo_optimization_issue` 行数为 `issue_succeeded`。
2. 从 `error_summary.failed_prompts` 取包含正整数 `prompt_id` 的项，按 `prompt_id` 去重并排除已有成功 issue 的 Prompt，所得数量为 `issue_failed`；数组不存在或无合法项时为 `0`。
3. `issue_total = issue_succeeded + issue_failed`。
4. 历史 `succeeded` 且 `issue_failed > 0` 改为 `partial_success`。
5. 历史 `succeeded` 且无 issue、无失败明细保持零问题成功。

迁移不为历史终态批次伪造 task 行，因为历史失败项不一定保留完整确定性快照。reconciliation 只修复非终态父批次，不用空 task 聚合覆盖已回填的历史终态计数。

上线迁移前必须停止并清空旧 `optimization_analysis` 消费者，确认不存在 `pending / running` 批次。迁移若发现非终态批次应拒绝继续并输出明确错误，不静默把进行中数据改成终态。

## 7. 状态机

### 7.1 父批次

```text
pending
  ├─ 初始化无 eligible Run / 初始化失败 ───────────────→ failed
  ├─ 初始化成功且 issue_total = 0 ────────────────────→ succeeded
  └─ 初始化成功且 issue_total > 0 ────────────────────→ running

running
  ├─ issue_succeeded = issue_total ───────────────────→ succeeded
  ├─ issue_succeeded > 0 且 succeeded + failed = total → partial_success
  └─ issue_succeeded = 0 且 issue_failed = total ─────→ failed
```

终态不可回退。再次人工触发始终创建新的 analysis，不在旧 analysis 内追加 Prompt。

### 7.2 子任务

```text
pending
  └─ 条件认领 ───────────────────────────────────────→ running

running
  ├─ 理由与落库成功 ─────────────────────────────────→ succeeded
  ├─ 业务终态失败 ───────────────────────────────────→ failed
  ├─ lease 过期且 attempt_count < 2 ─────────────────→ pending
  └─ lease 过期且 attempt_count >= 2 ────────────────→ failed
```

`attempt_count` 默认最大值为 `2`。理由生成器内部的单请求重试不增加 task `attempt_count`。

`dispatch_attempt_count` 只用于可观测性，不设业务失败上限。broker 故障是可恢复基础设施问题；send 失败的 task 按 60 秒间隔持续补投，send 已确认但 1200 秒内仍未被认领的 pending task 也安全重投。父批次保持 `running`，并对高尝试次数/高龄任务告警，不把 broker 故障伪装成理由生成失败。队列积压时该安全重投可产生重复消息，但条件认领保证不重复调用 LLM。

## 8. 初始化流程

### 8.1 公共准备服务

公共接口语义：

```python
prepare_analysis(
    session_factory: Callable[[], Session],
    analysis_id: int,
    *,
    dispatch: Callable[[Sequence[int]], None] | None = None,
) -> PreparationResult
```

`PreparationResult` 固定返回：

- `analysis_id`
- `status`
- `issue_total`
- `monitor_run_count`
- `elapsed_ms`

处理步骤：

1. 用 `status=pending AND started_at IS NULL` 条件认领初始化权并写 `started_at`；此时父状态仍保持 `pending`，未认领或已离开 `pending` 时返回 `skipped`。
2. 提交认领事务。
3. 新只读 Session 解析 7 天范围与精确 `monitor_run_ids`。
4. 无 eligible Run：短事务写 `failed` 和诊断摘要。
5. 使用分组聚合执行确定性判定，形成按 `prompt_id` 稳定排序的 `EvaluatedIssue`。
6. 从初始化时配置冻结 `reason_model`；存在待优化问题但理由能力未启用或 model 配置无效时，父批次受控失败且不创建 task，等配置恢复后通过新批次重试。
7. 短事务内：写父快照与计数、批量创建 task，新 task 的 `next_dispatch_at=now`；零 task 直接 `succeeded`，非零 task 进入 `running`。
8. 提交后按 task ID 首轮分发；单条发送失败只保留待补投状态，不回滚已提交 manifest。

步骤 3～6 不得持有数据库写事务。

### 8.2 人工 POST

人工 POST 调用公共准备服务并等待步骤 1～8 完成。典型响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 9001,
    "status": "running",
    "period_start": "2026-08-05T10:00:00",
    "period_end": "2026-08-12T10:00:00",
    "issue_total": 24,
    "issue_succeeded": 0,
    "issue_failed": 0,
    "initialization_elapsed_ms": 820,
    "error_message": null
  }
}
```

响应状态可能为：

- `running`：task manifest 已完整提交，理由异步执行。
- `succeeded`：确定性判定成功但没有待优化问题。
- `failed`：无 eligible Run 等受控分析结果；`error_message` 为脱敏摘要。

进行中冲突仍返回 HTTP `409` / `40948`；broker 预检失败仍返回 HTTP `503` / `50343`，且不创建 analysis。

### 8.3 冷启动与周调度

- 冷启动 GET：零分析记录时创建 `pending` analysis，投递 `prepare_optimization_analysis(analysis_id)` 后立即返回 `analysis_run_status=pending`。
- 周调度：批次扫描继续只处理 active 项目、周幂等和 pre-filter；每个项目创建 `pending` analysis 后投递短 Planner。
- Planner 只调用 `prepare_analysis`，不等待 issue task，不调用 LLM。

## 9. 确定性判定性能契约

### 9.1 批量聚合要求

对同一 scope：

- 提及率按 `prompt_id, platform_code` 一次分组读取质量、分母和目标品牌提及数。
- 情绪按 `prompt_id, platform_code` 一次分组读取六类结果。
- Prompt、平台名、核心词、冻结 `contains_brand` 均批量加载。
- 不得在 `for prompt` / `for platform` 内执行聚合 SQL。

### 9.2 自动化门槛

构造 `30 Prompt × 8 Platform × 3 Run` 的测试数据，仅统计：

```text
select_analysis_scope + evaluate_project_platforms
```

验收要求：

- SQL 语句数 `<= 30`。
- 评价结果与现有逐组合实现完全一致。
- 测试不对 CI 墙钟耗时设置易抖动的硬断言；耗时写日志供基线观察。

### 9.3 生产观测

每次初始化结构化记录：

- `analysis_id / project_id`
- `prompt_count / platform_count / monitor_run_count`
- `issue_total`
- `sql_count`
- `elapsed_ms`
- `trigger_type=manual|cold_start|weekly`

人工初始化目标为典型 `30 × 8` 数据规模下 p95 不超过 5 秒。该目标先通过生产指标验证，不作为数据库故障时返回伪结果的理由。

## 10. issue Worker 与事务

### 10.1 条件认领

Actor 消息只接受正整数 `task_id`。认领条件为：

```text
status = pending
AND attempt_count < 2
AND is_deleted = false
```

认领成功后写：

- `status=running`
- `attempt_count += 1`
- 首次认领时写 `started_at`
- `lease_expires_at = now + 1200 seconds`
- `next_dispatch_at = NULL`
- 清空仅代表旧分发失败的 `error_summary`，后续执行失败再写入新摘要

Actor `time_limit` 默认 900 秒，lease 必须大于 Actor 时限。

### 10.2 事务外工作

认领事务提交后：

1. 读取父 analysis 和 task 确定性快照。
2. 以单个 `prompt_id` 加载理由证据。
3. 使用父批次冻结的 `reason_model` 构建生成器。
4. 调用 LLM 并验证输出。

不得在上述步骤持有写事务。

### 10.3 成功事务

一个短事务内完成：

1. 条件确认 task 仍为当前 `running` 尝试。
2. 创建 `geo_optimization_issue`；字段来自 task 快照与本次理由结果。
3. task 更新为 `succeeded`，清空 lease/error，写 `completed_at`。
4. 父 `issue_succeeded += 1`。
5. 若父完成数达到 `issue_total`，CAS 写父终态、`completed_at` 和 `error_summary`。

任何一步失败则整个事务回滚，不得出现 issue 已写而 task/父计数未更新。

### 10.4 失败事务

业务终态失败在一个短事务内：

1. task 条件更新为 `failed`，写脱敏 JSON `error_summary` 和 `completed_at`。
2. 父 `issue_failed += 1`。
3. 尝试收敛父终态。

父 `error_summary` 从 task 表聚合，保留固定四键及受控 `failed_prompts`。`failed_prompts` 按 `prompt_id` 排序并最多保留 100 项，完整失败数以父 `issue_failed` 为准，task 表是逐条失败事实的唯一完整来源。

### 10.5 幂等边界

- 重复消息命中非 `pending` task 时返回 `skipped`，不得调用 LLM。
- `(analysis_id, prompt_id)` task 唯一约束防止重复清单。
- `(analysis_id, prompt_id)` issue 唯一约束作为结果层最终防线。
- Worker 在 LLM 返回后、成功事务提交前崩溃，恢复时可能再次产生付费调用；上游没有幂等键时无法完全消除此窗口，必须通过 lease、有限尝试和日志观测控制。

## 11. 可靠分发与 reconciliation

### 11.1 任务表兼作可靠分发台账

首轮分发采用：

```text
send(task_id) 成功
  → 短事务 dispatch_attempt_count += 1, dispatched_at = now,
    next_dispatch_at = now + 1200 seconds, error_summary = NULL

send(task_id) 失败
  → 短事务 dispatch_attempt_count += 1, dispatched_at 保留最近一次确认值（可为 NULL）,
    next_dispatch_at = now + 60 seconds, 记录 dispatch 摘要
```

如果 send 已成功但确认事务失败，reconciliation 会再次发送；Actor 的条件认领消化重复消息。禁止在发送前写 `dispatched_at`。

### 11.2 周期修复

每 60 秒的 reconciliation Actor 分批处理：

1. `pending + next_dispatch_at <= now`：按 `next_dispatch_at ASC, id ASC` 补投；这同时覆盖 send 失败和已确认发送但长时间未认领的任务。
2. `running + lease_expires_at < now + attempt_count < 2`：CAS 回 `pending`，清 lease/dispatched_at 并设 `next_dispatch_at=now` 后补投。
3. `running + lease_expires_at < now + attempt_count >= 2`：终态失败并聚合父计数。
4. `pending` analysis 且尚无 task：`started_at IS NULL` 时直接补投 Planner；`started_at` 超过 300 秒时先 CAS 清空再补投，未超过时不抢占正常初始化。
5. 非终态父计数与 task 聚合不一致：锁定父行后以已提交 task 终态重算计数，不锁 task 行，与子任务的父计数更新串行化。
6. 所有 task 已终态但父仍 `running`：CAS 收敛终态。

扫描必须有批大小和稳定排序，单轮默认最多处理 200 条 task、50 个 analysis，避免修复任务形成数据库长事务。失败分发会推迟 `next_dispatch_at`，因此低 ID 持续失败不会使后续 task 饥饿。

## 12. 查询与下游契约

### 12.1 最新批次定义

- 最新可用批次：`status IN ('succeeded', 'partial_success')`，仍按 `period_end DESC, completed_at DESC, id DESC`。
- 最新执行批次：项目最新未删除 analysis，任意状态。
- 工作台 `analysis`/`issues` 使用最新可用批次。
- 工作台 `analysis_run_status` 使用最新执行批次状态；无任何批次为 `none`。

因此，新批次 `running` 时可以继续返回上一个可用批次的问题，同时 `analysis_run_status=running`。

### 12.2 `GET .../optimization-issues`

`AnalysisRunStatus` 增加 `partial_success`。`analysis` 增加：

```json
{
  "id": 9001,
  "status": "partial_success",
  "period_start": "2026-08-05T10:00:00",
  "period_end": "2026-08-12T10:00:00",
  "monitor_run_ids": [101, 102],
  "analyzed_range_count": 2,
  "issue_total": 24,
  "issue_succeeded": 22,
  "issue_failed": 2
}
```

`issues[]` 只返回成功业务 issue。`analysis.status=partial_success` 时，`issue_succeeded == len(issues)`；客户端必须显示“部分问题生成失败（22/24）”，不得将响应描述为完整结果。

### 12.3 发布候选与文章创建

- 父批次校验从仅接受 `succeeded` 改为接受 `succeeded / partial_success`。
- 仍要求传入的 issue ID 全部真实存在、属于该父批次和当前项目。
- “必须是最新批次”的校验改用最新可用批次。
- task 行和失败 Prompt 不得直接进入文章生成上下文。

## 13. 配置与部署

新增应用配置：

| 配置 | 默认值 | 说明 |
| --- | ---: | --- |
| `GEO_GENERATE_OPTIMIZATION_ISSUE_ACTOR_TIME_LIMIT_SECONDS` | `900` | 单 issue Actor 墙钟时限 |
| `GEO_GENERATE_OPTIMIZATION_ISSUE_LEASE_SECONDS` | `1200` | running lease，必须大于 Actor 时限 |
| `GEO_GENERATE_OPTIMIZATION_ISSUE_MAX_ATTEMPTS` | `2` | task 最大认领次数 |
| `GEO_GENERATE_OPTIMIZATION_RECONCILE_INTERVAL_SECONDS` | `60` | reconciliation 调度间隔 |
| `GEO_GENERATE_OPTIMIZATION_RECONCILE_TASK_BATCH_SIZE` | `200` | 单轮 task 上限 |
| `GEO_GENERATE_OPTIMIZATION_RECONCILE_ANALYSIS_BATCH_SIZE` | `50` | 单轮 analysis 上限 |

移除应用配置：

- `GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY`
- `GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS`（长父 Actor 删除后不再使用）

部署新增独立 `optimization_reason` Worker，默认：

```text
GEO_GENERATE_OPTIMIZATION_REASON_WORKER_PROCESSES=1
GEO_GENERATE_OPTIMIZATION_REASON_WORKER_THREADS=4
queue=optimization_reason
```

前两项是 Docker Compose/Dramatiq 部署参数，不是应用 `Settings` 字段；它们只控制消费并发度，不在单批次内再建线程池。

`worker-geo-generate` 保留 `optimization_analysis / skeleton_analysis / article_generation`；`optimization_analysis` 只承载批次扫描、短 Planner 和 reconciliation，不执行 LLM。

短 Planner Actor 使用固定 240 秒墙钟上限，stale 恢复阈值为 300 秒，保留 60 秒恢复安全余量；两者是代码安全常量，不新增环境配置。

## 14. 错误与安全

- 所有错误摘要复用 `build_error_summary`，禁止保存 Key、完整 Prompt、回答正文、上游完整响应或 traceback。
- task 消息只携带 `task_id`，不携带租户数据、证据或 Prompt 正文。
- Worker 必须从 task → analysis → project 三层校验归属和未删除状态。
- 公开 API 不返回 `reason_prompt`、task `error_summary` 或完整失败明细。
- 租户字段在父批次、task 和 issue 三层一致；跨租户查询按不存在处理。
- LLM 调用、证据加载和消息发送均不得位于数据库写事务内。

## 15. 迁移与发布顺序

1. 备份数据库与相关运行日志。
2. 停止 Scheduler 和消费 `optimization_analysis` 的旧 Worker。
3. 确认旧队列已清空，数据库不存在 `pending / running` 优化分析；不满足则先按旧版本完成或人工收尾。
4. 执行 Alembic migration：父字段、状态约束、历史回填、新 task 表和索引。
5. 部署新 API、Scheduler、Planner/Reconciliation Worker 和 `optimization_reason` Worker。
6. 先启动 Worker，再启动 Scheduler，最后切 API 流量。
7. 人工触发一个匿名化项目，确认同步初始化、逐任务执行、终态和工作台查询。

应用回滚不得默认 downgrade 数据库。若需回滚到旧应用，旧代码无法识别 `partial_success` 和 task 表，必须先停止流量并执行专项数据兼容评估。

## 16. 测试与验收

### 16.1 自动化测试

- 确定性聚合与旧结果等价；`30 × 8` SQL 数 `<= 30`。
- 人工 POST 在返回前已冻结 `monitor_run_ids`、创建完整 task manifest；未调用 LLM。
- 人工 POST 零问题直接返回 `succeeded`。
- 冷启动和周调度只投递 Planner，立即返回/结束。
- task 重复消息只认领一次。
- 单 task 成功原子写 issue、task 和父计数。
- 单 task 失败不影响兄弟任务。
- 全成功、部分成功、全失败三种父终态正确。
- send 成功但确认失败产生重复消息时不重复结果。
- lease 过期恢复、达到最大尝试失败、stale parent 恢复。
- reconciliation 可修复人为制造的父计数偏差和遗漏 finalize。
- 工作台同时正确返回“旧可用快照 + 新批次 running”。
- `partial_success` 可用于候选与文章创建，但失败 task 不可引用。
- migration 回填完整成功、历史部分成功和零问题成功。

### 16.2 完成标准

1. 父批次没有等待子任务的长期 Worker。
2. 人工触发同步初始化且不调用外部 LLM。
3. 每个 issue task 是独立消息和独立恢复边界。
4. 任何子任务终态都不会造成 task、业务 issue、父计数三者部分提交。
5. 部分成功通过状态和计数对外明确，不再投影为完整 `succeeded`。
6. 进程退出、重复消息、投递确认失败和 lease 超时均有自动恢复路径。
7. 生产可通过结构化日志观察初始化耗时和矩阵规模。
8. 相关代码、迁移、测试、API 文档、配置、README、Compose、Apifox 与 `FEATURE_CHANGES.md` 在实施时同步完成。

## 17. 已知边界

- 上游 LLM 没有业务幂等键时，Worker 在 LLM 成功返回后、数据库事务提交前崩溃，可能产生一次额外付费调用，但不会产生重复业务 issue。
- 人工 API 同步初始化的生产 p95 需上线后用真实 PostgreSQL 指标验证；若长期超过 5 秒，应继续优化 SQL，不把 LLM 或证据加载前移，也不静默裁剪 Prompt。
- `partial_success` 是否允许用户主动补跑失败 Prompt 属后续独立主题。
