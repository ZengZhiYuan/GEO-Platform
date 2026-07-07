# P0-4 信源类型分布趋势接口 变更片段

- 分支：`feat/geo-page-analytics`
- 涉及接口：`GET /api/geo-monitoring/projects/{project_id}/source-analysis/type-trends`（含 `/api/v1/geo-monitoring` 兼容前缀，由现有 `source_analysis_router` + `build_router` 自动覆盖）
- 归属页面：数据大盘 / 信源引用分析（在现有 `source-analysis` 路由文件新增方法，复用其服务层工具）

## 用途

前端折线图：横坐标为日期（按天），纵坐标为每个信源展示类型在当天引用总量中的占比百分比。

## 入参（Query）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `run_id` | int | 否 | 指定运行 ID；不传时与 `source-analysis` 一致取最近已分析或终态 run |
| `platform_codes` | string[] | 否 | 可重复 query；过滤 `Answer.platform_code` |
| `start_at` | datetime | 否 | 按 `Answer.collected_at >= start_at` 过滤 |
| `end_at` | datetime | 否 | 按 `Answer.collected_at <= end_at` 过滤 |
| `source_type` | string | 否 | 信源展示类型 code（见 `GET /source-types`）；只返回指定类型的趋势序列，**不改变分母** |
| `date_granularity` | string | 否 | 默认 `day`；当前仅支持 `day`（pattern `^(day)$`） |

本接口为占比口径，不提供 `metric` 参数；`display_value` 恒等于 `citation_rate`。

## 响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 123,
    "has_citation_data": true,
    "date_granularity": "day",
    "items": [
      {
        "date": "2026-06-22",
        "source_type": "official_site",
        "source_type_label": "官网/官方",
        "link_count": 293,
        "total_link_count": 623,
        "citation_rate": "0.4706",
        "display_value": "0.4706"
      }
    ]
  }
}
```

- `citation_rate` / `display_value`：decimal 字符串，4 位小数（仓库现有 `_decimal_str` / `compute_rate` 口径，HALF_UP）。
- `total_link_count`：当天全部有效引用数（受 `platform_codes` / 时间范围约束，**不受 `source_type` 影响**）。
- 排序：`date` 升序；同日 `source_type` 升序（稳定）。

### 缺失点策略（稀疏）

**当天某类型引用数为 0 时，不返回该点。** 前端折线图自行处理缺日（连线或断线）。若后续需要完整矩阵，再评估补 0 点方案。

### 空数据

无 run：`run_id: null`、`has_citation_data: false`、`items: []`。
有 run 但无引用：`run_id: <run_id>`、`has_citation_data: false`、`items: []`。
有引用但 `source_type` 过滤无匹配：`has_citation_data: true`、`items: []`（数据存在，仅该类型序列为空）。

## 计算口径

- **数据源**：始终走 `AnswerCitation → Answer → QueryTask` 实时聚合。`SourceStat` 无日期维度，**不适用**本接口。
- **未删除过滤**：`QueryTask.is_deleted=false`、`Answer.is_deleted=false`、`AnswerCitation.is_deleted=false`。
- **run 归属**：`run_id` 属于其他项目时沿用现有 `40400` 口径（复用 `_resolve_run`）。
- **日期**：取 `Answer.collected_at` 的日期部分（`.date().isoformat()`），按天聚合。
- **类型映射**：`AnswerCitation.source_type`（存储值）经 `resolve_display_source_type` 映射为展示 code/label；`null` / 未知值归入 `other`。
- **分母**：当天所有未删除引用数；每个类型占比 = 该类型当天引用数 / 当天总引用数。
- **`source_type` 过滤**：只收窄输出的类型序列，分母保持当天全量（与示例 293/623 一致）。
- **`platform_codes` 过滤**：同时收窄分子与分母（过滤 `Answer.platform_code`）。

> 说明：单 run 内 `geo_query_task` 有 `UNIQUE(run_id, prompt_id, platform_code)` 约束，每个 platform 仅一条 Answer、一个 `collected_at`；跨天数据点来自同一 run 内不同 platform/prompt 的 Answer 落在不同日期。跨 run 的长期趋势不在本接口范围（本接口按 `source-analysis` 口径只解析单个 run）。

## 错误码

| code | 触发条件 |
|------|----------|
| `40400` | `run_id` 不属于当前项目（沿用 `source-analysis` 现有口径） |
| `422` | `date_granularity` 非 `day` 等参数校验失败（FastAPI 默认） |

## 测试影响

- 新增测试：`backend/tests/geo_monitoring/test_source_analysis_api.py`
  - `test_source_type_trends_multi_day_multi_type_rates`：多日期、多类型、每日占比与排序
  - `test_source_type_trends_platform_codes_filter`：`platform_codes` 同步收窄分子与分母
  - `test_source_type_trends_source_type_filter_keeps_full_denominator`：`source_type` 仅收窄序列、分母不变
  - `test_source_type_trends_time_range_filter`：`start_at`/`end_at` 按 `Answer.collected_at` 生效
  - `test_source_type_trends_empty_when_no_citation_data`：有 run 无引用 → `has_citation_data=false`
  - `test_source_type_trends_empty_when_no_run`：无 run → `run_id=null`
  - `test_source_type_trends_run_id_belongs_to_other_project`：跨项目 `run_id` → `40400`
- 验收命令（`backend/.venv`）：
  - `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py`
  - `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring`（报告目录测试因可选依赖 `pypdf` 缺失需单独环境）

## 影响范围

- `docs/API测试文档.md`：**本分支（`feat/geo-page-analytics`）当前不存在该文件**，故无需也无法在本分支内同步；本接口的测试约定由本变更片段「测试影响」章节与 `backend/tests/geo_monitoring/test_source_analysis_api.py` 共同覆盖。若后续该文档被引入，集成阶段按本片段补录。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：总文档，由 `main` 集成阶段统一更新，本分支不直接修改。
- 不涉及数据库结构变化（无新增表/字段/索引，无需 Alembic migration）。
- 不涉及 `.env.example`、README、部署文档、采集生命周期说明。
