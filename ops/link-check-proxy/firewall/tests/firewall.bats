#!/usr/bin/env bats
#
# GEO 作品引用链接验活受控代理 —— 宿主机 egress 防火墙 mock 测试
#
# 运行方式（锁定镜像，见 task-11-report）：
#   docker run --rm -v <repo-root>:/repo:ro -w /repo \
#     bats/bats@<digest> /repo/ops/link-check-proxy/firewall/tests/firewall.bats
#
# 覆盖（计划 Task 11 Step 2）：
#   * IP/网段与仓库根 docker-compose.yml 一致
#   * 重复 install 不叠加；check 能发现缺失；uninstall 只删专用链/表
#   * 两个 backend 不能同时启用
#   * 动态解析越出批准 CIDR / 无 A 记录 / 部分失败时不发布半套集合
#   * 动态刷新成功后 ipset swap / nftables 单事务原子发布
#   * 输入契约（全网 CIDR、端口范围、非法 proto、文件权限）与 systemd 单元契约
#   * 安装拓扑拆分（Worker 端点可尚未出现、Proxy 端点必须就位）
#   * 就绪契约（check-and-mark-ready 原子写入 / check-ready 严格校验 /
#     clear-ready 只清 marker / Worker 端点存在时拒绝 uninstall）
#   * 部署前实时复核门禁（审核 P0 第六轮：Jenkins 门禁 start 复核单元 →
#     check-ready；marker 就绪后漂移且不执行手动命令时真实门禁必须拒绝）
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
  # 就绪契约（Task 1）：marker 与 boot ID 文件都落在 mock 状态目录，boot ID 固定
  # 为 boot-a（脚本写入/校验就绪文件时按 LINK_CHECK_BOOT_ID_FILE 读取）
  export LINK_CHECK_FIREWALL_READY_FILE="$MOCK_STATE/firewall.ready"
  export LINK_CHECK_BOOT_ID_FILE="$MOCK_STATE/boot_id"
  printf '%s\n' 'boot-a' >"$LINK_CHECK_BOOT_ID_FILE"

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

# 设计 §4.2 的合法就绪契约行（boot-a 与 setup 的 LINK_CHECK_BOOT_ID_FILE 一致）
valid_ready_contract_lines() {
  cat <<'EOF'
contract_version=1
boot_id=boot-a
backend=iptables
control_subnet=172.30.249.0/29
control_worker_ip=172.30.249.2
client_subnet=172.30.250.0/29
client_worker_ip=172.30.250.2
client_proxy_ip=172.30.250.3
egress_subnet=172.30.251.0/29
egress_proxy_ip=172.30.251.3
proxy_port=4750
EOF
}

# 手工写入就绪契约（模拟 root 写入后的常规权限 0644；bats 容器内为 root）
write_ready_manual() {
  : >"$LINK_CHECK_FIREWALL_READY_FILE"
  local line
  for line in "$@"; do
    printf '%s\n' "$line" >>"$LINK_CHECK_FIREWALL_READY_FILE"
  done
  chmod 0644 "$LINK_CHECK_FIREWALL_READY_FILE"
}

