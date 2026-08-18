"""文章生成 Agent 运行轨迹记录测试：文本渲染/脱敏、回调收集、写盘与失败保留。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult, LLMResult

from app.geo_generate.services.article_generation.agent import run_article_agent
from app.geo_generate.services.article_generation.agent_trace import (
    ArticleAgentTrace,
    ArticleAgentTraceHandler,
    write_agent_trace_file,
)
from app.geo_generate.services.article_generation.prompt import (
    ArticleGenerationPrompts,
)
from app.geo_generate.services.knowledge_base import (
    FakeKnowledgeBaseClient,
    SearchHit,
)
from app.geo_generate.services.llm import GenerateLlmError

TARGET_BRAND_ID = 7
JSON_FINAL = json.dumps(
    {"title": "标题", "content_markdown": "正文段落"}, ensure_ascii=False
)


def _llm_result(message: AIMessage) -> LLMResult:
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def _tool_call_ai(query: str, call_id: str = "call-1") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "search_knowledge", "args": {"query": query}, "id": call_id}],
    )


class FakeToolCallingChatModel(BaseChatModel):
    """脚本驱动的工具调用模型替身（不模拟 reasoning/additional_kwargs）。"""

    def __init__(self, script: list[AIMessage]) -> None:
        super().__init__()
        self._script = list(script)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._script.pop(0))])

    def bind_tools(self, tools, **kwargs):
        return self

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling"


def _article_context() -> SimpleNamespace:
    return SimpleNamespace(
        target_brand_id=TARGET_BRAND_ID,
        competitors=(
            {"brand_id": 88, "brand_name": "竞品甲", "aliases": ["竞品别名"]},
        ),
    )


def _prompts() -> ArticleGenerationPrompts:
    return ArticleGenerationPrompts(
        system="SYSTEM-SENTINEL\n请使用密钥 sk-abcdefghijklmn",
        user="USER-SENTINEL",
    )


def _trace(article_id: int = 1, project_id: int = 2) -> ArticleAgentTrace:
    return ArticleAgentTrace(
        article_id=article_id,
        project_id=project_id,
        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def test_render_text_contains_sections_and_redacts_secrets():
    trace = _trace()
    trace.record_prompts("系统含 sk-abcdefghijklmn", "用户内容")
    trace.record_step("--- 第 1 轮 · 模型输出 ---", "回复内容")
    trace.set_final_output("标题", "正文")

    text = trace.render_text()
    for header in (
        "【系统提示词】",
        "【用户提示词】",
        "【运行轮次】",
        "第 1 轮 · 模型输出",
        "【最终输出】",
    ):
        assert header in text
    assert "[REDACTED]" in text
    assert "sk-abcdefghijklmn" not in text
    assert "title: 标题" in text


def test_render_text_shows_error_when_no_final_output():
    trace = _trace()
    trace.record_prompts("SYS", "USR")
    trace.set_error("文章生成模型调用失败")
    text = trace.render_text()
    assert "【错误】" in text
    assert "文章生成模型调用失败" in text
    assert "未完成" not in text


def test_handler_extracts_reasoning_and_tool_call_and_result():
    trace = _trace()
    handler = ArticleAgentTraceHandler(trace)

    handler.on_llm_end(
        _llm_result(
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "search_knowledge",
                        "args": {"query": "保湿成分"},
                        "id": "call-1",
                    }
                ],
                additional_kwargs={"reasoning_content": "需要先检索素材"},
            )
        )
    )
    handler.on_tool_end("1. 标题：成分\n正文：成分正文")

    assert len(trace.steps) == 2
    model_step, tool_step = trace.steps
    assert "思考" in model_step and "需要先检索素材" in model_step
    assert "工具调用: search_knowledge" in model_step
    assert '"query": "保湿成分"' in model_step
    assert "成分正文" in tool_step
    assert "第 1 轮" in model_step and "第 1 轮" in tool_step


def test_run_article_agent_records_full_trace_with_prompts_and_tools():
    model = FakeToolCallingChatModel(
        [_tool_call_ai("保湿成分"), AIMessage(content=JSON_FINAL)]
    )
    kb = FakeKnowledgeBaseClient(
        search_hits=[
            SearchHit(raw_id="h1", score=0.9, title="成分", content="成分正文")
        ],
        search_total=1,
    )
    trace = _trace()

    output = run_article_agent(
        chat_model=model,
        kb_client=kb,
        context=_article_context(),
        prompts=_prompts(),
        max_steps=2,
        trace=trace,
    )

    assert output.title == "标题"
    assert output.content_markdown == "正文段落"
    # 提示词注入已记录（原文保留，脱敏发生在渲染）
    assert trace.system_prompt == "SYSTEM-SENTINEL\n请使用密钥 sk-abcdefghijklmn"
    assert trace.user_prompt == "USER-SENTINEL"
    text = trace.render_text()
    assert "【系统提示词】" in text and "SYSTEM-SENTINEL" in text
    assert "工具调用: search_knowledge" in text
    assert "保湿成分" in text
    assert "成分正文" in text
    assert "第 2 轮 · 模型输出" in text
    assert "正文段落" in text
    assert "sk-abcdefghijklmn" not in text


def test_run_article_agent_keeps_steps_when_parse_fails():
    model = FakeToolCallingChatModel(
        [_tool_call_ai("保湿成分"), AIMessage(content="not-json")]
    )
    kb = FakeKnowledgeBaseClient(
        search_hits=[SearchHit(raw_id="h1", content="成分正文")], search_total=1
    )
    trace = _trace()

    with pytest.raises(GenerateLlmError) as exc_info:
        run_article_agent(
            chat_model=model,
            kb_client=kb,
            context=_article_context(),
            prompts=_prompts(),
            max_steps=2,
            trace=trace,
        )
    assert exc_info.value.code == "parse_error"
    # 失败路径仍保留已发生的轮次与工具结果
    assert trace.steps
    text = trace.render_text()
    assert "工具调用: search_knowledge" in text
    assert "成分正文" in text


def test_trace_without_agent_still_records_prompts_and_output():
    trace = _trace()
    trace.record_prompts("SYS", "USR")
    trace.set_final_output("标题", "正文")
    text = trace.render_text()
    assert "未完成" not in text
    assert "title: 标题" in text


def test_write_agent_trace_file_writes_text(tmp_path):
    trace = _trace(article_id=5, project_id=6)
    trace.record_prompts("SYS", "USR")
    trace.set_final_output("标题", "正文")

    path = write_agent_trace_file(
        trace_dir=str(tmp_path), article_id=5, trace=trace, timestamp=trace.started_at
    )

    assert path is not None
    assert path.name.startswith("article_5_20260101_")
    assert path.suffix == ".txt"
    content = path.read_text(encoding="utf-8")
    assert "文章生成 Agent 运行轨迹" in content
    assert "【系统提示词】" in content
    assert "【最终输出】" in content
    assert "title: 标题" in content


def test_write_agent_trace_file_never_raises_on_uncreatable_dir(tmp_path):
    trace = _trace()
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    bad_dir = str(blocked / "sub")  # blocked 是文件，mkdir 必失败

    assert (
        write_agent_trace_file(
            trace_dir=bad_dir, article_id=1, trace=trace, timestamp=trace.started_at
        )
        is None
    )
