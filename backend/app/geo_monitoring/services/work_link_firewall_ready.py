"""宿主机防火墙就绪契约（firewall.ready）严格解析（设计 §4.2）。

就绪契约由宿主机 root 在规则安装与 ``check`` 均成功后原子写入
``/etc/link-check-proxy/firewall.ready``（root:root 0644），内容为逐行
``key=value``，只包含低敏感度部署契约（版本、boot ID、backend、固定拓扑），
不含密钥、URL 或内网依赖地址。Worker preflight 与 Jenkins 只读门禁都通过本
模块校验契约。

严格性（安全不变量 2 / 计划 Task 3）：
- 只接受且必须包含设计 §4.2 的全部 11 个字段；拒绝未知字段、重复字段、
  缺失字段、空值与非法行；
- 必须是普通文件（拒绝目录与符号链接）、root owner、组/其他不可写；
- boot ID 必须与当前内核 ``/proc/sys/kernel/random/boot_id`` 精确一致，
  主机重启后旧契约自动失效；
- backend 只允许 ``iptables`` 或 ``nftables``（宿主机与契约的一致性由
  ``iptables.sh check-ready`` 按 .env 的 ``LINK_CHECK_FIREWALL_BACKEND``
  精确校验，本模块负责合法值域校验）。

所有失败包装为 :class:`FirewallReadyError`（``ValueError`` 子类，preflight
统一映射为退出码 2），异常文本只指出字段/规则名称，不回显 marker 全文。
"""

from __future__ import annotations

import stat as stat_module
from dataclasses import dataclass
from pathlib import Path

BOOT_ID_FILE_DEFAULT = "/proc/sys/kernel/random/boot_id"


class FirewallReadyError(ValueError):
    """就绪契约缺失、非法或与当前内核/拓扑不匹配。"""


@dataclass(frozen=True, slots=True)
class FirewallReadyContract:
    contract_version: str
    boot_id: str
    backend: str
    control_subnet: str
    control_worker_ip: str
    client_subnet: str
    client_worker_ip: str
    client_proxy_ip: str
    egress_subnet: str
    egress_proxy_ip: str
    proxy_port: str


# 设计 §4.2：版本与固定拓扑（与 iptables.sh / docker-compose.yml 严格一致；
# 任一变化必须同步 Compose、防火墙脚本与契约测试并递增 contract_version）
EXPECTED_FIXED_FIELDS: dict[str, str] = {
    "contract_version": "1",
    "control_subnet": "172.30.249.0/29",
    "control_worker_ip": "172.30.249.2",
    "client_subnet": "172.30.250.0/29",
    "client_worker_ip": "172.30.250.2",
    "client_proxy_ip": "172.30.250.3",
    "egress_subnet": "172.30.251.0/29",
    "egress_proxy_ip": "172.30.251.3",
    "proxy_port": "4750",
}
ALLOWED_BACKENDS = frozenset({"iptables", "nftables"})
_ALL_FIELDS = frozenset(EXPECTED_FIXED_FIELDS) | frozenset({"boot_id", "backend"})


def _current_boot_id(boot_id_path: str) -> str:
    """读取当前内核 boot ID；不可读或为空时拒绝（旧契约无法判定即 fail-closed）。"""
    try:
        raw = Path(boot_id_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise FirewallReadyError(
            f"boot ID file is not readable: {boot_id_path}"
        ) from None
    boot_id = raw.strip()
    if not boot_id:
        raise FirewallReadyError("boot ID file is empty")
    return boot_id


def load_firewall_ready_contract(
    path: str,
    *,
    boot_id_path: str = BOOT_ID_FILE_DEFAULT,
) -> FirewallReadyContract:
    """严格解析并校验防火墙就绪契约（设计 §4.2）。

    ``boot_id_path`` 仅供可测试地替换 boot ID 来源，默认读取当前内核 boot ID。
    任一校验失败抛 :class:`FirewallReadyError`，消息只含字段/规则名称。
    """
    marker = Path(path)
    try:
        st = marker.stat()
        is_link = stat_module.S_ISLNK(marker.lstat().st_mode)
    except FileNotFoundError:
        raise FirewallReadyError(f"firewall ready file is missing: {path}") from None
    except OSError:
        # 审核 P2：stat/lstat 的 I/O 或权限错误（如 EACCES，Path.exists() 不
        # 吞这类错误）必须受控失败（preflight 统一走 ValueError → 退出码 2），
        # 不能作为裸 OSError 逃逸成 traceback。
        raise FirewallReadyError("firewall ready is not readable") from None
    if is_link or not stat_module.S_ISREG(st.st_mode):
        raise FirewallReadyError("firewall ready must be a regular file")

    if st.st_uid != 0:
        raise FirewallReadyError("firewall ready must be owned by root")
    if stat_module.S_IMODE(st.st_mode) & 0o022:
        raise FirewallReadyError(
            "firewall ready must not be writable by group or others"
        )

    try:
        text = marker.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise FirewallReadyError("firewall ready is not readable") from None

    values: dict[str, str] = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        if "=" not in line:
            raise FirewallReadyError(
                "firewall ready contains an invalid line "
                f"(key=value expected) at line {lineno}"
            )
        key, value = line.split("=", 1)
        if key not in _ALL_FIELDS:
            raise FirewallReadyError(f"firewall ready contains unknown field: {key}")
        if key in values:
            raise FirewallReadyError(f"firewall ready contains duplicate field: {key}")
        if not value:
            raise FirewallReadyError(f"firewall ready field value is empty: {key}")
        values[key] = value

    missing = sorted(_ALL_FIELDS - set(values))
    if missing:
        raise FirewallReadyError(
            "firewall ready is missing field(s): " + ", ".join(missing)
        )

    if values["backend"] not in ALLOWED_BACKENDS:
        raise FirewallReadyError("firewall ready backend must be iptables or nftables")
    if values["boot_id"] != _current_boot_id(boot_id_path):
        raise FirewallReadyError(
            "firewall ready boot_id does not match the current kernel boot_id"
        )
    for key, expected in EXPECTED_FIXED_FIELDS.items():
        if values[key] != expected:
            raise FirewallReadyError(f"firewall ready field mismatch: {key}")
    return FirewallReadyContract(**values)
