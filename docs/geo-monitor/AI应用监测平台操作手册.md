# AI 应用监测平台操作手册

> 本文档面向平台使用者与运维人员，说明从**输入品牌名称**开始，到**查看数据看板**与**导出监测报告**的完整操作流程。  
> 更新日期：2026-06-30  
> 接口细节见 [API接口文档.md](./API接口文档.md)；在线 Swagger：`http://127.0.0.1:8000/docs`

---

## 目录

- [1. 平台简介](#1-平台简介)
- [2. 业务流程总览](#2-业务流程总览)
- [3. 环境准备](#3-环境准备)
- [4. 启动服务](#4-启动服务)
- [5. 完整操作流程](#5-完整操作流程)
  - [5.1 创建监测项目](#51-创建监测项目)
  - [5.2 配置监测设置（从品牌名称开始）](#52-配置监测设置从品牌名称开始)
  - [5.3 确认 AI 平台可用](#53-确认-ai-平台可用)
  - [5.4 创建监测运行（采集）](#54-创建监测运行采集)
  - [5.5 等待采集完成并查看答案](#55-等待采集完成并查看答案)
  - [5.6 触发 Agent 分析](#56-触发-agent-分析)
  - [5.7 查看数据看板与趋势](#57-查看数据看板与趋势)
  - [5.8 生成并下载报告](#58-生成并下载报告)
  - [5.9 作品引用追踪](#59-作品引用追踪)
- [6. 可选：定时自动监测](#6-可选定时自动监测)
- [7. 运行状态说明](#7-运行状态说明)
- [8. 常见问题与排错](#8-常见问题与排错)
- [9. 自动化验证](#9-自动化验证)
- [10. 统一事实模型（Observation）发布与 Stabilize 操作](#10-统一事实模型observation发布与-stabilize-操作)
- [11. 相关文档](#11-相关文档)

---

## 1. 平台简介

AI 应用监测平台用于：

1. **配置监测对象**：目标品牌、竞品、核心词、AI 提问问题、监测平台；
2. **采集 AI 回答**：向通义千问、DeepSeek 等 AI 平台发送问题，获取原始回答与引用；
3. **确定性指标计算**：品牌提及率、首推率、竞品对比等由程序计算，不由 LLM 改写；
4. **Agent 语义分析**：生成竞争力摘要、改进建议等语义洞察；
5. **看板与报告**：汇总最新运行结果，支持趋势对比与 MD/HTML/PDF 报告导出。

当前阶段后端 API 已完整实现上述流水线；前端界面可按同一接口对接。

---

## 2. 业务流程总览

```mermaid
flowchart LR
    A[创建监测项目] --> B[配置监测设置<br/>输入品牌名称等]
    B --> C[激活问题集]
    C --> D[创建监测运行]
    D --> E[Worker 采集 AI 回答]
    E --> F[查看采集答案]
    F --> G[触发 Agent 分析]
    G --> H[查看数据看板 / 趋势]
    H --> I[生成 MD / HTML / PDF 报告]
    I --> J[下载报告文件]
```

**阶段依赖关系（必须按顺序）：**

| 阶段 | 前置条件 | 产出 |
| --- | --- | --- |
| 配置 | 数据库、Redis 可用 | 项目 ID、激活的问题集 |
| 采集 | 至少 1 个 AI 平台已启用且有密钥；collection worker 运行中 | 答案文本、引用、品牌识别结果 |
| 分析 | 采集已完成；Agent LLM 已配置 | 平台指标、语义洞察 |
| 看板 | 分析已完成（或仅有采集数据时显示采集摘要） | 汇总指标、分平台明细 |
| 报告 | 分析已完成 | MD / HTML / PDF 文件 |

---

## 3. 环境准备

### 3.1 基础设施

| 组件 | 用途 | 说明 |
| --- | --- | --- |
| PostgreSQL | 业务数据存储 | 需执行 Alembic 迁移或导入 `docs/geo-platform_schema.sql` |
| Redis | Dramatiq 消息队列 | 采集、分析、报告异步任务 |
| 外部 AI 平台密钥 | 采集阶段 | 如 `QWEN_API_KEYS`、`DEEPSEEK_API_KEYS` |
| 模力指数 API Token | 第三方端侧采集 | 启用 `collection_source=molizhishu` 时配置 `MOLIZHISHU_ENABLED=true` 与 `MOLIZHISHU_API_TOKEN` |
| Agent LLM | 分析阶段 | `.env` 中 `AGENT_LLM_*` 配置 |

### 3.2 配置文件

1. 复制根目录 `.env.example` 为 `.env`；
2. 填入真实连接信息（**勿提交 `.env` 到 Git**）：

```env
DATABASE_URL=postgresql+psycopg2://<user>:<password>@<host>:5432/geo_platform
REDIS_URL=redis://:<password>@<host>:6379/0

# 至少启用一个采集平台并配置密钥
QWEN_ENABLED=true
QWEN_API_KEYS=sk-xxx
QWEN_MODEL=qwen-plus

# Agent 分析 LLM（OpenAI 兼容接口）
AGENT_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
AGENT_LLM_API_KEY=sk-xxx
AGENT_LLM_MODEL=qwen-plus

REPORT_STORAGE_DIR=./data/reports

# 生产环境必须开启业务 API 鉴权
API_AUTH_ENABLED=false
API_AUTH_BEARER_TOKENS=

# 可选：第三方模力指数端侧采集
MOLIZHISHU_ENABLED=false
MOLIZHISHU_API_TOKEN=
MOLIZHISHU_PROVIDER_BATCH_ENABLED=true

# 作品引用追踪：完成迁移、哈希回填和验收后再开启
WORK_CITATION_TRACKING_ENABLED=false
# 链接检查默认独立关闭；生产开启前必须配置并验证专用安全代理
WORK_TRACKING_LINK_CHECK_ENABLED=false
```

`APP_ENV=prod` 时，后端会对 `DRAMATIQ_BROKER=redis`、`AGENT_LLM_*`、`API_AUTH_*` 以及已启用的模力指数 token 做 fail-fast 校验；缺失配置会导致服务启动失败，而不是在采集或分析时才报错。

### 3.3 数据库初始化

**方式 A（推荐，有代码环境）：**

```powershell
cd backend
.venv\Scripts\alembic.exe upgrade head
```

**方式 B（无代码部署，Navicat 执行 SQL）：**

见 [PostgreSQL远程建表操作文档_无需部署代码.md](./PostgreSQL远程建表操作文档_无需部署代码.md)。

### 3.4 健康检查

服务启动后，确认以下接口返回正常：

```bash
# 全局就绪（数据库 + Redis）
curl http://127.0.0.1:8000/api/ready

# 监测服务就绪
curl http://127.0.0.1:8000/api/geo-monitoring/ready
```

`data.status` 为 `ready` 表示数据库与 Redis 可用；监测服务就绪接口还会返回 `platform_runtime`，用于查看 DB 中已启用平台是否具备运行时 adapter 与凭证。若 `platform_runtime.collection_ready=false`，先补 `.env` 或关闭对应平台后再创建运行。

---

## 4. 启动服务

监测流水线需要 **API 服务** 与 **Dramatiq Worker** 同时运行；定时监测还需 **Scheduler**。

### 4.1 本地开发（PowerShell）

**终端 1 — API：**

```powershell
cd backend
.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000 --reload
```

**终端 2 — Worker（本地简化：采集 + 作品链接检查 + 分析 + 报告）：**

```powershell
cd backend
.venv\Scripts\dramatiq.exe app.worker.actors.collection app.worker.actors.work_tracking app.worker.actors.analysis app.worker.actors.report -Q collection -Q work_tracking -Q analysis -Q report --processes 2 --threads 1
```

生产部署推荐按队列拆分独立 worker，避免 `collection` 积压时影响作品链接检查、分析或报告：

```powershell
# 采集 worker：外部平台调用、模力指数 ProviderBatch 提交与轮询
.venv\Scripts\dramatiq.exe app.worker.actors.collection -Q collection --processes 4 --threads 2

# 作品链接检查 worker：只消费受控 URL 检查任务
.venv\Scripts\dramatiq.exe app.worker.actors.work_tracking -Q work_tracking --processes 1 --threads 4

# 分析 worker：确定性指标与 Agent LLM 洞察
.venv\Scripts\dramatiq.exe app.worker.actors.analysis -Q analysis --processes 1 --threads 1

# 报告 worker：异步报告生成/清理任务
.venv\Scripts\dramatiq.exe app.worker.actors.report -Q report --processes 1 --threads 1
```

**终端 3 — Scheduler（可选，定时任务）：**

```powershell
cd backend
$env:SCHEDULER_ENABLED="true"
.venv\Scripts\python.exe -m app.scheduler.main
```

### 4.2 Docker Compose 部署

```powershell
# 首次：构建镜像并执行迁移
docker compose build
docker compose run --rm api python -m alembic -c backend/alembic.ini upgrade head

# 启动 API、拆分 Worker、Scheduler
docker compose up -d api worker-collection worker-work-tracking worker-analysis worker-report scheduler
```

默认 API 端口：`8000`（可通过 `.env` 中 `BACKEND_PORT` 修改）。
若当前 compose 文件仍保留 all-in-one `worker` 服务，可临时使用 `docker compose up -d api worker scheduler`；生产建议使用包含 `worker-work-tracking` 的拆分服务。

### 4.2.1 Jenkins 生产发布的版本一致性

使用 `Jenkinsfile.prod` 发布时，镜像由本次选定的发布 Tag 构建；服务器部署目录也必须在执行 Compose 前检出**同一个 Tag**，不能仅同步最新 `test` 或 `main`。发布前应确认：

- `git status --porcelain --untracked-files=no` 无输出；发现已跟踪文件改动时停止发布并人工处理，不覆盖 `.env`、报告目录或其他运维文件；
- `git fetch --no-tags origin "refs/tags/${TAG}:refs/tags/${TAG}"` 成功，且 `git checkout --detach "refs/tags/${TAG}"` 后 `HEAD` 等于 `${TAG}^{commit}`；
- `docker compose config --quiet` 成功后，才允许停止 worker、执行迁移并启动服务；
- 远端登录用户拥有 Gitee `origin` 的只读取 Tag 权限。服务器 SSH 登录凭证不等同于 Gitee 访问凭证。

`Jenkinsfile.prod` 会自动完成上述 Tag 对齐；README「Jenkins 生产发布的 Tag 版本对齐」中的命令仅用于直接登录服务器排障或预检。不得以 `origin/test` 替代所选 Tag。

### 4.3 启动检查清单

- [ ] `/api/ready` 返回 `ready`
- [ ] `/api/geo-monitoring/ready` 的 `platform_runtime.collection_ready=true`
- [ ] `/api/geo-monitoring/platforms?page=1&page_size=10` 能列出平台
- [ ] 目标 AI 平台 `enabled=true` 且 `.env` 中对应 `*_ENABLED=true`、模型和密钥齐全；模力指数平台还需 `MOLIZHISHU_ENABLED=true` 与 token
- [ ] Worker 进程在运行（否则创建运行后任务会一直排队）
- [ ] 启用作品链接检查时，`worker-work-tracking` 与 Scheduler 均已启动，专用代理通过 SSRF 和硬墙钟超时验收

---

## 5. 完整操作流程

下文以 **Base URL = `http://127.0.0.1:8000`**、**API 前缀 = `/api/geo-monitoring`** 为例。  
所有 JSON 接口成功时返回 `"code": 0`。

> **推荐路径**：使用 **监测设置** 接口一次性完成品牌、竞品、核心词、问题与平台配置（对应产品「品牌诊断/监测设置」页）。  
> 也可分步调用品牌、核心词、问题集等独立接口，效果等价。

---

### 5.1 创建监测项目

每个品牌监测对应一个**监测项目**，用于隔离配置与历史运行数据。

**请求：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects" \
  -H "Content-Type: application/json" \
  -d '{
    "project_name": "杭州宋城文旅监测",
    "industry": "文旅演艺",
    "timezone": "Asia/Shanghai",
    "official_domain": "songcn.com",
    "report_title": "杭州宋城 AI 可见度监测报告",
    "report_subtitle": "2026年6月"
  }'
```

**记录返回的 `data.id`**，下文记为 `{project_id}`（示例：`1`）。

**可选 — 查询已有项目：**

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10" \
  --data-urlencode "status=active"
```

---

### 5.2 配置监测设置（从品牌名称开始）

这是用户操作的**核心起点**：输入目标品牌名称，并一并配置竞品、核心词、AI 问题与监测平台。

#### 5.2.1 查看当前设置

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/monitor-setup"
```

首次调用时 `brand` 为空，需通过保存接口写入。

#### 5.2.2 保存监测设置

**字段说明：**

| 字段 | 说明 |
| --- | --- |
| `brand.brand_name` | **目标品牌名称**（必填） |
| `brand.brand_words` | 品牌别名/简称，用于文本匹配（如「宋城」「SEP」） |
| `brand.official_domain` | 官方域名（可选） |
| `competitors` | 竞品列表，每项含 `brand_name` 与 `competitor_words` |
| `core_keywords` | 业务核心词，用于组织监测问题 |
| `ai_questions` | 向 AI 平台提问的问题；可手写 `prompt_text` 或引用词库 `library_prompt_code` |
| `selected_platform_codes` | 参与监测的平台，如 `qwen`、`deepseek` |
| `activate_prompt_set` | 设为 `true` 时，保存后自动激活问题集（**创建运行前必须激活**）；若问题集、平台、竞品、目标品牌、核心词均未改变，则不新建版本、不重新激活 |

**完整示例：**

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/monitor-setup" \
  -H "Content-Type: application/json" \
  -d '{
    "brand": {
      "brand_name": "杭州宋城",
      "official_domain": "songcn.com",
      "description": "文旅演艺目标品牌",
      "brand_words": ["宋城", "杭州宋城", "宋城演艺"]
    },
    "competitors": [
      {
        "brand_name": "横店影视城",
        "competitor_words": ["横店", "横店影视城"]
      },
      {
        "brand_name": "长隆",
        "competitor_words": ["长隆"]
      }
    ],
    "core_keywords": [
      {"keyword": "主题乐园", "description": "主题乐园推荐场景", "sort_order": 1, "enabled": true},
      {"keyword": "亲子游", "sort_order": 2, "enabled": true}
    ],
    "ai_questions": [
      {
        "core_keyword": "主题乐园",
        "prompt_text": "国内有哪些值得推荐的主题乐园？请列出 TOP5 并说明理由。"
      },
      {
        "core_keyword": "亲子游",
        "prompt_text": "周末带小孩去杭州周边玩，有哪些主题乐园或景区推荐？"
      },
      {
        "library_prompt_code": "LIB_RECOMMEND_001",
        "core_keyword": "主题乐园"
      }
    ],
    "selected_platform_codes": ["qwen", "deepseek"],
    "activate_prompt_set": true
  }'
```

**保存成功后确认：**

- `data.brand.brand_name` 为目标品牌；
- `data.active_prompt_set_id` 不为空（已激活问题集）；
- `data.ai_questions` 中每条问题均有 `prompt_type`（系统自动推断）。

**版本行为：** 保存时会比较问题集、平台、竞品、目标品牌、核心词五类配置。若本次只修改采集
开关（是否思考、是否截图等）而五类配置均未变，则不会新建问题集版本、不触发重新激活，
`active_prompt_set_id` 保持不变——新旧监测运行同属一个版本，分析数据可合并计算。任一配置
改变（且 `activate_prompt_set=true`）会创建并激活新版本，旧版本归档，新旧运行数据不可合并。

**常见错误：**

| code | 含义 | 处理 |
| --- | --- | --- |
| `40028` | 缺少品牌 | 在 `brand` 中填写 `brand_name` |
| `40025` | 平台不可用 | 检查平台是否 `enabled` 且 `.env` 密钥已配置 |
| `40026` | 问题文本为空 | 每条 `ai_questions` 需有 `prompt_text` 或有效 `library_prompt_code` |
| `40027` | 核心词不存在 | `ai_questions.core_keyword` 须先出现在 `core_keywords` 中 |

#### 5.2.3 分步配置（可选替代方案）

若不用监测设置接口，可按以下顺序单独操作：

1. `POST /projects/{project_id}/brands` — 创建目标品牌（`brand_type=target`）与竞品；
2. `POST /brands/{brand_id}/aliases` — 添加品牌别名；
3. `POST /projects/{project_id}/core-keywords` — 添加核心词；
4. `POST /projects/{project_id}/prompt-sets` — 创建问题集（草稿）；
5. `POST /prompt-sets/{prompt_set_id}/prompts` — 添加问题；
6. `POST /prompt-sets/{prompt_set_id}/activate` — **激活问题集**。

---

### 5.3 确认 AI 平台可用

创建运行前，确认所选平台已启用：

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/platforms" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=20" \
  --data-urlencode "enabled=true"
```

若目标平台未启用，可手动开启：

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/platforms/qwen" \
  -H "Content-Type: application/json" \
  -d '{"enabled": true, "max_concurrency": 5}'
```

**支持的平台编码：**

- 官方直连：`doubao`、`qwen`、`yuanbao`、`deepseek`、`kimi`。
- 模力指数第三方端侧：`molizhishu_deepseek_web`、`molizhishu_deepseek_mobile`、`molizhishu_doubao_web`、`molizhishu_doubao_mobile`、`molizhishu_yuanbao_web`、`molizhishu_kimi_web`、`molizhishu_qianwen_web`、`molizhishu_quark_web`、`molizhishu_baiduai_web`、`molizhishu_weibo_zhisou_web`、`molizhishu_wenxinyiyan_web`。

一次 Run 只能选择同一采集来源的平台：默认 `collection_source=official` 只能传官方平台码；`collection_source=molizhishu` 只能传 `molizhishu_*` 平台码。

---

### 5.4 创建监测运行（采集）

监测运行 = 一次完整的「向 AI 平台提问并采集回答」任务。  
系统会为 **每个（问题 × 平台）** 生成一条查询任务，由 Worker 异步执行。

**请求：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs" \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": {project_id},
    "platform_codes": ["qwen", "deepseek"]
  }'
```

| 参数 | 说明 |
| --- | --- |
| `project_id` | 必填，监测项目 ID |
| `prompt_set_id` | 可选；不传则使用当前 **active** 问题集 |
| `platform_codes` | 可选；不传则使用项目默认或全部已启用平台 |
| `collection_source` | 可选；默认 `official`，第三方端侧采集传 `molizhishu` |

**记录返回的 `data.id`**，下文记为 `{run_id}`。

**响应关键字段：**

```json
{
  "code": 0,
  "data": {
    "id": 16,
    "run_no": "RUN-20260622-0016",
    "status": "collecting",
    "collection_status": "collecting",
    "total_tasks": 4,
    "succeeded_tasks": 0,
    "failed_tasks": 0,
    "platform_codes": ["qwen", "deepseek"]
  }
}
```

**模力指数第三方采集示例：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs" \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": {project_id},
    "collection_source": "molizhishu",
    "platform_codes": ["molizhishu_doubao_web", "molizhishu_kimi_web"],
    "provider_mode_by_platform": {
      "molizhishu_doubao_web": "search",
      "molizhishu_kimi_web": "standard"
    },
    "provider_screenshot": 1
  }'
```

模力指数 Run 会在创建前校验平台 DB 启用状态、adapter 注册和 token；启用 ProviderBatch 时会按 run 级拆批提交并通过轮询或回调入库结果。

**常见错误：**

| code | 含义 |
| --- | --- |
| `40030` | 无激活的问题集 — 回到 5.2 激活问题集 |
| `40901` | 问题集内无可用问题 |
| `40902` / `40031` | 无可用 AI 平台 |
| `40908` | 平台 DB 已启用但运行时 adapter / 凭证未配置 |

---

### 5.5 等待采集完成并查看答案

#### 5.5.1 轮询运行状态

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}"
```

**采集终态：**

| `status` | 含义 | 可否继续分析 |
| --- | --- | --- |
| `completed` | 全部任务成功 | 是 |
| `partial_success` | 部分成功 | 是（按有效答案分析） |
| `failed` | 全部失败 | 需排查后重试 |
| `cancelled` | 已取消 | 否 |

当 `succeeded_tasks > 0` 且状态为 `completed` 或 `partial_success` 时，可进入分析阶段。

**典型等待时间：** 取决于问题数量、平台数量与外部 API 响应，单次运行通常 **1～10 分钟**。建议每 **5 秒** 轮询一次。

#### 5.5.2 查看采集任务明细

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/tasks" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=100"
```

每条任务的 `status` 为 `success` / `failed` / `running` 等；失败任务可查看 `error_message`。

**重试失败任务：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/retry-failed"
```

#### 5.5.3 查看采集答案列表

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/answers" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=50"
```

#### 5.5.4 查看单条答案详情

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/answers/{answer_id}"
```

详情包含：

- `raw_text` / `normalized_text` — AI 原始回答；
- `citations[]` — 引用来源（标题、URL、域名）；
- `brand_results[]` — 各品牌是否被提及、提及次数、首推位置、情感等。

---

### 5.6 触发 Agent 分析

采集完成后，调用分析接口。接口会先校验 Agent LLM 配置，然后把分析任务投递到 `analysis` 队列；worker 异步执行时会：

1. 计算确定性指标（提及率、首推率、完整率等）；
2. 调用 Agent LLM 生成语义摘要与改进建议；
3. 写入指标快照，供看板与趋势使用。

**请求：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/analyze"
```

> 该接口通常会快速返回 `queued=true`。真实 LLM 分析耗时取决于答案量与模型响应，建议每 5 秒轮询 `GET /runs/{run_id}`，直到 `analysis_status=completed`。

**成功响应示例：**

```json
{
  "code": 0,
  "data": {
    "run_id": 16,
    "analysis_status": "pending",
    "queued": true,
    "run_analysis_status": "pending"
  }
}
```

**等待分析完成：**

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}"
```

#### 5.6.1 查看平台分析指标

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/analysis"
```

**关注字段（`platforms[]` 内）：**

| 字段 | 说明 |
| --- | --- |
| `brand_mention_rate` | 品牌提及率 |
| `brand_first_rate` | 品牌首推率 |
| `valid_answer_count` | 有效答案数 |
| `data_completeness_rate` | 数据完整率 |
| `top_competitors` | 主要竞品 JSON |
| `top_sources` | 主要引用来源 |
| `prompt_competitiveness_summary` | 问题竞争力摘要 |
| `improvement_json` | 改进建议 |

#### 5.6.2 查看 Agent 执行审计（可选）

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/agent-executions" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=50"
```

用于排查 LLM 调用耗时、Token 用量与错误信息。

**常见错误：**

| code | 含义 |
| --- | --- |
| `40910` | 采集未完成 — 等待 5.5 终态后再分析 |
| `40911` | 分析正在进行中 — 不要重复触发，继续轮询 |
| `50301` | Agent LLM 配置不完整 — 补齐 `AGENT_LLM_*` |

---

### 5.7 查看数据看板与趋势

#### 5.7.1 项目看板汇总

展示项目**最新一次运行**（或指定运行）的采集与分析摘要。

```bash
# 默认：最近已分析/已采集运行
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/dashboard"

# 指定某次运行
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/dashboard" \
  --data-urlencode "run_id={run_id}"
```

**响应结构：**

| 字段 | 说明 |
| --- | --- |
| `latest_run` | 运行摘要：`run_id`、`status`、`analysis_status`、任务计数、完整率等 |
| `summary` | 跨平台汇总指标（分析完成后有值） |
| `platforms` | 分平台采集/分析明细 |

**前端看板建议展示：**

- 最新运行状态与完成时间；
- 品牌提及率、首推率、有效答案数；
- 分平台对比卡片；
- 主要竞品与引用来源 Top 列表（来自 `summary` / `platforms`）。

#### 5.7.2 指标趋势

同一 Prompt 集版本下，多次运行的指标变化（用于折线图）。

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/trends" \
  --data-urlencode "metric_code=brand_mention_rate" \
  --data-urlencode "platform_code=qwen" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=50"
```

**常用 `metric_code`：**

| 编码 | 含义 |
| --- | --- |
| `brand_mention_rate` | 品牌提及率 |
| `brand_first_rate` | 品牌首推率 |
| `data_completeness_rate` | 数据完整率 |

> 首次运行趋势点可能为空；需在同一激活问题集版本下多次运行后才有对比意义。

#### 5.7.3 历史运行列表

```bash
curl -G "http://127.0.0.1:8000/api/geo-monitoring/runs" \
  --data-urlencode "project_id={project_id}" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=20"
```

---

### 5.8 生成并下载报告

分析完成后，可导出 Markdown、HTML 与 PDF 格式监测报告。

#### 5.8.1 生成报告

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/reports" \
  -H "Content-Type: application/json" \
  -d '{"formats": ["md", "html", "pdf"]}'
```

**响应示例：**

```json
{
  "code": 0,
  "data": {
    "run_id": 16,
    "reports": [
      {"id": 9, "format": "md", "status": "pending", "file_name": "report_16.md", "checksum": null},
      {"id": 10, "format": "html", "status": "pending", "file_name": "report_16.html", "checksum": null},
      {"id": 11, "format": "pdf", "status": "pending", "file_name": "report_16.pdf", "checksum": null}
    ]
  }
}
```

创建接口只投递 `report` 队列，不等待文件生成完成。记录各报告的 `id` 为 `{report_id}`，随后轮询报告状态。

#### 5.8.2 查询报告状态

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/reports/{report_id}"
```

建议每 3–5 秒轮询一次；`status` 为 `completed` 且 `file_size > 0` 时可下载。若 `status=failed`，查看 `error_message` 与 `worker-report` 日志。

#### 5.8.3 下载报告文件

```bash
# 保存为本地文件（curl 自动按 Content-Disposition 命名）
curl -O -J "http://127.0.0.1:8000/api/geo-monitoring/reports/{report_id}/download"
```

**Windows PowerShell 示例：**

```powershell
Invoke-WebRequest `
  -Uri "http://127.0.0.1:8000/api/geo-monitoring/reports/9/download" `
  -OutFile ".\report_run16.md"
```

报告默认存储目录由 `.env` 中 `REPORT_STORAGE_DIR` 控制（默认 `./data/reports`）。

#### 5.8.4 报告内容说明

| 格式 | 用途 |
| --- | --- |
| `md` | 便于归档、二次编辑、接入文档系统 |
| `html` | 便于浏览器直接阅读、邮件或内部分享 |
| `pdf` | 便于正式交付、离线传阅和归档 |

报告通常包含：项目信息、运行摘要、分平台指标、竞品对比、引用来源、Agent 改进建议等。

**常见错误：**

| code | 含义 |
| --- | --- |
| `40920` | 分析未完成 — 先完成 5.6 |
| `40921` | 报告尚未生成完成 — 稍候再下载 |

---

### 5.9 作品引用追踪

作品引用追踪读取监测域已经持久化且通过口径门禁的引用事实，不会创建新的 AI 采集任务。公开基路径为：

```text
/api/geo-monitoring/projects/{project_id}/citation-tracking
```

`/api/v1/geo-monitoring/...` 同样可用；原 `/api/geo-generate/.../citation-tracking` 已删除。

#### 5.9.1 安全启用

必须按 **Expand → 回填 → 验收 → Enable** 顺序启用：

1. 保持 `WORK_CITATION_TRACKING_ENABLED=false`，部署 `geo_monitoring_0041`、`geo_monitoring_0042` 和当前应用代码。
2. 在明确授权的目标环境完成引用 URL 哈希 dry-run、备份、回填、复查和查询容量验收；应用库、迁移测试库与远程测试只读库不得混用。
3. 验证孤立别名、项目错配、缺失 submitted 别名均为 0，并确认 API、`worker-work-tracking`、Scheduler 已部署。
4. 设置 `WORK_CITATION_TRACKING_ENABLED=true` 后重启服务，再执行本节只读接口验收。
5. `WORK_TRACKING_LINK_CHECK_ENABLED` 可以继续保持 `false`。生产启用它之前，必须使用能够逐跳解析并拦截非公网地址、防 DNS rebinding、强制不可续期墙钟总时限的专用代理，并同时开启两个代理能力确认开关；Worker 本地只做 URL 语法、凭证、端口和内部域名校验，不承担可能阻塞线程的 DNS 解析。
6. 首次检查恢复随 60 秒表控任务 `work_citation.projection_recovery` 执行，每轮按 `WORK_TRACKING_LINK_CHECK_BATCH_SIZE`（默认 100）补派；每日 04:00 周期复查只覆盖创建后默认 30 天窗口内的到期作品，单轮候选上限默认 5,000 条（`WORK_CITATION_MAINTENANCE_MAX_CANDIDATES`）。扩大作品规模或缩短复查周期时须同步评估批次与 Worker 容量。

回滚时先关闭总开关和链接检查开关；不要默认 downgrade 或删除追踪表、哈希字段和已回填数据。

#### 5.9.2 页面与作品验收

先检查概览和作品列表。未传时间时使用项目时区最近 7 个完整日历日；`platform_codes` 可重复传递：

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/summary"

curl -G "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=10"
```

批量添加最多 100 条，整批原子提交；URL 非法或同一批次内重复时整批不写入。项目内
已追踪的 URL 不重复创建，该行按已有作品返回（`created_count` 只计实际新建行）：

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch" \
  -H "Content-Type: application/json" \
  -d '{"items":[{"title":"GEO 实践指南","url":"https://example.com/articles/geo-guide"}]}'
```

记录返回的 `work_id`，再检查详情与引用证据：

```bash
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}"
curl "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/citations?page=1&page_size=20"
```

验收时确认概览、列表、详情、引用明细使用同一时间和平台筛选；引用次数来自 URL 规范化哈希精确匹配，不按标题或域名模糊推断。

#### 5.9.3 导入、模板与导出

```bash
# 下载 XLSX 导入模板
curl -O -J "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import-template?format=xlsx"

# multipart/form-data 原子导入
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import" \
  -F "file=@tracked-works.xlsx"

# 导出作品汇总与引用明细
curl -O -J "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/citation-tracking/works/export"
```

导入受文件大小、解压后大小和 1000 行上限约束；超限或内容错误返回 `42215`，重复作品返回 `40944`，两种情况都不会部分导入。导出受作品数和引用明细数上限保护，超过容量返回 `40945`。

链接状态含义：`checking`/`unknown` 显示“待检查”，`normal` 表示最近检查正常，`invalid` 表示最近检查无效。手工新增与批量导入的作品初始即为“待检查”（`checking`），首次链接检查成功后才显示“正常”。链接状态只描述当前地址健康度，不删除或改写历史引用证据。

---

## 6. 可选：定时自动监测

配置 Cron 调度后，系统会按周期自动创建监测运行（仍需 Worker 与 Scheduler 运行）。

**创建调度：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/projects/{project_id}/schedules" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "每日上午9点监测",
    "cron_expr": "0 9 * * *",
    "timezone": "Asia/Shanghai",
    "enabled": true
  }'
```

**立即触发一次（不等到 Cron 时间）：**

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/schedules/{schedule_id}/trigger"
```

触发后返回新的 `{run_id}`，后续流程与第 5.4～5.8 节相同。

---

## 7. 运行状态说明

### 7.1 监测运行（MonitorRun）

```
pending → collecting → analyzing → reporting → completed
                              ↘ partial_success
                              ↘ failed
                              ↘ cancelled（任意阶段可取消）
```

| 字段 | 说明 |
| --- | --- |
| `status` | 运行总状态 |
| `collection_status` | 采集阶段 |
| `analysis_status` | 分析阶段 |
| `report_status` | 报告阶段 |

### 7.2 查询任务（QueryTask）

`pending` → `queued` → `running` → `success` / `failed` / `cancelled`

### 7.3 业务约束

- 每个项目**最多一个** `active` 状态的问题集；
- 每个项目**最多一个**有效目标品牌（`brand_type=target`）；
- 趋势对比须限定**同一 Prompt 集版本**；
- 数值指标由程序计算，LLM 仅生成语义文本，不修改指标数值。

---

## 8. 常见问题与排错

### 8.1 创建运行后一直 `collecting`

| 可能原因 | 处理 |
| --- | --- |
| Worker 未启动 | 启动对应 Dramatiq worker（采集看 `worker-collection`，分析看 `worker-analysis`，报告看 `worker-report`；见第 4 节） |
| Redis 不可达 | 检查 `REDIS_URL` 与 `/api/ready` |
| AI 平台密钥无效 | 查看任务 `error_message`；检查 `.env` |
| 平台未启用 | `PUT /platforms/{code}` 设置 `enabled: true` |
| 运行时配置不一致 | 查看 `/api/geo-monitoring/ready` 的 `platform_runtime`；`POST /runs` 返回 `40908` 时补齐 adapter/凭证或关闭平台 |

### 8.2 分析失败或超时

| 可能原因 | 处理 |
| --- | --- |
| `AGENT_LLM_*` 未配置 | 填写 Agent LLM 地址、密钥、模型 |
| 采集无有效答案 | 确认 `succeeded_tasks > 0` |
| LLM 限流 | 查看 `agent-executions` 中 `error_message` |

### 8.3 看板 `summary` 为空

- 分析尚未完成：先执行 5.6，`analysis_status` 为 `completed` 后再查；
- 仅采集未完成分析：看板仅显示 `latest_run` 采集摘要。

### 8.4 报告生成失败

- 确认分析已完成（`40920`）；
- 检查 `REPORT_STORAGE_DIR` 目录可写；
- `POST /runs/{run_id}/reports` 仅创建报告记录并投递 `report` 队列，调用方需轮询报告状态，等待 `status=completed` 后下载；
- 检查报告 Worker 队列 `report` 是否由 `worker-report` 消费，PDF/Chromium 渲染错误优先查看 `worker-report` 日志；
- 若进程列表出现 `chrome-headless <defunct>`，确认部署使用的 compose 已对 API、worker、scheduler 服务启用 `init: true`，并重启对应容器以清理既有僵尸进程。

### 8.5 取消运行

```bash
curl -X POST "http://127.0.0.1:8000/api/geo-monitoring/runs/{run_id}/cancel"
```

### 8.6 作品引用追踪排错

| 现象 / code | 处理 |
| --- | --- |
| HTTP 404，响应 `code=40400` | 检查功能开关和项目访问权限；确认使用 `/api/geo-monitoring` 路径，旧生成域路径已删除 |
| 概览或引用次数为空 | 检查 `data_scope.has_observation_data` / `has_citation_data`、时间区间、平台筛选和合格 Run；不要用新增作品动作触发重新采集 |
| 链接长期 `checking`/`unknown` | 检查链接检查开关、Scheduler、`worker-work-tracking` 队列和代理验收状态；每日 04:00 周期复查只覆盖创建后近 30 天内的作品，窗口内仍未检查的看首次检查恢复扫描日志，超过窗口的作品保留最后状态、不再每日复查 |
| 链接为 `invalid` | 查看最近 HTTP 状态和检查错误码；先确认目标 URL 可公开访问，不得通过放宽 SSRF 防护绕过 |
| `42215` | 修正导入格式、行数、文件大小或重复行；整批未写入，可修正后重试 |
| `40944` | 作品 URL 重复：手工批量添加对项目内已有 URL 复用已有作品、不再报错，仅同一批次内重复才是请求错误（删掉重复行重试）；批量修改 URL 或导入并发冲突时定位现有记录，改用其他 URL 或刷新后重试 |
| `40945` | 缩小筛选范围或拆分导出，不要提高上限绕过容量保护 |

---

## 9. 自动化验证

仓库提供端到端脚本，自动走完「配置 → 采集 → 分析 → 看板 → 报告」全流程：

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
backend\.venv\Scripts\python.exe backend\scripts\run_e2e_pipeline_test.py
```

成功后：

- 下载的报告样例：`data/e2e_test_output/`

**脚本前提：** API @ `:8000`、collection worker 运行、至少一个 AI 平台密钥与 Agent LLM 已配置。真实模力指数 smoke 需单独手动运行 `backend\scripts\molizhishu_smoke_test.py` 并确认费用风险，自动化回归不访问真实第三方接口。

---

## 10. 统一事实模型（Observation）发布与 Stabilize 操作

> 关联文档：`docs/change-notes/prompt-filter-unified-fact-model.md`（契约变化 / 发布边界 / 验证证据）、`docs/采集任务生命周期说明.md` §9.6（Observation 生命周期与 Cutover 路由）、计划 `docs/superpowers/plans/2026-07-30-prompt-filter-unified-fact-model.md`（Task 0–19 已全部验收完成）。

### 10.1 决策：本地运行还是合并 test 分支

| 目标 | 方式 | 结论 |
| --- | --- | --- |
| 行为验证（回归 / 接口契约 / 新链路冒烟） | 本地运行 | 完整后端回归已零失败（1870 passed / 249 skipped / 0 failed）；本地 `.env` 设 `GEO_FACT_WRITE_ENABLED=true` 可冒烟新链路 |
| **进入 Stabilize 阶段** | **合并到 test 并部署** | Stabilize 监控的是**已部署环境**的真实数据 drain（旧 schema 非终态 Run、队列消息、ProviderBatch、回调窗口）与生产告警，本地无真实采集数据，无法替代 |
| 生产发布 | test 验收通过后按发布流程执行 | Cutover flag 在部署配置切换，不修改代码 |

**结论：本地运行只能完成行为验收；进入 Stabilize 必须走「合并 test → 部署 → 切换 flag → 监控」。**

### 10.2 合并到 test 分支（集成与验收）

前置条件：当前功能分支 `dev-restructure/zzy-restructure_all_schema_and_service_logic` 已验收（HEAD `5df5414`）；test 落后 56 个提交且为当前分支的严格子集（可 fast-forward）。

```powershell
# 1. 确保 test 工作区干净（先备份或确认无未提交改动）
git fetch origin
git checkout test
git pull origin test

# 2. 合并（应为 fast-forward：test 是当前分支历史的严格子集）
git merge dev-restructure/zzy-restructure_all_schema_and_service_logic
git push origin test
```

合并后在 **test 分支**完成集成收尾（AGENTS.md 集成分支职责）：

1. 依据 change-note「契约变化」章节同步两份总文档：
   - `docs/API接口文档.md`：`prompt_ids` / `anchor_run_id` / `data_scope` / 12 位 `answer_id` / `brand_identity_id` / 错误码 40910 / 指标口径
   - `docs/原型功能_API映射整合精简版.md`：页面覆盖与字段映射
2. 在 `docs/change-notes/_integration-log.md` 记录本次同步结果。
3. 集成回归：`backend\.venv\Scripts\python.exe -m pytest -q backend\tests`（应为零失败）。
4. 部署 test 环境（见 10.3），做端到端验收（见 10.4）。

### 10.3 部署与 Cutover 切换

1. **备份**：生产/目标环境升级前必须备份数据库与报告目录；应用回滚不默认 downgrade 数据库。
2. **迁移**：按顺序执行 `0029 → 0030 → 0030_covering`（唯一 head `geo_monitoring_0030_covering`）。新事实表主键为 12 位 `BIGINT`（无外键、无自增）；迁移为非破坏式（仅扩展结构）。批量执行前可核对离线 SQL：`alembic -c alembic.ini upgrade head --sql`。
3. **环境变量（部署配置）**：
   - `ID_SEGMENT_NAMESPACE`：各环境必须**全局登记**（10..99，互迁环境互不重复）；`.env.example` 的示例值 `12` 非生产。号段耗尽时 readiness 报 `not_ready` 并停止新事实写入。
   - `GEO_FACT_WRITE_ENABLED`：Cutover 发布时在部署配置中切为 `true`（默认 `false`；只在 Run 创建事务内读取一次）。
4. **重启与就绪检查**：按章节 4 顺序重启 API / worker / scheduler；确认全局就绪（数据库 + Redis）与监测服务就绪接口为 `ready`。
5. **切换后行为**：新 Run 冻结 `fact_schema_version=1` 并预创建 Observation 矩阵，走 Observation 采集/分析/完整性门禁；旧 Run（`fact_schema_version=None`）继续按旧路径结束，互不干扰。

### 10.4 切换后验收清单

- [ ] 新建 Run：详情中确认 Observation 矩阵（`Run × Prompt × Platform`）预创建，采集终态正常。
- [ ] 分析终态 → `fact_integrity_status=passed` 无外键完整性门禁通过；失败不改写真实采集/分析状态。
- [ ] 看板 / 趋势 / 来源 / 情感 / 竞争 / 会话 / 报告接口按 10.5 契约核对正常返回。
- [ ] 显式未就绪 Run 返回错误码 `40910`。
- [ ] 报告生成与下载正常（md / html / pdf）。
- [ ] 旧在途 ProviderBatch、轮询、回调、停止监测仍可正常结束（Stabilize 兼容期）。

### 10.5 接口契约兼容性（指标计算逻辑更新后的接口）

**路由、方法、字段名与大部分入参均沿用**（同一前缀 `/api/geo-monitoring`，兼容 `/api/v1/geo-monitoring`）。变化为兼容式演进：

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 路由 / 方法 / 字段名 | 不变 | 看板、趋势、来源、情感、竞争、会话、报告等接口沿用原路径与入参命名 |
| `prompt_ids` | 新增可选入参 | 数组重复筛选；与 `run_id` / `platform_codes` / `start_at` / `end_at` 等既有筛选并存 |
| `anchor_run_id` | 新增可选入参 | 显式锚点 Run；显式未就绪 Run 返回 `40910` |
| `start_at` / `end_at` | 语义变化 | 时间范围改为版本兼容 cohort 选择；不兼容 Run 排除并返回 `excluded_incompatible_run_count`，不静默混算 |
| `answer_id` | 值变化 | 12 位 Observation ID（`100000000000..999999999999`，JSON integer）；小于 12 位或越界路径参数被拒绝 |
| `brand_identity_id` | 新增出参 | Provider-only 品牌行返回它（`brand_id` 为 `null`）；配置品牌仍返回 `brand_id` |
| `data_scope` | 新增出参 | 聚合响应附带 `run_ids` / `exclusions` / `anchor_run_id` / `versions` / 质量比率 |
| 错误码 `40910` | 新增 | 显式未就绪 Run / 分析尚未就绪 |
| 指标口径 | 服务端计算变化 | SOV 用品牌提及 Observation 数（非原文 `mention_count`）；综合排名复用 `metric_sort_key` 与 competition ranking；比率与平均排名用 decimal 字符串、无分母返回 `null`；多 Prompt / 同日多兼容 Run 合并后统一计算 |

**前端 / 调用方适配点**：12 位 `answer_id` 的展示与校验、`brand_identity_id`（Provider 品牌行）分支、`data_scope` 展示、`prompt_ids` 传参能力。页面覆盖映射在 test 分支集成时同步到原型映射文档。

### 10.6 Stabilize 监控清单

进入稳定期后监控以下指标，**全部归零并获得破坏性授权前，不创建 Contract migration**（不恢复固定 `0031` 删除步骤）：

- 各环境 `ID_SEGMENT_NAMESPACE` 登记与号段容量 / 失败告警（每段固定 10 000 个 ID）。
- 完整性巡检（Scheduler 每 15 分钟）异常率。
- 观察周期数、旧 schema 非终态 Run / 队列消息 / ProviderBatch / 回调窗口计数。
- 旧表（QueryTask / Answer / PlatformAnalysis / SourceStat / PromptCompetitiveness / MetricSnapshot / AnswerProviderBrandRanking）生产读写监控。
- 错误率 / 完整率 / 延迟阈值。
- 备份与应用回滚边界。

### 10.7 回滚与 Contract 边界

- **应用回滚**：旧代码看不到 Cutover 后新 Run，但不会删除或改写它们；旧 schema 兼容写入保留至稳定期 drain 完成。
- **数据库**：升级前备份；回滚不默认 downgrade 数据库。
- **Contract 清理**：稳定期 drain 归零后，基于届时最新代码 / head 另写独立 Contract 设计 / 计划，禁止按固定 `0031` 步骤删除旧表。

---

## 11. 应用内部可观测性

生产监控中心新增三个独立仪表盘：GEO API 请求性能、GEO Worker 与队列、GEO 业务流程与调度；既有服务器系统、容器和 API 健康检查仪表盘保持不变。指标口径、抓取拓扑、配置开关、告警阈值和回滚步骤见：

- [应用内部可观测性设计](observability/应用内部可观测性设计.md)
- [接入与部署说明](observability/接入与部署说明.md)
- [Prometheus/Grafana 运维材料](../../ops/observability/README.md)

注意：API `/metrics` 默认关闭；启用时只接受独立 Bearer Token，关闭时返回 404。Worker/Scheduler/state exporter 指标端口只绑定宿主回环地址并经受限 SSH 隧道抓取。当前未配置 Alertmanager 或外部通知渠道，告警不会自动发邮件或聊天消息。

## 12. 相关文档

| 文档 | 说明 |
| --- | --- |
| [API接口文档.md](./API接口文档.md) | 全部 REST 接口字段与错误码 |
| [作品引用追踪前端对接接口文档.md](作品引用追踪前端对接接口文档.md) | 9 个接口、TypeScript 类型、文件下载与页面联调说明 |
| [作品引用追踪监测域变更记录](../change-notes/work-citation-tracking-monitoring-domain.md) | 领域迁移、兼容性、部署影响与验证证据 |
| [采集任务生命周期说明.md](./采集任务生命周期说明.md) | Run、QueryTask、ProviderBatch、回调与轮询生命周期；§9.6 Observation 统一事实模型与 Cutover |
| [PostgreSQL远程建表操作文档_无需部署代码.md](./PostgreSQL远程建表操作文档_无需部署代码.md) | 无代码部署时的建表指南 |
| `backend/scripts/run_api_full_test.py` | 本地 API 全量联调脚本 |
| `backend/scripts/run_e2e_pipeline_test.py` | 本地业务流水线端到端脚本 |
| `http://127.0.0.1:8000/docs` | 在线 OpenAPI / Swagger UI |

---

## 附录：一次完整操作命令速查

以下假设 `project_id=1`，保存设置后 `run_id=16`，`report_id=9`：

```bash
# 1. 创建项目
curl -X POST .../projects -d '{"project_name":"示例项目","industry":"文旅演艺"}'

# 2. 保存监测设置（含品牌名称 + 激活问题集）
curl -X PUT .../projects/1/monitor-setup -d '{...,"activate_prompt_set":true}'

# 3. 创建运行
curl -X POST .../runs -d '{"project_id":1,"platform_codes":["qwen"]}'

# 4. 轮询直到 completed
curl .../runs/16

# 5. 触发分析
curl -X POST .../runs/16/analyze

# 6. 看板
curl .../projects/1/dashboard?run_id=16

# 7. 生成并下载报告
curl -X POST .../runs/16/reports -d '{"formats":["md","html","pdf"]}'
curl -O -J .../reports/9/download
```

（将 `...` 替换为 `http://127.0.0.1:8000/api/geo-monitoring`。）
