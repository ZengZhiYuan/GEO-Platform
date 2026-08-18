# 生成文章工作台优化分析执行 PLAN

> 日期：2026-08-08
> 状态：待确认
> 关联：同目录 [SPEC.md](./SPEC.md)（契约真源）；数据层见 [../2026-08-07-生成文章工作台数据库设计/](../2026-08-07-生成文章工作台数据库设计/)；查询侧见 [../2026-08-08-生成文章工作台查询与编辑API/](../2026-08-08-生成文章工作台查询与编辑API/)

本 PLAN 落地 SPEC §2.1：每周 Cron + 两级 Dramatiq 编排 + 7 天窗口范围选择 + 确定性 `platform_results` / 优先级 + 人工异步重跑 API。**本主题交付时优化理由 LLM 生成保留 `generate_optimization_reason_todo`，有待优化问题时批次 `failed`**；该 TODO 已由后续主题 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/PLAN.md) 落地（勿回写为本主题当时已实现）。零 DB 迁移。采用 Red-Green TDD：每阶段先写失败测试，再最小实现转绿。

## 1. 前置确认

- 数据层已就绪：`OptimizationAnalysis` / `OptimizationIssue` 及 `repositories/optimization_analyses.py`、`optimization_issues.py`（含 `create_analysis`、`update_analysis_fields`、`get_latest_succeeded`、`create_issues`）已合入 `geo_generate_0005`。
- 查询侧已就绪：`GET /projects/{id}/optimization-issues` 读最新成功批次；本主题不改其契约。
- 监测侧可复用（只读依赖，禁止反向）：
  - `ObservationScopeRequest` / `resolve_observation_scope` / `ObservationScope`（`observation_scope.py`）
  - `aggregate_brand_metrics(db, scope, ["mention_rate"], ())` → `aggs.get("target")`（`metric_engine.py`）
  - `get_brand_sentiment_overview(...)` 或收窄 scope 后 `aggregate_metrics` 四类情绪 `numerator`（`brand_sentiment.py` / `metric_engine.py`）
  - `resolve_prompt_type_label`（`metadata.py`）；`Prompt` outerjoin `CoreKeyword`
  - active 项目扫描范式对齐 `periodic_service.py`：`status=="active" ∧ is_deleted=false`
  - 目标品牌：`Brand.brand_type=="target" ∧ status=="active" ∧ is_deleted=false`
- 调度 / worker 范式：`register_periodic_report_jobs` + `run_periodic_report_batch` 两级投递。
- 运行环境：所有 Python / pytest 使用 `backend/.venv` 显式可执行文件；后台单测最大超时 60s。

## 2. 交付物清单

| 文件 | 动作 | 内容 |
| --- | --- | --- |
| `backend/app/geo_generate/services/optimization_analysis.py` | 新增 | 范围选择、判定、优先级、编排、失败收尾、人工触发、理由钩子（本主题注入未接入实现） |
| `backend/app/geo_generate/services/optimization_reason.py` | 新增 | `generate_optimization_reason_todo` 协议与默认未接入实现（显式失败）；真实生成见后续主题 |
| `backend/app/geo_generate/schemas/articles.py` | 修改 | 追加人工触发响应 Schema（或同文件旁新增小节 schema） |
| `backend/app/geo_generate/api/optimization_analysis.py` | 新增 | `POST .../optimization-analysis-runs` |
| `backend/app/geo_generate/api/__init__.py` | 修改 | 注册新 router |
| `backend/app/geo_generate/repositories/optimization_analyses.py` | 修改 | 追加本周非 failed 批次查询、条件认领 `pending→running`（若不宜塞 service 原生 SQL） |
| `backend/app/worker/actors/optimization_analysis.py` | 新增 | batch actor + analyze actor（队列 `optimization_analysis`） |
| `backend/app/scheduler/jobs.py` | 修改 | `register_optimization_analysis_job` + fire callback |
| `backend/app/scheduler/main.py` | 修改 | `create_scheduler` 中注册新 job（`register_periodic_report_jobs` 之后） |
| `docker-compose.yml` / README / `.env.example` | 修改 | 新增 `worker-optimization-analysis` 服务与说明 |
| `backend/tests/geo_generate/test_optimization_analysis_*.py` | 新增 | 判定 / 编排 / API / 调度注册测试 |
| `backend/tests/geo_generate/optimization_analysis_factories.py` | 新增 | eligible Run + Observation 矩阵测试夹具 |
| 需求说明书 / 数据库设计说明书 | 修改 | 按 SPEC §12 回改情绪规则与 §22 待确认项 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 修改 | 追加本主题变更 |

