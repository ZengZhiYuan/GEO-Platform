# 作品引用链接验活受控代理（配置、部署与受控 smoke）

**分支：** `dev-feat/zzy-optimize_work_citation_tracking_logic`

**设计文档：** `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`（本功能唯一规格入口，含验收矩阵 §15）

## 变更摘要

为作品引用链接检查引入逐跳 SSRF / DNS rebinding 防护与不可续期硬墙钟总时限的受控出网代理（Smokescreen fork + deadline 签名头），并配套宿主机 firewall（iptables / nftables 互斥后端）、Compose 覆盖文件、受控 smoke 脚本与部署/回滚文档。

## 新增配置

- **`WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`**（Settings 键，`backend/app/core/config.py`）：受控代理 deadline 签名密钥文件容器内路径。`APP_ENV=prod` 且 `WORK_TRACKING_LINK_CHECK_ENABLED=true` 时 fail-fast 必填（非 prod 或链接检查关闭不校验）。文件只被专用 Worker preflight 与代理启动时读取；API、scheduler 和其他 Worker 不挂载 secret 也不读文件（env_file 会将该键带入所有服务的 Settings，但消费方只有专用 Worker 与代理）。
- **部署专用键**（Compose 覆盖文件与宿主机 firewall 使用，不进入 Settings）：`LINK_CHECK_PROXY_IMAGE`（代理镜像不可变 digest，`${VAR:?...}` 强制提供）、`LINK_CHECK_DEADLINE_KEYS_FILE`（secret 宿主机文件路径）、`LINK_CHECK_FIREWALL_BACKEND`（`iptables|nftables`）、`LINK_CHECK_CONTROL_ALLOW_FILE`（control allow 文件路径，默认 `/etc/link-check-proxy/link-check-control.allow`）。
- **固定网络拓扑**（示例网段，部署前必须预检冲突）：control `172.30.249.0/29`（Worker `172.30.249.2`）、client `172.30.250.0/29`（internal；Worker `172.30.250.2`、代理 `172.30.250.3`）、egress `172.30.251.0/29`（代理 `172.30.251.3`）。变更必须同步 `docker-compose.yml` 与 `ops/link-check-proxy/firewall/` 规则。
- `.env.example` 全部使用安全空值/默认，不包含 key、signature、真实内网地址或 registry 凭据。

## 接口与数据库

无 API 契约变化、无数据库结构变化、无迁移。`request_failed` 语义保持：代理不可达、签名门禁失败、DNS 失败、硬超时、限流和防火墙拒绝均按请求失败处理，不直接证明作品 URL 无效；失败次数与 `unknown` 转换沿用现有业务规则；代理故障不写 redirect/canonical 别名，链接状态变化不修改历史引用事件和汇总事实。

## Compose / firewall 影响

- 新增 `docker-compose.link-check-proxy.yml` 覆盖文件：代理 + 三张 /29 网络 + secret + 健康检查 + 资源约束；`worker-work-link-check` 启动链改为 preflight → Dramatiq（失败退出码 2，由 restart policy 拉起）。必须与 `docker-compose.yml` 合并使用（`docker compose -f docker-compose.yml -f docker-compose.link-check-proxy.yml`）；基础编排保持直接 dramatiq 启动，不合并覆盖文件时行为不变。
- **2026-09-01 更新：** 覆盖文件已并入 `docker-compose.yml` 并删除（代理、三张 /29 网络、secret、专用 Worker 全部内置，`${LINK_CHECK_PROXY_IMAGE:?...}` / `${LINK_CHECK_DEADLINE_KEYS_FILE:?...}` 缺失即 compose 解析 fail-fast）。Jenkinsfile / Jenkinsfile.prod 部署时自动把本次构建的代理镜像 digest 写入部署目录 `.env` 的 `LINK_CHECK_PROXY_IMAGE`，先 `docker compose up -d --no-build link-check-proxy`（digest 未变化 no-op，不停止代理）再拉起后台服务列表，`worker-work-link-check` 的 `depends_on: link-check-proxy: condition: service_healthy` 保证代理健康后才启动专用 Worker。README、设计文档 §8.3/§20、smoke.sh（`SMOKE_COMPOSE_ARGS` 默认单文件）、iptables.sh 提示均已同步。
- Docker Compose 要求 ≥ 2.33.1（`gw_priority`）；宿主机 firewall 仅支持 Linux Docker Engine（Docker Desktop 不受支持）。
- 宿主机 firewall 规则只操作本功能专用对象（带 `geo-link-check` 注释的 `DOCKER-USER` 规则 / `inet geo_link_check` nftables 表），卸载只删专用规则；密钥轮换采用新旧并存窗口。

