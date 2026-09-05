# 链接验活代理 digest 稳定性设计：同 fork_rev 镜像复用（docker build 输出不可复现的实证修正）

- 日期：2026-09-05
- 状态：已实施（取代 `2026-09-04-link-check-proxy-fork-identity-digest-design.md` 的 digest 稳定机制部分）
- 范围：测试 Jenkins 的 `Link Check Proxy Image` 阶段产物 digest 的跨业务发布
  稳定性；生产仍只消费测试环境批准的不可变 digest（Jenkinsfile.prod 只读流不变）。

## 1. 背景

2026-09-04 spec（fork 内容指纹）假设 docker build 对相同输入逐字节可复现，
从而「fork 材料未变 ⇒ 镜像 digest 逐字节稳定 ⇒ Compose no-op 不重建」。该假设
被实证证伪：

- **Jenkins 构建 153/154**（同 node；`fork_rev` 均为 1765777，锁引用一致；154
  构建日志全部层 CACHED）：产物 digest 仍由 `13b58db` 变为 `61f47ef`；
- **本机复现（Docker 29.5.3 / BuildKit）**：同一 Dockerfile + 上下文
  `--no-cache` 冷构建 ×2、冷构建后全缓存重建、同 tag 热重建——image ID 全部
  不同；config `created`/RUN 层文件 mtime 取构建时刻；`SOURCE_DATE_EPOCH=0`
  只归一 config（created=1970）不归一 RUN 层快照；Docker 29 的镜像记录还带
  每次构建的 `.Identity.Build`（随机 Ref + CreatedAt）。

结论：**docker build 每次执行都把本次构建身份/时间戳写进镜像身份，产物 digest
不是 fork 内容的函数**。「业务发布不重建代理」无法靠「相同输入产出相同 digest」
达成，必须改变判定机制。

## 2. 目标与非目标

### 2.1 目标

- fork 材料（fork/ + testdata/ + Dockerfile）与 builder/runtime 锁引用均未变、
  且**本机构建节点仍持有同 fork_rev 的既有镜像**时：跳过 docker build、复用
  既有镜像及其 Id → digest 跨业务发布稳定 → `docker compose up -d --no-build
  link-check-proxy` no-op，代理不重建。
- 复用判定可观测：build-summary 记录 `build_mode=reused|cold`，cold 时记录
  `reuse_miss_reason=image_missing|label_mismatch|forced`；构建控制台同样打印。
- 提供 `--no-reuse` 逃生旗标：镜像被污染/篡改怀疑或机制验证时强制冷构建。

### 2.2 非目标

- 不改变供应链门禁：race/vet → govulncheck → 构建 → 镜像契约 → SBOM → trivy
  → 运行时验证仍每次发布全量执行；**复用运行对既有镜像照跑**（契约/SBOM/
  trivy 可发现镜像被手工篡改或新 DB 漏洞）。
- 不改变 pull 顺序与语义：锁引用与注册表现状复核仍是每次运行（含复用运行）
  的固定门禁。
- 不改变 Jenkinsfile / Jenkinsfile.prod / Compose / `.env` 契约；digest 产物
  格式（`LINK_CHECK_PROXY_IMAGE=sha256:<64hex>`）不变。
- 不追求 docker build 本身的字节级可复现（本机实证当前引擎不可达）。

## 3. 方案与边界

### 3.1 指纹拆 64 位全量

`build.sh` 指纹链（fork/ + testdata/ 全部文件 + Dockerfile；相对路径 +
LC_ALL=C 排序；链尾 sha256sum 输出剥离 `'  -'` stdin 后缀）保留 64 位全量
`FORK_DIGEST`；`FORK_REV=${FORK_DIGEST:0:7}` 不变（版本串显示契约）。

### 3.2 复用判定

位置：`IMAGE_TAG` 定义之后、docker build 步骤之前（位于 artifacts 清空与
pull/门禁之后，锁引用已校验读取）。

```
geo-smokescreen:local-$FORK_REV 存在
  且 image config label:
    geo.link-check.builder     == images.lock.json builder
    geo.link-check.runtime    == images.lock.json runtime
    geo.link-check.fork-digest == $FORK_DIGEST（64 位）
⇒ BUILD_MODE=reused：跳过 docker build，IMAGE_ID=既有镜像 Id
（重复 ^sha256:[a-f0-9]{64}$ 校验）；下游契约/SBOM/trivy/运行时/digest 输出
  零改动（全部消费 IMAGE_ID）。
否则 ⇒ BUILD_MODE=cold，REUSE_MISS_REASON=image_missing|label_mismatch|forced。
判定失败（含 docker image inspect 报错）一律回退 cold，绝不 die。
```

