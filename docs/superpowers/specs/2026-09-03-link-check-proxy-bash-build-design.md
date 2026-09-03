# 作品引用链接验活代理 Bash 构建迁移设计

- 日期：2026-09-03
- 状态：已获用户方案确认，待书面规格确认后实施
- 范围：测试 Jenkins 的代理镜像构建入口；生产仍只消费测试环境批准的不可变 digest。

## 1. 背景

`Jenkinsfile` 的 `Link Check Proxy Image` 阶段当前调用
`ops/link-check-proxy/scripts/build.ps1`。PowerShell 7 可以在 Ubuntu 上运行，但
测试与生产 Jenkins Agent 都是 Ubuntu，额外安装和维护 PowerShell 会引入不必要的
构建依赖，并已造成 bootstrap-only 发布在真正构建前失败。

现有 `build.ps1` 不只是 `docker build` 包装器。它依次完成镜像和工具 digest 锁定、
拉取与 manifest 校验、Go race/vet、govulncheck 影响面门禁、静态二进制镜像构建、
镜像文件系统契约、SBOM、Trivy HIGH/CRITICAL 门禁、运行时校验，以及不可变 image ID
digest 交付。因此迁移不得删减或绕过任何门禁。

## 2. 目标与非目标

### 2.1 目标

- Jenkins Ubuntu Agent 只以 `bash scripts/build.sh` 构建代理镜像，不再依赖
  `pwsh` 或 `powershell`。
- 新 Bash 脚本保留 `build.ps1` 当前的输入锁定、门禁顺序、失败语义、归档日志和
  `LINK_CHECK_PROXY_IMAGE=sha256:<64hex>` 产物契约。
- Agent 前置依赖明确为 Bash、Docker CLI/daemon、Git、tar 和 jq；脚本在任何构建
  前逐项检查并给出明确错误。
- Go 测试、govulncheck、Syft、Trivy 继续在其 digest-pinned Docker 镜像内运行；
  不新增自定义构建器镜像，也不把 Docker socket 交给额外的嵌套容器。
- 迁移完成后删除 `build.ps1`，保持 Bash 为唯一事实来源，避免双实现长期漂移。

### 2.2 非目标

- 不改变 `link-check-proxy` 的运行时二进制、Dockerfile、网络、deadline 协议或
  防火墙拓扑。
- 不改变 `Jenkinsfile.prod` 的离线传输、checksum、批准 digest 与 Tag 对齐流程；
  它不在生产环境重新构建代理。
- 不降低 `govulncheck`、SBOM、Trivy、镜像契约和运行时校验的严格程度。
- 不在本地 Windows 环境执行真实 Docker 构建，也不在未经授权的 Linux 主机执行
  真实防火墙操作。

## 3. 方案与边界

### 3.1 Bash 构建入口

新建 `ops/link-check-proxy/scripts/build.sh`，使用 `#!/usr/bin/env bash` 与
`set -euo pipefail`。它只接受与旧入口语义对应的参数：

```text
--contract-check-image <immutable-image-ref>
--skip-pull
--skip-runtime-verify
```

脚本以自身目录为基准计算仓库、代理、fork、testdata 和 artifacts 的绝对路径；
在开始写 artifacts 前检查 Docker daemon、Git、tar、jq 以及所需路径。所有日志仍写到
`ops/link-check-proxy/artifacts/`，文件名保持不变。

### 3.2 不可变输入与安全门禁

脚本必须按以下顺序运行；任一步失败立即以非零码退出，Jenkins 因而不得执行 Deploy：

1. 读取 `images.lock.json` 和 `tools.lock.json`，拒绝空、`latest`、tag-only 或非
   `name@sha256:<64hex>` 引用。
2. 拉取 builder、runtime、Syft、Trivy，并用 `docker image inspect` 的 RepoDigest
   精确匹配 lock 中 digest。
3. 在 builder 镜像中运行 `go test -race ./...`（保留现有一个已记录的 skip）和
   `go vet ./...`。
4. 在 builder 镜像中运行 `govulncheck -json ./...`；使用 jq 读取 JSON stream，只有
   function-level trace 的 finding 才计为 affecting，affecting 必须为 0，且解析文档
   数必须大于 0。
5. 使用原 Dockerfile、digest-pinned builder/runtime 参数及当前 Git short revision
   构建 `geo-smokescreen:local-<shortrev>`，并获取 image ID。
6. 验证最终镜像使用 UID 65532、包含二进制与 CA、且不含 shell、Go、git、源码、
   testdata、`.git` 或动态链接器。
7. `docker save` 后以 pinned Syft 镜像生成 SPDX JSON；以 pinned Trivy 镜像扫描，
   HIGH 和 CRITICAL 都必须为 0。
8. 除非要求跳过，校验 `--version` 为当前 revision、healthcheck 对不可达地址快速非零
   返回，并再次检查导出的 rootfs。
9. 写入原格式 `link-check-proxy-image.digest` 与 `build-summary.txt`，其中 digest
   仍为 image ID，供测试环境 Compose 与生产审批/传输链使用。

### 3.3 Jenkins 与文档

`Jenkinsfile` 的代理镜像阶段只调用 `bash scripts/build.sh`，阶段注释和仓库部署文档
说明 Ubuntu Agent 的依赖。流水线仍在每次运行时归档 `ops/link-check-proxy/artifacts/**`。

## 4. 测试与验收

1. 先在 `backend/tests/test_deployment_contract.py` 增加失败测试：断言 Jenkins 调用
   Bash 入口、没有 `pwsh` / `powershell` 探测，且新脚本声明全部必要门禁与 artifact
   名称；在脚本实现前该测试必须失败。
2. 为 `build.sh` 增加 Bats/mock 测试，至少覆盖：缺少工具的 fail-fast、拒绝 tag-only
   锁定引用、`--contract-check-image` 不进入构建流程、govulncheck 空 JSON stream
   fail-closed，以及 digest 文件格式。
3. 在具备 Docker、Git、tar、jq 的 Ubuntu Jenkins Agent 上以真实 pinned 镜像执行
   `bash ops/link-check-proxy/scripts/build.sh`，检查所有 artifact、SBOM、Trivy JSON 和
   digest 文件存在；这一步是测试环境 bootstrap-only 的前置验证。
4. 回归运行部署契约 pytest、Bats 测试、ShellCheck（如 Agent 提供）以及
   `git diff --check`。真实构建门禁失败时不得触发步骤 4 的 Proxy-only 部署。

## 5. 回滚

本次变更在合并前不删除旧脚本；若 Bash 实现未通过完整 Ubuntu 真实构建验证，Jenkins
保持/恢复到最后一个已验证的构建入口，且不得使用手工 `docker build` 代替安全门禁。
通过验收并切换入口后才删除 `build.ps1`；若后续发现 Bash 回归，回滚整个提交即可同时
恢复 Jenkins 调用和旧脚本。
