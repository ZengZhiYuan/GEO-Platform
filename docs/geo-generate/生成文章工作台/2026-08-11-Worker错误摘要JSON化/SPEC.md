# Worker 错误摘要 JSON 化 SPEC

> 日期：2026-08-11
> 状态：已实施
> API 前缀：`/api/geo-generate`
> 实施计划：[PLAN.md](./PLAN.md)
> 前置：
>
> - [文章生成异步执行 SPEC](../2026-08-10-文章生成异步执行/SPEC.md)
> - [优化分析失败诊断摘要 SPEC](../2026-08-10-优化分析失败诊断摘要/SPEC.md)
> - [骨架分析定时调度与 Worker 合并 SPEC](../2026-08-10-骨架分析定时调度与Worker合并/SPEC.md)
> - [骨架与优化分析人工触发 SPEC](../2026-08-11-骨架与优化分析人工触发/SPEC.md)

## 1. 文档目标

统一 `worker-geo-generate` 三类任务的失败摘要落库形态：单一列 `error_summary`（JSON），同时承载**展示文案**与**排障明细**；HTTP/对外契约**只返回 `message` 字符串**。消除「仅包装文案、无法定位根因」与三类任务字段命名不一致的问题。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | **不做双字段**（不新增 `error_detail` 列）；统一为 `error_summary` JSON |
| D2 | 范围仅三类表：`geo_generate_article`、`geo_optimization_analysis`、`geo_skeleton_analysis_run`；素材/知识库任务 `error_message` 不动 |
| D3 | JSON 固定四键：`message`、`detail`、`stage`、`exc_type`；成功或非失败时整列 `NULL`（不存空对象）。**受控例外（优化分析）**：部分理由成功、部分失败时批次仍 `status=succeeded`，但 `error_summary` 非空且可含可选键 `failed_prompts`，见 [2026-08-12-优化分析理由逐条落库 SPEC](../2026-08-12-优化分析理由逐条落库/SPEC.md) D5–D6 / §5.3；全部理由成功路径仍须整列 `NULL` |
| D4 | **API 只返回 `message`**：对外字段名仍为 `error_summary`，类型为 `string \| null`（从 JSON 投影），永不返回 `detail`/`stage`/`exc_type` |
| D5 | `message` ≤500；`detail` ≤1000；均须脱敏；禁止 Key、完整 Prompt、知识/素材正文、上游响应体、完整 traceback |
| D6 | `stage` 使用受控枚举（见 §5.2）；无阶段时可为 `null` |
| D7 | Worker 结构化日志与 JSON 对齐打 `queue`/`biz_id`/`stage`/`exc_type`；不因排障需要改回 `logger.exception` 打敏感堆栈正文 |
| D8 | 须 Alembic migration；旧 TEXT 迁移为 `{"message":"<原文本>","detail":null,"stage":null,"exc_type":null}` |
| D9 | 优化分析现有「失败诊断摘要」模板（已通过题数 / 失败 prompt_id / 校验码）整体写入 **`message`**，不降级进 `detail` |
| D10 | 本期可不新增「文章详情返回 error_summary」能力；若已有或后续暴露失败文案，一律只投影 `message` |

## 3. 交付边界

### 纳入

- 三表列统一为 `error_summary` JSON（文章/骨架：`error_message` → `error_summary`；优化分析：TEXT → JSON）
- 共享构造/投影 helper（写库、读 API、单测共用）
- 三类失败写路径接入 helper；成功路径清空为 `NULL`（优化分析部分成功例外见 D3）
- Worker Actor / 关键流水线节点结构化日志
- 自动化测试、Alembic、本主题文档、`FEATURE_CHANGES.md`、工作台 API 文档中相关表述修订
- 交叉修订：文章异步执行 / 优化失败诊断 / 骨架调度 SPEC 中「`error_message` 纯文本」表述

### 不做

- 新建通用任务执行流水表
- 素材库 / `geo_brand_kb_task` 错误字段改造
- 前端改造（除非契约已暴露且需同步；本期默认 API 投影兼容字符串）
- 监测域 `geo_monitor_*` / `geo_agent_execution` 改造
- 把完整 traceback 或原始上游响应写入 JSON

## 4. 成功标准

