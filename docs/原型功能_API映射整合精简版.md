# 原型功能 API 映射调用手册

> 更新日期：2026-08-19
> 本文定位：说明原型 7 个页面中每个入口、按钮、筛选和弹窗应该调用哪些后端接口，以及推荐调用顺序。
> 互补文档：接口字段、入参、出参、错误码以 `docs/API接口文档.md` 为准；采集生命周期以 `docs/采集任务生命周期说明.md` 为准；自动化联调入口见 `backend/scripts/run_api_full_test.py` 与 `backend/scripts/run_e2e_pipeline_test.py`。

## 1. 当前结论

原型图中展示的核心功能已经基本具备后端接口支撑：

- 项目管理：首页直接展示所有项目；`GET /projects/overview` 已聚合品牌词/竞品/平台端图标/状态标签/更新时间，并支撑进入监测详情、编辑配置、暂停/恢复、删除前检查等动作。
- 创建监测项目：向导（前端本地草稿，服务端草稿接口已删除）、平台端字典、Prompt 类型字典、AI 生成品牌词/竞品/问题、一步创建与完整配置保存均已覆盖；AI 生成监测问题返回按意图分类、核心词和问题三层组织的 `groups`，前端按该结构渲染，保存时遍历树写入 `ai_questions[]`。
- 数据大盘：页面级总览（预览区已精简）、平台/时间/`prompt_ids` 筛选、趋势、综合排名 KPI、报告生成与项目报告中心均已覆盖；分析范围下拉用 `GET /analysis-filter-options` 整树。
- 竞品分析：按问题单指标批量表格、行业基准、品牌维度趋势、全部提及品牌排名（`allRankings` + `prompt_ids` 必填，支持 `scope=all|followed` 切换关注品牌视图）均已覆盖。
- AI 对话记录：主表为回答粒度、答案详情/批量详情、同问题多平台回答、高频评价标签、CSV/XLSX 导出均已覆盖（`answer_id` 为 12 位 Observation ID）。
- 信源引用分析：页面级聚合、`prompt_ids` 过滤、信源类型字典、站点矩阵、类型分布趋势、CSV 导出均已覆盖。
- 品牌情绪分析：品牌导向情感六类结果分布（overview）、趋势（按天全平台）、词云分页、评价词下钻与筛选项均已覆盖（后端读接口）。
- 作品引用追踪：监测域 9 个接口覆盖概览、作品库存、批量添加、XLS/XLSX 导入/模板、XLSX 导出、详情、引用证据和软删除；旧生成域入口已移除。

需要前端注意的现实差异：

- 对话记录导出支持 `format=csv|xlsx`（默认 CSV，XLSX 带表头样式/冻结首行/自动筛选）；信源导出当前仍是 CSV 文件流。
- 业务接口在 `API_AUTH_ENABLED=true` 时必须带 `Authorization: Bearer <token>`；生产环境自 2026-08-03 起不再强制应用内开启鉴权（可由外部网关等层承接）。Provider 回调使用独立 `X-Callback-Token`，不要复用普通 Bearer。
- 第三方采集：新建 Run 使用 `collection_source=molizhishu` 与 `molizhishu_*` 平台码（见 `GET /platform-endpoints`）；**不得**再传 `collection_source=aidso` 或 `aidso_thinking_enabled_by_platform`（返回 422）。历史 Aidso Run 详情仍可只读展示。
- `POST /runs` 已前置校验平台 DB 启用状态、adapter 注册与凭证；若返回 HTTP `409` + `40908`，前端应提示运维检查 `/api/geo-monitoring/ready` 的 `platform_runtime` 或关闭不可采集平台。
- `/competitor-analysis` 只返回当前核心词或单问题的单项横向指标，不返回 `trends`；竞品趋势图统一调用 `/projects/{project_id}/trends`，并传 `brand_id`（多竞品对比可用 `brand_ids=1&brand_ids=2`）。
- `GET /projects/{project_id}/trends` 支持两种平台范围：默认 `platform_scope=per_platform`（可按单个 `platform_code` 过滤，或分平台分别请求画多条线）；`platform_scope=overall` 由后端按分子/分母加权聚合平台为一条整体趋势序列。全选平台不传 `platform_codes`；部分平台多选可传 `platform_scope=overall&platform_codes=...`；`platform_code` 与 `platform_codes` 互斥。多品牌趋势对比用 `brand_ids` 一次返回多条品牌线；`brand_id` 与 `brand_ids` 互斥。
- 排名相关展示：`average_rank` 展示名应使用“被提及时平均排名”；综合榜优先展示 `rank_score`（排名竞争力）、`rank_coverage_rate`（排名覆盖率）和 `comprehensive_rank`（综合排名）。综合排名趋势使用 `/trends?metric_code=comprehensive_rank&platform_scope=overall&brand_id=...`，可选 `platform_code`/`platform_codes` 做单平台或多平台组合过滤，不传品牌维度时返回全部品牌。
- **趋势指标编码（2026-07-30 起硬切换）：** `/trends` 的 `metric_code` 只接受 6 个公开短码 `mention_rate` / `top1_rate` / `top3_rate` / `top10_rate` / `comprehensive_rank` / `share_of_voice`；历史长码（`brand_visibility`、`brand_mention_rate`、`brand_comprehensive_rank` 等）与已移除指标（`average_mention_rank`、`brand_rank_score`、`brand_mention_total_count`、`recommendation_combined_rate`、`citation_rate`）一律返回 `422`，前端不得再使用。`share_of_voice` 支持 `platform_scope=overall` 实时聚合（不再 40064）。
- AI 生成提供无 `project_id` 的全局路径 `/ai/*:generate`，**创建向导中途 AI 生成应优先使用该路径**，无需先 `POST /projects`；项目域路径 `/projects/{project_id}/ai/*:generate` 保留供已创建项目的编辑配置场景。
- 新建项目不再自动生成默认调度（2026-08-10 起移除「默认周一零点监测」「默认周四零点监测」两条默认）；监测频次由创建/保存监测设置时的 `monitor_frequency` 数组提供（创建项目必填，保存语义为完整替换，缺省/`[]` 表示不修改调度）。若调度触发时同项目已有运行中 Run，后端会跳过本次触发并写入调度执行日志，前端可在后续设置页展示。
- 删除项目不再因已有运行阻断；前端展示 `delete-check` 返回的运行/报告/调度计数供确认，确认后调用 `DELETE /projects/{project_id}`，后端会软删除项目、运行和调度并取消未终态运行。
- 旧查询任务模型已由 Observation 事实矩阵取代（2026-08）：`GET /runs/{run_id}/query-tasks`（及别名 `/tasks`）恒返回空分页，仅保留 run 存在性校验；`POST /runs/{run_id}/retry-failed` 恒返回 `retried_count=0`。任务明细请改用 `GET /runs/{run_id}/answers` 的 Observation 粒度数据。
- 答案 ID 自 2026-08 起为 12 位 Observation ID（100000000000 起）；对话记录行内 `answer_id` 与 `answers/{id}` / `answers?answer_ids=` 入参均按该口径，传非法位数返回 `422`。
- **监测设置契约（2026-08-27 起）：** `PUT /monitor-setup` 不再接受 `activate_prompt_set`（发送返回 `422`），保存即配置完整生效；服务端项目草稿与 PromptSet/Prompt 写接口已删除（404/405），创建向导使用前端本地草稿、点击完成时一步 `POST /projects:setup`。保存已有竞品时必须回传 `GET /monitor-setup` 返回的 `competitors[].id`（同名匹配不做改名推断），竞品增删改/启停不再触发问题集换版；目标品牌 `description` 变化也不换版（仅字段持久化）。竞品指标行展示 `eligible_answer_count`（品牌专属分母）与 `data_status`（`unavailable`/`incomplete`/`complete`），无分母时指标为 `null`（显示 `--`），**不要显示为 `0`**；`data_scope.brand_scope_version` 已更名为 `target_scope_version`。

## 2. 全局页面初始化

### 2.1 所有业务页面通用

推荐页面壳加载顺序：

1. 用户进入系统后直接进入项目管理首页，调用 `GET /api/geo-monitoring/projects/overview?page=1&page_size=10`。
   - 首页不再展示顶部项目切换下拉。
   - `GET /projects/options` 仅作为兼容轻量列表保留，不作为首页首屏必需接口。
   - `GET /projects/overview` 已返回 `platform_endpoints[]`，首页无需再额外调用 `GET /platform-endpoints` 映射图标。
2. `GET /api/geo-monitoring/platform-endpoints?enabled=true`
   - 用于平台端多选控件、平台 Logo、Web/App 端展示（创建向导等场景仍需要）。
   - 官方平台码：`doubao`、`qwen` 等；第三方模力指数平台码：`molizhishu_*`（与 `collection_source=molizhishu` 配套）。
   - 运维/管理端如需从模力指数官方拉取最新模型列表并回写本地 `geo_ai_platform`，可调用 `GET /platforms?refresh_molizhishu_models=true`；刷新后 `platform-endpoints` 分组口径与本地 `extra_config.base_platform/endpoint_type` 一致。
3. 按页面需要加载字典：
   - `GET /api/geo-monitoring/prompt-types`
   - `GET /api/geo-monitoring/source-types`
   - `GET /api/geo-monitoring/benchmarks?industry={industry}`
