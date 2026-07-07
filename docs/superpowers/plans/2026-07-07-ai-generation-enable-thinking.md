# AI 生成接口 `enable_thinking` 深度思考开关 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为三个 AI 生成接口（brand-words / competitors / questions）的入参加入 `enable_thinking: bool = False` 字段，允许调用方按需开启模型深度思考，默认不开启且不改变现有请求行为。

**Architecture:** 分层透传——schema 层承载产品语义；service 层把 `enable_thinking=True` 翻译成 OpenAI SDK 标准扩展机制 `extra_body={"enable_thinking": True}`；agent 通用层（`agents/llm.py`）通过 `AgentLLMRequest.extra_body` 与 `_call_with_retries(extra_body=...)` 透传，厂商中立；两条 transport 路径（OpenAI 兼容主路径 + DashScope）均支持。不传字段或传 `False` 时 `extra_body=None`，最终请求体与现状完全一致。

**Tech Stack:** Python 3.11、FastAPI、Pydantic、SQLAlchemy（本功能不涉及 DB）、openai SDK（AsyncOpenAI）、dashscope SDK、pytest。

## Global Constraints

- **后端命令必须用 `backend/.venv`**：`backend/.venv/Scripts/python.exe -m pytest ...`，禁止裸 `python`/`pytest`。
- **Windows UTF-8**：执行可能输出中文的命令前导出 `PYTHONIOENCODING=utf-8 PYTHONUTF8=1`。
- **TDD 强制**：每个任务先写失败测试，跑红，再实现，跑绿。
- **提交规则（项目 AGENTS.md）**：计划中的 Commit 步骤**默认不自动执行**——`不自动提交…除非用户明确要求`。执行时由用户授权后提交，或在分支收尾时统一提交；Commit 步骤可暂时跳过而不阻塞下一个任务。
- **不改总文档**：`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由 main 集成阶段统一更新；本分支只提交 `docs/change-notes/` 变更片段。注：仓库当前**不存在** `docs/API测试文档.md`（仅有总文档 `API接口文档.md`），故不同步该文件，测试覆盖以 pytest 为准。
- **接口前缀**：`/api/geo-monitoring`。
- **无数据库结构变化**：本功能不加 Alembic migration。
- **完成代码任务后**：仓库根目录执行 `codegraph status && codegraph sync && codegraph status`（若已初始化）。

## File Structure

| 文件 | 责任 | 本计划改动 |
|------|------|-----------|
| `backend/app/geo_monitoring/agents/llm.py` | Agent LLM 通用客户端与 transport | `AgentLLMRequest` 加 `extra_body` 字段；`generate_structured` 主调用透传；`_call_with_retries` 加 `extra_body` 形参并条件并入 kwargs；`DashScopeGenerationTransport.create_chat_completion` 翻译 `extra_body.enable_thinking` 为顶层参数 |
| `backend/app/geo_monitoring/schemas.py` | AI 生成入参/出参 Pydantic 模型 | 三个 `*GenerateIn` 各加 `enable_thinking` 字段 |
| `backend/app/geo_monitoring/services/ai_generation.py` | AI 生成业务编排 | `_generate_structured` 加 `extra_body` 形参；三个 generate 函数把 `payload.enable_thinking` 翻译为 `extra_body` 传入 |
| `backend/tests/geo_monitoring/agents/test_llm.py` | AgentLLMClient 单测 | 新增 extra_body 透传与 repair 不携带的测试 |
| `backend/tests/geo_monitoring/agents/test_dashscope_transport.py` | DashScope transport 单测 | 新增 `extra_body.enable_thinking` 翻译测试 |
| `backend/tests/geo_monitoring/test_ai_generation_api.py` | AI 生成 schema/service/API 测试 | 新增 schema 字段、service 透传、API 端到端测试 |
| `docs/change-notes/ai-generation-enable-thinking.md` | 变更片段 | 新建 |
| `docs/API测试文档.md` | （仓库当前不存在） | 本功能不同步；测试覆盖以 pytest 为准 |

---

### Task 1: agent 通用层 — `extra_body` 透传链路

打通 `AgentLLMRequest.extra_body` → `generate_structured` 主调用 → `_call_with_retries` → transport。`_repair` 调用不带 `extra_body`。本任务只动 `agents/llm.py`，是后续 service 层依赖的基础。

**Files:**
- Modify: `backend/app/geo_monitoring/agents/llm.py`（`AgentLLMRequest` 约 81-87 行；`generate_structured` 主调用约 268-274 行；`_call_with_retries` 约 357-371 行）
- Test: `backend/tests/geo_monitoring/agents/test_llm.py`

**Interfaces:**
- Produces: `AgentLLMRequest.extra_body: dict[str, Any] | None = None`（新增字段，默认 `None`）；`_call_with_retries(*, messages, request_id, extra_body=None)`（新增形参）。后续任务按此签名调用。

- [ ] **Step 1: 写失败测试（主调用透传 + repair 不携带）**

追加到 `backend/tests/geo_monitoring/agents/test_llm.py` 末尾：

```python
def test_extra_body_passed_on_main_call():
    transport = FakeTransport(
        [_completion(json.dumps(_sentiment_payload(), ensure_ascii=False))]
    )
    client = _client(transport)

    result = asyncio.run(
        client.generate_structured(
            _request(extra_body={"enable_thinking": True})
        )
    )

    assert isinstance(result, AgentLLMResult)
    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}


