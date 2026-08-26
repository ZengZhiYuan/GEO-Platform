# 骨架二级分类 Implementation Plan

> 对应 SPEC：`docs/geo-generate/生成文章工作台/2026-08-20-骨架二级分类/SPEC.md`（已确认）
> 日期：2026-08-20
> 状态：已实施（2026-08-21，Task 1–10 全部完成；回归 `backend/tests/geo_generate` 1096 passed 无基线失败）

## Global Constraints

- 分支：`test`（用户拍板，本主题直接在 test 上开发；原 `dev-feat/fqm-work_multi_dimension_skeleton_analysis` 工作树上的未提交改动——含一级分类切换——随切换带过去）。
- 方法论：行为变更全部 Red-Green TDD；prompt 文案不加断言测试（既定规则），靠回归 + probe 实证。
- 数据/LLM 边界：LLM 调用与抓取不得位于数据库写事务内（沿用现状「LLM 必须在写事务外」模式）；测试用 SQLite + Stub broker + Fake LLM + stub fetcher，不触真实平台。
- 极简与复用：抓取设施、修正重试、`_params_int` 覆盖、台账聚合等一律复用现有实现；不新建平行流程。
- 迁移：revision `geo_generate_0011`，down_revision `geo_monitoring_0046`（0010 已有后继 0045/0046）；结构变更之外，仅对历史 run 做计数口径兼容回填（`url_fetch_succeeded=url_total`、`url_fetch_failed=0`），不改分类/task/guide 业务行；online 升级存在 `pending/running` 骨架 run 时在 DDL 前拒绝；本地跑 alembic 需 `APP_TIMEZONE=UTC`。
- 每个 Task 完成后跑对应专项测试；全部完成后跑 `backend/tests/geo_generate` 全量（既有 9 个基线失败不属本主题：preparation 7 + manual_trigger_api 2；本次实测已无该基线失败）。

## Task 1: 类型常量树形化与 9 个二级 code

**目标**：`article_types.py` 支持两级树，为全流程提供唯一类型事实来源。

**改动**：
- `SkeletonArticleType` 增加 `children: tuple[...]`（默认空元组，frozen dataclass 用 `field(default_factory=tuple)`）。
- 一级 5 类保持既有 code/name；`form_howto` 挂 5 个二级、`form_ranked_list` 挂 2 个、`form_news` 挂 2 个（清单与描述按 SPEC 附录 A）。
- `get_skeleton_article_type` 保持只解析一级；新增 `get_skeleton_article_subtype(parent_code, subtype_code)` 层级解析与 `iter_leaf_types()` 之类遍历辅助（按需，不为推测建 API）。
- 派生平铺集合：二级 code 全集 frozenset，供校验白名单。

**TDD 测试**（`test_article_types.py` 扩展）：
- 目录快照：一级 5 类 + 各 children 结构断言；
- `get_skeleton_article_subtype` 命中 / 挂错一级返回 None / 未知 code 返回 None；
- 二级 code 命名空间与一级无交集。

**验收**：`pytest -q backend/tests/geo_generate/skeleton/test_article_types.py` 通过。

## Task 2: 配置项与 .env.example

**目标**：SPEC §10 两个配置落地，命名沿用 `GEO_GENERATE_SKELETON_*` 惯例。

**改动**（`backend/app/core/config.py`）：
- `GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET: int = Field(default=256000, gt=0)`；
- `GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS: int = Field(default=7, gt=0)`；
- 保留既有 `GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE`（默认 200），语义改为「单批 URL 数上限」，作为 token 预算之外的第二道闸门；
- `.env.example` 同步两个新项（注明默认值与含义）。

**验证**：配置加载单测（若有既有模式则跟随）；`git grep` 确认示例文件同步。

## Task 3: ORM 模型与 Alembic 迁移 0011

**目标**：SPEC §8 五表结构落地。

**改动**（`backend/app/geo_generate/models.py`）：
- run：`+url_fetch_succeeded`、`+url_fetch_failed`（Integer NOT NULL DEFAULT 0）；计数器 ck 改写为 `url_fetch_succeeded + url_fetch_failed <= url_total` 且 `url_classified + url_classification_failed <= url_fetch_succeeded`；
- 分类明细：`+article_subtype_code`（String(64) NULL）、`+content_id`（BigInteger NULL）；fetch_status ck 扩 `'failed'`；fetch_method 注释含 `'cache'`；新增 `ix(project_id, url_hash, classification_prompt_version)`；
- 新建 `SkeletonUrlContent`（表 `geo_skeleton_url_content`）：project_id / url_hash / url / normalized_url / content / content_chars / fetch_method / source_run_id / fetched_at；`uk(project_id, url_hash)`；不加 TTL 清理索引、不做任何删除；
- task：`+article_subtype_code`（String(64) NOT NULL DEFAULT ''）；ck 改写；combo 唯一索引改为四列 `(run_id, normalized_domain, article_type_code, article_subtype_code)`（部分索引条件不变）；
- guide：`+article_type_code`（String(64) NOT NULL）、`+article_subtype_code`（NOT NULL DEFAULT ''）；新增 `ix(run_id, article_type_code, article_subtype_code)`。

