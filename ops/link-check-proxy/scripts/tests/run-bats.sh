#!/usr/bin/env bash
# Reproducible Bats acceptance run for build.bats — the single command the
# implementation plan (Task 2 Step 2 / Step 7) and the deployment contract
# test refer to:
#
#   bash ops/link-check-proxy/scripts/tests/run-bats.sh
#
# Why this wrapper: the upstream bats/bats:1.11.1 image ships no jq, while
# build.bats executes the real build.sh, whose lock / govulncheck / trivy
# gates parse JSON with jq (jq is a documented host prerequisite of the proxy
# build).
#
# What is pinned here, and the honest limits of that pin:
#   * BATS_IMAGE  — bats/bats:1.11.1 resolved to its Docker Hub manifest
#     digest on 2026-09-03 (base alpine 3.20.3). Digest-pinned pulls are
#     content-addressed, so the runner image content cannot drift, even if
#     the mutable :1.11.1 tag is republished.
#   * JQ_PIN      — jq=1.7.1-r0, the version the image's own alpine 3.20
#     release repositories served on 2026-09-03. The apk repositories of the
#     digest-pinned image are fixed by the image content itself; if alpine
#     later removes or bumps 1.7.1-r0 the run fails loudly instead of
#     silently changing the JSON tooling under the tests.
#   * Not pinned — the set of bats internals behind BATS_IMAGE (bats itself,
#     busybox/coreutils) beyond the image digest, and future jq security
#     rebuilds of the 1.7.1 series (r1, ...), which must be re-resolved here.
#
# Requirements: docker with a reachable daemon and network access to fetch
# the pinned image and the jq package. The suite never contacts the host
# docker daemon for image operations — docker/git/tar are mocked inside the
# tests.

set -euo pipefail

SCRIPT_DIR=$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(CDPATH="" cd -- "$SCRIPT_DIR/../../../.." && pwd -P)
BATS_IMAGE="bats/bats@sha256:e56e7c49087cb766b1ba9c5732b8f5402d289252d52f64e1eefb88269f74125c"
JQ_PIN="jq=1.7.1-r0"
BATS_FILE="ops/link-check-proxy/scripts/tests/build.bats"

# Git Bash on Windows would otherwise convert the container-side mount target
# (/repo) into a Windows path. No-op on Linux/macOS.
export MSYS_NO_PATHCONV=1

docker run --rm -v "$REPO_ROOT:/repo:ro" -w /repo \
  --entrypoint sh "$BATS_IMAGE" -c \
  "apk add --quiet --no-cache '$JQ_PIN' >/dev/null && bats /repo/$BATS_FILE"
