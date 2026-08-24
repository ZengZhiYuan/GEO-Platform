# 优化分析理由逐条落库 SPEC

> 日期：2026-08-12
> 状态：待评审
> API 前缀：`/api/geo-generate`
> 实施计划：同目录 [PLAN.md](./PLAN.md)
> 关联文档：
>
> - [生成文章工作台优化分析执行 SPEC](../2026-08-08-生成文章工作台优化分析执行/SPEC.md)（编排与原子发布基线，本主题回改 §5.3 / §5.5）
> - [优化理由 LLM 生成 SPEC](../2026-08-09-优化理由LLM生成/SPEC.md)（理由生成接入点）
> - [优化分析失败诊断摘要 SPEC](../2026-08-10-优化分析失败诊断摘要/SPEC.md)（整批失败诊断，本主题部分覆盖）
> - [Worker 错误摘要 JSON 化 SPEC](../2026-08-11-Worker错误摘要JSON化/SPEC.md)（四键 JSON；本主题对「succeeded 时 error_summary 必须为 NULL」做受控例外）
> - [生成文章工作台数据库设计说明书_V1.0.md](../2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md)（§6.5 / §7.2 原子发布表述需回改）
> - `docs/geo-generate/FEATURE_CHANGES.md`（实现后追加）

## 1. 文档目标

将优化分析「多问题理由生成」从 **全有或全无原子发布** 改为 **成功一条落库一条**，避免单题 LLM 失败浪费已成功调用。

批次终态仍只用现有枚举：`pending` / `running` / `succeeded` / `failed`。**不引入 `partial_success`**。部分失败时批次仍标 `succeeded`，并在 `error_summary.failed_prompts` 中写明失败项。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | **逐条落库**：单条理由生成成功后立即独立短事务写入对应 `geo_optimization_issue`，不等待整批结束 |
| D2 | **不中断其余**：并行生成时单条失败只记入失败列表，**不** `cancel` 其它 in-flight 任务 |
| D3 | **终态不用 `partial_success`**：有 ≥1 条已落库 issue → `status=succeeded`；0 条成功 → `status=failed` |
| D4 | **失败明细在 DB**：挂在 analysis 的 `error_summary` 上，新增可选键 `failed_prompts`（见 §5）；成功项仍只体现为 issue 行 |
| D5 | **全部成功**：`status=succeeded`，`error_summary=NULL`（保持 JSON 化 SPEC「成功清空」语义） |
| D6 | **部分成功**：`status=succeeded`，`error_summary` 非空且含 `failed_prompts`（**受控例外**于「成功时整列 NULL」） |
| D7 | **工作台可用性**：`get_latest_succeeded` / 列表 / 选题 / 生成文章 **不改判定**；部分成功批次因 `succeeded` 自然可用，列表只见已成功 issue |
| D8 | **本轮不做补跑**：不新增「只重跑失败 prompt」能力；人工重跑 / 周批次仍按既有规则新建批次 |
| D9 | **`reason_model`**：取本批次 **第一条成功落库** 的模型名；后续成功条若模型不一致 → 该条记入 `failed_prompts`（`code=reason_model_mismatch`），不写 issue，不拖垮整批 |
| D10 | **对外 API**：本轮不新增 `failed_prompts` 响应字段；若有接口投影 `error_summary`，仍只返回 `message` 字符串（与 JSON 化 SPEC 一致）。失败明细以 DB 为准供运维排障 |
| D11 | **无表结构变更**：不新增列 / 状态枚举值 / migration；复用现有 JSON `error_summary` |
| D12 | **骨架分析不在本主题范围** |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| 流水线 | 改造 `run_analysis_pipeline` / `_generate_reasons_parallel`（或等价拆分）：成功即落库、失败收集、终态收尾 |
| 失败摘要 | `error_summary` 支持 `failed_prompts`；`message` 含成功/失败计数摘要 |
| 异常收尾 | 流水线未捕获异常 / 业务失败时：若已有 issue → `succeeded` + `failed_prompts`；若无 issue → `failed` |
| 测试 | 覆盖：全成功、部分失败、全失败、模型不一致、崩溃式异常后已有 issue 的收尾 |
| 文档 | 本 SPEC/PLAN；回改相关旧 SPEC / 数据库说明书中「原子发布 / failed 不得留部分问题行」；`FEATURE_CHANGES.md` |