1. 三类表失败行的 `error_summary` 均为含四键的 JSON 对象（缺省键显式 `null`，不得缺键）。
2. 任意对外 API 若返回 `error_summary`，值为 **字符串**（`message`），且响应 JSON 中不出现 `detail`/`exc_type` 嵌套对象形态。
3. 文章生成出现非受控异常时：`message` 仍为受控短文案；`detail` 含 `exc_type` 与脱敏短消息（不再只有无法区分的「文章生成失败」落库且无明细）。
4. 优化分析理由失败：`message` 仍符合诊断摘要模板；`detail`/`exc_type` 可排障。
5. 骨架投递失败等：`message` 保持既有受控码/文案（如 `dispatch_failed`）；`stage=dispatch`。
6. 历史 TEXT 数据迁移后可读，API 投影仍为原字符串。
7. 单测证明敏感串不进入 `message`/`detail`。

## 5. 数据契约

### 5.1 JSON Schema（逻辑）

```json
{
  "message": "string, required, 1..500",
  "detail": "string | null, max 1000",
  "stage": "string | null",
  "exc_type": "string | null, max 128"
}
```

示例：

```json
{
  "message": "文章生成模型调用失败",
  "detail": "GenerateLlmError: upstream timeout",
  "stage": "llm",
  "exc_type": "GenerateLlmError"
}
```

### 5.2 `stage` 枚举

| 值 | 含义 |
| --- | --- |
| `dispatch` | 入队/投递失败 |
| `claim` | 认领/状态机条件更新失败或不可认领后的失败收尾 |
| `context` | 实时上下文/前置数据不可用 |
| `llm` | 模型调用或结构化解析 |
| `persist` | 成功/失败落库本身异常（运维级；业务行可能未更新） |
| `pipeline` | 流水线其它业务失败（含优化分析串行理由、骨架阶段聚合等） |
| `null` | 历史迁移或无法归类 |

允许集合以外的值视为实现缺陷；不得自由发明同义阶段名。

### 5.3 表级变更

| 表 | 旧列 | 新列 |
| --- | --- | --- |
| `geo_generate_article` | `error_message TEXT NULL` | `error_summary JSON/JSONB NULL` |
| `geo_optimization_analysis` | `error_summary TEXT NULL` | `error_summary JSON/JSONB NULL` |
| `geo_skeleton_analysis_run` | `error_message TEXT NULL` | `error_summary JSON/JSONB NULL` |

ORM 使用既有 `JSON_VALUE`（PostgreSQL JSONB / SQLite JSON 变体）。

### 5.4 迁移规则

对非空旧 TEXT `S`：

```json
{"message": "<S 截断至 500>", "detail": null, "stage": null, "exc_type": null}
```

空/`NULL` 保持 `NULL`。

## 6. `message` / `detail` 语义

### 6.1 `message`（展示）

| 任务 | 规则 |
| --- | --- |
| 文章生成 | 维持现有受控中文摘要映射（投递失败、模型未配置、调用失败、格式无效、上下文 public_message、兜底「文章生成失败」等） |
| 优化分析 | 维持现有 `_sanitize_error_summary` + 诊断模板拼装结果作为 `message`（可至既有诊断长度策略，但最终写入前对 `message` 键截断 500；若诊断超过 500，**优先保留诊断前缀与「已通过/失败 prompt」关键段**，超长截断；完整诊断可放入 `detail` 的补充段——见 PLAN 实现细则） |
| 骨架分析 | 维持现有受控码/文案（如 `dispatch_failed`、`all_url_classification_failed`、`no_combo_succeeded` 及 `_controlled_error_message`） |

> 实现约束：若优化诊断原文经常 >500，SPEC 允许 **`message` 截断到 500**，并将未截断的脱敏诊断全文放入 `detail`（仍 ≤1000）；API 仍只返回截断后的 `message`。PLAN 须给出截断策略单测。

### 6.2 `detail`（排障）

推荐格式：`{exc_type}: {sanitized_short_message}`；无异常时可为阶段说明（如 `broker send failed`）或 `null`。  
必须先走项目既有脱敏（如 `redact_sensitive_text` / 与 LLM 失败日志同级约束），再截断。

### 6.3 `exc_type`

