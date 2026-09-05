# Controlled Work Link Liveness Proxy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为作品引用链接验活落地一个签名绝对截止时间、代理侧 SSRF 防护和宿主机最小出网权限共同约束的生产方案，使单机 Docker Compose 中的专用 Worker 只能经受控代理访问公网 IPv4 80/443，并在整次验活 10 秒内确定结束。

**Architecture:** Python Worker 使用 Docker secret 中的当前 HMAC 密钥，为一次验活生成一个 8 秒绝对截止时间头，并通过同一个 `httpx.Proxy` 复用于全部重定向。仓库内维护固定上游版本的 `geo-smokescreen` fork；代理在 DNS 与拨号前验证签名、端口和安全配置，把同一 deadline 绑定到 HTTP context、上游连接及 CONNECT 双向连接。Compose 覆盖文件提供三个固定网段，Linux 宿主机按 Worker/代理固定 IP 应用默认拒绝规则。

**Tech Stack:** Python 3.11、Pydantic Settings、HTTPX 0.28.x、pytest、Go（Smokescreen fork）、Docker Engine、Docker Compose ≥ 2.33.1、iptables 或 nftables、systemd、Jenkins。

## Global Constraints

- 设计事实来源为 `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`；如实施中需要修改 API、数据库、链接状态判定或作品引用事实，先停止并重新评审。
- 保持 `WORK_TRACKING_LINK_CHECK_ENABLED=false`，直到代理镜像、Compose、宿主机规则和最终验收全部通过。
- 所有 Python、pytest 命令显式使用 `backend/.venv/Scripts/python.exe`；本机没有 Go，因此 Go 单测和构建使用固定 digest 的 Go builder 镜像或 Linux CI。
- 密钥只存在于部署机 secret 文件，不进入 Git、镜像层、测试输出、日志、指标或异常文本。测试只使用本文给出的公开确定性向量。
- 代理最终镜像不包含 Go 工具链、fork 源码、测试数据或运维 smoke 脚本。
- 本计划不授权创建分支、提交、推送或发布。只有用户另行明确授权时，才在各任务验收点创建小提交。
- 不运行真实公网或可能付费的 smoke，除非用户明确授权并提供自有测试端点。

---

## File Map

### GEO-Platform 应用仓库

