"""KnowledgeBaseClient（Fake / Http + MockTransport）单测。"""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from app.geo_generate.services.knowledge.client import (
    DocumentRef,
    FakeKnowledgeBaseClient,
    HttpKnowledgeBaseClient,
    KbDocument,
    KnowledgeBaseError,
    KnowledgeBaseNotConfiguredError,
    SearchHit,
    SearchResult,
)
from tests.test_config import make_settings


BASE_URL = "https://kb.example.test"
API_KEY = "kb-test-api-key"


def _sample_doc(**overrides: Any) -> KbDocument:
    data = {
        "resource_type": "brand",
        "brand_key": "42",
        "title": "素材标题",
        "content_markdown": "# 标题\n\n正文",
        "tags": {
            "content_type": "material",
            "project_id": "7",
            "material_id": "99",
            "content_hash": "abc",
            "tenant_id": "biz-tenant",
        },
    }
    data.update(overrides)
    return KbDocument(**data)


# ---- Fake -----------------------------------------------------------------


def test_fake_ingest_returns_incremental_raw_ids() -> None:
    client = FakeKnowledgeBaseClient()
    ref1 = client.ingest(_sample_doc(title="a"))
    ref2 = client.ingest(_sample_doc(title="b", resource_type="competitor"))

    assert ref1 == DocumentRef(raw_id="fake-raw-1", resource_type="brand")
    assert ref2 == DocumentRef(raw_id="fake-raw-2", resource_type="competitor")
    assert [c["doc"].title for c in client.ingest_calls] == ["a", "b"]


def test_fake_delete_records_calls() -> None:
    client = FakeKnowledgeBaseClient()
    ref = DocumentRef(raw_id="rid-1", resource_type="brand")
    client.delete(ref)
    assert client.delete_calls == [ref]


def test_fake_search_returns_preset_hits() -> None:
    hits = [
        SearchHit(raw_id="r1", score=0.9, content="命中一", title="t1"),
        SearchHit(raw_id="r2", score=0.5, content="命中二", title="t2"),
    ]
    client = FakeKnowledgeBaseClient(search_hits=hits)
    result = client.search(query="品牌", brand_id="42", limit=10)
    assert isinstance(result, SearchResult)
    assert result.hits == hits
    assert client.search_calls == [
        {"query": "品牌", "brand_id": "42", "limit": 10, "filters": {}}
    ]


# ---- Http + MockTransport -------------------------------------------------


def _http_client(
    transport: httpx.MockTransport,
    *,
    base_url: str = BASE_URL,
    api_key: str = "",
) -> HttpKnowledgeBaseClient:
    return HttpKnowledgeBaseClient(
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=5.0,
        http_client=httpx.Client(transport=transport),
    )


def test_http_ingest_upload_then_slice_with_multipart_fields() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST" and request.url.path == "/api/v1/raw-data/upload":
            assert request.headers["Content-Type"].startswith("multipart/form-data")
            body = request.content
            assert b'name="tenant_id"' not in body
            assert b'name="brand_id"' in body
            assert b"42" in body
            assert b'name="resource_type"' in body
            assert b"brand" in body
            assert b'name="tags"' in body
            assert b"material" in body
            assert b'"tenant_id":"biz-tenant"' in body
            assert "# 标题".encode("utf-8") in body
            assert "素材标题.md".encode("utf-8") in body
            return httpx.Response(
                200,
                json={"code": 0, "message": "ok", "data": {"id": "uuid-upload-1"}},
            )
        if (
            request.method == "POST"
            and request.url.path == "/api/v1/raw-data/uuid-upload-1/slice"
        ):
            assert request.url.params == httpx.QueryParams("")
            return httpx.Response(
                200, json={"code": 0, "message": "ok", "data": {}}
            )
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = _http_client(httpx.MockTransport(handler))
    ref = client.ingest(_sample_doc())

    assert ref == DocumentRef(raw_id="uuid-upload-1", resource_type="brand")
    assert len(calls) == 2
    assert calls[0].url.path == "/api/v1/raw-data/upload"
    assert calls[1].url.path == "/api/v1/raw-data/uuid-upload-1/slice"


def test_http_ingest_supports_base_url_with_api_v1_prefix() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/raw-data/upload":
            return httpx.Response(
                200, json={"code": 0, "data": {"id": "uuid-2"}}
            )
        if request.url.path == "/api/v1/raw-data/uuid-2/slice":
            return httpx.Response(200, json={"code": 0, "data": {}})
        raise AssertionError(request.url.path)

    client = _http_client(
        httpx.MockTransport(handler),
        base_url=f"{BASE_URL}/api/v1",
    )
    ref = client.ingest(_sample_doc())
    assert ref.raw_id == "uuid-2"


def test_http_delete_sends_no_query_params() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/api/v1/raw-data/rid-9"
        assert request.url.params == httpx.QueryParams("")
        return httpx.Response(200, json={"code": 0, "data": {}})

    client = _http_client(httpx.MockTransport(handler))
    client.delete(DocumentRef(raw_id="rid-9", resource_type="competitor"))