4. 进入数据大盘 / 对话记录 / 信源 / 竞品等分析页时，调用一次 `GET /projects/{project_id}/analysis-filter-options` 获取意图→核心词→问题整树，前端本地级联后把选中问题展开为 `prompt_ids`。**用户未显式选择问题时必须省略 `prompt_ids`**（禁止传递「当前 active PromptSet 的全部 Prompt ID」）；仅在用户主动选择具体问题时传 `prompt_ids`；PromptSet 换版后清空旧问题筛选并要求重新选择，不得将新 Prompt ID 自动映射到历史 Prompt ID（2026-08-29 起）。
5. 进入具体页面后调用该页面的主聚合接口。

### 2.2 公共筛选动作

| 原型动作 | 推荐调用 |
| --- | --- |
| 进入系统首页 | `GET /projects/overview`，直接展示所有项目 |
| 平台端多选 | 当前页主接口追加 `platform_codes`；趋势接口如需整体多平台序列用 `platform_scope=overall`（全选不传 `platform_codes`，部分多选传 `platform_codes`），需分平台线条时再按 `platform_code` 分别请求 |
| 意图/核心词/问题级联 | 先用 `GET /analysis-filter-options` 本地联动；主查询只追加 `prompt_ids`（大盘/对话/信源/全部提及品牌等）。未显式选择问题时**省略** `prompt_ids`；显式传空数组/非法 ID 表示空范围；PromptSet 换版后清空旧问题筛选 |
| 时间范围筛选 | 当前页主接口追加 `start_at`、`end_at` |
| 刷新按钮 | 保留当前筛选条件，重新请求当前页主接口及其趋势/预览接口 |
| 搜索框 | 项目页使用 `project_name`；对话记录使用 `keyword`；信源页使用 `keyword` |

## 3. 页面到主接口速查

| 原型页 | 首屏主接口 | 主要辅助接口 |
| --- | --- | --- |
| 项目管理 | `GET /projects/overview` | `/platform-endpoints`、`/monitor-setup`、`/pause`、`/resume`、`/delete-check`、`DELETE /projects/{project_id}` |
| 创建监测项目向导 | 前端本地草稿；完成时 `POST /projects:setup`（普通 `POST /projects` 已封闭返回 `40058`，服务端草稿接口已删除） | `/platform-endpoints`、`/prompt-types`、`/prompt-library`、`/ai/*:generate`、`/projects:setup` |
| 数据大盘 | `GET /projects/{project_id}/dashboard/overview` | `/analysis-filter-options`、`/trends`、`/projects/{id}/reports`、`/runs/{id}/reports`、`/runs` |
| 竞品分析 | `GET /competitor-analysis?projectId=...&prompt_ids=...&metric_code=...&result_level=...` | `/analysis-filter-options`、`/benchmarks`、`/trends`、`/competitor-analysis/global-rank-competitiveness`、`/provider-brand-rankings` |
| AI 对话记录 | `GET /projects/{project_id}/conversation-questions` | `/analysis-filter-options`、`/answers`、`/answers/{id}`、`/conversation-questions/{prompt_id}/answers`、`/evaluation-tags`、`/export` |
| 信源引用分析 | `GET /projects/{project_id}/source-analysis` | `/analysis-filter-options`、`/source-types`、`/source-analysis/export`、`/source-analysis/type-trends`、`/source-analysis/source-urls`、`/runs/{run_id}/source-urls` |
| 品牌情绪分析 | `GET /brand-sentiment/trend` | `/brand-sentiment/phrases`、`/brand-sentiment/phrases/{phrase}/answers`、`/brand-sentiment/filters`、`/answers` |
| 作品引用追踪 | `GET /projects/{project_id}/citation-tracking/summary` + `GET .../works` | `/works/batch`、`/works/import`、`/works/import-template`、`/works/export`、`/works/{work_id}`、`/works/{work_id}/citations`、删除作品 |

## 4. 原型页 1：项目管理

### 4.1 进入页面

调用顺序：

1. `GET /projects/overview?page=1&page_size=10`

页面卡片优先使用 `GET /projects/overview`，它已经聚合：

- 项目基本信息。
- 目标品牌名。
- 品牌词数与 `brand_words[]` 标签明细。
- 竞品数与 `competitors[]` 标签明细。
- 已启用问题数。
- 基础平台数与平台端数。
- `platform_endpoints[]` 平台端图标列表。
- 最近一次运行摘要。
- `monitoring_paused` 暂停状态。
- `homepage_badges[]` 状态标签（`监测中` / `已暂停`）。
- `last_updated_at` 首页更新时间。

新版首页截图期望的卡片展示：

| 展示区域 | 接口字段 |
| --- | --- |
| 项目名称 / 行业 / 状态 | `project_name`、`industry`、`status`、`monitoring_paused`、`homepage_badges[]` |
| 品牌词标签 | `brand_word_count`、`brand_words[]` |
| 竞品标签 | `competitor_count`、`competitors[]` |
| 监测平台图标 | `platform_endpoints[]` |
| 问题数 / 平台数 / 端数 | `question_count`、`platform_count`、`endpoint_count` |
| 更新时间 | `last_updated_at` |

### 4.2 搜索、状态筛选、分页、刷新

| 原型动作 | 接口顺序 |
| --- | --- |
| 搜索项目名 | `GET /projects/overview?project_name={keyword}&page=1` |
| 状态筛选 | `GET /projects/overview?status=active|disabled|archived` |
| 翻页 | `GET /projects/overview?page={page}&page_size={page_size}` |
| 刷新 | 按当前筛选条件重新请求 `GET /projects/overview` |

### 4.3 创建项目按钮

按钮含义：进入创建监测项目向导。

推荐调用：

1. 跳转到创建向导页（向导全程使用前端本地草稿，服务端草稿接口已删除，见 §5.1）。

最终保存仍走向导页调用链。

### 4.4 进入按钮

按钮含义：进入当前项目的数据大盘。

调用顺序：

1. 记录当前 `project_id`。
2. 跳转数据大盘。
3. 监测详情页调用 `GET /projects/{project_id}/dashboard/overview`；需要指定运行时追加 `run_id`。

### 4.5 编辑配置按钮

> 监测设置 `GET/PUT /monitor-setup` 含可选 `provider_screenshot`（`0` 不截 / `1` 截图 / `2` 提及截图 / `null` 继承全局默认），对应编辑配置页「问答截图策略」。


按钮含义：打开项目配置抽屉或弹窗。

打开弹窗调用顺序：

1. `GET /projects/{project_id}/monitor-setup`
2. `GET /platform-endpoints?enabled=true`
3. `GET /prompt-types`
4. 可选：`GET /prompt-library?page_size=100`

保存按钮：

1. 前端将三个 Tab 的本地草稿合并为一次配置。
2. `PUT /projects/{project_id}/monitor-setup`
3. 保存成功后刷新：
   - `GET /projects/overview`
   - 如当前项目已经打开数据页，再刷新对应数据页主接口。

### 4.6 编辑配置：品牌与平台 Tab

| 原型动作 | 接口顺序 |
| --- | --- |
| 回填品牌名、官网、品牌词、平台端 | 已由 `GET /monitor-setup` + `GET /platform-endpoints` 提供 |
| 手动新增/删除品牌词 chip | 前端先改本地草稿；点击保存时统一 `PUT /monitor-setup` |
| AI 生成品牌词 | `POST /projects/{project_id}/ai/brand-words:generate`，返回候选后由前端让用户勾选，再保存到 `monitor-setup` |
| 切换平台端 | 前端先改 `selected_platform_codes` 草稿；点击保存时统一 `PUT /monitor-setup` |
| 保存 | `PUT /projects/{project_id}/monitor-setup` |

细粒度别名接口 `/brands/{brand_id}/aliases` 仍可用于高级编辑，但原型配置抽屉推荐整存 `monitor-setup`。

### 4.7 编辑配置：竞品 Tab

| 原型动作 | 接口顺序 |
| --- | --- |
| 回填竞品和竞品词 | `GET /projects/{project_id}/monitor-setup` |
| 手动新增/删除竞品 | 前端先改本地草稿 |
| AI 生成竞品 | `POST /projects/{project_id}/ai/competitors:generate`，返回候选后由用户勾选 |
| 保存 | `PUT /projects/{project_id}/monitor-setup` |

### 4.8 编辑配置：监测问题 Tab

| 原型动作 | 接口顺序 |
| --- | --- |
| 回填问题列表和意图分类 | `GET /projects/{project_id}/monitor-setup` + `GET /prompt-types` |
| 从模板添加问题 | `GET /prompt-library` 获取模板，前端加入草稿；模板中的 `{brand_name}` 在保存 `library_prompt_code` 时由后端渲染为目标品牌名 |
| AI 重新生成问题 | `POST /projects/{project_id}/ai/questions:generate`，返回按意图分类、核心词和问题三层组织的 `groups`；前端按该结构渲染，保存时遍历树写入 `ai_questions[]` |
| 手动新增/编辑/删除问题 | 前端先改本地草稿 |
| 保存并启用新问题集 | `PUT /projects/{project_id}/monitor-setup`，保存即配置完整生效（`activate_prompt_set` 已删除，发送返回 `422`） |

PromptSet 与 Prompt 的写接口已删除（2026-08-27 起，见 API 文档 §9），原型的一站式配置体验统一使用 `monitor-setup`。

### 4.9 暂停 / 恢复监测按钮

