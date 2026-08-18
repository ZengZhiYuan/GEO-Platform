#!/usr/bin/env bats
#
# GEO 作品引用链接验活受控代理 —— 宿主机 egress 防火墙 mock 测试
#
# 运行方式（锁定镜像，见 task-11-report）：
#   docker run --rm -v <repo-root>:/repo:ro -w /repo \
#     bats/bats@<digest> /repo/ops/link-check-proxy/firewall/tests/firewall.bats
#
# 覆盖（计划 Task 11 Step 2）：
#   * IP/网段与 docker-compose.link-check-proxy.yml 一致
#   * 重复 install 不叠加；check 能发现缺失；uninstall 只删专用链/表
#   * 两个 backend 不能同时启用
#   * 动态解析越出批准 CIDR / 无 A 记录 / 部分失败时不发布半套集合
#   * 动态刷新成功后 ipset swap / nftables 单事务原子发布
#   * 输入契约（全网 CIDR、端口范围、非法 proto、文件权限）与 systemd 单元契约
#
# 全部真实外部命令（docker/iptables/ipset/nft/getent）由 tests/mocks/ 有状态
# mock 模拟；本测试不触碰真实防火墙（Windows 开发机禁止试装规则）。

setup() {
  MOCK_STATE="$(mktemp -d)"
  export MOCK_STATE
  export PATH="$BATS_TEST_DIRNAME/mocks:$PATH"

  export LINK_CHECK_FIREWALL_BACKEND="iptables"
  export LINK_CHECK_CONTROL_ALLOW_FILE="$MOCK_STATE/control.allow"
  export LINK_CHECK_CONTROL_SOURCES_FILE="$MOCK_STATE/control.sources"
  export LINK_CHECK_NFT_RULESET="$BATS_TEST_DIRNAME/../nftables.nft"
  export LINK_CHECK_NFT_CONTROL_FILE="$MOCK_STATE/control.nft"
  export LINK_CHECK_WAIT_IP_SECONDS="0"
  export LINK_CHECK_STATUS_DIR="$MOCK_STATE/status"

  export MOCK_DOCKER_SUBNETS="link-check-control=172.30.249.0/29;link-check-client=172.30.250.0/29;link-check-egress=172.30.251.0/29"
  export MOCK_DOCKER_IPS="link-check-control=172.30.249.2/29;link-check-client=172.30.250.2/29 172.30.250.3/29;link-check-egress=172.30.251.3/29"
  # 无 Compose 项目前缀场景（默认）：network ls 返回逻辑名本身
  export MOCK_DOCKER_NETWORK_NAMES="link-check-control;link-check-client;link-check-egress"
  export MOCK_NFT_TABLES=""
  export MOCK_NFT_INSTALLED="0"
  export MOCK_NFT_FAIL="0"
  export MOCK_NFT_FAIL_CF="0"
  : >"$MOCK_STATE/getent.map"
  export MOCK_GETENT_MAP="$MOCK_STATE/getent.map"

  IPTABLES_SCRIPT="$BATS_TEST_DIRNAME/../iptables.sh"
  REFRESH_SCRIPT="$BATS_TEST_DIRNAME/../refresh-control-allow.sh"
}

teardown() {
  rm -rf "$MOCK_STATE"
}

# 写静态 allow 文件（每行一个参数）
write_allow() {
  : >"$LINK_CHECK_CONTROL_ALLOW_FILE"
  local line
  for line in "$@"; do
    printf '%s\n' "$line" >>"$LINK_CHECK_CONTROL_ALLOW_FILE"
  done
}

@test "01 常量与 Compose 一致（网段与固定 IP）" {
  run "$IPTABLES_SCRIPT" show-constants
  [ "$status" -eq 0 ]
  [[ "$output" == *"control_subnet=172.30.249.0/29 control_worker_ip=172.30.249.2"* ]]
  [[ "$output" == *"client_subnet=172.30.250.0/29 client_worker_ip=172.30.250.2 client_proxy_ip=172.30.250.3"* ]]
  [[ "$output" == *"egress_subnet=172.30.251.0/29 egress_proxy_ip=172.30.251.3 proxy_port=4750"* ]]

  compose="$BATS_TEST_DIRNAME/../../../../docker-compose.link-check-proxy.yml"
  [ -f "$compose" ]
  local expected
  for expected in "172.30.249.0/29" "172.30.250.0/29" "172.30.251.0/29" \
                  "172.30.249.2" "172.30.250.2" "172.30.250.3" "172.30.251.3"; do
    if ! grep -q "$expected" "$compose"; then
      echo "compose 缺少 $expected" >&2
      return 1
    fi
  done
  # 代理端口 4750 是代理配置事实（ops/link-check-proxy/config.yml），非 Compose 字段
  config="$BATS_TEST_DIRNAME/../../../../ops/link-check-proxy/config.yml"
  [ -f "$config" ]
  if ! grep -q "4750" "$config"; then
    echo "config.yml 缺少代理端口 4750" >&2
    return 1
  fi
}

