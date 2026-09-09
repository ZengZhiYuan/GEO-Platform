"""防火墙就绪契约严格解析测试（设计 §4.2 / 计划 Task 3）。

就绪契约由宿主机 root 在规则安装与 check 均成功后原子写入
``/etc/link-check-proxy/firewall.ready``（root:root 0644），Worker preflight
与 Jenkins 只读门禁据此判定防火墙是否就绪。本测试覆盖：合法契约接受、
缺文件、目录、未知字段、重复字段、缺字段、错误 version/backend/拓扑、
旧 boot ID、组/其他可写、非 root owner。

测试 helper 只使用公开、非敏感拓扑值（固定 /29 网段与 172.30.x.x 地址），
不包含任何密钥或真实配置；错误断言只匹配规则/字段名称，不回显文件全文。
"""

from __future__ import annotations

import stat as stat_module
import types
from pathlib import Path

import pytest

from app.geo_monitoring.services.work_link_firewall_ready import (
    FirewallReadyError,
    load_firewall_ready_contract,
)

_BOOT_ID = "boot-a"

VALID_LINES = [
    "contract_version=1",
    f"boot_id={_BOOT_ID}",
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


def valid_marker(path: Path, boot_id: str = _BOOT_ID) -> Path:
    """写入 0644 的合法就绪契约（boot_id 可覆盖，用于旧 boot ID 场景）。"""
    lines = [
        f"boot_id={boot_id}" if line.startswith("boot_id=") else line
        for line in VALID_LINES
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o644)
    return path


def write_boot_id(tmp_path: Path, boot_id: str = _BOOT_ID) -> Path:
    boot = tmp_path / "boot_id"
    boot.write_text(boot_id + "\n", encoding="utf-8")
    return boot


def patch_stat(monkeypatch, *, st_uid: int = 0, st_mode: int = 0o644) -> None:
    """用受控 stat 结果替换 Path.stat。

    Windows 的 os.chmod 只支持只读位，stat() 报告的组/其他写位与 POSIX 不同
    （0644 会被报成 0666 一类），因此权限相关断言统一通过受控 st_mode/st_uid
    验证解析器逻辑；真实文件权限语义由 firewall.bats（check-ready 拒绝错误
    权限/非 root owner）与 Linux 主机验收覆盖。st_mode 需带 S_IFREG 文件类型
    位（Path.is_file() 依赖类型位判断）。
    """

    def fake_stat(self, **kwargs):
        # Path.is_file()/stat() 在部分 Python 版本会传 follow_symlinks 参数
        return types.SimpleNamespace(
            st_uid=st_uid, st_mode=stat_module.S_IFREG | st_mode
        )

    monkeypatch.setattr(Path, "stat", fake_stat)


def test_load_accepts_current_boot_and_exact_topology(tmp_path, monkeypatch):
    marker = valid_marker(tmp_path / "firewall.ready")
    boot = write_boot_id(tmp_path)
    patch_stat(monkeypatch)

    contract = load_firewall_ready_contract(str(marker), boot_id_path=str(boot))

    assert contract.contract_version == "1"
    assert contract.boot_id == _BOOT_ID
    assert contract.backend == "iptables"
    assert contract.control_subnet == "172.30.249.0/29"
    assert contract.control_worker_ip == "172.30.249.2"
    assert contract.client_subnet == "172.30.250.0/29"
    assert contract.client_worker_ip == "172.30.250.2"
    assert contract.client_proxy_ip == "172.30.250.3"
    assert contract.egress_subnet == "172.30.251.0/29"
    assert contract.egress_proxy_ip == "172.30.251.3"
    assert contract.proxy_port == "4750"


@pytest.mark.parametrize(
    ("mutate_lines", "fragment"),
    [
        # 未知字段：只匹配字段名，不回显文件全文
        (lambda lines: lines + ["unexpected_field=1"], "unexpected_field"),
        # 重复字段
        (lambda lines: lines + ["proxy_port=4750"], "duplicate"),
        (lambda lines: lines + ["proxy_port=4750"], "proxy_port"),
        # 缺失字段
        (
            lambda lines: [
                line
                for line in lines
                if not line.startswith("egress_proxy_ip=")
            ],
            "egress_proxy_ip",
        ),
        # 错误 contract version
        (
            lambda lines: [
                "contract_version=2" if line.startswith("contract_version=") else line
                for line in lines
            ],
            "contract_version",
        ),
        # 错误 backend（只允许 iptables | nftables）
        (
            lambda lines: [
                "backend=foo" if line.startswith("backend=") else line for line in lines
            ],
            "backend",
        ),
        # 错误固定拓扑（client 子网漂移）
        (
            lambda lines: [
                "client_subnet=10.0.0.0/29" if line.startswith("client_subnet=") else line
                for line in lines
            ],
            "client_subnet",
        ),
        # 旧 boot ID（与当前内核 boot_id 不匹配）
        (
            lambda lines: [
                "boot_id=boot-b" if line.startswith("boot_id=") else line for line in lines
            ],
            "boot_id",
        ),
        # 空值字段
        (
            lambda lines: [
                "proxy_port=" if line.startswith("proxy_port=") else line for line in lines
            ],
            "proxy_port",
        ),
        # 非法行（无 key=value）
        (lambda lines: lines + ["not-a-key-value-line"], "invalid line"),
    ],
)
def test_load_rejects_content_errors(tmp_path, mutate_lines, fragment, monkeypatch):
    boot = write_boot_id(tmp_path)
    marker = tmp_path / "firewall.ready"
    marker.write_text(
        "\n".join(mutate_lines(VALID_LINES)) + "\n", encoding="utf-8"
    )
    marker.chmod(0o644)
    patch_stat(monkeypatch)

    with pytest.raises(FirewallReadyError, match=fragment):
        load_firewall_ready_contract(str(marker), boot_id_path=str(boot))


def test_load_rejects_missing_file(tmp_path):
    boot = write_boot_id(tmp_path)

    with pytest.raises(FirewallReadyError, match="missing"):
        load_firewall_ready_contract(
            str(tmp_path / "firewall.ready"), boot_id_path=str(boot)
        )


def test_load_rejects_directory_target(tmp_path):
    boot = write_boot_id(tmp_path)
    marker = tmp_path / "firewall.ready"
    marker.mkdir()

    with pytest.raises(FirewallReadyError, match="regular file"):
        load_firewall_ready_contract(str(marker), boot_id_path=str(boot))


def test_load_rejects_group_or_other_writable(tmp_path, monkeypatch):
    boot = write_boot_id(tmp_path)
    marker = valid_marker(tmp_path / "firewall.ready")
    patch_stat(monkeypatch, st_mode=0o666)

    with pytest.raises(FirewallReadyError, match="writable"):
        load_firewall_ready_contract(str(marker), boot_id_path=str(boot))


def test_load_rejects_stat_os_error_as_controlled_failure(tmp_path, monkeypatch):
    """审核 P2：stat() 发生 I/O/权限错误时必须包装为 FirewallReadyError，
    不能以裸 OSError 逃逸（preflight 据此统一映射退出码 2）。"""
    boot = write_boot_id(tmp_path)
    marker = valid_marker(tmp_path / "firewall.ready")

    def boom(self, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(Path, "stat", boom)

    with pytest.raises(FirewallReadyError, match="not readable"):
        load_firewall_ready_contract(str(marker), boot_id_path=str(boot))


def test_load_rejects_non_root_owner(tmp_path, monkeypatch):
    boot = write_boot_id(tmp_path)
    marker = valid_marker(tmp_path / "firewall.ready")
    patch_stat(monkeypatch, st_uid=12345)

    with pytest.raises(FirewallReadyError, match="owned by root"):
        load_firewall_ready_contract(str(marker), boot_id_path=str(boot))
