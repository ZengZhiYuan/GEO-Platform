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
#   * 就绪契约（设计 §4）：install 只负责规则，check-and-mark-ready 在规则
#     完整后原子写入带当前 boot ID 的 /etc/link-check-proxy/firewall.ready；
#     check-ready 纯只读校验契约供 Jenkins 与 Worker 使用；clear-ready 只清
#     marker；uninstall 在专用 Worker 固定 IP 端点仍存在时拒绝卸载。
#
# 用法：
#   LINK_CHECK_FIREWALL_BACKEND=iptables|nftables iptables.sh \
#     install|check|check-and-mark-ready|check-ready|clear-ready|uninstall|verify-endpoints|show-constants
#
# 环境变量（均可覆盖）：
#   LINK_CHECK_FIREWALL_BACKEND    必填：iptables | nftables
#   LINK_CHECK_CONTROL_ALLOW_FILE  静态 allow 文件（默认 /etc/link-check-proxy/link-check-control.allow）
#   LINK_CHECK_NFT_RULESET         nftables 规则集文件（默认 /etc/link-check-proxy/nftables.nft）
#   LINK_CHECK_NFT_CONTROL_FILE    生成的 control allow 集合文件，必须与规则集内 include 路径一致
#                                 （默认 /etc/link-check-proxy/link-check-control.nft）
#   LINK_CHECK_WAIT_IP_SECONDS     等待固定容器 IP 出现的秒数（默认 90；0 = 不等待）
#   LINK_CHECK_FIREWALL_READY_FILE 就绪契约文件路径（默认 /etc/link-check-proxy/firewall.ready）
#   LINK_CHECK_BOOT_ID_FILE        boot ID 文件（默认 /proc/sys/kernel/random/boot_id，
#                                  测试注入 mock 用）
#
# 固定拓扑事实（Task 10 Compose 内置定义，2026-09-01 起位于 docker-compose.yml，
# 变更时必须同步 docker-compose.yml 与 nftables.nft）：
#   control 172.30.249.0/29  -> worker 172.30.249.2（仅 allow 集合 + established/related）
#   client  172.30.250.0/29  -> worker 172.30.250.2、proxy 172.30.250.3（仅 worker->proxy:4750 与 established/related）
#   egress  172.30.251.0/29  -> proxy 172.30.251.3（仅 TCP 80/443 且目的不在 reserved）
#
# 注意：真实防火墙安装/验收只能在授权 Linux 测试主机执行；本脚本在
# Windows 开发机只通过 mock 测试与 shellcheck 验证。

set -euo pipefail

# ---- 拓扑常量（必须与 docker-compose.yml 一致）----
NET_CONTROL="172.30.249.0/29"
IP_WORKER_CONTROL="172.30.249.2"
NET_CLIENT="172.30.250.0/29"
IP_WORKER_CLIENT="172.30.250.2"
IP_PROXY_CLIENT="172.30.250.3"
NET_EGRESS="172.30.251.0/29"
IP_PROXY_EGRESS="172.30.251.3"
PROXY_PORT="4750"

# ---- 就绪契约常量（设计 §4.2；拓扑/backend/版本任一变化必须同步 Compose、
#      Worker 校验与契约测试并递增版本）----
FIREWALL_CONTRACT_VERSION="1"
FIREWALL_READY_FILE_DEFAULT="/etc/link-check-proxy/firewall.ready"
BOOT_ID_FILE_DEFAULT="/proc/sys/kernel/random/boot_id"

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
# 每条必须是 -C/-I/-D 完全一致的规格；注释 geo-link-check:* 是卸载时的专用标识。
# 审核 P0：本项目规则以有序块插入 DOCKER-USER 链首（逆序 -I 1，最终链首顺序
# 与本数组一致），避免链内更靠前的既有/泛化 ACCEPT 抢先放行受控固定 IP；
# install/check 都会校验块首顺序（见 geo_block_at_head）。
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
用法: LINK_CHECK_FIREWALL_BACKEND=iptables|nftables $0 \
  install|check|check-and-mark-ready|check-ready|clear-ready|uninstall|verify-endpoints|show-constants
  install              安装（幂等）并做安装前拓扑校验（Proxy 网络/固定 IP；
                       Worker 可尚未创建，首次 bootstrap 允许 control 网络未建）
  check                校验专用规则/集合是否齐全（缺任一即非零退出）
  check-and-mark-ready 以 root 再次检查实际规则，成功后原子写入当前 boot ID
                       的就绪契约（root-only）
  check-ready          纯只读校验就绪契约（文件权限、boot ID、backend、版本、
                       拓扑）；供 Jenkins 与 Worker 使用，无需 root
  clear-ready          只删除就绪文件，不删除规则（root-only）
  uninstall            先确认专用 Worker 固定 IP 端点已不存在，再删除专用
                       规则/集合与就绪文件（root-only）
  verify-endpoints     发布后运行检查：三张网络子网与全部四个固定 IP（设计 §5）
  show-constants       打印拓扑常量（与 Compose 一致性测试用）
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