## smoke

- 新增 `ops/link-check-proxy/scripts/smoke.sh`（Linux shell，宿主机构成，不进入最终镜像）：默认不发起任何公网请求（未提供 URL 打印用法退出 0）；公网 HTTP/HTTPS/慢流/多跳/私网重定向/IPv6-only URL 必须由操作者显式提供；签名门禁（缺失/伪造/未知 key_id → 403、过期 → 504）、私网/元数据拒绝、22/5432/6379 拒绝（`--with-firewall` 附加 Worker 绕过与规则存在性）、代理停止与重启后 IP/路由/规则（`--restart-cycle`）只输出场景、状态码、耗时和低基数原因，不输出签名/secret/完整 URL query。

## 测试

- `backend/tests/test_config.py`：`.env.example` 白名单同步（`_SETTINGS_FIELDS_IN_ENV_EXAMPLE` 增加 `WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE`；`_DEPLOYMENT_ONLY_ENV_EXAMPLE_KEYS` 增加四个 `LINK_CHECK_*` 部署键），与 `.env.example` 原子更新。
- `backend/tests/test_deployment_contract.py`：既有 README / `.env.example` 契约断言保持通过（worker 默认值、链接检查 Worker 与连接预算、发布/回滚 runbook 等）。
- `backend/tests/test_link_check_proxy_deployment_contract.py`、`backend/tests/geo_monitoring/test_work_link_proxy_deadline.py`、`backend/tests/worker/preflight/test_work_link_check.py`：前序任务已落地，本任务未改动。
- smoke.sh 通过 `bash -n` 语法校验；firewall 脚本由 Task 11 的 bats / shellcheck 覆盖。

## 文档

- `README.md`：新增「链接验活受控代理部署」段（前置条件、密钥文件、合并 Compose、发布顺序、指标与日志、回滚）；修正「默认每 300 秒扫描首次检查（28,800 条/天）」的过时描述为当前事实——首次检查扫描由 `WORK_CITATION_PROJECTION_SCAN_SECONDS`（默认 60 秒）驱动，`WORK_TRACKING_LINK_CHECK_SCAN_SECONDS` 不是首次检查来源。
- `.env.example`：新增上述配置键与固定拓扑注释。
- 本功能不修改监测总 API 文档（`docs/API接口文档.md`）与原型映射（`docs/原型功能_API映射整合精简版.md`）。

## 回滚

1. `WORK_TRACKING_LINK_CHECK_ENABLED=false` 并重建或热更新链接检查 Worker；
2. 确认队列不再消费新验活任务、在飞任务在 10 秒上限内结束；
3. 停止代理；
4. 以本功能专用规则标识删除 firewall 规则（`ops/link-check-proxy/firewall/iptables.sh uninstall`）；
5. 删除专用网络前确认没有容器连接；
6. 保留已有作品、别名、链接状态和引用事实，不执行数据库 downgrade 或数据删除。

应用代码需要回退时，必须先关闭链接检查——旧 Worker 不会生成代理强制要求的签名头。

---

## 2026-09-01 追加：防火墙门禁两阶段发布（root 防火墙 / Jenkins 只读门禁 / Worker fail-closed）

**规格与计划：** `docs/superpowers/specs/2026-09-01-link-check-firewall-gated-deployment-design.md`、
`docs/superpowers/plans/2026-09-01-link-check-firewall-gated-deployment.md`。
**统一部署手册：** `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`
（改造为测试与生产统一手册，路径不变避免链接失效）。

## 变更摘要

解决首次部署循环依赖（防火墙 preflight 要求 Worker IP 已分配、而 README 要求
先装防火墙再启动 Worker）：拆分为 Proxy-only bootstrap → root 安装并确认防火墙
→ Jenkins 只读门禁 normal deploy 的两阶段流程；防火墙就绪以带 boot ID 的严格
契约文件表达，专用 Worker 在契约有效前不启动 Dramatiq（业务开关关闭也不得
绕过），主机重启后旧 boot ID 自动使契约失效。

## 新增配置

- **`WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE`**（Settings 键，`backend/app/core/config.py`，
  默认容器内固定路径 `/run/link-check-firewall/firewall.ready`）：宿主机防火墙
  就绪契约文件路径。Compose 为 `worker-work-link-check` 显式设置该键，并以
  长语法只读 bind 挂载宿主 `/etc/link-check-proxy/firewall.ready`
  （`read_only: true`、`bind.create_host_path: false`——源文件缺失时禁止 Compose
  自动建目录）。只挂载给专用 Worker，不挂载 Proxy、API、scheduler 或其他 Worker。
