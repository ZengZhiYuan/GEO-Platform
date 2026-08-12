# Monitor Run 与作品引用追踪变更控制报告

> 本报告说明作品引用追踪相对已获取的最新 `origin/test` 的全部未提交修改，并记录本次审核修复、验证与提交边界。它不包含 `test` 分支自身已有的 GEO Generate 等功能变化。

## 本次交付范围（2026-08-12）

### 1. 统一交付能力

本次把当前工作树中所有作品引用追踪相关修改作为一个统一审核和提交单元：

1. **Run 独立触发与确定性快照**：调用方通过独立 trigger 接口显式启动追踪；接口只要求 Run 采集全部终态，不自动 finalize，也不依赖 `full` / `collection_only`、分析或事实完整性。
2. **作品库存与即时分析**：新作品默认正常；批量新增/导入返回近 90 个自然日引用汇总；列表、详情和证据继续遵守调用方筛选窗口。
3. **导入、链接检查与展示**：导入兼容作品导出表和发布交付表表头；链接检查支持受控代理或显式直连的流式状态检查；项目概览提供 latest_run 追踪徽标。
4. **运行与发布验收**：生产 business-loop 不再自动触发或等待 Run 追踪；迁移链仍统一到 `geo_monitoring_0045`。

完整链路为：

```text
采集事实全部终态
→ 调用方按自身编排决定何时调用 tracking trigger
→ work_tracking Actor 复查采集终态
→ Run 级作品引用追踪确定性快照

项目 finalize / 分析 / 事实完整性 / 报告 / 调度
→ 与作品引用追踪互不触发、互不阻塞
```

徽标依赖 `geo_monitor_run` 的追踪阶段字段和 `result_json.citation_tracking`，但自身是响应期派生字段，不新增迁移或数据库写入。

### 2. 新文件

| 类型 | 文件 |
| --- | --- |
| 迁移 | `backend/alembic/versions/20260811_0044-geo_monitoring_0043_run_workflow_finalization.py`、`20260811_0045-geo_monitoring_0044_work_citation_default_normal.py`、`20260812_0046-geo_monitoring_0045_run_workflow_mode.py` |
| 服务 | `backend/app/geo_monitoring/services/run_finalization.py`、`backend/app/geo_monitoring/services/run_citation_tracking.py` |
| 测试基础设施 | `backend/tests/geo_monitoring/analysis_lifecycle_support.py` |
| Run 专项测试 | `backend/tests/geo_monitoring/test_run_finalization_api.py`、`test_run_finalization_concurrency.py`、`test_run_citation_tracking_stage.py`、`test_run_citation_tracking_concurrency.py` |
| Worker 专项测试 | `backend/tests/worker/test_run_citation_tracking_actor.py` |
| Run 文档 | `docs/change-notes/run-workflow-finalization-citation-tracking.md`、`docs/superpowers/specs/2026-08-11-monitor-run-workflow-finalization-citation-tracking-design.md`、`docs/superpowers/plans/2026-08-12-run-citation-tracking-api-decoupling.md` |
| 功能文档 | `docs/change-notes/` 下本次新增的 Run、徽标、默认状态、90 天分析、导入兼容、链接检查和本报告，以及各自 `docs/superpowers/specs/`、`plans/` 文档 |

`backend/app/geo_monitoring/services/project_overview.py` 和 `backend/tests/geo_monitoring/test_project_overview_api.py` 相对当前 HEAD 的修改仅属于徽标功能，也应随本交付单元纳入。

### 3. 既有文件

以下既有文件的修改均已按 diff 复核，属于本次作品引用追踪交付：

