# 数据大盘总览接口出参精简开发文档

- 状态：已按最新需求实现（`recent_questions.items[]` 收敛为五字段、开关改为 `include_question_metrics`、总览最小预览分支跳过全部问题/平台指标计算）
- 接口：`GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`
- 兼容前缀：`/api/v1/geo-monitoring/projects/{project_id}/dashboard/overview`
- 日期：2026-07-29

## 1. 目标与范围

数据大盘首屏只消费竞品提及率榜、信源站点总览和问题聚合总览。当前总览接口在复用竞品、信源和对话服务时，额外返回并计算了页面不使用的数据。此次仅精简总览接口的预览区：

1. `competitor_preview.boards` 只保留 `mention_rate`；移除 `average_rank`、`rank_competitiveness`、`mention_count`。
2. 移除 `source_preview.items[].platform_values`，且总览请求不得再构造该平台矩阵。
3. `recent_questions.items[]` 仅保留 `prompt_id`、`prompt_text`、`prompt_type`、`run_id`、`conversation_at`；移除其它所有问题指标，其中包括 `platform_metrics`，且总览请求不得再计算这些被移除指标。

不修改 Query 参数、Run 选择、KPI、平台卡、数据范围、鉴权或错误码；不新增数据库结构和迁移。

### 1.1 当前实现缺口

若工作区已存在前一版精简实现，其 `DashboardOverviewRecentQuestionRead` 或总览问题投影仍包含 `contains_brand`、有效回答数、品牌可见度、提及、排名、SOV、情感等字段，则该实现**不能**按本文标记完成。仅去掉 `platform_metrics` 不满足本次最新要求；上述字段及其总览专用计算都必须一并移除。

## 2. 契约变更

本变更是总览接口的破坏性出参收缩。前端总览页不得再读取被移除字段；需要完整榜单、信源平台矩阵或问题平台指标时，必须调用对应的页面接口。

### 2.1 `competitor_preview`

变更后仅返回：

```json
{
  "competitor_preview": {
    "boards": {
      "mention_rate": [
        {
          "brand_id": 1,
          "brand_name": "示例品牌",
          "mention_rate": "0.500000"
        }
      ]
    }
  }
}
```

以下字段必须不存在，而非返回空数组或 `null`：

- `competitor_preview.boards.average_rank`
- `competitor_preview.boards.rank_competitiveness`
- `competitor_preview.boards.mention_count`

`mention_rate[]` 的行字段、排序、最大预览条数和既有计算口径保持不变。

### 2.2 `source_preview`

`source_preview.items[]` 保留站点公共字段：`domain`、`source_name`、`source_type`、`source_type_label`、`link_count`、`citation_rate`、`display_value`。移除 `platform_values`。

```json
{
  "source_preview": {
    "items": [
      {
        "domain": "example.com",
        "source_name": "Example",
        "source_type": "media",
        "source_type_label": "媒体",
        "link_count": 3,
        "citation_rate": "0.250000",
        "display_value": "3"
      }
    ],
    "total": 1
  }
}
```

### 2.3 `recent_questions`

`recent_questions.items[]` 只允许包含以下五个字段：

- `prompt_id`
- `prompt_text`
- `prompt_type`
- `run_id`
- `conversation_at`

`valid_answer_count`、`contains_brand`、可见度/提及/排名/SOV/情感字段及 `platform_metrics` 均必须不存在，而非返回 `null`、`0` 或空数组。

```json
{
  "recent_questions": {
    "items": [
      {
        "prompt_id": 1,
        "prompt_text": "示例问题",
        "prompt_type": "brand_info",
        "run_id": 10,
        "conversation_at": "2026-07-29T10:00:00+08:00"
      }
    ],
    "total": 1
  }
}
```

除上述五个字段外，其它字段均不得出现。`platform_codes`、`prompt_ids`、Run 与时间范围筛选仍决定问题预览的命中集合、`total` 和 `conversation_at`；不得通过返回额外指标表达筛选结果。

## 3. 兼容边界

本次不能直接从以下通用 Schema 或共享服务中删除字段，因为它们仍是独立页面的契约：

