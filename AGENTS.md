# AGENTS.md

## 项目背景

GEO-Platform 是后端优先的 AI 应用监测平台：配置监测项目、品牌、Prompt 和 AI 平台后，系统按 `Prompt × Platform` 发起采集，沉淀回答、引用源、品牌识别、指标快照和 Agent 洞察，并导出 Markdown / HTML / PDF 诊断报告。

当前阶段后端开发有三条主线：接口缺口补齐、第三方采集接口替换，以及线上版本代码优化整改。涉及原型页面聚合、字典、AI 生成、导出和指标口径时，以接口缺口任务书为准；涉及 Aidso 替换、模力指数 API、第三方采集链路、provider task/subTask、callback、轮询兜底、regionCode、screenshot 或 ProviderBatch 时，以模力指数替换任务书为准；涉及生产安全、真实 provider/Agent 配置、鉴权、镜像瘦身、线上 smoke、MVP/Mock 清理或生产 readiness 时，以线上整改任务书为准。

- **主任务书：** `docs/Cursor接口缺口开发任务书.md`
- **第三方接口替换主任务书：** `docs/Cursor模力指数API替换Aidso开发任务书.md`
- **线上整改任务书：** `docs/superpowers/plans/2026-06-30-production-readiness-remediation.md`
- **事实来源：** `docs/原型功能_API映射整合精简版.md`
- **接口缺口默认入口：** 凡涉及原型页面对接、接口缺口、页面级聚合、字典、AI 生成、导出、指标口径等需求，默认以 `docs/Cursor接口缺口开发任务书.md` 为准；不要切回 MVP V2 任务书作为开发依据。
- **模力指数默认入口：** 凡涉及第三方采集接口替换、Aidso 下线、模力指数 API 接入、`collection_source=molizhishu`、`molizhishu_*` 平台、provider 状态/错误/回调/轮询/拆批等需求，默认以 `docs/Cursor模力指数API替换Aidso开发任务书.md` 为准；用户输入 `执行 Task M5：Molizhishu Client / Adapter` 这类简短 prompt 时，自动按该任务书定位执行。
- **线上整改默认入口：** 凡涉及线上版本、生产可用性、MVP/Mock 清理、真实第三方采集开关、真实 Agent LLM、鉴权/租户、镜像安全、生产 smoke、O 系列任务等需求，默认以 `docs/superpowers/plans/2026-06-30-production-readiness-remediation.md` 为准；用户输入 `执行 Task O0：生产安全清理` 这类简短 prompt 时，自动按该任务书定位执行。
- **默认授权：** 用户下达 Task 开发指令时，默认授权按任务书执行，无需每次重复「先读任务文档」。
- **冲突处理：** 用户当次指令 > 本文件 / `.cursor/rules/*` / `CLAUDE.md` > 当前命中的主任务书（线上整改任务书、模力指数替换任务书或接口缺口任务书） > `docs/原型功能_API映射整合精简版.md` / 现有 API 文档与代码实现 > Superpowers skills。
- **历史归档：** `docs/AI应用监测_MVP_Cursor实施任务V2.md` 中的任务已完成。当前开发任务中忽略该任务书，不再按 `V2 Task N` 开展新开发；仅当用户明确要求追溯历史实现、核对旧任务背景或审计已完成工作时，才局部查阅历史资料。

## 技术栈

- **后端：** Python、FastAPI、Pydantic / Pydantic Settings、SQLAlchemy 2.0、Alembic、PostgreSQL、Redis、Dramatiq、APScheduler、LangGraph、OpenAI-compatible LLM、httpx、tenacity、Jinja2、Markdown、ReportLab、可选 Nacos。
- **前端：** React 18、TypeScript、Vite、Ant Design、React Router、Axios。当前接口缺口阶段默认只做 `backend`，除非用户明确要求前端改动。
- **部署：** 同一个 `Dockerfile` 镜像启动 API、worker、scheduler；`docker-compose.yml` 只编排后端进程，PostgreSQL、Redis、Nacos 默认由 `.env` 指向外部服务。
- **报告与数据目录：** 报告默认写入 `REPORT_STORAGE_DIR`，本地通常为 `data/reports`，容器内为 `/app/backend/data/reports`。