| 分组 | 必须保留的本次交付语义 | 主要文件 |
| --- | --- | --- |
| API 与 Schema | finalize、已收尾 Run 手工分析、Run tracking GET/trigger、Run/Progress 状态字段、latest_run 徽标 | `backend/app/geo_monitoring/api/analysis.py`、`api/runs.py`、`api/work_citation_tracking.py`、`schemas.py`、`work_citation_schemas.py` |
| ORM 与迁移断言 | `workflow_finalized_at`、tracking 阶段字段、`workflow_mode`、0043-0045 单迁移链 | `backend/app/geo_monitoring/models.py`、`backend/tests/test_migration_baseline.py`、`backend/tests/test_migrations.py` |
| 采集屏障 | 所有采集写入与 finalize 共用 Run 锁；晚到 callback/轮询/Worker no-op | `backend/app/geo_monitoring/services/collection.py`、`services/runs.py`、`services/projects.py`、`services/schedules.py` |
| 分析与完整性 | 保持既有分析与完整性流程，但不再触发、重置、撤销或阻塞 tracking | `backend/app/geo_monitoring/services/fact_integrity.py`、`backend/app/worker/actors/analysis.py` |
| 追踪执行与聚合 | tracking dispatch owner、Actor 双重复查采集终态、Phase A/Phase B、REPEATABLE READ 库存快照、Run 级 CTE 聚合 | `backend/app/worker/actors/work_tracking.py`、`backend/app/geo_monitoring/services/run_citation_tracking.py`、`backend/app/geo_monitoring/services/work_citation_tracking.py` |
| 作品与链接 | 默认正常、90 天即时汇总、导入表头兼容、直连/代理流式状态检查 | `models.py`、`work_citation_schemas.py`、`services/work_citation_files.py`、`services/work_link_checker.py`、`.env.example`、`core/config.py` |
| Smoke、README 与生命周期 | business-loop 只验收其固定流程；作品引用追踪由调用方通过独立接口选择触发 | `backend/scripts/run_production_smoke_test.py`、`README.md`、`docs/geo-monitor/` 下专项文档 |

相关既有回归测试也应随对应生产 hunk 纳入，重点包括：

```text
backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py
backend/tests/geo_monitoring/agents/test_graph.py
backend/tests/geo_monitoring/agents/test_llm.py
backend/tests/geo_monitoring/test_analysis_api.py
backend/tests/geo_monitoring/test_brand_sentiment_analysis.py
backend/tests/geo_monitoring/test_collection_contract.py
backend/tests/geo_monitoring/test_competitor_analysis_api.py
backend/tests/geo_monitoring/test_cutover_fact_authority.py
backend/tests/geo_monitoring/test_dashboard_api.py
backend/tests/geo_monitoring/test_domain_source_type_classifier.py
backend/tests/geo_monitoring/test_fact_integrity.py
backend/tests/geo_monitoring/test_molizhishu_callback.py
backend/tests/geo_monitoring/test_molizhishu_collection.py
backend/tests/geo_monitoring/test_molizhishu_provider_batch.py
backend/tests/geo_monitoring/test_projects.py
backend/tests/geo_monitoring/test_runs.py
backend/tests/geo_monitoring/test_source_analysis_api.py
backend/tests/geo_monitoring/test_stop_monitoring.py
backend/tests/scheduler/test_schedules_service.py
backend/tests/scripts/test_production_smoke.py
backend/tests/test_security.py
backend/tests/worker/test_analysis_actor.py
```

上述测试以及 `test_work_citation_models.py`、`test_work_citation_tracking_api.py`、`test_work_link_checker.py`、三份迁移测试和生产 smoke 测试均纳入最终验证。

### 4. 明确排除

以下未跟踪文档与作品引用追踪无关，不暂存、不提交：

| 无关内容 | 排除文件 |
| --- | --- |
| Jenkins 手工部署设计 | `docs/superpowers/specs/2026-08-10-jenkins-manual-deploy-only-design.md` |
| 通用模板 | `docs/变更控制报告模板.md` |

### 5. 提交前门禁

