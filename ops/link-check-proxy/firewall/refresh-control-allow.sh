#!/usr/bin/env bash
#
# GEO 作品引用链接验活受控代理 —— control allow 集合动态刷新
#
# 职责（设计 §10 / 计划 Task 11 Step 5）：
#   * 可选动态源文件每行 `tcp FQDN PORT APPROVED_CIDR LABEL`；
#   * 解析 FQDN 的全部 A 记录；任一记录落在该行 APPROVED_CIDR 之外、
#     解析失败或无 A 记录时，整次刷新失败并保留上一版集合（fail-closed）；
#   * 成功时原子替换：iptables 后端用 ipset swap 临时集合；
#     nftables 后端用单事务重定义集合（nft -f 整体元素文件）；
#   * 失败保留旧集合，并以退出码 + journal 输出 + 状态文件暴露给健康检查/告警。
#
# 用法：
#   LINK_CHECK_FIREWALL_BACKEND=iptables|nftables refresh-control-allow.sh refresh
#
# 环境变量（均可覆盖）：
#   LINK_CHECK_FIREWALL_BACKEND   必填：iptables | nftables
#   LINK_CHECK_CONTROL_ALLOW_FILE 静态 allow 文件（默认 /etc/link-check-proxy/link-check-control.allow）
#   LINK_CHECK_CONTROL_SOURCES_FILE 动态源文件（默认 /etc/link-check-proxy/link-check-control.sources）
#   LINK_CHECK_NFT_CONTROL_FILE   nftables control 集合文件（默认 /etc/link-check-proxy/link-check-control.nft）
#   LINK_CHECK_STATUS_DIR         状态目录（默认 /run/link-check-proxy）
#
# 发布门禁：若依赖 FQDN 地址会变化而本刷新链路未通过真实 Linux 主机验收，
# 必须保持链接检查功能关闭（见设计 §10.1/§18 与计划 Task 11 Step 5）。

set -euo pipefail

IPSET_CONTROL="geo-link-check-control-allow"
NFT_SET_CONTROL="geo_control_allow"
NFT_TABLE="inet geo_link_check"
NFT_CHAIN="geo_link_check_forward"
STATUS_FILE_NAME="control-refresh.status"

die() {
  echo "error: $*" >&2
  exit 1
}

require_backend() {
  case "${LINK_CHECK_FIREWALL_BACKEND:-}" in
    iptables) ;;
    nftables) ;;
    *) die "LINK_CHECK_FIREWALL_BACKEND 必须为 iptables 或 nftables（当前: '${LINK_CHECK_FIREWALL_BACKEND:-<未设置>}'）" ;;
  esac
}

cidr_valid() {
  local cidr=$1 ip prefix a b c d
  if [[ ! "$cidr" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]{1,2})$ ]]; then
    return 1
  fi
  a=${BASH_REMATCH[1]} b=${BASH_REMATCH[2]} c=${BASH_REMATCH[3]} d=${BASH_REMATCH[4]} prefix=${BASH_REMATCH[5]}
  (( a <= 255 && b <= 255 && c <= 255 && d <= 255 && prefix <= 32 )) || return 1
  (( prefix > 0 )) || return 1 # 拒绝 0.0.0.0/0 全网
  return 0
}

port_valid() {
  local port=$1
  [[ -n "$port" ]] || return 1
  case "$port" in
    *[!0-9]* | *:* | *-*) return 1 ;;
  esac
  (( port >= 1 && port <= 65535 )) || return 1
  return 0
}

# 校验 allow 文件（静态）：每行 `tcp CIDR PORT LABEL`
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
    cidr_valid "$cidr" || die "allow 文件 $file 第 $lineno 行: CIDR 非法或为全网 0.0.0.0/0（行: $line）"
    port_valid "$port" || die "allow 文件 $file 第 $lineno 行: PORT 必须为单个 1-65535 整数（行: $line）"
    if [[ -z "$label" || "$label" == *" "* || "$label" == *$'\t'* ]]; then
      die "allow 文件 $file 第 $lineno 行: LABEL 缺失或含空白（行: $line）"
    fi
  done <"$file"
}

