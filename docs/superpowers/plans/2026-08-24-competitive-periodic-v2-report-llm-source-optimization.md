# 竞争周期报告 LLM 信源优化分析 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在既有 `report-worker` 的竞争周期报告生成链路中，基于第 1 章监测指标和第 2 章作品引用事实调用 LLM，生成可审计、可复用的结构化“优化哪个信源”分析，并渲染为报告第 3 章。

**Architecture:** `competitive_periodic_v2` 保持 API 异步、Worker 内同步等待 LLM 的模式。Worker 先构建确定性报告 context 和最小化事实包，将事实输入快照持久化到 `GeoReport`；在数据库事务外调用复用的 Agent LLM 客户端；随后以校验后的结构化输出渲染报告。成功结果与输入快照都保存在同一报告行，渲染或 OSS 重试只复用已保存结果，LLM 失败则报告进入既有 `failed` 状态。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy 2.0、Alembic、Pydantic v2、Jinja2、Dramatiq `report` 队列、pytest。

**Spec:** `docs/superpowers/specs/2026-08-24-competitive-periodic-v2-report-llm-analysis-design.md`

## Global Constraints

- 仅 `competitive_periodic_v2` 周期 PDF 使用本能力；`structured`、单 Run 报告、现有预览接口均不得同步调用 LLM。
- 报告 API 仍只创建 `GeoReport(status=pending)` 并投递 `generate_report_task`；LLM 只能在 `worker-report` 中同步等待，不能新增队列、Actor、前端轮询状态或外部服务。
- LLM 输入仅来自监测域：第 1 章确定性指标和 `geo_tracked_work`、`geo_work_citation_event`、`geo_work_citation_daily` 聚合的作品引用事实；禁止导入或读取 `geo_generate`、`OptimizationAnalysis`、`GenerateArticle`、`GeoReportGenerationProjection`。
- Metric Engine 指标、作品引用事实和数据完整度均由 SQL/Python 确定性计算；LLM 只生成文字分析、优先级和建议，不得产生或覆盖统计指标。
- LLM 调用、Chromium PDF 和 OSS 请求不得处于数据库长事务内。失败日志使用既有 `LLMCallContext` / `DbLLMFailureSink`，输入、日志和异常不得包含完整 Prompt、原始回答、完整作品 URL、密钥或 token。
- 新增 `GeoReport` 审计列必须有 Alembic migration；不建新的报告分析主表，不滥用 `data_scope_snapshot`，不删除现有生成域投影表或服务（其是否还有其他消费者不属于本计划）。
- 没有可分析的已发布信源时，不调用 LLM；报告完成并在第 3 章显示“缺少已发布作品引用事实，无法形成信源优化分析”。其他 LLM 配置、传输、解析或业务校验失败均使报告失败，不能交付缺失第 3 章的 PDF。
- 所有后端命令使用 `backend/.venv/Scripts/python.exe`；不创建、切换、提交或推送 Git 分支，除非用户另行授权。

---

