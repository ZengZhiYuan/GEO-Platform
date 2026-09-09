#!/usr/bin/env bats

# shellcheck disable=SC2030,SC2031
# （bats 的每个 @test 与其调用的 helper 在同一个子 shell 中执行；测试内
# export 的 MOCK_CALLS / SANDBOX 等在读取处必然可见。SC2030/2031 的
# “subshell 修改可能丢失”分析不适用于 bats 的隔离模型，属 info 级误报。）

# 代理 Bash 构建入口的单元测试：mock docker/git/tar，绝不触碰本机 Docker
# daemon；真实执行 build.sh、参数解析和 fail-fast 顺序。
#
# 正式验收命令（计划 Task 2 Step 2/7 与部署契约测试引用，固定运行镜像与
# jq 安装步骤）：
#   bash ops/link-check-proxy/scripts/tests/run-bats.sh
#
# mock 说明：docker mock 按子命令分派，模拟 pull/image inspect/create/export/
# run/build/save；govulncheck/syft/trivy 容器输出直接写入 -v /out 映射的宿主
# artifacts 目录。需要真实 jq 的场景走 PATH overlay（mock 在前、真实工具在后）；
# 证明“某工具不被需要”的场景走 PATH swap（mock 目录不含该工具）。

setup() {
  BUILD_SCRIPT="$BATS_TEST_DIRNAME/../build.sh"
  # BATS_TEST_TMPDIR 由 bats 自动清理，所有 sandbox/mock 都放在其下。
}