# 等待固定容器 IP 实际分配。等待上限 LINK_CHECK_WAIT_IP_SECONDS（默认 90s，
# 0 = 立即失败），以覆盖 docker.service 先于 compose 容器就绪的启动竞态。
wait_allocated_ips() { # actual_net_name ip...
  local actual=$1 ip deadline missing have ips
  shift
  have=("$@")
  deadline=$(( SECONDS + ${LINK_CHECK_WAIT_IP_SECONDS:-90} ))
  while :; do
    ips=$(docker_network_ips "$actual" || true)
    missing=0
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
      die "网络 $actual 未发现预期固定 IP（${have[*]}），当前已分配: ${ips:-无}"
    fi
    sleep 1
  done
}

# 安装前拓扑检查（设计 §5）：client/egress 网络必须存在、子网精确匹配且两个
# Proxy 固定 IP（.250.3/.251.3）已分配；control 网络已存在时必须匹配，首次
# bootstrap 允许它尚未创建；Worker IP 可以尚未分配（规则可安全引用未出现的
# 固定源 IP，首次部署由 bootstrap-only 先建 Proxy 网络再装防火墙）。
preflight_proxy_networks() {
  local net actual subnet
  local -A real_nets=()
  for net in link-check-client link-check-egress; do
    actual=$(resolve_net "$net")
    if [[ -z "$actual" ]]; then
      die "docker 网络 $net 不存在（docker network ls 未找到匹配名，实际名可能带 Compose 项目前缀，先 docker compose up）"
    fi
    real_nets[$net]=$actual
    if ! subnet=$(docker_network_subnet "$actual"); then
      die "docker 网络 $net 不存在（实际名 $actual，先 docker compose up）"
    fi
    if [[ "$subnet" != "${EXPECTED_SUBNETS[$net]}" ]]; then
      die "docker 网络 $net 实际子网 $subnet 与预期 ${EXPECTED_SUBNETS[$net]} 不一致，禁止安装"
    fi
  done
  # control 网络：已存在则子网必须一致；首次 bootstrap 允许尚未创建
  actual=$(resolve_net "link-check-control")
  if [[ -n "$actual" ]]; then
    if ! subnet=$(docker_network_subnet "$actual"); then
      die "docker 网络 link-check-control 不存在（实际名 $actual）"
    fi
    if [[ "$subnet" != "${EXPECTED_SUBNETS[link-check-control]}" ]]; then
      die "docker 网络 link-check-control 实际子网 $subnet 与预期 ${EXPECTED_SUBNETS[link-check-control]} 不一致，禁止安装"
    fi
  fi
  wait_allocated_ips "${real_nets[link-check-client]}" "$IP_PROXY_CLIENT"
  wait_allocated_ips "${real_nets[link-check-egress]}" "$IP_PROXY_EGRESS"
}

# 发布后运行检查（设计 §5 / §7.1 门禁第 4 项）：三张网络均存在、子网一致且
# 全部四个固定 IP（Worker .249.2/.250.2、Proxy .250.3/.251.3）已分配。
verify_all_fixed_endpoints() {
  local net actual subnet
  for net in link-check-control link-check-client link-check-egress; do
    actual=$(resolve_net "$net")
    if [[ -z "$actual" ]]; then
      die "docker 网络 $net 不存在（docker network ls 未找到匹配名，实际名可能带 Compose 项目前缀）"
    fi
    if ! subnet=$(docker_network_subnet "$actual"); then
      die "docker 网络 $net 不存在（实际名 $actual）"
    fi
    if [[ "$subnet" != "${EXPECTED_SUBNETS[$net]}" ]]; then
      die "docker 网络 $net 实际子网 $subnet 与预期 ${EXPECTED_SUBNETS[$net]} 不一致"
    fi
    # FIXED_IPS[client]="172.30.250.2 172.30.250.3"——按空白拆分为多个固定 IP
    # 参数是 wait_allocated_ips 接口的有意设计（shellcheck SC2086 属预期）
    # shellcheck disable=SC2086
    wait_allocated_ips "$actual" ${FIXED_IPS[$net]}
  done
}