@test "01 常量与 Compose 一致（网段与固定 IP）" {
  run "$IPTABLES_SCRIPT" show-constants
  [ "$status" -eq 0 ]
  [[ "$output" == *"control_subnet=172.30.249.0/29 control_worker_ip=172.30.249.2"* ]]
  [[ "$output" == *"client_subnet=172.30.250.0/29 client_worker_ip=172.30.250.2 client_proxy_ip=172.30.250.3"* ]]
  [[ "$output" == *"egress_subnet=172.30.251.0/29 egress_proxy_ip=172.30.251.3 proxy_port=4750"* ]]

  compose="$BATS_TEST_DIRNAME/../../../../docker-compose.yml"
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
  # Task 1 + 审核 P0：本项目规则以有序块逆序 -I DOCKER-USER 1 插入链首
  [ "$(grep -c '^-I DOCKER-USER 1 ' "$MOCK_STATE/iptables.calls")" -eq 12 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]

  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 块首完整有序时 install 为 no-op，不重复插入
  [ "$(grep -c '^-I DOCKER-USER 1 ' "$MOCK_STATE/iptables.calls")" -eq 12 ]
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
  # Task 1 卸载保护：先模拟专用 Worker 已停止并移除（端点消失），uninstall 才允许执行
  export MOCK_DOCKER_IPS="link-check-client=172.30.250.3/29;link-check-egress=172.30.251.3/29"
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
  # Task 1 卸载保护：先模拟专用 Worker 端点消失，uninstall 才允许执行
  export MOCK_DOCKER_IPS="link-check-client=172.30.250.3/29;link-check-egress=172.30.251.3/29"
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
  grep -q 'ExecStartPost=/usr/local/sbin/iptables.sh check-and-mark-ready' "$d/link-check-egress.service"
  grep -q 'ExecReload=/usr/local/sbin/iptables.sh install' "$d/link-check-egress.service"
  grep -q 'ExecReload=/usr/local/sbin/iptables.sh check-and-mark-ready' "$d/link-check-egress.service"
  grep -q 'ExecStop=/usr/local/sbin/iptables.sh clear-ready' "$d/link-check-egress.service"
  # stop/restart 不得隐式卸载内核规则（Task 2：卸载必须先移除 Worker 再显式 uninstall）
  ! grep -q 'ExecStop=.*/iptables.sh uninstall' "$d/link-check-egress.service"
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

# ────────────────────────────────────────────────────────────────────────────
# Task 1：安装拓扑拆分（Proxy 就位即可 install，Worker 可尚未创建）
# ────────────────────────────────────────────────────────────────────────────

@test "32 install 允许 Worker 端点尚未出现（首次 bootstrap）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # 只有 client/egress 两张网络与两个 Proxy 固定 IP（.250.3/.251.3）；
  # control 网络尚未创建、Worker IP 尚未分配，首次 bootstrap 应允许安装
  export MOCK_DOCKER_IPS="link-check-client=172.30.250.3/29;link-check-egress=172.30.251.3/29"
  export MOCK_DOCKER_NETWORK_NAMES="link-check-client;link-check-egress"
  export MOCK_DOCKER_SUBNETS="link-check-client=172.30.250.0/29;link-check-egress=172.30.251.0/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
}

@test "33 install 仍拒绝 Proxy 端点缺失" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # client 网络只有 Worker IP 172.30.250.2，缺 Proxy 固定 IP 172.30.250.3
  export MOCK_DOCKER_IPS="link-check-control=172.30.249.2/29;link-check-client=172.30.250.2/29;link-check-egress=172.30.251.3/29"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -ne 0 ]
  [[ "$output" == *"172.30.250.3"* ]]
}

# ────────────────────────────────────────────────────────────────────────────
# Task 1：就绪契约生命周期
# ────────────────────────────────────────────────────────────────────────────

@test "34 ready 契约绑定当前 boot ID 和拓扑" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  grep -qx 'contract_version=1' "$LINK_CHECK_FIREWALL_READY_FILE"
  grep -qx 'boot_id=boot-a' "$LINK_CHECK_FIREWALL_READY_FILE"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -eq 0 ]
  # 旧 boot ID：新内核启动后旧就绪契约必须失效
  printf '%s\n' 'boot-b' >"$LINK_CHECK_BOOT_ID_FILE"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"boot_id"* ]]
}

@test "35 Worker 固定 IP 端点存在时拒绝 uninstall（规则与就绪文件保持）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  # 默认 mock 中 Worker 固定 IP（172.30.249.2 / 172.30.250.2）仍分配 → 拒绝卸载
  run "$IPTABLES_SCRIPT" uninstall
  [ "$status" -ne 0 ]
  [ -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  [ -s "$MOCK_STATE/iptables.rules" ]
  [[ "$output" == *"Worker"* ]]
}

