# 网站域名分类结构化输出加固实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 仅为 `source_domain_classifier` 以可配置方式启用 JSON Mode，明确 `items` 根对象契约、兼容安全的裸数组响应，并将主调用与 repair 的诊断信息持久化为可租户隔离查询的失败审计。

**Architecture:** `AgentLLMClient` 根据全局配置和请求级意图构造一份不可变的有效 `extra_body`，同一份参数供主调用与 repair 使用；OpenAI 兼容层继续透传，而 DashScope 原生层把其中的 `response_format` 映射为 `Generation.call` 顶层参数。域名分类 Schema 在 Pydantic 边界只将根数组包装为 `items`，既有 reconcile 决定最终业务结果；失败链路把初始与 repair 的解析证据传入既有独立审计 sink，并由迁移、详情 API 和列表存在标记受控展示。

**Tech Stack:** Python 3.11 / Pydantic v2 / SQLAlchemy 2.0 / Alembic / FastAPI / OpenAI SDK / DashScope SDK / pytest

## Global Constraints

- 新配置名固定为 `AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED`，默认 `false`；仅当该全局开关和 `AgentLLMRequest.enable_json_mode` 都为真时，才添加 `response_format={"type": "json_object"}`。
- `source_domain_classifier` 的有效扩展参数必须为 `{"enable_thinking": false, "response_format": {"type": "json_object"}}`；非域名分类请求不得因全局开关获得 `response_format`。
- Prompt 模板 `classify_domain_source_types` 必须由 `1.1.0` 升为 `1.2.0`；`CLASSIFIER_VERSION`、8 个 `VALID_SOURCE_TYPES`、分类优先级、缓存规则和历史分类结果均不得改变。
- 仅 Python 顶层 `list` 可被 `DomainSourceTypeLLMOutput` 包装为 `{"items": value}`；非法 JSON、非对象元素、错误枚举、遗漏、额外/冲突域名仍必须走现有 repair、reconcile 或批次级 `other` 降级。
- `geo_llm_call_log.raw_response` 始终表示主调用的首次响应，`error_message` 始终表示最终失败；新增 `initial_parse_error`、`repair_raw_response`、`repair_parse_error` 均可空，且空字符串必须与 `NULL` 区分。
- 新增审计正文必须沿用“先整体脱敏、后截断”；列表接口只输出存在标记，详情接口在既有租户条件下输出正文，跨租户读取仍返回 `40400`。
- 新迁移使用 `geo_monitoring_0040`，`down_revision = "geo_monitoring_0039"`，在 SQLite 与 PostgreSQL 上只增加三个可空 `TEXT` 列；不重建表、不回填、不改变保留清理策略。
- 自动化测试只使用 Fake LLM、mock SDK 和 SQLite，不访问百炼或任何真实模型。用户未明确授权前不创建分支、提交、推送、合并或执行付费 smoke。
- 所有后端命令使用 `backend\.venv\Scripts\python.exe` 或 `backend\.venv\Scripts\alembic.exe`；监测总 API / 原型总文档由 `test` 集成分支汇总，本功能分支仅新增 change-note。

---

## File Structure

- Modify `backend/app/core/config.py`：声明任务级 JSON Mode 开关，并在运行摘要中仅暴露布尔状态。
- Modify `.env.example`：在 `AGENT_LLM_*` 配置区写入默认关闭的开关和“先在非生产 DashScope 验证”的说明。
- Modify `backend/app/geo_monitoring/agents/llm.py`：加入请求级意图、不可变的有效 `extra_body`、DashScope `response_format` 映射、repair 约束继承和解析诊断上下文。
- Modify `backend/app/geo_monitoring/agents/prompts.py`：将域名分类模板升为 `1.2.0`，写明唯一顶层对象格式。
- Modify `backend/app/geo_monitoring/agents/schemas.py`：仅为 `DomainSourceTypeLLMOutput` 加入根数组包装 validator。
- Modify `backend/app/geo_monitoring/services/domain_source_types.py`：域名分类请求声明 `enable_json_mode=True`，保留现有 `enable_thinking=False` 与 reconcile。
- Modify `backend/app/models/llm_call_log.py`、`backend/app/core/llm_failure_log.py`：定义、传递、脱敏并持久化三个 repair 诊断字段。
- Create `backend/alembic/versions/20260811_0040-geo_monitoring_0040_llm_repair_diagnostics.py`：为失败审计表增加三个可空详情列。
- Modify `backend/app/geo_monitoring/api/llm_call_logs.py`：列表增加诊断存在标记，详情增加脱敏后的诊断正文。
- Modify `backend/tests/test_config.py`、`backend/tests/geo_monitoring/agents/test_llm.py`、`backend/tests/geo_monitoring/agents/test_dashscope_transport.py`、`backend/tests/geo_monitoring/agents/test_prompts.py`、`backend/tests/geo_monitoring/test_domain_source_type_classifier.py`、`backend/tests/geo_monitoring/test_llm_call_log.py`：覆盖开关、供应商映射、Schema、reconcile、repair 审计、API 与租户隔离。
- Create `docs/change-notes/domain-source-type-json-mode.md`：记录配置、审计字段、接口影响、验证和发布前置条件。