preflight() {
  require_backend
  command -v docker >/dev/null 2>&1 || die "未找到 docker 命令"
  check_allow_file_perms "${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  validate_allow_file "${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  preflight_proxy_networks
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
  local cidr
  if ! ipset_exists "${IPSET_RESERVED}"; then
    ipset create "${IPSET_RESERVED}" hash:net family inet
  fi
  for cidr in "${RESERVED_CIDRS[@]}"; do
    ipset add -exist "${IPSET_RESERVED}" "$cidr"
  done
  if ! ipset_exists "${IPSET_CONTROL}"; then
    ipset create "${IPSET_CONTROL}" hash:net,port family inet
  fi
}

# control allow 集合全量收敛（审核 P1）：allow 文件删除条目后 install/reload
# 必须撤销旧放行——以临时集合完整重建后 ipset swap 原子替换（与
# refresh-control-allow.sh 的发布语义一致，临时集合名 geo-allow-tmp.$$ ≤31
# 字符）；nftables 后端由 install_nftables 重新生成集合文件等价收敛。
# 任一 add 失败即中止（旧集合保持不动），下一轮 install 自愈清理残留临时集。
sync_control_allow_set() {
  local tmp="geo-allow-tmp.$$" proto cidr port label
  if ipset_exists "$tmp"; then
    ipset destroy "$tmp"
  fi
  ipset create "$tmp" hash:net,port family inet
  # 审核 P0（第三轮）：EXIT trap 在函数返回后才触发，不能引用函数内 local
  # 变量（set -u 下会 unbound variable 使 install 失败）。改用全局名并在单
  # 引号 trap 中延迟展开——作用域安全且满足 ShellCheck SC2064。
  SYNC_TMP_NAME=$tmp
  trap 'if [[ -n "$SYNC_TMP_NAME" ]]; then ipset destroy "$SYNC_TMP_NAME" >/dev/null 2>&1 || true; fi' EXIT
  while read -r proto cidr port label || [[ -n "$label" ]]; do
    [[ -z "$proto" || "$proto" == \#* ]] && continue
    ipset add -exist "$tmp" "${cidr},${port}"
  done <"${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  ipset swap "$tmp" "${IPSET_CONTROL}"
  ipset destroy "$tmp"
  SYNC_TMP_NAME=""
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

# 输出 DOCKER-USER 链内本项目规则的链顺序位置：每行 "行号 注释名"
# （如 "1 geo-link-check:client-established"）；无匹配时无输出。
# 真实 iptables 与 mock 的 -L --line-numbers 行首都是行号，注释名按
# geo-link-check:<name> token 提取（真实输出为 /* geo-link-check:... */）。
geo_rule_positions() {
  # 输出布局：第 1 行是 "Chain DOCKER-USER (...)" 链头，规则自第 2 行起编号，
  # 因此用 NR > 1 跳过链头（NR > 2 会错误丢弃第一条规则，导致块首判定恒失败）
  iptables -L DOCKER-USER -n --line-numbers 2>/dev/null |
    awk 'NR > 1 && /geo-link-check:/ {
      num = $1
      name = ""
      if (match($0, /geo-link-check:[a-z-]+/)) name = substr($0, RSTART, RLENGTH)
      print num, name
    }'
}

# 本项目规则块是否完整有序地位于 DOCKER-USER 链首（审核 P0）：
# 链首 12 行的注释必须按 IPTABLES_RULE_SPECS 顺序逐条命中，且链内不得有
# 多余/缺失的本项目规则。若链内更靠前的既有/泛化 ACCEPT 先于本项目规则
# 匹配，受控固定 IP 流量会被抢先放行——"规则齐全但实际未隔离"，此时必须
# 返回非零，禁止声明就绪。
geo_block_at_head() {
  local positions spec want num count n=1
  positions=$(geo_rule_positions)
  for spec in "${IPTABLES_RULE_SPECS[@]}"; do
    want=${spec##*--comment }
    num=$(printf '%s\n' "$positions" | awk -v row="$n" '$1 == row {print $2; exit}')
    [[ -n "$num" && "$num" == "$want" ]] || return 1
    n=$((n + 1))
  done
  count=$(printf '%s\n' "$positions" | grep -c . || true)
  [[ "$count" -eq "${#IPTABLES_RULE_SPECS[@]}" ]] || return 1
  return 0
}

# 把本项目规则整体重排为链首有序块：先按行号降序删除现有 geo 规则（避免
# 重编号错位），再逆序逐条 -I DOCKER-USER 1——最终链首顺序与
# IPTABLES_RULE_SPECS 一致，且位于任何既有外来规则之前。块首完整有序时
# install 为 no-op（幂等，不触碰外来规则）。
reassert_geo_block_at_head() {
  local num spec
  local -a argv=() nums=()
  local i
  while read -r num _; do
    nums+=("$num")
  done < <(geo_rule_positions)
  for ((i = ${#nums[@]} - 1; i >= 0; i--)); do
    iptables -D DOCKER-USER "${nums[$i]}" 2>/dev/null || true
  done
  for ((i = ${#IPTABLES_RULE_SPECS[@]} - 1; i >= 0; i--)); do
    read -r -a argv <<<"${IPTABLES_RULE_SPECS[$i]}"
    iptables -I DOCKER-USER 1 "${argv[@]}"
  done
}

install_iptables() {
  ensure_ipsets
  sync_control_allow_set
  geo_block_at_head || reassert_geo_block_at_head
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
  # 链首顺序校验（审核 P0）：规则存在但被链内更靠前的既有/泛化 ACCEPT 抢先
  # 放行时，防火墙并未真正隔离受控 IP——check-and-mark-ready 依赖本函数，
  # 顺序不符时不得写入就绪契约。
  if ! geo_block_at_head; then
    echo "DOCKER-USER 链首未完整有序包含本项目规则块（外来规则抢占或顺序漂移），请重新 install 修复" >&2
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

# ---- 就绪契约（设计 §4）----

ready_file() {
  printf '%s' "${LINK_CHECK_FIREWALL_READY_FILE:-$FIREWALL_READY_FILE_DEFAULT}"
}

current_boot_id() {
  local file="${LINK_CHECK_BOOT_ID_FILE:-$BOOT_ID_FILE_DEFAULT}"
  [[ -r "$file" ]] || die "boot ID 文件不可读: $file"
  tr -d '\r\n' <"$file"
}

# 只删除就绪文件，不删除规则（clear-ready 与 check-and-mark-ready 共用）。
clear_ready_file() {
  rm -f -- "$(ready_file)"
}

# 原子写入就绪契约：临时文件 + 0644 + root:root + mv 替换。字段与值严格采用
# 设计 §4.2；内容不含密钥、URL、allowlist 或其他敏感值。
write_ready_contract() {
  local file tmp
  file=$(ready_file)
  mkdir -p -- "$(dirname -- "$file")"
  tmp=$(mktemp "${file}.XXXXXX")
  cat >"$tmp" <<EOF
contract_version=${FIREWALL_CONTRACT_VERSION}
boot_id=$(current_boot_id)
backend=${LINK_CHECK_FIREWALL_BACKEND}
control_subnet=${NET_CONTROL}
control_worker_ip=${IP_WORKER_CONTROL}
client_subnet=${NET_CLIENT}
client_worker_ip=${IP_WORKER_CLIENT}
client_proxy_ip=${IP_PROXY_CLIENT}
egress_subnet=${NET_EGRESS}
egress_proxy_ip=${IP_PROXY_EGRESS}
proxy_port=${PROXY_PORT}
EOF
  chmod 0644 "$tmp"
  chown root:root "$tmp"
  mv -f "$tmp" "$file"
}

ready_contract_field() { # key：合法字段名
  case "$1" in
    contract_version|boot_id|backend|control_subnet|control_worker_ip|client_subnet|client_worker_ip|client_proxy_ip|egress_subnet|egress_proxy_ip|proxy_port) return 0 ;;
  esac
  return 1
}

expected_ready_value() { # key：期望值
  case "$1" in
    contract_version) printf '%s' "$FIREWALL_CONTRACT_VERSION" ;;
    boot_id) current_boot_id ;;
    backend) printf '%s' "$LINK_CHECK_FIREWALL_BACKEND" ;;
    control_subnet) printf '%s' "$NET_CONTROL" ;;
    control_worker_ip) printf '%s' "$IP_WORKER_CONTROL" ;;
    client_subnet) printf '%s' "$NET_CLIENT" ;;
    client_worker_ip) printf '%s' "$IP_WORKER_CLIENT" ;;
    client_proxy_ip) printf '%s' "$IP_PROXY_CLIENT" ;;
    egress_subnet) printf '%s' "$NET_EGRESS" ;;
    egress_proxy_ip) printf '%s' "$IP_PROXY_EGRESS" ;;
    proxy_port) printf '%s' "$PROXY_PORT" ;;
  esac
}

