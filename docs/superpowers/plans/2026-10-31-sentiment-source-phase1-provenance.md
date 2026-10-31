# 第一期：评价词引用溯源 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 仅在用户授权实施后执行；不自动委派、创建分支或提交。先读[总计划](2026-10-31-sentiment-source-article-analysis-implementation.md)。

**Goal:** 点击正负面评价词时能核验具体证据关联的来源，并按回答和文章去重统计；全程零新增外部请求。

**Architecture:** 保留上游编号来源，纯函数解析证据内标记，以受当前 Run 写入保护约束的关联表发布结果；评价词和引用重建都同步失效关联。现有下钻接口做加法扩展，来源列表复用现有 ObservationScope。

**Tech Stack:** SQLAlchemy、Alembic、Pydantic、FastAPI、现有 segment ID 与 analysis guard、SQLite / opt-in PostgreSQL。

**Spec:** [方案 §4.1、§5、§8、§10 第一期](../specs/2026-10-31-sentiment-source-article-analysis-design.md)。

> **实施状态（2026-10-31）：** 已在 `dev-feat/zzy-evaluation_word_citation_traceability` 完成 T1.1–T1.5 的代码、迁移、测试与监测侧文档，未提交/推送。勾选项只表示实际完成且有验证证据的步骤；计划中“先运行目标测试证明红灯”的命令未单独保留失败输出，因此对应 Step 2 未勾选，实际红/绿与失败记录见交付报告。

## Global Constraints

- 继承总计划全部约束；只新增一张关联表，不抓文章、不调用 LLM、不修改现有情感标签和数值指标。
- 第一版自动确认 `[citation:N]`；`[reference:N]` 保留发现记录并标 `reference_marker_unverified`，没有经审查的 Provider 语义样本前不进入直接来源统计。
- 仅证据内完整标记；不扩展句子、不取全文所有引用、不把截断或重复片段作推断匹配。
- 新开关 `SENTIMENT_SOURCE_ENABLED=false`；关闭时新路由 404，原下钻字段和行为不受影响。

## Review Focus

- 重复上游编号与自动编号抢占：T1.1、T1.2；不按递增后的碰巧同号强行匹配。
- 500 字截断导致标记缺失：T1.2；结果是 `no_marker`，不是“没有来源”。
- 引用 ID 和品牌事实 ID 替换：T1.3；不能留下有效的悬挂关联。
- 重算后旧执行返回：T1.3；token/输入指纹不符时拒绝覆盖。
- 已解析与未解析数据混合分页：T1.4；必须显示覆盖率与 `not_processed`，GET 不进行隐式回填。

## 1. 固定契约与文件边界

新增 `backend/app/geo_monitoring/source_article_models.py` 中的 `BrandSentimentPhraseCitation`：12 位 `id/phrase_id/citation_id/observation_id`、非空 `tenant_id/project_id`、`match_method`、`marker_no`、`marker_kind`、证据/回答哈希、`marker_occurrences_json`、`resolver_version/generation/created_at`。仅保存当前关联，唯一 `(phrase_id,citation_id)`；索引 `(citation_id)` 和 `(project_id,observation_id)`。历史分析以后使用输入快照，不依赖保留旧关联行。

`ObservationCitation` 新增 `provider_index: int|null`、`citation_no_source: str|null`；来源为 `provider_index/adapter_index/generated`，旧行 NULL 表示未知。`BrandSentimentPhrase` 新增 `citation_resolution_json: dict|null`；JSON 包含状态、输入/引用集合指纹、规则版本、问题编号及原因，不含第二份 URL 或关联 ID 列表。

新增 `sentiment_source_schemas.py`：

- `CitationCandidate(citation_id, observation_id, original_no, citation_no, numbering_source, is_citation, url)` 为内部不可变输入，`original_no` 对模力指数取 `provider_index`。
- `MarkerResolution(status, matches, issues, evidence_hash, answer_text_hash, citation_set_hash, resolver_version)`；`matches` 含引用 ID 与各标记位置，`issues` 含编号/原因，不含匹配猜测。
- `PhraseSourceQuery` 承载现有下钻筛选；`PhraseSourcePage`、`PhraseSourceSummary` 为 Pydantic 响应。

新增 `services/sentiment_sources.py` 的接口：

