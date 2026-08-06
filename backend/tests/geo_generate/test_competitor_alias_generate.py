"""竞品别名智能生成：纯函数与 API 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask, CompetitorKb
from app.geo_generate.services.competitors import (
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
    from app.geo_generate.services.llm import GenerateLlmError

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

    from app.geo_generate.schemas.competitors import CompetitorAliasGenerateRequest
    from app.geo_generate.services.competitors import generate_competitor_aliases

    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        generate_competitor_aliases(
            db,
            project_id=project.id,
            payload=CompetitorAliasGenerateRequest(brand_name="乌镇景区"),
            llm=Mock(),
        )
    assert exc.value.code == 40400


def test_generate_aliases_llm_not_configured_50340(client, project, monkeypatch):
    from app.core.config import get_settings
    from app.geo_generate.api.deps import get_generate_llm
    from app.main import app

    app.dependency_overrides.pop(get_generate_llm, None)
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
