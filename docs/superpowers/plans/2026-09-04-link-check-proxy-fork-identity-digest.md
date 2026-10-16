# 代理 fork 身份绑定（业务发布不再重建代理）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将代理镜像的版本身份从「业务仓库 HEAD」改为「fork 构建材料的内容指纹」，使 fork 未变时跨业务发布镜像 digest 稳定、代理不重建。

**Architecture:** `build.sh` 计算 fork/ + testdata/ 全部文件 + Dockerfile 的确定性 sha256 指纹（相对路径 + `LC_ALL=C sort`），取前 7 位作为 `FORK_REV` 注入二进制版本串并驱动镜像 tag、运行时验证与摘要；业务 HEAD 改为仅记录 `repo_rev`（完整 40 位 hex）用于审计。供应链门禁顺序、Jenkinsfile、Compose、生产流程全部不变。

**Tech Stack:** Bash（GNU coreutils：find/sort/xargs/sha256sum）、Dockerfile build-arg、bats（alpine 容器内运行）、pytest 部署契约。

**规格：** `docs/superpowers/specs/2026-09-04-link-check-proxy-fork-identity-digest-design.md`

## Global Constraints

- 全量门禁顺序不变：lock 校验 → pull+digest → Go race/vet → govulncheck → 构建 → 镜像契约 → SBOM → trivy → 运行时验证 → digest 产物。
- 指纹材料 = `fork/` + `testdata/` 全部文件 + `Dockerfile`；相对路径（以 PROXY_DIR 为基准 `cd` 后 find）、`LC_ALL=C sort` 保证跨机器确定性；取 sha256 前 7 位。
- `fork/`+`testdata/` 无任何文件时必须 fail-fast（禁止退化为空 stdin 哈希）。
- `FORK_REV` 必须匹配 `^[0-9a-f]{7}$`；`REPO_REV` 必须匹配 `^[0-9a-f]{40}$`。
- `versioninfo.Short()` 固定 7 位截断显示契约不变（fork/vendor/.../versioninfo/short.go）。
- 产物契约不变：`LINK_CHECK_PROXY_IMAGE=sha256:<64hex>` 写入 `artifacts/link-check-proxy-image.digest`。
- 不改 Jenkinsfile / Jenkinsfile.prod / docker-compose.yml / 运行时二进制行为 / deadline 协议。
- Windows 本机无法运行 bats（需 Docker daemon）：bats 验收在 Ubuntu/WSL 环境执行 `bash ops/link-check-proxy/scripts/tests/run-bats.sh`。

---

### Task 1: 更新 build.bats——新行为测试先行（Red）

**Files:**
- Modify: `ops/link-check-proxy/scripts/tests/build.bats`

**Interfaces:**
- Consumes: 现有 `setup_sandbox` / `install_overlay_mocks` / `write_locks` / `write_gvn_fixture` helper。
- Produces: 三个新测试用例（指纹匹配、内容变化→指纹变化、空材料 fail-fast）与两个 mock 新契约：git mock 输出 40 位 hex（`MOCK_GIT_REPO_REV` 可覆盖）；docker mock 的 `--version` 分支从 `MOCK_CALLS` 取回 `FORK_REV=<hex>` 注入值回显。

- [ ] **Step 1: setup_sandbox 增加 fork 占位文件**

`setup_sandbox()` 末尾（`export SB_BUILD_SCRIPT=...` 之前）加一行：

```bash
  # 指纹计算要求 fork/ 有内容；默认放一个占位文件，空材料场景由专项测试删除
  echo 'package main' > "$SANDBOX/fork/main.go"
```

- [ ] **Step 2: git mock 改为输出 40 位 hex（repo_rev 语义）**

`install_overlay_mocks()` 中的 git mock 整体替换为：

```bash
  cat > "$mock/git" <<'MOCK'
#!/bin/sh
# build.sh 只用 git rev-parse HEAD 记录 repo_rev（业务 HEAD 完整哈希，审计用）；
# 输出 40 位 hex，由 MOCK_GIT_REPO_REV 覆盖，默认全 a。
echo "${MOCK_GIT_REPO_REV:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
exit 0
MOCK
```

- [ ] **Step 3: docker mock 的 `--version` 分支改为取回 FORK_REV**

`install_overlay_mocks()` 的 docker mock 中，`case "$*" in` 的 `*'--version'*)` 分支替换为：

