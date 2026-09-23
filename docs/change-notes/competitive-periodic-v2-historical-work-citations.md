# 二期周报 2.6 全部追踪文章历史引用数据

**日期：** 2026-09-14

**主题：** `competitive-periodic-v2-historical-work-citations`

**模板与报告类型：** 仅 `competitive_periodic_v2` 的 `weekly`（周报）PDF/HTML；月报、季报不新增章节。

## 契约变化

- 周报第 2 章新增 **2.6 全部追踪文章历史引用数据**，固定位于 `2.5 作品引用总结与行动建议` 之后、`3. 指标分析（优化哪个信源）` 之前（目录不变，仍只列第 1/2/3 章）。
- 候选作品：报告生成时项目内全部 `geo_tracked_work.is_deleted = false` 的作品（不要求本周发布，不要求本周被引）。
- 统计范围（逐作品独立下界 + 统一右开上界）：

  ```text
  WorkCitationEvent.project_id  = report.project_id
  WorkCitationEvent.work_id     = TrackedWork.id
  TrackedWork.project_id        = report.project_id 且 is_deleted = false
  WorkCitationEvent.business_at >= TrackedWork.created_at    -- 入库时刻（含）
  WorkCitationEvent.business_at <  report.period_end         -- 周期结束（不含）
  ```

  即「入库以来」以 `TrackedWork.created_at` 为下界，即使首次投影曾回看入库前 30 天，`business_at < created_at` 的事件也不进入 2.6；上界固定为报告周期右开边界，不采用 Worker 实际生成时刻，周一生成上周报告时不会混入本周一后的新引用。
- 展示条件：仅 `COUNT(WorkCitationEvent.id) > 0` 的作品；从未被引用的作品只计入 `active_tracked_work_count`，不生成 0 次空卡片。引用次数为事件行数（`work_id × observation_id` 唯一），**不**累加 `matched_citation_count`。
- 不截断：符合条件的作品全部展示，不设 5 条上限、不抽样、不静默降级；作品多时允许 PDF 增页。
- 展示字段与 2.4 对齐：文章标题、发布平台（`source_name` 为空回退 `normalized_domain`）、发布时间（为空显示 `—`）、引用平台（去重平台名，缺元数据回退 code）、文章链接、历史引用次数、最近引用时间、涉及问题数与完整问题文本（`Prompt.prompt_text` 缺失回退 `Prompt #<id>`）。
- 排序：`citation_count` 降序 → `last_cited_at` 降序 → `work_id` 升序。
- 2.6 不展示「非上周新发」标签（该标签仍按原样保留在 2.4），不调用 LLM，不修改任何确定性指标，也不改动 2.1～2.5 的时间窗口、排序、截断与文案。
- 空态两种：项目无未删除追踪作品时显示 `当前尚未登记可追踪文章。`；有作品但截至 `period_end` 无入库后引用时显示 `截至本报告周期结束，当前未删除追踪文章暂无入库后的引用记录。`
- 预览无副作用：预览实时构建 2.6，不写库、不保存快照、不调用 LLM，重复预览可随投影事实变化。

## 报告与接口影响

- PDF/HTML 章节结构变化：周报第 2 章在 2.5 之后新增 2.6。卡片沿用 2.4 视觉结构并加独立 class `history-citation-card`（含长 URL / 长问题换行样式与 `break-inside: avoid` 打印规则），长文本不越出 A4 边界。
- **普通 API 无新增响应字段**：2.6 冻结快照保存在两个仅供 Worker 与审计使用的内部列，`_report_payload` 继续使用显式 allowlist，创建响应、报告列表与报告详情均不返回这两个字段，也不返回快照中的完整文章 URL 与完整问题文本。
- **强制再生新增触发条件**：来源报告缺少 2.6 冻结快照（历史已完成报告）、快照结构非法、`project_id` / `period_end` 与报告不一致或 SHA-256 不匹配时，返回 HTTP 409 + `code=40923`，**不创建子版本、不回退实时历史查询**。错误 `data` 只含 `report_id`、字段路径与稳定 reason（`missing` / `hash_mismatch` / `project_id_mismatch` / `period_end_mismatch` 或 Pydantic 稳定校验类型），不含 URL、Prompt 文本或快照正文。
- 2.6 不进入报告 LLM：`build_report_source_optimization_fact_snapshot()` 保持显式字段 allowlist，`work_citation_history`、完整文章 URL 与完整历史问题均不进入 `report_llm_input_snapshot`。
- 现有 2.4 行为不变：仍按报告周期引用事件聚合、最多 5 篇；2.1～2.3、2.5 与第 3 章行为不变。

## 数据库与部署

