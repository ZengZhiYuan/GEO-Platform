# syntax=docker/dockerfile:1
# =============================================================================
# geo-smokescreen 最小代理镜像（Task 9 供应链门禁）
# -----------------------------------------------------------------------------
# 构建契约：
#   * 所有基础镜像引用为 digest-only（name@sha256:...），由
#     scripts/build.sh 校验 images.lock.json / tools.lock.json 后以
#     build-arg 注入；本文件禁止出现 tag / latest。
#   * builder 阶段仅产出静态二进制：-mod=vendor（只使用 vendored 依赖）、
#     CGO_ENABLED=0（纯静态）、-trimpath（可复现路径）。
#   * 最终阶段 = distroless static nonroot：USER 65532，仅二进制 + CA 证书，
#     无 shell / Go 工具链 / git / 源码 / 测试数据。
#   * Go unit/race/vet 与 govulncheck 门禁在 scripts/build.sh 中于镜像
#     构建之前执行（固定顺序：lock → race/vet → govulncheck → 静态二进制 →
#     最终镜像 → SBOM → trivy → 运行时验证 → digest 输出）。
# =============================================================================

ARG BUILDER_IMAGE
ARG RUNTIME_IMAGE

# ---- builder：静态二进制（仅构建产物 /out/geo-smokescreen 流出） ------------
FROM ${BUILDER_IMAGE} AS builder

WORKDIR /src/fork
COPY fork/ ./
# 测试套件依赖 testdata 相对路径（../../../testdata/deadline_vectors.json）
COPY testdata/ ../testdata/

ARG FORK_REV=unknown
# Deterministic version string (review Fix round 1 / Important 1): the
# vendored versioninfo defaults DirtyBuild=false (see PATCHES.md), so a
# container build without .git metadata reports exactly "rev-<FORK_REV>"
# instead of an unconditional, meaningless "-dirty" suffix. The -X linker
# flag only accepts string variables and cannot override the bool
# DirtyBuild, hence the vendored default. FORK_REV is the fork content
# fingerprint (fork/ + testdata/ + this Dockerfile), decoupled from the
# business repo HEAD so business-only releases keep a stable digest.
# Revision stays injected via -X.
RUN CGO_ENABLED=0 go build \
        -mod=vendor \
        -trimpath \
        -ldflags "-s -w -X github.com/carlmjohnson/versioninfo.Revision=${FORK_REV}" \
        -o /out/geo-smokescreen \
        .

# ---- final：最小 non-root runtime（distroless static-debian12，UID 65532） --
FROM ${RUNTIME_IMAGE}

# 阶段内重声明顶层 ARG（顶层 ARG 只作用于 FROM 指令，不重新声明则此处值为
# 空）：build.sh 以锁引用与 fork 内容指纹做既有镜像复用判定（跳过 docker
# build 以保持跨业务发布 digest 稳定），label 值字符集已被 build.sh 的
# assert_digest_ref 限定（无空格/引号/换行），双引号展开即可。若缺省 build-arg
# 注入，label 为空字符串 → 该镜像永不满足复用条件，只多一次冷构建，fail-safe。
ARG BUILDER_IMAGE
ARG RUNTIME_IMAGE
ARG FORK_DIGEST
LABEL geo.link-check.builder="$BUILDER_IMAGE"
LABEL geo.link-check.runtime="$RUNTIME_IMAGE"
LABEL geo.link-check.fork-digest="$FORK_DIGEST"

COPY --from=builder /out/geo-smokescreen /usr/local/bin/geo-smokescreen

USER 65532

ENTRYPOINT ["/usr/local/bin/geo-smokescreen"]
