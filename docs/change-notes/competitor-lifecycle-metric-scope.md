# 竞品生命周期与指标作用域解耦

> 日期：2026-08-27
>
> 关联设计：`docs/superpowers/specs/2026-08-27-competitor-lifecycle-metric-scope-design.md`
>
> 影响域：监测设置、Run 冻结、Observation Scope、Metric Engine、综合排名、竞品分析 / Dashboard / 趋势 / 报告、analytics 缓存、数据库结构

## 1. 概述

将竞品配置从 Prompt 定义版本与 Run 品牌范围版本中解耦为三条独立版本轴：

1. **Prompt 定义轴**：`geo_prompt_set.definition_fingerprint`（平台 / 目标品牌定义 / 核心词 / 问题有序元组），明确排除全部竞品字段；
2. **目标品牌兼容轴**：`geo_monitor_project.target_scope_version` → Run 冻结 `geo_monitor_run.target_scope_version`，仅目标品牌匹配语义变化时更新；
3. **竞品代次轴**：`geo_brand.activation_generation` 与 `geo_run_brand_scope.activation_generation_snapshot`；Run 冻结完整别名快照 `match_aliases_snapshot`（schema v1）。

同时：所有竞品指标按品牌专属 Run 集独立计算分母；SOV 改为提及率归一化；无本代样本的 active 竞品保留行返回 `null`；项目草稿与 PromptSet 草稿 / 写接口物理删除；analytics 缓存 namespace `v2 → v3`；周期报告快照升级 schema v3。

## 2. Monitor Setup 契约变化

### 2.1 `PUT /projects/{project_id}/monitor-setup`

- **删除请求字段 `activate_prompt_set`**：发送该字段返回 `422`（参数校验失败，HTTP 200 + `code=422`，与项目统一错误包装一致）；保存成功即配置完整生效，不存在"先存草稿后发布"。
- **`competitors[]` 新增可选正整数 `id`**：表达"保存后应处于 active 的竞品集合"完整状态迁移：

| 传入方式 | 保存前记录 | 保存后结果 | 代次 |
| --- | --- | --- | --- |
| 传 `id` | active competitor | 按 ID 更新并保持 active | 不变 |
| 传 `id` | disabled competitor | 重新启用 | +1 |
| 传 `id` | 软删 competitor | 恢复并启用 | +1 |
| 不传 `id` | 同名 active competitor | 复用记录并更新别名 | 不变 |
| 不传 `id` | 同名 disabled/软删 competitor | 恢复并启用 | +1 |
| 不传 `id` | 项目内无同名记录 | 创建 active competitor | 1 |
| 不传 `id` | 同名 target/candidate/kb_competitor（含软删） | 拒绝整个请求（40012） | 不变 |
| 未出现 | active competitor | 软删除 | 不变 |
| 未出现 | disabled competitor | 保持 disabled，不软删、不递增 | 不变 |

- 改名必须通过 `id` 表达；不传 `id` 的同名匹配不承担改名推断。
- 校验失败（跨项目 ID、非 competitor ID、重复 ID / 规范化重复名称、ID 与名称指向同一 Brand、改名冲突）拒绝整个请求并回滚。
- 竞品增删改、别名变更、启停**不再滚动 PromptSet 版本**（不进入 `definition_fingerprint`）；Prompt、平台、目标品牌、核心词变化仍直接创建并激活新版本。
- 空 `ai_questions` 且定义未变化时复用当前 active 问题；定义已变化却未提交问题列表时拒绝（40022）。

### 2.2 `GET /projects/{project_id}/monitor-setup`

- **删除响应字段 `draft_prompt_set_id`**；
- 保留 `active_prompt_set_id`；
- `competitors` 只返回 **active、未删除**竞品并携带 `id`（GET 结果可直接回写 PUT）；disabled 竞品继续通过 Brand 管理只读接口查询。

### 2.3 已删除路由（404/405）

- 项目草稿：`POST/PUT /project-drafts`、`PUT/GET /project-drafts/current`、`PUT/GET /project-drafts/{draft_id}`；
- Prompt 写接口：`POST /projects/{id}/prompt-sets`、`PUT/DELETE /prompt-sets/{id}`、`POST /prompt-sets/{id}/activate`、`POST /prompt-sets/{id}/prompts`、`PUT/DELETE /prompts/{id}`。

共享路径的未注册方法返回 `405`（如 `POST /projects/{id}/prompt-sets`，该路径仍保留 GET）；独立路径返回 `404`。PromptSet / Prompt 的 GET 列表与详情继续可用；PromptSet `status` 查询参数只接受 `active` / `archived`（`draft` 返回 `422`）。

### 2.4 一步创建项目

