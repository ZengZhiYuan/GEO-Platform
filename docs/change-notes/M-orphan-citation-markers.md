# M-orphan-citation-markers — 落库剥离正文孤儿引用标记

## 背景

上游 `answerContent` 可能含不在本次 `citations` 中的 `[citation:N]` / `[reference:N]`（如 `0`、越界编号）。侧栏只展示已落库引用，正文保留孤儿标记会错位。侧栏中间号稀疏是 `citationList` 设计，不合并 `referenceList`。

## 改动

- 仅在 `_write_platform_answer_to_session`：按本次 `citations` 的 `citation_no`（缺省用序号）过滤正文标记后写入 `raw_text` / `normalized_text`。
- 仅影响新采集；历史答案需重新采集。

## 测试

- `backend/tests/geo_monitoring/test_orphan_citation_markers.py`
