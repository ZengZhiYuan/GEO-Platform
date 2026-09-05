#!/usr/bin/env bash
#
# GEO 作品引用链接验活受控代理 —— 受控验收 smoke（设计 §15 / 计划 Task 12）
#
# 运行位置：授权 Linux 生产机（docker-compose.yml 项目目录）；不在容器内运行，
# 不会被复制进最终镜像（镜像只 COPY 编译产物）。
#
# 安全性契约：
#   * 默认不发起任何公网请求：未提供任何 SMOKE_*_URL 时只打印用法并退出 0；
#   * 公网 HTTP/HTTPS/慢流/多跳/私网重定向/IPv6-only URL 必须由操作者显式提供
#     （自有、可审计的测试端点，不以第三方公共服务作为验收证据）；
#   * 签名/端口/私网拒绝等路径使用 RFC 5737 文档地址，代理在拨号前拒绝，
#     不产生出站流量；
#   * 只输出场景、状态码、耗时与低基数原因；不输出签名、secret、
#     deadline 头或完整 URL（含 query）。
#
# 用法：
#   SMOKE_HTTP_URL=http://... SMOKE_HTTPS_URL=https://... \
#   SMOKE_SLOW_URL=... SMOKE_MULTIHOP_URL=... \
#   SMOKE_PRIVATE_REDIRECT_URL=... SMOKE_IPV6_ONLY_URL=... \
#   ops/link-check-proxy/scripts/smoke.sh [--with-firewall] [--restart-cycle]
#
# 环境变量（均可覆盖）：
#   SMOKE_HTTP_URL / SMOKE_HTTPS_URL / SMOKE_SLOW_URL / SMOKE_MULTIHOP_URL /
#   SMOKE_PRIVATE_REDIRECT_URL / SMOKE_IPV6_ONLY_URL
#       操作者自有的公网测试端点（默认无；缺失的 URL 场景自动跳过）
#   SMOKE_PROXY_URL        代理地址（默认 http://link-check-proxy:4750）
#   SMOKE_DEADLINE_KEYS    容器内密钥文件路径
#                          （默认 /run/secrets/link_check_deadline_keys）
#   SMOKE_COMPOSE_ARGS     compose 参数（默认空：代理与专用 Worker 已内置在
#                          docker-compose.yml，直接使用单文件）
#   LINK_CHECK_FIREWALL_BACKEND  iptables | nftables（--with-firewall 时必填）
#   LINK_CHECK_CONTROL_ALLOW_FILE  control allow 文件路径
#                                  （默认 /etc/link-check-proxy/link-check-control.allow）
#
# 选项：
#   --with-firewall   附加宿主机防火墙场景（Worker 绕过、端口拒绝、规则存在性）；
#                     需要 root 权限，规则由 ops/link-check-proxy/firewall/iptables.sh 安装。
#   --restart-cycle   附加代理停止/重启周期（会短暂停止代理容器，选维护窗口执行）。
#
# 退出码：0 = 全部通过（含全部跳过）；1 = 存在失败场景；2 = 前置条件不满足。

set -euo pipefail

PROXY_URL="${SMOKE_PROXY_URL:-http://link-check-proxy:4750}"
DEADLINE_KEYS="${SMOKE_DEADLINE_KEYS:-/run/secrets/link_check_deadline_keys}"
COMPOSE_ARGS_STR="${SMOKE_COMPOSE_ARGS:-}"
read -r -a COMPOSE_ARGS <<<"${COMPOSE_ARGS_STR}"
CONTROL_ALLOW_FILE="${LINK_CHECK_CONTROL_ALLOW_FILE:-/etc/link-check-proxy/link-check-control.allow}"
WITH_FIREWALL=0
RESTART_CYCLE=0

PASSED=0
FAILED=0
SKIPPED=0

info()  { printf '%s\n' "  * $*"; }
warn()  { printf '%s\n' "  ! $*"; }
fail()  { printf '%s\n' "  X $*"; }

