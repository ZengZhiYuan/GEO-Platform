# 信源分析保留引用次数字段并新增去重链接数

## 契约变化

- 接口：`GET /api/geo-monitoring/projects/{project_id}/source-analysis`，兼容 `/api/v1/geo-monitoring` 前缀。
- 撤回将 `link_count` 改为去重 URL 数的调整。`data.sites.items[].link_count` 及 `platform_values[].link_count` 恢复原有引用次数口径，每条命中的引用事实计一次，兼容已有调用方。
- 新增 `data.sites.items[].unique_link_count`（integer）：当前筛选范围内该站点域名下的去重有效 URL 数量。同一 URL 被重复引用，或在多个问题、平台、Run 中出现时，只计一次。
- 新增 `data.sites.items[].platform_values[].unique_link_count`（integer）：该平台内的去重有效 URL 数量。站点值取跨平台 URL 并集，不保证等于各平台去重链接数之和。
- URL 优先读取 `ObservationCitation.normalized_url`，否则读取 `url`，复用信源 URL 下钻的规范化函数：去首尾空白、scheme/hostname 小写、移除 fragment；保留 path、query 和端口差异。空值、相对路径、非 HTTP(S) 或无法解析的 URL 不计入链接数。
- `display_value` 在 `metric=links` 时继续返回 `link_count`（被引次数）的字符串，在 `metric=rate` 时继续返回引用率。站点引用率和排序仍按引用次数计算；KPI 与类型分布口径不变。
- Run、问题、平台、信源类型和关键词筛选沿用原有范围；只统计成功有效 Observation 下 `is_citation=true` 的事实。

例如同一域名的两个不同 URL 合计被引用七次，返回 `link_count=7`、`unique_link_count=2`、`display_value="7"`（`metric=links`）。

## 展示值与平台合计不一致的排查

- 按用户提供的项目 1 请求查询，筛选六个平台 `molizhishu_doubao_web/mobile`、`molizhishu_deepseek_web/mobile`、`molizhishu_qianwen_web/mobile`，问题 ID 565–574，`metric=links`、第 1 页、每页 10 条，实际命中 Run 12566。
- 首条域名 `zhuanlan.zhihu.com` 返回 `display_value="48"`，平台 `link_count` 分别为 deepseek web 22、mobile 21，其余平台为 0，合计 43；平台 `display_value` 分别为 `"23"`、`"25"`，合计 48。
- 对相同 Run、问题及平台筛选的 `source-analysis/source-urls` 只读核验：共 32 个有效 URL、48 次引用；deepseek web 为 22 个 URL / 23 次引用，mobile 为 21 个 URL / 25 次引用。与站点响应完全对齐。
- 根因是上一轮变更将平台 `link_count` 改成去重 URL 数，但 `display_value` 仍使用引用次数，比较了不同口径。本例显式筛选平台，不存在平台列遗漏。
- 调整后该行应为 `link_count=48`、`unique_link_count=32`、`display_value="48"`；两个有引用的平台分别为 `link_count=23/25`、`unique_link_count=22/21`。`metric=links` 时 `int(display_value) == sum(platform_values[].link_count)`；`metric=rate` 时展示的是比率，不能与次数求和比较。
- 另经本地构造数据确认：未显式筛选平台且引用事实出现 Run 配置外的平台时，原有矩阵列可能漏掉该平台。本例未命中，仅记录排查边界，本次不扩展平台列选择规则。

## 原型与复用影响

- 信源分析站点矩阵的「链接数」使用新增 `unique_link_count`；被引次数沿用 `link_count` / `display_value`（`metric=links`）。
- 总览 `source_preview.link_count` 恢复引用次数；其原有字段投影保持不变，不新增预览字段。
- 信源分析 CSV 保留原有列名、顺序和引用次数语义，在末尾追加「去重链接数」及各平台的「`{platform_code}_去重链接数`」。
- 监测侧 API 总文档及原型映射由集成阶段依据本记录补充新字段，区分历史 `link_count` 引用次数与 `unique_link_count` 去重链接数；类型分布口径不变。

## 验证

- API 回归用例调整为 `test_source_site_unique_link_count_preserves_citation_counts`，先验证恢复口径前失败，再验证新字段与求和关系通过。
- 覆盖同平台重复 URL、跨平台 URL 并集、URL 大小写与 fragment 规范化、冻结规范化 URL 优先、空/非法 URL、links/rate 展示、组合筛选、预览服务及 CSV 新旧列。
- 同域名归一化回归独立断言 `link_count`、`unique_link_count` 与 `display_value`。
- 信源分析、总览、analytics cache、信源 URL 事实和 ObservationScope 相关回归共 108 项通过；另执行 `git diff --check`。

## 运行与部署影响

- 无数据库结构或历史数据写入变更，无需迁移。
- 无采集生命周期、README、配置项、镜像或部署流程变化。
- 若部署环境已启用 analytics cache，发布时需按现有项目缓存失效机制清理旧的信源分析与总览缓存，避免旧响应在缓存有效期内继续返回旧值。