---

### Task 1: 增加双重开关并构造不可变有效请求参数

**Files:**

- Modify: `backend/app/core/config.py:310-325,910-919`
- Modify: `.env.example:126-140`
- Modify: `backend/app/geo_monitoring/agents/llm.py:87-114,348-389,597-615`
- Test: `backend/tests/test_config.py`
- Test: `backend/tests/geo_monitoring/agents/test_llm.py:699-724`

**Interfaces:**

- Produces `Settings.AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED: bool = False`.
- Produces `AgentLLMConfig.domain_classifier_json_mode_enabled: bool = False` and `AgentLLMRequest.enable_json_mode: bool = False`.
- Produces `AgentLLMClient._effective_extra_body(request: AgentLLMRequest) -> dict[str, Any] | None`; it returns a new dictionary and never mutates `request.extra_body`.

- [ ] **Step 1: 写配置默认值、显式开启与双开关的失败测试**

在 `test_config.py` 增加一个 `make_settings` 用例；在 `test_llm.py` 增加参数化用例，验证只有双开关同时开启才添加 JSON Mode：

```python
@pytest.mark.parametrize(
    ("global_enabled", "request_enabled", "expected"),
    [
        (False, False, {"enable_thinking": False}),
        (True, False, {"enable_thinking": False}),
        (False, True, {"enable_thinking": False}),
        (
            True,
            True,
            {
                "enable_thinking": False,
                "response_format": {"type": "json_object"},
            },
        ),
    ],
)
def test_json_mode_requires_global_and_request_switches(
    global_enabled, request_enabled, expected
):
    transport = FakeTransport([_completion(json.dumps(_recommendation_payload()))])
    client = _client(
        transport, domain_classifier_json_mode_enabled=global_enabled
    )
    original = {"enable_thinking": False}
    asyncio.run(client.generate_structured(
        _request(extra_body=original, enable_json_mode=request_enabled)
    ))
    assert transport.calls[0]["extra_body"] == expected
    assert original == {"enable_thinking": False}
```

另断言默认 `Settings` 与 `AgentLLMConfig` 都为 `False`，`build_agent_llm_config(make_settings(...=True))` 读到 `True`，并断言 `.env.example` 记录默认 `false` 的键名。

- [ ] **Step 2: 运行测试并确认因字段与 helper 缺失而失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\agents\test_llm.py -k "json_mode or extra_body" -v
```

Expected: FAIL，`Settings`、`AgentLLMConfig` 或 `AgentLLMRequest` 不接受 JSON Mode 字段，或首个传输请求没有期望的 `response_format`。

- [ ] **Step 3: 实现配置与有效 `extra_body` 合成**

在 `Settings` 的 Agent LLM 配置区和 `AgentLLMConfig` 使用同名布尔字段；`build_agent_llm_config()` 传入该值。为 `AgentLLMRequest` 添加默认关闭的请求级字段，并在主调用前计算有效字典：

```python
def _effective_extra_body(self, request: AgentLLMRequest) -> dict[str, Any] | None:
    effective = dict(request.extra_body or {})
    if (
        self._config.domain_classifier_json_mode_enabled
        and request.enable_json_mode
    ):
        effective["response_format"] = {"type": "json_object"}
    return effective or None