report() { # report <result> <scenario> <detail>
  local result="$1" scenario="$2" detail="$3"
  case "${result}" in
    pass) PASSED=$((PASSED + 1)) ;;
    fail) FAILED=$((FAILED + 1)) ;;
    skip) SKIPPED=$((SKIPPED + 1)) ;;
  esac
  printf '[%-4s] %-34s %s\n' "${result^^}" "${scenario}" "${detail}"
}

# 仅输出 scheme://host:port，绝不输出 path / query / 签名 / secret。
# 非规范 URL（无 scheme 等）无法提取 netloc 时输出 <invalid-url>，不回退打印完整 URL。
netloc_of() {
  local m
  m="$(printf '%s' "$1" | sed -n -E 's#^([a-z][a-z0-9+.-]*://[^/]+).*#\1#p')"
  if [ -n "${m}" ]; then
    printf '%s' "${m}"
  else
    printf '<invalid-url>'
  fi
}

# expect_ipv6_fail <status> <error>：IPv6-only 目标必须「明确进入请求失败」（设计 §15）。
# 通过：连接级失败（status==0 且 error 非空）或代理返回 >= 500；
# 拒绝：2xx/3xx/4xx（含经 IPv6 旁路返回成功）一律视为假通过。
expect_ipv6_fail() {
  local status="$1" error="$2"
  if [ "${status}" = "0" ] && [ -n "${error}" ]; then
    return 0
  fi
  if [ "${status}" -ge 500 ] 2>/dev/null; then
    return 0
  fi
  return 1
}

compose_cmd() { docker compose "${COMPOSE_ARGS[@]}" "$@"; }

# timeout 是外部命令，无法执行 shell 函数（compose_cmd 经 timeout 调用会
# exit 127）；需要计时上限的调用点改用本包装，展开为可执行的 docker compose。
compose_cmd_timed() {
  local secs=$1
  shift
  timeout "$secs" docker compose "${COMPOSE_ARGS[@]}" "$@"
}

wait_proxy_healthy() {
  local i=0
  while [ "$i" -lt 24 ]; do
    if compose_cmd ps --format '{{.Service}} {{.Health}}' link-check-proxy 2>/dev/null \
        | grep -q '^link-check-proxy healthy$'; then
      return 0
    fi
    sleep 5
    i=$((i + 1))
  done
  return 1
}

