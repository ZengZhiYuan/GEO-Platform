# 分析阶段 LLM 失败调用日志实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 `geo_llm_call_log` 表与查询 API，在 `AgentLLMClient` 失败出口单点采集分析阶段 LLM 失败调用（渲染后 prompt + 原始响应截断 + 错误分类），支撑报错根因诊断。

**Architecture:** 在 `AgentLLMClient.generate_structured` 的两处失败出口（抛 `AgentLLMError` / 返回 `AgentLLMFailure`）统一组装 `LLMCallFailureRecord`，经注入式 `failure_sink` 回调持久化。生产环境 `resolve_agent_llm_client()` 默认注入 `DbLLMFailureSink`（独立短会话 upsert、写失败不抛），worker 无需改动。查询 API 沿用 `list_agent_executions` 模式（`get_run` 校验 + 分页 + 可选筛选）。

**Tech Stack:** Python 3.11+ / FastAPI / SQLAlchemy 2.0 / Alembic / pytest / Dramatiq worker

## Global Constraints

- 所有后端命令必须使用 `backend/.venv` 显式可执行文件（`backend/.venv/Scripts/python.exe` / `backend/.venv/Scripts/alembic.exe`），禁止系统 Python。
- 仓库文本与命令输出统一 UTF-8；Python 读写显式 `encoding="utf-8"`。
- 新表**不加外键**：`run_id` 仅普通索引列（spec §3 决策）。
- `error_category` CheckConstraint 集合固定为 `('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')`；`agent_llm_not_configured` 不进新表。
- 只记失败调用；成功（含 repair 成功）不采集；日志写入失败绝不抛出、不影响分析结果与状态机。
- 渲染后 prompt / 原始响应落库前必须截断（`LLM_FAILURE_LOG_MAX_CHARS`，默认 20000）并对 client secrets 做 `sanitize_message` 兜底。
- 监测侧 API 前缀 `/api/geo-monitoring`；分页 `data` 含 `items`/`total`/`page`/`page_size`。
- 迁移后必须 `alembic heads` 确认新 head 与 `alembic upgrade head --sql` 无报错。
- 不新增 `docs/` 下的重复规则文件；change-note 与总文档按 AGENTS.md「文档集成」执行。
- 生产路径不得回退 `*.test` URL、Fake LLM；测试默认 SQLite / Stub / Fake transport。

---

### Task 1: LLMCallLog ORM 模型与 Alembic 迁移 0036

**Files:**
- Modify: `backend/app/geo_monitoring/services/analysis.py`（在 `AgentExecution` 类后新增 `LLMCallLog`）
- Create: `backend/alembic/versions/20260807_0036-geo_monitoring_0036_llm_call_log.py`
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py`（新建，仅模型往返用例；后续任务复用此文件）

**Interfaces:**
- Produces: `LLMCallLog` ORM（`app.geo_monitoring.services.analysis.LLMCallLog`），列：`run_id`(BigInteger, 非空, 无外键)、`agent_code`(String(64))、`platform_code`(String(32), 可空)、`template_key`(String(64))、`request_id`(String(128))、`prompt_version`(String(50), 可空)、`error_category`(String(20))、`error_message`(Text, 可空)、`rendered_prompt`(Text, 可空)、`raw_response`(Text, 可空)、`repair_attempted`(Boolean, 默认 false)、`attempts`(Integer, 默认 1)、`prompt_tokens`/`completion_tokens`(Integer, 可空)、`started_at`/`finished_at`(DateTime, 可空)；唯一约束 `(run_id, request_id)` 名 `uq_geo_llm_call_log_run_request`，索引 `ix_geo_llm_call_log_run(run_id)`，CheckConstraint `ck_geo_llm_call_log_category`。

- [ ] **Step 1: 先写模型往返测试（红）**

在 `backend/tests/geo_monitoring/test_llm_call_log.py` 写入：

```python
"""geo_llm_call_log 模型与查询 API 测试。"""

from __future__ import annotations

from app.geo_monitoring.services.analysis import LLMCallLog


