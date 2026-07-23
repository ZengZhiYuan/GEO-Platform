# 大盘首屏新增平台级综合排名字段

- 分支：`dev-feat/zzy-competitive_analysis_feat_optimization`
- 涉及接口：`GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`
- 新增字段：`data.platforms[].analysis.comprehensive_rank`
- 类型：`int | null`

## 背景

大盘首屏 `data.platforms[].analysis` 原先只暴露平台级确定性指标（提及、首位、信源等），未携带目标品牌在该平台的综合排名。顶层 `data.kpis.comprehensive_rank` 已由竞品分析服务提供（全品牌全平台口径），但平台维度缺少对应的单平台名次，导致前端无法在平台卡上直接展示“目标品牌在 qwen / deepseek 等单平台范围内的综合排名”。

## 行为变更

1. `data.platforms[].analysis` 新增 `comprehensive_rank` 字段：
   - 取值为目标品牌在**单平台范围内**的综合排名，直接复用 `geo_metric_snapshot` 中 `metric_code="brand_comprehensive_rank"` 的单平台快照（`metric_value` 为整数名次）。
   - **不在 overview 内重新实现排名算法**，与 Task 4 写入的快照同源。
2. 快照筛选口径（单平台维度）：
   - `project_id` = 当前项目
   - `run_id` = 当前 run
   - `platform_code` = 对应平台 code（`IN` 当前选中平台集合）
   - `brand_id` = 当前项目 target brand id
   - `prompt_id IS NULL`：仅取 run/平台级规范快照（与报告渲染同口径），避免 prompt 级或脏数据行覆盖平台名次
   - `is_deleted = false`
3. 返回值为整数名次（`metric_value` 经严格校验后转 `int`）。
4. 命中规则（名次为正整数序数）：
   - 无 target brand、无快照、`metric_value` 为空 → 返回 `null`。
   - `metric_value` 为非整数（如 `3.9`）、`0`、负数等损坏值 → 视为无效，返回 `null`（不做静默截断）。
   - 平台无 `PlatformAnalysis` 行时 `analysis` 整体为 `null`，`comprehensive_rank` 随之缺省。

## 受影响接口 / 字段

- `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview` → `data.platforms[].analysis.comprehensive_rank`（**仅新增字段，旧字段不变**）。
- 实现入口：`backend/app/geo_monitoring/services/dashboard.py`
  - `build_dashboard_overview`：批量加载当前 run + target brand + 选中平台的 `brand_comprehensive_rank` 单平台快照，生成 `platform_code -> int` 映射后逐平台注入。
  - `_platform_analysis_payload(row, *, comprehensive_rank=None)`：新增可选参数，默认 `None`；`build_project_dashboard` 等其它调用方未传入时该字段为 `null`，签名向后兼容、不破坏既有调用。
  - 新增私有助手 `_load_platform_comprehensive_ranks` 负责单次批量查询，避免 N+1。

## 数据兼容

- 不新增数据库表或字段，**无 Alembic 迁移**。
- 仅消费现有 `geo_metric_snapshot` 中 `brand_comprehensive_rank` 单平台快照（由 Task 4 在 `collection_source="molizhishu"` 完整 Run 收尾时写入）；非 molizhishu Run 或未收尾的 Run 缺快照，字段为 `null`。
- 不修改或重算任何确定性指标；不改变顶层 `data.kpis.comprehensive_rank` 口径。

## 相关测试

`backend/tests/geo_monitoring/test_dashboard_api.py` 新增：

- `test_dashboard_overview_platform_comprehensive_rank`：写入 `MetricSnapshot(metric_code="brand_comprehensive_rank", platform_code="qwen", brand_id=target, metric_value=Decimal("3"))` → 断言 `data.platforms[0].analysis.comprehensive_rank == 3`。
- `test_dashboard_overview_platform_comprehensive_rank_null_without_snapshot`：未写入单平台快照 → 断言 `data.platforms[0].analysis.comprehensive_rank is None`。
- `test_dashboard_overview_platform_comprehensive_rank_ignores_prompt_level_snapshot`：同平台同品牌同时写入 run/平台级（`prompt_id=None`，rank=3）与 prompt 级（`prompt_id=<prompt>`，rank=9）两行 → 断言返回 `3`（prompt 级行被忽略）。
- `test_dashboard_overview_platform_comprehensive_rank_rejects_invalid_value`（参数化：`3.9` / `0` / `-2`）：损坏名次快照 → 断言 `comprehensive_rank is None`。
- `test_project_dashboard_latest_summary`：补一条断言，固定 `build_project_dashboard` 复用 `_platform_analysis_payload` 时不注入平台名次，`analysis.comprehensive_rank` 恒为 `null`。

测试辅助 `_add_comprehensive_rank_snapshot` 新增可选参数 `prompt_id`（默认 `None`）并将 `comprehensive_rank` 放宽为 `int | Decimal`，便于构造 prompt 级行与非法名次；既有 11 处调用不传新参，行为不变。

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank or dashboard_overview or project_dashboard_latest"
```

结果：`test_dashboard_api.py` 全量 `68 passed`；竞品分析 / 综合排名回填 / 报告渲染回归联合 `245 passed`。

## 其他文档影响

- 采集任务生命周期：无
- README：无
- `.env.example`：无
- 部署文档：无
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：本次仅新增出参字段，由集成阶段（`test` 分支）依据本 change-note 同步，本分支不直接修改