**迁移**：`backend/alembic/versions/20260820_0048-geo_generate_0011_geo_skeleton_subtype.py`（revision `geo_generate_0011`）；upgrade/downgrade 完整；新增 fetch 计数列后先按旧链路语义将历史 run 回填为 `url_fetch_succeeded=url_total`、`url_fetch_failed=0`，再替换计数约束；online 升级存在 `pending/running` 骨架 run 时在任何 DDL 前拒绝；旧索引 `uq_geo_skeleton_task_combo_domain_type` 先删后建四列版。

**TDD/验证**：
- `test_skeleton_models.py` 适配：新列默认值、ck 约束正反例、combo 四列唯一（含 `''` 与二级 code 共存不撞）；
- `test_migrations.py`：离线 SQL 验证历史 fetch 计数先回填再替换约束；online `upgrade()` 验证非终态 run 在 DDL 前被拒绝；
- `APP_TIMEZONE=UTC alembic heads` 核对目标 revision；`upgrade geo_monitoring_0046:geo_generate_0011 --sql` 出完整 SQL 并人工核查回填顺序。

## Task 4: 正文缓存仓储

**目标**：`repositories/skeleton.py` 提供缓存读写唯一入口。

**改动**：
- `lookup_fresh_contents(db, *, project_id, url_hashes, ttl_days, now)` → 命中且 `fetched_at + ttl > now` 的行（dict by url_hash）；
- `upsert_content(db, *, project_id, url_hash, url, normalized_url, content, fetch_method, run_id, now)` → 不存在插入、存在覆盖 content/fetch_method/source_run_id/fetched_at；
- `touch_content(db, *, ids | url_hashes, run_id, now)` → 命中续期（更新 fetched_at 与 source_run_id）；
- 均不过滤/设置 `is_deleted`（恒 false），无删除接口。

**TDD 测试**：miss/fresh/expired 三分支；upsert 覆盖语义；touch 续期；多 project 隔离。

## Task 5: 分类 prompt 与两级调用重构（classification.py）

**目标**：SPEC §6.2 落地，version 3。

**改动**：
- prompt 模板重写：system 给两级树（一级 + 缩进的二级，含描述）与层级约束规则；user 输入块为 `[index] + url + title + 抓取正文`（不再含 quoted_text 采样；抓取层 `FETCH_MAX_CHARS` 上限统一为 20000，分类层不再追加截断）；
- schema：`ClassificationItem` 增加 `article_subtype_code: str | None`；
- 校验扩展：一级白名单、二级层级归属（挂错即失败）、无子类一级必须 null、index 覆盖；修正重试一次沿用；
- 动态分批：`plan_classification_batches(items, *, token_budget, max_batch_size)`，逐块 `1.5 × (len(body) + 固定开销)` 累加，超预算封批；单块超预算独占一批（LLM 长度拒绝由重试耗尽后归 None，不强行截断）；
- `CLASSIFICATION_PROMPT_VERSION = 3`；`classify_source_urls` 签名改为接收含正文的分组输入（返回 `dict[url, (type, subtype|None) | None]` 或等价结构）。

**TDD 测试**（`test_skeleton_classification.py` 重构）：
- 校验：二级挂错一级 → 修正重试 → 放弃归 None；无子类一级输出二级 → 校验失败；null 出口合法；
- 分批：预算边界（累加超限封批、单块超预算独占一批）、max_batch_size 闸门；
- 重试/修正/transport 失败语义保持既有用例。
- prompt 文案不断言；version 常量断言为 3。

## Task 6: 分类执行编排改造（classification_execution.py）

**目标**：SPEC §4 阶段 B 全流程：抓取 + 缓存 + 复用绑定 + 计数器 + combo 叶子建组。

**改动**（在 `execute_classification_task` 主流程中插入抓取段，保持「LLM/抓取在写事务外」）：
1. 上下文加载后：查分类复用（现状 `_lookup_reuse`）**与**正文缓存（Task 4）——复用命中 = 两者同时命中（D8），命中行 touch 续期；
2. 未命中 URL 进入抓取段：复用 combo 的 fetcher 装配（UA、并发、DNS/SSRF、httpx/playwright 回退）；成功 → upsert 缓存；失败 → 明细行 `fetch_status='failed'` + `fetch_error`，不进分类；
3. 抓取成功（含缓存命中但分类未命中）的 URL 进入 `classify_source_urls`；
4. `_persist_success` 扩展：明细行写入 `article_subtype_code` / `content_id` / fetch 台账；run 计数器按新口径累计；
5. `_combo_rows` 建组键改 `(domain, article_type_code, coalesce(subtype,''))`，`article_type_name` 取叶子名；
6. classification task 时限评估：抓取搬进后按实测调整 actor time limit（SPEC §13 开放项，实施时定值并记录）。

