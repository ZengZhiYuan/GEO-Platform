# Dashboard 竞品预览按问题筛选与全量配置品牌榜设计

**日期：** 2026-08-11

**状态：** 已确认，待实施

**影响接口：** `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`

## 1. 背景与目标

当前 Dashboard Overview 已将 `prompt_ids` 传入 `ObservationScope`，因此 KPI、平台卡数值指标、信源预览和最近问题会随问题筛选变化。但 `competitor_preview` 复用的内部 `get_competitor_analysis` 调用没有接收或传递 `prompt_ids`，导致 `boards.mention_rate` 仍基于所选 Run 和平台的全部问题计算。

本次改造使竞品预览与 Dashboard 的问题筛选同源，并明确其展示范围：

- `prompt_ids` 未传时，维持全问题聚合。
- `prompt_ids` 已传时，按选中问题的并集重新聚合。
- `competitor_preview.boards.mention_rate` 返回目标品牌和全部当前启用、未软删除的竞品；不再以 Top 5 为产品或文档限制。
- 保持 `/dashboard/overview` 的路径、入参名称、响应层级和竞品行字段不变；只改变该榜的数据范围和条目数量。

不新增数据库表、迁移、外部 HTTP 调用或独立缓存。

## 2. 当前事实与问题根因

请求链路目前为：

```mermaid
flowchart LR
    Request["dashboard/overview?prompt_ids=..."] --> Route["dashboard API\nnormalize_id_list"]
    Route --> Scope["resolve_reader_scope\n含 prompt_ids"]
    Scope --> Metrics["KPI / 平台卡\nMetric Engine"]
    Scope --> Source["信源预览\n含 prompt_ids"]
    Scope --> Questions["最近问题\n含 prompt_ids"]
    Scope --> Overview["Dashboard builder"]
    Overview --> Legacy["get_competitor_analysis\n未接收 prompt_ids"]
    Legacy --> Board["competitor_preview\n全问题榜"]
```

`get_competitor_analysis` 已复用 `ObservationScope`、Metric Engine 和品牌排名计算，并且其内部聚合范围本来支持 `prompt_ids`。问题只在其公开给 Dashboard 的函数签名与调用链没有透传该参数。

此外，当前 Dashboard 传入 `brand_scope="top5"`，但该参数不参与 `_build_boards` 的截断；品牌桶实际由目标品牌和全部 active 竞品构成。现有实现、接口文档与产品预期因此不一致：文档称预览“最多 5 条”，而代码并没有可靠的 Top 5 限制。本设计以已确认的产品要求为准，统一为全量配置品牌榜。

## 3. 方案比较与选型

### 3.1 方案 A：扩展内部竞品聚合服务（采用）

为 `get_competitor_analysis` 增加可选 `prompt_ids` 参数，并传入已有 `_observation_scope_for_competitor`。Dashboard 在构建预览时透传已规范化的问题筛选。

优点：

- 复用既有 Metric Engine、目标品牌/竞品加载、提及率计算、排序与配置品牌补零逻辑。
- Dashboard、KPI、平台卡和竞品榜使用同一个 `ObservationScope`，不会产生重复的筛选语义。
- 改动局部，不改变公开竞品明细接口、报告或预热链路的既有行为。

代价：内部函数会新增一个可选参数，需要补充 Dashboard 专项回归。

### 3.2 方案 B：Dashboard 自建竞品榜聚合

在 `services/dashboard.py` 直接从 Observation 和品牌事实计算提及率榜。

不采用。该方案会重复现有品牌身份合并、样本池和排序规则，长期存在与竞品分析口径漂移的风险。

### 3.3 方案 C：复用公开 `/competitor-analysis` 指标接口

该接口输出的是按核心词或单 Prompt 的分组表格，并要求 `metric`、`result_level`。它不能直接表达跨意图、跨核心词的“所有选中问题并集”单榜；通过内部 HTTP 调用也会引入不必要的耦合。

不采用。

## 4. 目标行为与数据口径

### 4.1 问题筛选语义

| 请求情况 | 竞品榜样本范围 |
| --- | --- |
| 未传 `prompt_ids` | 已选 Run × 已选平台 × 全部有效自然样本问题 |
| 传入一个或多个合法 `prompt_ids` | 已选 Run × 已选平台 × 选中问题并集 × 全部有效自然样本 |
| 仅传空数组、`0` 或负数 | 沿用 Overview 当前归一化规则，视作未传 |
| 全部 ID 非法、跨项目或不属于数据范围 | 归一为空问题范围，不回退到全量；若仍有已选 Run，竞品榜保留配置品牌行并按空样本规则返回 |