不改动：三张表结构 / Alembic、`frontend/*`、监测侧总文档、`GET optimization-issues` 契约、文章创作闭环 API。

## 3. Service / Actor 契约

### 3.1 纯函数（无 IO，优先单测）

| 函数 | 签名（语义） | 职责 |
| --- | --- | --- |
| `mention_rate_severity` | `(rate: Decimal \| None) -> Literal["high","medium","low"] \| None` | `[0,0.20)=high`，`[0.20,0.40)=medium`，`[0.40,0.60)=low`，`≥0.60` 或不存在 → `None` |
| `sentiment_severity` | `(pos, neu, neg, mixed: int) -> Literal["high","medium","low"] \| None` | `neg>0→high`；否则 `mixed>0→medium`；否则 `neu>0→low`；否则全正面 → `None` |
| `issue_priority` | `(severities: Sequence[str]) -> Literal["high","medium","low"]` | 取最高档 |
| `build_mention_platform_result` / `build_sentiment_platform_result` | 输入指标 → `platform_results` 单项 dict | 对齐 DB §8.1–8.3（含 `excluded`） |

### 3.2 编排函数

| 函数 | 签名（语义） | 职责 |
| --- | --- | --- |
| `select_analysis_scope` | `(db, *, project_id, period_end) -> AnalysisScope` | `period_start=period_end-7d`；`ObservationScopeRequest(start_at, end_at, end_exclusive=False)`；品牌导向情绪路径另设 `require_sentiment_compatible=True`；输出 `monitor_run_ids` / 实际窗口 |
| `evaluate_project_platforms` | `(db, *, project_id, scope) -> list[EvaluatedIssue]` | 加载窗口内 Prompt×平台；按 Observation 冻结 `contains_brand` 分支算 `platform_results` + 平台档位；过滤无待优化平台的问题 |
| `claim_analysis` | `(db, analysis_id) -> OptimizationAnalysis \| None` | `UPDATE status='running', started_at=... WHERE id=? AND status='pending'`；0 行 → `None` |
| `fail_analysis` | `(db, analysis_id, error_summary)` | 新短事务写 `failed` / 脱敏截断 `error_summary` / `completed_at`；不写问题行 |
| `publish_succeeded` | `(db, analysis, *, monitor_run_ids, issues, reason_model)` | 同短事务 `create_issues` + `status=succeeded`；空问题允许 `reason_model=null` |
| `run_analysis_pipeline` | `(db, analysis_id, *, reason_generator)` | 认领 → 范围 → 判定 → 理由钩子 → 发布或失败收尾；监测/理由调用在写事务外 |
| `enqueue_weekly_batch` | `(db, *, period_end, dispatch)` | 扫 active 项目；本周非 failed 幂等跳过；无候选 Run pre-filter 跳过；建 `pending` + `dispatch(analysis_id)`；单项目异常隔离 |
| `trigger_manual_run` | `(db, *, project_id) -> OptimizationAnalysis` | `ensure_project_tenant_access` → broker 可用检查 → 建 `pending` → 投递 analyze actor；绕过幂等与 pre-filter |

### 3.3 理由钩子（本主题：未接入 TODO）

```python
class OptimizationReasonGenerator(Protocol):
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        """返回 (optimization_reason, reason_prompt, reason_model)。"""

class UnconfiguredOptimizationReasonGenerator:
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        raise BusinessException(message="优化理由生成能力未配置", code=50346)
```

