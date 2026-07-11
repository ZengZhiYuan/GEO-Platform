# 模力指数引用持久化一致性变更说明（M8）

## 背景

模力指数在 `processing` 状态可能返回带 `[citation:n]` 的 `answerContent`，但 `citationList` 与 `referenceList` 尚未完整。原实现会提前创建 Answer 并标任务成功，导致后续 completed 结果不能回填引用。

## 当前实现

- `pending`、`assigned`、`processing` 均作为 pending 续轮询，不创建 `geo_answer` 或 `geo_answer_citation`；仅 `completed` 创建答案和引用。
- `citationList` 非空时只使用 `citationList`；为空时才使用 `referenceList`。两份列表不合并，原始两份列表仍保留在 `raw_response_json`。
- 选定列表中存在正整数 `index` 时，直接写入 `geo_answer_citation.citation_no`。因此正文 `[citation:n]` 与结构化引用 `citation_no=n` 对齐；未提供有效 index 的旧格式保留原有顺序编号。
- 当多个引用的 `index` 之间、或 `index` 与位置回退编号发生碰撞时，冲突项会落到空闲 `citation_no`，避免 `(answer_id, citation_no)` 唯一约束导致整条 Answer 落库失败；正常情况下 `citation_no` 仍等于 provider `index`，不丢弃任何引用。
- `citationList` 的摘要按 `snippet`、`summary` 顺序提取，写入 `quoted_text`；`referenceList` 继续使用 `summary`。

## 接口影响

- `GET /api/geo-monitoring/answers/{answer_id}` 的 `citations[].citation_no` 对模力指数来源表示上游引用标签，不保证连续。
- 请求、响应字段与错误码均未新增；答案可用时间延后至 provider 返回 `completed`。

## 文档同步

- `docs/API接口文档.md`：集成阶段补充 `citation_no` 的模力指数语义与 completed 落库口径。
- `docs/API测试文档.md`：本分支不存在该文件，未直接修改；专项自动化测试覆盖新口径。
- `.env.example`、README、部署文档：无影响。

## 测试覆盖

- Adapter：processing 带正文仍 pending、citationList 优先、上游 index 和 summary 映射；referenceList 回退同样保留 index 与 summary；非正整数 `index`（bool/0/负数/字符串/float/缺失）一律回退位置编号。
- Collection：completed 结果将 provider index 写入 `citation_no` 并持久化摘要；provider `index` 与位置回退编号碰撞时不丢引用、不违反 `(answer_id, citation_no)` 唯一约束。
- ProviderBatch：processing 带正文不创建 Answer，继续轮询。
