# 统一 LLM 失败审计日志实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `geo_llm_call_log` 重建为全域 LLM 最终失败审计表，覆盖监测域和 GEO 生成域的每条大模型调用，并提供租户隔离的统一查询与 90 天物理清理。

**Architecture:** 在 `app/models` 放置通用 ORM，在 `app/core/llm_failure_log.py` 统一调用上下文、失败记录、脱敏截断、独立会话 sink 和保留清理。`AgentLLMClient` 与 `GenerateLlm` 接受同一记录契约；调用方先组装 `LLMCallContext`，所以配置、初始化与调用后失败均有来源和业务归属。

**Tech Stack:** Python 3.11 / FastAPI / Pydantic v2 / SQLAlchemy 2.0 / Alembic / APScheduler / pytest / OpenAI SDK

## Global Constraints

- 当前已发布迁移 head 为 `geo_monitoring_0037`；表 `geo_llm_call_log` 已确认无数据。新迁移必须为 `geo_monitoring_0038`，且 `down_revision = "geo_monitoring_0037"`。
- `0038` 升级前运维必须备份数据库并确认旧表为空；升级时删除旧表后按新结构重建。不得回填数据，也不保留旧字段的数据库兼容层。
- 新表不添加外键；`call_id` 是唯一幂等键，`request_id` 仅为关联标识，不得建立 `(run_id, request_id)` 唯一键。
- 只记录最终失败；成功与 repair 成功不记录。一条逻辑调用仅有一条失败行，重试数累加到 `attempts`；配置 / 初始化失败的 `attempts = 0`。
- `rendered_prompt`、`raw_response`、`error_message` 必须先脱敏再截断；不得持久化 API Key、Authorization、Cookie 或完整堆栈。
- `DbLLMFailureSink` 独立短会话写入，异常只记录 warning，绝不改变业务异常、规则降级、分析状态或知识库任务终态。
- 同步请求显式传递当前 `tenant_id`；Worker 从 Run / 项目实体获取并传递 `tenant_id`，不得依赖后台线程的请求上下文。
- 全部后端命令使用 `backend/.venv/Scripts/python.exe` 或 `backend/.venv/Scripts/alembic.exe`，文本使用 UTF-8。
- 未获得用户明确授权前不执行 `git commit`、推送、建分支或合并；本计划每项以验证结束。

---

## File Structure

- Create `backend/app/models/llm_call_log.py`：泛化的 `LLMCallLog` ORM。
- Create `backend/app/core/llm_failure_log.py`：上下文、记录、来源常量、sink、清理函数。
- Create `backend/alembic/versions/20260810_0038-geo_monitoring_0038_unified_llm_call_log.py`：从空旧表重建泛化结构。
- Create `backend/app/geo_monitoring/api/llm_call_logs.py`：统一列表、详情和 Run 兼容查询。
- Modify `backend/app/geo_monitoring/agents/llm.py`：Agent 客户端和未配置客户端的统一失败上报。
- Modify `backend/app/geo_monitoring/services/analysis.py`：移除局部日志模型 / sink，接入共享 sink。
- Modify `backend/app/geo_monitoring/agents/nodes.py`、`backend/app/geo_monitoring/services/domain_source_types.py`、`backend/app/geo_monitoring/services/brand_sentiment.py`、`backend/app/geo_monitoring/services/ai_generation.py`、`backend/app/geo_monitoring/services/evaluation_tags.py`：为五类监测调用构造上下文。
- Modify `backend/app/geo_generate/services/llm.py`、`backend/app/geo_generate/api/deps.py`、`backend/app/geo_generate/api/competitors.py`、`backend/app/geo_generate/api/knowledge.py`、`backend/app/geo_generate/api/materials.py`、`backend/app/geo_generate/services/competitors.py`、`backend/app/geo_generate/services/knowledge.py`：生成域延迟创建带上下文的客户端。
- Modify `backend/app/geo_monitoring/api/__init__.py`、`backend/alembic/env.py`、`backend/app/core/config.py`、`.env.example`、`backend/app/scheduler/jobs.py`、`backend/app/scheduler/main.py`：注册模型、路由、配置和清理 Job。
- Modify `backend/tests/geo_monitoring/test_llm_call_log.py`、`backend/tests/geo_monitoring/agents/test_llm.py`、`backend/tests/geo_monitoring/test_ai_generation_api.py`、`backend/tests/geo_monitoring/test_evaluation_tags_api.py`、`backend/tests/geo_generate/test_generate_llm.py`、`backend/tests/geo_generate/test_competitor_alias_generate.py`、`backend/tests/geo_generate/test_ai_summary_api.py`、`backend/tests/geo_generate/test_material_api.py`、`backend/tests/geo_generate/conftest.py`、`backend/tests/test_config.py`、`backend/tests/scheduler/test_schedule_jobs.py`：回归与新增测试。
- Create `docs/change-notes/llm-failure-log-generalization.md`，并更新 `.env.example`、受影响生命周期说明、`docs/geo-generate/FEATURE_CHANGES.md`、`docs/geo-generate/品牌知识库/2026-08-10-LLM失败日志统一审计/SPEC.md`、`PLAN.md`。