**本主题交付时**生产默认注入 `Unconfigured...`。测试可用 Fake 验证「有问题且理由可用 → succeeded」路径；**生产路径禁止 Fake 写伪理由**。未接入时有待优化问题 → 整批 `failed`（SPEC §4）。真实 LLM 生成器由后续主题 [2026-08-09-优化理由LLM生成](../2026-08-09-优化理由LLM生成/PLAN.md) 落地并替换默认注入。

### 3.4 Actor

| Actor | 队列 | 行为 |
| --- | --- | --- |
| `run_optimization_analysis_batch` | `optimization_analysis` | `max_retries=0`；调用 `enqueue_weekly_batch` |
| `analyze_optimization_analysis` | `optimization_analysis` | `max_retries=0`；调用 `run_analysis_pipeline` |

可注入 `session_factory`（对齐 `worker/actors/report.py`）。

### 3.5 调度

- Job id：`optimization_analysis:weekly`
- Cron：每周一 `06:00`，`timezone=Asia/Shanghai`
- Callback：只 `run_optimization_analysis_batch.send()`，不建批次、不读监测事实

### 3.6 人工 API

`POST /api/geo-generate/projects/{project_id}/optimization-analysis-runs`

- 无请求体（`extra=forbid` 空对象可选）
- 成功：`{"id", "status":"pending", "period_start", "period_end"}`
- `40400` 跨租户/项目/不存在；`50343` broker 不可用且不建批次

错误码 `50346` 仅用于理由能力未配置的**内部**失败摘要映射（HTTP 不暴露异步失败）；人工接口不直接返回 `50346`。

## 4. 分阶段实施（TDD）

### P0 纯判定与优先级

1. Red：`test_optimization_analysis_rules.py`
   - 提及率边界：`0.199→high`，`0.20→medium`，`0.399→medium`，`0.40→low`，`0.599→low`，`0.60→None`，`None→None`
   - 情绪：`neg>0→high`；仅 `mixed→medium`；仅 `neu→low`；全 `pos→None`；`valid=0` 由上层标 `excluded`，本函数不接收
   - 问题级：`["low","high"]→high`；`["low","medium"]→medium`；`["low"]→low`
2. Green：实现 §3.1 纯函数 + `platform_results` 单项构造（含 `excluded` 形态）。
3. 验证：`backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_optimization_analysis_rules.py`

### P1 范围选择与平台判定（读监测事实）

1. 新增夹具 `optimization_analysis_factories.py`：
   - 复用 / 精简 `tests/geo_monitoring/observation_factories.py` 思路：`ensure_fact_tables` + segment id + 构造 `MonitorProject` / target `Brand` / `PromptSet` / `Prompt` / `AIPlatform` / eligible `MonitorRun`（`status/analysis_status in {completed,partial_success}`，`fact_integrity_status=passed`，版本字段齐全，`completed_at` 在窗口内）+ `Observation`（`success/is_valid/contains_brand`）+ 目标 `RunBrandScope` + `ObservationBrand`（`is_mentioned` / `sentiment_label`）。
2. Red：`test_optimization_analysis_evaluate.py`
   - 7 天窗口外 Run 不进入 `monitor_run_ids`
   - 非品牌导向：分母 10、提及 5 → `mention_rate="0.5000"`、`needs_optimization=true`、档位 medium；提及 6 → 不优化
   - 无分母 → `evaluation_status=excluded`、`mention_rate=null`、有 `exclusion_reason`
   - 品牌导向：`negative` 计入 high；仅 `mixed`→medium；仅 `neutral`→low；全 `positive`→不写入 issue；`valid=0`→excluded
   - `contains_brand` 以 Observation 冻结为准（Prompt 表与 Observation 不一致用例）
   - 多平台混档 → 问题 `priority` 取最高
3. Green：`select_analysis_scope` + `evaluate_project_platforms`（事务外只读）。
4. 调用范式（实现时必须遵守）：