# 严格校验就绪契约（设计 §4.2 / §4.3 check-ready）：拒绝未知字段、重复字段、
# 缺失字段、非普通文件、非 root owner、组/其他可写、旧 boot ID、错误 backend
# /版本/拓扑。纯只读，无需 root，供 Jenkins 与 Worker 使用。
validate_ready_contract() {
  local file key value expected owner mode line
  local -A found=()
  file=$(ready_file)
  [[ -e "$file" ]] || die "防火墙就绪契约缺失: $file（请由 root 执行 install + check-and-mark-ready）"
  [[ -f "$file" && ! -L "$file" ]] || die "防火墙就绪契约必须是普通文件: $file"
  owner=$(stat -c '%U' "$file")
  [[ "$owner" == "root" ]] || die "防火墙就绪契约必须由 root 所有（当前所有者: $owner）: $file"
  mode=$(stat -c '%a' "$file")
  # 掩码为八进制 022（组/其他写位），必须是 8# 形式而非十进制 22
  (( (8#$mode & 8#22) == 0 )) || die "防火墙就绪契约不得组/其他可写（当前 mode: $mode，要求 0644）: $file"
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" ]] && continue
    key=${line%%=*}
    value=${line#*=}
    if [[ -z "$key" || "$key" == "$line" || -z "$value" ]]; then
      die "防火墙就绪契约含非法行（必须 key=value）: $file"
    fi
    if ! ready_contract_field "$key"; then
      die "防火墙就绪契约含未知字段: $key"
    fi
    if [[ -n "${found[$key]:-}" ]]; then
      die "防火墙就绪契约含重复字段: $key"
    fi
    found[$key]=1
    expected=$(expected_ready_value "$key")
    if [[ "$value" != "$expected" ]]; then
      die "防火墙就绪契约字段不匹配: $key（boot ID 过期或 backend/版本/拓扑已变化，需 root 重新 install + check-and-mark-ready）"
    fi
  done <"$file"
  local required
  for required in contract_version boot_id backend control_subnet control_worker_ip client_subnet client_worker_ip client_proxy_ip egress_subnet egress_proxy_ip proxy_port; do
    if [[ -z "${found[$required]:-}" ]]; then
      die "防火墙就绪契约缺少字段: $required"
    fi
  done
}

check_backend_rules() {
  case "$LINK_CHECK_FIREWALL_BACKEND" in
    iptables) check_iptables ;;
    nftables) check_nftables ;;
  esac
}

# 卸载保护（设计 §4.3 / 安全不变量 4）：control/client 网络中仍出现专用 Worker
# 固定 IP（.249.2 / .250.2）时拒绝卸载，规则与就绪文件保持不变；仅 stop 但未
# 移除的容器同样命中（端点仍分配）。
worker_endpoints_absent() {
  local net actual ips
  for net in link-check-control link-check-client; do
    actual=$(resolve_net "$net")
    [[ -z "$actual" ]] && continue
    ips=$(docker_network_ips "$actual" || true)
    if [[ " $ips " == *" ${IP_WORKER_CONTROL}/"* || " $ips " == *" ${IP_WORKER_CLIENT}/"* ]]; then
      die "Worker 固定 IP 端点仍存在（${IP_WORKER_CONTROL} 或 ${IP_WORKER_CLIENT}），拒绝卸载防火墙；请先停止并移除 worker-work-link-check 容器"
    fi
  done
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
    check-and-mark-ready)
      require_backend
      # 审核 P0（第四轮）：先撤销旧 marker 再校验——规则漂移/缺失时旧 marker
      # 不得存续（Jenkins check-ready 与 Worker preflight 只读解析 marker，
      # 无法实时查规则）。校验失败即无 marker，部署与 Worker 自动拒绝；校验
      # 通过后再原子重签。marker 存在 == 最近一次 root 实时规则校验通过。
      clear_ready_file
      check_backend_rules
      write_ready_contract
      ;;
    check-ready)
      require_backend
      validate_ready_contract
      ;;
    clear-ready)
      clear_ready_file
      ;;
    uninstall)
      require_backend
      worker_endpoints_absent
      case "$LINK_CHECK_FIREWALL_BACKEND" in
        iptables) uninstall_iptables ;;
        nftables) uninstall_nftables ;;
      esac
      rm -f -- "$(ready_file)"
      ;;
    verify-endpoints)
      require_backend
      verify_all_fixed_endpoints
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
