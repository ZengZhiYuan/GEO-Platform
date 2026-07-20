# geo_answer_citation 新增 is_citation 区分正文引用与参考资料

## 背景与口径

此前 `geo_answer_citation` 仅落库模力指数 `citationList`，`referenceList` 只保存在 `raw_response_json`。
本次反转 `M8-citation-list-only.md` 的"仅使用 citationList"口径，改为以 `referenceList` 为基底落库：

- 模力指数链路以 `referenceList` 为基底全部入库，`is_citation=false`（参考资料）。
- `citationList` 是 `referenceList` 的子集（业务常态）：以 citationList 各项的 `index` 作为匹配键，把 referenceList 中相同 `index` 的项置 `is_citation=true`（正文引用）。同 `index` 允许一对多匹配，所有命中的 reference 行均标 True。
- referenceList 中 `index` 缺失或非正整数的项仍入库为 reference（`is_citation=false`），因 citationList 不可能有同值 `index` 命中。
- citationList 中 `index` 不在 referenceList 的项视为 provider 异常，丢弃并 `logger.warning("molizhishu citation dropped: index=%s not found in referenceList", index)`。
- 匹配键用 `index` 而非 url，避免 url 大小写/尾斜杠/默认端口差异导致的误标与误丢。
- 其他 adapter（deepseek/doubao/kimi/qwen/aidso/yuanbao）产出的 citation 不区分两类来源，统一 `is_citation=true`；落库层用 `citation.get("is_citation", True)` 兜底。
- 轮询路径与 callback 路径共用同一套提取逻辑（`_extract_citations` → `_map_single_citation`）。
- 历史已落库行靠迁移 `server_default=true` 回填为 `is_citation=true`，符合既有"仅 citationList 入库"口径，无需额外 backfill。

## 数据库变更

- `geo_answer_citation` 新增 `is_citation BOOLEAN NOT NULL DEFAULT TRUE`。
- 迁移：`backend/alembic/versions/20260720_0024-geo_monitoring_0024_answer_citation_is_citation.py`。
- `down_revision = "geo_monitoring_0023"`，downgrade 仅 `drop_column`。

## 受影响接口 / 字段

- `GET /api/geo-monitoring/answers/{answer_id}` 与对话详情接口的 `citations` 数组新增 `is_citation` 字段，并返回全部行（含 reference）。`CitationRead` schema 同步新增 `is_citation: bool = True`。
- 对话详情 `_serialize_answer_detail` 不对 `is_citation` 做过滤，前端可据该字段区分正文引用与参考资料。

## 下游统计过滤口径

下列统计/分析入口仅统计 `is_citation=true` 的行，reference 不参与：

- `services/source_analysis.py`：站点矩阵聚合、distinct article URL KPI、引用率 KPI（改用 `repositories.answers.list_citations_by_answer_ids`）、类型趋势、URL 明细。
- `services/domain_source_types.py`：domain 样本加载与 `source_type` 回填读取（UPDATE 部分按 id 精确更新，不动）。
- `agents/nodes.py`：`_answer_input_from_row` 构造 DTO 时过滤；平台级 site_name / source_type 聚合 SQL 加 `is_citation` 条件。
- `reports/renderer.py`：报告内引用列表展示与 `_load_domain_site_name_map`（顺带补齐此前缺失的 `is_deleted` 软删除过滤）。

下列入口**不**加过滤：

- 对话详情 `_serialize_answer_detail`：返回全部行。
- 通用仓储 `repositories/answers.py` 的 `get_by_id` / `list_by_run_id` 的 `selectinload(Answer.citations)`：保留全部行，由调用方按需过滤。
- `services/analysis.py:load_run_context` 的 `selectinload`：通用加载，靠下游遍历点过滤。
- `services/runs.py` 软删除级联：必须覆盖所有行（含 reference），避免孤儿数据。
- `services/collection.py` 正文引用标记过滤 `allowed_citation_nos`：现在集合包含 reference 编号，正文中 `[reference:N]` 标记能被正确保留，是预期行为变化。

## 新增通用仓储函数

- `repositories/answers.py:list_citations_by_answer_ids(db, answer_ids) -> dict[int, list[AnswerCitation]]`：按 answer_id 批量加载 `is_citation=true` 行。
- `repositories/answers.py:list_references_by_answer_ids(db, answer_ids) -> dict[int, list[AnswerCitation]]`：按 answer_id 批量加载 `is_citation=false` 行。

## 相关测试

- `tests/geo_monitoring/adapters/test_molizhishu.py`：
  - 重写既有 citation 断言为 referenceList 基底（同 index 匹配）。
  - 新增 `test_molizhishu_marks_is_citation_by_index_match_and_preserves_provider_index`：部分匹配场景下 `is_citation` 标记正确。
  - 新增 `test_molizhishu_matches_by_index_even_when_url_differs`：url 大小写/尾斜杠/默认端口差异不影响 index 匹配。
  - 新增 `test_molizhishu_drops_citations_when_index_not_in_reference_list`：referenceList 为空时丢弃 citationList 并触发 warning（caplog 校验）。
- `tests/geo_monitoring/test_collection_contract.py`：
  - `test_molizhishu_success_persists_citation_list` 补 `is_citation=True` 断言。
  - 新增 `test_molizhishu_success_persists_reference_with_is_citation_flag`：reference 行落库 `is_citation=false`。
- `tests/geo_monitoring/test_molizhishu_callback.py`：原 `does_not_persist_reference_list_as_citations` 重写为 `persists_reference_list_with_is_citation_false`。
- `tests/geo_monitoring/test_molizhishu_collection.py`：默认 fixture 与混合场景补 `referenceList`，断言新口径。
- `tests/geo_monitoring/test_conversations_api.py`：新增 `test_conversation_question_answers_returns_both_citation_and_reference`，验证对话详情同时返回两类行。
- `tests/geo_monitoring/test_source_analysis_api.py`：新增 `test_source_analysis_excludes_reference_rows`，验证 reference 行不计入站点矩阵。

## 其他文档影响

- `M8-citation-list-only.md` 描述的"仅使用 citationList"口径已被本次反转，本片段为最新事实来源。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`docs/采集任务生命周期说明.md` 由集成阶段依据本片段统一更新，本功能分支不直接修改。
- `.env.example`、README、Docker 与部署配置无变化。
