# competitive_periodic_v2 分项建议与业务文案清理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 调整 `competitive_periodic_v2` 报告的数据范围文案、第 3 章 LLM 生成方式、内容质量校验和页脚，使业务报告不再暴露 `partial/completed` 等技术状态，每个优化问题由一次独立 LLM 调用生成五项内容，并统一使用「建议」标签。

**Architecture:** 保留现有“报告 Worker 冻结事实 → 事务外调用 Agent LLM → 短事务保存结果 → 渲染 PDF”主链路，不新增队列、表或 API。报告先执行一次轻量规划调用，得到总体分析、问题对应信源和优先级；随后按问题逐项调用 LLM，每次只生成「问题、怎么优化、发什么文章、预期上升平台、建议」，校验通过一项即写入 JSON 检查点，失败重试时只补未完成项。Jinja2 只消费统一的 `issues` 列表，3.1 与 3.2 不再分别持有两份可能重复或矛盾的文案。

**Tech Stack:** Python 3.x / Pydantic v2 / SQLAlchemy 2.0 / Jinja2 / Agent LLM structured output / pytest / SQLite 测试库

**Spec:** 本文“需求基线与设计决策”是对 `docs/superpowers/specs/2026-08-24-competitive-periodic-v2-report-llm-analysis-design.md` 的增量修订；冲突处以本文和用户 2026-08-31 的需求为准。

## Global Constraints

- 只影响 `competitive_periodic_v2`；一期 `structured`、单 Run 报告、前端和公开 API 契约不变。
- 作品引用仍按报告时间窗口与报告选中 Run 并集查询；底层审计对象可保留 `query_scope` / section status，但不得进入业务报告可见文案，也不得作为第 3 章 LLM 输入。
- 第 1、2 章确定性指标不得由 LLM 生成、覆盖或改写；LLM 只能生成总体分析和五项建议内容。
- 每个优化问题必须对应 `source_candidates` 中一个稳定 `source_key`；每个问题一次独立业务调用，不把多个问题合并进同一个 detail Prompt。
- 规划调用只选择问题、优先级并生成总体分析，不得生成五项 detail 内容；detail 调用不得改写规划得到的 `source_key` 和优先级。
- 沿用现有最多 20 条问题的 Schema 上限，不新增配置项或数据库迁移；实际调用数为 `1 + N`（一次规划 + N 个问题）。
- LLM 调用、Chromium 和 OSS 均不得位于数据库长事务内；已校验问题必须检查点保存，报告重试不得重复调用已完成问题。
- 新报告使用 Schema `2.0`；已保存的 Schema `1.0` 结果通过只读适配器继续解析，不批量改写历史报告数据；若旧正文命中本次禁用词，最终渲染防线仍须拒绝交付。
- 可见报告禁用词至少包括独立单词 `partial`、`completed`、`query_scope`，以及「查询范围为」「引用查询范围部分可用」「建议目标」「模板：competitive_periodic_v2」。
- 「重复字符串」按 NFKC、大小写、空白和标点归一后判断；平台名、信源名等事实实体允许在不同字段中出现，完整建议句和长度不少于 8 个字符的完整分句不得重复。
- 自动化测试只使用 Fake LLM，不访问真实模型或产生费用；所有后端命令使用 `backend/.venv/Scripts/python.exe`。
- 本计划不授权提交、推送、建分支或创建 PR；执行者只修改完成任务所需文件。

## 需求基线与设计决策

### D1. 报告不再传播技术范围状态

当前模板虽已删除数据窗口和页脚中的 `query_scope` 展示，但仍存在三条泄漏路径：

1. `build_work_citation_section()` 在实时路径可能返回 `partial` 原因，模板第 2 章会直接渲染；
2. LLM 事实包包含 `chapter2_work_citations.query_scope`、候选 `data_scope` 和报告完整度状态；
3. Prompt 明确要求模型解释 `partial / unavailable`，因此模型可能主动生成「查询范围为 partial」。

改造后，报告作品引用使用当前/上一周期已选 Run ID 的稳定去重并集，并以报告时间窗过滤 `business_at`；业务内容只表达“有数据、无数据、不可比”等结论，不表达技术状态码。底层通用作品引用服务和审计字段不删除，避免破坏接口与运维诊断。