# PATH overlay：mock 目录在前，真实工具（jq 等）保留在 PATH 中。
# 安装 docker / git / tar 三个可执行 mock。
install_overlay_mocks() {
  local mock="$BATS_TEST_TMPDIR/mocks"
  mkdir -p "$mock"
  export MOCK_CALLS="$BATS_TEST_TMPDIR/docker.calls"
  : > "$MOCK_CALLS"

  cat > "$mock/docker" <<'MOCK'
#!/bin/sh
echo "docker $*" >> "$MOCK_CALLS"
cmd=$1
shift
case "$cmd" in
  version) exit 0 ;;
  info)
    case "$*" in
      *'{{.HTTPProxy}}'*)  printf '%s\n' "${MOCK_DOCKER_HTTP_PROXY:-}" ;;
      *'{{.HTTPSProxy}}'*) printf '%s\n' "${MOCK_DOCKER_HTTPS_PROXY:-}" ;;
      *'{{.NoProxy}}'*)    printf '%s\n' "${MOCK_DOCKER_NO_PROXY:-}" ;;
      *) exit 1 ;;
    esac
    exit 0 ;;
  pull)    exit 0 ;;
  rm)      exit 0 ;;
  create)  echo cid-mock; exit 0 ;;
  build)
    # 记录 <tag>|<builder>|<runtime>|<fork-digest> 状态行，供复用判定的
    # image inspect（label 查询）回读；save 只导出既有镜像，不产生新状态。
    prev=
    for arg in "$@"; do
      case "$prev" in
        -t) tag=$arg ;;
        --build-arg)
          case "$arg" in
            BUILDER_IMAGE=*) builder=${arg#BUILDER_IMAGE=} ;;
            RUNTIME_IMAGE=*) runtime=${arg#RUNTIME_IMAGE=} ;;
            FORK_DIGEST=*)   forkdigest=${arg#FORK_DIGEST=} ;;
          esac ;;
      esac
      prev=$arg
    done
    printf '%s|%s|%s|%s\n' "$tag" "$builder" "$runtime" "$forkdigest" >> "$MOCK_CALLS.state"
    exit 0 ;;
  save) exit 0 ;;
  image)
    # docker image inspect --format FMT REF
    [ "$1" = inspect ] || exit 1
    case "$3" in
      *'Config.User'*) echo 65532 ;;
      *'.Id}'*)        echo 'sha256:1111111111111111111111111111111111111111111111111111111111111111' ;;
      *'RepoDigests'*) echo '["registry.example/img@sha256:1111111111111111111111111111111111111111111111111111111111111111"]' ;;
      *'geo.link-check'*)
        # 复用判定的 label 组合查询：状态文件命中则回读 builder|runtime|fork-digest
        if [ "${MOCK_REUSE_LABEL_MISMATCH:-0}" = 1 ]; then
          printf '%s|%s|%s\n' \
            'registry.example/builder@sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee' \
            'registry.example/runtime@sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee' \
            'eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee'
          exit 0
        fi
        line=$(grep -F "$4|" "$MOCK_CALLS.state" 2>/dev/null | tail -n 1)
        if [ -z "$line" ]; then
          exit 1
        fi
        printf '%s\n' "$line" | cut -d'|' -f2-4
        exit 0 ;;
      *) exit 1 ;;
    esac
    exit 0 ;;
  export)
    # docker export CID -o FILE：写入 rootfs “清单”，由 tar mock 原样打印
    while [ "$#" -gt 0 ]; do
      if [ "$1" = "-o" ]; then out=$2; break; fi
      shift
    done
    printf 'usr/local/bin/geo-smokescreen\netc/ssl/certs/ca-certificates.crt\n' > "$out"
    exit 0 ;;
  run)
    # 解析 -v HOST:GUEST 得到宿主 artifacts 目录，再按容器命令标记写产物
    out_host=
    prev=
    for arg in "$@"; do
      if [ "$prev" = "-v" ]; then
        host=${arg%%:*}
        guest=${arg##*:}
        [ "$guest" = "/out" ] && out_host=$host
      fi
      prev=$arg
    done
    case "$*" in
      *'--version'*)
        # 模拟 versioninfo.Short()：二进制回显 build 阶段注入的 FORK_REV（7 位）
        # ——从 mock 记录的 docker build 参数取回，模拟“二进制输出注入值”。
        rev=$(grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS" | tail -n1 | cut -d= -f2)
        printf 'smokescreen version rev-%s\n' "${rev:-unknown}"
        exit 0 ;;
      *'healthcheck'*)
        exit 1 ;;
      *govulncheck.json*)
        if [ -n "${MOCK_GVN_FIXTURE:-}" ]; then
          cat "$MOCK_GVN_FIXTURE" > "$out_host/govulncheck.json"
        else
          : > "$out_host/govulncheck.json"
        fi ;;
      *spdx-json*)
        printf '{"spdxVersion":"SPDX-2.3","name":"mock-sbom"}\n' > "$out_host/geo-smokescreen.sbom.json" ;;
      *trivy-scan.json*)
        printf '{"Results":[]}\n' > "$out_host/trivy-scan.json" ;;
    esac
    exit 0 ;;
  *) exit 1 ;;
esac
MOCK
  chmod +x "$mock/docker"

  cat > "$mock/git" <<'MOCK'
#!/bin/sh
# build.sh 用 git rev-parse HEAD 记录 repo_rev（业务 HEAD 完整哈希，审计用）；
# 输出 40 位 hex，由 MOCK_GIT_REPO_REV 覆盖，默认全 a。
echo "${MOCK_GIT_REPO_REV:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
exit 0
MOCK
  chmod +x "$mock/git"

  cat > "$mock/date" <<'MOCK'
#!/bin/sh
# 运行时验证用 GNU date 的 %s%3N（毫秒）；alpine/busybox date 不支持该格式，
# 以秒值补零模拟。只影响健康检查 8 秒预算的计时精度，不影响其断言。
if [ "$1" = "+%s%3N" ]; then
  printf '%s000\n' "$(/bin/date +%s)"
  exit 0
fi
exec /bin/date "$@"
MOCK
  chmod +x "$mock/date"

  cat > "$mock/tar" <<'MOCK'
#!/bin/sh
# 仅支持 tar -tf FILE：FILE 即 docker export mock 写入的 rootfs 清单
if [ "$1" = "-tf" ]; then
  while IFS= read -r line; do echo "$line"; done < "$2"
  exit 0