```python
base = resolve_observation_scope(
    db,
    ObservationScopeRequest(
        project_id=project_id,
        start_at=period_start,
        end_at=period_end,
        end_exclusive=False,
        require_sentiment_compatible=True,  # 情绪路径需要
    ),
)
scoped = ObservationScope(
    project_id=base.project_id,
    eligible=base.eligible,
    prompt_ids=(prompt_id,),
    platform_codes=(platform_code,),
    configured_brand_ids=base.configured_brand_ids,
)
agg = aggregate_brand_metrics(db, scoped, ["mention_rate"], ()).get("target")
```

### P2 编排状态机（空批次成功 / 理由 TODO 失败 / 认领幂等）

1. Red：`test_optimization_analysis_pipeline.py`
   - 窗口有 Run、全部达标 → `succeeded` 空批次、`reason_model is None`、无 issue 行；`GET optimization-issues` 返回 `analysis` 非空、`issues=[]`
   - 窗口无 Run → `failed`，有 `error_summary`，无 issue
   - 有待优化问题 + 默认未配置理由生成器 → `failed`，无 issue，上一 `succeeded` 仍被 `get_latest_succeeded` 返回
   - 注入 Fake 理由生成器 → `succeeded`，issue 行含 `optimization_reason` / `reason_prompt` / `priority` / 完整 `platform_results`；`reason_model` 非空
   - 同 `analysis_id` 二次 `run_analysis_pipeline`（已 `running`/`succeeded`）→ 认领返回空，不重复写 issue
2. Green：`claim_analysis` / `fail_analysis` / `publish_succeeded` / `run_analysis_pipeline`；错误摘要走现有脱敏截断。
3. 断言：判定与理由调用不在写事务内（可用 session 事件或 spy：写事务窗口内无 `aggregate_*` / `reason_generator.generate` 调用）。

### P3 批量调度与幂等 / pre-filter

1. Red：`test_optimization_analysis_batch.py`
   - 两 active + 一 disabled/archived → 只扫描 active
   - 本周已有 `pending|running|succeeded` → 该项目跳过（幂等）
   - 本周仅有 `failed` → 允许再建
   - 窗口内无候选 Run → 不建 item（pre-filter）
   - 单项目 `dispatch` 抛错 → 计入失败计数，其他项目仍投递
2. Green：`enqueue_weekly_batch` + 仓储辅助（本周窗口查询）。
3. PG advisory lock：实现时用 `pg_try_advisory_xact_lock`；SQLite 测试跳过 lock，依赖认领条件更新。可用 `dialect.name == "postgresql"` 分支。

### P4 Actor + Cron 注册

1. Red：
   - `analyze_optimization_analysis` 可被同步调用（stub broker）跑通 P2 空批次路径
   - `run_optimization_analysis_batch` 调用后对符合条件项目产生 `pending→...` 流水
   - `create_scheduler`（或 `register_optimization_analysis_job`）后存在 job id `optimization_analysis:weekly`，触发器为周一 06:00 Asia/Shanghai
2. Green：`worker/actors/optimization_analysis.py`；`jobs.register_optimization_analysis_job`；`scheduler/main.py` 插入注册调用。
3. Compose：仿 `worker-report` 增加 `worker-optimization-analysis`（`--queues optimization_analysis`）；README / `.env.example` 简述队列与进程。

### P5 人工重跑 API

1. Red：`test_optimization_analysis_api.py`
   - 合法项目 → `code=0`，返回 `id/status=pending/period_*`；库中存在对应 `pending` 行；stub broker 下 analyze 可被消费或至少 `.send` 被调用
   - 重复 POST → 两个不同 `id`（绕过周幂等）
   - 无 eligible Run → 批次最终 `failed`（异步；测试可直接调 `run_analysis_pipeline` 断言，或 stub 同步执行）
   - 跨租户 / 跨项目 → `40400`
   - monkeypatch broker 不可用 → `50343`，库中无新批次
2. Green：schema + `api/optimization_analysis.py` + `trigger_manual_run`；`api/__init__.py` 注册。
3. 回归：既有 `test_article_api.py` 全绿；跨租户用例把新 POST 纳入 `40400` 矩阵（可选追加一条）。

### P6 文档回改与 FEATURE_CHANGES

