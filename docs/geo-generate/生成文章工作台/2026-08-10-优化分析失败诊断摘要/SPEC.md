# 优化分析失败诊断摘要 SPEC

> 日期：2026-08-10
> 状态：已实施
> API 前缀：`/api/geo-generate`
> 实施计划：范围小，与实现同步完成；无独立长 PLAN
> 前置：
>
> - [优化理由 LLM 生成 SPEC](../2026-08-09-优化理由LLM生成/SPEC.md)（原子发布、整批失败；后续被逐条落库覆盖）
> - [优化理由内容下钻 SPEC](../2026-08-10-优化理由内容下钻/SPEC.md)
> - **后续覆盖：** [2026-08-12-优化分析理由逐条落库 SPEC](../2026-08-12-优化分析理由逐条落库/SPEC.md)（成功即落库；部分失败仍 `succeeded` + `failed_prompts`）

## 1. 文档目标

~~在保持「任一理由失败整批不发布问题行」的前提下，~~ 将失败批次的 `error_summary` 扩充为可排障摘要：已通过题数、失败 `prompt_id`、校验码（若有）。

> **覆盖说明（2026-08-12）**：落库策略已改为逐条成功即写 issue；诊断模板仍可用于整批 0 成功路径的 `message`，多失败明细以 `failed_prompts` 为准，见逐条落库 SPEC §5.2 / §5.3。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | ~~仍原子发布：成功理由不落库；不引入 `partial` 状态~~ **已被覆盖**：见 [逐条落库 SPEC](../2026-08-12-优化分析理由逐条落库/SPEC.md) D1–D3 / §5.3；仍不引入 `partial_success` 状态枚举 |
| D2 | 只扩充现有 `error_summary` 的展示文案（诊断模板）；本主题实施时列为 TEXT，无独立 migration / 无新 API 字段。**后续覆盖：** 列形态改为 JSON（`message`/`detail`/`stage`/`exc_type`），诊断模板整体写入 `message`，API 仅投影字符串，见 [Worker 错误摘要 JSON 化 SPEC](../2026-08-11-Worker错误摘要JSON化/SPEC.md) |
| D3 | 成功侧只写数量：`已通过 {passed}/{total}`，不列成功 prompt_id 列表 |
| D4 | 失败侧写 `失败 prompt_id={id}`；校验码来自最终 `ReasonOutputValidationError`，去重字母序 |
| D5 | 模板：`{基础中文摘要}：已通过 {passed}/{total}；失败 prompt_id={id}（{codes}）`；无码则省略括号段 |
| D6 | 仍脱敏；落库后 `message` ≤500、`detail` ≤1000（均先脱敏再截断）。诊断模板整体写入 `message`；若截断，可把更长的脱敏诊断文本放入 `detail`。不写回答正文 / Prompt / 模型原始 JSON。截断与 JSON 形态见 [Worker 错误摘要 JSON 化 SPEC](../2026-08-11-Worker错误摘要JSON化/SPEC.md) |
| D7 | 无法定位当前 prompt（如进入串行循环前失败）时保持短摘要，不强行编造进度 |

## 3. 交付边界

### 纳入

- `run_analysis_pipeline` 串行生成循环内失败时组装诊断摘要
- 从异常链提取校验码
- 单测与 `FEATURE_CHANGES.md`

### 不做

- ~~部分 issue 落库、~~ 批次 `partial` 状态、新列、前端专用展示改造（部分 issue 落库已由逐条落库主题实现）

## 4. 成功标准

1. 第 k+1 题理由失败时，`error_summary`（后续为 JSON 的 `message`）含 `已通过 k/n` 与该题 `prompt_id`。（整批 0 成功路径仍适用；部分成功见逐条落库）
2. 校验失败时括号内含至少一个业务校验码（如 `reason_too_generic`）。
3. ~~全成功路径与「不写部分 issue」语义不变。~~ 全成功仍清空 `error_summary`；「不写部分 issue」已被逐条落库覆盖。
