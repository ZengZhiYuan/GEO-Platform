# geo-page-analytics 开发边界

**Worktree:** `.worktrees/geo-page-analytics`  
**Branch:** `feat/geo-page-analytics`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 数据大盘、对话记录、信源引用、竞品分析、评价标签和页面级聚合接口优化。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-page-analytics` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-page-analytics`，或者需求主责不属于页面级聚合与指标 API，立即停止任务并提示正确分支。
- 典型命中词：数据大盘、竞品分析、信源分析、对话记录、评价标签、趋势、页面聚合、dashboard、conversation、source analysis。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- 原型页面级聚合 API：dashboard、conversations、source analysis、competitor analysis、benchmarks、evaluation tags。
- 指标口径、筛选条件、分页、导出 CSV、趋势比较。
- 页面查询性能优化，避免 N+1，优先复用现有表和分析 JSON。

## 可修改路径

- `backend/app/geo_monitoring/api/dashboard.py`
- `backend/app/geo_monitoring/api/conversations.py`
- `backend/app/geo_monitoring/api/source_analysis.py`
- `backend/app/geo_monitoring/api/competitor_analysis.py`
- `backend/app/geo_monitoring/api/benchmarks.py`
- `backend/app/geo_monitoring/services/dashboard.py`
- `backend/app/geo_monitoring/services/conversations.py`
- `backend/app/geo_monitoring/services/source_analysis.py`
- `backend/app/geo_monitoring/services/competitor_analysis.py`
- `backend/app/geo_monitoring/services/evaluation_tags.py`
- `backend/app/geo_monitoring/services/benchmarks.py`
- `backend/app/geo_monitoring/services/exports.py`
- `backend/tests/geo_monitoring/test_dashboard_api.py`
- `backend/tests/geo_monitoring/test_conversations_api.py`
- `backend/tests/geo_monitoring/test_source_analysis_api.py`
- `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
- `backend/tests/geo_monitoring/test_evaluation_tags_api.py`
- `backend/tests/geo_monitoring/test_benchmarks_api.py`

## 共享文件规则

- `backend/app/geo_monitoring/analysis/*` 可新增纯函数供页面聚合复用，但不得改变采集落库语义。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改页面聚合响应 schema。
- `docs/API接口文档.md` 只改看板、AI 对话记录、信源引用分析、竞品分析、导出相关章节。
- `docs/原型功能_API映射整合精简版.md` 只标注本模块页面缺口覆盖状态。

## 禁止范围

- 不改 Run 创建、采集执行、ProviderBatch、Agent LLM 配置。
- 不新增大表缓存页面聚合结果，除非先形成单独迁移方案。
- 不让 LLM 生成确定性 KPI、排名、比率或趋势数值。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_dashboard_api.py backend/tests/geo_monitoring/test_conversations_api.py backend/tests/geo_monitoring/test_source_analysis_api.py backend/tests/geo_monitoring/test_competitor_analysis_api.py backend/tests/geo_monitoring/test_evaluation_tags_api.py backend/tests/geo_monitoring/test_benchmarks_api.py`
- 涉及底层指标函数时追加：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/analysis`
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与报告模块确认指标口径一致，避免页面和报告展示同一指标但计算不同。
- 与 Agent 分析模块确认只消费分析结果，不把页面聚合逻辑塞进 Agent 节点。
- 趋势比较必须限定同一 Prompt 集版本。
