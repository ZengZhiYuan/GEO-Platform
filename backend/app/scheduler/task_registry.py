"""受控任务注册表（Task 3）。

每种任务注册一个不可变 :class:`TaskDefinition`；注册表负责 task_type 白名单、
作用域/触发类型校验、payload 递归敏感键拒绝与 Pydantic ``extra="forbid"`` 校验，
并返回已验证的不可变 payload 与受控 Handler。数据库或任何管理入口都不能绕过
本注册表提供任意 Python 路径。
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import sessionmaker

from app.scheduler.observability import InvalidTelemetryLabels
from app.scheduler.trigger import ScheduleConfigView


class UnknownTaskType(Exception):
    """task_type 未在注册表中注册。"""


class InvalidTaskPayload(Exception):
    """payload 含敏感键、额外字段或不符合 payload 模型。"""


class InvalidTaskDefinitionUse(Exception):
    """调度行使用了定义不允许的作用域或触发类型。"""


class InvalidTaskDefinition(Exception):
    """注册表拒绝了不合法（重复、模型未 forbid、执行器缺失）的定义。"""


class InvalidScheduleExecutionResult(Exception):
    """Handler 返回了词汇表之外或不一致的结果组合。"""


# ---------- 稳定结果词汇表（设计 §10.1/§10.2） ----------
# 执行器、任务注册表和观测层共同消费的唯一词汇表。定义在本模块是因为
# ScheduleExecutionResult 构造后校验依赖它们，而 task_registry 不能反向
# 导入 executor（循环依赖）；executor 与观测层从这里导入。
SKIP_REASONS = frozenset({
    "running_run_exists", "project_paused", "project_inactive",
    "feature_disabled", "no_candidates", "config_changed_before_fire",
    "schedule_disabled_before_fire",
})

ERROR_CODES = frozenset({
    "invalid_schedule_config", "scope_not_found", "handler_pre_dispatch_failed",
    "broker_dispatch_failed", "dispatch_outcome_unknown", "execution_lease_lost",
    "scheduled_run_time_unavailable", "schedule_not_found_before_fire",
})

#: 执行日志与终态指标允许的状态集合（§10 第 6 步状态机终态）。
TERMINAL_STATUSES = frozenset({"success", "skipped", "failed"})


def validate_telemetry_label(label: str, value: str) -> None:
    """指标标签值词汇校验：status/skip_reason/error_code 必须属于稳定词汇表。

    作为 :class:`app.scheduler.observability.ScheduleTelemetry` 的
    ``label_value_validator`` 注入后在指标 key 生成前强制；其余标签
    （task_type 等）没有稳定值约束，来自数据库任务类型列。执行日志与
    指标共用同一词汇表，保证 §10.1/§10.2 的稳定值不会在观测层漂移。
    """
    if label == "status":
        if value not in TERMINAL_STATUSES:
            raise InvalidTelemetryLabels(f"status label not allowed: {value!r}")
        return
    if label == "skip_reason":
        if value not in SKIP_REASONS | {""}:
            raise InvalidTelemetryLabels(f"skip_reason label not allowed: {value!r}")
        return
    if label == "error_code":
        if value not in ERROR_CODES | {""}:
            raise InvalidTelemetryLabels(f"error_code label not allowed: {value!r}")


# ---------- Handler 协议与不可变值对象 ----------


class ScheduleTaskHandler(Protocol):
    def __call__(
        self,
        context: "ScheduleTaskContext",
        *,
        session_factory: sessionmaker,
    ) -> "ScheduleExecutionResult":
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class ScheduleTaskContext:
    schedule_id: int
    execution_log_id: int
    schedule_code: str | None
    task_type: str
    scope_type: str
    scope_id: int | None
    planned_fire_time: datetime
    schedule_timezone: str | None
    payload: BaseModel


@dataclass(frozen=True, slots=True)
class ScheduleExecutionResult:
    status: Literal["success", "skipped"]
    subject_type: str | None = None
    subject_id: str | None = None
    skip_reason: str | None = None
    blocking_subject_type: str | None = None
    blocking_subject_id: str | None = None
    details: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        """构造后校验（设计 §10.1）：skipped 必须带允许的 skip_reason；
        success 不得带 skip_reason；blocking_subject_* 只允许与
        ``running_run_exists`` 同时出现。校验失败抛
        :class:`InvalidScheduleExecutionResult`（Handler 内部构造即抛，
        由 Executor 按 Handler 异常隔离）。"""
        if self.status == "success":
            if self.skip_reason is not None:
                raise InvalidScheduleExecutionResult(
                    "success result must not carry skip_reason"
                )
            return
        if self.status != "skipped":
            raise InvalidScheduleExecutionResult(
                f"invalid result status: {self.status!r}"
            )
        if self.skip_reason not in SKIP_REASONS:
            raise InvalidScheduleExecutionResult(
                f"skipped result requires a valid skip_reason, got {self.skip_reason!r}"
            )
        if (self.blocking_subject_type is not None) != (
            self.blocking_subject_id is not None
        ):
            raise InvalidScheduleExecutionResult(
                "blocking_subject_type and blocking_subject_id must be set together"
            )
        if (
            self.blocking_subject_type is not None
            and self.skip_reason != "running_run_exists"
        ):
            raise InvalidScheduleExecutionResult(
                "blocking_subject_* is only allowed with "
                "skip_reason='running_run_exists'"
            )


class EmptyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CompetitiveSubscriptionPayload(BaseModel):
    """竞争订阅固定负载（Task 9，设计 §4.2）：二期模板仅支持 weekly。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    report_type: Literal["weekly"] = "weekly"


