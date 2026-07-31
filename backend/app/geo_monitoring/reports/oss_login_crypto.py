"""OSS 登录请求加密：与 Postman 前置脚本同口径（AES-ECB + RSA PKCS#1 v1.5）。"""

from __future__ import annotations

import base64
import json
import secrets
import string

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

_AES_ALPHABET = string.ascii_letters + string.digits


def _normalize_public_key_text(public_key_value: str) -> str:
    """兼容多行 PEM、字面量 \\n（Nacos/.env）、以及纯 Base64 DER。"""
    value = public_key_value.strip()
    if "\\n" in value:
        value = value.replace("\\n", "\n")
    return value.strip()


def _build_public_key_pem(public_key_value: str) -> bytes:
    value = _normalize_public_key_text(public_key_value)
    if "BEGIN PUBLIC KEY" in value:
        return value.encode("utf-8")
    normalized = "".join(value.split())
    if not normalized:
        raise ValueError("OSS_RSA_PUBLIC_KEY is empty")
    lines = [normalized[i : i + 64] for i in range(0, len(normalized), 64)]
    pem = "\n".join(
        ["-----BEGIN PUBLIC KEY-----", *lines, "-----END PUBLIC KEY-----"]
    )
    return pem.encode("utf-8")


def _load_rsa_public_key(public_key_value: str) -> RSAPublicKey:
    pem = _build_public_key_pem(public_key_value)
    try:
        key = serialization.load_pem_public_key(pem)
    except Exception as exc:  # noqa: BLE001 — 统一为配置可读错误
        raise ValueError(
            "OSS_RSA_PUBLIC_KEY is not a valid PEM/Base64 DER public key"
        ) from exc
    if not isinstance(key, RSAPublicKey):
        raise ValueError("OSS_RSA_PUBLIC_KEY must be an RSA public key")
    return key


def validate_oss_rsa_public_key(public_key_value: str) -> None:
    """配置阶段校验：非空且可解析为 RSA 公钥。"""
    if not public_key_value or not public_key_value.strip():
        raise ValueError("OSS_RSA_PUBLIC_KEY is required")
    _load_rsa_public_key(public_key_value)


def generate_aes_password(*, length: int = 16) -> str:
    """生成与 Postman 一致的字母数字 AES 密钥（默认 16 位）。"""
    return "".join(secrets.choice(_AES_ALPHABET) for _ in range(length))


def encrypt_oss_login_request(
    *,
    client_id: str,
    username: str,
    password: str,
    rsa_public_key: str,
    tenant_id: str = "000000",
    aes_password: str | None = None,
) -> tuple[str, str]:
    """构造登录密文。

    返回 ``(encrypted_body, encrypt_key)``，分别对应请求体与 ``encrypt-key`` 头。
    算法对齐 ``oss联调接口.postman_collection.json`` 获取 token 前置脚本：
    1. JSON 明文：clientId/grantType/tenantId/username/password（固定字段序）
    2. AES-128-ECB/PKCS7 加密明文 → Base64 请求体
    3. 先 Base64(AES 密钥字符串)，再 RSA/PKCS1 v1.5 加密 → Base64 作为 encrypt-key
    """
    payload = {
        "clientId": client_id,
        "grantType": "password",
        "tenantId": tenant_id,
        "username": username,
        "password": password,
    }
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    aes_key = aes_password or generate_aes_password()
    if len(aes_key.encode("utf-8")) != 16:
        raise ValueError("AES password must be exactly 16 bytes")

    padder = PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(aes_key.encode("utf-8")), modes.ECB()).encryptor()
    encrypted_body = base64.b64encode(
        encryptor.update(padded) + encryptor.finalize()
    ).decode("ascii")

    aes_password_b64 = base64.b64encode(aes_key.encode("utf-8"))
    public_key = _load_rsa_public_key(rsa_public_key)
    rsa_cipher = public_key.encrypt(aes_password_b64, asym_padding.PKCS1v15())
    encrypt_key = base64.b64encode(rsa_cipher).decode("ascii")
    return encrypted_body, encrypt_key