```

`generate_structured()` 将该局部变量传给主 `_call_with_retries()`；不要修改请求对象，也不要让任意模板仅因全局配置而获得 JSON Mode。`runtime_summary()["agent_llm"]` 只返回 `domain_classifier_json_mode_enabled` 布尔值，不返回任何密钥。`.env.example` 将键放在现有重试配置之后，写入 `false` 与开关仅适用于域名分类器的说明。

- [ ] **Step 4: 运行配置与主调用回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\agents\test_llm.py -k "json_mode or extra_body or build_agent_llm_config" -v
```

Expected: PASS；默认/任一单开关不传 `response_format`，双开关只为请求副本添加 `json_object`，调用方原字典不变。

### Task 2: 在两类供应商传输层保留 JSON Mode 语义

**Files:**

- Modify: `backend/app/geo_monitoring/agents/llm.py:235-301`
- Test: `backend/tests/geo_monitoring/agents/test_llm.py:699-724`
- Test: `backend/tests/geo_monitoring/agents/test_dashscope_transport.py:246-270`

**Interfaces:**

- `OpenAIChatTransport.create_chat_completion(**kwargs)` 继续把完整 `extra_body` 原样交给 SDK，SDK 将 `response_format` 合并到供应商请求体顶层。
- `DashScopeGenerationTransport.create_chat_completion(**kwargs)` 从 `extra_body` 读取可选 `enable_thinking` 和 `response_format`，并把两者作为 `Generation.call()` 顶层关键字参数；缺失时均不传。

- [ ] **Step 1: 写 DashScope 映射与关闭时省略参数的失败测试**

在现有 `Generation.call` mock 测试旁增加：

```python
def test_dashscope_transport_translates_response_format_to_top_level():
    transport = DashScopeGenerationTransport(
        api_key=API_KEY, model=MODEL, timeout_seconds=5.0
    )
    with patch(
        "app.geo_monitoring.agents.llm.Generation.call",
        return_value=_dashscope_success_response('{"items": []}'),
    ) as mocked_call:
        asyncio.run(transport.create_chat_completion(
            model=MODEL,
            messages=[{"role": "user", "content": "hi"}],
            extra_body={"enable_thinking": False,
                        "response_format": {"type": "json_object"}},
        ))
    assert mocked_call.call_args.kwargs["enable_thinking"] is False
    assert mocked_call.call_args.kwargs["response_format"] == {"type": "json_object"}
```

扩展“absent”用例断言 `Generation.call` 的关键字中同时没有 `enable_thinking` 和 `response_format`；保留 Task 1 的 `FakeTransport` 断言，证明 OpenAI 兼容路径仍收到原样的 `extra_body`。

- [ ] **Step 2: 运行传输层测试并确认失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_dashscope_transport.py backend\tests\geo_monitoring\agents\test_llm.py -k "response_format or extra_body" -v
```

Expected: FAIL，DashScope mock 的 `call_kwargs` 中没有 `response_format`。

- [ ] **Step 3: 显式映射 `response_format`**

在 DashScope 传输层读取 `response_format = extra_body.get("response_format")`，保持现有 `enable_thinking` 逻辑，并只在值不是 `None` 时写入 `call_kwargs`：

```python
if response_format is not None:
    call_kwargs["response_format"] = response_format
```

不得展开、重写或删除 `extra_body` 的其它键；不得在 transport 层自行推断 JSON Mode，开关决策仍只在 `AgentLLMClient`。

- [ ] **Step 4: 运行供应商传输回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_dashscope_transport.py backend\tests\geo_monitoring\agents\test_llm.py -k "dashscope or response_format or extra_body" -v
```

Expected: PASS；DashScope 原生请求获得顶层 JSON Mode，OpenAI 兼容路径仍经 SDK `extra_body` 透传，未启用调用没有新增参数。

### Task 3: 明确域名分类的输出契约并安全兼容根数组

**Files:**

- Modify: `backend/app/geo_monitoring/agents/prompts.py:208-235`
- Modify: `backend/app/geo_monitoring/agents/schemas.py:1-130`
- Test: `backend/tests/geo_monitoring/agents/test_prompts.py`
- Test: `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`

