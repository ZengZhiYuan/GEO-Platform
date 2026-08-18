"""文章生成 Agent 运行轨迹记录。

默认开启：每篇文章把 agent 运行全过程写为人类可读的纯文本文件——系统/用户
提示词注入、每轮模型输出（含思考过程与工具调用）、工具检索结果、最终输出或
错误。写入统一脱敏；写盘失败只告警，不影响生成业务。

捕获方式：LangGraph 回调（``BaseCallbackHandler``）实时收集每轮消息，保证
失败路径（模型错误、超预算）也能保留已发生的中间轮次。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from app.core.logging import redact_sensitive_text

logger = logging.getLogger(__name__)

_SEP = "=" * 68


def _redact(text: str) -> str:
    """写入前统一脱敏（sk-*/Bearer/token 等）。"""
    return redact_sensitive_text(text)


def _extract_reasoning(message: Any) -> str:
    """尽力提取模型思考内容；缺失返回空串（deepseek 系经 openai 适配器放在
    ``additional_kwargs["reasoning_content"]``，部分实现直接暴露同名属性）。"""
    kwargs = getattr(message, "additional_kwargs", None) or {}
    reasoning = kwargs.get("reasoning_content")
    if reasoning:
        return str(reasoning)
    return str(getattr(message, "reasoning_content", "") or "")


def _format_args(args: dict[str, Any]) -> str:
    try:
        return json.dumps(args, ensure_ascii=False)
    except TypeError:
        return str(args)


@dataclass
class ArticleAgentTrace:
    """一次文章生成的轨迹收集器；每篇一个实例，无共享状态。"""

    article_id: int
    project_id: int
    started_at: datetime
    system_prompt: str = ""
    user_prompt: str = ""
    steps: list[str] = field(default_factory=list)
    final_output: str | None = None
    error_summary: str | None = None

    def record_prompts(self, system: str, user: str) -> None:
        self.system_prompt = system
        self.user_prompt = user

    def record_step(self, heading: str, body: str) -> None:
        self.steps.append(f"{heading}\n{body or '（空）'}")

    def set_final_output(self, title: str, content_markdown: str) -> None:
        self.final_output = f"title: {title}\n\ncontent_markdown:\n{content_markdown}"

    def set_error(self, summary: str) -> None:
        self.error_summary = summary

    def render_text(self) -> str:
        """渲染为人类可读纯文本（非 JSON），各段统一脱敏。"""
        lines = [
            _SEP,
            "文章生成 Agent 运行轨迹",
            f"时间: {self.started_at.isoformat()}",
            f"article_id: {self.article_id}  project_id: {self.project_id}",
            _SEP,
            "",
            "【系统提示词】",
            _redact(self.system_prompt) or "（无）",
            "",
            "【用户提示词】",
            _redact(self.user_prompt) or "（无）",
        ]
        if self.steps:
            lines += [
                "",
                _SEP,
                "【运行轮次】",
                _SEP,
            ]
            for step in self.steps:
                lines += ["", step]
        lines += [
            "",
            _SEP,
        ]
        if self.final_output is not None:
            lines += ["【最终输出】", _redact(self.final_output)]
        elif self.error_summary is not None:
            lines += ["【错误】", _redact(self.error_summary)]
        else:
            lines += ["【结果】未完成（无最终输出）"]
        lines.append(_SEP)
        return "\n".join(lines)


class ArticleAgentTraceHandler(BaseCallbackHandler):
    """LangGraph 回调：把每轮模型输出与工具结果追加进 ``ArticleAgentTrace``。

    ``on_llm_end`` 记录模型消息（思考/回复/工具调用），``on_tool_end`` 记录对应
    工具检索结果；两者按轮次序号归组。实测 langgraph 0.6.11 下 ``on_chat_model_end``
    不触发，故用 ``on_llm_end``（两者 response 均为 LLMResult 类，仅 generations
    层级不同）。
    """

    def __init__(self, trace: ArticleAgentTrace) -> None:
        self.trace = trace
        self._step_index = 0

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        try:
            message = response.generations[0][0].message
        except (AttributeError, IndexError, TypeError):
            return
        self._step_index += 1
        parts: list[str] = []
        reasoning = _extract_reasoning(message)
        if reasoning:
            parts.append(f"思考:\n{reasoning}")
        content = getattr(message, "content", "") or ""
        if content:
            parts.append(f"回复:\n{content}")
        tool_calls = getattr(message, "tool_calls", None) or []
        for call in tool_calls:
            name = call.get("name") or ""
            args = call.get("args") or {}
            parts.append(f"工具调用: {name} 参数: {_format_args(args)}")
        if not parts:
            parts.append("（空消息）")
        self.trace.record_step(
            f"--- 第 {self._step_index} 轮 · 模型输出 ---", "\n".join(parts)
        )

    def on_tool_end(self, output: Any, **kwargs: Any) -> None:
        content = getattr(output, "content", None)
        if isinstance(content, str) and content.strip():
            text = content
        else:
            text = output if isinstance(output, str) else str(output)
        self.trace.record_step(
            f"--- 第 {self._step_index} 轮 · 工具结果 ---", text
        )


def write_agent_trace_file(
    *,
    trace_dir: str,
    article_id: int,
    trace: ArticleAgentTrace,
    timestamp: datetime,
) -> Path | None:
    """把轨迹写为 ``article_{id}_{时间戳}.txt``；失败仅告警不抛出。"""
    try:
        directory = Path(trace_dir)
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"article_{article_id}_{timestamp.strftime('%Y%m%d_%H%M%S')}.txt"
        path = directory / filename
        path.write_text(trace.render_text(), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001 — 轨迹写盘失败不影响生成业务
        logger.warning(
            "[文章生成] 运行轨迹写盘失败 article_id=%s dir=%s",
            article_id,
            trace_dir,
            exc_info=True,
        )
        return None


__all__ = [
    "ArticleAgentTrace",
    "ArticleAgentTraceHandler",
    "write_agent_trace_file",
]