def test_extra_body_absent_when_not_provided():
    transport = FakeTransport(
        [_completion(json.dumps(_sentiment_payload(), ensure_ascii=False))]
    )
    client = _client(transport)

    asyncio.run(client.generate_structured(_request()))

    assert "extra_body" not in transport.calls[0]


def test_extra_body_not_passed_on_repair_call():
    # 首次返回非法 JSON 触发 repair；repair 调用不应携带主请求的 extra_body
    transport = FakeTransport(
        [
            _completion("not-json"),
            _completion(json.dumps(_sentiment_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport)

    result = asyncio.run(
        client.generate_structured(
            _request(extra_body={"enable_thinking": True})
        )
    )

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2
    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}
    assert "extra_body" not in transport.calls[1]
```

- [ ] **Step 2: 跑测试确认失败**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_llm.py::test_extra_body_passed_on_main_call -v
```
Expected: FAIL（`AgentLLMRequest` 不接受 `extra_body` 关键字参数 / `transport.calls[0]` 无 `extra_body`）。

- [ ] **Step 3: 实现 — `AgentLLMRequest` 加字段**

`backend/app/geo_monitoring/agents/llm.py`，把 `AgentLLMRequest` 改为：

```python
@dataclass(frozen=True)
class AgentLLMRequest:
    template_key: str
    variables: dict[str, Any]
    output_schema: type[BaseModel]
    agent_code: str
    request_id: str
    extra_body: dict[str, Any] | None = None
```

- [ ] **Step 4: 实现 — `_call_with_retries` 加形参并条件并入 kwargs**

`backend/app/geo_monitoring/agents/llm.py`，把 `_call_with_retries` 的签名与首个 `try` 块改为：

```python
    async def _call_with_retries(
        self,
        *,
        messages: list[dict[str, str]],
        request_id: str,
        extra_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        category = AgentLLMErrorCategory.PROVIDER
        for attempt in range(1, self._config.max_attempts + 1):
            try:
                call_kwargs: dict[str, Any] = {
                    "model": self._config.model,
                    "messages": messages,
                    "temperature": self._config.temperature,
                }
                if extra_body:
                    call_kwargs["extra_body"] = extra_body
                return await self._transport.create_chat_completion(**call_kwargs)
```

（`except` 分支与循环其余部分保持不变。）

- [ ] **Step 5: 实现 — `generate_structured` 主调用透传，repair 不传**

`backend/app/geo_monitoring/agents/llm.py`，`generate_structured` 中主调用改为：

```python
        completion = await self._call_with_retries(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            request_id=request.request_id,
            extra_body=request.extra_body,
        )
```

`_repair` 内部对 `_call_with_retries` 的调用**保持原样**（不传 `extra_body`，走默认 `None`）。

- [ ] **Step 6: 跑测试确认通过**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_llm.py -v
```
Expected: PASS（含三个新测试与全部既有测试）。

- [ ] **Step 7: Commit（需用户授权）**

```bash
git add backend/app/geo_monitoring/agents/llm.py backend/tests/geo_monitoring/agents/test_llm.py
git commit -m "feat(agent-llm): 透传 extra_body 到 transport，供深度思考等扩展参数使用"
```

---

### Task 2: DashScope transport — 翻译 `extra_body.enable_thinking` 为顶层参数

OpenAI 兼容路径（`OpenAIChatTransport`）天然透传 `extra_body`，无需改动。DashScope 原生 `Generation.call` 中 `enable_thinking` 是顶层参数，需在 transport 内翻译。

**Files:**
- Modify: `backend/app/geo_monitoring/agents/llm.py`（`DashScopeGenerationTransport.create_chat_completion` 约 176-211 行）
- Test: `backend/tests/geo_monitoring/agents/test_dashscope_transport.py`

**Interfaces:**
- Consumes: Task 1 的 `extra_body` 经 `_call_with_retries` → `create_chat_completion(extra_body=...)` 传入。
- Produces: `DashScopeGenerationTransport.create_chat_completion` 能识别 `kwargs["extra_body"]["enable_thinking"]` 并作为 `Generation.call` 顶层参数。

- [ ] **Step 1: 写失败测试**

追加到 `backend/tests/geo_monitoring/agents/test_dashscope_transport.py` 末尾：

```python
def test_dashscope_transport_translates_enable_thinking_to_top_level():
    transport = DashScopeGenerationTransport(
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=5.0,
    )
    payload = '{"label":"positive","confidence":0.9,"rationale":"ok"}'

    with patch(
        "app.geo_monitoring.agents.llm.Generation.call",
        return_value=_dashscope_success_response(payload),
    ) as mocked_call:
        asyncio.run(
            transport.create_chat_completion(
                model=MODEL,
                messages=[{"role": "user", "content": "hi"}],
                extra_body={"enable_thinking": True},
            )
        )

    call_kwargs = mocked_call.call_args.kwargs
    assert call_kwargs["enable_thinking"] is True


def test_dashscope_transport_omits_enable_thinking_when_absent():
    transport = DashScopeGenerationTransport(
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=5.0,
    )
    payload = '{"label":"positive","confidence":0.9,"rationale":"ok"}'

    with patch(
        "app.geo_monitoring.agents.llm.Generation.call",
        return_value=_dashscope_success_response(payload),
    ) as mocked_call:
        asyncio.run(
            transport.create_chat_completion(
                model=MODEL,
                messages=[{"role": "user", "content": "hi"}],
            )
        )

    call_kwargs = mocked_call.call_args.kwargs
    assert "enable_thinking" not in call_kwargs
```

- [ ] **Step 2: 跑测试确认失败**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_dashscope_transport.py::test_dashscope_transport_translates_enable_thinking_to_top_level -v
```
Expected: FAIL（`Generation.call` 收不到 `enable_thinking`）。

- [ ] **Step 3: 实现 — `create_chat_completion` 翻译 extra_body**

`backend/app/geo_monitoring/agents/llm.py`，把 `DashScopeGenerationTransport.create_chat_completion` 改为：

```python
    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        model = str(kwargs.get("model") or self._model)
        messages = kwargs.get("messages") or []
        temperature = kwargs.get("temperature", 0.0)
        extra_body = kwargs.get("extra_body") or {}
        enable_thinking = extra_body.get("enable_thinking")

        def _call() -> Any:
            import dashscope

            dashscope.base_http_api_url = self._base_url
            call_kwargs: dict[str, Any] = {
                "api_key": self._api_key,
                "model": model,
                "messages": messages,
                "result_format": "message",
                "temperature": temperature,
            }
            if enable_thinking is not None:
                call_kwargs["enable_thinking"] = enable_thinking
            return Generation.call(**call_kwargs)
```

（`try/except` 与返回 `_dashscope_response_to_completion(...)` 部分保持不变。）

- [ ] **Step 4: 跑测试确认通过**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/agents/test_dashscope_transport.py -v
```
Expected: PASS（含两个新测试与全部既有测试）。

- [ ] **Step 5: Commit（需用户授权）**

```bash
git add backend/app/geo_monitoring/agents/llm.py backend/tests/geo_monitoring/agents/test_dashscope_transport.py
git commit -m "feat(agent-llm): DashScope transport 将 extra_body.enable_thinking 翻译为顶层参数"
```

---

### Task 3: schema — 三个入参加 `enable_thinking` 字段

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py`（`AiBrandWordsGenerateIn` 约 607 行、`AiCompetitorsGenerateIn` 约 633 行、`AiQuestionsGenerateIn` 约 665 行）
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Produces: 三个 `*GenerateIn` 均含 `enable_thinking: bool = False`，供 Task 4 service 读取。

- [ ] **Step 1: 写失败测试**

追加到 `backend/tests/geo_monitoring/test_ai_generation_api.py`（import 区已有三个 schema）：

```python
def test_ai_generate_in_defaults_enable_thinking_false():
    assert AiBrandWordsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    assert (
        AiCompetitorsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    )
    assert (
        AiQuestionsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    )


def test_ai_generate_in_accepts_enable_thinking_true():
    assert (
        AiCompetitorsGenerateIn(
            brand_name="杭州宋城", enable_thinking=True
        ).enable_thinking
        is True
    )
```

- [ ] **Step 2: 跑测试确认失败**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py::test_ai_generate_in_defaults_enable_thinking_false -v
```
Expected: FAIL（`AttributeError: 'AiCompetitorsGenerateIn' object has no attribute 'enable_thinking'`）。

- [ ] **Step 3: 实现 — 三个 schema 各加字段**

`backend/app/geo_monitoring/schemas.py`：

`AiBrandWordsGenerateIn` 在 `limit` 字段后加：
```python
    enable_thinking: bool = Field(
        default=False,
        description="是否开启模型深度思考，默认不开启；开启后响应时间会显著增加",
    )
```

`AiCompetitorsGenerateIn` 在 `limit` 字段后加同样字段。

`AiQuestionsGenerateIn` 在 `limit` 字段后加同样字段。

（三个 schema 的字段定义文本完全一致。）

- [ ] **Step 4: 跑测试确认通过**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py -v -k "enable_thinking"
```
Expected: PASS。

- [ ] **Step 5: Commit（需用户授权）**

```bash
git add backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_ai_generation_api.py
git commit -m "feat(ai-generation): 三个 AI 生成入参加 enable_thinking 字段，默认 False"
```

---

### Task 4: service — 翻译 `enable_thinking` 为 `extra_body` 并透传

`_generate_structured` 加 `extra_body` 形参并写入 `AgentLLMRequest`；三个 generate 函数读取 `payload.enable_thinking`，仅当为 `True` 时构造 `extra_body={"enable_thinking": True}`。

**Files:**
- Modify: `backend/app/geo_monitoring/services/ai_generation.py`（`_generate_structured` 约 112-127 行；`generate_brand_words` 约 235-276 行；`generate_competitors` 约 328-368 行；`generate_questions` 约 485-536 行）
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`

**Interfaces:**
- Consumes: Task 1 的 `AgentLLMRequest.extra_body`；Task 3 的 `payload.enable_thinking`。

- [ ] **Step 1: 写失败测试**

追加到 `backend/tests/geo_monitoring/test_ai_generation_api.py`（复用文件顶部已有的 `AgentLLMConfig`、`create_agent_llm_client`、`FakeTransport`、`_completion`、`_COMPETITORS_LLM_PAYLOAD`）：

```python
def _capture_transport_client():
    from tests.geo_monitoring.agents.test_llm import FakeTransport

    transport = FakeTransport(
        [_completion(json.dumps(_COMPETITORS_LLM_PAYLOAD, ensure_ascii=False))]
    )
    config = AgentLLMConfig(
        base_url=_LLM_BASE_URL,
        api_key=_LLM_API_KEY,
        model=_LLM_MODEL,
        timeout_seconds=5.0,
        max_attempts=1,
        max_input_chars=500,
    )
    return create_agent_llm_client(config, transport=transport), transport


def test_generate_competitors_propagates_enable_thinking(monkeypatch):
    client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: client,
    )
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城", category="文旅演艺", region="杭州", limit=5,
        enable_thinking=True,
    )

    ai_generation_service.generate_competitors(payload)

    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}