### 3.2 明确不做

- 引入 `partial_success` 状态或改 CheckConstraint
- 失败 prompt 自动补跑 / 同 analysis 续跑
- 前端改造；`GET optimization-issues` 契约扩展 `failed_prompts`
- 骨架分析落库策略变更
- `running` 期间对外展示进行中 issue（列表仍只读最新 `succeeded`）
- 修改确定性判定 / 优先级 / 范围选择逻辑

## 4. 成功标准

1. N 题理由中第 k 题失败、其余成功时：库中有 **N−1**（或实际成功数）条 issue，analysis 为 `succeeded`，`error_summary.failed_prompts` 含失败 `prompt_id`。
2. 全部理由失败：0 条 issue，`status=failed`，`error_summary` 含全部失败项（或等价汇总 + `failed_prompts`）。
3. 全部成功：issue 齐全，`error_summary IS NULL`。
4. 单条失败后其余 in-flight 任务仍执行完毕（不因首败 cancel）。
5. 成功一条即可见于 DB（同 analysis_id），无需等待整批结束。
6. 既有「空待优化问题 → succeeded、无 issue」路径不变。
7. 自动化测试证明以上行为；无真实 LLM / Redis。

## 5. 数据契约

### 5.1 状态机（终态规则）

| 条件 | `status` | `error_summary` | issue 行 |
| --- | --- | --- | --- |
| 零待优化问题（评价后为空） | `succeeded` | `NULL` | 无 |
| 全部理由成功 | `succeeded` | `NULL` | 全部 |
| 部分理由成功、部分失败 | `succeeded` | 非空，含 `failed_prompts` | 仅成功项 |
| 全部理由失败 | `failed` | 非空，含 `failed_prompts` | 无 |
| 无合格监测 Run 等非理由失败且尚未写 issue | `failed` | 既有四键诊断 | 无 |
| 理由阶段中途未捕获异常，但已有 ≥1 issue | `succeeded` | 非空，含已失败/未完成项 | 已落库项保留 |
| 同上且 0 issue | `failed` | 既有诊断 | 无 |

认领 `pending→running` 行为不变。

### 5.2 `error_summary` 扩展

在 [Worker 错误摘要 JSON 化](../2026-08-11-Worker错误摘要JSON化/SPEC.md) 固定四键之上，**可选**增加：

```json
{
  "message": "部分优化理由生成失败：成功 3/5",
  "detail": null,
  "stage": "llm",
  "exc_type": null,
  "failed_prompts": [
    {
      "prompt_id": 1002,
      "code": "reason_llm_unavailable",
      "message": "优化理由生成服务不可用"
    }
  ]
}
```

| 字段 | 约束 |
| --- | --- |
| 四键 | 仍必填；`message`/`detail` 先脱敏再截断（500 / 1000） |
| `failed_prompts` | 数组；仅当存在失败项时出现；全成功路径不得出现该键（整列 `NULL`） |
| `failed_prompts[].prompt_id` | 正整数 |
| `failed_prompts[].code` | 短码，如 `reason_llm_unavailable`、`reason_model_mismatch`、`reason_output_invalid`、`pipeline_aborted`；未知异常可用 `reason_failed` |
| `failed_prompts[].message` | 脱敏短文案，单条建议 ≤200 字 |

`message` 推荐模板：

- 部分成功：`部分优化理由生成失败：成功 {passed}/{total}`
- 全失败：`优化理由生成失败：成功 0/{total}`（可继续附带首个失败码摘要，总长仍 ≤500）

旧「单点失败诊断」模板（`已通过 k/n；失败 prompt_id=…`）在**整批 0 成功**路径可继续用于 `message` 主文案；多失败明细以 `failed_prompts` 为准。