## 计划内文件结构

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/report_source_optimization.py`（新增） | 由确定性 context 构造脱敏事实包、调用报告 LLM、校验候选边界、将结果转换为报告第 3 章展示模型。 |
| `backend/app/geo_monitoring/agents/schemas.py` | 定义并注册 `report_source_optimization` 的严格 Pydantic 输出 Schema。 |
| `backend/app/geo_monitoring/agents/prompts.py` | 定义只允许基于事实包和候选信源输出的报告专用 Prompt。 |
| `backend/app/core/llm_failure_log.py` | 登记 `geo_monitoring.report` 失败来源，供报告 LLM 审计。 |
| `backend/app/core/config.py`、`.env.example`、`README.md` | 增加报告专用 LLM 开关、超时与重试配置，并说明生产前置条件。 |
| `backend/app/geo_monitoring/reports/storage.py` | 扩展 `GeoReport` 审计列，并在 `process_report_generation` 中编排“冻结输入 → 事务外 LLM → 持久化结果 → 渲染”。 |
| `backend/alembic/versions/20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py`（新增） | 为 `geo_report` 增加报告 LLM 审计列；`revision = "geo_monitoring_0049"`，`down_revision = "geo_monitoring_0048"`。 |
| `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py` | 在已有作品引用聚合中补充稳定 `source_key`、信源类型和候选所需的确定性计数。 |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 先构造第 1、2 章事实，再接受已校验的第 3 章 section；不再调用生成域投影。 |
| `backend/app/geo_monitoring/reports/competitive_periodic_sources.py`（删除） | 当前文件唯一职责是读取生成域投影；由新的报告 LLM service 取代。 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 重排为 1 数据概览 → 2 文章引用追踪 → 3 指标分析，并渲染 LLM 总体分析、优先级表和逐信源策略卡。 |
| `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`（新增） | 覆盖事实包、结构化校验、候选越界和结果展示转换。 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py` | 覆盖 Worker LLM 成功、失败、无候选、渲染/OSS 重试复用快照和异步 API 语义。 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`、`test_competitive_periodic_html.py`、`test_competitive_periodic_sources.py` | 更新章节顺序、context 契约，并移除生成域投影断言。 |
| `backend/tests/geo_monitoring/reports/test_report_model_migration.py`、`backend/tests/test_config.py` | 覆盖新增列、Alembic SQL、配置校验与脱敏配置展示。 |
| `docs/change-notes/competitive-periodic-v2-report-llm-source-optimization.md`（新增） | 记录接口语义、数据库审计、配置、失败处理和验证命令。 |

## 统一接口契约

实现中统一使用以下名称，后续任务不得改名或平行实现：

```python
REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY = "report_source_optimization"
REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION = "1.0"

def build_report_source_optimization_fact_snapshot(
    *, report: GeoReport, context: dict[str, Any]
) -> dict[str, Any]: ...

async def generate_report_source_optimization(
    *, report: GeoReport, fact_snapshot: dict[str, Any], llm_client: AgentLLMClient
) -> tuple[dict[str, Any], AgentLLMResult]: ...

def build_report_source_optimization_section(
    *, fact_snapshot: dict[str, Any], result_json: dict[str, Any] | None
) -> dict[str, Any]: ...
```

事实包根节点固定为 `schema_version`、`report`、`chapter1_metrics`、`chapter2_work_citations`、`source_candidates`。`source_candidates[*].source_key` 固定为 `TrackedWork.normalized_domain`，是 LLM 可选择的唯一稳定键；显示名、信源类型、作品数、被引作品数、引用次数、引用率、关联 Prompt 数、覆盖平台和数据范围状态由确定性聚合提供。

---

### Task 1: 报告 LLM 审计存储、配置和失败来源

**Files:**

- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/llm_failure_log.py`
- Modify: `.env.example`
- Modify: `README.md`
- Create: `backend/alembic/versions/20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_model_migration.py`
- Modify: `backend/tests/test_config.py`

**Interfaces:**

- Consumes: 现有 `GeoReport`、`Settings`、`LLMFailureSource` 和 Alembic `geo_monitoring_0048` 基线。
- Produces: 可审计的报告 LLM 输入/输出存储、报告专用运行配置，以及 `LLMFailureSource.GEO_MONITORING_REPORT = "geo_monitoring.report"`。

- [ ] **Step 1: 为新增列和配置写失败测试**

在 `test_report_model_migration.py` 断言 `GeoReport` 和迁移 SQL 包含如下六列；在 `test_config.py` 断言配置默认值、正整数校验和运行时配置摘要不输出 API key：

```python
assert {
    "report_llm_input_snapshot",
    "report_llm_input_hash",
    "report_llm_schema_version",
    "report_llm_result_json",
    "report_llm_model",
    "report_llm_generated_at",
}.issubset(set(GeoReport.__table__.c.keys()))

assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED is True
assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS > 0
assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS >= 1
```

