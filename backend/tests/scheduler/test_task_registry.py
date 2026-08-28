"""Task 3：受控任务注册表与保守 Broker 投递分类测试。

覆盖：task_type 白名单、作用域/触发类型限制、payload extra="forbid" 与递归敏感键拒绝、
payload 转换为不可变已验证模型、重复注册拒绝、details 脱敏限长、
Broker 明确拒绝与投递结果未知的保守分类。
"""

import json
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest
from dramatiq.errors import ActorNotFound, BrokerConnectionError, QueueNotFound
from pydantic import BaseModel, ConfigDict, ValidationError

from app.scheduler.dispatch import (
    BrokerDispatchOutcomeUnknown,
    BrokerDispatchRejected,
    dispatch_actor_message,
)
from app.scheduler.trigger import ScheduleConfigView
from app.scheduler.task_registry import (
    EmptyPayload,
    InvalidTaskDefinition,
    InvalidTaskDefinitionUse,
    InvalidTaskPayload,
    ScheduleExecutionResult,
    TaskDefinition,
    TaskRegistry,
    UnknownTaskType,
    sanitize_schedule_details,
)


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def global_cron_view(task_type="empty_task", task_payload=None) -> ScheduleConfigView:
    base = dict(
        id=3,
        code="sys.check",
        name="check",
        task_class="system",
        task_type=task_type,
        scope_type="global",
        scope_id=None,
        managed_by="platform",
        trigger_type="cron",
        cron_expr="0 9 * * *",
        interval_seconds=None,
        timezone="Asia/Shanghai",
        anchor_at=None,
        task_payload=task_payload or {},
        enabled=True,
        misfire_policy="fire_once",
    )
    return ScheduleConfigView(**base)


def project_cron_view(task_type="monitor_run", task_payload=None) -> ScheduleConfigView:
    base = dict(
        id=1,
        code=None,
        name="daily",
        task_class="business",
        task_type=task_type,
        scope_type="project",
        scope_id=7,
        managed_by="project",
        trigger_type="cron",
        cron_expr="0 9 * * *",
        interval_seconds=None,
        timezone="Asia/Shanghai",
        anchor_at=None,
        task_payload=task_payload or {},
        enabled=True,
        misfire_policy="fire_once",
    )
    return ScheduleConfigView(**base)


def interval_global_view(task_type="interval_global") -> ScheduleConfigView:
    return ScheduleConfigView(
        id=4,
        code="skeleton.reconciliation",
        name="reconcile",
        task_class="system",
        task_type=task_type,
        scope_type="global",
        scope_id=None,
        managed_by="platform",
        trigger_type="interval",
        cron_expr=None,
        interval_seconds=60,
        timezone=None,
        anchor_at=utc(2026, 8, 26),
        task_payload={},
        enabled=True,
        misfire_policy="fire_once",
    )


def noop_handler(context, *, session_factory=None):
    return ScheduleExecutionResult(status="success")


def empty_definition(task_type="empty_task") -> TaskDefinition:
    return TaskDefinition(
        task_type=task_type,
        allowed_scopes={"global"},
        allowed_trigger_types={"cron"},
        payload_model=EmptyPayload,
        execute=noop_handler,
        retry_failed_slot=False,
        failed_slot_retry_window_seconds=None,
        retryable_error_codes=set(),
    )


def interval_global_definition() -> TaskDefinition:
    return TaskDefinition(
        task_type="interval_global",
        allowed_scopes={"global"},
        allowed_trigger_types={"interval"},
        payload_model=EmptyPayload,
        execute=noop_handler,
        retry_failed_slot=False,
        failed_slot_retry_window_seconds=None,
        retryable_error_codes=set(),
    )


def registry_with_empty_task() -> TaskRegistry:
    registry = TaskRegistry()
    registry.register(empty_definition())
    return registry


def registry_with_interval_global_task() -> TaskRegistry:
    registry = TaskRegistry()
    registry.register(interval_global_definition())
    return registry


class _NestedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nested: dict[str, object]


def _register(registry: TaskRegistry, definition: TaskDefinition) -> None:
    registry.register(definition)


# ---------- 注册表：task_type 白名单与定义限制 ----------


def test_registry_rejects_unknown_task_type():
    registry = TaskRegistry()
    with pytest.raises(UnknownTaskType):
        registry.resolve_and_validate(global_cron_view(task_type="os.system"))


