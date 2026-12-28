# Smokescreen fork 补丁清单（基线）

本文件是本 fork（`ops/link-check-proxy/fork/`）计划实施的安全补丁基线清单。
上游基线锁定于 `../upstream.lock.json`（commit `131fba29ce1e3c2b9d78f359a2fb633703d5013d`，
archive_sha256 `c79a7ee3…e57850`），由 `../scripts/import-upstream.ps1` 导入，`fork/` 与上游逐字节一致。

实施约定：每个补丁完成后，在其条目「状态」处勾选 `[x]`，并补记实际提交 / 测试结果。
新增的 Go 测试文件放回对应包目录；测试目标名如未特别说明均指 `fork/` 内同名文件或新增文件。

---

## P1. 协议 / key parser 加固

- **内容**：加固配置解析与 ACL policy 解析器对畸形输入（非法 key、超长 key、异常协议头、错误格式 YAML）的容错与拒绝，避免 panic / 误放行。
- **关联修改文件**：`fork/pkg/smokescreen/config.go`（`parseRanges` / `parseAddresses` / `SetResolverAddresses` / `NewConfig`）、`fork/pkg/smokescreen/config_loader.go`、`fork/cmd/smokescreen.go`（`NewConfiguration`）、`fork/pkg/smokescreen/acl/v1/acl.go`、`fork/pkg/smokescreen/acl/v1/policy.go`、`fork/pkg/smokescreen/acl/v1/yaml_loader.go`。
- **目标测试**：`fork/pkg/smokescreen/config_test.go`（新增）、`fork/pkg/smokescreen/acl/v1/policy_test.go`、`fork/pkg/smokescreen/acl/v1/yaml_loader_test.go`。
- **状态**：`[ ]`

## P2. 生产门禁

- **内容**：生产环境强制校验：必须显式提供凭据/密钥类配置，拒绝缺省空值或回退到测试默认；缺省配置 fail-fast，阻止以不安全默认值启动。
- **关联修改文件**：`fork/pkg/smokescreen/config.go`、`fork/cmd/smokescreen.go`、`fork/pkg/smokescreen/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/pkg/smokescreen/prod_guard_test.go`（新增）。
- **状态**：`[ ]`

## P3. DNS 前认证

- **内容**：确保角色识别与 ACL 决策（`role not determined` / `acl.decide_error` 路径）在任何 DNS 解析 / 拨号（`safeResolve` / `dialContext`）之前完成并强制放行/拒绝，杜绝未认证先解析导致的 DNS 外泄。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`HandleConnectFunc` 附近 role 识别 ~L1345、ACL Decide ~L1399、`dialContext` L475 / `safeResolve` L451）、`fork/pkg/smokescreen/acl/v1/`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

## P4. 端口限制

- **内容**：限制可拨号的目标端口集合（仅允许显式配置的端口 / 端口范围，默认拒绝其余），防止通过代理访问任意端口。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`dialContext` / `selectTargetAddr` / `resolveTCPAddr`）、`fork/pkg/smokescreen/config.go`、`fork/pkg/smokescreen/hostport/`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/pkg/smokescreen/hostport/hostport_test.go`。
- **状态**：`[ ]`

## P5. HTTP deadline

- **内容**：为经代理的普通 HTTP 请求全链路引入截止时间（响应头超时 / 读死等），避免慢速或挂起上游拖死连接。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（`configureTransport` L680 / `HTTPErrorHandler` L597）、`fork/pkg/smokescreen/timeout_conn.go`。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`。
- **状态**：`[ ]`

## P6. CONNECT 双向 deadline

- **内容**：CONNECT 隧道建立后对双向字节流（客户端↔上游）施加读写截止时间，配合 `timeout_conn` 与 conntrack 防止隧道无限挂起。
- **关联修改文件**：`fork/pkg/smokescreen/timeout_conn.go`、`fork/pkg/smokescreen/conntrack/conn_tracker.go`、`fork/pkg/smokescreen/conntrack/instrumented_conn.go`、`fork/vendor/github.com/stripe/goproxy/https.go`（`handleHttps` / `copyOrWarn` L413）。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/conntrack/conn_tracker_test.go`、`fork/pkg/smokescreen/conntrack/instrumented_conn_test.go`。
- **状态**：`[ ]`

## P7. 上游代理头拒绝

- **内容**：拒绝 / 剥离客户端携带的上游代理指示头（`Proxy-Authorization`、`Proxy-Connection`、`X-Forwarded-*` 等），防止请求被重定向到客户端指定的上游代理（`acl.upstream_proxy_parse_error` L1387 路径需收紧为拒绝而非解析失败放行）。
- **关联修改文件**：`fork/pkg/smokescreen/smokescreen.go`（role 识别 / ACL Decide 路径）、`fork/vendor/github.com/stripe/goproxy/proxy.go`（`removeProxyHeaders` L129 / `filterRequest` L108）、`fork/vendor/github.com/stripe/goproxy/https.go`。
- **目标测试**：`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

