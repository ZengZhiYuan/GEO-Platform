# Link Check Proxy Bash Build Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 Ubuntu Jenkins Agent 以 Bash 完成受控代理镜像构建，同时保留全部供应链门禁和不可变 digest 交付契约。

**Architecture:** 新的 `build.sh` 是唯一构建编排入口，宿主只提供 Bash、Docker、Git、tar、jq；Go 检查、govulncheck、SBOM 和 Trivy 都继续运行在 lock 文件指定的 digest-pinned 容器中。Jenkins 只调用 Bash，生产流水线继续只消费已批准 digest，不重新构建代理。

**Tech Stack:** Bash、jq、Docker CLI、Go builder container、Syft、Trivy、pytest、Bats、Jenkins Declarative Pipeline。

**Spec:** `docs/superpowers/specs/2026-09-03-link-check-proxy-bash-build-design.md`

## Global Constraints

- 不减少或绕过镜像 lock、Go race/vet、govulncheck、镜像契约、SBOM、Trivy、运行时校验和不可变 digest 输出。
- `build.sh` 必须在开始构建前检查 `bash`、Docker CLI/daemon、Git、tar、jq 和所需目录；错误不得泄漏凭据。
- 构建产物路径和名称保持 `ops/link-check-proxy/artifacts/`、`link-check-proxy-image.digest`、`build-summary.txt` 不变。
- Jenkins 不再检测、安装或调用 `pwsh` / `powershell`。
- 不修改 `Jenkinsfile.prod` 的生产离线部署与批准 digest 流程。
- 不自动提交、推送、合并或创建 PR；每个任务结束仅运行验证并检查 diff。

---

### Task 1: 锁定 Bash 构建入口与 Jenkins 调用契约

**Files:**
- Modify: `backend/tests/test_deployment_contract.py`
- Test: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Consumes: 仓库根 `Jenkinsfile`、`ops/link-check-proxy/scripts/build.sh`。
- Produces: 对 Bash 入口、必要前置工具、产物名称、关键安全门禁及 Jenkins 无 PowerShell 依赖的静态契约。

- [x] **Step 1: 写失败的部署契约测试**

在 `test_deployment_contract.py` 新增 `test_jenkins_uses_bash_proxy_build_without_powershell`：提取
`stage('Link Check Proxy Image')` 至 `stage('Deploy')` 之间的文本，断言其中包含
`bash scripts/build.sh`，且不包含 `pwsh`、`powershell`、`build.ps1`。

新增 `test_link_check_proxy_bash_build_declares_required_gates`，读取
`ops/link-check-proxy/scripts/build.sh`，断言它包含：

```python
for snippet in (
    "set -euo pipefail",
    "require_command docker",
    "require_command git",
    "require_command tar",
    "require_command jq",
    "images.lock.json",
    "tools.lock.json",
    "go test -race ./...",
    "go vet ./...",
    "govulncheck",
    "geo-smokescreen.sbom.json",
    "trivy-scan.json",
    "link-check-proxy-image.digest",
    "--contract-check-image",
):
    assert snippet in build_script
```

- [x] **Step 2: 验证测试确实因 Bash 入口不存在而失败**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp\bash-build-red backend\tests\test_deployment_contract.py -k "bash_proxy_build"
```

Expected: FAIL；原因是 `build.sh` 尚不存在或 Jenkins 仍引用 PowerShell，而不是 pytest 环境错误。

- [x] **Step 3: 保持测试为失败状态，进入 Task 2 实现**

不得为了通过测试提前修改 Jenkins 或创建空脚本。

### Task 2: 实现等价的 Bash 构建门禁

**Files:**
- Create: `ops/link-check-proxy/scripts/build.sh`
- Create: `ops/link-check-proxy/scripts/tests/build.bats`

**Interfaces:**
- Consumes: `images.lock.json`、`tools.lock.json`、`Dockerfile`、`fork/`、`testdata/`、Docker daemon。
- Produces: artifacts 中与旧脚本同名的日志、SBOM、扫描 JSON、`LINK_CHECK_PROXY_IMAGE=sha256:<64hex>` 文件和构建摘要。
- Produces: Bash 选项 `--contract-check-image <ref>`、`--skip-pull`、`--skip-runtime-verify`。

- [x] **Step 1: 写失败的 Bats 行为测试**

建立 `scripts/tests/build.bats`，用临时目录和 PATH mock 覆盖 `docker`、`git`、`tar`、`jq`，使测试不触碰真实 Docker。至少新增：

```bash
@test "缺少 jq 时在构建前 fail-fast" {
  PATH="$MOCK_BIN_NO_JQ"
  run "$BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -ne 0 ]
  [[ "$output" == *"jq"* ]]
}

