#!/usr/bin/env bash
# Build the minimal geo-smokescreen proxy image with the supply-chain gates
# required by the Jenkins test pipeline.  Ubuntu is the supported runner;
# expensive tools (Go, govulncheck, syft, trivy) remain in the digest-pinned
# containers declared in lock files.
#
# Host prerequisites: bash, docker CLI with a reachable daemon, git, tar, jq,
# and the standard coreutils of an Ubuntu base image (dirname, grep, tee, awk,
# tr, date, cat, wc, rm, mkdir, mktemp).  All of them are verified or
# documented here; the gate containers never mount extra host tools.

set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: build.sh [--contract-check-image <immutable-image-ref>] [--skip-pull] [--skip-runtime-verify] [--no-reuse]

Builds the link-check proxy and writes audited artifacts under
ops/link-check-proxy/artifacts/.  All image references are read from the
repository lock files and must be digest pinned.

--contract-check-image <ref> runs ONLY the image contract checks against an
  already-built image and exits; it does not enter the build flow, so it
  needs no git/jq, lock files, fork/testdata or a clean artifacts directory.
--no-reuse forces a cold docker build even when the local daemon already
  holds an image for the current fork fingerprint (digest stability is
  achieved by reusing that image; see build-summary build_mode).
EOF
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "required command is not available: $1"
}

require_path() {
  [[ -e "$1" ]] || die "required path not found: $1"
}

SCRIPT_ROOT=$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROXY_DIR=$(CDPATH="" cd -- "$SCRIPT_ROOT/.." && pwd -P)
REPO_ROOT=$(CDPATH="" cd -- "$PROXY_DIR/../.." && pwd -P)
FORK_DIR="$PROXY_DIR/fork"
TESTDATA_DIR="$PROXY_DIR/testdata"
ARTIFACTS="$PROXY_DIR/artifacts"
DOCKERFILE="$PROXY_DIR/Dockerfile"
IMAGES_LOCK="$PROXY_DIR/images.lock.json"
TOOLS_LOCK="$PROXY_DIR/tools.lock.json"
ROOTFS_TAR="$ARTIFACTS/rootfs.tar"

CONTRACT_CHECK_IMAGE=""
SKIP_PULL=false
SKIP_RUNTIME_VERIFY=false
NO_REUSE=false

while (($#)); do
  case "$1" in
    --contract-check-image)
      (($# >= 2)) || die "--contract-check-image requires an image reference"
      CONTRACT_CHECK_IMAGE=$2
      shift 2
      ;;
    --skip-pull)
      SKIP_PULL=true
      shift
      ;;
    --skip-runtime-verify)
      SKIP_RUNTIME_VERIFY=true
      shift
      ;;
    --no-reuse)
      NO_REUSE=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage
      die "unknown argument: $1"
      ;;
  esac
done

cleanup() {
  rm -f -- "$ROOTFS_TAR"
}
trap cleanup EXIT

write_step() {
  printf '\n=== [build] %s ===\n' "$1"
}

# Docker daemon 的代理只负责 pull / buildkit 对 registry 的访问；docker run
# 启动的工具容器不会自动继承它。联网门禁（govulncheck、Trivy）须显式取得
# 同一套代理变量。代理值可能含凭据，因此绝不输出到日志、产物或镜像层。
#
# 若 daemon 使用 loopback 代理（WSL mirrored networking + Windows Clash 的常见
# 配置），工具容器的 127.0.0.1 默认指向容器自身。仅在此情形使用 --network host，
# 使该临时、受信任的扫描容器与宿主机共享 loopback；其他代理仍使用默认 bridge。
NETWORKED_TOOL_DOCKER_ARGS=()
NETWORKED_TOOL_PROXY_ARGS=()

read_daemon_proxy_setting() {
  local template=$1 value
  value=$(docker info --format "$template") \
    || die "cannot inspect Docker daemon proxy settings"
  [[ "$value" != *$'\n'* ]] \
    || die "Docker daemon proxy setting contains an unexpected newline"
  printf '%s\n' "$value"
}

