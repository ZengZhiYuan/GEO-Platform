# 模力指数批量提交补齐项目业务上下文（monitorKeywords / monitorKeywordAliases / competitors）

## 背景

此前 `collection_source=molizhishu` 提交 `POST /task/batch/shared` 时，请求体只包含
`prompts`、`platforms[].platform/mode/screenshot`、可选 `regionCode`、可选
`callbackUrl/callbackHeaders`。项目已配置的目标品牌、竞品、品牌/竞品别名没有随提交下发，
导致 provider 返回的品牌分析字段（`mentionPosition` / `sentiment` /
`competitorRankings` / `allRankings`）为空或 null。

本次在提交批量监控任务时补齐这些业务入参，batch 与非 batch 两条路径行为一致。
`callbackUrl` 本次不改动。

字段口径以模力指数官方文档为准（`molizhishu-api-pub/docs/api/submit-task.md`、
`get-subtask-result.md`）。

## 新增提交字段与数据来源

| 提交字段 | 官方类型 | 数据来源 |
| --- | --- | --- |
| `monitorKeywords` | `String`（单值） | 当前 project `geo_brand` 中 `status='active'` 且 `brand_type='target'` 的**目标品牌名**。这是被监控的品牌，对应结果里的 `mentionPosition`（本品提及位置） |
| `monitorKeywordAliases` | `List[String]` | 目标品牌的 `geo_brand_alias` 中 `enabled=true` 的别名 |
| `competitors` | `List[CompetitorBrand]`，每项 `{name, aliases?}` | 当前 project `status='active'` 且 `brand_type='competitor'` 的竞品品牌；`name`=竞品名，`aliases`=该竞品 `enabled=true` 的别名 |

字段口径与省略/约束规则：

- `monitorKeywords` 是**单个字符串**（目标品牌），不是关键词数组。
- 空值一律**省略**：无别名不发 `monitorKeywordAliases`；竞品无别名则该竞品项省略 `aliases` 键。
- **官方约束**：`competitors` 存在名称非空项时 `monitorKeywords` 必填。因此
  **无 `monitorKeywords`（目标品牌）时整体不下发任何业务字段**（`monitorKeywordAliases`、
  `competitors` 一并省略）；`MolizhishuSubmitContext.as_payload_fields()` 与 adapter
  `_submit_context_fields()` 的口径完全一致，避免公共方法语义与下游规则漂移。
- 去重保序：别名与竞品按 `brand_id, id` 顺序去重。

## 关于目标品牌字段（已明确）

- 上一轮实现前对“目标品牌提交字段”尚存疑；查阅官方 `submit-task.md` 后确认：
  被监控主体即 `monitorKeywords`（单个字符串），结果字段 `mentionPosition` 即“本品（monitorKeywords 对应品牌）提及位置”。
- 因此**目标品牌 = `monitorKeywords`**，已接入，不再另设字段。

## 关于核心词（`geo_core_keyword`，不下发）

- 官方 `monitorKeywords` 是**被监控品牌**，而本平台 `geo_core_keyword`（核心词）用于问题生成与页面口径，语义不同。
- 模力指数提交接口**没有**与核心词对应的字段，故核心词不随提交下发（上一轮把 monitorKeywords 误接为核心词，已按官方文档纠正）。

## 涉及接口 / 代码

- 内部 API 契约（`/api/geo-monitoring/runs`、`projects:setup` 等）**入参与响应不变**、错误码不变；
  仅改变后端向第三方 provider 提交的 payload。
- 新增 `backend/app/geo_monitoring/services/molizhishu_submit_context.py`：
  - `CompetitorBrand`（`name` / `aliases`）、`MolizhishuSubmitContext`
    （`monitor_keywords` / `monitor_keyword_aliases` / `competitors`，
    `as_payload_fields()` 空值省略并遵守 competitors 依赖约束、`is_empty()`）。
  - `load_molizhishu_submit_context(db, project_id)`：提交前一次性加载项目上下文，
    **不发起外部 HTTP**，避免把业务查询放进外部 API 长事务。
