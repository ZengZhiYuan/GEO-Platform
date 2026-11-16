# Work Citation Total and Actual Metrics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 执行方式由用户指定；本计划本身不授权创建分支、提交、委派、发布或操作生产数据。

**Goal:** 作品引用追踪的现有字段统计全部匹配来源，同时通过 actual_ 字段保留真实正文引用指标，并能完整重建已有历史投影。

**Architecture:** 在现有“作品×回答”唯一事件上增加实际命中来源计数，日桶及读接口条件聚合两套指标。复用 URL 匹配、代次/租约、原子交换、共享查询范围和原历史回填脚本；将投影算法版本及报告快照版本分别升级。

**Tech Stack:** Python、FastAPI/Pydantic、SQLAlchemy 2.0、Alembic、PostgreSQL、SQLite、Dramatiq、openpyxl、pytest。

**Spec:** [完整设计与对话结论](../specs/2026-11-14-work-citation-total-and-actual-metrics-design.md)。实施前阅读该设计，本文不重复完整接口字段表。

## Global Constraints

以下为规格中的强制边界，适用于全部任务：

- “现有对应出参字段名称、位置、类型不变，含义调整为总口径；实际引用指标在对应原字段前加 actual_。”
- “事件唯一键保持 (work_id, observation_id)。”
- “同一作品在同一回答里命中多个来源、多个 URL 别名，事件只计一次。”
- “两套指标使用同一 query_scope、平台条件、业务时间、项目时区、左闭右开边界和冻结 Run 范围。”
- “采集适配器、原始 is_citation、其他业务的引用率/信源分析/情感证据/生成域骨架采样不因本需求全局放开筛选。”
- “不把旧 Run/Event/Daily/WorkState 的版本直接改为 2。”
- “dry-run 会模拟 DELETE/INSERT/日桶重建，最后 rollback：它‘不提交’，但不是不执行 DML 的纯只读检查。”
- “强制再生必须使用父报告冻结的相同版本和事实。”
- 当前分支工作，保护未提交改动；未经用户要求不创建、切换、提交、合并、推送分支或创建 PR。
- Python/pytest/Alembic 均使用 backend/.venv 显式可执行文件；测试隔离真实平台、Redis、LLM 和生产数据库。
- 监测总文档及 integration-log 留到集成阶段；功能落地时新增监测 change-note。

## Review Focus

1. 同一作品同一回答同时有 true/false、多别名连接重复：总/实际事件最多各一次；任务 2/4 固定。
2. 仅参考或零事件：总量可能为正且实际为零，时间与预览空值正确；任务 2/4/5/6 固定。
3. 跨平台、跨日、分页和部分水位：Prompt 精确去重，actual_total 不是页内数量，未知不伪装为零；任务 4/5 固定。
4. 老版本成功状态、有限历史回填和重建期间代次变化：不错误标成全历史/当前完成；任务 3/7 固定。
5. PostgreSQL 临时表遗漏列、旧报告再生漂移、回填中断部分提交：真实路径与 SQLite 等价，旧快照稳定；任务 2/6/7 固定。

## 文件结构与执行说明

不新建业务平行模块。新增仅限 Alembic migration、必要迁移测试与 change-note；其余改动放回既有责任文件。具体文件在任务中列明。

本计划是待执行清单；下列测试名和接口签名为拟新增/调整内容，不代表已经存在或运行过。执行每个业务任务：先增加明确失败的测试并确认失败原因，再作最小实现，最后运行对应回归。迁移、文档按仓库允许的替代验证执行。任务间不自动提交 Git。

## Task 1: 数据结构、旧值初始化与匹配索引

**Files:**
- Modify: backend/app/geo_monitoring/models.py
- Modify: backend/app/geo_monitoring/observation_models.py
- Create: backend/alembic/versions/20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py（实施时若 head 已变化，按实际链尾调整 revision 与编号）
- Create: backend/tests/geo_monitoring/test_work_citation_total_actual_migration.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_models.py
- Modify: backend/tests/test_migration_baseline.py

**Interfaces:**
- Consumes: 设计第 4 节字段、约束、索引定义。
- Produces: Event.actual_matched_citation_count；Daily 的 5 个 actual 字段；WorkState.completed_projection_version/coverage_through_at；正确扩展的两项来源匹配索引。
- 旧值初始化不得更新 projection_version 或把旧数据声明为 V2。