| 独立接口 | 必须继续保留的能力 |
| --- | --- |
| `GET /projects/{project_id}/competitor-analysis` | 四类 `boards` 榜单 |
| `GET /projects/{project_id}/source-analysis` | `sites.items[].platform_values` 平台矩阵 |
| `GET /projects/{project_id}/conversation-questions` | `items[].platform_metrics` |

因此，总览不得通过“先生成完整对象、再 `pop` 字段”的方式实现。该方式仍会产生不需要的平台聚合，并且会使总览与独立页面的模型边界不清晰。

## 4. 推荐实现设计

### 4.1 总览专用 Schema

在 `backend/app/geo_monitoring/schemas.py` 新增仅供总览使用的模型，并把 `DashboardOverviewOut` 的三个预览字段改为引用这些模型：

- `DashboardOverviewCompetitorBoardsRead`：只有 `mention_rate: list[CompetitorAnalysisBoardRowRead]`。
- `DashboardOverviewSourcePreviewItemRead`：复制 `SourceAnalysisSiteRead` 的公共站点字段，不声明 `platform_values`。
- `DashboardOverviewRecentQuestionRead`：只声明 `prompt_id`、`prompt_text`、`prompt_type`、`run_id`、`conversation_at` 五个字段。

保留 `CompetitorAnalysisBoardsRead`、`SourceAnalysisSiteRead`、`ConversationQuestionRead` 原样，避免改变其他页面的 OpenAPI / Pydantic 响应模型。

### 4.2 `dashboard.py` 的响应投影

在 `backend/app/geo_monitoring/services/dashboard.py`：

- `_empty_competitor_preview()` 与 `_competitor_preview_payload()` 只生成 `boards.mention_rate`。
- `_source_preview_payload()` 只投影总览站点公共字段；不能将带有 `platform_values` 的原对象直接透传。
- `_recent_questions_preview_payload()` 只投影最近问题所需的五个字段；不能将完整问题聚合行直接透传。

`_build_dashboard_overview_from_scope()` 的运行范围、`prompt_ids`、`platform_codes`、时间窗口、`data_scope` 与其它 KPI 流程不变。

### 4.3 关闭无用计算

为共享服务增加仅供内部调用的显式开关，默认值保持 `True`，让现有独立接口行为完全不变：

- 信源服务的总览调用传入 `include_platform_values=False`。在快照路径和 Answer 重算路径中均跳过每个平台 bucket、`citation_rate`、`display_value` 及列表构造；站点级 `link_count`、`citation_rate`、`display_value` 仍照常计算。
- 对话服务将仅控制平台指标的 `include_platform_metrics` 扩展/替换为语义完整的内部开关 `include_question_metrics=True`，并一路传递到问题行构造；总览调用传入 `False`。不得保留两个含义重叠的开关。
- 最小预览分支必须在问题行构造的最前面组装五个基础字段后立即返回；在该分支中跳过目标品牌快照解析、有效回答数、品牌可见度、提及、排名、SOV、情感和平台指标的计算，且不得调用 `_build_platform_metrics()`。为获得 `conversation_at` 而加载的回答事实和既有筛选/排序逻辑保留。
- `dashboard.py` 中的最近问题字段白名单也必须严格等于这五个字段，避免共享服务后续新增字段被意外透传。

开关只能由服务层内部调用，不作为公开 HTTP Query 参数。这样既消除总览无用计算，也不改变独立页面接口的默认完整数据。

### 4.4 缓存处理

总览 endpoint 的缓存参数中加入固定 shape 版本，例如 `shape=overview_preview_v2`。响应 JSON 结构已收缩，若不改变缓存 key，已有缓存可能在过期前继续返回旧字段。独立的 `source_analysis` 和 `conversation_questions` 缓存 key 不变。

## 5. 测试与验收

主要测试文件为 `backend/tests/geo_monitoring/test_dashboard_api.py`。按 Red-Green 顺序先修改/新增下列断言，确认旧实现因仍返回字段而失败，再实现最小改动。