- [ ] **Step 2: 运行失败测试确认契约尚不存在**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\test_config.py -k "report_llm or source_optimization"
```

Expected: FAIL，缺少 `GeoReport` 列、配置字段或 migration 断言。

- [ ] **Step 3: 实现最小 ORM、迁移和配置变更**

在 `GeoReport` 增加以下字段；JSON 使用项目的 `JSON_VALUE`，hash 固定 64 字符，时间使用时区感知 `DateTime(timezone=True)`：

```python
report_llm_input_snapshot: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
report_llm_input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
report_llm_schema_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
report_llm_result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
report_llm_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
report_llm_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
```

新增配置并在 `.env.example`、README 中说明：

```python
REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED: bool = True
REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS: int = Field(default=90, gt=0)
REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS: int = Field(default=2, ge=1, le=5)
```

报告专用设置只能覆盖本次调用的 `AgentLLMConfig.timeout_seconds`、`max_attempts`；base URL、provider、模型和密钥仍只来自 `AGENT_LLM_*`。关闭开关且有候选信源时，抛出可审计的报告 LLM 配置错误并让报告失败，不能静默输出空第 3 章。

新迁移固定使用 `revision = "geo_monitoring_0049"`、`down_revision = "geo_monitoring_0048"`。`upgrade()` 用 `op.add_column` 增加六列；`downgrade()` 以相反顺序删除六列。不要修改 0048 迁移，也不要操作 `geo_report_generation_projection`。

- [ ] **Step 4: 运行 migration 与配置测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\test_config.py -k "report_llm or source_optimization"
& backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
& backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: PASS；SQL 只为 `geo_report` 增加/删除六个审计列，不含删除数据或生成域表操作。

### Task 2: 结构化输出、提示词和报告 LLM 服务

**Files:**

- Modify: `backend/app/geo_monitoring/agents/schemas.py`
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Modify: `backend/app/core/llm_failure_log.py`
- Create: `backend/app/geo_monitoring/reports/report_source_optimization.py`
- Create: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`
- Modify: `backend/tests/geo_monitoring/agents/test_prompts.py`

**Interfaces:**

- Consumes: `AgentLLMRequest`、`AgentLLMResult`、`create_agent_llm_client`、`LLMCallContext` 和 Task 1 的配置。
- Produces: `ReportSourceOptimizationOutput`、`report_source_optimization` Prompt、输入哈希/候选校验和报告展示 section。

- [ ] **Step 1: 写输出边界和候选越界的失败测试**

覆盖合法输出、未知字段、候选外信源、重复 `source_key`、候选外平台、P0/P1/P2 以外优先级和过长文本：

```python
def test_validate_rejects_source_and_platform_outside_fact_snapshot():
    facts = {"source_candidates": [{"source_key": "travel.example", "platform_codes": ["qwen"]}]}
    result = {"overall_analysis": "结论", "priority_rows": [{
        "source_key": "unknown.example", "priority": "P0", "core_problem": "问题",
        "expected_platforms": ["deepseek"], "expected_metric": "建议目标",
    }], "source_strategies": []}
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=facts)
```

- [ ] **Step 2: 运行失败测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_source_optimization.py backend\tests\geo_monitoring\agents\test_prompts.py -k "report_source_optimization"
```

Expected: FAIL，模块、Schema 或 Prompt 尚未定义。

- [ ] **Step 3: 定义严格 Schema 与提示词**

新增 `ReportSourceOptimizationPriority`（仅 `P0`、`P1`、`P2`）和如下 Pydantic 模型，所有模型使用 `ConfigDict(extra="forbid")`；所有自然语言字段设置最小长度 1 和合理最大长度（总体分析 2000，问题/建议/目标 1000，文章主题单项 300）：

```python
class ReportSourceOptimizationPriorityRow(BaseModel):
    source_key: str = Field(min_length=1, max_length=255)
    priority: ReportSourceOptimizationPriority
    core_problem: str = Field(min_length=1, max_length=1000)
    expected_platforms: list[str] = Field(default_factory=list, max_length=20)
    expected_metric: str = Field(min_length=1, max_length=1000)

class ReportSourceOptimizationStrategy(BaseModel):
    source_key: str = Field(min_length=1, max_length=255)
    source_problem: str = Field(min_length=1, max_length=1000)
    how_to_optimize: str = Field(min_length=1, max_length=1000)
    article_plan: list[str] = Field(min_length=1, max_length=10)
    expected_platforms: list[str] = Field(default_factory=list, max_length=20)
    expected_metric: str = Field(min_length=1, max_length=1000)