**Interfaces:**

- `render_prompt("classify_domain_source_types", variables)` 返回版本 `"1.2.0"`，并要求唯一根对象 `{"items": [...]}`。
- `DomainSourceTypeLLMOutput.model_validate(value)` 对 Python `list` 使用 `{"items": value}` 再做现有条目校验；对对象和其它输入原样交给 Pydantic。

- [ ] **Step 1: 写 Prompt 与 Pydantic 边界的失败测试**

在 Prompt 测试中渲染两个输入域名，在 Schema 测试中直接验证三种顶层输入：

```python
def test_domain_source_type_schema_wraps_only_root_list():
    parsed = DomainSourceTypeLLMOutput.model_validate([
        {"domain": "gsb.qybk.cn", "source_type": "news_media"},
    ])
    assert parsed.items[0].domain == "gsb.qybk.cn"

    object_value = {"items": [{"domain": "a.example", "source_type": "other"}]}
    assert DomainSourceTypeLLMOutput.model_validate(object_value).items[0].domain == "a.example"

    with pytest.raises(ValidationError):
        DomainSourceTypeLLMOutput.model_validate([{"domain": "a.example"}])
```

Prompt 断言 `version == "1.2.0"`，用户提示中同时出现 `根节点必须且只能包含 items`、`禁止直接输出数组`、完整 hostname、每个 domain 恰好一次和禁止 Markdown 的约束。

- [ ] **Step 2: 运行测试并确认失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py -k "domain_source_type or classifier" -v
```

Expected: FAIL，模板版本仍为 `1.1.0`，且 `model_validate(list)` 报顶层模型类型错误。

- [ ] **Step 3: 实现精确 Prompt 与根数组 validator**

将分类模板版本改为 `1.2.0`，在现有分类规则后追加且只追加如下输出形状要求，不改 8 类定义或优先级：

```text
只输出一个 JSON 对象；根节点必须且只能包含 items，禁止直接输出数组：
{"items":[{"domain":"输入中的完整 hostname","source_type":"8 种 code 之一"}]}

items 中必须逐字覆盖每一个输入 domain，且每个 domain 恰好一次。
不得输出 Markdown、代码块、解释或 items 之外的根节点字段。
```

从 `pydantic` 导入 `model_validator`，并在 `DomainSourceTypeLLMOutput` 使用下列前置 validator：

```python
@model_validator(mode="before")
@classmethod
def _wrap_root_list(cls, value: Any) -> Any:
    if isinstance(value, list):
        return {"items": value}
    return value
```

不要为其它输出 Schema 增加此行为；条目字段约束、`OUTPUT_SCHEMAS` 注册和后续 reconcile 保持原样。

- [ ] **Step 4: 运行输出契约回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py -k "domain_source_type or classifier" -v
```

Expected: PASS；合法裸数组本地验证成功，非法条目仍失败，分类 Prompt 的其余业务语义未改变。

### Task 4: 仅让域名分类请求声明 JSON Mode，并验证不绕过 reconcile

**Files:**

- Modify: `backend/app/geo_monitoring/services/domain_source_types.py:517-545`
- Test: `backend/tests/geo_monitoring/test_domain_source_type_classifier.py:35-120,270-320,467-930`

**Interfaces:**

- `_classify_unknown_domains_with_llm()` 创建的 `AgentLLMRequest` 固定为 `enable_json_mode=True`、`extra_body={"enable_thinking": False}`。
- `classify_run_source_types()` 的 cache hit、规则命中、输入覆盖、重复/冲突检测、父域名 reconcile 和失败降级接口均保持不变。

- [ ] **Step 1: 写分类请求标记、裸数组成功和负向 reconcile 的失败测试**

在 `FakeDomainClassifierLLM.calls` 的现有检查旁添加请求参数断言；并用真实 `AgentLLMClient` 和只返回一次裸数组 completion 的 recording transport 覆盖完整解析入口：

