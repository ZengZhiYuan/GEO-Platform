# 计划：链接验活代理 digest 稳定性——同 fork_rev 镜像复用

- 日期：2026-09-05
- 规格：`docs/superpowers/specs/2026-09-05-link-check-proxy-digest-reuse-design.md`
- 状态：已实施并验证

## 任务清单

1. **build.bats 红阶段（先写测试）**
   - mock docker：`build)` 分支解析 `-t <tag>` 与 `BUILDER_IMAGE/RUNTIME_IMAGE/
     FORK_DIGEST` build-arg，记录 `<tag>|<builder>|<runtime>|<fork-digest>` 到
     `${MOCK_CALLS}.state`；`image)` 分支加 label 查询臂（`*'geo.link-check'*`，
     查状态文件回读三字段；`MOCK_REUSE_LABEL_MISMATCH=1` 时输出错值；状态缺失
     exit 1 = miss）；`save)` 与 `build` 拆开。
   - 新增用例：a) 连续两次构建第二次复用（docker build 计数 == 1 + digest 一致
     + `build_mode=reused`）；b) label 不匹配回退 cold；c) `--no-reuse` 强制
     cold。
   - 红证据：实现缺失时用例 a 失败（计数 == 2 / 无 mode=reused 输出）。
2. **build.sh**
   - usage/参数循环加 `--no-reuse`（`NO_REUSE=true`）。
   - 指纹块拆 64 位 `FORK_DIGEST`（剥离 sha256sum stdin `'  -'` 后缀再校验
     `^[0-9a-f]{64}$`），`FORK_REV=${FORK_DIGEST:0:7}` 不变。
   - `IMAGE_TAG` 后插入复用判定（`BUILD_MODE`/`REUSE_MISS_REASON`；
     `{{with index .Config.Labels ...}}` 三 label 组合探测，失败回退 cold）。
   - docker build 分支化：reused 跳过 build、写 docker-build.log 说明、复用
     `docker image inspect --format '{{.Id}}'` 并重复 64-hex 校验；cold 保留
     原命令并追加 `--build-arg "FORK_DIGEST=$FORK_DIGEST"`。
   - build-summary 加 `build_mode=`；cold 时追加 `reuse_miss_reason=`；
     `digest_semantics=` 行补复用语义。
3. **Dockerfile**：最终阶段 `FROM` 后重声明 `ARG BUILDER_IMAGE/RUNTIME_IMAGE/
   FORK_DIGEST` + 三条 `LABEL geo.link-check.*`（注释写明 ARG 作用域与 fail-safe）。
4. **验证**：`run-bats.sh` 16/16；契约 pytest 61 passed；本机真机 docker build
   验证 label 写入与探测读取全等（P1 盲区）。
5. **文档**：change-note 追加 2026-09-05 条目；部署手册 6.1/坑 5/「后续普通
   升级」改写为条件式；旧 spec 头部取代标注；本 spec/plan 成对入档。
6. **Jenkins 真机验收**（代码合入后）：见 spec §4.3 验收矩阵。

## 验收

- 自动化：bats 16/16、契约 pytest 61 passed、`git diff --check` 干净。
- 真机：fork 未变连续两次发布第二次 digest 相同 + Deploy no-op；fork 文件改动
  一次冷构建 + 重建恢复 healthy；`build_mode`/`reuse_miss_reason` 正确判读。