- **就绪契约文件** `/etc/link-check-proxy/firewall.ready`（root:root 0644，由
  systemd 在规则安装与 check 均成功后用临时文件+原子替换写入，**禁止手工伪造**）：
  逐行 `key=value` 严格包含 `contract_version=1`、`boot_id`（当前内核 boot ID）、
  `backend`、`control_subnet/control_worker_ip`、`client_subnet/client_worker_ip/
  client_proxy_ip`、`egress_subnet/egress_proxy_ip`、`proxy_port=4750`；拒绝未知/
  重复/缺失字段、非普通文件、非 root owner、组/其他可写、旧 boot ID、错误
  backend/版本/拓扑。内容不含密钥、URL、allowlist 或其他敏感值。
- **新 Jenkins 参数** `LINK_CHECK_BOOTSTRAP_ONLY`（`Jenkinsfile` 与
  `Jenkinsfile.prod`，默认 `false`）：`true` 仅完成代码/镜像/secret/Compose 校验
  并启动 `link-check-proxy`（不停止/重启其他后台服务、不启动专用 Worker、不执行
  防火墙门禁）；`false` 正常部署，在停止任何后台服务**之前**执行只读门禁：
  `systemctl is-active --quiet link-check-egress.service` + `.env` 的
  `LINK_CHECK_FIREWALL_BACKEND` 与契约一致 + `LINK_CHECK_FIREWALL_BACKEND=<值>
  /usr/local/sbin/iptables.sh check-ready`。生产流水线以 `env` 传递该参数并保留
  批准 digest、checksum、离线 load 与 Tag 对齐全部门禁。

## systemd / firewall 生命周期变化

`ops/link-check-proxy/firewall/iptables.sh` 新增子命令与行为：

- 安装拓扑拆分（设计 §5）：`install` 只要求 client/egress 网络存在、子网精确
  匹配且 Proxy 固定 IP（.250.3/.251.3）已分配；control 网络已存在时必须匹配、
  首次 bootstrap 允许尚未创建；Worker IP 允许尚未分配。发布后由
  `verify-endpoints` 校验三张网络子网与全部四个固定 IP。
- `check-and-mark-ready`（root-only）：再次检查实际规则，成功后原子写入就绪契约；
- `check-ready`（纯只读、无需 root）：校验文件权限、boot ID、backend、版本、
  拓扑，供 Jenkins 与 Worker 使用。`/usr/local/sbin/iptables.sh` 按 root:root 0755
  安装使 Jenkins 可执行 `check-ready`，但不授予 sudo、不能修改防火墙；
- `clear-ready`（root-only）：只删除就绪文件，不删除规则；
- `uninstall`（root-only）：先验证专用 Worker 固定 IP 端点（control/client 网络
  上的 .249.2/.250.2）已不存在（仅 stop 未 rm 的容器也命中），端点仍存在时非零
  退出且规则与就绪文件保持不变；端点消失后才删除规则与就绪文件。

`link-check-egress.service` 生命周期改为：`ExecStart=install`、
`ExecStartPost=check-and-mark-ready`、`ExecReload=install + check-and-mark-ready`
（allowlist 安全刷新）、`ExecStop=clear-ready`。**`systemctl stop/restart` 不再
隐式卸载内核规则**；完整回滚必须先移除专用 Worker 容器再显式
`iptables.sh uninstall`。

- **审核 P0 修复（iptables 链首有序块）：** `install` 把本项目 12 条规则作为
  有序块插入 `DOCKER-USER` 链首（逆序 `-I DOCKER-USER 1`，最终链首顺序与
  SPECS 一致）；链首完整有序时幂等 no-op，部分漂移或外来规则抢占链首时先
  删除本功能规则再整体重插恢复。`check` / `check-and-mark-ready` 额外校验链首
  12 行必须按 SPECS 顺序为本项目规则块——链内更靠前的既有/泛化 ACCEPT 会先
  放行受控 IP（「规则齐全但实际未隔离」），顺序不符时拒绝并提示重新 install，
  不写入就绪契约。
- **审核 P1 修复（control allow 集合全量收敛）：** `install` 对 iptables 后端的
  control allow 集合改为临时集（`geo-allow-tmp.$$` ≤31 字符）完整重建 +
  `ipset swap` 原子替换（与 `refresh-control-allow.sh` 发布语义一致；nftables
  后端本就每次重生成集合文件）。allow 文件删除条目后执行 `install`（systemd
  `ExecReload=install` 路径）会撤销旧放行，不再残留失效条目。任一 add 失败即
  中止并保留旧集合。