@test "02 iptables install 幂等（重复安装不叠加）" {
  write_allow "tcp 10.1.0.0/24 5432 pg" "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(grep -c '^-A DOCKER-USER ' "$MOCK_STATE/iptables.calls")" -eq 12 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]

  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(grep -c '^-A DOCKER-USER ' "$MOCK_STATE/iptables.calls")" -eq 12 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
  grep -qx '10.1.0.0/24,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -qx '10.2.0.0/24,6379' "$MOCK_STATE/ipset/geo-link-check-control-allow"
}

@test "03 nftables install 生成 control 文件并单事务加载（重复安装不重复全量加载）" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg" "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  grep -q '^        elements = { 10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"
  grep -q ', 10.2.0.0/24 . 6379' "$MOCK_STATE/control.nft"
  # 锚定行首 `-f`（`-c -f` 预编译调用不得计入加载次数）
  [ "$(grep -c -- "^-f $LINK_CHECK_NFT_RULESET" "$MOCK_STATE/nft.calls")" -eq 1 ]
  [ "$(grep -c -- '^-c -f ' "$MOCK_STATE/nft.calls")" -eq 1 ]

  # 再次安装：表+链+集合齐备（marker）→ 只原子替换集合，不重新加载规则集
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(grep -c -- "^-f $LINK_CHECK_NFT_RULESET" "$MOCK_STATE/nft.calls")" -eq 1 ]
  [ "$(grep -c -- "^-f $MOCK_STATE/control.nft" "$MOCK_STATE/nft.calls")" -eq 1 ]
}

@test "04 两个 backend 不能同时启用" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # iptables 安装时发现 nft 表已存在 → 拒绝
  export MOCK_NFT_TABLES="table inet geo_link_check"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"两个后端不能同时启用"* ]]
  unset MOCK_NFT_TABLES

  # nftables 安装时发现 DOCKER-USER 已有 geo-link-check 规则 → 拒绝
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  printf '%s\n' '-s 172.30.249.2 -j REJECT -m comment --comment geo-link-check:control-deny' >"$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"两个后端不能同时启用"* ]]
}

@test "05 check 能发现缺失规则" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
  # 模拟漂移：删除一条专用规则
  sed -i '/geo-link-check:client-proxy/d' "$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" check
  [ "$status" -ne 0 ]
  [[ "$output" == *"缺失"* ]]
}

@test "06 uninstall 只删 geo-link-check 专用规则" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' '-s 10.99.0.0/24 -j ACCEPT -m comment --comment other-app:keep' >>"$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" uninstall
  [ "$status" -eq 0 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 1 ]
  grep -q 'other-app:keep' "$MOCK_STATE/iptables.rules"
  [ ! -e "$MOCK_STATE/ipset/geo-link-check-reserved" ]
  [ ! -e "$MOCK_STATE/ipset/geo-link-check-control-allow" ]
}

@test "07 nftables uninstall 只删 geo_link_check 表与专用文件" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" uninstall
  [ "$status" -eq 0 ]
  grep -q '^delete table inet geo_link_check' "$MOCK_STATE/nft.calls"
  [ ! -e "$MOCK_STATE/control.nft" ]
}

@test "08 动态刷新成功：ipset swap 原子发布（静态+动态条目）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'db.example.com 192.0.2.10 192.0.2.11' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"

  run "$REFRESH_SCRIPT" refresh
  [ "$status" -eq 0 ]
  grep -qx '10.1.0.0/24,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -qx '192.0.2.10/32,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -qx '192.0.2.11/32,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -q '^swap geo-allow-tmp\.' "$MOCK_STATE/ipset.calls"
  [ -z "$(ls "$MOCK_STATE/ipset/" | grep 'geo-allow-tmp\.' || true)" ]
  grep -q '^ok ' "$MOCK_STATE/status/control-refresh.status"
}