---

### Task 1: 泛化 ORM 与 0038 空表重建迁移

**Files:**
- Create: `backend/app/models/llm_call_log.py`
- Create: `backend/alembic/versions/20260810_0038-geo_monitoring_0038_unified_llm_call_log.py`
- Modify: `backend/alembic/env.py:10-14`
- Modify: `backend/app/geo_monitoring/services/analysis.py:139-213`（删除旧 `LLMCallLog` 与 `DbLLMFailureSink` 定义，后续从共享模块导入）
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py:27-157`

**Interfaces:**
- Produces `app.models.llm_call_log.LLMCallLog`，字段与规格第 4 节一致。
- Produces迁移 revision `geo_monitoring_0038`，upgrade 重建空表，downgrade 恢复 `0036` 的旧表定义。

- [ ] **Step 1: 写入新模型与迁移结构失败测试**

将测试中的旧构造替换为：

```python
from app.models.llm_call_log import LLMCallLog


def test_unified_llm_call_log_round_trip(session_factory):
    row = LLMCallLog(
        call_id="7b9b4f3d-396d-4da9-8f41-dbf1ff0cf6a9",
        request_id="analysis-qwen-assess-risk-1",
        source="geo_monitoring.analysis",
        operation="assess_risk",
        biz_type="monitor_run",
        biz_id="7",
        project_id=3,
        run_id=7,
        tenant_id=9,
        platform_code="qwen",
        provider="openai_compatible",
        model="agent-model",
        template_key="assess_risk",
        prompt_version="1.0",
        failure_stage="invoke",
        error_category="timeout",
        error_code="timeout",
        error_message="request timed out",
        attempts=2,
        repair_attempted=False,
    )
    with session_factory() as db:
        db.add(row)
        db.commit()
        loaded = db.get(LLMCallLog, row.id)
    assert loaded.call_id == row.call_id
    assert loaded.source == "geo_monitoring.analysis"
    assert loaded.attempts == 2
```

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py::test_unified_llm_call_log_round_trip -v`

Expected: FAIL，`ModuleNotFoundError: app.models.llm_call_log`。

- [ ] **Step 3: 实现模型和迁移**

在模型中使用下列核心定义，并让 `alembic/env.py` 导入 `app.models.llm_call_log`：

```python
class LLMCallLog(BaseModel):
    __tablename__ = "geo_llm_call_log"
    __table_args__ = (
        CheckConstraint("failure_stage IN ('setup', 'invoke', 'parse')", name="ck_geo_llm_call_log_stage"),
        CheckConstraint(
            "error_category IN ('config', 'initialization', 'timeout', "
            "'rate_limited', 'network', 'provider', 'parse', 'validation', 'unknown')",
            name="ck_geo_llm_call_log_category",
        ),
        UniqueConstraint("call_id", name="uq_geo_llm_call_log_call_id"),
        Index("ix_geo_llm_call_log_run", "run_id"),
        Index("ix_geo_llm_call_log_project", "project_id"),
        Index("ix_geo_llm_call_log_tenant_source_created", "tenant_id", "source", "created_at"),
        Index("ix_geo_llm_call_log_tenant_biz_created", "tenant_id", "biz_type", "biz_id", "created_at"),
    )
```