- [x] **Step 1: 增加结构和约束测试。** 断言仅参考事件 actual=0 可保存，actual<0 或 actual>matched 被拒绝；日桶实际时间与计数自洽；两个来源索引不再带 is_citation=true 条件。
- [x] **Step 2: 运行并确认目标字段/约束缺失导致失败。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_models.py --basetemp .pytest-tmp`
- [x] **Step 3: 按设计实现 ORM 与迁移。** 迁移测试建立真实旧事件/日桶，验证初始化值等于旧实际值、来源事实不变、旧版本仍旧。按仓库迁移辅助代码验证升级及项目要求的结构回归。
- [x] **Step 4: 验证模型、迁移及离线 SQL。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_models.py backend/tests/geo_monitoring/test_work_citation_total_actual_migration.py backend/tests/test_migration_baseline.py --basetemp .pytest-tmp`
  Run: `backend/.venv/Scripts/alembic.exe -c backend/alembic.ini heads`
  Run: `backend/.venv/Scripts/alembic.exe -c backend/alembic.ini upgrade head --sql`
  Expected: 专项测试通过；唯一新 head；SQL 包含新增字段、旧值初始化和索引更新，未重写原始来源。

## Task 2: 一次匹配生成总/实际事件与日桶

**Files:**
- Modify: backend/app/geo_monitoring/services/work_citation_projection.py
- Read/reuse: backend/app/geo_monitoring/services/work_citation_matching.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_service.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_postgres.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py
- Modify: backend/tests/worker/test_work_citation_projection_actor.py

**Interfaces:**
- Consumes: 任务 1 模型。
- Produces: 原 replace_run_projection、replace_work_projection、replace_run_projection_claim、replace_work_projection_claim 保持其外部返回含义；所生成每条事件携带 total/actual 来源计数；CURRENT_WORK_CITATION_PROJECTION_VERSION=2。
- 在既有测试文件扩展 seed helper，形成设计第 3 节固定样本；优先复用现有项目/Run/URL 构造函数，不另建测试框架。

- [x] **Step 1: 增加测试** test_projection_includes_reference_only_and_preserves_actual_counts、test_projection_mixed_sources_deduplicates_alias_joins。断言 A/B 共 5 事件、实际 2 事件，命中来源合计 7/实际 2；旧 true-only 样本结果不变。
- [x] **Step 2: 单独运行新增测试，确认 false 来源遗漏或实际计数字段未写导致失败。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_service.py -k "reference_only or mixed_sources" --basetemp .pytest-tmp`
- [x] **Step 3: 最小修改全部构建路径。** 总事件 WHERE 去掉 true，actual 在 COUNT DISTINCT CASE 中计算；同步临时表/复制列/字典，日桶按事件重建并保留现有交换协议。
- [x] **Step 4: 验证 Run/作品与 ORM/临时表等价、事务回滚和幂等。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_service.py backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py backend/tests/worker/test_work_citation_projection_actor.py --basetemp .pytest-tmp`
  在隔离 PostgreSQL 环境运行既有 test_work_citation_projection_postgres.py；若环境不可用，明确记为待完成，不以 SQLite 通过替代该验收。

## Task 3: 成功快照版本、覆盖范围与维护对账

**Files:**
- Modify: backend/app/geo_monitoring/services/work_citation_projection_state.py
- Modify: backend/app/geo_monitoring/services/work_citation_projection.py
- Modify: backend/app/geo_monitoring/services/work_citation_projection_read.py
- Modify: backend/app/geo_monitoring/services/work_citation_projection_maintenance.py
- Modify as needed: backend/app/geo_monitoring/services/work_citation_projection_dispatch.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_state.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py

**Interfaces:**
- Consumes: 任务 1/2 的成功元数据和版本。
- Produces: complete_work_projection 增加必填 keyword-only coverage_through_at: datetime、completed_projection_version: int；保留其余入参与 bool CAS 返回。正常调用方传 claim.requested_at/claim.projection_version。
- Produces: complete_work_projection_from_backfill(db, work, *, expected_generation: int | None, expected_source_generation: int, expected_alias_fingerprint: str, coverage_start_at: datetime, coverage_through_at: datetime, event_count: int, projection_version: int) -> bool，置于同一状态模块，供任务 7 调用。
- 该受控方法复用状态请求/校验规则，行锁与代次/来源/别名复核后发布成功状态；有效租约、新请求、指纹变化均返回失败，不覆写 token 或其他任务。
- resolve_projection_coverage 的输出结构不变；覆盖上界读取成功扫描界限，完成状态增加版本判定。

