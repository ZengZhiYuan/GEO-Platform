"""竞品别名智能生成：纯函数与 API 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.competitors.models import CompetitorKb
from app.geo_generate.competitors.service import (
    normalize_generated_aliases,
    parse_alias_json_list,
)
from app.geo_monitoring.models import MonitorProject


@pytest.fixture
def project(db):
    row = MonitorProject(project_name="竞品别名生成项目", status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _aliases_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/competitors/generate-aliases"


def test_parse_alias_json_list_plain_and_fenced():
    assert parse_alias_json_list('["西湖","杭州西湖"]') == ["西湖", "杭州西湖"]
    assert parse_alias_json_list('```json\n["西湖"]\n```') == ["西湖"]


def test_parse_alias_json_list_rejects_illegal_json():
    with pytest.raises(ValueError, match="valid JSON"):
        parse_alias_json_list("not json")


def test_parse_alias_json_list_rejects_non_list_root():
    with pytest.raises(ValueError, match="JSON array"):
        parse_alias_json_list('{"aliases":["西湖"]}')


def test_normalize_generated_aliases_filters_and_caps():
    out = normalize_generated_aliases(
        brand_name="杭州西湖风景名胜区",
        values=[
            "杭州西湖风景名胜区",  # 与名称全等 → 丢
            "西湖",
            "西湖",  # 去重
            "坏,别名",  # 含逗号 → 丢
            "x" * 65,  # >64 → 丢
            "杭州西湖",
            "西湖景区",
            "西子湖",
            "湖滨",
            "雷峰塔景区",  # 第 5 个有效后继续；最终最多 8
            "断桥",
            "白堤",
            "苏堤",
            "多余第九",  # 若前 8 已满则截断
        ],
    )
    assert "杭州西湖风景名胜区" not in out
    assert "," not in "".join(out)
    assert all(len(x) <= 64 for x in out)
    assert len(out) == 8
    assert "苏堤" not in out
    assert "多余第九" not in out
    assert out == [
        "西湖",
        "杭州西湖",
        "西湖景区",
        "西子湖",
        "湖滨",
        "雷峰塔景区",
        "断桥",
        "白堤",
    ]


def test_generate_aliases_returns_normalized_list(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = '["西湖","杭州西湖","西湖景区"]'
    before_kb = db.scalar(select(func.count()).select_from(CompetitorKb)) or 0
    before_tasks = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0

    body = client.post(
        _aliases_url(project.id),
        json={"brand_name": "杭州西湖风景名胜区"},
    ).json()
    assert body["code"] == 0
    assert body["data"]["aliases"] == ["西湖", "杭州西湖", "西湖景区"]

    assert (db.scalar(select(func.count()).select_from(CompetitorKb)) or 0) == before_kb
    assert (
        db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    ) == before_tasks
    kwargs = fake_llm.generate_text.call_args.kwargs
    assert "杭州西湖风景名胜区" in kwargs["user_prompt"]


def test_generate_aliases_includes_optional_fields_in_prompt(
    client, db, project, fake_llm
):
    fake_llm.generate_text.return_value = '["西湖"]'
    client.post(
        _aliases_url(project.id),
        json={
            "brand_name": "杭州西湖风景名胜区",
            "description": "世界文化遗产",
            "url": "https://westlake.hangzhou.gov.cn/",
        },
    )
    user_prompt = fake_llm.generate_text.call_args.kwargs["user_prompt"]
    assert "世界文化遗产" in user_prompt
    assert "westlake.hangzhou.gov.cn" in user_prompt


def test_generate_aliases_llm_error_50341(client, db, project, fake_llm):
    from app.geo_generate.core.llm import GenerateLlmError

    fake_llm.generate_text.side_effect = GenerateLlmError("boom")
    response = client.post(
        _aliases_url(project.id),
        json={"brand_name": "乌镇景区"},
    )
    body = response.json()
    assert response.status_code == 503
    assert body["code"] == 50341


def test_generate_aliases_invalid_llm_json_50341(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = "not-json"
    response = client.post(
        _aliases_url(project.id),
        json={"brand_name": "乌镇景区"},
    )
    body = response.json()
    assert response.status_code == 503
    assert body["code"] == 50341


def test_generate_aliases_invalid_json_records_parse_failure(db, project):
    """Codex P1：LLM 成功但 JSON 解析失败必须同 call_id 补记 parse 记录。"""
    from types import SimpleNamespace

    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
    )
    from app.geo_generate.competitors.schemas import CompetitorAliasGenerateRequest
    from app.geo_generate.competitors.service import generate_competitor_aliases
    from app.geo_generate.core.llm import GenerateLlm

    captured = []

    class _FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content="not-json"))
                ]
            )

    class _FakeChat:
        chat = SimpleNamespace(completions=_FakeCompletions())

    factory_contexts = []

    def _factory(context):
        factory_contexts.append(context)
        return GenerateLlm(
            base_url="https://llm.test/v1",
            api_key="sk-test",
            model="gpt-test",
            timeout_seconds=5,
            client=_FakeChat(),
            failure_sink=captured.append,
        )

    with pytest.raises(BusinessException) as exc:
        generate_competitor_aliases(
            db,
            project_id=project.id,
            payload=CompetitorAliasGenerateRequest(brand_name="乌镇景区"),
            llm_factory=_factory,
        )
    assert exc.value.code == 50341
    assert len(factory_contexts) == 1
    context = factory_contexts[0]
    assert len(captured) == 1
    assert captured[0].call_id == context.call_id
    assert captured[0].failure_stage == "parse"
    assert captured[0].error_category == "parse"
    assert captured[0].error_code == "invalid_json"
    assert captured[0].raw_response == "not-json"


def test_generate_aliases_non_list_root_50341(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = '{"aliases":["乌镇"]}'
    response = client.post(
        _aliases_url(project.id),
        json={"brand_name": "乌镇景区"},
    )
    body = response.json()
    assert response.status_code == 503
    assert body["code"] == 50341


def test_generate_aliases_empty_after_normalize_50341(client, db, project, fake_llm):
    fake_llm.generate_text.return_value = '["乌镇景区"]'  # 仅全等名称
    response = client.post(
        _aliases_url(project.id),
        json={"brand_name": "乌镇景区"},
    )
    body = response.json()
    assert response.status_code == 503
    assert body["code"] == 50341


def test_generate_aliases_rejects_cross_tenant(db, auth_context, project):
    from unittest.mock import Mock

    from app.geo_generate.competitors.schemas import CompetitorAliasGenerateRequest
    from app.geo_generate.competitors.service import generate_competitor_aliases

    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        generate_competitor_aliases(
            db,
            project_id=project.id,
            payload=CompetitorAliasGenerateRequest(brand_name="乌镇景区"),
            llm_factory=lambda context: Mock(),
        )
    assert exc.value.code == 40400


def test_generate_aliases_failure_records_project_context(db, project):
    from unittest.mock import Mock

    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.competitors.schemas import CompetitorAliasGenerateRequest
    from app.geo_generate.competitors.service import generate_competitor_aliases
    from app.geo_generate.core.llm import GenerateLlmError

    captured_contexts = []

    def _failing_factory(context):
        captured_contexts.append(context)
        llm = Mock()
        llm.generate_text.side_effect = GenerateLlmError("boom")
        return llm

    with pytest.raises(BusinessException) as exc:
        generate_competitor_aliases(
            db,
            project_id=project.id,
            payload=CompetitorAliasGenerateRequest(brand_name="乌镇景区"),
            llm_factory=_failing_factory,
        )
    assert exc.value.code == 50341
    assert len(captured_contexts) == 1
    context = captured_contexts[0]
    assert context.source is LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS
    assert context.biz_type == "project"
    assert context.biz_id == str(project.id)
    assert context.project_id == project.id
    assert context.tenant_id == project.tenant_id


def test_generate_aliases_llm_not_configured_50340(client, project, monkeypatch):
    from app.core.config import get_settings
    from app.geo_generate.core.deps import get_generate_llm_factory
    from app.main import app

    app.dependency_overrides.pop(get_generate_llm_factory, None)
    monkeypatch.setenv("GEO_GENERATE_LLM_BASE_URL", "")
    monkeypatch.setenv("GEO_GENERATE_LLM_API_KEY", "")
    monkeypatch.setenv("GEO_GENERATE_LLM_MODEL", "")
    get_settings.cache_clear()
    try:
        response = client.post(
            _aliases_url(project.id),
            json={"brand_name": "乌镇景区"},
        )
        body = response.json()
        assert response.status_code == 503
        assert body["code"] == 50340
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"brand_name": ""},
        {"brand_name": "   "},
        {"brand_name": "乌镇景区", "url": "not-a-url"},
    ],
)
def test_generate_aliases_request_validation_422(client, project, fake_llm, payload):
    response = client.post(_aliases_url(project.id), json=payload)
    assert response.json()["code"] == 422
