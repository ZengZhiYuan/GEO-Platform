"""二期竞争周期报告：章节状态模型与顶层 context 契约。

每个章节必须携带 ``status``（complete / partial / unavailable / not_configured /
not_applicable）、面向用户的原因文本与稳定 reason code；模板必须渲染状态提示，
不能因为字段为空而消失整章。
"""

from __future__ import annotations

from dataclasses import dataclass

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