### D2. 第 3 章采用“规划一次 + 每问题一次”

推荐两阶段方案：

1. `report_source_optimization_plan`：读取脱敏事实包，输出 `overall_analysis` 和 `issue_plan[{source_key, priority}]`；
2. `report_source_optimization_issue`：每次只接收全局最小事实、一个候选信源、该问题优先级和已使用文案摘要，输出五项业务内容。

不采用“对所有候选直接逐个生成”的方案，因为它会把没有明确短板的信源也强行写进报告；不采用“仍由一个 Prompt 输出全部问题、再拆开保存”的方案，因为它不满足独立调用要求，也无法隔离单项失败。

### D3. 3.1 与 3.2 共享单一问题对象

新持久化结果统一为：

```json
{
  "schema_version": "2.0",
  "status": "complete",
  "overall_analysis": "本期总体分析",
  "issue_plan": [
    {"source_key": "travel.example", "priority": "P0"}
  ],
  "issues": [
    {
      "source_key": "travel.example",
      "priority": "P0",
      "problem": "问题",
      "how_to_optimize": "怎么优化",
      "article_plan": ["发什么文章"],
      "expected_platforms": ["qwen"],
      "recommendation": "建议"
    }
  ]
}
```

3.1 从 `issues` 读取优先级、问题、预期上升平台和建议；3.2 从同一对象读取五项内容。这样不会再出现 `core_problem` 与 `source_problem`、`expected_metric` 两套重复文案。

### D4. 内容质量采用 fail-closed 校验

每个 detail 输出在保存前依次执行：

1. Pydantic 字段、长度和额外字段校验；
2. `source_key`、优先级、平台集合和事实引用边界校验；
3. 空话、占位词、禁用技术状态词和未落地绝对承诺校验；
4. 当前问题内部及已完成问题之间的归一化重复句/分句校验；
5. 五项职责校验：问题必须描述事实短板，优化必须包含明确动作，文章方向为 1～3 条互异内容，平台必须是本报告监测平台，建议必须使用建议语气且不得冒充已达成结果。

任一校验失败时不保存该问题、不渲染 PDF，抛出脱敏的 `ReportSourceOptimizationValidationError`，由既有报告生命周期标记为 `failed`。同一 Worker 尝试内不额外发起“修复 Prompt”；报告级重试时复用规划和已完成问题，只重试缺失问题。

### D5. 展示文案

- 3.1 表头：`核心问题` → `问题`，`预期拉动平台` → `预期上升平台`，`建议目标` → `建议`；
- 3.2 行名：`信源问题` → `问题`，`预期上升的平台` → `预期上升平台`，`建议目标` → `建议`；
- 删除单元格内重复的「建议目标」Tag，只显示建议正文；
- 第 3 章说明改为“信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于第 1、2 章事实生成；建议仅供后续优化执行参考。”；
- 页脚保留来源列表，删除 `· 模板：competitive_periodic_v2`。

## File Structure

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 为作品引用章节传入当前/上期选中 Run 的去重并集。 |
| `backend/app/geo_monitoring/reports/report_source_optimization.py` | 构造无技术状态的事实包、规划/分项调用、质量校验、v1 只读适配和展示 section。 |
| `backend/app/geo_monitoring/agents/schemas.py` | 定义规划输出、单问题输出和 v2 检查点 Schema。 |
| `backend/app/geo_monitoring/agents/prompts.py` | 注册规划 Prompt 与单问题 Prompt，删除旧的范围状态提示。 |
| `backend/app/geo_monitoring/reports/storage.py` | 编排规划、逐项生成、检查点提交、失败恢复和客户端关闭。 |
| `backend/app/geo_monitoring/reports/competitive_periodic_renderer.py` | 复用 `report_source_optimization.REPORT_FORBIDDEN_VISIBLE_TERMS`，在渲染后执行业务可见禁用词防线。 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 修改第 3 章标签、说明和页脚。 |
| `backend/tests/geo_monitoring/**` | 覆盖范围口径、Prompt、Schema、逐项调用、质量校验、重试复用、HTML/PDF 文案。 |
| `docs/change-notes/competitive-periodic-v2-itemized-advice-quality.md` | 记录监测侧行为、调用量、失败语义、验证和部署影响。 |