# 校验动态源文件：每行 `tcp FQDN PORT APPROVED_CIDR LABEL`
validate_sources_file() {
  local file=$1 line proto fqdn port approved label lineno=0
  [[ -r "$file" ]] || die "动态源文件不可读: $file"
  while IFS= read -r line || [[ -n "$line" ]]; do
    lineno=$((lineno + 1))
    [[ -z "$line" || "$line" == \#* ]] && continue
    read -r proto fqdn port approved label <<<"$line"
    if [[ "$proto" != "tcp" ]]; then
      die "动态源文件 $file 第 $lineno 行: proto 必须为 tcp（行: $line）"
    fi
    if [[ ! "$fqdn" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]]; then
      die "动态源文件 $file 第 $lineno 行: FQDN 非法（行: $line）"
    fi
    port_valid "$port" || die "动态源文件 $file 第 $lineno 行: PORT 必须为单个 1-65535 整数（行: $line）"
    cidr_valid "$approved" || die "动态源文件 $file 第 $lineno 行: APPROVED_CIDR 非法或为全网 0.0.0.0/0（行: $line）"
    if [[ -z "$label" || "$label" == *" "* || "$label" == *$'\t'* ]]; then
      die "动态源文件 $file 第 $lineno 行: LABEL 缺失或含空白（行: $line）"
    fi
  done <"$file"
}

# 校验 allow 文件权限（root-only）。仅当文件存在时调用。
check_allow_file_perms() {
  local file=$1 mode owner
  [[ -f "$file" ]] || die "allow 文件不存在: $file"
  owner=$(stat -c '%U' "$file")
  [[ "$owner" == "root" ]] || die "allow 文件必须由 root 所有（当前所有者: $owner）: $file"
  mode=$(stat -c '%a' "$file")
  # 掩码为八进制 022（组/其他写位），必须是 8# 形式而非十进制 22
  (( (8#$mode & 8#22) == 0 )) || die "allow 文件不得组/其他可写（当前 mode: $mode）: $file"
}

# 纯 shell IPv4 归属判断：ip 是否落在 cidr 内（32 位无符号按位运算）
ip_to_int() {
  local IFS=. ip=$1
  read -r a b c d <<<"$ip"
  echo $(( (a << 24) + (b << 16) + (c << 8) + d ))
}

ip_in_cidr() {
  local ip=$1 cidr=$2 network prefix netmask ip_int net_int
  IFS=/ read -r network prefix <<<"$cidr"
  ip_int=$(ip_to_int "$ip")
  net_int=$(ip_to_int "$network")
  netmask=$(( 0xFFFFFFFF << (32 - prefix) & 0xFFFFFFFF ))
  (( (ip_int & netmask) == (net_int & netmask) ))
}

# 输出全部条目（静态 CIDR+PORT 与动态解析出的 IP/32+PORT），任一行失败即整次失败。
collect_entries() {
  local allow_file=$1 sources_file=$2 proto cidr port label fqdn approved
  while read -r proto cidr port label || [[ -n "$label" ]]; do
    [[ -z "$proto" || "$proto" == \#* ]] && continue
    printf '%s\n' "${cidr} ${port}"
  done <"$allow_file"

  [[ -f "$sources_file" ]] || return 0
  while read -r proto fqdn port approved label || [[ -n "$label" ]]; do
    [[ -z "$proto" || "$proto" == \#* ]] && continue
    local ips ip
    if ! ips=$(getent ahostsv4 "$fqdn" | awk '{print $1}' | sort -u); then
      die "解析失败: $fqdn（整次刷新失败，保留上一版集合）"
    fi
    if [[ -z "$ips" ]]; then
      die "无 A 记录: $fqdn（整次刷新失败，保留上一版集合）"
    fi
    while IFS= read -r ip || [[ -n "$ip" ]]; do
      ip_in_cidr "$ip" "$approved" || die "A 记录 $ip 不在批准 CIDR $approved 内（$fqdn，整次刷新失败，保留上一版集合）"
      printf '%s\n' "${ip}/32 ${port}"
    done <<<"$ips"
  done <"$sources_file"
}

write_status() {
  local state=$1
  shift
  mkdir -p "${LINK_CHECK_STATUS_DIR:-/run/link-check-proxy}"
  printf '%s %s %s\n' "$state" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >"${LINK_CHECK_STATUS_DIR:-/run/link-check-proxy}/${STATUS_FILE_NAME}"
}

# ---- iptables 后端：临时集合完整构建后 ipset swap 原子发布 ----

refresh_ipset() {
  # 临时集合名必须 ≤31 字符（真实 ipset 上限；旧名 `${IPSET_CONTROL}.tmp.$$`
  # 达 34+ 字符，v7.19 报 Syntax error）；swap 后 destroy，语义不变
  local tmp="geo-allow-tmp.$$" entry entries
  TMP_SET="$tmp"
  if ipset list -t "$tmp" >/dev/null 2>&1; then
    ipset destroy "$tmp"
  fi
  ipset create "$tmp" hash:net,port family inet
  entries=$(collect_entries "$allow_file" "$sources_file")
  if [[ -n "$entries" ]]; then
    while IFS= read -r entry || [[ -n "$entry" ]]; do
      ipset add -exist "$tmp" "${entry/ /,}"
    done <<<"$entries"
  fi
  # 临时集合完整构建并校验通过后才原子发布；任一失败已在 collect_entries 中止
  ipset swap "$tmp" "${IPSET_CONTROL}"
  ipset destroy "$tmp"
  TMP_SET=""
}

# ---- nftables 后端：整体集合文件单事务原子替换 ----

refresh_nft() {
  local tmp entries proto cidr port first=1 dump
  local control_file="${LINK_CHECK_NFT_CONTROL_FILE:-/etc/link-check-proxy/link-check-control.nft}"
  # 前置确认（审查 Important 4）：防火墙未安装（表或链缺失）时 fail-closed
  # 拒绝刷新，绝不通过仅含集合定义的 tmp 文件静默重建"只有集合的表"
  # （表缺失时 add 语义会创建表，但 forward 链不会随之建立）。
  if ! dump=$(nft list table "${NFT_TABLE}" 2>/dev/null) || [[ "$dump" != *"${NFT_CHAIN}"* ]]; then
    die "nftables 防火墙未安装（缺少表 ${NFT_TABLE} 或链 ${NFT_CHAIN}），拒绝刷新（先运行 iptables.sh install）"
  fi
  tmp=$(mktemp "${LINK_CHECK_STATUS_DIR:-/run/link-check-proxy}/control-refresh.XXXXXX") || die "mktemp 失败"
  TMP_FILE="$tmp"
  {
    echo "table inet geo_link_check {"
    echo "    set ${NFT_SET_CONTROL} {"
    echo "        type ipv4_addr . inet_service"
    echo "        flags interval"
    entries=$(collect_entries "$allow_file" "$sources_file")
    if [[ -n "$entries" ]]; then
      while IFS= read -r entry || [[ -n "$entry" ]]; do
        read -r cidr port <<<"$entry"
        if (( first )); then
          printf '        elements = { %s . %s\n' "$cidr" "$port"
          first=0
        else
          printf ', %s . %s\n' "$cidr" "$port"
        fi
      done <<<"$entries"
      echo "        }"
    fi
    echo "    }"
    echo "}"
    echo "}"
  } >"$tmp"
  # 预编译校验（审查 Important 2）：`nft -c -f` 只校验不生效；失败立即响亮
  # 失败并保留旧集合。集合整体重定义在同一事务内原子替换的语义属真实
  # Linux 主机验收项（refresh 后 elements 替换生效）。
  if ! nft -c -f "$tmp" >/dev/null; then
    rm -f "$tmp"
    TMP_FILE=""
    die "nftables 编译检查失败（旧集合保持不变）"
  fi
  if ! nft -f "$tmp"; then
    rm -f "$tmp"
    die "nftables 事务加载失败（旧集合保持不变）"
  fi
  install -m 0600 "$tmp" "$control_file"
  rm -f "$tmp"
  TMP_FILE=""
}

# ---- 主流程 ----

TMP_SET=""
TMP_FILE=""
REFRESH_OK=0

cleanup() {
  if [[ -n "$TMP_SET" ]] && ipset list -t "$TMP_SET" >/dev/null 2>&1; then
    ipset destroy "$TMP_SET" 2>/dev/null || true
  fi
  [[ -z "$TMP_FILE" ]] || rm -f "$TMP_FILE" || true
}

# EXIT trap：失败路径写失败状态，使健康检查/告警可见；成功路径不写。
mark_failure_status() {
  [[ "$REFRESH_OK" == "1" ]] || write_status fail "control allow 集合刷新失败"
}

refresh() {
  require_backend
  local allow_file="${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
  local sources_file="${LINK_CHECK_CONTROL_SOURCES_FILE:-/etc/link-check-proxy/link-check-control.sources}"
  REFRESH_OK=0
  mkdir -p "${LINK_CHECK_STATUS_DIR:-/run/link-check-proxy}"
  trap 'cleanup; mark_failure_status' EXIT
  check_allow_file_perms "$allow_file"
  validate_allow_file "$allow_file"
  if [[ -f "$sources_file" ]]; then
    validate_sources_file "$sources_file"
  fi

  case "$LINK_CHECK_FIREWALL_BACKEND" in
    iptables)
      # iptables 后端依赖 ipset 包（Ubuntu 24.04 默认未装，缺失时此前仅
      # 以 exit 127 静默失败）：先做依赖检查并给出安装命令
      command -v ipset >/dev/null 2>&1 || die "iptables 后端需要 ipset 包：apt-get install ipset"
      refresh_ipset ;;
    nftables) refresh_nft ;;
  esac

  REFRESH_OK=1
  if [[ -f "$sources_file" ]]; then
    write_status ok "control allow 集合已刷新"
  else
    write_status ok "无动态源文件，仅静态条目"
  fi
  echo "control allow 集合刷新成功"
}

main() {
  local sub="${1:-}"
  case "$sub" in
    refresh) refresh ;;
    *)
      cat >&2 <<EOF
用法: LINK_CHECK_FIREWALL_BACKEND=iptables|nftables $0 refresh
EOF
      exit 2
      ;;
  esac
}

main "$@"