- **审核 P0 修复（第三轮，EXIT trap 作用域）：** `sync_control_allow_set` 的
  EXIT trap 改为注册时以双引号固化临时集名——原单引号延迟展开会在函数返回后
  因 `set -u` 触发 unbound variable，使 `install`（systemd ExecStart）失败且
  清理不执行。修复后成功路径立即 `swap` 收敛，失败与正常退出均由 trap 即时
  清理临时集，不再依赖下一轮自愈。
- **审核 P1 修复（测试流水线构建提交绑定）：** Checkout 阶段保存不可变
  `BUILD_COMMIT`（`git rev-parse HEAD`）；Deploy 显式
  `git fetch --no-tags origin refs/tags/${SELECTED_TAG}:...`（不依赖部署目录本地
  Tag），并校验「远端 Tag 提交 == origin/test == 构建提交」三者一致，任一不一致
  即失败，杜绝部署目录 Tag 缺失/陈旧/被移动造成的镜像与部署代码漂移。

## Worker fail-closed

`backend/app/worker/preflight/work_link_check.py` 的校验顺序改为：
（1）无论业务开关是否开启，先严格校验防火墙就绪契约（缺失/过期/格式错误/
backend/版本/拓扑不符均抛 `FirewallReadyError`，退出码 2，不启动 Dramatiq）；
（2）开关关闭时不读取密钥，直接成功；（3）开关开启时再按现有严格规则校验
deadline key ring。错误输出不含密钥与文件内容。主机重启后旧 boot ID 使契约
失效，Worker 由 restart policy 反复拉起但始终 fail-closed，直到 systemd 恢复
规则并刷新契约。

## 首次部署 / 升级 / 重启 / 回滚影响

- **首次部署（测试与生产相同）：** bootstrap-only → root 安装并确认防火墙 →
  normal deploy。生产只接受测试流水线批准的 sha256 不可变 digest；生产
  bootstrap 仍强制批准 digest、checksum、离线 load 与 Tag 对齐，但只启动 Proxy。
- **后续普通升级：** systemd active、boot ID、contract version、backend 与固定
  拓扑契约仍有效时直接 normal deploy；contract version 变化则门禁失败，必须
  重新 bootstrap 与 root 防火墙更新。
- **主机重启：** Docker `restart: unless-stopped` 可能先拉起 Worker，但旧 boot ID
  使 preflight fail-closed；systemd 恢复规则并刷新契约后自动恢复。
- **回滚：** 关闭业务开关 → 停 Worker → `rm -f worker-work-link-check`（端点消失）
  → root 显式 `uninstall`；禁止先卸载规则（端点仍存在时卸载被拒）。

## 测试与验证

- Python：`backend/tests/geo_monitoring/test_work_link_firewall_ready.py`（严格
  解析器 15 例）、`backend/tests/worker/preflight/test_work_link_check.py`
  （双重 fail-closed）、`backend/tests/test_link_check_proxy_deployment_contract.py`
  （bind 只属于专用 Worker）、`backend/tests/test_deployment_contract.py`
  （test/prod Jenkins bootstrap-only 与停服务前门禁、无 sudo）。
- 防火墙 mock：`ops/link-check-proxy/firewall/tests/firewall.bats`（安装拓扑拆分、
  就绪契约生命周期、check-ready 严格拒绝、uninstall 卸载保护、systemd 单元契约）。
- 真实 Linux 主机验收与补跑命令：`ops/link-check-proxy/firewall/HOST_ACCEPTANCE.md`
  （首次 bootstrap、marker 与 boot ID、normal 门禁、stop 保留规则、uninstall 拒绝/
  成功、主机重启 fail-closed 与恢复，含审核 P0 的链首有序块验收 12.9）。
- 审核修复（第五轮，2026-09-02）：P0「marker 在规则漂移后失真」——
  `check-and-mark-ready` 改为先撤销旧 marker 再执行实时规则校验、通过后原子
  重签（新 helper `clear_ready_file` 与 `clear-ready` 共用）。marker 存在即
  ==「最近一次 root 实时规则校验通过」：已 ready 后链首再被外来规则抢占时，
  校验失败会使 marker 消失，Jenkins `check-ready` 与 Worker preflight 只读
  门禁自动拒绝，不再放行专用 Worker。新增 Bats 49（已 ready 后漂移 → marker
  撤销 → check-ready 拒绝 → 重装恢复），全套 49/49 通过。