- `backend/app/geo_monitoring/adapters/molizhishu.py`：
  - 新增常量 `MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY`、`_submit_context_fields()`
    （按官方结构做类型校验：`monitorKeywords` 单串、`monitorKeywordAliases` 串数组、
    `competitors` 对象数组；无 `monitorKeywords` 时整体丢弃）。
  - `MolizhishuAdapter._submit_task`（非 batch 单任务）与 `submit_molizhishu_shared_batch`
    （batch）统一通过 `metadata` 中的上下文键合并业务字段，保证两条路径一致。
- `backend/app/geo_monitoring/services/collection.py`：
  - batch：`execute_provider_batch` 提交前调用 `load_molizhishu_submit_context`，
    经 `metadata` 传入 `submit_molizhishu_shared_batch`。
  - 非 batch：`_claim_task_for_execution` 在**标记 running 并 commit 之前**加载上下文写入
    `TaskSnapshot`（新增 `molizhishu_submit_context` 字段），`_build_platform_query_metadata`
    注入 metadata。加载放在 commit 前是因为认领阶段异常不会被 `execute_query_task` 的 try
    捕获；放在 commit 后失败会把任务卡在 running 只能等 stale reclaim，放在 commit 前失败
    则丢弃未提交状态，任务保持 queued 可正常重新认领（代码审核 P1）。

## 拆批矩形不变

新增业务字段是提交体的顶层字段，不参与 `prompts × platforms` 笛卡尔展开，
`len(prompts) * len(platforms) == len(items)` 的矩形约束与 subTask 映射不受影响
（测试断言已覆盖）。

## 采集生命周期影响

- 采集阶段行为（提交 → 轮询 → callback → 回填）流程不变，仅提交 payload 增加业务上下文。
- 无新增配置项，`.env.example` / README / Docker 无影响。
- provider 侧因此可回填 `mentionPosition` / `competitorRankings` / `allRankings`，
  后续结构化排名落库（见 `M-provider-brand-rankings.md`）可获得更完整来源。

## 测试覆盖

- `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`：
  - `test_load_molizhishu_submit_context_from_project`：目标品牌→`monitorKeywords`、
    目标别名→`monitorKeywordAliases`、竞品→`competitors`（对象含 aliases）；停用竞品/别名/核心词均排除；核心词不进入任何字段。
  - `test_load_molizhishu_submit_context_only_target_when_no_competitors`：仅目标品牌时
    `as_payload_fields()=={"monitorKeywords": ...}`。
  - `test_load_molizhishu_submit_context_empty_when_no_target_brand`：无目标品牌时竞品不下发，`is_empty()` 且 `{}`。
  - `test_execute_provider_batch_submit_includes_project_context`：batch 提交 payload 含三字段，矩形约束保持。
  - `test_execute_provider_batch_submit_only_monitor_keyword_when_no_competitors`：仅目标品牌时只发 `monitorKeywords`。
  - `test_submit_context_payload_omits_aliases_only_without_monitor_keywords`：无 `monitorKeywords`
    但仅有别名 / 仅有竞品时 `as_payload_fields()=={}` 且 `is_empty()`（代码审核 P2 一致性）。
- `backend/tests/geo_monitoring/adapters/test_molizhishu.py`：
  - 非 batch 单任务提交含三字段（`competitors` 为对象数组、空别名省略）。
  - 无 `monitorKeywords` 时（即便带竞品/别名）整体省略业务字段，payload 仅 `prompts` / `platforms`。
- `backend/tests/geo_monitoring/test_molizhishu_collection.py`：
  - `test_context_load_failure_before_commit_keeps_task_reclaimable`：认领阶段上下文加载失败时
    任务不被卡在 running，保持 queued 可重新认领（代码审核 P1）。

验证命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\adapters\test_molizhishu.py
```

回归：`test_collection_contract.py`、`test_molizhishu_collection.py`、
`test_platform_collection_options.py` 全通过。

## 总文档同步

- `docs/API接口文档.md` / `docs/原型功能_API映射整合精简版.md` 为总文档，内部接口契约无变化，
  本功能分支仅提交本变更片段，集成阶段按需同步。
