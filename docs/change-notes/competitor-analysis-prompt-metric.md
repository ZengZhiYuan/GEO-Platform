# 竞品分析按问题与指标查询

> 本 change-note 记录 `dev-feat/wzx-competitor-analysis-prompt-metric` 功能分支对竞品分析公开接口的破坏性变更。本分支不直接修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 与 `docs/change-notes/_integration-log.md`；这些总文档由后续 `test` 集成分支依据本说明同步（见文末「对集成分支的提示」）。

## 1. 接口破坏性变更

公开竞品分析接口已从「项目级概览」改造为「按问题 + 单项指标查询目标品牌与配置竞品」。改动仅限公开 HTTP 契约，内部聚合服务保持向后兼容。

### 1.1 路径与参数

- **旧路径移除**：`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis` 已删除，未保留任何兼容回退路由。
- **新路径**：`GET /api/geo-monitoring/competitor-analysis`，使用必传 Query 参数 `projectId`（`ge=1`）。`projectId` 不再放在 Path。
- **必传 Query 参数**：
  - `projectId`（integer，`ge=1`）
  - `prompt_ids`（integer[]，`min_length=1`，可重复 Query；后端去重并升序归一化为 `tuple(sorted(set(...)))`）。单个 ID 计算单问题数据；多个 ID 合并回答池后重新计算（**不平均比率、不合并或平均既有综合排名**）。
  - `metric`（枚举，见 1.3）
- **可选 Query 参数**：`platform_codes`（string[]，取并集）、`start_at`、`end_at`（datetime）。
- **不再公开**：`run_id`、`brand_scope`。新接口不接收显式 `run_id`，由 `resolve_metric_scope` 自动解析锚点 Run（未传时间取最新已分析/终态 Run；传时间按项目本地自然日选范围内每日最新 Run）。
- **Prompt 归属校验**：每个 `prompt_ids` 必须未被软删且属于当前项目；存在锚点 Run 时必须属于该 Run 的 PromptSet，无命中 Run 时必须属于项目当前 active PromptSet。任一 ID 不满足时整个请求返回 `40400`（`"提示词不存在或不属于当前数据范围"`），不忽略非法 ID、不回退全部问题。

### 1.2 响应

响应 `data` 包含表格行归属、有效回答数和品牌指标：

```json
{
  "scope": {
    "type": "core_keyword",
    "prompt_type": "category_recommendation",
    "prompt_type_label": "品类推荐",
    "core_keyword_id": 12,
    "core_keyword": "杭州夜游推荐"
  },
  "valid_answer_count": 96,
  "brands": [
    { "brand_id": 1, "brand_name": "宋城千古情", "brand_type": "target", "value": "0.6800" },
    { "brand_id": 2, "brand_name": "西湖", "brand_type": "competitor", "value": "0.8200" }
  ]
}
```

- 多 Prompt 响应 `scope.type=core_keyword`，返回所属意图与核心词；多个 Prompt 必须属于同一核心词和同一意图，否则返回 `422`。
- 单 Prompt 响应 `scope.type=prompt`，额外返回 `prompt_id`、`prompt_text`；未绑定有效核心词时核心词字段为 `null`。
- `brands[]` 行仅含 `brand_id`、`brand_name`、`brand_type`（`target` 或 `competitor`）、`value`。
- 目标品牌固定在第一行，随后按 `Brand.id` 升序返回所有 active、未软删的竞品；即使品牌未被提及也保留该行，保证前端列稳定。
- **不再返回**：`run_id`、`data_scope`、`brand_scope`、`comprehensive_rank_scope`、`rank_source`、`target_brand`、`has_analysis_data`、旧 `kpis`（mention_rate/average_rank/rank_score/top1_rate 等）、旧 `boards`（四个榜单）、`metric` 字段。

### 1.3 `metric` 枚举

`metric` 仅允许以下取值（`CompetitorAnalysisMetric` StrEnum）：

- `mention_rate`
- `top1_rate`
- `top3_rate`
- `top10_rate`
- `comprehensive_rank`

非法值（如 `top6_rate`）由 Pydantic 枚举校验返回 422。`value` 类型由 `metric` 决定。

## 2. 计算口径

### 2.1 有效回答池（分母）

回答范围在选定 Run 上叠加：

```text
scope 选中的 Run
∩ prompt_ids
∩ platform_codes（如传入）
∩ QueryTask.status == success
∩ Answer 文本非空
∩ Answer/QueryTask 未软删
∩ QueryTask.request_json.contains_brand == false
```

最后一项沿用当前竞品分析的自然品牌指标口径：品牌导向问题不进入分子或分母。`valid_answer_count` 是该范围内去重后的有效 Answer 数量，不依赖品牌是否被提及。缺失或非法 `contains_brand` 快照会抛 `BusinessException(code=422)`，不静默排除。

### 2.2 `value` 类型规则

- **比率类指标**（`mention_rate` / `top1_rate` / `top3_rate` / `top10_rate`）：四位 decimal 字符串。
  - 无分母（`valid_answer_count == 0`）：`value = null`。
  - 有分母但分子为零：`value = "0.0000"`。
  - TopN 的分母始终是全部有效回答数 `N`（不是「提及品牌的回答数」），与 mention_rate 共享同一分母。
- **综合排名**（`comprehensive_rank`）：整数。
- 所有比率基于**合并后的原始回答池重新计算**，不先算单问题比率再取平均。

### 2.3 综合排名品牌池口径