# run_proxy_case <scenario> <expect> <target> <mode> [follow] <desc>
#   mode: valid | missing | forged | unknown_key | expired
#   expect: status:<期望码>（以 | 分隔多个）| conn_error | failed_request | bound | ipv6_fail
# 由 worker 容器内 python（复用生产签名模块 + httpx）执行，输出 "status|error|ms"。
run_proxy_case() {
  local scenario="$1" expect="$2" target="$3" mode="$4" follow="${5:-0}" desc="$6"
  local status error ms line

  line="$(
    compose_cmd_timed 30 exec -T worker-work-link-check python - \
      "${target}" "${mode}" "${follow}" "${DEADLINE_KEYS}" "${PROXY_URL}" <<'PY'
import sys
import time
import httpx

target, mode, follow, keys_file, proxy_url = sys.argv[1:6]
from app.geo_monitoring.services.work_link_proxy_deadline import (  # noqa: E402
    DEADLINE_HEADER_NAME,
    build_proxy_deadline_header,
    load_deadline_key_ring,
)

header = None
if mode == "valid":
    key_ring = load_deadline_key_ring(keys_file)
    header = build_proxy_deadline_header(key_ring)
elif mode == "missing":
    pass
elif mode == "forged":
    key_ring = load_deadline_key_ring(keys_file)
    header = "v1;{0};{1};9999999999999;{2}".format(
        key_ring.active_key_id, "00" * 16, "0" * 64
    )
elif mode == "unknown_key":
    header = "v1;smoke-unknown;{0};9999999999999;{1}".format(
        "11" * 16, "0" * 64
    )
elif mode == "expired":
    key_ring = load_deadline_key_ring(keys_file)
    header = build_proxy_deadline_header(
        key_ring, now_epoch_ms=int(time.time() * 1000) - 60_000
    )

headers = {}
if header:
    headers[DEADLINE_HEADER_NAME] = header
proxy = httpx.Proxy(proxy_url, headers=headers)
start = time.monotonic()
status, error = 0, ""
try:
    with httpx.Client(
        proxy=proxy,
        timeout=httpx.Timeout(12.0),
        follow_redirects=follow == "1",
        headers={"User-Agent": "geo-platform-link-check-smoke/1.0"},
    ) as client:
        resp = client.get(target)
    status = resp.status_code
except httpx.ConnectError:
    error = "conn_error"
except httpx.TimeoutException:
    error = "timeout"
except httpx.HTTPError:
    error = "http_error"
except Exception:
    error = "unexpected"
ms = int((time.monotonic() - start) * 1000)
print("{0}|{1}|{2}".format(status, error, ms))
PY
  )" || {
    # 失败已在 report 中记录；返回 0 避免 set -e 中断后续场景。
    report fail "${scenario}" "client-runner error (exit=$?)"
    return 0
  }

  status="$(printf '%s' "${line}" | cut -d'|' -f1)"
  error="$(printf '%s' "${line}" | cut -d'|' -f2)"
  ms="$(printf '%s' "${line}" | cut -d'|' -f3)"

  case "${expect}" in
    conn_error)
      if [ "${error}" = "conn_error" ]; then
        report pass "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      else
        report fail "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      fi
      ;;
    failed_request)
      # 代理停止等场景：任何形式的请求失败（无状态码或错误类）都算通过。
      if [ "${status}" = "0" ] || [ -n "${error}" ]; then
        report pass "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      else
        report fail "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      fi
      ;;
    status*)
      local wanted="${expect#status:}"
      local ok=0
      case "|${wanted}|" in
        *"|${status}|"*) ok=1 ;;
      esac
      if [ "${ok}" = "1" ] && [ -z "${error}" ]; then
        report pass "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      else
        report fail "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      fi
      ;;
    bound)
      # 慢流 / 多跳：记录状态与耗时，按设计边界断言总耗时 < 10 秒；
      # 状态码与低基数原因只记录供操作者复核。
      if [ "${ms}" -lt 10000 ] 2>/dev/null; then
        report pass "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      else
        report fail "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      fi
      ;;
    ipv6_fail)
      # IPv6-only 目标必须「明确进入请求失败」（设计 §15），禁止经 IPv6 旁路返回
      # 2xx/3xx 假通过；同时满足整次调用不超过 10 秒。
      if expect_ipv6_fail "${status}" "${error}" && [ "${ms}" -lt 10000 ] 2>/dev/null; then
        report pass "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}"
      else
        report fail "${scenario}" "target=$(netloc_of "${target}") status=${status} error=${error} ms=${ms} ${desc}（IPv6-only 必须失败，不得旁路）"
      fi
      ;;
  esac
}

# ---------------------------------------------------------------- 参数解析
for arg in "$@"; do
  case "${arg}" in
    --with-firewall) WITH_FIREWALL=1 ;;
    --restart-cycle) RESTART_CYCLE=1 ;;
    --help | -h)
      sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      warn "未知参数: ${arg}（--help 查看用法）"
      exit 2
      ;;
  esac
done

# ---------------------------------------------------------------- 前置检查
# 默认不发起任何公网请求：未提供 URL 时先打印用法并退出 0（在任何 docker
# 依赖检查之前，保证任何环境都能安全退出）。
URL_COUNT=0
for v in SMOKE_HTTP_URL SMOKE_HTTPS_URL SMOKE_SLOW_URL SMOKE_MULTIHOP_URL SMOKE_PRIVATE_REDIRECT_URL SMOKE_IPV6_ONLY_URL; do
  if [ -n "${!v:-}" ]; then
    URL_COUNT=$((URL_COUNT + 1))
  fi
done

