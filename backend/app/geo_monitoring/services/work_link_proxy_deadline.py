"""作品引用验活受控代理的密钥环解析与签名 deadline 头构造。

实现设计 §6.1 的签名绝对截止时间头与 §6.4 的严格密钥文件格式。Python
（Worker preflight / 链接检查）与 Go（geo-smokescreen 代理）共用同一协议，
公开确定性测试向量固定于 ``ops/link-check-proxy/testdata/deadline_vectors.json``。

- 头名：``X-GEO-Link-Check-Deadline``
- 头格式：``v1;<key_id>;<check_id>;<deadline_epoch_ms>;<signature_hex>``
- payload：``version + "\\n" + key_id + "\\n" + check_id + "\\n" + deadline_epoch_ms``
- 签名：HMAC-SHA256，64 位小写十六进制
- deadline：当前墙钟毫秒 + 8000 ms（代理对重定向不刷新预算）

解析失败与构造失败均只指出字段与规则，不回显任何输入值；密钥绝不进入
异常文本。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEADLINE_HEADER_NAME = "X-GEO-Link-Check-Deadline"
PROXY_HARD_TIMEOUT_MS = 8_000

_DEADLINE_PROTOCOL_VERSION = "v1"
_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_CHECK_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_BASE64URL_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_KEY_SECRET_BYTES = 32
_MAX_KEYS = 2
_TOP_LEVEL_FIELDS = frozenset({"active_key_id", "keys"})


class DeadlineKeyRingError(ValueError):
    """密钥文件不满足设计 §6.4 的严格格式时拒绝加载。"""


@dataclass(frozen=True, slots=True)
class DeadlineKeyRing:
    active_key_id: str
    keys: Mapping[str, bytes]


def load_deadline_key_ring(path: str | Path) -> DeadlineKeyRing:
    """解析并校验 deadline 密钥文件（设计 §6.4）。

    顶层只允许 ``active_key_id`` 与 ``keys``；``keys`` 一至两项且必须包含
    active key；key_id 匹配 ``[A-Za-z0-9._-]{1,32}``；secret 为无填充
    Base64URL 且解码后恰好 32 字节。重复键、未知字段、空值、非法编码与
    多于两把密钥一律拒绝。异常文本不包含任何输入值。
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise DeadlineKeyRingError(
            "deadline key file is not readable"
        ) from None

    try:
        data = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    except DeadlineKeyRingError:
        raise
    except json.JSONDecodeError:
        raise DeadlineKeyRingError(
            "deadline key file is not valid JSON"
        ) from None

    if not isinstance(data, dict):
        raise DeadlineKeyRingError(
            "deadline key file top level must be a JSON object"
        )

    unknown = set(data) - _TOP_LEVEL_FIELDS
    if unknown:
        raise DeadlineKeyRingError(
            "deadline key file contains unknown top-level field(s)"
        )

    active_key_id = data.get("active_key_id")
    if not isinstance(active_key_id, str) or not _KEY_ID_PATTERN.fullmatch(
        active_key_id
    ):
        raise DeadlineKeyRingError(
            "active_key_id must be a string matching [A-Za-z0-9._-]{1,32}"
        )

    keys_raw = data.get("keys")
    if not isinstance(keys_raw, dict):
        raise DeadlineKeyRingError(
            "keys must be a non-null JSON object"
        )
    if not keys_raw:
        raise DeadlineKeyRingError("keys must contain at least one key")
    if len(keys_raw) > _MAX_KEYS:
        raise DeadlineKeyRingError(
            f"keys must contain at most {_MAX_KEYS} keys"
        )
    if active_key_id not in keys_raw:
        raise DeadlineKeyRingError("keys must contain active_key_id")

    keys: dict[str, bytes] = {}
    for key_id, secret_value in keys_raw.items():
        if not isinstance(key_id, str) or not _KEY_ID_PATTERN.fullmatch(key_id):
            raise DeadlineKeyRingError(
                "key_id must match [A-Za-z0-9._-]{1,32}"
            )
        if not isinstance(secret_value, str):
            raise DeadlineKeyRingError("secret must be a string")
        keys[key_id] = _decode_secret(secret_value)
    return DeadlineKeyRing(active_key_id=active_key_id, keys=keys)


def build_proxy_deadline_header(
    key_ring: DeadlineKeyRing,
    *,
    now_epoch_ms: int | None = None,
    check_id: str | None = None,
) -> str:
    """构造 ``X-GEO-Link-Check-Deadline`` 头的值（设计 §6.1）。

    deadline 为当前墙钟毫秒 + 8000 ms；payload 为
    ``version + "\\n" + key_id + "\\n" + check_id + "\\n" + deadline_epoch_ms``，
    使用 active key 的 HMAC-SHA256 生成 64 位小写十六进制签名。错误只指出
    字段与规则，不回显输入。
    """
    if key_ring.active_key_id not in key_ring.keys:
        raise ValueError("active key is missing from the key ring")

    if check_id is None:
        check_id = secrets.token_hex(16)
    elif not isinstance(check_id, str) or not _CHECK_ID_PATTERN.fullmatch(check_id):
        raise ValueError("check_id must be 32 lowercase hex characters")

    if now_epoch_ms is None:
        now_epoch_ms = int(time.time() * 1000)
    elif not isinstance(now_epoch_ms, int) or now_epoch_ms < 0:
        raise ValueError("now_epoch_ms must be a non-negative integer")

    deadline_epoch_ms = now_epoch_ms + PROXY_HARD_TIMEOUT_MS
    key_id = key_ring.active_key_id
    payload = "\n".join(
        (_DEADLINE_PROTOCOL_VERSION, key_id, check_id, str(deadline_epoch_ms))
    )
    signature = hmac.new(
        key_ring.keys[key_id], payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return ";".join(
        (
            _DEADLINE_PROTOCOL_VERSION,
            key_id,
            check_id,
            str(deadline_epoch_ms),
            signature,
        )
    )


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DeadlineKeyRingError(
                "deadline key file contains duplicate JSON key(s)"
            )
        result[key] = value
    return result


def _decode_secret(value: str) -> bytes:
    if not _BASE64URL_PATTERN.fullmatch(value) or len(value) % 4 == 1:
        raise DeadlineKeyRingError("secret must be unpadded Base64URL")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error:
        raise DeadlineKeyRingError("secret must be unpadded Base64URL") from None
    if len(decoded) != _KEY_SECRET_BYTES:
        raise DeadlineKeyRingError(
            f"secret must decode to exactly {_KEY_SECRET_BYTES} bytes"
        )
    return decoded