| 路径 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/core/config.py` | 修改 | 增加密钥文件路径，并在生产启用时校验非空 |
| `backend/app/geo_monitoring/services/work_link_proxy_deadline.py` | 新增 | 严格解析密钥文件并生成签名 deadline 头 |
| `backend/app/geo_monitoring/services/work_link_checker.py` | 修改 | 构造 `httpx.Proxy`、复用签名、按剩余预算设置逐跳 timeout |
| `backend/app/worker/preflight/work_link_check.py` | 新增 | 专用 Worker 启动前读取并校验 secret |
| `backend/tests/geo_monitoring/test_work_link_proxy_deadline.py` | 新增 | Python 密钥与签名协议单测 |
| `backend/tests/geo_monitoring/test_work_link_checker.py` | 修改 | 代理头复用、剩余预算、fail-closed 与不泄漏测试 |
| `backend/tests/worker/preflight/test_work_link_check.py` | 新增 | 专用 Worker preflight 测试 |
| `backend/tests/test_config.py` | 修改 | 生产配置路径校验与 `.env.example` 契约 |
| `backend/tests/test_link_check_proxy_deployment_contract.py` | 新增 | Compose 覆盖文件、secret、网络、权限和启动顺序契约 |
| `ops/link-check-proxy/upstream.lock.json` | 新增 | 固定 Smokescreen commit、归档 URL 与 SHA-256 |
| `ops/link-check-proxy/fork/` | 新增 | 从固定归档导入的内部 fork 源码、vendor 与许可证 |
| `ops/link-check-proxy/fork/PATCHES.md` | 新增 | 本地安全补丁清单和上游升级核对项 |
| `ops/link-check-proxy/testdata/deadline_vectors.json` | 新增 | Python/Go 共用签名测试向量 |
| `ops/link-check-proxy/config.yml` | 新增 | fail-fast 的代理生产配置基线 |
| `ops/link-check-proxy/Dockerfile` | 新增 | 多阶段、非 root、不可变依赖构建 |
| `ops/link-check-proxy/images.lock.json` | 新增 | builder/runtime 镜像 digest 锁定 |
| `ops/link-check-proxy/tools.lock.json` | 新增 | govulncheck、SBOM、扫描工具版本或镜像 digest 锁定 |
| `ops/link-check-proxy/scripts/import-upstream.ps1` | 新增 | 下载、校验并导入固定上游归档 |
| `ops/link-check-proxy/scripts/build.ps1` | 新增 | 校验 lock、测试、构建、SBOM 与扫描入口 |
| `ops/link-check-proxy/scripts/smoke.sh` | 新增 | Linux 受控验收脚本，不复制进最终镜像 |
| `ops/link-check-proxy/firewall/` | 新增 | iptables、nftables、systemd、静态/动态 allowlist 与测试 |
| `docker-compose.link-check-proxy.yml` | 新增 | 代理、三网络、固定 IP、secret、healthcheck 与资源约束 |
| `.env.example` | 修改 | 增加应用与部署键，不加入任何密钥值 |
| `README.md` | 修改 | 部署、预检、密钥轮换、验收、监控和回滚；修正首次扫描周期 |
| `Jenkinsfile` / `Jenkinsfile.prod` | 修改 | 构建、扫描并只部署不可变代理 digest |
| `docs/change-notes/work-link-check-controlled-proxy.md` | 新增 | 监测侧配置、部署和行为增量 |
| `docs/geo-monitor/作品引用链接验活受控代理开发设计.md` | 修改 | 实施完成后更新状态和实际验证证据 |

### 固定 fork 的重点文件

以下路径均位于 `ops/link-check-proxy/fork/`：

| 路径 | 动作 | 职责 |
| --- | --- | --- |
| `pkg/smokescreen/config.go`、`config_loader.go` | 修改 | 新配置与 fail-fast 门禁 |
| `pkg/smokescreen/geo_deadline.go`、`geo_deadline_test.go` | 新增 | 密钥解析、HMAC、typed error、测试时钟 |
| `pkg/smokescreen/smokescreen.go`、`smokescreen_test.go` | 修改 | DNS 前门禁、端口、HTTP/CONNECT deadline、日志脱敏 |
| `pkg/smokescreen/healthcheck.go`、`healthcheck_test.go` | 修改/新增 | loopback 健康服务和运行状态 |
| `vendor/github.com/stripe/goproxy/proxy.go`、`https.go` | 修改 | CONNECT 入站连接取得当前 `ProxyCtx` deadline |
| `cmd/smokescreen.go`、`cmd/integration_test.go`、`main.go` | 修改 | 配置、进程级测试和 healthcheck 子命令 |

### Design Coverage

| 设计章节 | 对应任务 |
| --- | --- |
| §6 密钥、签名和共享绝对截止时间 | Task 1、2、3、5、7 |
| §7 代理 fork、安全配置和连接处理 | Task 4、5、6、7、8 |
| §8–10 Compose 网络与宿主机策略 | Task 10、11 |
| §11 健康与可观测性 | Task 8、9、13 |
| §12 应用配置 | Task 2、3、10、12 |
| §13 供应链 | Task 4、9 |
| §14–17 发布、验收、状态语义与回滚 | Task 12、13 |
| §18 IPv4-only 与动态依赖限制 | Task 10、11、12、13 |

## Protocol Constants

```text
header name: X-GEO-Link-Check-Deadline
version: v1
hard timeout: 8000 ms
check_id: 32 个小写十六进制字符（16 个随机字节）
key_id: [A-Za-z0-9._-]{1,32}
signature: 64 个小写十六进制字符
payload: version + "\n" + key_id + "\n" + check_id + "\n" + deadline_epoch_ms
header: version + ";" + key_id + ";" + check_id + ";" + deadline_epoch_ms + ";" + signature
```

Python 与 Go 共用的公开测试向量固定为：

```json
{
  "key_id": "test-key-1",
  "secret_base64url": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
  "check_id": "00112233445566778899aabbccddeeff",
  "deadline_epoch_ms": 1786912345678,
  "payload": "v1\ntest-key-1\n00112233445566778899aabbccddeeff\n1786912345678",
  "signature_hex": "05238ed4ebed94a54d55a3a54289249dd9dca26a158c720e75b46bf9880a37f0"
}
```

## Task 1: 锁定跨语言密钥与签名协议

**Files:**

- Create: `ops/link-check-proxy/testdata/deadline_vectors.json`
- Create: `backend/app/geo_monitoring/services/work_link_proxy_deadline.py`
- Create: `backend/tests/geo_monitoring/test_work_link_proxy_deadline.py`

- [ ] **Step 1: 写失败测试，覆盖严格密钥格式与公开签名向量**

测试一至两把密钥、active key 必须存在、重复 JSON key、未知顶层字段、非法 `key_id`、有填充或非法 Base64URL、解码长度不是 32 字节、签名完全匹配共享向量，以及异常文本不包含 secret。

```python
def test_build_deadline_header_matches_shared_vector(tmp_path):
    ring = load_deadline_key_ring(write_test_key_file(tmp_path))
    header = build_proxy_deadline_header(
        ring,
        now_epoch_ms=1786912337678,
        check_id="00112233445566778899aabbccddeeff",
    )
    assert header.endswith(
        "05238ed4ebed94a54d55a3a54289249dd9dca26a158c720e75b46bf9880a37f0"
    )