if [ "${URL_COUNT}" -eq 0 ]; then
  printf '%s\n' "未提供任何 SMOKE_*_URL；默认不发起任何公网请求。"
  printf '%s\n' "操作者必须显式提供自有公网 HTTP / HTTPS / 慢流 / 多跳 / 私网重定向 URL："
  printf '%s\n' "  SMOKE_HTTP_URL=... SMOKE_HTTPS_URL=... SMOKE_SLOW_URL=... \\"
  printf '%s\n' "  SMOKE_MULTIHOP_URL=... SMOKE_PRIVATE_REDIRECT_URL=... SMOKE_IPV6_ONLY_URL=... \\"
  printf '%s\n' "  ops/link-check-proxy/scripts/smoke.sh [--with-firewall] [--restart-cycle]"
  exit 0
fi

if ! command -v docker >/dev/null 2>&1; then
  fail "docker 不存在；smoke 只在授权 Linux 生产机运行"
  exit 2
fi
if ! docker compose version >/dev/null 2>&1; then
  fail "docker compose 插件不存在"
  exit 2
fi

COMPOSE_VERSION="$(docker compose version --short 2>/dev/null | tr -d 'v')"
if ! printf '%s\n' "2.33.1" "${COMPOSE_VERSION}" | sort -V -C; then
  fail "Docker Compose 必须 ≥ 2.33.1（gw_priority），当前 ${COMPOSE_VERSION}"
  exit 2
fi

if [ "${WITH_FIREWALL}" = "1" ]; then
  if [ "$(id -u)" -ne 0 ]; then
    fail "--with-firewall 需要 root 权限（读取/校验 iptables/nftables）"
    exit 2
  fi
  case "${LINK_CHECK_FIREWALL_BACKEND:-}" in
    iptables | nftables) : ;;
    *)
      fail "LINK_CHECK_FIREWALL_BACKEND 必须为 iptables 或 nftables（当前: '${LINK_CHECK_FIREWALL_BACKEND:-<未设置>}'）"
      exit 2
      ;;
  esac
fi

if ! compose_cmd ps --status running -q link-check-proxy >/dev/null 2>&1; then
  fail "link-check-proxy 未在运行；请先按 README「合并 Compose 启动」拉起"
  exit 2
fi
if ! compose_cmd ps --status running -q worker-work-link-check >/dev/null 2>&1; then
  fail "worker-work-link-check 未在运行；smoke 客户端依赖专用 Worker 容器"
  exit 2
fi
if ! compose_cmd ps --format '{{.Service}} {{.Health}}' link-check-proxy 2>/dev/null | grep -q '^link-check-proxy healthy$'; then
  fail "代理未通过健康检查"
  exit 2
fi

info "Docker Compose ${COMPOSE_VERSION}（要求 ≥ 2.33.1）"
info "代理 ${PROXY_URL}；密钥文件（容器内）${DEADLINE_KEYS}"
info "公网 URL 提供 ${URL_COUNT}/6 组（缺失场景自动跳过）"

# 网段冲突预检：排除本功能专用网络本身，其余 Docker 网络不得占用三个 /29 网段。
# 专用网络名带 Compose 项目前缀（如 geo-platform-backend_link-check-client），
# 须按裸名与 *_link-check-* 前缀名两种形态排除，否则会把本项目自己的网络
# 误判为冲突（实测 --with-firewall 被本检查拦停）。
NET_CONFLICT=0
for net in $(docker network ls --format '{{.Name}}'); do
  case "${net}" in
    link-check-control | link-check-client | link-check-egress | \
    *_link-check-control | *_link-check-client | *_link-check-egress) continue ;;
  esac
  subnets="$(docker network inspect "${net}" --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null || true)"
  if printf '%s' "${subnets}" | grep -qE '172\.30\.249\.|172\.30\.250\.|172\.30\.251\.'; then
    warn "网段冲突：现有网络 ${net} 占用 172.30.249/250/251.0/29 之一（${subnets}）"
    NET_CONFLICT=1
  fi
