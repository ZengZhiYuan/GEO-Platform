# geo-report-export 开发边界

**Worktree:** `.worktrees/geo-report-export`  
**Branch:** `feat/geo-report-export`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** Markdown、HTML、PDF 报告生成、存储、下载、清理和导出体验优化。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-report-export` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-report-export`，或者需求主责不属于报告与导出，立即停止任务并提示正确分支。
- 典型命中词：报告、PDF、HTML、Markdown、下载、导出、报告存储、renderer、storage、report actor。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- 报告上下文组装、Markdown/HTML/PDF 渲染、文件存储与过期清理。
- 报告 API、report worker、报告下载安全。
- CSV/文件导出公共能力，仅限与报告或页面导出复用有关的工具函数。

## 可修改路径

- `backend/app/geo_monitoring/reports/*`
- `backend/app/geo_monitoring/templates/report/*`
- `backend/app/geo_monitoring/api/reports.py`
- `backend/app/geo_monitoring/services/exports.py`
- `backend/app/worker/actors/report.py`
- `backend/tests/geo_monitoring/reports/*`
- `backend/tests/geo_monitoring/test_answer_export_api.py`
- `backend/tests/worker` 中 report 相关测试
- `docs/API接口文档.md` 中报告与下载章节

## 共享文件规则

- `backend/app/geo_monitoring/services/analysis.py` 只读分析结果结构，不在本模块改分析执行逻辑。
- `backend/app/geo_monitoring/services/dashboard.py`、`source_analysis.py`、`competitor_analysis.py` 如需复用指标，优先调用现有函数，不复制计算口径。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改报告元数据、导出响应相关 schema。
- 涉及报告目录配置时与 `geo-prod-readiness` 协调 `.env.example` 和 readiness 输出。

## 禁止范围

- 不改采集落库、Agent LLM prompt、页面 API 筛选语义。
- 不新增或修改确定性指标口径，除非同时更新页面聚合模块。
- 不在报告文件名、日志或下载响应中暴露 token 或敏感路径。

## 测试与验收

- 普通范围：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports`
- Windows 报告存储测试建议提权并使用：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/reports --basetemp .pytest-tmp`
- 涉及导出时追加：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_answer_export_api.py`
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与页面聚合模块确认报告指标与页面指标口径一致。
- 与 Agent 分析模块确认报告消费的 insight/recommendation 字段向后兼容。
- 合并前清理 `.pytest-tmp`，确认报告测试产物未进入 git。