def test_generate_competitors_omits_extra_body_by_default(monkeypatch):
    client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: client,
    )
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城", category="文旅演艺", region="杭州", limit=5,
    )

    ai_generation_service.generate_competitors(payload)

    assert "extra_body" not in transport.calls[0]
```

- [ ] **Step 2: 跑测试确认失败**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py::test_generate_competitors_propagates_enable_thinking -v
```
Expected: FAIL（`transport.calls[0]` 无 `extra_body`）。

- [ ] **Step 3: 实现 — `_generate_structured` 加 `extra_body` 形参**

`backend/app/geo_monitoring/services/ai_generation.py`，把 `_generate_structured` 改为：

```python
async def _generate_structured(
    *,
    client: AgentLLMClient,
    template_key: str,
    variables: dict[str, Any],
    output_schema: type,
    agent_code: str,
    extra_body: dict[str, Any] | None = None,
) -> AgentLLMResult | AgentLLMFailure:
    request = AgentLLMRequest(
        template_key=template_key,
        variables=variables,
        output_schema=output_schema,
        agent_code=agent_code,
        request_id=f"ai-gen-{uuid.uuid4().hex[:12]}",
        extra_body=extra_body,
    )
    return await client.generate_structured(request)
```

并在文件顶部 helper 区（如 `_format_keyword_list` 附近）加：