# ---------- 任务定义 ----------


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    task_type: str
    allowed_scopes: Collection[str]
    allowed_trigger_types: Collection[str]
    payload_model: type[BaseModel]
    execute: ScheduleTaskHandler
    retry_failed_slot: bool
    failed_slot_retry_window_seconds: int | None
    retryable_error_codes: Collection[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_scopes", frozenset(self.allowed_scopes))
        object.__setattr__(
            self, "allowed_trigger_types", frozenset(self.allowed_trigger_types)
        )
        object.__setattr__(
            self, "retryable_error_codes", frozenset(self.retryable_error_codes)
        )


@dataclass(frozen=True, slots=True)
class ResolvedScheduleTask:
    """resolve_and_validate 的结果：受控定义与已验证的不可变 payload。"""

    definition: TaskDefinition
    payload: BaseModel


# ---------- 敏感键拒绝与消息限长 ----------

# 键名小写并去除 -/_ 后，只要包含以下任一敏感词即拒绝（设计 §8“名称包含”）。
SENSITIVE_KEY_WORDS = frozenset(
    {"password", "token", "secret", "apikey", "authorization", "cookie"}
)
MAX_ERROR_MESSAGE_LENGTH = 500
MAX_DETAILS_DEPTH = 4
MAX_DETAILS_SERIALIZED_LENGTH = 2000
MAX_SENSITIVE_SCAN_DEPTH = 64


def _normalize_key(key: str) -> str:
    return "".join(character for character in key.lower() if character not in "-_")


def safe_error_message(message: str) -> str:
    """清除控制字符并限长到 500 字符，避免外部输入进入错误消息。

    公共 API：Executor 与执行存储层的错误消息统一经此脱敏（承接清单 ②）。
    """
    cleaned = "".join(character for character in message if character.isprintable())
    if len(cleaned) > MAX_ERROR_MESSAGE_LENGTH:
        cleaned = cleaned[: MAX_ERROR_MESSAGE_LENGTH - 3] + "..."
    return cleaned


def _assert_no_sensitive_keys(payload: object) -> None:
    """递归拒绝包含敏感键的 payload 数据（键名规范化后按包含匹配）。

    递归深度受 :data:`MAX_SENSITIVE_SCAN_DEPTH` 上界约束：超深嵌套以
    :class:`InvalidTaskPayload` 拒绝，避免深嵌套输入触发 RecursionError。
    """

    def scan(node: object, depth: int) -> None:
        if depth > MAX_SENSITIVE_SCAN_DEPTH:
            raise InvalidTaskPayload(
                safe_error_message("payload nesting is too deep: scan aborted")
            )
        if isinstance(node, Mapping):
            for key, value in node.items():
                if any(
                    word in _normalize_key(str(key)) for word in SENSITIVE_KEY_WORDS
                ):
                    raise InvalidTaskPayload(
                        safe_error_message(
                            f"payload key '{key}' is not allowed: sensitive key"
                        )
                    )
                scan(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            for item in node:
                scan(item, depth + 1)

    scan(payload, 0)


# ---------- details 脱敏限长 ----------


def _is_scalar(value: object) -> bool:
    if isinstance(value, float):
        # 非有限浮点（NaN/±Infinity）不能序列化为严格 JSON（Task 6 写 PG jsonb）
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int, bool))