class ReportSourceOptimizationOutput(BaseModel):
    overall_analysis: str = Field(min_length=1, max_length=2000)
    priority_rows: list[ReportSourceOptimizationPriorityRow] = Field(default_factory=list, max_length=20)
    source_strategies: list[ReportSourceOptimizationStrategy] = Field(default_factory=list, max_length=20)
```

将该 Schema 注册到 `OUTPUT_SCHEMAS`。Prompt 只接收 `{fact_snapshot_json}`，明确规定：只能选 `source_candidates` 中的 `source_key`；平台只能来自对应候选 `platform_codes`；不能虚构作品、网站、渠道或实现指标；`expected_metric` 是建议目标；`partial`/`unavailable` 必须披露限制；只输出 JSON。

- [ ] **Step 4: 实现可复用的报告 LLM 服务**

在新模块实现如下行为：

```python
def canonical_json_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

def validate_report_source_optimization(
    *, result_json: dict[str, Any], fact_snapshot: dict[str, Any]
) -> dict[str, Any]: ...
```

验证函数先执行 `ReportSourceOptimizationOutput.model_validate`，再执行跨字段校验：每个数组内 `source_key` 不重复；优先级行和策略卡的 `source_key` 均属于候选集合；每个 `expected_platforms` 是该候选事实中的平台子集；输出中的候选排序按 `P0 → P1 → P2`；返回 `model_dump(mode="json")`。

`generate_report_source_optimization()` 使用 `LLMCallContext.new(source=LLMFailureSource.GEO_MONITORING_REPORT, operation="report_source_optimization", biz_type="geo_report", biz_id=str(report.id), project_id=report.project_id, tenant_id=report.tenant_id)`，请求 ID 使用 `report-{report.id}-source-optimization-{input_hash[:12]}`。它调用 `AgentLLMClient.generate_structured()`，将 `AgentLLMFailure`、`AgentLLMError`、解析失败和候选校验错误转换为 `ReportSourceOptimizationError`；错误信息只保留脱敏摘要。服务不能持有 `Session` 或执行数据库写入。

`build_report_source_optimization_section()` 只使用保存的 `fact_snapshot` 与 `result_json`：确定性列（信源、类型、当前引用）来自快照，LLM 只填总体分析、核心问题、策略和建议目标。没有结果且候选为空时返回 `not_configured/no_published_source_candidates`；有候选而结果为空属于调用方错误，抛出异常而非伪造 section。

- [ ] **Step 5: 运行服务与 Prompt 测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_source_optimization.py backend\tests\geo_monitoring\agents\test_prompts.py
```

Expected: PASS；测试输入、断言和 fake LLM 仅使用脱敏聚合事实。

### Task 3: 从作品引用事实构造稳定信源候选包

**Files:**

- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`

**Interfaces:**

- Consumes: `TrackedWork.normalized_domain`、`source_name`、`source_type`、发布窗口内作品，以及现有作品引用投影读取结果。
- Produces: `work_citation_tracking.source_stats[*]` 的稳定信源键和确定性引用事实，供 Task 2 的事实快照生成函数使用。

- [ ] **Step 1: 写失败测试固定候选事实口径**

为两个同域作品、一个不同域作品的种子断言按域名聚合，而非按可变显示名聚合：

```python
row = next(item for item in section["source_stats"] if item["source_key"] == "travel.example")
assert row == {
    **row,
    "source_key": "travel.example",
    "source_name": "旅行站",
    "source_type": "ota_travel",
    "source_type_name": "OTA/在线旅游/旅行预订平台",
    "work_count": 2,
    "cited_work_count": 1,
    "citation_count": 3,
}
```

另断言投影范围 `partial`/`unavailable` 时引用计数保持 `None`，不得转换为 0；事实快照不包含 `source_url`、`normalized_url`、作品完整 URL、原始 Prompt 或原始回答。

- [ ] **Step 2: 运行失败测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py -k "source_key or fact_snapshot"
```

Expected: FAIL，当前 `source_stats` 没有稳定键和类型字段，事实包构造器无法建立候选集合。

- [ ] **Step 3: 以域名为唯一键扩展既有聚合**