def test_llm_call_log_round_trip(session_factory):
    with session_factory() as db:
        log = LLMCallLog(
            run_id=1,
            agent_code="assess_risk",
            platform_code="qwen",
            template_key="assess_risk",
            request_id="run-1-qwen-assess_risk",
            prompt_version="1.0",
            error_category="timeout",
            error_message="agent llm failed after 2 attempts",
            rendered_prompt="system: ...",
            raw_response=None,
            repair_attempted=False,
            attempts=2,
        )
        db.add(log)
        db.commit()
        log_id = log.id

    with session_factory() as db:
        row = db.get(LLMCallLog, log_id)
        assert row.run_id == 1
        assert row.error_category == "timeout"
        assert row.attempts == 2
        assert row.rendered_prompt == "system: ..."
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py::test_llm_call_log_round_trip -v`
Expected: FAIL，`ImportError: cannot import name 'LLMCallLog'`

- [ ] **Step 3: 新增 ORM 模型**

在 [analysis.py:129](backend/app/geo_monitoring/services/analysis.py#L129)（`AgentExecution` 类定义之后）追加。同时把文件头 `from sqlalchemy import (...)` 增加 `Boolean, UniqueConstraint`：

```python
class LLMCallLog(BaseModel):
    __tablename__ = "geo_llm_call_log"
    __table_args__ = (
        CheckConstraint(
            "error_category IN "
            "('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')",
            name="ck_geo_llm_call_log_category",
        ),
        UniqueConstraint("run_id", "request_id", name="uq_geo_llm_call_log_run_request"),
        Index("ix_geo_llm_call_log_run", "run_id"),
    )

    # 按 spec：run_id 不加外键，仅普通索引列
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    agent_code: Mapped[str] = mapped_column(String(64), nullable=False)
    platform_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    template_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_category: Mapped[str] = mapped_column(String(20), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    rendered_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    repair_attempted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
```

- [ ] **Step 4: 新增 Alembic 迁移**

Create `backend/alembic/versions/20260807_0036-geo_monitoring_0036_llm_call_log.py`：

```python
"""Add geo_llm_call_log table for LLM failure diagnostics.

Revision ID: geo_monitoring_0036
Revises: geo_generate_0004
Create Date: 2026-08-07

spec 决策：run_id 不加外键（仅普通索引）；error_category 用 CheckConstraint。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0036"
down_revision = "geo_generate_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column(
            "is_deleted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "geo_llm_call_log",
        *_common_columns(),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("agent_code", sa.String(length=64), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=True),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=50), nullable=True),
        sa.Column("error_category", sa.String(length=20), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("rendered_prompt", sa.Text(), nullable=True),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column(
            "repair_attempted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "error_category IN "
            "('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')",
            name="ck_geo_llm_call_log_category",
        ),
        sa.UniqueConstraint("run_id", "request_id", name="uq_geo_llm_call_log_run_request"),
    )
    op.create_index("ix_geo_llm_call_log_run", "geo_llm_call_log", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_geo_llm_call_log_run", table_name="geo_llm_call_log")
    op.drop_table("geo_llm_call_log")
```

- [ ] **Step 5: 验证迁移与模型测试通过（绿）**

Run:
```
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
```
Expected: 输出包含 `geo_monitoring_0036 (head)`（不再显示 `geo_generate_0004 (head)`）。

Run:
```
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```
Expected: 无报错，SQL 输出包含 `CREATE TABLE geo_llm_call_log` 且**不含** `REFERENCES geo_monitor_run`（无外键）。

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`
Expected: PASS（1 passed）。

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/services/analysis.py backend/alembic/versions/20260807_0036-geo_monitoring_0036_llm_call_log.py backend/tests/geo_monitoring/test_llm_call_log.py
git commit -m "feat: 新增 geo_llm_call_log 表与迁移 0036（LLM 失败调用日志）"
```

---

### Task 2: llm.py 失败采集链路（TDD）

**Files:**
- Modify: `backend/app/geo_monitoring/agents/llm.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py:401-408`、`nodes.py:521-530`（classify / insights 两处 `AgentLLMRequest`）
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py:519-531`（source classifier）
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:462-480`（sentiment）
- Test: `backend/tests/geo_monitoring/agents/test_llm.py`、`backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py`

**Interfaces:**
- Consumes: 无（本任务自洽）
- Produces: `AgentLLMRequest.run_id: int` / `AgentLLMRequest.platform_code: str | None`（Task 3/4 依赖）；`LLMCallFailureRecord` dataclass；`AgentLLMClient(..., failure_sink: Callable[[LLMCallFailureRecord], None] | None = None)`；`create_agent_llm_client(config, *, transport=None, failure_sink=None)`；`AgentLLMError.attempts: int = 1`；`AgentLLMConfig.max_failure_log_chars: int = 20000`

- [ ] **Step 1: 更新既有测试 helper（机械改动，让新增必填字段先落地）**

[test_llm.py:98-107](backend/tests/geo_monitoring/agents/test_llm.py#L98-L107) 的 `_request` 增加默认值：

```python
def _request(**overrides: Any) -> AgentLLMRequest:
    defaults = {
        "template_key": "classify_recommendation",
        "variables": {"answer_text": "品牌表现不错，值得推荐。"},
        "output_schema": RecommendationIntentOutput,
        "agent_code": "classify_recommendation",
        "request_id": "req-agent-1",
        "run_id": 1,
        "platform_code": "qwen",
    }
    defaults.update(overrides)
    return AgentLLMRequest(**defaults)
```

[test_analysis_llm_degradation.py:178-184](backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py#L178-L184) 的 `AgentLLMRequest(...)` 增加 `run_id=1, platform_code="qwen"`。

- [ ] **Step 2: 写失败采集的失败测试（红）**

在 `backend/tests/geo_monitoring/agents/test_llm.py` 末尾追加。先在文件头 import 增加 `AgentLLMRequest` 构造所需的 `datetime`（若未引入）与 `app.core.timezone.now_store`：

```python
def _failure_sink_client(transport: FakeTransport, **config_overrides: Any) -> AgentLLMClient:
    sink: list[Any] = []

    class CapturingSink:
        def __init__(self, store: list[Any]) -> None:
            self._store = store

        def __call__(self, record: Any) -> None:
            self._store.append(record)

    client = create_agent_llm_client(
        _config(**config_overrides),
        transport=transport,
        failure_sink=CapturingSink(sink),
    )
    return client, sink


def test_success_call_does_not_emit_failure_sink():
    transport = FakeTransport([_completion('{"intent": "recommend", "confidence": 0.9, "evidence": "x"}')])
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMResult)
    assert sink == []


def test_parse_failure_emits_record_with_raw_response_and_repair():
    # 非法 JSON：首次解析失败，repair 也失败（transport 只有一条响应）
    transport = FakeTransport(["not-json-at-all"])
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)
    assert len(sink) == 1
    record = sink[0]
    assert record.run_id == 1
    assert record.platform_code == "qwen"
    assert record.agent_code == "classify_recommendation"
    assert record.request_id == "req-agent-1"
    assert record.error_category == "parse"
    assert record.raw_response == "not-json-at-all"
    assert record.repair_attempted is True
    assert record.rendered_prompt is not None
    assert "值得推荐" in record.rendered_prompt


def test_provider_error_emits_record_with_category_provider():
    transport = FakeTransport([RuntimeError("boom")])
    client, sink = _failure_sink_client(transport)

    import asyncio

    with pytest.raises(AgentLLMError):
        asyncio.run(client.generate_structured(_request()))
    assert len(sink) == 1
    record = sink[0]
    assert record.error_category == "provider"
    assert record.attempts == 1
    assert record.raw_response is None
    assert record.repair_attempted is False


def test_timeout_after_retries_emits_record_with_attempts():
    transport = FakeTransport([_timeout_error(), _timeout_error()])
    client, sink = _failure_sink_client(transport, max_attempts=2)

    import asyncio

    with pytest.raises(AgentLLMError):
        asyncio.run(client.generate_structured(_request()))
    assert len(sink) == 1
    assert sink[0].error_category == "timeout"
    assert sink[0].attempts == 2


def test_rendered_prompt_truncated_to_max_failure_log_chars():
    transport = FakeTransport(["not-json"])
    client, sink = _failure_sink_client(transport, max_failure_log_chars=50)

    import asyncio

    asyncio.run(client.generate_structured(_request(variables={"answer_text": "长" * 500})))
    assert len(sink) == 1
    assert len(sink[0].rendered_prompt) <= 50


def test_sink_exception_is_swallowed():
    def _broken_sink(_record: Any) -> None:
        raise RuntimeError("sink down")

    client = create_agent_llm_client(
        _config(),
        transport=FakeTransport(["not-json"]),
        failure_sink=_broken_sink,
    )

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)  # 日志故障不影响调用方结果
```

- [ ] **Step 3: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py -v`
Expected: FAIL——`TypeError: unexpected keyword argument 'failure_sink'` / `missing required argument: 'run_id'`。

- [ ] **Step 4: 实现 llm.py 采集链路**

4.1 `AgentLLMConfig` 增加 `max_failure_log_chars: int = 20000`。

4.2 `AgentLLMRequest` 增加字段（放在 `agent_code` 之后）：

```python
@dataclass(frozen=True)
class AgentLLMRequest:
    template_key: str
    variables: dict[str, Any]
    output_schema: type[BaseModel]
    agent_code: str
    request_id: str
    run_id: int
    platform_code: str | None = None
    extra_body: dict[str, Any] | None = None
```

4.3 `AgentLLMError` 增加 `attempts`：

```python
class AgentLLMError(Exception):
    def __init__(
        self,
        message: str,
        *,
        category: AgentLLMErrorCategory,
        secrets: tuple[str, ...] = (),
        attempts: int = 1,
    ) -> None:
        self.category = category
        self.attempts = attempts
        self._secrets = secrets
        super().__init__(sanitize_message(message, self._secrets))
```

`_call_with_retries` 内两处 `raise AgentLLMError(...)` 补 `attempts=attempt`（重试耗尽处 attempts 即 `max_attempts`；兜底 raise 补 `attempts=self._config.max_attempts`）。

4.4 新增失败记录 dataclass（`AgentLLMFailure` 之后）与分类映射：

```python
@dataclass(frozen=True)
class LLMCallFailureRecord:
    run_id: int
    agent_code: str
    platform_code: str | None
    template_key: str
    request_id: str
    prompt_version: str
    error_category: str
    error_message: str
    rendered_prompt: str | None
    raw_response: str | None
    repair_attempted: bool
    attempts: int
    prompt_tokens: int | None
    completion_tokens: int | None
    started_at: Any
    finished_at: Any


# AgentLLMFailure.error_code -> error_category（spec §5.2；agent_llm_not_configured 不进新表）
_AGENT_FAILURE_CATEGORY_MAP = {
    "timeout": "timeout",
    "rate_limited": "rate_limited",
    "network": "network",
    "provider": "provider",
    "provider_error": "provider",
    "parse_failed": "parse",
    "validation_failed": "validation",
}
```

4.5 `AgentLLMClient.__init__` 增加 `failure_sink`：

```python
class AgentLLMClient:
    def __init__(
        self,
        config: AgentLLMConfig,
        *,
        transport: ChatCompletionsTransport | None = None,
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    ) -> None:
        self._config = config
        self._transport = transport or build_agent_llm_transport(config)
        self._secrets = (config.api_key,)
        self._failure_sink = failure_sink
```

4.6 新增发射 helper（截断 + 脱敏 + sink 异常吞掉），并 import `now_store`：

```python
    def _emit_failure(
        self,
        request: AgentLLMRequest,
        *,
        system_prompt: str,
        user_prompt: str,
        prompt_version: str,
        category: str,
        error_message: str,
        raw_text: str | None,
        repair_attempted: bool,
        attempts: int,
        started_at: Any,
        finished_at: Any,
    ) -> None:
        if self._failure_sink is None:
            return
        try:
            rendered = _truncate_text(
                system_prompt + "\n\n" + user_prompt,
                self._config.max_failure_log_chars,
            )[0]
            self._failure_sink(
                LLMCallFailureRecord(
                    run_id=request.run_id,
                    agent_code=request.agent_code,
                    platform_code=request.platform_code,
                    template_key=request.template_key,
                    request_id=request.request_id,
                    prompt_version=prompt_version,
                    error_category=category,
                    error_message=sanitize_message(error_message, self._secrets),
                    rendered_prompt=sanitize_message(rendered, self._secrets),
                    raw_response=(
                        sanitize_message(
                            _truncate_text(raw_text, self._config.max_failure_log_chars)[0],
                            self._secrets,
                        )
                        if raw_text
                        else None
                    ),
                    repair_attempted=repair_attempted,
                    attempts=attempts,
                    prompt_tokens=None,
                    completion_tokens=None,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "agent llm failure sink error request_id=%s",
                request.request_id,
                exc_info=True,
            )
```

4.7 `generate_structured` 接入两个失败出口（改造后方法主体）：

```python
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        prepared = self._prepare_input(request)
        system_prompt, user_prompt, prompt_version = render_prompt(
            request.template_key,
            prepared["render_variables"],
        )
        input_metadata = self._build_input_metadata(request, prepared, prompt_version)
        self._log_request(
            request=request,
            input_metadata=input_metadata,
            user_prompt=user_prompt,
        )
        started_at = now_store()
        try:
            completion = await self._call_with_retries(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                request_id=request.request_id,
                extra_body=request.extra_body,
            )
        except AgentLLMError as exc:
            self._emit_failure(
                request,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                prompt_version=prompt_version,
                category=exc.category.value,
                error_message=str(exc),
                raw_text=None,
                repair_attempted=False,
                attempts=exc.attempts,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise

        raw_text = _extract_content(completion)
        parsed, failure = await self._parse_or_repair(
            raw_text=raw_text,
            output_schema=request.output_schema,
            request_id=request.request_id,
        )
        if failure is not None:
            self._emit_failure(
                request,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                prompt_version=prompt_version,
                category=_AGENT_FAILURE_CATEGORY_MAP.get(
                    failure["error_code"], "provider"
                ),
                error_message=failure["error_message"],
                raw_text=raw_text,
                repair_attempted=failure["repair_attempted"],
                attempts=1,
                started_at=started_at,
                finished_at=now_store(),
            )
            return AgentLLMFailure(
                error_code=failure["error_code"],
                error_message=failure["error_message"],
                prompt_version=prompt_version,
                input_metadata=input_metadata,
                raw_text=raw_text,
                repair_attempted=failure["repair_attempted"],
            )
        ...
```

4.8 `create_agent_llm_client` 透传 `failure_sink`：

```python
def create_agent_llm_client(
    config: AgentLLMConfig,
    *,
    transport: ChatCompletionsTransport | None = None,
    failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
) -> AgentLLMClient:
    return AgentLLMClient(config, transport=transport, failure_sink=failure_sink)
```

- [ ] **Step 5: 更新 4 个调用点传参**

- [nodes.py:401-408](backend/app/geo_monitoring/agents/nodes.py#L401-L408)（classify）与 [nodes.py:521-530](backend/app/geo_monitoring/agents/nodes.py#L521-L530)（insights）的 `AgentLLMRequest(...)` 增加 `run_id=state["run_id"], platform_code=platform_code`。
- [domain_source_types.py:519-531](backend/app/geo_monitoring/services/domain_source_types.py#L519-L531) 的 `AgentLLMRequest(...)` 增加 `run_id=run_id, platform_code=None`。
- [brand_sentiment.py:462-480](backend/app/geo_monitoring/services/brand_sentiment.py#L462-L480) 的 `AgentLLMRequest(...)` 增加 `run_id=run_id, platform_code=job.platform_code`。

（`llm.py` 文件头 `from collections.abc import Callable` 若缺失则补上；`from app.core.timezone import now_store` 新增 import。）

- [ ] **Step 6: 运行测试确认全绿**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_llm.py backend\tests\geo_monitoring\agents\test_analysis_llm_degradation.py -v`
Expected: PASS（含 6 个新增用例）。

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\services\test_domain_source_types.py backend\tests\geo_monitoring\test_brand_sentiment_api.py -v`
Expected: 调用点相关测试 PASS，无回归。

- [ ] **Step 7: 提交**

```bash
git add backend/app/geo_monitoring/agents/llm.py backend/app/geo_monitoring/agents/nodes.py backend/app/geo_monitoring/services/domain_source_types.py backend/app/geo_monitoring/services/brand_sentiment.py backend/tests/geo_monitoring/agents/test_llm.py backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py
git commit -m "feat: AgentLLMClient 失败出口采集 LLM 失败调用（prompt/原始响应/错误分类）"
```

---

### Task 3: 配置、DbLLMFailureSink 与接线（TDD）

**Files:**
- Modify: `backend/app/core/config.py`（新增 2 个配置项 + positive-int 校验清单）
- Modify: `backend/app/geo_monitoring/services/analysis.py`（`DbLLMFailureSink`、`build_agent_llm_config`/`resolve_agent_llm_client` 接线）
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py`（追加 sink 与接线用例）

**Interfaces:**
- Consumes: Task 1 的 `LLMCallLog`；Task 2 的 `LLMCallFailureRecord` / `create_agent_llm_client(failure_sink=...)`
- Produces: `DbLLMFailureSink(session_factory: Callable[[], Session] | None = None)`（可调用对象 `(LLMCallFailureRecord) -> None`，独立短会话 upsert、写失败不抛）；`resolve_agent_llm_client(settings=None)` 默认在 `LLM_FAILURE_LOG_ENABLED` 时注入 sink——**worker `analyze_run` 无需改动**

- [ ] **Step 1: 写 sink 与接线测试（红）**

在 `backend/tests/geo_monitoring/test_llm_call_log.py` 追加：

```python
from datetime import datetime

import pytest

from app.core.config import Settings
from app.geo_monitoring.agents.llm import LLMCallFailureRecord
from app.geo_monitoring.services import analysis as analysis_module
from app.geo_monitoring.services.analysis import DbLLMFailureSink, LLMCallLog
from tests.test_config import make_settings


def test_db_sink_inserts_then_upserts_same_request_id(session_factory):
    sink = DbLLMFailureSink(session_factory)
    record = LLMCallFailureRecord(
        run_id=7,
        agent_code="assess_risk",
        platform_code="qwen",
        template_key="assess_risk",
        request_id="run-7-qwen-assess_risk",
        prompt_version="1.0",
        error_category="timeout",
        error_message="agent llm failed after 2 attempts",
        rendered_prompt="system prompt",
        raw_response=None,
        repair_attempted=False,
        attempts=2,
        prompt_tokens=None,
        completion_tokens=None,
        started_at=datetime(2026, 8, 7, 10, 0, 0),
        finished_at=datetime(2026, 8, 7, 10, 0, 1),
    )
    sink(record)
    with session_factory() as db:
        from sqlalchemy import func, select

        assert (
            db.scalar(
                select(func.count()).select_from(LLMCallLog).where(LLMCallLog.run_id == 7)
            )
            == 1
        )

    sink(record)  # 同 request_id 再次失败：upsert 覆盖，不新增行
    with session_factory() as db:
        from sqlalchemy import func, select

        assert (
            db.scalar(
                select(func.count()).select_from(LLMCallLog).where(LLMCallLog.run_id == 7)
            )
            == 1
        )


def test_db_sink_swallows_write_errors(session_factory):
    def _broken_factory():
        raise RuntimeError("db down")

    sink = DbLLMFailureSink(_broken_factory)
    record = LLMCallFailureRecord(
        run_id=1,
        agent_code="assess_risk",
        platform_code=None,
        template_key="assess_risk",
        request_id="r1",
        prompt_version="1.0",
        error_category="provider",
        error_message="boom",
        rendered_prompt=None,
        raw_response=None,
        repair_attempted=False,
        attempts=1,
        prompt_tokens=None,
        completion_tokens=None,
        started_at=datetime(2026, 8, 7, 10, 0, 0),
        finished_at=datetime(2026, 8, 7, 10, 0, 1),
    )
    sink(record)  # 不抛异常


def test_resolve_agent_llm_client_wires_sink_when_enabled(monkeypatch):
    captured: dict = {}

    def _fake_create(config, *, transport=None, failure_sink=None):
        captured["failure_sink"] = failure_sink
        return object()

    monkeypatch.setattr(analysis_module, "create_agent_llm_client", _fake_create)
    monkeypatch.setattr(analysis_module, "build_agent_llm_config", lambda s: object())

    settings = make_settings(LLM_FAILURE_LOG_ENABLED=True)
    analysis_module.resolve_agent_llm_client(settings)
    assert captured["failure_sink"] is not None

    captured.clear()
    settings = make_settings(LLM_FAILURE_LOG_ENABLED=False)
    analysis_module.resolve_agent_llm_client(settings)
    assert captured["failure_sink"] is None
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`
Expected: FAIL——`ImportError: cannot import name 'DbLLMFailureSink'` / `Settings` 缺少 `LLM_FAILURE_LOG_ENABLED`。

- [ ] **Step 3: 新增配置项**

在 [config.py:311-323](backend/app/core/config.py#L311-L323) 的 `AGENT_LLM_*` 附近新增：

```python
    # 分析阶段 LLM 失败调用日志（geo_llm_call_log）
    LLM_FAILURE_LOG_ENABLED: bool = True
    LLM_FAILURE_LOG_MAX_CHARS: int = 20000
```

并把 `LLM_FAILURE_LOG_MAX_CHARS` 加入 [config.py:545-572](backend/app/core/config.py#L545-L572) 的 `validate_positive_int` 字段清单。

- [ ] **Step 4: 实现 DbLLMFailureSink 并接线**

4.1 [analysis.py](backend/app/geo_monitoring/services/analysis.py) 文件头 import 增加 `from collections.abc import Callable`、`import logging` 与 `logger = logging.getLogger(__name__)`（若已有则跳过）。

4.2 `build_agent_llm_config` 返回的 `AgentLLMConfig(...)` 增加 `max_failure_log_chars=cfg.LLM_FAILURE_LOG_MAX_CHARS`。

4.3 新增 sink（放在 `LLMCallLog` 模型之后）：

```python
class DbLLMFailureSink:
    """把 LLM 失败调用记录写入 geo_llm_call_log（独立短会话、失败不抛）。"""

    def __init__(
        self, session_factory: Callable[[], Session] | None = None
    ) -> None:
        self._session_factory = session_factory or SessionLocal

    def __call__(self, record: LLMCallFailureRecord) -> None:
        try:
            db = self._session_factory()
            try:
                existing = db.execute(
                    select(LLMCallLog).where(
                        LLMCallLog.run_id == record.run_id,
                        LLMCallLog.request_id == record.request_id,
                        LLMCallLog.is_deleted.is_(False),
                    )
                ).scalar_one_or_none()
                if existing is None:
                    db.add(LLMCallLog(**asdict(record)))
                else:
                    for key, value in asdict(record).items():
                        setattr(existing, key, value)
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            logger.warning(
                "llm failure log write failed run_id=%s request_id=%s",
                record.run_id,
                record.request_id,
                exc_info=True,
            )
```

（`from app.core.database import SessionLocal` 若 analysis.py 未引入则补上；`asdict` 已在文件头导入。）

4.4 `resolve_agent_llm_client` 接线（配置缺失分支之后、`create_agent_llm_client` 调用改为）：

```python
    sink: Callable[[LLMCallFailureRecord], None] | None = None
    if cfg.LLM_FAILURE_LOG_ENABLED:
        sink = DbLLMFailureSink()
    return create_agent_llm_client(build_agent_llm_config(settings), failure_sink=sink)
```

注意 `cfg` 分支：`settings is None` 时 `cfg = get_settings()`，否则 `cfg = settings`——`build_agent_llm_config(settings)` 与 `cfg.LLM_FAILURE_LOG_ENABLED` 使用同一来源。

- [ ] **Step 5: 端到端测试（失败 transport 走通 run_analysis 落表）**

在 `backend/tests/geo_monitoring/test_llm_call_log.py` 追加：

```python
import httpx
from openai import APITimeoutError

from app.geo_monitoring.agents.llm import create_agent_llm_client
from app.geo_monitoring.services.analysis import (
    DbLLMFailureSink,
    build_agent_llm_config,
    run_analysis,
)
from tests.geo_monitoring.agents.test_graph import _seed_run


class FailingTransport:
    async def create_chat_completion(self, **kwargs):
        request = httpx.Request("POST", "http://llm.test/chat/completions")
        raise APITimeoutError(request)


def test_run_analysis_with_failing_llm_writes_llm_call_log(session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]

    settings = make_settings(
        AGENT_LLM_BASE_URL="https://llm.test/v1",
        AGENT_LLM_API_KEY="sk-test-key",
        AGENT_LLM_MODEL="test-model",
        LLM_FAILURE_LOG_ENABLED=True,
    )
    client = create_agent_llm_client(
        build_agent_llm_config(settings),
        transport=FailingTransport(),
        failure_sink=DbLLMFailureSink(session_factory),
    )
    with session_factory() as db:
        result = run_analysis(db, run_id, llm_client=client)

    assert result["analysis_status"] == "partial_success"
    with session_factory() as db:
        from sqlalchemy import select

        rows = db.scalars(
            select(LLMCallLog).where(LLMCallLog.run_id == run_id)
        ).all()
        assert rows
        assert all(row.error_category == "timeout" for row in rows)
        assert any(row.agent_code == "source_domain_classifier" for row in rows)
```

（说明：`resolve_agent_llm_client` 不接收 `failure_sink` 参数（接线在函数内部默认完成），端到端用例直接构造 client：`create_agent_llm_client(build_agent_llm_config(settings), transport=FailingTransport(), failure_sink=DbLLMFailureSink(session_factory))`；`make_settings` 必须显式提供 `AGENT_LLM_*`，否则 `build_agent_llm_config` 抛 `BusinessException`；`create_agent_llm_client` 来自 `app.geo_monitoring.agents.llm`，`build_agent_llm_config`/`DbLLMFailureSink`/`run_analysis` 来自 `app.geo_monitoring.services.analysis`；FailingTransport 直接抛 `APITimeoutError`，`_call_with_retries` 重试耗尽后 `AgentLLMError` 先触发 sink 再抛出，`_safe_generate_structured`/source classifier 捕获后降级，最终 `partial_success`。）

- [ ] **Step 6: 运行测试确认全绿**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`
Expected: PASS（模型 1 个 + sink/接线 3 个 + 端到端 1 个）。

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\test_analysis_api.py -v`
Expected: 无回归。

- [ ] **Step 7: 提交**

```bash
git add backend/app/core/config.py backend/app/geo_monitoring/services/analysis.py backend/tests/geo_monitoring/test_llm_call_log.py
git commit -m "feat: DbLLMFailureSink 持久化 LLM 失败日志并在 resolve_agent_llm_client 默认接线"
```

---

### Task 4: 查询 API（TDD）

**Files:**
- Modify: `backend/app/geo_monitoring/api/analysis.py`（`_llm_call_log_payload` + `list_llm_call_logs`）
- Test: `backend/tests/geo_monitoring/test_llm_call_log.py`（追加 API 用例）

**Interfaces:**
- Consumes: Task 1 的 `LLMCallLog`；`get_run`、`paginate`（api/analysis.py 已导入）
- Produces: `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`（分页 + `platform_code`/`agent_code`/`error_category` 筛选）

- [ ] **Step 1: 写 API 测试（红）**

在 `backend/tests/geo_monitoring/test_llm_call_log.py` 追加：

```python
from datetime import datetime

from app.geo_monitoring.services.analysis import LLMCallLog


def _seed_log_rows(session_factory, run_id: int) -> None:
    with session_factory() as db:
        for i, (agent, category) in enumerate(
            [
                ("assess_risk", "timeout"),
                ("generate_insights", "parse"),
                ("classify_recommendation", "provider"),
            ],
            start=1,
        ):
            db.add(
                LLMCallLog(
                    run_id=run_id,
                    agent_code=agent,
                    platform_code="qwen",
                    template_key=agent,
                    request_id=f"req-{i}",
                    prompt_version="1.0",
                    error_category=category,
                    error_message=f"err-{category}",
                    rendered_prompt=f"prompt-{i}",
                    raw_response=f"raw-{i}",
                    repair_attempted=False,
                    attempts=1,
                    started_at=datetime(2026, 8, 7, 10, 0, 0),
                    finished_at=datetime(2026, 8, 7, 10, 0, 1),
                )
            )
        db.commit()


def test_list_llm_call_logs_paginates_and_filters(client, session_factory):
    from tests.geo_monitoring.agents.test_graph import _seed_run

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
    _seed_log_rows(session_factory, run_id)

    response = client.get(
        f"/api/geo-monitoring/runs/{run_id}/llm-call-logs",
        params={"agent_code": "assess_risk"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert item["agent_code"] == "assess_risk"
    assert item["error_category"] == "timeout"
    assert item["rendered_prompt"] == "prompt-1"
    assert item["raw_response"] == "raw-1"
    assert item["started_at"].startswith("2026-08-07")

    response = client.get(
        f"/api/geo-monitoring/runs/{run_id}/llm-call-logs",
        params={"error_category": "parse", "page_size": 1},
    )
    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["items"][0]["agent_code"] == "generate_insights"


def test_list_llm_call_logs_404_for_missing_run(client):
    response = client.get("/api/geo-monitoring/runs/999999/llm-call-logs")
    assert response.status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`
Expected: FAIL——`404 Not Found`（端点未注册，路由不存在）。

- [ ] **Step 3: 实现端点**

在 [api/analysis.py:183](backend/app/geo_monitoring/api/analysis.py#L183)（`list_agent_executions` 之后）追加。import 增加 `LLMCallLog`：

```python
def _llm_call_log_payload(row: LLMCallLog) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "platform_code": row.platform_code,
        "agent_code": row.agent_code,
        "template_key": row.template_key,
        "request_id": row.request_id,
        "prompt_version": row.prompt_version,
        "error_category": row.error_category,
        "error_message": row.error_message,
        "rendered_prompt": row.rendered_prompt,
        "raw_response": row.raw_response,
        "repair_attempted": row.repair_attempted,
        "attempts": row.attempts,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.get(
    "/runs/{run_id}/llm-call-logs",
    summary="分页查询 LLM 失败调用日志",
)
def list_llm_call_logs(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    platform_code: str | None = Query(None, max_length=32),
    agent_code: str | None = Query(None, max_length=64),
    error_category: str | None = Query(None, max_length=20),
    db: Session = Depends(get_db),
) -> dict:
    get_run(db, run_id)
    conditions = [
        LLMCallLog.run_id == run_id,
        LLMCallLog.is_deleted.is_(False),
    ]
    if platform_code:
        conditions.append(LLMCallLog.platform_code == platform_code)
    if agent_code:
        conditions.append(LLMCallLog.agent_code == agent_code)
    if error_category:
        conditions.append(LLMCallLog.error_category == error_category)

    total = (
        db.scalar(select(func.count()).select_from(LLMCallLog).where(*conditions))
        or 0
    )
    items = list(
        db.execute(
            select(LLMCallLog)
            .where(*conditions)
            .order_by(LLMCallLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    data = [_llm_call_log_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)
```

（analysis.py 的 import 增加 `LLMCallLog`；`analysis_router` 已在 [api/__init__.py:9](backend/app/geo_monitoring/api/__init__.py#L9) 注册，无需改动 `__init__.py`。）

- [ ] **Step 4: 运行测试确认全绿**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_llm_call_log.py -v`
Expected: PASS（API 2 个用例通过）。

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/api/analysis.py backend/tests/geo_monitoring/test_llm_call_log.py
git commit -m "feat: 新增 GET /runs/{run_id}/llm-call-logs 查询 LLM 失败调用日志"
```

---

### Task 5: 文档、change-note 与收尾验证

**Files:**
- Create: `docs/change-notes/llm-failure-log.md`
- Modify: `docs/API接口文档.md`（新增小节）、`docs/geo-monitor/分析任务生命周期说明.md`（Agent 审计小节补充）、`.env.example`（新增 2 个配置项）
- 运行：专项回归 + CodeGraph 同步

**Interfaces:**
- Consumes: Task 1-4 已合入代码

- [ ] **Step 1: 写 change-note**

Create `docs/change-notes/llm-failure-log.md`，内容要点（参照同目录既有 change-note 格式）：

- 背景：分析阶段 LLM 报错导致 partial_success 时缺少输入输出证据，无法定位根因；
- 契约变化：新增表 `geo_llm_call_log`（无外键，唯一键 `(run_id, request_id)`）；新增 `GET /api/geo-monitoring/runs/{run_id}/llm-call-logs`（分页 + platform_code/agent_code/error_category 筛选）；`AgentLLMRequest` 新增 `run_id`/`platform_code` 必填字段；`AgentLLMClient`/`create_agent_llm_client` 新增可选 `failure_sink`；
- 行为：只记录失败 LLM 调用；成功（含 repair 成功）不记录；`agent_llm_not_configured` 不进表；日志写失败不影响分析状态机；同 run 重跑同 request_id 只保留最新一次；
- 配置：`LLM_FAILURE_LOG_ENABLED`（默认 true）、`LLM_FAILURE_LOG_MAX_CHARS`（默认 20000）；
- 测试：单测 + 端到端 + API 用例清单与结果；
- 生命周期/README/部署影响：无部署结构变更；新表随迁移自动创建；脱敏说明（error_message 复用既有 sanitize；prompt/响应对 secrets 兜底 sanitize）。

- [ ] **Step 2: 同步总文档与 .env.example**

- `docs/API接口文档.md`：在「14.3 分页查询 Agent 执行审计」之后新增「14.4 分页查询 LLM 失败调用日志」，路径 `/api/geo-monitoring/runs/{run_id}/llm-call-logs`，参数与响应字段完整列出（含 `rendered_prompt`、`raw_response`、`error_category`、`repair_attempted`、`attempts`）；
- `docs/geo-monitor/分析任务生命周期说明.md`：在 Agent 审计相关小节补充 `geo_llm_call_log` 说明（失败调用详情、查询入口、脱敏规则）；
- `.env.example`：在 `AGENT_LLM_MAX_ATTEMPTS=2`（第 126 行）之后新增：

```
LLM_FAILURE_LOG_ENABLED=true
LLM_FAILURE_LOG_MAX_CHARS=20000
```

- [ ] **Step 3: 专项回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents backend\tests\geo_monitoring\test_llm_call_log.py backend\tests\geo_monitoring\test_analysis_api.py backend\tests\geo_monitoring\services\test_domain_source_types.py -v`
Expected: PASS。

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring`（完整监测域回归）
Expected: PASS。

- [ ] **Step 4: 文档检查与 CodeGraph 同步**

- `git diff --check` 无 whitespace 错误；
- `git status` 与最终 diff 无无关改动、无敏感信息（检查 `grep -riE "sk-[A-Za-z0-9_-]{16,}|api[_-]?key\s*[:=]\s*\S+"` 于改动文件）；
- `codegraph status` → `codegraph sync` → `codegraph status`（索引同步成功；失败单独报告不推翻已通过测试）。

- [ ] **Step 5: 提交**

```bash
git add docs/change-notes/llm-failure-log.md docs/API接口文档.md docs/geo-monitor/分析任务生命周期说明.md .env.example
git commit -m "docs: LLM 失败调用日志 change-note、API 文档与 .env.example 同步"
```

---

## 完成标准

- 5 个任务全部完成并提交；`alembic heads` 显示 `geo_monitoring_0036 (head)`；
- 专项与回归测试全绿，按实际输出汇报；
- change-note、API 文档、生命周期文档、`.env.example` 齐全；
- 无敏感信息入库；CodeGraph 已同步。
