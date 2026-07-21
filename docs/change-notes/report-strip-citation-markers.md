# 报告预览/导出剥离正文引用下标

- 分支：`dev-fix/fqm-citation-source-type-backfill-references`
- 日期：2026-07-21
- 范围：诊断报告原始回答摘录（预览 / Markdown / HTML / PDF），不改对外接口字段与数据库。

## 背景

模力指数等 provider 在正文中嵌入 `[citation:N]` / `[reference:N]`。对话详情仍可保留落库标记以便侧栏对齐；报告预览与导出只需正文。

## 变更

- `build_appendix_rows` 写入附录 `raw_text` 时去掉全部 `[citation:N]` / `[reference:N]`。
- 预览、HTML、PDF、Markdown 共用该路径；采集落库与答案详情 API 不变。
- 历史报告需重新生成后生效。

## 测试

- `backend/tests/geo_monitoring/reports/test_report_sources_and_excerpts.py::test_appendix_strips_inline_citation_markers`