fi
exit 1
MOCK
  chmod +x "$mock/tar"

  export PATH="$mock:$PATH"
}

# PATH swap：目录内只含 docker/tar mock 与少数真实工具软链，证明独立模式
# 不需要 git / jq / lock / fork / testdata。mock 脚本只用 shell 内建命令。
install_standalone_swap_mocks() {
  local swap="$BATS_TEST_TMPDIR/swap"
  mkdir -p "$swap"
  export MOCK_CALLS="$BATS_TEST_TMPDIR/docker.calls"
  : > "$MOCK_CALLS"
  cat > "$swap/docker" <<'MOCK'
#!/bin/sh
echo "docker $*" >> "$MOCK_CALLS"
cmd=$1
shift
case "$cmd" in
  version) exit 0 ;;
  rm)      exit 0 ;;
  create)  echo cid-mock; exit 0 ;;
  image)
    [ "$1" = inspect ] || exit 1
    case "$3" in
      *'Config.User'*) echo 65532 ;;
      *) exit 1 ;;
    esac
    exit 0 ;;
  export)
    while [ "$#" -gt 0 ]; do
      if [ "$1" = "-o" ]; then out=$2; break; fi
      shift
    done
    if [ -n "${MOCK_ROOTFS_LINES:-}" ]; then
      # 测试可注入“本次导出”的 rootfs 清单（如含 shell/Go/testdata 的不合规镜像）
      printf '%s\n' "$MOCK_ROOTFS_LINES" > "$out"
    else
      printf 'usr/local/bin/geo-smokescreen\netc/ssl/certs/ca-certificates.crt\n' > "$out"
    fi
    exit 0 ;;
  *) exit 1 ;;
esac
MOCK
  chmod +x "$swap/docker"
  cat > "$swap/tar" <<'MOCK'
#!/bin/sh
if [ "$1" = "-tf" ]; then
  while IFS= read -r line; do echo "$line"; done < "$2"
  exit 0
fi
exit 1
MOCK
  chmod +x "$swap/tar"
  # 脚本真实依赖的启动/清理命令（bash/dirname/rm/mkdir/grep/mktemp）以真实
  # 工具软链提供，避免 PATH mock 掩盖脚本自身依赖；git/jq 故意缺失。
  for tool in bash dirname rm mkdir grep mktemp; do
    ln -s "$(command -v "$tool")" "$swap/$tool"
  done
}

link_real_tool() {
  # 为 PATH swap 目录补上脚本在该路径真实需要的工具
  local dir=$1 tool=$2
  ln -s "$(command -v "$tool")" "$dir/$tool"
}

# 构造可写 sandbox：scripts/build.sh 与 Dockerfile 的拷贝 + 空 fork/testdata，
# 使脚本以 sandbox 为根运行而不触碰真实仓库。
setup_sandbox() {
  export SANDBOX="$BATS_TEST_TMPDIR/sandbox"
  mkdir -p "$SANDBOX/scripts" "$SANDBOX/artifacts" "$SANDBOX/fork" "$SANDBOX/testdata"
  cp "$BATS_TEST_DIRNAME/../build.sh" "$SANDBOX/scripts/build.sh"
  cp "$BATS_TEST_DIRNAME/../../Dockerfile" "$SANDBOX/Dockerfile"
  # 指纹计算要求 fork/ 有内容；默认放一个占位文件，空材料场景由专项测试删除
  echo 'package main' > "$SANDBOX/fork/main.go"
  export SB_BUILD_SCRIPT="$SANDBOX/scripts/build.sh"
}

