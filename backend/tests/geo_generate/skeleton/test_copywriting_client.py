"""中台（文案生成系统）客户端测试：加密登录 + PUT 周配置。

协议口径见 SPEC「2026-10-17-骨架周配置推送中台」§3：加密复用
``app.core.oss_login_crypto``；成功判定 HTTP 2xx 且业务 ``code == 200``；
无 token 缓存、无重试（一次推送尝试 = 一次登录 + 一次 PUT）。
"""

import base64
import json

import httpx
import pytest

from app.geo_generate.services.skeleton.copywriting_client import (
    CopywritingClient,
    CopywritingPushError,
    build_copywriting_client_from_settings,
    missing_copywriting_config_keys,
)

_CREDENTIALS = dict(
    base_url="https://midplatform.test",
    client_id="cid-1",
    username="geo-bot",
    password="secret-pass",
    # encrypt_oss_login_request 会真实解析公钥，这里运行时生成测试用 RSA 公钥
    rsa_public_key=None,
)


@pytest.fixture(scope="module")
def rsa_public_key_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )


@pytest.fixture
def credentials(rsa_public_key_pem) -> dict:
    return {**_CREDENTIALS, "rsa_public_key": rsa_public_key_pem}


def _client(credentials, handler) -> CopywritingClient:
    return CopywritingClient(
        **credentials,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


_LOGIN_OK = {
    "code": 200,
    "msg": "success",
    "data": {"access_token": "token-1", "expire_in": 3600},
}


def _login_capture_put(login_response, put_response, requests):
    """返回 handler：记录全部请求；登录响应与 PUT 响应可定制。"""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/auth/login":
            return httpx.Response(200, json=login_response)
        return httpx.Response(200, json=put_response)

    return handler


def test_put_week_config_success_flow(credentials):
    requests: list[httpx.Request] = []
    payload = {"weekStart": "2026-10-17", "writingSnapshot": {"platforms": []}}
    client = _client(
        credentials,
        _login_capture_put(_LOGIN_OK, {"code": 200, "msg": "success"}, requests),
    )

    body = client.put_week_config(project_id=1, payload=payload)

    assert body[1]["code"] == 200
    assert body[0] == 200
    assert [r.method for r in requests] == ["POST", "PUT"]
    login, put = requests
    # 登录：三件套请求头 + 密文裸文本 body（非 JSON）
    assert login.headers["clientid"] == "cid-1"
    assert login.headers["Content-Type"].startswith("application/json;charset=UTF-8")
    encrypt_key = login.headers["encrypt-key"]
    base64.b64decode(encrypt_key)  # RSA 密文为合法 Base64
    raw_body = login.content.decode("utf-8")
    decoded = base64.b64decode(raw_body)  # AES 密文 Base64
    assert len(decoded) % 16 == 0  # AES 块大小对齐
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw_body)
    # PUT：Bearer token + clientid + JSON payload
    assert str(put.url) == (
        "https://midplatform.test/copywriting/internal/geoGeneration/projects/1/weeks"
    )
    assert put.headers["Authorization"] == "Bearer token-1"
    assert put.headers["clientid"] == "cid-1"
    assert json.loads(put.content.decode("utf-8")) == payload


def test_put_week_config_login_business_code_rejected(credentials):
    requests: list[httpx.Request] = []
    client = _client(
        credentials,
        _login_capture_put(
            {"code": 500, "msg": "账号或密码错误"}, {}, requests
        ),
    )

    with pytest.raises(CopywritingPushError) as exc_info:
        client.put_week_config(project_id=1, payload={})

    assert exc_info.value.business_code == 500
    assert exc_info.value.http_status == 200
    assert [r.method for r in requests] == ["POST"]


def test_put_week_config_login_missing_token(credentials):
    client = _client(
        credentials,
        _login_capture_put(
            {"code": 200, "msg": "success", "data": {"access_token": ""}}, {}, []
        ),
    )

    with pytest.raises(CopywritingPushError, match="access_token"):
        client.put_week_config(project_id=1, payload={})