def test_definition_restricts_scope_and_trigger():
    registry = registry_with_interval_global_task()
    with pytest.raises(InvalidTaskDefinitionUse):
        registry.resolve_and_validate(project_cron_view(task_type="interval_global"))
    with pytest.raises(InvalidTaskDefinitionUse):
        registry.resolve_and_validate(global_cron_view(task_type="interval_global"))


def test_registry_rejects_duplicate_task_type():
    registry = registry_with_empty_task()
    with pytest.raises(InvalidTaskDefinition):
        _register(registry, empty_definition())


class _LoosePayload(BaseModel):
    model_config = ConfigDict(extra="allow")


def test_registry_rejects_payload_model_without_extra_forbid():
    registry = TaskRegistry()
    loose = TaskDefinition(
        task_type="loose_task",
        allowed_scopes={"global"},
        allowed_trigger_types={"cron"},
        payload_model=_LoosePayload,
        execute=noop_handler,
        retry_failed_slot=False,
        failed_slot_retry_window_seconds=None,
        retryable_error_codes=set(),
    )
    with pytest.raises(InvalidTaskDefinition):
        _register(registry, loose)


def test_definition_is_immutable_and_collections_become_frozenset():
    definition = interval_global_definition()
    assert isinstance(definition.allowed_scopes, frozenset)
    assert isinstance(definition.allowed_trigger_types, frozenset)
    assert isinstance(definition.retryable_error_codes, frozenset)
    with pytest.raises(FrozenInstanceError):
        definition.task_type = "other"  # type: ignore[misc]


# ---------- 注册表：payload 校验与敏感键拒绝 ----------


def test_payload_rejects_extra_and_recursive_sensitive_keys():
    registry = registry_with_empty_task()
    with pytest.raises(InvalidTaskPayload):
        registry.resolve_and_validate(
            global_cron_view(task_payload={"nested": {"api_key": "x"}})
        )


def test_payload_rejects_undeclared_extra_keys():
    registry = registry_with_empty_task()
    with pytest.raises(InvalidTaskPayload):
        registry.resolve_and_validate(global_cron_view(task_payload={"extra": 1}))


def test_empty_payload_resolves_to_immutable_validated_model():
    registry = registry_with_empty_task()
    resolved = registry.resolve_and_validate(global_cron_view(task_payload={}))
    assert isinstance(resolved.payload, EmptyPayload)
    assert isinstance(resolved.definition, TaskDefinition)
    with pytest.raises(ValidationError):
        resolved.payload.whatever = 1  # type: ignore[misc]


def test_recursive_sensitive_key_rejected_even_when_model_allows_dict():
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="nested_task",
            allowed_scopes={"global"},
            allowed_trigger_types={"cron"},
            payload_model=_NestedPayload,
            execute=noop_handler,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=set(),
        )
    )
    with pytest.raises(InvalidTaskPayload, match="api_key"):
        registry.resolve_and_validate(
            global_cron_view(
                task_type="nested_task", task_payload={"nested": {"api_key": "x"}}
            )
        )
    resolved = registry.resolve_and_validate(
        global_cron_view(task_type="nested_task", task_payload={"nested": {"query": "x"}})
    )
    assert resolved.payload.nested == {"query": "x"}


@pytest.mark.parametrize(
    "key",
    ["password", "token", "secret", "api_key", "authorization", "cookie",
     "API_KEY", "api-key", "ApiKey", "Authorization", "Cookie", "my_token"],
)
def test_sensitive_key_variants_rejected(key):
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="nested_task",
            allowed_scopes={"global"},
            allowed_trigger_types={"cron"},
            payload_model=_NestedPayload,
            execute=noop_handler,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=set(),
        )
    )
    with pytest.raises(InvalidTaskPayload, match="not allowed"):
        registry.resolve_and_validate(
            global_cron_view(task_type="nested_task", task_payload={"nested": {key: "x"}})
        )


def test_non_sensitive_keys_pass_validation():
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="nested_task",
            allowed_scopes={"global"},
            allowed_trigger_types={"cron"},
            payload_model=_NestedPayload,
            execute=noop_handler,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=set(),
        )
    )
    resolved = registry.resolve_and_validate(
        global_cron_view(
            task_type="nested_task",
            task_payload={"nested": {"query": "x", "limit": 10, "tags": ["a"]}},
        )
    )
    assert resolved.payload.nested["limit"] == 10


def test_interval_task_resolves_with_anchor_view():
    registry = registry_with_interval_global_task()
    resolved = registry.resolve_and_validate(interval_global_view())
    assert isinstance(resolved.payload, EmptyPayload)


