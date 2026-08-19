# 作品引用追踪查询一致性优化（统一共享查询范围）

日期：2026-08-18
分支：dev-fix/zzy-fix_work_citation_tracking_logic
设计：`docs/superpowers/specs/2026-08-18-work-citation-query-consistency-optimization-design.md`

## 背景与契约变化

投影读模式下，`/summary` 按请求范围聚合已物化事件，而 `/works` 会按每件作品的
`coverage_start_at / coverage_through_at` 判断范围完整并在不完整时把该作品
`citation_summary` 改写为 `null`（旧 `allow_partial=false` 语义），造成
「概览有数字、列表无数字」的不可对账现象。

本次变更引入**项目级共享查询范围** `CitationQueryScope`，一次请求只解析一次实际统计区间，
所有数值型读接口（summary、works、详情、趋势、引用证据、导出）使用同一
`calculated_period` 与同一事件关系 E：

- 新增 `data.query_scope`（`summary` / `works` / 详情 / 趋势 / 引用证据均返回），字段：
  `requested_period`、`calculated_period`（`unavailable` 时为 `null`）、`status`
  （`complete` / `partial` / `unavailable`）、`is_complete`、`reason`、`calculated_through`。
- `status=complete`：实际区间 == 请求区间；含「请求范围内没有合格 Run」的完整空集（真实 0）。
- `status=partial`：实际区间为 `[requested_start, calculated_through)`，前端展示
  「统计截至 {calculated_period.end_at}」。
- `status=unavailable`：无连续可信水位或无实际区间；概览范围指标（`cited_work_count` /
  `citation_count` / `citing_prompt_count`、信源排行范围计数）、列表/详情 `citation_summary`、
  证据范围 `total` 统一为 `null`，作品库存 `tracked_work_count` / `total` / `published_work_count`
  仍为整数；趋势 `items=[]`；引用类排序回退 `created_at`。
- `complete` / `partial` 时 `works[].citation_summary` 一律为对象（按共享范围统计，可为真实 0），
  不再被作品级 `projection` 覆盖改写为 `null`；`projection` 保留为行级诊断（回扫充分性/失败/过期），
  新导入未完成回看的作品返回已物化数（可能偏低）并同时携带状态提示。
- `reason` 稳定编码：`projection_range_incomplete`、`projection_pending`、`projection_stale`、
  `projection_unavailable`。
- `unavailable` 是成功响应中的数据状态，不以 500 或伪造零值表示。

## 兼容期说明（加法变更）

- `data.data_scope.calculated_through`、`works[].calculated_period`、详情
  `calculated_period` 保留一个发布周期，值始终镜像 `query_scope.calculated_through` /
  `query_scope.calculated_period`；下一主版本移除冗余字段。
- `allow_partial` 在 `works` 与详情接口保留接收但**不再影响任何结果**，OpenAPI 标记
  `deprecated`；下一主版本移除。若未来确有「严格最终数据」需求，新增独立策略参数，不复用该参数。
- 投影读开关关闭时保留实时读路径，并构造 `complete` 等效 scope
  （`calculated_period=requested_period`），响应形状一致，可回滚。

## 页面影响

- 当前仓库 `frontend/` 无作品引用追踪页面，本次不虚构、不修改前端页面；以本文档与
  `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 作为前端消费契约。
- 前端必须：`partial` 显示统计截至时间；`unavailable` 显示「当前范围正在计算」且不得把
  `null` 格式化为 0；仅在 `citation_summary` 对象存在且计数为 0 时显示真实零；新导入
  processing/failed 作品把行级提示与数字同时显示（或优先显示状态）；无作品专属筛选时可用
  全分页列表对概览对账，启用 keyword/source_keyword/link_status 时列表为概览子集。

## 测试

- 红灯先固定旧缺陷：`summary` 有数而 `works` 为 `null` 的跨接口对账用例；三态（complete/
  partial/unavailable）、完整空集、`allow_partial` 等价性与 OpenAPI deprecated 用例。
- service 级范围解析器测试：连续水位、首个 pending/stale 截止、完整空集、不可用、左闭右开边界、
  payload ISO 一致。
- 跨接口对账：无作品专属筛选时，循环取回 `works` 全部分页，`citation_summary.citation_count`
  之和 == `summary.overview.citation_count`（complete 与 partial 场景）。
- 次级读取：详情/趋势/证据与 summary/works 的 `query_scope` 一致；平台筛选不改范围；unavailable
  的证据 `total=null`、趋势 `items=[]`；导出首张「查询范围」元数据表与空单元格语义；公式注入转义
  与敏感信息检查。
- 结构化日志：`resolve_citation_query_scope` 出口输出
  `event=work_citation_query_scope_resolved`（project_id、requested/calculated 区间、status、
  reason、calculated_through、duration_ms、watermark_lag_seconds），单测确认字段完整且 URL/
  Prompt/凭证不进入事件。

## 运行与部署影响

- 无数据库迁移、无配置变更、无 Scheduler/Worker/Dispatcher/Actor 行为变更；不修改 URL 精确
  匹配、事件唯一键、`business_at/stat_date`、Run 生命周期与重试/背压。
- 上线后观察：结构化日志中 `status=partial/unavailable` 比例与 `watermark_lag_seconds` 水位
  滞后；若持续 unavailable，先排查 Run 完整性与投影队列，不以 API 回滚掩盖。
- 监控指标来源：跨接口对账 pytest 成功/失败作为 CI 指标；complete/partial/unavailable 计数与
  水位滞后由日志采集端从结构化事件提取，不引入进程内假指标。

## 文档与集成

- 已更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`（5.7 共享查询范围、三态渲染规则、
  deprecated 说明、TS 类型与验收清单）。
- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 不在功能分支修改，由 `test`
  或指定文档集成分支依据本 change-note 同步。
- 参考：设计 `2026-08-18-work-citation-query-consistency-optimization-design.md`；投影并发
  基线 `2026-08-15-work-citation-projection-concurrency-optimization-design.md`。
