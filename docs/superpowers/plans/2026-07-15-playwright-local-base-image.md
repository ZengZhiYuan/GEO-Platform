# Playwright Local Base Image Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将耗时约 49 分钟的 Playwright CDN 下载从日常业务镜像构建中移入版本化的本地基础镜像。

**Architecture:** 独立 Dockerfile 构建低频 Playwright 运行时基础镜像；根 Dockerfile 只构建业务层。Compose 与两条 Jenkins 流水线在构建前显式校验基础镜像，基础镜像缺失时 fail-fast，不自动下载或回退。

**Tech Stack:** Docker BuildKit、Docker Compose、Jenkins Declarative Pipeline、Python 3.11、Playwright 1.61.0、pytest。

## Global Constraints

- 实施分支固定为 `wzx/test-jenkins-pollscm`。
- 基础镜像固定为 `geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1`。
- Playwright 固定为 `1.61.0`，浏览器目录固定为 `/ms-playwright`。
- 系统 Chromium、中文字体、`gosu`、`appuser` 与报告卷 entrypoint 契约不得回退。
- 不提交、不推送、不自动部署；服务器写操作另行确认。
- 后端测试只使用 `backend/.venv/bin/python`，单次测试超时不超过 60 秒。

---

### Task 1: 固化基础镜像和 Playwright 版本契约

**Files:**
- Create: `backend/docker/Dockerfile.playwright-base`
- Modify: `backend/requirements.txt`
- Modify: `backend/tests/test_docker_build_contract.py`
- Modify: `backend/tests/test_deployment_contract.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_volume_permissions.py`

**Interfaces:**
- Consumes: 当前 Dockerfile 已验证的 APT、字体、用户和浏览器安装步骤。
- Produces: `geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1` 运行时契约。

- [ ] **Step 1: 写失败测试**

  测试必须读取 `backend/docker/Dockerfile.playwright-base`，断言：精确 Playwright 版本、`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`、Headless Shell 安装、字体、`gosu`、`appuser`；同时断言 requirements 使用 `playwright==1.61.0`。

- [ ] **Step 2: 验证 Red**

  ```bash
  backend/.venv/bin/python -m pytest -q backend/tests/test_docker_build_contract.py backend/tests/test_deployment_contract.py backend/tests/geo_monitoring/reports/test_report_volume_permissions.py
  ```

  预期：因基础镜像 Dockerfile 不存在或 Playwright 仍为范围版本而失败。

- [ ] **Step 3: 创建最小基础镜像实现**

  基础镜像使用 `python:3.11-slim-bookworm`，把当前 Dockerfile 中的 APT、字体、用户、pip 工具链与浏览器安装步骤迁入；浏览器安装命令为：

  ```dockerfile
  ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
  RUN python -m pip install --prefer-binary "playwright==${PLAYWRIGHT_VERSION}"
  RUN python -m playwright install chromium-headless-shell \
      && chown -R appuser:appuser /ms-playwright
  ```

- [ ] **Step 4: 将依赖改为精确版本**

  ```text
  playwright==1.61.0
  ```

- [ ] **Step 5: 验证基础契约 Green**

  运行 Step 2 命令，预期全部通过。

### Task 2: 业务镜像继承基础镜像

**Files:**
- Modify: `Dockerfile`
- Modify: `docker-compose.yml`
- Modify: `.env.example`
- Modify: `.dockerignore`
- Test: `backend/tests/test_docker_build_contract.py`

**Interfaces:**
- Consumes: Task 1 生成的本地基础镜像契约。
- Produces: 不访问 Playwright CDN 的业务镜像构建链路。

- [ ] **Step 1: 写失败测试**

  断言根 Dockerfile 从 `GEO_PLAYWRIGHT_BASE_IMAGE` 继承，且有效 Docker 指令不再包含 `apt-get` 或 `playwright install`；断言 Compose 传入基础镜像 build arg；断言 `.dockerignore` 排除镜像归档。

- [ ] **Step 2: 验证 Red**

  ```bash
  backend/.venv/bin/python -m pytest -q backend/tests/test_docker_build_contract.py
  ```

  预期：因根 Dockerfile 仍下载浏览器而失败。

