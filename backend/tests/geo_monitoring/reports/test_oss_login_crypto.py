"""OSS 登录加密与 Postman 前置脚本同口径校验。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from app.geo_monitoring.reports.oss_login_crypto import (
    encrypt_oss_login_request,
    validate_oss_rsa_public_key,
)

_FIXTURE = json.loads(
    (
        Path(__file__).resolve().parent
        / "fixtures"
        / "oss_login_postman_contract.json"
    ).read_text(encoding="utf-8")
)


def _rsa_keypair_pem() -> tuple[object, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return private_key, public_pem


def test_encrypt_oss_login_request_roundtrip_matches_postman_contract():
    private_key, public_pem = _rsa_keypair_pem()
    aes_password = "Aa0Bb1Cc2Dd3Ee4F"  # 16 bytes
    body_b64, encrypt_key_b64 = encrypt_oss_login_request(
        client_id="cid-1",
        username="demo-user",
        password="demo-pass",
        rsa_public_key=public_pem,
        tenant_id="000000",
        aes_password=aes_password,
    )

    # encrypt-key: RSA(PKCS1) 解密得到 Base64(AES 密钥字符串)
    rsa_plain = private_key.decrypt(
        base64.b64decode(encrypt_key_b64), asym_padding.PKCS1v15()
    )
    assert rsa_plain == base64.b64encode(aes_password.encode("utf-8"))

    # body: AES-ECB/PKCS7 解密得到固定字段序 JSON
    decryptor = Cipher(
        algorithms.AES(aes_password.encode("utf-8")), modes.ECB()
    ).decryptor()
    padded = decryptor.update(base64.b64decode(body_b64)) + decryptor.finalize()
    unpadder = PKCS7(128).unpadder()
    plaintext = (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
    assert plaintext == json.dumps(
        {
            "clientId": "cid-1",
            "grantType": "password",
            "tenantId": "000000",
            "username": "demo-user",
            "password": "demo-pass",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def test_postman_contract_golden_aes_body_is_stable():
    """固定 AES 密钥下 body 密文必须与联调契约 fixture 完全一致（AES-ECB 可重复）。"""
    fx = _FIXTURE["fixture"]
    algo = _FIXTURE["algorithm"]
    assert algo["plaintext_fields_order"] == [
        "clientId",
        "grantType",
        "tenantId",
        "username",
        "password",
    ]
    assert algo["content_type"] == "application/json;charset=UTF-8"

    body_b64, encrypt_key_b64 = encrypt_oss_login_request(
        client_id=fx["client_id"],
        username=fx["username"],
        password=fx["password"],
        rsa_public_key=fx["rsa_public_key_pem"],
        tenant_id=fx["tenant_id"],
        aes_password=fx["aes_password"],
    )
    assert body_b64 == fx["encrypted_body_b64"]
    assert encrypt_key_b64  # RSA PKCS1 密文不可重复，只要求非空


def test_encrypt_accepts_literal_escaped_newlines_in_pem():
    """Nacos/.env 常见字面量 \\n 必须可解析。"""
    fx = _FIXTURE["fixture"]
    escaped = fx["rsa_public_key_pem"].replace("\n", "\\n")
    assert "\\n" in escaped
    body_b64, encrypt_key_b64 = encrypt_oss_login_request(
        client_id=fx["client_id"],
        username=fx["username"],
        password=fx["password"],
        rsa_public_key=escaped,
        tenant_id=fx["tenant_id"],
        aes_password=fx["aes_password"],
    )
    assert body_b64 == fx["encrypted_body_b64"]
    assert encrypt_key_b64


def test_encrypt_accepts_raw_base64_der_public_key():
    private_key, _public_pem = _rsa_keypair_pem()
    der_b64 = base64.b64encode(
        private_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    ).decode("ascii")
    body_b64, encrypt_key_b64 = encrypt_oss_login_request(
        client_id="cid",
        username="u",
        password="p",
        rsa_public_key=der_b64,
        aes_password="0123456789abcdef",
    )
    assert body_b64 and encrypt_key_b64


def test_validate_oss_rsa_public_key_rejects_malformed_and_non_rsa():
    with pytest.raises(ValueError, match="OSS_RSA_PUBLIC_KEY"):
        validate_oss_rsa_public_key(
            "-----BEGIN PUBLIC KEY-----\nnot-a-key\n-----END PUBLIC KEY-----"
        )
    with pytest.raises(ValueError, match="OSS_RSA_PUBLIC_KEY"):
        validate_oss_rsa_public_key("   ")

    ec_pem = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    with pytest.raises(ValueError, match="RSA"):
        validate_oss_rsa_public_key(ec_pem)

    validate_oss_rsa_public_key(_FIXTURE["fixture"]["rsa_public_key_pem"])
