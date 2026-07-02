# geo-prod-readiness 开发边界

**Worktree:** `.worktrees/geo-prod-readiness`  
**Branch:** `feat/geo-prod-readiness`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 生产安全、配置 fail-fast、鉴权/就绪检查、镜像与部署门禁。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-prod-readiness` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-prod-readiness`，或者需求主责不属于生产安全与发布就绪，立即停止任务并提示正确分支。
- 典型命中词：生产、安全、鉴权、配置、Docker、ready、smoke、部署、镜像、环境画像、密钥止血。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- 生产配置校验、运行时环境画像、ready/health 输出。
- API 鉴权、租户访问边界、回调接口与普通业务鉴权隔离。
- Docker 镜像瘦身、`.dockerignore`、部署与生产 smoke 门禁。
- 与 O0、O1、O7、O9、O10 强相关的安全和发布工作。

## 可修改路径

- `backend/app/core/config.py`
- `backend/app/core/security.py`
- `backend/app/core/readiness.py`
- `backend/app/main.py`
- `backend/tests/test_config.py`
- `backend/tests/test_security.py`
- `backend/tests/test_readiness.py`
- `backend/tests/test_deployment_contract.py`
- `Dockerfile`
- `.dockerignore`
- `docker-compose.yml`
- `.env.example`
- `README.md`
- `docs/API接口文档.md` 中健康检查、鉴权、部署、错误码相关章节

## 共享文件规则

- `backend/app/geo_monitoring/api/__init__.py` 只允许调整全局鉴权依赖，不调整子路由顺序或业务路由注册。
- `backend/app/geo_monitoring/models.py` 仅在鉴权/租户字段必须落表时修改，必须配套 Alembic migration。
- `backend/app/geo_monitoring/schemas.py` 仅补充鉴权或 ready 输出相关 schema；业务页面 schema 留给对应模块。
- `docs/API接口文档.md` 只改本模块章节，避免全文件格式化。

## 禁止范围

- 不改采集 adapter、ProviderBatch、`services/collection.py` 的业务流程。
- 不改 Agent 分析、AI 生成、报告渲染、页面聚合指标口径。
- 不把测试默认值、mock URL、Fake LLM 或 Stub broker 作为生产兜底。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_config.py backend/tests/test_security.py backend/tests/test_readiness.py backend/tests/test_deployment_contract.py`
- 若改动 API 鉴权依赖，再运行：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring`
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- rebase 到最新 `main` 后再发起合并。
- 检查仓库和 Docker 构建上下文不包含硬编码 JWT、API key、网页端私有 token、手工联调脚本。
- 与采集模块确认 `/ready` 暴露的 provider 状态字段名称，不在两个分支中重复定义。
