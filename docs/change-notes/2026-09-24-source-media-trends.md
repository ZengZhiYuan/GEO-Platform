# 信源媒体分布趋势（按天占比）接口

- 分支：`dev-feat/zzy-source_citation_trend`
- 涉及接口：`GET /api/geo-monitoring/projects/{project_id}/source-analysis/media-trends`（含 `/api/v1/geo-monitoring` 兼容前缀，由现有 `source_analysis_router` 自动覆盖）
- 归属页面：数据大盘 / 信源引用分析（在现有 `source-analysis` 路由文件新增方法，复用其服务层工具）

## 变更摘要

新增「信源媒体分布趋势（按天占比）」接口：横坐标为日期（按天），纵坐标为每个**信源媒体**（`domain` + 站点展示名）在当天引用总量中的占比。与既有 `source-analysis/type-trends`（按信源类型）并列，供前端折线图展示媒体维度的份额变化。

差异化契约（相对 `type-trends`）：

| 维度 | `type-trends` | 本接口 |
| --- | --- | --- |
| 筛选维度 | `source_type`（单值，信源类型 code） | `source_names[]`（多值，信源媒体名称，精确匹配） |
| 问题筛选 | 无 | 新增 `prompt_ids[]`（可重复 query） |
| 出参顶层 | `run_id` / `has_citation_data` / `date_granularity` / `items` | 仅 `items`（+ 既有 `data_scope`）；前三个字段**不返回** |
| `run_id` 位置 | `data.run_id` | `data.items[].run_id` |
| `items[]` 字段 | 类型维度 7 字段 | 媒体维度 6 字段：`date` / `run_id` / `domain` / `source_name` / `link_count` / `citation_rate` |
| 条数 | 全部返回 | 新增 `top_n`（默认 10），**每天**取引用次数前 N |

## 入参（Query）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `run_id` | int | 否 | 指定运行 ID；不传时与 `source-analysis` 一致取最近已分析或终态 run |
| `platform_codes` | string[] | 否 | 可重复 query；过滤 `Observation.platform_code`，同步收窄分子与分母 |
| `start_at` | datetime | 否 | 显式 `run_id` 时按 `Observation.collected_at >= start_at` 过滤 |
| `end_at` | datetime | 否 | 显式 `run_id` 时按 `Observation.collected_at <= end_at` 过滤 |
| `source_names` | string[] | 否 | 可重复 query；信源媒体展示名，**精确匹配**；只收窄输出序列，**不改变分母** |
| `prompt_ids` | int[] | 否 | 可重复 query；按监测问题过滤，落在当前项目 Prompt 域内（非法 / 跨项目归一为空结果，不回退全量） |
| `top_n` | int | 否 | 默认 `10`，范围 `1..100`；每天返回引用次数前 N 的信源媒体 |
| `date_granularity` | string | 否 | 默认 `day`；当前仅支持 `day`（pattern `^(day)$`）；入参保留作前向兼容占位，**出参不回声** |

