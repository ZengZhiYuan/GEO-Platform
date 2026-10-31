# 骨架标题模式独立输出实施计划

> 执行方式：主 Agent 在当前分支执行，完成后统一审查。

**目标：** 生成标题骨架并保存为 `guide_json.title`，以同名字段推送中台。

**架构：** 复用 Stage C 的单阶段结构化合成、JSON 保存与周配置推送。初始输出采用 Prompt v19 / guide_json v7；当前标题与正文一致性修订为 Prompt v21，guide_json v7 和历史兼容保持不变。

**技术栈：** Python、Pydantic、SQLAlchemy、pytest。

**规格：** [SPEC.md](./SPEC.md)（用户已确认）。

## 全局约束

- 不提供占位符示例，不新增数据库列，不回填历史数据。
- 初始字段实施不执行真实 LLM 请求；v20 修订按用户明确授权，使用现有脚本试跑多日游、区域盘点和体验评价各一套。不执行中台推送，不改前端。
- 所有 Python 命令使用 `backend/.venv`，测试每轮超时 60 秒。
- 本功能的实现、测试与文档为同一个逻辑变更，验证失败时不强行提交。

## 审查重点

- 标题骨架含换行、引号和长文本时，保存和推送不丢失。
- 缺失、空白或类型错误的标题被新契约拒绝，复用已有解析重试预算。
- 历史版本继续推送，缺少有效标题时省略，避免生成虚假数据。
- v7 不被 run 整体分析或探查脚本过滤，避免阻断后续推送。
- 标题骨架不混入 `writingOutline` 或 `guide_markdown`；中台字段必须为 `title`。

## 任务 1：标题骨架输出、保存与推送闭环

**修改文件：**

- `backend/app/geo_generate/services/skeleton/guide_schema.py`：v7 必填非空 `title`。
- `backend/app/geo_generate/services/skeleton/prompts.py`：v19 标题观察、输出规则与七字段清单。
- `backend/app/geo_generate/services/skeleton/week_push.py`：接受 v7，透传有效 `title`。
- `backend/app/geo_generate/services/skeleton/run_analysis_input.py`：接受 v7 成功骨架。
- `backend/app/geo_generate/services/skeleton/synthesize.py`、`backend/app/geo_generate/models.py`、`backend/app/geo_generate/repositories/skeleton.py`：更新契约说明。
- `backend/scripts/geo_generate/skeleton_run_analysis_probe.py`、`backend/scripts/geo_generate/push_week_config_to_copywriting.py`：同步版本过滤或说明。
- `backend/tests/geo_generate/skeleton/`：更新同模块 fixture；补充契约、合成重试、落库、推送和兼容测试。
- `docs/geo-generate/FEATURE_CHANGES.md` 与周配置推送 `SPEC.md`：记录新行为。

**接口：** 新 `SkeletonGuide` 必须包含 `schema_version=7` 和 `title: NonEmptyStr`；`dump_skeleton_guide` 保存文本，`build_week_config_payload` 输出 `structures[].title`。既有 Markdown 渲染保持不变。

- [x] 添加并运行失败测试：验证 v7 标题序列化、空值拒绝、合成落库、推送透传及 run 整体分析兼容。
- [x] 最小实现新字段与版本过滤，运行新增测试确认转绿。
- [x] 运行受影响模块回归，定向复现既有失败，记录结果。
- [x] 同步文档，检查格式、引用、敏感信息与最终 diff，执行 CodeGraph status / sync / status。
- [ ] 统一代码审查；符合提交条件后调用 git-commit skill 创建本地提交，不 push。

## 执行记录

- v21：用户要求标题与正文骨架不得逻辑冲突。先确定正文范围再归纳标题，在输出规则和自检中明确单日、多日及目的地、数量、路线和体验的一致性。复用专项回归，并延续用户授权的脚本试跑单日、多日各一套，独立保存，不写库、不推送。
- v21 验证：5 文件专项 136 passed / 4 failed（同一组既有失败），Ruff、`git diff --check`、局部文档检查通过，CodeGraph 已同步。`qwen3.7-plus` 单日、多日两套均成功，JSON 与 Markdown 一致性通过；人工核对未见互斥时间承诺。单日标题仍较宽泛、槽位堆叠等问题保留，原始成对结果见 `.tmp/probe-v21-title/标题正文一致性对照.md`，不据此保证所有后续模型输出。既有失败未清零，不强行提交。
- 2026-10-22 用户批准标题质量修订：修改标题分析步骤和 `title` 输出规则；运行版本、合成、结构和预算专项（60 秒超时），并用现有 Stage C 脚本执行三套真实重合成。保存独立 v20 结果，人工比较标题模式、适用条件与正文承诺，不以结构校验代替效果验证。
- v20 验证：5 文件专项 136 passed / 4 failed，均为已记录的既有失败；Ruff 与 `git diff --check` 通过，CodeGraph 已同步。真实模型 `qwen3.7-plus` 三套均成功，v7 JSON 与 Markdown 一致性通过，结果保存 `.tmp/probe-v20-title/`。
- v20 效果复核：标题由纯槽位拼接转为写作指导，但仍有模糊斜杠候选、多种吸引方式混列及“零踩雷”承诺；区域盘点只有一篇候选。汇总保留原始输出与限制，不声称质量问题已解决；未生成成稿标题、不写库、不推送，因既有专项失败不强行提交。
- 规格已按用户意见删除占位符建议；确认保存及中台字段均为 `title`。
- 初始工作树仅有本任务规格文档；当前分支 `dev-feat/wzx-skeleton-analysis-modes`。

- Red：18 项定向测试中 9 failed / 9 passed，失败对应 v7/title 缺失及版本过滤；Green：18 passed。
- 15 文件回归：341 passed / 4 failed，11.03 秒；4 项失败用 Git HEAD 原 prompt 在独立进程复现，未改工作树。
- Ruff 应用代码通过；所有变更 Python 文件问题数 HEAD=17、当前=17，新增=0。既有问题不扩入本任务。
- 不执行真实 LLM 或中台推送；因专项仍有既有失败，保留工作区改动，不强行本地提交。
- 统一只读代码审查：未发现本轮新增 P0/P1/P2；未验证真实 LLM 与中台接口。
- 19 个 Python 文件 AST、4 份文档 UTF-8/标题/引用/主题目录检查通过，CodeGraph 已同步 19 个源码文件。
- 最后一项中的统一审查已完成；本地提交因既有测试与静态检查失败而暂不执行，不 push。
