# 周报目录下分点总结 Implementation Plan

> **For agentic workers:** 本次按用户明确要求在当前工作树直接实施；按下方任务执行 Red-Green，不创建、提交或推送分支。

**Goal:** 将工作说明、大模型变化情况、下周工作重点改为目录下面的三组分点总结，不再新增第 4/5/6 章或使用表格展示这三部分。

**Architecture:** 复用自动取数、事实快照及现有运营归纳 LLM。输出 schema 增加可选的工作/模型总结点，保留旧摘要、分组和建议；在统一渲染出口将新旧 sections 转为文字总结，兼容已有 sections_ready 快照及无 LLM 预览。

**Tech Stack:** Pydantic、现有 Agent LLM、Jinja、pytest、Playwright 本地视觉验收。

**Spec:** 本文「规格」为本次用户要求的实现边界。

## 规格

- 顺序为目录 → 工作说明 → 大模型变化情况 → 下周工作重点 → 原第 1 章；三组使用无章节编号的小标题和多条总结文字。
- 三组无 table、图表或新增目录锚点；原第 1～3 章及目录三个条目保留。
- 正常出报使用现有 LLM 调用生成工作/模型解释性分点归纳和工作建议，不引入人工输入或额外模型调用。数字、趋势和统计范围句始终由程序从冻结字段生成；模型解释不复述数值或趋势结论，样本/口径不足说明不能被模型省略。
- 新字段可选，旧模型结果/旧已冻结 sections 可经同一只读转换器生成总结；不写回旧快照、不自动改变已上传文件。
- LLM 缺失或预览时自动将现有确定性事实、对比结果和建议转为文字，零值、无分母、不可比及样本不足不误导。
- 截图仅作排版参考，不能将截图中的品牌、数字或平台机制断言当项目事实。

## Global Constraints

- 继续以 SQL/Python 计算指标，LLM 不修改指标；不触发真实付费 smoke。
- 无需数据库迁移或 API 入参改动；只更新监测 change-note、README 和本计划。
- 所有文本由 Jinja autoescape 处理，旧章节数据继续保留在内部审计快照。

## Review Focus

- 旧 sections_ready 缺少总结点仍可渲染；不重新调用模型（任务 1/2）。
- 缺少 LLM 和不可比数据有明确文字，数值 0 不能误显示为空（任务 1）。
- 新模型总结点继续拒绝虚构数字、私有 URL 和机制确认（任务 1）。
- HTML 中三组在目录与 s1 之间，且不再存在 s4～s6/总结表格（任务 2）。
- 长中文、多点列表在桌面/窄屏/打印样式下无溢出（任务 3）。

## Task 1: 分点输出与新旧数据转换

**Files:** `backend/app/geo_monitoring/agents/schemas.py`、`agents/prompts.py`、`reports/weekly_operations_narrative.py`、`backend/tests/geo_monitoring/reports/test_weekly_operations_narrative.py`。

- [x] 先添加测试：新分点输出及安全校验、旧 sections 的确定性数字转换、缺证据和不可比说明；运行确认缺实现失败。
- [x] 增加可选 `chapter4_points` / `chapter5_points`，复用既有文本安全校验；调整 Prompt 为分点总结。实现 `build_weekly_operations_summary(sections)`，统一处理新点和旧事实/分组/行动。
- [x] 验证 narrative 专项通过。

## Task 2: 目录下布局

**Files:** `reports/competitive_periodic_renderer.py`、`templates/report/competitive_periodic_v2.html.j2`、`backend/tests/geo_monitoring/reports/test_weekly_operations_report.py`。

- [x] 先添加 HTML 位置、无表格、无额外目录项测试；运行确认旧布局失败。
- [x] 渲染时只读转换 sections，在目录下输出三组总结；移除尾部三章和目录项，保留其余模板。
- [x] 更新旧展示断言并验证 Worker、自动出报、预览、旧快照及 escaping 回归。

## Task 3: 文档与验收

- [x] 更新 README 与 `docs/change-notes/weekly-operations-sections.md` 的当前布局说明。
- [x] 用本地合成数据渲染 HTML，检查桌面/窄屏/打印布局并输出可查看样例。
- [x] 运行受影响报告回归、文档引用与 UTF-8 检查、`git diff --check`；源码无现有 CodeGraph 索引，跳过同步。

## 验证结果（2026-11-09）

- 新功能 Red：9 项总结输出/位置/安全测试因旧实现缺失而失败，随后实现通过。
- 审查发现的数字串用/方向反转、样本不足与引用范围丢失分别补充失败复现后修复；中文百分比/趋势同义表达也先失败后修复。
- 报告模块及 Agent Prompt/LLM 回归：796 passed、1 skipped、2 条依赖弃用警告。
- 末次中文表达保护修改后，直接受影响的归纳/Worker/预览/Prompt/LLM 专项：104 passed。
- 独立只读审查发现的 3 项 P1、1 项 P2 全部关闭，约定范围无剩余 findings。
- 离线合成 HTML：桌面 1440px、窄屏 390px、打印样式 794px 均为 3 组标题/11 条文字/0 张总结表格，无横向溢出，已查看截图。未调用真实模型/OSS，未执行付费 smoke。
- UTF-8、文档内部引用、git diff --check 通过；不存在 .codegraph/，跳过同步。
- 未创建/切换分支、提交、推送或部署。