done
if [ "${NET_CONFLICT}" = "1" ]; then
  fail "存在网段冲突；解决冲突前不得继续"
  exit 2
fi

# ---------------------------------------------------------------- 场景执行

HTTP_URL="${SMOKE_HTTP_URL:-}"
HTTPS_URL="${SMOKE_HTTPS_URL:-}"
# 签名/端口/私网拒绝路径：优先使用操作者公网 URL（代理拨号前拒绝，不产生出站流量），
# 否则使用 RFC 5737 文档地址（不可路由，代理同样在拨号前拒绝）。
GATE_TARGET="${HTTP_URL:-http://203.0.113.1/}"

# S01-S04 签名门禁：缺失 / 伪造 / 未知 key_id -> 403；过期签名 -> 504。
run_proxy_case "S01 missing-signature"     "status:403" "${GATE_TARGET}" missing 0 "(缺失签名，拨号前拒绝)"
run_proxy_case "S02 forged-signature"      "status:403" "${GATE_TARGET}" forged 0 "(伪造签名)"
run_proxy_case "S03 unknown-key-id"        "status:403" "${GATE_TARGET}" unknown_key 0 "(未知 key_id)"
run_proxy_case "S04 expired-signature"     "status:504" "${GATE_TARGET}" expired 0 "(过期签名 → 超时语义)"

# S05 SSRF 私网拒绝（RFC1918 / loopback / 云元数据）。
# ACL/SSRF 拒绝由 denyError 固定返回 407（smokescreen.go rejectResponse）；
# 403 只保留给 GEO 门禁（协议/签名/端口/上游代理选择）。
for t in "http://127.0.0.1/" "http://10.0.0.1/" "http://192.168.0.1/" "http://169.254.169.254/"; do
  run_proxy_case "S05 ssrf-$(printf '%s' "${t}" | cut -d'/' -f3)" "status:407" "${t}" valid 0 "(私网拒绝)"
done

# S06 目标端口拒绝（22 / 5432 / 6379，代理在拨号前校验端口）。
for p in 22 5432 6379; do
  run_proxy_case "S06 port-${p}" "status:403" "http://203.0.113.1:${p}/" valid 0 "(非 80/443 拒绝)"
done

# S07-S12 公网端点场景（操作者显式提供 URL 才执行）。
if [ -n "${HTTP_URL}" ]; then
  run_proxy_case "S07 public-http" "status:200|301|302|304" "${HTTP_URL}" valid 0 "(期望 2xx/3xx)"
else
  report skip "S07 public-http" "SMOKE_HTTP_URL 未提供，跳过"
fi

if [ -n "${HTTPS_URL}" ]; then
  run_proxy_case "S08 public-https" "status:200|301|302|304" "${HTTPS_URL}" valid 0 "(期望 2xx/3xx)"
else
  report skip "S08 public-https" "SMOKE_HTTPS_URL 未提供，跳过"
fi

if [ -n "${SMOKE_SLOW_URL:-}" ]; then
  run_proxy_case "S09 slow-stream" "bound" "${SMOKE_SLOW_URL}" valid 0 "(总耗时 < 10s；200 或硬超时 504)"
else
  report skip "S09 slow-stream" "SMOKE_SLOW_URL 未提供，跳过"
fi

if [ -n "${SMOKE_MULTIHOP_URL:-}" ]; then
  run_proxy_case "S10 multi-hop" "bound" "${SMOKE_MULTIHOP_URL}" valid 1 "(共享 deadline，总耗时 < 10s)"
else
  report skip "S10 multi-hop" "SMOKE_MULTIHOP_URL 未提供，跳过"
fi

if [ -n "${SMOKE_PRIVATE_REDIRECT_URL:-}" ]; then
  run_proxy_case "S11 redirect-to-private" "status:407" "${SMOKE_PRIVATE_REDIRECT_URL}" valid 1 "(公网重定向到私网被拒 → denyError 407)"