---

### Task 1: 固定报告作品引用 Run 并集并阻断范围状态输入

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Modify: `backend/app/geo_monitoring/reports/report_source_optimization.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`

**Interfaces:**
- Produces: `_report_citation_run_ids(snapshot: CompetitiveScopeSnapshot) -> tuple[int, ...]`
- Produces: `build_report_source_optimization_fact_snapshot(...)` Schema `2.0`，不含 `query_scope`、候选 `data_scope` 或报告完整度状态。

- [ ] **Step 1: 写失败测试，证明实时报告没有把 Run 并集传入作品引用章节**

在 `test_competitive_periodic_context.py` 中 monkeypatch 两个作品引用构建器并记录 `run_ids`：

```python
def test_report_work_citations_use_selected_run_union(session_factory, monkeypatch):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured: list[tuple[int, ...]] = []

    def fake_section(*args, run_ids=None, **kwargs):
        captured.append(tuple(run_ids or ()))
        return {
            "status": {"status": "complete", "reason_code": "complete", "reason": ""},
            "overview": None, "source_stats": [], "works": [], "samples": [],
            "query_scope": None,
        }

    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.build_work_citation_section",
        fake_section,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.build_work_citation_summary_section",
        lambda *args, run_ids=None, **kwargs: {
            "status": {"status": "complete", "reason_code": "complete", "reason": ""},
            "summary": [], "suggestions": [], "trend": None, "basis": "计算数据",
        },
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    expected = tuple(dict.fromkeys([
        *context["data_scope"]["current"]["run_ids"],
        *context["data_scope"]["previous"]["run_ids"],
    ]))
    assert captured == [expected]
```

- [ ] **Step 2: 写失败测试，证明 LLM 事实包仍含技术状态**

```python
def test_fact_snapshot_omits_report_scope_statuses():
    snapshot = build_report_source_optimization_fact_snapshot(
        report=SimpleNamespace(id=1), context=_sample_context()
    )
    serialized = json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["schema_version"] == "2.0"
    for forbidden in ("query_scope", "data_scope", "partial", "completed"):
        assert forbidden not in serialized
```

- [ ] **Step 3: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py -k "selected_run_union or omits_report_scope_statuses" -v`

Expected: FAIL（实时路径 `run_ids` 为空；事实包仍有 `query_scope` / `data_scope` / 完整度状态）。

- [ ] **Step 4: 实现报告专用 Run 并集与事实包瘦身**

将 `_frozen_run_ids` 替换为同时适用于实时和冻结路径的 helper：

```python
def _report_citation_run_ids(snapshot: CompetitiveScopeSnapshot) -> tuple[int, ...]:
    run_ids: list[int] = []
    for scope in (snapshot.current_scope, snapshot.previous_scope):
        if scope is None:
            continue
        for run_id in scope.eligible.run_ids:
            if run_id not in run_ids:
                run_ids.append(run_id)
    return tuple(run_ids)
```

两处作品引用 section 调用均传入该并集。事实包升级为 `2.0`，删除以下键：

```python
# 删除
chapter1_metrics["data_completeness"]
chapter2_work_citations["query_scope"]
candidate["data_scope"]
snapshot["report"]["data_completeness"]
```

底层 context / API 的同名字段保持不变。

- [ ] **Step 5: 运行专项测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py -v`

Expected: PASS。

### Task 2: 拆分规划与单问题 Schema / Prompt

**Files:**
- Modify: `backend/app/geo_monitoring/agents/schemas.py`
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Test: `backend/tests/geo_monitoring/agents/test_prompts.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`

**Interfaces:**
- Produces: `ReportSourceOptimizationPlanOutput`
- Produces: `ReportSourceOptimizationIssueOutput`
- Produces: `ReportSourceOptimizationCheckpoint`
- Produces Prompt keys: `report_source_optimization_plan`、`report_source_optimization_issue`

- [ ] **Step 1: 写 Schema 与 Prompt 失败测试**

