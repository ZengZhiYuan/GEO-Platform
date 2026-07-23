# 线上版本代码优化整改完成记录

> **当前状态（2026-07-17）：** O0–O7、O9–O10 已完成并形成生产后端基线；O8 前端管理端产品化已决定搁置，不再实施。本计划没有待执行开发任务，仅保留完成基线与历史审计记录。

**Goal:** 记录生产整改的完成基线与 O8 搁置决策，防止重复实施历史任务。

**Architecture:** 保留 FastAPI / SQLAlchemy / Dramatiq / APScheduler / LangGraph 结构；生产基线已包含安全清理、配置前置校验、真实 provider / Agent 闭环、鉴权租户、部署观测与分层 smoke。前端现有代码仅维持当前状态，不再按 O8 扩展管理端工作流。

**Tech Stack:** Python, FastAPI, Pydantic Settings, SQLAlchemy 2.0, Alembic, Redis, Dramatiq, APScheduler, LangGraph, OpenAI-compatible / DashScope Agent LLM, httpx, React 18, Vite, Ant Design.

---

## 一、整改结论摘要

结论：本计划定义的非前端任务均已完成；前端 O8 已搁置并退出当前产品路线，因此本计划整体结束。

当前维护口径：

1. 后端生产基线以当前代码、自动化测试、README、API 文档和采集生命周期为准，本计划不再作为重复开发入口。
2. 自动化测试继续使用 Stub broker、mock HTTP 与 Fake Agent LLM；生产环境由配置校验、ready / preflight 和真实 smoke 门禁隔离测试配置。
3. 真实第三方调用和上线 smoke 仍需显式启用、保护凭证并确认费用风险；“任务已完成”不代表每次发布可跳过验收。
4. O8 不再作为待办；项目按生产后端/API 版本定位，不能宣称前端管理端工作流已产品化完成。

---

## 二、整改前发现分类（历史审计快照）

以下内容记录 2026-06-30 制定计划时的审计依据。非前端整改任务已经完成，但表格保留原始审计措辞，不代表当前实现状态或仍需逐项整改；当前事实必须回到代码、测试与现行文档确认。

### A. 仅用于 MVP 或阶段性占位的模块

| 模块 | 文件 | 审计时状态 | 线上风险 |
|---|---|---|---|
| AI 生成品牌词 / 竞品 / 问题 | `backend/app/geo_monitoring/services/ai_generation.py` | 文档与代码均说明为 MVP 确定性规则；固定词库、通用竞品、五类问题模板 | 用户以为是“AI 生成”，实际不调用 Agent LLM，覆盖行业极窄 |
| 高频评价标签 | `backend/app/geo_monitoring/services/evaluation_tags.py` | `cluster_method=rule`，关键词规则聚类 | 可解释但不智能，复杂语义与新行业效果有限 |
| 管理端首页 | `frontend/src/pages/MonitoringHomePage.tsx` | 仅显示“基础架构已就绪”，页面后续接入 | 不是可用管理端，线上只适合作后端 API 版本 |
| 当前项目偏好 | `docs/API接口文档.md` | 因 MVP 无用户认证而延后 | 多用户/多租户场景不可用 |
| 鉴权与用户体系 | `docs/API接口文档.md` | 明确当前业务接口未配置鉴权 | 线上 P0 安全缺口 |
| 竞品基准卡 | `docs/API接口文档.md` | 行业均值等为 `static_config` | 运营指标可能被误认为真实行业基准 |

### B. 仅为 mock 测试或最小验证而存在的模块

