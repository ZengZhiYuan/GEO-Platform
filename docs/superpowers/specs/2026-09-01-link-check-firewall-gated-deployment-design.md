# 作品引用链接验活受控代理防火墙门禁发布设计

- 日期：2026-09-01
- 分支：`dev-feat/zzy-optimize_work_citation_tracking_logic`
- 状态：书面规格已确认，实施完成（2026-09-01；自动化测试通过，bats 与真实
  Linux 主机验收命令见 `ops/link-check-proxy/firewall/HOST_ACCEPTANCE.md`，
  待授权 Linux 测试主机补跑）

## 1. 背景与问题

作品引用链接验活通过 `link-check-proxy`、专用 Worker、三张固定 /29 网络和
宿主机 egress 防火墙形成多层安全边界。当前实现存在一个首次部署循环依赖：

1. `Jenkinsfile` 与 `Jenkinsfile.prod` 都在部署末尾启动
   `worker-work-link-check`；
2. `ops/link-check-proxy/firewall/iptables.sh install` 的网络 preflight 要求
   Proxy 和 Worker 的全部固定 IP 已实际分配；
3. README 与开发设计要求先安装防火墙，再启动 Worker；
4. 当前测试环境部署手册尝试在 Jenkins 前只启动 Proxy，但随后执行的防火墙
   preflight 又会因 Worker IP 不存在而失败。

该冲突不能通过调整文档措辞解决。生产环境还存在主机重启竞态：Docker 的
`restart: unless-stopped` 可能在 systemd 恢复防火墙规则前拉起 Worker。即使
应用开关关闭时业务入口会 no-op，也不能把短暂无宿主机防火墙视为生产安全
发布路径。

## 2. 目标与非目标

### 2.1 目标

- 测试与生产首次部署均使用同一套 fail-closed 两阶段流程；
- 防火墙规则未确认就绪时，专用 Worker 不启动 Dramatiq；
- Jenkins 无需、也不得获得修改宿主机防火墙的 sudo 权限；
- root 运维完成防火墙安装后，Jenkins 通过只读门禁决定是否允许启动 Worker；
- 主机重启、Docker 重启、规则卸载、backend 或拓扑漂移均不能复用失效状态；
- 后续普通升级在防火墙契约未变化时保持单次 Jenkins 部署；
- 测试通过的代理不可变 digest 才能进入生产；
- 现有旧 acceptance 容器、临时密钥与 Compose 覆盖文件有明确迁移边界。

### 2.2 非目标

- 不授予 Jenkins 远程账号 sudo 或直接修改 iptables/nftables 的能力；
- 不自动开启 `WORK_TRACKING_LINK_CHECK_ENABLED`；
- 不改变三张 /29 网络、固定 IP、代理协议或业务验活语义；
- 不通过临时占位容器伪造 Worker IP；
- 不把测试环境使用的 tag、临时密钥或 acceptance 文件带入生产；
- 不在本次改造中补做 nftables 尚未完成的真实主机验收，但保留同一就绪契约。

## 3. 安全不变量

1. `worker-work-link-check` 启动 Dramatiq 前必须同时满足：
   - 宿主机防火墙就绪契约有效；
   - Proxy 健康；
   - 链接检查启用时 deadline key ring 有效。
2. 防火墙就绪契约缺失、过期、格式错误、backend 不符或拓扑不符时，Worker
   preflight 退出码为 2，不启动消费进程。
3. Jenkins 必须在停止其他后台服务之前执行防火墙只读门禁，避免门禁失败造成
   无关服务中断。
4. 防火墙显式卸载时若专用 Worker 固定 IP 端点仍存在，卸载必须失败并保留
   规则；仅 stop 但未移除的容器也属于不可卸载状态。
5. systemd 普通 stop/restart 不产生“Worker 仍运行但规则已卸载”的窗口；规则
   只允许通过显式、受保护的卸载命令删除。
6. 生产首次部署必须先完成 Proxy-only bootstrap，再由 root 安装防火墙，最后
   执行正常 Jenkins 部署；不得用应用开关关闭替代宿主机隔离。

## 4. 防火墙就绪契约

### 4.1 文件与权限

固定路径：

```text
/etc/link-check-proxy/firewall.ready
```

文件由 root 在规则安装与 `check` 均成功后原子写入，所有者为
`root:root`、权限为 `0644`。内容不含密钥、URL、内网依赖地址或其他敏感值，
只记录低敏感度部署契约。

