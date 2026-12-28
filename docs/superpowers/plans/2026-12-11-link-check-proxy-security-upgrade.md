# 链接检查代理 Go / x/net 安全升级实施计划

**Goal:** 将 Go builder 升至 1.27.5、x/net 升至 v0.64.0，保留 vendor 定制并完成本地可执行验证。

**Architecture:** 继续使用现有 digest 锁定、vendor 和 Jenkins 构建流程。升级前备份两个定制模块，重新生成 vendor 后逐文件核对恢复；不调整漏洞门禁。

**Tech Stack:** Go、Docker、govulncheck、pytest。

**Spec:** 本次用户已确认的升级方案；当前实现以 `ops/link-check-proxy/` 为准。

## 约束与检查重点

- 当前 `test` 分支直接修改，不切分支或变动用户 SQL 文件；本地验证后按用户后续授权提交并推送 `origin/test`。
- `images.lock.json` 必须记录官方 Go 1.27.5 镜像真实 digest；runtime 和扫描工具保持原锁引用。
- `go.mod` / `go.sum` / `vendor` 由 Go 工具同步，不手工拼接依赖或校验和。
- goproxy 和 versioninfo 的定制模块与升级前逐文件一致。
- 本次为依赖、配置和生成代码更新，以现有测试及真实扫描替代新增业务失败测试；无法执行的验证单独记录。

## 实施步骤

- [x] 解析官方 builder digest、准备 Go 工具，保存 vendor 定制模块基线。
- [x] 升级 x/net，重新生成 vendor，恢复并核对定制模块；更新镜像锁。
- [x] 运行本地可执行 Go 测试 / vet / 漏洞扫描与部署契约测试，记录环境限制。
- [x] 更新 `fork/PATCHES.md`，检查 diff、敏感信息和 CodeGraph 状态并同步索引。

## 验证记录

- 定制模块 17 / 7 个文件与升级前逐字节一致；Go 依赖校验及 Linux 静态编译通过。
- 锁定 Linux builder 下确定性 race 全量、四项本地 cmd 安全测试和 vet 通过。
- govulncheck v1.7.0，Go 1.27.5，Linux/amd64 目标，漏洞库更新时间 `2026-12-10T21:46:02Z`：256 documents、0 affecting、0 module-level。
- 部署契约 link-check 专项 6 项通过。完整部署契约升级前已有 1 失败 / 44 通过，失败为生成域 `.env.example` 配置默认值与测试不一致。
- 本地 Git Bash 未安装 jq / Bats，完整 Ubuntu 镜像构建、SBOM 和 Trivy 链路仍须 Jenkins 执行；本次不声称完整流水线已通过。
- CodeGraph 已运行 status → sync → status；最终 sync 返回 Already up to date，但 status 仍显示 22 个 Added。未修改索引规则或重新初始化索引，此状态不影响上述验证结果。
- 本地验证阶段未提交，用户随后已授权提交本次升级并推送 `origin/test`；不改动用户已有 SQL 文件。下载工具、备份和详细验证产物保存在已忽略的 `.tmp/proxy-security-20261211/`。