**TDD 测试**（`test_skeleton_classification_execution.py` 扩展）：
- 复用绑定矩阵三行（双命中免抓免分类 / 仅正文命中用缓存正文分类 / 正文未中必抓必分类）；
- 抓取失败路径：行状态 failed、两类型列 NULL、不进 combo、计数器正确；
- combo 建组：同域名多二级各自成组、null→`''` 归一级粒度组、无子类一级直接成组；
- 全域名抓取失败 → task 成功收尾、combo 数为 0（partial_success 哲学）。

## Task 7: Stage C 卸载抓取、改读缓存（combo_execution.py / combo_types.py / synthesize.py / prompts.py）

**目标**：combo 执行不再抓取，正文来自缓存表；guide 冗余叶子类型。

**改动**：
- `ComboInput` / `ComboUrlInput` 增加 `article_subtype_code`（或叶子整体）与 `content` 装配来源切换：执行时按 `input_snapshot` 的 url_hash 批量读 `SkeletonUrlContent`（**不做 TTL 判定**，D6 闸门只管复用）；
- 删除 combo 内 fetcher 装配、并发抓取、`_RecordingFetcher` 台账采集；台账改为按组合 URL 聚合明细行（fetch_total/succeeded/method_counts）；
- 缓存行缺失兜底：该 URL 不参与合成；全缺 → combo failed（新错误码，命名实施时定并回填 SPEC §13）；
- guide 落库写入冗余 `article_type_code` / `article_subtype_code`（从 task 推导，run_id 冗余同模式）；
- combo 时限下调：实施时按「纯合成」实测定值（SPEC §13）；
- `synthesize.py` / `prompts.py` 仅输入装配来源切换，prompt 契约与版本不动。

**TDD 测试**（`test_skeleton_combo_execution.py` 等适配）：
- 合成输入来自缓存行（正文/body_chars 一致）；
- 缺失单行剔除、全缺 failed；
- guide 冗余列与 task 一致；
- 台账聚合口径（含 `cache` 方法计数）。

## Task 8: 发布候选按叶子类型取最优（publication_candidates.py）

**目标**：分组键从 `task.article_type_code` 改为 guide 的 `(article_type_code, article_subtype_code)`。

**改动**：`type_best` 键改为叶子二元组；输出 `article_types` 列表带叶子 code 与名称（schema 透传，契约字段名不变、值变细——影响排查确认前端/文档是否消费该列表）。

**TDD 测试**：同一信源下两个二级各自产出最优候选；一级粒度组（`''`）正常出候选。

## Task 9: 既有测试适配与全量回归

**目标**：存量 skeleton 测试与新结构对齐，无回归。

**改动**：
- `tests/geo_generate/skeleton/conftest.py`：combo fixture 增加 `article_subtype_code`（默认 `''`）；分类明细 fixture 增加新列；
- `test_skeleton_repository.py` / `test_skeleton_reconciliation.py` / `test_skeleton_task_dispatch.py` 等适配新约束与建组键；
- `test_skeleton_models.py` 已在 Task 3 覆盖；
- 非 skeleton 域引用 `article_type_code` 的 fixture（`tests/geo_generate/conftest.py` 等）原则上不受叶子语义影响，跑回归确认。

**验收**：`pytest -q backend/tests/geo_generate` 全量，失败数不超过既有 9 个基线。

## Task 10: 实证、文档与收尾

**改动**：
- probe 实证：复用 `skeleton_pipeline_probe.py --stage ABC` 模式跑真实域名，人工核对二级准确率（重点：单日/多日、区域/主题榜单），结论记录到 SPEC §13；
- `docs/geo-generate/FEATURE_CHANGES.md` 新增本主题变更条目（摘要/影响范围/验证方式）；
- SPEC 状态改「已实施」，§13 开放项回填（两个时限值、缓存缺失错误码、二级描述逐字稿）；
- README / `.env.example` 检查同步；监测侧文档不涉及；
- `codegraph status → sync → status`。

**验收**：文档局部检查（目录命名、SPEC/PLAN 齐全、引用有效）；`git diff --check`；全量回归结果如实汇报。

## Self-Review 结果

（PLAN 定稿前自查：覆盖 SPEC §1–§10 全部决策点 D1–D11；任务依赖序 1→2→3→{4,5}→6→7→8→9→10；每个 Task 可独立验证；无未分配的 SPEC 条目。）
