# geo-project-config 开发边界

**Worktree:** `.worktrees/geo-project-config`  
**Branch:** `feat/geo-project-config`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 项目、品牌、Prompt、核心词、监测设置、草稿、平台元数据等配置域能力优化。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-project-config` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-project-config`，或者需求主责不属于项目配置域，立即停止任务并提示正确分支。
- 典型命中词：项目、品牌、Prompt、核心词、监测设置、创建向导、草稿、平台元数据、monitor setup、prompt library。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- 项目管理、创建向导、编辑配置、草稿恢复、删除前检查。
- 品牌/竞品/别名、核心词、Prompt set/version、Prompt 词库。
- 平台展示 metadata、平台候选项、配置保存时的基础校验。

## 可修改路径

- `backend/app/geo_monitoring/api/projects.py`
- `backend/app/geo_monitoring/api/project_overview.py`
- `backend/app/geo_monitoring/api/project_drafts.py`
- `backend/app/geo_monitoring/api/monitor_setup.py`
- `backend/app/geo_monitoring/api/brands.py`
- `backend/app/geo_monitoring/api/core_keywords.py`
- `backend/app/geo_monitoring/api/prompts.py`
- `backend/app/geo_monitoring/api/prompt_library.py`
- `backend/app/geo_monitoring/api/platforms.py`
- `backend/app/geo_monitoring/api/metadata.py`
- `backend/app/geo_monitoring/services/projects.py`
- `backend/app/geo_monitoring/services/project_overview.py`
- `backend/app/geo_monitoring/services/project_drafts.py`
- `backend/app/geo_monitoring/services/monitor_setup.py`
- `backend/app/geo_monitoring/services/brands.py`
- `backend/app/geo_monitoring/services/core_keywords.py`
- `backend/app/geo_monitoring/services/prompts.py`
- `backend/app/geo_monitoring/services/prompt_library.py`
- `backend/app/geo_monitoring/services/platforms.py`
- `backend/app/geo_monitoring/services/metadata.py`
- `backend/app/geo_monitoring/repositories/projects.py`
- `backend/app/geo_monitoring/repositories/project_drafts.py`
- `backend/app/geo_monitoring/repositories/brands.py`
- `backend/app/geo_monitoring/repositories/core_keywords.py`
- `backend/app/geo_monitoring/repositories/prompts.py`
- `backend/app/geo_monitoring/repositories/prompt_library.py`
- `backend/app/geo_monitoring/repositories/platforms.py`
- `backend/tests/geo_monitoring/test_projects.py`
- `backend/tests/geo_monitoring/test_project_overview_api.py`
- `backend/tests/geo_monitoring/test_project_drafts_api.py`
- `backend/tests/geo_monitoring/test_monitor_setup.py`
- `backend/tests/geo_monitoring/test_brands.py`
- `backend/tests/geo_monitoring/test_core_keywords.py`
- `backend/tests/geo_monitoring/test_prompts.py`
- `backend/tests/geo_monitoring/test_platforms.py`
- `backend/tests/geo_monitoring/test_metadata_api.py`

## 共享文件规则

- `backend/app/geo_monitoring/models.py` 仅允许修改项目配置域模型字段，必须配套 Alembic migration。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改项目、品牌、核心词、Prompt、metadata、monitor setup、draft schema。
- `backend/app/geo_monitoring/services/runs.py` 仅可读取配置域状态，不在本 worktree 改 Run 状态机。
- `docs/API接口文档.md` 只改项目、品牌、核心词、Prompt、监测设置、平台元数据章节。

## 禁止范围

- 不改采集执行和 ProviderBatch。
- 不改 Agent 分析、页面聚合指标、报告渲染。
- 不恢复历史内容生产业务域。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_projects.py backend/tests/geo_monitoring/test_project_overview_api.py backend/tests/geo_monitoring/test_project_drafts_api.py backend/tests/geo_monitoring/test_monitor_setup.py backend/tests/geo_monitoring/test_brands.py backend/tests/geo_monitoring/test_core_keywords.py backend/tests/geo_monitoring/test_prompts.py backend/tests/geo_monitoring/test_platforms.py backend/tests/geo_monitoring/test_metadata_api.py`
- 涉及 DB 结构时追加 Alembic heads 与 upgrade SQL 检查。
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与采集模块确认平台 DB enabled 与 runtime configured 的职责边界。
- 与前端模块确认创建向导、编辑配置所需字段名称稳定。
- Prompt 版本变化不得破坏趋势同版本比较口径。
