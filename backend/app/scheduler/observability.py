"""调度可观测性：无 Prometheus 依赖的进程内指标与限长结构化日志（设计 §18）。

:class:`ScheduleTelemetry` 用 ``Lock + Counter + dict`` 保存 counter/gauge 以及
``count/sum/max`` 延迟摘要。标签名只允许稳定词汇（``task_type`` / ``status`` /
``skip_reason`` / ``error_code``），标签值拒绝敏感键并限长，保证 snapshot 与
日志不泄漏凭证。每次 increment/observe 同时输出一条限长结构化日志，bootstrap
每轮输出 snapshot，因此容量拒绝、misfire、Registry 清理和交接延迟在现有日志
系统中可见。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from threading import Lock

logger = logging.getLogger(__name__)

# 允许的稳定标签名（设计 §18）。完整标签值词汇表（SKIP_REASONS / ERROR_CODES）
# 由任务注册表集中定义（task_registry.validate_telemetry_label）；本层通过可选
# 的 ``label_value_validator`` 注入强制，并始终保证名称白名单 + 值敏感/限长守卫。
ALLOWED_LABELS = frozenset({"task_type", "status", "skip_reason", "error_code"})

# 键名小写并去除 -/_ 后包含任一敏感词即拒绝（与 TaskRegistry 敏感键口径一致）。
SENSITIVE_LABEL_WORDS = frozenset(
    {"password", "token", "secret", "apikey", "authorization", "cookie"}
)
MAX_LABEL_VALUE_LENGTH = 100
MAX_LOG_LINE_LENGTH = 500

# _emit_log 结构化记录占用的键名：log_fields 不得覆盖（遮蔽），一律拒绝。
RESERVED_LOG_FIELD_KEYS = frozenset({"event", "kind", "name", "labels", "value"})


class InvalidTelemetryLabels(Exception):
    """指标标签名非法，或标签值包含敏感内容/超长/含控制字符。"""


def sanitize_log_message(message: str, limit: int = MAX_LOG_LINE_LENGTH) -> str:
    """清除控制字符并限长，避免外部输入进入日志。"""
    cleaned = "".join(character for character in message if character.isprintable())
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 3] + "..."
    return cleaned


def _normalize_key(text: str) -> str:
    return "".join(character for character in text.lower() if character not in "-_")


class ScheduleTelemetry:
    """线程安全的进程内指标桶，snapshot 供 bootstrap 周期输出。

    ``label_value_validator``（可选）注入稳定词汇表校验器（如
    ``task_registry.validate_telemetry_label``），在指标 key 生成前对每个
    标签值强制校验；不注入时本层只保证名称白名单与敏感/限长守卫。
    """

    def __init__(
        self,
        label_value_validator: Callable[[str, str], None] | None = None,
    ) -> None:
        self._lock = Lock()
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, float] = {}
        self._summaries: dict[str, dict[str, float]] = {}
        self._label_value_validator = label_value_validator

    def increment(
        self,
        name: str,
        amount: int = 1,
        *,
        log_fields: Mapping[str, object] | None = None,
        **labels,
    ) -> None:
        """递增 counter。

        ``log_fields``（可选）仅附加到同一条结构化日志行，不进入指标 key；
        值同样经敏感词/限长校验，供 MAX_INSTANCES 等场景做归因（schedule_id、
        计划时刻），API 向后兼容。
        """
        key = self._metric_key(name, labels)
        fields = _validate_log_fields(log_fields)
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount
        _emit_log("counter", name, labels, amount, fields)

    def set_gauge(self, name: str, value: float, **labels) -> None:
        key = self._metric_key(name, labels)
        with self._lock:
            self._gauges[key] = float(value)
        _emit_log("gauge", name, labels, value)

    def observe(self, name: str, value: float, **labels) -> None:
        key = self._metric_key(name, labels)
        with self._lock:
            summary = self._summaries.setdefault(
                key, {"count": 0.0, "sum": 0.0, "max": 0.0}
            )
            summary["count"] += 1
            summary["sum"] += float(value)
            summary["max"] = max(summary["max"], float(value))
        _emit_log("summary", name, labels, value)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "summaries": dict(self._summaries),
            }

    def record_sync(self, summary) -> None:
        """bootstrap 每轮同步计数：``schedule_sync_{added,rescheduled,removed,
        unchanged,invalid}_total``（设计 §18）。

        通过 ``getattr`` 读取 SyncSummary 字段，避免本模块反向导入 bootstrap；
        为 0 的计数不产生任何指标行。
        """
        for suffix in ("added", "rescheduled", "removed", "unchanged", "invalid"):
            amount = int(getattr(summary, suffix, 0))
            if amount > 0:
                self.increment(f"schedule_sync_{suffix}_total", amount=amount)


    def _metric_key(self, name: str, labels: dict) -> str:
        """校验标签并生成稳定 key：``name`` 或 ``name|k1=v1;k2=v2``（排序）。

        校验顺序：名称白名单 → 值敏感词/可打印/限长守卫 → 注入的词汇表
        校验器。词汇表校验放在敏感守卫之后，保证即使外部输入混入标签，
        异常消息与 key 也不会携带敏感内容。
        """
        if not name or not name.isprintable():
            raise InvalidTelemetryLabels(f"invalid metric name: {name!r}")
        validated: dict[str, str] = {}
        for label, value in labels.items():
            if label not in ALLOWED_LABELS:
                raise InvalidTelemetryLabels(f"label name not allowed: {label}")
            text = str(value)
            if any(word in _normalize_key(text) for word in SENSITIVE_LABEL_WORDS):
                # 错误消息不携带值本身，避免敏感内容进入异常文本
                raise InvalidTelemetryLabels(f"label value contains sensitive content: {label}")
            if not text.isprintable() or len(text) > MAX_LABEL_VALUE_LENGTH:
                raise InvalidTelemetryLabels(f"label value invalid or too long: {label}")
            # snapshot key 使用 | 与 ; 分隔、= 连接键值；控制字符词汇表不得
            # 包含这些字符，否则 Prometheus 导出解析会歧义。
            if any(char in text for char in "|;="):
                raise InvalidTelemetryLabels(
                    f"label value contains reserved separator: {label}"
                )
            if self._label_value_validator is not None:
                self._label_value_validator(label, text)
            validated[label] = text
        if not validated:
            return name
        return name + "|" + ";".join(
            f"{label}={validated[label]}" for label in sorted(validated)
        )


def _validate_log_fields(fields: Mapping[str, object] | None) -> dict[str, str]:
    """校验日志附加字段：字段名拒绝保留键/敏感词，值与字段名均拒绝敏感词、
    控制字符并限长。"""
    if not fields:
        return {}
    validated: dict[str, str] = {}
    for key, value in fields.items():
        if key in RESERVED_LOG_FIELD_KEYS:
            raise InvalidTelemetryLabels(
                f"log field name is reserved: {key!r}"
            )
        if not key or not key.isprintable() or any(
            word in _normalize_key(key) for word in SENSITIVE_LABEL_WORDS
        ):
            raise InvalidTelemetryLabels(f"log field name not allowed: {key!r}")
        text = str(value)
        if any(word in _normalize_key(text) for word in SENSITIVE_LABEL_WORDS):
            # 错误消息不携带值本身，避免敏感内容进入异常文本
            raise InvalidTelemetryLabels(
                f"log field value contains sensitive content: {key}"
            )
        if not text.isprintable() or len(text) > MAX_LABEL_VALUE_LENGTH:
            raise InvalidTelemetryLabels(f"log field value invalid or too long: {key}")
        validated[key] = text
    return validated


def _emit_log(
    kind: str,
    name: str,
    labels: dict,
    value: object,
    fields: Mapping[str, str] | None = None,
) -> None:
    record: dict[str, object] = {
        "event": "schedule_telemetry",
        "kind": kind,
        "name": name,
        "labels": labels,
        "value": value,
    }
    if fields:
        record.update(fields)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    logger.info("schedule_telemetry %s", sanitize_log_message(line))