- [x] **Step 1: 增加测试** test_version_upgrade_request_does_not_relabel_old_snapshot、test_coverage_uses_scanned_end_not_finished_time、test_maintenance_counts_only_snapshot_coverage。固定“覆盖最近 30 天，库内另有更早事件”的样本。
- [x] **Step 2: 运行新增测试确认旧逻辑错误地认定完成/覆盖或维护误报。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_state.py backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py -k "version_upgrade or scanned_end or snapshot_coverage" --basetemp .pytest-tmp`
- [x] **Step 3: 实现成功元数据、purge 清理、旧版 stale 映射、同覆盖区间的总/actual 对账。** 新 helper 在同一事务复核并发布；零事件是合法成功，不从事件存在反推快照。
- [x] **Step 4: 运行状态/维护/派发专项和现有过期 token、屏障、租约回归。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_state.py backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py --basetemp .pytest-tmp`

## Task 4: 五个 JSON 读接口及完整 actual_ 出参

**Files:**
- Modify: backend/app/geo_monitoring/services/work_citation_tracking.py
- Modify: backend/app/geo_monitoring/services/work_citation_projection_read.py
- Modify: backend/app/geo_monitoring/work_citation_schemas.py
- Modify: backend/app/geo_monitoring/api/work_citation_tracking.py
- Modify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_api.py
- Modify: backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py

**Interfaces:**
- Consumes: V2 事件及共享 query_scope。
- Produces: 设计第 6 节全部 JSON 字段，类型/nullable 遵循对应原字段；不新增路由或查询参数。
- list_work_citations 服务返回增加实际总数，拟调整为 tuple[list[dict], int | None, int | None, dict | None, dict]，顺序为 items,total,actual_total,projection,query_scope；修改该 API 唯一消费点和相关测试。
- 详情仍无汇总 citation_count；平台数组内加入 actual_citation_count；证据来源新增 is_citation。

- [x] **Step 1: 增加契约与数值测试。** 概览断言库存 3、作品数 2/1、事件数 5/2、Prompt 数 3/1；A 详情天数 3/2；证据第一页 size=1 时 total=4、actual_total=2；纯参考平台 actual=0，实际时间 null。
- [x] **Step 2: 运行新用例确认原接口 false 来源缺失、actual 字段缺失。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py backend/tests/geo_monitoring/test_work_citation_projection_api.py -k "total_actual" --basetemp .pytest-tmp`
- [x] **Step 3: 更新实时 CTE、投影聚合、日期/预览/排名、Schema 及路由解包。** 总字段不改名；actual 按同范围完整集合条件聚合；批量查询，不按作品或平台 N+1。
- [x] **Step 4: 增加边界测试并运行回归。** 同 scope 全分页两套次数均对账概览；跨平台 Prompt 去重、部分日期、详情全历史天数、软删/租户、完整空集、unavailable 的双 null、两前缀 OpenAPI 字段一致。
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py backend/tests/geo_monitoring/test_work_citation_projection_api.py backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py --basetemp .pytest-tmp`

## Task 5: XLSX 导出保持原列并新增实际列

**Files:**
- Modify: backend/app/geo_monitoring/services/work_citation_files.py
- Modify: backend/app/geo_monitoring/services/work_citation_tracking.py
- Modify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py

**Interfaces:**
- Consumes: 任务 4 的列表汇总与同一 query_scope。
- Produces: build_export_workbook 签名、返回 tuple[bytes,str]、两张 sheet 和原列顺序不变；新增列见设计 6.6。
- get_export_citation_rows 的内部行保留原键并增加 actual_matched_urls、actual_citation_titles、actual_quoted_texts、has_actual_citation；实时和投影导出同时输出。

- [x] **Step 1: 新增 test_export_total_actual_columns_and_mixed_evidence。** 用 openpyxl 读取响应字节，验证原 14 列汇总和 12 列明细顺序保留；新增列追加；A 汇总为 4/2，B 为 1/0；混合来源的实际 URL 子集正确对齐。
- [x] **Step 2: 运行新增导出用例确认新列或参考证据缺失。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "export_total_actual" --basetemp .pytest-tmp`
- [x] **Step 3: 扩展批量证据选择与 Excel 渲染。** 对新增单元格继续使用现有公式注入转义；未知统计为空，不写零；超限仍按总作品/总事件上限判断。
- [x] **Step 4: 运行导出、partial/unavailable 及公式转义相关回归。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "export" --basetemp .pytest-tmp`

