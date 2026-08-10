# 待优化问题列表冷启动 ensure SPEC

> 日期：2026-08-10
> 状态：已实施
> API 前缀：`/api/geo-generate`
> 实施计划：[PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台查询与编辑 API SPEC](../2026-08-08-生成文章工作台查询与编辑API/SPEC.md)（`GET optimization-issues` 既有契约）
> - [生成文章工作台优化分析执行 SPEC](../2026-08-08-生成文章工作台优化分析执行/SPEC.md)（`trigger_manual_run` / 批次状态机）
> - [生成文章工作台需求说明书](../生成文章工作台需求说明书.md)（创作向导第一步空态）

## 1. 文档目标

首次进入生成文章工作台、且项目**尚无成功优化分析批次**时，在 `GET /projects/{project_id}/optimization-issues` 上**异步 ensure 一次**分析任务：HTTP 立即返回空列表，后台投递既有 analyze actor；响应新增进行中信号，供前端展示「分析中」并轮询。

本主题**不**改变周扫调度、**不**新建触发 API、**不**在已有成功批次或仅有 failed 时自动重跑。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 触发挂在既有 `GET .../optimization-issues`；不新增 ensure/POST 专用路由 |
| D2 | 仅当项目**没有任何未软删分析记录**时自动建批并投递；有成功批次、有 pending/running、或仅有 failed → 均不自动新建 |
| D3 | HTTP **始终异步语义**：ensure 只 `.send()`，不在请求内跑流水线；当次响应在成功批次出现前保持 `analysis=null`、`issues=[]`、`total=0` |
| D4 | 响应新增必填字段 `analysis_run_status`，枚举见 §5.2；用于前端「分析中 / 失败 / 可展示」判断 |
| D5 | 最新为 `failed` 时**不再自动 ensure**；用户通过既有 `POST .../optimization-analysis-runs` 人工重跑 |
| D6 | 有进行中（`pending`/`running`）时只回报状态、不新建 |
| D7 | 有成功批次时：`analysis`/`issues` 仍取最新成功批次；`analysis_run_status=succeeded`。同项目上更新的人工重跑进行中**不**改变本字段（冷启动信号，非「当前活跃 run」面板） |
| D8 | ensure 复用 `trigger_manual_run`（含租户校验、broker 检查、建 pending、投递）；不绕开其安全与窗口语义 |
| D9 | GET 路径 broker 不可用：**不建批次**、不抛 503，返回 `analysis_run_status=none`（工作台可读优先）；人工 POST 仍按既有契约 `50343` |
| D10 | 本期以后端契约与服务逻辑为主；前端轮询/文案可另立，但契约必须足够前端独立接入 |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| GET 冷启动 ensure | 无任何分析记录时异步触发一次 |
| `analysis_run_status` | Schema / OpenAPI / 工作台 API 文档同步 |
| 去重与状态投影 | 仓储查询最新批次状态；进行中/失败不重复 ensure |
| 测试 | service + API 契约；Fake dispatch，不连真实 LLM/broker |
| 文档 | 本目录 SPEC/PLAN、`FEATURE_CHANGES.md`；交叉修订查询与编辑 / 优化分析执行 SPEC 中与本行为冲突的句子 |

### 3.2 明确不做

- 周扫 Cron / 批次 actor 改造
- 新表、Alembic、新错误码（除沿用既有 `40400` 等）
- 前端页面实现（本仓库可不改 `frontend/`）
- 成功批次后的「重跑中」指示、SSE/WebSocket
- failed 后的自动重试 / 冷却重试
- 监测侧两份总文档
- 骨架分析链路

## 4. 数据流

```text
GET /projects/{project_id}/optimization-issues
  → ensure_project_tenant_access
  → succeeded = get_latest_succeeded(project_id)
  → if succeeded:
        return analysis=meta(succeeded), issues=list, total=N,
               analysis_run_status="succeeded"
  → latest = get_latest_analysis_any_status(project_id)  # 未软删，按 id/created 最新
  → if latest is pending|running:
        return analysis=null, issues=[], total=0,
               analysis_run_status=latest.status
  → if latest is failed:
        return analysis=null, issues=[], total=0,
               analysis_run_status="failed"
  → if latest is None:
        try:
            trigger_manual_run(...)   # 建 pending + send；失败见 D9
            return analysis=null, issues=[], total=0,
                   analysis_run_status="pending"
        except broker unavailable (或等价):
            return analysis=null, issues=[], total=0,
                   analysis_run_status="none"
```

约束：

- 不在 GET 请求内执行优化分析流水线、不调 LLM、不做监测聚合。
- 外部投递在短事务提交建批之后（沿用 `trigger_manual_run`）。
- 并发双 GET 的极端竞态允许产生两条 pending（与重复点人工重跑同级）；实现可用「创建前再查一次有无任意记录」降低概率，**不**强制引入新 advisory lock。
- 日志只记 `project_id` / `analysis_id` / status，不记 Prompt、凭证、上游原文。

## 5. HTTP 契约

### 5.1 路由