| 原型动作 | 接口顺序 |
| --- | --- |
| 暂停监测 | 卡片显示“暂停”时调用 `POST /projects/{project_id}/pause`，成功后刷新 `GET /projects/overview` |
| 恢复监测 | 卡片显示“监测”或“恢复监测”时调用 `POST /projects/{project_id}/resume`，成功后刷新 `GET /projects/overview` |

暂停只阻止新运行和调度触发，不删除历史数据。

### 4.10 删除项目按钮

推荐调用顺序：

1. `GET /projects/{project_id}/delete-check`
2. 展示 `run_count`、`report_count`、`schedule_count` 等影响范围供用户确认；`can_delete` 当前恒为 `true`，不再因关联运行阻断。
3. 用户二次确认后调用 `DELETE /projects/{project_id}`。
4. 删除成功后刷新 `GET /projects/overview`。

## 5. 原型页 2：创建监测项目向导

### 5.1 推荐总流程

创建向导推荐**全程不落库**（前端本地草稿，服务端草稿接口已删除），直到用户点击完成：

1. 进入向导：
   - `GET /platform-endpoints?enabled=true`
   - `GET /prompt-types`
   - `GET /prompt-library?page_size=100`
2. 各步骤填写与 AI 生成：
   - 中途 AI 生成按钮调用全局路径 `/ai/brand-words:generate`、`/ai/competitors:generate`、`/ai/questions:generate`（**无需 project_id**）。
   - 用户确认的候选写入前端本地草稿。
3. 第 3 步配置监测问题：
   - AI 生成问题调用 `/ai/questions:generate`。
   - 模板问题来自 `GET /prompt-library`；引用词库编码保存时，后端将 `{brand_name}` 渲染为目标品牌名。
4. 点击完成（推荐一步创建）：
   - `POST /projects:setup`，一次性创建项目并保存完整监测配置。
5. 如完成后立即开始监测：
   - 官方采集（默认）：`POST /runs`（`collection_source` 省略或 `official`）。
   - 模力指数采集：先确认 `.env` 已配置 `MOLIZHISHU_*`；`POST /runs` 传 `collection_source=molizhishu`、`platform_codes` 为所选 `molizhishu_*`；可选 `provider_mode_by_platform`、`provider_screenshot`、`region_code`（区域列表 `GET /providers/molizhishu/regions`）。
   - 高频进度轮询优先 `GET /runs/{run_id}/progress`；需要完整运行详情时再调用 `GET /runs/{run_id}`。

**取消向导**：仅丢弃前端本地草稿，不会产生正式项目脏数据。

兼容流程（已创建项目的分步保存）：普通 `POST /projects` 已封闭（返回 `40058`），新建向导不再走分步创建；已创建项目（如历史数据或管理端）的编辑配置仍使用项目域路径 `/projects/{project_id}/ai/*:generate` 与 `PUT /projects/{project_id}/monitor-setup`。

### 5.2 上一步 / 下一步按钮

| 原型动作 | 接口顺序 |
| --- | --- |
| 下一步 | 前端校验当前步骤并保存本地草稿；**无需**为 AI 生成提前 `POST /projects` |
| 上一步 | 前端切换步骤并保存本地草稿 |
| 离开后恢复 | 恢复前端本地草稿（如 localStorage 等，按 `draft_key` 区分） |

### 5.3 AI 生成按钮

| 原型按钮 | 接口顺序 |
| --- | --- |
| AI 生成品牌词 | `POST /ai/brand-words:generate`（推荐）或 `POST /projects/{project_id}/ai/brand-words:generate`（已创建项目） → 用户选择候选 → 写入草稿 `brand.brand_words` |
| AI 生成竞品 | `POST /ai/competitors:generate`（推荐）或 `POST /projects/{project_id}/ai/competitors:generate` → 用户选择候选 → 写入草稿 `competitors[]` |
| AI 生成监测问题 | `POST /ai/questions:generate`（推荐）或 `POST /projects/{project_id}/ai/questions:generate` → 返回按意图分类、核心词和问题三层组织的 `groups`；前端按该结构渲染，保存时遍历树写入 `ai_questions[]` |

生成接口只返回候选，不落库。真正保存发生在 `PUT /monitor-setup` 或 `POST /projects:setup`。监测问题生成的 `limit` 表示每个核心词/兜底意图的问题数，默认 2、范围 1–10；接口返回按意图分类、核心词和问题三层组织的 `groups`，前端按该结构渲染，保存时遍历树写入 `ai_questions[]`。

- **深度思考 `enable_thinking`：** 三个 AI 生成接口（品牌词 / 竞品 / 监测问题）均支持可选 `enable_thinking`（默认 `false`）。创建向导默认不开启；如需更高质量候选可显式传 `true`，但响应时间会显著增加（可能到分钟级），建议同时确认后端超时配置。
- **意图与核心词入参 `prompt_type` / `core_keywords`：** 监测问题生成支持可选 `prompt_type`（单个意图编码，不传则生成全部五类意图）与可选 `core_keywords`（核心词列表）。合法组合：二者都不传则 LLM 自由归纳五类意图、每个意图约 1 个核心词；只传 `prompt_type` 则仅生成该 1 类意图、核心词由 LLM 归纳；同时传 `prompt_type` 与 `core_keywords`(N 个) 则仅生成该 1 类意图、核心词限定为这 N 个。`core_keywords` 必须配合 `prompt_type` 使用，单独传 `core_keywords`（不传 `prompt_type`）返回 `422`。无论哪种组合，响应均为按意图分类、核心词和问题三层组织的 `groups`。

### 5.4 完成创建按钮

**推荐（无 project_id，事务式一步创建）：**

1. `POST /projects:setup`
2. 如果传 `run_after_create=true`，响应中可直接带 `run`。
3. 跳转项目管理或数据大盘。

兼容（已有 `project_id` 的分步保存）：

1. `PUT /projects/{project_id}/monitor-setup`
2. 如需启动首次运行：`POST /runs`
3. 高频进度轮询优先 `GET /runs/{run_id}/progress`；需要完整运行详情时调用 `GET /runs/{run_id}`。
4. 跳转数据大盘：`GET /projects/{project_id}/dashboard/overview?run_id={run_id}`

### 5.5 完成摘要

完成页数字砖优先使用保存接口的返回数据；刷新时调用：

1. `GET /projects/{project_id}/monitor-setup`
2. `GET /projects/overview` 获取卡片聚合数。

## 6. 原型页 3：数据大盘

### 6.1 进入页面

调用顺序：

1. 从首页“进入”按钮携带 `project_id` 进入监测详情页。
2. `GET /platform-endpoints?enabled=true`
3. `GET /projects/{project_id}/analysis-filter-options`（意图→核心词→问题整树，本地级联）
4. `GET /projects/{project_id}/dashboard/overview`（可选带当前 `prompt_ids`）
5. 按图表需要调用趋势接口（`metric_code` 只接受公开短码，见 §1 现实差异）：
   - 品牌提及率：`GET /projects/{project_id}/trends?metric_code=mention_rate`（指定品牌对比时追加 `brand_id`/`brand_ids`；不传品牌返回全部品牌）
   - Top1：`metric_code=top1_rate`（同上）
   - Top3：`metric_code=top3_rate`（同上）
   - Top10：`metric_code=top10_rate`（同上）
   - SOV：`metric_code=share_of_voice`（`platform_scope=overall` 下基于自然样本池实时聚合）
   - 综合排名：`metric_code=comprehensive_rank&platform_scope=overall`（Run 级序数；可选 `brand_id` 查指定品牌、`platform_code` 查单平台、`platform_codes` 查多平台组合，不传则整体/全部品牌）
   - 排名竞争力趋势已从 trends 移除（`brand_rank_score` 传参返回 `422`），排名竞争力 KPI 从 `dashboard/overview.kpis.rank_score` 读取

`dashboard/overview` 一次返回 KPI、平台表现与精简预览：竞品预览仅 `boards.mention_rate`；信源预览无 `platform_values`；最近问题仅五字段（`prompt_id`/`prompt_text`/`prompt_type`/`run_id`/`conversation_at`）。完整榜单/矩阵/对话主表请进对应页面接口。

### 6.2 平台端筛选、时间筛选、刷新

| 原型动作 | 接口顺序 |
| --- | --- |
| 平台端多选 | `GET /dashboard/overview?platform_codes=...`；整体趋势用 `/trends?platform_scope=overall&platform_codes=...`，分平台线条按每个 `platform_code` 分别请求 `/trends` |
| 意图/核心词/问题 | 本地用 `analysis-filter-options` 联动后追加 `prompt_ids=...`（竞品预览按 `prompt_ids` **并集过滤**并返回全部配置品牌，不截断；综合排名 KPI 不随 `prompt_ids` 过滤）；未显式选择问题时**省略** `prompt_ids`（禁止传 active PromptSet 全部 Prompt ID，见 §2.1） |
| 时间范围筛选 | `GET /dashboard/overview?start_at=...&end_at=...`；趋势图也追加同一时间范围 |
| 刷新 | 重新请求 `dashboard/overview` 和当前图表使用的 `/trends` |

> **时间筛选与 Run 选择（daily-latest）：** 传入 `start_at`/`end_at` 任意一边界后，页面接口按项目本地自然日选每日最新可用 Run（而非按答案采集时间裁剪单 Run）；`dashboard/overview.data_scope` 描述实际命中 Run 集合（`mode`、`anchor_run_id`、`run_ids`、`timezone`、`prompt_set_version`、`collection_source`），趋势图、竞品/信源/对话页与导出应复用同一筛选与 scope。不可加总的洞察字段只取锚点 Run（`insight_run_id`）；事实不可恢复时返回 `40930`。`/trends` 不接受 `run_id`，历史序列由后端按同版本 daily-latest 计算。

