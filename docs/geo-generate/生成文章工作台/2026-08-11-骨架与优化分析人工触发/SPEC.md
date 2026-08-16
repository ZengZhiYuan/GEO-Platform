# 骨架与优化分析人工触发 SPEC

- 日期：2026-08-11
- 状态：已实施
- API 前缀：`/api/geo-generate`
- 关联主题：
  - [生成文章工作台优化分析执行](../2026-08-08-生成文章工作台优化分析执行/SPEC.md)（人工优化分析已有；本主题收紧进行中冲突）
  - [信源文章骨架分析](../2026-08-09-信源文章骨架分析/SPEC.md)（pipeline / actor）
  - [骨架分析定时调度与 Worker 合并](../2026-08-10-骨架分析定时调度与Worker合并/SPEC.md)（定时批次；当时明确不做手动触发 API，由本主题补齐）
  - [骨架分析逐任务化与同步初始化](../2026-08-13-骨架分析逐任务化与同步初始化/SPEC.md)（覆盖本主题骨架 POST 的异步入队长 Actor 语义）

> **当前行为（2026-08-13 起）**：骨架人工 POST 不再「建 pending 后投递 `analyze_skeleton_run` 并返回 `status=pending`」。请求内同步完成 Stage A，返回 `running` / `succeeded` / `failed` 及计数字段；分类与组合异步。进行中冲突 `40948`、绕过间隔幂等、broker 预检 `50343` 仍有效。下文保留本主题历史决策。

## 1. 背景与目标

测试环境已部署 GEO 生成侧服务，需要可 HTTP 触发的**按项目**接口，分别启动：

1. **信源文章骨架分析**（~~`skeleton_analysis` 队列 / `analyze_skeleton_run`~~ **已被覆盖（2026-08-13）**：人工 POST 同步 Stage A；分类/组合走 `skeleton_task` / `classify_skeleton_source` 与 `analyze_skeleton_combo`）
2. **优化分析**（生成待优化问题批次；`optimization_analysis` 队列 / `analyze_optimization_analysis`）

并要求两类任务在控制台（worker / API 进程日志）输出**流程清晰的中文 INFO 日志**，便于联调审计与问题追踪。

## 2. 交付边界

### 2.1 纳入

| 项 | 说明 |
| --- | --- |
| 骨架人工触发 API | `POST /projects/{project_id}/skeleton-analysis-runs`，~~异步建 pending run 并投递~~ **已被覆盖（2026-08-13）**：同步 Stage A 初始化后分类/组合异步；见逐任务化 SPEC §8.2 |
| 优化分析人工触发 | 沿用现有 `POST /projects/{project_id}/optimization-analysis-runs`；**新增**进行中冲突校验 |
| 周期幂等 | 人工触发**一律绕过**定时批次的周期幂等（骨架间隔天数 / 优化分析自然周）与优化分析 pre-filter |
| 进行中冲突 | 同项目已存在 `pending` 或 `running` 同类型任务 → **拒绝新建**，HTTP `409` / `40948`，`data` 带回进行中任务 `id` + `status` |
| 中文审计日志 | 触发点、认领、关键阶段起止、终态摘要；禁止泄露 Prompt / 凭证 / 正文全文 / 上游原始响应 |
| 文档 | 本目录 SPEC/PLAN；回改骨架调度 SPEC「不做手动触发」表述；实施后更新工作台/根 API 文档、OpenAPI、`FEATURE_CHANGES.md` |
| 测试 | SQLite + Stub/Fake dispatch；覆盖新建、冲突、broker 不可用、租户隔离；日志可用 caplog 断言关键中文片段 |

### 2.2 明确不做

- 全量批次 HTTP 触发（仍由 scheduler + batch actor 负责）
- 文章生成（`generate-articles`）触发改造
- 同步执行完整 pipeline（~~不在 API 请求内跑 LLM/抓取~~ 该边界仍成立：分类 LLM 与 Agent/抓取仍不在 HTTP 内。**已被覆盖的是「整次 POST 纯异步入队」**：Stage A 现已同步。见逐任务化 SPEC D2 / D4）
- 新增表 / 字段 / Alembic migration
- 前端页面
- 修改定时 cron 表达式或批次扫描语义（除文档交叉引用外）
- 超时回收进行中任务（本主题不做 stale reclaim；冲突即拒绝）

## 3. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 任务范围：骨架分析 + 优化分析（不含文章生成） |
| D2 | 触发粒度：仅按项目 |
| D3 | 人工触发强制新建（绕过周期幂等）；失败批次不阻塞再次触发 |
| D4 | 存在 `pending`/`running` → 拒绝新建并返回进行中 `id`/`status` |
| D5 | 路径形态对齐优化分析：`.../skeleton-analysis-runs` |
| D6 | 冲突码新建 `40948`（HTTP 409）；与 AI 归纳 `40943` 区分 |
| D7 | `BusinessException` 最小扩展可选 `data`，供冲突响应携带进行中任务信息 |

