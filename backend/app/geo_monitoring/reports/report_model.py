"""结构化报告模块数据模型。

模型只承载渲染数据，不访问数据库，也不持有 ReportLab 对象。
`template_builder` 负责把 `build_report_context()` 返回的 dict 转换为
``ReportDocument``，再由 PDF 渲染层按 section 顺序绘制。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class KpiItem:
    """单个 KPI 卡片数据。"""

    label: str
    value: str
    hint: str = ""
    tone: str = ""  # "" / "good" / "warn" / "accent"


@dataclass(frozen=True)
class RecommendationCard:
    """优化建议卡片：左列依据，右列动作。

    扩展字段（可选，默认空串）让建议更可执行：目标平台/信源、内容形态、
    发布或执行渠道、预期改善指标。空串时模板回退为只展示 title/basis/action。
    """

    title: str
    basis: str
    action: str
    target_platforms: str = ""
    target_sources: str = ""
    content_form: str = ""
    channel: str = ""
    expected_metric: str = ""


@dataclass(frozen=True)
class SourceCard:
    """高权重来源内容追踪卡片。"""

    domain: str
    source_name: str
    source_type: str
    citation_count: int
    share_percent: str
    site_name: str = ""
    prompts: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    examples: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class Heatmap:
    """问题场景 x 平台 的热力图矩阵。

    ``values`` 按 ``(row_label, col_label)`` 映射到单元格描述；缺省视为无数据。
    """

    row_labels: tuple[str, ...]
    col_labels: tuple[str, ...]
    values: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class ReportSection:
    """一个报告模块的渲染数据。"""

    code: str
    title: str
    subtitle: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def has_data(self) -> bool:
        return bool(self.data)


@dataclass(frozen=True)
class ReportDocument:
    """整份结构化报告，由若干有数据的 section 组成。"""

    project: dict[str, Any]
    run: dict[str, Any]
    target_brand_name: str
    sections: tuple[ReportSection, ...] = ()

    def section_codes(self) -> list[str]:
        return [section.code for section in self.sections]

    def get_section(self, code: str) -> ReportSection | None:
        for section in self.sections:
            if section.code == code:
                return section
        return None
