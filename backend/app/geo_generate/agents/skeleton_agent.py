"""骨架 Agent 模块：数据结构与兼容占位。

ReAct 组合路径（LangGraph 预置 agent + fetch_url 工具）已移除。
两阶段无工具 synthesize 已落地于
``app.geo_generate.services.skeleton_synthesize.synthesize_combo``；
``analyze_combo`` 保留为抛 ``NotImplementedError`` 的兼容占位，
Task 10 接线时将替换为「选 N → 抓取 → 预算淘汰 → synthesize_combo」
流程（本文件仅保留数据结构与 chat model 构建）。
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
    """组合分析入口（占位）。

    ReAct 路径已移除。签名保留与 ``skeleton_pipeline`` 现有调用兼容
    （combo/model/fetcher/max_steps/run_id）；Task 10 接线将替换为
    「选 N → 抓取 → 预算淘汰 → ``synthesize_combo``」流程并重定义参数，
    届时改调 ``app.geo_generate.services.skeleton_synthesize``。
    """
    raise NotImplementedError(
        "analyze_combo ReAct 组合路径已移除，待 Task 9/10 两阶段无工具 synthesize 接线"
    )


__all__ = [
    "ComboInput",
    "ComboResult",
    "ComboUrlInput",
    "FetchSummary",
    "analyze_combo",
    "build_skeleton_chat_model",
]