| 模块 | 文件 | 审计时状态 | 是否可保留 |
|---|---|---|---|
| Stub broker | `backend/tests/**`, `backend/app/worker/broker.py` | pytest 默认 `DRAMATIQ_BROKER=stub`；生产 `.env` 为 redis | 测试可保留，生产需禁止 stub |
| Fake Agent LLM | `backend/tests/geo_monitoring/agents/test_graph.py` 及引用测试 | 用于分析链路测试 | 测试可保留，生产路径不可兜底到假配置 |
| respx mock 平台 HTTP | `backend/tests/geo_monitoring/adapters/*`, `test_molizhishu_*` | 单元测试不访问真实 API | 正确做法，应保留 |
| e2e mock 流水线 | `backend/tests/e2e/test_monitoring_mvp.py` | mock 平台 + Fake Agent | 可保留为快速回归，但需要新增真实 smoke 分层 |
| 手工厂商脚本 | `backend/app/test/*.py` | 手工测试/逆向研究脚本混入 app 包 | 不应进入生产镜像；Kimi 脚本含硬编码凭证，必须清理 |
| 旧 worker 空入口 | `backend/app/workers/*` | 历史兼容/空 bootstrap；正式部署用 `app.worker.actors.*` | 建议归档或删除，避免启动歧义 |

### C. 审计时未实际使用真实第三方采集 API 的位置

| 位置 | 证据 | 影响 |
|---|---|---|
| 模力指数开关 | `.env` 中 `MOLIZHISHU_API_TOKEN` 有值，但 `MOLIZHISHU_ENABLED=false` | `build_adapter_registry()` 不注册 `MolizhishuAdapter`，key pool 也不注册 token |
| 平台数据库与运行配置不一致 | 迁移将 `molizhishu_*` 平台种子设为 `enabled=true`，但运行时 adapter 受 `.env` 开关控制 | 用户可创建平台任务，但 worker 执行时可能才失败 |
| Run 创建前置校验不足 | `runs.prepare_run_create()` 只按 DB 平台 enabled 校验，不校验 adapter registry / credentials | 错误延迟到异步采集阶段，线上体验差 |
| ProviderBatch 默认值 | `Settings.MOLIZHISHU_PROVIDER_BATCH_ENABLED=True`，但当前 `.env` 缺该键 | 运行使用代码默认值；生产配置显式性不足 |
| 真实 smoke | `backend/scripts/molizhishu_smoke_test.py` 可手动真实调用，但不写业务库、不触发 worker | 只能验证 adapter，不能证明线上采集闭环 |

### D. 审计时未严格使用真实 Agent 模型 URL / API key 的位置

| 位置 | 证据 | 影响 |
|---|---|---|
| Agent 配置默认兜底 | `backend/app/geo_monitoring/services/analysis.py` 中 `build_agent_llm_config()` 对空配置使用 test URL/key/model | 生产漏配时不会 fail fast，而是尝试请求测试地址 |
| 分析 API 同步调用 | `backend/app/geo_monitoring/api/analysis.py` 直接同步触发 `run_analysis()` | 真实 LLM 可能耗时 20-120 秒，同步 API 易超时 |
| 分析 worker | `backend/app/worker/actors/analysis.py` 使用真实 settings 构建 LLM client | 当前 `.env` 有真实 Agent 值会使用；但缺少 prod 必填校验 |
| Fake LLM 测试覆盖多 | 多个 API 与报表测试 patch `FakeLLMClient` | 单测合理，但缺少真实 Agent smoke 与超时/成本门禁 |

---

## 三、整改 Task 拆分

各 Task 的 `Files` 保留原始实施范围，可能包含整改过程中已经移动或删除的路径；维护任务应以当前仓库结构为准。

### Task O0：生产安全清理与密钥止血

**状态：✅ 已完成。**

**目标：** 清理所有会进入镜像的开发脚本、硬编码凭证和逆向研究代码。

**Files:**
- Modify: `backend/app/test/kimi_web_chat.py`
- Modify: `backend/app/test/doubao_test.py`
- Modify: `backend/app/test/hunyuan_test.py`
- Modify: `backend/app/test/qwen_test.py`
- Modify: `.dockerignore`
- Modify: `Dockerfile`
- Test: `backend/tests/test_deployment_contract.py`
- Test: `backend/tests/test_security.py`