def test_deeply_nested_payload_raises_invalid_payload_not_recursion_error():
    """敏感键扫描有深度上界：深嵌套 payload 抛 InvalidTaskPayload 而非 RecursionError。"""
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="nested_task",
            allowed_scopes={"global"},
            allowed_trigger_types={"cron"},
            payload_model=_NestedPayload,
            execute=noop_handler,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=set(),
        )
    )
    deep: dict = {"leaf": 1}
    for _ in range(2000):
        deep = {"nested": deep}
    with pytest.raises(InvalidTaskPayload):
        registry.resolve_and_validate(
            global_cron_view(task_type="nested_task", task_payload={"nested": deep})
        )


# ---------- details 脱敏限长 ----------


def test_details_keeps_only_scalars_and_scalar_arrays():
    details = {
        "code": "x",
        "count": 3,
        "ratio": "0.5",
        "ok": True,
        "nothing": None,
        "nested": {"a": 1},
        "tags": ["a", "b"],
        "mixed": [1, {"a": 2}],
    }
    sanitized = sanitize_schedule_details(details)
    assert sanitized["code"] == "x"
    assert sanitized["count"] == 3
    assert sanitized["ratio"] == "0.5"
    assert sanitized["ok"] is True
    assert sanitized["nothing"] is None
    assert "nested" not in sanitized
    assert sanitized["tags"] == ["a", "b"]
    assert "mixed" not in sanitized


def test_details_drops_sensitive_keys():
    sanitized = sanitize_schedule_details(
        {"token": "abc", "auth": {"api_key": "x"}, "ok": 1}
    )
    assert sanitized == {"ok": 1}


def test_details_serialized_length_is_capped():
    sanitized = sanitize_schedule_details({"message": "x" * 5000, "ok": 1})
    text = json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
    assert len(text) <= 2000


def test_details_deep_nesting_is_bounded():
    deep = {
        "level0": {"level1": {"level2": {"level3": {"level4": {"level5": 1}}}}}
    }
    sanitized = sanitize_schedule_details(deep)
    assert sanitized == {}


def test_details_is_json_serializable():
    sanitized = sanitize_schedule_details(
        {"when": datetime(2026, 8, 26, tzinfo=timezone.utc), "n": 1}
    )
    json.dumps(sanitized, ensure_ascii=False)


def test_details_drops_non_finite_floats():
    """NaN/±Infinity 不得进入脱敏输出：序列化必须是严格 JSON（Task 6 写 jsonb）。"""
    sanitized = sanitize_schedule_details(
        {"ratio": float("nan"), "inf": float("inf"), "ninf": float("-inf"), "n": 1}
    )
    text = json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
    assert "NaN" not in text
    assert "Infinity" not in text
    assert json.loads(text) == {"n": 1}


# ---------- Broker 投递保守分类 ----------


class _FakeActor:
    def __init__(self, exc=None, message="sent"):
        self._exc = exc
        self._message = message
        self.sent_args = None
        self.sent_kwargs = None

    def send(self, *args, **kwargs):
        if self._exc is not None:
            raise self._exc
        self.sent_args = args
        self.sent_kwargs = kwargs
        return self._message


def test_dispatch_rejects_missing_actor():
    with pytest.raises(BrokerDispatchRejected):
        dispatch_actor_message(_FakeActor(exc=ActorNotFound("no-actor")))


def test_dispatch_rejects_missing_queue():
    with pytest.raises(BrokerDispatchRejected):
        dispatch_actor_message(_FakeActor(exc=QueueNotFound("no-queue")))


def test_dispatch_connection_error_is_outcome_unknown():
    with pytest.raises(BrokerDispatchOutcomeUnknown):
        dispatch_actor_message(_FakeActor(exc=BrokerConnectionError("down")))


def test_dispatch_timeout_is_outcome_unknown():
    with pytest.raises(BrokerDispatchOutcomeUnknown):
        dispatch_actor_message(_FakeActor(exc=TimeoutError("slow")))


def test_dispatch_connection_refused_is_outcome_unknown():
    with pytest.raises(BrokerDispatchOutcomeUnknown):
        dispatch_actor_message(_FakeActor(exc=ConnectionError("refused")))


def test_dispatch_unexpected_error_is_outcome_unknown():
    with pytest.raises(BrokerDispatchOutcomeUnknown):
        dispatch_actor_message(_FakeActor(exc=ValueError("boom")))


def test_dispatch_success_returns_message():
    actor = _FakeActor(message="msg-1")
    result = dispatch_actor_message(actor, 42, retry=3)
    assert result == "msg-1"
    assert actor.sent_args == (42,)
    assert actor.sent_kwargs == {"retry": 3}
