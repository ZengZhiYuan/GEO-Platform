"""docker-compose.yml 链接验活受控代理部署契约测试。

2026-09-01 起原 docker-compose.link-check-proxy.yml 覆盖文件已并入
docker-compose.yml 并删除（代理、三张 /29 网络、deadline secret 与专用
Worker 全部内置，${LINK_CHECK_PROXY_IMAGE:?...} / ${LINK_CHECK_DEADLINE_KEYS_FILE:?...}
缺失即 compose 解析 fail-fast）。

覆盖（Task 10）：代理无 ports、非 root / read-only / 全能力 drop /
no-new-privileges、secret 只挂载代理与 link-check Worker、healthcheck 使用
geo-smokescreen 二进制、Worker 等待 service_healthy、三个 /29 网段与固定 IP、
IPv6 关闭、client 网络 internal、Worker/代理 gw_priority、Worker 不加入
default、Worker drop NET_RAW；专用 Worker 启动链先执行独立 preflight，成功
后才 exec dramatiq（API/scheduler/其他 Worker 不挂载 secret、不运行 preflight）。
"""

import re
from pathlib import Path


ROOT = Path(__file__).parents[2]


def read_root_file(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def compose_and_blocks() -> tuple[str, str, str]:
    """返回 docker-compose.yml 全文、代理服务块（含其 networks 小节）与
    Worker 服务块。

    服务定义缩进 2 空格、服务内小节缩进 4 空格，顶层键（networks: /
    secrets: / volumes:）顶格书写；因此用下一服务名或顶层键截断，避免
    与服务内小节误切。
    """
    compose = read_root_file("docker-compose.yml")
    proxy_block = compose.split("  link-check-proxy:", 1)[1].split(
        "  worker-work-link-check:", 1
    )[0]
    worker_block = compose.split("  worker-work-link-check:", 1)[1].split(
        "\n  worker-analysis:", 1
    )[0]
    return compose, proxy_block, worker_block


def other_service_blocks(compose: str) -> list[tuple[str, str]]:
    """返回除 link-check-proxy / worker-work-link-check 外所有服务的
    (服务名, 服务块) 列表（api/scheduler/其他 Worker 契约检查用）。"""
    # 只在 services 段内匹配，避免顶层 networks/secrets 的 2 空格子键误入
    services_section = compose.split("\nservices:", 1)[1].split("\nnetworks:", 1)[0]
    parts = re.split(r"\n  ([a-z][a-z0-9-]*):\n", services_section)
    blocks: list[tuple[str, str]] = []
    for i in range(1, len(parts), 2):
        name = parts[i]
        if name not in ("link-check-proxy", "worker-work-link-check"):
            blocks.append((name, parts[i + 1]))
    return blocks


def test_proxy_and_link_check_worker_services_embedded_in_base_compose():
    compose, _, _ = compose_and_blocks()
    services_block = compose.split("\nservices:", 1)[1].split("\nnetworks:", 1)[0]
    service_names = re.findall(r"(?m)^  ([a-zA-Z0-9_-]+):$", services_block)
    assert "link-check-proxy" in service_names
    assert "worker-work-link-check" in service_names
    # 原覆盖文件已删除，单一事实来源
    assert not (ROOT / "docker-compose.link-check-proxy.yml").exists()


def test_proxy_exposes_no_host_ports():
    _, proxy_block, _ = compose_and_blocks()
    assert "ports:" not in proxy_block


def test_link_check_proxy_is_hardened_non_root_container():
    _, proxy_block, _ = compose_and_blocks()
    assert 'user: "65532:65532"' in proxy_block
    assert "read_only: true" in proxy_block
    assert 'cap_drop: ["ALL"]' in proxy_block
    assert "no-new-privileges:true" in proxy_block
    assert "tmpfs:" in proxy_block
    assert "- /tmp:rw,noexec,nosuid,size=16m" in proxy_block
    assert "pids_limit: 64" in proxy_block
    assert "mem_limit: 128m" in proxy_block
    assert 'cpus: "0.50"' in proxy_block
    assert "stop_grace_period: 15s" in proxy_block


def test_link_check_proxy_healthcheck_uses_geo_smokescreen_binary():
    _, proxy_block, _ = compose_and_blocks()
    assert (
        'test: ["CMD", "/usr/local/bin/geo-smokescreen", "healthcheck", '
        '"--url", "http://127.0.0.1:4751/healthz"]' in proxy_block
    )
    assert "interval: 15s" in proxy_block
    assert "start_period: 5s" in proxy_block


def test_deadline_secret_mounts_only_on_proxy_and_link_check_worker():
    compose, proxy_block, worker_block = compose_and_blocks()

    assert "secrets:" in proxy_block
    assert "- link_check_deadline_keys" in proxy_block
    assert "secrets:" in worker_block
    assert "- link_check_deadline_keys" in worker_block

    secrets_section = compose.rsplit("secrets:", 1)[1]
    assert "link_check_deadline_keys:" in secrets_section
    assert "${LINK_CHECK_DEADLINE_KEYS_FILE:?deadline key file is required}" in secrets_section

    # API / scheduler / 其他 Worker 不挂载任何 secret
    for name, block in other_service_blocks(compose):
        assert "secrets:" not in block, name


def test_link_check_worker_waits_for_proxy_service_healthy():
    _, _, worker_block = compose_and_blocks()
    assert "depends_on:" in worker_block
    assert "link-check-proxy:" in worker_block
    assert "condition: service_healthy" in worker_block


def test_three_29_subnets_with_fixed_ips():
    compose, proxy_block, worker_block = compose_and_blocks()

    for subnet in ("172.30.249.0/29", "172.30.250.0/29", "172.30.251.0/29"):
        assert subnet in compose

    assert "ipv4_address: 172.30.249.2" in worker_block
    assert "ipv4_address: 172.30.250.2" in worker_block
    assert "ipv4_address: 172.30.250.3" in proxy_block
    assert "ipv4_address: 172.30.251.3" in proxy_block


def test_networks_disable_ipv6():
    compose, _, _ = compose_and_blocks()
    assert compose.count("enable_ipv6: false") == 3


def test_link_check_client_network_is_internal():
    compose, _, _ = compose_and_blocks()
    networks_section = compose.split("\nnetworks:", 1)[1].split("\nsecrets:", 1)[0]
    client_network = networks_section.split("\n  link-check-client:", 1)[1].split(
        "\n  link-check-egress:", 1
    )[0]
    assert "internal: true" in client_network


def test_worker_and_proxy_set_gw_priority_on_egress_gateway_networks():
    _, proxy_block, worker_block = compose_and_blocks()
    assert worker_block.count("gw_priority: 1") == 1
    assert proxy_block.count("gw_priority: 1") == 1
    # Worker 的默认网关走 control 网，代理的默认网关走 egress 网
    assert re.search(
        r"ipv4_address: 172\.30\.249\.2\n\s+gw_priority: 1", worker_block
    )
    assert re.search(
        r"ipv4_address: 172\.30\.251\.3\n\s+gw_priority: 1", proxy_block
    )


def test_link_check_worker_joins_only_control_and_client_networks():
    _, _, worker_block = compose_and_blocks()
    worker_networks = worker_block.split("networks:", 1)[1]
    assert "link-check-control:" in worker_networks
    assert "link-check-client:" in worker_networks
    assert "link-check-egress:" not in worker_networks
    assert "default" not in worker_networks
    assert worker_networks.count("ipv4_address:") == 2


def test_link_check_proxy_joins_only_client_and_egress_networks():
    _, proxy_block, _ = compose_and_blocks()
    proxy_networks = proxy_block.split("networks:", 1)[1]
    assert "link-check-client:" in proxy_networks
    assert "link-check-egress:" in proxy_networks
    assert "link-check-control:" not in proxy_networks
    assert "default" not in proxy_networks


def test_link_check_worker_drops_net_raw_only():
    _, _, worker_block = compose_and_blocks()
    cap_drop_block = worker_block.split("cap_drop:", 1)[1]
    assert "NET_RAW" in cap_drop_block
    assert "ALL" not in cap_drop_block


def test_link_check_worker_runs_with_proxy_gid_to_read_deadline_keys():
    """专用 Worker 应用进程必须以 gid 65532 运行。

    入口脚本将应用命令降权到镜像 appuser（非 root）；宿主 deadline 密钥文件
    契约权限为 640 root:65532（与代理容器 65532:65532 同一 gid 契约）。
    WORK_TRACKING_LINK_CHECK_ENABLED=true 时，启动 preflight 与运行期签名都
    以 appuser 读取该文件——缺少 gid 65532 会因 EACCES 报
    「deadline key file is not readable」并进入重启循环（实测 2026-09-07
    生产首次启用时暴露）。
    """
    _, _, worker_block = compose_and_blocks()
    assert 'user: "appuser:65532"' in worker_block


def test_link_check_worker_startup_runs_preflight_before_dramatiq():
    _, _, worker_block = compose_and_blocks()

    assert '- "sh"' in worker_block
    assert '- "-c"' in worker_block
    preflight = "python -m app.worker.preflight.work_link_check"
    assert preflight in worker_block
    assert "exec dramatiq app.worker.actors.work_link_check -Q work_link_check" in worker_block
    assert worker_block.index(preflight) < worker_block.index("exec dramatiq")
    assert "--processes ${WORK_LINK_CHECK_WORKER_PROCESSES:-1}" in worker_block
    assert "--threads ${WORK_LINK_CHECK_WORKER_THREADS:-4}" in worker_block


def test_only_link_check_worker_runs_preflight_and_reads_deadline_keys():
    compose, proxy_block, worker_block = compose_and_blocks()

    assert "app.worker.preflight" in worker_block
    assert "app.worker.preflight" not in proxy_block
    assert "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE" in worker_block
    assert "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE" not in proxy_block
    for name, block in other_service_blocks(compose):
        assert "app.worker.preflight" not in block, name
        assert "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE" not in block, name


def test_only_link_check_worker_mounts_firewall_ready_contract():
    """防火墙就绪契约只读 bind 只属于 worker-work-link-check（设计 §6 / Task 4）。

    - Worker 显式设置容器内路径 /run/link-check-firewall/firewall.ready；
    - 长语法 bind：宿主 /etc/link-check-proxy/firewall.ready → 容器内固定路径，
      read_only，且 create_host_path: false（源文件缺失时禁止 Compose 自建目录）；
    - 不得挂载给 Proxy、API、scheduler 或其他 Worker。
    """
    compose, proxy_block, worker_block = compose_and_blocks()

    assert (
        "WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE=/run/link-check-firewall/firewall.ready"
        in worker_block
    )
    assert "source: /etc/link-check-proxy/firewall.ready" in worker_block
    assert "target: /run/link-check-firewall/firewall.ready" in worker_block
    assert "read_only: true" in worker_block
    assert "create_host_path: false" in worker_block
    assert "firewall.ready" not in proxy_block
    for name, block in other_service_blocks(compose):
        assert "firewall.ready" not in block, name
