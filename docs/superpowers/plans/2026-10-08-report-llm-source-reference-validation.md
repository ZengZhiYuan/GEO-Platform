# 报告 LLM 信源指向校验修复计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 解决单信源建议因 `how_to_optimize` 未点名信源而直接失败的问题，并保留严格校验与检查点恢复。

**Architecture:** 复用现有单问题生成、平台定向修正、失败审计与检查点流程。提示词明确要求 `problem` 和 `how_to_optimize` 各自包含信源键；平台非法或信源未点名共用每个问题至多一次的修正机会，最终不合法仍失败，失败原文只进入现有脱敏审计。

**Tech Stack:** Python、Pydantic、pytest、SQLAlchemy。

**Spec:** 本次用户要求与此前诊断；既有边界见 [平台允许列表与修正](../../change-notes/competitive-periodic-v2-platform-allowlist-retry.md)。

## Global Constraints

- 当前 `test` 为起点；使用历史 `dev-fix/zzy-...` 命名，新分支提交后同步到 `origin`，不合并。
- 不改 API、数据库结构、schema 2.0、前端及报告第 1/2 章指标。
- 保留合法信源名称兼容、严格平台允许列表、跨问题去重、成功项检查点和失败不交付缺项产物。
- 测试只使用 SQLite、mock/fake LLM；Python 命令使用 `backend/.venv`。

## Review Focus

- 第一项合法、第二项漏写信源时，修正只作用于第二项；双次失败保留第一项。
- 平台错误和信源错误交替出现时，不能叠加成三次调用。
- 修正输出仍要经过全部质量校验，不能自动拼接域名或丢弃非法平台。
- 无候选或无监测平台不增加无意义的修正调用。
- 最终失败可按报告与请求追踪；审计开关关闭或写入失败不改变业务异常。

## Task 1: 提示词、定向修正与失败审计

**Files:**
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Modify: `backend/app/geo_monitoring/reports/report_source_optimization.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`
- Test: `backend/tests/geo_monitoring/agents/test_prompts.py`

**Interfaces:** 保持 `generate_report_source_optimization_issue(...)` 签名及输出不变；复用 `build_llm_failure_sink` 和 `LLMCallFailureRecord`。

- [x] 添加失败测试：提示词两个字段各自点名；未点名经一次修正成功；双次失败；平台与信源交替错误最多两次；审计可追溯且写入失败不遮蔽原错误。
- [x] 运行新增测试，确认因缺失行为失败。
- [x] 升级 detail 提示词版本；补充信源修正指令；复用现有重试边界；最终语义校验失败写现有审计。
- [x] 运行报告信源优化与提示词测试。

## Task 2: 检查点回归、文档与交付

**Files:**
- Test: `backend/tests/geo_monitoring/reports/test_storage.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py`
- Modify: `README.md` 报告 LLM 段落
- Create: `docs/change-notes/report-llm-source-reference-validation.md`

**Interfaces:** 继续复用既有检查点；已成功项不重调，最终失败项不落 `issues`。

- [x] 用 fake LLM 覆盖修正成功、修正失败保留检查点及重新执行仅补缺失项；先验证新增成功用例在修复前失败。
- [x] 回归报告存储、周期报告 API 与失败审计相关模块。
- [x] 更新说明与变更记录，校验引用、UTF-8 与最终 diff。
- [x] CodeGraph `status → sync → status`，请求独立只读审核并处理有效问题。
- [ ] 提交本地分支；推送 `origin` 同名分支（首次推送创建），核对两端提交一致。

## 验证与审核结果

- 新增测试在旧实现上验证失败；核心专项 88 项通过，报告 API / LLM 客户端 / 失败审计回归 103 项通过。
- 独立审核未发现 P0/P1；两项 P2 审计精度限制已在 [变更记录](../../change-notes/report-llm-source-reference-validation.md) 中明确。
- 最后一项是 Git 交付操作，提交/推送后以实际 Git 状态及交付消息核对，不再为更新计划勾选追加提交。