@test "09 动态解析越出 APPROVED_CIDR：整次刷新失败并保留上一版集合" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'db.example.com 192.0.2.10 203.0.113.99' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"

  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"不在批准 CIDR"* ]]
  if [ -f "$MOCK_STATE/ipset.calls" ]; then
    ! grep -q '^swap ' "$MOCK_STATE/ipset.calls"
  fi
  # 主集合未被替换（首行类型 + 唯一静态条目）
  [ "$(wc -l <"$MOCK_STATE/ipset/geo-link-check-control-allow")" -eq 2 ]
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "10 无 A 记录或解析失败：拒绝发布并保留旧集合" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"

  # 无 A 记录（映射行无 IP）
  printf '%s\n' 'db.example.com' >"$MOCK_GETENT_MAP"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"无 A 记录"* ]]

  # 解析失败（fail 行）
  printf '%s\n' 'db.example.com fail' >"$MOCK_GETENT_MAP"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"解析失败"* ]]

  if [ -f "$MOCK_STATE/ipset.calls" ]; then
    ! grep -q '^swap ' "$MOCK_STATE/ipset.calls"
  fi
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "11 部分失败不发布半套集合（临时集合清理）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'db.example.com 192.0.2.10' 'bad.example.com fail' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 a' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  printf '%s\n' 'tcp bad.example.com 6379 192.0.2.0/24 b' >>"$LINK_CHECK_CONTROL_SOURCES_FILE"

  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"解析失败"* ]]
  [ -z "$(ls "$MOCK_STATE/ipset/" | grep 'geo-allow-tmp\.' || true)" ]
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "12 nftables 刷新：单事务替换，失败保留旧集合" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  grep -q '10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"

  printf '%s\n' 'db.example.com 192.0.2.10' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -eq 0 ]
  grep -q '192.0.2.10/32 . 5432' "$MOCK_STATE/control.nft"
  grep -q '10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"

  # 事务加载失败 → 旧集合保留，状态文件标记失败
  export MOCK_NFT_FAIL="1"
  printf '%s\n' 'db.example.com 192.0.2.11' >"$MOCK_GETENT_MAP"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"事务加载失败"* ]]
  grep -q '192.0.2.10/32 . 5432' "$MOCK_STATE/control.nft"
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
  unset MOCK_NFT_FAIL
}

@test "13 输入契约：拒绝全网 CIDR、端口范围、非法 proto 与错误权限" {
  write_allow "tcp 0.0.0.0/0 5432 bad-net"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]

  write_allow "tcp 10.1.0.0/24 5432:5433 bad-range"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]

  write_allow "udp 10.1.0.0/24 53 bad-proto"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]

  # 权限：组/其他可写拒绝，0600 通过
  write_allow "tcp 10.1.0.0/24 5432 pg"
  chmod 0666 "$LINK_CHECK_CONTROL_ALLOW_FILE"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  chmod 0600 "$LINK_CHECK_CONTROL_ALLOW_FILE"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]

  # 未设置 backend
  unset LINK_CHECK_FIREWALL_BACKEND
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"LINK_CHECK_FIREWALL_BACKEND"* ]]
}

@test "14 systemd 单元与 timer 契约" {
  local d="$BATS_TEST_DIRNAME/.."
  grep -q '^After=docker.service network-online.target' "$d/link-check-egress.service"
  grep -q '^Requires=docker.service' "$d/link-check-egress.service"
  grep -q '^TimeoutStartSec=180' "$d/link-check-egress.service"
  grep -q 'ExecStart=/usr/local/sbin/iptables.sh install' "$d/link-check-egress.service"
  grep -q 'ExecStartPost=/usr/local/sbin/iptables.sh check' "$d/link-check-egress.service"
  grep -q 'ExecStop=/usr/local/sbin/iptables.sh uninstall' "$d/link-check-egress.service"
  grep -q 'EnvironmentFile=-/etc/link-check-proxy/firewall.env' "$d/link-check-egress.service"
  grep -q '^After=link-check-egress.service network-online.target' "$d/link-check-control-refresh.service"
  grep -q 'refresh-control-allow.sh refresh' "$d/link-check-control-refresh.service"
  grep -q '^OnCalendar=' "$d/link-check-control-refresh.timer"
  grep -q 'Unit=link-check-control-refresh.service' "$d/link-check-control-refresh.timer"
  grep -q '发布门禁' "$d/link-check-control-refresh.timer"
  grep -q '发布门禁' "$d/link-check-control-refresh.service"
}