```python
def resolve_evidence_markers(*, evidence_text: str, answer_text: str,
                             citations: Sequence[CitationCandidate]) -> MarkerResolution: ...
def rebuild_brand_phrase_sources(db: Session, *, observation_brand_id: int,
                                 execution_token: str | None) -> None: ...
def invalidate_observation_sources(db: Session, *, observation_id: int) -> None: ...
def list_phrase_sources(db: Session, *, query: PhraseSourceQuery) -> PhraseSourcePage: ...
def get_phrase_source_summary(db: Session, *, query: PhraseSourceQuery) -> PhraseSourceSummary: ...
```

`resolve_evidence_markers` 不访问 DB。合法格式为 ASCII `[citation:正整数]`，不接受负数、0、布尔编号或不完整标记；同一引用重复标记合并为一个关联。上游同号多 URL 返回 `ambiguous`，均不作为确认匹配；这是本期保守选择，未来一对多契约确认后再扩展。混合有成功项和问题项为 `partial`；没有标记 `no_marker`；全部有歧义 `ambiguous`；其余全部失败 `unresolved`。

编号可信规则：新模力指数行按保留的 `provider_index` 查找，适配器显式编号按 `adapter_index` 查找；自动编号和旧行未知来源一律列 `numbering_unverified`，不能仅凭落库 `citation_no` 宣称已确认。仅有参考资料、URL 非法/缺失、证据非回答子串分别报告原因。阶段一不要求原文关键词是证据的精确子串。

## Task T1.1：迁移与编号来源贯穿采集、归一化

**Files:** Modify `backend/app/geo_monitoring/observation_models.py`、`backend/app/geo_monitoring/services/collection.py`、`backend/app/geo_monitoring/services/fact_normalization.py`、`backend/app/geo_monitoring/services/domain_source_types.py`、`backend/alembic/env.py`；Create `backend/app/geo_monitoring/source_article_models.py` 和总计划指定一期 migration；Test 新增 `backend/tests/geo_monitoring/test_sentiment_source_migration.py`，扩展 `backend/tests/geo_monitoring/test_molizhishu_collection.py` 与 `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`。

**Interfaces:** 输入是现有 adapter 的引用字典；输出新增字段及可导入模型，`citation_no` 的旧唯一编号行为保持兼容。

- [x] Step 1：读现有 `observation_factories.py`、上述采集/分类测试与 `test_migrations.py`。新增 `test_provider_index_survives_collision_and_normalization`：两个 `index=3` 落库编号仍唯一，但 `provider_index` 均为 3；经历 `ClassifiedCitation`、Run 级字典和 `build_citation_rows` 后字段不丢失。补充旧行 NULL、迁移空库/已有行、唯一约束与模型注册测试。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_collection.py -k provider_index --basetemp .pytest-tmp-source-p1`，确认因编号来源缺失失败。（与该任务实现一并加入测试，未单独保留红灯输出。）
- [x] Step 3：实现迁移/模型；采集在避重前保存原始正整数编号与来源；贯穿 `ClassifiedCitation`、分类器映射和 Run 级引用预加载字典，新增字段不得只在采集时保存。注册 Alembic metadata，测试 fixture 显式导入新模型后建表，不更改已有事实版本声明。
- [x] Step 4：运行本任务三个测试文件及 `alembic heads`、`upgrade head --sql`。通过条件：旧测试通过、字段往返一致、单 head；迁移不回填未知旧编号为可信编号。实际：`heads=geo_monitoring_0065` 单 head；新增区间 `upgrade geo_generate_0014:geo_monitoring_0065 --sql` 通过；全链 `upgrade head --sql` 在既有 `geo_monitoring_0058` 的“离线不支持 Python 重算”处失败，非本次迁移引入。
- [x] Step 5：检查 diff 只涉及编号来源和数据模型；保留未提交结果供后续任务，不执行 git commit。

## Task T1.2：证据标记纯函数与状态 schema

**Files:** Create `backend/app/geo_monitoring/sentiment_source_schemas.py`、`backend/app/geo_monitoring/services/sentiment_sources.py`、`backend/tests/geo_monitoring/test_sentiment_source_resolver.py`。

**Interfaces:** 实现上文 `resolve_evidence_markers` 和内部 schema；供 T1.3 使用 `matches/issues` 发布。

- [x] Step 1：写参数化测试：`[citation:3][citation:16][citation:3]` 恰好两条匹配、三处位置；0/负号/残缺不匹配；参考标记不确认；编号未知、同号不同 URL、空 URL、仅参考资料、部分匹配、证据不在回答中均有稳定原因。`test_truncated_evidence_does_not_expand_to_answer_tail` 断言正文末尾的标记不被自动补入。证据含 emoji 时字符坐标能精确切回原文。
- [ ] Step 2：运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_sentiment_source_resolver.py --basetemp .pytest-tmp-source-p1`，证明解析能力缺失导致失败。（测试与纯函数一并实现，未单独保留红灯输出。）
- [x] Step 3：实现解析与指纹，字符区间采用 Python Unicode 字符、左闭右开，标明输入字段 `evidence_text`；ID/编号排序固定，哈希序列化稳定，不访问 HTTP/LLM。
- [x] Step 4：重跑同一命令全部通过；测试断言完整状态与原因，不只断言返回列表非空。
- [x] Step 5：人工核对真伪编号、参考资料和直接引用的语义；不添加模糊匹配。