Run、时间、平台和 Prompt 的交集继续由 `resolve_reader_scope` / `ObservationScope` 决定。时间筛选仍采用当前 `daily_latest` 选 Run 语义，不改为按单条回答采集时间裁剪。

竞品提及率的样本池沿用自然品牌指标口径：有效 Run、成功且有效的 Observation、非空文本、未软删除，以及 `contains_brand=false` 的自然问题样本。不会用 LLM 或 Provider 字段改写确定性指标。

### 4.2 返回品牌集合

`boards.mention_rate` 固定构造以下集合：

1. 当前项目的目标品牌；
2. 当前项目全部 `active` 且未软删除的竞品。

不加入 Provider-only 未配置品牌；它们属于全品牌排名/诊断接口的职责范围。每个配置品牌最多一行，品牌身份、别名合并与 Provider 有效排名的处理复用现有竞品服务。

品牌行按既有提及率榜规则稳定排序：

```text
mention_rate 降序 → mention_count 降序 → brand_id 升序
```

目标品牌参与正常榜单排序，不强制置顶；客户端通过既有 `is_target` 字段识别目标品牌。这样榜单仍表达真实排名，同时无需引入另一套展示排序。

### 4.3 空数据与零提及

- 有效回答数大于 0、某品牌未被提及：保留品牌行，`mention_rate="0.0000"`、`mention_count=0`。
- 已选 Run 存在但有效回答数为 0：保留目标品牌和所有配置竞品行，`mention_rate=null`，计数为既有 schema 的零值语义。
- 没有 eligible Run：维持 Overview 当前空载契约，`mention_rate` 返回空数组；本次不扩展无 Run 时的品牌配置读取。
- 竞品聚合发生内部异常：维持 Overview 当前的局部降级策略，返回空榜，不能影响 KPI、信源预览和最近问题。实现不得把问题筛选校验错误静默转换为全量数据。

## 5. 实现设计

### 5.1 服务边界

在 `backend/app/geo_monitoring/services/competitor_analysis.py`：

- 为 `get_competitor_analysis(...)` 增加 `prompt_ids: Collection[int] | None = None`。
- 调用 `_observation_scope_for_competitor(...)` 时原样传入该参数；该 helper 已支持它，并会生成带 Prompt 条件的 `ObservationScope`。
- 不改变默认 `prompt_ids=None` 的现有调用结果。
- 不将遗留 `brand_scope` 用作截断开关；Dashboard 不再显式传递误导性的 `"top5"`。该内部参数保留给其余历史调用方，避免扩大本次改动范围。

在 `backend/app/geo_monitoring/services/dashboard.py`：

- `_build_dashboard_overview_from_scope(...)` 调用 `get_competitor_analysis(...)` 时传入 `prompt_ids`。
- `competitor_preview` 仍只投影 `boards.mention_rate`；不向 Overview 扩展 `average_rank`、`rank_competitiveness` 或 `mention_count` 这三类榜单。
- `_competitor_preview_payload` 不再切片或追加任何筛选；它只投影竞品服务已算出的完整提及率榜。

不改动 `/competitor-analysis` 的公开批量指标路由。它继续服务核心词/Prompt 分组分析，不能被 Dashboard 的项目级并集榜替代。

### 5.2 缓存

`build_dashboard_overview` 现有 analytics cache 参数已经包含规范化后的 `prompt_ids`，并由 `ObservationScope` 参与数据指纹。实现仅在相同 cache builder 内让竞品榜使用同一过滤条件：

- 相同 Prompt 集（顺序不同）使用同一规范化缓存键；
- 不同 Prompt 集不能互相命中；
- 未传与显式有效筛选不共享缓存；
- 不新增竞品预览的独立缓存、预热任务或失效机制。

### 5.3 接口契约与前端影响

接口路径和参数不变：

```http
GET /api/geo-monitoring/projects/{project_id}/dashboard/overview
    ?prompt_ids=101&prompt_ids=102
```

