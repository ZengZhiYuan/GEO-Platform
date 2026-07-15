# Jenkins Tag 解析与 CI 测试上下文修复设计

## 背景与根因

Jenkins Tag 子任务已经由默认 SCM Checkout 检出 `1.1.3`，但流水线只读取
`params.TAG`。当该参数为空时，流水线用
`git tag --sort=-version:refname | head -1` 重新选择 Tag。仓库同时存在
`v1.0.0` 与 `1.1.3` 两种命名格式，排序结果为 `v1.0.0`，导致第二次 Checkout
覆盖了 Jenkins 已正确检出的版本。

测试阶段动态生成的 `Dockerfile.ci` 需要执行 `backend/tests/geo_monitoring`，
但根 `.dockerignore` 为保护生产镜像排除了整个 `backend/tests`，因此 CI 镜像中
不存在目标测试目录。

## 目标与边界

- Jenkins Tag 子任务使用当前 SCM Tag，不被空构建参数覆盖。
- 独立参数化任务继续支持 Git Parameter Plugin 的 `TAG` 参数。
- 不再根据本地 Tag 排序静默选择构建版本；无法确定 Tag 时明确失败。
- 当前 SCM 已检出目标 Tag 时不重复 Checkout；参数化任务才按参数检出 Tag。
- CI 镜像包含自动化测试，生产镜像仍排除测试、手工脚本和开发产物。
- 不改变后端业务代码、部署顺序、镜像名称和 Compose 行为。
- 提供 Jenkins 布尔参数 `RUN_TESTS`，默认关闭测试，但保留完整测试实现以便随时启用。

## 方案比较

1. **SCM 与参数兼容方案（采用）**：依次识别 `TAG_NAME`、可验证为本地 Tag 的
   `BRANCH_NAME`，最后读取 `params.TAG`。Tag 子任务复用默认 Checkout，参数化
   任务执行一次目标 Tag Checkout。兼容现有两类任务且消除版本覆盖。
2. **仅多分支 Tag 方案**：删除 Git Parameter 与自定义 Checkout。实现最简单，
   但会破坏独立参数化构建入口。
3. **仅参数化方案**：禁用默认 Checkout 并强制提供 `params.TAG`。行为单一，但
   无法直接支持当前按 Tag 建立的 Jenkins 子任务。

## 详细设计

### Tag 数据流

1. 优先读取 Jenkins Branch API 提供的 `TAG_NAME`。
2. 若没有 `TAG_NAME`，检查 `BRANCH_NAME` 是否对应本地 `refs/tags/*`；只有验证
   成功时才将它视为 Tag，普通分支名不得被当作版本。
3. 若当前任务不是 Tag 子任务，读取非空的 `params.TAG`。
4. 三种来源都无法确定版本时调用 `error` 明确终止，不引入默认版本或排序回退。
5. 将确定的版本写入 `SELECTED_TAG`。SCM Tag 来源只记录并复用现有工作区；参数
   来源使用 Jenkins GitSCM 按 `refs/tags/<TAG>` 检出。

### CI 构建上下文

Jenkins 在测试阶段同时生成 `Dockerfile.ci` 和
`Dockerfile.ci.dockerignore`。后者保留根 `.dockerignore` 的生产无关文件排除规则，
但不排除 `backend/tests`。Docker 在使用 `-f Dockerfile.ci` 构建时采用该专属
ignore 文件，因此测试进入 CI 镜像，而根 `.dockerignore` 继续约束生产镜像。

流水线仅在启用测试时，于 `post.always` 同时删除两个临时文件和 CI 测试镜像。

### 临时测试开关

在 Jenkins 参数区增加布尔参数 `RUN_TESTS`，默认值为 `false`：

- `RUN_TESTS=false` 时跳过整个 `Test` Stage，Checkout 后直接进入生产镜像构建。
- `RUN_TESTS=true` 时执行现有 CI 镜像构建和 `tests/geo_monitoring` 回归测试。
- 只有 `RUN_TESTS=true` 时才清理 CI 测试镜像和两个临时 Dockerfile，避免在未执行
  测试的构建中删除历史 CI 镜像。

该开关不影响 Tag 解析、生产镜像构建、数据库迁移和 Compose 部署顺序。自动触发
未显式提供参数时使用默认值 `false`。

## 错误处理与可观察性

- 输出最终 Tag 及其来源（`TAG_NAME`、`BRANCH_NAME` 或构建参数）。
- 无 Tag 来源时明确提示应使用 Tag 子任务或提供 `TAG` 参数。
- 不再用所谓“最新 Tag”掩盖参数传播问题。
- CI 测试目录缺失时仍由 pytest 明确失败，不添加模拟成功或跳过测试行为。

## 测试与验收

- 新增 Jenkins 流水线静态契约测试，先证明当前实现仍包含排序回退、缺少 SCM Tag
  解析和 CI 专属 ignore 文件。
- 新增测试开关契约，验证 `RUN_TESTS` 默认关闭、Test Stage 受开关控制且 CI 清理
  仅在开关启用时执行。
- 修改后验证契约测试通过，并确认根 `.dockerignore` 仍排除 `backend/tests`。
- 使用项目指定的 `backend/.venv` 运行相关部署契约测试，单次测试超时不超过
  60 秒。
- 检查 Git diff，确保没有修改部署顺序和无关文件。

## 自审结论

- 无 TBD、TODO 或占位内容。
- Tag 来源优先级、Checkout 条件和失败行为唯一明确。
- CI 与生产镜像边界互不冲突。
- 测试开关默认值、Stage 行为和清理条件一致，不会出现关闭测试后仍删除 CI 镜像。
- 改动限定在 Jenkins 流水线、契约测试和本设计说明，不涉及无关重构。