## Task T1.3：关联发布、双向失效和重算保护

**Files:** Modify `backend/app/geo_monitoring/services/sentiment_sources.py`、`backend/app/geo_monitoring/services/brand_sentiment.py`、`backend/app/geo_monitoring/repositories/observations.py`、`backend/app/geo_monitoring/repositories/brand_facts.py`、`backend/app/core/config.py`、`.env.example`；Create `backend/tests/geo_monitoring/test_sentiment_source_persistence.py`、`backend/tests/geo_monitoring/test_sentiment_source_postgres.py`；扩展 `backend/tests/geo_monitoring/test_analysis_write_guard.py`。

**Interfaces:** `rebuild_brand_phrase_sources` 在调用方已有 `analysis_write_lock/require_execution_token` 保护下工作，不自行 commit；`invalidate_observation_sources` 在引用或品牌事实整体替换前清除当前关联并清空受影响解析元数据。Repository 不反向导入 service，必要的失效 SQL 收口在同一仓储私有辅助函数，service 复用它。

- [x] Step 1：先读现有写保护 fixture。新增行为测试：成功/空短语/失败短语路径均处理关联；引用 ID 整体重建使旧关联失效；品牌事实替换先清理其短语与关联；新 token 认领后旧 token 禁止发布；解析内部异常不回滚合法评价词，也不修改 `sentiment_label`。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_sentiment_source_persistence.py --basetemp .pytest-tmp-source-p1`，证明旧关联残留或尚未建立的行为失败。（测试与持久化实现一并加入；首次全量为绿，后续发现并修复一个 `NameError`，未保留目标红灯输出。）
- [x] Step 3：接入公共短语成功/失败保存路径；在基事实 flush 后以 savepoint 隔离关联写入，失败仅记 `failed` 元数据和脱敏错误。批量加载每个品牌所需引用，避免逐短语 SELECT。所有删除/重建走受保护事务；发布时再次验证输入指纹与双方项目/租户。源码重查前 `codegraph sync`。
- [x] 额外检查：`AnalysisExecutionFenced` 必须继续向外抛出，不能被上述普通解析异常处理吞掉，也不能在失去 token 后写 `failed` 元数据。新增 `test_fenced_resolution_cannot_write_failure_metadata`，断言旧代次没有任何发布写入。
- [x] Step 4：运行持久化、原品牌情感及写保护测试；运行新 PostgreSQL 并发测试，只有 `MIGRATION_TEST_DATABASE_URL` 显式指向隔离测试库时才执行，否则明确 SKIP。验证旧执行不能把关联重新指向已删除事实。实际：SQLite 专项通过；PostgreSQL 文件 2 个用例显式 SKIP（未配置 `MIGRATION_TEST_DATABASE_URL`）。
- [x] Step 5：在开关关闭状态重跑现有品牌情感测试，确认没有新增 LLM 调用和 Run 终态差异。

## Task T1.4：下钻扩展和来源统计 API

**Files:** Modify `backend/app/geo_monitoring/services/brand_sentiment.py`、`backend/app/geo_monitoring/api/brand_sentiment.py`、`backend/app/geo_monitoring/services/sentiment_sources.py`、`backend/app/geo_monitoring/sentiment_source_schemas.py`；Create `backend/tests/geo_monitoring/test_sentiment_source_api.py`。

**Interfaces:** 现有 `/brand-sentiment/phrases/{normalized_phrase}/answers` 加 `phrase_id`、`citation_resolution`、`source_citations[]`；旧字段、分页和 confidence 兼容。新 `GET /brand-sentiment/phrases/{normalized_phrase}/sources` 返回按 URL 键去重的来源列表；新 `GET /brand-sentiment/phrases/{normalized_phrase}/sources/summary` 返回来源与解析覆盖摘要。均复用原下钻筛选与 `data_scope`，不提供任意 URL 输入。

`source_citations[]` 含 `citation_id/citation_no/title/url/domain/match_method`。来源 item 含 `url_key_version/url_key_hash/normalized_url/title/domain/answer_count/phrase_count`，按 `answer_count desc`、规范化 URL 排序；标题取范围内最近引用记录的非空标题，时间相同再按 ID。摘要含 `phrase_count/resolved_phrase_count/partial_phrase_count/not_processed_phrase_count/source_article_count/answer_count/coverage_rate`，另保留各解析状态计数；覆盖率分子为至少一个确认来源的去重短语数，分母为范围内短语数。比例用 decimal 字符串，分母零为 null。

- [x] Step 1：写 `test_sources_share_existing_sentiment_scope`，同词跨平台/Run/情感方向不会串范围；同 URL 多短语多标记只计对应去重数。写越权 404、开关关闭兼容、无数据 null、混合未处理覆盖率和 GET 零写入测试。
- [x] 关键断言：`test_same_url_in_two_answers_counts_one_source` 固定 `source_article_count == 1`、`answer_count == 2`；`test_empty_source_scope_has_null_coverage` 固定 `coverage_rate is None`，不能用“有返回结果”代替统计断言。
- [ ] Step 2：运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_sentiment_source_api.py --basetemp .pytest-tmp-source-p1`，确认新响应契约未实现而失败。（测试与 API 实现一并加入，未单独保留红灯输出；实现后测试发现并修正跨 Run 时间范围/平台重复种子问题。）
- [x] Step 3：局部读取 API 总文档 §20.4/20.5，再实现 Pydantic schema、原路由加法扩展、新来源读取；将范围构造收口成可复用函数，由原接口和新接口共同调用，不复制一套 eligible 规则。分页下钻批量查关联，来源聚合在 SQL 完成，精确 total 不受页大小影响。
- [x] Step 4：重跑新 API 和 `test_brand_sentiment_analysis.py`；增加 SELECT 数量上界测试，20 条与 100 条结果的额外来源查询数不随条数线性增长；确认兼容前缀同样可用。
- [x] Step 5：检查默认统计仅含当前确认关系，未解析、模糊候选和参考资料不混入直接来源数。