响应仍为：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "competitor_preview": {
      "boards": {
        "mention_rate": [
          {
            "brand_id": 2,
            "brand_name": "竞品 A",
            "mention_rate": "0.7500",
            "mention_count": 6,
            "is_target": false
          }
        ]
      }
    }
  }
}
```

唯一外部可观察行为变化是 `mention_rate` 的值和列表成员数：传入问题筛选时数值会改变，列表完整返回目标品牌加全部启用竞品。前端需要移除任何本地 `slice(0, 5)` 或“仅展示五条”的文案与布局假设；本设计不包含前端代码改动。

实现分支新增 `docs/change-notes/dashboard-competitor-preview-prompt-filter.md`，记录该行为变更、前端影响和验证。集成阶段再同步 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`：删除“最多 5 条”以及“不按 `prompt_ids` 过滤”的描述，明确全量配置品牌和筛选交集口径。

## 6. 验证设计

采用 Red-Green TDD，在 `backend/tests/geo_monitoring/test_dashboard_api.py` 增加未跳过的回归测试。fixture 至少包含两个 Prompt、目标品牌和不少于两个竞品，并让两个 Prompt 的品牌提及分布不同。

| 场景 | 断言 |
| --- | --- |
| 单选 Prompt A 与单选 Prompt B | `competitor_preview.boards.mention_rate` 的提及率/计数随所选 Prompt 改变，且不读取另一问题事实 |
| 多选 A+B | 使用原始分子、分母合并重算；不得平均两个单问题比率 |
| 未传 `prompt_ids` | 与同一 Run/平台下的全问题基线一致 |
| 全量配置品牌 | 目标品牌和所有 active、未删除竞品均出现，不截断为 5 条；未提及品牌仍保留 |
| 排序 | 验证提及率、提及次数和品牌 ID 三层确定性排序，以及 `is_target` 标识 |
| 平台与时间组合 | 竞品榜同时服从 `platform_codes`、单 Run / daily-latest 范围和 `prompt_ids` |
| 非法或跨项目 Prompt | 空问题范围不回退全量，KPI 和竞品榜范围一致 |
| 缓存隔离 | 不同 Prompt 集连续请求不串数据；重复但顺序不同的参数可复用规范化键 |
| 回归隔离 | 公开 `/competitor-analysis` 分组接口、报告和缓存预热调用不因新增可选参数改变行为 |

验证命令在实施阶段使用仓库规定的显式虚拟环境，例如：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
```

完成后同步 CodeGraph 索引，并执行 `git diff --check`。本设计本身不包含数据迁移或真实 Provider 调用。

## 7. 风险、回滚与非目标

### 风险与控制

- **缓存串范围：** 复用已有规范化 `prompt_ids` cache params，并用不同 Prompt 集的回归测试锁定。
- **品牌口径漂移：** 不在 Dashboard 新写聚合，复用竞品服务和 Metric Engine。
- **前端列表截断：** 文档和 change-note 明确全量列表；前端若仍有展示上限，需在其任务中移除。
- **结果量增长：** 仅返回项目已配置的目标品牌与竞品，不返回未配置 Provider 品牌；数量受现有项目配置边界约束，无需分页。

### 回滚

本次无 schema 或持久化变更。若需要回滚，恢复 Dashboard 不传 `prompt_ids` 的内部竞品调用即可；KPI、平台卡、信源和会话的现有问题筛选行为保持不变。已缓存的筛选结果由既有数据指纹与部署缓存策略自然隔离，不需要数据修复。

### 非目标

- 不新增按每个 Prompt 分开展示多个竞品榜。
- 不改变公开 `/competitor-analysis` 的 `metric` / `result_level` 契约。
- 不将 Provider-only 品牌混入 Dashboard 配置品牌榜。
- 不增加排名竞争力等其他竞品榜到 Overview。
- 不修改前端、报告或数据库结构；这些需求如需实施，另行评估。

## 8. 验收标准

1. 对同一项目、Run 和平台，切换 `prompt_ids` 后，`competitor_preview.boards.mention_rate` 仅由选中问题的有效自然样本决定。
2. 未传 `prompt_ids` 时，竞品榜保留全问题行为。
3. 在命中 eligible Run 时，每次返回均包含目标品牌与全部 active、未删除竞品，不以 5 条为上限；无 Run 时维持空榜。
4. 竞品榜与 Dashboard KPI 使用相同 Run、平台、Prompt 和自然样本池边界；差异只来自各自指标定义。
5. API 响应层级与已有行字段保持兼容，且更新后的文档不再含 Top 5 或“不随 `prompt_ids` 过滤”的矛盾描述。
6. 新增回归测试通过，现有受影响测试持续通过，无真实平台或付费 LLM 调用。