`POST /projects:setup`：monitor-setup 不再包含 `activate_prompt_set`；有有效问题时直接创建 active PromptSet；`run_after_create=true` 只校验问题非空与运行时 / 平台前置；错误码 `40055`（需要激活问题集）分支已删除不可达。

## 3. 竞品指标口径

### 3.1 品牌专属分母

- 每个品牌行新增 `eligible_answer_count`（integer）与 `data_status`（`unavailable | incomplete | complete`）：
  - 目标品牌使用公共 cohort 全部符合条件自然样本；
  - 当前 active 竞品使用公共 cohort 与 `(brand_id, 当前 activation_generation)` RunBrandScope 的交集；
  - 行级 `valid_answer_count` 保留，表示目标品牌 / 公共范围口径。
- 按平台 / Prompt / 时间分组时每个分组**重新计算** `eligible_answer_count`，不复用全局分母，也不对已算比率求平均。
- 无最低样本阈值；`eligible_answer_count=0` 时保留品牌行、所有比率 / 平均排名 / 综合排名为 `null`、`data_status=unavailable`（`null` 表示无分母，`0.0000` 表示有分母但分子为 0）。
- `data_status`：无分母 `unavailable`；有分母但公共范围或分析事实存在缺口 `incomplete`；否则 `complete`。Dashboard、竞品分析、趋势、报告同源使用。

### 3.2 SOV 新公式

`share_of_voice = mention_rate_i / Σ mention_rate_j`（j 只遍历目标品牌 + 当前 active 竞品中 `N_j>0` 的品牌；全部为 0 时返回 `null`）。

数值示例（提及率 50% / 80% / 20%，即 15/30、8/10、1/5）：

| 品牌 | 旧口径（提及次数归一） | 新口径（提及率归一） |
| --- | --- | --- |
| 目标品牌 | 62.50% | **33.33%** |
| 竞品 A | 33.33% | **53.33%** |
| 竞品 B | 4.17% | **13.33%** |

两者不可混用。Provider-only、disabled、已删除与旧代次品牌不进入 SOV 分母。

### 3.3 排序

- 比率类：非空降序、`null` 置后、并列 `brand_id` 升序（`mention_count` 不再作为并列条件）；
- 平均排名与综合排名：非空升序、`null` 置后、并列 `brand_id` 升序。

### 3.4 综合排名

- 模力指数（molizhishu）保留全 Provider 品牌池占位：旧代次竞品事实作为 provider 观察事实保留在全池，但不并入当前竞品分数；`scope=followed` 只过滤展示、不重编号。
- 官方采集排名池只含目标品牌 + 当前 active 竞品；`N_i=0` 品牌不参与排位、综合排名 `null`。

### 3.5 指标版本

- `CALCULATION_VERSION` 3 → **4**；11 个竞品指标定义 `metric_version` 1 → **2**：`mention_rate`、`top1_rate`、`top3_rate`、`top10_rate`、`average_rank`、`rank_coverage_rate`、`rank_score`、`share_of_voice`、`brand_mention_total_count`、`brand_text_occurrence_count`、`comprehensive_rank`（常量 `COMPETITOR_METRIC_CODES`）；其他指标版本不变。
- `metric_definition_fingerprint` 由 `CALCULATION_VERSION` + 上述 11 个定义生成，进入 scope 元数据、缓存键与报告快照。
- **Run 冻结的 `metric_version`（`CURRENT_METRIC_VERSION=1`）不变**：递增会切断上线前后兼容 Run cohort。已持久化 `calculation_version<4` 的派生指标不得用于新口径竞品展示，必须从 Observation / ObservationBrand 事实重新聚合。

## 4. Run 冻结与历史边界

- 手工与调度 Run 创建共用 `lock_project_configuration` 项目行锁；Run 只能看到配置变更前或变更后的完整状态。
- RunBrandScope 冻结：配置品牌 ID、身份 ID、角色、生效代次（目标固定 1）、当时展示名、完整别名快照（schema v1：标准名固定 `contains` + 空上下文 + `is_ambiguous=false`；配置别名完整复制 `match_mode` / `context_keywords` / `is_ambiguous`，后者仅审计）。
- 竞品改名保持 `brand_id` 与代次不变，通过 `configured:{brand_id}` 稳定指标键连续聚合；展示历史事实使用各 Run 冻结名称。
- 品牌事实归一化只读 `match_aliases_snapshot`；不再用累计 `BrandIdentityAlias` 判断配置品牌当前范围（provider-only 身份仍可沿用其既有身份事实）。
- 上线前旧 Run（`match_aliases_snapshot=null`）：既有 ObservationBrand 只读、不触发品牌事实重建；新事实 schema Run 缺少必须快照时抛确定性完整性错误。
- 公共 cohort 门禁以 `target_scope_version` 取代 `brand_scope_version`（`data_scope` 输出字段同步更名）；竞品变化不再产生 `excluded_incompatible_run_count`。