```python
def test_report_source_optimization_prompts_are_itemized_and_business_facing():
    plan_prompt = PROMPT_TEMPLATES["report_source_optimization_plan"].user
    issue_prompt = PROMPT_TEMPLATES["report_source_optimization_issue"].user
    for label in ("问题", "怎么优化", "发什么文章", "预期上升平台", "建议"):
        assert label in issue_prompt
    for forbidden in ("建议目标", "partial", "completed", "query_scope"):
        assert forbidden not in plan_prompt
        assert forbidden not in issue_prompt
    assert "issue_plan" in plan_prompt
    assert "source_candidate_json" in issue_prompt
```

```python
def test_issue_schema_rejects_blank_or_extra_content():
    with pytest.raises(ValidationError):
        ReportSourceOptimizationIssueOutput.model_validate({
            "problem": "travel.example 当前引用覆盖不足",
            "how_to_optimize": "建议在 travel.example 补齐专题内容",
            "article_plan": ["发布目的地选择方法与实用问答文章"],
            "expected_platforms": ["qwen"],
            "recommendation": "建议优先补齐高频问题对应内容",
            "unexpected": "禁止",
        })
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_prompts.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py -k "itemized or issue_schema" -v`

Expected: FAIL（新 Prompt key 与 Schema 尚不存在）。

- [ ] **Step 3: 新增 v2 Schema**

```python
class ReportSourceOptimizationPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_key: str = Field(min_length=1, max_length=255)
    priority: ReportSourceOptimizationPriority


class ReportSourceOptimizationPlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overall_analysis: str = Field(min_length=1, max_length=2000)
    issue_plan: list[ReportSourceOptimizationPlanItem] = Field(
        min_length=1, max_length=20
    )


class ReportSourceOptimizationIssueOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    problem: str = Field(min_length=8, max_length=1000)
    how_to_optimize: str = Field(min_length=8, max_length=1000)
    article_plan: list[str] = Field(min_length=1, max_length=3)
    expected_platforms: list[str] = Field(min_length=1, max_length=20)
    recommendation: str = Field(min_length=8, max_length=1000)
```

`ReportSourceOptimizationCheckpoint` 增加 `schema_version: Literal["2.0"]`、`status: Literal["in_progress", "complete"]`、`issue_plan` 和带 `source_key/priority` 的 `issues`；`OUTPUT_SCHEMAS` 注册两个新模板 key。旧 Pydantic 类型只供 v1 持久化结果适配，不再保留旧 Prompt key，也不再发起旧整章请求。

- [ ] **Step 4: 新增两个 Prompt**

规划 Prompt 只输出总体分析和问题清单；单问题 Prompt 明确五项字段职责、建议语气、事实边界、显式信源主体、禁用词、不得重复已使用文案。Prompt version 使用 `2.0.0`，变量固定为：

```python
# plan
{"fact_snapshot_json": "..."}

# issue
{
    "global_facts_json": "...",
    "source_candidate_json": "...",
    "issue_plan_json": "...",
    "used_texts_json": "...",
}
```

- [ ] **Step 5: 运行 Prompt / Schema 测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_prompts.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py -k "prompt or schema" -v`

Expected: PASS。

### Task 3: 实现逐问题生成与确定性质量校验

**Files:**
- Modify: `backend/app/geo_monitoring/reports/report_source_optimization.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`

**Interfaces:**
- Produces: `generate_report_source_optimization_plan(...) -> tuple[dict, AgentLLMResult]`
- Produces: `generate_report_source_optimization_issue(...) -> tuple[dict, AgentLLMResult]`
- Produces: `validate_report_source_optimization_plan(...) -> dict`
- Produces: `validate_report_source_optimization_issue(..., accepted_issues: list[dict]) -> dict`
- Produces: `validate_report_source_optimization_checkpoint(...) -> dict`

- [ ] **Step 1: 写逐项调用与边界失败测试**

测试至少覆盖：规划重复 `source_key`、候选外信源、非法优先级；单问题候选外平台、空平台、额外字段、禁用词、含糊占位词；单问题内重复、跨问题重复；合法输出被 trim 后保存。

```python
def test_generate_issue_sends_exactly_one_candidate_per_request():
    client = _FakeLLMClient(
        result=_result_model(
            parsed=ReportSourceOptimizationIssueOutput.model_validate(
                _valid_issue_output()
            )
        )
    )
    validated, _ = asyncio.run(
        generate_report_source_optimization_issue(
            report=SimpleNamespace(id=9, project_id=1, tenant_id=1),
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
            llm_client=client,
        )
    )
    assert validated["problem"]
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.template_key == "report_source_optimization_issue"
    candidate = json.loads(request.variables["source_candidate_json"])
    assert candidate["source_key"] == "travel.example"
    assert "source_candidates" not in request.variables["source_candidate_json"]