`0038.upgrade()` 先 `op.drop_table("geo_llm_call_log")`，随后创建带 `BaseModel` 公共列和上述业务列的新表；`downgrade()` 删除新索引 / 新表后创建与 `0036` 一致的旧表，确保降到 `0037` 的应用模型仍可启动。删除 `analysis.py` 的旧模型和 sink，避免双重模型声明。

- [ ] **Step 4: 验证模型和迁移**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py::test_unified_llm_call_log_round_trip -v
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 模型测试 PASS；head 为 `geo_monitoring_0038`；SQL 包含旧表删除和新表创建，且不含 `REFERENCES`。

### Task 2: 共享失败记录器、脱敏与过期物理清理

**Files:**
- Create: `backend/app/core/llm_failure_log.py`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py`

**Interfaces:**
- Produces `LLMCallContext`、`LLMCallFailureRecord`、`LLMFailureSource`、`DbLLMFailureSink`、`build_llm_failure_sink(settings: Settings | None = None)`、`purge_expired_llm_failure_logs(db, *, retention_days, now=None, batch_size=500)`。
- `LLMCallContext.new(...)` 生成 UUID `call_id`，并在未提供 request ID 时使用该 UUID 作为 `request_id`。

- [ ] **Step 1: 写失败记录器与清理的失败测试**

```python
def test_sink_keeps_one_row_per_call_id_and_allows_no_run(session_factory):
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS,
        operation="generate_competitor_aliases",
        biz_type="project",
        biz_id="41",
        project_id=41,
        tenant_id=8,
    )
    record = LLMCallFailureRecord.from_context(
        context, failure_stage="setup", error_category="config",
        error_code="missing_configuration", error_message="missing model",
        attempts=0,
    )
    sink = DbLLMFailureSink(session_factory)
    sink(record)
    sink(record)
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(LLMCallLog)) == 1
        assert db.scalar(select(LLMCallLog).where(LLMCallLog.call_id == context.call_id)).run_id is None
```

另写 `test_sink_redacts_before_truncation`、`test_sink_swallows_session_factory_failure`、`test_purge_expired_llm_failure_logs_hard_deletes_only_expired_rows` 与 `test_purge_disabled_when_retention_days_zero`。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -k "sink or purge" -v`

Expected: FAIL，缺少 `LLMCallContext`、`DbLLMFailureSink` 和清理函数。

- [ ] **Step 3: 实现共享契约与行为**

```python
@dataclass(frozen=True)
class LLMCallContext:
    call_id: str
    request_id: str
    source: LLMFailureSource
    operation: str
    biz_type: str | None = None
    biz_id: str | None = None
    project_id: int | None = None
    run_id: int | None = None
    tenant_id: int | None = None
    platform_code: str | None = None


def purge_expired_llm_failure_logs(
    db: Session, *, retention_days: int, now: datetime | None = None, batch_size: int = 500
) -> int:
    if retention_days == 0:
        return 0
    cutoff = (now or now_store()) - timedelta(days=retention_days)
    # 每批 select id → delete(id in ids) → commit；where 使用 coalesce(finished_at, created_at) < cutoff。
```

`DbLLMFailureSink` 对同一 `call_id` 查询后更新或插入；每个文本字段先调用现有 `sanitize_message`，再按 `LLM_FAILURE_LOG_MAX_CHARS` 截断。`build_llm_failure_sink` 在开关关闭时返回 `None`，否则返回独立会话 sink。

- [ ] **Step 4: 运行共享组件测试**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -k "sink or purge" -v`

Expected: PASS，重复相同 `call_id` 不增行、无 Run 可落库、脱敏边界无密钥残片、过期行物理删除。

### Task 3: Agent LLM 客户端接入全阶段失败上报

**Files:**
- Modify: `backend/app/geo_monitoring/agents/llm.py:75-185,312-454,651-658`
- Modify: `backend/app/geo_monitoring/services/analysis.py:239-292,640-658`
- Test: `backend/tests/geo_monitoring/agents/test_llm.py`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py:159-243`

**Interfaces:**
- `AgentLLMRequest` 新增必填 `failure_context: LLMCallContext`。
- `AgentLLMClient`、`UnconfiguredAgentLLMClient` 和 `create_agent_llm_client` 继续接受可选 `failure_sink`，类型改为 `Callable[[LLMCallFailureRecord], None] | None`。
- `resolve_agent_llm_client(settings)` 使用 `build_llm_failure_sink(settings)`；`UnconfiguredAgentLLMClient.generate_structured()` 也向 sink 写 `setup/config/attempts=0`。

