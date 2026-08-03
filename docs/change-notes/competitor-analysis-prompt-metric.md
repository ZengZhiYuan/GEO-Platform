# 竞品分析按问题与指标查询（result_level 批量表格）

> 本 change-note 记录 `dev-feat/wzx-competitor-analysis-prompt-metric` 功能分支对竞品分析公开接口的破坏性变更。**本分支已按用户授权直接更新总文档**：`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 与 `docs/change-notes/_integration-log.md` 均在本分支内同步至 result_level 批量表格口径。

## 1. 接口破坏性变更（相对上一版单 scope 响应）

公开竞品分析接口由「按问题 + 单项指标返回**单个 scope 表格行**」改造为「按问题 + 单项指标返回**一个表格层级**」。请求必传 `result_level`，响应由 `scope + valid_answer_count + brands[]` 替换为 `result_level + items[]`。改动仅限公开 HTTP 契约，内部聚合服务保持向后兼容（见 §3）。

### 1.1 路径与参数

- **路径**：`GET /api/geo-monitoring/competitor-analysis`（与上一版相同，`projectId` 仍在 Query，`ge=1`）。
- **必传 Query 参数**：
  - `projectId`（integer，`ge=1`）
  - `prompt_ids`（integer[]，`min_length=1`，可重复 Query；后端去重并升序归一化）
  - `metric`（枚举，见 1.3）
  - `result_level`（枚举，`core_keyword` 或 `prompt`）
- **可选 Query 参数**：`platform_codes`（string[]，取并集）、`start_at`、`end_at`（datetime）。
- **不再公开**：`run_id`、`brand_scope`、`scope`。新接口不接收显式 `run_id`，由 `resolve_metric_scope` 自动解析锚点 Run。
- **只处理实际传入的 Prompt**：后端只查询去重后 `prompt_ids` 对应的 Prompt 元数据，用于校验、分类和展示，不按核心词反查、补齐或自动加入其他 Prompt。
- **Prompt 归属校验**：每个 `prompt_ids` 必须未被软删且属于当前项目；存在锚点 Run 时必须属于该 Run 的 PromptSet，无命中 Run 时必须属于项目当前 active PromptSet。任一 ID 不满足时整个请求返回 `40400`（`"提示词不存在或不属于当前数据范围"`），不忽略非法 ID、不回退全部问题。Prompt 缺有效意图或核心词时返回 `422`。

### 1.2 响应：result_level 双模式

响应 `data` 回显 `result_level` 作为两种互斥结构的判别字段，不回显 `metric`、`prompt_ids`、`run_id` 或 `data_scope`。

**`result_level=core_keyword`（核心词聚合模式）**：响应为扁平核心词行，`items[]` 每项对应一个 `(prompt_type, core_keyword_id)`。可跨意图、跨核心词；每组合并组内原始回答重算。

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "result_level": "core_keyword",
    "items": [
      {
        "prompt_type": "category_recommendation",
        "prompt_type_label": "品类推荐",
        "core_keyword_id": 12,
        "core_keyword": "杭州夜游推荐",
        "valid_answer_count": 96,
        "brands": [
          { "brand_id": 1, "brand_name": "宋城千古情", "brand_type": "target", "value": "0.6800" },
          { "brand_id": 2, "brand_name": "西湖", "brand_type": "competitor", "value": "0.8200" }
        ]
      }
    ]
  }
}
```

