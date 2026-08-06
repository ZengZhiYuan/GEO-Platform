"""OSS 客户端测试：登录/缓存/401/重试/上传/确认/脱敏。"""

from __future__ import annotations

import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.geo_monitoring.reports.oss_client import (
    OSSClient,
    OSSRetryExhausted,
    OSSUnrecoverableError,
)


def _rsa_public_pem() -> str:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )


def _client(transport, *, token_safety_window=60, clock=None):
    return OSSClient(
        base_url="https://oss.example.test",
        client_id="cid",
        username="demo-user",
        password="demo-pass",
        rsa_public_key=_rsa_public_pem(),
        tenant_id="000000",
        connect_timeout=1,
        read_timeout=1,
        token_safety_window=token_safety_window,
        purpose_code="geo-document",
        http_client=httpx.Client(transport=transport),
        sleep=lambda *_a, **_k: None,
        time_monotonic=clock or (lambda: 0.0),
    )


def _login_resp(token="tok", expire_in=3600, code=200, status=200):
    return httpx.Response(
        status,
        json={
            "code": code,
            "msg": "ok",
            "data": {"access_token": token, "expire_in": expire_in},
        },
    )


def _upload_resp(oss_id="OSS-1", code=200, status=200):
    return httpx.Response(
        status, json={"code": code, "msg": "ok", "data": {"ossId": oss_id}}
    )


def test_login_caches_token_within_expiry():
    calls = {"login": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            calls["login"] += 1
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/upload":
            return _upload_resp("OSS-1")
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-1"
    assert c.upload(file_name="b.pdf", content=b"y", content_type="application/pdf") == "OSS-1"
    assert calls["login"] == 1


def test_token_expiry_relogs_in():
    calls = {"login": 0}
    clock = {"t": 0.0}

    def now():
        return clock["t"]

    def handler(request):
        if request.url.path == "/auth/login":
            calls["login"] += 1
            return _login_resp(expire_in=100)
        if request.url.path == "/resource/oss/v2/business/upload":
            return _upload_resp("OSS-1")
        raise AssertionError

    c = _client(httpx.MockTransport(handler), token_safety_window=0, clock=now)
    c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")
    clock["t"] = 200.0  # 超过 expire_in
    c.upload(file_name="b.pdf", content=b"y", content_type="application/pdf")
    assert calls["login"] == 2


def test_401_refreshes_token_and_retries_once():
    logins = {"n": 0}
    upload_tokens = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        if request.url.path == "/auth/login":
            logins["n"] += 1
            return _login_resp(token=f"tok{logins['n']}")
        if request.url.path == "/resource/oss/v2/business/upload":
            upload_tokens.append(auth)
            if auth == "Bearer tok1":  # 旧 token → 401
                return httpx.Response(401, text="unauth")
            assert auth == "Bearer tok2"
            return _upload_resp("OSS-9")
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-9"
    assert logins["n"] == 2
    assert upload_tokens == ["Bearer tok1", "Bearer tok2"]


def test_business_code_401_refreshes_token_and_retries_once():
    logins = {"n": 0}
    upload_tokens = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            logins["n"] += 1
            return _login_resp(token=f"tok{logins['n']}")
        if request.url.path == "/resource/oss/v2/business/upload":
            token = request.headers.get("Authorization")
            upload_tokens.append(token)
            if token == "Bearer tok1":
                return httpx.Response(
                    200,
                    json={"code": 401, "msg": "token invalid", "data": None},
                )
            assert token == "Bearer tok2"
            return _upload_resp("OSS-9")
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))

    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-9"
    assert logins["n"] == 2
    assert upload_tokens == ["Bearer tok1", "Bearer tok2"]


def test_401_twice_is_unrecoverable():
    logins = {"n": 0}

    def handler(request):
        if request.url.path == "/auth/login":
            logins["n"] += 1
            return _login_resp(token=f"tok{logins['n']}")
        if request.url.path == "/resource/oss/v2/business/upload":
            return httpx.Response(401, text="unauth")  # 始终 401
        raise AssertionError

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_5xx_retries_three_times_then_success():
    tries = {"n": 0}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        tries["n"] += 1
        if tries["n"] < 3:
            return httpx.Response(503, text="busy")
        return _upload_resp("OSS-7")

    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-7"
    assert tries["n"] == 3


