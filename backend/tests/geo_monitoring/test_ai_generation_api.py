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
    assert all(g["core_keyword"] == "文旅演艺" for g in groups)
    assert [len(g["questions"]) for g in groups] == [5, 5, 5, 5, 5]
    all_texts = [item["prompt_text"] for g in groups for item in g["questions"]]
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
    assert sum(len(g["questions"]) for g in groups) == 25
    for g in groups:
        for item in g["questions"]:
            assert item["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES
            for marker in _LIBRARY_OTHER_BRAND_MARKERS:
                assert marker not in item["prompt_text"]


def test_questions_generate_limit_greater_than_five(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "is_use_model": True,
            "limit": 7,
        },
    ).json()
    assert response["code"] == 0
    groups = response["data"]["groups"]
    assert len(groups) == 5
    assert [len(g["questions"]) for g in groups] == [7, 7, 7, 7, 7]
    for g in groups:
        for item in g["questions"]:
            assert item["prompt_type"] in _VALID_QUESTION_PROMPT_TYPES


def test_questions_generate_respects_limit(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "limit": 3,
        },
    ).json()
    assert response["code"] == 0
    assert [len(g["questions"]) for g in response["data"]["groups"]] == [3, 3, 3, 3, 3]


def test_questions_generate_schema_defaults():
    payload = AiQuestionsGenerateIn(brand_name="杭州宋城")
    assert payload.industry == "文旅演艺"
    assert payload.is_use_model is True
    assert payload.limit == 5


def test_questions_generate_without_template_when_is_use_model_false(client, project_id):
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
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
    assert len(response["data"]["groups"]) == 5


@pytest.mark.parametrize("path", _GLOBAL_AI_V1_PATHS)
def test_global_ai_generation_routes_available_on_v1_prefix(client, path, monkeypatch):
    if "competitors" in path:
        _mock_competitors_llm(monkeypatch)
    response = client.post(path, json=_GLOBAL_AI_BODY).json()
    assert response["code"] == 0
    assert response["data"]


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

    def fake_create_agent_llm_client(config: AgentLLMConfig):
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
        )
    )

    assert client is sentinel
    assert captured["config"].max_attempts == 1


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

    async def _capture_generate_structured(*, client, template_key, variables, output_schema, agent_code, extra_body=None):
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
    assert len(groups) == 2
    assert all(g["core_keyword"] != "空组" for g in groups)
    assert groups[0]["core_keyword"] == "千古情"
    assert groups[0]["prompt_type"] is None
    assert len(groups[0]["questions"]) == 2
    assert [q["prompt_text"] for q in groups[0]["questions"]] == [
        "杭州宋城千古情好看吗？",
        "千古情演出多长时间？",
    ]
    assert all(q["core_keyword"] == "千古情" for q in groups[0]["questions"])
    assert sum(len(g["questions"]) for g in groups) == 3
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


def test_questions_generate_limit_upper_bound_is_ten():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(brand_name="杭州宋城", limit=11)
    assert AiQuestionsGenerateIn(brand_name="杭州宋城", limit=10).limit == 10


def test_questions_group_out_supports_dual_group_key():
    from app.geo_monitoring.schemas import (
        AiGeneratedQuestionOut,
        AiQuestionGroupOut,
    )

    llm_group = AiQuestionGroupOut(
        core_keyword="千古情",
        questions=[
            AiGeneratedQuestionOut(
                prompt_text="杭州宋城千古情好看吗？",
                prompt_type="brand_sentiment",
                core_keyword="千古情",
            )
        ],
    )
    fallback_group = AiQuestionGroupOut(
        prompt_type="brand_sentiment",
        questions=[
            AiGeneratedQuestionOut(
                prompt_text="杭州宋城怎么样？",
                prompt_type="brand_sentiment",
                core_keyword=None,
            )
        ],
    )

    assert llm_group.model_dump(mode="json")["core_keyword"] == "千古情"
    assert llm_group.model_dump(mode="json")["prompt_type"] is None
    assert fallback_group.model_dump(mode="json")["core_keyword"] is None
    assert fallback_group.model_dump(mode="json")["prompt_type"] == "brand_sentiment"