## Task 6: 新报告双口径与旧冻结快照兼容

**Files:**
- Modify: backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py
- Modify: backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py
- Modify: backend/app/geo_monitoring/reports/weekly_operations_facts.py
- Modify where consumed: backend/app/geo_monitoring/reports/periodic_service.py 及既有报告模板/序列化入口
- Modify: backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py
- Modify: backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py
- Modify: backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py
- Modify: backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py

**Interfaces:**
- Consumes: V2 双口径事件/读取；现有 V1 冻结快照。
- Produces: 新历史快照 schema_version=2.0；V1 解码/再生保留旧值和原版本；新冻结数据包含实际指标和口径标识。
- 新增独立 V2 快照模型/兼容分支放在现有快照模块内；不复用或升级无关 data_scope_snapshot 范围版本。

- [x] **Step 1: 增加测试** test_v2_snapshot_includes_reference_only_work、test_v1_regeneration_unchanged_after_v2_backfill。V2 中 B 可出现 total=1/actual=0；V1 父快照 hash、原次数和再生内容在补入 false 来源后不变。
- [x] **Step 2: 运行新用例确认旧模型/聚合不支持或会漂移。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py -k "v2 or v1_regeneration" --basetemp .pytest-tmp`
- [x] **Step 3: 更新作品章节、新快照及必要事实包版本/模板。** 保留 V1 冻结渲染；不调用真实 LLM，不给旧快照缺失的 actual 字段填假零；错误仍按 40923；普通报告 API 元数据不扩展。
- [x] **Step 4: 运行四个报告专项，确认冻结范围和事实 hash 自洽。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py --basetemp .pytest-tmp`

## Task 7: 历史脚本双口径重建、对账与覆盖发布

**Files:**
- Modify: backend/scripts/backfill_work_citation_projection.py
- Modify as needed: backend/app/geo_monitoring/services/work_citation_projection_state.py
- Modify: backend/tests/scripts/test_work_citation_projection_backfill.py

**Interfaces:**
- Consumes: 任务 2 写入与任务 3 的受控 complete_work_projection_from_backfill。
- Produces: 原 CLI 参数/输出保留；新增 --finalize-work-coverage；新增 actual_event_mismatches、actual_daily_mismatches、work_coverage_finalized、work_coverage_conflicts、work_coverage_failed。
- run(..., finalize_work_coverage: bool=False) -> dict 在既有 keyword-only 参数后追加可选项；main 对参数组合检查，执行/对账失败返回非零。
- 覆盖发布须 project-id 与显式 start/end；run-id 模式禁止；不扩大或改名 bootstrap 的 resume-cursor。

- [x] **Step 1: 增加测试** test_backfill_rebuilds_old_completed_with_reference_only、test_backfill_audits_actual_distribution_not_just_total、test_backfill_finalize_coverage_checks_generation。构造“总事件数相等但某两个事件实际标记对调”的差异，确认能查出。
- [x] **Step 2: 运行新用例确认只读旧口径/无实际对账/无覆盖发布。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/scripts/test_work_citation_projection_backfill.py -k "reference_only or actual_distribution or finalize_coverage" --basetemp .pytest-tmp`
- [x] **Step 3: 改造同一脚本。** 总/actual 按键对账；冻结截止点/source_generation/作品代次/指纹；在整项目所选范围重建、对账均成功后逐作品受控发布版本和覆盖区间；冲突不覆盖新请求。中途失败保留已提交批次，可幂等重跑。
- [x] **Step 4: 验证默认 dry-run 所有新旧字段/状态均不持久化。** 同时测试重复 apply、零事件、纯参考、批次失败、未来 end 截断、旧 completed 重算、30/180 天默认、显式更早历史、bootstrap 只补缺失状态、输出脱敏、失败退出码；增加 test_backfill_partial_day_rebuilds_full_bucket_preserves_outside_events，确认非整日回填保留范围外事件并重建整桶，不把区间子集与整桶直接比较。
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/scripts/test_work_citation_projection_backfill.py --basetemp .pytest-tmp`
  Expected: 两套 event/daily 对账均能归零；状态不在失败或冲突时假完成。

