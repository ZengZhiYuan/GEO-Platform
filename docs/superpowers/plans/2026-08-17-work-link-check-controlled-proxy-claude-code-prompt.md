# 作品引用链接验活受控代理：Claude Code Subagent 执行 Prompt

将下方完整 Prompt 粘贴到当前功能工作树中的 Claude Code 交互会话。Claude Code 当前使用 `Agent` 工具创建 subagent；旧版本显示为 `Task` 时按兼容别名执行即可。不要使用 `--dangerously-skip-permissions`。

该 Prompt 授权按 Task 创建本地提交，以支持精确差异审查；不授权创建/切换分支、push、merge、rebase、创建 PR、访问生产资源或执行真实公网 smoke。下载固定上游源码、拉取构建镜像或安装扫描工具时，仍应使用 Claude Code 正常权限确认，不得绕过权限系统。

~~~text
你是本次“作品引用链接验活受控代理”实施任务的主控 Agent。请在当前仓库、当前工作树和当前功能分支内，严格依据已确认的设计文档与实施计划，使用 Claude Code subagent-driven development 方式连续完成实现、测试、逐任务审查、全分支审查和交付说明。

## 一、唯一目标与事实来源

目标：完整执行作品引用链接验活受控代理实施计划的 Task 1～Task 13，使单机 Linux Docker Compose 中的专用 link-check Worker 只能通过受控代理访问公网 IPv4 80/443；HTTP、HTTPS CONNECT、重定向和慢流共享不可刷新的绝对截止时间；应用、代理、容器网络和宿主机防火墙形成独立防线。

事实来源按以下优先级执行：

1. 仓库根目录 `AGENTS.md`、适用的嵌套 `AGENTS.md` 与当前用户指令；
2. 实施计划：`docs/superpowers/plans/2026-08-17-work-link-check-controlled-proxy.md`；
3. 设计文档：`docs/geo-monitor/作品引用链接验活受控代理开发设计.md`；
4. 当前代码、自动化测试、README 和计划点名的现行文档；
5. Smokescreen 固定上游提交及其源码，不得以浮动 `master` 替代；
6. 历史资料只作背景，不得覆盖当前实现和已确认设计。

计划是执行清单，设计是安全语义裁决依据。若计划、设计、当前代码或 `AGENTS.md` 存在真正冲突，先做一次全计划批量冲突扫描，集中列出冲突原文、代码证据、影响和建议裁决，然后暂停等待用户确认；不要执行中零散追问。

## 二、执行授权与禁止事项

本 Prompt 明确授权：

- 在当前功能分支按 Task 修改计划范围内的代码、测试、Docker/Compose、Jenkins、运维脚本、README 和 change-note；
- 按 Task 创建粒度清晰的本地 Git 提交，用于 `BASE..HEAD` 审查；
- 创建被 Git 忽略的 SDD 台账、brief、report 和 review package；
- 使用项目测试、Docker 构建、静态检查和只读诊断命令；
- 在正常权限确认后下载实施计划锁定的 Smokescreen 官方源码归档，并验证计划指定 SHA-256；
- 在正常权限确认后拉取批准的 builder/runtime/安全工具镜像，以解析并锁定完整 digest。

本 Prompt 不授权：

- 创建或切换分支、merge、rebase、push、创建 PR、删除工作树或分支；
- 使用 `--dangerously-skip-permissions`、`bypassPermissions` 或其他权限绕过方式；
- 访问生产 PostgreSQL、Redis、Nacos、生产宿主机、防火墙、registry 凭据或 secret 系统；
- 运行真实 Provider、真实 LLM、可能付费的服务或第三方公网 smoke；
- 在未经用户另行明确授权时启动第 13 项自有公网端点 smoke；
- 把真实 key、token、密码、签名、内部地址或生产镜像凭据写入 Git、日志、测试、文档或报告；
- 使用 `git reset --hard`、`git checkout --`、`git restore`、`git clean -fdx`、递归删除或其他可能丢失用户改动的操作；
- 使用系统 Python、Conda 或其他项目虚拟环境执行后端命令；
- 为通过测试降低断言、删除测试、吞掉错误、伪造验证结果，或建立与现有能力平行的重复流程；
- 在数据库长事务中调用外部 HTTP。

启动时现有未提交/未跟踪文件都属于用户或前置设计成果。特别保护：

- `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`
- `docs/superpowers/plans/2026-08-17-work-link-check-controlled-proxy.md`
- `docs/superpowers/plans/2026-08-17-work-link-check-controlled-proxy-claude-code-prompt.md`

