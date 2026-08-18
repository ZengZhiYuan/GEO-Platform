# Agent LLM 可恢复传输错误退避重试 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** 为分析阶段 Agent LLM 的可恢复传输失败加入应用层指数退避与随机抖动，将默认总调用次数提升至 3，并保持既有失败审计和 partial_success 降级语义。

**Architecture:** 配置经 Settings → build_agent_llm_config() → AgentLLMConfig → AgentLLMClient 单向传递。唯一的等待点是 AgentLLMClient._call_with_retries()：它分类可恢复错误、优先读取限流响应的 Retry-After、写入脱敏诊断日志、再 await 下一次调用前的等待；OpenAI SDK 仍以 max_retries=0 创建。

**Tech Stack:** Python 3.11+、Pydantic Settings、OpenAI Python SDK、DashScope transport、asyncio、pytest、caplog。

## Global Constraints

- 开工前需取得 docs/superpowers/specs/2026-08-10-agent-llm-retry-backoff-design.md 的评审确认；设计稿当前状态为“待用户评审”。
- AGENT_LLM_MAX_ATTEMPTS 表示包含首次在内的总调用次数，默认值由 2 改为 3；OpenAI SDK max_retries 继续为 0。
- 新增默认值必须为：AGENT_LLM_RETRY_BASE_SECONDS=0.5、AGENT_LLM_RETRY_MAX_DELAY_SECONDS=2.0、AGENT_LLM_RETRY_JITTER_SECONDS=0.25。
- 只重试 timeout、network、rate_limited。不得重试 provider、解析、校验、认证或参数错误；不得修改采集 provider、分析状态机、geo_llm_call_log 表或其落库语义。
- 不引入 circuit breaker、跨 Run 排队、新外部服务；不得默认关闭 keep-alive 或在失败后重建 HTTP 客户端。只有独立的新证据可以触发后续连接池问题评估。
- 对第 attempt 次失败，下一次调用前等待 min(base * 2^(attempt - 1), max_delay) + U(0, jitter)。限流错误有有效数值型 Retry-After 时，以它替换公式前半段；负数、NaN、无穷大、无法解析的值回退公式。
- 每次安排重试的 warning 包含 attempt、next_delay_ms、exception_type；不得记录 API Key、Authorization、渲染 prompt、完整堆栈或 exc_info。
- 新增数值配置须进入 Settings.runtime_summary()，但只暴露非敏感数值。
- 当前是功能工作分支：只新增监测侧 change-note，不改 docs/API接口文档.md 或 docs/原型功能_API映射整合精简版.md；无需迁移、router、README 或生命周期文档改动。
- 后端命令一律使用 backend\.venv\Scripts\python.exe；测试只用 Fake transport，绝不调用真实 LLM。

---

## File Structure

| 文件 | 责任 |
| --- | --- |
| backend/app/core/config.py | 声明/校验 retry policy，默认三次总尝试，并在安全运行时摘要中显示非敏感值。 |
| backend/app/geo_monitoring/services/analysis.py | 将三个 Settings 字段显式传递给 AgentLLMConfig。 |
| backend/app/geo_monitoring/agents/llm.py | 保存 policy、解析 Retry-After、计算延迟、注入测试时钟/随机数、记录脱敏 warning。 |
| backend/tests/test_config.py | 验证 Settings 默认值、边界、摘要和 .env.example 键白名单。 |
| backend/tests/geo_monitoring/agents/test_llm.py | 验证睡眠顺序、退避值、jitter、三类可重试错误、限流提示、非重试错误、attempts 与日志。 |
| .env.example | 提供部署默认 retry policy。 |
| docs/change-notes/agent-llm-retry-backoff.md | 记录行为、配置、影响范围和实际验证。 |

---

### Task 1: 配置契约与传递链路（TDD）

**Files:**

