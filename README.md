# GEO-Platform

GEO-Platform 是一个后端优先的 AI 应用监测平台。系统围绕监测项目、品牌、竞品、Prompt 集和 AI 平台配置工作，按 `Prompt x Platform` 发起采集，沉淀 AI 回答、引用源、品牌识别、指标快照、Agent 洞察，并输出 Markdown / HTML / PDF 诊断报告。

平台同时覆盖 GEO 生成与分析能力（`backend/app/geo_generate/`）：品牌知识库（素材解析、向量化、竞品知识）、生成文章工作台（待优化问题、优化分析、信源文章骨架、文章异步生成）。

当前项目已进入生产发布准备与稳定性收口阶段。开发重点包括生产配置与安全门禁、真实采集和 Agent 闭环、运行生命周期、报告可靠性、接口文档同步及上线 smoke；早期 MVP、接口缺口清单和阶段性开发文档已退出当前文档入口。开发重心仍在 `backend/`，`frontend/` 保留 React + Vite + Ant Design 管理端壳层，按具体需求决定是否改动。

- 监测业务 API 前缀：`/api/geo-monitoring`
- 监测兼容 API 前缀：`/api/v1/geo-monitoring`
- GEO 生成与分析 API 前缀：`/api/geo-generate`
- 当前 Alembic head：`geo_monitoring_0063`（`alembic heads` 为唯一 head）
- 默认配置文件：仓库根目录 `.env`
- 报告存储：新报告统一上传 OSS，不再写入本地；`REPORT_STORAGE_DIR`（本地 `./data/reports`，容器内 `/app/backend/data/reports`）仅用于兼容读取历史本地报告

## 当前能力

- 项目管理：项目列表、项目卡片概览、项目切换器、一步创建项目（`POST /projects:setup`）、暂停/恢复监测、删除前关联检查。
- 监测配置：目标品牌、竞品、品牌别名、核心词、Prompt 词库、Prompt 集版本、监测设置、平台端元数据与展示字典。
- AI 生成辅助：优先 Agent LLM 结构化生成品牌词、竞品和监测问题候选，支持按请求开启 `enable_thinking`；失败或未配置时规则兜底，候选结果不自动落库。
- 平台采集：支持豆包、通义千问、腾讯元宝、DeepSeek、Kimi 官方 Adapter，以及 `collection_source=molizhishu` 的模力指数第三方采集（11 个 `molizhishu_*` 平台端、ProviderBatch、回调与轮询兜底）。历史 Aidso 数据只读兼容，新建 Run 不再接受 `collection_source=aidso`。
- 异步运行：创建监测运行时预创建 Observation 事实矩阵（`Run × Prompt × Platform`，冻结 `fact_schema_version`），由 Dramatiq worker 消费 `collection`、`analysis`、`report`、`analytics_cache` 队列；支持轻量进度轮询、普通取消和模力指数采集阶段停止监测，手工触发分析会入队并返回 `queued=true`。确定性页面读取通过 EligibleRunScope 排除未就绪 Run，并只在事实/指标/Prompt 集版本兼容的 cohort 内按项目本地日选择符合条件的 Run；可选独立 Redis 预热近 7/30 天标准页面结果（默认关闭）。
- 分析指标：品牌可见度、提及率、首位率、平均排名、平台表现、Prompt 竞争力、引用来源、竞品表现、趋势快照等确定性指标。
- Agent 分析：运行分析阶段通过 LangGraph + OpenAI-compatible LLM 完成信源类型分类与品牌情感短语提取（失败可降级，不阻塞主 Run），并保留 Agent 执行审计；旧推荐/风险/平台洞察生成任务已下线。
- 页面级聚合：数据大盘、AI 对话记录、竞品分析、信源引用分析、品牌情感等原型页面所需聚合接口。
- 作品引用追踪：作品库存的导入 / 导出 / 批量状态查询与批量 URL 修改、作品引用明细与趋势、引用事件与日汇总投影、受控代理链接验活与周期复查；引用指标采用总引用（不限制 `is_citation`）+ 实际引用（`is_citation=true`，`actual_` 字段）双口径，整组接口由 `WORK_CITATION_TRACKING_ENABLED` 控制，未启用时返回 `40400`。
- 导出与报告：AI 对话记录 CSV / XLSX、信源引用分析 CSV，以及 Markdown / 结构化 HTML / PDF 监测报告生成、HTML 预览、下载和删除；PDF 默认使用 Chromium，失败时可配置 ReportLab fallback。
- 周期报告与报告中心：`competitive_periodic_v2` 竞争订阅周报告按项目周期数据幂等建档并走 OSS 上链，支持强制再生的版本链与项目报告中心分页、周期相交筛选。
- 品牌知识库（`/api/geo-generate`）：目标品牌素材上传与解析（TXT / Markdown / DOCX）、素材与竞品向量化、五视角知识模板的知识项维护（Markdown 整文档 `PUT` 契约 + `ai` / `manual` 不可变版本切换）、AI 归纳、竞品同步与别名生成、图片 / 图片组 / 链接素材管理、品牌形象编辑，以及统一 KB 任务查询。
- 生成文章工作台（`/api/geo-generate`）：待优化问题列表、优化分析（每周批次或手动触发，逐问题落库并生成 LLM 优化理由）、信源文章骨架分析（固定信源白名单（默认 6 平台，仅统计非目标导向问题引用）× 12 种文章类型 → 骨架指南）、文章异步生成（LangGraph Agentic RAG，仅读实时品牌知识库与最新可用骨架，不触网抓取）。
- 定时任务：APScheduler 独立进程按 `geo_schedule` 表控平台行统一触发监测运行、竞品周期报告、事实完整性巡检、失败采集补采、作品引用投影恢复与维护、LLM 失败日志与调度执行日志清理，以及生成域的优化分析与骨架分析批次；静态领域 Job 已下线。

## 技术栈

| 层次 | 当前实现 |
| --- | --- |
| API | FastAPI、Pydantic、统一响应封装、统一异常处理、健康/就绪探针 |
| 数据访问 | SQLAlchemy 2.0、Alembic、PostgreSQL；pytest 默认使用 SQLite |
| 异步任务 | Redis + Dramatiq；测试中使用 stub broker |
| 调度 | APScheduler 独立进程 |
| 采集 | httpx、tenacity、平台 Adapter、API key 池 |
| Agent | LangGraph、OpenAI SDK、DashScope 可选传输；生成域文章生成使用 `langchain-openai` Agentic RAG |
| 报告 | Jinja2、Markdown、结构化 HTML、Chromium/Playwright（HTML->PDF 主路径）、ReportLab（fallback）、OSS 上链（历史本地文件仅兼容读取） |
| 生成与分析 | 外部知识库向量服务、Trafilatura（骨架正文抽取）、python-docx（素材解析）、Playwright（抓取回退） |
| 导出 | CSV；XLSX（openpyxl 生成，xlrd / xlwt 读取兼容） |
| 配置 | pydantic-settings、`.env`、可选 Nacos |
| 前端壳层 | React 18、TypeScript、Vite、Ant Design、React Router、Axios |