```python
assert llm.calls[0].enable_json_mode is True
assert llm.calls[0].extra_body == {"enable_thinking": False}

transport = RecordingTransport('[{"domain":"example.com","source_type":"news_media"}]')
client = create_agent_llm_client(_domain_classifier_config(), transport=transport)
summary = classify_run_source_types(db, seeded["run_id"], llm_client=client)
assert summary.llm_call_count == 1
assert len(transport.calls) == 1  # 根数组已在本地兼容，未调用 repair
assert _source_types_by_domain(db, seeded["run_id"])["example.com"] == "news_media"
```

保留并运行 `test_llm_missing_domains_degrade_without_affecting_returned_items`、`test_llm_duplicate_conflicting_source_type_degrades_and_records_conflict` 与 `test_llm_invalid_source_type_only_invalidates_that_item`；这些用例分别证明兼容层不接受遗漏、冲突或未知枚举。断言 `CLASSIFIER_VERSION` 的期望值不变，避免仅因格式加固失效缓存。

- [ ] **Step 2: 运行测试并确认请求尚未声明 JSON Mode**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_domain_source_type_classifier.py -k "dedupes_domains or missing_domains or duplicate_conflicting or invalid_source_type or bare_array" -v
```

Expected: FAIL，分类请求没有 `enable_json_mode=True`；裸数组端到端用例在 repair 前不满足“单次调用”的断言。

- [ ] **Step 3: 为分类请求设置任务级意图**

仅在 `template_key="classify_domain_source_types"` 对应的 `AgentLLMRequest` 构造中加入：

```python
enable_json_mode=True,
extra_body={"enable_thinking": False},
```

不要修改 `CLASSIFIER_VERSION`，不要在规则命中或缓存命中时创建 LLM 请求，不要把标记提升到通用 analysis node。Task 1 的全局开关仍是供应商参数实际生效的必要条件。

- [ ] **Step 4: 运行分类器专项回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_domain_source_type_classifier.py -v
```

Expected: PASS；裸数组成功完成分类而未 repair，原有缓存、规则、reconcile、部分降级和幂等测试全部保持通过。

### Task 5: 为失败审计增加 repair 诊断列、持久化与受控 API 展示

**Files:**

- Modify: `backend/app/models/llm_call_log.py:78-100`
- Modify: `backend/app/core/llm_failure_log.py:84-165,208-245`
- Create: `backend/alembic/versions/20260811_0040-geo_monitoring_0040_llm_repair_diagnostics.py`
- Modify: `backend/app/geo_monitoring/api/llm_call_logs.py:42-73`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py:21-142,364-574`

**Interfaces:**

- `LLMCallLog` 和 `LLMCallFailureRecord` 增加 `initial_parse_error: str | None`、`repair_raw_response: str | None`、`repair_parse_error: str | None`。
- `LLMCallFailureRecord.from_context()`、`DbLLMFailureSink._to_values()` 和 `_sanitize_then_truncate()` 保留 `None` 与 `""` 的不同语义。
- 列表 payload 新增 `has_initial_parse_error`、`has_repair_raw_response`、`has_repair_parse_error`；详情 payload 返回三个正文，不在任何列表中返回正文。

- [ ] **Step 1: 写模型、sink、API 和迁移 SQL 的失败测试**

扩展 `test_unified_llm_call_log_round_trip` 与 sink 用例，显式使用三种状态：

```python
record = LLMCallFailureRecord.from_context(
    context,
    failure_stage="parse",
    error_category="validation",
    initial_parse_error="validation error: items",
    repair_raw_response="",
    repair_parse_error="json decode error",
)
DbLLMFailureSink(session_factory)(record)
loaded = db.scalar(select(LLMCallLog).where(LLMCallLog.call_id == context.call_id))
assert loaded.initial_parse_error == "validation error: items"
assert loaded.repair_raw_response == ""
assert loaded.repair_parse_error == "json decode error"
```

扩展全局列表、Run 列表和详情 API 测试：列表断言三个 `has_*` 布尔值且键中没有三个正文；详情断言正文可见；用切换租户的既有 fixture 断言跨租户仍为 `40400`。为 sink 加入 API key 跨截断边界出现在新增字段中的断言，三个字段都不含明文。迁移测试以 `alembic upgrade head --sql` 的输出断言包含三次 `ADD COLUMN` 且列为 nullable。

- [ ] **Step 2: 运行测试并确认失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: pytest FAIL，模型、记录对象或响应缺少新字段；生成 SQL 中没有三个诊断列。

- [ ] **Step 3: 实现可空字段、迁移、脱敏和 API 映射**

在 ORM 中将三列声明为 `mapped_column(Text, nullable=True)`；在 record 和 `from_context()` 增加默认 `None` 的同名字段。`DbLLMFailureSink._to_values()` 必须对每个新增字段调用现有 `_sanitize_then_truncate()`；该 helper 已对 `None` 直接返回 `None`，因此不得写 `if value` 之类会吞掉空字符串的分支。

迁移文件使用以下 revision 链和加/删列模式：

```python
revision = "geo_monitoring_0040"
down_revision = "geo_monitoring_0039"