## 响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "date": "2026-06-22",
        "run_id": 123,
        "domain": "news.example.com",
        "source_name": "新闻站",
        "link_count": 2,
        "citation_rate": "0.6667"
      }
    ],
    "data_scope": { "mode": "single_run", "...": "..." }
  }
}
```

- `citation_rate`：decimal 字符串，4 位小数（仓库既有 `_decimal_str` / `compute_rate` 口径，HALF_UP）。
- `run_id`：该数据点所属 Run，**仅标注数据归属、不参与分组**；同一天同一媒体跨 Run 时取最新（max）Run。
- `data_scope`：沿用 `type-trends` / `source-analysis` 的既有范围对象（本接口没有顶层 `run_id`，运行信息从 `items[].run_id` 与 `data_scope` 读取）。
- 排序：`date` 升序；同日按 `link_count` 降序，次数相同按 `domain`、`source_name` 升序（确定性稳定）。

### 缺失点策略（稀疏）

当天某信源媒体引用数为 0 时不返回该点（与 `type-trends` 一致），前端折线图自行处理缺日。

### 空数据

无 run / 有 run 但无引用 / 过滤后无匹配，均返回 `items: []`（本接口不提供 `has_citation_data`，空数据由空数组表达）。

## 计算口径

- **数据源**：始终走 `ObservationCitation ⋈ Observation` 实时聚合（`Observation.status=success`、`is_valid=true`、`citation.is_citation=true`，随 `ObservationScope` 的 run / prompt / platform 过滤）。
- **分组键**：`(日期, 规范化 domain, 站点展示名)`。站点展示名优先级与站点矩阵完全一致：`geo_domain_source_type.canonical_site_name` → provider `site_name`（trim）→ 规范化 domain；同 domain 的不同 provider `site_name` 因规范名而归并为同一媒体，未设置规范名时仍按原始名拆行（与 `source-analysis.sites[]` 同边界）。
- **分母**：当天全部有效引用数（受 `platform_codes` / `prompt_ids` / 时间范围约束，**不受 `source_names` 影响**）。
- **`source_names` 过滤**：仅收窄输出序列；匹配对象为解析后的展示名（即 `source_name` 字段本身，含回退到 domain 的名称）。
- **`top_n`**：先按 `source_names` 过滤，再在每天内部按引用次数降序截断前 N。
- **日期分桶**：显式 `run_id` → `Observation.collected_at` 的日期部分；未传 `run_id` → eligible Run 业务日（`eligible.run_dates`），同一业务日的多 Run 合并为同一天。
- **`run_id` 归属**：`run_id` 属于其他项目时沿用现有 `40400` 口径（复用 `_resolve_run` / `_resolve_source_observation_scope`）。
- 规范化站点名按当前结果涉及的 domain **一次批量加载**（单次 `SELECT`，禁止 N+1）；GET 读路径只读不写。

## 错误码

| code | 触发条件 |
|------|----------|
| `40400` | `run_id` 不属于当前项目（沿用 `source-analysis` 口径） |
| `40910` | 指定 `run_id` 对应的 Run 尚未就绪 / 不合格（沿用 `ObservationScope` 既有资格口径） |
| `422` | `top_n` 越界、`date_granularity` 非 `day` 等参数校验失败（FastAPI 默认） |

## 原型映射

- 新增「信源媒体分布趋势」折线图（媒体份额按天变化），与既有「信源类型分布趋势」并列；筛选条复用 `run_id` / `platform_codes` / `start_at` / `end_at` / `prompt_ids`，新增媒体名称多选与 Top N 条数。
- 总文档 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：本分支不直接修改，由集成阶段按本片段补录（建议补在 `§17` 信源引用分析章节，紧随 §17.2 类型分布趋势）。

## 测试影响

新增测试（`backend/tests/geo_monitoring/test_source_analysis_api.py`）：

- `test_source_media_trends_daily_rates_and_item_run_id`：多日期/多媒体占比、排序、`items[].run_id` 与顶层字段移除。
- `test_source_media_trends_source_names_filter_keeps_full_denominator`：`source_names` 多值精确匹配、只收窄序列、名称回退 domain 可被命中、未命中返回空序列。
- `test_source_media_trends_top_n_applies_per_day`：`top_n` 每天独立截断；默认 10 返回全部。
- `test_source_media_trends_prompt_ids_filter`：`prompt_ids` 同步收窄分子分母、非引用行不计入、非法 ID 不回退全量。
- `test_source_media_trends_uses_canonical_site_name`：规范站点名优先且同域不拆行；无规范名时按原始名拆行。
- `test_source_media_trends_platform_and_time_filters`：`platform_codes` / `start_at` 同步收窄分子与分母。
- `test_source_media_trends_business_date_bucketing_and_run_merge`：无 `run_id` 按 Run 业务日分桶；同业务日多 Run 合并，`items[].run_id` 取最新 Run。
- `test_source_media_trends_run_id_belongs_to_other_project`：跨项目 `run_id` → `40400`。
- `test_source_media_trends_empty_when_no_run`：无 run → `items: []`。

测试夹具调整：`_seed_source_type_trends_run` 支持 4 元组引用规格（`source_type, count, domain, site_name`）与 `completed_at` / `fact_integrity_status` 参数；`fact_integrity_status` 默认由 `pending` 改为 `passed`，因为趋势接口要求 eligible Run（否则 `40910`），原默认值使种子数据无法被查询。既有使用该夹具的两个测试（无 run / 跨项目）断言不依赖该字段，行为不变。

验收命令（`backend/.venv`）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

## 影响范围

- 不涉及数据库结构变化（无新增表 / 字段 / 索引，无需 Alembic migration）。
- 不涉及 `.env.example`、README、Docker、部署流程、采集生命周期与操作手册。
- 未复用 / 未修改 `source-analysis`、`type-trends`、`source-urls` 的既有行为；新增接口不进入 analytics cache 预热集合（与 `type-trends` 一致，直读数据库）。
