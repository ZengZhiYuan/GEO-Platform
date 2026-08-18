#!/usr/bin/env bash
#
# GEO 作品引用链接验活受控代理 —— 宿主机 egress 防火墙安装/检查/卸载
#
# 职责（设计 §10 / 计划 Task 11）：
#   * 按固定源 IP 收紧转发：仅允许链接检查链路需要的最小流量，其余拒绝；
#   * 支持两个互斥后端：LINK_CHECK_FIREWALL_BACKEND=iptables|nftables；
#   * 只操作本功能专用对象（带 geo-link-check 注释的 DOCKER-USER 规则、
#     geo-link-check-* ipset、inet geo_link_check nft 表），不触碰共享规则；
#   * 卸载/回滚只删专用规则，不按位置盲删共享链内容。
#
# 用法：
#   LINK_CHECK_FIREWALL_BACKEND=iptables|nftables iptables.sh install|check|uninstall|show-constants
#
# 环境变量（均可覆盖）：
#   LINK_CHECK_FIREWALL_BACKEND    必填：iptables | nftables
#   LINK_CHECK_CONTROL_ALLOW_FILE  静态 allow 文件（默认 /etc/link-check-proxy/link-check-control.allow）
#   LINK_CHECK_NFT_RULESET         nftables 规则集文件（默认 /etc/link-check-proxy/nftables.nft）
#   LINK_CHECK_NFT_CONTROL_FILE    生成的 control allow 集合文件，必须与规则集内 include 路径一致
#                                 （默认 /etc/link-check-proxy/link-check-control.nft）
#   LINK_CHECK_WAIT_IP_SECONDS     等待固定容器 IP 出现的秒数（默认 90；0 = 不等待）
#
# 固定拓扑事实（Task 10 Compose 覆盖文件，变更时必须同步
# docker-compose.link-check-proxy.yml 与 nftables.nft）：
#   control 172.30.249.0/29  -> worker 172.30.249.2（仅 allow 集合 + established/related）
#   client  172.30.250.0/29  -> worker 172.30.250.2、proxy 172.30.250.3（仅 worker->proxy:4750 与 established/related）
#   egress  172.30.251.0/29  -> proxy 172.30.251.3（仅 TCP 80/443 且目的不在 reserved）
#
# 注意：真实防火墙安装/验收只能在授权 Linux 测试主机执行；本脚本在
# Windows 开发机只通过 mock 测试与 shellcheck 验证。

set -euo pipefail

# ---- 拓扑常量（必须与 docker-compose.link-check-proxy.yml 一致）----
NET_CONTROL="172.30.249.0/29"
IP_WORKER_CONTROL="172.30.249.2"
NET_CLIENT="172.30.250.0/29"
IP_WORKER_CLIENT="172.30.250.2"
IP_PROXY_CLIENT="172.30.250.3"
NET_EGRESS="172.30.251.0/29"
IP_PROXY_EGRESS="172.30.251.3"
PROXY_PORT="4750"

# 三张专用网络：预期子网 -> 必须已分配的固定容器 IP
declare -A EXPECTED_SUBNETS=(
  [link-check-control]="${NET_CONTROL}"
  [link-check-client]="${NET_CLIENT}"
  [link-check-egress]="${NET_EGRESS}"
)
declare -A FIXED_IPS=(
  [link-check-control]="${IP_WORKER_CONTROL}"
  [link-check-client]="${IP_WORKER_CLIENT} ${IP_PROXY_CLIENT}"
  [link-check-egress]="${IP_PROXY_EGRESS}"
)

# reserved 集合（egress 代理禁止访问的目的；设计 §10.1 / 计划 Task 11 Step 3）：
# loopback、RFC1918、CGNAT、link-local、TEST-NET-1/2/3、benchmark、multicast、
# future/reserved、云元数据 169.254.169.254/32，以及 0.0.0.0/8 与有限广播。
RESERVED_CIDRS=(
  "0.0.0.0/8"
  "10.0.0.0/8"
  "100.64.0.0/10"
  "127.0.0.0/8"
  "169.254.0.0/16"
  "169.254.169.254/32"
  "172.16.0.0/12"
  "192.0.2.0/24"
  "192.168.0.0/16"
  "198.18.0.0/15"
  "198.51.100.0/24"
  "203.0.113.0/24"
  "224.0.0.0/4"
  "240.0.0.0/4"
  "255.255.255.255/32"
)