1. 总览正常数据：`competitor_preview.boards` 的键严格等于 `{"mention_rate"}`。
2. 总览正常数据：每个 `source_preview.items[]` 均不含 `platform_values`；每个 `recent_questions.items[]` 的键严格等于 `{"prompt_id", "prompt_text", "prompt_type", "run_id", "conversation_at"}`。
3. 空总览：`competitor_preview.boards` 仍只含空的 `mention_rate`，信源与问题预览维持空数组和正确的 `total`。
4. `platform_codes`、`prompt_ids`、单 Run 和 daily-latest 时间范围：确认筛选仍生效，且最近问题预览行始终严格只含五个字段。现有依赖有效回答数、提及数、情感、SOV 或 `platform_metrics` 的总览问题断言，须替换为 `items`、`total`、`conversation_at` 和字段集合断言。
5. 通过 spy 或参数捕获验证总览调用信源/对话共享服务时分别传递 `include_platform_values=False`、`include_question_metrics=False`；最小问题预览路径不得执行平台指标或问题汇总指标计算。测试可将这些计算帮助函数替换为抛出异常的 stub，以证明该路径不会调用它们。
6. 回归保护：`source-analysis` 仍返回 `sites.items[].platform_values`，`conversation-questions` 仍返回 `items[].platform_metrics`，`competitor-analysis` 仍返回四类 `boards`。

建议验证命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_conversations_api.py
```

若实际测试文件名不同，应以仓库现有同模块测试为准；不得把未执行的命令标记为通过。

## 6. 文档与发布影响

- 数据库 / Alembic：无影响。
- 鉴权、租户、采集、分析口径、报告、部署、README、环境变量：无影响。
- 前端：总览页删除对三个竞品榜单、信源 `platform_values` 及最近问题所有非五个基础字段的读取；需要问题指标或平台指标时继续调用独立对话记录接口。
- 集成阶段：在 `test` 或指定文档集成分支，将本变更同步到 `docs/API接口文档.md` 的 §15.2，以及 `docs/原型功能_API映射整合精简版.md` 的数据大盘预览说明，并在 `docs/change-notes/_integration-log.md` 登记结果。

## 7. 非目标

- 不减少 `kpis` 或 `platforms[].analysis` 字段。
- 不改变竞品提及率、站点级指标或问题级公共指标的计算口径、排序和分页/预览限制。
- 不删除独立页面接口的完整明细字段。
- 不新增前端接口、数据库迁移或后台任务。

## 8. 实际改动记录（2026-07-29）

### 8.1 修改文件清单

- `backend/app/geo_monitoring/schemas.py`
  - 新增 `DashboardOverviewCompetitorBoardsRead`（仅 `mention_rate`）、`DashboardOverviewSourcePreviewItemRead`（站点公共字段，无 `platform_values`）、`DashboardOverviewRecentQuestionRead`（**仅 `prompt_id` / `prompt_text` / `prompt_type` / `run_id` / `conversation_at` 五字段**，无任何问题/平台指标）。
  - `DashboardOverviewCompetitorPreviewRead.boards`、`DashboardOverviewSourcePreviewRead.items`、`DashboardOverviewRecentQuestionsRead.items` 改用上述总览专用 Schema。
  - 保留 `CompetitorAnalysisBoardsRead`、`SourceAnalysisSiteRead`、`ConversationQuestionRead` 原样，独立页面契约不变。
- `backend/app/geo_monitoring/services/source_analysis.py`
  - `get_source_analysis` 与 `_build_site_rows` 增加 `include_platform_values: bool = True`。关闭时跳过每平台分桶、`platform_totals`、平台 `citation_rate` / `display_value` 与 `platform_values` 列表构造；站点级 `link_count` / `citation_rate` / `display_value` 不变。导出与独立接口默认完整。
- `backend/app/geo_monitoring/services/conversations.py`
  - `list_conversation_question_aggregates`、`_list_conversation_questions_for_runs`、`_build_question_row` 采用语义完整的内部开关 `include_question_metrics: bool = True`（**取代** 原 `include_platform_metrics`，不保留两个重叠开关）。`_build_question_row` 在开关为 `False` 时于最前面组装五个基础字段后**立即返回**，跳过 `_resolve_contains_brand_from_answers`、`_compute_metrics`、`_build_platform_metrics` 等全部问题/平台指标计算；仅为 `conversation_at` 保留已加载回答事实。独立接口默认完整。
- `backend/app/geo_monitoring/services/dashboard.py`
  - `_empty_competitor_preview()` 与 `_competitor_preview_payload()` 只生成 `boards.mention_rate`。
  - `_source_preview_payload()` 按站点公共字段白名单投影；`_recent_questions_preview_payload()` 白名单严格等于五个基础字段（`_OVERVIEW_RECENT_QUESTION_FIELDS`），不再透传共享服务返回的站点/问题对象。
  - `_build_dashboard_overview_from_scope()` 调用信源服务传 `include_platform_values=False`、对话服务传 `include_question_metrics=False`。
  - `build_dashboard_overview()` 缓存参数固定 `shape=overview_preview_v2`，使旧缓存 key 失效。
- `backend/app/geo_monitoring/services/analytics_cache.py`
  - `_CANONICAL_ENDPOINT_PARAMS["dashboard_overview"]` 由 `{}` 改为 `{"shape": "overview_preview_v2"}`，保持默认请求仍命中 canonical 缓存且 key 含 shape。`source_analysis` / `conversation_questions` canonical 参数不变，缓存 key 不变。
- `backend/app/worker/actors/analytics_cache.py`
  - `_WARM_ENDPOINTS` 中 `dashboard_overview` 预热参数同步为 `{"shape": "overview_preview_v2"}`，保证预热写入的 key 与 API 读取的 key 一致。
- 测试：`backend/tests/geo_monitoring/test_dashboard_api.py`、`backend/tests/geo_monitoring/test_analytics_cache.py`、`backend/tests/worker/test_analytics_cache_actor.py`（见 8.3）。

未修改：数据库 / Alembic、鉴权、Run 选择、KPI、平台卡、`data_scope`、`README`、前端、`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`_integration-log.md`。