- Modify: backend/app/core/config.py:311-319、backend/app/core/config.py:871-877
- Modify: backend/app/geo_monitoring/agents/llm.py:74-85
- Modify: backend/app/geo_monitoring/services/analysis.py:259-267
- Modify: backend/tests/test_config.py:91-99，并追加配置用例
- Modify: backend/tests/geo_monitoring/agents/test_llm.py:40-50、407-422
- Modify: .env.example:121-126

**Interfaces:**

- Produces: Settings.AGENT_LLM_MAX_ATTEMPTS: int = 3、Settings.AGENT_LLM_RETRY_BASE_SECONDS: float = 0.5、Settings.AGENT_LLM_RETRY_MAX_DELAY_SECONDS: float = 2.0、Settings.AGENT_LLM_RETRY_JITTER_SECONDS: float = 0.25。
- Produces: AgentLLMConfig(max_attempts=3, retry_base_seconds=0.5, retry_max_delay_seconds=2.0, retry_jitter_seconds=0.25)。
- Consumed by: Task 2 的延迟计算；生产调用方仍使用 create_agent_llm_client(build_agent_llm_config(...))。

- [ ] **Step 1: 写配置红灯测试**

在 backend/tests/test_config.py 的 Agent LLM 测试附近添加：

~~~python
@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("AGENT_LLM_RETRY_BASE_SECONDS", 0),
        ("AGENT_LLM_RETRY_MAX_DELAY_SECONDS", -0.1),
        ("AGENT_LLM_RETRY_JITTER_SECONDS", -0.1),
    ],
)
def test_agent_llm_retry_delay_settings_validate_bounds(tmp_path, field_name, value):
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: value})


def test_agent_llm_retry_settings_defaults_and_runtime_summary(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_API_KEY="sk-agent-summary-secret",
        AGENT_LLM_RETRY_JITTER_SECONDS=0,
    )

    assert settings.AGENT_LLM_MAX_ATTEMPTS == 3
    assert settings.AGENT_LLM_RETRY_BASE_SECONDS == pytest.approx(0.5)
    assert settings.AGENT_LLM_RETRY_MAX_DELAY_SECONDS == pytest.approx(2.0)
    assert settings.AGENT_LLM_RETRY_JITTER_SECONDS == pytest.approx(0)
    summary = settings.runtime_summary()["agent_llm"]
    assert summary["max_attempts"] == 3
    assert summary["retry_base_seconds"] == pytest.approx(0.5)
    assert summary["retry_max_delay_seconds"] == pytest.approx(2.0)
    assert summary["retry_jitter_seconds"] == pytest.approx(0)
    assert "sk-agent-summary-secret" not in str(summary)
~~~

更新 test_build_agent_llm_config_returns_explicit_settings 的 make_settings() 参数：

~~~python
        AGENT_LLM_MAX_ATTEMPTS=4,
        AGENT_LLM_RETRY_BASE_SECONDS=0.25,
        AGENT_LLM_RETRY_MAX_DELAY_SECONDS=1.5,
        AGENT_LLM_RETRY_JITTER_SECONDS=0.1,
~~~

并在原有 provider 断言后补充：

~~~python
    assert config.max_attempts == 4
    assert config.retry_base_seconds == pytest.approx(0.25)
    assert config.retry_max_delay_seconds == pytest.approx(1.5)
    assert config.retry_jitter_seconds == pytest.approx(0.1)
~~~

- [ ] **Step 2: 运行红灯**

Run:

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py -k agent_llm_retry backend\tests\geo_monitoring\agents\test_llm.py::test_build_agent_llm_config_returns_explicit_settings -v
~~~

Expected: FAIL；新增 Settings 字段与 AgentLLMConfig 字段不存在，且默认尝试次数仍是 2。

- [ ] **Step 3: 实现 Settings、摘要和环境样例**

在 Settings 的 Agent LLM 区块替换/追加如下字段；Field 已在模块导入：