```

- [ ] **Step 2: 运行并确认因模块不存在而失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_proxy_deadline.py
```

Expected: collection error 指向新模块尚不存在。

- [ ] **Step 3: 实现最小协议模块**

```python
DEADLINE_HEADER_NAME = "X-GEO-Link-Check-Deadline"
PROXY_HARD_TIMEOUT_MS = 8_000

@dataclass(frozen=True)
class DeadlineKeyRing:
    active_key_id: str
    keys: Mapping[str, bytes]

def load_deadline_key_ring(path: str | Path) -> DeadlineKeyRing: ...

def build_proxy_deadline_header(
    key_ring: DeadlineKeyRing,
    *,
    now_epoch_ms: int | None = None,
    check_id: str | None = None,
) -> str: ...
```

用 `json.loads(..., object_pairs_hook=...)` 检测重复键；只接受无填充 Base64URL；使用 `secrets.token_hex(16)` 和 HMAC-SHA256；错误只指出字段与规则，不回显输入。

- [ ] **Step 4: 运行专项测试并确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_proxy_deadline.py
```

Expected: all passed。

## Task 2: 增加生产配置与专用 Worker preflight

**Files:**

- Modify: `backend/app/core/config.py`
- Create: `backend/app/worker/preflight/__init__.py`
- Create: `backend/app/worker/preflight/work_link_check.py`
- Modify: `backend/tests/test_config.py`
- Create: `backend/tests/worker/preflight/test_work_link_check.py`

- [ ] **Step 1: 写生产配置失败测试**

生产同时开启 tracking/link-check、代理 URL、SSRF 与 hard-timeout 声明时，缺少 `WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE` 必须失败；仅给出非空路径时 Settings 可构造，不在全局配置阶段读取文件。

- [ ] **Step 2: 写专用 preflight 失败测试**

`validate_work_link_check_worker_runtime(settings)` 在关闭链接检查时不读文件；开启时缺失、不可读或格式非法均非零退出；合法测试 secret 成功；输出不含密钥。

- [ ] **Step 3: 运行并确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\worker\preflight\test_work_link_check.py
```

- [ ] **Step 4: 实现配置与 preflight**

在 `Settings` 增加：

```python
WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE: str | None = None
```

生产 validator 只校验非空路径。preflight 调用 Task 1 loader；`main()` 对已知配置错误返回退出码 2。不要在 Actor import 时读取 secret，因为 API 与 scheduler 也会导入 Actor 投递消息。

- [ ] **Step 5: 运行并确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\worker\preflight\test_work_link_check.py
```

## Task 3: 将签名 deadline 接入 `fetch_work_page()`

**Files:**

- Modify: `backend/app/geo_monitoring/services/work_link_checker.py`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py`

- [ ] **Step 1: 写代理头只生成一次且跨重定向复用的失败测试**

Fake `httpx.Proxy` 捕获 headers，Fake Client 返回一次 302 和一次 200。断言一次 key load、一次 `check_id`、一个 Proxy/Client；target headers 中没有内部头。

- [ ] **Step 2: 写逐跳剩余预算与 fail-closed 测试**

注入单调时钟 `0.0 → 1.0 → 6.5`，断言两跳 timeout 不大于 9 秒和 3.5 秒。预算耗尽、密钥缺失/非法、hard-timeout 声明为 false 时，Client 不得构造。

- [ ] **Step 3: 运行并确认新增断言失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_checker.py
```

- [ ] **Step 4: 实现一个验活对应一个 Proxy 和 deadline**

```python
app_deadline = monotonic() + timeout_seconds
key_ring = load_deadline_key_ring(settings.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE)
proxy_header = build_proxy_deadline_header(key_ring)
proxy = httpx.Proxy(
    settings.WORK_TRACKING_LINK_CHECK_PROXY_URL,
    headers={DEADLINE_HEADER_NAME: proxy_header},
)

with httpx.Client(proxy=proxy, timeout=None, follow_redirects=False, headers=target_headers) as client:
    remaining = app_deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("作品链接检查超过总时限")
    with client.stream("GET", current, timeout=httpx.Timeout(remaining)) as response:
        ...
```

保留 `resolve_dns=False`、流式大小限制、逐跳 URL 校验和现有状态语义。内部头只放 `httpx.Proxy.headers`。

- [ ] **Step 5: 运行两个 Python 专项文件并确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_link_proxy_deadline.py backend\tests\geo_monitoring\test_work_link_checker.py
```

## Task 4: 导入并锁定 Smokescreen fork 基线

