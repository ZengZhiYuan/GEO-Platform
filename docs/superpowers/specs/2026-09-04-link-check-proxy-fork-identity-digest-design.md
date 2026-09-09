# 作品引用链接验活代理 fork 身份绑定设计（业务发布不再重建代理）

- 日期：2026-09-04
- 状态：**已被取代**——fingerprint/版本身份部分保留，digest 稳定机制见
  `docs/superpowers/specs/2026-09-05-link-check-proxy-digest-reuse-design.md`
  （§3.3「fork 未变 ⇒ digest 逐字节稳定」基于「docker build 可复现」前提，
  已被实证证伪：Jenkins 构建 153/154 同输入全缓存重建 digest 仍变）。保留本
  文件作历史审计入口，不得按旧 §3.3 假设继续实施。
- 范围：测试 Jenkins 的代理镜像构建入口的版本身份与 digest 稳定性；生产仍只消费测试环境批准的不可变 digest。

## 1. 背景

`ops/link-check-proxy/scripts/build.sh` 当前把**业务仓库 HEAD 的前 7 位**注入代理
二进制版本串（`GIT_REV` build-arg → `-X versioninfo.Revision`）。后果：每次发布
打新 Tag（新提交）时，即使 `fork/` 源码一个字节未动，版本串也必然变化 → 二进制
字节变化 → 镜像 digest 变化 → Deploy 阶段 Compose 按新 digest **重建代理容器**
（约十几秒）。业务代码发布与代理实际内容无关，却必然触发代理重启。

目标：代理镜像的 digest 只随**代理自身材料**（fork 源码、testdata、Dockerfile、
builder/runtime 锁引用）变化；业务仓库其余变更（backend、Jenkinsfile、文档等）
不再影响 digest。供应链门禁仍按发布全量重跑（用户已确认保留），只消除「重启」
副作用。

## 2. 目标与非目标

### 2.1 目标

- 版本身份从「业务仓库 HEAD」改为「fork 构建材料的确定性内容指纹」，二进制
  `--version` 输出、镜像本地 tag、运行时验证与 build-summary 统一使用该指纹。
- fork 与构建材料未变时，跨业务发布镜像 digest **逐字节稳定**：`docker compose
  up -d --no-build link-check-proxy` 变为 no-op，代理不重建。
- 保留业务提交的审计信息：build-summary 同时记录 `fork_rev`（指纹）与
  `repo_rev`（业务 HEAD 完整哈希）；Jenkins `BUILD_COMMIT` 与三路同源门禁不变。

### 2.2 非目标

- 不改变供应链门禁：race/vet → govulncheck → 构建 → 镜像契约 → SBOM → trivy →
  运行时验证，仍每次发布全量执行。
- 不改变运行时二进制行为、deadline 协议、防火墙拓扑、Compose 结构、部署形态
  （独立仓库/独立部署/多业务共用的解耦留作后续独立主题）。
- 不改变 `Jenkinsfile.prod` 的批准 digest、离线传输与 Tag 对齐流程。
- 不为「最小影响集」做精细文件过滤：指纹覆盖 fork/ 与 testdata/ 全部文件及
  Dockerfile，宁可无关文件（如 fork 内文档）变更也触发重建，换取简单与保守。

## 3. 方案与边界

### 3.1 fork 内容指纹

`build.sh` 在既有 `SHORT_REV` 计算位置改为计算确定性指纹：

```bash
# 以 PROXY_DIR 为基准的相对路径保证跨机器确定性；排序保证文件序稳定。
# fork/、testdata/ 全部文件 + Dockerfile 构成指纹材料（不含 artifacts/ 构建产物）。
FORK_FINGERPRINT=$(
  cd "$PROXY_DIR" || exit 1
  { find fork testdata -type f -print 2>/dev/null; echo Dockerfile; } \
    | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -c1-7
)
```

- 材料集合非空强校验：`find fork testdata -type f` 无任何输出时 fail-fast，
  防止空输入经 `xargs` 退化为「对空 stdin 求哈希」产生恒定假指纹。
- 指纹取 sha256 十六进制输出的前 7 位，与 `versioninfo.Short()` 的 7 位显示
  契约及既有正则 `^[0-9a-f]{7}$` 校验保持一致。
- 假设：材料文件路径不含空白字符（当前仓库成立）；未来若违反，改为
  `-print0` / `sort -z` / `xargs -0`。
- `FORK_REV=${FORK_FINGERPRINT}`；`IMAGE_TAG=geo-smokescreen:local-$FORK_REV`。

### 3.2 版本身份注入

- `Dockerfile`：`ARG GIT_REV=unknown` 改名 `ARG FORK_REV=unknown`，ldflags 改为
  `-X github.com/carlmjohnson/versioninfo.Revision=${FORK_REV}`，注释同步
  （版本串 = fork 源码身份，与业务仓库解耦）。
