# 监测设置保存幂等化：配置未变不新建 PromptSet 版本 change-note

**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`
**日期：** 2026-08-08

## 问题背景

`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 在 `activate_prompt_set=true`
且无未激活草稿时，**每次保存都会新建 `setup-{uuid}` 草稿并激活**，即使只修改了「是否思考 /
是否截图」等采集开关（`deep_thinking_enabled_by_platform`、`search_enabled_by_platform`、
`provider_screenshot`，均存 `MonitorProject` 字段）。

结果：`prompt_set_version` 每次保存滚动 → 分析层 `_is_version_compatible`
（observation_scope.py）判定新旧 Run 不兼容 → 新旧监测数据**不能合并计算**（旧 Run 计入
`excluded_incompatible_run_count`）。

## 行为变化

保存时比较五类配置：**问题集 `ai_questions`、平台 `selected_platform_codes`、竞品
`competitors`、目标品牌 `brand`（名称/官网/描述/别名词）、核心词 `core_keywords`**。

- 五类配置**任一改变** → 保持既有行为：新建草稿、激活滚版本（`activate_prompt_set=true` 时）。
- 五类配置**全部未变** → 只更新采集开关配置：不新建 PromptSet 版本、不激活，复用当前
  active 集。新旧监测运行同属一个版本，分析数据可合并计算。
- **草稿编辑与发布闭环**：
  - 先 `activate_prompt_set=false` 存草稿、后 `activate_prompt_set=true` 发布 → 正常激活，
    只滚一次；仅结构配置（平台/竞品/核心词/品牌）变更的草稿同样可发布。
  - 同一草稿**连续编辑同一题号**不报唯一约束错误（原地更新，见「附带修复」）。
- 克隆草稿（草稿内容与 active 相同）+ `activate_prompt_set=true` → 视为未变，不激活不滚。
- **回退语义**：请求已恢复为 active 配置、但存在内容不同的旧草稿时，**丢弃该草稿**
  （软删），响应全部来自 active。避免返回 active 平台/品牌与 draft 问题的混合配置，
  防止前端回填保存出用户从未提交过的版本。
- 空 `ai_questions` 保持现状：不清理草稿既有 Prompt 行（不做归一化、不重写）。

## 契约变化

请求 / 响应结构与错误码**不变**。内部实现变化：

- `persist_monitor_setup` 返回 `PersistMonitorSetupResult(prompt_set, changed_vs_active)`
  （dataclass）；`setup_project` 同步适配。
- **结构指纹随版本冻结**：`geo_prompt_set` 新增可空列 `schema_fingerprint`
  （`geo_monitoring_0037`）。`_structural_fingerprint` 对平台/品牌/竞品/核心词四维做确定性
  序列化（sha256）；比较基准是 **active / draft 版本冻结的指纹**，而非全局表（全局表在首次
  存草稿时已被写为草稿内容，不能作为发布判定依据）。
  - **存量版本语义**：指纹为 NULL 视为「已变化」→ 保持旧行为（每次保存滚版本）；该版本被
    下一次保存重写后指纹落库，此后优化生效。
- 写前快照 `_snapshot_setup_state`（会话 autoflush=False，先读后写）只快照 active/draft 集
  与 Prompt 行；问题集归一化提取为共享的 `_resolve_ai_questions` + 有序元组比对
  `_questions_differ`（`prompt_code`、内容 hash、`prompt_type`、`core_keyword_id`、
  `sort_order`）。归一化校验（40026/40027/40400）在未变保存上同样执行，校验一致性不变。
- 激活门：`activate_prompt_set=true` 且 `changed_vs_active=true` 且草稿 `prompt_count>0`
  才激活；`status=="draft"` 为防御（未变路径返回 active 集，直接激活会抛 40020）。
- `_list_set_prompts` / `_serialize_ai_questions` 分页读取全部 Prompt 行（不再截断
  >500 条），避免大问题集被误判为变化。

### 附带修复：同一草稿同题号重复编辑的 IntegrityError

原 `_replace_ai_questions` 为「软删全部 + 重插全部」，而 `geo_prompt` 的
`(prompt_set_id, prompt_code)` 唯一约束**不含软删标记**：同一草稿内改内容后保存必然触发
`sqlite3.IntegrityError` / 500。改为**按 `prompt_code` 同步**：

- 相同题号 → 原地更新内容字段（`prompt_text` / `prompt_type` / `core_keyword_id` /
  `sort_order` / `contains_brand` / `content_hash`）；
- 新增题号 → 插入新行；移除题号 → 软删；
- 重加此前移除的题号 → 复用被软删的行（恢复 `is_deleted`）而非插入，避免唯一约束冲突。

副作用：重复保存时 Prompt 行 id 稳定；`contains_brand` 只对发生写入的行重算（全等保存
零重算）。

## 原型影响

- 编辑配置页保存行为不变（五类配置未变时仍提示保存成功，版本号不跳动）。

## 数据库迁移

- 新增 `geo_monitoring_0037`（接续 `geo_monitoring_0036`）：`geo_prompt_set` 增加
  `schema_fingerprint VARCHAR(64) NULL`。该 revision 已进入分支提交历史，分支对齐时予以保留；
  后续作品引用迁移必须从 `0038` 起追加，禁止重写其身份。
  存量行为不变（NULL 按已变化处理）；应用回滚不默认 downgrade 数据库。

## 配置与部署

无。操作手册与采集生命周期说明已同步（`docs/geo-monitor/`）。

## 测试

- `test_monitor_setup.py` 新增 13 个 API 级测试：
  - 仅改思考/截图开关 → active id、version_no、Prompt 行 id 均不变，无草稿，开关值已更新；
  - 问题 / 平台 / 品牌（别名词）/ 核心词（description）/ 竞品（别名词）任一变化 → 滚版本；
  - 草稿编辑后发布只滚一次；克隆草稿发布跳过；空问题不清草稿（现状回归）；未变保存仍校验
    引用不存在的核心词（40027）；
  - **回退保存为 active 配置：旧草稿被丢弃，响应不再混合 active/draft 配置**（P1 回归）；
  - **同一草稿连续两次修改同一题号不报唯一约束**（P0 回归）；
  - **已有 active 后仅改平台存草稿再发布：草稿成为 active、旧版本归档**（P0 回归）；
  - **501 条问题（超过单页 500）重复保存不滚版本**（P1 回归）。
- `test_project_setup_api.py`：一步创建回归（`setup_project` 适配）。
- 模块级回归 `backend/tests/geo_monitoring`：1488 passed, 236 skipped。

## 明确不做

- `contains_brand` 既有潜在缺陷（autoflush=False 下无草稿路径新增别名后未 flush，可能漏判）
  属既有问题，不在本次范围。
- `enabled`（prompts API 私有字段）不进比对元组：monitor-setup 载荷无该字段，被 prompts API
  禁用的行按内容相等处理（不滚版本、不重置）。
- 存量基线 Ruff 告警（monitor_setup.py 服务 import 块、test_monitor_setup.py 4 处
  既有 I001/F401）不在本次范围。

## 待集成阶段同步（功能分支不直接改）

- `docs/API接口文档.md` 8.2 入参 `activate_prompt_set` 说明（如需补充版本行为）。
- `docs/原型功能_API映射整合精简版.md`（如涉及编辑配置页映射）。