**Files:**

- Create: `ops/link-check-proxy/upstream.lock.json`
- Create: `ops/link-check-proxy/scripts/import-upstream.ps1`
- Create: `ops/link-check-proxy/fork/`
- Create: `ops/link-check-proxy/fork/PATCHES.md`

- [ ] **Step 1: 写精确上游 lock**

```json
{
  "repository": "https://github.com/stripe/smokescreen.git",
  "commit": "131fba29ce1e3c2b9d78f359a2fb633703d5013d",
  "archive_url": "https://codeload.github.com/stripe/smokescreen/tar.gz/131fba29ce1e3c2b9d78f359a2fb633703d5013d",
  "archive_sha256": "c79a7ee3c82516b027ca0c2fd771bd203bdac79b2354e40ae5ac41b7e4e57850"
}
```

- [ ] **Step 2: 实现可重复导入脚本**

脚本读取 lock、下载到新临时目录、先校验 SHA-256 再解包；拒绝绝对路径和逃逸条目；校验通过后同步到 `fork/`；保留 `LICENSE`、`go.mod`、`go.sum`、`vendor/` 与上游测试，不复制 `.git`。

- [ ] **Step 3: 执行导入并校验基线**

```powershell
pwsh -File ops\link-check-proxy\scripts\import-upstream.ps1
```

Expected: hash 与 lock 完全一致；fork 中存在 `LICENSE`、`go.mod`、`pkg/smokescreen/smokescreen.go` 和 vendor tree。

- [ ] **Step 4: 建立补丁清单**

`PATCHES.md` 逐项记录协议/key parser、生产门禁、DNS 前认证、端口限制、HTTP deadline、CONNECT 双向 deadline、上游代理头拒绝、健康端点、指标、日志脱敏和 vendored goproxy hook；每项关联修改文件及测试名。

## Task 5: 在 Go fork 中实现严格配置与 deadline 协议

**Files:**

- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/config.go`
- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/config_loader.go`
- Create: `ops/link-check-proxy/fork/pkg/smokescreen/geo_deadline.go`
- Create: `ops/link-check-proxy/fork/pkg/smokescreen/geo_deadline_test.go`
- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/smokescreen_test.go`

- [ ] **Step 1: 写 Go 协议失败测试**

读取共享向量，覆盖合法签名、缺失/多值头、未知版本/key、非法字段长度、过期、未来超过 8 秒时“接受但有效 deadline 截断为接收时间加 8 秒”、常量时间 HMAC 路径，以及与 Python 相同的密钥 JSON 拒绝矩阵。

- [ ] **Step 2: 写配置门禁失败测试**

以下任一情况 `Config.Validate()` 都失败：六个新字段无效、`hard_timeout <= 0` 或大于 8 秒、端口集合不是精确 `{80,443}`、private ranges 开启、allow ranges/addresses 非空、上游 HTTP/HTTPS proxy 非空、selector/MITM 能力开启、health 非 loopback、key 文件非法。

- [ ] **Step 3: 在 Linux CI 或固定 Go builder 中确认测试失败**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen -run 'TestGeoDeadline|TestGeoProductionConfig' -count=1
```

- [ ] **Step 4: 实现配置字段与 strict YAML**

```go
RequireGeoDeadlineHeader bool
DeadlineKeysFile string
HardTimeout time.Duration
DisableKeepAlives bool
AllowedDestinationPorts map[uint16]struct{}
HealthListenAddress string
DeadlineKeys *GeoDeadlineKeyRing
Now func() time.Time
```

`LoadConfig()` 使用 strict YAML；`Validate()` 加载 key ring、固定默认时钟、强制安全门禁，并设置 `Transport.DisableKeepAlives=true`。错误不得包含密钥内容。

- [ ] **Step 5: 实现协议函数**

```go
func loadGeoDeadlineKeyRing(path string) (*GeoDeadlineKeyRing, error)
func validateGeoDeadlineHeader(
    values []string,
    ring *GeoDeadlineKeyRing,
    receivedAt time.Time,
    hardTimeout time.Duration,
) (time.Time, GeoDeadlineRejectReason, error)
```

有效 deadline 为 `min(signedDeadline, receivedAt+hardTimeout)`；使用 `hmac.Equal`；不接受空白容错、额外字段、大小写变体或多个头值。

