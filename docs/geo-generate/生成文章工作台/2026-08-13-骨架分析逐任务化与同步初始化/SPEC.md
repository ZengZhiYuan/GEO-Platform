# 骨架分析逐任务化与同步初始化 SPEC

> 日期：2026-08-13
>
> 状态：待评审
>
> API 前缀：`/api/geo-generate`
>
> 实施计划：规格确认后于同目录编写 `PLAN.md`
>
> 关联文档：
>
> - [信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)
> - [骨架 URL 分类复用 SPEC](../2026-08-10-骨架URL分类复用/SPEC.md)
> - [骨架分析定时调度与 Worker 合并 SPEC](../2026-08-10-骨架分析定时调度与Worker合并/SPEC.md)
> - [骨架与优化分析人工触发 SPEC](../2026-08-11-骨架与优化分析人工触发/SPEC.md)
> - [优化分析逐问题任务化与同步初始化 SPEC](../2026-08-12-优化分析逐问题任务化与同步初始化/SPEC.md)
> - [生成文章工作台数据库设计说明书](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)
> - [生成文章工作台 API 接口文档](../API接口文档.md)
> - [GEO 生成与分析 API 接口文档](../../API接口文档.md)

## 1. 文档目标

将当前“每个骨架分析 run 由一个长时间 Actor 串行完成 Stage A/B/C 并一次性收尾”的执行方式，改造为：

1. `geo_skeleton_analysis_run` 只表示一次分析快照、计数聚合和下游版本边界，不再作为长期占用 Worker 的执行单元。
2. 人工 `POST /projects/{project_id}/skeleton-analysis-runs` 在请求内同步完成 Stage A，再异步执行分类与组合任务。
3. 月调度仍保持非阻塞，由短生命周期 Planner 调用同一个初始化服务；Planner 不调用 LLM、不抓取网页、不等待子任务。
4. Stage B 按信源、Stage C 按「信源 × 文章类型」各自成为可认领、可恢复的持久化任务；分类成功后增量创建组合任务。
5. 父 run 继续使用既有 `succeeded` / `partial_success` / `failed` 语义，并补齐组合执行失败计数，不再把进程退出后的不完整 run 留在永久 `running`。

本主题对齐优化分析的「父批次是数据建模单元，不是 Worker 执行单元」，但骨架多一相：组合清单在分类完成后才知道，因此 `combo_total` 允许在 running 期间递增。

## 2. 当前事实与问题

### 2.1 当前调用链

当前实现位于：

- `backend/app/geo_generate/services/skeleton/pipeline.py`
- `backend/app/geo_generate/services/skeleton/classification.py`
- `backend/app/geo_generate/services/skeleton/citations.py`
- `backend/app/worker/actors/skeleton_analysis.py`
- `backend/app/geo_generate/repositories/skeleton.py`

执行链为：

```text
人工 / 月调度
  → 创建 pending run
  → 投递 analyze_skeleton_run(run_id)
  → Actor 认领 running
  → Stage A 引用聚合
  → Stage B 全量 URL 分类（事务外 LLM）
  → Stage C gather_bounded 并跑全部组合 Agent + 抓取
  → 一次性写 guide 并 finalize 父 run
```

### 2.2 当前主要问题

- 一个 Actor 覆盖全 run。`TimeLimitExceeded`、进程退出或单组合卡死会影响尚未开始的信源分类和组合。
- Actor `max_retries=0`，没有按信源或按组合的恢复边界。
- Stage B 分类结果已落库但 Stage C 未完成时，失败会把整个 run 标 `failed`，已付费分类无法被后续组合消费。
- 组合在进程内 `gather_bounded` 并发，并发度不能随 Worker 副本扩展，也无法在组合级补跑。
- Chromium 绑定在单次 run 生命周期；长 Actor 期间独占浏览器，且无法在任务崩溃后按组合回收。
- 人工 POST 只返回 `pending`，调用方无法在返回前确认窗口内是否有信源、分类清单是否已冻结。

### 2.3 方案比较

| 方案 | 优点 | 主要问题 | 结论 |
| --- | --- | --- | --- |
| 继续一个长 Actor 跑完 A/B/C | 改动最小 | 故障半径大，超时会丢未跑组合，人工无法确认 Stage A | 不选 |
| 只任务化 Stage C，Stage B 仍由 Planner 串行跑完 | 组合恢复变好 | 分类仍是单点长任务；人工同步边界要么含 LLM，要么仍不透明 | 不选 |
| 父 Coordinator 等待分类后再投组合 | 清单冻结直观 | 父 Worker 长期占用，引入等待和重入，与优化分析已否决方案同类 | 不选 |
| 跨 geo-generate 一张总 task 表（优化分析 + 骨架 + 文章生成） | 扫描入口少 | 快照和唯一键不同；文章行已是执行态；优化分析 SPEC 已定 `issue_task`；范围膨胀 | 本主题不选 |
| 父 run 保留为快照/聚合；骨架域一张 `geo_skeleton_task`（`kind` 区分分类/组合）；分类成功后增量挂组合 | 保留版本边界；两阶段可恢复；人工可同步 Stage A | 需要 `kind` 约束、计数 CAS 和 reconciliation | **选择** |

