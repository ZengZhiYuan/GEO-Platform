# 骨架运行整体分析理由实施计划

> **面向执行 Agent：** 按任务逐项执行。使用 `executing-plans`；若用户另选子 Agent 方式，再使用 `subagent-driven-development`。使用 `- [ ]` 追踪步骤。

**目标：** 新版骨架 run 完成后，由一次整体 LLM 逻辑调用生成唯一 Markdown 理由，保存到 run，并随中台周快照发送。

**架构：** 组合成功时冻结原始证据；父 run 终态与唯一 `run_analysis` task 同事务落库。整体任务复用现有分发、lease 和 fencing，事务外生成理由，保存后调用既有周配置推送。

**技术栈：** Python、SQLAlchemy 2.0、Pydantic、Alembic、Dramatiq、现有 GenerateLlm、PostgreSQL / SQLite、pytest。

**规格：** [SPEC.md](./SPEC.md)。本计划已于 2026-10-19 执行完成（任务 1-5 与验证记录见 SDD ledger / git 工作树）；中台字段位置已于 2026-10-19 真实联调确认：`analysisReason` 为请求体顶层字段，`generationConfigs` 已移除（见 SPEC 第 10 节）。

## 1. 全局约束

- 当前分支为 `dev-feat/wzx-skeleton-analysis-modes`；实施前重新检查 branch/status，保护他人改动。未经明确要求，不创建或切换分支，不提交、推送或创建 PR。
- 只做 run 级理由；组合 v4 的 `schema_version/sections/buzzwords` 和既有渲染保持不变。
- 不新增任务表、队列、调度器、前端页面或公共 API；复用 `SkeletonTask` 与 `skeleton_task` 队列。
- 新版标记 `params.run_analysis_version=1`；历史 run 不回填、不自动增加模型请求。
- 证据限制、默认预算 `30000` 字符、重试预算均严格按 SPEC；统计只由 SQL / Python 计算。Prompt v3 沿用自由表达，每组仅提供一篇精简证据。
- LLM、broker send、中台 HTTP 均在数据库事务外；结果保存必须有当前 task attempt fencing。
- 新业务行为采用 Red-Green TDD；测试前先读同模块 fixture。迁移和文档采用结构、离线 SQL 与引用检查。
- 所有后端命令使用 `backend/.venv/bin/python` 或 `backend/.venv/bin/alembic`；后台单次 pytest 设 60 秒上限，超时拆分。禁止真实付费 smoke、真实中台请求和真实数据库升级。
- 任务 1–5 保留原实施清单；当前输入精简增量范围与执行记录见第 11 节。

## 2. 审查重点

| 条件 | 预期行为 | 归属任务 |
| --- | --- | --- |
| 缓存被后续 run 覆盖、分类 ID 反查不完整 | 仍使用组合当时冻结的实际输入证据 | 任务 2 |
| 多组合、多收尾入口、进程在提交后退出 | 唯一 task 已持久化；补投可恢复，父计数不变 | 任务 1、4 |
| 单信源、重复 URL / 正文、部分失败 | URL 计数不重复；不同 URL 元数据不因正文相同而丢失，不虚构跨平台结论 | 任务 2、3 |
| 全部骨架或各组最低证据超预算 | 明确失败，不静默丢组，不拆分多次 LLM | 任务 2、3 |
| 迟到 attempt、理由保存后退出、中台失败 | 旧 attempt 不写入；恢复不再调 LLM；保留已有理由 | 任务 4、5 |

## 3. 文件与职责

所有路径均相对仓库根目录。

