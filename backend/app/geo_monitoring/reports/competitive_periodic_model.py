"""二期竞争周期报告：章节状态模型与顶层 context 契约。

每个章节必须携带 ``status``（complete / partial / unavailable / not_configured /
not_applicable）、面向用户的原因文本与稳定 reason code；模板必须渲染状态提示，
不能因为字段为空而消失整章。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

SECTION_STATUS_COMPLETE = "complete"
SECTION_STATUS_PARTIAL = "partial"
SECTION_STATUS_UNAVAILABLE = "unavailable"
SECTION_STATUS_NOT_CONFIGURED = "not_configured"
SECTION_STATUS_NOT_APPLICABLE = "not_applicable"

_ALL_STATUSES = frozenset(
    {
        SECTION_STATUS_COMPLETE,
        SECTION_STATUS_PARTIAL,
        SECTION_STATUS_UNAVAILABLE,
        SECTION_STATUS_NOT_CONFIGURED,
        SECTION_STATUS_NOT_APPLICABLE,
    }
)


def format_local_datetime(value: datetime | str | None, timezone: str) -> str:
    """报告内统一时间显示：项目时区 'YYYY-MM-DD HH:MM:SS'（无 T/偏移/微秒）。

    naive 输入按项目时区解释；无法解析时原样返回（不中断渲染）。
    """
    if value is None:
        return "—"
    try:
        if isinstance(value, datetime):
            dt = value
        else:
            dt = datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return str(value)
    zone = ZoneInfo(timezone)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone)
    return dt.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class SectionStatus:
    """章节状态：状态枚举 + 稳定 reason code + 用户可读原因。"""

    status: str
    reason_code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "reason": self.reason,
        }


def section_status(status: str, reason_code: str, reason: str) -> SectionStatus:
    if status not in _ALL_STATUSES:
        raise ValueError(f"invalid section status: {status}")
    return SectionStatus(status=status, reason_code=reason_code, reason=reason)


# 各章节未接入/无数据时的标准占位状态，供阶段 B/C 未就绪时使用。
NOT_CONFIGURED_STATUS = section_status(
    SECTION_STATUS_NOT_CONFIGURED,
    "not_configured",
    "该章节尚未配置数据来源，暂无可展示内容",
)
NO_DATA_STATUS = section_status(
    SECTION_STATUS_UNAVAILABLE,
    "no_data",
    "当前无可用数据",
)
