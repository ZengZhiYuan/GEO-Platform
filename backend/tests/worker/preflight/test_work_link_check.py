"""链接检查 Worker 专用 preflight 测试。

覆盖（Task 2 + Task 4）：无论业务开关是否关闭，宿主机防火墙就绪契约缺失或
非法都 fail-closed（``firewall ready`` 校验先于业务开关与密钥读取）；开关关闭
且契约有效时不读取密钥文件；开启时路径缺失、文件缺失、目标不可读、JSON 非法
与 secret 长度非法均失败；合法测试 secret 成功；``main()`` 对已知配置错误
返回退出码 2 且输出不含密钥内容。测试 secret 与就绪契约只使用公开确定性
向量（``test-key-1`` / 32 字节 Base64URL / 固定 /29 拓扑），不使用真实密钥。
"""

from __future__ import annotations

import json
import os
import stat as stat_module
import subprocess
import sys
import types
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

_READY_LINES = [
    "contract_version=1",
    "boot_id=boot-a",
    "backend=iptables",
    "control_subnet=172.30.249.0/29",
    "control_worker_ip=172.30.249.2",
    "client_subnet=172.30.250.0/29",
    "client_worker_ip=172.30.250.2",
    "client_proxy_ip=172.30.250.3",
    "egress_subnet=172.30.251.0/29",
    "egress_proxy_ip=172.30.251.3",
    "proxy_port=4750",
]


@pytest.fixture
def fixed_contract_env(monkeypatch):
    """固定解析器的 POSIX 契约环境（Windows 开发机适配）。

    - ``_current_boot_id``：固定为 boot-a（Windows 没有
      /proc/sys/kernel/random/boot_id，测试用 tmp boot 文件也不覆盖所有用例）；
    - ``Path.stat``：返回受控 st_uid=0 与 st_mode=0644——Windows 的
      os.chmod 只支持只读位，真实文件 stat 的组/其他写位与 POSIX 不同
      （0644 会被报成 0666 一类），真实权限语义由 firewall.bats
      （check-ready 拒绝错误权限/非 root owner）与 Linux 主机验收覆盖。
    """
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_link_firewall_ready._current_boot_id",
        lambda boot_id_path: "boot-a",
    )

    def fake_stat(self, **kwargs):
        return types.SimpleNamespace(
            st_uid=0, st_mode=stat_module.S_IFREG | 0o644
        )

    monkeypatch.setattr(Path, "stat", fake_stat)


def _write_valid_ready(tmp_path: Path) -> Path:
    """写入 0644 的合法防火墙就绪契约（固定 boot-a，与 fixed_contract_env 一致）。"""
    marker = tmp_path / "firewall.ready"
    marker.write_text("\n".join(_READY_LINES) + "\n", encoding="utf-8")
    marker.chmod(0o644)
    return marker


def _make_settings(
    tmp_path: Path,
    *,
    link_check_enabled: bool,
    keys_file: str | None,
    ready_file: str | None = None,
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
        WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE=(
            ready_file or "/run/link-check-firewall/firewall.ready"
        ),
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


def test_validate_disabled_link_check_still_requires_firewall_ready(
    tmp_path, fixed_contract_env
):
    """业务开关关闭也必须满足防火墙就绪契约（设计 §6 / 安全不变量 1）。"""
    settings = _make_settings(
        tmp_path,
        link_check_enabled=False,
        keys_file=None,
        ready_file=str(tmp_path / "missing.ready"),
    )

    with pytest.raises(ValueError, match="firewall ready"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_disabled_with_ready_contract_does_not_read_key(
    tmp_path, fixed_contract_env
):
    """开关关闭且契约有效：不读取密钥文件，直接返回 None。"""
    ready = _write_valid_ready(tmp_path)
    settings = _make_settings(
        tmp_path,
        link_check_enabled=False,
        keys_file=str(tmp_path / "missing-key.json"),
        ready_file=str(ready),
    )

    assert validate_work_link_check_worker_runtime(settings) is None


def test_validate_enabled_requires_firewall_ready_before_keys(
    tmp_path, fixed_contract_env
):
    """开关开启时即使密钥文件合法，就绪契约缺失同样 fail-closed。"""
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=None,
        ready_file=str(tmp_path / "missing.ready"),
    )

    with pytest.raises(ValueError, match="firewall ready"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_requires_keys_file_path(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=None,
        ready_file=str(ready),
    )

    with pytest.raises(
        ValueError, match="WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE"
    ):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_missing_file_fails(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(tmp_path / "missing-key-file.json"),
        ready_file=str(ready),
    )

    with pytest.raises(ValueError, match="not readable"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_unreadable_target_fails(tmp_path, fixed_contract_env):
    """路径指向目录（无法作为文件读取）时失败。"""
    ready = _write_valid_ready(tmp_path)
    target = tmp_path / "key-dir"
    target.mkdir()
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(target),
        ready_file=str(ready),
    )

    with pytest.raises(ValueError, match="not readable"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_malformed_json_fails(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, "this is not json")
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

    with pytest.raises(ValueError, match="not valid JSON"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_invalid_secret_length_fails(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(
        key_file,
        json.dumps({"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: "AQID"}}),
    )
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

    with pytest.raises(ValueError, match="exactly 32 bytes"):
        validate_work_link_check_worker_runtime(settings)


def test_validate_enabled_accepts_valid_key_file(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, _valid_key_file_content())
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

    ring = validate_work_link_check_worker_runtime(settings)

    assert isinstance(ring, DeadlineKeyRing)
    assert ring.active_key_id == _TEST_KEY_ID


def test_main_returns_zero_when_link_check_disabled(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    settings = _make_settings(
        tmp_path,
        link_check_enabled=False,
        keys_file=None,
        ready_file=str(ready),
    )

    assert main(settings=settings) == 0


def test_main_returns_zero_on_valid_key_file(tmp_path, fixed_contract_env):
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(key_file, _valid_key_file_content())
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

    assert main(settings=settings) == 0


def test_main_returns_two_when_firewall_not_ready(tmp_path, fixed_contract_env):
    settings = _make_settings(
        tmp_path,
        link_check_enabled=False,
        keys_file=None,
        ready_file=str(tmp_path / "missing.ready"),
    )

    assert main(settings=settings) == 2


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
def test_main_returns_two_on_known_config_errors(
    tmp_path, write_key_file, fixed_contract_env
):
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    write_key_file(key_file)
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

    assert main(settings=settings) == 2


def test_main_error_output_contains_no_secret_material(tmp_path, fixed_contract_env, capsys):
    short_secret = "AQID"
    ready = _write_valid_ready(tmp_path)
    key_file = tmp_path / "deadline_keys.json"
    _write_key_file(
        key_file,
        json.dumps({"active_key_id": _TEST_KEY_ID, "keys": {_TEST_KEY_ID: short_secret}}),
    )
    settings = _make_settings(
        tmp_path,
        link_check_enabled=True,
        keys_file=str(key_file),
        ready_file=str(ready),
    )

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