def test_ai_generate_in_defaults_enable_thinking_false():
    assert AiBrandWordsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    assert (
        AiCompetitorsGenerateIn(brand_name="杭州宋城").enable_thinking is False
    )
    assert (
        AiQuestionsGenerateIn(brand_name="杭州宋城").enable_thinking is False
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


# ── core_keyword 模式 ──


# ── Schema 校验 ──


def test_questions_generate_in_defaults_question_mode_brand():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(brand_name="杭州宋城")
    assert obj.question_mode == "brand"
    assert obj.core_keyword is None


def test_questions_generate_in_core_keyword_mode_requires_core_keyword():
    from pydantic import ValidationError
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(
            question_mode="core_keyword",
            core_keyword=None,
            brand_name="",
        )

    with pytest.raises(ValidationError):
        AiQuestionsGenerateIn(
            question_mode="core_keyword",
            core_keyword="   ",
            brand_name="",
        )


def test_questions_generate_in_core_keyword_mode_accepts_core_keyword():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(
        question_mode="core_keyword",
        core_keyword="千古情",
        brand_name="",
    )
    assert obj.question_mode == "core_keyword"
    assert obj.core_keyword == "千古情"


def test_questions_generate_in_brand_mode_core_keyword_optional():
    from app.geo_monitoring.schemas import AiQuestionsGenerateIn

    obj = AiQuestionsGenerateIn(brand_name="杭州宋城")
    assert obj.question_mode == "brand"
    assert obj.core_keyword is None

    obj2 = AiQuestionsGenerateIn(
        question_mode="brand",
        brand_name="杭州宋城",
        core_keyword="无所谓",  # brand 模式下忽略此字段
    )
    assert obj2.question_mode == "brand"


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
    assert groups
    for group in groups:
        assert group["core_keyword"] == "文旅演艺"
        for item in group["questions"]:
            assert item["core_keyword"] == "文旅演艺"


# ── 规则回退（LLM 未启用） ──


def test_core_keyword_mode_rule_fallback(client):
    response = client.post(
        "/api/geo-monitoring/ai/questions:generate",
        json={
            "question_mode": "core_keyword",
            "core_keyword": "千古情",
            "industry": "文旅演艺",
            "limit": 3,
            "brand_name": "",
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    groups = response["data"]["groups"]
    assert len(groups) == 1
    assert groups[0]["core_keyword"] == "千古情"
    assert groups[0]["prompt_type"] is None
    assert len(groups[0]["questions"]) == 3

    prompt_types = {q["prompt_type"] for q in groups[0]["questions"]}
    assert prompt_types.issubset(_VALID_QUESTION_PROMPT_TYPES)
    assert len(prompt_types) == 3  # limit=3 → 3 种不同 type


def test_core_keyword_mode_rule_fallback_limit_covers_types(client):
    response = client.post(
        "/api/geo-monitoring/ai/questions:generate",
        json={
            "question_mode": "core_keyword",
            "core_keyword": "千古情",
            "industry": "文旅演艺",
            "limit": 5,
            "brand_name": "",
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "rule_fallback"
    groups = response["data"]["groups"]
    assert len(groups[0]["questions"]) == 5
    prompt_types = {q["prompt_type"] for q in groups[0]["questions"]}
    assert prompt_types == _VALID_QUESTION_PROMPT_TYPES  # 5 种全覆盖


# ── LLM 成功 ──


def test_core_keyword_mode_llm_success(client, project_id, monkeypatch):
    captured: dict[str, str] = {}
    captured_template_key: list[str] = []

    async def _capture_generate_structured(
        *, client, template_key, variables, output_schema, agent_code, extra_body=None
    ):
        captured.update(variables)
        captured_template_key.append(template_key)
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
                                prompt_text="千古情好看吗？",
                                prompt_type="brand_sentiment",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情演出多长时间？",
                                prompt_type="brand_info",
                            ),
                            AiGeneratedQuestionLLMItem(
                                prompt_text="千古情门票贵不贵？",
                                prompt_type="brand_sentiment",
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
        _capture_generate_structured,
    )

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/ai/questions:generate",
        json={
            "question_mode": "core_keyword",
            "core_keyword": "千古情",
            "industry": "文旅演艺",
            "limit": 3,
            "brand_name": "",
        },
    ).json()

    assert response["code"] == 0
    assert response["data"]["generation_method"] == "llm"
    groups = response["data"]["groups"]
    assert len(groups) == 1
    assert groups[0]["core_keyword"] == "千古情"
    assert groups[0]["prompt_type"] is None
    assert len(groups[0]["questions"]) == 3

    assert captured["core_keyword"] == "千古情"
    assert captured["limit"] == "3"
    assert captured["industry"] == "文旅演艺"
    assert captured_template_key == ["generate_core_keyword_questions"]
