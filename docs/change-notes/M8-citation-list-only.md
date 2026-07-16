# 模力指数结构化引用仅使用 citationList（M8 增量）

## 背景与口径

此前模力指数在 `citationList` 为空时，会把 `referenceList` 回退映射为结构化引用。本次调整后，`citationList` 是 `geo_answer_citation` 的唯一 provider 数据来源：

- `citationList` 非空时，继续按现有字段映射与编号规则写入 `geo_answer_citation`。
- `citationList` 为空时，Answer 仍正常创建并标记采集成功，但不创建任何 `geo_answer_citation` 行。
- `referenceList` 不再解析为 `PlatformAnswer.citations`，仅作为 provider 原始证据保存在 `geo_answer.raw_response_json`；是否保留受 `COLLECTION_RAW_RESPONSE_ENABLED` 控制。
- 轮询与 callback 使用相同口径。
- 历史已落库引用不回写、不删除，无数据库迁移。

本片段覆盖 `M8-citation-persistence.md` 中“`citationList` 为空时回退 `referenceList`”的旧口径，其余 completed 状态、上游 `index`、重复编号处理及摘要映射规则保持不变。

## 接口与分析影响

- 请求字段、响应结构和错误码不变。
- `GET /api/geo-monitoring/answers/{answer_id}` 及对话记录接口在仅有 `referenceList` 时返回 `citations: []`。
- 仅有 `referenceList` 的回答不再计入引用率、信源次数、站点数、文章数、类型分布、URL 明细和域名分类。
- 当某 Run 没有任何 `citationList` 引用时，信源分析返回 `has_citation_data=false`，引用类 KPI 为零或 `null`，引用源报告章节不生成。
- 当结构化引用为空时，答案正文中没有对应引用行的 `[citation:n]` / `[reference:n]` 标记继续按既有规则清理。

## 原型与文档同步

- 原型页面结构不变；信源分析、对话详情和报告展示的数据量可能减少。
- `docs/采集任务生命周期说明.md` 已同步新口径。
- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 由集成阶段根据本片段统一更新，本功能分支不直接修改。
- `.env.example`、README、Docker 与部署配置无变化。

## 自动化测试

- Adapter 轮询：`citationList=[]` 且 `referenceList` 非空时，`PlatformAnswer.citations == []`，原始响应仍保留 `referenceList`。
- Callback 集成：相同输入下 Answer 正常入库，`geo_answer_citation` 为零行，callback 原始响应仍保留 `referenceList`。
- 既有 citationList 映射、callback 幂等、无引用 Answer、采集持久化契约继续回归。
