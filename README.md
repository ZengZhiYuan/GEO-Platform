# GEO-Platform

GEO-Platform 用同一组问题向多个 AI 平台提问，记录原始回答和引用，统计品牌提及、排名、情感和信源表现。团队可以从看板追到具体回答，核实已发布作品有没有被引用，再结合品牌知识库、待优化问题和信源文章结构生成新文章。

后端提供两组 API。仓库里的 React 管理端目前只有 `/monitoring` 占位页和 404 页面，联调请使用 [Swagger UI](http://127.0.0.1:8000/docs) 或 API 客户端。

| 用途 | 默认前缀 | 主要能力 |
| --- | --- | --- |
| [AI 应用监测](./docs/API接口文档.md) | `/api/geo-monitoring` | 项目与问题集、采集与补录、对话记录、数据大盘、竞品与信源分析、品牌情感、作品引用追踪、报告和调度 |
| [GEO 生成与分析](./docs/geo-generate/API接口文档.md) | `/api/geo-generate` | 品牌知识库、素材与竞品管理、优化分析、信源文章骨架、周配置推送、文章生成与编辑 |

监测业务接口也支持 `/api/v1/geo-monitoring`。下文使用默认的 `API_PREFIX=/api`，完整路由与请求结构可从启动后的 [OpenAPI](http://127.0.0.1:8000/openapi.json) 查看。

[本地开发](#本地开发) · [第一次监测](#第一次监测) · [分析与作品引用](#分析与作品引用) · [报告](#报告生成与下载) · [生成文章](#品牌知识库与生成文章工作台) · [进程和调度](#后台进程与调度) · [部署与回滚](#后端部署发布与回滚) · [测试](#测试与验收) · [文档与源码](#文档与源码)

## 本地开发

后端使用 Python 3.11、FastAPI、SQLAlchemy、PostgreSQL、Redis 和 Dramatiq。API 接收请求，worker 从队列取任务执行，独立的 APScheduler 进程负责按时触发任务。只看接口文档可以先启动 API，跑采集和报告还要启动对应的 worker。

### 准备环境

以下 PowerShell 命令均从仓库根目录开始。使用 `backend/.venv`，首次创建可用 `uv`。开发依赖已包含运行依赖。已有 `.env` 时保留原文件，对照 [.env.example](./.env.example) 补齐配置。

```powershell
if (-not (Test-Path -LiteralPath .\backend\.venv)) {
    uv venv --python 3.11 --seed .\backend\.venv
}
.\backend\.venv\Scripts\python.exe -m pip install -r .\backend\requirements-dev.txt
if (-not (Test-Path -LiteralPath .\.env)) {
    Copy-Item -LiteralPath .\.env.example -Destination .\.env
}
```

准备独立的开发数据库和 Redis，在根目录 `.env` 中替换连接占位符。Compose 也使用外部 PostgreSQL、Redis，可选接入 Nacos。

| 配置 | 本地设置 |
| --- | --- |
| `APP_ENV`、`APP_DEBUG` | 使用 `dev`、`false` |
| `DATABASE_URL` | 指向已创建的 PostgreSQL 库，使用 `postgresql+psycopg2://`。应用和 Alembic 共用此配置 |
| `REDIS_URL`、`DRAMATIQ_BROKER` | 配置可访问的 Redis，队列使用 `redis`。`stub` 仅用于隔离测试 |
| `ID_SEGMENT_NAMESPACE` | 必填，取值 `10..99`。它区分不同环境生成的 12 位事实 ID。模板中的 `12` 仅作示例，互相迁移数据的环境须使用不同的已登记值 |
| `NACOS_ENABLED`、`SCHEDULER_ENABLED` | 本地可先设为 `false`，避免读取远端配置或自动触发任务 |

需要用 Chromium 生成 PDF 或抓取网页正文时，可安装项目依赖版本对应的浏览器。容器使用预先构建的基础镜像。

```powershell
.\backend\.venv\Scripts\python.exe -m playwright install chromium
```

### 初始化或升级数据库

先确认生效的 `DATABASE_URL` 指向开发库。`heads` 查看代码里的最新迁移，`current` 查看目标库已执行到哪一步。当前唯一迁移终点是 [`geo_monitoring_0070`](./backend/alembic/versions/20261210_0073-geo_monitoring_0070_xhs_title_matching.py)，为小红书作品标题匹配增加字段和索引。后续以[迁移目录](./backend/alembic/versions/)和 `heads` 输出为准。

```powershell
.\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini heads
.\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini upgrade head
.\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini current
```

- 空库可直接执行上述迁移。[旧建表 SQL](./scripts/init_geo_monitoring.sql) 只适用于空库，停在 `geo_monitoring_0055`。已经用它建库的环境继续执行 `upgrade head`，不要重复建表。
- `geo_monitoring_0058` 需要连接数据库，由 Python 重算问题集指纹。从空库执行 `upgrade head --sql` 会在此中断。仅查看 **0058 之后** 的 SQL 可用 `.\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini upgrade geo_monitoring_0058:head --sql`。这条命令不升级数据库。

### 启动 API 和监测 worker

在第一个终端启动 API。

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

在第二个终端启动本地监测 worker。下例消费采集、分析、报告和维护四个队列。其余队列和定时任务见[后台进程与调度](#后台进程与调度)。

```powershell
Set-Location .\backend
.\.venv\Scripts\dramatiq.exe app.worker.actors.collection app.worker.actors.analysis `
  app.worker.actors.report app.worker.actors.schedule_tasks `
  -Q collection analysis report maintenance --processes 2 --threads 1
```

| 检查 | 如何判断 |
| --- | --- |
| [监测健康检查](http://127.0.0.1:8000/api/geo-monitoring/health) | `data.status=ok` 表示 API 进程可响应 |
| [监测就绪检查](http://127.0.0.1:8000/api/geo-monitoring/ready) | 查看数据库、Redis、ID 分配、平台运行配置和可选 Nacos。`ready`、`degraded` 返回 HTTP 200，`not_ready` 返回 HTTP 503。`degraded` 时仍能用剩余号段分配 ID |
| [全局健康检查](http://127.0.0.1:8000/api/health) 与 [全局就绪检查](http://127.0.0.1:8000/api/ready) | 用于基础依赖排查。发布时还要检查监测就绪接口的 `data.platform_runtime.collection_ready` 和目标平台的 `ready_for_collection` |

### 可选的前端

[frontend](./frontend/) 使用 React 18、TypeScript、Vite 和 Ant Design。开发端口为 `5173`，`VITE_API_BASE_URL` 默认指向 `http://localhost:8000/api`。跨域联调时，在启动 API 的终端设置进程环境变量 `$env:CORS_ALLOWED_ORIGINS="http://localhost:5173"`。多个来源用英文逗号分隔，按浏览器实际地址填写。

```powershell
Set-Location .\frontend
npm ci
npm run dev
```

## 第一次监测

本节和后面的监测、报告示例中，接口路径均相对 `/api/geo-monitoring`。例如 `POST /runs` 的本地完整地址为 `http://127.0.0.1:8000/api/geo-monitoring/runs`，JSON 请求使用 `Content-Type: application/json`。

普通成功响应为 `{"code":0,"message":"success","data":{}}`，分页数据包含 `items`、`total`、`page`、`page_size`。请同时检查 HTTP 状态和业务 `code`。HTML 预览、文件导出等直接返回内容。

### 1. 确认平台和鉴权

- 通过 `GET /platforms?enabled=true&page_size=100` 查询数据库中启用的平台。运行时还会校验适配器、开关和凭证，缺少运行配置可能返回 `40908`。`GET /platform-endpoints` 提供平台端元数据。
- 模力指数需要 `MOLIZHISHU_ENABLED=true`、有效的 `MOLIZHISHU_API_TOKEN` 和服务地址。官方接口支持豆包、通义千问、腾讯元宝、DeepSeek 和 Kimi。按需配置各自的 `*_ENABLED`、`*_BASE_URL`、`*_MODEL` 和 `*_API_KEYS`，腾讯元宝使用 `YUANBAO_CREDENTIALS_JSON`。
- `API_AUTH_ENABLED=true` 时，两组业务 API 均要求 `Authorization: Bearer <token>`。`API_AUTH_TOKEN_MAP_JSON` 可指定令牌对应的租户和操作者，`API_AUTH_BEARER_TOKENS` 中的令牌使用默认租户。平台回调有独立的令牌校验。

### 2. 建项目并保存监测问题

用 `POST /projects:setup` 一次提交项目和监测设置。`monitor_setup.monitor_frequency` 必须是非空数组。这个例子只配置一个问题和一个平台，关闭了定时执行和创建后立即采集。

```json
{
  "project": {"project_name": "演出监测示例"},
  "monitor_setup": {
    "brand": {"brand_name": "示例剧场", "brand_words": ["示例剧场"]},
    "core_keywords": [{"keyword": "亲子演出"}],
    "ai_questions": [
      {"core_keyword": "亲子演出", "prompt_text": "周末适合带孩子看的演出有哪些？"}
    ],
    "selected_platform_codes": ["molizhishu_doubao_web"],
    "monitor_frequency": [
      {"name": "每周一上午", "cron_expr": "0 9 * * mon", "timezone": "Asia/Shanghai", "enabled": false}
    ]
  },
  "run_after_create": false
}
```

从响应取得 `data.project.id`。后续配置可按下表操作。

| 需求 | 入口与行为 |
| --- | --- |
| 修改监测设置 | `GET /projects/{project_id}/monitor-setup` 读取配置，按写入结构用 `PUT /projects/{project_id}/monitor-setup` 保存。更新时 `monitor_frequency` 缺省或传 `[]` 会保留原调度，非空数组按完整列表替换 |
| 准备问题 | `GET /prompt-library` 查询词库，`POST /prompt-library` 添加条目。`GET /projects/{project_id}/prompt-sets` 查询项目问题集版本。只改监测频次不会生成新版本 |
| 生成候选内容 | `POST /ai/brand-words:generate`、`POST /ai/competitors:generate`、`POST /ai/questions:generate` 只返回候选。品牌词和问题在模型不可用时可使用规则生成，竞品生成依赖模型 |
| 管理项目 | `GET /projects/overview` 查看概览，`PUT /projects/orders` 批量设置展示顺序，`GET /projects/{project_id}/delete-check` 查看删除会影响哪些数据 |

旧入口 `POST /projects` 返回 HTTP 200、业务码 `40058`，不会创建项目。`run_after_create=true` 会按默认采集源模力指数启动运行，使用官方平台时请单独发起下一步。

### 3. 创建一次采集运行

**真实采集、模型分析和外部正文服务可能计费。** 确认测试范围和费用授权后，向 `POST /runs` 提交以下请求之一，将 `project_id` 换成上一步返回的 ID。项目须处于 `active`、未暂停监测，且激活的问题集中至少有一个启用的问题。

**模力指数**是默认采集源。省略 `platform_codes` 时先使用项目默认平台，项目未设置默认平台时才选择该采集源下全部启用的平台。

```json
{
  "project_id": 1,
  "collection_source": "molizhishu",
  "platform_codes": ["molizhishu_doubao_web"],
  "provider_mode_by_platform": {"molizhishu_doubao_web": "search"},
  "provider_screenshot": 0,
  "region_code": "110000"
}
```

- 模式须在该平台支持的范围内。`provider_screenshot` 允许整数 `0`、`1`、`2`，依次采用请求显式值、项目值、`MOLIZHISHU_DEFAULT_SCREENSHOT`。区域编码可从 `GET /providers/molizhishu/regions` 查询。
- 默认按批次提交，`MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS` 控制单批子任务数。轮询由 `COLLECTION_MOLIZHISHU_MAX_POLLS` 和 `COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS` 控制。
- 使用回调时，启用 `MOLIZHISHU_CALLBACK_ENABLED` 并配置 `MOLIZHISHU_CALLBACK_TOKEN`。回调地址取请求中的 `provider_callback_url`，省略时可由 `REPORT_PUBLIC_BASE_URL` 拼接。`POST /provider-callbacks/molizhishu` 优先读取 `X-Callback-Token`，兼容 `?token=`。建议使用请求头，避免在 URL 中暴露令牌。

**官方采集**须显式传入 `collection_source=official`。示例项目的默认平台属于模力指数，因此同时指定已启用的官方平台 `qwen`。

```json
{
  "project_id": 1,
  "collection_source": "official",
  "platform_codes": ["qwen"]
}
```

同一次运行不能混用两类平台。新请求使用 `collection_source=aidso` 或旧字段 `aidso_thinking_enabled_by_platform` 会返回 `422`，历史运行仍可查询。

### 4. 查看进度和处理失败

`POST /runs` 返回的 `data.id` 是本次运行 ID。系统为每个「问题 × 平台」组合创建一条 `Observation`，记录回答、引用和处理状态。每次实际采集尝试由 `CollectionAttempt` 单独记录，重试次数不会增加问题数。

| 操作 | 接口与效果 |
| --- | --- |
| 轮询进度 | `GET /runs/{run_id}/progress` 查看采集进度，`GET /runs/{run_id}` 分别查看 `collection_status`、`analysis_status` 和 `report_status` |
| 核实回答 | `GET /runs/{run_id}/answers`、`GET /answers/{answer_id}`。`answer_id` 是 12 位 Observation ID。旧的 `GET /runs/{run_id}/query-tasks` 和 `GET /runs/{run_id}/tasks` 仅返回空分页 |
| 暂停后续监测 | `POST /projects/{project_id}/pause` 阻止新运行和项目定时监测，保留历史数据。恢复用 `POST /projects/{project_id}/resume` |
| 取消本次运行 | `POST /runs/{run_id}/cancel` 保留运行记录 |
| 停止并移除本次监测 | `POST /runs/{run_id}/stop-monitoring` 仅适用于正在采集的模力指数运行。系统软删除运行及相关业务记录，停止后续分析和报告，并异步请求上游停止。已分配的子任务仍可能完成并计费 |
| 补录失败结果 | `POST /runs/{run_id}/backfill-failed-collections` 面向采集部分成功或失败、分析既未排队也未运行的模力指数运行。按已有第三方任务和子任务 ID 查询结果，重复提交会复用进行中的补录任务 |
| 旧重试入口 | `POST /runs/{run_id}/retry-failed` 对未取消运行返回 `retried_count=0`，不会重新派发采集。已取消的运行返回 `40040` |

## 分析与作品引用

### 判断分析结果能否使用

1. 采集结束且没有仍在处理的第三方请求后，系统会为取得有效回答的运行自动安排分析。没有有效回答时，分析标记为 `skipped`。部分平台失败时，运行可进入 `partial_success`。
2. 分析阶段整理品牌和引用事实、分类信源、提取品牌情感。模力指数的目标品牌评价词来自采集时保存的 `keywordEvaluations`，官方采集通过模型提取并校验原文证据。
3. 手工重跑用 `POST /runs/{run_id}/analyze`，需要完整的 `AGENT_LLM_*` 配置。`queued=true` 只表示已入队。轮询运行详情，查看 `analysis_status`。执行记录见 `GET /runs/{run_id}/agent-executions`，模型失败日志见 `GET /runs/{run_id}/llm-call-logs`。
4. `GET /runs/{run_id}/analysis`、看板和趋势查询按保存的事实用 SQL 和 Python 计算指标。模型负责语义判断，提及率、排名等数值由程序计算。

**采集完成后看板仍没有数据时**，先查运行详情的 `status` 和 `analysis_status` 是否都为 `completed` 或 `partial_success`。再看总览的 `data_scope.run_ids`，确认本次运行是否计入。数据库里的 `geo_monitor_run` 还须有完成时间和完整的版本信息，且 `fact_integrity_status=passed`（回答、品牌和引用事实已通过完整性检查）。

看板指定 `run_id` 时查单次运行。未指定运行和时间范围时，总览取最新合格运行。指定时间范围时，以范围内最新合格运行为基准，只合并问题集版本、目标品牌范围、采集源、标准化版本和指标版本一致的数据。按项目时区划分日期，**同一天有多次符合条件的运行时，先合并回答再计算比率**。情感查询还检查情感分析版本。

| 要查的内容 | 代表接口 |
| --- | --- |
| 数据大盘、趋势、问题筛选 | `GET /projects/{project_id}/dashboard/overview`、`GET /projects/{project_id}/trends`、`GET /projects/{project_id}/analysis-filter-options` |
| AI 对话与导出 | `GET /projects/{project_id}/conversation-questions`、`GET /projects/{project_id}/conversation-questions/export`，支持 CSV 和 XLSX |
| 竞品与平台品牌排名 | `GET /competitor-analysis`、`GET /projects/{project_id}/provider-brand-rankings` |
| 信源、链接与导出 | `GET /projects/{project_id}/source-analysis`、`GET /projects/{project_id}/source-analysis/source-urls`、`GET /projects/{project_id}/source-analysis/export`（CSV） |
| 品牌情感与评价词证据 | `GET /brand-sentiment/overview`、`GET /brand-sentiment/phrases/answers`。开启 `SENTIMENT_SOURCE_ENABLED` 后可用 `GET /brand-sentiment/phrases/sources` 和 `GET /brand-sentiment/phrases/sources/summary` |

品牌自然提及和排名主要看问题中未带目标品牌的有效回答。正负情感出现率以实际提到目标品牌、品牌分析成功的有效回答为分母。比率和平均排名通常返回十进制字符串，无分母时为 `null`。详见[分析任务生命周期](./docs/geo-monitor/分析任务生命周期说明.md)。

查询评价词对应的回答、来源和来源摘要时，传入 `project_id` 和至少一个 `normalized_phrase`。查多个词时重复传递同名查询参数。开启溯源后，新分析会解析证据中的引用，历史数据需另行回填，见[评价词来源接口](./docs/geo-monitor/来源文章分析前端对接接口文档.md)。

### 跟踪已发布作品

`WORK_CITATION_TRACKING_ENABLED` 默认关闭，关闭时相关接口返回业务码 `40400`。开启后可在 `/projects/{project_id}/citation-tracking` 下管理作品、批量导入和修改链接，查询概览、明细、证据和趋势，导出 Excel。常用入口是 `GET /projects/{project_id}/citation-tracking/summary` 和 `GET /projects/{project_id}/citation-tracking/works/{work_id}/citations`。

- **总引用**统计匹配到作品的回答，**实际引用**只统计其中有 `is_citation=true` 的回答，使用 `actual_` 字段。同一作品在同一回答中命中多个来源，每种口径最多计一次。
- 先看 `query_scope.status`。`complete` 表示覆盖整个请求区间，`partial` 只覆盖 `calculated_period` 标明的部分，`unavailable` 表示暂时无法统计。后者的引用计数为 `null`，不能显示为 0。
- 默认按 URL 和有效别名匹配。`WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS` 可指定项目，只有作品和引用都来自小红书时才按整理后的完整标题精确匹配。标题为空、不一致或同名有歧义时不命中，也不回退到 URL。
- 切换小红书规则还要统一各进程配置、重建历史数据并核对后发布。出现 `matching_policy_mismatch` 或 `matching_rebuild_pending` 时按[生产实施说明第 11 节](./docs/geo-monitor/作品引用追踪生产环境实施说明.md)排查。
- 开启链接检查后，首次检查前作品保持 `checking`。检查任务有独立的队列和代理，链接状态与引用次数分别展示。

## 报告生成与下载

### 单次运行报告

分析达到 `completed` 或 `partial_success` 后可预览和生成报告，未达到时返回 `40920`。分析完成或重跑分析都不会自动创建单次报告。

1. 只看内容时，调用 `GET /runs/{run_id}/reports/preview` 获取 HTML。预览由 `REPORT_PREVIEW_ENABLED` 控制。
2. 需要保存时，调用 `POST /runs/{run_id}/reports`，请求体可用 `{"formats":["md","html","pdf"]}`。传 `{}` 默认生成 Markdown 和 HTML。每种格式有独立的 `data.reports[].id`。
3. 轮询 `GET /reports/{report_id}` 或 `GET /runs/{run_id}/reports`。新报告由 `worker-report` 渲染并上传对象存储（OSS）。验收时确认 `status=completed` 且有 `oss_id`。失败时查看 `error_message` 和报告 worker 日志。

`GET /reports/{report_id}/download` **目前只支持有本地相对路径的已完成历史报告**。未完成返回 `40921`，仅存于 OSS 的报告返回 HTTP 409、业务码 `40922`。`REPORT_STORAGE_DIR` 用于兼容历史文件。删除或过期清理新报告不会删除 OSS 对象。

单次 PDF 默认由 Playwright 驱动 Chromium 打印 HTML。`REPORT_PDF_ENGINE` 可改用 `reportlab`，`REPORT_PDF_ENABLE_FALLBACK` 控制 Chromium 失败时是否回退。浏览器路径和超时分别由 `REPORT_CHROMIUM_EXECUTABLE_PATH`、`REPORT_PDF_RENDER_TIMEOUT_MS` 配置。

### 周期报告与报告中心

| 操作 | 说明 |
| --- | --- |
| `POST /projects/{project_id}/reports/periodic` | 传 `report_type`、`period_start`、`period_end` 和可选 `template_code`。默认 `structured` 支持周、月、季、年报，生成 PDF。`competitive_periodic_v2` 仅支持 `weekly`，新报告为自包含的交互式 HTML |
| `POST /projects/{project_id}/reports/periodic/preview` | 仅支持 `competitive_periodic_v2`。直接返回 HTML，不创建报告、不入队、不上传 OSS，也不调用模型 |
| `GET /projects/{project_id}/reports` | 报告中心，支持分页和状态筛选。传入任一时间边界时只返回与查询区间相交的周期报告 |
| `GET /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2` | 读取项目订阅，使用同一路径的 `PUT` 更新订阅开关和问题范围 |

周期按上海时间的自然周、月、季或年划分，接口提交 UTC 时间，包含起点、不包含终点。例如上海时间 2026 年 12 月 7 日零点至 14 日零点的竞争周报，可用下面的请求体预览或创建。

```json
{
  "template_code": "competitive_periodic_v2",
  "report_type": "weekly",
  "period_start": "2026-12-06T16:00:00Z",
  "period_end": "2026-12-13T16:00:00Z"
}
```

- 订阅批次默认处理所有有效且未删除的 `active` 项目，显式关闭订阅的项目跳过。周期内没有可用数据时返回 `no_data`。竞争周报默认复用已有记录，传 `force_regenerate=true` 会按受理时的最新数据重新确定范围，创建新版本并保留旧版。
- 周报的「工作说明」「大模型变化情况」「下周工作重点」分别自动归纳。单项失败时，该项改用事实摘要或规则建议。`WEEKLY_OPERATIONS_CONFIRM_*` 只控制兼容的人工材料确认入口。
- 第 3 章信源优化建议另有校验。有已发布作品引用证据时，需检查 `REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED` 和 `AGENT_LLM_*`。建议生成或校验最终失败会使报告失败。没有相应事实时，该章说明原因。

## 品牌知识库与生成文章工作台

本节路径均相对 `/api/geo-generate/projects/{project_id}`。生成域模型使用 `GEO_GENERATE_LLM_*`，知识库向量服务使用 `GEO_GENERATE_KB_*`，素材和报告共用 `OSS_*`。

| 步骤 | 调用方式与结果 |
| --- | --- |
| 整理品牌素材 | `POST /brand-kb/materials` 登记素材并确认 OSS。`POST /brand-kb/materials/{material_id}/parse` 另用 `multipart/form-data` 的 `file` 字段提交 TXT、Markdown 或 DOCX，同步解析。`GET /kb-tasks` 查询处理记录 |
| 维护知识 | `GET /brand-kb/knowledge-items` 读取知识项，`PUT /brand-kb/knowledge-items` 按完整 Markdown 文档保存。`POST /brand-kb/ai-summaries` 执行 AI 归纳。另支持品牌形象、图片组、图片、链接、竞品同步和别名生成 |
| 找到待优化问题 | `POST /optimization-analysis-runs` 触发分析，`GET /optimization-issues` 查看结果。存在待优化问题时，生成优化理由需要开启 `GEO_GENERATE_OPTIMIZATION_REASON_ENABLED` 并配置生成域模型 |
| 分析信源文章结构 | `POST /skeleton-analysis-runs` 触发骨架分析，按信源与文章类型整理写作指南。`POST /skeleton-analysis-runs/{run_id}/week-config-push` 可手工推送周配置 |
| 生成与编辑 | `POST /article-config-candidates` 选择发布配置，`POST /generate-articles` 批量异步生成。`GET /articles` 查看进度，`GET /articles/{article_id}` 查看单篇，支持同路径 `PUT` 编辑与 `DELETE` 删除 |

文章生成时读取有效的品牌文本知识和最新可用的对应骨架，生成阶段不抓取外部网页。每篇文章独立处理，一篇失败不回滚同批其他文章。`GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS` 默认限制为 25 步，`GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS` 默认限制为 1800 秒。

### 骨架分析如何取数

- 仅选取问题中未带目标品牌的引用，候选域名由 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 控制。即使配置中包含 `xiaohongshu.com`，当前仍排除小红书。这个限制只影响骨架生成，监测域仍可追踪小红书作品引用。
- 知乎和抖音的指定域名通过 EveryInfra 获取正文，需要 `EVERYINFR_APIKEY`。缺少密钥或请求失败时，该 URL 获取失败，不再尝试爬虫。其他入选站点通常先用 HTTP 和 Trafilatura 抽取正文，必要时用 Playwright。正文缓存默认保留 7 天。
- 骨架生成结束后，独立的 `run_analysis` 任务生成整体分析理由。`GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS` 默认 **500000 个字符**，创建运行时保存当时配置，调整默认值不会改变旧运行。实际可发送长度还取决于模型上下文窗口。
- 配齐 `GEO_GENERATE_COPYWRITING_*` 后才会向文案中台自动推送。骨架已生成但未推送时，检查 `analysis_reason`、`geo_skeleton_task` 中 `kind=run_analysis` 的错误摘要以及推送记录。整体分析失败不会改写已结束的骨架运行状态。

详细请求字段见[生成域 API](./docs/geo-generate/API接口文档.md)和[工作台接口](./docs/geo-generate/生成文章工作台/API接口文档.md)，近期行为变化见[功能变更记录](./docs/geo-generate/FEATURE_CHANGES.md)。

## 后台进程与调度

### Worker 对照表

[docker-compose.yml](./docker-compose.yml) 将 11 个队列分给 9 个 worker 服务。任务已经入队但状态一直没变时，先查对应服务是否运行，再查该服务的日志。

| Compose 服务 | 消费队列 | 默认进程数 × 每进程线程数 | 职责 |
| --- | --- | --- | --- |
| `worker-collection` | `collection` | 4 × 2 | 采集、第三方批次提交与轮询、定时监测、失败补录 |
| `worker-analysis` | `analysis` | 1 × 1 | 信源分类、情感分析、事实完整性巡检 |
| `worker-report` | `report` | 1 × 1 | 单次和周期报告、订阅批次、渲染及 OSS 上传 |
| `worker-work-tracking` | `work_tracking` | 2 × 4 | 将回答与作品匹配，更新引用事件和日汇总，恢复未完成任务 |
| `worker-work-link-check` | `work_link_check` | 1 × 4 | 通过受控代理检查作品链接 |
| `worker-analytics-cache` | `analytics_cache` | 1 × 1 | 执行手工投递的看板缓存预热任务 |
| `worker-geo-generate` | `optimization_analysis`、`skeleton_analysis`、`article_generation` | 1 × 1 | 优化分析、骨架任务规划与恢复、文章生成 |
| `worker-skeleton-task` | `skeleton_task` | 2 × 1 | 骨架分类、组合和整体分析 |
| `worker-maintenance` | `maintenance` | 1 × 1 | 扫描可补录运行，清理模型调用失败日志和调度执行日志 |

本地联调生成域时，在两个独立终端分别启动下列进程。骨架任务每进程保持 1 个线程，报告 worker 也建议单线程。调整进程数或线程数后重启对应服务。

```powershell
Set-Location .\backend
.\.venv\Scripts\dramatiq.exe app.worker.actors.optimization_analysis `
  app.worker.actors.skeleton_analysis app.worker.actors.article_generation `
  -Q optimization_analysis skeleton_analysis article_generation --processes 1 --threads 1
```

```powershell
Set-Location .\backend
.\.venv\Scripts\dramatiq.exe app.worker.actors.skeleton_analysis `
  -Q skeleton_task --processes 2 --threads 1
```

### 定时任务

本地需要自动执行时，先确认所连数据库中的任务与费用范围，再设置 `SCHEDULER_ENABLED=true` 并单独启动。Compose 的 `scheduler` 服务已显式启用该开关。

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m app.scheduler.main
```

调度器默认每 30 秒同步 `geo_schedule`（`SCHEDULER_POLL_SECONDS`）。项目监测频次来自项目设置，可通过 `GET /api/geo-monitoring/projects/{project_id}/schedules` 查看。10 个平台任务的默认时间见[平台任务定义](./backend/app/scheduler/platform_schedules.py)，实际以数据库中启用的记录为准。

| 触发时间 | 默认任务 |
| --- | --- |
| 周日 22:00 | `skeleton_analysis.daily` 执行每周骨架分析，周配置从次日周一开始 |
| 周一 06:00、07:00 | 依次触发优化分析和上一个自然周的竞争订阅报告 |
| 每日 03:15、03:30 | 依次清理模型失败日志、调度执行日志，使用 `SCHEDULER_TIMEZONE` |
| 每日 04:00、08:00 | 依次维护作品引用、检查当天零点计划触发且符合补录条件的模力指数运行 |
| 每 60 秒、每 900 秒 | 每 60 秒检查未完成的骨架与作品引用任务，每 900 秒巡检事实完整性 |

除日志清理跟随部署时区外，上表固定时刻均使用 `Asia/Shanghai`。`GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS` 控制取数窗口，默认 7 天。定时骨架批次跳过已有 `pending` 或 `running` 骨架任务的项目，当前代码还[排除了项目 196](./backend/app/geo_generate/services/skeleton/pipeline.py)。

缺少平台调度记录时，可在核对目标数据库后执行下面的维护命令。**它会写库并启用缺失的任务**，保留已有设置。发布后检查 `next_run_at`、同步错误和 `geo_schedule_execution_log`。调度成功只说明任务已派发，最终结果需查看运行、报告或生成任务自身的状态。

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m app.scheduler.migrate_legacy_schedule_settings --mode create-missing
```

## 关键配置

完整配置见 [.env.example](./.env.example)，必填项和取值范围以 [Settings](./backend/app/core/config.py) 为准。真实账号、密钥和令牌只放在本地 `.env`、Nacos 或密钥管理系统中。不要提交配置实值或在日志中打印完整配置。

### 配置来源与生效时间

- 默认 `NACOS_ENABLED=false`。开启时用本地环境变量或 `.env` 提供 `NACOS_SERVER_ADDRESSES`、命名空间、分组、数据 ID 和认证信息。Nacos 下发的业务配置使用 `KEY=VALUE` 格式，优先级为 Nacos、进程环境变量、`.env`、代码默认值。启动时拉取失败或内容为空会阻止启动。
- API 进程监听 Nacos 更新，校验通过后重新加载设置。修改数据库连接、队列、进程参数或 `.env` 后应重启相关进程。容器环境变量有变化时需重建对应容器。涉及多个进程的配置应逐一确认 API、worker、scheduler 和 `state-exporter` 使用相同值。
- `HTTP_REQUEST_LOG_ENABLED` 控制请求日志，`HTTP_REQUEST_LOG_SENSITIVE_FIELDS` 可追加脱敏字段。`LLM_FAILURE_LOG_ENABLED` 控制模型失败审计。排障时优先通过请求 ID、运行 ID 和 `GET /api/geo-monitoring/llm-call-logs` 定位。

### 生产启动检查

使用 `APP_ENV=prod`。除数据库、Redis、已登记的 `ID_SEGMENT_NAMESPACE` 和已启用平台的有效凭证外，启动还会校验下列条件。

| 范围 | 必须满足的条件 |
| --- | --- |
| 队列 | `DRAMATIQ_BROKER=redis` |
| 监测分析 | `AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY`、`AGENT_LLM_MODEL` 均非空 |
| 生成与知识库 | `GEO_GENERATE_LLM_BASE_URL`、`GEO_GENERATE_LLM_API_KEY`、`GEO_GENERATE_LLM_MODEL`、`GEO_GENERATE_KB_BASE_URL` 均非空 |
| 对象存储 | `OSS_BASE_URL`、`OSS_CLIENT_ID`、`OSS_USERNAME`、`OSS_PASSWORD`、`OSS_RSA_PUBLIC_KEY` 齐全，公钥可解析 |
| 启用模力指数 | 进程环境中显式提供 `MOLIZHISHU_ENABLED`、`MOLIZHISHU_API_TOKEN`、`MOLIZHISHU_PROVIDER_BATCH_ENABLED`。Compose 通过 `env_file` 注入根目录 `.env` |
| 启用分析缓存 | 配置独立的 `ANALYTICS_CACHE_REDIS_HOST`、`ANALYTICS_CACHE_REDIS_USERNAME` 和 `ANALYTICS_CACHE_REDIS_PASSWORD`。主机不能使用本机或测试地址 |
| 启用链接检查 | 开启作品追踪，配置受控代理和签名密钥文件，并满足[链接验活受控代理部署](#链接验活受控代理部署)的要求 |

**鉴权需要单独确认。** `API_AUTH_ENABLED` 默认关闭，设置 `APP_ENV=prod` 不会自动打开它。发布前确认网关或应用已执行访问控制，并核实跨租户请求会被拒绝。应用鉴权关闭时，业务路由以匿名上下文处理请求。

### 分析缓存和作品引用汇总

- `ANALYTICS_CACHE_ENABLED` 默认关闭。开启后，标准 7 天和 30 天页面首次未命中时从数据库计算并写入独立 Redis，`ANALYTICS_CACHE_TTL_SECONDS` 固定为 `604800`。分析结束不会自动预热。需要预热时，先用 `.\backend\.venv\Scripts\python.exe .\backend\scripts\warm_analytics_cache.py --dry-run` 查看范围，去掉 `--dry-run` 才会向 `analytics_cache` 队列投递任务。缓存故障可关闭开关，查询回到数据库。
- 作品引用汇总由 `work_tracking` 队列写入。先备份，保持汇总读取关闭，按[作品引用追踪生产实施说明](./docs/geo-monitor/作品引用追踪生产环境实施说明.md)核查链接哈希、历史覆盖和旧任务，分阶段启用 `WORK_CITATION_PROJECTION_ENABLED`、作品处理状态与并发控制。完成回填、对账和容量验证后再开启读取。回滚优先关闭 `WORK_CITATION_PROJECTION_READ_ENABLED`，保留历史事件与汇总表。另见[总引用与实际引用上线检查](./docs/geo-monitor/作品引用追踪总实际双口径上线检查清单.md)和[小红书规则切换说明](./docs/change-notes/work-citation-xhs-title-matching.md)。

## 后端部署、发布与回滚

[Dockerfile](./Dockerfile) 构建后端共用镜像。[Compose](./docker-compose.yml) 编排 API、9 个 worker、scheduler、单实例 `state-exporter` 和受控代理 `link-check-proxy`。数据库和 Redis 需独立提供。前端、Nacos、Prometheus 和 Grafana 按需单独部署。

### 发布准备

1. **备份数据库和报告目录**，确认目标版本的迁移与旧应用是否兼容。涉及删列、改表名或历史数据重算时，先在隔离库演练并安排停写窗口。
2. 构建节点预先准备 `GEO_PLAYWRIGHT_BASE_IMAGE`，默认 `geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1`。其中包含 Chromium 和中文字体。缺失时 Jenkins 会中止，准备步骤见 [Playwright 基础镜像手册](./docs/geo-monitor/Playwright本地基础镜像运维手册.md)。
3. 核对数据库连接上限。作品汇总 worker 默认 2 进程/4 线程，链接检查 worker 默认 1 进程/4 线程。每个汇总进程为 4 个线程和状态回写至少预留 5 个连接。按所有副本与进程累加 `pool_size + max_overflow`（`DB_POOL_SIZE` 和 `DB_MAX_OVERFLOW`），加上运维保留连接后不能超过 PostgreSQL 的 `max_connections`。
4. 即使链接检查业务开关关闭，Compose 解析也要求 `LINK_CHECK_PROXY_IMAGE` 和 `LINK_CHECK_DEADLINE_KEYS_FILE` 非空。首次部署先完成下方的代理准备。应用容器访问外部中间件时使用容器可达的主机地址。

### 链接验活受控代理部署

完整操作见[测试环境手册](./docs/geo-monitor/作品引用链接验活受控代理测试环境部署手册.md)与[生产环境手册](./docs/geo-monitor/作品引用链接验活受控代理生产环境部署手册.md)。首次部署使用 Linux Docker Engine 和 Compose 2.33.1 及以上，先确认三个专用网段 `172.30.249.0/29`、`172.30.250.0/29`、`172.30.251.0/29` 无路由冲突。

1. 保持 `WORK_TRACKING_LINK_CHECK_ENABLED=false`。准备已批准的固定镜像摘要、宿主机签名密钥文件和 `LINK_CHECK_FIREWALL_BACKEND`。密钥只挂载给代理与专用 worker。
2. Jenkins 设置 `LINK_CHECK_BOOTSTRAP_ONLY=true`，只启动代理并建立网络。由管理员安装防火墙规则，通过 `link-check-egress.service` 生成 `/etc/link-check-proxy/firewall.ready`。禁止手工伪造就绪文件。
3. 确认 `check-ready` 通过，再以 `LINK_CHECK_BOOTSTRAP_ONLY=false` 正常发布。专用 worker 启动前会检查防火墙就绪文件，业务开关关闭时也要通过这一步。
4. 验证固定网络端点、代理健康、请求签名、内网访问拦截和总超时后，再开启业务。生产还要求 `WORK_CITATION_TRACKING_ENABLED=true`、`WORK_TRACKING_LINK_CHECK_PROXY_URL`、容器内的 `WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE` 以及 `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=true`、`WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true`。

代理超时、限流或网络拒绝只说明此次请求失败，不能据此断定作品链接已失效。回退时先关链接检查并排空在途请求，再按手册停止代理和移除专用 worker，最后才可由管理员卸载防火墙规则。

### 发布顺序与回滚

[测试流水线](./Jenkinsfile) 校验所选 Tag、构建提交与 `origin/test` 一致。[生产流水线](./Jenkinsfile.prod) 使用选定 Tag 离线传输并校验镜像，部署工作树、Compose 和迁移必须与该 Tag 一致。生产使用测试流水线已批准的代理镜像摘要。若服务器有已跟踪文件的未提交改动，先处理差异，保留 `.env` 和运维文件。

常规发布顺序为构建并检查镜像、检查防火墙和运行中任务、暂停后台服务、执行迁移、启动代理、启动拆分 worker/scheduler，最后切换 API。手工分步启动时，先 worker-geo-generate 与 worker-skeleton-task，再 Scheduler，最后切 API。Jenkins 将后台服务作为一组启动，切流前还需确认各队列已有消费者。

以下命令用于**已完成代理初始化的独立演练环境**。生产按流水线执行。先在构建节点检查配置并构建共用镜像。

```bash
docker compose config --quiet
docker compose build api
```

在已加载同一版本镜像的演练主机上，确认防火墙检查通过、数据库已备份、写入已暂停，且采集、分析和报告均无运行中任务。下列 Bash 命令会停后台服务、升级数据库并启动新版本。

```bash
set -e
workers=(
  worker-collection worker-analysis worker-report worker-work-tracking
  worker-work-link-check worker-analytics-cache worker-geo-generate
  worker-skeleton-task worker-maintenance
)
docker compose config --quiet
docker compose stop scheduler state-exporter "${workers[@]}"
docker compose run --rm -T api python -m alembic -c backend/alembic.ini upgrade head
docker compose run --rm -T api python -m alembic -c backend/alembic.ini current
docker compose up -d --no-build --pull never link-check-proxy
docker compose up -d --no-build --pull never "${workers[@]}" state-exporter
docker compose up -d --no-build --pull never scheduler
docker compose up -d --no-build --pull never api
```

发布后查看服务与日志，并按[测试与验收](#测试与验收)检查实际结果。

```bash
docker compose ps
docker compose logs --tail=100 api worker-collection worker-analysis worker-report
docker compose logs --tail=100 scheduler worker-maintenance state-exporter
```

应用回滚优先回滚镜像，不自动 downgrade 数据库。先确认旧镜像兼容当前表结构，代码和 Compose 一并对齐目标版本。平台故障时可将对应开关设为 `*_ENABLED=false`，同步数据库平台启用状态并重启相关服务。未经数据影响确认，不要执行 `docker compose down -v`，它会删除历史报告和文章生成轨迹对应的数据卷。

### 运行监控

| 组件 | Compose 宿主机回环端口 | 使用说明 |
| --- | --- | --- |
| API | `19190` | `GET /metrics` 默认关闭。开启 `METRICS_ENABLED` 后须配置至少 32 字符的独立 `METRICS_TOKEN`。主端口和专用端口均使用 Bearer 鉴权 |
| Worker | `19191`、`19192`、`19194` 至 `19199` | 各服务独立导出 Dramatiq 指标。隔离网络中的 `worker-work-link-check` 不开放宿主机指标端口 |
| Scheduler | `19200` | 观察同步心跳、调度错误、延迟和执行情况 |
| `state-exporter` | `19201` | 单实例刷新队列、每日采集与分析、每周报告和定时任务的业务结果，`/healthz` 检查进程健康 |

每日运行统计只纳入当前未暂停监测的项目，采集和分析分别计数。周报面板按最新未删除版本统计份数。缺少调度证据或采集快照过期时按未知处理，不能据此判断所有任务已完成。详见[监控接入与部署](./docs/geo-monitor/observability/接入与部署说明.md)、[每周报告监控](./docs/geo-monitor/observability/每周报告监控增量部署与验收.md)和 [Prometheus / Grafana 配置](./ops/observability/README.md)。

## 测试与验收

### 后端回归

从仓库根目录按改动范围选择命令。常规测试使用 SQLite、模拟队列、模拟 HTTP 和测试模型。需要 PostgreSQL 的集成测试使用单独的 `MIGRATION_TEST_DATABASE_URL`，只指向可丢弃的测试库。

```powershell
# 后端完整回归
.\backend\.venv\Scripts\python.exe -m pytest -q .\backend\tests

# 专项回归
.\backend\.venv\Scripts\python.exe -m pytest -q .\backend\tests\geo_monitoring
.\backend\.venv\Scripts\python.exe -m pytest -q .\backend\tests\geo_generate
.\backend\.venv\Scripts\python.exe -m pytest -q .\backend\tests\test_deployment_contract.py
```

Windows 上报告测试需要独立临时目录时，可追加 `--basetemp .pytest-tmp-reports`，选择没有其他文件的专用路径。前端改动可在 `frontend/` 执行 `npm test` 和 `npm run build`。

### 发布验收

在带源码和 `backend/.venv` 的环境中运行脚本，生产镜像不包含 `backend/scripts/` 和测试。下面两项不会发起付费采集。

```powershell
# config preflight
.\backend\.venv\Scripts\python.exe .\backend\scripts\run_production_smoke_test.py
.\backend\.venv\Scripts\python.exe .\backend\scripts\run_production_smoke_test.py --api-preflight --base-url http://127.0.0.1:8000
```

1. 默认预检针对模力指数和监测模型。未启用模力指数或缺少其令牌时可能返回非零，单独使用官方采集的环境应核对目标平台配置。
2. `--api-preflight` 检查探针能否返回预期结构，HTTP 503 也可能被脚本接受。另查 `GET /api/geo-monitoring/ready` 的 HTTP 状态、`data.status`、`data.platform_runtime.collection_ready` 和目标平台配置。
3. 获得真实调用授权后，按[第一次监测](#第一次监测)创建小范围运行，核实原始回答、有效回答数、分析状态和看板数据，再按[报告生成与下载](#报告生成与下载)核实预览、完成状态和 `oss_id`。
4. [现有脚本](./backend/scripts/run_production_smoke_test.py)的 `--business-loop` 仍调用已关闭的 `POST /projects`，且要求通过本地下载接口获取新 PDF。不能用它判断当前端到端流程是否通过。`--adapter-smoke` 和 `--business-loop` 均要求 `--allow-paid-provider`，可能产生费用。

## 文档与源码

| 主题 | 源码与文档 |
| --- | --- |
| 应用入口 | [FastAPI 与探针](./backend/app/main.py) · [路由注册](./backend/app/api/router.py) · [配置与基础设施](./backend/app/core/) · [数据库迁移](./backend/alembic/) |
| 监测 | [监测源码](./backend/app/geo_monitoring/) · [接口文档](./docs/API接口文档.md) · [操作手册](./docs/geo-monitor/AI应用监测平台操作手册.md) · [原型与接口映射](./docs/原型功能_API映射整合精简版.md) |
| 数据处理 | [采集生命周期](./docs/geo-monitor/采集任务生命周期说明.md) · [分析生命周期](./docs/geo-monitor/分析任务生命周期说明.md) · [数据流转](./docs/geo-monitor/数据流转说明.md) · [ER 图](./docs/geo-monitor/ER图.md) |
| 作品引用与报告 | [作品引用追踪接口](./docs/geo-monitor/作品引用追踪前端对接接口文档.md) · [查询完整性](./docs/change-notes/work-citation-query-completeness.md) · [周报版本与 HTML](./docs/change-notes/periodic-html-report-fresh-regeneration.md) · [周报自动复盘](./docs/change-notes/weekly-operations-sections.md) |
| 生成与分析 | [生成源码](./backend/app/geo_generate/) · [品牌知识库](./docs/geo-generate/品牌知识库/) · [生成文章工作台](./docs/geo-generate/生成文章工作台/) · [功能变更](./docs/geo-generate/FEATURE_CHANGES.md) |
| 异步与运维 | [队列任务](./backend/app/worker/actors/) · [调度器](./backend/app/scheduler/) · [运行监控](./backend/app/observability/) · [辅助脚本](./backend/scripts/) · [后端测试](./backend/tests/) |
| 开发协作 | [项目开发规则](./AGENTS.md) · [代码审核要求](./docs/代码审核要求.md) · [监测侧变更](./docs/change-notes/) · [文档集成记录](./docs/change-notes/_integration-log.md) |