@test "36 规则缺失时 check-and-mark-ready 拒绝且不写 marker" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 模拟漂移：删除一条专用规则后不得写入就绪契约
  sed -i '/geo-link-check:client-proxy/d' "$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -ne 0 ]
  [ ! -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
}

@test "37 clear-ready 只删除就绪文件不修改规则" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  [ -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  run "$IPTABLES_SCRIPT" clear-ready
  [ "$status" -eq 0 ]
  [ ! -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
}

# ────────────────────────────────────────────────────────────────────────────
# Task 1：check-ready 严格拒绝（未知/重复/缺失字段、backend/version/拓扑、
# 权限、非普通文件、非 root owner）
# ────────────────────────────────────────────────────────────────────────────

@test "38 check-ready 拒绝未知字段" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  write_ready_manual $(valid_ready_contract_lines) "unexpected_field=1"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"unexpected_field"* ]]
}

@test "39 check-ready 拒绝重复字段" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  write_ready_manual $(valid_ready_contract_lines) "proxy_port=4750"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"重复"* && "$output" == *"proxy_port"* ]]
}

@test "40 check-ready 拒绝缺失字段" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  write_ready_manual $(valid_ready_contract_lines | grep -v '^egress_proxy_ip=')
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"缺少"* && "$output" == *"egress_proxy_ip"* ]]
}

@test "41 check-ready 拒绝错误 backend、version 与拓扑" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 错误 backend（当前契约必须与 .env 的 LINK_CHECK_FIREWALL_BACKEND 一致）
  write_ready_manual $(valid_ready_contract_lines | sed 's/^backend=iptables$/backend=nftables/')
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"backend"* ]]
  # 错误 contract version
  write_ready_manual $(valid_ready_contract_lines | sed 's/^contract_version=1$/contract_version=2/')
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"contract_version"* ]]
  # 错误固定拓扑（client 子网漂移）
  write_ready_manual $(valid_ready_contract_lines | sed 's|^client_subnet=172.30.250.0/29$|client_subnet=10.0.0.0/29|')
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"client_subnet"* ]]
}

@test "42 check-ready 拒绝组/其他可写与非普通文件" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 组/其他可写（0666）
  write_ready_manual $(valid_ready_contract_lines)
  chmod 0666 "$LINK_CHECK_FIREWALL_READY_FILE"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"组/其他可写"* ]]
  # 非普通文件（目录）
  rm -f "$LINK_CHECK_FIREWALL_READY_FILE"
  mkdir -p "$LINK_CHECK_FIREWALL_READY_FILE"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"普通文件"* ]]
}

@test "43 check-ready 拒绝非 root 所有者" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  write_ready_manual $(valid_ready_contract_lines)
  chown 12345:12345 "$LINK_CHECK_FIREWALL_READY_FILE"
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  [[ "$output" == *"root"* ]]
}

# ────────────────────────────────────────────────────────────────────────────
# 审核 P0：本项目规则必须以有序块位于 DOCKER-USER 链首——链内更靠前的泛化
# ACCEPT 会先放行受控 IP 流量，绕过 per-IP 拒绝（"已就绪但未隔离"）。
# ────────────────────────────────────────────────────────────────────────────

@test "44 链首存在泛化 ACCEPT 时 install 把本项目块插到其上方" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # 模拟服务器已有更靠前的泛化 ACCEPT（其他应用插入 DOCKER-USER 链首）
  printf '%s\n' '-j ACCEPT -m comment --comment other-app:allow-all' >"$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 本项目 12 条规则位于链首，外来 ACCEPT 被推到其后
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 13 ]
  head -1 "$MOCK_STATE/iptables.rules" | grep -q 'geo-link-check:client-established'
  tail -1 "$MOCK_STATE/iptables.rules" | grep -q 'other-app:allow-all'
  # 再次 install 仍 no-op（块首完整），外来规则不被触碰
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 13 ]
  [ "$(grep -c '^-I DOCKER-USER 1 ' "$MOCK_STATE/iptables.calls")" -eq 12 ]
}