父 run 不是可选项。下游 `get_latest_usable_run`、月调度幂等、分类复用排除当前 run、骨架指南 `(run_id, domain, type)` 都依赖这次窗口快照。取消父 run 会迫使文章生成重新拼装这些边界。

触发边界同样比较了三种：全部异步则人工 API 无法确认 manifest；把分类 LLM 放进 HTTP 则时延不可控；因此选择「Stage A 同步，分类与 Agent 异步」。

## 3. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 父 run 保留为持久化快照、计数聚合和下游版本边界；不再由一个长期 Actor 执行完整流水线 |
| D2 | 人工 POST 同步完成 Stage A；请求等待窗口冻结、Top N、分类 task 清单提交和首轮分发，不等待分类 LLM 和骨架 Agent |
| D3 | 月调度继续异步：建 `pending` run 后投递短 Planner；Planner 调用与人工 POST 相同的初始化服务后立即退出 |
| D4 | 初始化边界只包含 Stage A 与分类 task 创建。URL 分类 LLM、组合 Agent、网页抓取必须在子 Worker 内执行 |
| D5 | Stage B 按信源域名一条 task；一条 task 内可按现有 `classify_batch_size` 分批调 LLM |
| D6 | Stage C 按「信源 × 文章类型」一条 task；分类成功的同一短事务内增量插入 combo task，提交后再分发 |
| D7 | 骨架域新增一张 `geo_skeleton_task`，用 `kind=classification\|combo` 区分；不建跨优化分析/文章生成的总任务表 |
| D8 | 业务结果仍只写入 `geo_skeleton_url_classification` 与 `geo_skeleton_article_guide`；task 行承担状态、输入快照和分发台账 |
| D9 | 分类与组合消息只携带 `task_id`，进入统一 `skeleton_task` 队列；短 Planner / 批次扫描 / reconciliation 留在 `skeleton_analysis` |
| D10 | 组合 Worker 使用进程级 Chromium 单例；每次 render 使用当前组合白名单策略。Playwright asyncio API 非线程安全，消费 `skeleton_task` 的 Worker 默认 `threads=1`，吞吐靠 processes |
| D11 | 父计数并发更新必须使用 SQL 原子加，禁止 Python 读出-修改-写回；子任务终态、业务行、父计数在同一短事务内提交 |
| D12 | 父终态条件是「全部 classification task 终态 ∧ 已创建 combo task 全终态」；分类未完成时即使当前 combo 都结束也不得 finalize |
| D13 | 组合业务跳过写 `guide.status=skipped`，对应 **task.status=succeeded**；仅租约耗尽或未捕获基础设施失败为 **task.status=failed**，计 `combo_failed`，不写成功骨架 |
| D14 | 父 run 冻结 `params` 中的分类模型与 Agent 模型；子任务不得改用运行时配置覆盖 |
| D15 | Scheduler 每 60 秒投递一次骨架 reconciliation；补投、回收 lease、修复计数、收敛遗漏终态 |
| D16 | 任务表采用发送后确认分发；重复消息由条件认领消化 |
| D17 | 分类生成器/Agent 内部瞬时重试不增加 task `attempt_count`；任务级再执行只用于崩溃、lease 过期或未捕获基础设施失败 |
| D18 | 下游继续使用最新 `succeeded` / `partial_success` run；文章生成只消费 `guide.status=succeeded` |
| D19 | 本主题不增加「只重跑失败信源或失败组合」API |
| D20 | 删除进程内 `GEO_GENERATE_SKELETON_AGENT_CONCURRENCY`；组合并发改由 `skeleton_task` Worker 的 processes 控制 |
| D21 | 不把优化分析 `geo_optimization_issue_task` 和文章生成 `geo_generated_article.status` 迁入本表 |

## 4. 范围

### 4.1 纳入