```

```python
@pytest.mark.parametrize("field", ["problem", "how_to_optimize", "recommendation"])
def test_issue_validation_rejects_duplicate_normalized_text(field):
    issue = _valid_issue_output()
    issue[field] = "  travel.example 优化内容覆盖！  "
    issue["article_plan"] = ["travel.example 优化内容覆盖"]
    with pytest.raises(ReportSourceOptimizationValidationError, match="重复"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_report_source_optimization.py -k "generate_issue or validation_rejects or plan" -v`

Expected: FAIL（逐问题入口和内容校验尚不存在）。

- [ ] **Step 3: 实现归一化、重复与歧义校验**

```python
REPORT_FORBIDDEN_VISIBLE_TERMS = (
    "partial", "completed", "query_scope", "查询范围为",
    "引用查询范围部分可用", "建议目标", "模板：competitive_periodic_v2",
)
_EMPTY_ADVICE_TERMS = frozenset({"无", "未知", "待定", "暂无", "n/a", "—"})


def _normalize_advice_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)


def _advice_clauses(value: str) -> set[str]:
    return {
        normalized
        for part in re.split(r"[。；！？!?]", value)
        if len(normalized := _normalize_advice_text(part)) >= 8
    }
```

校验只在日志中返回字段名和错误类别，不记录 LLM 原文。`problem` 和 `how_to_optimize` 必须包含候选 `source_name` 或 `source_key`；`expected_platforms` 必须是 `chapter1_metrics.platform_snapshots` 中平台 code 的非空子集；`recommendation` 必须包含「建议、优先、可、目标、争取」之一且不得使用「必然、保证、一定达到」。

- [ ] **Step 4: 实现规划与单问题请求**

规划 request ID 使用输入 hash；单问题 request ID 使用输入 hash + `source_key` 的 SHA256 短摘要，日志不暴露原始域名。两个函数复用当前 Agent LLM 错误转换、失败审计和配置开关，不在本模块读取或提交数据库。

- [ ] **Step 5: 运行服务测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_report_source_optimization.py -v`

Expected: PASS。

### Task 4: 检查点持久化与失败恢复

**Files:**
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Test: `backend/tests/geo_monitoring/reports/test_storage.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py`

**Interfaces:**
- Consumes: Task 3 的规划/单问题生成和检查点校验函数。
- Produces: `_ensure_competitive_report_llm_result(...)` 可恢复 Schema v2 检查点；返回时结果必为 `complete` 或无候选合法空结果。

- [ ] **Step 1: 写调用次数与恢复失败测试**

构造两个规划问题，断言总调用数为 3，且每个 detail request 只包含一个 source：

```python
def test_worker_calls_planner_once_and_each_issue_once(...):
    process_report_generation(report_id)
    keys = [request.template_key for request in fake_llm.requests]
    assert keys == [
        "report_source_optimization_plan",
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
```

