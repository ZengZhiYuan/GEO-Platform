# AGENTS.md

## 项目定位与规则边界

GEO-Platform 是后端优先的 AI 应用监测平台：按 `Prompt × Platform` 采集回答与引用，完成品牌识别、确定性指标、Agent 洞察，并导出 Markdown / HTML / PDF 报告；作品引用追踪也归属监测域。平台同时覆盖 GEO 生成与分析能力（品牌知识库、生成文章工作台）。当前工作重点是生产安全、真实采集与 Agent 闭环、运行生命周期、报告可靠性和发布验收。

- **事实来源：** 当前代码与自动化测试优先；监测接口契约看 `docs/API接口文档.md`，采集链路看 `docs/采集任务生命周期说明.md`，运行与部署看 README，页面覆盖看 `docs/原型功能_API映射整合精简版.md`；GEO 生成与分析相关规格、计划与功能变更看 `docs/geo-generate/`。
- **增量记录：** 监测侧已合入变化查 `docs/change-notes/` 与 `_integration-log.md`；GEO 生成与分析的功能与行为变更以 `docs/geo-generate/FEATURE_CHANGES.md` 为唯一面向用户记录；spec / plan 只服务于对应仍有效主题，不能覆盖当前实现事实。
- **规则优先级：** 用户当次指令 > `AGENTS.md` 与 `CLAUDE.md` > 当前代码与测试 > 当前文档 > 计划与变更片段 > 历史资料。
- **规则维护：** 全项目开发规范只维护在本文件，专项契约维护在对应当前文档；不要创建与本文件重复的工具专用规则。`CLAUDE.md` 只做加载桥接。
- **历史边界：** 已删除的 MVP、接口缺口、旧映射、旧工作树说明和阶段性设计不得恢复为当前入口；仅在用户明确要求历史审计时通过 Git 局部追溯。

## 任务入口

| 任务 | 必读入口 |
| --- | --- |
| 生产安全、鉴权/租户、配置 fail-fast、镜像、部署、ready、smoke | 当前代码与测试、README、API 文档和采集生命周期；`docs/superpowers/plans/2026-06-30-production-readiness-remediation.md` 仅作为已完成基线记录与历史审计入口 |
| `collection_source=molizhishu`、ProviderBatch、task/subTask、callback、轮询、regionCode、screenshot、停止监测 | 当前代码与测试、API 文档、采集生命周期和最新 change-note；现有链路优先复用，历史 Aidso 只做数据与迁移兼容 |
| 普通接口、分析、调度、报告、页面聚合 | 从当前代码与同模块测试定位，按影响局部读取 API 文档、原型映射、生命周期或操作手册 |
| 作品引用追踪 | 当前代码与 `backend/tests/geo_monitoring/` 专项测试、`docs/geo-monitor/作品引用追踪前端对接接口文档.md`、监测侧 change-note、迁移设计及监测总文档 |
| 品牌知识库、生成文章工作台等 GEO 生成与分析 | `docs/geo-generate/品牌知识库/`、`docs/geo-generate/生成文章工作台/` 等分组目录下对应功能主题的 `SPEC.md` / `PLAN.md`，以及 `docs/geo-generate/FEATURE_CHANGES.md`；再按影响局部读取代码与测试 |
| 代码审核 | 先读 `docs/代码审核要求.md`，再检查工作树与目标差异；默认只报告，不修改 |

新增或改造接口前必须局部读取 API 文档；写测试前先读同模块测试与 fixture。大型计划只读摘要、当前任务和验收段落，不一次性通读。

## 仓库范围

- `backend/app/geo_monitoring/`：监测主域。
- `backend/app/geo_generate/`：GEO 生成与分析主域；允许依赖 `geo_monitoring`；禁止反向依赖。
- 基础设施在 `backend/app/core/`，异步入口在 `backend/app/worker/` 与 `backend/app/scheduler/`。
- 数据库迁移在 `backend/alembic/`，测试在 `backend/tests/`，联调与运维脚本在 `backend/scripts/`。
- `frontend/` 是 React 管理端；后端任务不顺带修改前端，除非用户要求或契约变更必须联动。
- `docs/change-notes/` 用于监测侧功能分支提交接口与原型映射增量；两份总文档由集成阶段统一维护。
- `docs/geo-generate/` 存放 GEO 生成与分析相关文档（品牌知识库、生成文章工作台等）；管理规则见下文「GEO 生成与分析文档」。作品引用追踪当前文档归入监测侧，不得在生成域恢复平行入口。

## 通用工作流

### 工作树与范围