## 4. API 契约

### 4.1 骨架分析人工触发

`POST /api/geo-generate/projects/{project_id}/skeleton-analysis-runs`

**请求：** 无 body。鉴权与现有生成域一致（`require_api_auth`）。

**成功 `data`：**

```json
{
  "id": 1201,
  "status": "pending",
  "window_start": "2026-07-12T01:00:00",
  "window_end": "2026-08-11T01:00:00"
}
```

~~当时成功 `status` 固定为 `pending`，仅返回窗口。~~ **已被覆盖（2026-08-13）**：成功 `status` 为 `running` / `succeeded` / `failed`，并返回 `source_count` / `url_total` / `combo_*` / `initialization_elapsed_ms` / `error_message`。见逐任务化 SPEC §8.2。

时间字段为 store timezone 序列化（与优化分析 `period_*` 一致，`mode=json`）。

**处理流程：**

1. `ensure_project_tenant_access`；不存在/跨租户 → `40400`。
2. broker 预检（复用 `ensure_generation_broker_available` / 与优化分析相同的 `50343` 语义）；不可用 → **不建 run**。
3. 查询该项目是否存在未删除且 `status ∈ {pending, running}` 的骨架 run；若有 → `40948`，`data={"id","status"}`（取最新一条：`created_at desc, id desc`）。
4. 短事务：`create_skeleton_run` → `commit`。
5. ~~`analyze_skeleton_run.send(run_id)`；投递异常时：先 `fail_pending_run`（`error_summary.message=dispatch_failed`），再抛 `BusinessException(message="生成分发器不可用", code=50343, status_code=503)`（与预检共用码，靠上下文区分；**不得留下永久孤儿 pending**）。~~ **已被覆盖（2026-08-13）**：成功路径改为调用 `prepare_skeleton_run` 并等待 Stage A 完成；broker 预检失败仍 `50343` 且不创建 run。prepare 过程中单条发送失败不回滚已提交 manifest。
6. ~~仅投递成功后返回新建 run 的 `id/status/window_*`。~~ **已被覆盖（2026-08-13）**：返回同步初始化后的计数与 `initialization_elapsed_ms`。
7. API 进程打中文 INFO：触发受理、project_id、run_id、status。

**不**调用 `has_recent_non_failed_run` / 间隔天数跳过。

### 4.2 优化分析人工触发（行为增量）

路径不变：`POST /api/geo-generate/projects/{project_id}/optimization-analysis-runs`

相对 [优化分析执行 SPEC §8](../2026-08-08-生成文章工作台优化分析执行/SPEC.md) 的变更：

| 原语义 | 本主题 |
| --- | --- |
| 不做请求级幂等；重复调用可建多条 | 同项目存在 `pending`/`running` 时拒绝，返回 `40948` + 进行中 `id/status` |
| 绕过周幂等与 pre-filter | **保持** |
| 成功响应 `id/status/period_start/period_end` | **保持** |
| broker 不可用 `50343` | **保持** |

冷启动 `ensure_initial_optimization_analysis`：仅在**零记录**时调用 `trigger_manual_run`，与本冲突规则兼容（有 pending/running 时本就不会新建）。

### 4.3 冲突响应形态

```json
{
  "code": 40948,
  "message": "骨架分析任务执行中",
  "data": { "id": 1200, "status": "running" }
}
```

优化分析冲突时 `message` 为「优化分析任务执行中」。HTTP status = `409`。

为实现该 `data`，`BusinessException` 增加可选参数 `data: Any | None = None`；全局 handler 传入 `fail(code=..., message=..., data=exc.data)`。既有调用方不传 `data` 时行为不变（`data=null`）。

## 5. 模块落点

| 层 | 文件 | 职责 |
| --- | --- | --- |
| API | 新建 `api/skeleton_analysis.py`；修改 `api/optimization_analysis.py`（可选仅改 service） | 路由 |
| Schema | `schemas/articles.py` 或新建 `schemas/skeleton.py` | `SkeletonAnalysisRunResponse`；冲突 data 可用 TypedDict/简单 model |
| Service | `services/skeleton_pipeline.py` 新增 `trigger_manual_skeleton_run`；`services/optimization_analysis.py` 的 `trigger_manual_run` 增加进行中校验与日志 | 触发编排 |
| Repo | `repositories/skeleton.py`、`repositories/optimization_analyses.py` | `get_in_progress_*`（pending/running 最新一条） |
| Actor | `worker/actors/skeleton_analysis.py`、`optimization_analysis.py` | 中文日志补齐 |
| Core | `core/exceptions.py` | `BusinessException.data` |
| 注册 | `geo_generate/api/__init__.py` | include 骨架 router |