## 目录结构

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py                       # FastAPI 应用入口
│   │   ├── api/router.py                 # 全局 API router 与探针
│   │   ├── core/                         # 配置、数据库、响应、异常、日志、ready 检查
│   │   ├── models/                       # ORM 通用基类
│   │   ├── geo_monitoring/               # AI 应用监测业务域
│   │   │   ├── api/                      # 业务接口路由
│   │   │   ├── services/                 # 业务编排与事务边界
│   │   │   ├── repositories/             # 查询与持久化封装
│   │   │   ├── analysis/                 # 指标、品牌、竞品、信源分析
│   │   │   ├── adapters/                 # 官方 / 模力指数 / 历史 Aidso 采集适配器
│   │   │   ├── agents/                   # LangGraph Agent 分析链路
│   │   │   ├── reports/                  # 报告渲染（结构化 HTML/PDF）、OSS 上链与历史文件读取
│   │   │   ├── templates/report/         # md / 结构化 html 报告模板
│   │   │   ├── models.py                 # 监测域 ORM 模型
│   │   │   ├── observation_models.py     # Observation 统一事实模型 ORM
│   │   │   ├── work_citation_schemas.py  # 作品引用追踪 Pydantic 契约
│   │   │   └── schemas.py                # Pydantic 入参与出参
│   │   ├── geo_generate/                 # GEO 生成与分析业务域（允许依赖监测域）
│   │   │   ├── api/                      # 品牌知识库 / 工作台接口路由
│   │   │   ├── services/                 # 素材、知识库、向量化、优化分析、骨架、文章生成
│   │   │   ├── repositories/             # 查询与持久化封装
│   │   │   ├── agents/                   # 生成域 Agent 链路
│   │   │   ├── clients/                  # 外部知识库向量服务客户端
│   │   │   ├── models.py                 # 生成域 ORM 模型
│   │   │   └── schemas/                  # Pydantic 入参与出参
│   │   ├── worker/                       # Dramatiq broker、actor 与进程级 preflight
│   │   │   ├── actors/                   # collection/analysis/report/... 队列 actor
│   │   │   └── preflight/                # 链接验活等启动前门禁
│   │   └── scheduler/                    # APScheduler 入口、表控平台任务与执行日志
│   ├── alembic/                          # 数据库迁移
│   ├── scripts/                          # API 联调、E2E、平台 smoke、回填与评测脚本
│   └── tests/                            # 后端测试（含 geo_monitoring / geo_generate / scheduler / worker）
├── frontend/                             # 管理端壳层
├── docs/                                 # API、生命周期、操作手册、变更片段与设计资料
│   ├── geo-monitor/                      # 监测侧生命周期、操作手册、作品引用追踪、代理手册
│   └── geo-generate/                     # 生成域规格、计划与 FEATURE_CHANGES
├── ops/link-check-proxy/                 # 链接验活受控代理（镜像构建、防火墙与 smoke）
├── scripts/                              # 初始化和迁移辅助脚本
├── Dockerfile                            # 后端运行镜像
├── docker-compose.yml                    # API / worker / scheduler / 代理编排
└── .env.example                          # 本地配置模板
```

## 主要接口模块

监测侧所有业务接口都挂在 `/api/geo-monitoring` 下，并同步保留 `/api/v1/geo-monitoring` 兼容前缀；下表路径均相对 `/api/geo-monitoring`。

| 模块 | 代表接口 |
| --- | --- |
| 探针 | `GET /api/health`、`GET /api/ready`、`GET /api/geo-monitoring/health`、`GET /api/geo-monitoring/ready` |
| 项目 | `GET /projects`、`POST /projects:setup`（一步创建，唯一创建入口）、`POST /projects`（已封闭，返回迁移指引 `40058`）、`GET /projects/overview`、`GET /projects/options`、`PUT /projects/orders`（仅批量更新展示序号 `sort_order`）、`POST /projects/{project_id}/pause`、`/resume`、`GET /projects/{project_id}/delete-check` |
| 监测设置 | `GET/PUT /projects/{project_id}/monitor-setup`（Prompt 与监测配置唯一写入口） |
| 品牌与核心词 | `/projects/{project_id}/brands`、`/brands/{brand_id}/aliases`、`/brand-aliases/{alias_id}`、`/projects/{project_id}/core-keywords`、`/core-keywords/{keyword_id}` |
| Prompt | `/prompt-library`、`/projects/{project_id}/prompt-sets`、`/prompt-sets/{prompt_set_id}`、`/prompt-sets/{prompt_set_id}/prompts`（以上查询接口只读） |
| 平台与字典 | `/platforms`、`/platform-endpoints`、`/prompt-types`、`/source-types`、`/benchmarks`、`/providers/molizhishu/regions` |
| AI 生成 | `/ai/brand-words:generate`、`/ai/competitors:generate`、`/ai/questions:generate`、`/projects/{project_id}/ai/*:generate` |
| 运行与任务 | `/runs`、`/runs/{run_id}`、`/runs/{run_id}/progress`、`/runs/{run_id}/cancel`、`/runs/{run_id}/stop-monitoring`、`/runs/{run_id}/retry-failed`、`POST /runs/{run_id}/backfill-failed-collections`、`/runs/{run_id}/query-tasks` 与 `/tasks`（兼容存根，恒空列表） |
| 回答明细 | `GET /runs/{run_id}/answers`、`GET /answers?answer_ids=`（批量）、`GET /answers/{answer_id}`（12 位 Observation ID） |
| 分析与看板 | `/runs/{run_id}/analyze`、`/runs/{run_id}/analysis`、`/runs/{run_id}/agent-executions`、`/projects/{project_id}/dashboard`、`/dashboard/overview`、`/trends`、`/analysis-filter-options` |
| 页面级聚合 | `/projects/{project_id}/conversation-questions`（含 `/{prompt_id}/answers`、`/{prompt_id}/evaluation-tags`）、`/competitor-analysis`、`/source-analysis`、`/provider-brand-rankings`、`/brand-sentiment/overview`、`/brand-sentiment/phrases` |
| 导出 | `/projects/{project_id}/conversation-questions/export`（`csv` / `xlsx`）、`/projects/{project_id}/source-analysis/export`（`csv`） |
| 调度 | `/projects/{project_id}/schedules`、`/schedules/{schedule_id}`、`/schedules/{schedule_id}/enable`、`/disable`、`/trigger`、`/projects/{project_id}/schedule-execution-logs` |
| 报告 | `POST /runs/{run_id}/reports`、`GET /runs/{run_id}/reports/preview`、`POST /projects/{project_id}/reports/periodic`、`POST /projects/{project_id}/reports/periodic/preview`、`GET /projects/{project_id}/reports`、`GET /reports/{report_id}/download`、`DELETE /reports/{report_id}` |
| 报告模板订阅 | `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` |
| LLM 失败审计 | `GET /llm-call-logs`、`GET /llm-call-logs/{call_id}`、`GET /runs/{run_id}/llm-call-logs` |
| 作品引用追踪 | `/projects/{project_id}/citation-tracking/summary`、`/works`、`/works/{work_id}/citations`、`/trend`、`/works/batch`、`/works/status/batch`、`/works/urls/batch`、`/works/import`、`/works/export`、`/works/{work_id}/projection/retry`（整组受 `WORK_CITATION_TRACKING_ENABLED` 控制） |
| 平台回调（免鉴权） | `POST /provider-callbacks/molizhishu`（按 `X-Callback-Token` 或 `?token=` 校验 `MOLIZHISHU_CALLBACK_TOKEN`） |

接口返回统一使用：

```json
{
  "code": 0,
  "message": "success",
  "data": {}
}
```

分页接口的 `data` 包含 `items`、`total`、`page`、`page_size`。比率与平均排名等 decimal 字段按字符串返回；无分母时返回 `null`。

GEO 生成与分析接口挂在 `/api/geo-generate` 下，整组启用鉴权，路径均相对该前缀且以 `/projects/{project_id}` 开头：

| 模块 | 代表接口 |
| --- | --- |
| 品牌素材 | `POST/GET /projects/{project_id}/brand-kb/materials`、`GET /brand-kb/materials/{material_id}`、`POST /brand-kb/materials/{material_id}/parse`、`DELETE /brand-kb/materials/{material_id}` |
| 品牌知识 | `GET/PUT /projects/{project_id}/brand-kb/knowledge-items`（Markdown 整文档契约）、`POST /brand-kb/ai-summaries`、`GET/PUT /brand-kb/profile` |
| 竞品知识 | `GET/POST /projects/{project_id}/competitors`、`POST /competitors/sync`、`POST /competitors/generate-aliases`、`GET/PUT/DELETE /competitors/{competitor_brand_id}` |
| 图片与链接素材 | `GET/POST /projects/{project_id}/image-groups`、`GET/POST /brand-kb/images`、`POST /brand-kb/images/delete`、`GET/POST /brand-kb/links` |
| KB 任务 | `GET /projects/{project_id}/kb-tasks`、`GET /kb-tasks/{task_id}` |
| 工作台（待优化问题 / 优化分析） | `GET /projects/{project_id}/optimization-issues`、`POST /projects/{project_id}/optimization-analysis-runs` |
| 信源骨架分析 | `POST /projects/{project_id}/skeleton-analysis-runs` |
| 文章 | `GET /projects/{project_id}/articles`、`GET/PUT/DELETE /articles/{article_id}`、`POST /projects/{project_id}/article-config-candidates`、`POST /projects/{project_id}/generate-articles`（批量异步） |

## 本地开发

### 1. 准备环境

后端指定使用 `backend/.venv`。Windows / PowerShell 下建议所有后端命令都显式使用该解释器。

```powershell
# 仓库根目录
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Copy-Item .env.example .env
```

编辑 `.env`，至少确认：

```env
APP_ENV=dev
APP_DEBUG=false
DATABASE_URL=postgresql+psycopg2://<user>:<password>@<server-host>:5432/geo_platform
REDIS_URL=redis://:<password>@<server-host>:6379/0
DRAMATIQ_BROKER=redis
NACOS_ENABLED=false
REPORT_STORAGE_DIR=./data/reports
```

本地开发默认连接外部 PostgreSQL / Redis / Nacos，不要求在 compose 中启动这些中间件。

#### Nacos 配置中心（可选）

`NACOS_ENABLED=true` 时，应用启动会从 `NACOS_CONFIG_DATA_ID`（KEY=VALUE / properties 格式）拉取业务配置作为主源：

- **bootstrap 连接参数**：`NACOS_SERVER_ADDRESSES`（`host:port`，`/nacos` 由 SDK 补齐）、`NACOS_NAMESPACE`、`NACOS_GROUP`、`NACOS_CONFIG_DATA_ID`、`NACOS_USERNAME`、`NACOS_PASSWORD` 只能来自 `.env` / 进程环境变量，**不会从 Nacos 获取**，也**不会被 Nacos 下发的同名键覆盖**。
- **优先级**：Nacos > 进程环境变量 > `.env`。
- **加载时机**：业务配置在启动时由 Settings 缓存；通过进程环境变量 / `.env` 修改需**重启 API、worker 和 scheduler**。启用 Nacos 后支持运行期热更新（watcher 长轮询回调会清理 `get_settings()` 缓存并原子重载 Settings 代理），Nacos 下发变更无需重启。
- **故障行为**：启用后若 Nacos 连不上 / 鉴权失败 / 配置为空，应用启动 **fail-fast**；运行期 `/ready` 同样会把空配置或探测失败判为 `not_ready`。
- **安全**：真实凭据与业务密钥只写本地 `.env`；拉取使用 `no_snapshot=True`，不在本地落盘含密钥的配置快照。
- 禁用：保持 `NACOS_ENABLED=false`，行为与未接入时完全一致。

业务分析配置示例：排名竞争力得分的衰减因子 `RANK_COMPETITIVENESS_DECAY_FACTOR`（指数排名价值 `u(r)=p**(r-1)`，默认 `0.65`，合法范围 `0.5 < p < 1`）即可通过 Nacos properties 下发；`p` 变更后历史运行趋势不再可比，旧开发快照需重新分析。

### 2. 执行迁移

```powershell
cd backend
.\.venv\Scripts\alembic.exe -c alembic.ini heads
.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
```

当前迁移链：

```text
geo_monitoring_0001
  -> geo_monitoring_0002
  -> geo_monitoring_0003
  -> geo_monitoring_0004
  -> geo_monitoring_0005
  -> geo_monitoring_0006
  -> geo_monitoring_0007
  -> geo_monitoring_0008
  -> geo_monitoring_0009
  -> geo_monitoring_0010
  -> geo_monitoring_0011
  -> geo_monitoring_0012
  -> geo_monitoring_0013
  -> geo_monitoring_0014
  -> geo_monitoring_0015
  -> geo_monitoring_0016
  -> geo_monitoring_0017
  -> geo_monitoring_0018
  -> geo_monitoring_0019
  -> geo_monitoring_0020
  -> geo_monitoring_0021
  -> geo_monitoring_0022
  -> geo_monitoring_0023
  -> geo_monitoring_0024
  -> geo_monitoring_0025
  -> geo_monitoring_0026
  -> geo_monitoring_0027
  -> geo_monitoring_0028
  -> geo_monitoring_0029
  -> geo_monitoring_0030
  -> geo_monitoring_0030_covering
  -> geo_monitoring_0031
  -> geo_generate_0001
  -> geo_generate_0002
  -> geo_generate_0003
  -> geo_generate_0004
  -> geo_monitoring_0036
  -> geo_monitoring_0037
  -> geo_generate_0005
  -> geo_monitoring_0038
  -> geo_monitoring_0039
  -> geo_monitoring_0040
  -> geo_generate_0006
  -> geo_monitoring_0041
  -> geo_monitoring_0042
  -> geo_generate_0007
  -> geo_monitoring_0043
  -> geo_monitoring_0044
  -> geo_generate_0008
  -> geo_generate_0009
  -> geo_generate_0010
  -> geo_monitoring_0045
  -> geo_monitoring_0046
  -> geo_monitoring_0047
  -> geo_monitoring_0048
  -> geo_monitoring_0049
  -> geo_monitoring_0050
  -> geo_monitoring_0051
  -> geo_monitoring_0052
  -> geo_monitoring_0053
  -> geo_monitoring_0054
  -> geo_monitoring_0055
  -> geo_monitoring_0056
  -> geo_monitoring_0057
  -> geo_monitoring_0058
  -> geo_monitoring_0059
  -> geo_monitoring_0060
  -> geo_monitoring_0061
  -> geo_monitoring_0062
  -> geo_monitoring_0063 (head)
```

空库和已有数据库都必须通过 Alembic 升级，并以 `alembic heads` 的输出为准。

`scripts/init_geo_monitoring.sql` 是空库一次性建表脚本，转录依据为 head = `geo_monitoring_0055`（2026-08-27），**不包含** 0056～0063，仅用于空库初始化（对非空库执行会重复建对象报错）；执行后仍需 `alembic upgrade head`，不能替代 Alembic 迁移。

### 3. 启动 API

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

访问：

- Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI: `http://127.0.0.1:8000/openapi.json`
- 监测健康检查：`http://127.0.0.1:8000/api/geo-monitoring/health`
- 监测就绪检查：`http://127.0.0.1:8000/api/geo-monitoring/ready`

### 4. 启动 worker

```powershell
cd backend
.\.venv\Scripts\dramatiq.exe app.worker.actors.collection app.worker.actors.analysis app.worker.actors.report app.worker.actors.schedule_tasks `
  -Q collection analysis report maintenance --processes 2 --threads 1
```

worker 消费队列：

- `collection`：执行单个 Observation 采集（每次真实尝试创建新 Attempt），可按平台失败隔离和重试；模力指数走 ProviderBatch 提交与回调/轮询兜底；同时消费 `schedule_tasks` 模块中 `monitor_run` 的 `run_scheduled_monitor` Actor。
- `analysis`：生成确定性指标快照和 Agent 洞察；同时消费 `schedule_tasks` 模块中事实完整性巡检（`run_fact_integrity_audit`）Actor。
- `report`：生成报告文件。
- `maintenance`：LLM 失败日志与调度执行日志清理（`run_llm_failure_log_purge` / `run_schedule_execution_log_purge`），由 `worker-maintenance` 消费。
- `optimization_analysis`：生成文章工作台每周优化分析批次与单项目分析；优化理由 LLM（`GEO_GENERATE_OPTIMIZATION_REASON_ENABLED`）由 `worker-geo-generate` 与骨架分析、文章生成队列一并消费，不新增独立 Worker 进程配置。输入超限、证据不足或两次生成失败会使整个优化分析批次失败。生产启用前必须通过匿名化真实模型评测。
- `skeleton_analysis`：信源文章骨架分析的批次扫描、短 Planner 与 reconciliation；Stage C 组合算法为「快照选 URL → 抓正文 → 上下文预算兜底淘汰 → 两阶段 LLM 结构化合成 `guide_json` / `guide_markdown`」（抓取为 httpx/Trafilatura 正文抽取 → Playwright 回退）。由 `worker-geo-generate` 与优化分析、文章生成队列一并消费；分类/组合 task 由独立 `worker-skeleton-task` 消费 `skeleton_task`（默认 `--processes 2 --threads 1`；threads 必须为 1）。Playwright 并发按进程受 `GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY` 限制。Scheduler 每周日 22:00（Asia/Shanghai）投递批次扫描；周日自动触发的 run 以次日周一为周配置 `weekStart`，其他触发方式取当周周一。批次对每个 active 项目建 run，仅在同项目已有 `pending` / `running` 时跳过；`GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`（默认 7）只决定每次 run 的数据窗口。真实 LLM/网络 smoke 须用户显式授权。
  - **run 级整体分析理由（2026-10-19）**：新版 run（`params.run_analysis_version=1`）父终态后创建唯一 `run_analysis` task（`skeleton_task` 队列，新 Actor `analyze_skeleton_run`），由一次独立无工具 LLM 生成唯一 Markdown `analysis_reason` 存入 run；组合成功时冻结实际输入证据（`guide.analysis_evidence`）。模型输入保留全部骨架、分类与覆盖统计，每组按冻结顺序取一篇证据，仅发送标题、公共链接、引用次数、150 字符引文和 500 字符正文摘录；内部审计字段保留在快照。输入字符预算 `GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS`（默认 30000，run 创建时快照，按最终 system+user 计数）；任务执行时序为「冻结输入快照 → 事务外一次 LLM（temperature=0，transport 与 parse 共享最多 3 次请求）→ fencing 保存理由 → 推送周快照 → 完成 task」。失败只影响汇总 task（父终态与 combo 计数不变），理由已保存后恢复零 LLM；排障看 `geo_skeleton_task`（kind=`run_analysis`）的 `error_summary` 与 LLM 失败日志（source=`geo_generate.skeleton_run_analysis`）。历史 run 不回填、推送行为不变；新版周快照必须等理由就绪才推送。中台请求体只接受 `weekStart` / `writingSnapshot` / 顶层 `analysisReason` 三个字段（2026-10-19 真实联调确认；`generationConfigs` 已移除，见中台主题 SPEC §4）。
- `article_generation`：生成文章工作台单篇异步生成。由 `worker-geo-generate` 与优化分析、骨架分析队列一并消费；执行时读取实时全部有效品牌文本知识与最新可用对应骨架，不触网抓取/websearch；每篇文章独立 `pending → generating → completed/failed`，单篇失败不回滚同批其他文章。agent 检索/生成循环预算由 `GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`（默认 25）限制，Actor 墙钟 `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS`（默认 1800）仅为兜底，两者职责不混用；改 Actor 时限后需重启 worker。真实 LLM smoke 须用户显式授权。

本地联调可使用上面的 all-in-one worker；生产建议按队列拆分 worker，避免采集队列积压时阻塞分析或报告任务：

```powershell
# 采集 worker：外部平台调用、模力指数 ProviderBatch 提交与轮询
.\.venv\Scripts\dramatiq.exe app.worker.actors.collection `
  -Q collection --processes 4 --threads 2

# 分析 worker：确定性指标与 Agent LLM 洞察
.\.venv\Scripts\dramatiq.exe app.worker.actors.analysis `
  -Q analysis --processes 1 --threads 1

# 报告 worker：异步报告生成/清理任务
.\.venv\Scripts\dramatiq.exe app.worker.actors.report `
  -Q report --processes 1 --threads 1

# GEO 生成域合并 worker：优化分析 + 骨架 Planner/reconciliation + 文章生成
.\.venv\Scripts\dramatiq.exe app.worker.actors.optimization_analysis `
  app.worker.actors.skeleton_analysis `
  app.worker.actors.article_generation `
  -Q optimization_analysis skeleton_analysis article_generation --processes 1 --threads 1

# 骨架分类/组合 task worker：只消费 skeleton_task；threads 必须为 1
.\.venv\Scripts\dramatiq.exe app.worker.actors.skeleton_analysis `
  -Q skeleton_task --processes 2 --threads 1

# maintenance worker：LLM 失败日志与调度执行日志清理（schedule_tasks 模块）
.\.venv\Scripts\dramatiq.exe app.worker.actors.schedule_tasks `
  -Q maintenance --processes 1 --threads 1
```

推荐的生产环境变量：

```env
COLLECTION_WORKER_PROCESSES=4
COLLECTION_WORKER_THREADS=2
ANALYSIS_WORKER_PROCESSES=1
ANALYSIS_WORKER_THREADS=1
REPORT_WORKER_PROCESSES=1
REPORT_WORKER_THREADS=1
GEO_GENERATE_WORKER_PROCESSES=1
GEO_GENERATE_WORKER_THREADS=1
GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES=2
GEO_GENERATE_SKELETON_TASK_WORKER_THREADS=1
MAINTENANCE_WORKER_PROCESSES=1
MAINTENANCE_WORKER_THREADS=1
```

### 5. 启动 scheduler

调度进程要求 `.env` 中 `SCHEDULER_ENABLED=true`。

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.scheduler.main
```

scheduler 会按 `SCHEDULER_POLL_SECONDS` 周期同步数据库中启用的 cron 调度，并触发监测运行；被触发的执行日志清理等维护任务由 `worker-maintenance` 消费 `maintenance` 队列。

## 采集运行示例

创建普通运行：

```http
POST /api/geo-monitoring/runs
Content-Type: application/json

{
  "project_id": 1
}
```

指定模力指数第三方采集（需 `.env` 中 `MOLIZHISHU_ENABLED=true` 且配置 `MOLIZHISHU_API_TOKEN`）：

```http
POST /api/geo-monitoring/runs
Content-Type: application/json

{
  "project_id": 1,
  "collection_source": "molizhishu",
  "platform_codes": ["molizhishu_doubao_web", "molizhishu_kimi_web"],
  "provider_mode_by_platform": {
    "molizhishu_doubao_web": "search",
    "molizhishu_kimi_web": "standard"
  },
  "provider_screenshot": 0,
  "region_code": "110000"
}
```

区域编码可选，列表见 `GET /api/geo-monitoring/providers/molizhishu/regions`。`collection_source=aidso` 与 `aidso_thinking_enabled_by_platform` 在新建请求中返回 `422`（历史 Run 详情仍可读取）。

查询轻量采集进度、取消运行、重试失败任务：

```http
GET /api/geo-monitoring/runs/{run_id}/progress
POST /api/geo-monitoring/runs/{run_id}/cancel
POST /api/geo-monitoring/runs/{run_id}/retry-failed
```

采集阶段的模力指数运行可停止监测：

```http
POST /api/geo-monitoring/runs/{run_id}/stop-monitoring
```

`stop-monitoring` 仅适用于 `collection_source=molizhishu` 且仍在采集中的运行。调用后会取消并软删除该运行及关联业务数据、阻断分析和报告，并在本地事务提交后异步请求第三方停止任务；已分配的第三方子任务仍可能完成并计费。普通 `cancel` 不执行上述软删除语义。

触发 Agent 分析：

```http
POST /api/geo-monitoring/runs/{run_id}/analyze
```

该接口会校验 `AGENT_LLM_*` 后投递到 `analysis` 队列，返回 `queued=true`；调用方应轮询 `GET /api/geo-monitoring/runs/{run_id}` 或 `GET /api/geo-monitoring/runs/{run_id}/analysis`，等待 `analysis_status=completed` 后再展示洞察或生成报告。

## 报告生成与下载

生成单一格式：

```http
POST /api/geo-monitoring/runs/{run_id}/reports
Content-Type: application/json

{
  "formats": ["pdf"]
}
```

一次生成多种格式：

```json
{
  "formats": ["md", "html", "pdf"]
}
```

下载报告：

```http
GET /api/geo-monitoring/reports/{report_id}/download
```

`POST /runs/{run_id}/reports` 只创建 `report_type=single_run` 报告记录并投递到 `report` 队列，返回的报告通常为 `pending`；调用方应轮询 `GET /api/geo-monitoring/reports/{report_id}` 或 `GET /api/geo-monitoring/runs/{run_id}/reports`，等待 `status=completed`（表示 OSS 业务确认成功）。所有新报告统一 **OSS-only**：渲染后经 OSS 登录 / 上传 / 业务确认三步上链，`geo_report` 只保存 `oss_id`，不保存 URL、token、上传批次 ID 或凭证，也不再写入 `REPORT_STORAGE_DIR` 本地文件（历史本地报告仍保留原下载能力）。

预览结构化 HTML 报告（无需落盘，复用同一份 `ReportDocument`，返回 `text/html; charset=utf-8`，可用浏览器直接打开）：

```http
GET /api/geo-monitoring/runs/{run_id}/reports/preview
```

> **报告渲染说明：** `md` / `html` / `pdf` 三种格式共用同一份结构化 `ReportDocument`。`html` 导出与 `preview` 接口输出同一份结构化 HTML；`pdf` 默认经 Chromium/Playwright 将该 HTML 打印为 PDF，Chromium 不可用时按 `REPORT_PDF_ENABLE_FALLBACK` 回退 ReportLab 结构化 PDF。PDF 引擎由 `REPORT_PDF_ENGINE`（`chromium` 默认 / `reportlab`）、`REPORT_CHROMIUM_EXECUTABLE_PATH`、`REPORT_PDF_RENDER_TIMEOUT_MS` 控制，预览接口由 `REPORT_PREVIEW_ENABLED` 开关。HTML 模板不引用外部 CDN / 远程字体 / 远程 JS，动态文本全部 HTML 转义。Chromium 使用 Playwright 同步 API，必须由 `worker-report` 消费 `report` 队列执行；**报告 worker 线程数建议保持 1**（`REPORT_WORKER_THREADS=1`），需要更高吞吐请增加进程数而非线程数。

### 周期报告与报告中心

竞争订阅周批次由统一调度表 `geo_schedule` 平台行 `competitive_subscription.weekly` 表控（cron `0 7 * * mon`、时区 `Asia/Shanghai`，二期模板仅支持 weekly）。触发时按**计划触发时刻**（而非实际 Handler 开始时间）计算上一个自然周（左闭右开）并投递 **周期批次 Actor**；批次 Actor 扫描 `status=active` 且未软删除的项目，按页面 `daily_latest` scope 检查周期数据，无数据时记录 `skipped/no_data` 不建档，有数据时幂等建档（逻辑版本键 `project_id+report_type+period_start+period_end+template_code+generation_no`，`format` 不参与，版本序号跨格式连续）并投递 **单报告 Actor** 渲染产物并走 OSS-only 上链。周期报告 `run_id=NULL`：新生成的 `competitive_periodic_v2` 周报 `format=html`（自包含 HTML，第 1.2 节交互趋势图与筛选联动的总体对比由报告内脚本切换后端预计算数据，不引用外部资源），历史 `format=pdf` 报告保持合法、可查询、可下载、可重试，不重命名也不批量转换；确定性指标按选中 Run 集合重算（与 dashboard 同口径），不可加总洞察取 anchor Run。

> **报告 LLM 信源优化分析：** `competitive_periodic_v2` 报告第 3 章「指标分析（优化哪个信源）」
> 由 `worker-report` 在报告生成阶段同步执行一次问题规划，再逐信源生成建议（API 与 Scheduler 不等待）。
> LLM 输入只来自监测域：第 1 章确定性指标、`geo_tracked_work` 与作品引用事实的确定性聚合；
> `source_key` 固定为 `TrackedWork.normalized_domain`，输出必须通过候选边界校验。
> 无已发布作品引用事实时不调用 LLM，第 3 章显示「缺少已发布作品引用事实，无法形成信源优化分析」；
> LLM 未配置/超时/解析或校验失败时报告进入 `failed`，不交付缺失第 3 章的产物。
> `problem` 与 `how_to_optimize` 各自点名对应信源；平台不在允许列表或信源未点名时，
> 每个问题共用一次定向修正机会，修正后仍执行全部质量校验。最终业务校验失败在
> `LLM_FAILURE_LOG_ENABLED=true` 时写入既有失败审计，包含报告关联与实际参与校验的建议正文。
> 输入与成功结果先落 `geo_report` 审计列（`report_llm_input_snapshot` /
> `report_llm_input_hash` / `report_llm_schema_version` / `report_llm_result_json` /
> `report_llm_model` / `report_llm_generated_at`）；重试保留已通过校验的建议，仅补未完成项；
> 渲染/OSS 重试复用已完成结果，不重复调用 LLM。
> 生产启用前需确认 `AGENT_LLM_BASE_URL` / `AGENT_LLM_API_KEY` / `AGENT_LLM_MODEL` 显式配置、
> `REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED=true`、超时/重试（默认 90s / 2 次）、
> `geo_llm_call_log` 失败审计表与 `worker-report` 的网络可达性。

> **周报自动复盘总结：** 新建二期周报在目录下方、原第 1 章之前展示「工作说明」「大模型变化情况」「下周工作重点」三组分点总结文字；不新增第 4～6 章或额外目录项，三组总结不使用表格，原第 1～3 章保持不变。无需人工提交材料或开启 `WEEKLY_OPERATIONS_CONFIRM_*`：系统从当前项目的监测事实、回答样例、追踪作品及引用数据自动取数，再调用既有 `AGENT_LLM_*` 配置的模型归纳。指标与百分点差由服务端确定性计算。作品按真实发布时间统计「本周已登记追踪作品」，不等同于完整发布量或自有投放量；缺发布时间的作品单独说明。报告受理时冻结自动来源和基准范围；排队期间新增或修改的数据通过强制再生（fresh）进入新版本。旧报告不自动回填；预览同源取数但无写入、不调用 LLM。归纳超时或校验失败时自动将事实和建议转为分点文字；旧版已冻结 sections 也能只读适配新布局。既有 `GET/POST /api/geo-monitoring/projects/{project_id}/reports/weekly-inputs` 保留兼容；已有材料仍可使用，POST 确认开关及白名单仅控制该兼容入口。

> **工作说明结论与证据：** 围绕最多三个重点平台/意图，将业务判断、关键数据和简短解释放在同一段；每项保留一个关键指标的本期值及不同基准的变化，不逐项罗列全部指标。走势相反时明确表述分化，不可比或缺分母时不作方向判断。程序填入数值和方向，LLM 结合关联回答短摘解释场景与推荐的关系；不推断投放因果。发布登记、引用效果分别压缩为概况和关键计数，部分引用覆盖及水位继续保留。无模型或旧快照也使用精简事实摘要。

> **Top3率与发布意义：** 工作说明正文的重点结论与指标数据只使用非品牌核心词，命中目标品牌名/别名的核心词及未归类事实不进入工作说明；模型选择品牌词事实键会被拒绝。工作说明末尾新增「Top3率（以上周数据为基准）」子模块，按非品牌核心词展示各平台 Top3 提及率的上期→本期变化；上周不可比时只展示本期值并标注。发布登记之后增加一至两句发布意义，说明本周文章旨在解决什么问题、补强哪些内容或希望改善哪些指标，只写目标，不写成已实现效果。

> **大模型变化情况与下周工作重点：** 大模型变化情况不再逐平台/核心词展示提及率和 Top3 明细，改为「各平台引用来源占比变化」「核心词引用内容侧重变化」「发布内容补强方向」三个子模块；来源占比、方向与差值由服务端确定性渲染，引用内容侧重只依据去链接、去重后的引用标题/站点/来源类型归纳。下周工作重点按平台给出一至两条文章内容问题和对应的一至两条内容与营销策略，不再标注品牌方、优化团队、监测团队等责任方；模块降级时回退到确定性建议的交付物与复测指标。

> **回答元素提示：** 工作说明会自动分析冻结范围内的完整回答文本及有效引用，重点提示百度地图来源引用、POI/地点信息或卡片相关表述，以及路线、距离、票务等线索，摘要最多合并展示两项重点提示。普通地图引用不等于实际展示 POI 卡片；只有紧邻上期可比且同问题覆盖满足时才称「本期新观察到」，否则仅说明本期可见或延续出现。提示限于本次监测范围，不推断平台上线、内部检索机制或因果；冻结事实与受限短摘按模块职责提供给 LLM 做解释，无需人工补充。

> **三部分独立生成与领导版文案：** 工作说明、大模型变化情况、下周工作重点各使用独立 Prompt、输出结构和事实范围，并发发起三个 LLM 请求，互不读取其它部分的生成文字。单部分失败仅该部分降级，成功结果保留；同一版本的失败重试复用已有结果，fresh 再生才重新归纳。三部分的结构化模型输入时间和最终显示时间统一为上海时间；数据库及 API 继续使用既有 UTC 契约。可见文字使用提及率、平均排名等中文业务名称，不直接展示内部字段名。无需新增配置，仍使用 `AGENT_LLM_*` 的超时和有限重试策略。

项目报告中心（分页、租户隔离、周期相交筛选）：

```http
GET /api/geo-monitoring/projects/{project_id}/reports?report_type=weekly&status=completed&start_at=...&end_at=...&page=1&page_size=20
```

传入 `start_at` / `end_at` 任一时间边界时只返回周期报告，并按 `period_end > start_at 且 period_start < end_at` 相交筛选。报告项新增 `run_id`（可空）、`report_type`、`period_start`、`period_end`、`oss_id`、`relative_storage_path`（可空）字段。

> **下载边界：** 历史本地报告（有 `relative_storage_path`）继续可下载；新 OSS-only 报告本期不实现 OSS 下载，调用 `GET /reports/{report_id}/download` 返回业务错误 `40922`「OSS 报告下载暂未支持」，不返回 500 或伪造文件。删除与过期清理只软删除数据库记录，不删除 OSS 对象。

> **OSS 配置与 fail-fast：** 报告侧与生成域共用同一套 `OSS_*`（`OSS_BASE_URL`、`OSS_CLIENT_ID`、`OSS_USERNAME`、`OSS_PASSWORD`、`OSS_RSA_PUBLIC_KEY`，可选 `OSS_TENANT_ID` 默认 `000000`，以及连接 / 读取超时与 token 安全窗口；见 `.env.example`），并共用同一进程级 `OSSClient`（含 token 缓存）。登录时按联调 Postman 同口径运行时 AES/RSA 加密，不必再预置 `OSS_LOGIN_ENCRYPTED_BODY` / `OSS_LOGIN_ENCRYPT_KEY`。token 按 `expire_in` 在进程内缓存并预留安全窗口，401 自动刷新；网络 / 5xx 最多重试 3 次，其它 4xx 与业务 `code != 200` 不重试。生产 `APP_ENV=prod` 缺失必填 OSS 配置时启动 **fail-fast**。日志不记录账号密码、token、Authorization 或完整外部响应。

## 后端部署、发布与回滚

`docker-compose.yml` 编排后端 API、Dramatiq worker、APScheduler scheduler 与链接验活受控代理 `link-check-proxy`（含四个固定端点网络与 deadline 签名 Docker secret），不启动 PostgreSQL、Redis、Nacos。生产建议将 Dramatiq worker 拆分为 `worker-collection`、`worker-work-tracking`、`worker-work-link-check`、`worker-analysis`、`worker-report`、`worker-analytics-cache`、`worker-geo-generate`、`worker-skeleton-task`、`worker-maintenance` 等服务；如部署文件尚未拆分，可继续使用 all-in-one `worker` 服务临时过渡（作品链接检查、analytics cache / GEO 生成队列仍建议单独进程）。所有后端服务启用 Docker `init: true`，由容器 init 进程回收 Playwright/Chromium 等短生命周期子进程，避免业务进程承担 PID 1 reaper 职责。连接信息从根目录 `.env` 读取；现有 `REDIS_URL` 仅服务 Dramatiq / 凭证池，analytics 预热使用独立的 `ANALYTICS_CACHE_REDIS_*`。`worker-geo-generate` 复用同一 Playwright 基础镜像并消费 `optimization_analysis`、`skeleton_analysis` 与 `article_generation`；`worker-skeleton-task` 只消费 `skeleton_task`；`worker-maintenance` 只消费 `maintenance` 队列（LLM 失败日志 / 调度执行日志清理）。发布环境必须用出站网络策略禁止 RFC1918、loopback、link-local 和云元数据地址，作为抓取 SSRF 防护的运维补充。

**Playwright 本地基础镜像：** 无 Registry 环境必须先在实际 Docker 构建节点准备 `geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1`。该低频基础镜像固化 Playwright、Chromium Headless Shell、系统 Chromium 依赖、中文字体、`gosu` 和 `appuser`；日常业务构建不再访问 Playwright CDN。Jenkins 构建前会检查该镜像，缺失时明确失败，不自动下载或回退。首次构建、仓库外备份、恢复和升级步骤见 [Playwright 本地基础镜像运维手册](./docs/geo-monitor/Playwright本地基础镜像运维手册.md)。

**发布前：** 备份数据库和报告目录；确认 `.env` 中 `APP_ENV=prod`、`DRAMATIQ_BROKER=redis`、Agent LLM 与需启用的平台开关已显式配置（未启用的官方平台保持 `*_ENABLED=false`；Nacos 不可用时设 `NACOS_ENABLED=false` 使用本地 `.env` 兜底）。生产还必须显式配置 `OSS_BASE_URL` 与 `OSS_CLIENT_ID` / `USERNAME` / `PASSWORD` / `RSA_PUBLIC_KEY`（`OSS_TENANT_ID` 默认 `000000`），否则新报告上链与生成域素材/图片 OSS 确认删除均无法工作，应用启动 fail-fast。

### Jenkins 生产发布的 Tag 版本对齐

生产镜像、服务器部署目录中的 `docker-compose.yml`、迁移脚本必须来自同一个发布 Tag。不得用选定 Tag 构建镜像，却在服务器上保留较早的 `test`、`main` 或手工修改后的工作树；否则新镜像要求重启的服务可能不在旧 Compose 中，发布会在 `docker compose stop` 阶段失败。

`Jenkinsfile.prod` 的远端 `REMOTE_DEPLOY` 脚本会在执行 `docker compose config --quiet` 前完成以下动作：校验 `${SELECTED_TAG}` 格式、确认部署目录是 Git 工作树且没有已跟踪文件的未提交修改、从 Gitee 获取该 Tag、以 detached HEAD 检出该 Tag，并比较 `HEAD` 与 `${SELECTED_TAG}^{commit}`。禁止在生产目录使用 `git clean`；`.env`、报告目录和其他运维文件不应被发布流程删除。

生产流水线会自动完成上述对齐。仅在直接登录服务器排障或需要预先验证时，由服务器管理员手工执行同样的操作（将 Tag 替换为 Jenkins 本次选择的值）：

```bash
cd /home/admin/project/GEO-Platform
TAG='v1.0.5-prod.2026081101'

# 此命令必须无输出；有输出时先处理已跟踪文件的人工改动，不能直接覆盖。
git status --porcelain --untracked-files=no
git fetch --no-tags origin "refs/tags/${TAG}:refs/tags/${TAG}"
git checkout --detach "refs/tags/${TAG}"
test "$(git rev-parse HEAD)" = "$(git rev-parse "${TAG}^{commit}")"
git rev-parse --short HEAD
docker compose config --quiet
```

远端 SSH 登录用户必须具备 Gitee `origin` 的只读取 Tag 权限（SSH deploy key 或受控 token）；Jenkins 用于登录服务器的 SSH 凭证并不会自动授予 Gitee 访问权限。Tag 校验或 Gitee 拉取失败时应立即终止发布，不能回退到 `origin/test`。

**发布顺序（固定）：** 构建镜像 → 暂停 worker/scheduler → 执行迁移 → 启动拆分 worker/scheduler，最后切换 API。先 worker-geo-generate 与 worker-skeleton-task，再 Scheduler，最后切 API 流量。

```bash
cd /opt/geo-platform
git pull origin main

docker compose config --quiet
docker image inspect "${GEO_PLAYWRIGHT_BASE_IMAGE:-geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1}" >/dev/null
docker compose build api

docker compose stop worker-collection worker-work-tracking worker-work-link-check worker-analysis worker-report worker-analytics-cache worker-geo-generate worker-skeleton-task worker-maintenance scheduler
docker compose run --rm api python -m alembic -c backend/alembic.ini upgrade head

docker compose up -d worker-collection worker-work-tracking worker-work-link-check worker-analysis worker-report worker-analytics-cache worker-geo-generate worker-skeleton-task worker-maintenance scheduler
docker compose up -d api
docker compose ps
```

若部署文件仍使用旧的 all-in-one `worker` 服务，发布命令中的 `worker-collection worker-work-tracking worker-analysis worker-report` 临时替换为 `worker`；生产新部署建议采用拆分服务名。`worker-work-tracking` 默认 2 进程/4 线程，只消费 `work_tracking` 投影队列；`worker-work-link-check` 默认 1 进程/4 线程，只消费独立 `work_link_check` 队列（外部 HTTP 延迟与每域限流不占用投影 Worker 执行线程；投影队列不消费 URL 检查 Actor，独立队列不消费投影 Actor）；`worker-analytics-cache` / `worker-geo-generate` 默认 `--processes 1 --threads 1`，避免与 analysis worker 争抢；`worker-skeleton-task` 默认 `--processes 2 --threads 1`，骨架吞吐优先加进程/副本，不提高单进程 Playwright 并发；`worker-maintenance` 默认 `--processes 1 --threads 1`，只消费 `maintenance` 队列。

### 统一调度切换（0052→0055，一次性停机升级）

**主口径（本分支终态）：** 统一调度表迁移链 0052→0055 线性，该链路完成时的 head 为 `geo_monitoring_0055`（当前 head 为 `geo_monitoring_0063`）：0052 expand（含首次回填与 7 个关键部分索引，在旧物理表名上建立）→ 0053 最终约束（在线校验/补建缺失索引，删旧索引与监测域外键）→ 0054 物理改名 `geo_schedule` / `geo_schedule_execution_log`（反向只做反向命名）→ 0055 删除旧兼容列（无索引操作；upgrade 自带数据审计校验，不一致整体回滚）。本分支发布物只映射最终物理表名 `geo_schedule*`，**不包含**映射旧表名 `geo_monitor_schedule*` 的 Release A 中间发布物（无兼容视图/双写），因此不能停在第 0052/0053 中间态后发布本分支应用——0054 改名后旧实例会立即丢表。正确发布方式是**短停机窗口一次性升级**（与上方「发布命令」一致）：`docker compose stop` 全部后端 → `alembic upgrade head` 顺序执行整条链到当前 head → 启动新服务。以下步骤只在「从旧应用分两批过渡且持有单独构建的 Release A 发布物」时按序执行：

1. **备份：** 导出当前固定任务与 Nacos 调度配置摘要，完成数据库备份；
2. **expand 迁移：** 仅两批过渡场景，在旧物理表名上停到 `geo_monitoring_0052`（含首次回填），Release A 期间执行**显式停点**而非 `upgrade head`（后者直达 0055 物理改名）：

   ```bash
   docker compose run --rm api python -m alembic -c backend/alembic.ini upgrade geo_monitoring_0052
   ```

3. **滚动发布 API / Worker：** 发布**单独构建的**映射旧物理表名、支持 fallback 与双写的新应用（本分支终态不含该发布物，需另行构建）；旧 API INSERT 不提供新列仍可成功，因此 API 实例可滚动发布；
4. **重复回填：** 确认全部 API 实例已升级后，再次执行幂等回填覆盖滚动窗口内的旧写入（`create-missing` 模式可重复执行且结果一致）：

   ```powershell
   backend\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings
   ```

5. **停旧 Scheduler 并等待回调：** `docker compose stop scheduler`，等待旧 Scheduler 投递的采集回调全部退出；
6. **迁移旧触发配置：** 把当前 Settings/Nacos 的旧触发配置（interval/cron/timezone/enabled）写入平台调度行，Interval 以迁移生效时刻重锚：

   ```powershell
   backend\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode migrate-legacy
   ```

   > 旧触发 Settings 键已随 0055 删除：从已含 0055 的分支部署时 `--mode migrate-legacy` 返回非零并输出「Release A 已完成」，平台行直接由 `create-missing` 以静态默认值初始化；`migrate-legacy` 仅用于从 Release A 旧应用过渡。

7. **启动新 Scheduler 与 maintenance Worker：** `docker compose up -d scheduler worker-maintenance`（新 Scheduler 只做 bootstrap 同步，静态领域 Job 已随改造下线；`worker-maintenance` 消费 `maintenance` 队列执行 LLM 失败日志与调度执行日志清理）；
8. **核对十个平台 code 与启用 Job：** 确认十个稳定 code 均为 enabled 且已注册对应 Job——`optimization_analysis.weekly`、`skeleton_analysis.daily`、`competitive_subscription.weekly`、`skeleton.reconciliation`、`monitoring.fact_integrity_audit`、`monitoring.failed_collection_backfill`、`system.llm_failure_log_purge`、`system.schedule_execution_log_purge`、`work_citation.projection_recovery`、`work_citation.daily_maintenance`——并核对项目调度、执行日志、指纹、Trigger、`next_run_at`、Actor 队列消费者与 `sync_error_*`；
9. **初始化失败采集自动补采平台行并核对幂等：** 执行 `create-missing` 插入缺失的 `monitoring.failed_collection_backfill` 行（cron `0 8 * * *`、时区 `Asia/Shanghai`、`enabled=true`），**再次执行同一命令**确认输出 JSON 中 `created=0`（幂等，不覆盖存量配置）；核对新行 `next_run_at` 为下一个 Asia/Shanghai 08:00、`sync_error_*` 为空，并确认 `worker-maintenance`（消费 `maintenance` 队列执行扫描 Actor）与 `worker-collection`（消费 `collection` 队列执行补录 Actor）在线：

   ```bash
   docker compose exec scheduler python -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing
   ```

10. **观察窗口：** 至少覆盖 60 秒、900 秒和一个每日任务的完整触发周期。

> **旧 Scheduler 回滚闸门：** 若必须恢复旧 Scheduler，须先强制执行 `--mode legacy-rollback`（全部平台行置为 `enabled=false`、清空 `next_run_at`，不删除调度与执行历史）并确认启用集合只剩项目 `monitor_run`，否则旧同步器会误注册平台任务：
>
> ```powershell
> backend\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode legacy-rollback
> ```
>
> 库已执行 0054 物理改名（表名 `geo_schedule*`）后，旧应用读不到 `geo_monitor_schedule*`，回滚须先执行反向改名 downgrade 回到 0052 态，再按上一步 `legacy-rollback`：
>
> ```bash
> docker compose run --rm api python -m alembic -c backend/alembic.ini downgrade geo_monitoring_0052
> ```

「平台任务开始表控」与「静态注册停止」必须在同一 Scheduler 切换窗口完成，不能让同一业务任务被两套 Job 同时触发。Release B（contract 改名与清理）在短维护窗口停止写入后执行 0053/0054/0055，发布只映射新物理表名的 contract 应用；若失败可执行已演练的反向改名 revision（`alembic downgrade geo_monitoring_0052`）回到 Release A 态，通用列与发布期间数据全部保留。部署后 `alembic heads` 必须为单一 head；本次统一调度切换完成时的 head 为 `geo_monitoring_0055`，当前 head 为 `geo_monitoring_0063`。`scripts/init_geo_monitoring.sql` 的转录依据同样是 0055，0056～0063 仍需通过 Alembic 升级。

**数据库连接预算：** 每个投影 Worker 进程的数据库连接池常驻容量不得低于 4 个执行线程，并至少保留 1 个短时溢出连接用于状态回写/恢复（即每投影进程 `pool_size + max_overflow ≥ 5`）；Scheduler、API 和 link-check 进程按各自峰值单独核算。部署前必须验证「所有 API / worker / scheduler 副本的 `pool_size + max_overflow` 总和 + 运维保留连接」不超过 PostgreSQL `max_connections`（`SHOW max_connections;`），并监控连接获取等待，避免把 Worker 线程并行度转换成数据库连接排队。Worker 进程数和线程数属于 Compose 进程启动参数，不承诺通过 Nacos 热更新。

### 每日最新 Run 指标与独立 analytics cache

契约与发布细节见 [docs/change-notes/daily-latest-period-analytics-cache.md](./docs/change-notes/daily-latest-period-analytics-cache.md)。运维要点：

| 步骤 | 命令 / 动作 |
| --- | --- |
| 首次预热（只读投递） | `backend\.venv\Scripts\python.exe backend\scripts\warm_analytics_cache.py`（可加 `--dry-run`）；仅对 active 项目取最新未删除 Run 投递 warm 任务，不直接算缓存、不调 Provider / LLM |
| 缓存探测键（只读） | `backend\.venv\Scripts\python.exe backend\scripts\compute_analytics_cache_probe_key.py`；发布 smoke 用，在版本切换前后计算精确缓存键供 `redis-cli` 定点检查，禁止全库扫描 |
| 按缺口受控重分析 | 仅对确认存在缺口的 Run 调用既有 analyze / 入队，禁止无条件全库重跑 |
| 启用缓存 | 先验证独立 Redis PING/AUTH，再 `ANALYTICS_CACHE_ENABLED=true` 并确保 `worker-analytics-cache` 在跑 |
| 故障回源 / 回滚 | `ANALYTICS_CACHE_ENABLED=false` 并 `docker compose stop worker-analytics-cache`；API 自动回源数据库，索引可保留，无需 downgrade |

> **已移除的历史脚本：** 随 Contract 0031 删除 legacy 表后，`audit_period_fact_coverage.py`（读 MetricSnapshot）、`backfill_provider_brand_rankings.py`、`backfill_brand_comprehensive_rank.py` 已不再存在，不要按旧 runbook 执行；历史指标缺口统一走受控重分析。

独立缓存 Redis 配置字段（`.env.example` 仅为占位符，真实 host/username/password 只进 `.env` / Nacos / 密钥系统）：`ANALYTICS_CACHE_REDIS_HOST`、`PORT`（6379）、`DATABASE`（0）、`USERNAME`、`PASSWORD`、`TIMEOUT_MS`（10000）、`SSL_ENABLED`（false）。业务 payload TTL **固定** `ANALYTICS_CACHE_TTL_SECONDS=604800`（7 天），不得改成其它值。

**性能验收（运维延期）：** 需在脱敏生产规模 PG 上记录 Run scope `EXPLAIN (ANALYZE, BUFFERS)`、7/30 天 overview 冷查询 P50/P95、source/competitor/provider 冷查询 P95、Redis 命中 P95、API 峰值内存、`analytics_cache` 队列耗时。目标：30 天标准页面冷查询 P95 ≤ 2s，Redis 命中 P95 ≤ 200ms。本仓库 CI / 开发机无法代替该项验收。

**发布后 smoke（分层，不再使用 mock run）：**

1. **config preflight（默认，无付费）：** 在仓库根目录执行 `backend/scripts/run_production_smoke_test.py`，仅检查配置与 blocker。
2. **ready 探针：** `GET /api/geo-monitoring/health` 与 `GET /api/geo-monitoring/ready` 均返回成功。
3. **可选真实 smoke：** 加 `--api-preflight` 或 `--business-loop --allow-paid-provider`（见 `docker-compose.yml` 中 `x-release-commands`）。

```powershell
backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py
backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py --api-preflight --base-url http://127.0.0.1:8000
```

**回滚：** 应用回滚优先回滚镜像，不自动 downgrade 数据库；平台异常优先将对应 `*_ENABLED=false` 并重启 worker。analytics cache 回滚优先关闭 `ANALYTICS_CACHE_ENABLED` 并停止 `worker-analytics-cache`，不必回滚索引迁移。

### 链接验活受控代理部署

链接检查（`WORK_TRACKING_LINK_CHECK_ENABLED=true`）要求代理逐跳执行 SSRF / DNS rebinding 防护并强制不可续期的硬墙钟总时限（对应 `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF` / `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true`）。代理、三张专用 /29 网络与专用 Worker 由 `docker-compose.yml` 直接编排（2026-09-01 起并入基础编排，原 `docker-compose.link-check-proxy.yml` 覆盖文件已删除，见 `docs/geo-monitor/作品引用链接验活受控代理开发设计.md`）；deadline 签名密钥 secret 只挂载代理与 `worker-work-link-check`，API、scheduler 和其他 Worker 不读取也不挂载。Jenkinsfile 构建流水线会自动把本次构建的代理镜像 digest 写入部署目录 `.env` 的 `LINK_CHECK_PROXY_IMAGE`，并随后台服务一并拉起代理，无需手工合并 Compose。**测试与生产首次部署的完整操作步骤（环境检查、密钥生成、bootstrap-only、root 防火墙安装与就绪契约、normal deploy、升级/重启/密钥轮换/回滚命令）见 `docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md`（2026-09-01 起为测试与生产统一手册）。**

**前置条件：**

- Docker Compose 必须为 2.33.1 或更高版本（固定默认路由依赖 `gw_priority`）；
- 宿主机防火墙规则只适用于 Linux Docker Engine；Docker Desktop 网络路径不同，不受支持；
- 部署前预检三个网段 `172.30.249.0/29`（control）、`172.30.250.0/29`（client，`internal: true`）、`172.30.251.0/29`（egress）未与宿主机、VPN、现有 Docker 网络和企业路由冲突；示例网段是设计基线，不得未经预检直接用于生产；
- 代理镜像必须使用不可变 digest（`LINK_CHECK_PROXY_IMAGE`），不使用 `master`、浮动 tag 或 `latest`；测试 Jenkins 的 Ubuntu Agent 以 `ops/link-check-proxy/scripts/build.sh` 构建、扫描并产出 digest，前置依赖为 Bash、Docker CLI/daemon、Git、tar 与 jq。常规 CI 的 Go race/vet 只运行确定性测试：排除会直接访问第三方公网的 Smokescreen live probe，但显式保留其同文件的四项本地 cmd 安全测试；代理真实公网连通性以步骤 7 的自有、可审计端点 smoke 验收。若 Docker daemon 配置了 HTTP(S) 代理，构建脚本会只将其传给需联网的 govulncheck / Trivy 容器，loopback 代理自动使用 host network，代理值不写入仓库、日志或构建产物；生产只消费测试流水线批准的 digest，不重新构建代理。

**密钥文件：** deadline 签名密钥文件（严格 JSON：`active_key_id` + `keys`，secret 为无填充 Base64URL 的 32 字节）由 Docker secret 挂载：宿主机文件路径由 `LINK_CHECK_DEADLINE_KEYS_FILE` 指定，容器内挂载到 `/run/secrets/link_check_deadline_keys`（容器内权限 0444）；宿主机源文件与 control allow 文件必须 root-only（组/其他不可写）。生产启用链接检查时 `WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE` 必填（`APP_ENV=prod` fail-fast）；env_file 会把该键带入所有服务的 Settings，但文件只在专用 Worker preflight 与代理启动时读取。密钥轮换：写入新密钥（新旧并存、`active_key_id` 指向新键）→ 代理与 Worker preflight 加载新旧密钥并通过健康检查 → 确认新签名生效后移除旧密钥；代理和 Worker 在密钥文件更新后重启生效。

**Compose 启动（固定 IP、secret 与健康检查依赖由 `docker-compose.yml` 内置定义提供；Jenkinsfile 流水线部署会自动拉起代理，手工运维可用以下命令）：**

```bash
docker compose config --quiet
docker compose up -d link-check-proxy
docker compose ps link-check-proxy
```

**防火墙就绪契约（2026-09-01 起）：** 宿主机防火墙规则由 root 运维通过 systemd 单元 `link-check-egress.service` 安装与管理（`ExecStart=install`、`ExecStartPost=check-and-mark-ready`、`ExecReload=install + check-and-mark-ready`、`ExecStop=clear-ready`）。规则安装与 check 均成功后原子写入带当前内核 boot ID 的严格就绪契约 `/etc/link-check-proxy/firewall.ready`（root:root 0644，内容为低敏感契约字段，禁止手工伪造）；`/usr/local/sbin/iptables.sh` 按 root:root 0755 安装，使 Jenkins 可执行纯只读的 `check-ready`（校验权限、boot ID、backend、版本与固定拓扑），但不授予 sudo、不能修改防火墙。`worker-work-link-check` 以只读 bind（`create_host_path: false`）挂载该契约到容器内 `/run/link-check-firewall/firewall.ready`，preflight 无论业务开关是否开启都先严格校验——契约缺失/过期/格式错误/boot ID 不匹配时退出码 2，不启动 Dramatiq；主机重启后旧 boot ID 自动使契约失效，systemd 恢复规则并刷新契约后自动恢复。

**发布顺序（两阶段门禁状态机，测试与生产首次部署相同）：** 保持 `WORK_TRACKING_LINK_CHECK_ENABLED=false` → 检查 Compose ≥ 2.33.1、firewall backend、路由与网段冲突 → 构建、扫描并签署固定 digest 的代理镜像（生产只接受测试流水线批准的 sha256 不可变 digest，禁止 tag / 浮动引用 / 本地构建替代）→ 准备 Docker secret 与 `.env`（`LINK_CHECK_PROXY_IMAGE`、`LINK_CHECK_DEADLINE_KEYS_FILE`、`LINK_CHECK_FIREWALL_BACKEND`），用 `docker compose config` 验证解析与网络成员 → **阶段 1 bootstrap-only**（Jenkins 参数 `LINK_CHECK_BOOTSTRAP_ONLY=true`：只启动 `link-check-proxy` 创建网络与 Proxy 固定端点，不重启其他服务、不启动专用 Worker）→ **root 安装防火墙**（`install + check-and-mark-ready` 写入就绪契约；`check-ready` 退出 0；验证 Worker 依赖仍可达）→ **阶段 2 normal deploy**（`LINK_CHECK_BOOTSTRAP_ONLY=false`：Jenkins 在停止任何后台服务**之前**执行只读门禁——systemd active、`.env` backend 与契约一致、`check-ready` 返回 0；通过后完成运行任务保护、stop、迁移、启动后台服务）→ 部署后 `verify-endpoints` 校验四个固定端点并从受控测试容器执行公网、SSRF、端口、签名、慢流和多跳验收（`ops/link-check-proxy/scripts/smoke.sh`）→ 下发应用配置并重建 `worker-work-link-check` → 确认 Worker 固定 IP、默认路由、代理头和队列消费 → 观察失败率、超时、拒绝、队列积压和状态写回后再完成发布。后续普通升级在 systemd、boot ID、contract version、backend 与固定拓扑契约仍有效时只执行一次 normal deploy；契约版本变化则门禁失败，必须重新 bootstrap 与 root 防火墙更新。

**指标与日志：** 代理指标和结构化日志至少包含请求总数、允许/拒绝数、拒绝原因、DNS 失败、签名失败、硬超时、当前 HTTP 请求数、当前 CONNECT 隧道数、限流次数；标签不得包含完整 URL、query、签名、密钥或高基数 `check_id`。代理不可达、签名门禁失败、DNS 失败、硬超时、限流和防火墙拒绝均按请求失败（`request_failed`）处理，不直接证明作品 URL 无效，也不写 redirect/canonical 别名。

**回滚（2026-09-01 起，禁止先卸载规则）：** 先将 `WORK_TRACKING_LINK_CHECK_ENABLED=false` 并重建或热更新链接检查 Worker → 确认队列不再消费新验活任务、在飞任务在 10 秒上限内结束 → 停止代理 → **移除专用 Worker 容器**（`docker compose rm -f worker-work-link-check`；`systemctl stop` 只清就绪文件不卸载规则，Worker 固定 IP 端点仍存在时显式 `uninstall` 会被拒绝且规则保持不变）→ root 显式执行 `ops/link-check-proxy/firewall/iptables.sh uninstall` → 删除专用网络前确认没有容器连接 → 保留已有作品、别名、链接状态和引用事实，不执行数据库 downgrade。应用代码需要回退时必须先关闭链接检查，旧 Worker 不会生成代理强制要求的签名头。代理镜像回滚使用已批准旧 digest 重跑正常部署，不触碰固定网络与规则。

常用运维命令：

```bash
docker compose logs -f --tail=100 api
docker compose logs -f --tail=100 worker-collection
docker compose logs -f --tail=100 worker-work-tracking
docker compose logs -f --tail=100 worker-work-link-check
docker compose logs -f --tail=100 worker-analysis
docker compose logs -f --tail=100 worker-report
docker compose logs -f --tail=100 worker-analytics-cache
docker compose logs -f --tail=100 worker-geo-generate
docker compose logs -f --tail=100 worker-skeleton-task
docker compose logs -f --tail=100 worker-maintenance
docker compose logs -f --tail=100 scheduler
docker compose restart worker-collection worker-work-tracking worker-work-link-check worker-analysis worker-report worker-analytics-cache worker-geo-generate worker-skeleton-task worker-maintenance
docker compose stop worker-work-tracking
docker compose up -d worker-work-tracking
docker compose stop worker-analytics-cache
docker compose up -d worker-analytics-cache
docker compose down
```

不要轻易执行 `docker compose down -v`，它会删除报告持久卷 `geo_platform_reports_data`。容器访问宿主机中间件时，不要把 `DATABASE_URL` 或 `REDIS_URL` 的 host 写成 `localhost`，优先使用服务器内网 IP 或 `host.docker.internal`。

生产镜像通过 `.dockerignore` 排除 `backend/tests`、`backend/scripts`、`backend/app/test` 与本地 `data/`，仅保留 API / worker / scheduler 运行所需代码。正式 Dramatiq 入口为 `app.worker.actors.*`，生产推荐拆分消费 `collection`、`work_tracking`、`work_link_check`、`analysis`、`report`、`analytics_cache`、`optimization_analysis`、`skeleton_analysis`、`skeleton_task`、`article_generation` 等队列；历史 `app.workers` 空包已移除。覆盖率审计与预热脚本在发布机用 `backend/.venv` 对目标库执行，不打进生产镜像。

**容器入口与报告存储：** 镜像内置 `backend/docker/entrypoint.sh` 作为 `ENTRYPOINT`；容器以 root 启动时只使用 `gosu`（或兼容降权工具）切换到 `appuser` 运行 API / worker / scheduler，不创建、探测或修改 `REPORT_STORAGE_DIR`。新报告统一直接上传 OSS，不再依赖本地报告卷；`REPORT_STORAGE_DIR` 仅用于兼容读取历史本地报告。若部署强制非 root（`user:` 指定 appuser 或只读 root）运行，应确保运行用户可访问应用必需目录，entrypoint 不会尝试修改宿主机挂载权限。

## Docker Compose 部署

本节与上一节「后端部署、发布与回滚」内容一致，保留命令速查。

## 关键配置

| 配置 | 说明 |
| --- | --- |
| `DATABASE_URL` | PostgreSQL 连接；pytest 可覆盖为 SQLite |
| `REDIS_URL` | Redis 连接；Dramatiq 与运行时标记 / 凭证池共用（**不得**改作 analytics cache） |
| `ANALYTICS_CACHE_ENABLED` | 标准页面 Redis 预热开关；默认 `false`，故障时关闭即可回源 |
| `ANALYTICS_CACHE_REDIS_HOST` / `PORT` / `DATABASE` / `USERNAME` / `PASSWORD` / `TIMEOUT_MS` / `SSL_ENABLED` | 独立 analytics cache Redis；启用时 host/username/password 必填；禁止回退 `REDIS_URL` |
| `ANALYTICS_CACHE_TTL_SECONDS` | 固定 `604800`（7 天）；部署不得改成其它值 |
| `ANALYTICS_CACHE_LOCK_SECONDS` / `MAX_VALUE_BYTES` / `KEY_VERSION` | 预热锁 TTL、单 value 上限、缓存 key 版本（数据变更未更新 `MonitorRun.updated_at` 时可升版本强制失效） |
| `DRAMATIQ_BROKER` | 联调/生产使用 `redis`，测试覆盖为 `stub`；`APP_ENV=prod` 时启动会拒绝 `stub` |
| `APP_ENV` | `dev` 为本地默认；生产部署设为 `prod` 并触发 fail-fast 校验 |
| `API_PREFIX` | 默认 `/api` |
| `CORS_ALLOWED_ORIGINS` | 逗号分隔的允许跨域来源；为空时不开放跨域凭据 |
| `REPORT_STORAGE_DIR` | 报告文件目录 |
| `REPORT_PUBLIC_BASE_URL` | 可选报告公开访问基地址 |
| `REPORT_PDF_ENGINE` | PDF 渲染引擎：`chromium`（默认，HTML->PDF）或 `reportlab` |
| `REPORT_PDF_ENABLE_FALLBACK` | Chromium 失败时是否回退 ReportLab（默认 `true`） |
| `REPORT_CHROMIUM_EXECUTABLE_PATH` | Chromium 可执行文件路径；容器内默认 `/usr/bin/chromium`，留空用 Playwright 自带 |
| `REPORT_PDF_RENDER_TIMEOUT_MS` | HTML 转 PDF 超时（默认 `30000`） |
| `REPORT_PREVIEW_ENABLED` | run 级 HTML 预览接口开关（默认 `true`） |
| `WEEKLY_OPERATIONS_CONFIRM_ENABLED` / `_ACTOR_IDS` | 兼容的人工材料 POST 确认入口开关（默认 `false`）与操作者白名单；鉴权启用时空名单拒绝确认。自动生成周报三节无需配置这两项 |
| `SCHEDULER_ENABLED` | scheduler 进程开关；启用后以 `geo_schedule` 表控任务为准（静态领域 Job 已下线，统一调度 Release A 后平台任务全部表控） |
| `SCHEDULER_POLL_SECONDS` | 系统级 bootstrap 节拍（默认 30，重启生效；不属于某个表控业务任务） |
| `SCHEDULE_EXECUTION_LEASE_SECONDS` | 调度执行日志租约（默认 60）：started 日志写入 `lease_expires_at = now + 该值`，到期后仅由恢复器收敛为 `dispatch_outcome_unknown`，迟到回调不得覆盖终态 |
| `SCHEDULE_EXECUTION_LOG_RETENTION_DAYS` | 调度执行日志物理保留天数（默认 90）：终态日志超过保留期后由 maintenance Worker 分批清理 |
| `SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE` | 清理 Worker 单批物理删除的执行日志行数上限（默认 1000） |
| `METRICS_ENABLED` / `METRICS_TOKEN` / `METRICS_EXCLUDED_PATHS` / `API_METRICS_PORT` | API 内部指标开关、独立 Bearer Token（启用时至少 32 字符）、排除路径与专用回环端口；`/metrics` 关闭时 404，缺少/错误 token 时 401。默认关闭 |
| `WORKER_METRICS_*` / `SCHEDULER_METRICS_*` / `STATE_EXPORTER_*` | Worker、Scheduler、state exporter 指标端口与刷新参数；Compose 已为 Worker 注入独立 multiprocess 目录和宿主回环端口。修改后需重启对应进程/服务 |
| `OBSERVABILITY_QUEUES` / `OBSERVABILITY_STALL_*` / `OBSERVABILITY_DAILY_RUN_*` / `OBSERVABILITY_RUN_*` / `OBSERVABILITY_WEEKLY_REPORT_TIMEOUT_SECONDS` / `OBSERVABILITY_SCHEDULE_*` / `OBSERVABILITY_MAX_*` / `OBSERVABILITY_TASK_*` | state exporter 观测的队列清单、阶段停滞阈值、每日 Run/每周报告/全部定时任务的统计窗口、查询边界与每任务完成时限；阈值默认值需按实际负载标定 |
| `NACOS_ENABLED` / `NACOS_*` | 可选配置中心连接 |
| `COLLECTION_*` | 采集超时、重试、并发、模力指数轮询上限、原始响应保存开关 |
| `WORK_CITATION_TRACKING_ENABLED` / `WORK_TRACKING_*` | 作品引用追踪总开关、导入导出容量、LLM 域名分类（`WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED`，默认开启，新增/导入作品时对未命中官方域名/缓存/规则的域名请求内调用 LLM 分类并写回 `geo_domain_source_type`）和链接检查参数；链接检查必须使用声明具备 SSRF、DNS rebinding 与硬墙钟超时防护的受控代理，URL 检查由独立 `work_link_check` 队列消费。首次检查恢复由 60 秒表控任务（`geo_schedule` 平台行 `work_citation.projection_recovery`）执行，每轮按 `WORK_TRACKING_LINK_CHECK_BATCH_SIZE`（默认 100）补派从未完成首次检查的作品，`WORK_TRACKING_LINK_CHECK_SCAN_SECONDS` 已无运行时消费方、不再控制该链路；新增/导入作品在首次检查完成前保持 `link_status=checking`（待检查），检查成功后才写 `normal`；周期复查统一由每日 04:00 维护按 `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS` 触发，但只覆盖维护边界前滚动 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`（默认 30，允许 1～365）天内创建的到期作品，首次直接检查与恢复扫描不受该窗口限制 |
| `WORK_CITATION_PROJECTION_ENABLED` / `_READ_ENABLED` / `_BATCH_SIZE` / `_MAX_ATTEMPTS` / `_DISPATCH_LEASE_SECONDS` / `_EXECUTION_LEASE_SECONDS` / `_BACKFILL_DAYS` / `WORK_CITATION_WORK_BACKFILL_DAYS` / `WORK_CITATION_MAINTENANCE_*` / `WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS` 等 | 作品引用投影写/读开关与容量参数；写/读分离，回填、对账和容量验收完成前 READ 保持 false。投影状态由 `work_tracking` 队列的专用投影 Worker（2 进程/4 线程）消费，8 槽全局背压（P1 7 / P0 1）、同项目 P0 barrier、交付/执行双租约（120s/360s）、最多 4 次尝试（30-120-300s 退避）；作品级 30 天回看（`WORK_CITATION_WORK_BACKFILL_DAYS`）与 Run 级 180 天补偿（`WORK_CITATION_PROJECTION_BACKFILL_DAYS`）解耦。每日 04:00 维护与 60 秒兜底扫描的**触发**由 `geo_schedule` 平台行 `work_citation.daily_maintenance` / `work_citation.projection_recovery` 表控（Handler 只读能力开关并投递 `work_tracking` Actor，执行仍在投影 Worker）；旧时刻键（`_SCAN_SECONDS`、`WORK_CITATION_MAINTENANCE_ENABLED/HOUR/MINUTE/TIMEZONE`）已删除，`_LEASE_SECONDS`、`_RECHECK_HOURS` 键为更早历史删除，替换关系见 `.env.example` |
| `WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS` | 指定项目的小红书作品引用按整理后标题精确匹配（英文逗号分隔项目 ID，留空关闭）。仅当项目已配置、追踪作品来源为小红书且采集来源为小红书时走标题分支；其他组合保留原 URL 规则。启用必须按 [生产实施说明 §11](docs/geo-monitor/作品引用追踪生产环境实施说明.md) 完成派生值回填、受控切换、全范围重建与对账发布；Nacos 改值或仅改 `.env` 不会自动切换历史汇总 |
| `COLLECTION_WORKER_*` / `WORK_TRACKING_WORKER_*` / `WORK_LINK_CHECK_WORKER_*` / `ANALYSIS_WORKER_*` / `REPORT_WORKER_*` / `ANALYTICS_CACHE_WORKER_*` / `GEO_GENERATE_WORKER_*` / `GEO_GENERATE_SKELETON_TASK_WORKER_*` / `MAINTENANCE_WORKER_*` | 生产拆分 worker 的进程数和线程数；投影 Worker 默认 2 进程/4 线程（Compose 启动参数，不承诺 Nacos 热更新），链接检查 Worker 默认 1 进程/4 线程，analytics-cache / geo-generate 默认 1/1，骨架 task Worker 默认 2/1，maintenance Worker 默认 1/1；本地 all-in-one worker 可继续使用 `WORKER_PROCESSES` / `WORKER_THREADS`。每投影 Worker 进程连接池常驻容量 ≥ 4 并保留至少 1 个短时溢出连接用于状态回写/恢复；部署前验证全部副本 `pool_size + max_overflow` 总和 + 运维保留 ≤ PostgreSQL `max_connections` |
| `GEO_GENERATE_LLM_MAX_ATTEMPTS` | 生成域统一 LLM transport retry 请求预算：每个 LLM 阶段最多实际请求次数（默认 `3`，正整数；重试只处理超时/连接/429/5xx 等可重试错误，退避基础等待固定 2 秒、指数 2、4，不新增延迟配置项） |
| `GEO_GENERATE_SKELETON_*` | 信源文章骨架分析：Top N、数据窗口由 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`（默认 7 天）控制、分类/组合 Actor 墙钟与 lease、task 最大认领次数、reconciliation 批大小、抓取与 Playwright 超时/并发、HTML 字节与正文字符上限、每个 combo 最多入选并尝试抓取的 URL 数（`GEO_GENERATE_SKELETON_SELECT_K` 默认 30，范围 1..200，冻结在 run 创建时；调大费抓取和 token，调小省成本但样本更少）、可选 Chromium 路径；见 `.env.example`。骨架周批次（每周日 22:00）、调和与优化分析的**触发**由 `geo_schedule` 平台行（`skeleton_analysis.daily` / `skeleton.reconciliation` / `optimization_analysis.weekly`）表控，旧 `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS` 键已删除 |
| `DOUBAO_*` / `QWEN_*` / `YUANBAO_*` / `DEEPSEEK_*` / `KIMI_*` | 官方平台 Adapter 开关、模型、密钥或凭证 |
| `MOLIZHISHU_*` / `COLLECTION_MOLIZHISHU_*` | 模力指数 API 开关、Token、超时、轮询、截图默认、回调与区域列表 |
| `AIDSO_*` / `COLLECTION_AIDSO_MAX_POLLS` | **历史兼容**：仅用于续跑历史 pending Aidso 任务；新建 Run 不使用 |
| `AGENT_LLM_*` | Agent 语义分析使用的 OpenAI-compatible 或 DashScope LLM 配置；`APP_ENV=prod` 时三项必填 |
| `ANALYSIS_LLM_MAX_CONCURRENCY` | 单 Run 分析链路内 Agent LLM 受控并发上限（默认 `4`，正整数；设为 `1` 严格串行，推荐发布先 `1` 再 `2` 稳定后 `4`） |
| `MIN_SENTIMENT_PHRASE_CONFIDENCE` | 品牌情感短语本地校验的最低 LLM 置信度（默认 `0.40`，范围 `0..1`）；低于该值的短语不落库。可由 Nacos / 进程环境变量 / `.env` 配置：Nacos 下发变更热生效（无需重启），进程环境变量 / `.env` 变更需重启 API、worker 和 scheduler。 |
| `SENTIMENT_SOURCE_ENABLED` | 第一期评价词引用溯源开关（默认 `false`）。关闭时新来源接口按 `40400` 隐藏，分析写路径不解析/不写关联，原下钻行为不变；开启后仅对新分析生效，历史数据需运行 `backend/scripts/backfill_sentiment_sources.py`（默认 dry-run，显式 `--apply` 才写入）。 |
| `GEO_GENERATE_KB_BASE_URL` / `GEO_GENERATE_KB_API_KEY` / `GEO_GENERATE_KB_TIMEOUT_SECONDS` | 生成域知识库向量服务（素材/竞品向量化）；`APP_ENV=prod` 时 `GEO_GENERATE_KB_BASE_URL` 必填 |
| `GEO_GENERATE_VECTORIZE_STALE_SECONDS` | `vectorizing` 超时回收阈值，默认 `300` |
| `HTTP_REQUEST_LOG_ENABLED` / `HTTP_REQUEST_LOG_MAX_BODY_CHARS` / `HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES` / `HTTP_REQUEST_LOG_SENSITIVE_FIELDS` | `/api` 下 GET/POST/PUT/PATCH/DELETE 请求的固定 10 字段调用入参日志（默认启用；正文上限 `20000`，超限时 body 保留脱敏前缀并追加 `...[TRUNCATED]`；分块传输（`Transfer-Encoding`）、`Content-Length` 非法或超过 `1048576` 字节时记录 `body_type=omitted` 且不读取正文；无长度头且无分块传输的请求按协议正文长度为 0，记录 `body_type=none`，均不影响下游路由收到完整请求）；内建敏感字段强制脱敏、不可关闭（字段名大小写及 camelCase / 缩写驼峰 / 全大写变体均命中），`HTTP_REQUEST_LOG_SENSITIVE_FIELDS` 可逗号分隔追加字段名；紧急止损可设 `HTTP_REQUEST_LOG_ENABLED=false` 并重启 API |
| `ID_SEGMENT_NAMESPACE` | Observation 统一事实模型 12 位 ID 环境命名空间（`10..99`）。`.env.example` 示例值非生产；上线前必须全局登记且互迁环境互不重复。号段耗尽时 readiness 报 `not_ready` 并停止新事实写入；停止写入后只能经变更评审切换到已登记、未使用且全局不冲突的新 namespace，保留旧 namespace 数据，禁止重置既有分配行 |

### 生产环境 fail-fast（`APP_ENV=prod`）

线上进程启动时会拒绝以下配置，避免误用测试默认值或隐式开关：

- `DRAMATIQ_BROKER` 必须为 `redis`，不得为 `stub`。
- 监测域 Agent：`AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY`、`AGENT_LLM_MODEL` 不能为空。
- 生成域 LLM：`GEO_GENERATE_LLM_BASE_URL`、`GEO_GENERATE_LLM_API_KEY`、`GEO_GENERATE_LLM_MODEL` 不能为空。
- 生成域知识库：`GEO_GENERATE_KB_BASE_URL` 不能为空（知识库向量服务）；客户端不传外部 `tenant_id`，使用知识库服务默认租户 `1`。
- OSS：`OSS_BASE_URL`、`OSS_CLIENT_ID`、`OSS_USERNAME`、`OSS_PASSWORD`、`OSS_RSA_PUBLIC_KEY` 必须显式配置（新报告统一 OSS-only 上链）。
- `API_AUTH_ENABLED` 必须为 `true`，且必须显式配置 `API_AUTH_TOKEN_MAP_JSON` 或 `API_AUTH_BEARER_TOKENS`。
- 启用模力指数（`MOLIZHISHU_ENABLED=true`）时，`.env` 必须显式提供 `MOLIZHISHU_ENABLED`、`MOLIZHISHU_API_TOKEN`、`MOLIZHISHU_PROVIDER_BATCH_ENABLED`，不能仅依赖代码默认值。
- 启用 analytics cache（`ANALYTICS_CACHE_ENABLED=true`）时，`ANALYTICS_CACHE_REDIS_HOST` / `USERNAME` / `PASSWORD` 必须显式配置，且 host 不得为 `localhost` 或 `test-*` 测试地址。
- 启用链接验活（`WORK_TRACKING_LINK_CHECK_ENABLED=true`）时，还要求 `WORK_CITATION_TRACKING_ENABLED=true`，且 `WORK_TRACKING_LINK_CHECK_PROXY_URL`、`WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE` 非空、`WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=true`、`WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true`；详见下方「链接验活受控代理部署」。
- `GET /api/geo-monitoring/ready` 会返回数据库、Redis、`platform_runtime` 和可选 Nacos 诊断；`platform_runtime` 用于脱敏展示 DB 启用平台、adapter 注册、凭证数量与 `ready_for_collection` 状态，不输出 token 明文。

真实账号、密码、API Key 只写入 `.env`、Nacos 或服务器密钥管理系统，不写入仓库。

### 应用内部可观测性（Prometheus）

- API：`GET /metrics`（裸 Prometheus exposition，不套业务 JSON）默认关闭；启用时必须配置至少 32 字符的 `METRICS_TOKEN`，只接受 `Authorization: Bearer <token>`，不接受查询参数 token。主业务端口上的 `/metrics` 与专用回环端口 `9194`（宿主 `127.0.0.1:19190`）使用同一认证。`geo_api_requests_total` 新增受控 `status_code` 标签；非 200 查询必须使用 `status_code=~"[1-5][0-9]{2}", status_code!="200"`，旧序列没有该标签。
- Worker：接入 Dramatiq 2.2.0 原生 Prometheus 中间件；每个 Worker 服务使用独立的 `dramatiq_prom_db` multiprocess 目录，Compose 在进程启动前由 `app.observability.worker_metrics_bootstrap` 清理一次本实例目录。指标单位为原生毫秒。
- Scheduler：复用 `ScheduleTelemetry`，在 scheduler 进程内导出 `geo_scheduler_*`；包含真实 bootstrap tick 心跳、misfire、容量拒绝、终态执行、租约恢复和交接延迟摘要。
- 队列/核心结果：单一 `state-exporter` 服务周期刷新 Redis `LLEN/ZCARD` 与有界聚合 SQL，scrape 只读缓存；除既有队列/积压外，新增每日 Run、每周报告和全部 11 种定时任务完成证据。核心结果按 Asia/Shanghai 自然日/周、计划时区与允许完成时限判定；只有最终业务 `completed` 算完成，历史无证据输出 unknown。`worker-work-link-check` 位于隔离网络，不新增宿主机端口，其队列由 state exporter 覆盖。
- 每日 Run 指标：计划槽位、实际 Run、完成数和未完成原因均只纳入当前 `monitoring_paused=false` 的项目；今天、昨天都按当前标记筛选，完成仍严格要求对应状态为 `completed`。发布筛选修复需更新 `state-exporter` 镜像。
- 每周报告第7面板：直接按最近两个已结束的上海内容周统计最新未删除版本，展示报告份数、四种状态和版本条数；历史缺调度关联仍能看到已有完成份数，批次应新建数与完整性另列未知。`geo_weekly_report_*`旧批次指标语义保留，新增 `geo_weekly_report_inventory_*` 与配置推导的计划时间；只需更新单副本state-exporter和监控配置，无迁移、不改变报告生成。具体上线前提与回滚见 [周报增量部署说明](./docs/geo-monitor/observability/每周报告监控增量部署与验收.md)。
- Grafana/Prometheus：应用侧只维护一个核心仪表盘 `geo-test-core-monitoring`（最多 8 面板）和 11 条应用告警；`metric_relabel_configs` 只保留核心指标。旧三张宽表应用仪表盘已移除，不重新作为默认部署结果。
- 指标字典、抓取拓扑、Grafana/告警材料、部署与回滚步骤见 [应用内部可观测性设计](./docs/geo-monitor/observability/应用内部可观测性设计.md)、[核心业务结果监控规格](./docs/geo-monitor/observability/核心业务结果监控规格与实施计划.md) 与 [接入与部署说明](./docs/geo-monitor/observability/接入与部署说明.md)。
- 监控异常不改变业务结果；本次不部署 Alertmanager，不配置外部通知。

### Observation 统一事实模型与 Contract 完成（2026-08-05 起）

- **迁移顺序**：`geo_monitoring_0029`（Expand）→ `geo_monitoring_0030` / `geo_monitoring_0030_covering`（Cutover 与 covering indexes）→ `geo_monitoring_0031`（Contract）→ 后续增量迁移 → `geo_monitoring_0040`（LLM repair 诊断字段）→ `geo_generate_0006`（Worker 错误摘要 JSON 化）→ `geo_monitoring_0041`（作品库存、URL 别名与引用哈希字段）→ `geo_monitoring_0042`（可重试的并发匹配/复查索引）→ `geo_generate_0007`（生成域骨架任务表）→ `geo_monitoring_0043`（全表时间戳统一 UTC，timestamp → timestamptz 对齐）→ `geo_monitoring_0044`（作品引用事件/日汇总/投影状态三张表，时间戳列均为 TIMESTAMPTZ）→ `geo_monitoring_0045`（作品/项目两级投影并发控制状态表，RunState 增加 `next_retry_at` 与 `dispatched` 状态）→ `geo_generate_0008`（骨架 `guide_json` 与 `llm_input_url_ids`）→ `geo_generate_0009`（骨架 task / guide 业务主键关联去重）→ `geo_generate_0010`（guide 冗余不可变 `run_id`）→ `geo_monitoring_0046`（作品标题转 TEXT）→ `geo_monitoring_0047`（作品作者列）→ `geo_monitoring_0048`（二期竞争周期报告模板元数据 / 投影 / 行动项 / 订阅）→ `geo_monitoring_0049`（周期报告 LLM 信源优化分析审计列）→ `geo_monitoring_0050`（删除无消费者的报告投影与历史行动项残留）→ `geo_monitoring_0051`（周期报告强制再生版本链 `generation_no` / `supersedes_report_id`）→ `geo_monitoring_0052` / `0053` / `0054` / `0055`（统一调度 Release A expand → contract → 物理改名 → cleanup）→ `geo_monitoring_0056`（竞品生命周期与指标作用域解耦，并物理删除 `geo_project_draft` 表与 draft PromptSet；收缩迁移、不可自动回退）→ `geo_monitoring_0057`（历史 Run 目标范围重基线，一次性数据迁移、不可自动回退）→ `geo_monitoring_0058`（刷新 active PromptSet 定义指纹，`description` 退出指纹，一次性数据迁移）→ `geo_monitoring_0059`（模力指数 `keywordEvaluations` 结构化列与可空情感置信度）→ `geo_monitoring_0060`（项目展示序号 `geo_monitor_project.sort_order` 与批量更新接口）→ `geo_monitoring_0061`（项目展示序号改为「从 1 起、降序展示」并重编存量数据）→ `geo_monitoring_0062`（周报 2.6 全部追踪文章历史引用的内部冻结快照列）→ `geo_monitoring_0063`（周期报告跨格式逻辑版本唯一键 + 周期报告允许 `html`）→ `geo_monitoring_0064`（周期报告 HTML 格式）→ `geo_generate_0012` / `0013` / `0014`（骨架周配置推送、骨架 run 分析、周日 22:00 调度）→ `geo_monitoring_0065`（第一期评价词引用溯源：引用原始编号来源、评价词解析元数据与 `geo_brand_sentiment_phrase_citation`）→ `geo_monitoring_0066`（评价词引用关联支持空租户）→ `geo_monitoring_0067`（周报运营复盘输入表与报告扩展快照列）→ `geo_monitoring_0068`（作品引用总/实际双口径：事件/日桶 actual 列、成功快照版本与覆盖上界、来源匹配索引覆盖 false 来源）→ `geo_monitoring_0069`（核心业务结果监控：执行日志业务证据列与计划时刻索引、报告/优化分析/骨架 run 的 `schedule_execution_log_id` 关联列）。0031 为破坏性迁移且 downgrade 不可用；0056 / 0057 为不可自动回退的数据迁移；当前唯一 head 为 **`geo_monitoring_0069`**。
- **事实模型**：Observation 为唯一事实来源（`Run × Prompt × Platform` 矩阵 + CollectionAttempt 尝试 + 完整性门禁）；`GEO_FACT_WRITE_ENABLED` 开关已删除（Cutover 已完成，不再存在旧路径）。
- **评价词引用溯源（第一期）**：迁移 `geo_monitoring_0065` 新增 `geo_observation_citation.provider_index` / `citation_no_source`、`geo_brand_sentiment_phrase.citation_resolution_json` 和关联表 `geo_brand_sentiment_phrase_citation`。迁移 `geo_monitoring_0066` 支持空租户项目写入和回填；API 访问沿用项目鉴权规则。默认关闭 `SENTIMENT_SOURCE_ENABLED`；开启后确认证据内或原回答中紧邻唯一证据的完整 `[citation:N]`，按可信原始编号匹配直接引用。生产启用前先备份数据库，并在隔离环境完成 PostgreSQL 并发与历史回填 dry-run 验收；历史回填见 `backend/scripts/backfill_sentiment_sources.py`。
- **备份与回滚**：生产升级前必须备份数据库与报告目录；应用回滚不默认 downgrade 数据库，也不默认删除投影表。
- **作品引用追踪上线门禁**：测试环境先升级到 0042，再以 `backend\.venv\Scripts\python.exe backend\scripts\backfill_observation_citation_url_hash.py` 只读 dry-run；经审批后才允许追加 `--apply`，完成后再次 dry-run 并确认 `remaining=0`。在回填、对账和容量验收前保持 `WORK_CITATION_TRACKING_ENABLED=false`。这些命令会使用当前 `DATABASE_URL`，本次代码审核未执行它们。
- **作品引用投影启用顺序**（固定顺序：迁移且开关关闭 → 审计/引导 → 排空旧 Worker → 一次切换统一锁协议 → 启动 2×4 投影与独立 link-check → 先 P0 后 P1 → 300 件验收 → 开启新读取 → P3 存量渐进）：
  1. **迁移且开关关闭**：备份数据库与报告目录后执行 `alembic upgrade head`（升到当前 head；`geo_monitoring_0045` 引入 `geo_work_citation_work_projection_state` / `geo_work_citation_project_projection_state` 两张状态表，RunState 增加 `next_retry_at`）；`WORK_CITATION_PROJECTION_ENABLED`、`WORK_CITATION_WORK_STATE_ENABLED`、`WORK_CITATION_FINE_GRAINED_LOCK_ENABLED`、`WORK_CITATION_PROJECTION_READ_ENABLED` 全部保持 false；
  2. **审计/引导**：`backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py` 只读 dry-run 审计存量 Run 状态缺口，审批后按脚本指引完成状态引导（Run 补偿窗口 180 天，作品回看窗口 30 天）；
  3. **排空旧 Worker**：停止并排空存量 `worker-work-tracking` 消息（旧协议消息与新协议共存会重复认领）；**同时补齐 Jenkinsfile `restartServices` 中缺失的 `worker-work-link-check` 一行**（一行补丁，否则新队列 Worker 不会随发布启动）；
  4. **一次切换统一锁协议**：`WORK_CITATION_FINE_GRAINED_LOCK_ENABLED=true`；业务写事务统一按升序加锁（`TrackedWork → WorkState/RunState → Event → Daily`），协议切换只允许单向一次，禁止反复回切；
  5. **启动 2×4 投影与独立 link-check**：`worker-work-tracking`（2 进程/4 线程，消费 `work_tracking`）+ `worker-work-link-check`（1 进程/4 线程，消费 `work_link_check`）；`WORK_CITATION_WORK_STATE_ENABLED=true` 后作品请求经 120s 防抖进入 P1 队列；
  6. **先 P0 后 P1**：P0（Run 投影 + barrier）优先放量，观察 `projection_actor_completed` 事件与 8 条投影告警稳定后再放量 P1（作品投影）；
  7. **300 件验收**：`backend\.venv\Scripts\python.exe backend\scripts\benchmark_work_citation_projection.py --works 300 --scenario capacity --json-output .\capacity-result.json`（需 `MIGRATION_TEST_DATABASE_URL` 指向隔离 PostgreSQL），按输出 JSON 核对并发、延迟与失败率验收标准；
  8. **开启新读取**：验收通过后 `WORK_CITATION_PROJECTION_READ_ENABLED=true`；应用回滚优先只关闭 READ 回退到实时读路径；
  9. **P3 存量渐进**：存量作品按 P3 优先级渐进补建状态并投影，观察 `projection_backfill_delay` 事件与告警，避免一次性打满 8 槽背压。
- **投影回滚（应用层，保留新表）**：回滚保留 0045 两张新表与状态行，**不默认 downgrade 数据库**（0045 downgrade 仅用于开发/测试回退）。顺序：第一优先关闭 `WORK_CITATION_PROJECTION_READ_ENABLED` 回退实时读路径；第二关闭 `WORK_CITATION_WORK_STATE_ENABLED` 与 `WORK_CITATION_FINE_GRAINED_LOCK_ENABLED` 停止新请求与锁协议；最后停 `worker-work-tracking` / `worker-work-link-check` 排空队列。重新启用时直接从保留状态续跑，无需重新引导。
- **生产部署时序**：测试环境验证 → 合并 main → 同步代码 → 备份 → 执行迁移/受控回填 → 部署服务。历史 Observation 事实回填已完成，旧回填脚本与服务已删除；完整部署手册见 `docs/change-notes/legacy-schema-contract.md`，作品追踪增量见 `docs/change-notes/work-citation-tracking-monitoring-domain.md`，投影增量见 `docs/change-notes/work-citation-event-daily-projection.md`，并发优化增量见 `docs/change-notes/work-citation-projection-concurrency-optimization.md`。

## 测试与验收

后端测试必须使用 `backend/.venv`。

```powershell
# 后端完整测试
backend\.venv\Scripts\python.exe -m pytest -v backend\tests

# 当前监测域常用回归
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring

# GEO 生成与分析域回归
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_generate

# 快速静默回归
backend\.venv\Scripts\python.exe -m pytest backend\tests -q

# Alembic 检查
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

报告相关测试在 Windows / Codex 沙箱下可能涉及文件原子替换和删除，建议使用工作区内临时目录：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

接口联调脚本需要本地 API 已启动：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\run_api_full_test.py --base-url http://127.0.0.1:8000
backend\.venv\Scripts\python.exe backend\scripts\run_api_focused_retest.py --base-url http://127.0.0.1:8000
backend\.venv\Scripts\python.exe backend\scripts\run_e2e_pipeline_test.py --base-url http://127.0.0.1:8000
```

pytest 默认使用 SQLite、Stub broker、mock 平台 HTTP 和 Fake Agent LLM，不连接真实官方 API。真实平台 smoke 需要在 `.env` 中显式启用对应平台并配置密钥，且必须手动执行下列脚本。

### Smoke 分层（Task O4）

| 层级 | 命令 | 说明 |
| --- | --- | --- |
| mock 回归 | `backend\.venv\Scripts\python.exe -m pytest -v backend\tests` | 自动化测试，不访问真实 provider |
| preflight dry-run | `backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py` | 默认仅检查配置与 blocker，不产生费用 |
| adapter-smoke | `backend\.venv\Scripts\python.exe backend\scripts\molizhishu_smoke_test.py --allow-paid-provider` | 单条模力指数 adapter 真实 HTTP，可能付费，不写业务库 |
| business-loop | `backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py --business-loop --allow-paid-provider` | 经 API 创建 `collection_source=molizhishu` Run，等待 worker、分析、PDF 报告 |

模力指数 adapter smoke（默认 dry-run，不加 `--allow-paid-provider` 不会调用真实 API）：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\molizhishu_smoke_test.py
backend\.venv\Scripts\python.exe backend\scripts\molizhishu_smoke_test.py --allow-paid-provider
```

生产 preflight + 可选 API / 业务闭环 smoke：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py
backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py --api-preflight --base-url http://127.0.0.1:8000
backend\.venv\Scripts\python.exe backend\scripts\run_production_smoke_test.py --business-loop --allow-paid-provider --base-url http://127.0.0.1:8000
```

### 上线验收观测（Task O10）

`run_api_full_test.py` 默认在 API 全量联调前输出 release checklist：配置摘要、/ready、Dramatiq 三队列深度、ProviderBatch 与 Agent LLM 聚合指标。

```powershell
backend\.venv\Scripts\python.exe backend\scripts\run_api_full_test.py --base-url http://127.0.0.1:8000
backend\.venv\Scripts\python.exe backend\scripts\run_api_full_test.py --release-checklist-only --base-url http://127.0.0.1:8000
```

全量联调脚本会在控制台输出 release checklist；如需保存报告，可按脚本参数或重定向另存到本地文件。

需先在 `.env` 配置 `MOLIZHISHU_ENABLED=true`、`MOLIZHISHU_API_TOKEN`；business-loop 另需 API/worker 已启动、Agent LLM 已配置。脚本输出已脱敏，不包含 token 或完整 prompt 回答正文。

上线前最小 smoke test：

1. `GET /api/geo-monitoring/health` 返回成功。
2. `GET /api/geo-monitoring/ready` 确认数据库和 Redis ready。
3. 创建项目、品牌、Prompt 集、平台配置。
4. `POST /api/geo-monitoring/runs` 创建运行。
5. Worker 日志能看到 `collection`、`analysis`、`report` 队列消费。
6. `POST /api/geo-monitoring/runs/{run_id}/reports` 生成 `pdf`。
7. 轮询 `GET /api/geo-monitoring/reports/{report_id}` 至 `status=completed`。
8. `GET /api/geo-monitoring/reports/{report_id}/download` 能下载 PDF。

前端仅在明确改动 `frontend/` 时验证：

```powershell
cd frontend
npm test
npm run build
```

## 当前文档入口

当前行为以代码、自动化测试和 API 契约为准。生产发布、运行链路与产品使用优先从以下文档进入：

监测侧：

- API 接口文档：[docs/API接口文档.md](./docs/API接口文档.md)
- 采集生命周期：[docs/geo-monitor/采集任务生命周期说明.md](./docs/geo-monitor/采集任务生命周期说明.md)
- 分析生命周期：[docs/geo-monitor/分析任务生命周期说明.md](./docs/geo-monitor/分析任务生命周期说明.md)
- 操作手册：[docs/geo-monitor/AI应用监测平台操作手册.md](./docs/geo-monitor/AI应用监测平台操作手册.md)
- 数据流转与设计：[docs/geo-monitor/数据流转说明.md](./docs/geo-monitor/数据流转说明.md)、[docs/geo-monitor/设计文档.md](./docs/geo-monitor/设计文档.md)
- 原型/API 映射：[docs/原型功能_API映射整合精简版.md](./docs/原型功能_API映射整合精简版.md)
- ER 图：[docs/geo-monitor/ER图.md](./docs/geo-monitor/ER图.md)
- 增量变更记录：[docs/change-notes/_integration-log.md](./docs/change-notes/_integration-log.md)
- 作品引用追踪：[前端对接接口文档](./docs/geo-monitor/作品引用追踪前端对接接口文档.md)、[生产环境实施说明](./docs/geo-monitor/作品引用追踪生产环境实施说明.md)、[总/实际双口径上线检查清单](./docs/geo-monitor/作品引用追踪总实际双口径上线检查清单.md)、[总/实际双口径变更记录](./docs/change-notes/work-citation-total-and-actual-metrics.md)、[监测域变更记录](./docs/change-notes/work-citation-tracking-monitoring-domain.md)、[投影并发优化变更记录](./docs/change-notes/work-citation-projection-concurrency-optimization.md)、[迁移设计](./docs/superpowers/specs/2026-08-10-work-citation-tracking-monitoring-domain-migration-design.md)
- 链接验活受控代理：[测试环境部署手册](./docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md)、[生产环境部署手册](./docs/geo-monitor/作品引用链接验活受控代理生产环境部署手册.md)、[开发设计](./docs/geo-monitor/作品引用链接验活受控代理开发设计.md)
- 应用内部可观测性：[设计说明](./docs/geo-monitor/observability/应用内部可观测性设计.md)、[接入与部署说明](./docs/geo-monitor/observability/接入与部署说明.md)、[Prometheus/Grafana 材料](./ops/observability/README.md)

GEO 生成与分析：

- API 接口文档：[docs/geo-generate/API接口文档.md](./docs/geo-generate/API接口文档.md)
- 功能变更记录：[docs/geo-generate/FEATURE_CHANGES.md](./docs/geo-generate/FEATURE_CHANGES.md)
- 规格与计划：`docs/geo-generate/品牌知识库/`、`docs/geo-generate/生成文章工作台/` 下按 `YYYY-MM-DD-中文功能名/` 组织的 `SPEC.md` / `PLAN.md`

运维与其他：

- 线上整改计划：[docs/superpowers/plans/2026-06-30-production-readiness-remediation.md](./docs/superpowers/plans/2026-06-30-production-readiness-remediation.md)
- Playwright 基础镜像运维手册：[docs/geo-monitor/Playwright本地基础镜像运维手册.md](./docs/geo-monitor/Playwright本地基础镜像运维手册.md)
- 代码审核要求：[docs/代码审核要求.md](./docs/代码审核要求.md)

已删除的 MVP、接口缺口清单、旧版原型映射、阶段性开发说明与过期 spec / plan 不再作为当前开发依据；确需审计时通过 Git 历史局部追溯。原 `docs/geo-platform_schema.sql` 历史空库快照与 `docs/PostgreSQL远程建表操作文档_无需部署代码.md` 已随文档整理删除，空库建表以 `scripts/init_geo_monitoring.sql` 加 Alembic 升级为准。

## 开发注意事项

- 外部平台 API 和 LLM 调用不得运行在数据库长事务内。
- 确定性统计指标必须由 SQL/Python 计算，LLM 不得生成或修改统计口径。
- 平台采集失败要相互隔离，运行允许进入 `partial_success`。
- 趋势比较必须限定同一 Prompt 集版本。
- 新增 API 文件必须在 `backend/app/geo_monitoring/api/__init__.py` 注册 router。
- 新增或改造接口需补齐自动化测试和 `docs/change-notes/` 变更片段，并按影响范围同步采集生命周期、操作手册、README、配置或部署说明；API 文档与原型映射总文档在集成阶段统一更新。
- 新增表、字段、索引、约束必须补 Alembic migration。
- 中文文档、源码、配置和命令输出统一按 UTF-8 处理，避免在 Windows 下写入乱码。