```bash
      *'--version'*)
        # 模拟 versioninfo.Short()：二进制回显 build 阶段注入的 FORK_REV（7 位）
        # ——从 mock 记录的 docker build 参数取回，模拟“二进制输出注入值”。
        rev=$(grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS" | tail -n1 | cut -d= -f2)
        printf 'smokescreen version rev-%s\n' "${rev:-unknown}"
        exit 0 ;;
```

（`*'healthcheck'*` 分支与其余分支不变。）

- [ ] **Step 4: 改写运行时验证测试为「指纹匹配」场景**

将现有 `@test "runtime verification tolerates a git rev longer than versioninfo's 7-char display"`（整块，含注释）替换为：

```bats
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
```

- [ ] **Step 5: 新增「内容变化 → 指纹变化」用例**

紧接上一个测试之后新增：

```bats
@test "fork content change produces a different FORK_REV" {
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks
  printf 'package main\n' > "$SANDBOX/fork/main.go"

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  run grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS" | tail -n1
  [ "$status" -eq 0 ]
  first="$output"

  printf 'package main // changed\n' > "$SANDBOX/fork/main.go"
  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  run grep -o 'FORK_REV=[0-9a-f]*' "$MOCK_CALLS" | tail -n1
  [ "$status" -eq 0 ]
  [ "$output" != "$first" ]
}
```

- [ ] **Step 6: 新增「空材料 fail-fast」用例**

紧接其后新增：

```bats
@test "empty fork/testdata fails fast instead of hashing empty input" {
  setup_sandbox
  write_locks valid
  write_gvn_fixture
  install_overlay_mocks
  rm -f "$SANDBOX"/fork/* "$SANDBOX"/testdata/*

  run /bin/bash "$SB_BUILD_SCRIPT" --skip-pull --skip-runtime-verify

  [ "$status" -eq 1 ]
  [[ "$output" == *"fork/testdata contain no files"* ]]
}
```

- [ ] **Step 7: 运行 bats 确认新测试失败（Red）**

在 Ubuntu/WSL 环境执行：`bash ops/link-check-proxy/scripts/tests/run-bats.sh`

预期：新增/改写的三个测试失败（旧 build.sh 仍注入 `GIT_REV`、无 `FORK_REV` 概念；mock 回显 `rev-unknown` 或 grep 不到 `FORK_REV=`）；其余既有测试仍通过。

- [ ] **Step 8: 提交**

```bash
git add ops/link-check-proxy/scripts/tests/build.bats
git commit -m "test(link-check-proxy): 代理版本身份改为 fork 指纹的 bats 用例（Red）"
```

---

### Task 2: 实现 build.sh 指纹注入与 Dockerfile 改名（Green）

**Files:**
- Modify: `ops/link-check-proxy/scripts/build.sh`（SHORT_REV 块、build-arg、运行时验证、build-summary 共 4 处）
- Modify: `ops/link-check-proxy/Dockerfile`（ARG 改名与注释）

**Interfaces:**
- Consumes: Task 1 的 bats mock 契约（docker `--version` 分支 grep `FORK_REV=`；git mock 输出 40 位 hex）。
- Produces: build.sh 变量 `FORK_REV`（7 位 hex）、`REPO_REV`（40 位 hex）、`IMAGE_TAG=geo-smokescreen:local-$FORK_REV`；Dockerfile `ARG FORK_REV`。

- [ ] **Step 1: 替换 build.sh 的版本号计算块**

将 [build.sh](ops/link-check-proxy/scripts/build.sh) 中现有整块（含注释）：

```bash
# 版本号长度契约：二进制内嵌版本经 versioninfo.Short() 固定截断为 7 位
# （fork/vendor/.../versioninfo/short.go），而 git rev-parse --short 的最小唯一
# 前缀长度随仓库对象数变化（大仓库可为 8+ 位，实测 rev-ded469d5 对不上
# rev-ded469d）。取完整哈希前 7 位，与显示契约对齐，保证运行时验证恒成立。
SHORT_REV=$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)
SHORT_REV=${SHORT_REV:0:7}
[[ "$SHORT_REV" =~ ^[0-9a-f]{7}$ ]] || die "cannot determine a valid 7-hex git revision (got '${SHORT_REV:-empty}')"
IMAGE_TAG="geo-smokescreen:local-$SHORT_REV"
```

替换为：