- [ ] **Step 1: 写 Agent 客户端失败测试**

```python
def test_unconfigured_client_emits_config_failure_with_zero_attempts():
    captured = []
    client = UnconfiguredAgentLLMClient(
        missing_fields=("AGENT_LLM_MODEL",), failure_sink=captured.append
    )
    result = asyncio.run(client.generate_structured(_request(
        failure_context=LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
            operation="assess_risk", biz_type="monitor_run", biz_id="7", run_id=7,
        )
    )))
    assert result.error_code == "agent_llm_not_configured"
    assert captured[0].error_category == "config"
    assert captured[0].attempts == 0
```

补充传输耗尽、解析失败、repair 失败与成功调用不发射记录的断言，并将现有 sink 测试的 import 改为 `app.core.llm_failure_log` 与 `app.models.llm_call_log`。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\test_llm_call_log.py -k "failure or unconfigured" -v`

Expected: FAIL，`AgentLLMRequest` 不接受 `failure_context`，未配置客户端不调用 sink。

- [ ] **Step 3: 实现上报路径**

在 `AgentLLMClient._emit_failure` 中由 `request.failure_context` 建立 record，并填充 provider、model、template、版本、tokens、时间和实际 attempts。保留原传输异常和 `AgentLLMFailure` 返回语义。`UnconfiguredAgentLLMClient` 创建 `config` 类记录后仍返回原 `agent_llm_not_configured` failure。`analysis.resolve_agent_llm_client` 和 `run_analysis` 均通过 `build_llm_failure_sink` 创建生产客户端，不再引用已删除的局部 sink。

- [ ] **Step 4: 运行客户端回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\test_llm_call_log.py -v`

Expected: PASS；原超时 / 限流 / 解析 / repair 分类和失败后分析降级断言保持成立。

### Task 4: 为所有监测域调用构造来源和业务上下文

**Files:**
- Modify: `backend/app/geo_monitoring/agents/nodes.py:401-412,523-537`
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py:517-540`
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:460-490`
- Modify: `backend/app/geo_monitoring/services/ai_generation.py:103-211,274-316,368-409,572-620`
- Modify: `backend/app/geo_monitoring/services/evaluation_tags.py:240-264,330-434`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py`
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`
- Test: `backend/tests/geo_monitoring/test_evaluation_tags_api.py`

**Interfaces:**
- 所有 `AgentLLMRequest(...)` 调用都传入 `failure_context`。
- 分析、域名分类、情感提取使用 `GEO_MONITORING_ANALYSIS`、`biz_type="monitor_run"`、Run 的 `id/project_id/tenant_id`；节点请求附加当前平台。
- AI 生成使用 `GEO_MONITORING_AI_GENERATION`、`biz_type="ai_generation_request"`、`biz_id=call_id`；评价标签使用 `GEO_MONITORING_EVALUATION_TAGS`、当前 Run 上下文。

- [ ] **Step 1: 写来源映射失败测试**

```python
def test_ai_generation_failure_records_unscoped_request_source(session_factory):
    captured = []
    client = _failing_agent_client(failure_sink=captured.append)
    result = generate_brand_words(payload, llm_client=client)
    assert result["generation_method"] == "rule_fallback"
    assert captured[0].source is LLMFailureSource.GEO_MONITORING_AI_GENERATION
    assert captured[0].biz_type == "ai_generation_request"
    assert captured[0].biz_id == captured[0].call_id
```