write_locks() {
  # $1 = tag | valid ：builder 引用为 tag-only 或全部 digest-pinned
  local images
  if [ "$1" = tag ]; then
    images='{"builder":"registry.example/builder:2.1","runtime":"registry.example/runtime@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","resolved_at":"2026-09-03T00:00:00Z"}'
  else
    images='{"builder":"registry.example/builder@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","runtime":"registry.example/runtime@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","resolved_at":"2026-09-03T00:00:00Z"}'
  fi
  local tools='{"syft":"registry.example/syft@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","trivy":"registry.example/trivy@sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","govulncheck":"golang.org/x/vuln/cmd/govulncheck@v1.1.3","resolved_at":"2026-09-03T00:00:00Z"}'
  printf '%s\n' "$images" > "$SANDBOX/images.lock.json"
  printf '%s\n' "$tools" > "$SANDBOX/tools.lock.json"
}

write_gvn_fixture() {
  # 有效 govulncheck JSON stream：2 个文档、1 个 module-level finding（无
  # function trace，不触发 affecting=0 门禁）
  local fixture="$BATS_TEST_TMPDIR/gvn-valid.json"
  printf '%s\n' '{"config":{"goVersion":"go1.22.0"}}' '{"finding":{"osv":"GO-2024-0001","trace":[{"module":"golang.org/x/net","version":"v0.20.0"}]}}' > "$fixture"
  export MOCK_GVN_FIXTURE="$fixture"
}

# ──────────────────────────────────────────────────────────────────────
# 既有行为：help / 未知参数 / 缺工具 fail-fast
# ──────────────────────────────────────────────────────────────────────

@test "help can be read without Docker or jq" {
  run /bin/bash "$BUILD_SCRIPT" --help

  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: build.sh"* ]]
}

@test "unknown option is rejected before prerequisite checks" {
  run /bin/bash "$BUILD_SCRIPT" --not-a-real-option

  [ "$status" -ne 0 ]
  [[ "$output" == *"unknown argument"* ]]
}

@test "missing jq fails fast with a clear message before any pull or build" {
  # PATH swap（不含 jq）只证明 fail-fast 顺序；run 经由 /bin/bash 显式
  # 设置 PATH，避免 bats `run env PATH=...` 内部找不到 env 的 BW01/127 噪音。
  # 目录只含 docker/git/tar 拦截 stub + 脚本启动/清理所需的真实 bash/dirname/rm。
  local swap="$BATS_TEST_TMPDIR/missing-jq"
  mkdir -p "$swap"
  export MOCK_CALLS="$BATS_TEST_TMPDIR/missing-jq/calls"
  cat > "$swap/docker" <<'MOCK'
#!/bin/sh
echo "$0 $*" >> "$MOCK_CALLS"
[ "$1" = "version" ] && exit 0
exit 99
MOCK
  chmod +x "$swap/docker"
  for tool in git tar; do
    cat > "$swap/$tool" <<'MOCK'
#!/bin/sh
echo "$0 $*" >> "$MOCK_CALLS"
exit 99
MOCK
    chmod +x "$swap/$tool"
  done
  link_real_tool "$swap" bash
  link_real_tool "$swap" dirname
  link_real_tool "$swap" rm

  run /bin/bash -c 'PATH="$1"; shift; exec /bin/bash "$@"' _ "$swap" \
    "$BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 1 ]
  [[ "$output" == *"required command is not available: jq"* ]]
  # SC2314：bats 1.5+ 弃用裸 `!` 断言；用 run 捕获退出码断言
  run grep -Eq 'docker (pull|run|build)' "$MOCK_CALLS"
  [ "$status" -ne 0 ]
}

# ──────────────────────────────────────────────────────────────────────
# 供应链门禁回归（计划 Task 2 Step 1）
# ──────────────────────────────────────────────────────────────────────

@test "tag-only lock ref is rejected before any docker pull" {
  setup_sandbox
  write_locks tag
  install_overlay_mocks

  # 不带 --skip-pull：若顺序回归，docker pull 会被 mock 记录
  run /bin/bash "$SB_BUILD_SCRIPT" --skip-runtime-verify

  [ "$status" -eq 1 ]
  [[ "$output" == *"builder is tag-only (must be digest-pinned)"* ]]
  # SC2314：bats 1.5+ 弃用裸 `!` 断言；用 run 捕获退出码断言
  run grep -Eq 'docker (pull|run|build)' "$MOCK_CALLS"
  [ "$status" -ne 0 ]
}