~~~python
    AGENT_LLM_TIMEOUT_SECONDS: int = 90
    AGENT_LLM_MAX_ATTEMPTS: int = 3
    AGENT_LLM_RETRY_BASE_SECONDS: float = Field(default=0.5, gt=0)
    AGENT_LLM_RETRY_MAX_DELAY_SECONDS: float = Field(default=2.0, gt=0)
    AGENT_LLM_RETRY_JITTER_SECONDS: float = Field(default=0.25, ge=0)
~~~

保留 AGENT_LLM_MAX_ATTEMPTS 在既有 validate_positive_int 字段列表；不要把 float 字段加入该列表。它们的 Field(gt=0) / Field(ge=0) 是唯一边界校验。

在 Settings.runtime_summary()["agent_llm"] 的 "max_attempts" 后加入：

~~~python
                "retry_base_seconds": self.AGENT_LLM_RETRY_BASE_SECONDS,
                "retry_max_delay_seconds": self.AGENT_LLM_RETRY_MAX_DELAY_SECONDS,
                "retry_jitter_seconds": self.AGENT_LLM_RETRY_JITTER_SECONDS,
~~~

在 _SETTINGS_FIELDS_IN_ENV_EXAMPLE 紧随 "AGENT_LLM_MAX_ATTEMPTS" 加入：

~~~python
        "AGENT_LLM_RETRY_BASE_SECONDS",
        "AGENT_LLM_RETRY_MAX_DELAY_SECONDS",
        "AGENT_LLM_RETRY_JITTER_SECONDS",
~~~

将 .env.example 的 Agent LLM 片段改为：

~~~dotenv
AGENT_LLM_TIMEOUT_SECONDS=90
AGENT_LLM_MAX_ATTEMPTS=3
AGENT_LLM_RETRY_BASE_SECONDS=0.5
AGENT_LLM_RETRY_MAX_DELAY_SECONDS=2.0
AGENT_LLM_RETRY_JITTER_SECONDS=0.25
~~~

- [ ] **Step 4: 扩展配置对象并完成映射**

将 AgentLLMConfig 中 retry 部分更新为：

~~~python
    timeout_seconds: float = 90.0
    max_attempts: int = 3
    retry_base_seconds: float = 0.5
    retry_max_delay_seconds: float = 2.0
    retry_jitter_seconds: float = 0.25
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS
~~~

在 build_agent_llm_config() 的现有 max_attempts= 后追加：

~~~python
        retry_base_seconds=float(cfg.AGENT_LLM_RETRY_BASE_SECONDS),
        retry_max_delay_seconds=float(cfg.AGENT_LLM_RETRY_MAX_DELAY_SECONDS),
        retry_jitter_seconds=float(cfg.AGENT_LLM_RETRY_JITTER_SECONDS),
~~~

同步 test_llm.py 的 _config() 默认 policy：

~~~python
        "max_attempts": 3,
        "retry_base_seconds": 0.5,
        "retry_max_delay_seconds": 2.0,
        "retry_jitter_seconds": 0.25,
~~~

- [ ] **Step 5: 运行配置绿灯**

Run:

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py -k "agent_llm or env_example" backend\tests\geo_monitoring\agents\test_llm.py::test_build_agent_llm_config_returns_explicit_settings -v
~~~

Expected: PASS；零 jitter 合法，其他非法边界被拒绝，.env.example 白名单一致，映射不丢失非默认值。

- [ ] **Step 6: 提交配置任务**

~~~powershell
git add backend/app/core/config.py backend/app/geo_monitoring/agents/llm.py backend/app/geo_monitoring/services/analysis.py backend/tests/test_config.py backend/tests/geo_monitoring/agents/test_llm.py .env.example
git commit -m "feat: 配置 Agent LLM 退避重试策略"
~~~

---

### Task 2: 退避、Retry-After 与脱敏诊断（TDD）

**Files:**

- Modify: backend/app/geo_monitoring/agents/llm.py:3-15、66-68、299-309、511-575、651-658
- Modify: backend/tests/geo_monitoring/agents/test_llm.py:5-24、72-113、158-181，并追加行为与日志用例