## 目录结构

- `backend/app/main.py`：FastAPI 应用入口。
- `backend/app/core/`：配置、数据库、统一响应、健康检查、可观测性等基础设施。
- `backend/app/models/`：通用 ORM 基类与模型导出。
- `backend/app/geo_monitoring/`：AI 应用监测业务主域。
- `backend/app/geo_monitoring/api/`：后端接口路由；新增 API 文件必须在 `backend/app/geo_monitoring/api/__init__.py` 注册 router。
- `backend/app/geo_monitoring/services/`：业务编排与事务边界。
- `backend/app/geo_monitoring/repositories/`：数据库查询与持久化封装。
- `backend/app/geo_monitoring/schemas.py`：Pydantic 入参与出参模型。
- `backend/app/geo_monitoring/models.py`：监测业务 ORM 模型。
- `backend/app/geo_monitoring/agents/`：LangGraph Agent 分析链路。
- `backend/app/geo_monitoring/reports/`：报告生成、存储与下载。
- `backend/app/worker/`：Dramatiq worker 入口与平台适配（正式部署使用 `app.worker.actors.*`）。
- `backend/app/scheduler/`：APScheduler 调度进程。
- `backend/alembic/`：数据库迁移脚本；当前后端 Alembic head 以 README 和迁移目录为准。
- `backend/tests/`：后端测试；接口缺口任务默认优先补 `backend/tests/geo_monitoring/`。
- `backend/scripts/`：API 全量/专项联调脚本。
- `frontend/`：管理端壳层与前端页面。
- `docs/`：任务书、API 文档、测试文档、原型映射、数据库说明、审核要求。
- `docs/change-notes/`：功能分支提交 API / 原型映射文档变更片段；`_integration-log.md` 记录哪些 Task 已统一同步到总文档。
- `.cursor/rules/`：Cursor / Codex 执行规则；Claude Code 通过根目录 `CLAUDE.md` 显式导入当前仍有效的规则文件。
- `CLAUDE.md`：Claude Code 项目入口；通过 `@AGENTS.md` 和 `@.cursor/rules/...` 加载共享规则，不维护重复正文。
- `.codegraph/`：CodeGraph 本地索引；不要手工编辑索引数据库。

## 开发规范

### 任务读取

Claude Code 不会自动读取 `.cursor/rules/*.mdc`。本仓库用根目录 `CLAUDE.md` 作为 Claude Code 入口，导入 `AGENTS.md` 与当前仍有效的 `.cursor/rules`；后续规则正文优先维护在 `AGENTS.md` 和对应规则文件中，不要在 `CLAUDE.md` 复制一份长正文。

1. 接口缺口 P 系列任务：先读 `docs/Cursor接口缺口开发任务书_Task索引.md`（执行规则摘要 + Task 行号目录 + 原型文档章节映射），再按索引行号局部读取任务书对应 Task 章节；禁止通读全文。
2. 模力指数 M 系列任务：先读 `docs/Cursor模力指数API替换Aidso开发任务书_Task索引.md`（执行规则摘要 + Task 行号目录 + 必读章节映射），再按索引行号局部读取 `docs/Cursor模力指数API替换Aidso开发任务书.md` 对应 Task；禁止通读全文。
3. 线上整改 O 系列任务：先读 `docs/superpowers/plans/2026-06-30-production-readiness-remediation.md` 的「审计结论摘要」「当前发现分类」「建议执行顺序」和当前 Task（O0–O10）对应章节；若 Task 涉及接口或配置，再局部读取 `docs/API接口文档.md`、`docs/API测试文档.md`、README、`.env.example` 或部署文档对应章节。
4. 按 Task 局部读取相关事实文档：接口缺口任务读 `docs/原型功能_API映射整合精简版.md` 对应章节；模力指数任务按索引读取 API 文档、测试文档、采集生命周期说明、平台端/信源相关原型章节；线上整改任务按 O 系列任务书读取涉及模块的现有代码和文档。
5. 新增/改造接口前读 `docs/API接口文档.md`；写测试前读 `docs/API测试文档.md`。
6. 细则见 `.cursor/rules/cursor-api-gap-tasks.mdc`、`.cursor/rules/cursor-molizhishu-tasks.mdc` 与 `.cursor/rules/cursor-production-readiness-tasks.mdc`。