```bash
# 版本身份契约：二进制内嵌版本经 versioninfo.Short() 固定截断为 7 位
# （fork/vendor/.../versioninfo/short.go）。版本串绑定 fork 构建材料的确定性
# 内容指纹（fork/ + testdata/ 全部文件 + Dockerfile；相对路径 + LC_ALL=C 排序
# 保证跨机器确定性），与业务仓库 HEAD 解耦：fork 未变时跨业务发布镜像 digest
# 稳定、代理不重建；业务提交由 repo_rev 单独记录（Jenkins BUILD_COMMIT 不变）。
FORK_FINGERPRINT=$(cd "$PROXY_DIR" && { find fork testdata -type f -print; echo Dockerfile; } \
  | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -c1-7)
FORK_MATERIALS=$(cd "$PROXY_DIR" && find fork testdata -type f | wc -l | tr -d ' ')
(( FORK_MATERIALS > 0 )) || die "fork/testdata contain no files; cannot compute a content fingerprint"
FORK_REV="$FORK_FINGERPRINT"
[[ "$FORK_REV" =~ ^[0-9a-f]{7}$ ]] || die "cannot compute a valid 7-hex fork fingerprint (got '${FORK_REV:-empty}')"
REPO_REV=$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)
[[ "$REPO_REV" =~ ^[0-9a-f]{40}$ ]] || die "cannot determine the business repo HEAD (got '${REPO_REV:-empty}')"
IMAGE_TAG="geo-smokescreen:local-$FORK_REV"
```

- [ ] **Step 2: docker build 参数改名**

`docker build` 调用中的 `--build-arg "GIT_REV=$SHORT_REV"` 改为：

```bash
  --build-arg "FORK_REV=$FORK_REV" \
```

- [ ] **Step 3: 运行时验证比较目标改为 FORK_REV**

`[[ "$VERSION_OUTPUT" == *"rev-$SHORT_REV"* ]] || die "version string '$VERSION_OUTPUT' does not match rev-$SHORT_REV"` 改为：

```bash
  [[ "$VERSION_OUTPUT" == *"rev-$FORK_REV"* ]] || die "version string '$VERSION_OUTPUT' does not match rev-$FORK_REV"
```

- [ ] **Step 4: build-summary 字段替换**

`build-summary.txt` 生成块中 `git_rev=$SHORT_REV` 一行替换为两行：

```bash
fork_rev=$FORK_REV
repo_rev=$REPO_REV
```

- [ ] **Step 5: Dockerfile ARG 改名**

[ops/link-check-proxy/Dockerfile](ops/link-check-proxy/Dockerfile) 中：

```dockerfile
ARG GIT_REV=unknown
```

改为：

```dockerfile
ARG FORK_REV=unknown
```

同一 RUN 块内 ldflags 的 `${GIT_REV}` 改为 `${FORK_REV}`，并把该块上方注释最后一句
「Revision stays injected via -X.」改为「FORK_REV is the fork content fingerprint
(fork/ + testdata/ + this Dockerfile), decoupled from the business repo HEAD so
business-only releases keep a stable digest. Revision stays injected via -X.」

- [ ] **Step 6: 语法检查**

在仓库根执行：

```bash
bash -n ops/link-check-proxy/scripts/build.sh
```

预期：无输出、退出 0。

- [ ] **Step 7: 运行 bats 确认全绿（Green）**

在 Ubuntu/WSL 环境执行：`bash ops/link-check-proxy/scripts/tests/run-bats.sh`

预期：全部用例通过（含 Task 1 新增三个与既有全部）。

- [ ] **Step 8: 提交**

```bash
git add ops/link-check-proxy/scripts/build.sh ops/link-check-proxy/Dockerfile
git commit -m "feat(link-check-proxy): 代理版本身份绑定 fork 内容指纹，业务发布不再重建代理"
```

---

### Task 3: 文档同步与部署契约回归

**Files:**
- Modify: `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`（两处预期说明）
- Modify: `docs/change-notes/work-link-check-controlled-proxy.md`（新条目）
- 回归：`backend/tests/test_deployment_contract.py`、`backend/tests/test_link_check_proxy_deployment_contract.py`（预期无改动）

**Interfaces:**
- Consumes: Task 2 的最终行为（fork 未变 → digest 稳定 no-op；fork/锁文件变 → 重建）。

- [ ] **Step 1: 手册「步骤 6.1」预期说明替换**

将 6.1 节末尾一段：

```text
每次新 Tag 构建都会产生新的代理镜像 digest（版本串绑定仓库提交，即使 fork
代码未改动也会变化），代理容器会被重建一次、约十几秒；同一 Tag 重复构建
digest 不变、代理 no-op 不重启。
```