- [x] 删除或迁移 `backend/app/test`。建议迁到 `backend/scripts/manual/`，并确保 Docker 镜像不复制该目录。
- [x] 移除 `kimi_web_chat.py` 中硬编码 JWT、device_id、session_id、traffic_id，改为从环境变量读取；历史凭证视为已泄露，需要立即轮换。
- [x] `.dockerignore` 或 Docker build 中排除 `backend/app/test`、`backend/scripts/manual`、本地报告、临时测试目录。
- [x] 新增安全测试：扫描 `backend/app` 内不得出现 `JWT = (`、`kimi-auth=`、长 Bearer token、私有协议手工脚本。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_security.py backend/tests/test_deployment_contract.py`。

### Task O1：生产配置 fail-fast 与环境画像

**状态：✅ 已完成。**

**目标：** 线上启动时明确拒绝测试配置、空配置和 stub broker。

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Modify: `README.md`
- Test: `backend/tests/test_config.py`

- [x] 增加生产环境校验：当 `APP_ENV=prod` 时，`DRAMATIQ_BROKER` 必须为 `redis`，不得为 `stub`。
- [x] 增加 Agent LLM 生产必填校验：`AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY`、`AGENT_LLM_MODEL` 不能为空。
- [x] 增加第三方采集生产显式校验：若希望线上启用模力指数，则 `.env` 必须显式提供 `MOLIZHISHU_ENABLED=true`、`MOLIZHISHU_API_TOKEN`、`MOLIZHISHU_PROVIDER_BATCH_ENABLED`。
- [x] `runtime_summary()` 输出增加 `provider_batch_enabled`、`callback_enabled`、`regions_cache_seconds`，仍不得输出 token。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_config.py`。

### Task O2：Agent LLM 真实配置强制使用

**状态：✅ 已完成。**

**目标：** 生产分析不得回退到 test URL/key/model。

**Files:**
- Modify: `backend/app/geo_monitoring/services/analysis.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/app/geo_monitoring/api/analysis.py`
- Test: `backend/tests/geo_monitoring/agents/test_llm.py`
- Test: `backend/tests/worker/test_analysis_actor.py`

- [x] 移除 `build_agent_llm_config()` 的测试默认值兜底；测试中显式构造 `AgentLLMConfig` 或 patch settings。
- [x] 配置为空时抛出业务错误，错误信息不得包含 key 明文。
- [x] 将手动分析 API 改为异步入队或增加超时策略，避免真实 LLM 同步阻塞 HTTP 请求。
- [x] 新增测试：空 Agent 配置在 prod 下启动失败；dev/test 可通过显式 FakeLLMClient 测试。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/agents backend/tests/worker/test_analysis_actor.py`。

### Task O3：模力指数真实采集闭环前置校验

**状态：✅ 已完成。**

**目标：** `collection_source=molizhishu` 创建 Run 前就能确认真实 provider 可用。

**Files:**
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/app/geo_monitoring/adapters/registry.py`
- Modify: `backend/app/geo_monitoring/services/provider_batches.py`
- Test: `backend/tests/geo_monitoring/test_molizhishu_collection.py`
- Test: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`
- Test: `backend/tests/geo_monitoring/test_runs.py`

- [x] 在 `prepare_run_create()` 中校验 collection_source 与 runtime adapter registry 一致：平台在 DB enabled 但 adapter 未注册时，直接返回 409/422。
- [x] 对 `molizhishu_*` 平台校验 `MOLIZHISHU_ENABLED=true` 且 token 可用。
- [x] 对官方平台校验对应 `*_ENABLED=true`、model、key/credential 完整。
- [x] 增加配置诊断接口或扩展 `/ready`，显示平台 “db_enabled / runtime_configured / credential_count / adapter_registered” 的脱敏状态。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_runs.py backend/tests/geo_monitoring/test_molizhishu_collection.py backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`。

### Task O4：真实第三方采集 smoke 分层

**状态：✅ 已完成。**

**目标：** 区分 mock 回归、真实 provider 只读 smoke、真实业务闭环 smoke。

**Files:**
- Modify: `backend/scripts/molizhishu_smoke_test.py`
- Create: `backend/scripts/run_production_smoke_test.py`
- Test: `backend/tests/scripts/test_production_smoke.py`
- Modify: `README.md`