```python
def _enable_thinking_extra_body(enable_thinking: bool) -> dict[str, Any] | None:
    return {"enable_thinking": True} if enable_thinking else None
```

- [ ] **Step 4: 实现 — 三个 generate 函数透传**

`generate_brand_words` 内的 `_generate_structured(...)` 调用，加一行 `extra_body=...`：

```python
            result = _run_async(
                _generate_structured(
                    client=client,
                    template_key="generate_brand_words",
                    variables={
                        "brand_name": payload.brand_name.strip(),
                        "category": payload.category or "未知",
                        "official_domain": payload.official_domain or "未知",
                        "limit": str(payload.limit),
                    },
                    output_schema=AiBrandWordsLLMOutput,
                    agent_code="generate_brand_words",
                    extra_body=_enable_thinking_extra_body(payload.enable_thinking),
                )
            )
```

`generate_competitors` 内的 `_generate_structured(...)` 调用，同样加：

```python
                    extra_body=_enable_thinking_extra_body(payload.enable_thinking),
```

（加在 `agent_code="generate_competitors",` 之后。）

`generate_questions` 内的 `_generate_structured(...)` 调用，同样加：

```python
                    extra_body=_enable_thinking_extra_body(payload.enable_thinking),
```

（加在 `agent_code="generate_questions",` 之后。）