def _scalar(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def sanitize_schedule_details(details: Mapping[str, object]) -> dict[str, object]:
    """details 审计信息脱敏：只保留标量/标量数组，丢弃嵌套结构与敏感键，
    递归深度最多 4，序列化后最多 2,000 字符。"""
    sanitized: dict[str, object] = {}

    def visit(mapping: Mapping[str, object], depth: int) -> None:
        if depth > MAX_DETAILS_DEPTH:
            return
        for key, value in mapping.items():
            normalized = _normalize_key(str(key))
            if any(word in normalized for word in SENSITIVE_KEY_WORDS):
                continue
            if _is_scalar(value):
                sanitized[str(key)] = _scalar(value)
            elif isinstance(value, datetime):
                sanitized[str(key)] = value.isoformat()
            elif (
                isinstance(value, (list, tuple))
                and depth + 1 <= MAX_DETAILS_DEPTH
                and all(_is_scalar(item) for item in value)
            ):
                sanitized[str(key)] = [_scalar(item) for item in value]
            elif isinstance(value, Mapping):
                # 嵌套结构只用于递归敏感键检查与深度上界，不写入输出
                visit(value, depth + 1)

    visit(details, 0)
    return _enforce_serialized_limit(sanitized)


def _enforce_serialized_limit(sanitized: dict[str, object]) -> dict[str, object]:
    """保证 sanitized 的 JSON 序列化长度不超过上限：先截断过长字符串，再丢弃键。"""
    while True:
        text = json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= MAX_DETAILS_SERIALIZED_LENGTH:
            return sanitized
        if not _truncate_oversized_strings(sanitized):
            sanitized.pop(next(reversed(sanitized)))


def _truncate_oversized_strings(mapping: dict[str, object]) -> bool:
    """把超过上限四分之一的字符串截短到上限以内；有字符串被截断返回 True。"""
    cap = MAX_DETAILS_SERIALIZED_LENGTH // 4
    keep = max(cap - 3, 1)
    changed = False
    for key, value in list(mapping.items()):
        if isinstance(value, str) and len(value) > cap:
            mapping[key] = value[:keep] + "..."
            changed = True
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, str) and len(item) > cap:
                    value[index] = item[:keep] + "..."
                    changed = True
    return changed


# ---------- 注册表 ----------


class TaskRegistry:
    def __init__(self) -> None:
        self._definitions: dict[str, TaskDefinition] = {}

    def register(self, definition: TaskDefinition) -> None:
        if definition.task_type in self._definitions:
            raise InvalidTaskDefinition(
                f"duplicate task_type registration: {definition.task_type}"
            )
        model_config = getattr(definition.payload_model, "model_config", None)
        if model_config is None or model_config.get("extra") != "forbid":
            raise InvalidTaskDefinition(
                f"payload model for '{definition.task_type}' must use extra='forbid'"
            )
        for name in getattr(definition.payload_model, "model_fields", {}):
            if any(word in _normalize_key(name) for word in SENSITIVE_KEY_WORDS):
                raise InvalidTaskDefinition(
                    f"payload model for '{definition.task_type}' declares "
                    f"sensitive field '{name}'"
                )
        if not callable(definition.execute):
            raise InvalidTaskDefinition(
                f"task '{definition.task_type}' has no callable execute handler"
            )
        self._definitions[definition.task_type] = definition

    @property
    def task_types(self) -> frozenset[str]:
        """已注册 task_type 集合（平台迁移与测试的全注册表校验使用）。"""
        return frozenset(self._definitions)

    def get_definition(self, task_type: str) -> TaskDefinition | None:
        """按 task_type 返回注册定义，未注册返回 None。"""
        return self._definitions.get(task_type)

    def resolve_and_validate(
        self, view: ScheduleConfigView
    ) -> ResolvedScheduleTask:
        definition = self._definitions.get(view.task_type)
        if definition is None:
            raise UnknownTaskType(
                safe_error_message(f"unknown task_type: {view.task_type}")
            )
        if view.scope_type not in definition.allowed_scopes:
            raise InvalidTaskDefinitionUse(
                safe_error_message(
                    f"task_type '{view.task_type}' is not allowed for "
                    f"scope '{view.scope_type}'"
                )
            )
        if view.trigger_type not in definition.allowed_trigger_types:
            raise InvalidTaskDefinitionUse(
                safe_error_message(
                    f"task_type '{view.task_type}' is not allowed for "
                    f"trigger '{view.trigger_type}'"
                )
            )
        _assert_no_sensitive_keys(view.task_payload)
        try:
            payload = definition.payload_model.model_validate(
                dict(view.task_payload)
            )
        except ValidationError as exc:
            raise InvalidTaskPayload(safe_error_message(str(exc))) from exc
        return ResolvedScheduleTask(definition=definition, payload=payload)