再为评价标签、域名分类和情感提取写断言，验证分别有 Run、项目、租户、平台（有则填）的正确关联。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_ai_generation_api.py backend\tests\geo_monitoring\test_evaluation_tags_api.py backend\tests\geo_monitoring\test_llm_call_log.py -k "failure or source" -v`

Expected: FAIL，捕获的请求或失败记录没有统一来源上下文。

- [ ] **Step 3: 实现五类监测来源**

新增一个小型上下文构造 helper，调用 `LLMCallContext.new(...)`。不得在 Agent 客户端内部猜测业务归属：

```python
context = LLMCallContext.new(
    source=LLMFailureSource.GEO_MONITORING_EVALUATION_TAGS,
    operation="cluster_evaluation_tags",
    biz_type="monitor_run",
    biz_id=str(run.id),
    project_id=run.project_id,
    run_id=run.id,
    tenant_id=run.tenant_id,
)
```

在 `nodes.load_run_data` 将 `run.tenant_id` 写入 analysis state；`nodes.py` 的分类 / 洞察，`domain_source_types.py` 的批处理，`brand_sentiment.py` 的 job 都基于各自已加载的 Run 创建上下文。AI 生成无持久业务实体时使用该调用的 `call_id` 作为 `biz_id`；评价标签必须在 `_call_llm_cluster` 接收 Run 后构造上下文。保留现有规则回退与异常转换。

- [ ] **Step 4: 运行监测域回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_ai_generation_api.py backend\tests\geo_monitoring\test_evaluation_tags_api.py backend\tests\geo_monitoring\test_llm_call_log.py backend\tests\geo_monitoring\agents\test_analysis_llm_degradation.py -v`

Expected: PASS；各调用仍按原方式降级或返回 503，且失败记录来源正确。

### Task 5: GEO 生成客户端延迟创建并记录所有失败

**Files:**
- Modify: `backend/app/geo_generate/services/llm.py:15-82`
- Modify: `backend/app/geo_generate/api/deps.py:20-36`
- Modify: `backend/app/geo_generate/api/competitors.py:102-110`
- Modify: `backend/app/geo_generate/api/knowledge.py:56-76`
- Modify: `backend/app/geo_generate/api/materials.py:114-130`
- Modify: `backend/app/geo_generate/services/competitors.py:134-172`
- Modify: `backend/app/geo_generate/services/knowledge.py:478-567,659-778`
- Modify: `backend/tests/geo_generate/conftest.py:37-53`
- Test: `backend/tests/geo_generate/test_generate_llm.py`
- Test: `backend/tests/geo_generate/test_competitor_alias_generate.py`
- Test: `backend/tests/geo_generate/test_ai_summary_api.py`
- Test: `backend/tests/geo_generate/test_material_api.py`

**Interfaces:**
- `GenerateLlm.from_settings(settings=None, *, failure_context, failure_sink=None) -> GenerateLlm`。
- `GenerateLlm.generate_text(*, system_prompt, user_prompt, failure_context) -> str`。
- `get_generate_llm_factory()` 只返回 `Callable[[LLMCallContext], GenerateLlm]`，不得在 FastAPI dependency 内调用 `from_settings`。

- [ ] **Step 1: 写生成客户端失败测试**

```python
def test_from_settings_records_missing_configuration():
    captured = []
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS,
        operation="generate_competitor_aliases", biz_type="project", biz_id="5", project_id=5,
    )
    with pytest.raises(GenerateLlmNotConfiguredError):
        GenerateLlm.from_settings(
            make_settings(GEO_GENERATE_LLM_MODEL=""),
            failure_context=context,
            failure_sink=captured.append,
        )
    assert captured[0].failure_stage == "setup"
    assert captured[0].error_category == "config"
    assert captured[0].attempts == 0
```

再测试 OpenAI 构造异常为 `initialization`、completion 的 timeout / rate-limit / network / provider 异常分类正确、空内容为 `parse`，以及竞品别名、AI 归纳、素材删除重构各自传入的 `source` 和 `brand_kb_task` / `project` 业务 ID。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_generate_llm.py backend\tests\geo_generate\test_competitor_alias_generate.py -k "failure or configuration" -v`

Expected: FAIL，`from_settings` 和 `generate_text` 尚不接收失败上下文。

- [ ] **Step 3: 实现延迟工厂和三类生成来源**

`get_generate_llm_factory()` 返回下列工厂，便于测试替换：

```python
def get_generate_llm_factory() -> Callable[[LLMCallContext], GenerateLlm]:
    def _build(context: LLMCallContext) -> GenerateLlm:
        return GenerateLlm.from_settings(
            failure_context=context,
            failure_sink=build_llm_failure_sink(),
        )
    return _build
