# Playwright 本地基础镜像构建设计

## 目标

将 Playwright Python 包、Chromium Headless Shell、系统 Chromium 依赖、中文字体、`gosu` 与运行用户固化到版本化的本地基础镜像，使日常业务镜像构建不再访问 `cdn.playwright.dev`，同时保留现有 PDF、报告卷权限和离线发布契约。

## 已确认事实

- 本地实施分支：`wzx/test-jenkins-pollscm`，由用户明确指定覆盖默认分支映射。
- 服务器：`x86_64`、Ubuntu 24.04 on WSL2、Docker 29.5.3、默认 `docker` buildx driver。
- 服务器没有镜像仓库，业务镜像保存在本地 Docker Engine；生产流水线可通过 `docker save/load` 离线传输最终业务镜像。
- 2026-07-14 冷构建总耗时 `53m32s`，其中 `playwright install chromium-headless-shell` 耗时 `2979.1s`，约占 93%；APT Chromium/字体耗时 `130.8s`，Python 依赖耗时 `77.3s`。
- 当前 Playwright Python 版本为 `1.61.0`，绑定 `chromium-headless-shell v1228 / Chromium 149.0.7827.55`。
- 当前 Playwright 自带 Headless Shell 是 WSL2/Docker 场景已验证的 PDF 主路径；系统 Chromium 包继续只作为共享库和字体依赖来源，不切换 PDF 执行路径。

## 架构

### 低频基础镜像

`backend/docker/Dockerfile.playwright-base` 基于 `python:3.11-slim-bookworm`，安装：

- 系统 Chromium 及运行依赖；
- 中文字体；
- `gosu` 和 `appuser`；
- `playwright==1.61.0`；
- `/ms-playwright` 下的 `chromium-headless-shell`。

基础镜像使用不可覆盖的版本化标签：

```text
geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1
```

基础镜像仅在首次部署或 Playwright 升级时构建。无镜像仓库环境通过仓库目录外的 `docker save | gzip` 文件和 SHA-256 校验文件备份、恢复。

### 高频业务镜像

根 `Dockerfile` 从本地基础镜像继承，只执行：

1. 安装 `backend/requirements.txt`；
2. 复制业务代码；
3. 初始化报告目录；
4. 安装现有 entrypoint。

业务 Dockerfile 不再执行 APT 安装或 Playwright 浏览器下载。`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright` 在基础镜像与业务运行期保持一致。

### 构建入口

- 手工 `docker compose build api`：Compose 显式传入基础镜像 build arg。
- `Jenkinsfile`：构建前检查本地基础镜像，随后显式传入 build arg 并同机部署。
- `Jenkinsfile.prod`：基础镜像只存在于 Jenkins 构建节点；生产机只接收和加载最终业务镜像。
- 基础镜像不存在时立即失败，不回退 CDN 下载、不自动构建基础镜像。

## 版本一致性

以下位置必须保持 `1.61.0` 和基础镜像 tag 一致：

- `backend/requirements.txt`；
- `backend/docker/Dockerfile.playwright-base`；
- 根 `Dockerfile` 默认基础镜像；
- `docker-compose.yml` build arg；
- `Jenkinsfile` 与 `Jenkinsfile.prod` 环境变量；
- `.env.example` 构建说明。

部署契约测试负责阻止版本或标签漂移。

## 安全与运维边界

- 基础镜像不复制仓库源码、`.env`、测试或凭证。
- 镜像备份不得放入仓库构建上下文；`.dockerignore` 同时排除常见镜像归档文件。
- 不自动执行 `docker image prune -a` 或 `docker system prune -a`。
- 不修改生产服务或部署数据库，直到用户明确确认服务器写操作。
- 服务器密码已经通过对话暴露，调试完成后必须轮换。

## 验收

1. 部署契约测试通过。
2. 基础镜像内 Playwright 版本精确为 `1.61.0`。
3. 基础镜像以 `appuser` 成功启动 Headless Shell。
4. 业务镜像构建日志不包含 `cdn.playwright.dev` 或 `playwright install chromium-headless-shell`。
5. 业务镜像真实中文 PDF smoke 为 `PASSED`，不得为 `SKIPPED`。
6. API、worker、scheduler 仍共享同一个业务镜像，entrypoint 与报告卷权限契约不变。