将 `build_work_citation_section()` 内 `source_groups` 的键从显示名改为 `work.normalized_domain`，并在每一行传递：

```python
{
    "source_key": work.normalized_domain,
    "source_name": work.source_name or work.normalized_domain,
    "source_type": resolved_type,
    "source_type_name": resolved_type_label,
    "work_count": ...,
    "cited_work_count": ...,
    "citation_count": ...,
    "citation_rate": None if work_count == 0 or citation_count is None else cited_work_count / work_count,
    "platform_codes": sorted(platform_codes_from_projected_analytics),
    "citing_prompt_count": ...,
    "data_scope": scope.status,
}
```

`source_key` 必须直接等于 `normalized_domain`；不得以标题、source_name、URL 或 LLM 猜测结果作为键。展示模板可继续使用 `source_name`，而 LLM 和结果关联一律使用 `source_key`。

在 `build_report_source_optimization_fact_snapshot()` 中从第 1 章选取目标品牌指标、环比/趋势/平台/竞品差异及其数据状态，从上述 `source_stats` 选取候选；只保留报告元数据、周期、时区、完整度、聚合数值、稳定键、显示名和类型。调用前用 JSON 序列化长度检查 Agent LLM 全局输入上限，超限时按候选引用数降序、域名升序截断，并在快照记录 `candidate_truncated=true` 和原始/保留数量，Prompt 要求披露此限制。

- [ ] **Step 4: 运行作品事实与输入脱敏测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py
```

Expected: PASS；候选数据可追溯且不泄露不必要原文/URL。

### Task 4: 在报告 Worker 中冻结、调用、复用和失败处理

**Files:**

- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_generation_oss.py`
- Modify: `backend/tests/geo_monitoring/test_llm_call_log.py`

**Interfaces:**

- Consumes: Tasks 1–3 的 `GeoReport` 审计列、`build_report_source_optimization_fact_snapshot()`、`generate_report_source_optimization()` 和 `build_report_source_optimization_section()`。
- Produces: `process_report_generation()` 中幂等的 “input snapshot → LLM result → PDF/OSS” 生命周期；API 和 Actor 签名不变。

- [ ] **Step 1: 写 Worker 失败测试和重试幂等测试**

使用报告专用 Fake LLM，不访问网络。测试必须覆盖：

```python
def test_v2_worker_persists_frozen_input_and_validated_llm_result(...):
    out = process_report_generation(...)
    assert out.status == "completed"
    assert out.report_llm_input_hash
    assert out.report_llm_schema_version == REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION
    assert out.report_llm_result_json["priority_rows"][0]["source_key"] == "travel.example"
    assert out.report_llm_model == "fake-report-model"

def test_v2_retry_after_pdf_failure_reuses_saved_llm_result(...):
    first = process_report_generation(...)  # PDF renderer raises
    second = process_report_generation(...) # PDF renderer succeeds
    assert first.status == "failed" and second.status == "completed"
    assert fake_llm.call_count == 1

def test_v2_llm_failure_marks_report_failed_and_never_uploads(...):
    out = process_report_generation(...)
    assert out.status == "failed"
    assert out.report_llm_input_snapshot is not None
    assert out.report_llm_result_json is None
    assert fake_oss.uploads == []
```

还要覆盖：未配置 Agent LLM、关闭报告 LLM 开关、未知候选输出、无已发布信源、已有 `oss_id` 时只 confirm 不调用 LLM、以及 API 创建仍立即返回 `pending`。

- [ ] **Step 2: 运行失败测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py -k "llm or source_optimization or retry"
```

Expected: FAIL，现有 Worker 尚未存快照、不会调用报告 LLM、也不能复用结果。

- [ ] **Step 3: 分离短事务与外部调用，接入现有生成管线**

将 `_render_competitive_periodic_content()` 拆成明确的内部阶段，但不改变其外部调用者或 `process_report_generation()` 的签名：

```python
def _ensure_competitive_report_llm_result(db: Session, report: GeoReport) -> None:
    # 1) 若 result 已存在，直接返回，不重发 LLM。
    # 2) 若 input 不存在，构建第 1/2 章 context 与事实包，写入 input/hash/schema 后 db.commit()。
    # 3) 若候选为空，保留 result=None 并返回（渲染 not_configured section）。
    # 4) 事务外 asyncio.run(generate_report_source_optimization(...))。
    # 5) 再以短事务保存 result/model/generated_at；只保存经 validate 的 JSON。
    ...