- **审核 P0（第六轮，2026-09-02）：部署前 root 实时复核门禁闭环**——第五轮
  只保证「root 主动复核会撤销漂移后的旧 marker」，但 Jenkins normal 门禁只
  解析 marker，没有任何动作在每次启动/重建专用 Worker 前触发 root 复核；
  marker 签发后规则再次漂移时部署仍会放行「实际未隔离」的 Worker。本轮把
  门禁闭环为（测试与生产相同，仍无 sudo）：
  1. 新增 root-only 单发单元 `link-check-firewall-reverify.service`
     （`Type=oneshot`、`ExecStart=/usr/local/sbin/iptables.sh check-and-mark-ready`、
     无 `RemainAfterExit`——每次 `systemctl start` 都重新执行；无 `WantedBy`，
     不随开机自启，开机安装与首次标记仍由 egress 单元完成）。规则漂移/缺失时
     ExecStart 非零退出且 marker 已被撤销；
  2. 新增 polkit 白名单 `50-link-check-firewall-gate.rules`：仅允许组
     `link-check-firewall-gate` 成员对**该单元**执行 `verb=start`（root 执行，
     动作固定为只读复核+重签），不授予规则修改能力或其他单元控制；测试
     （jenkins）与生产远端部署账号加入该组（部署手册步骤 5.2）；
  3. Jenkinsfile / Jenkinsfile.prod normal 门禁在停服务前插入
     `systemctl start link-check-firewall-reverify.service`（egress active →
     start 复核单元 → `.env` backend 一致 → `check-ready`），任一失败即拒绝
     启动专用 Worker；host 就绪契约字段与 Worker preflight 不变。
  **测试：** Bats 50 以 mock systemctl（按真实单发单元语义执行单元文件
  ExecStart，tests/mocks/systemctl）证明——ready 后链首被抢占、不执行任何手动
  命令，按真实 Jenkins 门禁序列启动必须拒绝且 marker 被撤销，root 重装后恢复；
  Bats 51 断言复核单元与 polkit 文件契约（只复核重签、不装规则、每次 start 重
  跑）。部署契约 pytest 新增 test/prod 门禁顺序断言（is-active → start 复核单元
  → check-ready < 运行任务保护 < stop、无 sudo）。全套 bats 51/51、部署契约
  57 passed。
- **审核回应（第七轮，2026-09-02）：** 审核主张「polkit 不授权 systemd PID 1
  的 StartUnit、由低层 D-Bus policy 控制」——经三重证据核实该主张在目标平台
  （Ubuntu 24.04 / systemd 255.4）不成立，机制**未改动**：① 发行版 systemd 包
  自带 `/usr/share/dbus-1/system.d/org.freedesktop.systemd1.conf` 在 default
  上下文显式允许 `Manager.StartUnit`（注释 "Managed via polkit or other
  criteria"），非 root 调用可到达 PID 1；② systemd v255 源码
  `src/core/dbus-util.c` 的 `bus_verify_manage_units_async_full` 以 polkit
  action `org.freedesktop.systemd1.manage-units` + details
  （unit=单元名、verb="start"）裁决——与本白名单规则精确匹配；③ 容器实证
  （privileged Ubuntu 24.04 内真实 systemd/dbus/polkit）：无 sudo 组内用户
  `start` 复核单元成功（ExecStart 以 root 执行）；同一用户 `start` 其他单元与
  `restart` 本单元均被拒（Interactive authentication required），证明授权存在
  且为最小粒度。本轮产出：`50-link-check-firewall-gate.rules` 头部补充授权机制
  证据与排障；HOST_ACCEPTANCE 12.12 精确化为正/负向断言矩阵（含容器实证登记）；
  部署手册 5.2 增加 Interactive authentication required 排障；Jenkinsfile 门禁
  错误文案补充 polkit 授权失败提示。真机验收仍按 HOST_ACCEPTANCE 12.12/12.13
  执行。
- 审核修复（第四轮，2026-09-02 本机 Docker Linux 容器补跑验证）：发现并修复
  `geo_rule_positions` 行号过滤错误（`NR > 2` 会丢弃链头后的第一条规则，导致
  链首有序块判定恒失败并级联重排——真实主机同样受影响，改为 `NR > 1`）；
  EXIT trap 清理改为引用全局 `SYNC_TMP_NAME`（单引号延迟展开，作用域安全且
  ShellCheck SC2064 干净）；`wait_allocated_ips` 多 IP 展开标注
  `shellcheck disable=SC2086`（有意设计）。bats 全套 48/48 通过、ShellCheck
  零告警（koalaman/shellcheck:stable）。
- 审核修复（2026-09-01 Codex review 两轮后）：P0 链首有序块与顺序校验（见上）；
  P1 control allow 集合 install 全量收敛 + 测试流水线「远端 Tag == origin/test
  == BUILD_COMMIT」三路同源门禁（见上）；P1 ruff 清理（未使用导入、歧义变量名）；
  P2 就绪契约 `stat()`/`lstat()` 的 OSError（含 EACCES）包装为
  `FirewallReadyError`，preflight 统一退出码 2。对应新增用例：firewall.bats
  44–46（泛化 ACCEPT/漂移重装/抢占链首拒 ready）、47–48（iptables/nftables
  删除 allow 条目后 install 撤销旧放行）、部署契约 Tag 三路同源、解析器 stat
  OSError 受控失败。

