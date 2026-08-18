"""文章生成 AgenticRAG agent 模块测试。

覆盖 ``build_article_chat_model`` 构造参数契约（与 ``build_skeleton_chat_model``
保持一致）、``search_knowledge`` RAG 工具契约矩阵（Task 2），以及 LangGraph 编排、
最终消息解析与步数预算（Task 4）。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from app.geo_generate.services.article_generation import agent as agent_module
from app.geo_generate.services.article_generation.agent import (
    parse_final_article_output,
    run_article_agent,
)
from app.geo_generate.services.article_generation.knowledge_tool import (
    KB_HIT_CONTENT_MAX_CHARS,
    KB_RESULT_TOTAL_MAX_CHARS,
    KB_SEARCH_LIMIT,
    make_search_knowledge_tool,
)
from app.geo_generate.services.article_generation.prompt import (
    ArticleGenerationPrompts,
    GeneratedArticleOutput,
)
from app.geo_generate.services.knowledge_base import (
    FakeKnowledgeBaseClient,
    KnowledgeBaseError,
    SearchHit,
)
from app.geo_generate.services.llm import GenerateLlmError


class _FakeChatOpenAI:
    """捕获构造参数的 ChatOpenAI 替身，避免真实实例化触碰环境与网络。"""

    def __init__(self, **kwargs):
        self.init_kwargs = kwargs


def _make_settings(**overrides) -> SimpleNamespace:
    values = {
        "GEO_GENERATE_LLM_MODEL": "",
        "GEO_GENERATE_LLM_BASE_URL": "",
        "GEO_GENERATE_LLM_API_KEY": "",
        "GEO_GENERATE_LLM_TIMEOUT_SECONDS": 300,
        "GEO_GENERATE_LLM_MAX_ATTEMPTS": 3,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_build_article_chat_model_max_retries_is_max_attempts_minus_one(
    monkeypatch,
):
    monkeypatch.setattr(agent_module, "ChatOpenAI", _FakeChatOpenAI)

    model = agent_module.build_article_chat_model(
        settings=_make_settings(GEO_GENERATE_LLM_MAX_ATTEMPTS=3)
    )
    assert model.init_kwargs["max_retries"] == 2

    model = agent_module.build_article_chat_model(
        settings=_make_settings(GEO_GENERATE_LLM_MAX_ATTEMPTS=1)
    )
    assert model.init_kwargs["max_retries"] == 0


def test_build_article_chat_model_temperature_zero(monkeypatch):
    monkeypatch.setattr(agent_module, "ChatOpenAI", _FakeChatOpenAI)

    model = agent_module.build_article_chat_model(settings=_make_settings())
    assert model.init_kwargs["temperature"] == 0


def test_build_article_chat_model_strips_trailing_slash_from_base_url(
    monkeypatch,
):
    monkeypatch.setattr(agent_module, "ChatOpenAI", _FakeChatOpenAI)

    model = agent_module.build_article_chat_model(
        settings=_make_settings(
            GEO_GENERATE_LLM_BASE_URL="https://example.test/v1/"
        )
    )
    assert model.init_kwargs["base_url"] == "https://example.test/v1"


def test_build_article_chat_model_unconfigured_model_passed_through(
    monkeypatch,
):
    """未配置 model 时空模型名照传，由 prod fail-fast 与调用失败兜底。"""
    monkeypatch.setattr(agent_module, "ChatOpenAI", _FakeChatOpenAI)

    model = agent_module.build_article_chat_model(
        settings=_make_settings(GEO_GENERATE_LLM_MODEL="")
    )
    assert model.init_kwargs["model"] == ""


# ---------------------------------------------------------------------------
# Task 2: search_knowledge RAG 工具契约矩阵
# ---------------------------------------------------------------------------

TARGET_BRAND_ID = 7
COMPETITOR_BRAND_IDS = ("cmp-a", "cmp-b")


def _make_search_tool(
    kb_client,
    *,
    target_brand_id: int = TARGET_BRAND_ID,
    competitor_brand_ids: tuple[str, ...] = COMPETITOR_BRAND_IDS,
):
    return make_search_knowledge_tool(
        kb_client,
        target_brand_id=target_brand_id,
        competitor_brand_ids=competitor_brand_ids,
    )


def _search_hit(**overrides) -> SearchHit:
    values = dict(
        raw_id="hit-1",
        score=0.85,
        title="示例标题",
        content="示例正文",
        brand_id=str(TARGET_BRAND_ID),
        resource_type="brand",
    )
    values.update(overrides)
    return SearchHit(**values)


def test_search_knowledge_brand_mode_forces_target_brand_id():
    kb = FakeKnowledgeBaseClient()
    tool = _make_search_tool(kb)

    assert tool.name == "search_knowledge"
    tool.invoke({"query": "保湿成分"})
    tool.invoke({"query": "舒缓", "resource_type": "brand", "brand_id": "cmp-a"})

    expected_calls = [
        {
            "query": "保湿成分",
            "brand_id": str(TARGET_BRAND_ID),
            "limit": KB_SEARCH_LIMIT,
            "filters": {"resource_type": "brand"},
        },
        {
            "query": "舒缓",
            "brand_id": str(TARGET_BRAND_ID),
            "limit": KB_SEARCH_LIMIT,
            "filters": {"resource_type": "brand"},
        },
    ]
    assert kb.search_calls == expected_calls


def test_search_knowledge_competitor_mode_uses_requested_competitor_brand_id():
    kb = FakeKnowledgeBaseClient(
        search_hits=[_search_hit(resource_type="competitor", brand_id="cmp-b")],
        search_total=1,
    )
    tool = _make_search_tool(kb)

    tool.invoke(
        {"query": "竞品玻尿酸", "resource_type": "competitor", "brand_id": "cmp-b"}
    )

    assert kb.search_calls == [
        {
            "query": "竞品玻尿酸",
            "brand_id": "cmp-b",
            "limit": KB_SEARCH_LIMIT,
            "filters": {"resource_type": "competitor"},
        }
    ]


def test_search_knowledge_validation_errors_return_controlled_text_without_search():
    kb = FakeKnowledgeBaseClient()
    tool = _make_search_tool(kb)

    cases = [
        ({"query": "保湿", "resource_type": "competitor"}, "brand_id"),
        (
            {"query": "保湿", "resource_type": "competitor", "brand_id": "outside-brand"},
            "竞品",
        ),
        ({"query": "保湿", "resource_type": "photo"}, "resource_type"),
        ({"query": "   ", "resource_type": "brand"}, "query"),
    ]
    for args, expected_fragment in cases:
        output = tool.invoke(args)
        assert isinstance(output, str) and output
        assert expected_fragment in output
        assert "Traceback" not in output

    assert kb.search_calls == []


class _FailingSearchClient:
    """search 抛 KnowledgeBaseError 的替身，模拟真实客户端失败且不触网。"""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.search_calls: list[dict] = []

    def search(self, *, query, brand_id=None, limit=20, **filters):
        self.search_calls.append(
            {
                "query": query,
                "brand_id": brand_id,
                "limit": limit,
                "filters": dict(filters),
            }
        )
        raise self._exc


def test_search_knowledge_kb_error_returns_controlled_text_without_leaking():
    api_key = "sk-live-abcdef123456"
    base_url = "http://kb-internal.example:8080"
    kb = _FailingSearchClient(
        KnowledgeBaseError(f"kb search failed status=500 url={base_url} key={api_key}")
    )
    tool = _make_search_tool(kb)

    output = tool.invoke({"query": "成分"})

    assert kb.search_calls
    assert "知识库检索" in output
    assert api_key not in output
    assert "kb-internal.example" not in output
    assert "status=500" not in output
    assert "Traceback" not in output


def test_search_knowledge_render_truncates_single_hit_content():
    long_content = "成分科普" * (KB_HIT_CONTENT_MAX_CHARS // 4 + 1)
    kb = FakeKnowledgeBaseClient(
        search_hits=[
            _search_hit(
                raw_id="hit-1", score=0.8501, title="成分科普", content=long_content
            ),
            _search_hit(
                raw_id="hit-2",
                score=None,
                title=None,
                content=None,
                brand_id=None,
                resource_type=None,
            ),
        ],
        search_total=2,
    )
    tool = _make_search_tool(kb)

    output = tool.invoke({"query": "成分"})

    assert "1. " in output
    assert "成分科普" in output
    assert "0.8501" in output
    assert "brand" in output
    content_line = output.split("正文：", 1)[1].split("\n", 1)[0]
    assert len(content_line) <= KB_HIT_CONTENT_MAX_CHARS
    assert long_content not in output


def test_search_knowledge_render_truncates_total_length():
    hits = [
        _search_hit(
            raw_id=f"hit-{i}",
            score=0.5,
            title=f"标题{i}",
            content="检索正文内容" * 200,
            resource_type="brand",
        )
        for i in range(20)
    ]
    kb = FakeKnowledgeBaseClient(search_hits=hits, search_total=20)
    tool = _make_search_tool(kb)

    output = tool.invoke({"query": "成分"})

    assert len(output) <= KB_RESULT_TOTAL_MAX_CHARS


def test_search_knowledge_no_hits_returns_no_results_text():
    kb = FakeKnowledgeBaseClient(search_hits=[], search_total=0)
    tool = _make_search_tool(kb)

    output = tool.invoke({"query": "完全不存在的内容"})

    assert output == "未检索到相关内容"


# ---------------------------------------------------------------------------
# Task 4: LangGraph 编排与最终消息解析
# ---------------------------------------------------------------------------

JSON_FINAL = json.dumps(
    {"title": "示例标题", "content_markdown": "# 示例正文"}, ensure_ascii=False
)


def _parse_error_content(cases: list[str | object]):
    """断言内容按受控 ``code="parse_error"`` 失败。"""
    for content in cases:
        with pytest.raises(GenerateLlmError) as excinfo:
            parse_final_article_output(content)  # type: ignore[arg-type]
        assert excinfo.value.code == "parse_error"
        assert excinfo.value.retryable is False


def test_parse_final_article_output_plain_json():
    output = parse_final_article_output(JSON_FINAL)

    assert isinstance(output, GeneratedArticleOutput)
    assert output.title == "示例标题"
    assert output.content_markdown == "# 示例正文"


def test_parse_final_article_output_strips_json_language_fence():
    content = f"```json\n{JSON_FINAL}\n```"
    output = parse_final_article_output(content)

    assert output.title == "示例标题"


def test_parse_final_article_output_strips_plain_fence():
    content = f"```\n{JSON_FINAL}\n```"
    output = parse_final_article_output(content)

    assert output.content_markdown == "# 示例正文"


def test_parse_final_article_output_tolerates_surrounding_blank_lines():
    content = f"\n\n```json\n{JSON_FINAL}\n```\n\n"
    output = parse_final_article_output(content)

    assert output.title == "示例标题"


def test_parse_final_article_output_invalid_json_raises_parse_error():
    _parse_error_content(["不是 JSON", "```json\nnot json\n```"])


def test_parse_final_article_output_missing_field_raises_parse_error():
    _parse_error_content([json.dumps({"title": "只有标题"})])


def test_parse_final_article_output_extra_field_raises_parse_error():
    payload = json.dumps(
        {"title": "标题", "content_markdown": "正文", "extra": 1},
        ensure_ascii=False,
    )
    _parse_error_content([payload])


def test_parse_final_article_output_blank_title_raises_parse_error():
    payload = json.dumps({"title": "   ", "content_markdown": "正文"})
    _parse_error_content([payload])


def test_parse_final_article_output_non_string_raises_parse_error():
    _parse_error_content([None, 123, {"title": "x"}])


class FakeToolCallingChatModel(BaseChatModel):
    """脚本式 tool-calling chat model：按序返回队列消息并记录收到的 messages。

    脚本耗尽后可通过 ``loop_tool_call=True`` 持续返回新的 ``search_knowledge``
    工具调用（每次唯一 id），用于步数预算测试。
    """

    _script: list[AIMessage] = PrivateAttr(default_factory=list)
    _seen: list[list[object]] = PrivateAttr(default_factory=list)
    _loop_tool_call: bool = PrivateAttr(default=False)

    def __init__(
        self, script: list[AIMessage] = (), *, loop_tool_call: bool = False
    ) -> None:
        super().__init__()
        self._script = list(script)
        self._loop_tool_call = loop_tool_call

    @property
    def seen_messages(self) -> list[list[object]]:
        return list(self._seen)

    def _generate(
        self, messages, stop=None, run_manager=None, **kwargs
    ) -> ChatResult:
        self._seen.append(list(messages))
        if self._script:
            message = self._script.pop(0)
        elif self._loop_tool_call:
            message = self._new_loop_tool_call_message()
        else:
            raise AssertionError("FakeToolCallingChatModel script exhausted")
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _new_loop_tool_call_message(self) -> AIMessage:
        call_id = f"loop-call-{len(self._seen)}"
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "search_knowledge",
                    "args": {"query": "持续检索"},
                    "id": call_id,
                }
            ],
        )

    def bind_tools(self, tools, *, tool_choice=None, strict=None, **kwargs):
        # 脚本式模型自行决定 tool_calls，绑定直接返回自身即可
        return self

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling"


def _article_context(*, competitors: tuple[dict, ...] = ()):
    """run_article_agent 仅消费 target_brand_id 与 competitors（duck typing）。"""
    return SimpleNamespace(
        target_brand_id=TARGET_BRAND_ID,
        competitors=competitors,
    )


def _tool_call_ai(
    *,
    query: str,
    call_id: str,
    resource_type: str | None = None,
    brand_id: str | None = None,
) -> AIMessage:
    args: dict[str, str] = {"query": query}
    if resource_type is not None:
        args["resource_type"] = resource_type
    if brand_id is not None:
        args["brand_id"] = brand_id
    return AIMessage(
        content="",
        tool_calls=[{"name": "search_knowledge", "args": args, "id": call_id}],
    )


def test_run_article_agent_multi_turn_retrieval_success():
    competitor_brand_id = 88
    kb = FakeKnowledgeBaseClient(
        search_hits=[
            _search_hit(
                raw_id="hit-1",
                score=0.9,
                title="玻尿酸",
                content="玻尿酸正文",
                resource_type="competitor",
                brand_id="88",
            ),
            _search_hit(
                raw_id="hit-2",
                score=0.8,
                title="保湿成分",
                content="保湿成分正文",
            ),
        ],
        search_total=2,
    )
    prompts = ArticleGenerationPrompts(system="SYSTEM-PROMPT", user="USER-PROMPT")
    script = [
        _tool_call_ai(
            query="玻尿酸",
            call_id="call-1",
            resource_type="competitor",
            brand_id="88",
        ),
        _tool_call_ai(query="保湿成分", call_id="call-2"),
        AIMessage(content=JSON_FINAL),
    ]
    model = FakeToolCallingChatModel(script)

    output = run_article_agent(
        chat_model=model,
        kb_client=kb,
        context=_article_context(
            competitors=(
                {
                    "brand_id": competitor_brand_id,
                    "brand_name": "竞品甲",
                    "aliases": ["竞品别名"],
                },
            )
        ),
        prompts=prompts,
        # Fix A 后预算语义：max_steps=2（recursion_limit=7）已能容纳 2 次检索轮 + 最终回答
        max_steps=2,
    )

    assert isinstance(output, GeneratedArticleOutput)
    assert output.title == "示例标题"
    assert output.content_markdown == "# 示例正文"
    assert len(kb.search_calls) == 2
    assert kb.search_calls[0]["brand_id"] == "88"
    assert kb.search_calls[0]["filters"] == {"resource_type": "competitor"}
    assert kb.search_calls[1]["brand_id"] == str(TARGET_BRAND_ID)
    assert kb.search_calls[1]["filters"] == {"resource_type": "brand"}


def test_run_article_agent_system_and_user_prompt_enter_graph():
    prompts = ArticleGenerationPrompts(system="SYSTEM-PROMPT", user="USER-PROMPT")
    script = [AIMessage(content=JSON_FINAL)]
    model = FakeToolCallingChatModel(script)

    run_article_agent(
        chat_model=model,
        kb_client=FakeKnowledgeBaseClient(),
        context=_article_context(),
        prompts=prompts,
        max_steps=2,
    )

    first_call = model.seen_messages[0]
    assert isinstance(first_call[0], SystemMessage)
    assert first_call[0].content == prompts.system
    assert isinstance(first_call[1], HumanMessage)
    assert first_call[1].content == prompts.user


def test_run_article_agent_tool_message_flows_back_to_model():
    kb = FakeKnowledgeBaseClient(
        search_hits=[
            _search_hit(
                raw_id="hit-1", score=0.9, title="保湿成分", content="保湿成分正文"
            ),
        ],
        search_total=1,
    )
    prompts = ArticleGenerationPrompts(system="SYS", user="USR")
    script = [
        _tool_call_ai(query="保湿成分", call_id="call-1"),
        AIMessage(content=JSON_FINAL),
    ]
    model = FakeToolCallingChatModel(script)

    run_article_agent(
        chat_model=model,
        kb_client=kb,
        context=_article_context(),
        prompts=prompts,
        max_steps=2,
    )

    second_call = model.seen_messages[1]
    tool_messages = [
        msg for msg in second_call if isinstance(msg, ToolMessage)
    ]
    assert tool_messages
    assert "保湿成分" in tool_messages[0].content


def test_run_article_agent_budget_exceeded_is_controlled():
    kb = FakeKnowledgeBaseClient()
    prompts = ArticleGenerationPrompts(system="SYS", user="USR")
    max_steps = 2
    model = FakeToolCallingChatModel(loop_tool_call=True)

    with pytest.raises(GenerateLlmError) as excinfo:
        run_article_agent(
            chat_model=model,
            kb_client=kb,
            context=_article_context(),
            prompts=prompts,
            max_steps=max_steps,
        )

    # max_steps=2 -> recursion_limit=2*2+3=7：langgraph 0.6.11 以 agent/tools 节点各计
    # 一步，无限工具调用会在第 4 次模型调用后被步数预算截断收尾（Fix A 实测结论）。
    assert excinfo.value.code == "budget_exceeded"
    assert excinfo.value.retryable is False
    # 语义断言：循环终止且模型调用次数有界
    assert 0 < len(model.seen_messages) <= max_steps + 2
    # 版本锁定计数（依赖 langgraph 0.6.11 的 step 计数，升级 langgraph 时重新校准）
    assert len(model.seen_messages) == max_steps + 2


def test_run_article_agent_recursion_limit_maps_max_steps(monkeypatch):
    """预算映射：recursion_limit = max_steps * 2 + 3（对齐 langgraph 0.6.11 实测生效下限）。"""
    captured: dict = {}

    class _ConfigCapturingAgent:
        def __init__(self, model, tools, *, prompt=None):
            pass

        def invoke(self, state, config=None):
            captured["config"] = config
            return {"messages": [AIMessage(content=JSON_FINAL)]}

    monkeypatch.setattr(agent_module, "create_react_agent", _ConfigCapturingAgent)

    run_article_agent(
        chat_model=FakeToolCallingChatModel(),
        kb_client=FakeKnowledgeBaseClient(),
        context=_article_context(),
        prompts=ArticleGenerationPrompts(system="SYS", user="USR"),
        max_steps=3,
    )

    assert captured["config"] == {"recursion_limit": 3 * 2 + 3}


def test_run_article_agent_final_message_not_json_raises_parse_error():
    prompts = ArticleGenerationPrompts(system="SYS", user="USR")
    script = [
        _tool_call_ai(query="保湿成分", call_id="call-1"),
        AIMessage(content="不是 JSON 的结果"),
    ]
    model = FakeToolCallingChatModel(script)

    with pytest.raises(GenerateLlmError) as excinfo:
        run_article_agent(
            chat_model=model,
            kb_client=FakeKnowledgeBaseClient(),
            context=_article_context(),
            prompts=prompts,
            max_steps=2,
        )

    assert excinfo.value.code == "parse_error"
    assert excinfo.value.retryable is False
