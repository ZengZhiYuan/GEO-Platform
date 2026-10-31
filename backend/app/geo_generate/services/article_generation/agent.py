"""文章生成 AgenticRAG agent 模块：模型工厂、ReAct 编排与最终消息解析。

- ``build_article_chat_model``：单步传输重试的模型工厂（Task 1）；
- ``run_article_agent``：``create_react_agent`` 编排 + 步数预算 + 最终解析；
- ``parse_final_article_output``：最终 AI 消息 -> ``GeneratedArticleOutput``。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from langgraph.errors import GraphRecursionError
from langgraph.prebuilt import create_react_agent
from pydantic import ValidationError

from app.core.config import Settings
from app.geo_generate.services.article_generation.agent_trace import (
    ArticleAgentTraceHandler,
)
from app.geo_generate.services.article_generation.knowledge_tool import (
    make_search_knowledge_tool,
)
from app.geo_generate.services.article_generation.prompt import (
    ArticleGenerationPrompts,
    GeneratedArticleOutput,
)
from app.geo_generate.services.knowledge.client import KnowledgeBaseClient
from app.geo_generate.services.llm import GenerateLlmError

if TYPE_CHECKING:
    from app.geo_generate.services.article_generation.agent_trace import (
        ArticleAgentTrace,
    )
    from app.geo_generate.services.article_generation.context import (
        ArticleGenerationContext,
    )


def _resolve_settings(settings: Settings | None) -> Settings:
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def build_article_chat_model(settings: Settings | None = None) -> ChatOpenAI:
    """构建文章生成 Agent chat model（凭证复用 GEO_GENERATE_LLM_*）。

    model 为空时照传（由 prod fail-fast 与调用失败兜底）；单步传输重试由
    ``max_retries = MAX_ATTEMPTS - 1`` 承担，不引入 ``ChatOpenAI`` 子类。
    """
    cfg = _resolve_settings(settings)
    model = (getattr(cfg, "GEO_GENERATE_LLM_MODEL", "") or "").strip()
    base_url = (getattr(cfg, "GEO_GENERATE_LLM_BASE_URL", "") or "").rstrip("/")
    api_key = getattr(cfg, "GEO_GENERATE_LLM_API_KEY", "") or ""
    timeout = float(getattr(cfg, "GEO_GENERATE_LLM_TIMEOUT_SECONDS", 300))
    max_attempts = int(getattr(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", 3))
    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        temperature=0.7,
        max_retries=max(0, max_attempts - 1),
    )


def _strip_code_fence(text: str) -> str:
    """剥可选 ``` / ```markdown 等外层代码围栏；容忍前后空白/换行。"""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    first_newline = stripped.find("\n")
    if first_newline == -1:
        body = stripped[3:]
    else:
        body = stripped[first_newline + 1 :]
    if body.rstrip().endswith("```"):
        body = body[: body.rfind("```")]
    return body.strip()


def parse_final_article_output(content: str) -> GeneratedArticleOutput:
    """解析最终 AI 消息为 ``GeneratedArticleOutput``；失败抛受控 ``parse_error``。

    最终消息为 Markdown 文章：第一行一级标题 ``# 标题`` 作为 ``title``，
    其余行作为 ``content_markdown``。流程：strip -> 剥可选 ``` 围栏 ->
    提取 H1 -> ``model_validate``。
    """
    if not isinstance(content, str) or not content.strip():
        raise GenerateLlmError(
            "final article output is empty or not a string",
            retryable=False,
            code="parse_error",
        )
    text = _strip_code_fence(content)
    lines = text.splitlines()
    first_content_index = next(
        (i for i, line in enumerate(lines) if line.strip()), 0
    )
    heading = lines[first_content_index].strip()
    match = re.match(r"^#\s+(.+)$", heading)
    if match is None:
        raise GenerateLlmError(
            "final article output must start with an H1 title",
            retryable=False,
            code="parse_error",
        )
    body = "\n".join(lines[first_content_index + 1 :]).strip()
    try:
        return GeneratedArticleOutput.model_validate(
            {"title": match.group(1).strip(), "content_markdown": body}
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise GenerateLlmError(
            "final article output failed schema validation",
            retryable=False,
            code="parse_error",
        ) from exc


def run_article_agent(
    *,
    chat_model: BaseChatModel,
    kb_client: KnowledgeBaseClient,
    context: ArticleGenerationContext,
    prompts: ArticleGenerationPrompts,
    max_steps: int,
    trace: ArticleAgentTrace | None = None,
) -> GeneratedArticleOutput:
    """组装 ``search_knowledge`` 工具与 ReAct 图，在步数预算内执行并解析最终 JSON。

    ``context`` 仅用于构建工具：``competitor_brand_ids`` 取自
    ``context.competitors`` 的 ``brand_id``（转字符串后闭包绑定）。
    ``trace`` 非空时经 LangGraph 回调实时收集每轮轨迹（成功/失败均保留），
    并把系统/用户提示词注入记录在案。
    """
    competitor_brand_ids = tuple(
        str(competitor["brand_id"]) for competitor in context.competitors
    )
    tool = make_search_knowledge_tool(
        kb_client,
        target_brand_id=context.target_brand_id,
        competitor_brand_ids=competitor_brand_ids,
    )
    agent = create_react_agent(chat_model, [tool], prompt=prompts.system)
    invoke_config: dict[str, Any] = {"recursion_limit": max_steps * 2 + 3}
    if trace is not None:
        trace.record_prompts(prompts.system, prompts.user)
        invoke_config["callbacks"] = [ArticleAgentTraceHandler(trace)]
    try:
        result = agent.invoke(
            {"messages": [("user", prompts.user)]},
            # 实测 langgraph 0.6.11 生效下限更高，2n+3 才能允许 n 次检索轮（见 2026-08-17 决策）
            config=invoke_config,
        )
    except GraphRecursionError as exc:
        raise GenerateLlmError(
            "article generation exceeded step budget",
            retryable=False,
            code="budget_exceeded",
        ) from exc
    messages = result.get("messages") or []
    if not messages:
        raise GenerateLlmError(
            "article agent produced no messages",
            retryable=False,
            code="parse_error",
        )
    return parse_final_article_output(getattr(messages[-1], "content", None))


__all__ = [
    "build_article_chat_model",
    "parse_final_article_output",
    "run_article_agent",
]