## Task 8: 文档、完整回归与发布材料

**Files:**
- Create: docs/change-notes/work-citation-total-and-actual-metrics.md
- Modify: docs/geo-monitor/作品引用追踪前端对接接口文档.md
- Modify: docs/geo-monitor/作品引用追踪生产环境实施说明.md
- Modify when affected: README.md；docs/geo-monitor/采集任务生命周期说明.md
- Keep unchanged on feature branch: docs/API接口文档.md；docs/原型功能_API映射整合精简版.md；docs/change-notes/_integration-log.md

**Interfaces:**
- Consumes: 任务 1—7 的最终实现事实与真实测试输出。
- Produces: 同步的新字段表、前端读取说明、历史回填/回滚步骤、已验证结果和待验收项；不把计划写成已完成。

- [x] **Step 1: 更新文档。** 明确原字段变为总口径、actual 保留旧值、6 个接口、XLSX 列、默认窗口与显式历史区间、dry-run 非纯只读、版本与覆盖发布、V1 报告兼容和回滚边界。
- [x] **Step 2: 运行相关完整回归，不启动真实采集或生产脚本。**
  Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring backend/tests/scripts/test_work_citation_projection_backfill.py backend/tests/worker/test_work_citation_projection_actor.py --basetemp .pytest-tmp`
  若修改了共享迁移/状态行为，再纳入 backend/tests/test_migrations.py、test_migration_roundtrip.py 及 scheduler 的相关专项；不重复运行已充分通过的无关测试。
- [x] **Step 3: 记录 PostgreSQL、迁移 SQL 与性能验收证据。** 在隔离 PostgreSQL 上检查 staging 全列、过期代次回滚、锁顺序、false 匹配索引查询计划；不可用时如实列出未执行项。
- [x] **Step 4: 核对代码和文档边界。** 检查敏感信息、乱码、内部链接、git diff --check、最终 diff/status；仅当当前工作树确有 .codegraph 时按 AGENTS 运行 status/sync/status，不初始化索引。
- [x] **Step 5: 交付实施结果与待执行生产步骤。** 测试/迁移开发完成不等于生产回填完成；不得在未实际执行时宣称历史已补齐。生产发布按设计 8.3 的目标范围和受控窗口执行，执行记录单独留存。

## 自检与完成定义

- 设计第 2/3 节业务口径：任务 2/4；第 4 节结构迁移：任务 1；第 5 节并发/状态：任务 2/3；第 6 节 API：任务 4/5；第 7 节报告：任务 6；第 8 节历史与发布：任务 7/8。
- 全部新增字段均在任务中明确消费者；迁移 head 与生产来源完整性必须以实施时事实为准。
- 不新增参考平行表、不全局移除其他业务 true 条件、不为本需求扩展前端页面或新排序模式。
- 规格中的 5 类高风险输入均有任务测试承接；测试未执行前所有步骤保持未勾选。
- 本计划的交付不等于功能完成；业务修改、隔离验证和生产历史重算分别记录。

## 执行记录（2026-11-14）

- 8 项任务已在当前分支顺序实施；未创建/切换分支，未提交、合并、推送或创建 PR。
- 新增迁移 `geo_monitoring_0068`（文件 `20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py`），
  当前唯一 head 为 `geo_monitoring_0068`。
- 专项与完整回归：
  - `pytest -q backend/tests/geo_monitoring backend/tests/scripts/test_work_citation_projection_backfill.py backend/tests/worker/test_work_citation_projection_actor.py`：
    `3108 passed, 26 skipped`。
  - 报告专项：`793 passed, 1 skipped`。
  - 迁移与调度专项：`177 passed, 13 skipped`。
  - 读接口与回填复跑：`219 passed`。
- `alembic upgrade geo_monitoring_0067:geo_monitoring_0068 --sql` 成功，离线 SQL 包含 actual 列、
  旧值初始化、成功快照版本与无 `is_citation` 谓词的并发索引。
- `alembic upgrade head --sql` 因既有 `geo_monitoring_0058` 不支持离线 SQL 而失败；该限制与本次
  迁移无关，已使用迁移区间离线 SQL 验证本次变更。
- 未执行项：PostgreSQL 临时表/并发/锁/索引查询计划（`test_work_citation_projection_postgres.py`
  因未提供 `MIGRATION_TEST_DATABASE_URL` 全部跳过）；生产迁移、生产历史回填与发布。