- [ ] **Step 6: 运行专项测试并确认通过**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen -run 'TestGeoDeadline|TestGeoProductionConfig' -count=1
```

## Task 6: 在 DNS 前实施认证、端口与上游代理门禁

**Files:**

- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/smokescreen.go`
- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/smokescreen_test.go`

- [ ] **Step 1: 写“拒绝时不解析、不拨号”失败测试**

为 resolver/dialer 注入计数器。缺失、伪造、过期签名，端口 22/5432/6379，以及 `X-Upstream-Https-Proxy` 存在时，HTTP 与 CONNECT 均拒绝，计数保持 0。

另加混合 DNS 测试：resolver 同时返回公网与私网地址时，dialer 只收到已经分类为允许的公网地址；只返回私网、CGNAT、loopback、link-local、元数据或 IPv6 嵌入地址时不拨号。

- [ ] **Step 2: 写头部与日志不泄漏测试**

允许请求的目标不得收到内部头；captured logs 不含 signature、secret、query、userinfo 或 check_id。移除现有会记录 `RequestURI` query 的 debug 字段。

- [ ] **Step 3: 运行并确认失败**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen -run 'TestGeoGate|TestGeoHeaderStripped|TestGeoLogsRedacted' -count=1
```

- [ ] **Step 4: 在 HTTP/CONNECT handler 起点调用统一门禁**

构造 destination 后、`checkIfRequestShouldBeProxied()` 前调用 `authorizeGeoRequest()`：验证 deadline；拒绝客户端上游代理选择头；校验端口；将 deadline 放入 `SmokescreenContext`；立即删除内部头。失败时不进入 ACL、DNS 或 dialer。

- [ ] **Step 5: 固定拒绝语义**

协议/签名/端口/上游代理选择返回 403；签名过期返回 504；限流保持 429/503。日志只含 `missing_deadline`、`invalid_signature`、`expired_deadline`、`blocked_port` 等低基数 reason。

- [ ] **Step 6: 运行上游 package 回归**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen -count=1
```

## Task 7: 实现 HTTP 与 CONNECT 固定硬截止时间

**Files:**

- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/smokescreen.go`
- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/smokescreen_test.go`
- Modify: `ops/link-check-proxy/fork/vendor/github.com/stripe/goproxy/proxy.go`
- Modify: `ops/link-check-proxy/fork/vendor/github.com/stripe/goproxy/https.go`
- Modify: `ops/link-check-proxy/fork/cmd/integration_test.go`

- [ ] **Step 1: 写 HTTP 慢响应/慢流失败测试**

本地测试 server 在建连、响应头及 body read 持续推进时间。断言到期后 context 取消、body 关闭、并发槽释放；持续有字节也不能刷新预算。

- [ ] **Step 2: 写 CONNECT 双向 deadline 失败测试**

分别覆盖客户端持续上传、目标持续下载、双方静默；断言入站/出站连接得到同一绝对 `SetDeadline`，到期后 tunnel 关闭并归还 limiter。

- [ ] **Step 3: 运行并确认失败**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen ./cmd -run 'TestGeoHTTPHardDeadline|TestGeoConnectHardDeadline' -count=1
```

- [ ] **Step 4: 绑定 HTTP context 与上游连接**

`SmokescreenContext` 增加 `Deadline time.Time`。HTTP round trip 使用 `context.WithDeadline`；成功响应 body wrapper 在 `Close()` 时 cancel，失败立即 cancel。`dialContext()` 使用 `min(ConnectTimeout, remaining)`，成功后立即 `conn.SetDeadline(sctx.Deadline)`。

- [ ] **Step 5: 修改 vendored goproxy CONNECT hook**

把 `ConnectClientConnHandler func(net.Conn) net.Conn` 改为 `ConnectClientConnHandler func(ctx *ProxyCtx, conn net.Conn) net.Conn`，并移到 CONNECT handlers 完成、`ctx.UserData` 可用之后。Smokescreen 对 proxy client 设置同一 deadline，上游仍由 `dialContext()` 设置。禁止无审查运行会覆盖该修改的 `go mod vendor`。

- [ ] **Step 6: 运行专项、race 与完整上游测试**

```bash
cd ops/link-check-proxy/fork
go test ./pkg/smokescreen ./cmd -run 'TestGeoHTTPHardDeadline|TestGeoConnectHardDeadline' -count=1
go test -race ./pkg/smokescreen ./cmd -count=1
go test ./... -count=1
```

## Task 8: 增加健康检查、指标和致命故障退出

**Files:**

- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/healthcheck.go`
- Create: `ops/link-check-proxy/fork/pkg/smokescreen/healthcheck_test.go`
- Modify: `ops/link-check-proxy/fork/pkg/smokescreen/metrics/metrics.go`
- Modify: `ops/link-check-proxy/fork/cmd/smokescreen.go`
- Modify: `ops/link-check-proxy/fork/main.go`

- [ ] **Step 1: 写健康失败测试**

只允许 `127.0.0.1:4751`；配置/key/guard/listener 正常为 200；shutting-down 或关键组件未就绪为 503；health listener 失败导致主进程非零退出；健康检查不访问 DNS/公网。

- [ ] **Step 2: 写 metrics label 测试**

要求请求总数、允许、拒绝原因、DNS 失败、签名失败、硬超时、当前 HTTP/CONNECT、限流计数；禁止 URL、query、signature、key/key_id 和 check_id 标签。

- [ ] **Step 3: 实现健康服务与 CLI**

先完成配置/key 校验，再监听 proxy/health；任一关键 listener 异常结束都非零退出。二进制支持：

```text
geo-smokescreen healthcheck --url http://127.0.0.1:4751/healthz
```

子命令超时 2 秒，只接受 200，不跟随重定向。

- [ ] **Step 4: 运行完整 Go 测试**

```bash
cd ops/link-check-proxy/fork
go test -race ./... -count=1
go vet ./...
```

## Task 9: 构建最小代理镜像并建立供应链门禁

**Files:**

- Create: `ops/link-check-proxy/images.lock.json`
- Create: `ops/link-check-proxy/tools.lock.json`
- Create: `ops/link-check-proxy/Dockerfile`
- Create: `ops/link-check-proxy/.dockerignore`
- Create: `ops/link-check-proxy/scripts/build.ps1`
- Modify: `Jenkinsfile`
- Modify: `Jenkinsfile.prod`

- [ ] **Step 1: 解析并记录 builder/runtime 完整 digest**

在受信 CI 节点拉取批准的 Go builder 和最小非 root runtime，用 `docker image inspect --format '{{index .RepoDigests 0}}'` 取得完整 digest，写入仅含 `builder`、`runtime`、`resolved_at` 的 `images.lock.json`。`tools.lock.json` 固定 `govulncheck` module version，以及 SBOM、镜像扫描工具的不可变镜像 digest。构建脚本拒绝 tag-only、`latest`、未锁版本或非 `@sha256:` 镜像值。

- [ ] **Step 2: 写 Docker build contract 失败检查**

断言最终阶段用户为 65532，只含 `geo-smokescreen` 与 CA certificates，没有 shell/Go/git/source/testdata；builder 使用 `-mod=vendor`、`CGO_ENABLED=0`。

- [ ] **Step 3: 实现多阶段 Dockerfile 与构建脚本**

顺序固定为：校验 lock → Go unit/race/vet → `govulncheck` → 静态二进制 → 最终镜像 → SBOM → 镜像漏洞扫描 → 输出不可变 `LINK_CHECK_PROXY_IMAGE` digest。生产发布只消费内部 registry digest，不从 GitHub 拉源码。

- [ ] **Step 4: 接入 Jenkins**

`Jenkinsfile` 归档测试报告、SBOM、漏洞扫描 JSON 和镜像 digest；`Jenkinsfile.prod` 只读取已批准 digest。测试、high/critical 漏洞门禁或 digest 校验失败均阻止发布。现有 `restartServices` 已包含 `worker-work-link-check`，不要重复增加。

- [ ] **Step 5: 验证最终镜像**

```bash
docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" --version
docker run --rm --entrypoint /usr/local/bin/geo-smokescreen "$LINK_CHECK_PROXY_IMAGE" healthcheck --url http://127.0.0.1:1/healthz
```

Expected: 第一条输出固定版本；第二条在 2 秒内非零退出；导出文件系统后确认无工具链、fork 源码或测试文件。

## Task 10: 增加 Compose 覆盖文件与专用 Worker 启动链

**Files:**

- Create: `ops/link-check-proxy/config.yml`
- Create: `docker-compose.link-check-proxy.yml`
- Create: `backend/tests/test_link_check_proxy_deployment_contract.py`
- Modify: `backend/tests/test_deployment_contract.py`

- [ ] **Step 1: 写部署契约失败测试**

覆盖代理无 `ports`、非 root/read-only/cap-drop/no-new-privileges、secret 只挂载代理和 link-check Worker、healthcheck 使用二进制、Worker 等待 `service_healthy`、三个 `/29` 与固定 IP、IPv6 关闭、client 网络 internal、Worker/代理 `gw_priority:1`、Worker 不加入 default、Worker drop `NET_RAW`。

- [ ] **Step 2: 写 Worker 启动顺序测试**

覆盖文件使用显式 shell 数组，先运行 `python -m app.worker.preflight.work_link_check`，成功后才 `exec dramatiq app.worker.actors.work_link_check -Q work_link_check`。API/scheduler/其他 Worker 不挂载 secret、不运行 preflight。

- [ ] **Step 3: 运行并确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_link_check_proxy_deployment_contract.py backend\tests\test_deployment_contract.py
```

- [ ] **Step 4: 实现配置与覆盖文件**