用户推荐指令格式：`执行 Task P0-1：<简述>`（接口缺口）、`执行 Task M5：Molizhishu Client / Adapter`（模力指数替换）或 `执行 Task O0：生产安全清理与密钥止血`（线上整改）。

### Superpowers 开发技能

凡涉及**代码开发**（新功能、行为变更、重构、修 bug、补测试、迁移），Agent 必须启用 Superpowers 插件 skills，细则见 `.cursor/rules/superpowers-dev-workflow.mdc`。

最低要求：

1. `using-superpowers`：会话开始或接到开发任务后，先 Read 该 skill，再决定后续 skills。
2. `test-driven-development`：写/改实现前，先写失败测试（与任务书「测试先行」一致）。
3. `verification-before-completion`：声称完成前，必须运行验收命令并用输出证明通过。

常见扩展：

| 场景 | Skill |
|------|-------|
| 新功能 / 行为变更 | `brainstorming` |
| 多步骤实施 | `writing-plans` → `executing-plans` |
| bug / 测试失败 | `systematic-debugging` |
| 并行独立子任务 | `dispatching-parallel-agents` |
| 大步骤完成 / 合并前 | `requesting-code-review` |
| 分支收尾 | `finishing-a-development-branch` |

### 文档集成与冲突规避

为降低多分支并行开发时的文档合并冲突，`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 作为总文档管理。

- 功能分支默认不得直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；除非用户明确要求执行文档集成、当前任务本身就是总文档维护，或当前分支是 `main` / 指定文档集成分支。
- 涉及接口、原型映射、错误码、字段口径或页面覆盖关系的功能分支，必须提交对应 Task 的文档变更片段，统一放在 `docs/change-notes/`，文件名使用 `<Task编号>-<short-topic>.md`，例如 `docs/change-notes/M5-molizhishu-client.md`。
- 文档变更片段至少说明：新增 / 修改 / 废弃接口，请求与响应字段变化，错误码变化，原型页面或功能点覆盖项，是否影响 `docs/API测试文档.md`、`docs/采集任务生命周期说明.md`、`.env.example`、README 或部署文档。
- `docs/API测试文档.md`、`docs/采集任务生命周期说明.md`、`.env.example`、README、Docker / 部署说明等非总文档，仍按任务影响范围在功能分支内同步更新。
- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 只在 `main` 集成阶段或指定文档集成分支中，根据已合入代码和各 Task 文档变更片段统一更新；发布前必须完成一次总文档同步提交。
- 总文档同步采用方式 B：集成后只更新 `docs/change-notes/_integration-log.md` 记录已同步 Task、来源片段、同步日期和覆盖的总文档，不反复回写每个 Task 片段。
- 当任务书要求“同步 API 文档 / 原型映射文档”时，功能分支阶段解释为提交文档变更片段；总文档同步由集成阶段完成。

### 后端工程规则

- 采集、分析、报告分阶段解耦。
- 外部 API 和 LLM 调用不得运行在数据库长事务内。
- 数值指标必须由 SQL/Python 确定性计算；LLM 不得生成或修改确定性统计指标。
- 平台失败相互隔离，运行可进入 `partial_success`。
- 第三方采集替换默认新建 `collection_source=molizhishu`，历史 Aidso 数据与迁移只读兼容；新任务不得继续引导使用 Aidso。
- 模力指数测试默认使用 mock，不访问真实接口；真实 token 不得写入仓库、日志、测试 fixture 或文档示例。
- 线上整改任务默认优先处理安全、配置 fail-fast、真实 provider/Agent 闭环和鉴权；不得用测试默认值、Fake LLM、Stub broker 或 mock URL 作为生产兜底。
- `APP_ENV=prod` 的目标口径：`DRAMATIQ_BROKER` 必须为 `redis`；Agent LLM 的 base_url、API key、model 必须显式配置；启用 `collection_source=molizhishu` 前必须显式 `MOLIZHISHU_ENABLED=true` 且 token 可用。
- Run 创建前应校验数据库平台 enabled 与运行时 adapter/credential 配置一致；不要让“平台可选但 adapter 未注册/无凭证”的错误延迟到异步 worker 才暴露。
- 生产镜像不得包含硬编码 JWT、API Key、网页端私有 token、逆向研究脚本或手工联调脚本；此类资产只能放在明确排除出镜像的 manual/scripts 路径，并从环境变量读取凭证。
- 趋势比较必须限定同一 Prompt 集版本。
- 聚合接口避免 N+1；优先复用现有表与分析 JSON，不优先新增大表。
- 真实账号、密码、API Key 只写入 `.env`、Nacos 或服务器密钥管理系统，不写入仓库。

### UTF-8 编码

本仓库文档、源码、配置与命令输出一律以 UTF-8 为默认编码。读取文档或查看运行日志时，必须显式按 UTF-8 处理，避免在中文 Windows 下出现乱码。

- Shell 中读取文本：`Get-Content -Encoding UTF8 <path>`，或 `[System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)`。
- Python 读写文件必须 `encoding="utf-8"`；写入 Markdown、配置、日志文件时同样使用 UTF-8。
- 执行可能输出中文的命令前设置：

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
```