@test "15 nftables.nft：reserved 集合、priority、无 DOCKER-USER、显式 4750" {
  local nft="$BATS_TEST_DIRNAME/../nftables.nft"
  local cidr
  for cidr in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 \
              169.254.169.254/32 172.16.0.0/12 192.0.2.0/24 192.168.0.0/16 \
              198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 \
              240.0.0.0/4 255.255.255.255/32; do
    if ! grep -q "$cidr" "$nft"; then
      echo "nftables.nft 缺少 reserved 条目 $cidr" >&2
      return 1
    fi
  done
  grep -q 'table inet geo_link_check' "$nft"
  grep -q 'type filter hook forward priority -1' "$nft"
  grep -q 'ip saddr 172.30.250.2 ip daddr 172.30.250.3 tcp dport 4750' "$nft"
  grep -q 'ip saddr 172.30.249.2' "$nft"
  grep -q 'ip saddr 172.30.251.3 tcp dport 80 ip daddr != @geo_reserved' "$nft"
  grep -q 'ip saddr 172.30.251.3 tcp dport 443 ip daddr != @geo_reserved' "$nft"
  grep -q 'ip daddr . tcp dport @geo_control_allow' "$nft"
  # 规则正文（去掉 # 注释行）不得引用 DOCKER-USER
  if grep -v '^#' "$nft" | grep -q 'DOCKER-USER'; then
    echo "nftables.nft 规则正文不得引用 DOCKER-USER" >&2
    return 1
  fi
}

@test "16 iptables 规则内容与顺序（established/allow 先于 deny）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  local r="$MOCK_STATE/iptables.rules" c1 c2
  grep -q -- '-s 172.30.250.2 -d 172.30.250.3 -p tcp --dport 4750' "$r"
  c1=$(grep -n 'geo-link-check:client-established' "$r" | cut -d: -f1)
  c2=$(grep -n 'geo-link-check:client-deny' "$r" | cut -d: -f1)
  [ "$c1" -lt "$c2" ]
  c1=$(grep -n 'geo-link-check:control-allow' "$r" | cut -d: -f1)
  c2=$(grep -n 'geo-link-check:control-deny' "$r" | cut -d: -f1)
  [ "$c1" -lt "$c2" ]
  c1=$(grep -n 'geo-link-check:egress-https' "$r" | cut -d: -f1)
  c2=$(grep -n 'geo-link-check:egress-deny' "$r" | cut -d: -f1)
  [ "$c1" -lt "$c2" ]
  grep -q -- '-s 172.30.251.3 -p tcp --dport 80 -m set ! --match-set geo-link-check-reserved dst' "$r"
  grep -q -- '-s 172.30.251.3 -p tcp --dport 443 -m set ! --match-set geo-link-check-reserved dst' "$r"

  local cidr
  for cidr in 169.254.169.254/32 240.0.0.0/4 224.0.0.0/4 198.18.0.0/15 100.64.0.0/10 0.0.0.0/8; do
    if ! grep -qx "$cidr" "$MOCK_STATE/ipset/geo-link-check-reserved"; then
      echo "reserved ipset 缺少 $cidr" >&2
      return 1
    fi
  done
}

@test "17 nftables check 发现缺失（表/链/集合）" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
  export MOCK_NFT_DUMP="table inet geo_link_check { }"
  run "$IPTABLES_SCRIPT" check
  [ "$status" -ne 0 ]
  [[ "$output" == *"缺失"* ]]
  unset MOCK_NFT_DUMP
}

@test "18 预检：固定容器 IP 缺失、子网不符或网络不存在时拒绝安装" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # 缺 proxy 固定 IP（172.30.250.3）
  export MOCK_DOCKER_IPS="link-check-control=172.30.249.2/29;link-check-client=172.30.250.2/29;link-check-egress=172.30.251.3/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"未发现预期固定 IP"* ]]

  # 子网与 Compose 不符
  export MOCK_DOCKER_IPS="link-check-control=172.30.249.2/29;link-check-client=172.30.250.2/29 172.30.250.3/29;link-check-egress=172.30.251.3/29"
  export MOCK_DOCKER_SUBNETS="link-check-control=172.30.249.0/29;link-check-client=10.9.9.0/24;link-check-egress=172.30.251.0/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"实际子网"* ]]

  # 网络不存在
  export MOCK_DOCKER_SUBNETS="link-check-control=172.30.249.0/29;link-check-client=172.30.250.0/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"不存在"* ]]
}

