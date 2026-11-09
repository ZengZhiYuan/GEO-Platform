# 周报三节全自动生成 Implementation Plan

> **For agentic workers:** 按下方任务逐项执行 Red-Green；本次在当前已隔离工作树直接实施，不创建、提交或推送分支。

**Goal:** 无人工材料时从已有表读取数据，自动调用 LLM 生成二期周报第 4～6 章。

**Architecture:** 扩展现有 WeeklyOperationsScope，以冻结的自动来源 payload 兼容人工修订来源；复用事实构建、受控归纳、阶段 CAS 和模板。周期受理及预览共用自动读取，不新增并行报告流程或数据库表。

**Tech Stack:** FastAPI、SQLAlchemy、Pydantic、Dramatiq、Jinja、pytest。

**Spec:** [周报三节全自动生成](../specs/2026-11-09-weekly-operations-automatic.md)

## Global Constraints

- 指标由 SQL/Python 确定性计算，LLM 不修改数字。
- 外部 LLM 不位于数据库长事务；自动化测试只使用 Fake LLM / OSS 和 SQLite。
- 无人工确认前提、不新增自动确认记录；人工接口兼容。
- 当前分支不修改监测总 API / 原型文档，更新 change-note 和 README。
- 不依赖生成域，不把生成完成或追踪登记推断为自有投放成功。

## Review Focus

- 缺发布时间及跨项目作品不得计入本周发布登记（任务 1）。
- 排队期间作品改变不能影响该代，fresh 才纳入（任务 1/2）。
- 无上期数据时保留事实与不足说明，不生成方向性结论（既有回归、任务 2）。
- 旧快照解析、失败重试和已上传确认不得重算/重复调用（任务 2）。
- 预览无写入、无 LLM，与发布版本的来源口径一致（任务 2）。

## Task 1: 自动来源与冻结事实

**Files:** `backend/app/geo_monitoring/reports/weekly_operations_facts.py`、`backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py`。

**Interfaces:** `freeze_weekly_operations_scope(db, report, input_revision=None)` 支持自动来源；`build_weekly_operations_facts` 消费同一 scope，保持旧修订来源兼容。

- [x] 添加自动来源测试：本周/历史/缺时间/已删除/外项目作品的筛选、自动来源 roundtrip、hash 和受理后变更隔离。
- [x] 运行专项，确认因自动来源尚不支持而失败。
- [x] 扩展 scope 的自动 payload 与来源标识；批量读取追踪作品字段并冻结，复用统计与样例构建；自动展示不声称自有投放或完整台账。
- [x] 运行事实专项，确认旧修订与自动来源均通过。

## Task 2: 受理、LLM、预览与交付

**Files:** `backend/app/geo_monitoring/reports/periodic_service.py`、`backend/app/geo_monitoring/api/reports.py`、`backend/app/geo_monitoring/reports/weekly_operations_narrative.py`、`backend/app/geo_monitoring/agents/prompts.py`、`backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`、`backend/tests/geo_monitoring/reports/test_weekly_operations_report.py`。

**Interfaces:** 新建二期 weekly 无材料也冻结自动来源；运营 Worker 复用既有 `generate_weekly_operations_narrative`，无额外人工权限检查。

- [x] 添加无材料且确认关闭的接口/Worker测试，断言调用归纳 LLM、三节 HTML、无新增材料；添加 fresh、无材料预览与旧报告兼容测试。
- [x] 运行测试，确认原来的材料门槛导致失败。
- [x] 调整受理门槛及预览；模型输入/模板明确自动来源与建议身份，沿用降级、重试、hash 校验和旧快照。
- [x] 运行周报四个专项，再运行受影响周期报告/预览/再生/调度回归；仅根据实际失败调整兼容 fixture。

## Task 3: 文档与最终验证

**Files:** `README.md`、`docs/change-notes/weekly-operations-sections.md`。

- [x] 更新自动生成、配置仅控制兼容材料 POST、来源局限和发布后再生说明。
- [x] 核对 diff、文档引用、UTF-8、`git diff --check` 和最终状态。不存在 `.codegraph/`，跳过索引同步。
- [x] 汇报实际测试输出、LLM 测试使用 mock、测试环境部署需同步 API 与 worker-report；不自动部署或触发付费 smoke。

## 验证结果（2026-11-09）

- Red：无自动来源支持、无材料报告缺少扩展快照的 3 个测试先失败；无上期分组和不可比范围方向保护分别先失败后修复。
- 最终周报四专项：46 passed。
- 最终完整报告模块：715 passed，1 skipped（既有可选测试），2 条依赖弃用警告。
- 独立只读审查及末次边界复核：未发现 P0/P1/P2。
- 文档内部引用、16 个变更文件 UTF-8 与 git diff --check 通过。
- Windows 沙箱 socketpair 阻塞，改用获准的沙箱外运行完成本地 SQLite/Fake LLM/Fake OSS 测试；未调用真实模型或部署。
- 无 .codegraph/，跳过同步；未创建分支、提交、推送或 PR。