禁止平行实现第二套 pipeline / 第二套 actor；必须复用 `create_skeleton_run`、`run_skeleton_pipeline`、`trigger_manual_run`、`run_analysis_pipeline`。

## 6. 中文审计日志要求

统一前缀与字段，便于 `grep`：

- 骨架：`[骨架分析]`
- 优化分析：`[优化分析]`

### 6.1 必须出现的节点（INFO，除非另注）

**触发（API/service）：**

- 受理：`project_id`、将创建/已冲突
- 冲突：进行中 `id`、`status`（WARNING 或 INFO 均可，推荐 WARNING）
- 投递成功：任务 `id`、队列名
- 投递失败：任务 `id`、原因摘要（ERROR；脱敏）

**骨架 pipeline（已有大量中文，本主题校对补齐）：**

- 开始 / 抢占成功或跳过
- 阶段 A/B/C（或现有阶段名）开始与完成，附计数（信源数、URL、组合成功/失败等）
- 终态：`succeeded` / `partial_success` / `failed` + 关键计数；失败附脱敏 `error_summary.message`（库内 JSON）

**优化分析 pipeline（当前英文偏多，本主题补齐）：**

- 开始：`analysis_id`、`project_id`
- 认领成功或跳过
- 范围选择完成：`monitor_run_ids` 数量、`period_start/end`（不要打印完整 ID 列表过长时可只打 count）
- 平台评价完成：待优化问题数
- 理由生成进度：可选「第 i/n」或仅起止 + 成功数
- 终态：`succeeded`/`failed` + 问题数；失败附脱敏 `error_summary`（库内 JSON，API 仅投影 `message`）

### 6.2 禁止

- Prompt 全文、系统/用户消息、API Key、Cookie、网页正文全文、LLM 原始 JSON 大块
- 在 `APP_ENV=prod` 回退到 Fake LLM 或打桩 broker

Actor 层失败日志使用中文摘要；`exception` 堆栈可保留给 ERROR（注意勿在 message 中拼接敏感正文）。

## 7. 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目不存在 / 跨租户 |
| `422` | 200 | 路径参数校验失败 |
| `40101` | 401 | 鉴权开启但租户无效（既有） |
| `40948` | 409 | 同项目同类型任务 `pending`/`running`，拒绝新建；`data.id/status` |
| `50343` | 503 | broker 不可用（骨架与优化分析人工触发均适用；靠 message 区分） |

异步执行失败不经触发 HTTP 暴露，落任务 `failed` + 脱敏摘要；前端/联调继续用既有查询口轮询（优化分析：`GET optimization-issues` 的 `analysis_run_status`；骨架：后续若无专用查询，可暂用 DB/脚本/日志；**本主题不强制新增骨架查询 API**）。

## 8. 安全与隔离

- 全部读写限定 `project_id` + 未删除；鉴权开启时 `tenant_id` 一致。
- 不改变回调 token、租户边界。
- 投递失败不得留下永久屏蔽后续触发的孤儿 `pending`（骨架对齐批次 `fail_pending_run`）。

## 9. 文档与交叉修订（实施阶段）

| 文档 | 变更 |
| --- | --- |
| 本目录 SPEC/PLAN | 本主题真源 |
| `2026-08-10-骨架分析定时调度与Worker合并/SPEC.md` §2.3 / §3 | 「不为骨架分析提供手动触发 API」改为指向本主题 |
| `2026-08-08-生成文章工作台优化分析执行/SPEC.md` §8.1 | 补充进行中冲突 `40948` |
| `生成文章工作台/API接口文档.md`、`docs/geo-generate/API接口文档.md` | 路由、错误码、冲突 data |
| `apifox/geo-generate.openapi.json` 与主题 openapi（若有） | 新增骨架 POST；优化分析冲突说明 |
| `FEATURE_CHANGES.md` | 实施完成后追加条目 |

## 10. 验收

- 骨架：无进行中 → 建 run 并 Fake dispatch 收到 `run_id`；有 pending/running → `40948` 且 `data` 正确；broker 挂 → `50343` 零写入。~~本主题验收以异步入队为准。~~ **当前验收（2026-08-13）**：成功响应须已冻结 `source_count`/`url_total`，且请求内未调用分类 LLM / Agent / 抓取。
- 优化分析：同上冲突行为；仍绕过周幂等；成功响应字段不变。
- 日志：触发与 pipeline 关键节点含中文前缀与 `project_id`/任务 id；单测对关键 logger 记录做片段断言（不必全量金样）。
- 租户隔离：跨租户项目 `40400`。
- 无 migration；`git diff --check`；局部目录含 SPEC/PLAN。

## 11. 非目标重申

不提供「强制杀死进行中任务」接口；运维若需重跑，须等待现任务终态或手工改库（生产不推荐）。测试环境联调遵循冲突拒绝语义，避免双跑烧 LLM/抓取。