```

API 依赖注入该工厂，服务先完成项目租户校验或创建 `BrandKbTask`，再以 `context` 调用工厂和 `generate_text`。竞品别名用 `GEO_GENERATE_COMPETITOR_ALIAS/project/project_id`；AI 归纳用 `GEO_GENERATE_KNOWLEDGE_SUMMARY/brand_kb_task/task.id`；素材删除联动用 `GEO_GENERATE_MATERIAL_DELETE_REBUILD/brand_kb_task/task.id`。更新 fake fixture 为接受 `LLMCallContext` 的 factory，保证现有 API 测试不连接真实 LLM。

- [ ] **Step 4: 运行生成域回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_generate_llm.py backend\tests\geo_generate\test_competitor_alias_generate.py backend\tests\geo_generate\test_ai_summary_api.py backend\tests\geo_generate\test_material_api.py -v`

Expected: PASS；现有 503、任务 failed、素材状态不变和重试语义不变，所有失败携带正确来源。

### Task 6: 统一查询 API 与 Run 兼容入口

**Files:**
- Create: `backend/app/geo_monitoring/api/llm_call_logs.py`
- Modify: `backend/app/geo_monitoring/api/analysis.py:254-317`（移除旧路由和 payload helper）
- Modify: `backend/app/geo_monitoring/api/__init__.py:7-62`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py:246-312`

**Interfaces:**
- `GET /api/geo-monitoring/llm-call-logs`：支持 `source`、`operation`、`biz_type`、`biz_id`、`project_id`、`run_id`、`platform_code`、`failure_stage`、`error_category`、`request_id`、`start_at`、`end_at`、分页。
- `GET /api/geo-monitoring/llm-call-logs/{call_id}`：返回完整脱敏正文。
- `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`：保留 `agent_code` 参数并映射为 `operation`。

- [ ] **Step 1: 写 API 失败测试**

```python
def test_global_llm_call_logs_list_is_summary_only_and_filters(client, session_factory):
    _seed_unified_log(session_factory, source="geo_generate.competitor_alias", biz_id="41")
    response = client.get("/api/geo-monitoring/llm-call-logs", params={"source": "geo_generate.competitor_alias"})
    item = response.json()["data"]["items"][0]
    assert item["source"] == "geo_generate.competitor_alias"
    assert item["has_rendered_prompt"] is True
    assert "rendered_prompt" not in item

    detail = client.get(f"/api/geo-monitoring/llm-call-logs/{item['call_id']}")
    assert detail.json()["data"]["rendered_prompt"] == "prompt-1"
```

补充 `(source, error_category, start_at/end_at)` 组合筛选、分页排序、Run 旧 `agent_code` 筛选映射、detail 不存在返回 `40400`，以及启用鉴权后跨 tenant detail 返回 `40400`。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -k "global or detail or list" -v`

Expected: FAIL，路由不存在或全局列表仍返回旧的完整正文。

- [ ] **Step 3: 实现路由和 payload**

在新路由文件定义三条路由，使用 `list_tenant_filter()` 构造可选 `LLMCallLog.tenant_id == tenant_id` 条件并始终附加 `is_deleted=false`。列表的选择和输出必须排除 `rendered_prompt` / `raw_response`，只输出布尔存在标记；详情按 `call_id` 查询并返回正文。Run 路由先调用 `get_run(db, run_id)`，再按 `run_id` 查询，并将 `agent_code` 过滤为 `operation`，其兼容 payload 填入 `agent_code=row.operation`。在 API 聚合模块注册新 router，使标准与 `/v1` 兼容前缀均可访问。

- [ ] **Step 4: 运行 API 测试**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`

Expected: PASS；列表不泄露正文、详情受租户约束、Run 旧入口仍可用。

### Task 7: 配置与 APScheduler 保留清理 Job

**Files:**
- Modify: `backend/app/core/config.py:317-320,560-563`
- Modify: `.env.example:127-130`
- Modify: `backend/app/scheduler/jobs.py:26-31,159-200`
- Modify: `backend/app/scheduler/main.py:33-56`
- Test: `backend/tests/test_config.py:101-140,428-459`
- Test: `backend/tests/scheduler/test_schedule_jobs.py:130-152`

**Interfaces:**
- `Settings.LLM_FAILURE_LOG_RETENTION_DAYS: int = Field(default=90, ge=0)`。
- `LLM_FAILURE_LOG_PURGE_JOB_ID = "llm_failure_log_purge"`。
- `llm_failure_log_purge_callback(*, session_factory)` 与 `register_llm_failure_log_purge_job(scheduler, session_factory=None)`。

- [ ] **Step 1: 写配置和 Job 失败测试**

```python
def test_llm_failure_log_retention_days_defaults_and_allows_zero():
    assert make_settings().LLM_FAILURE_LOG_RETENTION_DAYS == 90
    assert make_settings(LLM_FAILURE_LOG_RETENTION_DAYS=0).LLM_FAILURE_LOG_RETENTION_DAYS == 0