IPSET_RESERVED="geo-link-check-reserved"
IPSET_CONTROL="geo-link-check-control-allow"
NFT_TABLE="inet geo_link_check"
NFT_CHAIN="geo_link_check_forward"
NFT_SET_CONTROL="geo_control_allow"

# DOCKER-USER 规则（顺序即安装顺序；每个固定源 IP 先放行后拒绝）。
# 每条必须是 -C/-A 完全一致的规格；注释 geo-link-check:* 是卸载时的专用标识。
IPTABLES_RULE_SPECS=(
  # client 网段 worker：established/related、仅到代理 4750、其余拒绝
  "-s ${IP_WORKER_CLIENT} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT -m comment --comment geo-link-check:client-established"
  "-s ${IP_WORKER_CLIENT} -d ${IP_PROXY_CLIENT} -p tcp --dport ${PROXY_PORT} -j ACCEPT -m comment --comment geo-link-check:client-proxy"
  "-s ${IP_WORKER_CLIENT} -j REJECT -m comment --comment geo-link-check:client-deny"
  # client 网段 proxy：仅 established/related 响应，其余拒绝
  "-s ${IP_PROXY_CLIENT} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT -m comment --comment geo-link-check:proxy-client-established"
  "-s ${IP_PROXY_CLIENT} -j REJECT -m comment --comment geo-link-check:proxy-client-deny"
  # control 网段 worker：established/related + allow 集合、其余拒绝
  "-s ${IP_WORKER_CONTROL} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT -m comment --comment geo-link-check:control-established"
  "-s ${IP_WORKER_CONTROL} -m set --match-set ${IPSET_CONTROL} dst,dst -j ACCEPT -m comment --comment geo-link-check:control-allow"
  "-s ${IP_WORKER_CONTROL} -j REJECT -m comment --comment geo-link-check:control-deny"
  # egress 网段 proxy：established/related、仅 TCP 80/443 且目的不在 reserved、其余拒绝
  "-s ${IP_PROXY_EGRESS} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT -m comment --comment geo-link-check:egress-established"
  "-s ${IP_PROXY_EGRESS} -p tcp --dport 80 -m set ! --match-set ${IPSET_RESERVED} dst -j ACCEPT -m comment --comment geo-link-check:egress-http"
  "-s ${IP_PROXY_EGRESS} -p tcp --dport 443 -m set ! --match-set ${IPSET_RESERVED} dst -j ACCEPT -m comment --comment geo-link-check:egress-https"
  "-s ${IP_PROXY_EGRESS} -j REJECT -m comment --comment geo-link-check:egress-deny"
)

# DNS 转发路径（真实主机验收项，审查 Important 3）：容器内嵌解析器
# 127.0.0.11 的查询/应答路径未显式放行 UDP 53 —— 隐含假设查询经 DNAT 后
# 本地交付走 INPUT、应答源为网桥地址且不匹配任一 per-IP 拒绝。验收 §15
# Worker/代理 DNS 场景：若发现查询经 FORWARD/DOCKER-USER 处理或应答被拒，
# 需显式放行内嵌 DNS 路径；当前不预先添加可能错误的 UDP 53 放行。

# ---- 基础函数 ----

die() {
  echo "error: $*" >&2
  exit 1
}

usage() {
  cat >&2 <<EOF
用法: LINK_CHECK_FIREWALL_BACKEND=iptables|nftables $0 install|check|uninstall|show-constants
  install         安装（幂等）并做安装前校验
  check           校验专用规则/集合是否齐全（缺任一即非零退出）
  uninstall       只删除 geo-link-check 专用规则与 geo-link-check-* 集合
  show-constants  打印拓扑常量（与 Compose 一致性测试用）
EOF
  exit 2
}