| 文件 | 变更 |
| --- | --- |
| `backend/app/geo_generate/models.py` | run.analysis_reason、guide.analysis_evidence、run_analysis kind 与唯一约束 |
| `backend/alembic/versions/20261019_0066-geo_generate_0013_skeleton_run_analysis.py` | 上述结构迁移；编号实施前复核 |
| `backend/app/geo_generate/repositories/skeleton.py` | 父终态同事务建汇总任务、整体输入批量读取与受 fencing 保护的理由写入 |
| `backend/app/geo_generate/repositories/skeleton_tasks.py` | 第三种 kind 的类型、唯一任务插入、快照 CAS 保存 |
| `backend/app/geo_generate/services/skeleton/run_analysis_input.py`（新增） | 冻结组合证据、组装统计、全局去重、整体输入预算拟合 |
| `backend/app/geo_generate/services/skeleton/run_analysis.py`（新增） | 整体分析输出模型、无工具 LLM 调用与请求预算 |
| `backend/app/geo_generate/services/skeleton/run_analysis_execution.py`（新增） | 认领、冻结整体输入、保存理由、调用推送、任务完成与过期失败 |
| `backend/app/geo_generate/services/skeleton/prompts.py` | 独立的 run 级 Prompt 与版本，不修改组合合成 Prompt |
| `backend/app/geo_generate/services/skeleton/combo_execution.py` | 实际 final_urls 证据透传，与 guide 原子保存 |
| `backend/app/geo_generate/services/skeleton/pipeline.py` | 冻结新版标记、项目名称、分类定义与预算 |
| `backend/app/geo_generate/services/skeleton/dispatch.py` | run_analysis 路由，复用组合 lease |
| `backend/app/geo_generate/services/skeleton/reconciliation.py` | run_analysis 过期处理，不误计入 combo 或孤立关联 |
| `backend/app/worker/actors/skeleton_analysis.py` | 新增整体分析 Actor，仍消费 skeleton_task 队列 |
| `backend/app/geo_generate/services/skeleton/week_push.py` | 新版推送等待理由；成功后单次加入 run 级字段；旧 run 兼容 |
| `backend/app/core/config.py`、`.env.example` | 新增上下文字符预算；同步现有配置注册机制 |
| `backend/app/core/llm_failure_log.py` | 登记整体分析来源，复用已有失败审计 |
| `backend/tests/geo_generate/skeleton/` | 下面各任务指定的专项测试与既有回归 |
| `docs/geo-generate/FEATURE_CHANGES.md`、`README.md`、中台主题文档 | 实施后同步行为、配置、迁移和运维契约 |

迁移候选 `revision=geo_generate_0013`、`down_revision=geo_generate_0012`，基于当前 versions 文件。实施前运行 heads；若基线变化，在同一计划中更新真实编号，不创建第二个 head。

## 4. 任务 1：建立唯一整体任务与 run 存储

**文件：** 修改 models.py、repositories/skeleton.py、repositories/skeleton_tasks.py、pipeline.py；新增上述迁移；修改 `test_skeleton_models.py`、`test_skeleton_repository.py`、`test_skeleton_tasks_repository.py`、`test_skeleton_pipeline.py`、`backend/tests/test_migration_baseline.py`。

**接口：**

- `insert_run_analysis_task(db: Session, *, run_id: int, tenant_id: int | None, now: datetime) -> SkeletonTask`，放 skeleton_tasks.py；通过唯一约束防重复，在调用者事务内 flush，不 commit。
- `try_finalize_run(db, *, run_id, now) -> str | None` 签名不变；CAS 成功且新版、combo_succeeded>0 时插入 task，同事务提交。
- task 初始快照 `{"schema_version": 1, "run_id": ..., "prompt_version": 1}`；domain 为空串，分类 code 为 NULL，subtype 为空串。
- `create_skeleton_run` 冻结 run_analysis_version、项目名称、实际分类定义和预算。新版 run 才启用证据与汇总链路。

- [ ] 先读现有模型、仓储和 fixture，补失败测试：`test_new_run_freezes_run_analysis_parameters`、`test_finalize_creates_one_run_analysis_task`、`test_summary_insert_failure_rolls_back_finalize`、`test_historical_and_zero_success_runs_create_no_summary_task`。
- [ ] 断言同 run 第二条有效 run_analysis 被唯一约束拒绝；新 kind 必须满足 domain/分类约束；历史数据新增列保持 NULL；所有 combo 计数不变。
- [ ] 运行对应测试，确认因新字段、kind 或收尾行为缺失而失败，记录 RED。
- [ ] 添加最小模型、约束、迁移和事务逻辑；复用原 finalize CAS，不另建一套父状态机。
- [ ] 重跑上述文件并验证 GREEN；核对 failed、partial_success、零信源和既有旧版收尾测试。
- [ ] 执行 heads 与增量离线 SQL，检查部分唯一索引、check、NULL 默认和 SQLite batch 兼容；不升级真实库。

## 5. 任务 2：冻结实际证据并构建整体输入

**文件：** 新增 run_analysis_input.py；修改 combo_execution.py、repositories/skeleton.py；新增 `test_run_analysis_input.py`，修改 `test_combo_execution.py`、`test_skeleton_context_budget.py`。

**接口：**