**Interfaces:**

- Consumes: Task 1 的三个 retry policy 字段。
- Produces: TransportRateLimitError(message, *, retry_after_seconds: float | None = None)；旧单参数调用不变。
- Produces: create_agent_llm_client(..., sleep: Callable[[float], Awaitable[None]] | None = None, random_uniform: Callable[[float, float], float] | None = None)，生产代码不传这两项，测试按需注入。
- Preserves: 重试耗尽仍抛 AgentLLMError(category=..., attempts=attempt)；失败审计中 attempts 的既有累计口径不变。

- [ ] **Step 1: 写重试节奏、限流和不重试的红灯测试**

补充模块 import：

~~~python
from app.geo_monitoring.agents.llm import (
    TransportNetworkError,
    TransportRateLimitError,
    TransportTimeoutError,
)
~~~

将 helper 改为支持 header：

~~~python
def _rate_limit_error(retry_after: str | None = None) -> RateLimitError:
    request = httpx.Request("POST", f"{BASE_URL}/chat/completions")
    headers = {} if retry_after is None else {"retry-after": retry_after}
    response = httpx.Response(429, request=request, headers=headers)
    return RateLimitError("rate limited", response=response, body=None)
~~~

添加无真实时间的测试依赖；既有 _client()、_failure_sink_client() 调用工厂时均传入它们：

~~~python
async def _no_sleep(_delay_seconds: float) -> None:
    return None


def _zero_jitter(_lower: float, _upper: float) -> float:
    return 0.0
~~~

~~~python
        sleep=_no_sleep,
        random_uniform=_zero_jitter,
~~~

追加以下测试，第一项同时证明下一次调用在可控 sleep 之后而非同一事件循环轮次中立即发起：