@test "tag-only lock 在任何 docker pull 前被拒绝" {
  write_images_lock 'builder:latest'
  run "$BUILD_SCRIPT" --skip-runtime-verify
  [ "$status" -ne 0 ]
  [[ "$output" == *"digest-pinned"* ]]
  [ ! -s "$MOCK_STATE/docker.calls" ]
}

@test "空 govulncheck JSON stream fail-closed" {
  write_valid_locks
  mock_govulncheck_json ''
  run "$BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -ne 0 ]
  [[ "$output" == *"parsed 0 documents"* ]]
}

@test "成功构建写入 immutable digest 契约" {
  write_valid_locks
  mock_successful_build
  run "$BUILD_SCRIPT" --skip-pull --skip-runtime-verify
  [ "$status" -eq 0 ]
  grep -Eq '^LINK_CHECK_PROXY_IMAGE=sha256:[a-f0-9]{64}$' "$ARTIFACTS/link-check-proxy-image.digest"
}
```

- [ ] **Step 2: 运行 Bats，确认新脚本缺失导致失败**

Run:

```bash
bash ops/link-check-proxy/scripts/tests/run-bats.sh
```

Expected: FAIL，因为 `build.sh` 尚不存在（红阶段）；不允许因真实 Docker、网络或
防火墙造成失败。jq 依赖说明见 Step 7 注记。

- [x] **Step 3: 编写 `build.sh` 的基础设施与参数解析**

使用 `#!/usr/bin/env bash`、`set -euo pipefail`、`usage`、`die`、`require_command` 和
`trap`。只接受三个定义的参数，未知参数退出。相对脚本目录推导绝对路径；清空并创建
artifacts 目录；先验证 `fork`、`testdata`、`Dockerfile`、两个 lock 文件和工具。

- [x] **Step 4: 迁移 lock、pull、Go 与 govulncheck 门禁**

用 `jq -er` 读取 lock 字段并用正则拒绝非 `name@sha256:<64hex>` 值。用 `docker pull`
和 `docker image inspect --format '{{json .RepoDigests}}'` 校验 manifest digest。保留现有
builder 容器参数、`GOCACHE`、`GOMODCACHE`、`GOFLAGS=-mod=vendor`、race skip 和 vet。

对 govulncheck，保存 JSON stream 至 artifact；通过 `jq -s` 统计 JSON 文档、带
`finding.trace` 中 `function` 字段的 affecting findings，以及 module-level findings。文档数为
零或 affecting 大于零均退出非零，并写入与旧格式等价的 summary。

- [x] **Step 5: 迁移镜像、文件系统、SBOM、Trivy 与运行时门禁**

保持 Dockerfile build arguments、Git short revision 校验、image ID 格式和本地镜像名。
以 `docker create/export` 导出 rootfs，用 `tar -tf` 检查 UID、二进制、CA、shell、Go、git、
源码、testdata、`.git` 和动态链接器。保持 Syft/Trivy 的 pinned image 调用、Trivy 的
HIGH/CRITICAL=0 规则，以及 `--version`、healthcheck 快速失败和根文件系统复核。

- [x] **Step 6: 写入交付物并保留 PowerShell 实现作短期对照**

使用 `printf` 写入 `LINK_CHECK_PROXY_IMAGE=$image_id`，保留 build summary 的安全门禁
字段和生产消费说明。此任务结束时暂时保留 `build.ps1`，直到 Task 3 已切换 Jenkins
并通过部署契约测试；在 Jenkins 引用仍未切换时不得删除唯一可运行的旧入口。

- [x] **Step 7: 运行 Bats，确认脚本行为通过**

Run:

```bash
bash ops/link-check-proxy/scripts/tests/run-bats.sh
```

> 注：`run-bats.sh` 固定运行镜像 `bats/bats:1.11.1` 与 jq 安装步骤
> （`apk add --no-cache jq`，bats 官方镜像本身不含 jq，而 build.bats
> 真实执行 build.sh 需要 jq 解析 lock/govulncheck/trivy JSON），保证验收
> 命令可复现。实测 **8/8 passed**、无告警。