选择 `/etc` 而非 `/run` 的原因：已有 Worker 容器在主机重启时需要一个仍可
绑定挂载的源文件。文件持久化不代表状态可跨启动复用，`boot_id` 会使旧状态在
新内核启动后失效。

### 4.2 严格字段

使用逐行 `key=value`，只允许且必须包含以下字段：

```text
contract_version=1
boot_id=<当前 /proc/sys/kernel/random/boot_id>
backend=iptables|nftables
control_subnet=172.30.249.0/29
control_worker_ip=172.30.249.2
client_subnet=172.30.250.0/29
client_worker_ip=172.30.250.2
client_proxy_ip=172.30.250.3
egress_subnet=172.30.251.0/29
egress_proxy_ip=172.30.251.3
proxy_port=4750
```

校验拒绝未知字段、重复字段、缺失字段和不精确匹配。固定拓扑发生任何变化时
必须同步更新 Compose、防火墙脚本、Worker 校验和契约测试，并递增
`contract_version`。

### 4.3 生命周期

- `iptables.sh install`：安装/刷新规则，但不单独声明就绪；
- `iptables.sh check-and-mark-ready`：以 root 再次检查实际规则，成功后原子写入
  当前 boot ID 的就绪文件；
- `iptables.sh check-ready`：纯只读、无需 root，验证文件权限、boot ID、backend
  和拓扑；供 Jenkins 与 Worker 使用；
- `iptables.sh clear-ready`：只删除就绪文件，不删除规则；
- `iptables.sh uninstall`：先验证专用 Worker 固定 IP 端点已不存在，再删除规则
  和就绪文件；发现运行中或已停止但未移除的 Worker 容器时非零退出，规则保持
  不变。

`/usr/local/sbin/iptables.sh` 以 `root:root 0755` 安装，使 Jenkins 账号可以执行
纯只读的 `check-ready`；该权限不授予 sudo，也不赋予修改内核防火墙的能力。
`install`、`check-and-mark-ready`、`clear-ready` 和 `uninstall` 仍只能由 root 运维
流程调用。

`link-check-egress.service` 调整为：

```text
ExecStart=install
ExecStartPost=check-and-mark-ready
ExecReload=install + check-and-mark-ready
ExecStop=clear-ready
```

因此 `systemctl reload` 可安全刷新 allowlist；`stop/restart` 不再隐式卸载内核
规则。完整回滚需先停止并移除专用 Worker 容器，再显式执行
`iptables.sh uninstall`。

## 5. 防火墙 preflight 拆分

当前 `preflight_networks` 要求 Proxy 与 Worker 全部在线。修改后分为两个职责：

- **安装前拓扑检查：** Proxy 使用的 client/egress 网络必须存在、子网精确
  匹配且两个 Proxy 固定 IP 已分配；control 网络若已存在则必须匹配，首次
  bootstrap 时允许它尚未创建；Worker IP 可以尚未分配，因为规则可安全引用
  未出现的固定源 IP；
- **发布后运行检查：** Worker 启动后确认 control/client 固定 IP、默认路由、
  Proxy 固定 IP和防火墙就绪契约均匹配。

该拆分解除“先装防火墙必须先运行 Worker”的循环，同时保留对真实网络和 Proxy
端点的校验。安装阶段不接受网络缺失、子网不一致或 Proxy IP 不一致。

## 6. Worker fail-closed 启动门禁

`docker-compose.yml` 为 `worker-work-link-check` 只读挂载宿主机
`/etc/link-check-proxy/firewall.ready`，容器内固定路径为
`/run/link-check-firewall/firewall.ready`。使用长语法 bind mount，并禁止 Compose
在源文件缺失时自动创建目录。

Worker preflight 的顺序：

1. 从新增 Settings 字段
   `WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE` 读取容器内固定路径并校验防火墙
   就绪契约；Compose 显式设置为
   `/run/link-check-firewall/firewall.ready`，该步骤无论业务开关是否开启都执行；
2. 若 `WORK_TRACKING_LINK_CHECK_ENABLED=false`，不读取 deadline key ring，返回
   成功；
3. 若开关开启，继续按现有严格规则校验 deadline key ring；
4. 任一步失败均返回退出码 2，保持现有无敏感信息错误输出。