`type(exc).__name__`；无异常对象时 `null`。

## 7. API 契约

### 7.1 投影规则

```text
error_summary_api = error_summary["message"] if error_summary else null
```

- 字段名：`error_summary`
- 类型：`string | null`
- 不得在 OpenAPI/响应中把 `error_summary` 定义为 object

### 7.2 当前暴露面

- 文章列表/详情：现状可不返回失败文案；**若后续或联调接口返回，仅 `message`**。
- 优化分析 / 骨架：文档与 OpenAPI 中凡提及失败摘要处，改为「库内 JSON，API 仅 `message` 字符串」；人工触发失败收尾文案描述从 `error_message=dispatch_failed` 改为 `error_summary.message=dispatch_failed`。

### 7.3 错误码

无新业务错误码；本主题不改变 HTTP `code` 语义。

## 8. 日志契约

关键节点（Actor 出入口、失败收尾）使用统一前缀与字段：

```text
[geo-generate] queue=<name> biz_id=<id> stage=<stage|-> status=<succeeded|failed> exc_type=<type|->
```

- `queue`：`article_generation` / `optimization_analysis` / `skeleton_analysis`
- 禁止在日志中打印 Prompt、知识正文、上游响应体、API Key
- 骨架/优化现有 `logger.exception`：改为结构化 `error` + `exc_type`（或 `exc_info` 仅在确认无敏感上下文的窄路径保留；默认不保留堆栈正文）

## 9. 代码边界

### 9.1 共享模块（新建）

建议：`backend/app/geo_generate/services/error_summary.py`（名可变，须单一事实来源）

至少提供：

- `ErrorSummaryDict` / TypedDict 或 Pydantic 模型
- `build_error_summary(*, message, detail=None, stage=None, exc=None) -> dict`
- `project_error_summary_message(value) -> str | None`
- `migrate_legacy_text(text: str | None) -> dict | None`（供 migration 与兼容读）

仓储只存 dict/`NULL`，不拼装业务文案。

### 9.2 写路径改造点

- 文章：`services/article_generation.py`、`services/articles.py` 投递失败；`repositories/articles.py` 参数从 `error_message: str` 改为 `error_summary: dict`
- 优化：`fail_analysis` / `fail_pending_analysis` / 诊断组装出口
- 骨架：`fail_pending_run`、pipeline 终态失败、`_controlled_error_message` 调用点

### 9.3 读路径

凡 ORM → API schema，必须经 `project_error_summary_message`；禁止把原始 JSON 塞进响应模型。

## 10. 安全

与文章异步执行 SPEC §10.3、LLM 失败审计约束一致：

- `message`/`detail` 均不得含凭证、完整 Prompt、知识/素材全文、上游原始响应、Python 堆栈
- `geo_llm_call_log` 继续记录 LLM 失败；本 JSON **不替代**该审计表

## 11. 测试要求

- helper：截断、脱敏、四键齐全、`project_*` 只出 message
- migration：升级后旧字符串可投影
- 文章/优化/骨架各至少一条失败路径断言库内 JSON 与 API 字符串
- 敏感 fixture 字符串不得出现在 `detail`
- 回归：成功路径 `error_summary is NULL`（优化分析：全部理由成功；部分成功可带 `failed_prompts`，见逐条落库）

## 12. 文档与发布

- 更新本目录 SPEC/PLAN 状态至已实施（实施完成后）
- `docs/geo-generate/FEATURE_CHANGES.md` 新增条目
- 修订工作台 `API接口文档.md` 相关句子；按需同步 `apifox/geo-generate.openapi.json`
- 交叉修订前置 SPEC 中纯文本 `error_message` 表述
- 不修改监测侧总文档（`docs/API接口文档.md` 等）

## 13. 验收清单

- [x] migration upgrade/downgrade（或明确不可 downgrade 的数据说明）可用
- [x] 三表 ORM 与仓储编译通过；相关 pytest 通过
- [x] API 契约：`error_summary` 为字符串或省略，从不为 object
- [x] `FEATURE_CHANGES.md` 与交叉 SPEC 已更新
- [x] 局部目录检查：主题目录命名、`SPEC.md`/`PLAN.md` 齐全、内部链接有效