### 8.2 TDD 红绿证据

- RED（第一轮，字段移除）：先在 `test_dashboard_api.py` 收紧断言（`competitor_preview.boards` 键严格等于 `{"mention_rate"}`；`source_preview.items[]` 不含 `platform_values`；`recent_questions.items[]` 不含 `platform_metrics`），旧代码下以 KeyError / `assert False` 失败。
- GREEN（第一轮）：按最小实现完成后通过。
- RED（第二轮，五字段收敛 + 开关重命名）：按最新文档把断言收紧为 `recent_questions.items[]` 键**严格等于** `{prompt_id, prompt_text, prompt_type, run_id, conversation_at}`；spy 改为校验 `include_question_metrics=False`，并将 `_compute_metrics` / `_build_platform_metrics` / `_resolve_contains_brand_from_answers` 替换为抛异常 stub，证明总览最小预览分支不调用任何指标计算；既有依赖 `valid_answer_count` / `mention_count` / `sentiment` / `platform_metrics` 的总览问题断言替换为字段集合 + `items` / `total` / `conversation_at` 断言。旧实现下 5 条目标断言均失败，失败原因符合预期。
- GREEN（第二轮）：按最新文档实现（Schema 五字段、`include_question_metrics` 最小分支、dashboard 五字段白名单）后全部通过。

