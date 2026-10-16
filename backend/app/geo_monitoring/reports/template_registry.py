"""报告模板注册表：模板代码 → 允许的报告类型 / 格式组合。

``template_code`` 决定渲染器与上下文构建契约，``report_type`` 表示自然周期类型。
一期 ``structured`` 维持现有全部行为；二期 ``competitive_periodic_v2`` 仅允许
weekly + pdf/html（月报/季报已下线），其中新建报告首选 ``html``，历史 ``pdf``
报告与历史重放保持合法。年报继续使用一期模板。
模板组合校验与首选格式必须集中在本模块，禁止在 API、存储与 Worker 内重复
硬编码字符串。
"""

from __future__ import annotations

from typing import Literal

from app.core.exceptions import BusinessException

STRUCTURED = "structured"
COMPETITIVE_PERIODIC_V2 = "competitive_periodic_v2"

# 二期模板允许的自然周期类型（月报/季报已下线；yearly 不适用；single_run 不是周期报告）
_COMPETITIVE_V2_REPORT_TYPES = frozenset({"weekly"})
# 二期模板允许的产物格式：html 为新建报告的首选格式，pdf 保留给历史报告与历史重放
_COMPETITIVE_V2_FORMATS = frozenset({"pdf", "html"})
_VALID_FORMATS = frozenset({"md", "html", "pdf"})

_TEMPLATE_DISPLAY_NAMES = {
    STRUCTURED: "结构化通用报告",
    COMPETITIVE_PERIODIC_V2: "品牌竞争分析报告",
}


def _unknown_template_error(template_code: str) -> BusinessException:
    return BusinessException(message=f"不支持的报告模板: {template_code}", code=40060)


def preferred_periodic_format(template_code: str) -> Literal["pdf", "html"]:
    """返回模板新建周期报告时的首选产物格式。"""
    if template_code == COMPETITIVE_PERIODIC_V2:
        return "html"
    if template_code == STRUCTURED:
        return "pdf"
    raise _unknown_template_error(template_code)


def validate_template_for_report(
    template_code: str,
    report_type: str,
    fmt: str,
) -> None:
    """校验模板代码与报告类型/格式组合；不合法时抛出 BusinessException(40060)。

    - ``structured``：维持现有全部报告类型与格式；
    - ``competitive_periodic_v2``：仅 weekly + pdf/html。
    """
    if template_code == STRUCTURED:
        return
    if template_code == COMPETITIVE_PERIODIC_V2:
        if fmt not in _VALID_FORMATS or fmt not in _COMPETITIVE_V2_FORMATS:
            raise BusinessException(
                message=f"模板 {COMPETITIVE_PERIODIC_V2} 仅支持 PDF / HTML 报告",
                code=40060,
            )
        if report_type not in _COMPETITIVE_V2_REPORT_TYPES:
            raise BusinessException(
                message=f"模板 {COMPETITIVE_PERIODIC_V2} 不支持报告类型: {report_type}",
                code=40060,
            )
        return
    raise _unknown_template_error(template_code)


def is_chromium_only(template_code: str) -> bool:
    """二期模板只允许 Chromium 成功渲染后交付，不得走 ReportLab 兜底。"""
    return template_code == COMPETITIVE_PERIODIC_V2


def template_display_name(template_code: str) -> str:
    """模板展示名；未知模板回退模板代码本身，便于前端显示。"""
    return _TEMPLATE_DISPLAY_NAMES.get(template_code, template_code)
