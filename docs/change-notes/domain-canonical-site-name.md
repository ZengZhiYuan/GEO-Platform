# 信源站点名规范化：域名级规范展示名（canonical_site_name）

## 变更摘要

同一 domain 被不同 provider 返回不同 `siteName` 时，`GET /api/geo-monitoring/projects/{project_id}/source-analysis` 的 `sites.items` 会按原始名称拆成多条站点记录，站点数与引用率被摊薄。本次为每个 domain 引入稳定的**规范站点展示名**：分析阶段的域名分类流程按同域名 `site_name` 样本自动归一化并写入 `geo_domain_source_type.canonical_site_name`，source-analysis 读路径优先使用该名称聚合与输出。

`geo_observation_citation.site_name` 保持 provider 原始事实不变，不反写、不覆盖，仍用于审计、回溯与将来重新归一化。

## 归一化决策规则

- **样本来源：** 复用分析阶段已收集的同域名 `site_name` 样本（`_DomainSample.site_names`）。样本在采集时已按既有口径处理：空白名称不进入样本，非空名称 `trim` 后截断到既有上限 80 字符（`_MAX_SITE_NAME_CHARS`）。
- **选名规则：** 取出现次数最高的名称；**票数并列时取名称字典序最小**（`min(counter.items(), key=(-count, name))`）。并列 tie-break 必须确定性：SQL 聚合无 `ORDER BY`、跨方言行序不同、分类结果重试持久化都不得让规范名在运行间抖动，因此不采用「先出现者优先」。
- **写入时机：** `classify_run_source_types` → `persist_classified_run_write` 的短写事务内，在缓存 upsert 之后、同一事务单条 `UPDATE ... CASE` 批量写入（按 domain 一次往返，不用逐域名更新）。只更新已存在的缓存行；LLM 降级域名不写缓存，也不写规范名。
- **人工优先：** 来源为 `manual` 的行永不被自动归一化覆盖。规范名与来源列必须成对（数据库 `check` 约束 `ck_geo_domain_source_type_canonical_site_name`），人工配置必须显式写 `canonical_site_name_source='manual'`，漏写来源会直接报错而不是被静默覆盖。
- **覆盖范围：** `geo_domain_source_type.domain` 全局唯一，因此本次只提供**公共站点级**统一名称，不实现项目 / 租户级自定义名称，也不新增平行缓存表或第二套归一化流程。

## 读路径与优先级

`source-analysis` 站点展示名优先级（`_load_agg_rows_from_observation_citations`）：

1. `geo_domain_source_type.canonical_site_name`（trim 后非空）
2. 原始 `geo_observation_citation.site_name`（trim 后非空）
3. 规范化 domain

最终解析出的名称即站点聚合键，同一 domain 的不同 provider `siteName` 不再拆行。

- 规范化名称按当前结果涉及的 domain **一次批量加载**（单次 `SELECT`，非逐域名查询，禁止 N+1）；GET 读路径只读不写，不在请求中生成或回填规范名。
- `kpi.citation_count` / `citation_rate` / `source_type` / `source_type_label` / `platform_values` 计算口径不变；`kpi.site_count` 仍按 distinct 规范化 domain 计数（与本次改动前一致，不随拆行变化）。
- 筛选、分页、导出与 `metric` 行为不变。`keyword` 仍按「域名 + 名称」匹配；`kpi.article_count` 继续使用原始 `site_name` 与规范化 domain 匹配，未纳入 canonical 名称（保持既有指标口径不变）。
- 下游消费者自动受益：source-analysis 导出（`export`）、首页总览预览（`include_platform_values=False`）、`worker` 分析缓存预热 Actor（复用同一 builder）均为同一实现。

## 接口影响

- 无新增 / 删除接口，无请求字段变化，响应结构不变。
- `GET /projects/{project_id}/source-analysis` 的 `sites.items[].source_name` 取值**可能变化**：设置规范名后由原始 provider 名称变为规范名；同一 domain 的多条记录合并为一条，`link_count` / `citation_rate` / `display_value` 随之合并（`sites.total` 可能减少）。未设置规范名的 domain 行为与改动前完全一致。
- 同域的 `source-urls`、`type-trends` 不变：前者按 domain 下钻，后者按信源类型聚合，均不含站点名维度。
- `GET /projects/{project_id}/dashboard/overview` 的站点预览复用同一 builder，展示名随之统一。

## 兼容性与迁移影响