```

在调用第 4 步前确保当前 `Session` 没有待提交事务（保存快照后 `db.commit()`）；不能把 `asyncio.run()`、Chromium 或 OSS 放在 `with db.begin()` 内。首次渲染失败时，输入和成功结果已经保存；后续 `failed → generating` 重试必须读取保存的 `report_llm_input_snapshot`/`report_llm_result_json`。若首次 LLM 失败，重试只用该保存输入再次请求，不能重新查询可变事实。

渲染时用保存的事实包和结果构造第 3 章 section；第 1、2 章继续按 `data_scope_snapshot` 的范围/Prompt 选择构建。保持已有 OSS 断点语义：`oss_id` 已有时仅 `confirm`；未上传时完成 LLM、HTML/PDF、上传和确认。任一报告 LLM 错误让现有 `except Exception` 写 `status="failed"` 与脱敏 `error_message`，并依赖 `LLMCallLog` 保存调用失败详情。

- [ ] **Step 4: 运行 Worker、API 和失败日志回归**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\test_llm_call_log.py -k "llm or source_optimization or report or retry"
```

Expected: PASS；无成功 LLM 结果的有候选报告绝不上传 PDF，重试不会重复收费。

### Task 5: 重组竞争周期 context 与 HTML 模板

**Files:**

- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Delete: `backend/app/geo_monitoring/reports/competitive_periodic_sources.py`
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py`

**Interfaces:**

- Consumes: Task 2 的 `build_report_source_optimization_section()`，Task 3 的作品引用 section，以及已保存的报告 LLM 输入/输出。
- Produces: 章节顺序为「1 数据概览 → 2 文章引用追踪 → 3 指标分析（优化哪个信源）」的 context 和 HTML；context 构造本身不调用 LLM。

- [ ] **Step 1: 写章节顺序和数据来源的失败测试**

替换生成域投影测试，断言 context/HTML 行为：

```python
assert html.index("2 文章引用追踪（GEO 作品）") < html.index("3 指标分析（优化哪个信源）")
assert "生成域优化投影" not in html
assert context["source_optimization"]["overall_analysis"] == "基于第 1、2 章事实的总体判断"
assert context["source_optimization"]["priority_rows"][0]["source_key"] == "travel.example"
assert context["source_optimization"]["priority_rows"][0]["citation_count"] == 3
```

同时断言预览调用 `build_competitive_periodic_context()` 时不导入报告 LLM service、不调用 Fake LLM，且第 3 章显示“正式报告生成时形成信源优化分析”的无副作用提示。

- [ ] **Step 2: 运行失败测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py -k "source_optimization or chapter or projection"
```

Expected: FAIL，当前第 2 章仍读取 `GeoReportGenerationProjection`，章节顺序和文案均不符合新设计。

- [ ] **Step 3: 移除生成域投影读取并接入报告结果 section**

`build_competitive_periodic_context()` 保持确定性构造职责，新增可选 `options["source_optimization_section"]`：有值时直接使用该 section；无值时生成 `not_configured/report_llm_not_run` 占位，绝不读取生成域投影或发起 LLM 请求。删除 `_source_optimization_section()` 的生成域 import 和 `competitive_periodic_sources.py`，但不删除 `generation_report_projection.py`、`GeoReportGenerationProjection` 模型或其 migration。

模板重排并固定字段归属：

```text
第 2 章 文章引用追踪（原第 3 章）
  2.1 作品引用概览、2.2 发布来源统计、2.3 作品引用明细、2.4 有效引用样例、2.5 作品引用总结
第 3 章 指标分析（优化哪个信源）
  总体分析
  3.1 本期优化优先级：优先级、信源、类型、当前引用、核心问题、预期拉动平台、建议目标
  3.2 逐信源优化方案：信源问题、怎么优化、发什么文章、预期上升的平台、建议目标
```