### 5.3 与旧契约的显式覆盖

下列历史约束被本主题覆盖（实现与文档回改须一致）：

| 旧约束 | 新约束 |
| --- | --- |
| 问题行与 `succeeded` 同短事务原子写入 | 成功 issue 可先于终态写入；终态短事务只更新 analysis（及必要时补齐 `monitor_run_ids` / `reason_model`） |
| `failed` 批次不得保留部分问题行 | 理由阶段「全失败」仍不留 issue；若异常收尾前已有 issue，改为 `succeeded` + `failed_prompts`，**保留**已写行 |
| 任一理由失败整批失败 | 单条失败不导致整批失败（除非 0 成功） |
| 成功时 `error_summary` 必须 NULL | 部分成功例外：`succeeded` 可带 `failed_prompts` |

## 6. 执行编排变更

### 6.1 理由阶段（替换原子发布）

对每个待优化问题（并行度仍由 `GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY` 控制）：

1. 事务外调用理由生成器。
2. **成功**：独立短事务 `create_issue`（单行）；记录 `reason_model`（首胜者）；进度日志可打成功数。
3. **失败**：不写 issue；追加 `failed_prompts` 项；继续其它任务。
4. 全部 future 结束后进入终态短事务：
   - 写/更新 `monitor_run_ids`、`reason_model`、`completed_at`、`status`
   - 按 §5.1 设置或清空 `error_summary`

### 6.2 `publish_succeeded` 语义调整

原「同事务 bulk `create_issues` + succeeded」拆为：

- `persist_issue(...)`：单条成功短事务（或等价仓储调用）
- `finalize_analysis(...)`：终态短事务（succeeded/failed + error_summary + 元数据）

允许保留旧函数名作薄包装，但测试与文档须按新语义断言。

### 6.3 并发与幂等

- `uq_geo_optimization_issue_analysis_prompt`：同 analysis 同 prompt 不得重复写；实现须保证每 prompt 最多成功落库一次。
- 每条 issue 使用独立 Session（或短事务），禁止在持有写事务时调 LLM。
- Actor `max_retries=0` 不变；本轮不做失败补跑。

### 6.4 已知风险（本轮接受）

Worker 进程在「已写部分 issue、尚未 finalize」时被杀，可能留下 `running` + 部分 issue。本轮不新增续跑；与现网「卡在 running」同类运维问题，留待后续主题（如超时回收 / 补跑）。

## 7. API / 产品影响

| 面 | 影响 |
| --- | --- |
| `GET .../optimization-issues` | 契约不变；部分成功批次作为最新 `succeeded` 返回**已成功** issue |
| 人工重跑 / 周批次 | 不变；不自动补失败题 |
| 文章生成 | 仍要求最新成功分析；部分成功可用 |
| 前端 | 无强制改造；运维可通过 DB 查 `failed_prompts` |

## 8. 测试要求

- SQLite + Stub broker + Fake 理由生成器；禁止真实 LLM。
- 至少覆盖 §4 成功标准 1–6。
- 回归：空问题 succeeded；无合格 Run → failed 且无 issue；认领幂等。
- 断言：部分失败路径**不会**因首败取消其余生成器调用（可用 Fake 调用计数）。

## 9. 文档与回改

实现完成后必须：

1. 更新 `docs/geo-generate/FEATURE_CHANGES.md`（摘要 / 影响范围 / 验证方式）。
2. 交叉修订本 SPEC「关联文档」中标明的旧 SPEC / 数据库说明书冲突句。
3. 局部目录检查：主题目录命名、`SPEC.md`/`PLAN.md` 齐全、内部链接有效。

## 10. 验收清单

- [ ] 部分失败 → `succeeded` + 成功 issue + `failed_prompts`
- [ ] 全失败 → `failed` + 0 issue + `failed_prompts`
- [ ] 全成功 → `succeeded` + `error_summary IS NULL`
- [ ] 单测绿；相关旧文档已回改；`FEATURE_CHANGES.md` 已记
- [ ] 无 migration；无前端必改项