require_backend() {
  case "${LINK_CHECK_FIREWALL_BACKEND:-}" in
    iptables) ;;
    nftables) ;;
    *) die "LINK_CHECK_FIREWALL_BACKEND 必须为 iptables 或 nftables（当前: '${LINK_CHECK_FIREWALL_BACKEND:-<未设置>}'）" ;;
  esac
}

# ---- 输入校验 ----

cidr_valid() {
  local cidr=$1 ip prefix a b c d
  if [[ ! "$cidr" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]{1,2})$ ]]; then
    return 1
  fi
  a=${BASH_REMATCH[1]} b=${BASH_REMATCH[2]} c=${BASH_REMATCH[3]} d=${BASH_REMATCH[4]} prefix=${BASH_REMATCH[5]}
  (( a <= 255 && b <= 255 && c <= 255 && d <= 255 && prefix <= 32 )) || return 1
  (( prefix > 0 )) || return 1 # 拒绝 0.0.0.0/0 全网（含 /00）
  return 0
}

port_valid() {
  local port=$1
  [[ -n "$port" ]] || return 1
  case "$port" in
    *[!0-9]* | *:* | *-*) return 1 ;; # 拒绝端口范围与非法字符
  esac
  (( port >= 1 && port <= 65535 )) || return 1
  return 0
}