## P8. 健康端点

- **内容**：提供就绪 / 存活健康检查端点（含校验 / 探活语义），供部署探针使用；扩展现有 healthcheck 中间件。
- **关联修改文件**：`fork/pkg/smokescreen/healthcheck.go`（`HealthcheckMiddleware` L15）、`fork/pkg/smokescreen/stats_server.go`、`fork/cmd/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/healthcheck_test.go`（新增）。
- **状态**：`[ ]`

## P9. 指标

- **内容**：补充监测所需指标（拨号耗时、拒绝原因、隧道存活时长、deadline 触发次数等）并确保指标命名与现有 metrics 客户端一致；`ExitStatus` / statsd 标签保持确定性。
- **关联修改文件**：`fork/pkg/smokescreen/metrics/metrics.go`、`fork/pkg/smokescreen/metrics/prometheus_metrics.go`、`fork/pkg/smokescreen/metrics/statsd_metrics.go`、`fork/pkg/smokescreen/smokescreen.go`（`ExitStatus` L113 / `statsdString` L161）。
- **目标测试**：`fork/pkg/smokescreen/metrics/metrics_test.go`、`fork/pkg/smokescreen/metrics/prometheus_metrics_test.go`、`fork/pkg/smokescreen/metrics/statsd_metrics_test.go`。
- **状态**：`[ ]`

## P10. 日志脱敏

- **内容**：日志中脱敏敏感字段（请求头、凭据、查询串、连接对端信息中的敏感片段），确保脱敏发生在所有输出路径。
- **关联修改文件**：`fork/pkg/smokescreen/logruswriter.go`、`fork/pkg/smokescreen/smokescreen.go`（`dialContextLoggerFields` L572 / 各 log 调用点）、`fork/cmd/smokescreen.go`。
- **目标测试**：`fork/pkg/smokescreen/log_redaction_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`。
- **状态**：`[ ]`

## P11. vendored goproxy hook

- **内容**：在 vendored goproxy（`github.com/stripe/goproxy`）中植入受控钩子：CONNECT 隧道生命周期回调（建立 / 关闭）、deadline 注入点、上游代理头拒绝点；hook 语义须与 P5 / P6 / P7 联动并向后兼容。
- **关联修改文件**：`fork/vendor/github.com/stripe/goproxy/https.go`（`handleHttps` L90 / `dialContext` L75 / `connectDialContext` L83 / `copyOrWarn` L413）、`fork/vendor/github.com/stripe/goproxy/proxy.go`、`fork/vendor/github.com/stripe/goproxy/dispatcher.go`。
- **目标测试**：`fork/pkg/smokescreen/geo_deadline_test.go`（新增）、`fork/pkg/smokescreen/smokescreen_test.go`、`fork/cmd/integration_test.go`。
- **状态**：`[ ]`

## 依赖升级（2026-08-18，Task 9 供应链门禁）