### 6.3 KPI 卡片

KPI 直接来自 `GET /dashboard/overview` 的 `kpis`：

- 品牌提及率。
- Top1 / Top3 / Top10 提及率。
- 有效回答数。
- 提及对话数。
- 平均提及排名。
- 排名竞争力 / 排名覆盖率 / 排名观测数。
- 综合排名（模力指数 Run 为全品牌观察池名次，未知 / provider-only 品牌占用的名次不被配置集重编号压缩；非模力指数/历史数据为配置品牌集合口径）。KPI 综合排名必须与竞品预览目标行同值（同为整数或同为 `--`）；竞品预览聚合失败时 KPI 综合排名显示 `--`，不得保留半残的配置集名次。
- SOV（2026-08-27 起为提及率归一化口径：`mention_rate_i / Σ mention_rate_j`，j 只遍历目标品牌 + 当前 active 竞品中分母 > 0 的品牌；全部为 0 时为 `null`）。
- 品牌提及总次数。
- 正/中/负情感率。
- `data_status`（`unavailable` / `incomplete` / `complete`；竞品分析 / 趋势 / 报告同源）。

无运行、无分析或无分母时，相关比率可能为 `null`，前端显示为 `--`；`data_status=unavailable` 表示无分母（指标 `null` 不是 `0`，`0.0000` 才表示有分母但分子为 0）。

### 6.4 平台表现卡

平台表现来自 `dashboard/overview.platforms[]`。平台卡的 `analysis` 现包含目标品牌在**单平台范围内**的综合排名 `analysis.comprehensive_rank`（int/null，由 Metric Engine 按锚点 Run 采集来源选择排名池实时重算：模力指数为该平台观察池的全品牌名次，其他采集来源为配置品牌集名次；无排名或损坏名次为 `null`，可展示为 `--`）。

点击平台卡后，如需要查看该平台的趋势：

1. `GET /projects/{project_id}/trends?metric_code=mention_rate&platform_code={platform_code}`
2. 其它指标按当前图表切换替换 `metric_code`（只使用公开短码）。

### 6.5 竞品预览区

首屏预览来自 `dashboard/overview.competitor_preview`。

| 原型动作 | 接口顺序 |
| --- | --- |
| 点击“查看更多竞品分析” | 跳转竞品分析页，按选中核心词调用 `GET /competitor-analysis?projectId=...&prompt_ids=...&metric_code=...` |
| 点击某个竞品查看提及趋势 | 在竞品分析页使用该行 `brand_id` 调 `/trends?metric_code=mention_rate&brand_id={brand_id}` |
| 点击某个竞品查看综合排名趋势 | 调 `/trends?metric_code=comprehensive_rank&platform_scope=overall&brand_id={brand_id}`；可选 `platform_code` 查单平台、`platform_codes` 查多平台组合，不传为整体 |

### 6.6 信源预览区

首屏预览来自 `dashboard/overview.source_preview`。

| 原型动作 | 接口顺序 |
| --- | --- |
| 点击“查看更多信源” | 跳转信源引用分析页，调用 `GET /projects/{project_id}/source-analysis` |
| 点击站点 | 跳转信源页并用 `keyword={domain 或 source_name}` 重新查询 |

### 6.7 最近问题预览

首屏预览来自 `dashboard/overview.recent_questions`。

| 原型动作 | 接口顺序 |
| --- | --- |
| 点击“查看更多对话记录” | 跳转 AI 对话记录页，调用 `GET /projects/{project_id}/conversation-questions` |
| 点击某个问题 | 跳转对话记录并用该 `prompt_id` 筛选；或带 `run_id` 调 `GET /conversation-questions/{prompt_id}/answers` |

### 6.8 下载报告按钮

推荐调用顺序：

1. 从 `dashboard/overview.run_id` 取得当前运行；如果为空，提示暂无可生成报告的数据。
2. （可选）`GET /runs/{run_id}/reports/preview` 先预览结构化 HTML 报告，确认效果。
3. `POST /runs/{run_id}/reports` 创建报告生成任务，推荐 body 使用 `formats=["pdf"]`（或 `["html","pdf"]`）。该接口只创建报告元数据并投递到 `report` 队列，**返回的报告通常为 `status=pending`，文件尚未生成**；多格式入队中途失败时，失败点及之后未入队的报告标记为 `failed` 并带 `error_message`。
4. 轮询 `GET /reports/{report_id}`（或 `GET /runs/{run_id}/reports`）直到 `status=completed`；前端可展示「生成中」状态。
5. `GET /reports/{report_id}/download` 下载文件（未完成仍返回 `40921`；新 OSS-only 报告返回 `40922`「暂未支持」，需走后续 OSS 下载方案；历史本地报告仍可下载）。
6. 项目报告中心（含周/月/季/年周期报告）用 `GET /projects/{project_id}/reports` 分页与筛选，支持 `report_type`/状态/周期相交/`keyword`（按 `file_name` 模糊搜索）筛选，并支持 `version_scope=latest` 只展示每个逻辑周期的最新版本（默认 `all` 含全部历史版本，按 `generation_no` 区分）；周期报告 `file_name` 为中文展示名（如「宋城千古情 2026 年第 29 周综合监测分析报告.pdf」，强制再生新版本加「（第 N 版）」后缀）。
7. 如需验证周/月/季/年报告生成链路（2026-08-24 起一期 `structured` 无固定 Cron，仅手动触发；二期 `competitive_periodic_v2` 仅周报），报告中心或调试入口可调 `POST /projects/{project_id}/reports/periodic` 手动触发（`report_type` + `period_start`/`period_end` + `template_code`（可选，默认 `structured`）+ `enqueue` + 可选 `force_regenerate`，默认异步入队后按「创建 → 轮询 → 下载」闭环；强制再生基于来源报告冻结的同一批 Run 数据生成下一代版本，成功返回 `action=regenerated`）。

报告下载是文件流，不是统一 JSON；预览接口返回 `text/html; charset=utf-8`，可直接用浏览器或 iframe 嵌入展示，复用同一份结构化报告样式。

> **报告模板（2026-07-21 起）：** `md` / `html` / `pdf` 共用同一份结构化 `ReportDocument`，覆盖报告简介、整体表现 KPI、整体表现诊断、平台品牌得分、品牌/竞品排名、问题场景 × 平台热力图、信源分析、来源追踪、优化建议等模块；品牌/竞品综合排名表固定 5 列：`品牌`、`品牌提及率`、`综合排名`、`声量份额`、`品牌得分`。视觉风格对齐示例 PDF（浅灰/白底、紫色主色、卡片化、表格进度条）。**缺失数据的模块会自动省略**（无品牌指标、无情感率、无来源数据时分别跳过对应模块），不输出空壳、不用 LLM 编造指标。`html` 导出与预览接口输出同一份结构化 HTML；`pdf` 默认经 Chromium/Playwright 将该 HTML 打印为 PDF，未显式配置 `REPORT_CHROMIUM_EXECUTABLE_PATH` 时使用 Playwright 自带 headless shell，Chromium 不可用时按 `REPORT_PDF_ENABLE_FALLBACK` 回退 ReportLab 结构化 PDF（由 `REPORT_PDF_ENGINE` / `REPORT_CHROMIUM_EXECUTABLE_PATH` / `REPORT_PDF_RENDER_TIMEOUT_MS` 控制；预览接口由 `REPORT_PREVIEW_ENABLED` 开关）。HTML 模板不引用外部 CDN/远程字体/远程 JS，动态文本全部转义。

### 6.9 立即监测 / 重新运行按钮

如果页面提供手动运行入口，调用顺序：

1. `POST /runs`
2. 采集阶段高频轮询优先 `GET /runs/{run_id}/progress`；需要完整详情或终态后展示时调用 `GET /runs/{run_id}`。
3. 运行到终态后刷新 `GET /dashboard/overview?run_id={run_id}`。

## 7. 原型页 4：竞品分析

### 7.1 进入页面

调用顺序：

1. 首屏核心词表格调用 `GET /competitor-analysis?projectId={project_id}&prompt_ids=...&metric_code={metric_code}&result_level=core_keyword`，`prompt_ids` 传当前筛选范围内的全部问题 ID；前端直接用响应 `items[]` 渲染各核心词父行，不再逐 Prompt 请求（核心词行可展示 `valid_question_list`——该行请求范围内的问题 ID 列表，含全品牌导向核心词，便于下钻）。
2. `GET /benchmarks?industry={project.industry}`，用于行业平均和市场地位参照。
3. 展开某核心词时调用 `GET /competitor-analysis?...&result_level=prompt`，`prompt_ids` 只传该核心词下当前选中的问题 ID；前端直接用响应 `items[]` 渲染该核心词下的 Prompt 明细子行。
4. 两次调用都透传 `metric_code`、`platform_codes`、`start_at`、`end_at`。
5. 如页面展示历史趋势，使用 `competitor-analysis` 响应 `items[].brands[]` 中的 `brand_id` 继续调用 `/trends`。
6. 如页面展示「全部提及品牌」排名，调用 `GET /projects/{project_id}/competitor-analysis/global-rank-competitiveness`，**必须**带当前选中的 `prompt_ids`（有 Run 时不传返回 422），并可带 `run_id` / `platform_codes` / `start_at` / `end_at` / `scope` 与分页。「全部 / 关注品牌」切换：`scope=all`（默认，全部提及品牌）与 `scope=followed`（仅目标品牌与当前 active 竞品，名次保持全池名次、可能跳号）；`scope` 枚举外值返回 `422`。