## 5. 周期报告 schema v3

- `GeoReport.data_scope_snapshot` 升级 `scope_schema_version=3`，新增 `metric_definition_fingerprint` 与 `brand_comparison_scope`（`target` / `competitors[]` 成员各含 `brand_id`、`activation_generation`、`display_name`、`brand_role`，及整体 `fingerprint`）。
- 同一报告记录重试严格复用建档时冻结的品牌集合；v3 快照缺失 / 非法品牌范围时按 40923 安全失败，不查实时配置补齐。
- `force_regenerate=true`：子版本继承来源冻结的 Run / Prompt / 平台 / 周期与比较元数据，按再生时点重新冻结当前品牌集合写入自己的 v3 字段并创建下一代 `generation_no`；legacy schema v2 来源允许生成 v3 子版本，但不回填 / 改写 v2 父记录。

## 6. 缓存 namespace 切换（v2 → v3）

- `_CACHE_KEY_PREFIX`：`geo:analytics:v2` → **`geo:analytics:v3`**；旧 namespace 键不再可命中，新值由新口径查询回填。
- 缓存键包含公共 cohort 双指纹、`scope.scope_meta_fingerprint`（含品牌比较范围指纹与指标定义指纹）与规范化查询参数。
- 所有配置写入口（monitor-setup、直接 Brand / BrandAlias / 目标品牌 / Prompt 定义）在事务提交后失效项目当前 namespace 缓存。

### 6.1 发布前探针（旧版本预热）

1. 在旧版本上选择专用测试项目、一个非写入分析接口与固定查询参数；
2. 连续请求至旧 namespace 键已写入；记录精确旧缓存键、响应载荷 SHA-256 与剩余 TTL；
3. 再执行一次相同查询，确认载荷不变且 TTL 未被重置（证明真实命中而非再次回源）；
4. 探针只允许检查 / 清理该精确键，禁止对生产 Redis 全库扫描。

### 6.2 上线后 smoke（新版本验证）

1. 首次请求前用新版本键生成器定位精确新键，确认新键不存在、旧键仍存在；
2. 执行一次完全相同的查询：新键从不存在变为已写入、响应使用新指标口径、旧键内容与 TTL 未被刷新；
3. 记录新载荷 SHA-256 与 TTL，执行第二次相同查询：载荷不变、新键 TTL 未重置（证明命中新 namespace）；
4. 逐字段对比 `eligible_answer_count`、指标值、品牌排序、`data_status` 与 `null`，不得只检查 HTTP 成功；
5. 稳定观察期结束后仅清理探针精确键；旧 namespace 整体清理由独立、可回滚的异步运维步骤处理。

## 7. 数据库迁移（geo_monitoring_0056）

> 迁移链说明：本迁移原为 `geo_monitoring_0052`；同步 `test` 分支（统一调度表链
> 0052-0055）后 revision 撞号，顺延为 `geo_monitoring_0056`（down_revision
> `geo_monitoring_0055`）。迁移内容不变。

- 新增列：`geo_prompt_set.definition_fingerprint`、`geo_monitor_project.target_scope_version`、`geo_monitor_run.target_scope_version`、`geo_brand.activation_generation`（>=1，回填 1）、`geo_run_brand_scope.activation_generation_snapshot` / `match_aliases_snapshot`（配置品牌回填 1；上线前快照保持 NULL）。
- 历史 Run `target_scope_version` 回填 `legacy:<原 brand_scope_version>`（空值 `legacy:missing:<run_id>`）；项目 token 仅在最新合格 active Run 的目标身份 / 名称一致且目标品牌与全部别名（含未启用 / 软删）审计时间都不晚于该 Run 时继承 legacy token，否则生成新 token（宁可保守切断）。回填不查询 `BrandIdentityAlias`。
- active PromptSet 按当前有效配置回填定义指纹（迁移内固定 canonical encoder，与运行时纯函数同口径，parity 由测试锁定）。
- precheck：存在 Run 引用 draft PromptSet 时迁移中止。
- 收缩：删除 draft PromptSet 及其 Prompt、物理删除 `geo_project_draft`、删除 `schema_fingerprint` / `brand_scope_version`、PromptSet status 约束收缩为 active/archived、新增 `ix_geo_run_brand_scope_brand_generation_run` 复合索引。
- **不可自动 downgrade**：回滚必须恢复发布前备份并部署对应旧版本应用。

## 8. 前端协调项