- **模力指数采集**（`collection_source == "molizhishu"`）：使用**全 Provider 品牌池**——调用 `aggregate_all_observed_brand_rankings(prompt_ids=非空)`，包含未配置但有有效 Provider 排名观测的品牌参与排名，目标品牌/配置竞品即使零观测也保留候选；只向响应输出目标品牌和配置竞品在全局池中的最终 competition ranking 名次。同一 Run/Prompt/平台/时间范围内重新计算，不复用未按 Prompt 切片的 PlatformAnalysis 名次快照。
- **官方采集**：使用**目标品牌 + 配置竞品池**——走 `_aggregate_from_answers` + `_compute_configured_comprehensive_ranks`，仅在配置品牌集合内按同一 `metric_sort_key` + competition ranking 口径分配名次，不引入 provider 未知品牌。

### 2.4 同品牌多别名排名取最优

同一 Answer 下映射到同一配置品牌的多个 Provider 别名，取**最小有效 `effective_rank`**（最优名次）；`effective_rank` 为 `None` 的行不参与覆盖。这避免了同一品牌因别名重复计入分子。

## 3. 内部消费者兼容性（不变）

- Dashboard、报告渲染和缓存预热继续使用内部旧 service `get_competitor_analysis` / `_build_competitor_analysis_from_scope` 及其旧字典契约（含 `kpis`/`boards`/`run_id`/`brand_scope` 等），**公开契约替换不影响它们**。
- 公开 API 改用新的精简 builder `_build_competitor_metric_from_scope` → `get_competitor_metric_comparison`，不接入 canonical analytics cache（不调用 `cache_aside_get_or_build`）。任意 `prompt_ids + metric` 组合不属于 canonical 固定参数，直接查库确定性计算，不增加无法命中的缓存键或预热任务。
- 内部旧 service 对 `prompt_ids=None` 保持既有行为不变（不过滤 Prompt）。

## 4. 独立路由（不变）

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness`（全部提及品牌排名分页榜）保持独立、不变，不参与本次改造。

## 5. 无关变化

- **无数据库 migration**：未新增表、字段、索引或 Alembic 版本。
- **无配置变化**：未新增/修改配置项或环境变量（继续复用 `RANK_COMPETITIVENESS_DECAY_FACTOR`）。
- **无部署变化**。
- **无采集协议变化**。

## 6. 验证结果（实际执行）

下列命令在工作区 `/Users/seam/Documents/01-Work/code-src/GEO-Platform` 下使用项目 venv 执行：

- 新接口专项：
  ```
  backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_metric_api.py
  ```
  结果：21 passed, 1 warning in 2.68s（warning 为 fastapi/httpx 的既有弃用提示，与本次改动无关）。

- 受影响模块回归：
  ```
  backend/.venv/bin/python -m pytest -q \
    backend/tests/geo_monitoring/test_competitor_analysis_api.py \
    backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
    backend/tests/geo_monitoring/test_analytics_cache.py
  ```
  结果：113 passed, 225 warnings in 8.43s。

- 格式与最终合并回归：
  ```
  backend/.venv/bin/ruff check \
    backend/app/geo_monitoring/schemas.py \
    backend/app/geo_monitoring/services/competitor_analysis.py \
    backend/tests/geo_monitoring/test_competitor_metric_api.py
  backend/.venv/bin/python -m pytest -q \
    backend/tests/geo_monitoring/test_competitor_metric_api.py \
    backend/tests/geo_monitoring/test_competitor_analysis_api.py \
    backend/tests/geo_monitoring/test_provider_brand_rankings_api.py \
    backend/tests/geo_monitoring/test_analytics_cache.py
  ```
  结果：Ruff 与 `git diff --check` 通过；134 passed, 242 warnings in 10.17s。warnings 均来自测试依赖的既有弃用提示。

> 本节仅记录本功能分支范围内实际执行过的命令与结果；未在功能分支执行的 test 分支总文档同步、CodeGraph 同步或完整 `backend/tests/geo_monitoring` 回归不在本 change-note 结论内。

## 对集成分支的提示

后续 `test` 集成分支需依据本 change-note 同步以下内容（功能分支未触碰这些文件）：

1. **`docs/API接口文档.md`** —— 替换竞品分析公开接口章节：
   - 路径改为 `GET /api/geo-monitoring/competitor-analysis`。
   - 写明 `projectId`、`prompt_ids`（`min_length=1`）、`metric` 必传。
   - 写明 `value` 类型由 `metric` 决定（比率四位 decimal 字符串；综合排名整数；无分母 `null`；分子零 `"0.0000"`）。
   - 写明多 Prompt 在合并回答池上重新计算而非平均。
   - 写明比率分母口径（TopN 分母为全部有效回答数）与综合排名品牌池口径（模力指数全 Provider 池 / 官方采集配置品牌池）。
   - 删除旧公开 `run_id`、`brand_scope`、`kpis`、`boards`、旧 `projects/{project_id}/competitor-analysis` 路径的公开说明。
   - **保留**独立 `global-rank-competitiveness` 章节，不得误删。

2. **`docs/原型功能_API映射整合精简版.md`** —— 更新横向表现/趋势区域表格的参数与字段映射：
   - 核心词汇总行：`prompt_ids` = 当前核心词下全部问题 ID。
   - 展开问题行：`prompt_ids` = 当前单个问题 ID。
   - 指标 Tab 映射五个 `metric`：`mention_rate` / `top1_rate` / `top3_rate` / `top10_rate` / `comprehensive_rank`。
   - 平台与时间筛选直接透传 `platform_codes`、`start_at`、`end_at`。

3. **`docs/change-notes/_integration-log.md`** —— 记录 `test` 分支已据本 change-note 完成 API 总文档与原型映射同步；不得记录未执行的发布或生产验证。