- `build_combo_analysis_evidence(*, combo: ComboInput, final_urls: Sequence[ComboUrlInput], bodies: Mapping[str, str], normalized_by_url: Mapping[str, str]) -> dict[str, Any]`：纯函数，只处理实际输入，按 SPEC 第 5.4 节冻结原文区间。
- `_execute_combo_logic` 的内部返回增加 analysis_evidence；同时调整其调用者与测试。不得用任务全部 urls 重建 final_urls。
- `load_run_analysis_input(db: Session, *, run_id: int) -> dict[str, Any]`：批量查询同 run 的 task、guide 和分类台账，不查询实时正文缓存、不产生 N+1。
- `fit_run_analysis_input(payload: Mapping[str, Any], *, max_prompt_chars: int) -> dict[str, Any]`：计算最终 system + user 长度；返回拟合输入或抛明确 `RunAnalysisInputError(code)`，code 为 `evidence_missing`、`input_integrity_error` 或 `context_budget_exceeded`。

- [ ] 写 RED 测试：`test_evidence_contains_only_final_urls`、`test_evidence_survives_cache_overwrite`、`test_evidence_does_not_depend_on_classification_id_lookup`。
- [ ] 写原文裁剪测试：重叠区间合并、引文未命中、无 Markdown 标题、空正文排除；每篇总摘录≤2400、引文≤3且每段≤400、标题≤12且每行≤120。
- [ ] 写整体输入测试：全部成功 v4 大纲完整、失败信源保留、未知实际数量不当作0、URL去重、同URL不同正文版本保留、相同正文不同URL保留独立标题/引文/引用元数据、单信源输入、跨 run/租户引用拒绝。
- [ ] 写预算测试：完整骨架不删组、每组固定一篇带正文证据、按冻结顺序选择、实际包含与遗漏数正确、必需内容超30000字符时零LLM。
- [ ] 运行新测试确认 RED；实现确定性摘录与批量聚合，将 evidence 与 guide、combo task 终态放入同一短事务。
- [ ] 重跑上述专项测试确认 GREEN；验证既有 v4 JSON 与 guide_markdown 字节内容不受影响。

## 6. 任务 3：实现一次整体 LLM 分析

**文件：** 新增 run_analysis.py；修改 prompts.py、core/config.py、core/llm_failure_log.py、.env.example；新增 `test_run_analysis.py`、`test_run_analysis_prompts.py`；修改 `test_skeleton_config.py`、`backend/tests/test_config.py`，按实际配置注册机制补相关回归。

**接口：**

- `RunAnalysisOutput(BaseModel)`：`analysis_reason` 去首尾空白后非空，禁止额外字段。
- `SKELETON_RUN_ANALYSIS_PROMPT_VERSION = 3`，独立于组合 Prompt 版本；v2 放开分析结构，v3 精简输入，不改变输出字段。
- `build_skeleton_run_analysis_system_prompt() -> str`、`build_skeleton_run_analysis_user_prompt(payload: Mapping[str, Any]) -> str`，放 prompts.py；预算拟合必须调用同一渲染函数。
- `async synthesize_run_analysis(*, input_payload: Mapping[str, Any], llm: GenerateLlm, max_attempts: int = 3, sleep=asyncio.sleep) -> str`：返回 Markdown，不访问数据库、不调用工具。
- 配置 `GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=30000`，正整数；失败审计来源 `GEO_GENERATE_SKELETON_RUN_ANALYSIS="geo_generate.skeleton_run_analysis"`。

- [ ] 用现有 FakeLlm 模式写 RED：`test_one_call_returns_run_reason`，断言一次 generate_parsed、temperature=0、未传max_tokens、输出为Markdown字符串。
- [ ] 覆盖空白、额外字段、畸形JSON的parse_error；transport与parse共享最多3次请求；非可重试错误立即终止。
- [ ] Prompt 回归保留区分硬约束与观察、缺证据不造结论、统计只读与原文指令隔离；调用与解析测试使用自由组织的 Markdown，取消固定四段标题和字数断言。
- [ ] 运行测试确认 RED；复用 GenerateLlm、run_llm_with_transport_retry、LLMCallContext 和 failure sink，补齐最小实现。
- [ ] 运行新测试与配置测试确认 GREEN；保留原组合合成 Prompt 内容和版本。

模型语义效果不由关键词单测证明。后续经用户授权的真实效果评估，应人工核对结论是否能追到输入来源，以及是否把缺失当作内容特征。

## 7. 任务 4：接入分发、执行与恢复

**文件：** 新增 run_analysis_execution.py；修改 dispatch.py、reconciliation.py、worker/actors/skeleton_analysis.py、repositories/skeleton_tasks.py、repositories/skeleton.py；新增 `test_run_analysis_execution.py`；修改 `test_skeleton_task_dispatch.py`、`test_skeleton_actor.py`、`test_skeleton_reconciliation.py`、`test_week_push_trigger.py`。

**接口：**