### 8.3 实际测试命令与结果

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_conversations_api.py
git diff --check
```

- `test_dashboard_api.py`：88 passed，1 failed（`test_analyze_persists_extended_metric_snapshots`，既有失败，见 8.5）。
- `test_source_analysis_api.py` + `test_conversations_api.py`（含 `test_competitor_analysis_api.py`、`test_analytics_cache.py`、`test_analytics_cache_actor.py` 一起回归）：166 passed。
- `git diff --check`：无空白/冲突问题。
- 全量 `backend/tests/geo_monitoring backend/tests/worker`：1347 passed，11 failed；11 条失败经 stash 比对确认均为本分支既有失败（`test_brand_sentiment_analysis.py` 10 条 + `test_dashboard_api.py::test_analyze_persists_extended_metric_snapshots` 1 条），与本次改动无关，本次未修改。

回归保护确认：

- `source-analysis` 接口仍返回 `sites.items[].platform_values`（`test_source_analysis_api.py`）。
- 对话聚合服务默认仍返回 `items[].platform_metrics`（`test_conversations_api.py::test_conversation_questions_excludes_invalid_answers_from_metrics`）。
- `competitor-analysis` 接口仍返回四类 `boards`（`test_competitor_analysis_api.py`）。

### 8.4 CodeGraph

源码改动后执行 `codegraph status` / `codegraph sync` / `codegraph status`：索引 up to date，`DashboardOverviewCompetitorBoardsRead`、`_build_question_row(include_platform_metrics=...)` 等新符号可查询。

### 8.5 待集成事项

- 集成阶段在 `test` 或指定文档集成分支，将本变更同步到 `docs/API接口文档.md` §15.2 与 `docs/原型功能_API映射整合精简版.md` 数据大盘预览说明，并在 `docs/change-notes/_integration-log.md` 登记。
- 既有失败（`test_brand_sentiment_analysis.py`、`test_analyze_persists_extended_metric_snapshots`）不属本次范围，留待对应任务处理。二次审核要求对后者做基线确认，定位到的根因如下，供对应任务直接接手：
  - 失败断言：`test_dashboard_api.py::test_analyze_persists_extended_metric_snapshots`（Task 5）要求**所有** `MetricSnapshot.metric_json` 含 `calculation_version==2`、`metric_scope` 与三个样本池计数；`brand_sentiment_positive_rate` 行缺失 `calculation_version` 而失败。
  - 根因位置：`backend/app/geo_monitoring/services/brand_sentiment.py` 在 `_save_metric_snapshot(...)` 前（约 341-349 行）为 `brand_sentiment_positive_rate` / `brand_sentiment_negative_rate` 构造的 `metric_json` 只含 `evaluable_answer_count` / `positive_answer_count` / `negative_answer_count` / `extraction_failed_count` / `prompt_ids` / `prompt_type_filter` / `daily_latest_run`，未注入 Task 5 的 v2 元数据；`calculation_version` 的写入点在 `analysis/scopes.py` 与 `agents/nodes.py`，均不在本 diff。
  - 基线确认：经 `git stash` 在干净工作树上复跑，该用例与本 diff 无关地同样失败；测试文件最近一次改动为 MR !43（2026-07-28，早于本次工作）。修复需决定情感类指标如何映射 `metric_scope` 与三个计数，属品牌情感/指标快照子系统改造，不在「总览出参精简」范围内。

### 8.6 Codex 审核跟进（P2）

Codex 审核结论为「有条件通过」，无 P0/P1 缺陷。唯一可执行项为 P2：筛选用例只验证字段移除，未验证筛选真正收窄预览聚合。该问题成立（对齐 spec §5 第 4 项「确认筛选仍生效」），按「只处理明确有价值的部分」补强：

- 新增 `test_dashboard_overview_preview_filters_narrow_aggregates`（`test_dashboard_api.py`）：构造两平台 × 两 Prompt、每 Prompt 共用一个域名并被两平台同时引用的种子，断言：
  - `platform_codes=qwen`：每站 `link_count` 由 2 减为 1，证明信源筛选真正收窄聚合；问题行字段集合仍严格为五字段；
  - `prompt_ids=[P1]`：信源站点集合收窄为仅 P1 域名，`recent_questions` 仅 P1、`total=1`。
  - （最新五字段收敛后，原问题 `valid_answer_count` / `mention_count` 断言已按 spec §5 第 4 项替换为字段集合 + `items` / `total` 断言。）
- 强化 `test_dashboard_overview_preview_skips_platform_computation`：除断言总览传入 `include_platform_values=False`、对话服务传入 `include_question_metrics=False` 外，捕获信源服务原始返回断言站点项不含 `platform_values`，并将对话侧 `_compute_metrics` / `_build_platform_metrics` / `_resolve_contains_brand_from_answers` 替换为抛异常 stub，证明总览最小预览分支不执行任何指标计算。
- 既有失败基线已确认：经 stash 比对，`test_dashboard_api.py::test_analyze_persists_extended_metric_snapshots` 与 `test_brand_sentiment_analysis.py` 的失败在改动前的干净工作树上同样存在，与本次无关。
- Ruff：本次改动行内 0 新增错误；`test_dashboard_api.py` 现存 8 个 lint 位置均为既有问题（行 930/3111/3120/3576/3644/4344/4346/4347），不在本次 diff 内，未处理。

补强后验证：`test_dashboard_api.py` 88 passed（新增 1 用例），1 既有 failed；信源/对话/竞品/缓存/预热回归 166 passed；`git diff --check` 通过。