1. 开始前执行 `git branch --show-current` 与 `git status --short`；未指定时在当前分支工作，保护用户和其他 Agent 的未提交改动。
2. `main` 是稳定发布基线，`test` 是集成与验收分支。未经用户明确要求，不创建、切换、合并、提交、推送分支或创建 PR。
3. 用户要求创建工作分支时默认使用 `feat/<short-topic>`，除非用户指定名称或仓库另有明确策略。
4. 只修改完成当前目标所需文件，不做无关重构；跨模块需求按主要改动控制范围。
5. 遵循最小化代码与复用优先原则：先检索并直接复用已有逻辑；无法直接复用时，先评估通过安全、最小的调整或提炼使其可复用，确认语义或风险确实不适合后才新增实现。禁止为同一能力建立平行流程、重复模块、过度抽象或当前需求不需要的扩展，保持职责清晰和单一事实来源。
6. 禁止使用会丢失改动的 `git reset --hard`、`git checkout --`、`git restore`，除非用户明确指定目标并确认影响。

### 代码定位与 CodeGraph

根目录存在 `.codegraph/` 时，理解或定位代码应先用 CodeGraph，再按结果读取必要源码：

- 架构、行为或多个符号：`codegraph explore "<问题或符号>"`。
- 单个符号或文件：`codegraph node <symbol-or-file>`。
- 符号搜索：`codegraph query "<search>"`；调用关系可用 `callers`、`callees` 或 `impact`。
- 若 MCP 工具可用，优先使用等价的 `codegraph_explore` / `codegraph_node`。

没有 `.codegraph/` 时才直接使用 `rg` 和文件读取；不要主动初始化、删除或手工编辑索引。源码刚有变化且需要继续查询时先执行 `codegraph sync`；源码验收通过后执行 `codegraph status`、`codegraph sync`、`codegraph status`。索引失败单独报告，不推翻已通过测试；文档-only 任务跳过。

### 开发方法与验证

- 可自动测试的业务行为变更、新功能和 bug 修复采用 Red-Green TDD：先证明测试因目标行为缺失或 bug 存在而失败，再做最小实现。
- bug、测试失败或异常行为在修改前先收集证据并定位根因；用户只要求诊断时不得自动修复。
- 纯文档、注释、格式化、配置、Docker、CI、依赖锁、生成代码、迁移、运维脚本和已有行为补测可不制造失败测试，但仍须做风险匹配的替代验证。
- 纯重构先确认 characterization 或现有回归测试持续通过。外部可观察行为未采用 TDD 时，最终说明原因。
- 按任务性质选择真正适用的开发 skill；命中后完整读取对应 `SKILL.md`。不得为了形式加载无关 skill。
- 声称完成前必须运行与改动类型和风险匹配的验证，并按实际输出汇报；不得把未执行命令写成已通过。

### UTF-8 与后端运行环境