- `execute_run_analysis_task(session_factory: Callable[[], Session], task_id: int, *, now: datetime | None = None, settings: Any | None = None, llm_factory: Callable[..., GenerateLlm] | None = None) -> Literal["succeeded", "failed", "skipped"]`。
- `persist_lease_exhausted_failure(session_factory, task_id: int, *, now: datetime) -> bool`，放 run_analysis_execution.py；只改变汇总 task。
- `claim_run_analysis_task(db, task_id: int, *, now: datetime, lease_expires_at: datetime, max_attempts: int) -> ClaimedSkeletonTask | None`，放 skeleton_tasks.py；复用现有CAS字段。理由为空时受模型阶段次数限制；理由非空时允许超出该次数认领以完成收尾，attempt_count仍单调递增。
- `save_run_analysis_input(db, *, task_id: int, claimed_attempt: int, snapshot: dict, now: datetime) -> bool`：当前 running attempt、有效lease条件下保存不可变整体输入；已有快照直接复用。
- `save_run_analysis_reason(db, *, run_id: int, task_id: int, claimed_attempt: int, analysis_reason: str, now: datetime) -> bool`：在同一短事务校验当前任务归属/attempt/lease后写run；失效时回滚，已有理由不覆盖。
- `is_current_run_analysis_attempt(db, *, task_id: int, claimed_attempt: int, now: datetime) -> bool`，放 skeleton_tasks.py；供推送入口短事务检查。检查后关闭事务再发送HTTP，不承诺外部请求exactly-once。完成task时同样检查有效lease；各阶段使用当时的当前时刻，不复用任务启动时间。
- `dispatch_task_ids` 新增可选 `send_run_analysis: Callable[[int], None] | None = None`；旧调用者保持兼容，缺少 sender 时保留pending并记跳过。生产 `_dispatch_bound_tasks` 必须绑定新Actor。
- 新 Actor `analyze_skeleton_run(task_id: int)` 使用 skeleton_task 队列、max_retries=0，复用组合Actor时限/lease。

- [ ] RED：重复消息只认领一次；父run已终态仍能执行汇总task；首次漏投可由现有due扫描补投；未知kind仍跳过。
- [ ] RED：输入快照持久化后才调用LLM；运行时无活动数据库事务；缓存、分类常量或配置变化不改变恢复输入。
- [ ] RED：两个attempt竞争或lease已经过期时，旧attempt不能写run、完成task；推送入口检查失败时零HTTP；不以此声称能撤回在途HTTP。
- [ ] RED：最后一次模型阶段认领保存理由后退出，仍可再次认领并完成推送，LLM调用为0；attempt_count持续递增；中台成功记录已存在时不再次发送。
- [ ] RED：理由为空时lease耗尽、TimeLimitExceeded和业务输入失败仅影响汇总task；不改变父run状态、completed_at、combo计数；理由已存在时先进入恢复分支，不被次数耗尽分支误判失败。
- [ ] 实现认领、输入冻结、LLM调用、fencing保存和结束顺序；推送放在理由提交后、task完成前。推送失败记录由现有服务处理，task仍表示汇总成功。
- [ ] 扩展kind枚举、过期分支与完整性检查；过期扫描对已有理由的task先回pending恢复，禁止仅按attempt_count失败；`_compute_counters`、孤立guide检查与分类终态判断排除run_analysis。
- [ ] 现有收尾钩子遇到新版run时不立即HTTP推送，只由已经持久化的task进入分发路径；历史run沿用原路径。不能在多个收尾点重复创建任务。
- [ ] 运行执行、Actor、分发、reconciliation及现有触发测试，确认GREEN。

## 8. 任务 5：中台映射与端到端验收

**文件：** 修改 week_push.py；修改 `test_week_push_payload.py`、`test_week_push_execution.py`、`test_week_push_trigger.py`；补 `test_run_analysis_execution.py` 集成场景；实施后更新 FEATURE_CHANGES、README、中台主题SPEC及本主题状态。

**前置：** 先按SPEC第10节确认中台字段位置、长度、链接与旧版缺字段行为。建议位置是writingSnapshot.analysisReason；未确认时只完成内部链路，不宣称中台兼容或开启真实联调。

**接口：** `build_week_config_payload(db, *, run_id, now) -> dict | None` 签名不变。新版run无理由返回None并记明确等待/失败原因；有理由按确认位置原文映射一次。历史run保持旧payload，不向structures添加字段。

