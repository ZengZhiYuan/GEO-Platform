"""链接检查 Worker 专用 preflight 测试。

覆盖（Task 2）：链接检查关闭时不读取密钥文件；开启时路径缺失、文件缺失、
目标不可读、JSON 非法与 secret 长度非法均失败；合法测试 secret 成功；
``main()`` 对已知配置错误返回退出码 2 且输出不含密钥内容。测试 secret 只
使用公开确定性向量（``test-key-1`` / 32 字节 Base64URL），不使用真实密钥。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import Settings
from app.geo_monitoring.services.work_link_proxy_deadline import DeadlineKeyRing
from app.worker.preflight.work_link_check import (
    main,
    validate_work_link_check_worker_runtime,
)

_TEST_KEY_ID = "test-key-1"
_TEST_SECRET_BASE64URL = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


def _make_settings(
    tmp_path: Path,
    *,
    link_check_enabled: bool,
    keys_file: str | None,
) -> Settings:
    return Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        ID_SEGMENT_NAMESPACE=12,
        REPORT_STORAGE_DIR=str(tmp_path / "reports"),
        WORK_TRACKING_LINK_CHECK_ENABLED=link_check_enabled,
        WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE=keys_file,
    )


def _write_key_file(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _valid_key_file_content() -> str:
    return json.dumps(
        {
            "active_key_id": _TEST_KEY_ID,
            "keys": {_TEST_KEY_ID: _TEST_SECRET_BASE64URL},
        }
    )


def test_validate_disabled_link_check_does_not_read_any_file(tmp_path):
    """链接检查关闭时返回 None，即使密钥文件路径指向不存在的目标。"""
    settings = _make_settings(
        tmp_path,
        link_check_enabled=False,
        keys_file=str(tmp_path / "not-a-real-key-file.json"),
    )

    assert validate_work_link_check_worker_runtime(settings) is None


def test_validate_enabled_requires_keys_file_path(tmp_path):
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=None)

    with pytest.raises(
        ValueError, match="WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE"
    ):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_missing_file_fails(tmp_path):
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(tmp_path / "missing-key-file.json"),
    )

    with pytest.raises(ValueError, match="not readable"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_unreadable_target_fails(tmp_path):
    """路径指向目录（无法作为文件读取）时失败。"""
    target = tmp_path / "key-dir"
    target.mkdir()
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(target))

    with pytest.raises(ValueError, match="not readable"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_malformed_json_fails(tmp_path):
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, "this is not json")
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    with pytest.raises(ValueError, match="not valid JSON"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_invalid_secret_length_fails(tmp_path):
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(
        key_file,
        json.dumps({"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: "AQID"}}),
    )
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    with pytest.raises(ValueError, match="exactly 32 bytes"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_accepts_valid_key_file(tmp_path):
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, _valid_key_file_content())
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    ring = validate_work_link_check_worker_runtime(settings)

    assert isinstance(ring, DeadlineKeyRing)
    assert ring.active_key_id == _TEST_KEY_ID


def test_main_returns_zero_when_link_check_disabled(tmp_path):
    settings = _make_settings(tmp_path, link_check_enabled=False, keys_file=None)

    assert main(settings=settings) == 0


def test_main_returns_zero_on_valid_key_file(tmp_path):
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, _valid_key_file_content())
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    assert main(settings=settings) == 0


@pytest.mark.parametrize(
    "write_key_file",
    [
        lambda path: None,  # 文件缺失
        lambda path: _write_key_file(path, "this is not json"),
        lambda path: _write_key_file(
            path,
            json.dumps(
                {"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: "AQID"}}
            ),
        ),
    ],
)
def test_main_returns_two_on_known_config_errors(tmp_path, write_key_file):
    key_file = tmp_path / "deadline_keys.json"
    write_key_file(key_file)
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    assert main(settings=settings) == 2


def test_main_error_output_contains_no_secret_material(tmp_path, capsys):
    short_secret = "AQID"
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(
        key_file,
        json.dumps({"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: short_secret}}),
    )
    settings = _make_settings(tmp_path, link_check_enabled=True, keys_file=str(key_file))

    assert main(settings=settings) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "preflight failed" in captured.err
    assert short_secret not in captured.err


def test_module_entrypoint_returns_two_on_invalid_global_config(tmp_path):
    """容器入口对已知全局配置错误返回退出码 2，而非 import 阶段裸 traceback。

    ``app.core.config`` import 时会立即构造全局 Settings；preflight 在 main
    内延迟导入 config，使非法配置统一走退出码 2 的干净失败路径。
    """
    env = os.environ.copy()
    env.update(
        {
            "APP_TIMEZONE": "Asia/Shanghai",  # 违反 APP_TIMEZONE must be 'UTC'
            "NACOS_ENABLED": "false",
            "AGENT_LLM_API_KEY": "sk-preflight-test-secret",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "app.worker.preflight.work_link_check"],
        cwd=Path(__file__).parents[3],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Traceback" not in result.stderr
    assert "preflight failed" in result.stderr
    assert "sk-preflight-test-secret" not in result.stderr