Expected: PASS；没有访问真实 Docker daemon、真实镜像仓库或宿主机防火墙。

### Task 3: 切换 Jenkins、同步运行手册并完成验证

**Files:**
- Modify: `Jenkinsfile`
- Modify: `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`
- Modify: `README.md`
- Modify: `backend/tests/test_deployment_contract.py`
- Delete: `ops/link-check-proxy/scripts/build.ps1`

**Interfaces:**
- Consumes: Task 2 的 `scripts/build.sh` 和不变 artifact 契约。
- Produces: Ubuntu Jenkins Agent 前置依赖文档、Bash 构建入口和可执行的 bootstrap-only 流程。

- [x] **Step 1: 修改 Jenkins 的代理镜像阶段**

将 PowerShell 双分支替换为唯一入口：

```groovy
sh '''set -eu
cd ops/link-check-proxy
bash scripts/build.sh
'''
```

阶段的 artifact archive 保持不变；注释前置依赖调整为 Bash、Docker、Git、tar、jq。
此时仍保留 `build.ps1` 作为回退参考；只有步骤 4 的 Ubuntu 实际构建与 Task 2 的 Bats
测试均通过后，才能删除它。

- [x] **Step 2: 修改面向运维的前置依赖说明**

在 README 和测试环境部署手册中删除“安装 PowerShell”路径，改为在 Jenkins Agent 上安装
`jq`，并提供以下校验命令：

```bash
command -v bash docker git tar jq
docker version --format '{{.Server.Version}}'
sudo -u jenkins -H bash -lc 'command -v bash docker git tar jq; docker version --format "{{.Server.Version}}"'
```

说明生产 Jenkins 不重建代理，只使用测试流水线审批后的 digest。

- [x] **Step 3: 运行部署契约测试并验证为绿色**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp\bash-build-green backend\tests\test_deployment_contract.py
```

Expected: PASS。

- [ ] **Step 4: 在 Ubuntu Jenkins Agent 运行真实构建验证**

Run:

```bash
cd "$WORKSPACE"
bash ops/link-check-proxy/scripts/build.sh
test -s ops/link-check-proxy/artifacts/geo-smokescreen.sbom.json
test -s ops/link-check-proxy/artifacts/trivy-scan.json
grep -Ex 'LINK_CHECK_PROXY_IMAGE=sha256:[a-f0-9]{64}' \
  ops/link-check-proxy/artifacts/link-check-proxy-image.digest
```

Expected: 所有门禁通过、三项 artifact 存在；失败则停止，不进入 Proxy-only Deploy。

> 等价验证证据（2026-09-03，本机 Docker Desktop Ubuntu DinD，非 Jenkins Agent 本体）：
> 在 ubuntu:24.04（bash 5.2 / docker 29.1.3 / git 2.43 / jq 1.7，嵌套 daemon）中对内容与
> 当前工作树一致的 git 快照执行上述命令，`BUILD_RC=0`，三项 artifact 齐全；门禁日志与产物
> 留存于 `ops/link-check-proxy/artifacts/ubuntu-24.04-build.log` 与 artifacts 目录。注意：
> 验证时因 Windows worktree 的 `.git` 指针在容器内不可解析，使用合成 git 快照提供 revision
> （内容一致）；该问题仅存在于跨主机挂载 worktree，Jenkins Agent 为完整 Linux 检出不受影响。
> 仍须在真实 Ubuntu Jenkins Agent（实际 checkout、实际 Jenkins 用户与 Docker 权限）复跑
> 本步骤后方可进入 Step 5。

- [ ] **Step 5: 删除已通过验证的 PowerShell 入口**

删除 `ops/link-check-proxy/scripts/build.ps1`，并确认 Jenkins、README、部署手册和仓库
检索结果均不再包含代理构建的 `build.ps1` 或 `pwsh` 引用。此步骤只在 Bats 与 Ubuntu
真实构建均通过后执行。

- [x] **Step 6: 最终静态与变更检查**

Run:

```powershell
git diff --check
git status --short
```

Run（若 Ubuntu Agent 提供 ShellCheck）：

```bash
shellcheck ops/link-check-proxy/scripts/build.sh
```

Expected: 无 diff whitespace 错误；ShellCheck 无告警；状态只包含本任务的脚本、测试、
Jenkins 和文档变更。
