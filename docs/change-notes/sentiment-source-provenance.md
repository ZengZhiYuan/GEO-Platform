# 评价词引用溯源（第一期）

> 本文记录一期初始契约。现行行为见[兼容空租户项目](sentiment-source-null-tenant.md)和[匹配原回答引用](sentiment-source-answer-context.md)。

日期：2026-10-31
分支：`dev-feat/zzy-evaluation_word_citation_traceability`
范围：监测域；只新增评价词证据与回答引用的确定性关联，不抓取文章、不调用 LLM、不修改前端。

## 1. 交付摘要

- 新增迁移 `geo_monitoring_0065`（`20261031_0068-geo_monitoring_0065_sentiment_sources.py`，父版本 `geo_generate_0014`）。
- `geo_observation_citation` 新增可空 `provider_index`、`citation_no_source`；采集期在避重前保存原始正整数编号与来源，并贯穿分类、Run 级引用预加载与引用重建。
- `geo_brand_sentiment_phrase` 新增可空 `citation_resolution_json`；`NULL` 表示未处理，只保存状态、输入/引用集合指纹、规则版本、问题编号及原因，不保存 URL 或关联 ID 列表。
- 新增 `geo_brand_sentiment_phrase_citation`：当前有效的 `phrase_id → citation_id` 关联，唯一 `(phrase_id, citation_id)`，索引 `citation_id`、`(project_id, observation_id)`、`phrase_id`；无物理外键，12 位事实 ID 与非空 `tenant_id/project_id`。
- 新增 `SENTIMENT_SOURCE_ENABLED`（默认 `false`）及历史回填脚本 `backend/scripts/backfill_sentiment_sources.py`。

## 2. 接口契约变化

### 2.1 原下钻接口（加法扩展，开关开启时）

`GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/answers`
（兼容前缀 `/api/v1/geo-monitoring/...`）

开关 `SENTIMENT_SOURCE_ENABLED=true` 时，`items[]` 增加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `phrase_id` | integer | 本条评价词事实 ID |
| `citation_resolution` | object/null | 解析元数据；`null` 表示未处理 |
| `source_citations[]` | array | 本评价词已确认的直接引用：`citation_id`、`citation_no`、`title`、`url`、`domain`、`match_method` |

原有字段、分页（`items/total/page/page_size/data_scope`）与 `confidence` 语义不变。开关关闭时不返回上述新字段，响应与一期前一致。

### 2.2 新增来源列表

`GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/sources`

- 筛选复用原下钻：`project_id`（必填）、`run_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`、`prompt_type`、`sentiment`、`keyword`、`page`、`page_size`；
- `items[]`：`url_key_version`、`url_key_hash`、`normalized_url`、`title`、`domain`、`answer_count`、`phrase_count`；
- 按 `answer_count desc`、规范化 URL 升序排序；`total` 为去重来源总数，分页在服务端确定性切片；
- `title` 取范围内最近一条非空引用标题（`Observation.collected_at` 降序，时间相同按引用 ID 降序）；
- 来源统计只使用当前确认关联：未处理、失败、歧义、参考资料与非直接引用不进入 `answer_count`/`phrase_count`。

### 2.3 新增来源与解析覆盖摘要

`GET /api/geo-monitoring/brand-sentiment/phrases/{normalized_phrase}/sources/summary`

| 字段 | 说明 |
| --- | --- |
| `phrase_count` | 范围内去重评价词事实数 |
| `resolved_phrase_count` / `partial_phrase_count` / `no_marker_phrase_count` / `unresolved_phrase_count` / `ambiguous_phrase_count` / `failed_phrase_count` / `not_processed_phrase_count` | 各解析状态去重短语数；`not_processed` 为 `citation_resolution_json IS NULL` |
| `source_phrase_count` | 至少有一个确认直接来源的去重短语数（覆盖率分子） |
| `source_article_count` | 去重 URL 匹配键数 |
| `answer_count` | 去重 Observation ID 数 |
| `coverage_rate` | `source_phrase_count / phrase_count` 的 decimal 字符串；分母为 0 时为 `null` |

### 2.4 开关、错误与权限

- 开关关闭：两个新增路由返回 `HTTP 200 + code=40400`（与作品引用追踪开关一致）；原下钻保持兼容。
- 项目缺少租户范围：新增路由返回 `HTTP 409 + code=40970`，`data.reason=tenant_scope_missing`。后台写路径跳过新能力并在解析元数据保留同原因，不自动造租户、不修改项目。
- 跨租户/不存在项目沿用 `40400` 隐藏存在性；来源接口不提供任意 URL 输入。
- GET 不触发解析、回填或任何写入。

## 3. 解析与统计口径

### 3.1 标记与编号

- 只确认 `evidence_text` 内完整 ASCII `[citation:正整数]`；`[citation:0]`、负数、前导零、空格、残缺标记不确认。
- `[reference:N]` 记录 `reference_marker_unverified`，暂不进入直接来源统计。
- 只按同一回答的可信原始编号匹配：模力指数使用 `provider_index`，适配器显式编号使用 `adapter_index`；`generated`（位置回退/避重递增）与旧行 `NULL` 一律 `numbering_unverified`。
- 同一上游编号指向多个 URL：`ambiguous_citation_no`，不任意选择来源。
- 同一引用重复标记合并为一个关联，`marker_occurrences_json` 保留全部 `evidence_text` 字符区间（Python Unicode、左闭右开）。
- 不扩展到证据外句尾标记，不把回答全部参考资料归给关键词，不要求归一化关键词是证据精确子串。

### 3.2 状态

