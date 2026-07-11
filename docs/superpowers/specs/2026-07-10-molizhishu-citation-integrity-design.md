# 模力指数引用完整性修复设计

## 目标

仅修复新采集结果的引用持久化一致性：答案仅在模力指数子任务 `completed` 后落库，正文引用标记使用上游 `index` 对应结构化引用编号。

## 已确认问题

- `processing` 响应带有 `answerContent` 时，当前逻辑会创建 Answer 并标记任务成功，后续不会再获取最终引用列表。
- `citationList` 与 `referenceList` 同时非空时，现有规则只使用 `citationList`；该规则保持不变。
- 适配层未保留上游 `index`，持久化层按列表位置重新生成 `citation_no`。
- `citationList.summary` 未映射到 `quoted_text`。

## 设计决策

1. `pending`、`assigned`、`processing` 一律视为未完成，抛 `MolizhishuPendingError`；不创建 Answer。
2. 仅 `completed` 结果归一化为 `PlatformAnswer` 并写入 Answer、AnswerCitation。
3. 选定列表仍为：`citationList` 非空则只使用它；否则使用 `referenceList`。两份列表不合并。
4. 模力指数来源项存在正整数 `index` 时，将该值映射为 `citation_no`；未提供有效 index 的兼容旧结果继续使用既有顺序编号。
5. `citationList` 文本摘要按 `snippet`、`summary` 的优先顺序映射；`referenceList` 使用 `summary`。
6. 非模力指数采集源维持按返回列表位置生成 `citation_no` 的既有行为。
7. 不做历史数据回填，也不改变已有 Answer 的幂等策略。

## 数据流

```text
result.data.status != completed
  -> 保存 pending 元数据并继续轮询

result.data.status == completed
  -> 选择 citationList 或 referenceList
  -> 读取并保留 item.index（存在有效正整数时）
  -> PlatformAnswer.citations[].citation_no
  -> geo_answer_citation.citation_no
```

## 验收

- processing 响应即使有正文或引用也不创建 Answer。
- completed 响应才创建 Answer，并保存所选列表的完整引用。
- 正文 `[citation:n]` 可按 `citation_no=n` 找到对应结构化引用。
- citationList 与 referenceList 同时存在时，结构化引用仅来自 citationList。