`GET /api/geo-generate/projects/{project_id}/optimization-issues`

路径、鉴权、`project_id` 校验不变。无查询参数变化。

### 5.2 成功响应 `data`

在既有字段上**追加**必填 `analysis_run_status`：

```json
{
  "analysis": null,
  "issues": [],
  "total": 0,
  "analysis_run_status": "pending"
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `analysis` | object/null | 仍为**最新成功批次**元信息；无成功则为 `null` |
| `issues` | array | 成功批次下的问题列表；无成功则为 `[]` |
| `total` | int | `len(issues)` |
| `analysis_run_status` | string | 见下表 |

`analysis_run_status` 枚举：

| 值 | 含义 | 前端建议 |
| --- | --- | --- |
| `none` | 无成功批次，且当前无法/未触发分析（含 broker 不可用） | 空态；可提示稍后或联系运维 |
| `pending` | 已有或刚 ensure 的待执行批次 | 「分析中」，轮询本接口 |
| `running` | 分析执行中 | 同上 |
| `succeeded` | 存在可展示的成功批次 | 渲染 `issues`（可为空列表，表示窗口内无待优化项） |
| `failed` | 无成功批次，且最新记录为失败 | 空态 + 引导人工重跑（既有 POST） |

兼容：旧客户端忽略未知字段仍可工作；新客户端必须以 `analysis_run_status` 区分「冷启动分析中」与「真的没有待优化问题」。

### 5.3 与人工重跑的关系

- `POST .../optimization-analysis-runs` 契约不变：可重复创建独立批次，绕过周幂等。
- 冷启动 ensure **语义等同**对该项目调用一次 `trigger_manual_run`，但响应形状仍是 GET 列表。
- 优化分析执行 SPEC §8.4 原「`failed` 不通过 GET 单独暴露」由本主题废止：`failed` 经 `analysis_run_status` 暴露；`error_summary` 仍不经本接口返回。

### 5.4 错误

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目不存在 / 跨租户 / 跨项目（与现网一致） |
| `422` | 200 | 路径参数校验失败 |

ensure 失败（投递异常）时：沿用 `trigger_manual_run` / 其调用方已有收尾；若批次已建但投递失败被标 `failed`，后续 GET 应看到 `analysis_run_status=failed` 且不再自动 ensure。

## 6. 模块落点

| 层 | 文件 | 职责 |
| --- | --- | --- |
| Repository | `repositories/optimization_analyses.py` | 新增「项目最新任意状态未软删批次」查询 |
| Service | `services/articles.py`（或抽取 ensure 辅助） | `get_workbench_issues` 扩展为返回 status + 条件 ensure |
| Trigger | `services/optimization_analysis.py` | 复用 `trigger_manual_run`；可选薄封装 `ensure_initial_run` 专供 GET（吞 broker 503） |
| Schema | `schemas/articles.py` | `OptimizationIssuesResponse.analysis_run_status` |
| API | `api/optimization_issues.py` | 组装新字段 |
| 文档 | 本目录、`FEATURE_CHANGES.md`、查询与编辑 API 文档 / openapi 局部 | 契约同步 |

## 7. 安全与隔离

- 全部查询与建批限定 `project_id` + `is_deleted=false`，鉴权开启时经既有租户校验。
- 不因 ensure 绕过 `require_target_brand` / broker 生产约束（复用 `trigger_manual_run` 内部检查；GET 仅将 broker 失败降级为 `none`）。
- 不在响应中暴露 `error_summary`、堆栈、Prompt、凭证。

## 8. 验收标准

- 项目零分析记录：首次 GET → 建 1 条 pending 并投递；响应 `analysis=null`、`issues=[]`、`analysis_run_status=pending`。
- 同一项目在 pending/running 期间再次 GET → **不**新建批次；状态为 `pending`/`running`。
- 仅有 failed：GET → `failed`，不新建；人工 POST 仍可新建。
- 有 succeeded：GET → `succeeded` + 原 issues 契约；不因 issues 为空而 ensure。
- broker 不可用且零记录：GET 200，`analysis_run_status=none`，库中无新批次。
- 自动化测试覆盖上述分支；不连真实 LLM。

## 9. 文档回改

| 文档 | 变更 |
| --- | --- |
| `2026-08-08-生成文章工作台查询与编辑API/SPEC.md` | 成功响应增加 `analysis_run_status`；空态区分「分析中 / 失败 / 无数据」 |
| 同目录 `API接口文档.md` / `article-workbench.openapi.json` | 同步字段 |
| `2026-08-08-生成文章工作台优化分析执行/SPEC.md` §8.4 | 删除「failed 不通过该接口暴露」；改为经 `analysis_run_status` |
| `docs/geo-generate/FEATURE_CHANGES.md` | 实施完成时追加变更条目 |

## 10. 非目标与后续

- 前端「分析中」UI 与轮询间隔策略。
- 成功后人工重跑的进行中指示。
- 将 ensure 从 GET 副作用迁出为显式 ensure API（若后续审计要求）。