@test "45 规则部分漂移（缺条 + 外来规则抢占链首）后重装恢复块首顺序" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 12 ]
  # 模拟漂移：删除两条本项目规则，并在链首插入外来 ACCEPT
  sed -i '/geo-link-check:client-proxy/d;/geo-link-check:control-deny/d' "$MOCK_STATE/iptables.rules"
  { printf '%s\n' '-j ACCEPT -m comment --comment other-app:new-head'; cat "$MOCK_STATE/iptables.rules"; } >"$MOCK_STATE/iptables.rules.tmp"
  mv "$MOCK_STATE/iptables.rules.tmp" "$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 重装把本项目 12 条规则整体恢复到链首（顺序与 SPECS 一致），外来规则保留在后
  [ "$(wc -l <"$MOCK_STATE/iptables.rules")" -eq 13 ]
  head -1 "$MOCK_STATE/iptables.rules" | grep -q 'geo-link-check:client-established'
  tail -1 "$MOCK_STATE/iptables.rules" | grep -q 'other-app:new-head'
  grep -q 'geo-link-check:client-proxy' "$MOCK_STATE/iptables.rules"
  grep -q 'geo-link-check:control-deny' "$MOCK_STATE/iptables.rules"
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
}

@test "46 外来规则抢占链首时 check/check-and-mark-ready 拒绝（不写 ready）" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
  # 模拟外部工具在链首插入泛化 ACCEPT（不重装）
  { printf '%s\n' '-j ACCEPT -m comment --comment other-app:allow-all'; cat "$MOCK_STATE/iptables.rules"; } >"$MOCK_STATE/iptables.rules.tmp"
  mv "$MOCK_STATE/iptables.rules.tmp" "$MOCK_STATE/iptables.rules"
  # check 必须发现链首顺序被破坏：显示已就绪但实际未隔离是不可接受的
  run "$IPTABLES_SCRIPT" check
  [ "$status" -ne 0 ]
  [[ "$output" == *"链首"* ]]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -ne 0 ]
  [ ! -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  # 修复路径：重装把本项目块恢复到链首后再写 ready
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
}

# ────────────────────────────────────────────────────────────────────────────
# 审核 P1：allow 文件删除条目后 install（systemd reload 路径）必须全量收敛
# control allow 集合，撤销旧放行（iptables：临时集 + swap；nftables：重生成）。
# ────────────────────────────────────────────────────────────────────────────

