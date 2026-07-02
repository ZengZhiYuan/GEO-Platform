# geo-third-party-collector 开发边界

**Worktree:** `.worktrees/geo-third-party-collector`  
**Branch:** `feat/geo-third-party-collector`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** 第三方采集、模力指数替换、ProviderBatch、callback、轮询兜底和采集凭证闭环。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-third-party-collector` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-third-party-collector`，或者需求主责不属于第三方采集与 Provider，立即停止任务并提示正确分支。
- 典型命中词：模力指数、Aidso、采集、provider、callback、polling、regionCode、screenshot、ProviderBatch、adapter、key pool。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- M 系列任务：Molizhishu client/adapter、registry、key pool、provider task/subTask、callback、polling、regionCode、screenshot。
- `collection_source=molizhishu` 的创建、执行、取消、重试和结果归一化。
- 采集任务生命周期、状态机、错误映射、ProviderBatch 数据结构。

## 可修改路径

- `backend/app/geo_monitoring/adapters/*`
- `backend/app/geo_monitoring/services/collection.py`
- `backend/app/geo_monitoring/services/provider_batches.py`
- `backend/app/geo_monitoring/repositories/provider_batches.py`
- `backend/app/geo_monitoring/api/provider_callbacks.py`
- `backend/app/geo_monitoring/api/runs.py` 中取消、重试、任务查询的采集相关逻辑
- `backend/app/worker/actors/collection.py`
- `backend/tests/geo_monitoring/adapters/*`
- `backend/tests/geo_monitoring/test_molizhishu_*.py`
- `backend/tests/worker/test_collection_actor.py`
- `docs/采集任务生命周期说明.md`
- `docs/Cursor模力指数API替换Aidso开发任务书.md` 的当前 Task 章节

## 共享文件规则

- `backend/app/geo_monitoring/models.py` 仅允许新增/调整采集、ProviderBatch、QueryTask、Answer 的 provider 字段，必须配套 Alembic migration。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改 Run、QueryTask、AIPlatform、metadata 中采集契约相关 schema。
- `backend/app/geo_monitoring/services/runs.py` 只改 Run 创建前的采集配置校验，不改调度策略。
- `docs/API接口文档.md` 只改 AI 平台、运行、任务、callback、错误码相关章节。

## 禁止范围

- 不改 Agent 分析指标和 LLM prompt。
- 不改报告模板和 PDF 渲染。
- 不改前端页面，除非另开接口契约说明并与前端 worktree 协调。
- 自动测试禁止访问真实模力指数接口；真实 smoke 必须显式手动确认费用风险。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/adapters backend/tests/geo_monitoring/test_molizhishu_collection.py backend/tests/geo_monitoring/test_molizhishu_provider_batch.py backend/tests/geo_monitoring/test_molizhishu_callback.py`
- 涉及 Run 创建校验时追加：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_runs.py`
- 涉及 DB 结构时追加 Alembic heads 与 upgrade SQL 检查。
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与生产就绪模块确认 provider runtime 状态字段，不重复实现 ready 输出。
- 与分析模块确认 Answer、Citation、BrandResult 落库字段不会破坏分析读取。
- 只新增 migration，不改历史 migration。