- [ ] 写RED：多domain/多genre只出现一个run级理由；JSON换行、来源链接、Markdown原文保留；完整request_payload与实际请求一致。
- [ ] 写RED：新版理由未就绪不登录、不PUT；父run仍可供发布候选使用；中台未配置时理由照常生成。
- [ ] 写RED：登录/PUT失败保留理由和汇总成功；已有成功推送记录跳过；恢复复用同一理由，不追加LLM；历史run及历史v4行为兼容。
- [ ] 用mock模拟中台已成功但本地成功记录未提交的进程退出，确认恢复允许重复发送同一份理由与快照；记录该边界，不把本地记录去重写成外部exactly-once。
- [ ] 中台确认后实现最小字段映射；复用既有客户端、鉴权、脱敏和推送记录，不新建旁路推送服务。
- [ ] 用SQLite、Stub broker、Fake LLM、mock HTTP完成“多组合完成→唯一整体任务→理由落库→一次携带理由的推送”集成验证；加入失败组合形成partial_success场景。
- [ ] 实施后在FEATURE_CHANGES记录摘要、范围和实际验证；README说明额外模型调用、独立task状态、输入快照、失败排障与发布兼容。公共API响应不变时只补行为说明，不增加字段。
- [ ] 对照SPEC逐条验收，记录中台契约确认依据；真实模型与中台联调仍需用户显式授权。

## 9. 验证命令与交付检查

以下命令是实施阶段的验证入口，本次文档编写不运行pytest或迁移。

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_run_analysis_input.py backend/tests/geo_generate/skeleton/test_run_analysis.py backend/tests/geo_generate/skeleton/test_run_analysis_prompts.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_run_analysis_execution.py backend/tests/geo_generate/skeleton/test_week_push_payload.py backend/tests/geo_generate/skeleton/test_week_push_execution.py backend/tests/geo_generate/skeleton/test_week_push_trigger.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton
backend/.venv/bin/python -m pytest -q backend/tests/test_config.py backend/tests/test_migration_baseline.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_publication_candidates.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade geo_generate_0012:geo_generate_0013 --sql
git diff --check
codegraph status
codegraph sync
codegraph status
```

每条pytest由执行工具设置60秒超时；整目录超过预算时按文件拆分，不能把中断记为通过。Alembic编号随实际head调整；若本地要求APP_TIMEZONE=UTC，只为该验证进程设置，不修改环境文件。迁移DDL验证只检查输出，不连接生产库。

文档交付检查：中文主题目录、SPEC/PLAN齐全、相对链接有效、标题完整、UTF-8与敏感信息检查、最终diff与status。只写本主题文档时不更新已完成功能记录、不运行CodeGraph同步。实施完成后再检查FEATURE_CHANGES同步和源码索引。

## 10. 规格覆盖与执行边界

| SPEC要求 | 实施任务 |
| --- | --- |
| run级唯一结果、历史边界 | 任务1、4、5 |
| 原始证据、统计口径、全部骨架、预算 | 任务2 |
| Markdown内容、单次逻辑调用、重试与审计 | 任务3 |
| 持久任务、事务隔离、fencing与恢复 | 任务1、4 |
| 中台字段、失败隔离、完整追溯 | 任务5 |
| 迁移、文档与风险匹配验证 | 任务1、5及第9节 |

计划确认后再开始业务代码。执行中若中台要求改变理由粒度或重新定义分析目标，应先修订SPEC；仅字段位置不同则按任务5适配。未经用户明确要求，不执行提交、推送、分支操作或真实环境调用。

## 11. 输入精简增量（2026-10-19，用户已确认）

- [x] 先补 RED：内部字段不进模型、旧全量快照也精简、每组固定一篇、短号复用、原文裁剪、默认预算与实际 Prompt 版本。
- [x] 在 Prompt 渲染边界投影业务字段，JSON 紧凑输出；每篇引文最多 150 字符、正文摘录最多 500 字符。保留全部骨架、分类定义和覆盖统计。
- [x] 拟合阶段停止轮询补样本；默认预算、run 创建回退值、执行回退值与 probe 默认值统一为 30000。
- [x] 预算拟合与真实调用共用渲染；边界测试验证恰好可放与少一字符失败。旧冻结快照通过同一边界精简，审计输入不改写。
- [x] 六个专项文件 77 passed；现有五份离线输入均从 118997 降至 25446 字符，保留 14 套完整骨架，提供 14 篇精简证据。未调用真实模型、中台或数据库。
- [x] 十文件配置、输入、执行与推送回归 276 passed；独立审查无本轮实质问题。文档局部检查、Python AST、`git diff --check` 和 CodeGraph 同步通过。Ruff 当前 15 条既有问题，修改前副本 16 条，新增 0 条。
- [x] 补入当前全部分类定义后离线输入 26352 字符，仍在默认 30000 字符预算内；本轮未验证真实模型的输出效果。