- Stage A 同步初始化与短 Planner。
- `geo_skeleton_task`、父 run `combo_failed`、部分唯一约束与迁移。
- 按信源分类 Worker、增量创建组合 task。
- 按组合 Agent Worker、进程级 Chromium 单例改造。
- 父计数 SQL 原子加、fencing、CAS finalize。
- 周期 reconciliation。
- 人工 POST 响应扩展、月调度改为投递 Planner。
- 删除长 Actor `analyze_skeleton_run` 与进程内组合线程池。
- API Schema、生成域两份 API 文档、Apifox、README、`.env.example`、Compose 和 `FEATURE_CHANGES.md` 的实施同步。

### 4.2 不纳入

- 修改 Stage A 引用口径、12 类文章类型、分类提示词或 Agent 写作契约。
- 在初始化阶段调用分类 LLM 或抓取网页。
- 失败信源/组合的人工选择性重跑接口。
- 跨域统一 `geo_generate_task`。
- 将文章生成或优化分析 issue 迁到 `geo_skeleton_task`。
- 删除历史骨架 run / 分类 / guide 数据。
- 为本主题伪造前端页面。

## 5. 目标架构

```text
人工 POST
  └─ API 同步 prepare_skeleton_run(run_id)

月调度
  └─ 建 pending run → prepare_skeleton_run 短 Planner

prepare_skeleton_run
  ├─ 冻结 window / top_n / params / source_count / url_total
  ├─ combo_total = 0
  ├─ 短事务写 run + kind=classification 清单
  ├─ 零信源：run → succeeded
  └─ 有信源：run → running，提交后首轮分发

skeleton_task 队列
  ├─ classify_skeleton_source(task_id)
  │    ├─ 条件认领 + lease
  │    ├─ 复用 + 未命中 LLM（事务外）
  │    ├─ 短事务：写 url_classification + 分类终态
  │    │         + 插入 combo task + SQL 原子加父计数
  │    └─ 提交后分发新 combo
  └─ analyze_skeleton_combo(task_id)
       ├─ 条件认领 + lease
       ├─ 进程级 Chromium + Agent/抓取（事务外）
       └─ 短事务：写 guide + 更新 URL 抓取台账 + combo 终态
                 + SQL 原子加父计数 + CAS finalize

skeleton_analysis 队列
  ├─ run_skeleton_analysis_batch
  ├─ prepare_skeleton_run
  └─ 每 60 秒 reconcile_skeleton_tasks
```

### 5.1 组件职责

| 组件 | 职责 | 禁止承担 |
| --- | --- | --- |
| `preparation.py` | Stage A、冻结快照、创建分类 task | LLM、抓取、等待子任务 |
| `classification_execution.py` | 单信源认领、复用、分类、增量挂 combo | 跑其他信源、跑 Agent |
| `combo_execution.py` | 单组合认领、Agent、抓取、写 guide | 再分类、进程内组合线程池 |
| `dispatch.py` | task 发送、发送确认、补投选择 | 业务判定、LLM、父终态计算 |
| `reconciliation.py` | stale 恢复、计数修复、遗漏 finalize | 正常路径轮询等待 |
| `playwright_runtime.py` | 进程级 Chromium 单例；每次 render 用当前组合策略 | 绑定某个 run 的 URL 全集 |
| `skeleton.py` 仓储 | 父 run CAS、计数原子加、可用 run 查询 | 子任务字段读写 |
| `skeleton_tasks.py` 仓储 | 子任务创建、认领、lease、分发台账 | 公开骨架查询 |
| 分类/guide 仓储 | 只保存并查询业务结果 | 任务状态和重试信息 |

## 6. 数据模型

### 6.1 `geo_skeleton_analysis_run` 扩展

现有 `window_*`、`top_n`、`params`、`source_count`、`url_*`、`combo_total`、`combo_succeeded`、`combo_skipped`、`error_summary`、`started_at`、`completed_at` 保留。

Stage A 结束时冻结：

- `source_count` = 分类 task 数（Top N 信源数）
- `url_total` = 这些信源的去重 URL 总数
- `params` 含分类模型、Agent 模型、批大小、抓取/步数等；`agent_concurrency` 不再作为执行参数写入新 run（历史 run 的 params 可保留该键，忽略即可）

`combo_total` 初始化为 `0`，随分类成功递增。

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `combo_failed` | `INTEGER` | `NOT NULL DEFAULT 0` | 组合 task 执行终态失败数 |

完整计数约束：

```sql
source_count >= 0
AND url_total >= 0
AND url_classified >= 0
AND url_classification_failed >= 0
AND url_classified + url_classification_failed <= url_total
AND combo_total >= 0
AND combo_succeeded >= 0
AND combo_skipped >= 0
AND combo_failed >= 0
AND combo_succeeded + combo_skipped + combo_failed <= combo_total
```