else
  report skip "S11 redirect-to-private" "SMOKE_PRIVATE_REDIRECT_URL 未提供，跳过"
fi

if [ -n "${SMOKE_IPV6_ONLY_URL:-}" ]; then
  run_proxy_case "S12 ipv6-only" "ipv6_fail" "${SMOKE_IPV6_ONLY_URL}" valid 0 "(IPv6-only 必须失败，不得旁路)"
else
  report skip "S12 ipv6-only" "SMOKE_IPV6_ONLY_URL 未提供，跳过"
fi

# ---------------------------------------------------------------- 防火墙场景（--with-firewall）
if [ "${WITH_FIREWALL}" = "1" ]; then
  # 只接受带 http/https scheme 的 URL 提取 host（netloc），拒绝无 scheme / 其他 scheme，
  # 并剥离 userinfo，避免非规范 URL 的 query 或凭据进入输出。
  FW_HOST=""
  case "${HTTPS_URL:-${HTTP_URL:-}}" in
    http://* | https://*)
      FW_HOST="$(printf '%s' "${HTTPS_URL:-${HTTP_URL:-}}" | sed -E 's#^[a-z][a-z0-9+.-]*://([^/]+).*#\1#' | sed -E 's#^[^@/]*@##')"
      ;;
  esac
  if [ -n "${FW_HOST}" ]; then
    # S13 防火墙端口拒绝：Worker 直连公网宿主 22/5432/6379 必须失败。
    for p in 22 5432 6379; do
      line="$(compose_cmd_timed 15 exec -T worker-work-link-check python - "${FW_HOST}" "${p}" <<'PY'
import socket
import sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    with socket.create_connection((host, port), timeout=5):
        ok = "0"
except OSError:
    ok = "1"
print(ok)
PY
      )" || line="runner-error"
      if [ "${line}" = "1" ]; then
        report pass "S13 firewall-port-${p}" "worker 直连 ${FW_HOST}:${p} 被拒"
      else
        report fail "S13 firewall-port-${p}" "worker 直连 ${FW_HOST}:${p} 未被拒绝（line=${line}）"
      fi
    done

    # S14 Worker 绕过：直连公网 HTTPS（不经代理）必须失败。
    line="$(compose_cmd_timed 15 exec -T worker-work-link-check python - "https://${FW_HOST}/" <<'PY'
import sys
import urllib.request
try:
    urllib.request.urlopen(sys.argv[1], timeout=8)
    print("0")
except OSError:
    print("1")
except Exception:
    print("2")
PY
      )" || line="runner-error"
    if [ "${line}" = "1" ]; then
      report pass "S14 worker-bypass" "worker 不经代理直连 https://${FW_HOST}/ 失败"
    else
      report fail "S14 worker-bypass" "worker 不经代理直连 https://${FW_HOST}/ 未被拒绝（line=${line}）"
    fi
  else
    report skip "S13/S14 firewall" "未提供任何公网 URL，跳过直连场景"
  fi

  # S15 防火墙规则存在性（重启后仍有效由 S16/--restart-cycle 复查）。
  if [ "${LINK_CHECK_FIREWALL_BACKEND}" = "iptables" ]; then
    if iptables -L DOCKER-USER -n 2>/dev/null | grep -q 'geo-link-check'; then
      report pass "S15 firewall-rules" "iptables DOCKER-USER 含 geo-link-check 专用规则"
    else
      report fail "S15 firewall-rules" "iptables DOCKER-USER 未发现 geo-link-check 专用规则"
    fi
  else
    if nft list table inet geo_link_check >/dev/null 2>&1; then
      report pass "S15 firewall-rules" "nftables inet geo_link_check 表存在"
    else
      report fail "S15 firewall-rules" "nftables inet geo_link_check 表不存在"
    fi
  fi

  if [ -r "${CONTROL_ALLOW_FILE}" ]; then
    report pass "S15 control-allow-file" "${CONTROL_ALLOW_FILE} 可读"
  else
    report skip "S15 control-allow-file" "${CONTROL_ALLOW_FILE} 不存在或不可读（--with-firewall 建议提供）"
  fi