- `build.sh`：`--build-arg FORK_REV="$FORK_REV"`。
- 运行时验证：`--version` 输出必须包含 `rev-$FORK_REV`（比较逻辑不变，变量来源
  变化）；`-dirty` 检查与 healthcheck / rootfs 检查不变。
- `build-summary.txt`：`git_rev` 字段替换为 `fork_rev=$FORK_REV`，并新增
  `repo_rev=<git -C "$REPO_ROOT" rev-parse HEAD 全量输出>`；`image`、
  `builder`、`runtime`、`govulncheck`、trivy 统计字段不变。
- 产物契约不变：`LINK_CHECK_PROXY_IMAGE=sha256:<64hex>` 仍写入
  `artifacts/link-check-proxy-image.digest`。

### 3.3 digest 稳定性论证

镜像 digest 依赖链：`digest = f(二进制, runtime 镜像, 最终阶段指令)`；
`二进制 = f(fork 源码, builder 镜像, FORK_REV)`；`FORK_REV = f(fork 源码,
testdata, Dockerfile)`；builder/runtime 由 `images.lock.json` digest-pinned。
Go 构建在 digest-pinned 工具链、`-trimpath`、相同 flags 与相同输入下可复现。
因此「fork 源码 + testdata + Dockerfile + 锁文件」不变 ⇒ `FORK_REV` 不变 ⇒
二进制字节不变 ⇒ 镜像 digest 不变。业务仓库其余文件（backend、Jenkinsfile、
文档、部署手册）均不在该函数内，业务发布不再改变 digest。

锁文件变化时：builder/runtime 引用变化 ⇒ digest 变化（代理按 Compose 语义重建
一次，属正确行为）；`FORK_REV` 不变（版本串是源码身份，与锁文件解耦）。

### 3.4 明确不变项

- 全量门禁顺序与失败语义、`--contract-check-image` 独立模式、`--skip-pull` /
  `--skip-runtime-verify` 参数、artifacts 归档行为不变。
- `git` 仍是 host 前置依赖（`repo_rev` 记录与既有 preflight 使用）。
- Jenkinsfile 测试/生产流水线无需改动。

## 4. 测试与验证

### 4.1 build.bats 更新

- sandbox 的 fork/ 目录放入固定文件集；版本串不再依赖 git mock / `MOCK_GIT_REV`
  （现有 8 位 rev 场景测试改为以 fork 指纹驱动的等价场景）；git mock 保留
  （`repo_rev` 记录与既有 preflight 仍调用 git），但不再驱动版本串与 digest。
- 新增用例：
  1. fork 材料非空时 `--build-arg FORK_REV=<指纹>` 与运行时验证一致，构建成功；
  2. fork 内容变化 → 指纹变化（同一 sandbox 改一个文件后重跑，断言 build-arg
     值不同）；
  3. fork/testdata 均为空 → fail-fast（不得退化为空 stdin 哈希）。
- 官方验收命令不变：`bash ops/link-check-proxy/scripts/tests/run-bats.sh`。

### 4.2 部署契约回归

- `backend/tests/test_deployment_contract.py` 与
  `backend/tests/test_link_check_proxy_deployment_contract.py` 全量回归（预期
  不受影响，Jenkinsfile 未改动）。

### 4.3 真机验收点

- fork 未变时连续两次发布（两个业务 Tag）：第二次 `Link Check Proxy Image`
  阶段产物 digest 与第一次相同，Deploy 日志显示代理 no-op、不重建；
- 修改 fork 内任意文件（如注释）后发布：digest 变化，代理按 Compose 语义重建
  一次、恢复 healthy；
- 二进制 `--version` 输出与 build-summary 的 `fork_rev` 一致，`repo_rev` 记录
  本次业务 HEAD。

## 5. 文档与记录

- `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`：「步骤 6.1」
  与「后续普通升级」两处「每次新 Tag digest 必然变化、代理重建」的预期说明，
  改为「fork 与构建材料未变时 digest 稳定、代理 no-op；fork / 锁文件变更时才
  重建」。
- `docs/change-notes/work-link-check-controlled-proxy.md`：新增本变更条目
  （背景、变更、测试、部署影响）。
- 本 spec 作为该主题设计入口。

## 6. 风险与边界

- 指纹覆盖全部 fork/testdata 文件是保守选择：无关文件（文档、测试向量）变更
  也会触发重建，代价是一次十几秒的重建，换取实现简单与零漏判。
- 指纹计算依赖 host 的 GNU coreutils（find/sort/xargs/sha256sum），Ubuntu
  Jenkins Agent 满足；bats 在 alpine 容器内运行同样满足（busybox 提供上述工具）。
- 若未来实施「独立仓库/独立部署/多业务共用」，本设计不构成阻碍：fork 指纹
  与部署形态无关，届时按新主题重新设计。
