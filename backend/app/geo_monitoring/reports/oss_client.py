"""OSS 业务客户端：登录 / 上传 / 业务确认 / 批量确认 / 批量删除。

外部契约来源 ``oss联调接口.postman_collection.json``：

- ``POST /auth/login``：请求头 ``clientid``、``encrypt-key``，请求体为加密登录体（裸文本）。
- ``POST /resource/oss/v2/business/upload?purposeCode=geo-document``：multipart，``Authorization: Bearer``。
- ``POST /resource/oss/v2/business/confirm``：JSON，``Authorization: Bearer``。
- ``POST /resource/oss/v2/business/confirm-batch``：JSON，``Authorization: Bearer``。
- ``POST /resource/oss/v2/business/delete-batch``：JSON，``Authorization: Bearer``。

规则：

- 三个接口均要求 HTTP 2xx 且响应体 ``code == 200``。
- 登录必须返回非空 ``data.access_token``；上传必须返回非空 ``data.ossId``。
- token 按 ``expire_in`` 在进程内缓存并预留安全窗口；并发刷新加锁。
- HTTP 401 或业务码 401：清缓存、重新登录、当前请求重试一次；再次 401 视为不可恢复。
- 网络/超时/连接错误、HTTP 5xx 最多重试 3 次（指数退避）。
- 其它 4xx 与业务 ``code != 200`` 视为不可恢复，不重试。
- 不记录登录体、token、Authorization 或完整响应。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import httpx

from app.core.logging import redact_sensitive_text
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_BACKOFF_BASE = 0.5
_MAX_BATCH = 50
_RETRYABLE_NETWORK = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


class OSSUnrecoverableError(Exception):
    """不可恢复错误：4xx（非 401）、业务 code!=200、登录失败或重试后仍 401。"""


class OSSRetryExhausted(Exception):
    """临时错误（网络/5xx）重试耗尽。"""


class OSSClient:
    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        username: str,
        password: str,
        rsa_public_key: str,
        tenant_id: str = "000000",
        connect_timeout: int,
        read_timeout: int,
        token_safety_window: int,
        purpose_code: str,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        time_monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client_id = client_id
        self._username = username
        self._password = password
        self._rsa_public_key = rsa_public_key
        self._tenant_id = tenant_id or "000000"
        self._purpose_code = purpose_code
        self._safety_window = token_safety_window
        self._sleep = sleep
        self._now = time_monotonic
        self._http = http_client or httpx.Client(
            timeout=httpx.Timeout(
                connect_timeout, read=read_timeout, write=read_timeout
            )
        )
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: float = 0.0

    # ---- 公共接口 -------------------------------------------------------
    def upload(self, *, file_name: str, content: bytes, content_type: str) -> str:
        """上传报告字节，返回非空 ossId。"""
        body = self._do_request(
            "POST",
            "/resource/oss/v2/business/upload",
            params={"purposeCode": self._purpose_code},
            files={"file": (file_name, content, content_type)},
            with_auth=True,
            step="upload",
        )
        oss_id = (body.get("data") or {}).get("ossId")
        if not oss_id:
            raise OSSUnrecoverableError("upload response missing ossId")
        return str(oss_id)

    def confirm(self, *, biz_id: str, oss_id: str) -> None:
        """对已上传的 ossId 发起业务确认。"""
        payload = {
            "bizId": str(biz_id),
            "bizService": "geoService",
            "bizType": "geo-document",
            "fieldCode": "oss_id",
            "ossIds": [str(oss_id)],
            "purposeCode": self._purpose_code,
        }
        self._do_request(
            "POST",
            "/resource/oss/v2/business/confirm",
            json_body=payload,
            with_auth=True,
            step="confirm",
        )

    def confirm_batch(self, *, bindings: list[tuple[str, str]]) -> None:
        """批量业务确认：bindings 每项为 (biz_id, oss_id)。"""
        if not bindings or len(bindings) > _MAX_BATCH:
            raise OSSUnrecoverableError(
                "confirm_batch bindings size out of range 1..50"
            )
        payload = {
            "purposeCode": self._purpose_code,
            "bizService": "geoService",
            "bizType": "geo-document",
            "fieldCode": "oss_id",
            "bindings": [
                {"bizId": str(biz_id), "ossId": str(oss_id)}
                for biz_id, oss_id in bindings
            ],
        }
        self._do_request(
            "POST",
            "/resource/oss/v2/business/confirm-batch",
            json_body=payload,
            with_auth=True,
            step="confirm_batch",
        )

    def delete_batch(self, *, oss_ids: list[str]) -> None:
        """批量删除 ossId。"""
        if not oss_ids or len(oss_ids) > _MAX_BATCH:
            raise OSSUnrecoverableError(
                "delete_batch oss_ids size out of range 1..50"
            )
        payload = {
            "purposeCode": self._purpose_code,
            "ossIds": [str(x) for x in oss_ids],
        }
        self._do_request(
            "POST",
            "/resource/oss/v2/business/delete-batch",
            json_body=payload,
            with_auth=True,
            step="delete_batch",
        )

    def delete(self, *, oss_id: str) -> None:
        """删除单个 ossId。"""
        self.delete_batch(oss_ids=[str(oss_id)])

    def delete_many(self, *, oss_ids: list[str]) -> None:
        """删除多个 ossId。"""
        self.delete_batch(oss_ids=[str(x) for x in oss_ids])

    # ---- token 缓存 -----------------------------------------------------
    def _ensure_token(self, *, force: bool = False) -> str:
        now = self._now()
        with self._lock:
            if not force and self._token and now < self._expires_at:
                return self._token
            token, expire_in = self._login()
            ttl = max(1, expire_in - self._safety_window)
            self._token = token
            self._expires_at = now + ttl
            return token

    def _clear_token(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0

    def _login(self) -> tuple[str, int]:
        from app.core.oss_login_crypto import encrypt_oss_login_request

        # 每次登录现场加密（与 Postman 前置脚本同口径），不落库、不缓存密文。
        encrypted_body, encrypt_key = encrypt_oss_login_request(
            client_id=self._client_id,
            username=self._username,
            password=self._password,
            rsa_public_key=self._rsa_public_key,
            tenant_id=self._tenant_id,
        )
        body = self._do_request(
            "POST",
            "/auth/login",
            content=encrypted_body,
            extra_headers={
                "Content-Type": "application/json;charset=UTF-8",
                "encrypt-key": encrypt_key,
            },
            with_auth=False,
            step="login",
        )
        data = body.get("data") or {}
        token = data.get("access_token")
        expire_in = data.get("expire_in") or 0
        if not token:
            raise OSSUnrecoverableError("login response missing access_token")
        return str(token), int(expire_in)

    # ---- 内部 HTTP ------------------------------------------------------
    def _do_request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        content: str | bytes | None = None,
        json_body: Any | None = None,
        files: Any | None = None,
        extra_headers: dict | None = None,
        with_auth: bool = True,
        step: str,
    ) -> dict:
        refreshed = False
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            token = self._ensure_token() if with_auth else None
            headers: dict[str, str] = {"clientid": self._client_id}
            if with_auth and token:
                headers["Authorization"] = f"Bearer {token}"
            if extra_headers:
                headers.update(extra_headers)
            try:
                resp = self._http.request(
                    method,
                    self._base_url + path,
                    params=params,
                    content=content,
                    json=json_body,
                    files=files,
                    headers=headers,
                )
            except _RETRYABLE_NETWORK as exc:
                last_exc = exc
                logger.info(
                    "oss step=%s retryable_error attempt=%s/%s",
                    step,
                    attempt + 1,
                    _MAX_RETRIES,
                )
                self._sleep(_BACKOFF_BASE * (2 ** attempt))
                continue

            if resp.status_code == 401:
                if with_auth and not refreshed:
                    refreshed = True
                    self._clear_token()
                    self._ensure_token(force=True)
                    logger.info("oss step=%s token_refreshed", step)
                    continue
                raise OSSUnrecoverableError(f"oss step={step} http=401 after refresh")

            if resp.status_code >= 500:
                last_exc = OSSUnrecoverableError(
                    f"oss step={step} http={resp.status_code}"
                )
                logger.info(
                    "oss step=%s server_error attempt=%s/%s http=%s",
                    step,
                    attempt + 1,
                    _MAX_RETRIES,
                    resp.status_code,
                )
                self._sleep(_BACKOFF_BASE * (2 ** attempt))
                continue

            if not (200 <= resp.status_code < 300):
                raise OSSUnrecoverableError(f"oss step={step} http={resp.status_code}")

            body = self._parse_json(resp, step)
            if body.get("code") == 401 and with_auth:
                if not refreshed:
                    refreshed = True
                    self._clear_token()
                    self._ensure_token(force=True)
                    logger.info("oss step=%s token_refreshed", step)
                    continue
                raise OSSUnrecoverableError(
                    f"oss step={step} business_code=401 after refresh"
                )
            if body.get("code") != 200:
                upstream_message = redact_sensitive_text(
                    str(body.get("msg") or body.get("message") or "")
                )[:160]
                trace_id = next(
                    (
                        resp.headers.get(header_name)
                        for header_name in (
                            "x-request-id",
                            "x-trace-id",
                            "trace-id",
                        )
                        if resp.headers.get(header_name)
                    ),
                    None,
                )
                logger.warning(
                    "oss step=%s business_code=%s upstream_message=%s trace_id=%s",
                    step,
                    body.get("code"),
                    upstream_message,
                    trace_id,
                )
                raise OSSUnrecoverableError(
                    f"oss step={step} business_code={body.get('code')}"
                )
            return body

        raise OSSRetryExhausted(
            f"oss step={step} retries_exhausted"
        ) from last_exc

    def _parse_json(self, resp: httpx.Response, step: str) -> dict:
        try:
            parsed = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise OSSUnrecoverableError(
                f"oss step={step} non_json http={resp.status_code}"
            ) from exc
        if not isinstance(parsed, dict):
            raise OSSUnrecoverableError(f"oss step={step} malformed_body")
        return parsed


# ---- 进程级工厂（测试可替换）-------------------------------------------
_factory: Callable[[], OSSClient] | None = None
_default_client: OSSClient | None = None
_geo_factory: Callable[[], OSSClient] | None = None
_geo_default_client: OSSClient | None = None


def configure_oss_client_factory(factory: Callable[[], OSSClient] | None) -> None:
    """注入可替换的 OSSClient 工厂，便于测试。"""
    global _factory
    _factory = factory


def configure_geo_generate_oss_client_factory(
    factory: Callable[[], OSSClient] | None,
) -> None:
    """注入可替换的生成域 OSSClient 工厂，便于测试。"""
    global _geo_factory
    _geo_factory = factory


def reset_oss_client_factory() -> None:
    global _factory, _default_client, _geo_factory, _geo_default_client
    _factory = None
    _default_client = None
    _geo_factory = None
    _geo_default_client = None


def build_oss_client_from_settings() -> OSSClient:
    s = get_settings()
    return OSSClient(
        base_url=s.OSS_BASE_URL,
        client_id=s.OSS_CLIENT_ID,
        username=s.OSS_USERNAME,
        password=s.OSS_PASSWORD.get_secret_value(),
        rsa_public_key=s.OSS_RSA_PUBLIC_KEY,
        tenant_id=s.OSS_TENANT_ID,
        connect_timeout=s.OSS_CONNECT_TIMEOUT_SECONDS,
        read_timeout=s.OSS_READ_TIMEOUT_SECONDS,
        token_safety_window=s.OSS_TOKEN_SAFETY_WINDOW_SECONDS,
        purpose_code=s.OSS_UPLOAD_PURPOSE_CODE,
    )


def build_geo_generate_oss_client_from_settings() -> OSSClient:
    """用 GEO_GENERATE_OSS_* 账号构建客户端；base_url/超时/purpose 共用 OSS_*。"""
    s = get_settings()
    return OSSClient(
        base_url=s.OSS_BASE_URL,
        client_id=s.GEO_GENERATE_OSS_CLIENT_ID,
        username=s.GEO_GENERATE_OSS_USERNAME,
        password=s.GEO_GENERATE_OSS_PASSWORD.get_secret_value(),
        rsa_public_key=s.GEO_GENERATE_OSS_RSA_PUBLIC_KEY,
        tenant_id=s.GEO_GENERATE_OSS_TENANT_ID,
        connect_timeout=s.OSS_CONNECT_TIMEOUT_SECONDS,
        read_timeout=s.OSS_READ_TIMEOUT_SECONDS,
        token_safety_window=s.OSS_TOKEN_SAFETY_WINDOW_SECONDS,
        purpose_code=s.OSS_UPLOAD_PURPOSE_CODE,
    )


def get_oss_client() -> OSSClient:
    """返回当前 OSSClient：优先使用注入工厂，否则惰性构建进程级单例。"""
    global _default_client
    if _factory is not None:
        return _factory()
    if _default_client is None:
        _default_client = build_oss_client_from_settings()
    return _default_client


def get_geo_generate_oss_client() -> OSSClient:
    """返回生成域 OSSClient：独立单例与工厂，不与报告侧共享 token 缓存。"""
    global _geo_default_client
    if _geo_factory is not None:
        return _geo_factory()
    if _geo_default_client is None:
        _geo_default_client = build_geo_generate_oss_client_from_settings()
    return _geo_default_client