- [ ] **Step 5: 跑测试确认通过**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py -v
```
Expected: PASS（含新测试与全部既有测试，确认未传字段时行为不变）。

- [ ] **Step 6: Commit（需用户授权）**

```bash
git add backend/app/geo_monitoring/services/ai_generation.py backend/tests/geo_monitoring/test_ai_generation_api.py
git commit -m "feat(ai-generation): service 将 enable_thinking 翻译为 extra_body 透传"
```

---

### Task 5: API 端到端确认 + 文档变更片段

通过 API 路由确认 `enable_thinking` 字段被接受并透传到 transport；提交 change-notes 与 `API测试文档.md` 同步。

**Files:**
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`
- Create: `docs/change-notes/ai-generation-enable-thinking.md`
- Modify: `docs/API测试文档.md`（三个接口的请求体示例与字段表）

**Interfaces:**
- Consumes: Task 4 的 service 透传；Task 3 的 schema 字段。

- [ ] **Step 1: 写失败测试 — API 端到端透传**

追加到 `backend/tests/geo_monitoring/test_ai_generation_api.py`：

```python
def test_global_competitors_generate_propagates_enable_thinking(
    client, monkeypatch
):
    captured_client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: captured_client,
    )
    response = client.post(
        "/api/geo-monitoring/ai/competitors:generate",
        json={
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "region": "杭州",
            "limit": 5,
            "enable_thinking": True,
        },
    ).json()

    assert response["code"] == 0
    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}
```