**`result_level=prompt`（Prompt 明细模式）**：顶层返回共同分类（`prompt_type`/`prompt_type_label`/`core_keyword_id`/`core_keyword`），`items[]` 每项对应一个 `prompt_id`。要求所有 Prompt 同意图且同核心词，否则 `422`。

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "result_level": "prompt",
    "prompt_type": "category_recommendation",
    "prompt_type_label": "品类推荐",
    "core_keyword_id": 12,
    "core_keyword": "杭州夜游推荐",
    "items": [
      {
        "prompt_id": 101,
        "prompt_text": "杭州有哪些值得推荐的夜游项目？",
        "valid_answer_count": 48,
        "brands": [
          { "brand_id": 1, "brand_name": "宋城千古情", "brand_type": "target", "value": "0.7500" }
        ]
      }
    ]
  }
}
```

- 每个 `items[]` 项独立计算自己的 `valid_answer_count` 和 `brands[]`（各自独立分母）。
- `brands[]` 行仅含 `brand_id`、`brand_name`、`brand_type`（`target` 或 `competitor`）、`value`。
- 目标品牌固定在首行，随后按当前配置顺序返回 active、未软删的竞品；即使品牌未被提及也保留该行，保证前端列稳定。

### 1.3 `metric` 枚举

`metric` 仅允许：`mention_rate`、`top1_rate`、`top3_rate`、`top10_rate`、`comprehensive_rank`。非法值（如 `top6_rate`）由 Pydantic 枚举校验返回 422。`value` 类型由 `metric` 决定。

### 1.4 `value` 类型规则

- **比率类指标**（`mention_rate` / `top1_rate` / `top3_rate` / `top10_rate`）：四位 decimal 字符串。无分母（`valid_answer_count == 0`）时 `value = null`；有分母但分子为零时 `value = "0.0000"`。TopN 的分母始终是各输出项的全部有效回答数 `N`（不是「提及品牌的回答数」）。
- **综合排名**（`comprehensive_rank`）：整数。
- 所有比率基于**合并后的原始回答池重新计算**，不先算单问题比率再取平均；核心词聚合行合并组内原始分子与分母重算，不平均。

### 1.5 确定性排序

- 核心词模式：意图字典顺序 → `CoreKeyword.sort_order` → `core_keyword_id`。
- Prompt 模式：`Prompt.sort_order` → `prompt_id`。

### 1.6 校验汇总

- 缺 `projectId`/`prompt_ids`/`metric`/`result_level`、`prompt_ids` 为空或含非法值、非法 `metric`、非法 `result_level`、`start_at > end_at`、Prompt 缺有效意图/核心词 → `422`。
- `result_level=prompt` 跨意图或跨核心词 → `422`。
- Prompt 不属于项目或当前数据范围 → `40400`。
- 项目未启用 → `40001`。
- 任一输入或事实校验失败时整个请求失败，不返回部分 `items`。

## 2. 批量查询策略（性能）

两种模式共享**一次批量事实加载**，只在内存中的分组方式不同；查询数量固定，不随核心词或 Prompt 分组数量线性增长：

1. 一次查询实际传入 Prompt 的意图、核心词、问题文本和排序字段。
2. 一次加载目标品牌和 active 竞品。
3. 一次加载全部传入 Prompt 在当前 Run、时间和平台范围内的有效回答及本地品牌事实。
4. `metric=comprehensive_rank` 且为模力指数时，一次加载全部相关 Provider 排名事实。
5. 在内存中按核心词或 Prompt 分桶并确定性计算。

**不得按核心词或 Prompt 循环查询数据库**（防止 N+1）。批量加载只改变查询组织方式，不改变既有指标公式和品牌池口径。有效回答池（分母）范围：

```text
scope 选中的 Run
∩ prompt_ids
∩ platform_codes（如传入）
∩ QueryTask.status == success
∩ Answer 文本非空
∩ Answer/QueryTask 未软删
∩ QueryTask.request_json.contains_brand == false
```

最后一项沿用当前竞品分析的自然品牌指标口径：品牌导向问题不进入分子或分母。`valid_answer_count` 是该范围内去重后的有效 Answer 数量，不依赖品牌是否被提及。综合排名品牌池口径不变（模力指数全 Provider 池 / 官方采集配置品牌池），核心词行/明细行均在各自合并回答池上重新计算，不复用未按输出项切片的 PlatformAnalysis 名次快照。

## 3. 内部消费者兼容性（不变）

- Dashboard、报告渲染和缓存预热继续使用内部旧 service `get_competitor_analysis` / `_build_competitor_analysis_from_scope` 及其旧字典契约（含 `kpis`/`boards`/`run_id`/`brand_scope` 等），**公开契约替换不影响它们**。本分支保留这两个内部函数及其旧字典契约。
- 公开 API 改用新的精简 builder（`_build_competitor_metric_from_scope` 等），**不接入 canonical analytics cache**（不调用 `cache_aside_get_or_build`）。任意 `prompt_ids + metric + result_level` 组合不属于 canonical 固定参数，直接查库确定性计算，不增加无法命中的缓存键或预热任务。
- 内部旧 service 对 `prompt_ids=None` 保持既有行为不变（不过滤 Prompt）。

## 4. 独立路由（不变）

`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness`（全部提及品牌排名分页榜）保持独立、不变，不参与本次改造。

## 5. 无关变化

- **无数据库 migration**：未新增表、字段、索引或 Alembic 版本。
- **无配置变化**：未新增/修改配置项或环境变量（继续复用 `RANK_COMPETITIVENESS_DECAY_FACTOR`）。
- **无部署变化**。
- **无采集协议变化**。

## 6. 验证结果（实际执行）

下列命令在工作区 `/Users/seam/Documents/01-Work/code-src/GEO-Platform` 下使用项目 venv 执行（Task 7 将复核）：

- 新接口专项（result_level 双模式、跨组校验、确定性排序、固定查询次数）：
  ```
  backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_metric_api.py
  ```
  结果：36 passed（含 result_level 双模式、跨组校验、排序、固定查询次数）。
- 格式检查：
  ```
  backend/.venv/bin/ruff check \
    backend/app/geo_monitoring/schemas.py \
    backend/app/geo_monitoring/services/competitor_analysis.py \
    backend/tests/geo_monitoring/test_competitor_metric_api.py
  ```
  结果：Ruff 与 `git diff --check` 通过。

> 本节仅记录本功能分支范围内实际执行过的命令与结果。

## 7. 本分支同步情况

本分支已按用户授权直接更新以下总文档与记录，不再依赖后续 `test` 集成分支另行同步：

1. **`docs/API接口文档.md`** §18.1 —— 替换为 `result_level` 批量表格契约（入参加 `result_level` 必传行、两模式响应、出参 `data` 字段表、计算口径、错误码、调用示例）。**保留**独立 §18.2 全品牌综合排名榜章节。
2. **`docs/原型功能_API映射整合精简版.md`** §7 —— 更新调用顺序与横向表现表格为 `result_level` 双调用模式，删除 `scope.type` 描述。
3. **`docs/change-notes/_integration-log.md`** —— 追加 2026-07-30 同步记录（不改写历史行）。