- Git 日志/差异含中文时，在同一 UTF-8 终端会话中执行，或配合 `git -c core.quotepath=false` 查看路径。
- 发现乱码时，先检查读取/输出编码，不要将乱码文本写回仓库。

### 后端虚拟环境

- 本项目后端唯一指定虚拟环境为 `backend/.venv`。
- Codex 执行任何后端 Python、pytest、alembic、uvicorn、dramatiq、pip 相关命令前，必须使用该虚拟环境。
- Windows / PowerShell 中优先使用显式解释器路径，例如 `backend\.venv\Scripts\python.exe -m pytest -v backend/tests`。
- 如果命令需要在 `backend/` 目录下执行，则先切换工作目录到 `backend`，再使用 `.venv\Scripts\python.exe` 或 `.venv\Scripts\alembic.exe`。
- 不要写成裸 `python`、`pip`、`pytest`、`alembic`，除非已经明确激活了 `backend/.venv` 且当前 shell 可验证 `python` 来自该目录。

### 代码审核

当用户要求对 Cursor 完成的代码、本轮开发改动、当前分支差异或未提交改动进行代码审核时，默认按 `docs/代码审核要求.md` 执行，细则见 `.cursor/rules/code-review-workflow.mdc`。

- 默认先读 `docs/代码审核要求.md`，再用 `git status`、`git diff`、按需 `git diff main...HEAD` 确认变更范围。
- 审核重点覆盖规范性、准确性、功能完成度、需求符合度、可维护性、安全性、稳定性、性能与测试完整性；无法确认的结论标注“需要人工确认”。
- 审核任务默认只出审查报告，不自动修改代码、不自动提交、不自动合并，除非用户明确要求进入修复阶段。

### CodeGraph

本项目已配置 CodeGraph MCP（`codegraph_*` 工具），适合结构查询。

- 架构或「X 如何工作」：先 `codegraph_context`，至多一次 `codegraph_explore`。
- 特定调用链：用 `codegraph_trace`，不要用 grep 拼路径。
- 按符号名查找：用 `codegraph_search`，不要先 grep。
- 不要对多个符号循环 `codegraph_node`；用 `codegraph_explore`。
- 查询前若刚改过代码，应先 `codegraph sync`，再调用 MCP 工具（或 CLI：`codegraph query`、`codegraph explore`）。

## 接口规范