`status` 枚举不变：`pending / running / succeeded / partial_success / failed`。

窗口、`top_n`、`params`、`source_count`、`url_total` 在 prepare 提交后只读。running 期间只允许 SQL 原子改计数列，以及 CAS 写入终态 / `completed_at` / `error_summary`。

### 6.2 新表 `geo_skeleton_task`

#### 身份与归属

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `BIGINT` | 消息唯一业务 ID |
| `run_id` | `BIGINT` | 父 run |
| `project_id` | `BIGINT` | 项目隔离 |
| `kind` | `VARCHAR(32)` | `classification` 或 `combo` |
| `normalized_domain` | `VARCHAR(255)` | 信源 |
| `article_type_code` | `VARCHAR(64) NULL` | 仅 combo 必填；分类必须 `NULL` |
| 通用审计字段 | 与 `BaseModel` 一致 | 含 `tenant_id` |

检查约束：

```text
kind IN ('classification', 'combo')
AND (kind = 'classification' AND article_type_code IS NULL
     OR kind = 'combo' AND article_type_code IS NOT NULL)
```

部分唯一索引（PostgreSQL 与 SQLite 均需）：

```text
UNIQUE (run_id, normalized_domain)
  WHERE kind = 'classification' AND is_deleted = false

UNIQUE (run_id, normalized_domain, article_type_code)
  WHERE kind = 'combo' AND is_deleted = false
```

#### 输入快照

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `site_name` | `VARCHAR(255) NULL` | 展示名 |
| `article_type_name` | `VARCHAR(64) NULL` | 仅 combo |
| `input_snapshot` | `JSON/JSONB` | 不可变输入；Worker 不得重跑 Stage A 或重新分类 |

分类 `input_snapshot`：

```json
{
  "normalized_domain": "example.com",
  "site_name": "示例站",
  "citation_count": 12,
  "urls": [
    {
      "url": "https://example.com/a",
      "normalized_url": "https://example.com/a",
      "title": "标题",
      "citation_count": 3,
      "ai_platform_counts": {"deepseek": 2},
      "quoted_texts": ["片段"]
    }
  ]
}
```

组合 `input_snapshot`：在分类快照 URL 子集上增加 `article_type_code` / `article_type_name`；只包含该类型分类成功的 URL。禁止写入网页正文。

#### 执行与分发字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | `VARCHAR(16)` | `pending / running / succeeded / failed` |
| `attempt_count` | `SMALLINT` | 成功认领次数，默认 `0` |
| `dispatch_attempt_count` | `INTEGER` | 发送尝试次数，默认 `0` |
| `dispatched_at` | `DATETIME NULL` | 最近一次已确认发送时间 |
| `next_dispatch_at` | `DATETIME NULL` | pending 的下次可投时间 |
| `lease_expires_at` | `DATETIME NULL` | running 租约截止 |
| `error_summary` | `JSON/JSONB NULL` | 四键错误摘要；成功必须 `NULL` |
| `started_at` | `DATETIME NULL` | 首次执行时间 |
| `completed_at` | `DATETIME NULL` | 终态时间 |

必要索引：

- `(run_id, kind, status, id)`
- `(status, next_dispatch_at, id)`
- `(status, lease_expires_at, id)`
- `(tenant_id, project_id)`

### 6.3 历史数据

- 为 `combo_failed` 默认 `0`。历史终态 run 的 `combo_skipped` 保持原值，不把历史业务跳过改成 `combo_failed`。
- 不为历史终态 run 伪造 task 行。
- 上线前必须停止并清空旧 `analyze_skeleton_run` 消费者，确认不存在 `pending / running` 骨架 run。迁移若发现非终态 run，拒绝继续并输出明确错误。
- reconciliation 只修复非终态父 run，不用空 task 聚合覆盖已终态历史计数。

## 7. 状态机

### 7.1 父 run

```text
pending
  ├─ 初始化失败 ────────────────────────────────────→ failed
  ├─ 初始化成功且 source_count = 0 ─────────────────→ succeeded
  └─ 初始化成功且 source_count > 0 ─────────────────→ running

running
  仅当：classification 全终态 ∧ combo 全终态
  ├─ combo_succeeded = combo_total
  │    且 url_classification_failed = 0
  │    且 combo_skipped = 0 且 combo_failed = 0 ────→ succeeded
  ├─ combo_succeeded > 0
  │    且存在分类失败或 combo_skipped/combo_failed ─→ partial_success
  └─ combo_succeeded = 0 ───────────────────────────→ failed
```

`combo_total = 0` 且全部 URL 分类失败（`url_total > 0` 且 `url_classified = 0`）落在最后一条：`failed`。不得标成空结果 `succeeded`。