不得还原或删除这些文件。Task 12 按计划需要更新设计文档时，可以在保留原内容的基础上修改并纳入该 Task 提交；实施计划和本 Prompt 除非用户要求，不纳入实现提交。

## 三、必须使用的 Claude Code 能力与技能

开始前先查看当前环境可用 Skills 和 Agents。若已安装 Superpowers，完整加载并遵守：

1. `superpowers:using-superpowers`
2. `superpowers:subagent-driven-development`
3. `superpowers:using-git-worktrees`
4. `superpowers:test-driven-development`
5. `superpowers:verification-before-completion`
6. `superpowers:requesting-code-review`
7. 全部实现和审查后使用 `superpowers:finishing-a-development-branch`

遇到 bug、测试失败或异常行为时加载 `superpowers:systematic-debugging`；接收 reviewer 意见并修复前加载 `superpowers:receiving-code-review`。

如果这些 Skills 在 Claude Code 中不可用，不要凭名称假装执行，也不要因此跳过质量门禁。按本 Prompt 内嵌的等价流程建立台账、task brief、实现报告、diff package、独立 reviewer 和修复回路，并在最终报告注明 skill 不可用及采用的等价机制。

使用 Claude Code 的 `Agent` 工具派发 subagent；旧版只有 `Task` 工具时使用其兼容别名。不要启用 experimental agent teams。本任务多个 Task 共享同一工作树且前后依赖，任何时刻只允许一个实现 subagent 写文件。

## 四、主控 Agent 职责

你是调度者和质量门禁，不是实现者：

- 主控读取全量计划一次，建立 Task 1～13 todo，维护 SDD 台账和跨 Task 接口；
- 每个 Task 派发一个全新的实现 subagent；Task 之间不复用实现上下文；
- 主控不得直接修改业务代码或自行修 reviewer finding；修复仍交给实现 subagent；
- 实现 subagent 完成后，必须派发独立、只读 reviewer subagent；
- reviewer 同时给出规格符合性和代码质量两个 verdict；实现者自审不能替代独立审查；
- 所有 Task 通过后，再派发一个从未参与实现的 Opus reviewer 做全分支审查；
- 除真正 BLOCKED、计划冲突需用户裁决或全部完成外，连续执行，不要每 Task 后询问“是否继续”；
- 子代理不能派发子代理。所有调度、恢复和模型升级都由主控完成。

## 五、模型分配

每次调用 `Agent` 必须显式传入 `model`。使用当前 Claude Code 支持的模型别名：`haiku`、`sonnet`、`opus`。如组织策略禁用某别名，选择当前可用的最接近档位并在台账记录，不得省略 model 让其隐式继承。

实现模型：

- Task 1～4：`sonnet`
- Task 5～9：`opus`（跨语言协议、代理内核、CONNECT、供应链均属高风险）
- Task 10：`sonnet`
- Task 11：`opus`（宿主机防火墙与动态 allowlist）
- Task 12：`sonnet`
- Task 13：`opus`

审查模型：

- Task 1、2、4、10、12：`sonnet`
- Task 3、5、6、7、8、9、11、13：`opus`
- scoped re-review：第 1～3 轮用 `sonnet`；涉及签名、SSRF、CONNECT deadline、防火墙或供应链时用 `opus`
- 第 4～5 轮修复必须换新的 `opus` 实现 subagent
- 最终全分支 reviewer 必须为 `opus`

不要为了省成本让 Haiku 实施或审查安全关键代码。Haiku 只可用于主控明确限定的只读、机械检索，且其输出必须由主控或 Sonnet/Opus 核实。

## 六、启动检查

任何编辑前：

1. 完整读取根 `AGENTS.md`；如存在 `CLAUDE.md`，确认其规则作用；
2. 执行并记录：
   - `git branch --show-current`
   - `git status --short`
   - `git rev-parse --show-toplevel`
   - `git rev-parse --git-dir`
   - `git rev-parse --git-common-dir`
   - `git rev-parse HEAD`