@test "empty govulncheck JSON stream fails closed" {
  setup_sandbox
  write_locks valid
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 1 ]
  [[ "$output" == *"parsed 0 documents"* ]]
}

@test "successful mock build writes the immutable digest artifact" {
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 0 ]
  [[ "$output" == *"image contract check"* ]]
  [[ "$output" == *"LINK_CHECK_PROXY_IMAGE=sha256:"* ]]
  grep -Eq '^LINK_CHECK_PROXY_IMAGE=sha256:[a-f0-9]{64}$' \
    "$SANDBOX/artifacts/link-check-proxy-image.digest"
  [ -s "$SANDBOX/artifacts/build-summary.txt" ]
}

@test "runtime verification matches the fork content fingerprint" {
  # 版本串 = fork 内容指纹（与业务 git 输出解耦）；mock 二进制从 build 参数
  # 取回注入的 FORK_REV 回显，断言运行时验证通过且摘要记录 fork_rev/repo_rev。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull

  [ "$status" -eq 0 ]
  expected=$(cd "$SANDBOX" && { find fork testdata -type f -print; echo Dockerfile; } \
    | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -c1-7)
  [[ "$output" == *"[version] smokescreen version rev-$expected"* ]]
  grep -Eq "^fork_rev=$expected$" "$SANDBOX/artifacts/build-summary.txt"
  grep -Eq '^repo_rev=[0-9a-f]{40}$' "$SANDBOX/artifacts/build-summary.txt"
}

@test "fork content change produces a different FORK_REV" {
  # 同一 sandbox 改一个 fork 文件后重跑：MOCK_CALLS 会累积两次 docker build
  # 参数，故每次从捕获输出取最后一行（本次构建的 build-arg）再比较。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks
  printf 'package main\n' > "$SANDBOX/fork/main.go"

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  run grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  first=$(printf '%s\n' "$output" | tail -n1)
  [[ "$first" =~ ^FORK_REV=[0-9a-f]{7}$ ]]

  printf 'package main // changed\n' > "$SANDBOX/fork/main.go"
  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  run grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  second=$(printf '%s\n' "$output" | tail -n1)

  [ "$second" != "$first" ]
}