### 7.2 平台、时间、范围筛选

| 原型动作 | 接口顺序 |
| --- | --- |
| 平台端筛选 | 保留 `projectId`、`prompt_ids`、`metric_code`、`result_level`，追加 `platform_codes=...` |
| 时间范围筛选 | 保留必传参数，追加 `start_at=...&end_at=...` |
| 指标 Tab | `metric_code=mention_rate|top1_rate|top3_rate|top10_rate|comprehensive_rank`；切换指标后按当前 `result_level` 重新请求核心词表格或展开明细 |
| 响应层级切换 | `result_level=core_keyword`（核心词父行）/ `result_level=prompt`（某核心词下选中 Prompt 明细子行）；两个层级互斥，一次请求只渲染一个层级 |
| 全部提及品牌翻页 | `GET /competitor-analysis/global-rank-competitiveness?prompt_ids=...&page={page}&page_size={page_size}`，同时带上当前平台/时间筛选；「全部/关注品牌」切换追加 `scope=all` 或 `scope=followed`（默认 `all`） |
| 刷新 | 保留 `projectId`、问题、指标、`result_level`、平台和时间条件重新请求；如有趋势图，也重新请求 `/trends` |

### 7.3 横向表现表格

| 原型模块 | 数据来源 |
| --- | --- |
| 核心词父行 | `result_level=core_keyword` 响应 `items[]`，每行对应一个 `(prompt_type, core_keyword_id)`，标题用 `core_keyword` |
| 展开问题子行 | `result_level=prompt` 响应 `items[]`，每行对应一个 `prompt_id`，标题用 `prompt_text` |
| 有效回答列 | 每行的 `valid_answer_count`（核心词行与 Prompt 行各自独立分母） |
| 目标品牌与竞品列 | 各行 `brands[]`；按 `brand_id` 映射稳定列，单元格使用 `value` |
| 全部提及品牌排名 | `GET /competitor-analysis/global-rank-competitiveness` 的 `items[]`：`mention_rank`（稠密）、`mention_answer_count`/`mention_rate`、`is_target`/`is_followed_competitor`、`average_rank`/`rank_score`/`comprehensive_rank`、`brand_identity_id`（Provider-only 品牌返回，配置品牌为 `null`）；顶层含 `valid_answer_count`，`ranking_scope=all_rankings` |
| 行业平均 | `GET /benchmarks?industry={industry}` |

`brands[].brand_type=target` 用于高亮目标品牌；目标品牌固定在 `brands[]` 第一位，竞品按 `value` 排序（比率降序、`comprehensive_rank` 升序、`null` 置后、并列按 `brand_id` 升序），前端可按该顺序直接渲染横向对比。比率值为四位 decimal 字符串，综合排名为整数，无有效分母时为 `null`。跨响应匹配品牌列必须使用 `brand_id`，不得依赖数组下标。配置表只展示目标品牌与当前项目竞品；未配置品牌在全品牌综合排名榜或 §7.6 provider 排名榜查看。2026-08-27 起每行可展示 `eligible_answer_count`（该品牌行实际使用的有效回答分母，竞品为品牌专属 Run 集交集）与 `data_status`（`unavailable`/`incomplete`/`complete`）：无分母时 `value=null` 且 `data_status=unavailable`，前端显示 `--`，不要显示为 `0`。

### 7.4 趋势图

`competitor-analysis` 不返回趋势字段；趋势图统一使用 `/trends`。

推荐调用：

| 趋势图 | 接口 |
| --- | --- |
| 品牌提及率趋势 | `GET /projects/{project_id}/trends?metric_code=mention_rate&brand_id={brand_id}` |
| 综合排名趋势 | `GET /projects/{project_id}/trends?metric_code=comprehensive_rank&platform_scope=overall&brand_id={brand_id}` |
| SOV 趋势 | `GET /projects/{project_id}/trends?metric_code=share_of_voice&brand_id={brand_id}`（`platform_scope=overall` 下实时聚合） |

> 平均排名 / 排名竞争力 / 提及次数趋势（`average_mention_rank`、`brand_rank_score`、`brand_mention_total_count`）已从 trends 公开契约移除（传参返回 `422`）；对应指标值从竞品分析行字段与 `dashboard/overview.kpis` 读取。

若原型展示目标品牌和多个竞品的多条折线，优先用 `brand_ids=...` 一次返回多品牌序列，前端按 `brand_id` 分组绘制；单品牌详情仍可用 `brand_id`。`comprehensive_rank` 是序数趋势：`platform_scope=overall` 下可选 `platform_code` 查单平台、`platform_codes`（≥2）查多平台组合（实时聚合，`platform_code` 出参为 `null`），不传平台为整体；`per_platform` 下按所选平台分别返回排名。返回的 `is_comparable=false` 点应保留原值展示，并用样式提示不可与当前基线直接比较。

### 7.5 点击竞品行

可选交互：

1. 记录选中 `brand_id`。
2. 调用对应指标的 `/trends` 刷新右侧趋势。
3. 如需查看该竞品出现在哪些问题中，跳转 AI 对话记录页，并用关键词搜索该品牌名：`GET /conversation-questions?keyword={brand_name}`。

### 7.6 模力指数 provider 品牌排名

如果页面需要展示第三方 `allRankings` 原始品牌排名（包括未配置到项目品牌表的未知品牌），使用：

1. `GET /projects/{project_id}/provider-brand-rankings`
   - 支持 `run_id`、`platform_codes`、`start_at` / `end_at`、`brand_key`、`keyword`、分页。
   - 行字段包含 `provider_brand_name`、`brand_key`、`is_configured`、`is_target`、`brand_identity_id`（12 位 Identity ID，Provider-only 品牌返回、配置品牌为 `null`）、`average_rank`、`rank_score`、`rank_observation_count`、`rank_coverage_rate`、`comprehensive_rank`、Top1/Top3/Top10 和 `observation_count`。
2. 点击某个 provider 品牌做原始排名诊断时调用 `GET /projects/{project_id}/provider-brand-rankings/trends?brand_key={brand_key}`。该接口仅用于追溯 provider 原始 `effective_rank` 观测；业务指标趋势继续使用 `/trends`。此处的 `run_id` 只锚定 Prompt 集版本与采集来源，查询仍返回同版本多日序列，**不会**缩减为单 Run。

该能力仅用于模力指数结构化排名；普通竞品榜仍以 `GET /competitor-analysis` 为主。配置品牌的 `brand_key` 过滤会按品牌 ID 合并 canonical 名称与 observed alias；未知品牌仍按精确品牌键查询。

## 8. 原型页 5：AI 对话记录

### 8.1 进入页面

调用顺序：

1. `GET /projects/{project_id}/analysis-filter-options`
2. `GET /projects/{project_id}/conversation-questions`
3. `GET /platform-endpoints?enabled=true`，用于平台 Logo 兜底（主表 `logo_url` 可空时）。

主表**一行 = 一条有效平台回答**，可直接渲染：AI 平台/端点、意图、核心词、问题内容、监测时间、是否提及品牌、情绪倾向。默认（不传 `run_id` 与时间）为**最新合格监测 Run** 的回答行（顶层 `data.run_id` 为该 Run，`data_scope.mode=latest_run`；最新 Run 运行中/完整性失败时后端自动取最近合格 Run，无合格 Run 时返回空结果，不回退历史）。前端读取 `data_scope`，并用行内 `items[].run_id` 请求详情以保持同一批次。

### 8.2 搜索、筛选、分页、导出

| 原型动作 | 接口顺序 |
| --- | --- |
| 按问题搜索 | `GET /conversation-questions?keyword={keyword}&page=1` |
| 平台端筛选 | `GET /conversation-questions?platform_codes=...` |
| 意图/核心词/问题 | 本地级联后追加 `prompt_ids=...` |
| 时间范围筛选 | `GET /conversation-questions?start_at=...&end_at=...`（切换为期间 `compatible_cohort`，按项目时区选择窗口内兼容合格 Run；无命中返回空结果且不回退，`data_scope` 描述命中集合） |
| 分页 | `GET /conversation-questions?page={page}&page_size={page_size}` |
| 导出当前结果 | `GET /conversation-questions/export?format=csv\|xlsx`，带上当前筛选（导出列：AI平台/端点/意图/核心词/问题内容/监测时间/是否提及品牌/情绪倾向；导出文件内时间字段统一按上海时区 UTC+8 展示，格式 `YYYY-MM-DD HH:MM:SS` 无毫秒） |
| 刷新 | 重新请求 `GET /conversation-questions` |

导出默认 CSV；如原型按钮写 Excel，可传 `format=xlsx`。

> 展示映射：`platform_name` + `endpoint_type_label`（如「豆包 / 网页」）；意图用 `prompt_type_label`；`is_brand_mentioned`→是/否；`sentiment`→正面/中性/负面/褒贬不一/`—`。

### 8.3 主表行字段

主表已是回答粒度，无需再展开问题聚合指标。行内关键字段：`answer_id`（12 位 Observation ID，2026-08 起）、`run_id`/`run_no`、`platform_*`、`prompt_*`/`prompt_type_label`、`core_keyword*`、`collected_at`、`is_brand_mentioned`、`sentiment`。