替换为：

```text
代理镜像 digest 只随代理自身材料变化：fork 源码 / testdata / Dockerfile 未变
时，即使业务代码发布新 Tag，digest 也保持稳定、代理 no-op 不重建；fork 或
builder/runtime 锁引用变更时才按 Compose 语义重建一次（约十几秒）。同一 Tag
重复构建 digest 亦不变。
```

- [ ] **Step 2: 手册「后续普通升级」对应段落替换**

将「代理镜像每次发布都会全量重建（供应链门禁按发布重跑），且新 Tag 的版本串绑定仓库提交导致 digest 必然变化——即使 fork 代码未改动，代理也会按 Compose 语义重建一次（约十几秒；固定 IP 与防火墙规则不变，专用 Worker 由 `depends_on: service_healthy` 保护，代理恢复 healthy 前不启动）。同一 Tag 重复构建 digest 不变、代理 no-op。」替换为：

```text
供应链门禁仍按发布全量重跑；代理镜像 digest 只随代理自身材料变化——fork
源码 / testdata / Dockerfile 未变时，业务发布不改变 digest，代理 no-op 不重建；
fork 或 builder/runtime 锁引用变更时才按 Compose 语义重建一次（约十几秒；
固定 IP 与防火墙规则不变，专用 Worker 由 `depends_on: service_healthy` 保护，
代理恢复 healthy 前不启动）。同一 Tag 重复构建 digest 亦不变。
```

- [ ] **Step 3: change-note 新条目**

在 `docs/change-notes/work-link-check-controlled-proxy.md` 末尾追加：

```markdown
---

## 2026-09-04 追加：代理版本身份绑定 fork 内容指纹（业务发布不再重建代理）

**规格：** `docs/superpowers/specs/2026-09-04-link-check-proxy-fork-identity-digest-design.md`

- **背景：** 版本串原绑定业务仓库 HEAD，业务发布必然改变 digest → 代理每次
  发布被重建一次，与实际内容无关。
- **变更：** `build.sh` 计算 fork/ + testdata/ + Dockerfile 的确定性 sha256
  指纹（相对路径 + LC_ALL=C 排序，前 7 位）作为 `FORK_REV`，驱动版本串注入、
  镜像 tag、运行时验证与 build-summary（`fork_rev`；新增 `repo_rev` 记录业务
  HEAD 完整哈希）。`Dockerfile` 的 `GIT_REV` 改名 `FORK_REV`。供应链门禁顺序、
  Jenkinsfile、Compose、生产 digest 批准流不变。
- **测试：** build.bats 新增指纹匹配/内容变化/空材料 fail-fast 三用例（全套
  `run-bats.sh`）；部署契约 pytest 回归。
- **部署影响：** fork 未变时业务发布代理 no-op 不重建；fork 或锁文件变更时
  按 Compose 语义重建一次。手册 6.1 与「后续普通升级」预期说明已同步。
```

- [ ] **Step 4: 部署契约 pytest 回归**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_deployment_contract.py backend/tests/test_link_check_proxy_deployment_contract.py -q
```

预期：全部通过（Jenkinsfile 未改动，不应有任何失败）。

- [ ] **Step 5: 仓库卫生检查**

```bash
git diff --check
git status --short
```

预期：diff 无空白错误；改动仅限本计划列出的 5 个文件（build.bats、build.sh、Dockerfile、部署手册、change-note）与规格文件。

- [ ] **Step 6: 提交**

```bash
git add "docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md" docs/change-notes/work-link-check-controlled-proxy.md docs/superpowers/specs/2026-09-04-link-check-proxy-fork-identity-digest-design.md
git commit -m "docs(geo-monitoring): 代理 fork 身份绑定规格、手册与变更记录"
```

---

## 真机验收（实现合入 test 并打新 Tag 后，由运维执行）

1. 连续两次业务发布（两个不同业务 Tag，fork 未变）：第二次 `Link Check Proxy Image` 产物 `link-check-proxy-image.digest` 与第一次相同；Deploy 日志代理 no-op、不重建。
2. 修改 fork 内任一文件（如注释）后发布：digest 变化，代理重建一次并恢复 healthy。
3. `docker run --rm --entrypoint /usr/local/bin/geo-smokescreen <digest> --version` 输出与 build-summary 的 `fork_rev` 一致；`repo_rev` 等于本次业务 HEAD。
