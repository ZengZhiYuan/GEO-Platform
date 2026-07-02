# geo-agent-analysis 开发边界

**Worktree:** `.worktrees/geo-agent-analysis`  
**Branch:** `feat/geo-agent-analysis`  
**Base:** 本地 `main`（创建时为 `e907dda9dab9b814db260a88a7c6c4948b45a95f`）  
**目标:** Agent LLM、分析编排、AI 生成、分析失败降级和确定性指标/LLM 洞察边界。

## 任务入口分支守卫

- 本 worktree 只允许在 `feat/geo-agent-analysis` 上执行开发任务；Agent 接到任务后必须先执行 `git branch --show-current`。
- 若当前分支不是 `feat/geo-agent-analysis`，或者需求主责不属于 Agent 分析与 AI 生成，立即停止任务并提示正确分支。
- 典型命中词：Agent、LLM、AI 生成、分析洞察、LangGraph、prompt、降级、FakeLLM、usage、token。
- 判断顺序：用户明确指定分支 > 需求关键词 > 主要修改路径 > 本文件“可修改路径”。
- 不匹配回复格式：`当前分支 <current> 不匹配该需求；请切换到 <target_branch>（<target_worktree>）后执行。判断依据：<关键词或主要修改路径>。`

## 主责范围

- Agent LLM 配置、客户端、prompt、LangGraph 节点和分析 worker。
- 分析运行入口、Agent 执行审计、LLM 失败脱敏、耗时/usage 观测。
- AI 生成品牌词、竞品、问题的真实 LLM 模式与规则 fallback。
- 确定性指标和 LLM 洞察分层：LLM 不生成或修改确定性统计指标。

## 可修改路径

- `backend/app/geo_monitoring/agents/*`
- `backend/app/geo_monitoring/services/analysis.py`
- `backend/app/geo_monitoring/services/ai_generation.py`
- `backend/app/geo_monitoring/api/analysis.py`
- `backend/app/geo_monitoring/api/ai_generation.py`
- `backend/app/worker/actors/analysis.py`
- `backend/tests/geo_monitoring/agents/*`
- `backend/tests/geo_monitoring/test_analysis_api.py`
- `backend/tests/geo_monitoring/test_ai_generation_api.py`
- `backend/tests/worker/test_analysis_actor.py`

## 共享文件规则

- `backend/app/geo_monitoring/analysis/*` 只改可复用确定性计算函数；若页面聚合需要同一逻辑，先抽到小函数，避免双方改同一大函数。
- `backend/app/geo_monitoring/schemas.py` 仅允许修改 Analysis、AgentExecution、AI generation 出入参。
- `backend/app/core/config.py` 只允许新增 Agent LLM 配置项；生产 fail-fast 由 `geo-prod-readiness` 负责。
- `docs/API接口文档.md` 只改分析与 AI 生成章节。

## 禁止范围

- 不改采集 adapter、callback、ProviderBatch 批处理逻辑。
- 不改报告模板，只保证分析 JSON 与报告消费结构稳定。
- 不改项目配置域 CRUD。
- 不在测试以外使用 Fake LLM 或 test URL/key 作为生产兜底。

## 测试与验收

- `backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/agents backend/tests/geo_monitoring/test_analysis_api.py backend/tests/geo_monitoring/test_ai_generation_api.py backend/tests/worker/test_analysis_actor.py`
- 若改动确定性指标函数，追加：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/analysis`
- 改动 `backend/` 源码且测试通过后执行：`codegraph status`、`codegraph sync`、`codegraph status`

## 合并前检查

- 与采集模块确认 Answer/Citation 输入结构未被假设成单一 provider。
- 与报告模块确认 `analysis_json`、platform insights、recommendations 字段兼容。
- 与生产就绪模块确认 Agent LLM 缺配置时的错误类型和脱敏信息一致。