- [ ] **Step 3: 最小改造根 Dockerfile**

  ```dockerfile
  ARG GEO_PLAYWRIGHT_BASE_IMAGE=geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1
  FROM ${GEO_PLAYWRIGHT_BASE_IMAGE}
  ```

  保留业务依赖、源码、报告目录和 entrypoint；移除 APT、用户创建、pip 工具升级和浏览器下载步骤。

- [ ] **Step 4: 修改 Compose 与构建配置**

  Compose build args 只保留基础镜像和 PyPI 镜像参数；`.env.example` 明确该变量仅供构建；`.dockerignore` 排除 `image-backups/`、`*.tar`、`*.tar.gz`。

- [ ] **Step 5: 验证 Green**

  运行 Step 2 命令，预期通过。

### Task 3: Jenkins 构建节点 fail-fast

**Files:**
- Modify: `Jenkinsfile`
- Modify: `Jenkinsfile.prod`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Consumes: 本地基础镜像 tag。
- Produces: 两条流水线一致的基础镜像预检和业务构建命令。

- [ ] **Step 1: 写失败测试**

  断言两个 Jenkinsfile 都定义 `GEO_PLAYWRIGHT_BASE_IMAGE`，构建前执行：

  ```bash
  docker image inspect "$GEO_PLAYWRIGHT_BASE_IMAGE" >/dev/null
  ```

  并通过 `--build-arg GEO_PLAYWRIGHT_BASE_IMAGE="$GEO_PLAYWRIGHT_BASE_IMAGE"` 构建业务镜像。

- [ ] **Step 2: 验证 Red**

  ```bash
  backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py
  ```

  预期：因 Jenkins 尚无基础镜像预检而失败。

- [ ] **Step 3: 修改两条流水线**

  在 environment 中加入固定基础镜像 tag；Build 阶段用 `set -eu` 检查本地镜像后再执行业务构建。`Jenkinsfile.prod` 仍只传输最终业务镜像，远端部署脚本不检查基础镜像。

- [ ] **Step 4: 验证 Green**

  运行 Step 2 命令，预期通过。

### Task 4: 文档与本地验收

**Files:**
- Modify: `README.md`
- Create: `docs/Playwright本地基础镜像运维手册.md`

**Interfaces:**
- Consumes: Tasks 1-3 的最终构建契约。
- Produces: 首次构建、备份、恢复、升级和日常发布操作说明。

- [ ] **Step 1: 文档化构建和恢复命令**

  基础镜像以 `backend/docker` 为构建上下文；备份目录必须位于仓库外；明确禁止 `docker system prune -a` 误删本地基础镜像。

- [ ] **Step 2: 运行静态回归**

  ```bash
  backend/.venv/bin/python -m pytest -q backend/tests/test_docker_build_contract.py backend/tests/test_deployment_contract.py backend/tests/geo_monitoring/reports/test_report_volume_permissions.py backend/tests/test_security.py
  ```

- [ ] **Step 3: 检查变更范围**

  ```bash
  git status --short
  git diff --check
  git diff -- Dockerfile docker-compose.yml .dockerignore .env.example Jenkinsfile Jenkinsfile.prod backend/requirements.txt backend/docker backend/tests README.md docs
  ```

### Task 5: 服务器镜像验证与发布前门禁

**Files:**
- Remote create after confirmation: `/home/admin/image-backups/geo-platform/`
- Remote build: `geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1`

**Interfaces:**
- Consumes: 本地验证通过的代码。
- Produces: 已验证且可恢复的服务器本地基础镜像，以及未部署的业务候选镜像。

- [ ] **Step 1: 获取服务器写操作确认**

  确认范围包括：清理意外文件、同步构建文件、构建镜像、创建仓库外备份；部署/重启服务单独确认。

- [ ] **Step 2: 构建并验证基础镜像**

  验证 Playwright 版本、浏览器清单、以 `appuser` 启动 Chromium 和中文字体。

- [ ] **Step 3: 备份基础镜像**

  使用 `docker save | gzip` 和 SHA-256，备份位置不得在仓库目录内。

- [ ] **Step 4: 构建业务候选镜像**

  构建日志不得包含 Playwright CDN 下载，并验证真实中文 PDF smoke 为 PASSED。

- [ ] **Step 5: 部署前再次请求确认**

  明确列出要停止和重启的 API、worker、scheduler；不自动执行数据库 downgrade 或卷清理。