- 新增迁移 `geo_monitoring_0062`（down_revision `geo_monitoring_0061`），为 `geo_report` 新增两个 **nullable** 列：
  - `report_work_citation_history_snapshot`（JSON）：2.6 完整结构化冻结事实（`schema_version="1.0"`、`project_id`、`period_end`、`captured_at`、`section`）；
  - `report_work_citation_history_hash`（VARCHAR(64)）：该快照规范 JSON（`sort_keys` + 紧凑分隔符）的 SHA-256。
- **不回填历史报告**：历史已完成报告该两列为 `NULL`，不扫描生产作品事实。2.6 快照独立版本化，不升级现有 `data_scope_snapshot.scope_schema_version=3`，也不并入该快照（后者由 API 直接返回，而 2.6 快照含完整 URL 与 Prompt）。
- 发布顺序：**先执行 Alembic `upgrade head`，再发布 API / report-worker 代码**。新增列可空，升级期间不需要停写作品引用事实。
- 首次正式生成在构建渲染 context 之前完成「构建 → Pydantic 校验 → 计算规范 JSON SHA-256 → 落库 → 短事务提交」，**先于** Chromium 渲染与 OSS 上传；同一报告随后失败重试只读已保存快照，不重新查询历史作品事实，后续软删除、URL/标题更新或投影补算都不改变重试输出。
- 回滚：应用回滚到旧版本时新列被忽略；默认不 downgrade 数据库。确需 downgrade 时仅删除这两个新增列，已生成并上传的 PDF 不删除，也不会回填历史报告。
- 无新配置项、无新队列或调度任务、无 `.env.example` 变化。

## 验证

实际执行并全部通过（Windows；统一使用 `backend\.venv\Scripts\python.exe` 与 `backend\.venv\Scripts\alembic.exe`；自动化测试使用 SQLite、Stub broker、mock HTTP 与 Fake Agent LLM，未访问真实平台、生产库或付费服务）：

```powershell
# 专项（历史聚合口径、快照 Schema、context 接线、2.6 渲染、冻结/重试、再生复制、API 与 LLM 隔离）
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py `
  backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_sources.py `
  backend\tests\geo_monitoring\reports\test_api.py `
  backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py
# 结果：170 passed

# 报告域完整回归
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports
# 结果：536 passed

# 迁移
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
# 结果：geo_monitoring_0062 (head)  —— 单 head

APP_DEBUG=false APP_ENV=test APP_TIMEZONE=UTC `
  DATABASE_URL="postgresql+psycopg2://geo:geo@localhost:5432/geo" `
  REDIS_URL="redis://localhost:6379/15" DRAMATIQ_BROKER=stub NACOS_ENABLED=false `
  ID_SEGMENT_NAMESPACE=12 `
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini `
  upgrade geo_monitoring_0061:geo_monitoring_0062 --sql
# 结果：ALTER TABLE geo_report ADD COLUMN report_work_citation_history_snapshot JSON;
#       ALTER TABLE geo_report ADD COLUMN report_work_citation_history_hash VARCHAR(64);
# downgrade geo_monitoring_0062:geo_monitoring_0061 --sql 逐列 DROP COLUMN 成功。

# 静态与范围检查
git diff --check      # 无输出
```

- 全链 `alembic upgrade head --sql`（从 base 起）在本仓库**不可用且与本次改动无关**：既有 `geo_monitoring_0058` 按设计显式拒绝离线模式（`offline --sql for geo_monitoring_0058 is not supported ... run online`），SQLite URL 另有既有 0057 之前的 `JSONB` 无法渲染问题。因此以 `upgrade geo_monitoring_0061:geo_monitoring_0062 --sql` 在 PostgreSQL 与 SQLite 两种方言下验证新增迁移的离线 SQL，并以 `heads` 验证单 head。
- PDF 视觉验收（真实 Chromium + PyMuPDF，A4 富数据夹具：6 篇历史被引作品、引用 7/6/5/4/3/2 次、长 URL、第 6 篇无发布时间、两个引用平台、约 260 字长中文问题）：导出 8 页 PDF 并逐页渲染复核——2.6 位于 2.5 与第 3 章之间；6 篇全部出现且无跨页拆断（每页「文章链接」「历史引用」「涉及问题」计数一致）；长 URL 与长问题在卡片内自动换行、所有文本块均在页面矩形内（1pt 容差）；页眉、页脚与页码正常；2.1～2.5 与第 3 章未被破坏（2.4 仍保留「非上周新发」标签与「本周期引用」文案、仍最多 5 篇）。该断言已固化为 `test_pdf_history_section_rich_data_multipage`。

## 集成提示

- 本功能分支未修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 与 `docs/change-notes/_integration-log.md`。`test` 或指定文档集成分支需依据本 change-note 同步：
  - 二期周报章节说明新增 2.6（标题、口径、空态、不截断、字段与排序）；
  - 强制再生接口新增 `40923` 触发条件（来源缺少 / 非法 / 身份不一致 / hash 不匹配的 2.6 冻结快照）；
  - 明确普通报告 API 不新增响应字段，两个内部列仅供 Worker 与审计使用。