若仍需「同一问题下各平台回答」列表，带行内 `run_id` 调 `GET /conversation-questions/{prompt_id}/answers`。

### 8.4 查看回答弹窗

点击“查看回答”：

1. 取主表行 `answer_id`（12 位 Observation ID，可预取相邻行）调用 `GET /answers/{answer_id}`，或 `GET /answers?answer_ids=...` 批量预取。
2. 需要同问题多平台列表时：`GET /conversation-questions/{prompt_id}/answers`（带 `run_id`）；侧栏意图绑 `prompt_type_label`。
3. 可选：`GET /conversation-questions/{prompt_id}/evaluation-tags?run_id=...`

答案详情含正文、`prompt_type_label`、核心词（`core_keyword`/`core_keyword_id`，可空）、截图、引用、品牌识别（`brand_results[]` 含 `brand_name` 与回答内 `rank`）、深度思考等；会话列表仍返回 `reasoning_summary` 但不返回完整 `reasoning_content`。详情核心词字段固定来自 `Prompt.core_keyword_id -> CoreKeyword.keyword`，显示优先级建议 `detail.core_keyword ?? selectedRow.core_keyword ?? "-"`（兼容尚未升级的后端）。

### 8.5 弹窗内按钮和 Tab

| 原型动作 | 接口顺序 |
| --- | --- |
| 切换相邻回答 | 用预取的 `answer_ids` 批量详情，或再次 `GET /answers/{answer_id}` |
| 同问题多平台 | `GET /conversation-questions/{prompt_id}/answers`（带行内 `run_id`） |
| 查看引用来源 | 使用答案详情 `citations[]`（`is_citation` 区分正文引用/参考资料） |
| 查看提及品牌 | 使用 `brand_results[]` |
| 查看深度思考 / 搜索关键词 | 答案详情的 `reasoning_*` / `search_keywords` |
| 查看高频评价标签 | `GET /conversation-questions/{prompt_id}/evaluation-tags`，显式带 `run_id` |
| 打开引用原文 | 前端打开 `citations[].url` |

## 9. 原型页 6：信源引用分析

### 9.1 进入页面

调用顺序：

1. `GET /source-types`
2. `GET /platform-endpoints?enabled=true`
3. `GET /projects/{project_id}/analysis-filter-options`
4. `GET /projects/{project_id}/source-analysis`（可选 `prompt_ids`）

页面主接口已经返回：

- KPI：引用数、站点数、文章数、引用率。
- 信源类型分布。
- 平台端矩阵列。
- 站点影响力矩阵分页。

信源分析页只统计 `is_citation=true` 的正文引用；模力指数 `referenceList` 中未被正文引用命中的参考资料可在对话详情查看，但不进入本页 KPI、类型分布、矩阵、URL 明细和导出。

### 9.2 筛选、搜索、指标切换、分页

| 原型动作 | 接口顺序 |
| --- | --- |
| 平台端筛选 | `GET /source-analysis?platform_codes=...` |
| 意图/核心词/问题 | 本地级联后追加 `prompt_ids=...` |
| 时间范围筛选 | `GET /source-analysis?start_at=...&end_at=...`（传入后按项目本地自然日选每日最新可用 Run，KPI/类型分布/矩阵改按 `ObservationCitation` 重聚合，`data_scope` 描述命中集合） |
| 信源类型下拉 | `GET /source-analysis?source_type={source_type}` |
| 搜索站点 | `GET /source-analysis?keyword={domain_or_name}` |
| 链接数 / 引用率切换 | `GET /source-analysis?metric=links|rate` |
| 矩阵分页 | `GET /source-analysis?page={page}&page_size={page_size}` |
| 刷新 | 保留筛选条件重新请求 `GET /source-analysis` |

### 9.3 类型分布图

类型字典来自 `GET /source-types`，当前 8 类为 `ota_travel`、`government_official`、`enterprise_official`、`news_media`、`content_social`、`local_life`、`encyclopedia_qa`、`other`；类型分布数据来自 `source-analysis.type_distribution[]`。新 Run 会在分析前完成域名智能分类，历史旧值由字典兼容映射展示。

点击某个类型切片：

1. 将该类型 code 写入筛选条件。
2. `GET /source-analysis?source_type={source_type}`。

### 9.4 站点影响力矩阵

矩阵数据来自 `source-analysis.sites.items[]`：

- 行：站点域名和站点名称。
- 列：平台端。
- 单元格：`platform_values[].display_value`，随 `metric=links|rate` 切换。

点击站点行可选交互：

1. 用该站点作为 `keyword` 重新查询矩阵。
2. 查看该域名具体 URL 明细：**优先调用项目级 `GET /projects/{project_id}/source-analysis/source-urls?domain={domain}`**，并带上当前 `run_id`/`platform_codes`/`start_at`/`end_at`/`prompt_ids` 筛选（与主接口同口径，`prompt_ids` 过滤后下钻明细与站点矩阵一致，2026-08-29 起）；仅查单 Run 固定详情时可用 `GET /runs/{run_id}/source-urls?domain={domain}`。
3. 或跳转 AI 对话记录页，按问题/回答详情查看具体引用。

### 9.5 导出按钮

调用：

1. `GET /projects/{project_id}/source-analysis/export`
2. 带上当前筛选条件：`run_id`、`platform_codes`、`prompt_ids`、`start_at`、`end_at`、`source_type`、`keyword`、`metric`。

当前返回 CSV 文件流。

### 9.5.1 站点 URL 明细下钻

站点矩阵行点击“查看 URL”或展开明细时：

1. 从 `source-analysis` 响应与行数据取得 `domain`（及可选 `run_id`）。
2. 调用项目级 `GET /projects/{project_id}/source-analysis/source-urls?domain={domain}&page=1&page_size=20`，透传当前页面筛选 `run_id`/`platform_codes`/`start_at`/`end_at`/`prompt_ids`（与主接口同口径，2026-08-29 起）；仅查单 Run 固定详情时可用 `GET /runs/{run_id}/source-urls`。
3. 表格列使用返回的 `platform_columns[]` 与 `urls.items[].platform_values[]` 动态生成。

该接口按规范化 URL 去重，返回每个 URL 的代表标题、总引用次数和各平台引用次数；`domain` 为精确匹配，不合并子域名。过滤后无引用时 `has_citation_data=false`、`urls.items=[]`、`urls.total=0`；非法/跨项目 `prompt_ids` 归一为空结果，不回退全量。

### 9.6 引用率趋势

如原型展示引用率趋势：`trends` 的 `metric_code=citation_rate` 已随公开短码硬切换移除（返回 `422`），引用率趋势改由信源页内接口提供：

1. 信源类型占比趋势：`GET /projects/{project_id}/source-analysis/type-trends`（§9.7）。
2. 站点/总引用率：使用 `source-analysis.sites[].display_value` / `kpi.citation_rate`（`metric=links|rate` 切换）。
3. 如需分平台线条，按 `platform_code` 分别请求信源页接口。

### 9.7 信源类型分布趋势

如原型展示「信源类型占比随日期变化」的折线图（横轴日期、纵轴每个信源类型在当天引用总量中的占比百分比）：

1. `GET /projects/{project_id}/source-analysis/type-trends`
   - 复用 `run_id`、`platform_codes`、`start_at` / `end_at` 筛选；可选 `source_type` 只看某一类型序列（**不改变分母**）、`date_granularity`（当前仅 `day`）。
   - 占比口径：`display_value` 恒等于 `citation_rate`；当天某类型引用数为 0 时不返回该点（稀疏），前端折线自行处理缺日。
2. 如需分平台线条，按 `platform_code` 分别请求。

> 该接口走 `ObservationCitation` 实时聚合（按 `Observation.collected_at` 日期分桶），与 §9.1 页面级聚合的 run 口径一致；字段契约见 API 文档 §17.2。

## 9.8 品牌情绪分析（若原型有独立页）

| 原型动作 | 接口 |
| --- | --- |
| 品牌导向情感六类结果分布（正面/中性/负面/褒贬不一/未提及/不可用） | `GET /brand-sentiment/overview?project_id=...`，可带 `run_id` / `start_at` / `end_at` / `platform_codes` / `prompt_ids`；出参各类含 `numerator`/`denominator`/`rate` 及 `brand_directed_answer_count`、`sentiment_unavailable_rate` / `sentiment_positive_presence_rate` / `sentiment_negative_presence_rate` / `sentiment_coverage_rate`、`data_status` / `data_scope`。失败进入 `unavailable`，**不得**改写为 `neutral` |
| 正负向趋势（按天、全平台单序列） | `GET /brand-sentiment/trend?project_id=...`，可带 `run_id` |
| 词云分页 | `GET /brand-sentiment/phrases?project_id=...&page=...`，可带 `run_id`；`items[]` 含 `latest_seen_at`（短语最近出现时间）；2026-09-05 起含**中性词项**，`sentiment` 支持 `positive`/`negative`/`neutral`，默认不筛选返回三种情感方向 |
| 评价词下钻 | `GET /brand-sentiment/phrases/{normalized_phrase}/answers`，可带 `run_id`（支持三种情感方向短语，含中性项） |
| 跳转回答详情 | `GET /answers/{answer_id}` 或批量 `GET /answers?answer_ids=...`（可用词云项 `answer_ids`，12 位 Observation ID） |
| 情绪方向枚举 | `GET /brand-sentiment/filters?project_id=...`（`sentiments[]` 2026-09-05 起含 `neutral`「中性」筛选项） |