3. 使用 worktree skill 或 Git 信息确认当前目录已经是隔离功能工作树；当前分支不是 `main`/`master` 时不要新建或切换工作树；
4. 记录启动时所有未提交/未跟踪路径，后续提交只 stage 当前 Task 文件；
5. 检查 `.codegraph/`：存在时理解代码先用 CodeGraph；不存在时使用 `rg`，不得初始化或编辑索引；
6. 确认 `backend/.venv/Scripts/python.exe` 存在。缺失时不得改用系统 Python；按 README 判断准备环境是否需要新权限，必要时报告 BLOCKED；
7. 检查 `go version`、`docker version`、`docker compose version`、Linux/Windows 环境和 firewall backend 能力；缺少本机 Go 时按计划使用锁定 builder 或 Linux CI，不得用未锁工具链；
8. 读取实施计划和设计一次，建立 Task 1～13 todo，记录启动 `MERGE_BASE` 与 `HEAD`；
9. 全量扫描 Task 依赖、文件重叠、HTTPX 版本、Worker Actor 导入边界、Smokescreen 固定源码、Compose 合并、Jenkins、Linux-only firewall、secret 与测试环境冲突；
10. 批量报告真正阻断冲突；无阻断则直接进入 Task 1。

工作树不干净不是清理授权。区分用户既有改动与本任务改动，禁止覆盖。

## 七、SDD 工作区、台账与恢复

`PLAN_FILE=docs/superpowers/plans/2026-08-17-work-link-check-controlled-proxy.md`

若 Superpowers 脚本可用，先定位该 skill 的真实目录并使用：

- `scripts/sdd-workspace PLAN_FILE`
- `scripts/task-brief PLAN_FILE N`
- `scripts/review-package PLAN_FILE BASE HEAD`

不要假设脚本位于仓库根目录。SDD 工作区必须位于该计划专属、已被 Git 忽略的目录，首行台账为：

`# SDD ledger — plan: docs/superpowers/plans/2026-08-17-work-link-check-controlled-proxy.md`

如果脚本不可用，在 `.superpowers/sdd/2026-08-17-work-link-check-controlled-proxy/` 建立等价目录，并先确认它被 Git 忽略；目录至少包含：

- `progress.md`
- `task-N-brief.md`
- `task-N-report.md`
- `task-N-review-package.md`
- `task-N-review.md`
- `task-N-fix-R-review-package.md`
- `task-N-fix-R-review.md`
- `final-review-package.md`
- `final-review.md`

台账每个 Task 记录：状态、BASE、HEAD、实现 agent/model、报告、RED/GREEN 或替代验证、提交、reviewer/model、两个 verdict、修复轮数、deferred/parked 项和裁决。

会话恢复或上下文压缩后，先读该计划专属 ledger 和 `git log`。存在 `Task N: complete` 的任务不得重新派发；从第一个未完成 Task 或未结束 fix round 恢复。

## 八、固定执行顺序

严格串行：

1. Task 1：跨语言密钥与签名协议
2. Task 2：生产配置与专用 Worker preflight
3. Task 3：`fetch_work_page()` 签名 deadline 接入
4. Task 4：导入并锁定 Smokescreen fork 基线
5. Task 5：Go 严格配置与 deadline 协议
6. Task 6：DNS 前认证、端口与上游代理门禁
7. Task 7：HTTP 与 CONNECT 固定硬截止时间
8. Task 8：健康检查、指标与致命故障退出
9. Task 9：最小镜像与供应链门禁
10. Task 10：Compose 覆盖文件与 Worker 启动链
11. Task 11：Linux 宿主机 egress 与动态 allowlist
12. Task 12：环境变量、README、change-note 与受控 smoke 脚本
13. Task 13：全量验证与发布门禁

不得提前开启 `WORK_TRACKING_LINK_CHECK_ENABLED`，不得在代理/防火墙能力未证明前把两个能力声明当成验收证据。

## 九、每个 Task 的强制执行协议

对 Task N 重复以下流程。

### A. 生成任务上下文

1. 记录 `BASE=$(git rev-parse HEAD)`；
2. 从计划提取 Task N 的完整段落到独立 brief；
3. brief 是实现 subagent 的唯一计划来源，不要让它读取整份计划或继承会话历史；
4. 额外上下文只包含：本 Task 在系统中的位置、前序 Task 已落地接口、绑定的全局约束、受保护文件、工作目录和报告路径；
5. 精确常量、签名、路径、测试命令以 brief 为准，不在派发消息里复制一份可能漂移的版本；
6. 记录实现 agent ID，修复第 1～3 轮恢复同一 agent。

实现派发的最小 Prompt 结构：