- [ ] **Step 2: 跑测试确认通过（应直接绿，因为 Task 4 已打通）**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py::test_global_competitors_generate_propagates_enable_thinking -v
```
Expected: PASS。若 FAIL，回到 Task 4 排查透传链路。

- [ ] **Step 3: 跑全量 AI 生成回归**

Run:
```bash
cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_ai_generation_api.py backend/tests/geo_monitoring/agents/ -v
```
Expected: PASS（无回归）。

- [ ] **Step 4: 写 change-notes 变更片段**

新建 `docs/change-notes/ai-generation-enable-thinking.md`：

```markdown
# AI 生成接口新增 `enable_thinking` 字段

- 分支：`feat/geo-agent-analysis`
- 日期：2026-07-07
- 关联设计：`docs/superpowers/specs/2026-07-07-ai-generation-enable-thinking-design.md`

## 涉及接口

| 接口 | 变化 |
|------|------|
| `POST /api/geo-monitoring/ai/brand-words:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/ai/competitors:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/ai/questions:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/brand-words:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/competitors:generate` | 入参新增 `enable_thinking` |
| `POST /api/geo-monitoring/projects/{project_id}/ai/questions:generate` | 入参新增 `enable_thinking` |

## 字段说明

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `enable_thinking` | boolean | `false` | 是否开启模型深度思考，默认不开启；开启后响应时间会显著增加 |

## 请求/响应字段变化

- 请求体新增可选字段 `enable_thinking`，默认 `false`。
- 响应结构不变。
- 错误码不变（竞品生成失败仍为 `50302`）。

## 行为

- `enable_thinking=false`（含未传）：请求体与改造前完全一致（不发送 `extra_body`）。
- `enable_thinking=true`：经 OpenAI 兼容模式以 `extra_body={"enable_thinking": true}` 透传给百炼；DashScope provider 路径翻译为顶层 `enable_thinking` 参数。

## 性能与配置提醒

开启深度思考会显著拉长响应时间（可能从 ~40s 涨到分钟级）。若启用 `enable_thinking=true`，建议同时上调 `AI_GENERATION_TIMEOUT_SECONDS`（当前默认 60s 在开思考时可能不够）。

## 影响的非总文档

- `docs/API测试文档.md`：仓库当前不存在该文件，本次不同步；`enable_thinking` 字段的测试覆盖以 `backend/tests/geo_monitoring/test_ai_generation_api.py` 为准。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由 main 集成阶段统一更新，本分支不直接修改。
- `.env.example`：无变化。
- 数据库：无结构变化，无 Alembic migration。
```

- [ ] **Step 5: Commit（需用户授权）**

```bash
git add backend/tests/geo_monitoring/test_ai_generation_api.py docs/change-notes/ai-generation-enable-thinking.md
git commit -m "docs(ai-generation): AI 生成接口 enable_thinking 变更片段与 API 端到端测试"
```

---

## 最终验收（全任务完成后）

- [ ] 运行后端相关全量回归：
  ```bash
  cd backend && PYTHONPATH=. PYTHONIOENCODING=utf-8 PYTHONUTF8=1 ./.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring -q
  ```
- [ ] 手动验证（可选，需真实 API 进程）：默认调用 `/api/geo-monitoring/ai/competitors:generate` 行为不变；带 `"enable_thinking": true` 时百炼请求体含 `enable_thinking: true`。
- [ ] 仓库根目录同步 CodeGraph：`codegraph status && codegraph sync && codegraph status`。