再构造检查点已含第一个问题的报告，断言重试只调用第二个问题且不重跑 planner；构造第二项校验失败，断言第一项仍保存在 `report_llm_result_json.issues`、报告为 `failed`、未上传 PDF。

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_storage.py backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py -k "planner_once or each_issue_once or checkpoint or llm" -v`

Expected: FAIL（当前只有一次整章请求，且结果仅在整次成功后写入）。

- [ ] **Step 3: 改造 `_ensure_competitive_report_llm_result`**

执行顺序固定为：

```python
# 1. 冻结/复用 fact snapshot 并 commit
# 2. 无候选直接返回
# 3. result 为完整 v1 或 status=complete 的 v2：直接返回
# 4. 无 issue_plan：事务外调用 planner，校验后保存 in_progress checkpoint 并 commit
# 5. 按 issue_plan 顺序跳过已保存 source_key；每个缺失项：
#    事务外调用一次 issue -> 校验 -> append -> commit
# 6. 全部项齐全：整体验证，status=complete，写 model/generated_at 并 commit
```

LLM 客户端只创建一次，并继续在同一事件循环的 `finally` 中 `await aclose()`。如果检查点已经完整，不解析客户端。Planner 或任一 detail 失败时沿用既有异常路径，错误摘要不得包含问题正文、域名或 Prompt。

- [ ] **Step 4: 保持重渲染与强制再生兼容**

PDF/OSS 重试看到完整 v2 结果时不调用 LLM；强制再生继续深拷贝来源报告事实包和结果。Schema v1 结果由 Task 5 的适配器读取，不改写历史 JSON。

- [ ] **Step 5: 运行 Worker/API 专项测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_storage.py backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py -v`

Expected: PASS；Fake LLM 的调用数与恢复断言全部满足。

### Task 5: 单一 issue section、业务标签、页脚和最终文案防线

**Files:**
- Modify: `backend/app/geo_monitoring/reports/report_source_optimization.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_renderer.py`
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- Test: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py`

**Interfaces:**
- Produces: `build_report_source_optimization_section(..., schema_version: str | None) -> dict`
- Produces: `CompetitivePeriodicRenderError(RuntimeError)`
- Produces: `validate_competitive_report_business_copy(html: str) -> None`
- Template consumes: `source_optimization.issues`

- [ ] **Step 1: 写 section、HTML 和 PDF 失败测试**

```python
def test_html_uses_business_advice_labels_and_hides_template_metadata(...):
    html = render_competitive_html(_context_with_v2_source_optimization())
    for expected in ("问题", "怎么优化", "发什么文章", "预期上升平台", "建议"):
        assert expected in html
    for forbidden in (
        "核心问题", "信源问题", "预期拉动平台", "预期上升的平台",
        "建议目标", "模板：competitive_periodic_v2", "partial", "completed",
        "query_scope", "查询范围为",
    ):
        assert forbidden not in html
```

PDF 测试用既有 Poppler/文本提取方式断言相同业务文案，确保不是只改 HTML fixture。

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_report_source_optimization.py backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py -k "business_advice or source_optimization or footer" -v`

Expected: FAIL（模板仍使用旧字段和「建议目标」，页脚仍显示模板代码）。

- [ ] **Step 3: 改造 section 并提供 v1 只读适配**

v2 直接把一个 `issues` 对象映射为 3.1/3.2 共用展示数据。v1 适配规则固定为：按 `source_key` 连接 `priority_rows` 与 `source_strategies`，`problem` 优先取 `source_problem`、缺失时取 `core_problem`，`recommendation` 优先取策略 `expected_metric`、缺失时取优先级行 `expected_metric`；只用于历史结果读取，不写回数据库。

- [ ] **Step 4: 修改模板**

3.1 与 3.2 均遍历 `source_optimization.issues`。建议单元格直接渲染 `issue.recommendation`，不再输出 `tag-metric` 文案。页脚改为：

```jinja2
来源：监测数据大盘、作品引用追踪、报告 LLM 信源优化分析
```

- [ ] **Step 5: 增加渲染后禁用词防线**

```python
class CompetitivePeriodicRenderError(RuntimeError):
    """二期报告包含禁止展示的技术状态或模板元数据。"""


def validate_competitive_report_business_copy(html: str) -> None:
    for term in REPORT_FORBIDDEN_VISIBLE_TERMS:
        if re.search(term, html, flags=re.IGNORECASE):
            raise CompetitivePeriodicRenderError("报告包含不允许展示的技术状态或模板元数据")
```