def test_5xx_exhausts_into_retry_exhausted():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(500, text="down")

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSRetryExhausted):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_network_error_exhausts_into_retry_exhausted():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        raise httpx.ConnectError("boom")

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSRetryExhausted):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_4xx_not_retried():
    tries = {"n": 0}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        tries["n"] += 1
        return httpx.Response(403, text="forbidden")

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")
    assert tries["n"] == 1


def test_business_code_not_200_is_unrecoverable():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(200, json={"code": 6487, "msg": "bad"})

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_business_code_logs_redacted_upstream_message_and_trace_id(caplog):
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(
            200,
            headers={"X-Request-ID": "req-123"},
            json={
                "code": 500,
                "msg": "upload rejected for Bearer SECRET-TOKEN",
            },
        )

    c = _client(httpx.MockTransport(handler))
    caplog.set_level("WARNING", logger="app.geo_monitoring.reports.oss_client")

    with pytest.raises(
        OSSUnrecoverableError, match="oss step=upload business_code=500"
    ):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")

    assert "business_code=500" in caplog.text
    assert "trace_id=req-123" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text


def test_upload_requires_ossid():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(200, json={"code": 200, "data": {"ossId": ""}})

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_login_requires_access_token():
    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"code": 200, "data": {"access_token": "", "expire_in": 60}})
        raise AssertionError

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")


def test_upload_multipart_and_headers():
    seen = {}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/upload":
            assert request.url.params["purposeCode"] == "geo-document"
            assert request.headers["clientid"] == "cid"
            assert request.headers["Authorization"] == "Bearer tok"
            assert request.headers["Content-Type"].startswith("multipart/form-data")
            seen["content"] = request.content
            return _upload_resp("OSS-1")
        raise AssertionError

    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"PDFBYTES", content_type="application/pdf") == "OSS-1"
    assert b"PDFBYTES" in seen["content"]
    assert b'a.pdf' in seen["content"]


def test_confirm_body_fields():
    seen = {}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/confirm":
            seen["body"] = json.loads(request.content)
            seen["auth"] = request.headers.get("Authorization")
            return httpx.Response(200, json={"code": 200, "data": ""})
        raise AssertionError

    c = _client(httpx.MockTransport(handler))
    c.confirm(biz_id="123", oss_id="OSS-1")
    assert seen["body"] == {
        "bizId": "123",
        "bizService": "geoService",
        "bizType": "geo-document",
        "fieldCode": "oss_id",
        "ossIds": ["OSS-1"],
        "purposeCode": "geo-document",
    }
    assert seen["auth"] == "Bearer tok"


def test_login_sends_runtime_encrypted_body_and_encrypt_key_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            seen["content"] = request.content.decode("utf-8")
            seen["encrypt_key"] = request.headers.get("encrypt-key")
            seen["content_type"] = request.headers.get("content-type")
            seen["clientid"] = request.headers.get("clientid")
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/upload":
            return _upload_resp("OSS-1")
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    assert c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf") == "OSS-1"
    assert seen["clientid"] == "cid"
    assert seen["encrypt_key"]
    assert "demo-pass" not in seen["content"]
    assert "demo-user" not in seen["content"]
    assert (seen["content_type"] or "").replace(" ", "") == "application/json;charset=UTF-8"


def test_no_credentials_in_logs(caplog):
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp(token="SECRET-TOKEN")
        return httpx.Response(403, text="nope")

    c = _client(httpx.MockTransport(handler))
    caplog.set_level("DEBUG")
    with pytest.raises(OSSUnrecoverableError):
        c.upload(file_name="a.pdf", content=b"x", content_type="application/pdf")
    text = caplog.text
    assert "SECRET-TOKEN" not in text
    assert "demo-pass" not in text
    assert "Bearer " not in text