- label 取回用 `{{with index .Config.Labels "..."}}{{.}}{{end}}` 惯用法
  （Labels 为 nil / 缺 key 均输出空串，兼容旧引擎）；探测整体
  `2>/dev/null || true`，inspect 失败等同 image_missing。
- 三个 label 与锁引用/指纹同串比较，字符集已被 `assert_digest_ref` 限定
  （无空格/引号/换行），`|` 为安全分隔符。
- 7 位截断碰撞（约 2^-28）不再进入复用判定——64 位全量比较压回 2^-256。

### 3.3 Dockerfile

最终阶段（`FROM ${RUNTIME_IMAGE}` 之后）**阶段内重声明**
`ARG BUILDER_IMAGE`、`ARG RUNTIME_IMAGE`、`ARG FORK_DIGEST`（顶层 ARG 只作用
于 FROM 指令，不重声明则 LABEL 值为空 → 复用永远 miss，功能静默失效），随后
三条 `LABEL`。缺省 build-arg 注入时 label 为空 → 该镜像永不满足复用条件，只
多一次冷构建，fail-safe。Dockerfile 属指纹材料：本变更使 fork_rev 变化一次
→ 上线后首次发布为一次性冷构建（预期）。

### 3.4 不变量与边界

- 复用运行不弱于冷构建的供应链证据：pull 复核（注册表现状）、race/vet、
  govulncheck、契约、SBOM、trivy（新 DB）、运行时验证全部照跑。
- 换构建节点 / 镜像被清理 → 复用 miss → cold（预期，非故障；build_mode +
  reuse_miss_reason 可观测）。
- 同 daemon 并发同 fork_rev 构建存在 tag 抢占窗口：双方对最终解析到的
  IMAGE_ID 独立跑全部门禁，无绕过；勿对该 stage 开并发。
- 7-hex 版本串碰撞仍只影响显示（版本串不是复用判定输入）。

## 4. 测试与验证

### 4.1 build.bats（mock docker 扩展状态 + label 查询臂）

1. 同 sandbox（材料不变）连续两次完整构建：第二次命中复用——docker build
   调用计数 == 1（关键断言）、summary `build_mode=reused`、digest 产物两次
   逐字节一致、运行时验证仍通过；
2. label 不匹配（模拟锁引用已更新而镜像陈旧）→ 回退 cold，docker build
   计数 == 2，summary 记录 `reuse_miss_reason=label_mismatch`；
3. `--no-reuse` → 强制 cold，记录 `reuse_miss_reason=forced`。

官方验收命令不变：`bash ops/link-check-proxy/scripts/tests/run-bats.sh`
（全套 16/16）。

### 4.2 真机验证（bats mock 覆盖不到 Dockerfile ARG 作用域盲区）

本机真实 `docker build`（真实锁引用 + 64 位指纹 build-arg）后：
`docker image inspect --format '{{with index .Config.Labels ...}}'` 三 label 与
锁引用及指纹全等 → 复用判定成立路径；二进制 `--version` 输出 `rev-$FORK_REV`。
（已执行并通过；完整 gate 链双跑由 Jenkins 真机验收。）

### 4.3 Jenkins 真机验收矩阵

- fork 未变连续两次业务发布：第二次构建日志 `mode=reused`、build-summary
  `build_mode=reused`、产物 digest 与第一次相同、Deploy 日志代理 no-op；
- 改 fork 内任意文件后发布：`build_mode=cold`、digest 变化、代理按 Compose
  语义重建一次恢复 healthy；
- `--no-reuse` 手动触发一次 cold（可选）。

### 4.4 部署契约回归

`backend/tests/test_deployment_contract.py` 与
`backend/tests/test_link_check_proxy_deployment_contract.py` 全量回归（61
passed；build.sh 只做追加分支与选项，无既有片段删除）。

## 5. 文档与记录

- 本 spec 为该主题设计入口；`2026-09-04-link-check-proxy-fork-identity-digest-
  design.md` 头部已标注被取代（fingerprint/版本身份部分保留，保留作历史审计）。
- change-note 已追加 2026-09-05 条目；部署手册 6.1、坑 5、「后续普通升级」的
  digest 稳定表述已改写为条件式（复用条件 + cold 预期 + 一次性过渡说明）。
- 构建控制台与 build-summary 的 `build_mode` / `reuse_miss_reason` 为运维判读
  入口。

## 6. 风险与已接受的取舍

- 复用依赖「构建节点仍持有镜像」：node 漂移/清理后静默回退 cold——以
  build_mode + reuse_miss_reason 可观测并写入手册前置条件，接受；
- Dockerfile 增 label → 一次性过渡冷构建（预期）；
- 手工 `docker build`（不带 build-arg）产出的镜像永不满足复用条件 → 只多一次
  冷构建，fail-safe。