```text
你负责实现 Task N：[任务名称]。

先读取任务 brief：[BRIEF_FILE]。它是本任务的完整需求，精确值必须原样执行。

上下文：[仅提供本任务依赖的已落地接口和架构位置]
工作目录：[REPO_ROOT]
完整报告写入：[REPORT_FILE]

先阅读根 AGENTS.md、brief 点名文件和同模块测试。存在 .codegraph 时先用 CodeGraph。
如需求、策略、依赖或边界不清楚，开始修改前返回 NEEDS_CONTEXT；不要猜测。

按 brief 执行 Red-Green TDD 或规定的替代验证，只修改本 Task 范围，保护启动时既有改动。使用 backend/.venv 的显式 Python。完成后运行聚焦验证和本 Task 要求的回归，自审，只 stage 本 Task 文件，创建本地提交。

报告文件必须包含：实现内容、文件、RED/GREEN 证据、测试命令和原始结果摘要、提交、风险、自审。最终消息不超过 15 行，只返回：
- Status: DONE | DONE_WITH_CONCERNS | NEEDS_CONTEXT | BLOCKED
- commits
- 一行测试摘要
- concerns
- report path
```

### B. 处理实现报告

- `DONE`：生成 `BASE..HEAD` review package 后审查；
- `DONE_WITH_CONCERNS`：先判断 concern 是否影响正确性或范围，必要时补充上下文/修复，再审查；
- `NEEDS_CONTEXT`：提供完成当前 Task 所需的最小上下文，恢复同一 agent；
- `BLOCKED`：判断是上下文、模型能力、Task 过大、环境权限还是计划错误；改变条件后重派，不能原样强迫重试；需要新授权或产品裁决时才暂停用户。

报告没有实际测试命令/结果、TDD 任务没有 RED 与 GREEN 证据、提交范围包含其他 Task 或用户改动时，不得进入 reviewer。

### C. 生成精确 review package

实现完成后记录 `HEAD=$(git rev-parse HEAD)`，基于任务开始前的 BASE 生成包，禁止使用 `HEAD~1`。package 至少包含：

- `git log --oneline BASE..HEAD`
- `git diff --stat BASE..HEAD`
- `git diff -U10 BASE..HEAD`
- 任务 brief 与 report 路径
- 实现结束时 `git status --short`

若 skill 脚本可用，使用 `scripts/review-package PLAN_FILE BASE HEAD`。review package 写入 SDD workspace，不把大 diff 粘贴回主控上下文。

### D. 派发独立只读 reviewer

Reviewer 获得 brief、report、review package、BASE、HEAD 和该 Task 绑定的全局约束。显式禁止 reviewer 修改工作树、index、HEAD 或分支；不要让 reviewer 重跑实现者已经给出证据的完整测试。只有代码引发具体疑点且报告未覆盖时，才可运行一个聚焦测试。

Reviewer 输出格式必须为：

```text
### Spec Compliance
- ✅ Spec compliant | ❌ Issues found
- ⚠️ Cannot verify from diff: ...

### Strengths
- 带 file:line 的具体优点

### Issues
#### Critical
#### Important
#### Minor

### Assessment
Task quality: Approved | Needs fixes
Reasoning: ...
```

每个 finding 都要有 `file:line`、实际风险和修复方向。Spec 通过且 Task quality Approved、没有 Critical/Important、所有 ⚠️ 都由主控核实无缺口，才可完成 Task。不要在 reviewer Prompt 中预判或压低 finding。

### E. 修复回路

- Spec ❌、Critical、Important 或主控确认的真实 ⚠️ 缺口进入修复；Minor 写入 ledger deferred，供最终 reviewer 决定是否合并前修复；
- 与计划强制文本冲突的 finding 由用户裁决，主控不得自行选择；
- 最多 5 轮：第 1～3 轮恢复原实现 agent；第 4～5 轮派发新的 Opus 实现 agent；
- 每轮只修开放 findings，运行覆盖修复的聚焦测试，把“改动、测试文件、命令、结果”追加到同一 report，并创建修复提交；
- 以 reviewer 上次看到的 HEAD 为 `FIX_BASE` 生成 scoped package；
- 派发独立 re-reviewer，逐条输出 `ADDRESSED` 或 `NOT ADDRESSED`，并只检查 fix diff 新引入的 breakage；
- 主控不得直接修代码，也不得跳过 re-review。

每轮 ledger 格式：

`Task N: fix round R/5 (X addressed, Y open — finding 摘要；commits A..B)`

第 5 轮仍开放时才由主控裁决：错误/可争议或真实但非承重项可带证据 park；影响后续 Task、安全边界、正确性、供应链或发布门禁的承重项必须标记 BLOCKED 并停止。