def test_put_week_config_put_business_code_rejected(credentials):
    requests: list[httpx.Request] = []
    client = _client(
        credentials,
        _login_capture_put(
            _LOGIN_OK, {"code": 500, "msg": "客群ID数组必须填写且至少包含一项，通用客群请传[\"\"]"}, requests
        ),
    )

    with pytest.raises(CopywritingPushError) as exc_info:
        client.put_week_config(project_id=1, payload={})

    assert exc_info.value.business_code == 500
    assert exc_info.value.http_status == 200
    # 上游 msg 随异常带出，供推送记录落 response_summary（对账事实源）
    assert "客群ID数组必须填写" in exc_info.value.upstream_message
    # 完整响应原文随异常带出，供推送记录落 error_message（不截断）
    assert exc_info.value.response_body is not None
    assert "客群ID数组必须填写" in exc_info.value.response_body
    assert [r.method for r in requests] == ["POST", "PUT"]


def test_put_week_config_business_failure_keeps_full_response_body(credentials):
    """业务失败必须保留完整响应原文，不能只留截断摘要。"""

    long_detail = "景区绑定明细-" + "x" * 500
    put_response = {
        "code": 500,
        "msg": "GEO项目未绑定当前租户的有效景区",
        "data": {"detail": long_detail},
    }
    client = _client(
        credentials, _login_capture_put(_LOGIN_OK, put_response, [])
    )

    with pytest.raises(CopywritingPushError) as exc_info:
        client.put_week_config(project_id=1, payload={})

    body = exc_info.value.response_body
    assert body is not None
    assert long_detail in body
    assert "GEO项目未绑定当前租户的有效景区" in body


def test_put_week_config_put_http_5xx_rejected(credentials):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json=_LOGIN_OK)
        return httpx.Response(502, text="bad gateway")

    client = _client(credentials, handler)

    with pytest.raises(CopywritingPushError) as exc_info:
        client.put_week_config(project_id=1, payload={})

    assert exc_info.value.http_status == 502
    assert exc_info.value.business_code is None
    # 非 2xx 同样保留原始响应文本
    assert exc_info.value.response_body == "bad gateway"


def test_put_week_config_network_error_wrapped(credentials):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = _client(credentials, handler)

    with pytest.raises(CopywritingPushError) as exc_info:
        client.put_week_config(project_id=1, payload={})

    assert exc_info.value.http_status is None
    assert exc_info.value.business_code is None
    assert "connection refused" in str(exc_info.value)


# ---- 工厂：配置未配齐返回 None（D10 判定集中点） --------------------------


def test_build_from_settings_returns_none_when_incomplete(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_BASE_URL", "https://mid.test")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_CLIENT_ID", "cid")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_USERNAME", "u")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_PASSWORD", "p")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY", "")
    get_settings.cache_clear()

    assert build_copywriting_client_from_settings() is None


def test_build_from_settings_reports_missing_keys(monkeypatch):
    """未配齐时必须能说出缺哪个键，供跳过日志与推送记录定位。"""
    from app.core.config import get_settings

    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_BASE_URL", "https://mid.test")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_CLIENT_ID", "cid")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_USERNAME", "u")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_PASSWORD", "")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY", "")
    get_settings.cache_clear()

    assert missing_copywriting_config_keys() == [
        "GEO_GENERATE_COPYWRITING_PASSWORD",
        "GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY",
    ]


def test_build_from_settings_reports_no_missing_keys_when_complete(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_BASE_URL", "https://mid.test")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_CLIENT_ID", "cid")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_USERNAME", "u")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_PASSWORD", "p")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY", "key")
    get_settings.cache_clear()

    assert missing_copywriting_config_keys() == []


def test_build_from_settings_returns_client_when_complete(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_BASE_URL", "https://mid.test/")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_CLIENT_ID", "cid")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_USERNAME", "u")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_PASSWORD", "p")
    monkeypatch.setenv("GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY", "key")
    get_settings.cache_clear()

    client = build_copywriting_client_from_settings()

    assert isinstance(client, CopywritingClient)
    assert client._base_url == "https://mid.test"
