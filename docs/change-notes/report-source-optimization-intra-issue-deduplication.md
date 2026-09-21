# 报告信源优化同问题字段去重收敛

## 变更摘要

竞争周期报告第 3 章的 LLM 信源优化校验不再把同一 issue 内先输出的
`article_plan`、`problem`、`how_to_optimize`、`recommendation` 互相作为重复文案基线。
同一问题可围绕相同主题分别说明问题、执行方式和建议，不会因完整分句重合而使周报失败。

跨已保存 issue 的完整文案与分句去重保持不变；`article_plan` 内文章方向仍必须互不重复，
空值、占位文案、禁用词、绝对承诺、信源指向、平台白名单及建议语气校验均未放宽。

## 影响范围

- 仅影响 `competitive_periodic_v2` 报告第 3 章的单问题 LLM 内容质量校验。
- 不涉及 API 字段、数据库结构、迁移、运行配置、部署或生命周期变更。

## 验证

- `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_report_source_optimization.py -k "allows_duplicate or duplicate_across_accepted_issues or duplicate_article_directions"`
- 完整模块回归将在本次变更完成前执行。