`competitive_periodic_renderer.py` 从 `report_source_optimization.py` 导入同一个 `REPORT_FORBIDDEN_VISIBLE_TERMS`，避免 Prompt 输出校验和最终渲染防线维护两套词表。`render_competitive_html()` 返回前执行该校验，使预览和正式 PDF 使用同一防线。异常不记录命中的原始上下文。历史 v1 结果若含禁用词也不得静默交付；既有历史 PDF 文件本身不回写。

- [ ] **Step 6: 运行渲染专项测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_report_source_optimization.py backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py -v`

Expected: PASS。

### Task 6: 监测侧变更记录与最终验证

**Files:**
- Create: `docs/change-notes/competitive-periodic-v2-itemized-advice-quality.md`
- Modify: `.env.example`（仅当实际新增配置；按本方案不新增配置，因此预期不修改）

**Interfaces:**
- Produces: 业务行为、调用量、失败恢复、部署影响和验证记录。

- [ ] **Step 1: 新增 change-note**

文档必须明确：

- 无 API、数据库、前端和迁移变化；
- 第 3 章从一次整章调用变为一次规划 + 每问题一次 detail 调用；
- 已校验问题使用 JSON 检查点恢复，报告失败仍不交付缺项 PDF；
- 技术范围状态不进入 LLM 事实包或业务报告；
- 「建议目标」统一改为「建议」，页脚不再展示模板代码；
- Worker 调用次数、时延和成本会随问题数线性增加，应监控每份报告的问题数、detail 失败率和总耗时；
- 历史 PDF 不回写，Schema v1 仅只读兼容。

- [ ] **Step 2: 运行全部相关专项测试**

Run: `backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/agents/test_prompts.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py backend/tests/geo_monitoring/reports/test_storage.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py --basetemp .pytest-tmp`

Expected: PASS。

- [ ] **Step 3: 运行报告域回归**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports --basetemp .pytest-tmp`

Expected: PASS。

- [ ] **Step 4: 生成一份 Fake LLM HTML/PDF 做可见文案验收**

验收结果必须同时满足：

- 一个规划问题对应且只对应一个 detail request；
- 3.1 和 3.2 的同一问题内容一致、没有重复句；
- 五项字段均非空、平台显示名称明确、建议不冒充已完成指标；
- HTML/PDF 均不含 `partial`、`completed`、`query_scope`、「查询范围为」「建议目标」和 `模板：competitive_periodic_v2`；
- 页脚来源列表完整。

- [ ] **Step 5: 文档与工作树检查**

Run: `git diff --check`

Run: `rg -n "partial|completed|query_scope|查询范围为|建议目标|模板：competitive_periodic_v2" backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/app/geo_monitoring/agents/prompts.py`

Expected: `git diff --check` 无输出；第二条命令无业务模板/Prompt 命中。代码中的兼容常量、测试负向断言和内部生命周期状态允许存在，但必须逐项确认不会渲染到报告。

- [ ] **Step 6: 同步 CodeGraph**

若仓库根目录存在 `.codegraph/`，依次执行：

Run: `codegraph status`

Run: `codegraph sync`

Run: `codegraph status`

Expected: 索引同步成功；若索引失败，单独报告，不推翻已经通过的 pytest 和渲染验收。本工作树当前未发现 `.codegraph/`，执行时若仍不存在则跳过。

## Acceptance Checklist

- [ ] 报告任何可见位置均不出现作品引用的 `partial/completed/query_scope` 技术状态描述。
- [ ] LLM 事实包不再包含作品引用范围状态或候选 `data_scope`。
- [ ] 每个优化问题有且只有一个独立 detail request；单个 request 不含其他候选信源。
- [ ] 每项五个内容均通过结构、事实边界、重复、歧义和建议语气校验。
- [ ] 任一项失败时不交付 PDF；重试复用 planner 和已完成问题。
- [ ] 3.1 与 3.2 复用同一 issue 数据，不再维护两套问题/建议字符串。
- [ ] 所有「建议目标」业务标签均替换为「建议」。
- [ ] 页脚不再展示 `competitive_periodic_v2` 模板代码。
- [ ] 无 API、数据库迁移、前端或真实 LLM 调用。
- [ ] 相关专项、报告域回归、HTML/PDF 可见文案和 `git diff --check` 全部通过。