- 统一接口前缀：`/api/geo-monitoring`；兼容保留：`/api/v1/geo-monitoring`。
- 普通接口返回 `{ "code": 0, "message": "success", "data": {} }`。
- 分页接口的 `data` 包含 `items`、`total`、`page`、`page_size`。
- 列表接口支持 `page` / `page_size`；多页面复用 `run_id`、`platform_codes`、`start_at` / `end_at`、`keyword`。
- 比率与平均排名用 decimal 字符串；无分母返回 `null`。
- 新增 API 文件须在 `backend/app/geo_monitoring/api/__init__.py` 注册 router。
- 接口入参/出参以 Pydantic schema 表达，错误响应和错误码同步写入 API 文档。
- 新增或改造接口前局部读取 `docs/API接口文档.md` 相关章节；写测试前读取 `docs/API测试文档.md` 约定。
- 每个接口缺口 Task 完成后，功能分支必须按“文档集成与冲突规避”规则提交 API / 原型映射变更片段，并按影响范围同步 `docs/API测试文档.md`；`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由集成阶段统一更新。
- 每个模力指数 M 系列 Task 完成后，功能分支必须按影响范围提交 API / 原型映射变更片段，并同步 `docs/API测试文档.md`、`docs/采集任务生命周期说明.md`、`.env.example`、README 等非总文档；`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由集成阶段统一更新。
- 每个线上整改 O 系列 Task 完成后，功能分支必须按影响范围提交 API / 原型映射变更片段，并同步 `docs/API测试文档.md`、`docs/采集任务生命周期说明.md`、`.env.example`、README、Docker/部署说明或 `.cursor/rules/*` 等非总文档；如果整改改变了 MVP/Mock 口径，必须在对应文档或变更片段中标明“当前实现”和“线上目标”的差异。`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由集成阶段统一更新。

## 数据库规范

- 主数据库为 PostgreSQL；pytest 默认使用 SQLite、Stub broker、mock 平台 HTTP 和 Fake Agent LLM，不连接真实官方 API。
- 数据库连接来自 `DATABASE_URL`；Alembic 从 `app.core.config.settings.DATABASE_URL` 读取连接，不在 `backend/alembic.ini` 硬编码数据库地址。
- ORM 统一使用 SQLAlchemy 2.0 风格；业务模型继承 `app.models.base.BaseModel`，公共字段由基类提供。
- 所有新增表、字段、索引、约束和数据结构变化都必须有 Alembic migration。
- 已有数据的库不要重复执行全量建表 SQL；空库初始化才可使用 `docs/geo-platform_schema.sql`。
- 生产库升级前必须备份数据库和报告目录。
- 发布顺序固定为：先构建镜像，暂停后台任务，执行 `alembic upgrade head`，再启动 worker / scheduler，最后切换 API。
- 应用回滚优先回滚镜像/代码，不自动 downgrade 数据库；只有确认迁移可逆且不会影响数据时才考虑数据库回退。
- 容器访问宿主机中间件时，不要把 `DATABASE_URL` 或 `REDIS_URL` 的 host 写成 `localhost`，优先使用服务器内网 IP 或 `host.docker.internal`。

## 测试命令

后端命令必须使用 `backend/.venv`。Windows / PowerShell 下如命令可能输出中文，先设置 UTF-8 终端变量。

```powershell
# 后端完整测试
backend\.venv\Scripts\python.exe -m pytest -v backend/tests

# 当前接口缺口任务常用范围
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring

# 静默快速回归
backend\.venv\Scripts\python.exe -m pytest backend\tests -q

# Alembic 检查
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql

# API 全量联调脚本（需本地 API 已启动）
backend\.venv\Scripts\python.exe backend\scripts\run_api_full_test.py --base-url http://127.0.0.1:8000
```

如已切换到 `backend/` 目录：

```powershell
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\alembic.exe -c alembic.ini heads
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head --sql
```

前端仅在用户明确要求或改动了 `frontend/` 时验证：

```powershell
cd frontend
npm test
npm run build
```

### Windows 报告存储测试权限说明

在 Windows / Codex 沙箱下，报告相关测试会执行 `os.replace()`、`unlink()` 等文件原子替换和删除操作，普通沙箱可能报 `PermissionError`。

当运行以下范围时：

- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring`
- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports`
- 任何包含报告生成、报告下载、报告存储的测试

Codex 应优先使用工作区内临时目录，并申请提权执行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

执行时使用 `sandbox_permissions=require_escalated`，理由为：“报告存储测试需要在工作区临时目录内执行文件原子替换和删除，普通沙箱在 Windows 下可能拒绝访问。”

测试结束后清理 `.pytest-tmp`；如普通权限清理失败，可在确认路径位于当前 workspace 后提权清理。

## 分支规范

- **任务入口分支守卫：** Agent 接到任何开发任务（代码、测试、迁移、接口文档、部署脚本、前端页面）后，第一步必须执行 `git branch --show-current` 确认当前分支，并按“需求关键词 > 主要修改路径 > 当前 worktree 边界文档”的顺序判断目标分支。若当前分支不是目标分支，必须立即停止本轮任务，不读取大型任务书、不修改文件、不运行实现命令，只回复正确执行分支和 worktree 路径。
- 判断映射：
  - 生产、安全、鉴权、配置、Docker、ready、smoke、部署：`feat/geo-prod-readiness`（`.worktrees/geo-prod-readiness`）。
  - 模力指数、Aidso、采集、provider、callback、polling、regionCode、screenshot、ProviderBatch：`feat/geo-third-party-collector`（`.worktrees/geo-third-party-collector`）。
  - Agent、LLM、AI 生成、分析洞察、LangGraph、prompt、降级：`feat/geo-agent-analysis`（`.worktrees/geo-agent-analysis`）。
  - 数据大盘、竞品分析、信源分析、对话记录、评价标签、趋势、页面聚合：`feat/geo-page-analytics`（`.worktrees/geo-page-analytics`）。
  - 项目、品牌、Prompt、核心词、监测设置、创建向导、草稿、平台元数据：`feat/geo-project-config`（`.worktrees/geo-project-config`）。
  - 报告、PDF、HTML、Markdown、下载、导出、报告存储：`feat/geo-report-export`（`.worktrees/geo-report-export`）。
  - 调度、定时任务、Run 生命周期、取消、重试、队列入队、worker 编排：`feat/geo-scheduler-runflow`（`.worktrees/geo-scheduler-runflow`）。
  - 前端页面、React、Ant Design、路由、前端 API client：`feat/geo-frontend-admin`（`.worktrees/geo-frontend-admin`）。
- 跨模块需求按“主改动”决定执行分支；其他模块只作为协调项记录。高冲突共享文件（`schemas.py`、`models.py`、`docs/API接口文档.md`、`.env.example`、`README.md`）不能单独作为判断依据，必须看修改原因归属。`main` 只用于基线、分支管理和合并，不承接功能开发任务。
- 分支不匹配时回复格式建议：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`
- 当前工作区可能存在用户或其他 Agent 的未提交改动；不要还原、覆盖、格式化或清理与本任务无关的改动。
- 功能分支不得为了满足任务书文档同步要求而直接修改 `docs/API接口文档.md` 或 `docs/原型功能_API映射整合精简版.md`；应提交 `docs/change-notes/` 变更片段，待 `main` 或文档集成分支统一汇总。
- 不主动创建、切换、合并、推送分支，除非用户明确要求。
- 用户要求创建工作分支时，默认使用 `feat/<short-topic>` 前缀；若用户指定分支名或项目已有明确分支策略，则按用户指令执行。
- 常规开发基线默认以 `main` 为主干；审查分支差异时按需使用 `git diff main...HEAD`。
- 不自动提交、不自动合并、不自动推送、不自动创建 PR，除非用户明确要求。
- 禁止使用 `git reset --hard`、`git checkout --`、`git restore` 等会丢弃改动的命令，除非用户明确指定目标且已确认不会影响他人改动。

## 禁止事项