@test "47 iptables 删除 allow 条目后 install 撤销旧放行（reload 语义）" {
  write_allow "tcp 10.1.0.0/24 5432 pg" "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  # 审核 P0（第三轮）：install 必须成功退出且 EXIT trap 清理不残留临时集
  # （trap 注册时固化临时集名，避免函数返回后 set -u 触发 unbound variable）
  [ -z "$(ls "$MOCK_STATE/ipset/" | grep 'geo-allow-tmp\.' || true)" ]
  grep -qx '10.1.0.0/24,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  grep -qx '10.2.0.0/24,6379' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  # root 从 allow 文件删除 pg 条目后 reload（ExecReload=install）→ 旧放行必须撤销
  write_allow "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  grep -qx '10.2.0.0/24,6379' "$MOCK_STATE/ipset/geo-link-check-control-allow"
  if grep -qx '10.1.0.0/24,5432' "$MOCK_STATE/ipset/geo-link-check-control-allow"; then
    echo "已删除 allow 条目仍保留在 control 集合中" >&2
    return 1
  fi
  # 发布走临时集 + swap 原子替换；残留临时集已清理
  grep -q '^swap geo-allow-tmp\.' "$MOCK_STATE/ipset.calls"
  [ -z "$(ls "$MOCK_STATE/ipset/" | grep 'geo-allow-tmp\.' || true)" ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
}

@test "48 nftables 删除 allow 条目后 install 撤销旧放行（reload 语义）" {
  export LINK_CHECK_FIREWALL_BACKEND="nftables"
  write_allow "tcp 10.1.0.0/24 5432 pg" "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  grep -q '10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"
  grep -q '10.2.0.0/24 . 6379' "$MOCK_STATE/control.nft"
  # 删除 pg 条目后重装：集合文件整体重定义，旧条目消失
  write_allow "tcp 10.2.0.0/24 6379 redis"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  grep -q '10.2.0.0/24 . 6379' "$MOCK_STATE/control.nft"
  if grep -q '10.1.0.0/24 . 5432' "$MOCK_STATE/control.nft"; then
    echo "已删除 allow 条目仍保留在 control 集合中" >&2
    return 1
  fi
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
}

# ────────────────────────────────────────────────────────────────────────────
# 审核 P0（第四轮）：marker 已就绪后链首再次被外来规则抢占——旧 marker 不得
# 存续（Jenkins check-ready 与 Worker preflight 只读解析 marker，无法实时查
# 规则），check-and-mark-ready 必须先撤销旧 marker 再校验，失败即无 marker。
# ────────────────────────────────────────────────────────────────────────────

@test "49 已 ready 后链首被抢占：check-and-mark-ready 撤销旧 marker，check-ready 拒绝" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -eq 0 ]
  # 外部工具在 marker 就绪之后再次抢占链首（插入泛化 ACCEPT，不重装）
  { printf '%s\n' '-j ACCEPT -m comment --comment other-app:allow-all'; cat "$MOCK_STATE/iptables.rules"; } >"$MOCK_STATE/iptables.rules.tmp"
  mv "$MOCK_STATE/iptables.rules.tmp" "$MOCK_STATE/iptables.rules"
  # root 实时校验失败：旧 marker 必须被撤销（不得让 Jenkins/Worker 继续放行）
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -ne 0 ]
  [ ! -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  # Jenkins 只读门禁与 Worker preflight 只读解析 marker → 必须拒绝
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  # 修复路径：root 重装把本块恢复到链首后重新签发 marker
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -eq 0 ]
}

# ────────────────────────────────────────────────────────────────────────────
# 审核 P0（第六轮）：测试 49 只证明 root 主动执行 check-and-mark-ready 会撤销
# 漂移后的旧 marker；真实 Jenkins 门禁从不手动执行该命令，marker 在两次 root
# 复核之间过期。本轮把门禁闭环为「egress 单元 active → systemctl start
# link-check-firewall-reverify.service（root：清 marker → 实时检查实际规则 →
# 通过才重签，见 link-check-firewall-reverify.service）→ check-ready」；部署
# 账号（无 sudo）经 polkit 白名单只能 start 该单元。mock systemctl 按真实
# 单发单元语义读取单元文件 ExecStart 执行——测试 50 用与 Jenkinsfile 相同的
# 门禁序列证明：marker 就绪后漂移、不执行任何手动命令，按真实门禁启动必须拒绝。
# ────────────────────────────────────────────────────────────────────────────

# 与 Jenkinsfile / Jenkinsfile.prod 防火墙门禁相同的序列；任一失败即整体非零
# （Jenkins 任一检查失败立即 exit 1，不停止任何后台服务、不启动专用 Worker）
jenkins_deploy_gate() {
  if ! systemctl is-active --quiet link-check-egress.service; then
    return 1
  fi
  if ! systemctl start link-check-firewall-reverify.service; then
    return 2
  fi
  LINK_CHECK_FIREWALL_BACKEND=iptables "$IPTABLES_SCRIPT" check-ready
}