1. 需求说明书：
   - §9.4 / §21.1 / BR-003：改为「仅全部正面不优化；负面 / 褒贬不一 / 中性纳入」
   - §9.1：触发方式改为「每周一定时 + 人工重跑」
   - §22：勾销第 1/2/3/4/5；第 6 标注 `excluded` 兜底
2. 数据库设计说明书 §8.3：同步情绪四档与平台档位；§18 将三个 TODO 标为已由本主题落地，保留 / 新增 `generate_optimization_reason_todo`（该理由 TODO 的后续落地见 2026-08-09 主题）。
3. `FEATURE_CHANGES.md`：摘要（每周优化分析执行、情绪规则变更、人工重跑、理由本主题仍 TODO）、影响范围、验证命令。
4. 局部目录检查：主题目录含 `SPEC.md` + `PLAN.md`；内部引用有效；`git diff --check`。

## 5. 测试夹具要点

- 复用 `tests/geo_generate/conftest.py`：`db` / `client` / `target_brand` / `tenant_b_client` / `auth_context`。
- eligible Run 最低字段（缺一可能被 scope 排除）：`status`、`analysis_status`、`fact_integrity_status="passed"`、`completed_at`、`fact_schema_version`、`metric_version`、`normalization_version`、`prompt_set_version`、`brand_scope_version`、`collection_source`。
- 提及率样本：`Observation.contains_brand=False`（organic_brand）；情绪样本：`contains_brand=True` + target `ObservationBrand.sentiment_label`。
- 构造 issue 发布时（Fake 理由路径）必须满足 NOT NULL：`reason_prompt` dict、`optimization_reason`、`priority`、`analyzed_at`。

## 6. 验证命令

```bash
# 规则纯函数
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_optimization_analysis_rules.py

# 判定 + 编排 + 批量
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py

# API + 既有工作台回归
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_article_api.py

# 生成域回归
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

（Windows 开发机将 `backend/.venv/bin/python` 换为 `backend\.venv\Scripts\python.exe`。）单测后台执行最大超时 60s。无 Alembic。源码改动后若存在 `.codegraph/`：`codegraph sync`。

## 7. 完成标准

- SPEC §13 验收项有对应测试且全绿；空批次可 `succeeded`；有待优化问题且理由未接入时 `failed` 且不污染上一成功批次。
- Cron 注册存在；compose / README 含 `optimization_analysis` worker。
- 人工 POST 契约与错误码一致；`GET optimization-issues` 行为不变。
- 需求说明书与 DB 设计说明书已按 SPEC §12 回改；`FEATURE_CHANGES.md` 已追加。
- 无 DB 迁移、无伪理由、无监测侧总文档改动、无 `frontend/` 改动。
- 局部目录检查通过；`git diff --check` 无异常；无敏感信息。

## 8. 风险

| 风险 | 处理 |
| --- | --- |
| 理由 TODO 导致有问题项目每周 `failed` | 产品已接受；空批次仍可成功；FEATURE_CHANGES 与错误摘要明确「理由能力未配置」；已由后续主题 2026-08-09 接理由 |
| `prompt×platform` 循环 N+1 聚合 | 本期无性能 SLA；先正确复用 metric_engine；数据量证明瓶颈后再批量 SQL |
| SQLite 无 advisory lock | 认领条件更新兜底；PG 生产路径加 lock |
| eligible Run 字段遗漏导致「假无数据」 | 夹具与工厂统一封装；P1 单测锁定字段集合 |
| 情绪规则扩大待优化范围 | 文档真源同步回改；验收用例覆盖中性 low |
| broker / scheduler 进程遗漏 | compose 与 README 列入完成标准；人工 API 在 broker 不可用时 `50343` |

## 9. 建议提交切片

1. `test(rules)+feat(rules)`：P0
2. `test(evaluate)+feat(evaluate)`：P1
3. `test(pipeline)+feat(pipeline)`：P2
4. `test(batch)+feat(batch/actors/scheduler)`：P3–P4
5. `test(api)+feat(api)`：P5
6. `docs:`：P6 真源回改 + FEATURE_CHANGES

每切片在测试转绿后提交；未获用户要求不自动 commit。