- 删除草稿 API、草稿页面、`activate_prompt_set` 与 `draft_prompt_set_id` 的全部调用；
- Monitor Setup 保存已有竞品时必须回传 `competitors[].id`（GET 结果可直接回写）；
- 正确展示每行 `eligible_answer_count` 与 `null` 指标（无分母不是 0）；
- `data_scope.brand_scope_version` 改读 `target_scope_version`。

本仓库 `frontend/` 当前无相关调用，不能作为真实管理端已适配的证据；发布工单须记录实际管理端仓库与已部署 commit。

## 9. 发布流程摘要

1. 备份数据库与报告目录；受控导出 `geo_project_draft` 行数、draft PromptSet 与其 Prompt 行数（含文件路径 / SHA-256 / 保留期限，不进入仓库）；
2. 发布升级公告：未激活草稿将删除，恢复只能使用受控导出人工处理；
3. 停止调度、Worker 与手工 Run 创建，等待或按流程终止在途 Run；检查无 Run 引用 draft PromptSet（0056 precheck 兜底）；
4. 执行 §6.1 探针并记录；
5. 维护窗口内执行 0056，部署同步适配的后端与前端（旧应用不得在收缩迁移后继续服务流量）；
6. 依次执行 API、手工 / 调度 Run、分析、即时 / 周期报告 smoke，并执行 §6.2 缓存验证；同一来源报告在竞品改名 / 删除 / 恢复前后分别 `force_regenerate=true`，核对独立子版本与两代指纹；
7. 恢复 Worker 与调度；稳定期后清理探针精确键。

## 10. 测试与验证

- 专项：`test_project_configuration` / `test_brand_scope` / `test_monitor_setup` / `test_run_brand_scope_snapshot` / `test_observation_scope` / `test_competitor_metric_denominators` / `test_competitor_generation_ranking` / `test_competitor_analysis_api` / `test_analysis_api` / `test_brand_sentiment_analysis` / `agents/test_graph` / `reports/test_report_source_optimization` / `reports/test_periodic_report_regeneration` / `test_analytics_cache` / `test_removed_monitor_configuration_contract` / `test_competitor_cache_scope` / `test_competitor_scope_migration_contract`；
- PostgreSQL 并发用例（`test_competitor_scope_postgresql.py`，2 passed）与 migration roundtrip（5 passed，3 个既有链不可回滚 skip）受 `MIGRATION_TEST_DATABASE_URL` 门控，未配置时 skip；
- 性能基准：`backend/scripts/benchmark_observation_metrics.py --days 365 --runs-per-day 3 --prompts 30 --platforms 8 --competitors 10 --iterations 50 --p95-ms-competitor 800`（1,095 eligible Run、262,800 Observation、target + 10 竞品、前半 gen 1 干扰）。2026-08-28 在专用可销毁 PostgreSQL（独立 `geo-platform-bench` 库，跑完即删）实测：overview p95 71ms ✓、source p95 304ms ✓、sentiment p95 655ms ✓、trends_year_daily p95 692ms ✗（阈值 500）、competitor p95 832ms ✗（阈值 800，含综合排名 + 竞品指标组合负载；优化前 2,028ms）。
- **查询层优化（不改表结构/数据/索引）**：① 分母关联 IN 子查询逐观察行执行 262 万次（268s）→ 改为按 Run 预聚合（`run_stats` + `member_runs` CTE）；② 成员匹配收进 RBS 小表 CTE（`member_rbs`，DISTINCT 强制 PG 物化），观察行热路径只做 `rbs_id` 等值连接，消除按成员数重扫 observation 链路；③ 直方图分组只用原始列，identity/is_target 外层投影；④ 依据 `uq_geo_observation_brand_observation_scope` 唯一约束把 `count(DISTINCT id)` 等价替换为 `count(*)`（免 DISTINCT 排序）；⑤ scope 级成员统计 memo（统计 SQL 只依赖 sample_scope/n_values/decay，(mention_rate) 与 (mention_rate, share_of_voice) 实证结果全等，第二次调用 0ms）。competitor 由 2,028ms 降至 832ms、trends 由 618ms 升至 692ms（含 top1_rate 列，波动区间内）。剩余差距为远程服务器查询形态/硬件因素，正式发布环境需在目标硬件复核阈值或评审阈值口径。

## 11. 集成阶段同步要求

功能分支不直接修改总文档；集成阶段依据本 change-note 同步：

- `docs/API接口文档.md`：monitor-setup、prompt-sets、project-drafts（删除）、竞品指标契约（`eligible_answer_count` / `data_status` / `data_scope.target_scope_version`）；
- `docs/原型功能_API映射整合精简版.md`：对应页面 / API 映射；
- `docs/geo-monitor/采集任务生命周期说明.md`：Run 冻结字段与版本轴规则（本分支已按影响更新）；
- 在 `docs/change-notes/_integration-log.md` 记录同步结果。