@test "50 已 ready 后链首被抢占：真实 Jenkins 门禁（start 复核单元→check-ready）拒绝启动 Worker" {
  write_allow "tcp 10.1.0.0/24 5432 pg"
  # mock systemctl 从仓库单元文件读取 ExecStart（等价于真实 systemd 单发单元）
  export SYSTEMCTL_UNIT_DIR="$BATS_TEST_DIRNAME/.."
  # egress 单元 active（root 已 enable --now；mock 用状态文件 seed）
  mkdir -p "$MOCK_STATE/systemctl"
  : >"$MOCK_STATE/systemctl/link-check-egress.service.active"
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run "$IPTABLES_SCRIPT" check-and-mark-ready
  [ "$status" -eq 0 ]
  # 漂移前：真实门禁序列通过（复核单元执行实时校验并重签 → check-ready 0）
  run jenkins_deploy_gate
  [ "$status" -eq 0 ]
  [ -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  # 外部工具在 marker 就绪之后再次抢占链首（插入泛化 ACCEPT，不重装、不手动
  # 执行任何 root 复核命令）——下一次部署按真实 Jenkins 门禁启动必须拒绝
  { printf '%s\n' '-j ACCEPT -m comment --comment other-app:allow-all'; cat "$MOCK_STATE/iptables.rules"; } >"$MOCK_STATE/iptables.rules.tmp"
  mv "$MOCK_STATE/iptables.rules.tmp" "$MOCK_STATE/iptables.rules"
  # egress 单元仍 active、旧 marker 仍存在——但门禁第一步 start 复核单元即
  # 以 root 撤销 marker 并失败，部署整体拒绝（Worker 不会启动）
  run jenkins_deploy_gate
  [ "$status" -ne 0 ]
  [ ! -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
  run "$IPTABLES_SCRIPT" check-ready
  [ "$status" -ne 0 ]
  # 修复路径（root）：重装把本块恢复到链首；随后真实门禁恢复通过
  run "$IPTABLES_SCRIPT" install
  [ "$status" -eq 0 ]
  run jenkins_deploy_gate
  [ "$status" -eq 0 ]
  [ -e "$LINK_CHECK_FIREWALL_READY_FILE" ]
}

@test "51 部署前复核单元与 polkit 白名单契约（只复核重签、不装规则、每次 start 都重跑）" {
  local d="$BATS_TEST_DIRNAME/.."
  local unit="$d/link-check-firewall-reverify.service"
  local pol="$d/50-link-check-firewall-gate.rules"
  # 单元动作固定为原子复核+重签：Type=oneshot、读 root 环境文件、ExecStart
  # 只允许 check-and-mark-ready（绝不 install/uninstall 等规则修改动作）
  grep -q '^Type=oneshot' "$unit"
  grep -q '^EnvironmentFile=-/etc/link-check-proxy/firewall.env' "$unit"
  grep -q 'ExecStart=/usr/local/sbin/iptables.sh check-and-mark-ready' "$unit"
  # 不设 RemainAfterExit：每次 systemctl start 都必须重新执行 ExecStart，
  # 已成功的旧状态不得吞掉下一次部署触发（只匹配配置行，注释不参与）
  if grep -q '^RemainAfterExit' "$unit"; then
    echo "复核单元不得 RemainAfterExit：每次 start 都必须重新复核" >&2
    return 1
  fi
  # 无 [Install]：不可 enable，不随开机自启（开机安装与首次标记归 egress 单元）
  if grep -q '^\[Install\]' "$unit"; then
    echo "复核单元不得 enable：主机启动的安装与首次标记由 egress 单元完成" >&2
    return 1
  fi
  if grep -q 'ExecStart=.*iptables.sh \(install\|uninstall\|clear-ready\)' "$unit"; then
    echo "复核单元 ExecStart 只能是 check-and-mark-ready，不得修改规则" >&2
    return 1
  fi
  # polkit 白名单：manage-units 动作、verb=start、单元精确匹配、限定部署组；
  # 白名单之外（含其他单元与规则命令）由 polkit 默认拒绝
  grep -q 'org.freedesktop.systemd1.manage-units' "$pol"
  grep -q '"verb") === "start"' "$pol"
  grep -q '"unit") === "link-check-firewall-reverify.service"' "$pol"
  grep -q 'link-check-firewall-gate' "$pol"
  grep -q 'polkit.Result.YES' "$pol"
}