fi

# ---------------------------------------------------------------- 重启周期（--restart-cycle）
if [ "${RESTART_CYCLE}" = "1" ]; then
  info "停止 link-check-proxy（stop_grace_period 15s）..."
  compose_cmd stop link-check-proxy >/dev/null

  # S16 代理停止：签名请求必须失败（连接被拒或 DNS 失败），不影响校验结论。
  run_proxy_case "S16 proxy-stopped" "failed_request" "${GATE_TARGET}" valid 0 "(代理停止 → 请求失败)"

  info "重启 link-check-proxy 并等待健康检查..."
  compose_cmd start link-check-proxy >/dev/null
  if ! wait_proxy_healthy; then
    fail "代理重启后未恢复 healthy"
    exit 1
  fi
  report pass "S16 proxy-restarted" "健康检查通过"

  # S17 固定 IP 复查：control/client/egress 三网固定地址必须仍然存在。
  IP_OK=1
  for spec in "link-check-control 172.30.249.2/29" "link-check-client 172.30.250.2/29" \
              "link-check-client 172.30.250.3/29" "link-check-egress 172.30.251.3/29"; do
    net="${spec%% *}"
    ip="${spec##* }"
    if docker network inspect "${net}" --format '{{range .Containers}}{{.IPv4Address}} {{end}}' 2>/dev/null | grep -q "${ip}"; then
      report pass "S17 fixed-ip" "${net} ${ip} 存在"
    else
      report fail "S17 fixed-ip" "${net} ${ip} 缺失"
      IP_OK=0
    fi
  done

  # S18 默认路由复查：Worker 内 /proc/net/route 至少一条默认路由。
  routes="$(compose_cmd_timed 15 exec -T worker-work-link-check sh -c \
    "awk 'NR>1 && \$2==\"00000000\" {printf \"%s,\", \$1}' /proc/net/route" 2>/dev/null || true)"
  if [ -n "${routes}" ]; then
    report pass "S18 default-route" "worker 默认路由 via ${routes%,}"
  else
    report fail "S18 default-route" "worker 内未发现默认路由"
  fi

  if [ "${WITH_FIREWALL}" = "1" ]; then
    if [ "${LINK_CHECK_FIREWALL_BACKEND}" = "iptables" ]; then
      if iptables -L DOCKER-USER -n 2>/dev/null | grep -q 'geo-link-check'; then
        report pass "S18 firewall-after-restart" "iptables 规则在代理重启后仍存在"
      else
        report fail "S18 firewall-after-restart" "iptables 规则在代理重启后丢失"
      fi
    else
      if nft list table inet geo_link_check >/dev/null 2>&1; then
        report pass "S18 firewall-after-restart" "nftables 表在代理重启后仍存在"
      else
        report fail "S18 firewall-after-restart" "nftables 表在代理重启后丢失"
      fi
    fi
  fi

  # S19 代理功能恢复：签名请求再次通过（仅在提供了公网 URL 时执行）。
  if [ -n "${HTTP_URL}" ]; then
    run_proxy_case "S19 proxy-functional" "status:200|301|302|304" "${HTTP_URL}" valid 0 "(重启后代理恢复)"
  else
    report skip "S19 proxy-functional" "SMOKE_HTTP_URL 未提供，跳过"
  fi

  [ "${IP_OK}" = "1" ] || exit 1
fi

# ---------------------------------------------------------------- 汇总
printf '\n%s\n' "================ 汇总 ================"
printf 'PASSED=%d FAILED=%d SKIPPED=%d\n' "${PASSED}" "${FAILED}" "${SKIPPED}"
if [ "${FAILED}" -gt 0 ]; then
  printf '%s\n' "存在失败场景；按设计 §16 先关闭 WORK_TRACKING_LINK_CHECK_ENABLED 再排查。"
  exit 1
fi
printf '%s\n' "全部通过。"
exit 0