- **内容**：为通过 trivy / govulncheck 供应链门禁（目标 0 HIGH/CRITICAL、0 affecting），升级模块依赖并同步 vendor 树；构建工具链同步升级到 `golang:1.25.13`（`images.lock.json`）。
- **变更范围**：`fork/go.mod`（`go 1.18` → `go 1.25.0`；`golang.org/x/net` v0.17.0 → v0.56.0；`golang.org/x/text` v0.13.0 → v0.39.0；`github.com/sirupsen/logrus` v1.9.0 → v1.9.3（CVE-2025-65637 修复版）；间接依赖 `x/mod` v0.8.0 → v0.37.0、`x/sys` v0.13.0 → v0.46.0、`x/tools` v0.6.0 → v0.47.0、新增 `x/sync` v0.21.0）、`fork/go.sum`、`fork/vendor/`（x/net、x/text、logrus 及其传递依赖重生成）。
- **goproxy hook 重放**：`go mod vendor` 重生成会以模块缓存覆盖 `fork/vendor/github.com/stripe/goproxy/https.go` 与 `proxy.go`，覆盖 P11 的 `ConnectClientConnHandler` 钩子（签名 `func(ctx *ProxyCtx, conn net.Conn) net.Conn` 与调用点后移）。重生成后已手动重放该补丁，`git diff` 与 Task 7 提交 `5b929df` 逐字节一致。
- **versioninfo 默认值（Fix round 1 / Important 1）**：`fork/vendor/github.com/carlmjohnson/versioninfo/variables.go` 的 `DirtyBuild` 默认 `true` → `false`（fork 偏差，见该文件内注释）。原因：-X 链接器标志只能注入 string 变量，无法覆盖 bool（`cannot set with -X: not a var of type string (type:bool)`）；上游默认 true 使无 VCS 元数据的构建保守标记 dirty，而供应链构建永远是容器内构建（构建上下文无 .git），上游默认导致每次构建都无条件输出无信息量的 `-dirty`。默认 false 后：携带真实 `vcs.modified=true` 的构建仍会被 `modern.go` 的 init() 覆盖为 true（开发构建保持真实 dirty 标记）。**重放清单**：任何 `go mod vendor` 重生成后，需重放 goproxy hook（对照 `5b929df`）与本默认值改动。
- **测试适配**：`TestGeoHTTPHardDeadline` 拨号记录器原通过 `ctx.Deadline()` 断言请求上下文携带硬截止时间；Go ≥1.23 的 `net/http` transport 以 `context.WithoutCancel` 拨号（"net/http: don't cancel Dials when requests are canceled"，golang/go#59017，提交 `334ce510`，剥离 deadline、保留 values），改经携带的 `ProxyCtx` value（`sctx.GeoDeadline`，与 rtFn 绑定到请求上下文的同一时间值）观察，窗口与超时断言不变；移除双层 deadline 绑定（请求上下文 + `conn.SetDeadline`）的变异测试仍会被拦截。
- **bind 层可观测性（Fix round 1 / Minor 4）**：拨号路径无法直接观察请求上下文的 deadline 绑定（`WithoutCancel` 剥离），在 `Config` 新增测试钩子 `GeoDeadlineBindHook func(ctx context.Context)`（沿用 `ProxyDialTimeout` 钩子先例），rtFn 绑定 deadline 后调用；`TestGeoHTTPHardDeadline` 经该钩子断言绑定层（防御纵深），删除 rtFn `context.WithDeadline` 绑定的变异立即在钩子断言失败（原 trickle 断言只能以挂起/超时方式失败，信号差）。
- **验证**：go1.25.13 下 `go test -race ./... -count=1 -skip "TestInvalidUpstreamProxyConfiguratedFromEnv"` 全绿、`go vet ./...` 通过、govulncheck 0 affecting、trivy 镜像扫描 0 HIGH/CRITICAL（见 Task 9 报告）。

---

## 依赖升级（2026-10-16，Go 10 月安全批）

- **背景**：2026-10-07/08 Go 官方集中发布 14 条安全告警（13 条标准库 + `x/net` 5 条 + `x/text` 1 条），`govulncheck` 联网门禁实时拉新漏洞库后报 709 affecting，测试环境发布流水线在「Link Check Proxy Image」阶段阻断。
- **变更范围**：`fork/go.mod`（`go 1.25.0` → `1.26.0`（`x/net` v0.60.0 的最低语言版本）；`golang.org/x/net` v0.56.0 → v0.60.0；`golang.org/x/text` v0.39.0 → **v0.42.0**（非修复公告的 v0.41.0——`x/net` v0.60.0 强制依赖 v0.42.0，已覆盖 precis panic 修复）；间接依赖 `x/mod` v0.41.0、`x/sync` v0.23.0、`x/sys` v0.48.0、`x/tools` v0.49.0）、`fork/go.sum`、`fork/vendor/` 重生成；`images.lock.json` builder 升 `golang:1.27.2`（digest `820153096fda…`，manifest-list，Docker Hub 2026-10-14；runtime distroless 与本批漏洞无关，未动）。
- **重放清单执行**：`go mod vendor` 覆盖后已按上条目重放 goproxy `ConnectClientConnHandler` 钩子与 versioninfo `DirtyBuild=false`（两模块版本未变，重放后 `git diff` 与 HEAD 逐字节一致）。
- **测试适配（Go 1.26+ Transport 行为）**：`TestMaxConcurrentConnectTunnels/tunnel_slots_released_on_close` 原依赖「`resp.Body.Close()` 后客户端隧道连接随即关闭」的隐式行为；Go 1.26+ 的 `http.Transport` 把隧道连接留在空闲池不主动关闭，服务端 `ConnTracker.Wg().Wait()` 永久阻塞（二分实证：旧代码 + go1.25.13 通过 0.54s，旧代码 + go1.27.2 同样挂起，与依赖升级无关）。改为每次请求断言后显式 `client.CloseIdleConnections()` 驱动「连接关闭 → 槽位释放」路径（go1.27.2 下 0.56s 通过）。
- **验证**：go1.27.2（darwin/arm64 本地）`go vet ./...` 通过、race 全量与 cmd 四项除 `TestInvalidHost` / `TestInvalidUpstreamProxyConfiguration` 外全绿——两者为本机 fake-ip DNS（198.18.0.0/15）环境失败（`notarealhost.test` 被解析为假地址、期待 DNS 错误的路径变成 EOF；go1.25.13 下同样失败），Jenkins 真实 DNS 已于 2026-10-16 验证通过；govulncheck v1.7.0 输出 "No vulnerabilities found"。Linux amd64 权威门禁（race/vet → govulncheck → 构建 → SBOM → trivy）由 Jenkins `build.sh` 全链复跑确认。