@test "19 无动态源文件时 refresh 仅发布静态条目" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  rm -f "$LINK_CHECK_CONTROL_SOURCES_FILE"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -eq 0 ]
  grep -qx '10.1.0.0/24,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -q '^ok ' "$MOCK_STATE/status/control-refresh.status"
}

@test "20 动态源文件输入契约：拒绝全网 APPROVED_CIDR" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'tcp db.example.com 5432 0.0.0.0/0 bad' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"0.0.0.0/0"* ]]
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "21 nftables install 预编译检查失败：拒绝安装且不加载任何规则" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  export MOCK_NFT_FAIL_CF="1"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"编译检查失败"* ]]
  # 预编译调用发生，但没有任何 `-f` 真实加载，也未留下已安装标记
  [ "$(grep -c -- '^-c -f ' "$MOCK_STATE/nft.calls")" -ge 1 ]
  [ "$(grep -c -- '^-f ' "$MOCK_STATE/nft.calls")" -eq 0 ]
  [ ! -e "$MOCK_STATE/nft.table_installed" ]
  unset MOCK_NFT_FAIL_CF
}

@test "22 nftables 半装状态（表在但链/集合缺失）：install 全量加载" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  export MOCK_NFT_INSTALLED="1"
  export MOCK_NFT_DUMP="table inet geo_link_check { }"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 齐备检查发现链缺失 → 走全量加载规则集，而非仅重载集合
  [ "$(grep -c -- "^-f $LINK_CHECK_NFT_RULESET" "$MOCK_STATE/nft.calls")" -eq 1 ]
  [ "$(grep -c -- "^-f $MOCK_STATE/control.nft" "$MOCK_STATE/nft.calls")" -eq 0 ]
  [ -e "$MOCK_STATE/nft.table_installed" ]
  unset MOCK_NFT_INSTALLED
  unset MOCK_NFT_DUMP
}

@test "23 nftables refresh 前置确认：表/链缺失（未安装）时拒绝刷新" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 模拟卸载后状态：表已删除（marker 移除）
  rm -f "$MOCK_STATE/nft.table_installed"
  printf '%s\n' 'db.example.com 192.0.2.10' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"拒绝刷新"* ]]
  # 前置确认失败发生在任何预编译/加载之前：不新增 -f/-c -f 调用
  [ "$(grep -c -- '^-f ' "$MOCK_STATE/nft.calls")" -eq 1 ]
  [ "$(grep -c -- '^-c -f ' "$MOCK_STATE/nft.calls")" -eq 1 ]
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "24 nftables refresh 预编译检查失败：保留旧集合并标记失败" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'db.example.com 192.0.2.10' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  export MOCK_NFT_FAIL_CF="1"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"编译检查失败"* ]]
  # 旧集合文件保持 install 时的静态条目，未被替换；临时文件已清理
  grep -q '10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"
  ! grep -q '192.0.2.10/32' "$MOCK_STATE/control.nft"
  [ "$(grep -c -- '^-f ' "$MOCK_STATE/nft.calls")" -eq 1 ]
  # 状态目录除失败状态文件外无残留（临时集合文件已清理）
  [ -z "$(ls "$MOCK_STATE/status/" | grep -v '^control-refresh.status$' || true)" ]
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
  unset MOCK_NFT_FAIL_CF
}

@test "25 网络名带 Compose 项目前缀时 install 成功（network ls 解析实际名）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # docker compose 默认给网络加项目名前缀：network ls 返回带前缀实际名，
  # 子网/固定 IP 数据同样按实际名 key（若脚本仍按逻辑名 inspect 将查不到）
  export MOCK_DOCKER_NETWORK_NAMES="geo-platform-backend_link-check-control;geo-platform-backend_link-check-client;geo-platform-backend_link-check-egress"
  export MOCK_DOCKER_SUBNETS="geo-platform-backend_link-check-control=172.30.249.0/29;geo-platform-backend_link-check-client=172.30.250.0/29;geo-platform-backend_link-check-egress=172.30.251.0/29"
  export MOCK_DOCKER_IPS="geo-platform-backend_link-check-control=172.30.249.2/29;geo-platform-backend_link-check-client=172.30.250.2/29 172.30.250.3/29;geo-platform-backend_link-check-egress=172.30.251.3/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 子网/IP 预检必须按解析后的实际名命中
  grep -q '^network ls --format' "$MOCK_STATE/docker.calls"
  grep -q '^network inspect geo-platform-backend_link-check-control --format' "$MOCK_STATE/docker.calls"
  grep -q '^network inspect geo-platform-backend_link-check-client --format' "$MOCK_STATE/docker.calls"
  grep -q '^network inspect geo-platform-backend_link-check-egress --format' "$MOCK_STATE/docker.calls"
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
}

