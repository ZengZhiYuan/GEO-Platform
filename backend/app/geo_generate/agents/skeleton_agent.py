"""骨架 Agent 模块：数据结构与 chat model 构建。

ReAct 组合路径（LangGraph 预置 agent + fetch_url 工具）与 ``analyze_combo``
占位均已移除。Stage C 组合由 Task 10 接线为「选 N → 抓取 → 预算淘汰 →
``synthesize_combo``」流程，落地于
``app.geo_generate.services.skeleton_pipeline._execute_combo`` 与
``app.geo_generate.services.skeleton_synthesize.synthesize_combo``；
本文件仅保留数据结构与 chat model 构建。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_openai import ChatOpenAI

from app.geo_generate.article_types import SkeletonArticleType


@dataclass(frozen=True, slots=True)
class ComboUrlInput:
    url: str
    title: str | None
    citation_count: int
    ai_platform_counts: dict[str, int]
    quoted_texts: list[str]


@dataclass(frozen=True, slots=True)
class ComboInput:
    normalized_domain: str
    site_name: str
    article_type: SkeletonArticleType
    urls: list[ComboUrlInput]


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


def build_skeleton_chat_model(settings: Any) -> ChatOpenAI:
    skeleton_model = (getattr(settings, "GEO_GENERATE_SKELETON_LLM_MODEL", "") or "").strip()
    fallback_model = (getattr(settings, "GEO_GENERATE_LLM_MODEL", "") or "").strip()
    base_url = (getattr(settings, "GEO_GENERATE_LLM_BASE_URL", "") or "").rstrip("/")
    api_key = getattr(settings, "GEO_GENERATE_LLM_API_KEY", "") or ""
    timeout = float(getattr(settings, "GEO_GENERATE_LLM_TIMEOUT_SECONDS", 120))
    return ChatOpenAI(
        model=(skeleton_model or fallback_model),
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_retries=0,
        temperature=0,
    )


async def analyze_combo(
    *,
    combo: ComboInput,
    model: Any,
    fetcher: Any,
    max_steps: int,
    run_id: int | None = None,
    **kwargs: Any,
) -> ComboResult:
    """组合分析入口（已废弃）。

    ReAct 路径与占位均已删除。Stage C 组合由
    ``skeleton_pipeline._execute_combo`` 直接接线两阶段 synthesize，
    本函数保留仅为避免旧引用破损，调用即报错。
    """
    raise NotImplementedError(
        "analyze_combo 已废弃：ReAct 组合路径已删除，请使用 "
        "skeleton_pipeline._execute_combo / services.skeleton_synthesize.synthesize_combo"
    )


__all__ = [
    "ComboInput",
    "ComboResult",
    "ComboUrlInput",
    "FetchSummary",
    "analyze_combo",
    "build_skeleton_chat_model",
]