# 校验 allow 文件：每行 `tcp CIDR PORT LABEL`；拒绝全网 CIDR 与端口范围。
validate_allow_file() {
  local file=$1 line proto cidr port label lineno=0
  [[ -r "$file" ]] || die "allow 文件不可读: $file"
  while IFS= read -r line || [[ -n "$line" ]]; do
    lineno=$((lineno + 1))
    [[ -z "$line" || "$line" == \#* ]] && continue
    read -r proto cidr port label <<<"$line"
    if [[ "$proto" != "tcp" ]]; then
      die "allow 文件 $file 第 $lineno 行: proto 必须为 tcp（行: $line）"
    fi
    if ! cidr_valid "$cidr"; then
      die "allow 文件 $file 第 $lineno 行: CIDR 非法或为全网 0.0.0.0/0（行: $line）"
    fi
    if ! port_valid "$port"; then
      die "allow 文件 $file 第 $lineno 行: PORT 必须为单个 1-65535 整数（行: $line）"
    fi
    if [[ -z "$label" || "$label" == *" "* || "$label" == *$'\t'* ]]; then
      die "allow 文件 $file 第 $lineno 行: LABEL 缺失或含空白（行: $line）"
    fi
  done <"$file"
}

# allow 文件必须 root 所有且组/其他不可写（root-only 契约）。
check_allow_file_perms() {
  local file=$1 mode owner
  [[ -f "$file" ]] || die "allow 文件不存在: $file"
  owner=$(stat -c '%U' "$file")
  [[ "$owner" == "root" ]] || die "allow 文件必须由 root 所有（当前所有者: $owner）: $file"
  mode=$(stat -c '%a' "$file")
  # 掩码为八进制 022（组/其他写位），必须是 8# 形式而非十进制 22
  (( (8#$mode & 8#22) == 0 )) || die "allow 文件不得组/其他可写（当前 mode: $mode，要求如 600/640）: $file"
}

# ---- 网络与 IP 预检 ----

docker_network_subnet() {
  docker network inspect "$1" --format '{{(index .IPAM.Config 0).Subnet}}' 2>/dev/null || return 1
}

docker_network_ips() {
  docker network inspect "$1" --format '{{range .Containers}}{{.IPv4Address}} {{end}}' 2>/dev/null || return 1
}

# 逻辑网络名 -> 实际网络名：docker compose 默认给网络加项目名前缀
# （如项目 geo-platform-backend 产生 geo-platform-backend_link-check-control）。
# 按 `(^|_)<逻辑名>$` 后缀匹配 network ls 输出；无匹配返回空（由调用方 die）。
resolve_net() {
  local logical=$1 n actual=""
  while IFS= read -r n; do
    if [[ -n "$n" && ( "$n" == "$logical" || "$n" == *_"$logical" ) ]]; then
      actual=$n
      break
    fi
  done < <(docker network ls --format '{{.Name}}' 2>/dev/null || true)
  printf '%s' "$actual"
}

# 校验三张专用网络存在且子网与 Compose 一致，并等待固定容器 IP 实际分配。
# 容器 IP 等待上限 LINK_CHECK_WAIT_IP_SECONDS（默认 90s，0 = 立即失败），
# 以覆盖 docker.service 先于 compose 容器就绪的启动竞态。
preflight_networks() {
  local net subnet ips deadline missing actual
  local -a have=()
  local -A real_nets=()
  for net in link-check-control link-check-client link-check-egress; do
    actual=$(resolve_net "$net")
    if [[ -z "$actual" ]]; then
      die "docker 网络 $net 不存在（docker network ls 未找到匹配名，实际名可能带 Compose 项目前缀，先 docker compose up -f docker-compose.yml -f docker-compose.link-check-proxy.yml）"
    fi
    real_nets[$net]=$actual
    if ! subnet=$(docker_network_subnet "$actual"); then
      die "docker 网络 $net 不存在（实际名 $actual，先 docker compose up -f docker-compose.yml -f docker-compose.link-check-proxy.yml）"
    fi
    if [[ "$subnet" != "${EXPECTED_SUBNETS[$net]}" ]]; then
      die "docker 网络 $net 实际子网 $subnet 与预期 ${EXPECTED_SUBNETS[$net]} 不一致，禁止安装"
    fi
  done
  deadline=$(( SECONDS + ${LINK_CHECK_WAIT_IP_SECONDS:-90} ))
  for net in link-check-control link-check-client link-check-egress; do
    actual=${real_nets[$net]}
    while :; do
      ips=$(docker_network_ips "$actual" || true)
      missing=0
      read -r -a have <<<"${FIXED_IPS[$net]}"
      for ip in "${have[@]}"; do
        if [[ " $ips " != *" $ip/"* ]]; then
          missing=1
          break
        fi
      done
      if (( missing == 0 )); then
        break
      fi
      if (( SECONDS >= deadline )); then
        die "网络 $net（实际名 $actual）未发现预期固定 IP（${have[*]}），当前已分配: ${ips:-无}"
      fi
      sleep 1
    done
  done
}

preflight() {
  require_backend
  command -v docker >/dev/null 2>&1 || die "未找到 docker 命令"
  check_allow_file_perms "${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  validate_allow_file "${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  preflight_networks
  case "$LINK_CHECK_FIREWALL_BACKEND" in
    iptables)
      command -v iptables >/dev/null 2>&1 || die "未找到 iptables 命令"
      command -v ipset >/dev/null 2>&1 || die "iptables 后端需要 ipset 包：apt-get install ipset"
      iptables -L DOCKER-USER -n >/dev/null 2>&1 || die "DOCKER-USER 链不存在（docker.service 未就绪或非 iptables 后端）"
      if command -v nft >/dev/null 2>&1 && nft list tables 2>/dev/null | grep -q "geo_link_check"; then
        die "nftables 后端已启用（存在 inet geo_link_check 表），两个后端不能同时启用"
      fi
      ;;
    nftables)
      command -v nft >/dev/null 2>&1 || die "未找到 nft 命令"
      [[ -r "${LINK_CHECK_NFT_RULESET:-/etc/link-check-proxy/nftables.nft}" ]] || die "nftables 规则集文件不存在: ${LINK_CHECK_NFT_RULESET:-/etc/link-check-proxy/nftables.nft}"
      if ipset list -t "${IPSET_RESERVED}" >/dev/null 2>&1 || ipset list -t "${IPSET_CONTROL}" >/dev/null 2>&1; then
        die "iptables 后端已启用（存在 geo-link-check-* ipset），两个后端不能同时启用"
      fi
      if iptables -L DOCKER-USER -n 2>/dev/null | grep -q "geo-link-check:"; then
        die "iptables 后端已启用（DOCKER-USER 存在 geo-link-check 规则），两个后端不能同时启用"
      fi
      ;;
  esac
}

# ---- ipset / nft 集合助手 ----

ipset_exists() {
  ipset list -t "$1" >/dev/null 2>&1
}

ensure_ipsets() {
  local cidr proto port label
  if ! ipset_exists "${IPSET_RESERVED}"; then
    ipset create "${IPSET_RESERVED}" hash:net family inet
  fi
  for cidr in "${RESERVED_CIDRS[@]}"; do
    ipset add -exist "${IPSET_RESERVED}" "$cidr"
  done
  if ! ipset_exists "${IPSET_CONTROL}"; then
    ipset create "${IPSET_CONTROL}" hash:net,port family inet
  fi
  while read -r proto cidr port label || [[ -n "$label" ]]; do
    [[ -z "$proto" || "$proto" == \#* ]] && continue
    ipset add -exist "${IPSET_CONTROL}" "${cidr},${port}"
  done <"${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
}

# 生成 nftables control allow 集合文件（集合整体重定义，供单事务原子加载）。
generate_nft_control_file() {
  local out=$1 elements="" proto cidr port label first=1
  {
    echo "table inet geo_link_check {"
    echo "    set ${NFT_SET_CONTROL} {"
    echo "        type ipv4_addr . inet_service"
    echo "        flags interval"
    while read -r proto cidr port label || [[ -n "$label" ]]; do
      [[ -z "$proto" || "$proto" == \#* ]] && continue
      if (( first )); then
        elements="        elements = { ${cidr} . ${port}"
        first=0
      else
        elements=", ${cidr} . ${port}"
      fi
      printf '%s\n' "$elements"
    done <"${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
    if (( first )); then
      echo "    }"
    else
      echo "        }"
    fi
    echo "}"
    echo "}"
  } >"$out"
}

# ---- 安装 / 检查 / 卸载 ----

install_iptables() {
  ensure_ipsets
  local spec
  local -a argv=()
  for spec in "${IPTABLES_RULE_SPECS[@]}"; do
    read -r -a argv <<<"$spec"
    if ! iptables -C DOCKER-USER "${argv[@]}" >/dev/null 2>&1; then
      iptables -A DOCKER-USER "${argv[@]}"
    fi
  done
}

# nft 加载前预编译校验（审查 Important 2）：`nft -c -f` 只校验语法与内核
# 状态兼容性、不产生任何生效变更；失败立即响亮失败并退出，绝不以半套或
# 语法错误内容触碰内核。mock 可模拟失败，但"集合整体重定义=同一事务内
# 原子替换、重复 install 不重建规则、refresh 后 elements 替换生效"的承重
# 语义只能在真实 Linux 主机验收（见 task-11-report Fix round 1）。
nft_compile_check() {
  local file=$1
  if ! nft -c -f "$file" >/dev/null; then
    die "nftables 编译检查失败，未加载任何规则: $file"
  fi
}

install_nftables() {
  local ruleset="${LINK_CHECK_NFT_RULESET:-/etc/link-check-proxy/nftables.nft}"
  local control_file="${LINK_CHECK_NFT_CONTROL_FILE:-/etc/link-check-proxy/link-check-control.nft}"
  local dump=""
  generate_nft_control_file "$control_file"
  # 齐备检查（审查 Important 4）：表+链+集合全部存在才跳过全量加载，
  # 防止半装状态（如表存在但 forward 链从未建立）下仅重载集合。
  if dump=$(nft list table "${NFT_TABLE}" 2>/dev/null) \
     && [[ "$dump" == *"${NFT_CHAIN}"* ]] \
     && [[ "$dump" == *"${NFT_SET_CONTROL}"* ]]; then
    # 已完整安装：仅单事务原子替换 control allow 集合（整体重定义集合）
    nft_compile_check "$control_file"
    nft -f "$control_file"
  else
    # 首次安装或半装状态：单事务全量加载 include + 表 + 链 + 集合
    nft_compile_check "$ruleset"
    nft -f "$ruleset"
  fi
}

check_iptables() {
  local missing=0 spec
  local -a argv=()
  for spec in "${IPTABLES_RULE_SPECS[@]}"; do
    read -r -a argv <<<"$spec"
    if ! iptables -C DOCKER-USER "${argv[@]}" >/dev/null 2>&1; then
      echo "缺失规则: $spec" >&2
      missing=1
    fi
  done
  if ! ipset_exists "${IPSET_RESERVED}"; then
    echo "缺失 ipset: ${IPSET_RESERVED}" >&2
    missing=1
  fi
  if ! ipset_exists "${IPSET_CONTROL}"; then
    echo "缺失 ipset: ${IPSET_CONTROL}" >&2
    missing=1
  fi
  return "$missing"
}

check_nftables() {
  local dump missing=0
  if ! dump=$(nft list table "${NFT_TABLE}" 2>/dev/null); then
    echo "缺失 nft 表: ${NFT_TABLE}" >&2
    return 1
  fi
  if [[ "$dump" != *"${NFT_CHAIN}"* ]]; then
    echo "缺失 nft 链: ${NFT_CHAIN}" >&2
    missing=1
  fi
  if [[ "$dump" != *"${IP_WORKER_CLIENT}"* ]]; then
    echo "缺失 client worker 显式允许规则（${IP_WORKER_CLIENT}）" >&2
    missing=1
  fi
  if [[ "$dump" != *"${NFT_SET_CONTROL}"* ]]; then
    echo "缺失 nft 集合: ${NFT_SET_CONTROL}" >&2
    missing=1
  fi
  return "$missing"
}

uninstall_iptables() {
  local list num
  if list=$(iptables -L DOCKER-USER -n --line-numbers 2>/dev/null); then
    for num in $(printf '%s\n' "$list" | awk '/geo-link-check:/ {print $1}' | sort -rn); do
      iptables -D DOCKER-USER "$num" 2>/dev/null || true
    done
  fi
  if ipset_exists "${IPSET_RESERVED}"; then
    ipset destroy "${IPSET_RESERVED}"
  fi
  if ipset_exists "${IPSET_CONTROL}"; then
    ipset destroy "${IPSET_CONTROL}"
  fi
}

uninstall_nftables() {
  if nft list table "${NFT_TABLE}" >/dev/null 2>&1; then
    nft delete table "${NFT_TABLE}"
  fi
  rm -f "${LINK_CHECK_NFT_CONTROL_FILE:-/etc/link-check-proxy/link-check-control.nft}"
}

# ---- 主流程 ----

main() {
  local sub="${1:-}"
  case "$sub" in
    install)
      preflight
      case "$LINK_CHECK_FIREWALL_BACKEND" in
        iptables) install_iptables ;;
        nftables) install_nftables ;;
      esac
      ;;
    check)
      require_backend
      case "$LINK_CHECK_FIREWALL_BACKEND" in
        iptables) check_iptables ;;
        nftables) check_nftables ;;
      esac
      ;;
    uninstall)
      require_backend
      case "$LINK_CHECK_FIREWALL_BACKEND" in
        iptables) uninstall_iptables ;;
        nftables) uninstall_nftables ;;
      esac
      ;;
    show-constants)
      cat <<EOF
control_subnet=${NET_CONTROL} control_worker_ip=${IP_WORKER_CONTROL}
client_subnet=${NET_CLIENT} client_worker_ip=${IP_WORKER_CLIENT} client_proxy_ip=${IP_PROXY_CLIENT}
egress_subnet=${NET_EGRESS} egress_proxy_ip=${IP_PROXY_EGRESS} proxy_port=${PROXY_PORT}
EOF
      ;;
    *)
      usage
      ;;
  esac
}

main "$@"