信源、类型和当前引用只取事实快照；其他列取已验证 LLM 结果。所有“预期指标”旁标注“建议目标”，不得显示为当前 KPI。无候选时按全局约束提示；`partial`/`unavailable` 时同时展示事实范围限制和 LLM 的保守结论。页脚来源改为“监测数据大盘、作品引用追踪、报告 LLM 信源优化分析”，不再出现“生成域优化投影”。

- [ ] **Step 4: 运行 context、HTML 和 PDF 相关回归**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py
```

Expected: PASS；HTML 不引用外部资源，PDF 仍只使用 Chromium，预览无 LLM 副作用。

### Task 6: API 契约、变更记录与发布前验证

**Files:**

- Modify: `backend/tests/geo_monitoring/reports/test_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_template_registry.py`（仅在模板契约断言受章节重排影响时）
- Create: `docs/change-notes/competitive-periodic-v2-report-llm-source-optimization.md`
- Modify: `README.md`

**Interfaces:**

- Consumes: 已有 `/api/geo-monitoring/projects/{project_id}/reports/periodic` 创建接口、报告详情 payload、Task 4 的 Worker 行为。
- Produces: API 异步语义不变的回归证据、面向用户的监测 change-note 和可操作的生产检查说明。

- [ ] **Step 1: 写 API 非阻塞与结果审计测试**

断言正式创建接口不在 HTTP 请求中调用 LLM；它仅返回 `pending`/`queued`，随后由直接调用 Actor/Worker 的测试验证审计字段。报告详情可继续返回 `data_scope_snapshot`，但不将完整 `report_llm_input_snapshot` 或 `report_llm_result_json` 加入普通 API payload，避免向前端暴露内部提示词/建议审计正文。

```python
response = client.post(f"/api/geo-monitoring/projects/{project_id}/reports/periodic", json=payload)
assert response.status_code == 200
assert response.json()["data"]["status"] == "pending"
assert fake_llm.calls == []
```

- [ ] **Step 2: 运行失败测试**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py -k "async or llm or pending"
```

Expected: FAIL，新增的 LLM 审计字段保护与 Worker-only 调用断言尚未覆盖。

- [ ] **Step 3: 补齐文档和运行说明**

新增 change-note，逐项记录：数据只来自监测域、章节顺序、LLM 必备失败语义、无作品的完成语义、六个审计字段、无新增 API/队列、报告专用配置、LLM 失败日志来源和完整测试命令。README 增加 `worker-report` 调用 LLM 的事实，并说明生产启用前需确认 `AGENT_LLM_*`、报告专用开关、超时/重试、失败日志表及 Worker 网络可达。

不要修改监测侧总 API 文档或原型总文档；功能分支只新增 change-note。

- [ ] **Step 4: 运行最终专项验证**

Run:

```powershell
& backend\.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp\report-llm-source-optimization backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_api.py backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_llm_call_log.py backend\tests\test_config.py
& backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
& backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: PASS；迁移链单头且 SQL 可生成，报告 API 保持异步，LLM 只在 Worker 内调用，所有重试使用同一输入/结果。

## Self-Review

- **Spec coverage:** Task 1 提供报告级审计列、配置和失败来源；Task 2 提供受候选约束的结构化 LLM 契约；Task 3 将 `geo_tracked_work` 与作品引用事实变为稳定候选；Task 4 将输入冻结、事务外调用、失败和重试接入既有 report-worker；Task 5 完成章节重排并移除生成域投影依赖；Task 6 保持 API 异步、补充 change-note 和完整验证。
- **数据边界:** 计划没有读取 `geo_generate`，也没有删除生成域投影表；完整 URL、Prompt 正文、回答正文、密钥和 token 均不进入事实包、报告 API 或失败日志。
- **重试边界:** LLM 输入先持久化，成功结果先持久化，随后才渲染/上传；因此 PDF/OSS 重试不会重新调用 LLM，LLM 失败重试不重新读取事实。
- **类型一致性:** 所有任务统一使用 `report_source_optimization`、`REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION`、`source_key=normalized_domain` 和三项服务函数；展示 section 只由保存的事实包和保存的结果组成。
- **Placeholder scan:** 本计划没有未定义的后续实现项；每个任务都给出文件、接口、失败测试、命令和通过条件。