def test_register_llm_failure_log_purge_job_daily():
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    register_llm_failure_log_purge_job(scheduler)
    assert scheduler.get_job(LLM_FAILURE_LOG_PURGE_JOB_ID) is not None
```

另写 callback 测试：保留期为 0 时不调用 purge；保留期为 90 时以当前会话工厂调用；purge 抛异常时 callback 不抛出。

- [ ] **Step 2: 运行并确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\scheduler\test_schedule_jobs.py -k "llm_failure_log" -v`

Expected: FAIL，缺少配置字段和 Job 注册函数。

- [ ] **Step 3: 实现配置和每日 Job**

在整数配置验证集合中加入 `LLM_FAILURE_LOG_RETENTION_DAYS`，并在 `make_settings` 的环境清理键集合中加入该名称。`.env.example` 将旧“分析阶段”说明改成“全域失败审计”，新增 `LLM_FAILURE_LOG_RETENTION_DAYS=90`。在 `jobs.py` 使用 `CronTrigger(hour=3, minute=15, timezone=settings.SCHEDULER_TIMEZONE)` 注册清理任务；callback 从 `get_settings()` 读取保留期，持有短会话调用 `purge_expired_llm_failure_logs`，捕获异常并 `logger.warning(..., exc_info=True)`。在 `create_scheduler` 调用注册函数。

- [ ] **Step 4: 运行配置和调度回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\scheduler\test_schedule_jobs.py backend\tests\scheduler\test_id_generator_startup.py -v`

Expected: PASS；现有 scheduler 启动顺序与事实完整性 Job 均不变。

### Task 8: 文档、集成验证和 CodeGraph 同步

**Files:**
- Create: `docs/change-notes/llm-failure-log-generalization.md`
- Modify: `docs/采集任务生命周期说明.md`（若已有 LLM 失败日志入口，改为统一日志说明）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Create: `docs/geo-generate/品牌知识库/2026-08-10-LLM失败日志统一审计/SPEC.md`
- Create: `docs/geo-generate/品牌知识库/2026-08-10-LLM失败日志统一审计/PLAN.md`
- Modify as needed: `.env.example`

**Interfaces:**
- 监测 change-note 说明 `0038` 空表重建、三条查询 API、来源、配置、迁移前置检查、验证命令与无前端改动。
- GEO 生成文档记录竞品别名、AI 归纳、素材删除重构的可观测性变化；不在功能分支修改监测总 API 文档。

- [ ] **Step 1: 写文档完整性检查命令**

Run:

```powershell
rg -n "LLM_FAILURE_LOG_RETENTION_DAYS|geo_monitoring_0038|llm-call-logs" docs .env.example
rg -n "sk-[A-Za-z0-9]|Bearer [A-Za-z0-9]" docs\change-notes\llm-failure-log-generalization.md docs\geo-generate\FEATURE_CHANGES.md
```

Expected before documentation: 第一条缺少 0038 和新配置说明；第二条不应发现真实凭证。

- [ ] **Step 2: 编写与实现一致的文档**

change-note 明确旧表无数据、升级删除 / 重建、无需回填、需要备份与空表预检；记录 Run 兼容 API 的 `agent_code → operation` 映射与全局列表 / 详情的正文边界。GEO 生成 SPEC 和 PLAN 必须含已确认的来源映射、租户上下文、配置失败记录和测试方式；`FEATURE_CHANGES.md` 写明行为变化和验证。总 API 文档仅在 `test` 或指定文档集成分支再汇总。

- [ ] **Step 3: 运行完整验证**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
codegraph status
codegraph sync
codegraph status
```

Expected: 全部测试 PASS；head 为 `geo_monitoring_0038`；SQL 无外键；`git diff --check` 无输出；CodeGraph 最终状态无未同步源码变化。若源码验证通过而索引同步失败，单独报告索引问题，不否定测试结果。