终态不可回退。再次人工触发始终创建新 run。

### 7.2 子任务

```text
pending
  └─ 条件认领 ──────────────────────────────────────→ running

running
  ├─ 业务完成（分类落库 / 组合写出 succeeded 或 skipped guide）
  │                                              → succeeded
  ├─ 业务或基础设施终态失败 ─────────────────────→ failed
  ├─ lease 过期且 attempt_count < 2 ─────────────→ pending
  └─ lease 过期且 attempt_count >= 2 ────────────→ failed
```

`attempt_count` 默认最大值为 `2`。分类 LLM 内部一次修正、Agent 内部续跑不增加该计数。

`dispatch_attempt_count` 只用于可观测性，不设业务失败上限。send 失败按 60 秒间隔补投；send 已确认但超过对应 lease 仍未被认领的 pending 可安全重投。队列积压允许重复消息，条件认领保证不重复调用 LLM。

## 8. 初始化流程

### 8.1 公共准备服务

```python
prepare_skeleton_run(
    session_factory: Callable[[], Session],
    run_id: int,
    *,
    dispatch: Callable[[Sequence[int]], None] | None = None,
) -> PreparationResult
```

`PreparationResult` 固定返回：`run_id`、`status`、`source_count`、`url_total`、`elapsed_ms`。

步骤：

1. 用 `status=pending AND started_at IS NULL` 认领并写 `started_at`；此时父状态仍为 `pending`。未认领或已离开 `pending` 时返回 `skipped`。
2. 提交认领事务。
3. 新只读 Session 执行 Stage A（`load_top_source_groups`），使用 run 已快照的窗口和 `top_n`。
4. Stage A 抛出未捕获异常：短事务写 `failed` 和脱敏 `error_summary`。
5. 短事务内：写 `source_count` / `url_total` / 冻结 `params`；按 `normalized_domain` 稳定排序插入分类 task，`next_dispatch_at=now`；零信源直接 `succeeded`，否则 `running`。
6. 提交后按分类 task ID 首轮分发；单条发送失败只保留待补投，不回滚 manifest。

步骤 3～4 不得持有数据库写事务。

### 8.2 人工 POST

`POST /api/geo-generate/projects/{project_id}/skeleton-analysis-runs`

仍：租户校验、broker 预检、进行中冲突 `40948`、绕过 30 天幂等。成功路径改为调用 `prepare_skeleton_run` 并等待步骤 1～6。

典型响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 1201,
    "status": "running",
    "window_start": "2026-07-14T10:00:00",
    "window_end": "2026-08-13T10:00:00",
    "source_count": 20,
    "url_total": 180,
    "combo_total": 0,
    "combo_succeeded": 0,
    "combo_skipped": 0,
    "combo_failed": 0,
    "initialization_elapsed_ms": 420,
    "error_message": null
  }
}
```

响应状态：

- `running`：分类清单已提交，分类与组合异步执行。
- `succeeded`：窗口内无信源。
- `failed`：Stage A 受控失败；`error_message` 为脱敏摘要。

进行中冲突仍 HTTP `409` / `40948`。broker 预检失败仍 HTTP `503` / `50343`，且不创建 run。prepare 过程中 broker 发送失败不把已提交的 running run 改回失败，由 reconciliation 补投。

### 8.3 月调度

- 批次扫描、间隔天数幂等、`failed` 不阻塞、单项目隔离保持不变。
- 到期项目改为：创建 `pending` run 后投递 `prepare_skeleton_run(run_id)`，不再投递 `analyze_skeleton_run`。
- 投递 Planner 失败时仍将孤儿 pending 条件置 `failed`（`error_summary.message=dispatch_failed`）。

## 9. 父计数并发

多个分类 Worker 与组合 Worker 会同时更新同一条父 run 的计数列。禁止把父行 load 到 ORM 后在 Python 中 `+= 1` 再写回。

分类成功事务中的父更新必须是单条 SQL：

```sql
UPDATE geo_skeleton_analysis_run
SET url_classified = url_classified + :classified,
    url_classification_failed = url_classification_failed + :failed,
    combo_total = combo_total + :combo_n
WHERE id = :run_id
  AND status = 'running'
```

组合成功/失败事务分别原子加 `combo_succeeded`、`combo_skipped` 或 `combo_failed`，同样要求 `status='running'`。影响行数为 0 则整事务回滚：父已终态或 run 不存在时，不得再写业务行。

PostgreSQL 行锁使并发 UPDATE 串行化；SQLite 测试必须走同一条 SQL，不走对象赋值。

finalize 只 CAS 状态，不在 CAS 语句里改计数：

```sql
UPDATE geo_skeleton_analysis_run
SET status = :terminal,
    completed_at = :now,
    error_summary = :summary