| 状态 | 含义 |
| --- | --- |
| `no_marker` | 证据内没有合法引用/参考标记 |
| `resolved` | 全部合法 citation 标记均唯一确认 |
| `partial` | 至少一个确认匹配，同时存在其它问题 |
| `ambiguous` | 存在合法 citation 标记，但全部为同号多 URL 歧义 |
| `unresolved` | 有标记但无确认匹配（未知/不可信编号、缺 URL、仅参考资料、证据不在回答等） |
| `failed` | 解析/关联写入内部异常，已隔离；只保留脱敏异常类名 |

原因码：`evidence_empty`、`evidence_not_in_answer`、`invalid_marker`、`reference_marker_unverified`、`citation_no_unknown`、`numbering_unverified`、`ambiguous_citation_no`、`citation_reference_only`、`citation_url_missing`、`citation_url_invalid`、`resolver_error`、`tenant_scope_missing`。

## 4. 写入、失效与并发

- 评价词成功保存、短语整体替换后，在同一受 execution token 保护的短事务内重建当前关联；失败仅写 `failed` 元数据。
- 评价词整体替换、引用 ID 整体替换、品牌事实整体替换都会先删除当前关联并清空受影响解析元数据，不保留悬挂关联。
- `AnalysisExecutionFenced` 始终向外抛出；失去 token 后不写失败元数据，旧执行不能覆盖新代次结果。
- 不改变评价词方向、`sentiment_label`、既有数值指标、Run 完成门禁或平台失败隔离。
- 关联双方由同一 Observation 加载，项目/租户取自该 Observation 所属项目的 `tenant_id`。

## 5. 历史回填

```powershell
# dry-run（默认）
backend\.venv\Scripts\python.exe backend/scripts/backfill_sentiment_sources.py --project-id 1

# 限定 Run 并实际写入
backend\.venv\Scripts\python.exe backend/scripts/backfill_sentiment_sources.py --project-id 1 --run-id 100 --apply
```

- `--batch-size` 默认 200、最大 1000；`--after-id` 为已完成的 Run ID 游标，断点续跑从下一个 Run 开始；同一 Run 重跑幂等（先删当前关联再重建）。
- 跳过已删除或分析运行中的 Run，并输出 `skipped_items[].reason`；遇到新分析认领/execution token 变化立即停止当前 Run，输出 `retryable=true` 与 `stop_reason`。
- 不读取原始 Provider 响应猜测历史编号，不调用 Provider/LLM；报告只输出计数、状态/原因分布与游标，不输出回答正文、URL 或凭证。
- 生产执行 `--apply` 前必须备份数据库，并在隔离环境先完成 dry-run 与样本核对；本次实施未对真实业务库执行回填或迁移。

## 6. 生命周期、配置与部署影响

- `.env.example` 新增 `SENTIMENT_SOURCE_ENABLED=false`；生产默认保持关闭，完成迁移、回填 dry-run、PostgreSQL 并发验证与样本验收后再显式开启。
- 关闭时不需要新增 Worker、队列、OSS 或出网能力；本特性全部为本地确定性计算。
- 应用回滚关闭开关并重启 API/worker/scheduler 即可停止新写入；迁移 `geo_monitoring_0065` 为可重建事实，按项目约定不自动 downgrade，回滚前备份数据库。
- 分析生命周期、README 配置表、来源文章前端对接文档已同步；监测侧总文档与 `_integration-log.md` 留待 `test`/指定集成分支按已合入事实同步。

## 7. 测试与验证

新增/扩展：

- `backend/tests/geo_monitoring/test_sentiment_source_resolver.py`：重复标记、非法/残缺标记、参考标记、未知/不可信编号、同号多 URL、缺/非法 URL、仅参考资料、部分命中、证据截断、emoji 坐标、指纹稳定。
- `backend/tests/geo_monitoring/test_sentiment_source_persistence.py`：成功/空短语/失败路径、引用/品牌事实替换失效、普通解析异常隔离、fenced 不写失败元数据、旧 token 禁止发布、缺租户跳过、开关关闭不写入。
- `backend/tests/geo_monitoring/test_sentiment_source_api.py`：范围复用、跨平台/情感筛选、同 URL 多回答去重、同 URL 多短语计数、空范围 `coverage_rate=null`、开关关闭兼容、越权 404、GET 零写入、混合状态覆盖率和分页 SELECT 上界。
- `backend/tests/geo_monitoring/test_sentiment_source_migration.py`：0065 空库/旧行可空/唯一约束/索引/模型注册/downgrade 拒绝。
- `backend/tests/geo_monitoring/test_sentiment_source_postgres.py`：仅 `MIGRATION_TEST_DATABASE_URL` 显式配置时运行；未配置时 SKIP。覆盖 stale token 不能发布、不能关联已删除引用。
- `backend/tests/scripts/test_backfill_sentiment_sources.py`：dry-run 零写入、`--apply` 幂等、运行中/已删除 Run 跳过、未知编号不提升、跨项目拒绝、游标、批大小、fenced 可重试。
- 扩展 `test_molizhishu_collection.py`、`test_fact_normalization.py`、`test_expand_schema_compatibility.py`、`test_migration_baseline.py`。

一期新增测试最终为 59 passed、2 skipped（PostgreSQL，未配置 `MIGRATION_TEST_DATABASE_URL`）。完整后端回归为 5371 passed、41 skipped、14 failed；14 个失败均位于本次未修改的 `backend/tests/geo_generate/` 与既有骨架 `.env.example` 值断言，与本期改动文件无关。`alembic heads` 为单 head `geo_monitoring_0065`；`upgrade geo_generate_0014:geo_monitoring_0065 --sql` 通过；全链 `upgrade head --sql` 在既有 `geo_monitoring_0058` 的离线限制处失败，非本次迁移引入。未配置 PostgreSQL 测试库时该文件为 SKIP，不把 SKIP 记为通过。