- 新增 Alembic 迁移 `geo_monitoring_0063`（`down_revision = geo_monitoring_0062`）：`geo_domain_source_type` 新增三个**可空**列 `canonical_site_name` / `canonical_site_name_source` / `canonical_site_name_updated_at`，并新增一致性 `check` 约束。
- **不 backfill 历史数据**：既有行保持 `NULL`，读路径按回退链继续工作，历史 Run 不需要重算。升级期间不需要停写分析任务；`ADD COLUMN` + `ADD CONSTRAINT`（既有行全部为 `NULL`，约束立即通过）为轻量 DDL，无长表重写。
- 应用回滚到旧版本时新列被忽略，默认不 downgrade 数据库；`downgrade` 只删除这三列与约束，不动其他数据。
- `geo_observation_citation` 表结构与事实数据完全不变。
- 数据补齐方式：可由后续 Run 的分析流程自动归一化；运维也可直接 `UPDATE geo_domain_source_type SET canonical_site_name='…', canonical_site_name_source='manual' WHERE domain='…'`（漏写来源会被约束拒绝）。

## 已知边界

- 规范名只在分析写流程中更新。开启 `ANALYTICS_CACHE_ENABLED` 时，默认窗口的 source-analysis 响应由 Redis 缓存承担（键含 Run 数据与 scope 指纹），手工修改规范名后需等 TTL（最长 7 天）或走既有 `invalidate_project_scope_cache` 失效，与既有事实级变更口径一致。
- provider 若返回同名但语义不同的站点（例如泛域名聚合页），规范化只统一名称、不改变 domain 维度。

## 文档影响

- 已同步 `docs/geo-monitor/采集任务生命周期说明.md` 的 `geo_domain_source_type` 概念行（新增规范站点名说明）。
- 不修改监测侧总文档 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，由集成阶段统一同步；README 的 Alembic head 行仍停留在 `geo_monitoring_0059`（0060～0062 亦未更新），一并留给集成阶段。
- 无环境变量、配置、Docker 或部署流程变化。

## 自动化测试

新增 / 新增断言（Red-Green：先证明失败，再最小实现）：

- `backend/tests/geo_monitoring/test_source_analysis_api.py`
  - `test_source_analysis_merges_same_domain_site_names_via_canonical`：同 domain 两个不同原始 `site_name`，未设规范名时拆 2 行；设置规范名后只返回 1 行且 `source_name` 为规范名、`link_count=2`。
  - `test_source_analysis_falls_back_to_raw_site_name_without_canonical`：无规范名（含显式 `NULL`）继续使用原始 `site_name`。
  - `test_source_analysis_falls_back_to_domain_when_site_name_blank`：原始名称为空 / 空白且无规范名时回退为规范化 domain；人工写入的空白规范名同样不进入输出。
  - `test_source_analysis_loads_canonical_names_in_single_query`：5 个 domain 时 `geo_domain_source_type` 仅 1 条 `SELECT`，且 GET 读路径无任何写语句（无 N+1、无请求内写库）。
- `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`
  - `test_classify_writes_most_frequent_site_name_as_canonical`：最高频名称写入规范名，来源为 `provider`，更新时间非空。
  - `test_classify_canonical_site_name_tie_break_is_order_independent`：并列时两个相反出现顺序的域名都得到字典序最小名称（确定性 tie-break）。
  - `test_classify_never_overwrites_manual_canonical_site_name`：缓存版本过期触发重新分类（`source_type` / `classification_source` 仍更新）时，人工规范名与来源保持 `manual` 不变。
  - `test_classify_ignores_blank_site_names_for_canonical`：全为空白 `site_name` 的域名保持三个新列均为 `NULL`。
  - `test_classify_clips_canonical_site_name_to_existing_limit`：规范名沿用既有 `site_name` 上限（trim + 截断 80 字符）。
  - `test_canonical_site_name_requires_declared_source`：规范名与来源不成对时数据库约束直接拒绝。
- `backend/tests/test_migration_baseline.py`：登记 `0063` 到迁移清单，head 断言更新为 `geo_monitoring_0063`，并新增 0063 结构与约束断言。

实际结果：

- `pytest -q backend/tests/geo_monitoring`：2654 passed, 26 skipped。
- `pytest -q backend/tests/worker backend/tests/geo_generate`：1179 passed。
- `pytest -q backend/tests/test_migration_baseline.py`：26 passed。
- `alembic -c backend/alembic.ini heads` → `geo_monitoring_0063 (head)`。
- `alembic -c backend/alembic.ini upgrade geo_monitoring_0062:geo_monitoring_0063 --sql` 输出 3 条 `ADD COLUMN` + 1 条 `ADD CONSTRAINT` + 版本号更新；`downgrade ... --sql` 反序删除。全链 `upgrade head --sql` 在 `geo_monitoring_0058` 处按既定守卫报「offline --sql 不支持」（该 revision 主动要求联机执行，与本次改动无关）。
