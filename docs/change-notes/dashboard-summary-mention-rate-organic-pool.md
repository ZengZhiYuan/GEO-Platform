# 大盘 summary 提及率/TOP1/3 与 top10 统一为自然池 metric 分子分母

## 背景

`top10-mention-rate-requires-mention.md` 修复 TopN 分子口径（未提及但有 provider 排名不得计入）并合入后，run 79 重跑分析（`calculation_version=3`）仍出现大盘展示 `brand_top10_mention_rate`（0.4054）> 提及率（0.295567）的情况。经 SQL 取证 + 代码定位，这是**另一个独立问题**：

- 快照层（`summary_json.metrics`）品牌可见度类指标分母 = organic_brand 自然池（run 79 合计 148）；
- `PlatformAnalysis.valid_answer_count` / `brand_mention_count` **列** = 全量有效池（run 79 合计 203，含 55 条 `contains_brand=True` 被排除答案）；
- 大盘 summary `_aggregate_analysis_summary` 混用两池：提及率 = Σ列分子 / Σ列分母（60/203），top10 = Σ metric 分子 / Σ metric 分母（60/148）→ top10 恒超提及率，与分子过滤修复无关。

## 修改

`backend/app/geo_monitoring/services/dashboard.py`：

- `_aggregate_extended_from_analysis`：新增 `brand_visibility`、`brand_top1_mention_rate`、`brand_top3_mention_rate` 的分子分母池化（与 top10 同款逻辑，全取 `summary_json.metrics` 自然池口径）；池化分母为 0 或 metric 缺失时返回 `None`。
- `_aggregate_analysis_summary`：`brand_mention_rate`、`brand_top1_mention_rate`、`brand_top3_mention_rate` 优先取 extended 池化值；旧快照缺 metric 时回退原列口径（`compute_rate(topN, valid)`）。`brand_top10_mention_rate` 行为不变（本已是池化路径）。

`brand_mention_count`、`valid_answer_count` 等计数列口径保持不变。

## API 变化

接口路径、字段名、错误码均不变；仅 `summary.brand_mention_rate / brand_top1_mention_rate / brand_top3_mention_rate` 数值口径由"列（全量池）分子/分母"修正为"自然池 metric 分子/分母"，与 `brand_top10_mention_rate` 及分平台卡片一致，保证 topN ≤ 提及率。

## 原型影响

数据大盘"总体汇总"的提及率/TOP1/3 数值可能变化（run 79 示例：0.295567 → 0.4054，与 top10 持平）；分平台卡片不受影响。

## 测试

新增 `test_project_dashboard_summary_mention_rate_pools_metric_denominators`（RED-GREEN：旧实现返回列口径 `0.200000`，断言自然池口径 `0.333333`）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
```

- 本文件：96 passed（新增 1 项）。
- 全量 `backend\tests\geo_monitoring`：1489 passed。

## 其他影响

- 无 Alembic migration、无数据库结构变化；不涉及采集生命周期、Docker、部署或 README 配置。
- 本分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，待合入 `test` 文档集成分支后统一同步并登记 `docs/change-notes/_integration-log.md`。