@test "26 network ls 无匹配名时拒绝安装并提示前缀与不存在" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # 模拟 Compose 只建了两张网络（egress 未建）：control/client 解析并校验通过，
  # egress 在 network ls 无匹配 → 拒绝安装并给出前缀提示
  export MOCK_DOCKER_NETWORK_NAMES="geo-platform-backend_link-check-control;geo-platform-backend_link-check-client"
  export MOCK_DOCKER_SUBNETS="geo-platform-backend_link-check-control=172.30.249.0/29;geo-platform-backend_link-check-client=172.30.250.0/29"
  export MOCK_DOCKER_IPS="geo-platform-backend_link-check-control=172.30.249.2/29;geo-platform-backend_link-check-client=172.30.250.2/29 172.30.250.3/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"link-check-egress"* && "$output" == *"不存在"* ]]
  # 错误消息给出前缀提示，便于运维按 docker network ls 核对实际名
  [[ "$output" == *"前缀"* ]]
}

@test "27 未设置 LINK_CHECK_WAIT_IP_SECONDS 时 install 成功（默认 90s）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # setup 显式导出了 0；此处 unset 模拟真实主机未配置该变量（脚本在 set -u 下
  # 不得因未定义变量失败，默认 90s；固定 IP 已就位时立即通过）
  unset LINK_CHECK_WAIT_IP_SECONDS
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
}

# 模拟 ipset 命令缺失（Ubuntu 24.04 默认未装 ipset 包）：把其余 mock 复制到
# 隔离目录，并从 PATH 整体替换掉原 mocks 目录（bats 容器内无真实 ipset 二进制，
# 见 task-11 说明；若只前置追加，原 mocks 目录里的 ipset mock 仍会被找到）
path_without_ipset() {
  local dir="$MOCK_STATE/mocks-no-ipset" m rest
  mkdir -p "$dir"
  for m in docker getent iptables nft; do
    cp "$BATS_TEST_DIRNAME/mocks/$m" "$dir/"
  done
  rest="${PATH#"$BATS_TEST_DIRNAME/mocks:"}"
  export PATH="$dir:$rest"
}

@test "28 iptables 后端缺少 ipset 命令时 install 明确失败并提示安装" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  path_without_ipset
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  # 错误必须明确到"需要 ipset 包并给出安装命令"（真实主机验收：静默失败无法定位）
  [[ "$output" == *"iptables 后端需要 ipset"* && "$output" == *"apt-get install ipset"* ]]
}

@test "29 nftables 后端不依赖 ipset：命令缺失时 install 仍成功" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  path_without_ipset
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ -e "$MOCK_STATE/nft.table_installed" ]
}

@test "30 refresh iptables 后端缺少 ipset 命令时明确失败并提示安装" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  path_without_ipset
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -ne 0 ]
  [[ "$output" == *"iptables 后端需要 ipset"* && "$output" == *"apt-get install ipset"* ]]
  # 失败状态写入，健康检查/告警可见
  grep -q '^fail ' "$MOCK_STATE/status/control-refresh.status"
}

@test "31 refresh 临时 ipset 集合名（含 PID）长度不超过 31 字符" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  printf '%s\n' 'db.example.com 192.0.2.10' >"$MOCK_GETENT_MAP"
  printf '%s\n' 'tcp db.example.com 5432 192.0.2.0/24 pg-dynamic' >"$LINK_CHECK_CONTROL_SOURCES_FILE"
  run "$REFRESH_SCRIPT" refresh
  [ "$status" -eq 0 ]
  # 真实 ipset 集合名上限 31 字符（v7.19 超长报 Syntax error，mock 不校验故 30/30
  # 未暴露）；从 swap 调用记录提取实际临时名（含 PID）断言长度
  local tmp
  tmp=$(grep '^swap ' "$MOCK_STATE/ipset.calls" | awk '{print $2}' | head -1)
  [ -n "$tmp" ]
  [ "${#tmp}" -le 31 ]
}