def upgrade() -> None:
    op.add_column("geo_llm_call_log", sa.Column("initial_parse_error", sa.Text(), nullable=True))
    op.add_column("geo_llm_call_log", sa.Column("repair_raw_response", sa.Text(), nullable=True))
    op.add_column("geo_llm_call_log", sa.Column("repair_parse_error", sa.Text(), nullable=True))

def downgrade() -> None:
    op.drop_column("geo_llm_call_log", "repair_parse_error")
    op.drop_column("geo_llm_call_log", "repair_raw_response")
    op.drop_column("geo_llm_call_log", "initial_parse_error")
```

在 `_summary_payload()` 增加三个 `is not None` 标记；在 `_detail_payload()` 移除这三个标记后加入对应正文。保持 `_tenant_condition()`、分页排序、`raw_response` 的旧标记和 Run `agent_code` 兼容行为不变。

- [ ] **Step 4: 验证审计持久化、租户边界与迁移**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: PASS；repair 空响应存储为空字符串、未调用/未响应存为 `NULL`，新增正文脱敏截断，列表不泄露正文，详情及跨租户行为符合既有接口契约；Alembic head 为 `geo_monitoring_0040`，SQL 只做可空列添加。

### Task 6: 让 repair 继承有效参数并采集初始与 repair 解析证据

**Files:**

- Modify: `backend/app/geo_monitoring/agents/llm.py:122-135,373-460,699-765`
- Test: `backend/tests/geo_monitoring/agents/test_llm.py:406-483,699-965`

**Interfaces:**

- `_parse_or_repair(..., effective_extra_body: dict[str, Any] | None)` 将同一对象值传给 `_repair()`。
- `_repair(..., extra_body: dict[str, Any] | None)` 传给 `_call_with_retries()`；它的失败结果能表达 `attempts`、传输错误分类、`repair_raw_response` 和 `repair_parse_error`。
- `_emit_failure()` 接收并写入 `initial_parse_error`、`repair_raw_response`、`repair_parse_error`，但不改变 `AgentLLMFailure.error_code`、最终 `error_message` 或 attempts 统计口径。

- [ ] **Step 1: 将既有 repair 测试改为约束继承测试，并写诊断字段失败断言**

把 `test_extra_body_not_passed_on_repair_call` 改为验证一份 JSON Mode 有效参数在两次调用中完全相同，同时保留普通请求没有 `extra_body` 的测试：

```python
assert transport.calls[0]["extra_body"] == {
    "enable_thinking": False,
    "response_format": {"type": "json_object"},
}
assert transport.calls[1]["extra_body"] == transport.calls[0]["extra_body"]
```

为“初始非法 JSON + repair 仍非法”的 failure sink 用例增加：

```python
assert record.raw_response == "not-json"
assert "json" in record.initial_parse_error.lower()
assert record.repair_raw_response == "still-not-json"
assert "json" in record.repair_parse_error.lower()
assert record.error_message == record.repair_parse_error
assert record.attempts == 2
```

为“repair 传输超时”用例断言 `repair_raw_response is None`、`repair_parse_error is None`、错误分类仍为 `timeout` 且 attempts 仍为主调用一次加 repair 实际重试次数。再在一个 validation failure 用例中断言 `initial_parse_error` 包含 `validation`，确保 JSON 可解码但 Schema 不匹配时也保留首次证据。

- [ ] **Step 2: 运行测试并确认当前 repair 未继承参数且诊断字段为空**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py -k "repair or parse_failure or extra_body" -v
```