项目/平台/Prompt 筛选复用 `analysis-filter-options` 与页面级 `prompt_ids`/`platform_codes`/`start_at`/`end_at`；趋势与词云已移除 `prompt_type` 入参。

**评价词数据来源（2026-09-05 起）：** `collection_source=molizhishu` 的 `brand_role='target'` 品牌以 Provider `keywordEvaluations` 为权威（词云/下钻读 Provider 短语，零评价词 LLM 调用，Provider 不可用不回退 LLM）；前端继续读标准品牌情感接口，`keywordEvaluations` 未复制进 `raw_response_safe`。Provider 词条 `confidence=null`（LLM 路径为置信度字符串），展示按可空处理。趋势**不**增加中性序列，仍只展示 `positive_rate`/`negative_rate` 两条。

## 10. 运行、采集、分析、报告闭环

该流程支撑“监测中”“数据生成中”“下载报告”等状态。

### 10.1 手动发起一次监测

推荐调用顺序：

1. `GET /projects/{project_id}/monitor-setup`
   - 确认有目标品牌、启用问题、默认平台。
2. `POST /runs`
   - 默认 `collection_source=official`，`platform_codes` 为官方码或项目默认。
   - 第三方模力指数：传 `collection_source=molizhishu` 与 `molizhishu_*` 平台；勿混用官方码。
3. 高频进度轮询优先 `GET /runs/{run_id}/progress`；需要完整运行详情时调用 `GET /runs/{run_id}`。
4. `GET /runs/{run_id}/answers` 查看答案粒度数据（Observation 事实粒度）；旧 `GET /runs/{run_id}/query-tasks` 自 2026-08 起为兼容存根，恒返回空分页，**不要**依赖其任务明细。
5. 如果运行终态后需要手工重跑分析：`POST /runs/{run_id}/analyze`，接口返回 `queued=true` 后轮询 `GET /runs/{run_id}`，等待 `analysis_status=completed`。
6. `GET /projects/{project_id}/dashboard/overview?run_id={run_id}` 刷新数据页。

### 10.2 取消与重试

| 原型动作 | 接口顺序 |
| --- | --- |
| 取消运行 | `POST /runs/{run_id}/cancel`（模力指数 Run 可能产生 provider 侧计费，见 API 文档 §11.4） |
| 停止模力指数采集并归档 | 仅采集阶段模力指数 Run 使用 `POST /runs/{run_id}/stop-monitoring`；成功后该 Run 及关联数据软删除，刷新项目/运行列表 |
| 失败采集数据手工补录 | 模力指数终态且 `collection_status=partial_success/failed` 的 Run 使用 `POST /runs/{run_id}/backfill-failed-collections`（2026-08-25 起为**全量失败 Attempt 重查**：逐条查询 subtask 结果，仅 `completed` 有效结果恢复事实，pending/第三方失败/请求异常保持原失败事实；异步投递，重复调用返回原 `job_id`；`completed`/无可重查候选时返回 `noop_completed`/`no_eligible_attempts`；非模力指数 `40912`、Run 状态不允许 `40913`、分析进行中 `40911`）。**仅实际恢复数 > 0 时**失效完整性并自动重排分析（force），无恢复不动分析/报告/作品引用投影；补录运行中不可手工 `POST /runs/{run_id}/analyze`（`40914`）。前端可结合 `result_json.collection_backfill_runtime` 的 `recovered_attempt_count`/`pending_attempt_count`/`provider_failed_attempt_count` 等计数展示重查结果，避免把「已排队」解释为「必然恢复」 |
| 重试失败任务 | `POST /runs/{run_id}/retry-failed`（2026-08 起为兼容存根，恒返回 `retried_count=0`） |
| 查看任务 | `GET /runs/{run_id}/query-tasks` 或 `GET /runs/{run_id}/tasks`（兼容存根，恒返回空分页；任务明细请用 `GET /runs/{run_id}/answers`） |

### 10.3 报告

| 原型动作 | 接口顺序 |
| --- | --- |
| 生成报告 | `POST /runs/{run_id}/reports`（异步 OSS-only `single_run`：创建元数据并入队，返回 `status=pending`） |
| 预览结构化 HTML 报告 | `GET /runs/{run_id}/reports/preview`（不落库、不调 OSS） |
| 查询单 Run 报告列表 | `GET /runs/{run_id}/reports`（不含周期报告） |
| 项目报告中心 | `GET /projects/{project_id}/reports`（含周/月/季/年；可按 `report_type`/`template_code`/状态/周期相交/`keyword` 名称模糊筛选与 `version_scope`（`all`/`latest`）版本归并；列表项展示模板代码、数据完整度、范围摘要与版本号（`generation_no`）。新客户端默认 `version_scope=latest` 展示最新版本；需要历史版本时 `version_scope=all` 并按逻辑周期分组、版本号降序展示） |
| 手动触发周期报告 | `POST /projects/{project_id}/reports/periodic`（`report_type` + `period_start`/`period_end` + `template_code` + 可选 `prompt_ids` + `enqueue` + 可选 `force_regenerate`；非法周期/类型/模板组合 `40060`；强制再生成功 `action=regenerated` 并返回 `source_report_id`，来源冻结快照不合格 `40923`） |
| 预览二期周期报告 | `POST /projects/{project_id}/reports/periodic/preview`（无副作用 HTML；仅二期模板；预览关闭 `40320`） |
| 二期模板订阅 | `GET/PUT /projects/{project_id}/report-template-subscriptions/competitive_periodic_v2?report_type=weekly`（启用/停用自动**周报**；`report_type` 仅接受 `weekly`，月报/季报已下线；配置封面地点/展示标题与问题范围；停用不删历史 PDF） |
| 运营行动项台账 | `GET/POST /projects/{project_id}/report-actions`；`PATCH/DELETE .../{action_id}`（二期报告配套行动项管理；关联资源不可见 `40430`） |
| 查询报告状态 | `GET /reports/{report_id}`（轮询至 `completed`） |
| 下载报告 | `GET /reports/{report_id}/download`（未完成 `40921`；新 OSS 报告 `40922`） |
| 删除报告 | `DELETE /reports/{report_id}`（软删；OSS 对象不删） |

> 单 Run 报告按「创建 → 轮询 → 下载」闭环，详见 §6.8；一期 `structured` 周期报告**无固定 Cron**（2026-08-24 起四个全项目定时任务下线），仅手动触发（见 §6.8 第 7 步）；二期订阅自动周报每周一 07:00（`Asia/Shanghai`），前端从报告中心查询。
>
> **二期品牌竞争分析报告（`competitive_periodic_v2`，2026-08-22 起）：** 独立二期模板，仅周报 PDF（2026-08-24 起月/季/年下线，`40060`），同一自然周期可与发展期报告并存。二期 PDF 依赖 Chromium 渲染成功（失败重试不降级）。章节固定为：**1 数据概览**（KPI/环比/趋势/平台/竞品/样本，确定性指标）→ **2 文章引用追踪（GEO 作品）**（2.1 上周作品效果概览 → 2.2 发布信源引用表现（上周新发） → 2.3 上周作品明细（节选，仅展示引用次数前 5） → 2.4 有效引用样本（含上周之前仍在生效的作品） → 总结与行动建议）→ **3 指标分析（优化哪个信源）**（总体分析 → 3.1 本期优化优先级表 → 3.2 逐信源优化方案卡；由 `report-worker` 在报告生成阶段调用 Agent LLM，基于监测域确定性事实生成，不读取生成域投影）。2026-08-26 模板调整：目录编号修正（章节标题统一「N. 」格式，自动编号不再与手写数字叠加）、数据窗口说明与页脚不再展示 query_scope 状态（partial 等）、趋势图无数据日不断线（跳过无数据日直接连线、Catmull-Rom 平滑曲线；趋势章节不再因数据缺口标记 `partial`，gaps 字段保留供审计）、1.5 样本规模删除「有数据日 / 无数据日」统计、打印不再每章强制分页、2.1 删除「引用范围」行与 2.2 删除「数据范围」列；2.4 有效引用样本口径：本周期（计算窗口）内有引用发生的作品（不要求本周发布），按引用次数降序最多 5 条，每条展示发布平台名称、发布时间（非本周新发标注「非上周新发」）、文章 URL、引用平台、涉及问题数量与完整问题文本。页脚含监测/对比窗口、生成时间、页码与来源「监测数据大盘、作品引用追踪、报告 LLM 信源优化分析」；环比不可比时显示原因代码而非伪造数值；数据不完整章节标记 `partial`、不可用不显示为零。返稿事实由既有作品管理（`geo_tracked_work` 单条/批量导入）提供；内容发布排期本期未上线。**2026-08-31 起第 3 章生成方式与文案调整：** 第 3 章改为「一次规划调用（输出总体分析与问题优先级）+ 每个优化问题一次独立 detail 调用（1 + N 次，N ≤ 20）」，3.1 与 3.2 复用同一份问题/建议数据；报告重试只补缺失问题，不重复调用已完成 LLM。展示文案：3.1 表头「核心问题」→「问题」、「预期拉动平台」→「预期上升平台」、「建议目标」→「建议」；3.2 行名「信源问题」→「问题」、「预期上升的平台」→「预期上升平台」、「建议目标」→「建议」并删除建议单元格中重复的「建议目标」Tag；第 3 章说明为「信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于第 1、2 章事实生成；建议仅供后续优化执行参考」；页脚来源列表删除「· 模板：competitive_periodic_v2」。技术范围状态（`partial` / `completed` / `query_scope` 等）不再进入报告正文与 LLM 输入；1.3 分平台快照「覆盖样本」列与 1.5 样本规模「有效回答」行读取当前 Observation Scope 中真实有效回答统计（`status=success` 且 `is_valid=true`），不再显示为 0（2026-09-01 覆盖样本修复）。