1. 不执行整工作树 `git add -A`；显式排除两份无关文档。
2. 本次解耦不新增或修改迁移、表结构和环境配置；既有迁移链仍保持唯一 head `geo_monitoring_0045`。
3. 在最终工作树上运行 Run/finalize/tracking、作品 API、链接检查、生产 smoke、迁移、Ruff 和后端回归。
4. 合入 `test` 后，依据两份 change-note 同步 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`。
5. 提交前重新 fetch 当前远程功能分支与 `test`，完成冲突检查；只做普通 push，不强推。

### 6. 审核修复结果

- P1：移除 finalize、分析、事实完整性、调度和生产 business-loop 对作品引用追踪的自动触发、状态修改与等待。
- P1：trigger 改为只检查采集终态；GET 在采集进行中仍可查询，并通过 `collection_ready=false` 暴露门禁状态。
- P1：Actor 在认领和发布前复查采集终态；认领时若采集回退，会释放当前投递所有权，避免 Run 永久停留在不可重试的 `pending`。
- P1：显式 trigger 可在 30 分钟后回收崩溃遗留的 pending/running owner；完成和失败写入增加 token CAS，迟到旧 Actor 不会覆盖新一轮。
- P1：快照边界写入补齐 token CAS，避免过期旧 Actor 在新 owner 已认领后移动新一轮 `citation_tracking_started_at`。
- P1：CollectionAttempt 门禁改为明确终态白名单，补齐 `assigned/processing/NULL/未知` 状态，防止异常父状态下提前 finalize 或发布追踪。
- P2：dispatch owner 审计历史限制为最近 50 条，避免长期重试无限放大 Run `result_json`。
- P2：保留已有 trigger/status 路径、状态字段和历史 `fact_integrity_revoked` 数据的只读兼容，调用方无需更换接口。
- P1：README 和 change-note 的迁移链统一到唯一 head `geo_monitoring_0045`。
- P2：链接检查部署配置错误使用独立 `configuration_error` 记录和日志，不再伪装成普通网络失败或降级正常作品。
- P2：修复操作手册指向监测 API 总文档的相对链接，并移除已退役的历史全量建表文档入口。

本次解耦修订合入最新 `origin/test` 后的完整监测域回归为 `1864 passed,243 skipped`；最终高风险组合覆盖独立 tracking
API、Actor、分析与完整性解耦、Run 阻塞规则、Scheduler 和生产 smoke，共 `310 passed`；冲突关联的分析、补录与 Actor 专项共 `101 passed`。
专项 Ruff、`compileall`、Alembic 单 head/离线 SQL、文档目标检查和 `git diff --check` 均通过；
未改动迁移、表结构或环境配置。真实 Provider、远程数据库、LLM、作品 URL 与付费 smoke 均未访问。

上一笔完整功能提交曾执行全 `backend/tests` 回归，得到 `3047 passed, 262 skipped, 1 failed`；唯一失败位于未修改的
GEO Generate 文章编辑用例，SQLite 下更新前后 `updated_at` 偶发落在同一微秒。该用例随后
隔离连续复跑 5 次均通过，判定为跨域时钟波动，不为本次作品引用提交引入生成域修改。

## 功能修改

| 做了哪些修改 | 对应功能 | 为什么改 |
| --- | --- | --- |
| 将作品引用追踪接口统一注册到 `geo_monitoring`，新增概览、批量新增、列表、详情、引用明细、删除、导入、模板下载和导出接口 | 作品引用追踪 API | 作品引用属于监测域，需要消除旧生成域归属，并为前端提供完整、统一的监测接口 |
| 新增 `TrackedWork`、`TrackedWorkUrlAlias` 模型及请求、响应 Schema | 作品库与 URL 别名管理 | 需要保存被追踪作品、原始 URL、跳转 URL 和 canonical URL，并保证接口输入输出明确 |
| 新增 URL 规范化、匹配版本和哈希生成逻辑，并在采集与事实归一化阶段写入匹配键 | 引用 URL 精确匹配 | 原始 URL 可能包含大小写、默认端口、片段和跟踪参数，直接比较容易漏匹配或误匹配 |
| 新增作品批量创建、概览、列表、详情、引用明细、删除和导出聚合逻辑 | 作品引用统计与查询 | 需要按项目和租户稳定计算作品被引用的次数、平台、品牌和引用证据 |
| 新增 XLS/XLSX 导入、导入模板和 XLSX 导出 | 批量维护与数据导出 | 运营需要批量录入作品并导出作品汇总和引用明细 |
| 新增链接检查、跳转跟踪、canonical URL、站点名称和发布时间提取，并对异常或过深页面元数据安全降级 | 作品链接状态与元数据 | 需要自动识别链接是否可访问及作品元数据，同时避免异常网页导致 Worker 崩溃 |
| 新增 `work_tracking` Worker Actor、独立队列和 scheduler 补偿扫描 | 异步链接检查 | 外部网页请求不应阻塞 API；投递失败或到期复查需要由调度任务补偿 |
| 新增历史引用 URL 匹配键回填脚本和发布观测指标 | 历史数据兼容与发布观测 | 旧引用事实没有新匹配键，需要可审计地补齐，并在发布后检查剩余量和任务运行状态 |
| 更新监测 API、前端对接、操作手册、ER 图、数据流、生命周期和 change-note | 联调与交付文档 | 前端、测试、运维和发布人员需要按同一监测域契约完成接入、部署与验收 |
| 新增或调整 API、模型、URL、链接检查、调度、配置、安全、迁移和回填测试 | 自动化回归保障 | 需要验证租户隔离、精确匹配、文件安全、生产 fail-fast、迁移单 head 和异常降级等关键行为 |

## 数据修改

| 做了哪些修改 | 对应功能 | 为什么改 |
| --- | --- | --- |
| 新增 `geo_tracked_work` 表，保存项目、标题、原始/规范化 URL、匹配版本与哈希、域名、信源、发布时间、链接状态、检查时间、失败次数、跳转 URL、canonical URL，以及租户、软删除和审计字段 | 被追踪作品主数据 | 需要形成可按项目和租户管理的作品库存，并保存链接检查结果和引用匹配键 |
| `geo_tracked_work.url_match_version` 默认 `1`，`source_type` 默认 `other`，`link_status` 默认 `normal`，`consecutive_failures` 默认 `0` | 新作品初始数据 | 新增作品立即以可用状态参与追踪；是否实际检查过由 `last_checked_at` 区分 |
| 新增 `geo_tracked_work_url_alias` 表，保存 `submitted`、`redirect`、`canonical` 三类 URL 及其规范化结果、匹配版本、哈希和发现时间 | URL 别名追踪 | 同一作品可能经过跳转或声明 canonical URL，需要保留所有可用于引用匹配的地址 |
| 在 `geo_observation_citation` 新增可空字段 `url_match_version` 和 `url_match_hash` | 历史及新增引用事实匹配 | 新采集引用可直接写入稳定匹配键；历史记录可在不阻塞迁移的情况下后续回填 |
| 新增作品活动 URL 唯一索引、别名活动 URL 唯一索引，以及项目列表、状态、域名、别名和到期复查索引 | 去重与列表/调度查询 | 防止同项目重复追踪同一 URL，并避免列表、匹配和调度扫描出现低效查询 |
| 新增引用哈希匹配索引和历史 `normalized_url` fallback 索引；PostgreSQL 使用并发建索引 | 引用事实查询 | 新数据优先通过版本和哈希精确匹配，未回填的历史数据仍可兼容查询，同时降低上线建索引对写入的影响 |
| 历史回填脚本默认只执行 dry-run；显式传入 `--apply` 后才分批更新 `geo_observation_citation.url_match_version/url_match_hash` | 历史引用数据回填 | 防止发布过程无确认地修改历史数据，并允许先统计待处理、可更新和剩余数量 |
| 将作品引用迁移接到最新 `test` 的 `geo_generate_0006` 之后，形成 `geo_generate_0006 → geo_monitoring_0041 → geo_monitoring_0042` 的单一迁移链 | 数据库迁移顺序 | 最新 `test` 已包含 `geo_generate_0006`；重新接链可避免 Alembic 出现两个 head，并继续兼容现有 `upgrade head` 发布方式 |

## 配置设置

| 做了哪些修改 | 对应功能 | 为什么改 |
| --- | --- | --- |
| 新增 `WORK_CITATION_TRACKING_ENABLED=false` | 作品引用追踪总开关 | 默认关闭新功能，待迁移、历史回填和前端接入验收完成后再显式启用 |
| 新增导入限制：`WORK_TRACKING_IMPORT_MAX_BYTES=5242880`（`5 MiB`）、`WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES=20971520`（`20 MiB`）、`WORK_TRACKING_IMPORT_MAX_ROWS=1000` | 文件导入安全 | 限制超大或高压缩比文件占用过多内存和处理时间 |
| 新增导出限制：`WORK_TRACKING_EXPORT_MAX_WORKS=10000`、`WORK_TRACKING_EXPORT_MAX_EVENTS=50000` | 文件导出容量 | 防止一次性大规模导出导致请求超时或内存压力 |
| 新增 `WORK_TRACKING_LINK_CHECK_ENABLED=false` 和空的 `WORK_TRACKING_LINK_CHECK_PROXY_URL` | 链接检查开关与出网代理 | 默认不访问外部网页；生产启用时必须显式配置受控代理 |
| 新增代理能力声明：`WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=false`、`WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=false` | 生产链接检查安全 | 生产启用链接检查前必须确认代理具备 SSRF、DNS rebinding 和硬超时防护，否则配置校验直接失败 |
| 链接检查默认参数：`WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS=10`、`WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS=5`、`WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY=4` | 单次链接检查资源控制 | 检查器不消费正文，并限制慢响应、跳转链和并发对 Worker 的影响 |
| 新增调度默认参数：`WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100`、`WORK_TRACKING_LINK_CHECK_RECHECK_HOURS=24`、`WORK_TRACKING_LINK_CHECK_SCAN_SECONDS=300` | 链接检查调度 | 控制检查吞吐，并让投递失败或已到期作品能够重新进入检查队列 |
| 新增 Worker 设置：`WORK_TRACKING_WORKER_PROCESSES=1`、`WORK_TRACKING_WORKER_THREADS=4`，Docker Compose 新增 `worker-work-tracking` 并只消费 `work_tracking` 队列 | 独立 Worker 容量与隔离 | 将外部链接访问和其他后台任务隔离，并允许按环境单独调整处理能力 |
| 增加 `xlrd==2.0.2`、`xlwt==1.3.0` 依赖 | XLS 文件导入与模板生成 | 支持旧版 `.xls` 文件解析和模板输出 |