采用 control `172.30.249.0/29`、client `172.30.250.0/29`、egress `172.30.251.0/29`；Worker 为 `.2`，proxy 为 `.3`。代理只允许 80/443、IPv4、8 秒 hard timeout、4 个 HTTP/CONNECT 并发和 loopback health；allow range/address 为空。

- [ ] **Step 5: 验证合并 Compose**

用临时合法测试 key 文件和语法有效的测试镜像 digest 运行：

```powershell
docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml config
```

Expected: Worker 只有 control/client 两网；proxy 只有 client/egress 两网；secret 内容不显示。

- [ ] **Step 6: 运行部署契约并确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_link_check_proxy_deployment_contract.py backend\tests\test_deployment_contract.py backend\tests\test_config.py
```

## Task 11: 实现 Linux 宿主机 egress 策略与持久化

**Files:**

- Create: `ops/link-check-proxy/firewall/iptables.sh`
- Create: `ops/link-check-proxy/firewall/nftables.nft`
- Create: `ops/link-check-proxy/firewall/link-check-egress.service`
- Create: `ops/link-check-proxy/firewall/link-check-control-refresh.service`
- Create: `ops/link-check-proxy/firewall/link-check-control-refresh.timer`
- Create: `ops/link-check-proxy/firewall/link-check-control.allow.example`
- Create: `ops/link-check-proxy/firewall/link-check-control.sources.example`
- Create: `ops/link-check-proxy/firewall/refresh-control-allow.sh`
- Create: `ops/link-check-proxy/firewall/tests/firewall.bats`
- Create: `ops/link-check-proxy/firewall/tests/mocks/`

- [ ] **Step 1: 定义运维输入契约**

安装命令要求 `LINK_CHECK_FIREWALL_BACKEND=iptables` 或 `nftables` 和 root-only 静态 allow 文件。每行格式为 `tcp CIDR PORT LABEL`；只允许 PostgreSQL、Redis、Nacos 与显式 DNS 依赖端口，拒绝全网 CIDR和端口范围。可选动态源文件每行格式为 `tcp FQDN PORT APPROVED_CIDR LABEL`；解析出的每个 A 记录必须落在该行 `APPROVED_CIDR` 内，否则整次刷新失败并保留上一版集合。示例仅使用 RFC 5737 文档地址/域名并注明不可部署。

- [ ] **Step 2: 写规则渲染与幂等失败测试**

Bats mock `docker`、`getent`、`iptables`、`ipset`、`nft`：验证 IP/网段与 Compose 一致，重复 install 不叠加，check 能发现缺失，uninstall 只删 `geo-link-check` 专用链/表，两 backend 不能同时启用；动态解析越出批准 CIDR、无 A 记录或部分失败时不得发布半套集合。

- [ ] **Step 3: 实现 iptables 路径**

在 `DOCKER-USER` 按固定源 IP处理：显式允许 `172.30.250.2 → 172.30.250.3:4750/tcp`；Worker control `172.30.249.2` 仅允许 allow 集合与 established/related；proxy egress `172.30.251.3` 仅允许 TCP 80/443 且目的不在 reserved ipset；其余拒绝。reserved set 至少包含 loopback、RFC1918、CGNAT、link-local、TEST-NET、benchmark、multicast、future/reserved 和 `169.254.169.254/32`。

- [ ] **Step 4: 实现 nftables 路径**

创建唯一 `inet geo_link_check` 表和独立 forward base chain，priority 明确早于 Docker forward；不得引用 `DOCKER-USER`。sets 表达 reserved 与 control allowlist；同样显式允许 client 网段的 Worker 到代理 4750，并对 control/egress 固定源 IP默认拒绝。

- [ ] **Step 5: 实现 systemd 生命周期**

主 unit 使用 `After=docker.service network-online.target`、`Requires=docker.service`；启动前校验实际 subnet/IP、backend、allow 文件权限；安装后运行 check；停止时只卸载专用规则。动态源存在时，refresh service 在临时集合完整构建并校验后用 `ipset swap` 或 nftables 原子 transaction 替换，timer 定期刷新；失败保留旧集合并使健康检查/告警可见。若依赖地址会变化而 refresh timer 未通过测试，发布门禁必须保持链接检查关闭。

- [ ] **Step 6: 运行静态与 mock 测试**

```bash
shellcheck ops/link-check-proxy/firewall/iptables.sh ops/link-check-proxy/firewall/refresh-control-allow.sh ops/link-check-proxy/scripts/smoke.sh
bats ops/link-check-proxy/firewall/tests/firewall.bats
```

## Task 12: 文档、环境变量与受控 smoke

**Files:**

- Modify: `.env.example`
- Modify: `README.md`
- Create: `ops/link-check-proxy/scripts/smoke.sh`
- Create: `docs/change-notes/work-link-check-controlled-proxy.md`
- Modify: `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`

- [ ] **Step 1: 更新 `.env.example`**

增加安全空值/默认：`WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`、`LINK_CHECK_PROXY_IMAGE`、`LINK_CHECK_DEADLINE_KEYS_FILE`、三个网段/IP、firewall backend、control allow file。不得添加 key、signature、真实内网地址或 registry 凭据。

- [ ] **Step 2: 更新 README**

写清 Compose ≥ 2.33.1、Linux-only firewall、网段冲突预检、secret 生成/权限、代理 digest、合并 Compose、发布顺序、指标、轮换与回滚。把“默认每 300 秒扫描首次检查”修正为当前事实：首次检查扫描使用 `WORK_CITATION_PROJECTION_SCAN_SECONDS` 默认 60 秒；`WORK_TRACKING_LINK_CHECK_SCAN_SECONDS` 不再描述为首次检查来源。

- [ ] **Step 3: 实现不进入镜像的 smoke 脚本**

要求操作者显式提供自有公网 HTTP、HTTPS、慢流、多跳、私网重定向 URL；默认不执行公网请求。检查缺失/伪造/过期签名、22/5432/6379、Worker 绕过、代理停止、重启后 IP/路由/规则、IPv6-only 失败。只输出场景、状态码、耗时和低基数原因。

- [ ] **Step 4: 写 change-note**

记录新增配置、无 API/数据库变化、`request_failed` 语义保持、Compose/firewall 影响、测试、README 和回滚。不要修改监测总 API 文档与原型映射。

- [ ] **Step 5: 完成验收后更新设计状态**

仅 Task 13 全部通过后，把设计状态改为“已实施并验收”，补充真实镜像 digest、firewall backend、生产网段和验证日期，不记录 secret。

## Task 13: 全量验证与发布门禁

**Files:** Verify all files above.

- [ ] **Step 1: Python 专项回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_link_proxy_deadline.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\worker\preflight\test_work_link_check.py backend\tests\test_config.py backend\tests\test_link_check_proxy_deployment_contract.py backend\tests\test_deployment_contract.py
```

