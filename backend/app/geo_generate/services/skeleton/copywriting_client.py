"""中台（文案生成系统）客户端：加密登录 + 同步周配置。

外部契约来源「文案生成联调接口.openapi.json」与 Apifox 登录加密脚本；登录
加密协议与 OSS 网关同源，直接复用 ``app.core.oss_login_crypto``。

规则（SPEC「2026-10-17-骨架周配置推送中台」§3）：

- ``POST /auth/login``：请求头 ``clientid`` / ``encrypt-key``，body 为 AES 密文
  裸文本；成功 = HTTP 2xx 且业务 ``code == 200`` 且 ``data.access_token`` 非空。
- ``PUT /copywriting/internal/geoGeneration/projects/{id}/weeks``：``Authorization:
  Bearer`` + ``clientid``；成功 = HTTP 2xx 且业务 ``code == 200``（网关家族口径
  推定，联调验证）。
- 无 token 缓存、无重试：一次推送尝试 = 一次登录 + 一次 PUT；失败统一抛
  ``CopywritingPushError``（携带 http_status / business_code 供落推送记录）。
- 不记录登录体、token、Authorization；上游 msg 经脱敏截断后进入日志。
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import get_settings
from app.core.logging import redact_sensitive_text
from app.core.oss_login_crypto import encrypt_oss_login_request

logger = logging.getLogger(__name__)


class CopywritingPushError(Exception):
    """推送失败：登录失败、网络/超时、HTTP 非 2xx 或业务 code != 200。

    ``upstream_message`` 携带脱敏后的上游 msg（业务失败时存在），供推送
    记录落 ``response_summary``——完整响应对账进数据库而非只进日志。
    ``response_body`` 携带脱敏后的完整响应原文（HTTP 非 2xx / 非 JSON /
    业务失败时存在），定位问题时无需再去翻中台日志。
    """

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        business_code: int | None = None,
        upstream_message: str | None = None,
        response_body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.business_code = business_code
        self.upstream_message = upstream_message
        self.response_body = response_body


class CopywritingClient:
    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        username: str,
        password: str,
        rsa_public_key: str,
        tenant_id: str = "000000",
        timeout_seconds: int = 30,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client_id = client_id
        self._username = username
        self._password = password
        self._rsa_public_key = rsa_public_key
        self._tenant_id = tenant_id or "000000"
        self._http = http_client or httpx.Client(timeout=timeout_seconds)

    # ---- 业务接口 -------------------------------------------------------
    def put_week_config(self, *, project_id: int, payload: dict) -> tuple[int, dict]:
        """登录后推送周配置；成功返回 ``(http_status, body)`` 供落推送记录。"""
        token = self._login()
        return self._request_json(
            "PUT",
            f"/copywriting/internal/geoGeneration/projects/{project_id}/weeks",
            json_body=payload,
            token=token,
            step="put_week_config",
        )

    # ---- 登录 -----------------------------------------------------------
    def _login(self) -> str:
        # 每次登录现场加密（与 Postman 前置脚本同口径），不落库、不缓存密文。
        encrypted_body, encrypt_key = encrypt_oss_login_request(
            client_id=self._client_id,
            username=self._username,
            password=self._password,
            rsa_public_key=self._rsa_public_key,
            tenant_id=self._tenant_id,
        )
        _, body = self._request_json(
            "POST",
            "/auth/login",
            content=encrypted_body,
            extra_headers={
                "Content-Type": "application/json;charset=UTF-8",
                "encrypt-key": encrypt_key,
            },
            token=None,
            step="login",
        )
        token = (body.get("data") or {}).get("access_token")
        if not token:
            raise CopywritingPushError(
                "login response missing access_token",
                http_status=200,
                response_body=redact_sensitive_text(str(body)),
            )
        return str(token)

    # ---- 内部 HTTP ------------------------------------------------------
    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        content: str | None = None,
        extra_headers: dict[str, str] | None = None,
        token: str | None,
        step: str,
    ) -> dict:
        headers: dict[str, str] = {"clientid": self._client_id}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if extra_headers:
            headers.update(extra_headers)
        try:
            resp = self._http.request(
                method,
                self._base_url + path,
                content=content,
                json=json_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            logger.info("copywriting step=%s network_error=%s", step, type(exc).__name__)
            raise CopywritingPushError(
                f"copywriting step={step} network error: {exc}"
            ) from exc

        if not (200 <= resp.status_code < 300):
            raw_body = redact_sensitive_text(resp.text)
            logger.info(
                "copywriting step=%s http=%s response_body=%s",
                step,
                resp.status_code,
                raw_body,
            )
            raise CopywritingPushError(
                f"copywriting step={step} http={resp.status_code}",
                http_status=resp.status_code,
                response_body=raw_body,
            )

        body = self._parse_json(resp, step)
        code = body.get("code")
        if code != 200:
            upstream = redact_sensitive_text(
                str(body.get("msg") or body.get("message") or "")
            )
            raw_body = redact_sensitive_text(resp.text)
            logger.info(
                "copywriting step=%s business_code=%s upstream_message=%s"
                " response_body=%s",
                step,
                code,
                upstream,
                raw_body,
            )
            raise CopywritingPushError(
                f"copywriting step={step} business_code={code}",
                http_status=resp.status_code,
                business_code=code if isinstance(code, int) else None,
                upstream_message=upstream or None,
                response_body=raw_body,
            )
        return resp.status_code, body

    def _parse_json(self, resp: httpx.Response, step: str) -> dict:
        try:
            parsed = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise CopywritingPushError(
                f"copywriting step={step} non_json http={resp.status_code}",
                http_status=resp.status_code,
                response_body=redact_sensitive_text(resp.text),
            ) from exc
        if not isinstance(parsed, dict):
            raise CopywritingPushError(
                f"copywriting step={step} malformed_body",
                http_status=resp.status_code,
                response_body=redact_sensitive_text(resp.text),
            )
        return parsed


def missing_copywriting_config_keys() -> list[str]:
    """返回当前进程中为空的必配项键名（按声明顺序，供日志与推送记录定位）。"""
    s = get_settings()
    checks = (
        ("GEO_GENERATE_COPYWRITING_BASE_URL", s.GEO_GENERATE_COPYWRITING_BASE_URL.strip()),
        ("GEO_GENERATE_COPYWRITING_CLIENT_ID", s.GEO_GENERATE_COPYWRITING_CLIENT_ID.strip()),
        ("GEO_GENERATE_COPYWRITING_USERNAME", s.GEO_GENERATE_COPYWRITING_USERNAME.strip()),
        (
            "GEO_GENERATE_COPYWRITING_PASSWORD",
            s.GEO_GENERATE_COPYWRITING_PASSWORD.get_secret_value(),
        ),
        (
            "GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY",
            s.GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY.strip(),
        ),
    )
    return [name for name, value in checks if not value]


def build_copywriting_client_from_settings() -> CopywritingClient | None:
    """按配置构建客户端；5 项必配任一为空返回 None（功能关闭，D10）。"""
    if missing_copywriting_config_keys():
        return None
    s = get_settings()
    return CopywritingClient(
        base_url=s.GEO_GENERATE_COPYWRITING_BASE_URL.strip(),
        client_id=s.GEO_GENERATE_COPYWRITING_CLIENT_ID.strip(),
        username=s.GEO_GENERATE_COPYWRITING_USERNAME.strip(),
        password=s.GEO_GENERATE_COPYWRITING_PASSWORD.get_secret_value(),
        rsa_public_key=s.GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY.strip(),
        tenant_id=s.GEO_GENERATE_COPYWRITING_TENANT_ID,
        timeout_seconds=s.GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS,
    )