仓库文本与命令输出统一使用 UTF-8。PowerShell 读取中文文本使用 `Get-Content -Encoding UTF8`，Python 读写显式指定 `encoding="utf-8"`；发现乱码先修正读取/输出编码，不写回乱码。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
```

所有后端 Python、pytest、alembic、uvicorn、dramatiq、pip 命令必须使用 `backend/.venv` 的显式可执行文件；禁止使用系统 Python、其他项目环境或 Conda。

## 核心工程约束

### 后端、生产与安全

- 采集、分析、报告分阶段解耦；外部 API 与 LLM 调用不得位于数据库长事务内；平台失败相互隔离，运行允许 `partial_success`。
- 数值指标由 SQL / Python 确定性计算；LLM 和 provider 品牌字段不得生成、覆盖或修改确定性统计指标。趋势比较必须限定同一 Prompt 集版本。
- 聚合接口避免 N+1，优先复用现有表和分析 JSON；不要为便利无依据新增大表。
- 真实账号、密码、API Key、JWT、网页端私有 token 只进入 `.env`、Nacos 或密钥系统，不得写入仓库、日志、fixture、文档示例或普通数据库配置字段；发现已提交凭证按泄露处理并要求轮换。
- 生产路径不得回退到 `*.test` URL、`test-*` key、Fake LLM、Stub broker 或 mock 平台。生产镜像不得包含测试夹具、逆向研究或手工连通性脚本。
- `APP_ENV=prod` 下 broker 必须为 Redis，Agent LLM 的 base URL / key / model 必须显式配置；启用模力指数必须显式开启并提供有效 token。
- Run 创建前校验数据库平台 enabled 与运行时 adapter / credential 一致；鉴权、租户和回调 token 边界不得因新接口绕过。
- 自动化测试默认使用 SQLite、Stub broker、mock HTTP 和 Fake Agent LLM，不连接真实平台；任何可能付费的真实 smoke 必须由用户显式授权。

### API 与数据库

- 监测侧 API 前缀为 `/api/geo-monitoring`，兼容 `/api/v1/geo-monitoring`；GEO 生成与分析侧 API 前缀为 `/api/geo-generate`；普通响应为 `{ "code": 0, "message": "success", "data": {} }`。
- 分页 `data` 包含 `items`、`total`、`page`、`page_size`；列表复用 `run_id`、`platform_codes`、`start_at` / `end_at`、`keyword` 等既有筛选命名。
- 比率与平均排名使用 decimal 字符串，无分母返回 `null`；入参与出参使用 Pydantic schema，错误码与文档同步。
- 监测侧新增 API 文件必须在 `backend/app/geo_monitoring/api/__init__.py` 注册 router；GEO 生成与分析侧新增 API 在 `backend/app/geo_generate/api/__init__.py` 注册，并由 `backend/app/api/router.py` include。
- ORM 使用 SQLAlchemy 2.0 风格并继承项目基类；数据库结构变化必须提供 Alembic migration。
- `DATABASE_URL` 是数据库连接唯一来源，Alembic 不硬编码地址；全量建表 SQL 仅用于空库。生产升级先备份数据库与报告目录，应用回滚不默认 downgrade 数据库。

### 文档集成

- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 是监测侧总文档。除用户明确要求、任务本身是总文档维护，或当前位于 `test` / 指定文档集成分支外，功能分支不得直接修改。
- 监测侧接口、字段、错误码或页面覆盖变化必须新增 `docs/change-notes/<task-or-topic>.md`，说明契约变化、原型影响、测试，以及生命周期、README、配置和部署影响。
- 生命周期、操作手册、README、`.env.example`、Docker 与部署说明按实际影响在功能分支直接更新。
- `test` 或指定集成分支依据已合入代码与 change-note 同步两份总文档，并只在 `docs/change-notes/_integration-log.md` 记录同步结果。
- GEO 生成与分析（品牌知识库、生成文章工作台等）的规格、计划与功能变更文档统一放在 `docs/geo-generate/`，不写入 `docs/change-notes/`；规则见下文「GEO 生成与分析文档」。作品引用追踪按监测侧文档与 change-note 规则维护。

### GEO 生成与分析文档

品牌知识库、生成文章工作台等 GEO 生成与分析相关文档统一维护在 `docs/geo-generate/`：

- **分组目录：** 按产品能力分组存放，当前为 `品牌知识库/`、`生成文章工作台/`；跨能力共用文档（如 `FEATURE_CHANGES.md`、`API接口文档.md`、`apifox/`、生成域 OSS 主题）保留在 `docs/geo-generate/` 根下。
- **目录命名：** 功能主题目录必须使用 `YYYY-MM-DD-中文功能名` 格式，日期取该功能首次形成规格或实施计划的日期；标准文件统一命名为 `SPEC.md` 和 `PLAN.md`。主题目录放在对应分组目录下（例如 `docs/geo-generate/品牌知识库/YYYY-MM-DD-中文功能名/`）。
- **开发前置：** 新功能开发前，必须在对应分组目录下创建 `YYYY-MM-DD-中文功能名/` 并确认 `SPEC.md`；规格确认后必须在同一目录创建 `PLAN.md`，再开始开发。
- **变更记录：** 存在功能或行为变化时，同步更新 `docs/geo-generate/FEATURE_CHANGES.md`。该文件是面向用户的功能和行为变更的唯一记录；每次功能变更都应至少包含变更摘要、影响范围和验证方式。
- **局部检查：** 每次产生或修改 `docs/geo-generate/` 下文档时，都应执行局部目录检查（分组与主题目录命名、`SPEC.md` / `PLAN.md` 是否齐全、`FEATURE_CHANGES.md` 是否已同步、内部引用是否有效）。

## 最小验证命令

```powershell
# 后端专项或完整回归
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests

# 数据库结构变化
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- 只运行与改动相称的测试；前端仅在改动 `frontend/` 或用户明确要求时运行其实际存在的 test / build 脚本。
- Windows 下报告存储测试使用工作区临时目录，例如 `--basetemp .pytest-tmp`；沙箱阻止原子替换或删除时再按工具规则申请权限。
- 文档-only 改动无需 pytest，但必须检查文件存在、内部引用、标题结构、敏感信息、`git diff --check` 与最终 diff。
- 代码审核按 `docs/代码审核要求.md` 输出中文 findings-first 报告，问题按 P0 / P1 / P2 分级；默认不修改、提交或合并。

## 完成标准

完成前确认：范围与当前事实一致；行为变更有测试或已说明替代验证；迁移、监测侧 change-note / GEO 生成侧 `FEATURE_CHANGES.md` 和受影响文档齐全；生产专项逐项核对对应计划验收；源码改动已同步现有 CodeGraph；`git status` 与 diff 不包含无关改动、敏感信息或乱码。禁止在未确认数据影响前执行 `docker compose down -v`。
