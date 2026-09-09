# competitive_periodic_v2 分项建议与业务文案清理

日期：2026-08-31
分支：dev-fix/zzy-update_report_template
设计：`docs/superpowers/plans/2026-08-31-competitive-periodic-v2-itemized-advice-quality.md`
（对 `docs/superpowers/specs/2026-08-24-competitive-periodic-v2-report-llm-analysis-design.md` 的增量修订）

## 背景与契约变化

二期竞争周期报告第 3 章此前在一次整章 LLM 调用中同时生成总体分析、优先级行与逐信源
策略，报告正文与 LLM 事实包仍可能暴露 `partial` / `completed` / `query_scope` 等技术
范围状态，3.1 与 3.2 各自维护一套问题/建议文案（`core_problem` / `source_problem`、
`expected_metric`），存在重复或矛盾风险，且「建议目标」标签会误导为已实现指标。

本次变更：

1. **作品引用口径固定**：报告作品引用章节（2.x 与 3.4 总结）统一使用报告选中 Run
   的稳定去重并集（当前周期 + 上一周期已选 Run，按报告时间窗过滤 `business_at`），
   实时与冻结路径一致；底层通用作品引用服务、公共 API 与 ObservationScope 契约不变。
2. **技术状态不再进入 LLM 输入或报告正文**：事实包升级为 Schema `2.0`，删除
   `chapter1_metrics.data_completeness`、`chapter2_work_citations.query_scope`、
   候选 `data_scope` 与 `report.data_completeness`；底层 context / API 审计字段保留。
3. **调用方式从一次整章调用改为「一次规划 + 每问题一次 detail」**：
   - 规划调用（`report_source_optimization_plan`）只输出 `overall_analysis` 与
     `issue_plan[{source_key, priority}]`；
   - 每个优化问题一次独立调用（`report_source_optimization_issue`），只接收全局最小
     事实、单个候选信源、该问题优先级与已使用文案摘要，只生成「问题、怎么优化、
     发什么文章、预期上升平台、建议」五项内容；
   - 单个 detail 请求不含其他候选信源数据；调用数为 `1 + N`（N ≤ 20）。
4. **3.1 与 3.2 复用同一 `issues` 对象**：新持久化结果为 Schema `2.0` JSON 检查点
   （`status: in_progress / complete` + `issue_plan` + `issues`），Jinja2 只消费统一
   `issues` 列表，不再维护两套问题/建议文案。
5. **fail-closed 内容质量校验**：每个 detail 输出保存前依次校验 Pydantic 结构/长度/
   `extra=forbid`、`source_key` 候选边界、`expected_platforms` 为本报告监测平台非空
   子集、空话/占位/禁用技术状态词/绝对承诺、NFKC+大小写+空白+标点归一后的重复句与
   长度 ≥ 8 的重复分句（问题内部及跨问题）、问题必须点名信源与事实短板、优化含明确
   执行动作、文章方向 1～3 条互不重复、建议使用建议语气。校验错误日志只记录字段名与
   错误类别，不记录 LLM 原文、域名、Prompt、密钥或 token。
6. **JSON 检查点与失败恢复**：planner 成功后保存 `in_progress` 检查点；每个问题校验
   成功后立即追加并短事务提交；报告重试复用 planner 与已完成问题，只调用缺失问题；
   任一问题失败时报告进入既有 `failed` 状态，不渲染、不上传缺项 PDF；PDF/OSS 重试
   不重复调用已完成 LLM；LLM 客户端在同一事件循环 `finally` 中显式关闭。
7. **渲染出口最终防线**：`render_competitive_html()` 返回前校验业务可见禁用词
   （`partial` / `completed` / `query_scope` / 「查询范围为」/「引用查询范围部分可用」/
   「建议目标」/「模板：competitive_periodic_v2」），预览与正式 PDF 共用同一出口；
   与 Prompt 输出校验复用同一个 `REPORT_FORBIDDEN_VISIBLE_TERMS` 常量，不维护两套词表。
8. **展示文案**：3.1 表头「核心问题」→「问题」、「预期拉动平台」→「预期上升平台」、
   「建议目标」→「建议」；3.2 行名「信源问题」→「问题」、「预期上升的平台」→
   「预期上升平台」、「建议目标」→「建议」；删除建议单元格中的重复「建议目标」Tag；
   第 3 章说明改为“信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于
   第 1、2 章事实生成；建议仅供后续优化执行参考。”；页脚保留来源列表，删除
   「· 模板：competitive_periodic_v2」。

## 历史兼容（只读）

- 已保存 Schema `1.0` 结果按 `source_key` 只读连接 `priority_rows` 与
  `source_strategies`：`problem` 优先取 `source_problem`、缺失时取 `core_problem`；
  `recommendation` 优先取策略 `expected_metric`、缺失时取优先级行 `expected_metric`。
- 历史 JSON 与历史 PDF 文件均不批量改写、不回写；历史正文若命中新禁用词，渲染出口
  最终防线仍拒绝交付（不静默放行）。

## 无变化项

- 无 API、数据库、前端和迁移变化；不新增配置项；一期 `structured` 与单 Run 报告不变。
- 公共作品引用 API 与通用 ObservationScope 契约不变。

## 调用量与运维影响

- Worker 每份报告 LLM 调用次数、时延与成本随问题数线性增加（`1 + N` 次调用）。
- 建议监控每份报告的问题数、detail 失败率与总耗时；任一问题失败即整份报告失败，
  重试只补缺失问题（已付费的问题不会重复调用）。

## 测试

实际执行（全部通过）：

```text
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/agents/test_prompts.py
  backend/tests/geo_monitoring/reports/test_report_source_optimization.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_sources.py
  backend/tests/geo_monitoring/reports/test_storage.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py
  backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py
  backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py
  --basetemp .pytest-tmp        # PASS

backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports --basetemp .pytest-tmp   # PASS

git diff --check                 # 无输出
```

Fake LLM 生成的 HTML/PDF 可见文案验收：不含 `partial` / `completed` / `query_scope` /
「查询范围为」/「建议目标」/「模板：competitive_periodic_v2」；一个规划问题对应且只
对应一个 detail request；3.1 与 3.2 同一问题内容一致。