## Task T1.5：可恢复历史回填、契约文档和一期验收

**Files:** Create `backend/scripts/backfill_sentiment_sources.py`、`backend/tests/scripts/test_backfill_sentiment_sources.py`、`docs/change-notes/sentiment-source-provenance.md`、`docs/geo-monitor/来源文章分析前端对接接口文档.md`；Modify `README.md`、`docs/geo-monitor/分析任务生命周期说明.md`；集成时才同步两份总文档和 `_integration-log.md`。

**Interfaces:** CLI `--project-id` 必填，`--run-id` 可选，`--batch-size` 默认 200/最大 1000，`--after-id` 游标，默认 dry-run，显式 `--apply` 才写入。输出计数、状态分布、未验证编号原因和下一游标，不输出完整回答/URL 查询参数/凭证。

- [x] Step 1：写回填测试：dry-run 零写入、断点续跑无重复、分析运行中跳过、已删除 Run 跳过、未知旧编号不提升可信度、跨项目 ID 不可处理。回填按 Run 行锁校验终态与 token，再按小批次提交，遇到新分析认领终止当前 Run 并报告可重试。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scripts\test_backfill_sentiment_sources.py --basetemp .pytest-tmp-source-p1`，确认回填行为缺失失败。（测试与脚本一并加入，未单独保留红灯输出。）
- [x] Step 3：实现分页扫描与报告；不读取原始 provider 响应猜测缺失编号，不重新调用 Provider 或 LLM。完成 change-note 中接口字段、错误原因、原型下钻、生命周期/配置/部署/测试影响。
- [x] Step 4：运行一期所有新增测试、品牌情感/采集/域名分类/写保护回归、迁移验证和总计划发布检查；使用脱敏 fixture 输出标记覆盖/编号命中/未知占比。真实样本统计只在得到数据访问范围后运行，不承诺覆盖率。实际：完整后端回归结果为既有 geo_generate 失败与本次无关，详见交付报告；未执行真实业务库/真实样本回填。
- [x] Step 5：交付可单独验收的一期结果；声明 PostgreSQL 和真实样本检查是否已执行；不自动进入二期生产抓取。PostgreSQL 用例因未配置 `MIGRATION_TEST_DATABASE_URL` 显式 SKIP；真实样本统计未执行。