- [x] 保留 `molizhishu_smoke_test.py` 为 adapter 层真实接口验证，明确可能产生费用。
- [x] 新增业务闭环 smoke：创建最小项目/品牌/prompt set，创建 `collection_source=molizhishu` Run，等待 worker 完成，触发分析，生成报告。
- [x] smoke 默认 dry-run 检查配置；必须显式 `--allow-paid-provider` 才真实调用。
- [x] 输出不包含 token、完整 prompt 响应或敏感业务数据。
- [x] 验收命令：mock 使用 pytest；真实 smoke 仅手动执行并记录结果。

### Task O5：MVP AI 生成替换为真实 Agent LLM

**状态：✅ 已完成。**

**目标：** “AI 生成品牌词/竞品/问题”不再只是固定规则模板。

**Files:**
- Modify: `backend/app/geo_monitoring/services/ai_generation.py`
- Modify: `backend/app/geo_monitoring/api/ai_generation.py`
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Modify: `backend/app/geo_monitoring/agents/schemas.py`
- Test: `backend/tests/geo_monitoring/test_ai_generation_api.py`

- [x] 增加 LLM 生成模式，输出结构化 schema：品牌词、竞品、问题列表。
- [x] 保留 deterministic fallback，但响应中返回 `generation_method=llm|rule_fallback`。
- [x] 增加成本/超时控制：limit、max_input_chars、超时、失败降级。
- [x] 测试覆盖 LLM 成功、LLM 失败回退、结构化输出非法、敏感信息脱敏。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_ai_generation_api.py`。

### Task O6：评价标签从规则聚类升级为生产可用分析

**状态：✅ 已完成。**

**目标：** 当前 `cluster_method=rule` 作为基础能力保留，同时支持 LLM/离线聚类策略。

**Files:**
- Modify: `backend/app/geo_monitoring/services/evaluation_tags.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `docs/API接口文档.md`
- Test: `backend/tests/geo_monitoring/test_evaluation_tags_api.py`