Expected: FAIL；repair 调用没有 `extra_body`，且 sink record 没有初始校验错误或 repair 原文/解析错误字段。

- [ ] **Step 3: 传递有效参数并扩展内部 repair 结果**

在 `generate_structured()` 一次计算 `effective_extra_body`，把它传给主调用和 `_parse_or_repair()`；后者把它传给 `_repair()`。扩展 `_RepairFailure`，使其准确区分“repair 未取得文本”和“取得了文本但解析/校验失败”：

```python
@dataclass(frozen=True)
class _RepairFailure:
    message: str
    category: AgentLLMErrorCategory | None
    attempts: int | None = None
    raw_text: str | None = None
    parse_error: str | None = None
```

首次 `_parse_structured_output()` 失败后，保留其 `error` 为 `initial_parse_error`。repair 调用传输异常时返回 `raw_text=None, parse_error=None`；repair 得到文本但校验失败时返回原文本和该次 `_parse_structured_output()` 的错误。将这些值放进 failure 字典并传给 `_emit_failure()`，再由 `LLMCallFailureRecord` 进入 Task 5 的 sink。禁止用空字符串真假判断处理 repair 正文；保持总 attempts = 主调用实际次数 + repair 实际次数的既有逻辑。

- [ ] **Step 4: 运行客户端与失败审计联合回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\test_llm_call_log.py -k "repair or parse or extra_body or failure_log" -v
```

Expected: PASS；主/repair 均收到相同有效 JSON Mode 参数，非域名请求不受影响，初始/repair 诊断可追溯、脱敏且与现有错误码、错误分类、重试次数一致。

### Task 7: 补充监测侧变更记录与发布验证说明

**Files:**

- Create: `docs/change-notes/domain-source-type-json-mode.md`
- Modify: `.env.example:126-140`（若 Task 1 尚未完成示例与说明）
- Reference only: `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`

**Interfaces:**

- 变更记录说明新配置、`geo_llm_call_log` 三个可空诊断字段、三个现有查询接口的列表/详情差异、租户与脱敏约束、迁移编号、测试命令和真实 smoke 的授权前提。
- 不修改监测总 API 文档或原型映射总文档；change-note 明确由 `test` 集成分支汇总该契约变化。

- [ ] **Step 1: 写 change-note 的完整契约草稿**

在 change-note 中依次写入“背景与范围”“配置”“请求行为”“审计与 API 契约”“迁移与回滚”“测试”“生命周期 / 部署影响”七节。配置表固定为：

| 配置项 | 默认值 | 作用 |
| --- | --- | --- |
| `AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED` | `false` | 与域名分类请求级标记同时开启时，发送 `response_format={"type":"json_object"}`；其它 Agent 调用不受影响。 |

在接口节明确：`GET /api/geo-monitoring/llm-call-logs` 与 `/runs/{run_id}/llm-call-logs` 仅返回 `has_initial_parse_error`、`has_repair_raw_response`、`has_repair_parse_error`；`GET /api/geo-monitoring/llm-call-logs/{call_id}` 返回三个正文；标准与 `/api/v1` 兼容前缀沿用既有路由注册。迁移节记录“升级前备份数据库与报告目录；应用回滚不默认 downgrade”。

- [ ] **Step 2: 运行文档结构和敏感信息检查**

Run:

```powershell
rg -n "AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED|initial_parse_error|repair_raw_response|repair_parse_error" docs\change-notes\domain-source-type-json-mode.md .env.example
rg -n "sk-[A-Za-z0-9]|Authorization:|Cookie:" docs\change-notes\domain-source-type-json-mode.md .env.example
```

Expected: 第一条命令在配置与审计章节找到所有契约关键词；第二条命令无输出。

- [ ] **Step 3: 写入发布前 smoke 的受控步骤**

在 change-note 的发布验收中写明下列顺序：先以 `false` 运行全部自动化测试；再在授权的、非生产、使用非生产凭证的 DashScope 环境将开关设为 `true`，执行单个最小域名分类请求；确认 provider 接受 `response_format`、结果为对象 JSON、未影响非分类 Agent 参数后，观察一个完整监测周期的 `parse_failed` / `validation_failed`、repair 比率和分类 `other` 降级率。不得把该步骤配置为 CI，也不得在未获授权时执行。

- [ ] **Step 4: 再次检查变更记录范围**

Run:

```powershell
git diff --check
git status --short
```

Expected: 无空白错误；仅本功能涉及的源代码、测试、迁移、`.env.example` 和 change-note 出现在工作树中。

### Task 8: 执行全量针对性验证、索引同步和交付检查

**Files:**

- Verify: `backend/tests/test_config.py`
- Verify: `backend/tests/geo_monitoring/agents/test_llm.py`
- Verify: `backend/tests/geo_monitoring/agents/test_dashscope_transport.py`
- Verify: `backend/tests/geo_monitoring/agents/test_prompts.py`
- Verify: `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`
- Verify: `backend/tests/geo_monitoring/test_llm_call_log.py`
- Verify: `backend/alembic/versions/20260811_0040-geo_monitoring_0040_llm_repair_diagnostics.py`

**Interfaces:**

- Delivers all specification acceptance criteria with deterministic tests; no task introduces a real provider request.
- Delivers a synchronized CodeGraph index only if `.codegraph/` exists in the execution worktree; the current worktree has no such directory, so the absence is reported rather than creating an index.

- [ ] **Step 1: 运行全部针对性后端测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\agents\test_dashscope_transport.py backend\tests\geo_monitoring\agents\test_prompts.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py backend\tests\geo_monitoring\test_llm_call_log.py -v
```