### F. 完成 Task

通过门禁后写：

`Task N: complete (commits BASE..HEAD, review clean)`

或在五轮上限后：

`Task N: complete (commits BASE..HEAD, K parked with rulings)`

随后更新 todo 并进入下一 Task，不询问是否继续。

## 十、本项目不可退让的技术约束

所有实现者和 reviewer 都必须检查：

- 签名头名固定为 `X-GEO-Link-Check-Deadline`；格式、HMAC payload、8 秒 hard timeout、128-bit check_id 和公开测试向量必须与计划一致；
- 密钥文件严格 UTF-8 JSON，只允许当前和最多一把旧 key；无填充 Base64URL 解码后恰好 32 字节；重复键/未知字段/非法 key 均 fail closed；
- API、scheduler 和其他 Worker 不挂载/读取 secret；专用 Worker 通过容器启动 preflight 验证，`fetch_work_page()` 发网前再次 fail closed；不得在 Actor import 时读取；
- 一次 `fetch_work_page()` 只生成一个签名、一个 `httpx.Proxy`、一个 Client；全部重定向复用同一代理头；内部头不得成为 target header；
- 应用保留 10 秒单调预算，每跳 HTTPX timeout 收紧到剩余时间；代理有效 deadline 为签名值与接收时间加 8 秒的较早值；
- 代理必须在 ACL、DNS、拨号和转发前验证签名、拒绝 `X-Upstream-Https-Proxy`、校验目标端口；失败时 resolver/dialer 不执行；
- DNS 混合结果只拨号已分类的公网 IPv4；私网、loopback、CGNAT、link-local、元数据、IPv6 嵌入和自连接均拒绝；
- HTTP context、HTTP 上游连接、CONNECT 入站/出站连接共享固定绝对 deadline；持续流量不得刷新；到期释放请求和 tunnel 槽；
- 不启用 HTTPS MITM，TLS 证书继续由 HTTPX 端到端验证；
- 代理日志/指标不得包含 secret、signature、check_id、完整 URL query、userinfo 或高基数 key_id；
- 健康端点只绑定 `127.0.0.1:4751`，不访问公网；关键配置/listener 故障必须使代理非零退出；
- Smokescreen 上游必须固定 commit `131fba29ce1e3c2b9d78f359a2fb633703d5013d`，官方归档 SHA-256 必须为 `c79a7ee3c82516b027ca0c2fd771bd203bdac79b2354e40ae5ac41b7e4e57850`；
- fork 的 vendored goproxy hook 属于受控补丁，不能被无审查 `go mod vendor` 覆盖；
- builder、runtime、govulncheck、SBOM 和扫描工具必须锁版本/digest；最终镜像非 root、无 shell/编译器/git/source/testdata，不使用 `latest` 或浮动 tag；
- Compose ≥ 2.33.1；control/client/egress 三个 `/29`、固定 IP 和 `gw_priority` 与设计一致；代理不发布端口；Worker 不加入 default network；
- firewall 显式允许 `172.30.250.2 → 172.30.250.3:4750/tcp`；Worker control 只到批准依赖；proxy egress 只到公网 IPv4 80/443；
- iptables 使用 `DOCKER-USER`；nftables 使用独立 forward base chain，两条路径互斥；动态 FQDN allowlist 必须在批准 CIDR 内原子替换，失败保留旧集合；
- 代理/防火墙故障沿用 `request_failed`/失败计数，不改变历史引用事实，不写 redirect/canonical alias；
- 不修改 API、数据库 schema、链接状态判定或作品引用投影；若实现需要突破边界，停止并请求重新评审；
- 生产能力布尔值只是声明，不能替代实际验收。

## 十一、Task 特定门禁