## 接口与数据库

无 API 契约变化、无数据库结构变化、无 Alembic 迁移。

---

## 2026-09-03 追加：代理镜像 Bash 构建入口版本号门禁修复（rev 长度对齐）

**背景：** 代理镜像构建已切换为 Ubuntu Jenkins Agent 的 Bash 入口
（`ops/link-check-proxy/scripts/build.sh`，门禁顺序见 `Jenkinsfile`
「Link Check Proxy Image」阶段）。

## 问题与根因

`build.sh` 运行时验证门禁在部分机器上必然失败（实测 Jenkins 构建 #146）：

```text
ERROR: version string 'smokescreen version rev-ded469d' does not match rev-ded469d5
```

- `SHORT_REV=$(git rev-parse --short HEAD)` 的最小唯一前缀长度随仓库对象数
  变化（大仓库可为 8+ 位，本例 8 位 `ded469d5`），并被注入二进制；
- 二进制 `--version` 经 `versioninfo.Short()` 固定截断为 7 位
  （`fork/vendor/github.com/carlmjohnson/versioninfo/short.go`），输出
  `rev-ded469d`；
- 验证按 `rev-$SHORT_REV`（8 位）比较 → 必然不匹配。与宿主代理 / 网络配置
  无关：govulncheck / Trivy 联网门禁在该机器上均已正常通过。

## 变更

`ops/link-check-proxy/scripts/build.sh`：`SHORT_REV` 改为取完整哈希前 7 位
（`git rev-parse HEAD` + `${SHORT_REV:0:7}`，校验正则收紧为 `^[0-9a-f]{7}$`），
与 `versioninfo.Short()` 的 7 位显示契约对齐；镜像本地 tag、`GIT_REV` 构建
参数、运行时验证与 build-summary 统一使用 7 位。镜像不可变 sha256 digest
与 Jenkins `BUILD_COMMIT`（完整哈希）不变。

## 测试与验收

- `ops/link-check-proxy/scripts/tests/build.bats` 新增用例：注入 8 位
  `MOCK_GIT_REV=ded469d5` 走完整构建（不跳过运行时验证），断言版本输出
  `rev-ded469d` 通过；docker/git mock 扩展 `--version` / `healthcheck` 分支，
  新增 alpine busybox `date` 缺 `%3N` 的兼容 shim。
- 验收命令：`bash ops/link-check-proxy/scripts/tests/run-bats.sh`。

## 部署影响

- 无 API / 数据库 / Compose / `.env` / 部署手册变化；测试与生产流水线
  的 digest 产物与部署逻辑不变。
- 修复合并入构建 Tag 后重跑 Jenkins 即可通过；无需调整 WSL mirrored
  网络或 Clash 代理配置。

### 同日追加：Jenkins Deploy sh 块 dash 执行导致门禁失效（构建 #148）

- **现象：** Deploy 报 `[[: not found` / `-f: not found`，随后误报
  `deadline 密钥文件不存在或不可读` 并退出（实测构建 #148）。
- **根因：** Deploy 的 `sh '''...'''` 块使用 bash-only 语法（`[[ ... ]]`，
  覆盖三路同源门禁、digest 校验、密钥文件校验与 bootstrap 分支），而
  Jenkins `sh` 默认以 `/bin/sh -xe` 执行、Ubuntu 的 `/bin/sh` 是 dash：
  `[[` 被当作外部命令；`set -e` 不作用于 if 条件，三路同源门禁与 digest
  校验被**静默跳过**；含 `!` 的 `[[ -z ... || ! -f ... ]]` 恒为真，密钥
  校验**无条件失败**（与文件是否真实存在无关）。生产流水线不受影响
  （远端部署块经 `ssh ... bash -s` 显式 bash 执行）。
- **修复：** `Jenkinsfile` Deploy sh 块首行加 `#!/bin/bash`（Jenkins `sh`
  尊重块首 shebang）并加注释说明；`Jenkinsfile.prod` 无需改动。
- **测试：** `backend/tests/test_deployment_contract.py` 新增
  `test_jenkins_deploy_sh_block_runs_under_bash`（锁死 Deploy 块首
  shebang，防回归）；两份部署契约测试 61 passed。

### 次日追加（2026-09-04）：deadline 密钥文件权限契约修正（640 root:65532）