is_loopback_proxy_url() {
  local url=$1
  case "$url" in
    http://127.0.0.1:*|https://127.0.0.1:*|http://localhost:*|https://localhost:*|http://[[]::1[]]:*|https://[[]::1[]]:*)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

configure_networked_tool_proxy() {
  local http_proxy https_proxy no_proxy proxy_url
  http_proxy=$(read_daemon_proxy_setting '{{.HTTPProxy}}')
  https_proxy=$(read_daemon_proxy_setting '{{.HTTPSProxy}}')
  no_proxy=$(read_daemon_proxy_setting '{{.NoProxy}}')

  if [[ -z "$http_proxy" && -z "$https_proxy" && -z "$no_proxy" ]]; then
    echo "[network] Docker daemon has no proxy; networked tool containers use the default Docker network"
    return
  fi

  if [[ -n "$http_proxy" ]]; then
    NETWORKED_TOOL_PROXY_ARGS+=(-e "HTTP_PROXY=$http_proxy" -e "http_proxy=$http_proxy")
  fi
  if [[ -n "$https_proxy" ]]; then
    NETWORKED_TOOL_PROXY_ARGS+=(-e "HTTPS_PROXY=$https_proxy" -e "https_proxy=$https_proxy")
  fi
  if [[ -n "$no_proxy" ]]; then
    NETWORKED_TOOL_PROXY_ARGS+=(-e "NO_PROXY=$no_proxy" -e "no_proxy=$no_proxy")
  fi

  for proxy_url in "$http_proxy" "$https_proxy"; do
    if [[ -n "$proxy_url" ]] && is_loopback_proxy_url "$proxy_url"; then
      NETWORKED_TOOL_DOCKER_ARGS+=(--network host)
      echo "[network] networked tool containers use Docker daemon proxy over host networking (loopback endpoint)"
      return
    fi
  done
  echo "[network] networked tool containers inherit Docker daemon proxy over the default Docker network"
}

# 两种模式（完整构建 / --contract-check-image 独立契约检查）共用的前置：
# bash、docker CLI 与 daemon、tar、Dockerfile（规格 §3.1 声明的宿主依赖）。
# 独立契约检查不得要求 git/jq、lock 文件、fork/testdata，也不得清空
# artifacts —— 它只校验一个已有镜像。
require_command bash
require_command docker
require_command tar
require_path "$DOCKERFILE"
docker version --format '{{.Server.Version}}' >/dev/null 2>&1 || die "docker daemon is not reachable (docker version failed)"

# 完整构建专属前置：独立契约检查分支在下方提前退出，不会到达这里。
if [[ -z "$CONTRACT_CHECK_IMAGE" ]]; then
  require_command git
  require_command jq
  for required_path in "$FORK_DIR" "$TESTDATA_DIR" "$IMAGES_LOCK" "$TOOLS_LOCK"; do
    require_path "$required_path"
  done
  rm -rf -- "$ARTIFACTS"
  mkdir -p -- "$ARTIFACTS"
fi

assert_digest_ref() {
  local name=$1 ref=$2 lock_path=$3
  [[ -n "$ref" ]] || die "$name is empty in $lock_path"
  [[ "$ref" != *latest* ]] || die "$name uses latest (must be digest-pinned): $ref (in $lock_path)"
  [[ "$ref" == *@sha256:* ]] || die "$name is tag-only (must be digest-pinned): $ref (in $lock_path)"
  [[ "$ref" =~ ^[A-Za-z0-9._/-]+@sha256:[a-f0-9]{64}$ ]] || die "$name is not a valid digest-pinned reference: $ref (in $lock_path)"
}

read_json_string() {
  local file=$1 key=$2
  jq -er --arg key "$key" '.[$key] | select(type == "string" and length > 0)' "$file" \
    || die "lock file field is missing or invalid: $key in $file"
}

image_manifest_digest() {
  local ref=$1 repo_digests digest
  repo_digests=$(docker image inspect --format '{{json .RepoDigests}}' "$ref" 2>/dev/null) \
    || die "docker image inspect failed for $ref"
  digest=$(jq -er '[.[]? | capture("@sha256:(?<digest>[a-f0-9]{64})$").digest] | first // empty' <<<"$repo_digests") \
    || die "cannot determine manifest digest for $ref (RepoDigests is empty)"
  printf '%s\n' "$digest"
}

pull_and_verify() {
  local name=$1 ref=$2 locked_digest=$3 local_digest
  echo "[pull] $name <- $ref"
  docker pull "$ref"
  local_digest=$(image_manifest_digest "$ref")
  [[ "$local_digest" == "$locked_digest" ]] \
    || die "digest mismatch for $name: lock says $locked_digest, local image manifest is $local_digest"
  echo "[pull] $name digest verified: $local_digest"
}

export_image_fs() {
  local ref=$1 tar_path=$2 container_id
  [[ -f "$tar_path" ]] && return
  container_id=$(docker create "$ref" /dummy 2>/dev/null) || die "docker create failed for $ref"
  if ! docker export "$container_id" -o "$tar_path"; then
    docker rm -f "$container_id" >/dev/null 2>&1 || true
    die "docker export failed for $ref"
  fi
  docker rm -f "$container_id" >/dev/null 2>&1 || true
}

tar_entries() {
  local tar_path=$1
  tar -tf "$tar_path" || die "tar listing failed for $tar_path"
}

has_tar_entry() {
  local entries=$1 expected=$2
  grep -Fxq "$expected" <<<"$entries"
}

assert_image_contract() {
  local image_ref=$1 image_user entries dockerfile_text
  local -a violations=()

  image_user=$(docker image inspect --format '{{.Config.User}}' "$image_ref" 2>/dev/null) \
    || die "docker image inspect failed for $image_ref"
  if [[ "$image_user" != "65532" && "$image_user" != "65532:65532" ]]; then
    violations+=("final stage user is '$image_user' (contract: 65532)")
  fi

  dockerfile_text=$(<"$DOCKERFILE")
  [[ "$dockerfile_text" == *"-mod=vendor"* ]] || violations+=("Dockerfile builder does not use -mod=vendor")
  [[ "$dockerfile_text" == *"CGO_ENABLED=0"* ]] || violations+=("Dockerfile builder does not set CGO_ENABLED=0")

  export_image_fs "$image_ref" "$ROOTFS_TAR"
  entries=$(tar_entries "$ROOTFS_TAR")
  has_tar_entry "$entries" "usr/local/bin/geo-smokescreen" || violations+=("final fs is missing /usr/local/bin/geo-smokescreen")
  has_tar_entry "$entries" "etc/ssl/certs/ca-certificates.crt" || violations+=("final fs is missing CA certificates (/etc/ssl/certs/ca-certificates.crt)")

  local forbidden
  for forbidden in bin/sh bin/bash bin/dash bin/ash bin/zsh usr/bin/sh usr/bin/bash usr/bin/env bin/busybox; do
    has_tar_entry "$entries" "$forbidden" && violations+=("final fs contains shell '$forbidden'")
  done
  for forbidden in usr/local/go bin/go usr/bin/go usr/local/bin/go bin/git usr/bin/git; do
    has_tar_entry "$entries" "$forbidden" && violations+=("final fs contains forbidden tool '$forbidden'")
  done
  grep -Eq '\.go$' <<<"$entries" && violations+=("final fs contains Go source file(s)")
  grep -Eq '(^|/)testdata(/|$)|(^|/)deadline_vectors\.json$' <<<"$entries" && violations+=("final fs contains testdata")
  grep -Eq '(^|/)\.git(/|$)' <<<"$entries" && violations+=("final fs contains .git")
  grep -Eq '(^|/)ld-linux[^/]*$' <<<"$entries" && violations+=("final fs contains dynamic linker(s) => binary may not be static")

  if ((${#violations[@]})); then
    printf 'ERROR: image contract violations for %s:\n' "$image_ref" >&2
    printf '  - %s\n' "${violations[@]}" >&2
    exit 1
  fi
  echo "[contract] OK for $image_ref (user 65532; binary + CA only; no shell/Go/git/source/testdata; static)"
}

if [[ -n "$CONTRACT_CHECK_IMAGE" ]]; then
  # 独立模式：共用前置已检查 bash/docker/tar/Dockerfile；只确保 artifacts
  # 目录可写，不清空其中已有内容。git/jq/lock/fork/testdata 均不要求。
  #
  # 临时 rootfs tar 必须本次运行唯一：export_image_fs 对已存在的 tar 直接
  # 复用（完整构建前会清空目录，故无碍），独立模式保留 artifacts 后若沿用
  # 固定 rootfs.tar，会用上一轮的旧文件系统做契约检查（绕过风险）。用
  # mktemp 生成不存在的唯一路径（比 $$ 严格），EXIT trap 只清理该临时
  # 文件，不会删除用户已有的 rootfs.tar。
  require_command mktemp
  mkdir -p -- "$ARTIFACTS"
  # 模板以 XXXXXX 结尾：busybox 与 GNU coreutils 的 mktemp 均接受（带后缀的
  # 模板只有 GNU 支持，测试容器中的 busybox 会失败）
  ROOTFS_TAR=$(mktemp "$ARTIFACTS/rootfs-standalone-XXXXXX") \
    || die "cannot create a temporary rootfs tar in $ARTIFACTS"
  rm -f -- "$ROOTFS_TAR"  # mktemp 预创建的空文件会让 export_image_fs 误判已导出而跳过
  write_step "image contract check (standalone) against $CONTRACT_CHECK_IMAGE"
  assert_image_contract "$CONTRACT_CHECK_IMAGE"
  echo "[contract] PASS: $CONTRACT_CHECK_IMAGE"
  exit 0
fi

write_step "lock validation"
BUILDER_REF=$(read_json_string "$IMAGES_LOCK" builder)
RUNTIME_REF=$(read_json_string "$IMAGES_LOCK" runtime)
SYFT_REF=$(read_json_string "$TOOLS_LOCK" syft)
TRIVY_REF=$(read_json_string "$TOOLS_LOCK" trivy)
GVN_VERSION=$(read_json_string "$TOOLS_LOCK" govulncheck)
read_json_string "$IMAGES_LOCK" resolved_at >/dev/null
read_json_string "$TOOLS_LOCK" resolved_at >/dev/null
assert_digest_ref builder "$BUILDER_REF" "$IMAGES_LOCK"
assert_digest_ref runtime "$RUNTIME_REF" "$IMAGES_LOCK"
assert_digest_ref syft "$SYFT_REF" "$TOOLS_LOCK"
assert_digest_ref trivy "$TRIVY_REF" "$TOOLS_LOCK"
[[ "$GVN_VERSION" =~ ^golang\.org/x/vuln/cmd/govulncheck@v[0-9][A-Za-z0-9.+-]*$ ]] \
  || die "tools.lock.json govulncheck is not a pinned module@version: $GVN_VERSION"
echo "[lock] builder = $BUILDER_REF"
echo "[lock] runtime = $RUNTIME_REF"
echo "[lock] govulncheck = $GVN_VERSION"
echo "[lock] syft = $SYFT_REF"
echo "[lock] trivy = $TRIVY_REF"

BUILDER_DIGEST=${BUILDER_REF##*@sha256:}
RUNTIME_DIGEST=${RUNTIME_REF##*@sha256:}
SYFT_DIGEST=${SYFT_REF##*@sha256:}
TRIVY_DIGEST=${TRIVY_REF##*@sha256:}

if [[ "$SKIP_PULL" != true ]]; then
  write_step "pull and digest verification"
  pull_and_verify builder "$BUILDER_REF" "$BUILDER_DIGEST"
  pull_and_verify runtime "$RUNTIME_REF" "$RUNTIME_DIGEST"
  pull_and_verify syft "$SYFT_REF" "$SYFT_DIGEST"
  pull_and_verify trivy "$TRIVY_REF" "$TRIVY_DIGEST"
fi

write_step "Go deterministic unit/race/vet (builder container)"
RACE_LOG="$ARTIFACTS/go-test-race.log"
# cmd/integration_test.go 同时包含唯一会直连第三方公网的上游探测与四项
# 本地安全测试。nointegration 先覆盖其余确定性单测；随后仅精确补回本地
# 用例，避免普通 CI 被 Stripe/AWS 的网络可用性决定成败。
docker run --rm \
  -v "$FORK_DIR:/src/fork" \
  -v "$TESTDATA_DIR:/src/testdata" \
  -w /src/fork \
  -e GOCACHE=/tmp/gocache \
  -e GOMODCACHE=/tmp/gomodcache \
  -e GOFLAGS=-mod=vendor \
  "$BUILDER_REF" \
  bash -c 'go test -race -tags nointegration ./... -count=1 && go test -race ./cmd -count=1 -run "^(TestInvalidUpstreamProxyConfiguration|TestClientHalfCloseConnection|TestCRLEnforcement|TestGeoDeadlineGateThroughConfigFile)$" && go vet ./...' \
  2>&1 | tee "$RACE_LOG"
echo "[tests] deterministic race suite + local cmd security tests + vet PASS"

write_step "govulncheck (0 affecting gate)"
GVN_RUN_LOG="$ARTIFACTS/govulncheck-run.log"
configure_networked_tool_proxy
# 受限网络下经代理访问 vuln.go.dev 的速率波动大（实测 6~19 KB/s）；
# x/vuln@v1.7.0 的 client 直接发起无重试的 GET（internal/client/source.go），
# 一次断流即整体失败。故对网络类瞬时错误重试三次，并用 GODEBUG 关闭
# HTTP/2 规避 CONNECT 隧道下的 h2 兼容问题。真实漏洞发现或代码错误不重试，
# 避免用重试掩盖门禁结论。
docker run --rm \
  "${NETWORKED_TOOL_DOCKER_ARGS[@]}" \
  "${NETWORKED_TOOL_PROXY_ARGS[@]}" \
  -v "$FORK_DIR:/src/fork" \
  -v "$ARTIFACTS:/out" \
  -w /src/fork \
  -e GOCACHE=/tmp/gocache \
  -e GOMODCACHE=/tmp/gomodcache \
  -e GODEBUG=http2client=0 \
  "$BUILDER_REF" \
  bash -c '
unset GOFLAGS
attempt=1
rc=1
while [ "$attempt" -le 3 ]; do
  go run "$1" -json ./... > /out/govulncheck.json 2>/tmp/gvn.err
  rc=$?
  [ "$rc" -eq 0 ] && exit 0
  tail -5 /tmp/gvn.err
  if ! grep -qiE "EOF|timeout|connection reset|temporary failure|no such host|TLS handshake" /tmp/gvn.err; then
    exit "$rc"
  fi
  echo "[govulncheck] network error on attempt $attempt (rc=$rc), retrying"
  attempt=$((attempt + 1))
  if [ "$attempt" -le 3 ]; then sleep 5; fi
done
exit "$rc"
' bash "$GVN_VERSION" 2>&1 | tee "$GVN_RUN_LOG"
GVN_JSON="$ARTIFACTS/govulncheck.json"
[[ -f "$GVN_JSON" ]] || die "govulncheck produced no JSON output"
GVN_DOCS=$(jq -s 'length' "$GVN_JSON") || die "govulncheck JSON stream cannot be parsed"
(( GVN_DOCS > 0 )) || die "govulncheck gate: parsed 0 documents from JSON stream (format change?); refusing to pass vacuously"
GVN_AFFECTING=$(jq -s '[.[] | select(.finding? != null) | select(any(.finding.trace[]?; has("function")))] | length' "$GVN_JSON") \
  || die "govulncheck JSON stream cannot be classified"
GVN_MODULE_LEVEL=$(jq -s '[.[] | select(.finding? != null)] | length' "$GVN_JSON")
GVN_MODULE_LEVEL=$((GVN_MODULE_LEVEL - GVN_AFFECTING))
GVN_IDS=$(jq -rs '[.[] | select(.finding? != null) | .finding.osv? | select(type == "string")] | unique | sort | join(",")' "$GVN_JSON")
echo "[govulncheck] $GVN_DOCS docs, $GVN_AFFECTING affecting / $GVN_MODULE_LEVEL module-level; osv: $GVN_IDS"
(( GVN_AFFECTING == 0 )) || die "govulncheck gate: $GVN_AFFECTING affecting finding(s) (must be 0)"
printf 'docs=%s; affecting=%s; module_level=%s; osv=%s\n' "$GVN_DOCS" "$GVN_AFFECTING" "$GVN_MODULE_LEVEL" "$GVN_IDS" > "$ARTIFACTS/govulncheck-summary.txt"

# 版本身份契约：二进制内嵌版本经 versioninfo.Short() 固定截断为 7 位
# （fork/vendor/.../versioninfo/short.go）。版本串绑定 fork 构建材料的确定性
# 内容指纹（fork/ + testdata/ 全部文件 + Dockerfile；相对路径 + LC_ALL=C 排序
# 保证跨机器确定性），与业务仓库 HEAD 解耦；业务提交由 repo_rev 单独记录
# （Jenkins BUILD_COMMIT 不变）。FORK_DIGEST 为同链 64 位全量哈希：docker build
# 每次执行都会把本次构建身份/时间戳写进镜像身份（实测同输入全缓存重建仍得
# 不同 image ID），digest 不是 fork 内容的函数，故镜像复用判定用 64 位全量值，
# 把 7 位截断（约 2^-28）碰撞面压回 2^-256。
FORK_MATERIALS=$(cd "$PROXY_DIR" && find fork testdata -type f | wc -l | tr -d ' ')
(( FORK_MATERIALS > 0 )) || die "fork/testdata contain no files; cannot compute a content fingerprint"
# 链尾 sha256sum 读 stdin，输出为 '<64hex>  -'，须剥离 '  -' 后缀再校验
FORK_DIGEST=$(cd "$PROXY_DIR" && { find fork testdata -type f -print; echo Dockerfile; } \
  | LC_ALL=C sort | xargs sha256sum | sha256sum)
FORK_DIGEST=${FORK_DIGEST%% *}
[[ "$FORK_DIGEST" =~ ^[0-9a-f]{64}$ ]] || die "cannot compute a valid fork content digest (got '${FORK_DIGEST:-empty}')"
FORK_REV="${FORK_DIGEST:0:7}"
[[ "$FORK_REV" =~ ^[0-9a-f]{7}$ ]] || die "cannot compute a valid 7-hex fork fingerprint (got '${FORK_REV:-empty}')"
REPO_REV=$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)
[[ "$REPO_REV" =~ ^[0-9a-f]{40}$ ]] || die "cannot determine the business repo HEAD (got '${REPO_REV:-empty}')"
IMAGE_TAG="geo-smokescreen:local-$FORK_REV"

# digest 稳定性契约：docker build 每次执行都会注入新的构建身份元数据（config
# created / 层时间戳 / 构建身份），产物 digest 必然变化，与 fork 内容无关。
# "业务发布不重建代理"只能靠复用本机既有镜像实现：同 fork_rev（tag 一致）且
# 镜像 config 的 builder/runtime/fork-digest 三个 label 与当前锁引用及本次
# 指纹一致 → 跳过 docker build、沿用既有镜像 Id（digest 稳定，Compose 视为
# no-op）；任一不满足一律回退 cold（原因记录 build-summary，绝不失败）。
# inspect 失败（镜像缺失/旧引擎模板行为）以空输出回退 image_missing。
BUILD_MODE=cold
REUSE_MISS_REASON=""
if [[ "$NO_REUSE" != true ]]; then
  REUSE_MARKERS=$(docker image inspect \
    --format '{{with index .Config.Labels "geo.link-check.builder"}}{{.}}{{end}}|{{with index .Config.Labels "geo.link-check.runtime"}}{{.}}{{end}}|{{with index .Config.Labels "geo.link-check.fork-digest"}}{{.}}{{end}}' \
    "$IMAGE_TAG" 2>/dev/null || true)
  if [[ -n "$REUSE_MARKERS" ]]; then
    if [[ "$REUSE_MARKERS" == "$BUILDER_REF|$RUNTIME_REF|$FORK_DIGEST" ]]; then
      BUILD_MODE=reused
    else
      REUSE_MISS_REASON=label_mismatch
    fi
  else
    REUSE_MISS_REASON=image_missing
  fi
else
  REUSE_MISS_REASON=forced
fi

write_step "docker build (static binary + final image)"
if [[ "$BUILD_MODE" == reused ]]; then
  echo "[build] mode=reused: skip docker build, reuse $IMAGE_TAG (digest stays stable across business releases)"
  printf 'docker build skipped: reuse %s (builder/runtime/fork-digest labels match lock)\n' "$IMAGE_TAG" > "$ARTIFACTS/docker-build.log"
  IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$IMAGE_TAG") \
    || die "docker image inspect failed for $IMAGE_TAG (reuse path)"
  [[ "$IMAGE_ID" =~ ^sha256:[a-f0-9]{64}$ ]] || die "unexpected image ID: '$IMAGE_ID' (reuse path)"
  echo "[build] image ID = $IMAGE_ID (mode=reused)"
else
  echo "[build] mode=cold (reuse_miss_reason=${REUSE_MISS_REASON:-none})"
  BUILD_LOG="$ARTIFACTS/docker-build.log"
  docker build -f "$DOCKERFILE" -t "$IMAGE_TAG" \
    --build-arg "BUILDER_IMAGE=$BUILDER_REF" \
    --build-arg "RUNTIME_IMAGE=$RUNTIME_REF" \
    --build-arg "FORK_REV=$FORK_REV" \
    --build-arg "FORK_DIGEST=$FORK_DIGEST" \
    "$PROXY_DIR" 2>&1 | tee "$BUILD_LOG"
  IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$IMAGE_TAG") || die "docker image inspect failed for $IMAGE_TAG"
  [[ "$IMAGE_ID" =~ ^sha256:[a-f0-9]{64}$ ]] || die "unexpected image ID: '$IMAGE_ID'"
  echo "[build] image ID = $IMAGE_ID"
fi

write_step "image contract check"
assert_image_contract "$IMAGE_ID"

write_step "SBOM (syft)"
TAR_PATH="$ARTIFACTS/geo-smokescreen.tar"
docker save "$IMAGE_ID" -o "$TAR_PATH" || die "docker save failed"
SYFT_LOG="$ARTIFACTS/syft.log"
docker run --rm -v "$ARTIFACTS:/out" "$SYFT_REF" \
  /out/geo-smokescreen.tar -o spdx-json=/out/geo-smokescreen.sbom.json 2>&1 | tee "$SYFT_LOG"
SBOM_PATH="$ARTIFACTS/geo-smokescreen.sbom.json"
[[ -s "$SBOM_PATH" ]] || die "syft produced no SBOM output"
echo "[sbom] $(wc -c < "$SBOM_PATH") bytes"

write_step "trivy vulnerability gate (0 HIGH/CRITICAL)"
TRIVY_LOG="$ARTIFACTS/trivy.log"
docker run --rm \
  "${NETWORKED_TOOL_DOCKER_ARGS[@]}" \
  "${NETWORKED_TOOL_PROXY_ARGS[@]}" \
  -v "$ARTIFACTS:/out" "$TRIVY_REF" \
  image --input /out/geo-smokescreen.tar --scanners vuln --severity HIGH,CRITICAL \
  --exit-code 1 --timeout 15m -f json -o /out/trivy-scan.json 2>&1 | tee "$TRIVY_LOG"
SCAN_PATH="$ARTIFACTS/trivy-scan.json"
[[ -s "$SCAN_PATH" ]] || die "trivy produced no scan JSON"
TRIVY_TOTAL=$(jq '[.Results[]?.Vulnerabilities[]?] | length' "$SCAN_PATH")
TRIVY_HIGH=$(jq '[.Results[]?.Vulnerabilities[]? | select(.Severity == "HIGH")] | length' "$SCAN_PATH")
TRIVY_CRITICAL=$(jq '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL")] | length' "$SCAN_PATH")
(( TRIVY_HIGH == 0 && TRIVY_CRITICAL == 0 )) || die "trivy gate failed: high=$TRIVY_HIGH critical=$TRIVY_CRITICAL"
echo "[trivy] total=$TRIVY_TOTAL high=$TRIVY_HIGH critical=$TRIVY_CRITICAL (gate: high+critical must be 0)"

if [[ "$SKIP_RUNTIME_VERIFY" != true ]]; then
  write_step "runtime verification"
  VERSION_OUTPUT=$(docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$IMAGE_ID" --version 2>&1) \
    || die "geo-smokescreen --version failed"
  VERSION_OUTPUT=$(printf '%s\n' "$VERSION_OUTPUT" | tr -d '\r' | awk '{$1=$1; print}')
  [[ -n "$VERSION_OUTPUT" ]] || die "geo-smokescreen --version produced no output"
  [[ "$VERSION_OUTPUT" == *"rev-$FORK_REV"* ]] || die "version string '$VERSION_OUTPUT' does not match rev-$FORK_REV"
  [[ "$VERSION_OUTPUT" != *"-dirty"* ]] || die "version string '$VERSION_OUTPUT' contains -dirty"
  echo "[version] $VERSION_OUTPUT"

  START_MS=$(date +%s%3N)
  set +e
  docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$IMAGE_ID" healthcheck --url http://127.0.0.1:1/healthz >/dev/null 2>&1
  HEALTHCHECK_RC=$?
  set -e
  ELAPSED_MS=$(( $(date +%s%3N) - START_MS ))
  (( HEALTHCHECK_RC != 0 )) || die "healthcheck against 127.0.0.1:1 must exit non-zero"
  (( ELAPSED_MS <= 8000 )) || die "healthcheck took ${ELAPSED_MS}ms (must be within ~2s plus docker overhead)"
  echo "[healthcheck] exit=$HEALTHCHECK_RC elapsed=${ELAPSED_MS}ms"

  entries=$(tar_entries "$ROOTFS_TAR")
  ! grep -Eq '\.go$|(^|/)testdata(/|$)|(^|/)deadline_vectors\.json$|^usr/local/go(/|$)' <<<"$entries" \
    || die "runtime filesystem check failed: toolchain/source/testdata present"
  echo "[runtime fs] exported rootfs has no toolchain, fork source or testdata"
fi

write_step "output LINK_CHECK_PROXY_IMAGE digest"
printf 'LINK_CHECK_PROXY_IMAGE=%s\n' "$IMAGE_ID" > "$ARTIFACTS/link-check-proxy-image.digest"
cat > "$ARTIFACTS/build-summary.txt" <<EOF
image=$IMAGE_ID
image_tag=$IMAGE_TAG
fork_rev=$FORK_REV
build_mode=$BUILD_MODE
repo_rev=$REPO_REV
builder=$BUILDER_REF
runtime=$RUNTIME_REF
govulncheck=$GVN_VERSION
govulncheck_docs=$GVN_DOCS
govulncheck_affecting=$GVN_AFFECTING
govulncheck_module_level=$GVN_MODULE_LEVEL
trivy_total=$TRIVY_TOTAL
trivy_high=$TRIVY_HIGH
trivy_critical=$TRIVY_CRITICAL
digest_semantics=immutable digest produced here; stable across business releases only via reuse of the same fork_rev image on the build host (docker build output itself is not byte-reproducible); consumed read-only by Jenkinsfile.prod LINK_CHECK_PROXY_IMAGE_DIGEST; image transfer/load is deployment handoff
EOF
if [[ -n "$REUSE_MISS_REASON" ]]; then
  echo "reuse_miss_reason=$REUSE_MISS_REASON" >> "$ARTIFACTS/build-summary.txt"
fi

echo
echo "LINK_CHECK_PROXY_IMAGE=$IMAGE_ID"
echo "[build] DONE. Artifacts in $ARTIFACTS"