- Task 1～3 必须使用 `backend/.venv` 完成 Python RED/GREEN；已有 `test_work_link_checker.py` 行为不得回退；
- Task 4 导入前先验证 archive hash，拒绝 path traversal，保留 LICENSE/vendor/tests；
- Task 5～8 必须运行 Go 专项、完整测试、race 和 vet；本机无 Go 时使用已经锁定的 builder 或授权 Linux CI，不能写“未运行但应通过”；
- Task 6 reviewer 必须核对无效签名时 DNS/dial 计数为 0，以及 target/log 不泄漏内部头；
- Task 7 reviewer 必须核对 HTTP body cancel 生命周期、拨号剩余时间、CONNECT 双向 deadline、limiter 释放和 goroutine/connection 泄漏；
- Task 8 reviewer 必须核对 health listener 失败会退出，不只是 Docker 标记 unhealthy；
- Task 9 在解析/批准镜像 digest 前不得写虚假 digest；如果 registry 或扫描工具需新权限，暂停请求授权；
- Task 10 必须验证合并后的 Compose，而非只审单个 YAML；secret 只挂载代理和专用 Worker；
- Task 11 的脚本/mock 测试可在开发环境完成，但真实 firewall 验收只能在授权 Linux 测试主机完成；不得在当前 Windows 开发机或生产机试装规则；
- Task 12 的 smoke 脚本默认不访问公网，设计文档只有 Task 13 全部验收后才可标“已实施并验收”；
- Task 13 如果缺少授权 Linux 主机、自有公网慢流/重定向端点、内部 registry 或扫描环境，应如实标记 BLOCKED/未验证，不得用单测或 Docker Desktop 冒充生产验收。

## 十二、最终全分支审查

Task 1～13 任务级门禁均通过后：

1. 使用启动时记录的 `MERGE_BASE..HEAD` 生成完整 review package；
2. 汇总 ledger 中所有 deferred、parked、未验证和环境限制；
3. 派发一个从未参与实现的 Opus reviewer；
4. reviewer 对照设计、完整计划、Task 报告、全分支 diff 和 ledger，检查跨语言协议一致性、Worker/代理拼接、HTTP/CONNECT deadline、DNS/SSRF、网络拓扑、firewall、密钥轮换、镜像供应链、Jenkins、回滚和文档；
5. reviewer 输出全局 Spec Compliance 与 Code Quality verdict，并按 Critical/Important/Minor 给出 file:line findings；
6. 若有 Critical/Important，只允许一个新的 Opus 实现 subagent 统一完成最终修复波次；
7. 对该 fix diff 进行一次 scoped re-review；不得开启第二个无限修复波次；残留承重问题报告 BLOCKED。

## 十三、完成前新鲜验证

声称完成前加载并遵守 verification-before-completion。必须以当前 HEAD 的新鲜输出为证据，至少执行计划 Task 13 的全部适用命令：

- Python 协议、link checker、preflight、config、deployment contract 专项；
- `backend/tests/geo_monitoring` 回归；
- Go `go test -race ./... -count=1`、`go vet ./...`、`govulncheck ./...`；
- 镜像 build、SBOM、漏洞扫描和最终层内容检查；
- `docker compose ... config` 合并结果与 proxy health；
- shellcheck、Bats firewall mock；
- 在已授权 Linux 测试机上的 firewall install/check/restart 验收；
- 只有用户单独授权后才运行自有公网完整 smoke；
- UTF-8、内部链接、敏感信息、`git diff --check`、`git status --short`；
- 若 `.codegraph/` 存在且源码变更，执行 `codegraph status`、`codegraph sync`、`codegraph status`。

测试失败时使用 systematic-debugging 找根因并派发修复 agent；不能先宣布完成。无法执行的生产型验收必须写成“未验证/阻断”，不能写“理论通过”。

## 十四、完成分支流程与最终输出

最终审查和适用验证通过后使用 finishing-a-development-branch 检查状态，但受本 Prompt 授权边界限制：

- 不 push；
- 不 merge/rebase；
- 不创建 PR；
- 不删除工作树或分支；
- 保留本地 Task 提交，等待用户决定。

最终只输出中文交付报告，先给结论，至少包含：

1. `COMPLETE` 或 `BLOCKED`；
2. Task 1～13 状态、实现/审查模型和提交表；
3. Python/Go/代理/Compose/firewall/供应链关键结果；
4. 实际执行的测试和原始结果摘要；
5. 每 Task reviewer 与最终 reviewer 的两个 verdict；
6. deferred/parked finding 及裁决；
7. 未验证项、环境限制、权限需求和真实 blocker；
8. 启动前用户改动与本任务改动的最终 `git status` 区分；
9. 镜像 digest、SBOM/扫描报告路径，但不输出凭据或 secret；
10. 下一步只给用户选择，不自行 push、merge 或创建 PR。

现在开始：加载规则和可用技能，完成启动检查、初始化该计划专属 SDD 台账并做全计划冲突扫描。若无阻断冲突，使用 `Agent` 工具按上述模型和顺序连续执行 Task 1～13；不要停下来询问是否继续。
~~~