WHERE id = :run_id
  AND status = 'running'
  AND <本事务内可见：classification 全终态>
  AND combo_succeeded + combo_skipped + combo_failed = combo_total
```

终态取值按 §7.1。影响 0 行表示不是最后一个完成者，或已被他人收敛。

计数列是加速视图。task 表是执行事实源：`combo_total` 以已插入 combo task 数为准；成功/跳过/失败以 combo task 终态为准；guide 行数作交叉检查。

## 10. 分类 Worker

### 10.1 认领

Actor 消息只接受正整数 `task_id`。认领条件：

```text
kind = 'classification'
AND status = 'pending'
AND attempt_count < 2
AND is_deleted = false
```

认领成功后：`status=running`，`attempt_count += 1`，首次写 `started_at`，`lease_expires_at = now + 1200` 秒，`next_dispatch_at = NULL`，清空仅代表旧分发失败的 `error_summary`。

分类 Actor `time_limit` 默认 900 秒；lease 必须更大。

### 10.2 事务外工作

1. 读取父 run 与 task `input_snapshot`，不重跑 Stage A。
2. 按现有规则预取同项目、当前 `classification_prompt_version`、排除本 `run_id` 的成功分类复用。
3. 未命中 URL 使用父 `params` 冻结的分类模型调用 `classify_source_urls`。
4. 不得持有写事务。

### 10.3 成功事务

同一短事务：

1. fencing：task 仍为当前 running 尝试。
2. 写入该信源全部 `geo_skeleton_url_classification` 行（复用命中带历史 `model_name`；新分类带冻结模型名；失败 URL 的 `article_type_code=NULL`）。
3. 分类 task → `succeeded`，清 lease/error，写 `completed_at`。
4. 按有效 `article_type_code` 分组插入 combo task，快照为该类型 URL 列表，`next_dispatch_at=now`。无有效类型则不插。
5. SQL 原子加父 `url_classified` / `url_classification_failed` / `combo_total`。
6. 尝试 CAS finalize。

任一步失败则全滚。提交后再分发新 combo ID。该信源 0 条可入组 URL 时，分类 task 仍为 `succeeded`。

### 10.4 失败事务

基础设施或超次失败：

1. fencing 后把快照内尚未作为成功分类落库的 URL 写成 `article_type_code=NULL`。
2. 分类 task → `failed`，写脱敏 `error_summary`。
3. 父 `url_classification_failed` 原子加上这些 URL 数；`combo_total` 不加。
4. 不插入 combo task。
5. 尝试 CAS finalize。

不得在失败路径创建 combo。

## 11. 组合 Worker 与 Playwright

### 11.1 认领与事务外执行

认领条件与分类相同，但 `kind='combo'`。组合 Actor `time_limit` 默认 1800 秒，lease 默认 2100 秒（必须大于 Actor 时限）。不同 kind 允许不同 lease，写在各自认领事务里。

认领提交后：

1. 读取 combo 快照与父冻结的 Agent 模型、步数、抓取超时等。
2. 白名单仅为快照 URL。
3. 调用现有 `analyze_combo`（全 URL 尝试、两级抓取、续跑、Markdown 抽取）。契约不变。
4. 借用进程级 Chromium 单例；httpx 客户端仍按任务创建并在任务结束时关闭。

### 11.2 进程级 Chromium

- 每个 `skeleton_task` Worker **进程** 惰性启动一个 `PlaywrightRuntime`，跨 combo 复用 Chromium，避免每条 task 启动浏览器。
- `UrlSecurityPolicy` 不再在 runtime 构造时绑定某个 run 的 URL 全集；每次 `render_html` 必须使用当前 combo 的白名单策略。
- `GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY` 继续限制同进程 BrowserContext 数，语义从「单 run」改为「单进程」。
- Playwright asyncio API 非线程安全：该 Worker `threads=1`。需要分类与组合重叠时增加 `processes`（默认 `2`）。
- 进程退出时未完成的 combo 保持 `running`，由 lease 回收。不得把浏览器共享回父 run 或跨进程。

### 11.3 成功事务

同一短事务：

1. fencing。
2. 更新该组合 URL 的 `fetch_status` / `fetch_method` / `fetch_error`。
3. 插入 `geo_skeleton_article_guide`：Agent `succeeded` → guide `succeeded`；业务 skip（抓取全失败、步数用尽、输出无效、agent_error 等现有 skip_reason）→ guide `skipped`。
4. combo task → `succeeded`。
5. 父 `combo_succeeded += 1` 或 `combo_skipped += 1`。
6. CAS finalize。

guide `(run_id, normalized_domain, article_type_code)` 唯一约束是结果层防线，不代替 task fencing。迟到 attempt 整事务回滚。

### 11.4 失败事务

lease 耗尽或未捕获基础设施失败：combo task → `failed`，`combo_failed += 1`，不写 `guide.status=succeeded`，不把业务 skip 伪装成 task 失败。若该次执行已能确定性得到现有 skip_reason，走 §11.3 业务跳过，而不是 task failed。

## 12. 可靠分发与 reconciliation

### 12.1 发送后确认

```text
send(task_id) 成功
  → dispatch_attempt_count += 1, dispatched_at = now,
    next_dispatch_at = now + lease_seconds, error_summary = NULL

