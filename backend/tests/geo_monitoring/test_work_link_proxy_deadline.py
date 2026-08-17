"""作品引用验活受控代理 deadline 头跨语言协议的密钥解析与签名单元测试。

覆盖设计 §6.1 签名 deadline 头与 §6.4 严格密钥文件格式；公开确定性测试
向量固定于 ``ops/link-check-proxy/testdata/deadline_vectors.json``（Python
与 Go 代理共用同一协议与向量）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from pathlib import Path

import pytest

from app.geo_monitoring.services.work_link_proxy_deadline import (
    DEADLINE_HEADER_NAME,
    PROXY_HARD_TIMEOUT_MS,
    DeadlineKeyRing,
    DeadlineKeyRingError,
    build_proxy_deadline_header,
    load_deadline_key_ring,
)

# 与 ops/link-check-proxy/testdata/deadline_vectors.json 相同的公开确定性向量
_TEST_KEY_ID = "test-key-1"
_TEST_SECRET_BASE64URL = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
_TEST_CHECK_ID = "00112233445566778899aabbccddeeff"
_TEST_SIGNATURE_HEX = "05238ed4ebed94a54d55a3a54289249dd9dca26a158c720e75b46bf9880a37f0"

# 第二把旧密钥（32 字节 0x02..0x21），仅用于两密钥场景
_PREV_SECRET_BASE64URL = "AgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICE"


def _repo_root() -> Path:
    # backend/tests/geo_monitoring/test_*.py → parents[3] 为仓库根
    return Path(__file__).resolve().parents[3]


def _write_raw(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "deadline_keys.json"
    path.write_text(text, encoding="utf-8")
    return path


def _write_obj(tmp_path: Path, obj: object) -> Path:
    return _write_raw(tmp_path, json.dumps(obj))


def write_test_key_file(tmp_path: Path) -> Path:
    """写入合法单密钥文件（brief 示例测试共用）。"""
    return _write_obj(
        tmp_path,
        {
            "active_key_id": _TEST_KEY_ID,
            "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL},
        },
    )


def _load_shared_vector() -> dict:
    path = (
        _repo_root() / "ops" / "link-check-proxy" / "testdata" / "deadline_vectors.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_build_deadline_header_matches_shared_vector(tmp_path) -> None:
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    header = build_proxy_deadline_header(
        ring,
        now_epoch_ms=1786912337678,
        check_id="00112233445566778899aabbccddeeff",
    )
    assert header.endswith(
        "05238ed4ebed94a54d55a3a54289249dd9dca26a158c720e75b46bf9880a37f0"
    )


def test_protocol_constants_are_locked() -> None:
    assert DEADLINE_HEADER_NAME == "X-GEO-Link-Check-Deadline"
    assert PROXY_HARD_TIMEOUT_MS == 8000


def test_shared_vector_file_locks_cross_language_protocol(tmp_path) -> None:
    """Python 签名必须逐字段复现共享向量，锁定 Go 侧可复用的协议。"""
    vector = _load_shared_vector()
    assert vector["signature_hex"] == _TEST_SIGNATURE_HEX

    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    header = build_proxy_deadline_header(
        ring,
        now_epoch_ms=vector["deadline_epoch_ms"] - PROXY_HARD_TIMEOUT_MS,
        check_id=vector["check_id"],
    )
    expected = (
        f"v1;{vector['key_id']};{vector['check_id']};"
        f"{vector['deadline_epoch_ms']};{vector['signature_hex']}"
    )
    assert header == expected
    assert header.endswith(vector["signature_hex"])

    # payload 字段必须与协议定义逐字节一致
    key_id, check_id, deadline, _signature = header.split(";")[1:]
    payload = "\n".join(("v1", key_id, check_id, deadline))
    assert payload == vector["payload"]


def test_header_uses_deadline_equal_to_now_plus_hard_timeout(tmp_path) -> None:
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    header = build_proxy_deadline_header(
        ring, now_epoch_ms=1_000_000_000, check_id=_TEST_CHECK_ID
    )
    parts = header.split(";")
    assert len(parts) == 5
    assert parts[0] == "v1"
    assert parts[1] == _TEST_KEY_ID
    assert parts[2] == _TEST_CHECK_ID
    assert parts[3] == str(1_000_000_000 + PROXY_HARD_TIMEOUT_MS)
    assert re.fullmatch(r"[0-9a-f]{64}", parts[4]) is not None


def test_header_defaults_check_id_and_current_clock(tmp_path) -> None:
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    before = int(time.time() * 1000) + PROXY_HARD_TIMEOUT_MS
    first = build_proxy_deadline_header(ring)
    second = build_proxy_deadline_header(ring)
    after = int(time.time() * 1000) + PROXY_HARD_TIMEOUT_MS

    first_parts = first.split(";")
    assert re.fullmatch(r"[0-9a-f]{32}", first_parts[2]) is not None
    # 每次验活生成新的 check_id，不跨调用复用
    assert second.split(";")[2] != first_parts[2]
    deadline = int(first_parts[3])
    assert before <= deadline <= after


def test_load_accepts_single_and_two_keys(tmp_path) -> None:
    single = load_deadline_key_ring(write_test_key_file(tmp_path))
    assert single.active_key_id == _TEST_KEY_ID
    assert set(single.keys) == {_TEST_KEY_ID}
    assert len(single.keys[_TEST_KEY_ID]) == 32

    path = _write_obj(
        tmp_path,
        {
            "active_key_id": _TEST_KEY_ID,
            "keys": {
                _TEST_KEY_ID: _TEST_SECRET_BASE64URL,
                "prev-key": _PREV_SECRET_BASE64URL,
            },
        },
    )
    two = load_deadline_key_ring(path)
    assert two.active_key_id == _TEST_KEY_ID
    assert set(two.keys) == {_TEST_KEY_ID, "prev-key"}
    assert len(two.keys["prev-key"]) == 32


def test_header_signs_with_active_key_from_two_key_ring(tmp_path) -> None:
    path = _write_obj(
        tmp_path,
        {
            "active_key_id": _TEST_KEY_ID,
            "keys": {
                _TEST_KEY_ID: _TEST_SECRET_BASE64URL,
                "prev-key": _PREV_SECRET_BASE64URL,
            },
        },
    )
    ring = load_deadline_key_ring(path)
    header = build_proxy_deadline_header(
        ring, now_epoch_ms=1_000_000_000, check_id=_TEST_CHECK_ID
    )
    parts = header.split(";")
    assert parts[1] == _TEST_KEY_ID
    payload = (
        f"v1\n{_TEST_KEY_ID}\n{_TEST_CHECK_ID}\n{1_000_000_000 + PROXY_HARD_TIMEOUT_MS}"
    )
    expected = hmac.new(
        ring.keys[_TEST_KEY_ID], payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    assert parts[4] == expected
    # 旧密钥不能产生相同签名
    stale = hmac.new(
        ring.keys["prev-key"], payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    assert stale != expected


def test_active_key_id_is_required_and_must_exist_in_keys(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError, match="active_key_id"):
        load_deadline_key_ring(
            _write_obj(tmp_path, {"keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL}})
        )
    with pytest.raises(DeadlineKeyRingError, match="active_key_id"):
        load_deadline_key_ring(
            _write_obj(
                tmp_path,
                {
                    "active_key_id": "missing-id",
                    "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL},
                },
            )
        )


def test_keys_field_required_non_null_non_empty_object(tmp_path) -> None:
    cases = [
        {"active_key_id": _TEST_KEY_ID},
        {"active_key_id": _TEST_KEY_ID, "keys": None},
        {"active_key_id": _TEST_KEY_ID, "keys": {}},
        {"active_key_id": _TEST_KEY_ID, "keys": "not-an-object"},
    ]
    for case in cases:
        with pytest.raises(DeadlineKeyRingError):
            load_deadline_key_ring(_write_obj(tmp_path, case))


def test_more_than_two_keys_rejected(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError, match="at most 2"):
        load_deadline_key_ring(
            _write_obj(
                tmp_path,
                {
                    "active_key_id": _TEST_KEY_ID,
                    "keys": {
                        _TEST_KEY_ID: _TEST_SECRET_BASE64URL,
                        "prev-1": _PREV_SECRET_BASE64URL,
                        "prev-2": _PREV_SECRET_BASE64URL,
                    },
                },
            )
        )


def test_unknown_top_level_field_rejected(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError, match="unknown top-level"):
        load_deadline_key_ring(
            _write_obj(
                tmp_path,
                {
                    "active_key_id": _TEST_KEY_ID,
                    "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL},
                    "extra": 1,
                },
            )
        )


def test_duplicate_top_level_json_key_rejected(tmp_path) -> None:
    raw = (
        '{"active_key_id": "test-key-1", '
        '"active_key_id": "test-key-1", '
        '"keys": {"test-key-1": "' + _TEST_SECRET_BASE64URL + '"}}'
    )
    with pytest.raises(DeadlineKeyRingError, match="duplicate"):
        load_deadline_key_ring(_write_raw(tmp_path, raw))


def test_duplicate_key_id_inside_keys_rejected(tmp_path) -> None:
    raw = (
        '{"active_key_id": "test-key-1", '
        '"keys": {"test-key-1": "' + _TEST_SECRET_BASE64URL + '", '
        '"test-key-1": "' + _TEST_SECRET_BASE64URL + '"}}'
    )
    with pytest.raises(DeadlineKeyRingError, match="duplicate"):
        load_deadline_key_ring(_write_raw(tmp_path, raw))


@pytest.mark.parametrize(
    "bad_key_id",
    ["bad key!", "中文key", "a/b", "", "a" * 33],
)
def test_invalid_key_id_rejected(tmp_path, bad_key_id: str) -> None:
    path = _write_obj(
        tmp_path,
        {"active_key_id": bad_key_id, "keys": {bad_key_id: _TEST_SECRET_BASE64URL}},
    )
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(path)
    assert "[A-Za-z0-9._-]{1,32}" in str(exc.value)
    # 空串对所有消息恒为真，仅对非空值断言不回显
    if bad_key_id:
        assert bad_key_id not in str(exc.value)


@pytest.mark.parametrize(
    "bad_secret",
    [_TEST_SECRET_BASE64URL + "=", "!!not-base64!!", "A" * 45],
)
def test_secret_must_be_unpadded_base64url(tmp_path, bad_secret: str) -> None:
    path = _write_obj(
        tmp_path,
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: bad_secret}},
    )
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(path)
    assert "unpadded Base64URL" in str(exc.value)
    assert bad_secret not in str(exc.value)


@pytest.mark.parametrize(
    "short_secret",
    ["AAECAwQFBgcICQoLDA0ODw", "AAEC"],
)
def test_secret_wrong_decoded_length_rejected(tmp_path, short_secret: str) -> None:
    path = _write_obj(
        tmp_path,
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: short_secret}},
    )
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(path)
    assert "exactly 32 bytes" in str(exc.value)
    assert short_secret not in str(exc.value)


@pytest.mark.parametrize("bad_value", [None, 123, True, ["AAEC"]])
def test_secret_must_be_string(tmp_path, bad_value: object) -> None:
    path = _write_obj(
        tmp_path,
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: bad_value}},
    )
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(path)
    assert "string" in str(exc.value)
    assert str(bad_value) not in str(exc.value)


@pytest.mark.parametrize(
    "case",
    [
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL + "="}},
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: "AAECAwQFBgcICQoLDA0ODw"}},
        {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: None}},
        {
            "active_key_id": _TEST_KEY_ID,
            "unknown": 1,
            "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL},
        },
        {"active_key_id": "ghost", "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL}},
        {"active_key_id": _TEST_KEY_ID, "keys": {}},
    ],
)
def test_parse_errors_never_echo_secret(tmp_path, case: dict) -> None:
    path = _write_obj(tmp_path, case)
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(path)
    assert _TEST_SECRET_BASE64URL not in str(exc.value)


def test_malformed_json_and_duplicate_errors_never_echo_secret(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(_write_raw(tmp_path, "{" + _TEST_SECRET_BASE64URL))
    assert _TEST_SECRET_BASE64URL not in str(exc.value)

    raw = (
        '{"active_key_id": "test-key-1", "active_key_id": "test-key-1", '
        '"keys": {"test-key-1": "' + _TEST_SECRET_BASE64URL + '"}}'
    )
    with pytest.raises(DeadlineKeyRingError) as exc:
        load_deadline_key_ring(_write_raw(tmp_path, raw))
    assert _TEST_SECRET_BASE64URL not in str(exc.value)


def test_missing_key_file_rejected(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError, match="not readable"):
        load_deadline_key_ring(tmp_path / "no-such-file.json")


def test_malformed_json_rejected(tmp_path) -> None:
    with pytest.raises(DeadlineKeyRingError, match="not valid JSON"):
        load_deadline_key_ring(_write_raw(tmp_path, "{not-json"))


@pytest.mark.parametrize("raw_top", ['"just-a-string"', "[1, 2]", "null"])
def test_non_object_top_level_rejected(tmp_path, raw_top: str) -> None:
    with pytest.raises(DeadlineKeyRingError, match="JSON object"):
        load_deadline_key_ring(_write_raw(tmp_path, raw_top))


def test_build_rejects_bad_check_id_without_echoing_it(tmp_path) -> None:
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    bad = "NOT-32-HEX-CHARS"
    with pytest.raises(ValueError) as exc:
        build_proxy_deadline_header(ring, now_epoch_ms=1_000_000_000, check_id=bad)
    assert "32 lowercase hex" in str(exc.value)
    assert bad not in str(exc.value)


def test_build_rejects_bad_now_epoch_ms(tmp_path) -> None:
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    with pytest.raises(ValueError, match="non-negative integer"):
        build_proxy_deadline_header(ring, now_epoch_ms=-1)
    with pytest.raises(ValueError, match="non-negative integer"):
        build_proxy_deadline_header(ring, now_epoch_ms="1000")


def test_build_fails_closed_when_active_key_missing_from_ring(tmp_path) -> None:
    ring = DeadlineKeyRing(active_key_id="ghost", keys={_TEST_KEY_ID: b"\x00" * 32})
    with pytest.raises(ValueError, match="active key"):
        build_proxy_deadline_header(ring, now_epoch_ms=1_000_000_000)
