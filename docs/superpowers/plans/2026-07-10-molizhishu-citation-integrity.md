# 模力指数引用完整性修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 仅在模力指数 completed 结果中持久化答案，并保留上游引用编号和摘要字段。

**Architecture:** Adapter 与 ProviderBatch 轮询统一将非 completed 状态转换为 pending。Adapter 将选定来源列表的 provider `index` 归一化为 `citation_no`；CollectionService 仅在模力指数答案上使用该编号，其他来源保留顺序编号。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、pytest、respx。

## Global Constraints

- `citationList` 非空时不合并 `referenceList`。
- 不回填历史 Answer。
- 不新增数据库迁移。
- 测试使用 `backend/.venv/bin/python -m pytest`，单次执行上限 60 秒。

---

### Task 1: 编写引用归一化和状态门禁回归测试

**Files:**
- Modify: `backend/tests/geo_monitoring/adapters/test_molizhishu.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_collection.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`
- （无需修改）`backend/tests/geo_monitoring/test_molizhishu_callback.py`：callback 路径在 M10 已是 completed-only，processing 结果本就抛 `MolizhishuPendingError`，本次不引入新行为，故未改动。

- [x] 为 processing 且含 answerContent 的 Adapter 结果写测试，期望抛出 `MolizhishuPendingError`。
- [x] 为 citationList/referenceList 同时存在写测试，期望仅返回 citationList，并保留其中的 `index`。
- [x] 为 citationList 的 summary 写测试，期望写入 `quoted_text`。
- [x] 为单任务和 ProviderBatch 的 processing 结果写测试，期望不创建 Answer；后续 completed 结果才写入 Answer。
- [x] 运行新增测试，确认现有实现因提前落库、丢 index 或丢 summary 而失败。

### Task 2: 实现 completed 门禁与引用映射

**Files:**
- Modify: `backend/app/geo_monitoring/adapters/molizhishu.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`

- [x] 让 Adapter 和 ProviderBatch 轮询将所有非 completed 状态转换为 `MolizhishuPendingError`。
- [x] 在两类列表映射中读取有效正整数 provider `index` 并输出 `citation_no`；未提供时维持原顺序编号兼容性。
- [x] 让 citationList 摘要按 `snippet`、`summary` 映射。
- [x] 持久化模力指数引用时使用 `citation["citation_no"]`；其他采集源继续使用顺序编号。
- [x] 运行 Task 1 测试，确认通过。

### Task 3: 文档与回归验证

**Files:**
- Create: `docs/change-notes/M8-citation-persistence.md`

- [x] 记录新结果只在 completed 落库、citation_no 对应 provider index、列表优先级不变。
- [x] 在变更说明中记录 citation_no 是上游引用标签而非连续序号；本分支缺少 `docs/API测试文档.md`，不创建替代文件。
- [x] 运行 Adapter、Collection、Callback 和 ProviderBatch 专项测试。
- [x] 运行 `backend/tests/geo_monitoring` 回归：852 passed, 1 skipped。CodeGraph 同步：仓库未初始化 `.codegraph/`，按 AGENTS.md 跳过。