~~~python
def test_retry_waits_with_exponential_backoff_before_next_call():
    transport = FakeTransport(
        [
            TransportTimeoutError("connection reset"),
            TransportNetworkError("network reset"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []
    calls_at_sleep: list[int] = []
    jitters = iter([0.1, 0.2])

    async def record_sleep(delay_seconds: float) -> None:
        calls_at_sleep.append(len(transport.calls))
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=3),
        transport=transport,
        sleep=record_sleep,
        random_uniform=lambda _lower, _upper: next(jitters),
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 3
    assert calls_at_sleep == [1, 2]
    assert sleeps == pytest.approx([0.6, 1.2])
~~~

~~~python
@pytest.mark.parametrize(
    ("retry_after", "expected_delay"),
    [("3", 3.1), (None, 0.6), ("invalid", 0.6)],
)
def test_rate_limit_uses_usable_retry_after_then_jitter(retry_after, expected_delay):
    transport = FakeTransport(
        [
            _rate_limit_error(retry_after),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=record_sleep,
        random_uniform=lambda _lower, _upper: 0.1,
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert sleeps == pytest.approx([expected_delay])
~~~

~~~python
def test_provider_error_is_not_retried():
    transport = FakeTransport([RuntimeError("provider rejected request")])
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(),
        transport=transport,
        sleep=record_sleep,
        random_uniform=_zero_jitter,
    )

    with pytest.raises(AgentLLMError) as exc_info:
        asyncio.run(client.generate_structured(_request()))

    assert exc_info.value.category == AgentLLMErrorCategory.PROVIDER
    assert exc_info.value.attempts == 1
    assert len(transport.calls) == 1
    assert sleeps == []
~~~

将既有 test_timeout_retries_then_fails 改为三条 timeout 响应，并断言：

~~~python
    assert exc_info.value.category == AgentLLMErrorCategory.TIMEOUT
    assert exc_info.value.attempts == 3
    assert len(transport.calls) == 3
~~~

添加最终重试耗尽断言：

~~~python
def test_network_retry_exhaustion_preserves_category_and_actual_attempts():
    transport = FakeTransport([TransportNetworkError("reset")] * 3)
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(),
        transport=transport,
        sleep=record_sleep,
        random_uniform=_zero_jitter,
    )

    with pytest.raises(AgentLLMError) as exc_info:
        asyncio.run(client.generate_structured(_request()))

    assert exc_info.value.category == AgentLLMErrorCategory.NETWORK
    assert exc_info.value.attempts == 3
    assert len(transport.calls) == 3
    assert sleeps == pytest.approx([0.5, 1.0])
~~~

- [ ] **Step 2: 写 warning 字段和脱敏的红灯测试**

追加：

~~~python
def test_retry_warning_records_delay_and_exception_type_without_secret(caplog):
    transport = FakeTransport(
        [
            TransportNetworkError(f"connection failed for {API_KEY}"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=_no_sleep,
        random_uniform=lambda _lower, _upper: 0.125,
    )

    with caplog.at_level(logging.WARNING, logger="app.geo_monitoring.agents.llm"):
        asyncio.run(client.generate_structured(_request()))

    retries = [
        record
        for record in caplog.records
        if record.getMessage().startswith("agent llm retry scheduled")
    ]
    assert len(retries) == 1
    assert retries[0].attempt == 1
    assert retries[0].next_delay_ms == 625
    assert retries[0].exception_type == "TransportNetworkError"
    assert retries[0].exc_info is None
    assert API_KEY not in caplog.text
~~~

- [ ] **Step 3: 运行红灯**

Run:

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py -v
~~~

Expected: FAIL；工厂尚不接受测试依赖，客户端没有 sleep、公式、Retry-After 优先逻辑和新增日志字段。

- [ ] **Step 4: 实现可测试的 policy 基元**

在 llm.py import 区替换为：

~~~python
import asyncio
import json
import logging
import math
import random
from collections.abc import Awaitable, Callable
~~~

扩展传输限流异常，保持现有 DashScope 调用兼容：

~~~python
class TransportRateLimitError(Exception):
    """传输层限流，供 AgentLLMClient 重试。"""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)
~~~

在 AgentLLMClient.__init__() 的 keyword-only 参数中加入：

~~~python
        sleep: Callable[[float], Awaitable[None]] | None = None,
        random_uniform: Callable[[float, float], float] | None = None,
~~~

并在初始化末尾保存：

~~~python
        self._failure_sink = failure_sink
        self._sleep = sleep or asyncio.sleep
        self._random_uniform = random_uniform or random.uniform
~~~

在工厂函数加入同名 keyword-only 参数，并完整透传：

~~~python
def create_agent_llm_client(
    config: AgentLLMConfig,
    *,
    transport: ChatCompletionsTransport | None = None,
    failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    random_uniform: Callable[[float, float], float] | None = None,
) -> AgentLLMClient:
    """工厂方法：业务代码通过此函数获取客户端，不直接实例化 SDK。"""
    return AgentLLMClient(
        config,
        transport=transport,
        failure_sink=failure_sink,
        sleep=sleep,
        random_uniform=random_uniform,
    )
~~~

在 _call_with_retries() 前新增一个模块 helper 和一个实例方法：

~~~python
def _retry_after_seconds(error: Exception) -> float | None:
    raw_value: Any = None
    if isinstance(error, TransportRateLimitError):
        raw_value = error.retry_after_seconds
    elif isinstance(error, RateLimitError):
        response = getattr(error, "response", None)
        headers = getattr(response, "headers", None)
        if headers is not None:
            raw_value = headers.get("retry-after")
    if raw_value is None:
        return None
    try:
        seconds = float(raw_value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None
~~~

~~~python
def _retry_delay_seconds(
    self,
    *,
    attempt: int,
    error: Exception,
    category: AgentLLMErrorCategory,
) -> float:
    delay_before_jitter = min(
        self._config.retry_base_seconds * (2 ** (attempt - 1)),
        self._config.retry_max_delay_seconds,
    )
    if category == AgentLLMErrorCategory.RATE_LIMITED:
        retry_after = _retry_after_seconds(error)
        if retry_after is not None:
            delay_before_jitter = retry_after
    return delay_before_jitter + self._random_uniform(
        0.0,
        self._config.retry_jitter_seconds,
    )
~~~

- [ ] **Step 5: 在唯一重试出口等待并写脱敏日志**

保留当前 except 的错误分类。把异常分类之后、原有 warning 和最终 raise 所在的尾部替换为：

~~~python
        exception_type = type(last_error).__name__
        sanitized_message = sanitize_message(str(last_error), self._secrets)
        if attempt >= self._config.max_attempts:
            logger.warning(
                "agent llm retry exhausted request_id=%s attempt=%s category=%s "
                "exception_type=%s message=%s",
                request_id,
                attempt,
                category.value,
                exception_type,
                sanitized_message,
                extra={
                    "attempt": attempt,
                    "error_category": category.value,
                    "exception_type": exception_type,
                },
            )
            raise AgentLLMError(
                f"agent llm failed after {self._config.max_attempts} attempts "
                f"request_id={request_id}: {last_error}",
                category=category,
                secrets=self._secrets,
                attempts=attempt,
            ) from last_error

        next_delay_seconds = self._retry_delay_seconds(
            attempt=attempt,
            error=last_error,
            category=category,
        )
        next_delay_ms = round(next_delay_seconds * 1000)
        logger.warning(
            "agent llm retry scheduled request_id=%s attempt=%s category=%s "
            "exception_type=%s next_delay_ms=%s message=%s",
            request_id,
            attempt,
            category.value,
            exception_type,
            next_delay_ms,
            sanitized_message,
            extra={
                "attempt": attempt,
                "error_category": category.value,
                "exception_type": exception_type,
                "next_delay_ms": next_delay_ms,
            },
        )
        await self._sleep(next_delay_seconds)
~~~

同时把 provider 异常分支的 AgentLLMError(...) 补为 attempts=attempt。保留循环结束的防御性 raise，并为它保留 attempts=self._config.max_attempts。不得给 warning 加 exc_info=True，也不得重建 HTTP client、关闭 keep-alive 或改动 _map_dashscope_exception()；DashScope 没有可用 header 时自动回退指数公式。

- [ ] **Step 6: 运行 Agent LLM 绿灯**

Run:

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py -v
~~~

Expected: PASS；受控 sleep 依次得到 0.60s、1.20s；Retry-After: 3 得到 3.10s；无效 header 得到 0.60s；provider 只调用一次；最终分类与 attempts=3 正确，失败审计/repair 用例不回归。

- [ ] **Step 7: 提交重试行为**

~~~powershell
git add backend/app/geo_monitoring/agents/llm.py backend/tests/geo_monitoring/agents/test_llm.py
git commit -m "fix: 为 Agent LLM 添加退避重试与诊断日志"
~~~

---

### Task 3: Change-note、完整回归与索引验收

**Files:**

- Create: docs/change-notes/agent-llm-retry-backoff.md
- Verify: backend/tests/test_config.py、backend/tests/geo_monitoring/agents/、backend/tests/geo_monitoring/test_llm_call_log.py、backend/tests/geo_monitoring/

**Interfaces:**

- Consumes: Task 1 的配置和 Task 2 的运行行为。
- Produces: 部署方可用的配置说明；不产生新 API、数据库对象、迁移或页面契约。

- [ ] **Step 1: 写 change-note**

Create docs/change-notes/agent-llm-retry-backoff.md：

~~~markdown
# Agent LLM 可恢复传输错误退避重试

**日期：** 2026-08-10
**分支：** dev-feat/zzy-analyze_stage_LLM_invocation_failures
**接口：** 无 API 契约变化

## 变更摘要

分析阶段 Agent LLM 的 timeout、network、rate_limited 错误改由应用层进行有限重试。默认总调用次数由 2 次提升为 3 次；重试前采用指数退避加随机抖动。OpenAI SDK 继续使用 max_retries=0。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | ---: | --- |
| AGENT_LLM_MAX_ATTEMPTS | 3 | 单次调用总次数，包含首次。 |
| AGENT_LLM_RETRY_BASE_SECONDS | 0.5 | 首次重试前基础等待秒数，必须大于 0。 |
| AGENT_LLM_RETRY_MAX_DELAY_SECONDS | 2.0 | 指数退避上限，不含 jitter，必须大于 0。 |
| AGENT_LLM_RETRY_JITTER_SECONDS | 0.25 | 每次等待附加的均匀随机抖动上限；设为 0 可关闭抖动。 |

限流响应有有效数值型 Retry-After 时优先使用该秒数后再加 jitter；无 header 或 header 无效时回退指数公式。provider、解析、校验、认证和参数错误仍立即失败。

## 可观测性与影响范围

- 每次安排重试记录脱敏 warning，包含 attempt、next_delay_ms、exception_type；最终失败不输出完整堆栈、prompt、Authorization 或 API Key。
- geo_llm_call_log.attempts 继续记录实际总传输调用次数；表结构、失败审计、分析状态机和 partial_success 语义不变。
- 不新增 API、数据库迁移、页面或部署结构变更。部署方仅在需要覆盖默认值时更新已有 .env、Nacos 或进程环境变量。

## 验证

- backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\test_llm_call_log.py -v
- backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring -v
- git diff --check
~~~

- [ ] **Step 2: 运行专项与完整监测域回归**

Run:

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\test_llm_call_log.py -v
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring -v
~~~

Expected: PASS；不访问真实 LLM。将实际测试结果补入 change-note，不得把未执行命令写为已通过。

- [ ] **Step 3: 检查文档、敏感信息与 CodeGraph**

Run:

~~~powershell
git diff --check
rg -n -i 'sk-[A-Za-z0-9_-]{16,}|authorization\s*[:=]|api[_-]?key\s*[:=]\s*\S+' backend/app/core/config.py backend/app/geo_monitoring/agents/llm.py backend/app/geo_monitoring/services/analysis.py backend/tests/test_config.py backend/tests/geo_monitoring/agents/test_llm.py .env.example docs/change-notes/agent-llm-retry-backoff.md
codegraph status
codegraph sync
codegraph status
~~~

Expected: git diff --check 无问题；敏感信息检索只命中既有脱敏测试或配置键名，绝无真实凭证。若 linked worktree 的索引仍归属于其他工作树，单独报告该限制，不初始化、删除或手工修改索引，且不把索引告警当作测试失败。

- [ ] **Step 4: 审核范围并提交文档**

Run:

~~~powershell
git status --short
git diff -- docs/change-notes/agent-llm-retry-backoff.md
~~~

Expected: 仅含本任务的配置、客户端、测试、.env.example 与 change-note 改动。

~~~powershell
git add docs/change-notes/agent-llm-retry-backoff.md
git commit -m "docs: 记录 Agent LLM 退避重试配置与影响"
~~~

---

## Completion Criteria

- 默认总尝试次数为 3，0.5/2.0/0.25 配置、边界校验、环境样例及运行时安全摘要一致。
- 三类可恢复错误会在下一次调用前 await 延迟；有效 Retry-After 优先；provider 不重试。
- retry warning 具有 attempt、next_delay_ms、exception_type，且无密钥/堆栈泄漏；最终失败分类、AgentLLMError.attempts、失败审计 attempts 和 partial_success 语义保持不变。
- 专项和完整监测域回归按实际输出通过，git diff --check 通过；CodeGraph 已同步或其工作树限制已单独记录。
- change-note 已说明配置、行为、非影响范围和实际验证；没有总 API/原型文档改动，也没有数据库迁移。
