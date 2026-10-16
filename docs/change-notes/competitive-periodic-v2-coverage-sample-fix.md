# 二期竞争周期报告覆盖样本修复

## 变更摘要

修复 `competitive_periodic_v2` 周期报告在附加品牌比较范围时，将品牌指标的
`MetricAggregate.quality` 错置为全零质量对象的问题。

修复后，报告的「有效回答」与分平台快照的「覆盖样本」均读取当前 Observation
Scope 中真实的有效回答统计（`status=success` 且 `is_valid=true`）；不再错误显示
为 `0`。提及率、首位、Top3、Top10、SOV 与综合排名的公式、分子和分母保持不变。

## 影响范围

- 二期竞争周期报告 HTML / PDF 的 1.3「分平台快照」覆盖样本列。
- 二期竞争周期报告 HTML / PDF 的 1.5「样本规模」有效回答行。
- 复用竞品成员指标聚合质量数据的读取方。
- 无 API、数据库结构、配置或 Run 范围选择规则变更。

已完成的历史报告保持原文件内容；本次不自动或批量强制再生历史报告。

## 测试

- `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`：
  验证报告总有效回答、分平台覆盖样本与核心词有效对话数保持一致。

## 生命周期 / 部署影响

无迁移、无额外配置、无部署步骤。后续新生成的二期竞争周期报告自动使用修复后的
统计值。