---

## 依赖升级（2026-11-09，CVE-2026-78661）

- **背景**：Jenkins 测试构建 #215 的 Trivy 报告在代理二进制中检出 `golang.org/x/net` v0.60.0 的 HIGH 漏洞 `CVE-2026-78661`，触发 0 HIGH/CRITICAL 门禁；报告标注修复版本为 v0.62.0。
- **变更范围**：`fork/go.mod` 将 `x/net` 升至 v0.62.0，按模块依赖同步升级 `x/sync` v0.24.0、`x/sys` v0.49.0、`x/text` v0.43.0、`x/tools` v0.51.0，并同步 `go.sum` 与 `vendor/`。最低 Go 版本和现有 builder/runtime 锁引用保持不变。
- **补丁保留**：vendor 重生成后保留同版本 goproxy 的受控 CONNECT 钩子与 versioninfo 的 `DirtyBuild=false` 定制，核对这两个模块与升级前逐文件一致。
- **发布影响**：无 API、数据库、配置或采集生命周期变更。fork 内容指纹变化，现有构建脚本将重新构建代理镜像；继续执行 govulncheck 与 Trivy 门禁，不增加漏洞忽略项。
- **验证**：使用锁定 builder 执行确定性 Go race 测试、四项本地 cmd 安全测试与 vet，并执行现有代理镜像构建及漏洞扫描流程；本次仅为依赖与生成代码更新，以现有回归测试和真实扫描替代新增业务失败测试。

---

## 依赖升级（2026-11-12，CVE-2026-97054）

- **背景**：Jenkins 构建在「Link Check Proxy Image」的 govulncheck 门禁报 `57 affecting / 2 module-level`，全部指向同一 OSV `GO-2026-6859`（CVE-2026-97054，`net/http` MaxBytesReader 头部竞态导致 HTTP/1 服务崩溃）。该公告于 2026-11-11 发布，晚于上次 2026-11-05 漏洞库快照，故上次通过的构建在新库下阻断；受影响范围含 `1.27.0-0`–`1.27.4` 之前的标准库，锁定 builder go1.27.3 落在区间内。
- **变更范围**：仅 `ops/link-check-proxy/images.lock.json` 的 builder 升为 `golang@sha256:5e8afd493a7124a8586e134d9b532731161d4b9becf9dee5a5956b107426f93d`（OCI image index / manifest-list，`go version` = go1.27.4）；runtime distroless 与本批漏洞无关，未动。`fork/go.mod`、`go.sum` 与 `vendor/` 无变化，goproxy `ConnectClientConnHandler` 钩子与 versioninfo `DirtyBuild=false` 定制不受影响。
- **发布影响**：无 API、数据库、配置或采集生命周期变更。builder 锁引用变化使镜像复用判定（label 比对）落回冷构建，重新产出代理镜像 digest；govulncheck 与 Trivy 门禁阈值不变，不增加漏洞忽略项。
- **验证**：锁定 builder go1.27.4 下 `govulncheck@v1.7.0` 从 57 affecting 清零（`affecting=0`、`module_level=0`，漏洞库 2026-11-11）；确定性 race 全量 + 四项本地 cmd 安全测试 + `go vet ./...` 全绿；冷构建镜像后 Syft/Trivy 扫描 0 HIGH/CRITICAL（扫描结果总计 0 条），`--version` 输出 `rev-17fd4ea` 且无 `-dirty`，`healthcheck` 对不可达目标按预期非零退出。该 rev 对应本文档条目写入前的 fork 指纹；PATCHES.md 本身是指纹输入，故本条目的任何后续文字调整都会刷新 FORK_REV，只改变版本身份串，不影响上述门禁结论。

---

## 依赖升级（2026-12-11，Go 12 月安全批）

