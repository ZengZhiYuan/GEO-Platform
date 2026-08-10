"""Task P0-2 / O5：AI 生成辅助接口测试。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.geo_monitoring.agents.llm import AgentLLMConfig, create_agent_llm_client
from app.geo_monitoring.schemas import (
    AiBrandWordsGenerateIn,
    AiCompetitorsGenerateIn,
    AiQuestionsGenerateIn,
)
from app.geo_monitoring.services import ai_generation as ai_generation_service
from tests.geo_monitoring.agents.test_llm import FakeTransport, _completion
from tests.test_config import make_settings

_LLM_API_KEY = "sk-agent-test-secret"
_LLM_BASE_URL = "https://agent-llm.test/v1"
_LLM_MODEL = "agent-model"

_VALID_QUESTION_PROMPT_TYPES = {
    "brand_sentiment",
    "brand_info",
    "category_sentiment",
    "competitor_comparison",
    "category_recommendation",
}

_LIBRARY_OTHER_BRAND_MARKERS = ("只有河南", "宋城演艺")


def _llm_settings(**overrides: Any):
    return make_settings(
        AGENT_LLM_BASE_URL=_LLM_BASE_URL,
        AGENT_LLM_API_KEY=_LLM_API_KEY,
        AGENT_LLM_MODEL=_LLM_MODEL,
        AI_GENERATION_LLM_ENABLED=True,
        AI_GENERATION_TIMEOUT_SECONDS=5,
        AI_GENERATION_MAX_INPUT_CHARS=500,
        **overrides,
    )


def _llm_client(responses: list[Any]):
    config = AgentLLMConfig(
        base_url=_LLM_BASE_URL,
        api_key=_LLM_API_KEY,
        model=_LLM_MODEL,
        timeout_seconds=5.0,
        max_attempts=1,
        max_input_chars=500,
    )
    return create_agent_llm_client(config, transport=FakeTransport(responses))


_SONGCHENG_BASE = {
    "brand_name": "杭州宋城",
    "category": "文旅演艺",
    "region": "杭州",
    "official_domain": "https://www.hzsongcheng.com",
}

_COMPETITORS_LLM_PAYLOAD = {
    "competitors": [
        {
            "brand_name": "印象西湖",
            "competitor_words": ["印象西湖", "印象西湖演出"],
            "official_domain": None,
        },
        {
            "brand_name": "只有河南·戏剧幻城",
            "competitor_words": ["只有河南", "戏剧幻城"],
            "official_domain": "https://www.onlyhenan.com",
        },
    ]
}


def _mock_competitors_llm(monkeypatch, payload: dict | None = None) -> None:
    llm_payload = payload or _COMPETITORS_LLM_PAYLOAD
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: _llm_client(
            [_completion(json.dumps(llm_payload, ensure_ascii=False))]
        ),
    )


def test_brand_words_generate_rejects_empty_brand_name(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/brand-words:generate",
        json={"brand_name": "   "},
    ).json()
    assert response["code"] == 422


def test_brand_words_generate_songcheng_example(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/brand-words:generate",
        json={**_SONGCHENG_BASE, "limit": 10},
    ).json()
    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    words = response["data"]["brand_words"]
    assert words[0] == "杭州宋城"
    assert "杭州宋城" in words
    assert "宋城千古情" in words
    assert "宋城" in words
    assert len(words) == len(set(words))
    assert all(word.strip() for word in words)


def test_brand_words_generate_respects_limit_one(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/brand-words:generate",
        json={**_SONGCHENG_BASE, "limit": 1},
    ).json()
    assert response["code"] == 0
    words = response["data"]["brand_words"]
    assert words == ["杭州宋城"]


def test_competitors_generate_songcheng_example(client, project_id, monkeypatch):
    _mock_competitors_llm(monkeypatch)
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/competitors:generate",
        json={**_SONGCHENG_BASE, "limit": 5},
    ).json()
    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    competitors = response["data"]["competitors"]
    names = {item["brand_name"] for item in competitors}
    assert "印象西湖" in names
    assert "只有河南·戏剧幻城" in names
    assert "杭州宋城" not in names
    assert "宋城演艺" not in names
    assert "宋城" not in names
    for item in competitors:
        assert item["brand_name"] in item["competitor_words"]
        assert len(item["competitor_words"]) == len(set(item["competitor_words"]))


def test_questions_generate_songcheng_example(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            **_SONGCHENG_BASE,
            "competitors": ["印象西湖", "只有河南·戏剧幻城"],
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert response["data"]["generation_method"] == "rule_fallback"
    assert len(groups) == 5
    assert {g["prompt_type"] for g in groups} == _VALID_QUESTION_PROMPT_TYPES
    # brand 模式规则回退：每个 group 仅含一个 core_keyword，且为行业兜底值
    assert all(len(g["core_keywords"]) == 1 for g in groups)
    assert all(
        g["core_keywords"][0]["core_keyword"] == "文旅演艺" for g in groups
    )
    assert [len(g["core_keywords"][0]["questions"]) for g in groups] == [5, 5, 5, 5, 5]
    all_texts = [
        item["prompt_text"]
        for g in groups
        for keyword in g["core_keywords"]
        for item in keyword["questions"]
    ]
    assert any("杭州宋城" in t for t in all_texts)


def test_questions_rule_fallback_with_is_use_model_true(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    groups = response["data"]["groups"]
    assert len(groups) == 5
    # 每个意图 limit=5，5 个意图共 25 条
    assert sum(
        len(keyword["questions"])
        for g in groups
        for keyword in g["core_keywords"]
    ) == 25
    # prompt_type 现在挂在 group 上（问题项不再携带）
    assert all(g["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES for g in groups)
    for g in groups:
        for keyword in g["core_keywords"]:
            for item in keyword["questions"]:
                for marker in _LIBRARY_OTHER_BRAND_MARKERS:
                    assert marker not in item["prompt_text"]


def test_questions_generate_limit_greater_than_five(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 7,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert len(groups) == 5
    # limit=7 上限：每个 group 仅一个 core_keyword，其问题数为 7
    assert [len(g["core_keywords"][0]["questions"]) for g in groups] == [7, 7, 7, 7, 7]
    # prompt_type 现在挂在 group 上
    assert all(g["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES for g in groups)


def test_questions_generate_respects_limit(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "competitors": ["印象西湖"],
            "limit": 3,
        },
    ).json()
    assert response["code"] == 0
    # limit=3 上限：每个 group 仅一个 core_keyword，其问题数为 3
    assert [
        len(g["core_keywords"][0]["questions"])
        for g in response["data"]["groups"]
    ] == [3, 3, 3, 3, 3]


def test_questions_generate_schema_defaults():
    payload = AiQuestionsGenerateIn(brand_name="杭州宋城", competitors=["印象西湖"])
    assert payload.industry == "文旅演艺"
    assert payload.is_use_model is True
    assert payload.limit == 2


def test_questions_generate_without_template_when_is_use_model_false(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "competitors": ["印象西湖"],
            "is_use_model": False,
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert len(groups) == 5
    assert {g["prompt_type"] for g in groups} == {
        "brand_sentiment",
        "brand_info",
        "category_sentiment",
        "competitor_comparison",
        "category_recommendation",
    }


def test_ai_generation_does_not_persist_monitor_setup(client, project_id, monkeypatch):
    _mock_competitors_llm(monkeypatch)
    before = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert before["brand"] is None

    client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/brand-words:generate",
        json={"brand_name": "杭州宋城", "category": "文旅演艺", "limit": 5},
    )
    client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/competitors:generate",
        json={"brand_name": "杭州宋城", "category": "文旅演艺", "region": "杭州", "limit": 5},
    )
    client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "limit": 5,
        },
    )

    after = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert after["brand"] is None
    assert after["competitors"] == []
    assert after["ai_questions"] == []


def test_ai_generation_returns_404_for_missing_project(client):
    response = client.post(
        "/api/geo-monitoring/projects/99999/ai/brand-words:generate",
        json={"brand_name": "杭州宋城"},
    ).json()
    assert response["code"] == 40400


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/geo-monitoring/projects/{project_id}/ai/brand-words:generate",
        "/api/v1/geo-monitoring/projects/{project_id}/ai/competitors:generate",
        "/api/v1/geo-monitoring/projects/{project_id}/ai/questions:generate",
    ],
)
def test_ai_generation_routes_available_on_v1_prefix(client, project_id, path, monkeypatch):
    if "competitors" in path:
        _mock_competitors_llm(monkeypatch)
    body = {
        "brand_name": "杭州宋城",
        "industry": "文旅演艺",
        "region": "杭州",
        "competitors": ["印象西湖"],
        "limit": 3,
    }
    response = client.post(path.format(project_id=project_id), json=body).json()
    assert response["code"] == 0
    assert response["data"]


_GLOBAL_AI_PATHS = (
    "/api/geo-monitoring/ai/brand-words:generate",
    "/api/geo-monitoring/ai/competitors:generate",
    "/api/geo-monitoring/ai/questions:generate",
)

_GLOBAL_AI_V1_PATHS = (
    "/api/v1/geo-monitoring/ai/brand-words:generate",
    "/api/v1/geo-monitoring/ai/competitors:generate",
    "/api/v1/geo-monitoring/ai/questions:generate",
)

_GLOBAL_AI_BODY = {
    "brand_name": "杭州宋城",
    "industry": "文旅演艺",
    "region": "杭州",
    "competitors": ["印象西湖", "只有河南·戏剧幻城"],
    "limit": 5,
}


def test_global_brand_words_generate_without_project_id(client):
    response = client.post(
        "/api/geo-monitoring/ai/brand-words:generate",
        json={**_SONGCHENG_BASE, "limit": 10},
    ).json()
    assert response["code"] == 0
    words = response["data"]["brand_words"]
    assert words[0] == "杭州宋城"
    assert "宋城千古情" in words


def test_global_competitors_generate_without_project_id(client, monkeypatch):
    _mock_competitors_llm(monkeypatch)
    response = client.post(
        "/api/geo-monitoring/ai/competitors:generate",
        json={**_SONGCHENG_BASE, "limit": 5},
    ).json()
    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    names = {item["brand_name"] for item in response["data"]["competitors"]}
    assert "印象西湖" in names
    assert "杭州宋城" not in names


def test_global_competitors_generate_returns_error_when_llm_unavailable(
    client, monkeypatch
):
    from app.core.exceptions import BusinessException

    def _raise_unavailable(*args, **kwargs):
        raise BusinessException(
            message="竞品生成失败，请稍后重试",
            code=50302,
            status_code=503,
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        _raise_unavailable,
    )

    response = client.post(
        "/api/geo-monitoring/ai/competitors:generate",
        json={**_SONGCHENG_BASE, "limit": 5},
    )

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == 50302
    assert body["data"] is None


def test_global_questions_generate_without_project_id(client):
    response = client.post(
        "/api/geo-monitoring/ai/questions:generate",
        json={
            **_SONGCHENG_BASE,
            "competitors": ["印象西湖", "只有河南·戏剧幻城"],
            "limit": 5,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert groups
    assert groups[0]["prompt_type"]
    assert groups[0]["prompt_type_label"]
    assert groups[0]["core_keywords"]
    assert groups[0]["core_keywords"][0]["questions"][0]["sequence"] == 1


@pytest.mark.parametrize("path", _GLOBAL_AI_V1_PATHS)
def test_global_ai_generation_routes_available_on_v1_prefix(client, path, monkeypatch):
    if "competitors" in path:
        _mock_competitors_llm(monkeypatch)
    response = client.post(path, json=_GLOBAL_AI_BODY).json()
    assert response["code"] == 0
    assert response["data"]
    if "questions" in path:
        groups = response["data"]["groups"]
        assert groups
        assert groups[0]["prompt_type"]
        assert groups[0]["prompt_type_label"]
        assert groups[0]["core_keywords"]
        assert groups[0]["core_keywords"][0]["questions"][0]["sequence"] == 1


def test_global_ai_generation_does_not_create_or_modify_projects(client, monkeypatch):
    before_total = client.get("/api/geo-monitoring/projects").json()["data"]["total"]

    for path in _GLOBAL_AI_PATHS:
        if "competitors" in path:
            _mock_competitors_llm(monkeypatch)
        response = client.post(path, json=_GLOBAL_AI_BODY).json()
        assert response["code"] == 0

    after_total = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after_total == before_total


def test_brand_words_llm_success_uses_structured_output():
    payload = AiBrandWordsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        limit=5,
    )
    llm_payload = {
        "brand_words": ["杭州宋城", "宋城千古情", "宋城演艺", "千古情", "宋城"],
    }
    client = _llm_client(
        [_completion(json.dumps(llm_payload, ensure_ascii=False))]
    )

    result = ai_generation_service.generate_brand_words(
        payload,
        settings=_llm_settings(),
        llm_client=client,
    )

    assert result["generation_method"] == "llm"
    assert result["brand_words"] == llm_payload["brand_words"]


def test_brand_words_llm_failure_falls_back_to_rules():
    payload = AiBrandWordsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        limit=10,
    )
    from openai import APITimeoutError
    import httpx

    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    client = _llm_client([APITimeoutError(request)])

    result = ai_generation_service.generate_brand_words(
        payload,
        settings=_llm_settings(),
        llm_client=client,
    )

    assert result["generation_method"] == "rule_fallback"
    assert result["brand_words"][0] == "杭州宋城"
    assert "宋城千古情" in result["brand_words"]


def test_brand_words_llm_invalid_output_falls_back_to_rules():
    payload = AiBrandWordsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        limit=10,
    )
    client = _llm_client(
        [
            _completion('{"brand_words": "not-a-list"}'),
            _completion('{"brand_words": "still-not-a-list"}'),
        ]
    )

    result = ai_generation_service.generate_brand_words(
        payload,
        settings=_llm_settings(),
        llm_client=client,
    )

    assert result["generation_method"] == "rule_fallback"
    assert "宋城千古情" in result["brand_words"]


def test_ai_generation_failure_records_unscoped_request_source():
    import httpx
    from openai import APITimeoutError

    from app.core.llm_failure_log import LLMFailureSource

    captured = []
    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    config = AgentLLMConfig(
        base_url=_LLM_BASE_URL,
        api_key=_LLM_API_KEY,
        model=_LLM_MODEL,
        timeout_seconds=5.0,
        max_attempts=1,
        max_input_chars=500,
    )
    client = create_agent_llm_client(
        config,
        transport=FakeTransport([APITimeoutError(request)]),
        failure_sink=captured.append,
    )
    payload = AiBrandWordsGenerateIn(brand_name="杭州宋城", category="文旅演艺", limit=5)

    result = ai_generation_service.generate_brand_words(
        payload,
        settings=_llm_settings(),
        llm_client=client,
    )

    assert result["generation_method"] == "rule_fallback"
    assert len(captured) == 1
    assert captured[0].source == LLMFailureSource.GEO_MONITORING_AI_GENERATION.value
    assert captured[0].operation == "generate_brand_words"
    assert captured[0].biz_type == "ai_generation_request"
    assert captured[0].biz_id == captured[0].call_id


def test_ai_generation_llm_error_does_not_leak_api_key(caplog):
    payload = AiBrandWordsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        limit=5,
    )
    from openai import APITimeoutError
    import httpx

    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    client = _llm_client([APITimeoutError(request)])

    with caplog.at_level("WARNING"):
        result = ai_generation_service.generate_brand_words(
            payload,
            settings=_llm_settings(),
            llm_client=client,
        )

    assert result["generation_method"] == "rule_fallback"
    joined = " ".join(record.message for record in caplog.records)
    assert _LLM_API_KEY not in joined
    assert "sk-" not in joined


def test_competitors_llm_client_uses_ai_generation_max_attempts(monkeypatch):
    captured: dict[str, AgentLLMConfig] = {}
    sentinel = object()

    def fake_create_agent_llm_client(config: AgentLLMConfig, **kwargs: Any):
        captured["config"] = config
        return sentinel

    monkeypatch.setattr(
        ai_generation_service,
        "create_agent_llm_client",
        fake_create_agent_llm_client,
    )

    client = ai_generation_service._require_competitors_llm_client(
        _llm_settings(
            AGENT_LLM_MAX_ATTEMPTS=4,
            AI_GENERATION_MAX_ATTEMPTS=1,
            AGENT_LLM_RETRY_BASE_SECONDS=0.1,
            AGENT_LLM_RETRY_MAX_DELAY_SECONDS=0.2,
            AGENT_LLM_RETRY_JITTER_SECONDS=0.03,
        )
    )

    assert client is sentinel
    config = captured["config"]
    assert config.max_attempts == 1
    assert config.retry_base_seconds == pytest.approx(0.1)
    assert config.retry_max_delay_seconds == pytest.approx(0.2)
    assert config.retry_jitter_seconds == pytest.approx(0.03)


def test_competitors_llm_success(client, project_id, monkeypatch):
    _mock_competitors_llm(monkeypatch)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/competitors:generate",
        json={**_SONGCHENG_BASE, "limit": 5},
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    names = {item["brand_name"] for item in response["data"]["competitors"]}
    assert names == {"印象西湖", "只有河南·戏剧幻城"}


def test_competitors_llm_failure_raises_error():
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        region="杭州",
        limit=5,
    )
    from openai import APITimeoutError
    import httpx

    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    client = _llm_client([APITimeoutError(request)])

    from app.core.exceptions import BusinessException

    with pytest.raises(BusinessException) as exc_info:
        ai_generation_service.generate_competitors(
            payload,
            settings=_llm_settings(),
            llm_client=client,
        )

    assert exc_info.value.code == 50302


def test_competitors_llm_disabled_raises_error():
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        region="杭州",
        limit=5,
    )

    from app.core.exceptions import BusinessException

    settings = make_settings(
        AGENT_LLM_BASE_URL=_LLM_BASE_URL,
        AGENT_LLM_API_KEY=_LLM_API_KEY,
        AGENT_LLM_MODEL=_LLM_MODEL,
        AI_GENERATION_LLM_ENABLED=False,
        AI_GENERATION_TIMEOUT_SECONDS=5,
        AI_GENERATION_MAX_INPUT_CHARS=500,
    )

    with pytest.raises(BusinessException) as exc_info:
        ai_generation_service.generate_competitors(
            payload,
            settings=settings,
        )

    assert exc_info.value.code == 50302


def test_competitors_llm_invalid_output_raises_error():
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        region="杭州",
        limit=5,
    )
    client = _llm_client(
        [
            _completion('{"competitors": "not-a-list"}'),
            _completion('{"competitors": "still-not-a-list"}'),
        ]
    )

    from app.core.exceptions import BusinessException

    with pytest.raises(BusinessException) as exc_info:
        ai_generation_service.generate_competitors(
            payload,
            settings=_llm_settings(),
            llm_client=client,
        )

    assert exc_info.value.code == 50302


def test_questions_llm_success(client, project_id, monkeypatch):
    captured: dict[str, str] = {}

    async def _capture_generate_structured(
        *, client, template_key, variables, output_schema, agent_code, extra_body=None, project_id=None, tenant_id=None
    ):
        captured.update(variables)
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            AiGeneratedQuestionLLMItem,
            AiQuestionsGroupLLMItem,
            AiQuestionsLLMOutput,
        )

        return AgentLLMResult(
            parsed=AiQuestionsLLMOutput(
                groups=[
                    AiQuestionsGroupLLMItem(
                        core_keyword="千古情",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="杭州宋城千古情好看吗？",
                                prompt_type="brand_sentiment",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情演出多长时间？",
                                prompt_type="brand_info",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情门票价格是多少？",
                                prompt_type="brand_info",
                            ),
                        ],
                    ),
                    AiQuestionsGroupLLMItem(
                        core_keyword="夜游",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="杭州晚上有什么演出推荐？",
                                prompt_type="category_recommendation",
                            ),
                        ],
                    ),
                    AiQuestionsGroupLLMItem(
                        core_keyword="空组",
                        questions=[],
                    ),
                ]
            ),
            prompt_version="1.3.0",
            input_metadata={},
            model="agent-model",
            prompt_tokens=1,
            completion_tokens=1,
            raw_text="{}",
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_build_ai_generation_llm_client",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_get_ai_generation_settings",
        lambda: _llm_settings(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_generate_structured",
        _capture_generate_structured,
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    assert [group["prompt_type"] for group in groups] == [
        "brand_sentiment",
        "brand_info",
        "category_recommendation",
    ]
    assert [group["prompt_type_label"] for group in groups] == [
        "品牌情绪",
        "品牌信息",
        "品类推荐",
    ]

    brand_info = groups[1]
    assert brand_info["core_keywords"] == [
        {
            "core_keyword": "千古情",
            "questions": [
                {"sequence": 1, "prompt_text": "千古情演出多长时间？"},
            ],
        }
    ]
    assert all("core_keyword" not in group for group in groups)
    assert all("prompt_type" not in item for group in groups
               for keyword in group["core_keywords"]
               for item in keyword["questions"])
    assert captured["industry"] == "文旅演艺"
    assert captured["is_use_model"] == "是"
    assert captured["brand_name"] == "杭州宋城"
    assert captured["region"] == "杭州"
    assert captured["limit"] == "2"
    assert "印象西湖" in captured["competitors"]
    assert "模板问题=" in captured["reference_templates"]
    reference_lines = [
        line
        for line in captured["reference_templates"].splitlines()
        if line.startswith("- ")
    ]
    assert 1 <= len(reference_lines) <= 5


def test_questions_llm_success_merges_same_prompt_type_core_keywords(
    client, project_id, monkeypatch
):
    async def _generate_same_intent(
        *, client, template_key, variables, output_schema, agent_code, extra_body=None, project_id=None, tenant_id=None
    ):
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            AiGeneratedQuestionLLMItem,
            AiQuestionsGroupLLMItem,
            AiQuestionsLLMOutput,
        )

        return AgentLLMResult(
            parsed=AiQuestionsLLMOutput(
                groups=[
                    AiQuestionsGroupLLMItem(
                        core_keyword="千古情",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情值得看吗？",
                                prompt_type="category_recommendation",
                            ),
                        ],
                    ),
                    AiQuestionsGroupLLMItem(
                        core_keyword="夜游",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="杭州夜游有什么推荐？",
                                prompt_type="category_recommendation",
                            ),
                        ],
                    ),
                ]
            ),
            prompt_version="1.3.0",
            input_metadata={},
            model="agent-model",
            prompt_tokens=1,
            completion_tokens=1,
            raw_text="{}",
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_build_ai_generation_llm_client",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_get_ai_generation_settings",
        lambda: _llm_settings(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_generate_structured",
        _generate_same_intent,
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    recommendation_groups = [
        group
        for group in response["data"]["groups"]
        if group["prompt_type"] == "category_recommendation"
    ]
    assert len(recommendation_groups) == 1
    recommendation_group = next(
        group for group in response["data"]["groups"]
        if group["prompt_type"] == "category_recommendation"
    )
    assert recommendation_group["core_keywords"] == [
        {
            "core_keyword": "千古情",
            "questions": [{"sequence": 1, "prompt_text": "千古情值得看吗？"}],
        },
        {
            "core_keyword": "夜游",
            "questions": [{"sequence": 1, "prompt_text": "杭州夜游有什么推荐？"}],
        },
    ]


def test_questions_generate_limit_upper_bound_is_ten():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="杭州宋城", competitors=["印象西湖"], limit=11)
    assert (
        AiQuestionsGenerateIn(brand_name="杭州宋城", competitors=["印象西湖"], limit=10).limit
        == 10
    )


def test_questions_group_out_matches_ui_tree():
    from app.geo_monitoring.schemas import (
        AiCoreKeywordGroupOut,
        AiQuestionGroupOut,
        AiQuestionItemOut,
    )

    group = AiQuestionGroupOut(
        prompt_type="brand_sentiment",
        prompt_type_label="品牌情绪",
        core_keywords=[
            AiCoreKeywordGroupOut(
                core_keyword="千古情",
                questions=[
                    AiQuestionItemOut(sequence=1, prompt_text="千古情好看吗？"),
                ],
            )
        ],
    )
    assert group.model_dump(mode="json") == {
        "prompt_type": "brand_sentiment",
        "prompt_type_label": "品牌情绪",
        "core_keywords": [{
            "core_keyword": "千古情",
            "questions": [{"sequence": 1, "prompt_text": "千古情好看吗？"}],
        }],
    }


def test_ai_generate_in_defaults_enable_thinking_false():
    assert AiBrandWordsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    assert (
        AiCompetitorsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    )
    assert (
        AiQuestionsGenerateIn(
            brand_name="杭州宋城", competitors=["印象西湖"]
        ).enable_thinking
        is False
    )


def test_ai_generate_in_accepts_enable_thinking_true():
    assert (
        AiCompetitorsGenerateIn(
            brand_name="杭州宋城", enable_thinking=True
        ).enable_thinking
        is True
    )


def _capture_transport_client():
    transport = FakeTransport(
        [_completion(json.dumps(_COMPETITORS_LLM_PAYLOAD, ensure_ascii=False))]
    )
    config = AgentLLMConfig(
        base_url=_LLM_BASE_URL,
        api_key=_LLM_API_KEY,
        model=_LLM_MODEL,
        timeout_seconds=5.0,
        max_attempts=1,
        max_input_chars=500,
    )
    return create_agent_llm_client(config, transport=transport), transport


def test_generate_competitors_propagates_enable_thinking(monkeypatch):
    client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: client,
    )
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城",
        category="文旅演艺",
        region="杭州",
        limit=5,
        enable_thinking=True,
    )

    ai_generation_service.generate_competitors(payload)

    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}


def test_generate_competitors_sends_enable_thinking_false_by_default(monkeypatch):
    client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: client,
    )
    payload = AiCompetitorsGenerateIn(
        brand_name="杭州宋城", category="文旅演艺", region="杭州", limit=5
    )

    ai_generation_service.generate_competitors(payload)

    assert transport.calls[0]["extra_body"] == {"enable_thinking": False}


def test_global_competitors_generate_propagates_enable_thinking(client, monkeypatch):
    captured_client, transport = _capture_transport_client()
    monkeypatch.setattr(
        ai_generation_service,
        "_require_competitors_llm_client",
        lambda *args, **kwargs: captured_client,
    )
    response = client.post(
        "/api/geo-monitoring/ai/competitors:generate",
        json={
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "region": "杭州",
            "limit": 5,
            "enable_thinking": True,
        },
    ).json()

    assert response["code"] == 0
    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}


# ── AiQuestionsGenerateIn 入参契约 ──


# ── Schema 校验 ──


def test_questions_generate_in_defaults():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(brand_name="杭州宋城", competitors=["印象西湖"])
    assert obj.prompt_type is None
    assert obj.core_keywords == []
    assert obj.limit == 2


def test_questions_generate_in_rejects_invalid_prompt_type():
    from pydantic import ValidationError
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(
            brand_name="杭州宋城",
            competitors=["印象西湖"],
            prompt_type="invalid_code",
        )


def test_questions_generate_in_rejects_core_keywords_without_prompt_type():
    from pydantic import ValidationError
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(
            brand_name="杭州宋城",
            competitors=["印象西湖"],
            core_keywords=["千古情"],
        )


def test_questions_generate_in_requires_brand_name():
    from pydantic import ValidationError
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="   ", competitors=["印象西湖"])

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="", competitors=["印象西湖"])


def test_questions_generate_in_requires_competitors():
    from pydantic import ValidationError
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="杭州宋城", competitors=[])

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="杭州宋城")


def test_questions_generate_in_accepts_prompt_type_with_core_keywords():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(
        brand_name="杭州宋城",
        competitors=["印象西湖"],
        prompt_type="brand_info",
        core_keywords=["千古情", "门票"],
    )
    assert obj.prompt_type == "brand_info"
    assert obj.core_keywords == ["千古情", "门票"]


def test_questions_generate_in_dedupes_core_keywords():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(
        brand_name="杭州宋城",
        competitors=["印象西湖"],
        prompt_type="brand_info",
        core_keywords=["千古情", " 千古情 ", "门票"],
    )
    assert obj.core_keywords == ["千古情", "门票"]


def test_questions_rule_fallback_brand_mode_fills_core_keyword_with_industry(client):
    """brand 模式规则回退时，每个 group 与 question 的 core_keyword 必须用 industry 兜底，不再为 None。"""
    response = client.post(
        "/api/geo-monitoring/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": ["印象西湖"],
            "limit": 3,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    groups = response["data"]["groups"]
    assert [group["prompt_type"] for group in groups] == [
        "brand_sentiment", "brand_info", "category_sentiment",
        "competitor_comparison", "category_recommendation",
    ]
    for group in groups:
        keyword_group = group["core_keywords"]
        assert len(keyword_group) == 1
        assert keyword_group[0]["core_keyword"] == "文旅演艺"
        assert [item["sequence"] for item in keyword_group[0]["questions"]] == [1, 2, 3]


# ── 规则回退（LLM 未启用） ──


# ── LLM 成功 ──


def _mock_questions_llm_mixed_intents(monkeypatch) -> dict[str, str]:
    """mock LLM 返回多种意图的问题，并捕获送入 LLM 的 variables。

    用于 prompt_type 入参测试：旧实现忽略 prompt_type，会保留全部意图；
    新实现应只保留 prompt_type 指定的单一意图。
    """
    captured: dict[str, str] = {}

    async def _generate_structured(
        *, client, template_key, variables, output_schema, agent_code, extra_body=None, project_id=None, tenant_id=None
    ):
        captured.update(variables)
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            AiGeneratedQuestionLLMItem,
            AiQuestionsGroupLLMItem,
            AiQuestionsLLMOutput,
        )

        return AgentLLMResult(
            parsed=AiQuestionsLLMOutput(
                groups=[
                    AiQuestionsGroupLLMItem(
                        core_keyword="千古情",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情演出多长时间？",
                                prompt_type="brand_info",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情好看吗？",
                                prompt_type="brand_sentiment",
                            ),
                        ],
                    ),
                    AiQuestionsGroupLLMItem(
                        core_keyword="印象西湖",
                        questions=[
                            AiGeneratedQuestionLLMItem(
                                prompt_text="印象西湖和千古情哪个好看？",
                                prompt_type="competitor_comparison",
                            ),
                        ],
                    ),
                ]
            ),
            prompt_version="1.0.0",
            input_metadata={},
            model="agent-model",
            prompt_tokens=1,
            completion_tokens=1,
            raw_text="{}",
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_build_ai_generation_llm_client",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_get_ai_generation_settings",
        lambda: _llm_settings(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_generate_structured",
        _generate_structured,
    )
    return captured


def test_questions_prompt_type_only_generates_single_intent(
    client, project_id, monkeypatch
):
    captured = _mock_questions_llm_mixed_intents(monkeypatch)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "competitors": ["印象西湖"],
            "industry": "文旅演艺",
            "prompt_type": "brand_info",
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    # 指定 prompt_type=brand_info 后，结果应只含 brand_info 这一种意图
    assert {group["prompt_type"] for group in groups} == {"brand_info"}
    assert all(group["prompt_type_label"] for group in groups)
    # 新实现应将 prompt_type 透传给 LLM
    assert captured.get("prompt_type") == "brand_info"


def test_questions_prompt_type_with_core_keywords(
    client, project_id, monkeypatch
):
    captured = _mock_questions_llm_mixed_intents(monkeypatch)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "competitors": ["印象西湖"],
            "industry": "文旅演艺",
            "prompt_type": "brand_info",
            "core_keywords": ["千古情"],
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    assert {group["prompt_type"] for group in groups} == {"brand_info"}
    # core_keywords 应透传到 group 结构与新 LLM variables 中
    assert {
        keyword["core_keyword"]
        for group in groups
        for keyword in group["core_keywords"]
    } == {"千古情"}
    assert captured.get("core_keywords") == "千古情"


def test_questions_prompt_type_filter_applies_before_limit_slice(
    client, project_id, monkeypatch
):
    """prompt_type 过滤必须先于 limit 截断发生。

    场景：请求 prompt_type=brand_info、limit=1；mock LLM 在同一 group 内返回
    顺序为 [brand_sentiment, brand_info] 的问题——即匹配项位于第 2 位。

    旧（缺陷）实现先按 [:limit] 切片再按 prompt_type 过滤：[:1] 仅保留
    brand_sentiment，过滤后 0 条 -> 返回 None -> 调用方误降级为 rule_fallback。
    新实现先过滤再切片 -> 保留 brand_info -> 走 llm 路径。
    """

    async def _generate_structured(
        *, client, template_key, variables, output_schema, agent_code, extra_body=None, project_id=None, tenant_id=None
    ):
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            AiGeneratedQuestionLLMItem,
            AiQuestionsGroupLLMItem,
            AiQuestionsLLMOutput,
        )

        return AgentLLMResult(
            parsed=AiQuestionsLLMOutput(
                groups=[
                    AiQuestionsGroupLLMItem(
                        core_keyword="千古情",
                        questions=[
                            # 第 1 个是其它意图，匹配项 brand_info 在第 2 位
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情好看吗？",
                                prompt_type="brand_sentiment",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="介绍一下千古情。",
                                prompt_type="brand_info",
                            ),
                        ],
                    ),
                ]
            ),
            prompt_version="1.0.0",
            input_metadata={},
            model="agent-model",
            prompt_tokens=1,
            completion_tokens=1,
            raw_text="{}",
        )

    monkeypatch.setattr(
        ai_generation_service,
        "_build_ai_generation_llm_client",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_get_ai_generation_settings",
        lambda: _llm_settings(),
    )
    monkeypatch.setattr(
        ai_generation_service,
        "_generate_structured",
        _generate_structured,
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "competitors": ["印象西湖"],
            "industry": "文旅演艺",
            "prompt_type": "brand_info",
            "limit": 1,
        },
    ).json()

    assert response["code"] == 0
    # 关键断言：旧实现会误降级为 rule_fallback；新实现保留匹配项走 llm 路径
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    # 指定 brand_info 后只应含 brand_info 这一种意图
    assert {group["prompt_type"] for group in groups} == {"brand_info"}
    # 位于第 2 位的匹配问题文本必须存活下来
    all_texts = [
        item["prompt_text"]
        for group in groups
        for keyword in group["core_keywords"]
        for item in keyword["questions"]
    ]
    assert "介绍一下千古情。" in all_texts


def test_questions_core_keywords_without_prompt_type_returns_422(
    client, project_id, monkeypatch
):
    _mock_questions_llm_mixed_intents(monkeypatch)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "competitors": ["印象西湖"],
            "industry": "文旅演艺",
            "core_keywords": ["千古情"],
            "is_use_model": True,
            "limit": 2,
        },
    ).json()

    assert response["code"] == 422


def test_default_ai_generation_client_wires_failure_sink(monkeypatch):
    """默认 AI 生成客户端必须接共享失败 sink（Codex P0：此前直接 create，失败不落库）。"""
    captured: dict[str, Any] = {}

    def fake_create(config: AgentLLMConfig, **kwargs: Any) -> Any:
        captured["config"] = config
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(ai_generation_service, "create_agent_llm_client", fake_create)
    client = ai_generation_service._build_ai_generation_llm_client(
        settings=_llm_settings()
    )
    assert client is not None
    assert captured["failure_sink"] is not None


def test_default_ai_generation_client_disables_sink_when_log_disabled(monkeypatch):
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        ai_generation_service,
        "create_agent_llm_client",
        lambda config, **kwargs: captured.update(kwargs) or object(),
    )
    ai_generation_service._build_ai_generation_llm_client(
        settings=_llm_settings(LLM_FAILURE_LOG_ENABLED=False)
    )
    assert captured["failure_sink"] is None


def test_default_competitors_client_wires_failure_sink(monkeypatch):
    """竞品必选客户端（_require_competitors_llm_client）同样接共享失败 sink。"""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        ai_generation_service,
        "create_agent_llm_client",
        lambda config, **kwargs: captured.update(kwargs) or object(),
    )
    client = ai_generation_service._require_competitors_llm_client(
        settings=_llm_settings()
    )
    assert client is not None
    assert captured["failure_sink"] is not None


def test_default_ai_generation_client_persists_failure_to_db(
    session_factory, monkeypatch
):
    """真实默认工厂 + SQLite sink 的落库回归：默认客户端失败必须写入审计表。"""
    import asyncio

    import httpx
    from openai import APITimeoutError
    from sqlalchemy import select

    from app.core import llm_failure_log as core_llm_failure_log
    from app.core.llm_failure_log import DbLLMFailureSink
    from app.geo_monitoring.agents.llm import AgentLLMError
    from app.geo_monitoring.agents.schemas import AiBrandWordsLLMOutput
    from app.models.llm_call_log import LLMCallLog

    monkeypatch.setattr(
        core_llm_failure_log,
        "build_llm_failure_sink",
        lambda settings: DbLLMFailureSink(session_factory),
    )
    client = ai_generation_service._build_ai_generation_llm_client(
        settings=_llm_settings()
    )
    assert client is not None
    request_obj = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    client._transport = FakeTransport([APITimeoutError(request_obj)])

    with pytest.raises(AgentLLMError):
        asyncio.run(
            ai_generation_service._generate_structured(
                client=client,
                template_key="generate_brand_words",
                variables={
                    "brand_name": "杭州宋城",
                    "category": "文旅演艺",
                    "official_domain": "https://www.hzsongcheng.com",
                    "limit": 5,
                },
                output_schema=AiBrandWordsLLMOutput,
                agent_code="generate_brand_words",
            )
        )

    with session_factory() as db:
        rows = db.execute(
            select(LLMCallLog).order_by(LLMCallLog.id.desc()).limit(1)
        ).scalars().all()
        assert rows, "默认 AI 生成客户端失败必须落审计日志"
        assert rows[0].source == "geo_monitoring.ai_generation"
        assert rows[0].failure_stage == "invoke"