def test_confirm_batch_body_and_headers():
    seen = {}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/confirm-batch":
            seen["body"] = json.loads(request.content)
            seen["auth"] = request.headers.get("Authorization")
            seen["clientid"] = request.headers.get("clientid")
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    c.confirm_batch(bindings=[("101", "OSS-A"), ("102", "OSS-B")])
    assert seen["clientid"] == "cid"
    assert seen["auth"] == "Bearer tok"
    assert seen["body"] == {
        "purposeCode": "geo-document",
        "bizService": "geoService",
        "bizType": "geo-document",
        "fieldCode": "oss_id",
        "bindings": [
            {"bizId": "101", "ossId": "OSS-A"},
            {"bizId": "102", "ossId": "OSS-B"},
        ],
    }


def test_confirm_batch_rejects_empty_and_over_50():
    c = _client(httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError)))
    with pytest.raises(OSSUnrecoverableError):
        c.confirm_batch(bindings=[])
    with pytest.raises(OSSUnrecoverableError):
        c.confirm_batch(bindings=[(str(i), f"O-{i}") for i in range(51)])


def test_delete_batch_body_and_delete_wrappers():
    seen = {"paths": []}

    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        if request.url.path == "/resource/oss/v2/business/delete-batch":
            seen["paths"].append(request.url.path)
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "msg": "ok",
                    "data": {
                        "acceptedIds": ["OSS-1"],
                        "alreadyDeletingIds": [],
                        "alreadyDeletedIds": [],
                    },
                },
            )
        raise AssertionError(request.url.path)

    c = _client(httpx.MockTransport(handler))
    c.delete(oss_id="OSS-1")
    assert seen["body"] == {"purposeCode": "geo-document", "ossIds": ["OSS-1"]}
    c.delete_many(oss_ids=["OSS-2", "OSS-3"])
    assert seen["body"] == {
        "purposeCode": "geo-document",
        "ossIds": ["OSS-2", "OSS-3"],
    }


def test_delete_batch_rejects_empty_and_over_50():
    c = _client(httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError)))
    with pytest.raises(OSSUnrecoverableError):
        c.delete_batch(oss_ids=[])
    with pytest.raises(OSSUnrecoverableError):
        c.delete_batch(oss_ids=[f"O-{i}" for i in range(51)])


def test_confirm_batch_business_code_not_200_is_unrecoverable():
    def handler(request):
        if request.url.path == "/auth/login":
            return _login_resp()
        return httpx.Response(200, json={"code": 500, "msg": "nope", "data": None})

    c = _client(httpx.MockTransport(handler))
    with pytest.raises(OSSUnrecoverableError, match="confirm-batch|confirm_batch"):
        c.confirm_batch(bindings=[("1", "OSS-1")])


def test_geo_generate_factory_uses_geo_generate_credentials(monkeypatch):
    from tests.test_config import make_settings

    from app.geo_monitoring.reports import oss_client as oc

    monkeypatch.setattr(
        oc,
        "get_settings",
        lambda: make_settings(
            OSS_USERNAME="report-user",
            GEO_GENERATE_OSS_CLIENT_ID="geo-gen-cid",
            GEO_GENERATE_OSS_USERNAME="gen-user",
        ),
    )
    oc.reset_oss_client_factory()
    gen = oc.build_geo_generate_oss_client_from_settings()
    report = oc.build_oss_client_from_settings()
    assert gen._username == "gen-user"
    assert gen._client_id == "geo-gen-cid"
    assert report._username == "report-user"
    assert report._client_id == ""


def test_deps_deleter_is_real_client_protocol(monkeypatch):
    from tests.test_config import make_settings

    from app.geo_generate.api.deps import get_oss_deleter
    from app.geo_monitoring.reports import oss_client as oc

    monkeypatch.setattr(
        oc,
        "get_settings",
        lambda: make_settings(
            GEO_GENERATE_OSS_CLIENT_ID="geo-gen-cid",
            GEO_GENERATE_OSS_USERNAME="gen-user",
        ),
    )
    oc.reset_oss_client_factory()
    deleter = get_oss_deleter()
    assert hasattr(deleter, "delete") and hasattr(deleter, "delete_many")
    assert not type(deleter).__name__.startswith("_OssDeleter")