def test_http_search_parses_data_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v1/search"
        assert request.url.params.get("tenant_id") is None
        assert request.url.params.get("q") == "查询词"
        assert request.url.params.get("brand_id") == "42"
        assert request.url.params.get("limit") == "5"
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "results": [
                        {
                            "id": "hit-1",
                            "score": 0.88,
                            "title": "标题A",
                            "content": "片段A",
                            "brand_id": "42",
                            "resource_type": "brand",
                        },
                        {
                            "id": "hit-2",
                            "score": 0.12,
                            "content": "片段B",
                        },
                    ],
                    "total": 2,
                },
            },
        )

    client = _http_client(httpx.MockTransport(handler))
    result = client.search(query="查询词", brand_id="42", limit=5)

    assert result.total == 2
    assert len(result.hits) == 2
    assert result.hits[0] == SearchHit(
        raw_id="hit-1",
        score=0.88,
        title="标题A",
        content="片段A",
        brand_id="42",
        resource_type="brand",
    )
    assert result.hits[1].raw_id == "hit-2"
    assert result.hits[1].content == "片段B"


def test_http_search_non_numeric_score_raises_knowledge_base_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "results": [
                        {"id": "hit-bad", "score": "not-a-number", "content": "x"},
                    ],
                },
            },
        )

    client = _http_client(httpx.MockTransport(handler))
    with pytest.raises(KnowledgeBaseError, match="invalid score"):
        client.search(query="q")


def test_http_non_zero_code_raises_knowledge_base_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"code": 40001, "message": "invalid tenant"}
        )

    client = _http_client(httpx.MockTransport(handler))
    with pytest.raises(KnowledgeBaseError, match="40001"):
        client.delete(DocumentRef(raw_id="x", resource_type="brand"))


def test_http_sends_authorization_when_api_key_configured() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            json={
                "status": "healthy",
                "app": "GEO Knowledge Base",
                "environment": "development",
            },
        )

    client = _http_client(httpx.MockTransport(handler), api_key=API_KEY)
    health = client.health()
    assert seen["auth"] == f"Bearer {API_KEY}"
    assert health == {
        "status": "healthy",
        "app": "GEO Knowledge Base",
        "environment": "development",
    }


def test_http_health_uses_service_root_not_api_v1() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/health"
        return httpx.Response(
            200,
            json={
                "status": "healthy",
                "app": "GEO Knowledge Base",
                "environment": "development",
            },
        )

    client = _http_client(
        httpx.MockTransport(handler),
        base_url=f"{BASE_URL}/api/v1",
    )
    assert client.health() == {
        "status": "healthy",
        "app": "GEO Knowledge Base",
        "environment": "development",
    }


def test_http_health_rejects_non_object_json() -> None:
    client = _http_client(
        httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{"status": "healthy"}])
        )
    )
    with pytest.raises(KnowledgeBaseError, match="response is not an object"):
        client.health()


def test_http_business_response_still_requires_zero_code() -> None:
    client = _http_client(
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": {"results": []}})
        )
    )
    with pytest.raises(KnowledgeBaseError, match="code=None"):
        client.search(query="q")


def test_close_does_not_close_injected_http_client() -> None:
    injected = Mock(spec=httpx.Client)
    client = HttpKnowledgeBaseClient(
        base_url=BASE_URL,
        http_client=injected,
    )

    client.close()

    injected.close.assert_not_called()


# ---- from_settings / deps -------------------------------------------------


def test_from_settings_raises_when_base_url_missing() -> None:
    with pytest.raises(KnowledgeBaseNotConfiguredError):
        HttpKnowledgeBaseClient.from_settings(
            make_settings(GEO_GENERATE_KB_BASE_URL="")
        )


def test_from_settings_builds_configured_client() -> None:
    settings = make_settings(
        GEO_GENERATE_KB_BASE_URL=BASE_URL,
        GEO_GENERATE_KB_API_KEY=API_KEY,
        GEO_GENERATE_KB_TIMEOUT_SECONDS=12,
    )
    client = HttpKnowledgeBaseClient.from_settings(settings)
    assert isinstance(client, HttpKnowledgeBaseClient)
    assert client._timeout_seconds == 12.0
    assert client._api_key == API_KEY


def test_get_knowledge_base_client_maps_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.exceptions import BusinessException
    from app.geo_generate.api import deps
    from app.geo_generate.services.knowledge import client as kb_module

    def _boom(settings=None):
        raise KnowledgeBaseNotConfiguredError("missing kb config")

    monkeypatch.setattr(kb_module.HttpKnowledgeBaseClient, "from_settings", _boom)

    dependency = deps.get_knowledge_base_client()
    with pytest.raises(BusinessException) as exc_info:
        next(dependency)

    assert exc_info.value.code == 50340
    assert exc_info.value.status_code == 503


def test_get_knowledge_base_client_closes_owned_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.geo_generate.api import deps
    from app.geo_generate.services.knowledge import client as kb_module

    client = FakeKnowledgeBaseClient()
    client.close = Mock()  # type: ignore[attr-defined]
    monkeypatch.setattr(
        kb_module.HttpKnowledgeBaseClient,
        "from_settings",
        lambda: client,
    )

    dependency = deps.get_knowledge_base_client()
    assert next(dependency) is client
    with pytest.raises(StopIteration):
        next(dependency)
    client.close.assert_called_once_with()


def test_get_knowledge_base_client_closes_when_dependency_is_aborted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.geo_generate.api import deps
    from app.geo_generate.services.knowledge import client as kb_module

    client = FakeKnowledgeBaseClient()
    client.close = Mock()  # type: ignore[attr-defined]
    monkeypatch.setattr(
        kb_module.HttpKnowledgeBaseClient,
        "from_settings",
        lambda: client,
    )

    dependency = deps.get_knowledge_base_client()
    assert next(dependency) is client
    dependency.close()
    client.close.assert_called_once_with()
