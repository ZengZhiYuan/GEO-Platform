# 骨架分析字数档位 SPEC

> 日期：2026-10-28
> 状态：已实施（2026-10-28）
> 关联文档：
>
> - [信源文章骨架分析 SPEC](<../2026-08-09-信源文章骨架分析/SPEC.md>)（guide 数据事实源）
> - [骨架周配置推送中台 SPEC](<../2026-10-17-骨架周配置推送中台/SPEC.md>)（`wordCountLevel` 推送字段）
> - [骨架 JSON 结构精简 SPEC](<../2026-08-17-骨架JSON结构精简/SPEC.md>)（v4 起契约演进）

## 1. 文档目标

给骨架合成（Stage C）补上「成稿目标字数档位」：

- 骨架合成时由 LLM 与 `emoji` 等结构化字段一并输出 `wordCountLevel`（枚举 `5 | 6`）。
- 周配置推送把 `structures[].wordCountLevel` 从「固定 `5`」改为「透传 guide v8 字段」，历史 guide 回退 `5`。
- 不改数据库结构（`guide_json` 为无约束 JSON 列），不回填历史数据，不联动下游文章生成。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 中台码表（2026-10-28 确认）：`5` = 1000–1400 字，`6` = 1400–1800 字；没有更高档，也没有更低档。档位只表示成稿目标字数区间，不表示样本实际字数。 |
| D2 | 取值来源：LLM 在 Stage C 合成时一并输出，字段形态与 `perspective` / `emotion` / `emoji` 一致（结构化枚举，不是字数、不是区间文本）。只允许 `5` 或 `6`。 |
| D3 | 选择规则：以字数少为准。默认输出 `5`；仅当有效样本正文篇幅普遍超过 1400 字、且骨架结构确实需要更长篇幅时才输出 `6`。样本不足、篇幅混杂或无法判断时输出 `5`。 |
| D4 | 契约版本：guide_json `v7 → v8`（新增必填字段 `wordCountLevel`）；合成 prompt 版本 `21 → 22`。历史 v4–v7 guide 不回填、不改写。 |
| D5 | 推送映射：v8 的 `wordCountLevel` 合法值（`5` / `6`）原样透传；历史 v4–v7 guide 或异常值回退 `5`（与改造前行为一致，历史数据零变化）。 |
| D6 | 不联动下游：不改 `guide_markdown` 渲染、不改文章生成 prompt、不加数据库列、不加配置项。 |

## 3. 契约变更

### 3.1 guide_json v8（`SkeletonGuide`）

在 v7 基础上新增一个必填字段，其余字段保持不变：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `title` | 非空字符串 | 标题骨架文本（v7 不变） |
| `sections` | 非空字符串 | 骨架写作大纲 Markdown（v7 不变） |
| `buzzwords` | 字符串数组（≤8） | 网感词（v7 不变） |
| `maxDestinationCount` | 整数（≥0） | 目的地最大数量（v7 不变） |
| `perspective` | `first` / `second` / `third` | 人称视角（v7 不变） |
| `emotion` | `low` / `medium` / `high` | 情绪浓度（v7 不变） |
| `emoji` | `none` / `medium` / `many` | emoji 密度（v7 不变） |
| `wordCountLevel` | 整数枚举 `5` / `6` | **新增**：成稿目标字数档位，见 D1 码表 |

`schema_version` 固定为 `8`。服务端校验沿用 Pydantic（`Literal[5, 6]`）：非 5/6 即 `parse_error`，按剩余预算重试。

### 3.2 合成 prompt（v21 → v22）

System prompt 四处调整，其余规则不变：

1. 任务段：把「只提炼标题骨架、正文骨架、网感词、目的地范围与表达特征」补为同时提炼「字数档位」。
2. 分析方法：新增篇幅观察条目——按有效样本正文的 `body_chars` 与结构详略判断成稿目标字数档位，不输出具体字数。
3. 输出要求：从「七个字段」改为「八个字段」，新增 `wordCountLevel` 说明（码表、以字数少为准、只输出 5 或 6）。
4. `# 七、样本与约束处理` 的 `body_chars` 条目改写：允许用 `body_chars` 判断字数档位，但仍禁止把样本字数机械复制为结构数量或章节数。
5. 输出格式与输出前自检补齐该字段。

User prompt 的字段清单同步补 `wordCountLevel`。

### 3.3 周配置推送映射

| 中台字段 | v8 来源 | 历史 / 异常 |
| --- | --- | --- |
| `structures[].wordCountLevel` | `guide_json.wordCountLevel`（`5` / `6`） | 回退 `5` |

可推 guide 的 `schema_version` 白名单从 `(4, 5, 6, 7)` 扩为 `(4, 5, 6, 7, 8)`；`run_analysis_input` 的同一白名单同步扩展，保证 v8 guide 进入 run 级整体分析。

## 4. 校验与兜底

| 环节 | 行为 |
| --- | --- |
| LLM 输出 | 非 `5` / `6` → Pydantic 校验失败 → `parse_error` → 按预算重试；重试耗尽 → `skipped / invalid_output`（既有语义） |
| 落库 | `guide_json` 原样存 `wordCountLevel` |
| 推送 | 合法 `5` / `6` 透传；`bool`、字符串、`4` / `7` 等一律回退 `5` |
| 历史 run | v4–v7 guide 无该字段 → 推送回退 `5`，与改造前完全一致 |

## 5. 影响范围

- 代码：`guide_schema.py`（v8 契约）、`prompts.py`（v22 与字数规则）、`week_push.py`（透传映射）、`run_analysis_input.py`（白名单）、`models.py`（注释）。
- 无数据库迁移、无配置项、无 API 契约变化（推送 payload 字段名与类型不变）。
- 历史数据：不回填、不改写；推送历史 run 仍发 `5`。

## 6. 测试与验证

| 类别 | 覆盖点 |
| --- | --- |
| 契约单测 | v8 必填 `wordCountLevel`；`5` / `6` 通过；`4` / `7` / 字符串 / 缺失拒绝；schema 导出含整数枚举 |
| 合成单测 | 合法 v8 输出渲染 `guide_markdown`；JSON 持久化带新字段；`parse_error` 重试语义不变 |
| prompt 单测 | 版本 22；system prompt 含码表与「以字数少为准」；输出字段清单含 `wordCountLevel` |
| 推送单测 | v8 `5` / `6` 透传；v4–v7 回退 `5`；异常值（`4`、`true`、字符串）回退 `5`；顶层字段集合不变 |
| 整体分析输入 | v8 guide 进入 run 级分析输入 |
| 回归 | `pytest backend/tests/geo_generate/skeleton` 与 `pytest backend/tests/geo_generate`（既有基线失败单独说明） |

## 7. 明确不做

- 不让 LLM 输出具体字数或区间文本（只输出枚举）。
- 不把字数档位写进 `guide_markdown`，不改文章生成 prompt。
- 不新增数据库列、不做迁移、不回填历史 guide。
- 不改中台请求体其他字段与推送编排。