Expected: PASS；覆盖开关关闭/开启、OpenAI 兼容和 DashScope 传输、裸数组、非法条目、reconcile、repair 诊断、审计脱敏、详情和跨租户隔离。

- [ ] **Step 2: 验证迁移链与跨方言 SQL**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 监测链 head 包含 `geo_monitoring_0040`；SQL 对 `geo_llm_call_log` 仅添加三个 nullable `TEXT` 列，且没有 `DROP TABLE`、数据回填或外键。

- [ ] **Step 3: 运行监测域回归和静态差异检查**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
git diff --check
git status --short
```

Expected: PASS；无空白错误、乱码、真实凭证或无关改动；`CLASSIFIER_VERSION` 未变，监测流程继续允许 `partial_success`。

- [ ] **Step 4: 按仓库索引规则完成收尾**

若执行工作树存在 `.codegraph/`，依次运行：

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: 第二次状态无待同步源码；若索引失败，单独记录失败原因，但不推翻已经通过的 pytest 与 Alembic 验证。若目录仍不存在，跳过命令且在交付说明中报告“项目未启用 CodeGraph”。

## Specification Coverage Review

| 设计要求 | 计划任务 |
| --- | --- |
| 分类器专属、默认关闭的 JSON Mode | Task 1、Task 4 |
| OpenAI 兼容透传与 DashScope 顶层映射 | Task 2 |
| `items` 根对象 Prompt 与 `1.2.0` 版本 | Task 3 |
| 只兼容根数组，保持字段验证和 reconcile | Task 3、Task 4 |
| 主调用与 repair 使用同一有效约束 | Task 6 |
| 初始/repair 输出与解析错误审计 | Task 5、Task 6 |
| 审计脱敏、列表标记、详情与租户隔离 | Task 5 |
| SQLite / PostgreSQL 安全迁移与无真实调用测试 | Task 5、Task 8 |
| 监测 change-note 与授权 smoke 前置条件 | Task 7 |

## Plan Self-Review

- 覆盖性：设计的五项目标、全部非目标、异常降级、审计字段、API 受控展示、迁移和发布验收均已映射到独立任务。
- 一致性：唯一 JSON Mode 配置名、`enable_json_mode` 请求字段、三项审计字段名、迁移 revision 与 API 标记名在所有任务中一致。
- 范围：计划不改前端、不改分类语义与缓存版本、不向其它 Agent 任务扩展 JSON Mode，也不引入 `json_schema` 严格模式或真实模型调用。
- 可执行性：每个代码任务均从失败测试开始，以明确实现、专项目测试结束；最终任务再执行监测域回归、迁移 SQL 与 CodeGraph 条件检查。