send(task_id) 失败
  → dispatch_attempt_count += 1, dispatched_at 保留最近确认值,
    next_dispatch_at = now + 60 seconds, 记录 dispatch 摘要
```

禁止在发送前写 `dispatched_at`。send 成功但确认失败允许重复消息。

分类 Worker 提交后分发新 combo，使用同一套确认规则。

### 12.2 周期修复

每 60 秒 reconciliation Actor 分批处理：

1. `pending + next_dispatch_at <= now`：按 `next_dispatch_at ASC, id ASC` 补投（含 classification 与 combo）。
2. `running + lease 过期 + attempt_count < 2`：CAS 回 `pending`，清 lease/`dispatched_at`，`next_dispatch_at=now` 后补投。
3. `running + lease 过期 + attempt_count >= 2`：按 kind 走对应失败事务（分类补 URL 失败行且不建 combo；组合计 `combo_failed`）。
4. `pending` run 尚无 task：`started_at IS NULL` 时补投 Planner；`started_at` 超过 300 秒时先 CAS 清空再补投；未超过时不抢占正常初始化。
5. 非终态父计数与已提交 task/分类行/guide 不一致：锁定父行后重算，不锁 task 行，与子任务父计数更新串行化。
6. 分类全终态且 combo 全终态但父仍 `running`：CAS 收敛。

单轮默认最多 200 条 task、50 个 run。扫描 Session 不在 broker send 期间保持写事务。

## 13. 查询与下游契约

- `get_latest_usable_run` 仍取 `status IN ('succeeded', 'partial_success')` 且 `completed_at` 非空的最新 run。
- 发布配置候选与文章生成只列出 `guide.status=succeeded`；`skipped` guide 与 failed combo 不得进入生成上下文。
- 工作台若展示骨架 run 状态，`partial_success` 必须能通过 `status` 与 `combo_succeeded/combo_total` 识别不完整，不得描述为全部组合成功。
- 本主题不新增骨架 run 列表查询接口；人工 POST 响应带上计数供联调。
- 新 run `running` 时，下游继续使用上一个可用 run，与现有「最新可用快照」一致。

## 14. 配置与部署

新增：

| 配置 | 默认值 | 说明 |
| --- | ---: | --- |
| `GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS` | `900` | 单信源分类 Actor 墙钟 |
| `GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS` | `1200` | 分类 lease，必须大于分类 Actor 时限 |
| `GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS` | `1800` | 单组合 Actor 墙钟 |
| `GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS` | `2100` | 组合 lease，必须大于组合 Actor 时限 |
| `GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS` | `2` | 两类 task 共用最大认领次数 |
| `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS` | `60` | reconciliation 间隔 |
| `GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE` | `200` | 单轮 task 上限 |
| `GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE` | `50` | 单轮 run 上限 |

移除：

- `GEO_GENERATE_SKELETON_AGENT_CONCURRENCY`
- `GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS`（长父 Actor 删除）

lease 与 Actor 时限增加跨字段校验：分类、组合各自 `lease > time_limit`。

部署新增独立 `worker-skeleton-task`，默认：

```text
GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES=2
GEO_GENERATE_SKELETON_TASK_WORKER_THREADS=1
queue=skeleton_task
```

前两项是 Compose/Dramatiq 部署参数，不是应用 `Settings` 字段。`threads` 必须为 1。`processes=2` 使默认部署上分类与组合可以跨进程重叠。

`worker-geo-generate` 继续消费 `optimization_analysis / skeleton_analysis / article_generation`；`skeleton_analysis` 只承载批次扫描、短 Planner 和 reconciliation。

短 Planner Actor 固定 240 秒墙钟，stale 恢复阈值 300 秒；两者为代码安全常量，不新增环境配置。

## 15. 错误与安全

- 错误摘要复用 `build_error_summary`，禁止保存 Key、完整网页正文、上游完整响应或 traceback。quoted_text 样本已在 Stage A 截断，task 快照可保留该截断结果，不得再扩大。
- task 消息只携带 `task_id`。
- Worker 必须从 task → run → project 校验归属和未删除。
- 公开 API 不返回 task `error_summary`、`input_snapshot` 或 `reason_prompt`。
- 租户字段在 run、task、分类行、guide 四层一致；跨租户按不存在处理。
- LLM、HTTP 抓取、Playwright、消息发送均不得位于数据库写事务内。
- `fetch_url` 白名单与 SSRF 规则不变；进程级浏览器不得放松为「进程内任意 URL」。

## 16. 迁移与发布顺序

1. 备份数据库与相关运行日志。
2. 停止 Scheduler 和消费 `skeleton_analysis` 的旧长 Actor Worker。
3. 确认旧 `analyze_skeleton_run` 队列已清空，库中无 `pending / running` 骨架 run。
4. 执行 Alembic migration：`combo_failed`、计数约束、`geo_skeleton_task` 与部分唯一索引。
5. 部署新 API、Scheduler、`worker-geo-generate`（短任务）和 `worker-skeleton-task`。
6. 先启动 Worker，再启动 Scheduler，最后切 API 流量。
7. 人工触发一个匿名化项目，确认同步 Stage A、按信源分类、增量组合、父终态和下游可用 run。

应用回滚不得默认 downgrade 数据库。旧代码不认识 `combo_failed` 和 task 表，回滚前必须停止流量并做数据兼容评估。

## 17. 测试与验收

### 17.1 自动化测试

- 人工 POST 返回前已冻结窗口、创建全部分类 task，且未调用分类 LLM / Agent / 抓取。
- 人工 POST 零信源直接 `succeeded`。
- 月调度只投递 Planner。
- 分类重复消息只认领一次。
- 单信源分类成功：URL 行、分类终态、combo 行、父 `combo_total` 同事务；提交后才分发 combo。
- 两信源并发结束时父 `combo_total` 为两者之和，无丢失更新（用 SQL 增量，可在 SQLite 串行事务下验证累加语义）。
- 分类未全部结束时，即使已有 combo 全部完成，父仍 `running`。
- 单 combo 成功/业务跳过/执行失败不影响兄弟任务。
- 全成功、部分成功、全失败、全分类失败、真实空结果五种父终态正确。
- send 成功但确认失败产生重复消息时不重复 guide。
- 迟到 attempt 被 fencing 拒绝，不重复加父计数、不重复插 combo。
- lease 过期恢复、达到最大尝试失败、stale parent 恢复。
- reconciliation 可修复人为制造的父计数偏差和遗漏 finalize。
- 下游最新可用 run 在新 run `running` 时仍指向旧 `succeeded/partial_success`。
- 进程级 Playwright：第二次 combo 复用同一 runtime；策略按 combo 白名单隔离。
- migration 拒绝非终态 run；历史终态 `combo_failed=0` 且无 task 行。

### 17.2 完成标准

1. 父 run 没有等待子任务的长期 Worker。
2. 人工触发同步 Stage A 且不调用外部 LLM、不抓网页。
3. 每个分类/组合 task 是独立消息和独立恢复边界。
4. 任何子任务终态都不会造成 task、业务行、父计数三者部分提交。
5. 分类未完成不得 finalize；部分成功通过状态和计数对外明确。
6. 进程退出、重复消息、投递确认失败和 lease 超时均有自动恢复路径。
7. Chromium 是 Worker 进程资源，不是 run 资源。
8. 相关代码、迁移、测试、API 文档、配置、README、Compose、Apifox 与 `FEATURE_CHANGES.md` 在实施时同步完成。

## 18. 已知边界

- 上游 LLM 没有业务幂等键时，Worker 在 LLM/Agent 成功返回后、数据库事务提交前崩溃，可能产生一次额外付费调用或重复抓取，但不会产生重复 guide / 重复 combo task。
- 默认 `threads=1` 时，同一进程内分类会排在长 combo 之后；默认 `processes=2` 用于跨进程重叠。若仍不够，后续可把分类拆到独立队列，本主题不拆。
- 人工 API 同步 Stage A 的生产耗时需上线后用真实 PostgreSQL 观察；Stage A 已是批量聚合，不把分类 LLM 前移，也不静默裁剪 Top N。
- 失败信源或失败组合的人工补跑属后续独立主题。
- 共享 dispatch/lease 协议可在实施时与优化分析复用模块，但物理表保持分域。