- **现象：** 代理容器 `restarting`，日志 `fatal ... deadline key file is
  not readable`（实测 bootstrap-only 后代理从未 healthy）。
- **根因：** Compose 的 file 型 secret 是宿主文件的 bind 挂载，**保留宿主
  文件权限**（compose 规格的 `mode`/`uid`/`gid` 对 file secret 无效、会被
  忽略）；手册原要求密钥文件 `600 root:root`，而代理容器以非 root
  `65532:65532` 运行（镜像契约固定 USER 65532），容器内读不了 0600 文件。
  Worker 容器以 root 运行故不受影响。
- **修复：** 部署手册步骤 2（生成脚本、2.2 预期、已有文件安全处理、校验点）、
  密钥轮换段统一改为 `640 root:65532`——组可读仅限代理专用 gid 65532
  （compose 中 `user: "65532:65532"` 的固定 gid），普通本机账号仍不可读，
  「避免普通账号读取后伪造」的安全边界不放宽，且不依赖无效的 compose 权限
  覆盖。排障表新增对应行（含 `chmod 644` 绕过禁令）。`geo_deadline.go`
  权限检查注释与 `docker-compose.yml` secrets 块注释同步实际方案。
- **影响：** 无代码行为变化、无 Compose 结构变化、无镜像变化——已构建的
  代理镜像与 digest **无需重建**；仅宿主侧权限/属组修正后
  `docker compose restart link-check-proxy` 即恢复 healthy。
- **部署手册同步（同批）：** 排障表新增旧代码版本类失败模式（`[[: not found`
  dash 执行、`version string ... does not match` rev 长度、三路同源不一致）；
  5.1.1 补远程公网 IP 依赖（如云上 ECS nacos）的 allow 写法；1.3 补「构建期间
  代理必须可达、运行期不依赖」说明；步骤 6.1 与「后续普通升级」补「每次新 Tag
  代理镜像 digest 必然变化、代理重建一次（十几秒），同 Tag 重复构建 no-op」
  的预期说明；动态 DNS 刷新段补云 RDS 公网端点典型场景；5.2/5.5 修正部署账号
  正向验证时机（规则安装后才有意义，规则未装时复核单元失败是预期 fail-closed）；
  5.6 修正测试目标为「应用实际访问地址」（host.docker.internal 发布端口），
  并说明 Docker 跨 bridge 直连隔离会静默 DROP 导致超时、发布端口路径不受影响；
  6.3.2 修正为 /proc/net/route 验证（后端镜像不含 iproute2，无 ip 命令）；
  步骤 7 示例补必填的 `LINK_CHECK_FIREWALL_BACKEND`（`--with-firewall` 强制要求）。

### 同日再追加：smoke.sh 网段冲突预检误判本项目网络（实测 --with-firewall 拦停）

- **现象：** `--with-firewall` 报「网段冲突：现有网络 geo-platform-backend_link-check-* 占用 …/29」并退出 2——实际被标记的是本项目自己的三张专用网络。
- **根因：** 预检排除名单只匹配裸名 `link-check-control|client|egress`，而 Compose 创建的网络带项目前缀（`geo-platform-backend_link-check-*`），排除永不命中。
- **修复：** `ops/link-check-proxy/scripts/smoke.sh` 排除模式增加 `*_link-check-*` 前缀形态（裸名保留）；其余 Docker 网络占用三个 /29 仍判冲突。`bash -n` 与模式微复现验证通过（本项目网络全部排除、陌生网络仍判冲突）。
- **同脚本第二个 bug（实测 S01–S14 全部 exit 127）：** `compose_cmd` 是 shell
  函数，却被 4 处 `timeout N compose_cmd ...` 包装调用——`timeout` 是外部命令、
  无法执行 shell 函数，报 `failed to run command 'compose_cmd'`。修复：新增
  `compose_cmd_timed <secs>` 包装（展开为可执行的 `docker compose ...`），
  4 处计时调用点全部切换；`bash -n` 通过、旧写法无残留。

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
  `run-bats.sh` 13/13 通过）；部署契约 pytest 回归。
- **部署影响：** fork 未变时业务发布代理 no-op 不重建；fork 或锁文件变更时
  按 Compose 语义重建一次。手册 6.1 与「后续普通升级」预期说明已同步。

---

## 2026-09-05 追加：digest 稳定性改为「同 fork_rev 镜像复用」（docker build 输出不可复现的实证修正）

**规格：** `docs/superpowers/specs/2026-09-05-link-check-proxy-digest-reuse-design.md`

