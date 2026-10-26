"""骨架 Agent 模块：数据结构。

ReAct 组合路径（LangGraph 预置 agent + fetch_url 工具）与 ``analyze_combo``
占位均已移除。Stage C 组合由任务化 Worker 接线为「选 N → 读缓存正文 →
预算淘汰 → ``synthesize_combo``」流程，落地于
``app.geo_generate.services.skeleton.combo_execution`` 与
``app.geo_generate.services.skeleton.synthesize.synthesize_combo``；
本文件仅保留数据结构。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.geo_generate.article_types import SkeletonArticleType


@dataclass(frozen=True, slots=True)
class ComboUrlInput:
    url: str
    title: str | None
    citation_count: int
    ai_platform_counts: dict[str, int]
    quoted_texts: list[str]
    # Stage C 正文直接取自缓存行（不再抓取）；None = 缓存缺失（不参与合成）
    content: str | None = None


@dataclass(frozen=True, slots=True)
class ComboInput:
    normalized_domain: str
    site_name: str
    article_type: SkeletonArticleType
    urls: list[ComboUrlInput]
    # 叶子二级 code：'' = 一级粒度组（无子类或二级判不出）
    article_subtype_code: str = ""


@dataclass(frozen=True, slots=True)
class FetchSummary:
    total: int
    attempted: int
    succeeded: int
    skipped: int
    method_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class ComboResult:
    status: str
    skip_reason: str | None
    markdown: str | None
    fetch_summary: FetchSummary
    # 两阶段合成产出的结构化骨架（JSON 阶段输出）；仅 succeeded 时有值
    guide_json: dict | None = None


__all__ = [
    "ComboInput",
    "ComboResult",
    "ComboUrlInput",
    "FetchSummary",
]
