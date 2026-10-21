# 信源分析站点链接数口径修复

## 契约变化

- 接口：`GET /api/geo-monitoring/projects/{project_id}/source-analysis`，兼容 `/api/v1/geo-monitoring` 前缀。
- `data.sites.items[].link_count` 改为当前筛选范围内该站点域名下的去重有效 URL 数量。同一 URL 被重复引用，或在多个问题、平台、Run 中出现时，站点链接数只计一次。
- `data.sites.items[].platform_values[].link_count` 同样改为该平台内的去重有效 URL 数量；站点总数取跨平台 URL 并集，不保证等于各平台链接数之和。
- URL 优先读取 `ObservationCitation.normalized_url`，否则读取 `url`，复用信源 URL 下钻的规范化函数：去首尾空白、scheme/hostname 小写、移除 fragment；保留 path、query 和端口差异。空值、相对路径、非 HTTP(S) 或无法解析的 URL 不计入链接数。
- `display_value` 在 `metric=links` 时继续返回被引次数的字符串，在 `metric=rate` 时继续返回引用率。站点引用率和排序仍按引用次数计算；KPI 与类型分布口径不变。
- Run、问题、平台、信源类型和关键词筛选沿用原有范围；只统计成功有效 Observation 下 `is_citation=true` 的事实。

例如同一域名的两个不同 URL 合计被引用七次，返回 `link_count=2`、`display_value="7"`（`metric=links`）。

## 原型与复用影响

- 信源分析站点矩阵的「链接数」展示去重 URL 数，「被引次数」继续使用 `display_value`，二者不再等价。
- 总览 `source_preview`、信源分析 CSV 导出复用同一服务，站点及分平台链接数同步修正。
- 监测侧 API 总文档及原型映射由集成阶段依据本记录更新，站点 `display_value` 原有等同于 `link_count` 的描述需要修正；类型分布的描述保持原口径。

## 验证

- 新增 API 回归用例：`test_source_site_link_count_deduplicates_urls_without_changing_citations`。
- 覆盖同平台重复 URL、跨平台 URL 并集、URL 大小写与 fragment 规范化、冻结规范化 URL 优先、空/非法 URL、links/rate 展示、组合筛选及总览预览。
- 同域名归一化回归补充去重链接数与被引次数的独立断言。
- 执行信源分析、总览、analytics cache、信源 URL 事实和 ObservationScope 相关回归，以及 `git diff --check`。

## 运行与部署影响

- 无数据库结构或历史数据写入变更，无需迁移。
- 无采集生命周期、README、配置项、镜像或部署流程变化。
- 若部署环境已启用 analytics cache，发布时需按现有项目缓存失效机制清理旧的信源分析与总览缓存，避免旧响应在缓存有效期内继续返回旧值。