主机重启时，旧就绪文件的 boot ID 与当前内核不符，Worker 会由 restart policy
反复拉起但始终在 Dramatiq 前失败。systemd 恢复并检查规则、刷新就绪文件后，
后续重启尝试才能成功。

## 7. Jenkins 两阶段发布

### 7.1 通用参数与门禁

`Jenkinsfile` 和 `Jenkinsfile.prod` 新增布尔参数：

```text
LINK_CHECK_BOOTSTRAP_ONLY=false
```

- `true`：仅完成代码/镜像/secret/Compose 校验并启动 Proxy；不启动专用 Worker，
  不停止或重启其他后台服务，不执行应用启用；
- `false`：正常部署；在停止任何后台服务之前执行防火墙只读门禁。

正常部署门禁依次检查：

1. `systemctl is-active --quiet link-check-egress.service`；
2. `.env` 中 backend 与就绪契约一致；
3. `/usr/local/sbin/iptables.sh check-ready` 返回 0；
4. Proxy 容器可启动并达到 healthy；
5. 以上任一失败时不得启动 `worker-work-link-check`。

Jenkins 只读取 systemd 状态和就绪文件，不执行 `install`、`reload`、`uninstall`
或任何 sudo 命令。

### 7.2 测试环境首次部署

1. 功能代码已合入 `origin/test`；部署目录中的未跟踪 acceptance 文件先备份到
   仓库外，禁止用 `git clean` 直接丢弃；
2. root 创建正式 deadline 密钥和 allowlist，`.env` 保持链接检查关闭；
3. 运行 test Jenkins，设置 `LINK_CHECK_BOOTSTRAP_ONLY=true`；流水线构建代理
   合规镜像与 digest，只启动 Proxy；
4. root 安装/启用 systemd 防火墙单元，确认就绪契约有效；
5. 重新运行 Jenkins，设置 `LINK_CHECK_BOOTSTRAP_ONLY=false`；门禁通过后完成
   常规部署并启动专用 Worker；
6. 执行依赖连通、固定路由和受控 smoke；
7. 最后启用链接检查并只重建专用 Worker。

### 7.3 生产环境首次部署

1. 测试流水线及 smoke 已通过，取得人工批准的代理不可变 digest；
2. 生产 root 预置正式密钥、allowlist、systemd 文件和 `.env`，业务开关保持
   关闭；
3. 运行生产 Jenkins，传入批准 digest 与
   `LINK_CHECK_BOOTSTRAP_ONLY=true`；流水线离线传输并加载镜像，只启动 Proxy；
4. 生产 root 启用防火墙单元并检查就绪契约；
5. 再次运行同一生产 Tag，设置 `LINK_CHECK_BOOTSTRAP_ONLY=false`；Jenkins
   只读门禁通过后才启动 Worker 和其余服务；
6. 完成生产受控验收与观察窗口后，再启用链接检查。

生产不得从 tag、临时 acceptance 镜像或部署机本地构建结果替代已批准 digest。

### 7.4 后续常规升级

只要 systemd active、当前 boot ID/contract version/backend/拓扑均匹配，测试和
生产均执行一次正常 Jenkins 部署。代理 digest 变化会按现有 Compose 语义重建
Proxy；固定 IP 和防火墙规则不变。契约版本变化则正常门禁失败，必须重新执行
bootstrap 与 root 防火墙更新。

## 8. 发布状态机

```text
S0 未准备
  └─准备代码、镜像、密钥、allowlist─> S1 主机材料就绪
S1
  └─Jenkins bootstrap-only─> S2 Proxy healthy / Worker 未运行
S2
  └─root install + check-and-mark-ready─> S3 防火墙就绪
S3
  └─Jenkins normal deploy + read-only gate─> S4 Worker 运行 / 业务开关关闭
S4
  └─smoke + 人工批准 + 重建 Worker─> S5 链接检查启用
```

任何状态都不允许跳过 S3 直接进入 S4。S3 门禁失败只影响链接检查发布，不应在
门禁检查前停止其他后台服务。

## 9. 旧 acceptance 环境迁移

识别条件包括：

- Proxy 镜像为 `geo-smokescreen:acceptance-*`；
- secret 来源为 `/root/link-check-acceptance/*`；
- Compose label 仍列出已删除的 `docker-compose.link-check-proxy.yml` 或
  `test-fix.yml`；