- **背景**：Jenkins govulncheck 门禁报 `59 affecting / 28 module-level`，涉及 `GO-2026-7037`、`7038`、`7039`、`7049`、`7051`、`7052`。原 builder Go 1.27.4 和 x/net v0.62.0 落在相关漏洞影响范围内。
- **变更范围**：builder 升为 Go 1.27.5，锁定 Docker 官方 OCI image index `golang@sha256:136941523eae697a27517a6ecc060bdb3638096779dc6159a0760eb4f784a0cd`；通过注册表 manifest/config 的 SHA-256 校验及 linux/amd64 配置中的 `GOLANG_VERSION=1.27.5` 核对版本。x/net 升至 v0.64.0，Go 工具同步更新 x/mod v0.42.0、x/sync v0.25.0、x/sys v0.50.0、x/text v0.44.0、x/tools v0.52.0，以及 `go.sum` / `vendor/`；最低 Go 语言版本仍为 1.26.0。
- **补丁保留**：vendor 重生成后恢复 goproxy 的 CONNECT 钩子和 versioninfo 的 `DirtyBuild=false` 定制；两个模块分别 17 / 7 个文件的清单及 SHA-256 与升级前逐文件一致。
- **发布影响**：无 API、数据库、配置项或采集生命周期变更；runtime 和扫描工具锁引用保持原值。builder 锁引用及 fork 指纹变化将触发代理镜像重建；保留 govulncheck 0 affecting、Trivy 0 HIGH/CRITICAL 门禁。
- **验证**：Go 1.27.5 下 `go mod verify` 与 Linux/amd64 `CGO_ENABLED=0 go build -mod=vendor -trimpath` 通过；锁定 Linux builder 下确定性 `go test -race -tags nointegration ./... -count=1`、四项本地 cmd 安全测试及 `go vet ./...` 均通过。govulncheck v1.7.0（Windows 主机运行、Linux/amd64 扫描目标，Go 1.27.5）使用 `2026-12-10T21:46:02Z` 更新的漏洞库，输出 256 条 JSON 记录、0 affecting、0 module-level。部署契约中 link-check 专项 6 项通过。全量部署契约在升级前已存在 1 项失败（生成域 `.env.example` 的 skeleton combo 配置默认值与测试期望不一致），另 44 项通过，本次不修改该无关项。尚未执行完整 Ubuntu `build.sh` 镜像 / SBOM / Trivy 链路，交由 Jenkins 继续验收；本地未生成可发布镜像 digest。

---

## 测试稳定性修复（2026-12-11，连接成功率统计）

- **背景**：升级后的 Jenkins 在 `TestConnSuccessRateTracker/fifty-percent-success` 读到初始统计（100%、0 条连接），与预期的 50%、2 条连接不符。原测试仅等待固定 1 秒，未同步每 500 毫秒执行的后台计算与后续两项 Gauge 写入；记录还会在 2 秒后过期，断言依赖调度时机。通过临时 Go overlay 将下一次计算延迟至 1.5 秒并先等待初始空报告，稳定复现相同的四项失败。
- **修复范围**：仅修改 `pkg/smokescreen/conntrack/conn_tracker_test.go`。等待新计算时间、成功率、连接数及两项 Gauge 全部满足预期（最长 5 秒）；成功率、去重和域名归一化用例禁用记录过期，过期用例独立使用短窗口，并要求计算发生在过期之后。测试禁用 janitor 且检查已插入记录数，确保覆盖过期记录过滤，而非仅检查缓存清理后的空结果。全部原有成功率和指标断言保留。
- **发布影响**：无生产代码、依赖、API、数据库或配置变更，不跳过测试、不降低安全门禁；测试文件与本文档参与 fork 指纹，会刷新构建身份。
- **验证**：锁定 Go 1.27.5 Linux builder 下，相同的 1.5 秒延迟场景连续 3 次通过；`TestConnSuccessRateTracker` 在 `-race -count=50 -cpu=1,2,4` 下通过（150 轮、750 个子用例）。确定性全量 race、四项本地 cmd 安全测试和 `go vet ./...` 全部通过；gofmt、`git diff --check` 与 CodeGraph 同步检查通过。

---

## 说明

- 基线一致性：任何重新执行 `../scripts/import-upstream.ps1` 都会将 `fork/` 重置回上游基线（仅保留本 PATCHES.md）；实施补丁后重跑导入会丢失补丁，需先导出补丁再重放。
- 补丁验收：全部补丁完成后，必须能通过 `fork/` 内全量 Go 测试与 `ops/link-check-proxy` 集成测试（`backend/` 侧验证按主计划执行）。