@test "empty fork/testdata fails fast instead of hashing empty input" {
  # 材料集合为空时 build.sh 必须以明确错误 fail-fast；禁止退化为对空 stdin
  # 求哈希产生恒定假指纹（消息含“no files”即证明走了空材料分支）。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks
  rm -f "$SANDBOX"/fork/* "$SANDBOX"/testdata/*

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 1 ]
  [[ "$output" == *"fork/testdata contain no files"* ]]
}

@test "race gate excludes the live upstream probe but keeps local cmd security tests" {
  # 防止回归为 `go test -race ./...`：该命令会运行唯一依赖 Stripe/AWS
  # 公网连通性的 TestSmokescreenIntegration，令正常 CI 受外网波动影响。
  # 常规门禁必须先用 nointegration 跑全部确定性包测试，再只补回
  # integration_test.go 中四项完全本地的 cmd 安全测试。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 0 ]
  run grep -F -- 'go test -race -tags nointegration ./... -count=1' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  run grep -F -- 'go test -race ./cmd -count=1 -run "^(TestInvalidUpstreamProxyConfiguration|TestClientHalfCloseConnection|TestCRLEnforcement|TestGeoDeadlineGateThroughConfigFile)$"' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  run grep -F -- 'go vet ./...' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
}

@test "networked tool containers inherit a loopback daemon proxy over host networking" {
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks
  export MOCK_DOCKER_HTTP_PROXY='http://127.0.0.1:7897'
  export MOCK_DOCKER_HTTPS_PROXY='http://127.0.0.1:7897'
  export MOCK_DOCKER_NO_PROXY='localhost,127.0.0.1,::1'

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 0 ]
  # 仅两个需要联网的工具容器走 host 网络并继承 daemon 代理；Go race/vet、
  # syft、镜像契约和运行时检查保持默认 Docker 网络。
  local proxy_args='--network host -e HTTP_PROXY=http://127.0.0.1:7897 -e http_proxy=http://127.0.0.1:7897 -e HTTPS_PROXY=http://127.0.0.1:7897 -e https_proxy=http://127.0.0.1:7897 -e NO_PROXY=localhost,127.0.0.1,::1 -e no_proxy=localhost,127.0.0.1,::1'
  run grep -Fc -- "$proxy_args" "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  [ "$output" -eq 2 ]
  run grep -F -- 'govulncheck.json' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  run grep -F -- 'trivy-scan.json' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
}

@test "--contract-check-image runs standalone without git/jq/locks/source and keeps artifacts" {
  # sandbox 只含 build.sh + Dockerfile + artifacts（无 lock/fork/testdata），
  # PATH swap 只含 docker/tar mock 与真实 grep/rm/mkdir → 任何对
  # git/jq/lock/fork/testdata 的依赖都会立即暴露
  export SANDBOX="$BATS_TEST_TMPDIR/sandbox"
  mkdir -p "$SANDBOX/scripts" "$SANDBOX/artifacts"
  cp "$BATS_TEST_DIRNAME/../build.sh" "$SANDBOX/scripts/build.sh"
  cp "$BATS_TEST_DIRNAME/../../Dockerfile" "$SANDBOX/Dockerfile"
  SB_BUILD_SCRIPT="$SANDBOX/scripts/build.sh"
  install_standalone_swap_mocks

  echo keep-me > "$SANDBOX/artifacts/marker"

  run /bin/bash -c 'PATH="$1"; shift; exec /bin/bash "$@"' _ "$BATS_TEST_TMPDIR/swap" \
    "$SB_BUILD_SCRIPT" --contract-check-image 'registry.example/proxy@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'

  [ "$status" -eq 0 ]
  [[ "$output" == *"[contract] PASS"* ]]
  [ -f "$SANDBOX/artifacts/marker" ]
  # SC2314：bats 1.5+ 弃用裸 `!` 断言；用 run 捕获退出码断言
  run grep -Eq 'docker (pull|run|build)' "$MOCK_CALLS"
  [ "$status" -ne 0 ]
}

@test "--contract-check-image never reuses a stale rootfs.tar (re-exports and rejects a non-compliant image)" {
  # 审核 P1：预置“合规”旧 rootfs.tar，本次传入的镜像实际含 shell/Go/testdata。
  # 独立模式若复用旧 tar 会错误 PASS（绕过）；必须重新 export 并以新文件系统
  # 判 fail，且不得删除或改写 artifacts 中已有的 rootfs.tar。
  export SANDBOX="$BATS_TEST_TMPDIR/sandbox"
  mkdir -p "$SANDBOX/scripts" "$SANDBOX/artifacts"
  cp "$BATS_TEST_DIRNAME/../build.sh" "$SANDBOX/scripts/build.sh"
  cp "$BATS_TEST_DIRNAME/../../Dockerfile" "$SANDBOX/Dockerfile"
  SB_BUILD_SCRIPT="$SANDBOX/scripts/build.sh"
  install_standalone_swap_mocks

  # 旧产物：合规清单（若被复用则契约检查会通过）
  printf 'usr/local/bin/geo-smokescreen\netc/ssl/certs/ca-certificates.crt\n' \
    > "$SANDBOX/artifacts/rootfs.tar"
  # 本次镜像导出：合规两项 + shell / Go 工具链 / testdata
  export MOCK_ROOTFS_LINES=$'usr/local/bin/geo-smokescreen\netc/ssl/certs/ca-certificates.crt\nbin/bash\nusr/local/go\ntestdata/x.txt'

  run /bin/bash -c 'PATH="$1"; shift; exec /bin/bash "$@"' _ "$BATS_TEST_TMPDIR/swap" \
    "$SB_BUILD_SCRIPT" --contract-check-image 'registry.example/proxy@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'

  [ "$status" -eq 1 ]
  [[ "$output" == *"image contract violations"* ]]
  [[ "$output" == *"bin/bash"* ]]
  # SC2314：bats 1.5+ 弃用裸 `!` 断言；用 run 捕获退出码断言
  run grep -q 'docker export' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  # 原有 rootfs.tar 必须原样保留（未被删除、未被新导出内容覆盖）
  [ -f "$SANDBOX/artifacts/rootfs.tar" ]
  run grep -q 'bin/bash' "$SANDBOX/artifacts/rootfs.tar"
  [ "$status" -ne 0 ]
}

# ──────────────────────────────────────────────────────────────────────
# 复用既有镜像：同 fork_rev 且锁 label 一致时跳过 docker build
# （digest 稳定契约：docker build 每次执行都注入新构建身份元数据，digest
# 不是 fork 内容的函数；复用本机既有镜像及其 Id 才让跨业务发布 no-op）
# ──────────────────────────────────────────────────────────────────────

@test "reusing an existing image skips docker build and keeps the digest stable" {
  # 同 sandbox（材料不变）连续两次完整构建：第二次必须命中复用——不再调用
  # docker build（计数 == 1 是关键断言，防止实现误回退 cold）、build-summary
  # 记录 build_mode=reused、digest 产物与第一次逐字节一致、运行时验证仍通过
  # （复用镜像内嵌版本串 = 当前 fork_rev）。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull
  [ "$status" -eq 0 ]
  [[ "$output" == *"mode=cold"* ]]
  grep -Eq '^build_mode=cold$' "$SANDBOX/artifacts/build-summary.txt"
  cp "$SANDBOX/artifacts/link-check-proxy-image.digest" "$BATS_TEST_TMPDIR/digest-run1"

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull
  [ "$status" -eq 0 ]
  [[ "$output" == *"mode=reused"* ]]
  grep -Eq '^build_mode=reused$' "$SANDBOX/artifacts/build-summary.txt"
  run grep -c '^docker build ' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  [ "$output" -eq 1 ]
  cmp -s "$BATS_TEST_TMPDIR/digest-run1" "$SANDBOX/artifacts/link-check-proxy-image.digest"
}

@test "label mismatch (stale image) falls back to a cold docker build" {
  # 复用条件同时要求 builder/runtime/fork-digest 三个 label 与当前锁引用及
  # 指纹一致：label 不匹配（如锁引用已更新而镜像陈旧）必须走 cold 重建，
  # 不得静默复用陈旧镜像。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  export MOCK_REUSE_LABEL_MISMATCH=1

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  [[ "$output" == *"reuse_miss_reason=label_mismatch"* ]]
  grep -Eq '^build_mode=cold$' "$SANDBOX/artifacts/build-summary.txt"
  grep -Eq '^reuse_miss_reason=label_mismatch$' "$SANDBOX/artifacts/build-summary.txt"
  run grep -c '^docker build ' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  [ "$output" -eq 2 ]
}

@test "--no-reuse forces a cold rebuild even when a reusable image exists" {
  # 逃生旗标：即使本机存在同 fork_rev 且 label 一致的镜像也必须全量重建。
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify --no-reuse
  [ "$status" -eq 0 ]
  [[ "$output" == *"reuse_miss_reason=forced"* ]]
  grep -Eq '^build_mode=cold$' "$SANDBOX/artifacts/build-summary.txt"
  grep -Eq '^reuse_miss_reason=forced$' "$SANDBOX/artifacts/build-summary.txt"
  run grep -c '^docker build ' "$MOCK_CALLS"
  [ "$status" -eq 0 ]
  [ "$output" -eq 2 ]
}