- 部署目录存在未跟踪的旧 `ops/` 或覆盖文件。

迁移原则：

1. 不先删除健康旧容器或三张网络；
2. 先备份未跟踪文件、同步已批准分支、准备正式密钥；
3. bootstrap-only 用当前 digest 重建 Proxy；
4. 验证 secret 来源、Compose config label、镜像 digest 和健康状态均已切换；
5. 防火墙与正常部署完成后，才允许清理仓库外 acceptance 备份；
6. 不复用 acceptance 密钥，不把其内容输出到日志或文档。

## 10. 失败与回滚

| 场景 | 行为 |
| --- | --- |
| 就绪文件缺失或过期 | Jenkins 在停服务前失败；Worker preflight 退出 2 |
| systemd inactive | Jenkins 正常部署拒绝继续 |
| Proxy 不健康 | bootstrap/正常部署失败，不启动 Worker |
| backend 或拓扑不匹配 | `check-ready` 失败，要求 root 重新安装规则 |
| allowlist 不完整 | Worker 依赖验收失败；root 修正后执行 `systemctl reload` |
| 请求卸载但 Worker 端点仍存在 | `uninstall` 非零退出，规则与就绪状态保持 |
| 主机重启 | boot ID 使旧契约失效；Worker fail-closed，systemd 重建后恢复 |
| 代理 digest 回滚 | 保持固定网络与规则，使用已批准旧 digest 重跑正常部署 |
| 应用回滚 | 先关闭链接检查、停 Worker，再按需显式卸载规则；不 downgrade 数据库 |

## 11. 测试与验收

### 11.1 自动化测试

- 防火墙 Bats/mock：
  - Worker IP 缺失但 Proxy IP/网络正确时允许 install；
  - Proxy IP、网络或子网不正确时拒绝 install；
  - `check-and-mark-ready` 仅在规则完整后写入；
  - `check-ready` 拒绝错误权限、旧 boot ID、错误 backend/version/拓扑；
  - Worker 端点存在时 uninstall 拒绝且规则不变；
  - reload 不先卸载规则。
- Worker pytest：
  - 无论业务开关是否关闭，非法就绪契约均 fail-closed；
  - 开关关闭且契约有效时不读取密钥；
  - 开关开启时同时要求契约与 key ring 有效；
  - 错误输出不含密钥或文件内容。
- 部署契约 pytest：
  - Compose 只向专用 Worker 挂载就绪文件；
  - bind source 缺失时禁止自动创建；
  - test/prod Jenkins 均包含 bootstrap-only 参数、停服务前只读门禁和
    Proxy-only 分支；
  - systemd 包含安全的 start/post/reload/stop 生命周期。

### 11.2 真实 Linux 主机验收

- 首次 bootstrap 时只有 Proxy 固定 IP，Worker 不运行；
- 防火墙安装成功后 marker 与当前 boot ID 一致；
- 正常 Jenkins 通过门禁并启动 Worker，固定 IP/默认路由正确；
- 停止防火墙单元不会删除仍保护运行 Worker 的规则；
- Worker 运行或仅停止但端点仍存在时，显式 uninstall 均被拒；
- 主机重启后先观察 Worker fail-closed，再观察 systemd 恢复规则与 Worker；
- iptables 后端完成全套；nftables 只有在对应真实主机验收通过后才能用于生产。

## 12. 文档与兼容影响

- 保留现有测试部署手册路径，改造成测试/生产统一手册，避免已有引用失效；
- README 与开发设计发布顺序改为两阶段门禁流程；
- 更新 `docs/change-notes/work-link-check-controlled-proxy.md`，记录行为、配置、
  流水线参数、回滚和验证变化；
- `.env.example` 增加必要的非敏感配置说明，但不写真实路径之外的凭证；
- 不涉及 API、数据库或 Alembic 迁移。

## 13. 完成标准

- 测试与生产首次部署步骤均可从无 Worker 状态闭环执行；
- Jenkins 不持有 firewall sudo 权限；
- 正常部署在停止其他服务前完成只读门禁；
- Worker 在首次部署、规则丢失、主机重启和契约漂移时均 fail-closed；
- 生产只能使用测试批准的不可变 digest；
- 自动化测试、Linux 真实主机验收、文档引用与 CodeGraph 同步均按仓库规范完成。