## 11. 调度能力

原型 6 页没有单独调度配置页，但后端已具备调度接口，可用于后续设置页。

新建项目**不再自动生成默认调度**（2026-08-10 起移除「默认周一零点监测」「默认周四零点监测」两条默认）；监测频次由创建/保存监测设置时的 `monitor_frequency` 数组提供——`POST /projects:setup` 与 `PUT /monitor-setup` 均支持该字段（创建项目必填非空数组，数组内调度名称不可重复；保存语义为完整替换，缺省/`[]` 表示不修改既有调度；非法 cron/时区返回 `40050`）。老项目现有调度不受影响，历史项目不会自动补齐默认调度。

| 功能 | 接口 |
| --- | --- |
| 查询项目调度 | `GET /projects/{project_id}/schedules` |
| 创建调度 | `POST /projects/{project_id}/schedules` |
| 获取调度 | `GET /schedules/{schedule_id}` |
| 更新调度 | `PUT /schedules/{schedule_id}` |
| 删除调度 | `DELETE /schedules/{schedule_id}` |
| 启用调度 | `POST /schedules/{schedule_id}/enable` |
| 停用调度 | `POST /schedules/{schedule_id}/disable` |
| 立即触发调度 | `POST /schedules/{schedule_id}/trigger` |
| 查询调度执行日志 | `GET /projects/{project_id}/schedule-execution-logs`，支持 `schedule_id`、`status` 过滤 |

调度触发前后端会检查同项目是否已有 `pending`、`collecting`、`analyzing` 或 `reporting` 状态的 Run。若存在运行中 Run，本次调度不创建新 Run，而是写入 `skipped` 执行日志（`skip_reason=running_run_exists`），后续 `next_run_at` 由同步器权威校正。

2026-08 起调度任务由统一调度表 `geo_schedule` / `geo_schedule_execution_log` 表控，执行日志展示语义对齐：`success` 仅表示 Broker 已接收 MonitorRun Actor，`run_id` 可短暂为 `null`（前端若依赖「success 后立即跳转 Run」，需容忍等待 Actor 回填）；周期触发遇项目暂停 / 非活动分别记 `skipped(project_paused)` / `skipped(project_inactive)`；手工「立即触发」不写执行日志；用平台任务 ID 调用项目调度接口一律返回 404（平台任务不属于项目调度页面范围）。

## 12. 推荐前端调用原则

- 页面首屏优先调用页面级聚合接口，不要用底层列表接口在前端做 N+1 聚合。
- 配置编辑优先使用 `GET/PUT /monitor-setup` 整体回填和保存。
- AI 生成结果只作为候选，必须经用户确认后再保存。
- 数据页统一使用 `run_id`、`platform_codes`、`start_at`、`end_at` 作为筛选状态；时间筛选下后端按项目本地自然日选每日最新可用 Run（daily-latest），各页面响应的 `data_scope` 描述实际命中 Run 集合，趋势图与导出应复用同一筛选。事实不可恢复时返回 `40930`，不要静默补 `0`。
- 趋势图统一使用 `/trends`，`metric_code` 只使用公开短码（`mention_rate`/`top1_rate`/`top3_rate`/`top10_rate`/`comprehensive_rank`/`share_of_voice`），历史长码与已移除指标传参返回 `422`。整体趋势用 `platform_scope=overall`（比率指标按分子/分母加权、`share_of_voice` 实时聚合），多品牌对比用 `brand_ids`；不传品牌维度返回全部品牌。`/trends` 返回稀疏序列，日历轴缺日应显示为空值/断线，不要补 `0`。
- 文件下载接口不是统一 JSON；前端按 Blob / 文件流处理。
- 比率和平均排名都是 decimal 字符串或 `null`；无分母时显示 `--`。竞品分析 / 大盘 / 趋势 / 报告同源的行级 `data_status`（`unavailable`/`incomplete`/`complete`）可用于解释 `null`：`unavailable` 表示无分母（不是 `0`），`incomplete` 表示分母存在但公共范围或分析事实有缺口，不建议与完整数据直接对比。

## 13. 一句话版本

这份文档现在不再是缺口清单，而是原型 7 页的接口调用手册：页面主数据走聚合接口，按钮动作走项目、配置、运行、导出和报告接口，字段契约继续查 `docs/API接口文档.md`。

## 14. 原型页 7：作品引用追踪

页面路由建议保持 `/monitoring/projects/:projectId/citation-tracking`，所有请求使用
`/api/geo-monitoring/projects/{project_id}/citation-tracking`；不得调用已删除的生成域前缀。

### 14.1 首屏与筛选

首屏并行请求 `GET /summary` 与 `GET /works?page=1&page_size=10`。时间、平台筛选同时传给两者；
搜索、来源、链接状态和排序只传给作品列表。时间边界必须成对且带时区，不传时由后端使用项目本地最近 7 个自然日。

日期或平台变化时同时刷新 summary 和 works，并校验两者返回的 `query_scope` 一致（不一致时显示数据状态异常，不混合展示数字）：

- `query_scope.status=complete`：实际区间等于请求区间，含「请求范围内没有合格 Run」的完整空集（真实 0）。
- `query_scope.status=partial`：展示「统计截至 `calculated_period.end_at`」。
- `query_scope.status=unavailable`：展示「当前范围正在计算」，概览范围指标、列表/详情 `citation_summary`、证据 `total` 为 `null`，**不得格式化为 0**；仅当 `citation_summary` 对象存在且计数为 0 时才显示真实零；作品库存（`tracked_work_count`/`total`/`published_work_count`）仍为整数。

列表排序下拉新增「最近引用时间」（`sort_by=last_cited_at`）与「引用次数」（`sort_by=citation_count`），均按查询范围与平台筛选内统计。

### 14.2 页面动作

| 原型动作 | 接口与处理 |
| --- | --- |
| 手工批量添加 | `POST /works/batch`；任一行错误则整批不写入，按 `data.errors[0]` 定位（`message` 已带「第 N 行：」前缀）；项目内重复 URL 返回 HTTP 409 + `40944`。新建作品 `link_status` 默认 `checking`（「待检查」），首次检查成功后才显示「正常」 |
| 导入作品 | `POST /works/import` multipart 文件；只接受真实 `.xls`/`.xlsx`。上传反馈需展示 `skipped_items` 及原因（`duplicate_in_file` 文件内重复 / `duplicate_in_project` 项目已追踪并附 `existing_work_id`）；全部行被跳过时仍按上传完成展示（`code=0`、`created_count=0`），不弹失败提示 |
| 下载模板 | `GET /works/import-template?format=xlsx`，按 Blob 保存；表头为「文章链接」「文章标题」（必填）与「发稿时间」「作者」（可选） |
| 导出当前范围 | `GET /works/export`，复用当前时间/平台/关键词/来源/状态筛选并按 Blob 保存；XLSX 仅含「作品汇总」「引用明细」两张工作表（「查询范围」表已移除）；文件内时间字段按上海时区 UTC+8 展示（`YYYY-MM-DD HH:MM:SS`） |
| 查看作品 | `GET /works/{work_id}`，随后按需分页加载 `GET /works/{work_id}/citations`；详情引用汇总改用 `citation_days` 展示引用天数（全历史统计，不受筛选影响）；详情页可提供「重新投影」按钮调用 `POST /works/{work_id}/projection/retry`；作品日趋势用 `GET /works/{work_id}/trend` |
| 删除作品 | 用户确认后 `DELETE /works/{work_id}`，成功后刷新 summary 与 works |

列表行展示作品级 `projection` 状态：`processing`（处理中）/ `stale`（新请求未完成、有旧快照）/ `failed`（失败无快照）/ `failed_stale`（失败有旧快照）/ `completed`。`stale` / `failed_stale` 展示旧快照并提示「数据正在补录更新」；`summary` / `projected_event_count` 为 `null` 时**不得显示为 0**（真实零值只出现在 `completed`）。**注意：** 趋势接口 `data.projection` 已由 `{status, version, updated_at}` 破坏性改为 `WorkProjectionRead`（`version`/`updated_at` 删除），依赖旧字段的代码需迁移。

### 14.3 状态与异常

- `WORK_CITATION_TRACKING_ENABLED=false` 时整页接口返回 `40400`，前端应隐藏入口或显示“功能尚未启用”，不要伪造零值。
- `40944` 表示**手工批量添加**时 URL 在当前项目内重复（导入接口改为跳过不报错）；`40945` 表示导出范围过大，`42215` 表示批次/文件校验失败（行级错误 `message` 带「第 N 行：」前缀）。
- 手工新增/批量导入的作品 `link_status` 默认 `checking`（「待检查」），首次检查成功后才显示「正常」；`checking` / `unknown` 显示为待检查且只在“全部”结果出现，`normal` / `invalid` 显示为正常/失效；列表接口只接受 `normal|invalid` 状态筛选。
- 文件响应不是统一 JSON，错误响应仍按统一业务 envelope 解析。
- 本仓库本次只交付后端和接口契约；React 页面实现按[作品引用追踪前端对接接口文档](./geo-monitor/作品引用追踪前端对接接口文档.md)另行联调验收。