- **背景：** 09-04 条目与其 spec §3.3 假设 docker build 对相同输入逐字节可复现。
  实证证伪：Jenkins 构建 153/154（同 node、`fork_rev` 均 1765777、154 构建日志
  全部层 CACHED）产物 digest 仍由 13b58db 变为 61f47ef；本机 Docker 29.5.3
  复现同一 Dockerfile 冷构建 ×2 与全缓存重建均得不同 image ID（config
  created / 层时间戳 / 构建身份每次注入；`SOURCE_DATE_EPOCH=0` 只归一 config
  不归一 RUN 层）。→ digest 不是 fork 内容的函数，compose 按 digest no-op 的
  目标无法靠「相同输入产出相同 digest」达成。
- **变更：** 改为「同 fork_rev 镜像复用」：`build.sh` 指纹块拆出 64 位全量
  `FORK_DIGEST`（`FORK_REV` 仍为前 7 位，注入版本串）；docker build 前探测
  `geo-smokescreen:local-$FORK_REV` 的 `geo.link-check.builder/runtime/
  fork-digest` 三个 label（Dockerfile 最终阶段重声明 ARG + LABEL），与当前
  images.lock.json 锁引用及本次 64 位指纹全等时跳过 docker build、复用既有
  镜像（`build_mode=reused`，digest 稳定）；否则回退 cold（`build_mode=cold` +
  `reuse_miss_reason=image_missing|label_mismatch|forced`），绝不失败。新增
  `--no-reuse` 逃生旗标（强制冷构建）。供应链门禁顺序不变：复用运行对既有
  镜像全量重跑契约/SBOM/trivy/运行时验证；pull 复核锁引用的顺序与语义不变。
- **测试：** build.bats 新增三用例——复用跳过 docker build（docker build 计数
  == 1 且两次 digest 产物一致、summary `build_mode=reused`）/ label 不匹配回退
  cold / `--no-reuse` 强制重建（全套 `run-bats.sh` 16/16 通过）；部署契约
  pytest 61 passed；本机真机 docker build 验证 label 写入与探测读取一致（bats
  mock 覆盖不到 Dockerfile 阶段内 ARG 作用域这一盲区）。
- **部署影响：** 本机制上线后**首次发布为一次性冷构建**（Dockerfile 属指纹
  材料，增 label 使 fork_rev 变化）；此后同 fork_rev 业务发布 digest 稳定、
  代理 no-op；**换构建节点或镜像被清理后首跑必然 cold**（预期，非故障）。
  build-summary 新增 `build_mode` 与 `reuse_miss_reason` 行供判读。取代 09-04
  条目中「docker build 可复现」的假设与手册 6.1 /「后续普通升级」的无条件
  稳定表述（手册已同步改写为条件式）。

---

## 2026-09-07 追加：专用 Worker 应用进程 gid 契约（user: "appuser:65532"）

- **现象：** 生产首次部署（Tag `v1.1.7-prod.2026090701`）normal deploy 后
  Worker 正常（业务开关关闭，preflight 跳过密钥读取）；按手册启用链接检查并
  `--force-recreate` 后专用 Worker 循环重启，日志
  `work link check worker preflight failed: deadline key file is not readable`。
- **根因：** `backend/docker/entrypoint.sh` 把应用命令降权到镜像 `appuser`
  （非 root）；而 `docker-compose.yml` 未给 `worker-work-link-check` 声明
  `user:`，appuser 无 gid 65532，读不了 `640 root:65532` 的 deadline 密钥。
  2026-09-04 条目「Worker 容器以 root 运行故不受影响」的假设与入口脚本实际
  行为不符；`docker compose exec` 以容器配置用户（root）执行，即使开关开启
  也会误报通过，掩盖了该缺口（preflight 源码：开关开启才读取密钥，关闭时
  只校验防火墙契约）。
- **修复：** `docker-compose.yml` 的 `worker-work-link-check` 增加
  `user: "appuser:65532"`（与代理 `user: "65532:65532"` 同一 gid 契约）。入口
  脚本检测到非 root 启动会跳过卷属主修复直接运行——该 Worker 不写
  report/trace 卷，无影响。
- **测试：** `backend/tests/test_link_check_proxy_deployment_contract.py` 新增
  契约断言（Red-Green：修复前失败、修复后通过）；部署契约、worker preflight、
  deadline 与 firewall-ready 回归 120 passed。
- **影响：** 无 API / 数据库变化；Compose 运行身份契约变化——发布新 Tag 后
  normal deploy 会按新 user 重建专用 Worker。存量旧 Tag 环境若需立即启用链接
  检查，可临时用 `docker-compose.override.yml` 注入同一 `user:` 契约，正式
  发布后删除该文件。
- **手册：** 两份部署手册（测试/生产）的密钥权限说明与排障表已同步。
