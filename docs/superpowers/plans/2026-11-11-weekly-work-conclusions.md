# 周报工作说明精简 Implementation Plan

> 按用户本次要求直接实施并验证，不创建分支、提交或 PR。

**Goal:** 工作说明以数据变化形成判断，精简叙述，仅保留支撑结论的关键数据。

**Architecture:** 复用冻结事实、三模块归纳和现有渲染出口。工作模块用受控事实键选择重点指标和简短解释；程序生成方向与对应数据，旧快照和降级路径也使用精简摘要。

**Tech Stack:** Python、Pydantic、pytest、现有 HTML 周报模板。

**Spec:** 用户本次说明及截图（参考表达方式，不复制业务事实）。

## 约束与检查重点

- 不改变 API、数据库、前端或三模块并发机制。
- 数字和方向始终绑定对应事实键，不允许模型复用其它指标数字。
- 不可比、无分母、部分引用覆盖及水位不能因精简被隐藏。
- 多基准方向相反时分别表述；回答元素不推断平台机制或投放因果。
- 旧快照只读兼容；未生成模型结论时仍提供确定性判断。

## Task 1: 受控结论与展示

**Files:** `backend/app/geo_monitoring/agents/schemas.py`、`prompts.py`、`backend/app/geo_monitoring/reports/weekly_operations_narrative.py`、对应 narrative/report 测试。

- [x] 添加重点选择、同组两基准、非法键/数字、不可比及降级精简测试，确认目标行为缺失导致失败。
- [x] 增加可选 `chapter4_insights`（最多三项），每项以同平台同意图的事实键、指标名和短解释构成。
- [x] 校验引用归属与解释，程序生成方向和数值；压缩发布概况、引用效果、回答元素，保留必要范围限制。
- [x] 更新工作模块 Prompt，仅其升级版本；兼容旧 points/summary 和冻结 sections。
- [x] 运行专项和报告相关回归；检查最终 HTML 中结论与数据同段、无重复指标明细。

## Task 2: 交付说明与验证

**Files:** `docs/change-notes/weekly-operations-sections.md`、`README.md`。

- [x] 记录行为、兼容、部署及测试影响，更新 README 的现行说明。
- [x] 检查引用、UTF-8、`git diff --check`、最终 diff 与工作树范围。无 CodeGraph 索引，跳过同步。

## 验证记录

- 新能力首次运行：10 项测试因字段缺失和摘要未精简失败；补充反向基准与证据边界：3 项目标测试失败，完成对应实现后通过。
- 执行 `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_weekly_operations_narrative.py backend/tests/geo_monitoring/reports/test_weekly_operations_report.py backend/tests/geo_monitoring/reports/test_weekly_answer_elements.py backend/tests/geo_monitoring/reports/test_weekly_operations_facts.py --basetemp .pytest-tmp-work-final`：102 passed，2 项依赖弃用警告。
- Windows 沙箱内 asyncio 创建本地 socketpair 时阻塞，经堆栈确认后在获准的沙箱外运行同一测试；无真实 LLM、OSS 或付费 smoke。
