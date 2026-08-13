"""LangGraph ReAct 骨架 Agent：累计步数预算、全 URL 完整性续跑与 Markdown 终稿抽取。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

from app.geo_generate.skeleton.agents.fetch_tool import (
    FetchLedger,
    TieredUrlFetcher,
    build_fetch_tool,
)
from app.geo_generate.skeleton.prompts import (
    build_skeleton_invalid_output_prompt,
    build_skeleton_missing_urls_prompt,
    build_skeleton_system_prompt,
    build_skeleton_user_prompt,
)
from app.geo_generate.skeleton.article_types import SkeletonArticleType

logger = logging.getLogger(__name__)


class AgentStepBudgetExceeded(RuntimeError):
    """组合累计模型调用超过 AGENT_MAX_STEPS。"""


class AgentStepBudget(AsyncCallbackHandler):
    """跨首轮与续跑累计的模型调用硬上限；不重置。"""

    # LangChain CallbackManager 仅在 raise_error=True 时向外传播回调异常
    raise_error = True

    def __init__(self, *, max_steps: int) -> None:
        super().__init__()
        if max_steps < 1:
            raise ValueError("max_steps 必须 >= 1")
        self.max_steps = max_steps
        self.used = 0
        self.raise_error = True

    @property
    def remaining(self) -> int:
        return max(0, self.max_steps - self.used)

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        if self.used >= self.max_steps:
            raise AgentStepBudgetExceeded(
                f"skeleton agent exceeded max_steps={self.max_steps}"
            )
        self.used += 1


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


def _fetch_summary(ledger: FetchLedger) -> FetchSummary:
    summary = ledger.summary()
    method_counts: dict[str, int] = {}
    for outcome in ledger.outcomes():
        if outcome.ok and outcome.method:
            method_counts[outcome.method] = method_counts.get(outcome.method, 0) + 1
    return FetchSummary(
        total=summary.total,
        attempted=summary.attempted,
        succeeded=summary.succeeded,
        skipped=summary.skipped,
        method_counts=method_counts,
    )


def _skipped(ledger: FetchLedger, reason: str) -> ComboResult:
    return ComboResult(
        status="skipped",
        skip_reason=reason,
        markdown=None,
        fetch_summary=_fetch_summary(ledger),
    )


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif hasattr(block, "type") and getattr(block, "type", None) == "text":
                parts.append(str(getattr(block, "text", "") or ""))
        return "".join(parts).strip()
    return ""


def _is_assistant_message(message: Any) -> bool:
    if isinstance(message, AIMessage):
        return True
    msg_type = getattr(message, "type", None)
    if msg_type == "ai":
        return True
    if isinstance(message, dict) and message.get("type") == "ai":
        return True
    return False


def _extract_assistant_markdown(messages: list[Any]) -> str | None:
    """自后向前取最后非空助手文本；无则 None。"""
    for message in reversed(messages):
        if not _is_assistant_message(message):
            continue
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")
        text = _message_text(content)
        if text:
            return text
    return None


def _normalize_messages(messages: list[Any]) -> list[Any]:
    normalized: list[Any] = []
    for item in messages:
        if isinstance(item, tuple) and len(item) == 2 and item[0] == "user":
            normalized.append(HumanMessage(content=item[1]))
        else:
            normalized.append(item)
    return normalized


def _agent_error_reason(detail: str) -> str:
    summary_text = detail.strip().replace("\n", " ")
    if len(summary_text) > 200:
        summary_text = summary_text[:200]
    return f"agent_error:{summary_text or 'AgentStepBudgetExceeded'}"


def _skip_for_step_budget(ledger: FetchLedger, *, detail: str) -> ComboResult:
    """超步数后按台账映射 skip_reason。"""
    if ledger.missing_urls():
        return _skipped(ledger, "incomplete_fetch_attempts")
    if ledger.summary().succeeded == 0:
        return _skipped(ledger, "all_urls_fetch_failed")
    return _skipped(ledger, _agent_error_reason(detail))


async def analyze_combo(
    *,
    combo: ComboInput,
    model: Any,
    fetcher: TieredUrlFetcher | Any,
    max_steps: int,
    graph_factory: Callable[..., Any] = create_react_agent,
    run_id: int | None = None,
) -> ComboResult:
    run_label = "-" if run_id is None else run_id
    logger.info(
        "[骨架Agent] 组合开始 run_id=%s domain=%s url_count=%s",
        run_label,
        combo.normalized_domain,
        len(combo.urls),
    )

    def _finish(result: ComboResult) -> ComboResult:
        reason = result.skip_reason or "-"
        logger.info(
            "[骨架Agent] 组合结束 run_id=%s domain=%s status=%s reason=%s",
            run_label,
            combo.normalized_domain,
            result.status,
            reason,
        )
        return result

    if not combo.urls:
        empty_ledger = FetchLedger(set())
        return _finish(_skipped(empty_ledger, "all_urls_fetch_failed"))

    ledger = FetchLedger({item.url for item in combo.urls})
    fetch_tool = build_fetch_tool(ledger=ledger, fetcher=fetcher)
    step_budget = AgentStepBudget(max_steps=max_steps)
    graph = graph_factory(
        model=model,
        tools=[fetch_tool],
        prompt=build_skeleton_system_prompt(
            site_name=combo.site_name,
            domain=combo.normalized_domain,
            article_type_name=combo.article_type.name,
        ),
    )

    state: dict[str, Any] = {
        "messages": [("user", build_skeleton_user_prompt(combo))],
    }
    last_result: dict[str, Any] | None = None
    correction_used = False
    budget_detail = f"skeleton agent exceeded max_steps={max_steps}"

    try:
        while True:
            # 预算已尽时不再调用模型，直接按台账映射（避免依赖回调传播）
            if step_budget.remaining == 0:
                logger.warning(
                    "[骨架Agent] 步骤预算耗尽 run_id=%s domain=%s",
                    run_label,
                    combo.normalized_domain,
                )
                return _finish(_skip_for_step_budget(ledger, detail=budget_detail))

            last_result = await graph.ainvoke(
                state,
                config={
                    "callbacks": [step_budget],
                    "recursion_limit": max(2, step_budget.remaining * 2 + 1),
                },
            )
            missing = ledger.missing_urls()
            if missing:
                state = {
                    "messages": [
                        *_normalize_messages(list(last_result.get("messages") or [])),
                        HumanMessage(content=build_skeleton_missing_urls_prompt(missing)),
                    ]
                }
                continue

            summary = ledger.summary()
            if summary.succeeded == 0:
                return _finish(_skipped(ledger, "all_urls_fetch_failed"))

            markdown = _extract_assistant_markdown(list(last_result.get("messages") or []))
            if markdown:
                return _finish(
                    ComboResult(
                        status="succeeded",
                        skip_reason=None,
                        markdown=markdown,
                        fetch_summary=_fetch_summary(ledger),
                    )
                )

            # 空文：仅「仍有剩余步数时走完一次修正」后仍失败 → invalid_output
            if not correction_used and step_budget.remaining > 0:
                correction_used = True
                state = {
                    "messages": [
                        *_normalize_messages(list(last_result.get("messages") or [])),
                        HumanMessage(content=build_skeleton_invalid_output_prompt()),
                    ]
                }
                continue
            if not correction_used:
                logger.warning(
                    "[骨架Agent] 步骤预算耗尽 run_id=%s domain=%s",
                    run_label,
                    combo.normalized_domain,
                )
                return _finish(_skip_for_step_budget(ledger, detail=budget_detail))
            return _finish(_skipped(ledger, "invalid_output"))
    except AgentStepBudgetExceeded as exc:
        logger.warning(
            "[骨架Agent] 步骤预算耗尽 run_id=%s domain=%s",
            run_label,
            combo.normalized_domain,
        )
        return _finish(_skip_for_step_budget(ledger, detail=str(exc) or budget_detail))
    except Exception as exc:  # noqa: BLE001 — 组合失败隔离，落受控 skip_reason
        return _finish(
            _skipped(ledger, _agent_error_reason(str(exc) or exc.__class__.__name__))
        )


__all__ = [
    "AgentStepBudget",
    "AgentStepBudgetExceeded",
    "ComboInput",
    "ComboResult",
    "ComboUrlInput",
    "FetchSummary",
    "analyze_combo",
    "build_skeleton_chat_model",
]