- [x] 增加 `cluster_method` 入参：`rule`、`llm`、`auto`。
- [x] `auto` 默认先规则命中，样本量足够时走 LLM 聚类。
- [x] LLM 聚类结果写入可复用缓存或分析 JSON，避免重复请求。
- [x] 文档明确规则口径、LLM 口径、成本和失败回退。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_evaluation_tags_api.py`。

### Task O7：鉴权、租户与权限边界

**状态：✅ 已完成。**

**目标：** 线上 API 不再裸奔，项目/品牌/Run/报告按用户或租户隔离。

**Files:**
- Create/Modify: `backend/app/core/security.py`
- Modify: `backend/app/geo_monitoring/api/*.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Create: Alembic migration for user/tenant ownership fields
- Test: `backend/tests/test_security.py`
- Test: `backend/tests/geo_monitoring/*`

- [x] 引入统一认证依赖，至少支持 Bearer token / API token。
- [x] 为项目、品牌、prompt set、run、report 增加 owner/tenant 字段或访问控制策略。
- [x] 回调接口继续使用 `X-Callback-Token`，不得混用普通用户鉴权。
- [x] API 文档更新：移除“业务接口未配置鉴权”的说明。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_security.py backend/tests/geo_monitoring`。

### Task O8：前端从占位页升级为线上管理端

**状态：⏸ 已搁置，不实施。**

**原目标（历史）：** 替换 `MonitoringHomePage` 占位页，接入项目、品牌、Prompt、平台、Run、报告核心工作流。

**原实施范围（历史）：**
- Modify: `frontend/src/pages/MonitoringHomePage.tsx`
- Create/Modify: `frontend/src/api/*`
- Create/Modify: `frontend/src/router/index.tsx`
- Test: `frontend` 相关测试

以下原待办仅保留历史范围，不再执行：

- 首页直接展示项目列表、运行状态、创建运行入口。
- 平台配置页展示 DB enabled 与 runtime configured 状态。
- Run 详情页展示任务、采集来源、ProviderBatch、分析状态和报告下载。
- 前端接入鉴权 token 与 API 错误处理。
- 原验收命令：`npm test`、`npm run build`。

### Task O9：部署入口与镜像瘦身

**状态：✅ 已完成。**

**目标：** 镜像只包含生产运行必需文件，启动入口唯一清晰。

**Files:**
- Modify: `Dockerfile`
- Modify: `.dockerignore`
- Modify: `docker-compose.yml`
- Modify: `backend/app/workers/*`
- Test: `backend/tests/test_deployment_contract.py`

- [x] 移除或归档 `app.workers` 历史空入口。
- [x] Dockerfile 避免复制测试、手工脚本、缓存、临时目录。
- [x] Compose smoke 从 “mock run” 升级为 “config preflight + ready + optional real smoke”。
- [x] 验收命令：`backend\.venv\Scripts\python.exe -m pytest -v backend/tests/test_deployment_contract.py`。

### Task O10：上线验收与观测

**状态：✅ 已完成。**

**目标：** 建立线上发布前的固定验收清单。

**Files:**
- Modify: `README.md`
- Modify: `docs/采集任务生命周期说明.md`
- Modify: `backend/scripts/run_api_full_test.py`
- Test: `backend/tests/scripts/test_production_smoke.py`

- [x] 增加生产 preflight 命令：配置摘要、adapter registry、credential count、Redis/DB ready。
- [x] 增加 worker 消费检查：collection / analysis / report 三队列。
- [x] 增加模力指数 provider batch 指标：submitted、processing、completed、failed、poll_count。
- [x] 增加 Agent LLM 观测：调用次数、失败分类、token usage、耗时分布。
- [x] 验收命令：`backend\.venv\Scripts\python.exe backend\scripts\run_api_full_test.py --base-url http://127.0.0.1:8000`，真实 provider smoke 手动开启。

---

## 四、完成状态与后续入口

| 范围 | 状态 | 后续处理 |
|---|---|---|
| O0–O7 | ✅ 已完成 | 作为生产后端基线维护；出现回归时按当前代码和测试修复，不重新执行历史计划 |
| O8 | ⏸ 已搁置 | 不再实施；原目标与文件范围仅作历史记录 |
| O9–O10 | ✅ 已完成 | 每次发布继续执行部署契约、preflight、ready、队列和 smoke 验收 |

新增生产能力应创建面向当前需求的变更说明或计划，不在本文件中恢复已完成任务的待办状态。

---

## 五、配置核验口径

计划制定时的 `.env` 脱敏快照已经失效，不再在仓库文档中维护环境实例状态。发布时通过配置校验、`runtime_summary()`、ready 和 production preflight 获取脱敏结果；不得读取、打印或提交真实 token、密码与 API key。

生产核验至少确认：Redis broker、真实 Agent LLM 配置、模力指数显式开关与 token、ProviderBatch 配置、数据库平台 enabled 与运行时 adapter / credential 一致，以及官方平台对应开关和凭证完整。

---

## 六、上线前最低验收门槛

以下门槛已纳入生产基线，但每次发布仍必须重新验证：

- [x] 仓库和镜像不包含硬编码 JWT、API key、网页端私有 token。
- [x] `APP_ENV=prod` 下缺失真实 Agent LLM 配置会启动失败。
- [x] `MOLIZHISHU_ENABLED=true` 且 token 配置后，`collection_source=molizhishu` 的 Run 能从创建、ProviderBatch、轮询/回调、落库、分析、报告完整闭环。
- [x] `MOLIZHISHU_ENABLED=false` 时，用户无法创建 `collection_source=molizhishu` Run，错误在同步 API 阶段返回。
- [x] 业务 API 有鉴权，项目/Run/报告有访问隔离。
- [x] pytest mock 回归通过，真实 provider smoke 通过手动显式开关执行并记录结果。
- [x] `.env.example`、README、API 文档、自动化测试与联调脚本保持同步。
