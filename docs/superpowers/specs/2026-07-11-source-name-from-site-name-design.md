# 站点来源名称 source_name 改用 site_name 设计

**日期：** 2026-07-11  
**分支：** `feat/geo-page-analytics`  
**状态：** 已确认

## 背景

信源分析 API 的 `source_name`（站点来源名称）在从 `geo_answer_citation` 聚合时，当前取自 citation 的 `title`（文章标题）。采集侧已写入 `site_name`（站点名称），报告侧也已按 `site_name` 展示。需要统一口径。

## 目标

将项目中「站点来源名称」语义的 `source_name` 取值改为使用 `geo_answer_citation.site_name`；当 `site_name` 为空时回退到规范化后的 `domain`。

## 非目标

- 不改表结构、不做 Alembic 迁移
- 不改 API 字段名（仍为 `source_name`）
- 不改报告侧已有的 `site_name` 聚合逻辑（已正确）
- 不把 `title` 作为站点来源名称的回退

## 取值规则

```text
source_name = strip(site_name) 若非空，否则 domain
```

其中 `domain` 为 citation 已解析/规范化后的域名（与现有 `_domain_from_citation_row` / `normalize_domain` 一致）。

## 方案（已选：方案 C）

### 读路径：信源分析

文件：`backend/app/geo_monitoring/services/source_analysis.py`

- `_load_agg_rows_from_citations`：select `AnswerCitation.site_name` 替代 `AnswerCitation.title`
- 聚合键与 `_SourceAggRow.source_name` 按上述规则赋值
- 无时间筛选时仍可读 `SourceStat`；分析落库后其 `source_name` 已是站点名

### 写路径：分析落库 SourceStat

文件：`backend/app/geo_monitoring/agents/nodes.py`（`_upsert_source_stats`）及相关分析输入组装

- 按 `(platform_code, domain)` 从当前 run 的 citation 取非空 `site_name` 众数
- 若该 domain 下无非空 `site_name`，则 `source_name = domain`
- 写入 `SourceStat.source_name`
- 众数逻辑可参考 `reports/renderer.py` 的 `_load_domain_site_name_map`，按需抽公共小函数或就近实现（YAGNI：若仅两处且签名不同，允许各自实现）

### CitationInput / 纯函数层（按需）

若分析写路径需要从内存 `CitationInput` 取站点名，可为 `CitationInput` 增加可选 `site_name`，并在从 ORM 组装时传入；否则在 `_upsert_source_stats` 内直接查库。优先最小改动：能在 upsert 时一次查询完成则不必改 DTO。

## 测试

- citation 聚合路径：有 `site_name` 时 `source_name` 等于站点名；`site_name` 为空时等于 `domain`
- 分析落库后：`SourceStat.source_name` 来自 citation `site_name`（或 domain 回退）
- 回归现有 `test_source_analysis_api.py` 中依赖 `SourceStat.source_name` 的用例；必要时更新 seed 数据语义

## 文档

- 功能分支提交 `docs/change-notes/` 片段，说明 API `source_name` 口径变更
- 不直接改 `docs/API接口文档.md`（由集成阶段汇总）

## 验收

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_source_analysis_api.py
```

必要时补充分析落库相关回归测试并一并执行。