- [ ] **Step 2: 监测域回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
```

- [ ] **Step 3: Go、安全与镜像验证**

```bash
cd ops/link-check-proxy/fork
go test -race ./... -count=1
go vet ./...
govulncheck ./...
```

随后运行镜像 build、SBOM、扫描和最终层检查。Expected: 无测试/race/vet 失败；漏洞门禁符合组织策略；镜像使用 lock digest。

- [ ] **Step 4: Compose 静态与本地健康验收**

```bash
docker compose version
docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml config
docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml up -d link-check-proxy
docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml ps link-check-proxy
```

Expected: Compose ≥ 2.33.1；proxy healthy；无 published port；只加入 client/egress 网络。

- [ ] **Step 5: Linux firewall 验收**

验证 Worker 到批准的 PostgreSQL/Redis/Nacos 正常，其他直连失败；proxy 只可到公网 IPv4 80/443；元数据、私网、Docker 网段和其他端口失败。Docker、容器和主机各重启一次后重复 check。

- [ ] **Step 6: 经明确授权后运行完整受控 smoke**

逐项记录 HTTP/HTTPS、伪造/过期签名、头不泄漏、共享重定向 deadline、持续慢流、混合 DNS、私网/元数据、非 80/443、绕过代理、代理故障、密钥轮换和 IPv6-only。整次 Worker 调用不得超过 10 秒。

- [ ] **Step 7: 文档与差异检查**

```powershell
git diff --check
rg -n "BEGIN (RSA|OPENSSH|EC) PRIVATE KEY" .env.example README.md docs ops backend
git status --short
```

Expected: 无空白错误、真实 secret 或无关改动；工作树只包含本功能文件。

- [ ] **Step 8: CodeGraph 同步（仅源码已改且仓库存在 `.codegraph/` 时）**

```powershell
codegraph status
codegraph sync
codegraph status
```

## Release Decision

只有以下条件同时满足才允许把两个代理能力声明设为 `true`：

- Python/Go/部署契约测试全部通过；
- 代理、builder、runtime 均以 digest 固定，并有 SBOM/扫描证据；
- 生产网段通过冲突预检，firewall backend 与持久化规则已验证；
- 自有公网端点 smoke 全部通过，慢流/多跳总耗时不超过 10 秒；
- Worker 不能绕过代理，代理不能访问私网、元数据或非 80/443；
- 密钥轮换与回滚演练通过；
- README、change-note 和设计状态与真实部署一致。

任一项不满足，保持 `WORK_TRACKING_LINK_CHECK_ENABLED=false`；不得用两个能力布尔值代替实际能力证明。
