# 二期周报第 1.2 节总体对比（两期指标汇总）

日期：2026-09-20（分支 dev-fix/zzy-update_work_report_template）

## 变更摘要

1. 第 1.2 节趋势图下方新增「总体对比」表：按当前筛选组合（指标 × 核心词 × 平台）
   给出对比期与本期两条整段聚合值及变化，例如「提及率 · 全部核心词 · 全部平台」
   → 上周 55.60% / 本周 60.30% / 上升 4.70%；
2. 两期值由指标层按周期聚合：同一周期内的自然日先对分子分母（以及排名类指标的
   输入统计）求和再重算指标值，不是每日指标值的平均；`share_of_voice` 与
   `comprehensive_rank` 在各自周期内重算，不跨期混合；
3. 表头带两期真实日期区间（项目时区，左闭右开区间显示为末日），列标签按周期类型
   取「上周 / 本周」；
4. 切换指标 / 核心词 / 平台即时更新该表（后端已按全部筛选组合预计算，前端只切换
   预格式化文本，不发网络请求）；打印版固定默认筛选组合，与既有打印口径一致；
5. 没有对比窗口（数据集无周期切分）或无可用指标时整块不渲染。

## 契约变化

- 报告 HTML：1.2 节新增总体对比表（活动副本 `#trend-overall`，仅屏幕可见；
  打印副本 `.trend-overall-print`，仅打印可见，两者互斥且 id 不重复），新增
  `#trend-overall-data` JSON 节点。
- 报告 context：新增 `trend_overall`（`available` / `periods` / `rows_by_filter`），
  行字段 `metric_label` / `current` / `comparison` / `change` / `change_class` /
  `comparable`；`trend_interactive` 保持数据集直通不变。
- 趋势数据集：新增 `overall_by_filter`（键与 `series_by_filter` 一一对应，仅传入
  `current_period_start` 时非空），`_empty_trend_interactive()` 同步补空值。
- 指标层：新增 `aggregate_brand_metrics_by_period_filters`（按周期聚合，支持
  核心词 / 平台维度）；`aggregate_brand_metrics_by_day_filters` 抽出共用实现，
  调用方行为与返回结构不变。
- 展示格式化 `_trend_value_filter` 由渲染层迁至 context 模块（渲染层继续注册为
  Jinja `trend_value` filter，前端与服务端口径不变）。
- HTTP API 无变化。

## 影响范围

- 报告为生成时渲染：历史已生成的 HTML / PDF 不受影响，重新生成（或强制再生）
  后生效。
- 报告生成的确定性查询数：需要周期切分时由 14 条增至 26 条固定查询（四个分组
  形状 × 3 条 × 两期 + 2 条公共查询），仍不随核心词 × 平台 × 指标数 × 日期数增长。
- 报告 HTML 体积增加约 2 × 筛选组合数的行 JSON（每个筛选组合一条两期汇总）。

## 测试

- `backend/tests/geo_monitoring/test_metric_engine.py`：周期聚合与数据大盘同值、
  跨日池化（分母不等时不等于日均值）、维度分组、查询数固定、Run 缺周期归属时显式失败。
- `backend/tests/geo_monitoring/reports/test_report_trend_dataset.py`：
  `overall_by_filter` 覆盖全部筛选组合、按周期池化、综合排名不跨期合并、
  无周期切分为空、无对比期 Run 时全 null、查询数 14 / 26。
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`：
  变化文案与方向（比率 / 名次 / 分值）、任一期缺值不可比、两期表头、不可用分支。
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`：
  表格位于趋势图之后、JSON 节点与 context 一致、打印固定副本与互斥显示、
  不可用时不渲染。
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py`：
  真实浏览器切换筛选同步更新总体对比、打印时固定默认组合。

## 生命周期 / 部署影响

- 无数据库迁移，无新增配置项，无新增外部依赖（报告仍为自包含 HTML）。