# ---------- 表控业务任务注册（Task 9/12，设计 §8/§4.2） ----------


def register_business_task_definitions(registry: TaskRegistry) -> None:
    """注册五类表控业务任务定义（设计 §8 首批，§4.2 作用域/触发类型）。

    含项目 ``monitor_run``（Task 12 补齐生产注册表，设计 §8 首批类型之首）：
    项目 API 行经注册表校验后才允许同步与执行。Handler 只投递既有领域 Actor；
    惰性导入避免 task_registry ↔ handlers 的模块循环依赖。除 ``monitor_run``
    （同槽位失败重试窗口 3,600 秒）外均 ``retry_failed_slot=False``：领域
    Actor 延续自身幂等与 Worker 重试。
    """
    from app.scheduler.handlers.geo_generate import (
        handle_optimization_analysis,
        handle_skeleton_analysis,
        handle_skeleton_reconciliation,
    )
    from app.scheduler.handlers.monitoring import handle_monitor_run
    from app.scheduler.handlers.reports import handle_competitive_subscription

    registry.register(
        TaskDefinition(
            task_type="monitor_run",
            allowed_scopes=frozenset({"project"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_monitor_run,
            retry_failed_slot=True,
            failed_slot_retry_window_seconds=3600,
            retryable_error_codes=frozenset(
                {"broker_dispatch_failed", "handler_pre_dispatch_failed"}
            ),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="optimization_analysis",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_optimization_analysis,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="skeleton_analysis",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_skeleton_analysis,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="skeleton_reconciliation",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"interval"}),
            payload_model=EmptyPayload,
            execute=handle_skeleton_reconciliation,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="competitive_subscription",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=CompetitiveSubscriptionPayload,
            execute=handle_competitive_subscription,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )


# ---------- 系统维护任务固定注册（Task 10，设计 §4.3/§8/§13） ----------


def register_system_maintenance_task_definitions(registry: TaskRegistry) -> None:
    """注册六个系统维护任务定义（设计 §4.3 固定注册）。

    除 ``fact_integrity_audit`` 允许 SELECT 1 LIMIT 1 候选预检外，其余
    Handler 只读 Settings 能力开关并投递领域 Actor（Scheduler 只投递、
    Worker 执行）；均 ``retry_failed_slot=False``：领域 Actor 延续自身
    幂等与 Worker 重试（``max_retries=3``）。``skeleton_reconciliation``
    已由 Task 9 业务注册（interval），不在此重复注册。
    """
    from app.scheduler.handlers.maintenance import (
        handle_fact_integrity_audit,
        handle_failed_collection_backfill,
        handle_llm_failure_log_purge,
        handle_projection_recovery,
        handle_schedule_execution_log_purge,
        handle_work_citation_daily_maintenance,
    )

    registry.register(
        TaskDefinition(
            task_type="fact_integrity_audit",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"interval"}),
            payload_model=EmptyPayload,
            execute=handle_fact_integrity_audit,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="llm_failure_log_purge",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_llm_failure_log_purge,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="schedule_execution_log_purge",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_schedule_execution_log_purge,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="work_citation_projection_recovery",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"interval"}),
            payload_model=EmptyPayload,
            execute=handle_projection_recovery,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="work_citation_daily_maintenance",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_work_citation_daily_maintenance,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
    registry.register(
        TaskDefinition(
            task_type="failed_collection_backfill",
            allowed_scopes=frozenset({"global"}),
            allowed_trigger_types=frozenset({"cron"}),
            payload_model=EmptyPayload,
            execute=handle_failed_collection_backfill,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=frozenset(),
        )
    )