- 禁止把 MVP V2 任务书作为当前接口缺口或模力指数替换开发依据；旧版原型映射文档与 MVP V2 任务书仅作历史参考。
- 禁止一次性通读大型任务书；必须按索引和行号局部读取。
- 禁止使用未指定编码的 `type`、`cat`、`Get-Content` 读取中文文档或日志。
- 禁止将乱码文本写回仓库。
- 禁止使用系统 Python、其他项目虚拟环境或 Conda 环境执行后端命令。
- 禁止在仓库、日志、普通数据库配置字段中保存明文平台密钥、数据库密码、API token。
- 禁止提交硬编码 JWT、Bearer Token、网页端私有协议凭证、真实 API Key 或可还原的密钥材料；发现后先按泄露处理并在整改中要求轮换。
- 禁止生产路径默认回退到 `*.test` URL、`test-*` key、FakeLLMClient、StubBroker 或 mock 平台；这些只能用于自动化测试或显式开发环境。
- 禁止将 `backend/app/test`、手工厂商连通性脚本、逆向研究脚本或测试夹具打入生产镜像。
- 禁止自动测试访问真实模力指数接口；真实联调必须走手动 smoke 脚本并明确费用风险。
- 禁止恢复已移除的内容生产业务域。
- 禁止在数据库事务中调用外部 AI 平台或 LLM。
- 禁止让 LLM 生成或修改确定性统计指标。
- 禁止无测试、无迁移或无法验证的业务变更。
- 禁止在未确认影响前执行 `docker compose down -v`，它会删除报告持久卷。
- 禁止手工编辑 `.codegraph/` 索引数据库。

## 验收标准

每个开发 Task 完成前必须满足：

1. 已按任务索引局部读取当前 Task、对应事实章节、API 文档和测试文档。
2. 代码任务已按 Superpowers 工作流执行：`using-superpowers`、`test-driven-development`、`verification-before-completion`。
3. 已先写失败测试，并确认失败原因对应本次需求；纯文档任务可跳过。
4. 实现范围与任务书一致，不引入无关重构或额外行为。
5. 已运行任务书指定验收命令和必要的回归测试，并在汇报中说明命令与结果。
6. 新增/改造接口的功能分支已提交 `docs/change-notes/` 文档变更片段，并按影响范围同步 `docs/API测试文档.md` 等非总文档；`docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 仅在 `main` 集成阶段或指定文档集成分支统一更新。
7. 数据库结构变化已补 Alembic migration，并通过 `alembic heads`、`alembic upgrade head --sql` 等验证。
8. 线上整改 O 系列任务还必须逐项核对 `docs/superpowers/plans/2026-06-30-production-readiness-remediation.md` 当前 Task 的安全、配置、真实 smoke、文档同步和生产门禁要求；纯文档任务可跳过代码测试，但必须验证文件存在、结构和变更范围。
9. 改动了 `backend/` 等源码且验收通过后，在仓库根目录执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

如无 `.codegraph/` 或 `status` 提示未初始化，先 `codegraph init`，再 `codegraph sync`。索引失败不推翻已通过测试，但须在 Task 汇报中说明。文档-only 或无代码改动可跳过。

上线前最小验收还应覆盖：

1. 仓库与生产镜像不包含硬编码 JWT、API Key、网页端私有 token、手工联调脚本或测试夹具。
2. `APP_ENV=prod` 下缺失真实 Agent LLM 配置、错误使用 `DRAMATIQ_BROKER=stub` 或启用模力指数但缺 token 时应 fail-fast。
3. `GET /api/geo-monitoring/health` 返回成功。
4. `GET /api/geo-monitoring/ready` 确认数据库和 Redis ready，并能脱敏展示关键运行配置状态。
5. 创建项目、品牌、Prompt 集、平台配置；Run 创建前能识别平台 DB enabled 与运行时 adapter/credential 不一致。
6. `POST /api/geo-monitoring/runs` 创建运行；模力指数真实采集需显式 `MOLIZHISHU_ENABLED=true` 并通过手动付费风险确认的 smoke。
7. Worker 日志能看到 `collection`、`analysis`、`report` 队列消费。
8. Agent 分析使用真实 `AGENT_LLM_*`，不回退测试默认值。
9. `POST /api/geo-monitoring/runs/{run_id}/reports` 生成 `pdf`。
10. `GET /api/geo-monitoring/reports/{report_id}/download` 能下载 PDF。

